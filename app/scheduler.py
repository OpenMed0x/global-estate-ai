"""后台调度器：市场生命周期、新闻过期刷新、积分账本对账。

为什么需要它
- 预测市场如果只靠人手点结算，截止后市场会一直挂着「交易中」，概率也不再更新；
- 新闻缓存如果没人点刷新，问答会引用过期线索；
- 积分是整数记账，长时间交易与结算后必须有一致性校验，否则「余额对不上」是无法解释的 bug。

设计约束
- 单进程、单线程串行执行，避免并发写同一市场；
- 每个任务单独计时、单独记 job_runs，失败不拖垮其它任务；
- 结算一律走官方法据（oracle），拿不到就停在待结算，绝不用猜测值兑付；
- 调度器只做「时间驱动」的事，不做任何模型调用，避免后台悄悄消耗算力。
"""
from __future__ import annotations

import threading
import time
import traceback
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from . import db, market, news
from .config import settings

MAX_JOBS_KEPT = 300


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _log(job: str, status: str, detail: str, duration_ms: int) -> None:
    with db.get_conn() as conn:
        conn.execute(
            "INSERT INTO job_runs(job, status, detail, duration_ms, created_at) VALUES (?,?,?,?,?)",
            (job, status, detail[:600], duration_ms, db.now()),
        )
        conn.execute(
            "DELETE FROM job_runs WHERE id < (SELECT COALESCE(MAX(id),0) - ? FROM job_runs)",
            (MAX_JOBS_KEPT,),
        )


# ---------------------------------------------------------------- 具体任务

def job_market_lifecycle() -> str:
    """到点关闭市场；到结算时间按预言机结果结算，取不到数据则转待结算。"""
    result = market.lifecycle()
    parts = []
    if result["closed"]:
        parts.append(f"关闭 {len(result['closed'])} 个到期市场")
    if result["settled"]:
        detail = "、".join(f"#{s['market_id']}→{s['outcome']}" for s in result["settled"])
        parts.append(f"自动结算 {len(result['settled'])} 个（{detail}）")
    if result["awaiting"]:
        # 把「为什么没结算」写进任务日志，否则运维只能看到一堆待结算市场却不知道卡在哪
        why = "；".join(f"#{a['id']}: {a['reason']}" for a in result["awaiting"][:3])
        parts.append(f"{len(result['awaiting'])} 个待人工（{why}）")
    return "；".join(parts) or "无需处理"


def job_news_refresh() -> str:
    """新闻缓存过期才刷新，避免每次都打网络与嵌入模型。"""
    if not settings.enable_realtime:
        return "跳过：实时数据未启用"
    with db.get_conn() as conn:
        row = conn.execute(
            "SELECT MAX(created_at) AS t FROM documents WHERE doc_type='news'"
        ).fetchone()
    latest = row["t"] if row else None
    if latest:
        try:
            age_hours = (datetime.now(timezone.utc) - datetime.fromisoformat(latest)).total_seconds() / 3600
        except ValueError:
            age_hours = 1e9
        if age_hours < settings.news_refresh_hours:
            return f"跳过：新闻 {age_hours:.1f} 小时前已刷新（阈值 {settings.news_refresh_hours}h）"
    result = news.refresh_default_news()
    return (
        f"抓取 {result.get('fetched', 0)} 条，新增 {result.get('added', 0)} 篇"
        f"（去重跳过 {result.get('skipped', 0)}），{result.get('chunks', 0)} 个分块"
    )


def job_ledger_check() -> str:
    """积分账本与持仓一致性校验：余额必须等于最近一条流水余额。"""
    with db.get_conn() as conn:
        rows = conn.execute(
            """SELECT u.id, u.nickname, u.credits,
                      (SELECT balance FROM credit_ledger l WHERE l.user_id=u.id ORDER BY l.id DESC LIMIT 1) AS last_balance
               FROM users u WHERE u.status='active'"""
        ).fetchall()
        mismatch = [
            f"{r['nickname']}(余 {r['credits']} ≠ 流水 {r['last_balance']})"
            for r in rows
            if r["last_balance"] is not None and int(r["credits"]) != int(r["last_balance"])
        ]
        negative = conn.execute(
            "SELECT COUNT(*) AS n FROM positions WHERE yes_shares<0 OR no_shares<0"
        ).fetchone()["n"]
        orphan = conn.execute(
            "SELECT COUNT(*) AS n FROM positions p LEFT JOIN markets m ON m.id=p.market_id WHERE m.id IS NULL"
        ).fetchone()["n"]
    issues = []
    if mismatch:
        issues.append("余额与流水不一致：" + "、".join(mismatch[:5]))
    if negative:
        issues.append(f"{negative} 条负持仓")
    if orphan:
        issues.append(f"{orphan} 条孤立持仓")
    if issues:
        raise RuntimeError("；".join(issues))
    return f"校验 {len(rows)} 个账户，余额与流水一致，无负持仓"


JOBS: dict[str, tuple[str, Callable[[], str]]] = {
    "market_lifecycle": ("市场生命周期", job_market_lifecycle),
    "news_refresh": ("新闻过期刷新", job_news_refresh),
    "ledger_check": ("积分对账", job_ledger_check),
}


# ---------------------------------------------------------------- 调度器

class Scheduler:
    def __init__(self) -> None:
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self.last_run_at: str | None = None
        self.last_results: list[dict[str, Any]] = []
        self._cycles = 0

    # ---- 对外 ----
    def start(self) -> None:
        if not settings.scheduler_enabled:
            return
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="estate-scheduler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread and thread.is_alive():
            thread.join(timeout=3)
        self._thread = None

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def run_once(self, only: list[str] | None = None) -> list[dict[str, Any]]:
        if not self._lock.acquire(blocking=False):
            return [{"job": "scheduler", "status": "skipped", "detail": "上一轮仍在执行"}]
        try:
            names = [n for n in (only or JOBS.keys()) if n in JOBS]
            results = [self._exec(name, *JOBS[name]) for name in names]
            self.last_run_at = _now_iso()
            self.last_results = results
            self._cycles += 1
            return results
        finally:
            self._lock.release()

    def status(self) -> dict[str, Any]:
        with db.get_conn() as conn:
            rows = conn.execute(
                "SELECT job, status, detail, duration_ms, created_at FROM job_runs ORDER BY id DESC LIMIT 12"
            ).fetchall()
            per_job = conn.execute(
                """SELECT job, status, MAX(created_at) AS last_at, COUNT(*) AS n
                   FROM job_runs GROUP BY job, status ORDER BY job"""
            ).fetchall()
        return {
            "enabled": settings.scheduler_enabled,
            "running": self.running,
            "interval_seconds": settings.scheduler_interval,
            "cycles": self._cycles,
            "last_run_at": self.last_run_at,
            "last_results": self.last_results,
            "jobs": [{"name": k, "label": v[0]} for k, v in JOBS.items()],
            "recent": [dict(r) for r in rows],
            "summary": [dict(r) for r in per_job],
        }

    # ---- 内部 ----
    def _loop(self) -> None:
        if settings.scheduler_run_on_start:
            self.run_once()
        interval = max(30, int(settings.scheduler_interval))
        while not self._stop.wait(interval):
            self.run_once()

    def _exec(self, name: str, label: str, fn: Callable[[], str]) -> dict[str, Any]:
        started = time.perf_counter()
        try:
            detail = fn()
            status = "ok"
        except Exception as exc:  # noqa: BLE001 - 后台任务失败必须记录而不是抛出
            status = "error"
            detail = f"{exc}"
            traceback.print_exc()
        duration = int((time.perf_counter() - started) * 1000)
        try:
            _log(name, status, detail, duration)
        except Exception:
            pass
        return {"job": name, "label": label, "status": status, "detail": detail, "duration_ms": duration}


scheduler = Scheduler()
