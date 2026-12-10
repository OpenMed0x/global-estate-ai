"""危险管理动作的服务端二次确认。

为什么不能只用前端 confirm()
- 前端的确认框不写进服务端状态，绕过 UI 直接 POST 就完全没有第二道门；
- 这里改成两步：先 prepare 生成**绑定动作内容摘要**的一次性短时令牌，
  执行时服务端核对「同一个管理员 + 同一个动作 + 同样的参数 + 未过期 + 未用过」。
- 摘要由服务端根据数据库现状生成，前端传过来的文字不能替它撒谎。

适用范围：批量审核、下架/采纳举报、市场结算——都是会改变他人可见内容或
兑付积分、事后只能靠审计追溯的动作。approve/restore 这类可逆动作不需要。
"""
from __future__ import annotations

import hashlib
import json
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

from . import db

TTL_SECONDS = 300
INTENTS = {"moderation_review", "moderation_report", "moderation_batch", "market_settle"}


def _fingerprint(intent: str, payload: Any) -> str:
    canonical = json.dumps(
        {"intent": intent, "payload": payload},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _excerpt(text: str | None, limit: int = 48) -> str:
    value = " ".join((text or "").split())
    return value if len(value) <= limit else value[:limit] + "…"


def describe(intent: str, payload: Any) -> str:
    """根据当前数据库生成人类可读摘要，绝不采信客户端传来的文案。"""
    from .auth import AuthError

    payload = payload if isinstance(payload, dict) else {}
    if intent == "moderation_review":
        with db.get_conn() as conn:
            table = "posts" if payload.get("target_type") == "post" else "post_comments"
            row = conn.execute(f"SELECT id, status, title, body FROM {table} WHERE id=?",
                               (payload.get("target_id"),)).fetchone()
        if not row:
            raise AuthError("目标内容不存在", 404)
        text = row["title"] if "title" in row.keys() and row["title"] else row["body"]
        return (f"下架 {payload.get('target_type')} #{row['id']}：{_excerpt(text)}\n"
                f"当前状态 {row['status']} → removed；作者会看到下架说明，原文本保留可追溯。")

    if intent == "moderation_report":
        with db.get_conn() as conn:
            row = conn.execute("SELECT * FROM reports WHERE id=?", (payload.get("report_id"),)).fetchone()
            if not row:
                raise AuthError("举报不存在", 404)
            table = "posts" if row["target_type"] == "post" else "post_comments"
            target = conn.execute(f"SELECT title, body FROM {table} WHERE id=?", (row["target_id"],)).fetchone()
        text = ""
        if target:
            text = target["title"] if "title" in target.keys() and target["title"] else target["body"]
        return (f"采纳举报 #{row['id']}，下架 {row['target_type']} #{row['target_id']}：{_excerpt(text)}\n"
                f"举报理由：{_excerpt(row['reason'])}。")

    if intent == "moderation_batch":
        items = payload.get("items") or []
        counts: dict[str, int] = {}
        previews: list[str] = []
        with db.get_conn() as conn:
            for raw in items[:100]:
                if not isinstance(raw, dict):
                    continue
                kind = str(raw.get("target_type", ""))
                action = str(raw.get("action", ""))
                counts[action] = counts.get(action, 0) + 1
                if len(previews) < 8:
                    previews.append(f"{kind}#{raw.get('target_id')}→{action}")
        breakdown = " / ".join(f"{k}:{v}" for k, v in sorted(counts.items())) or "无有效条目"
        tail = "…" if len(items) > 8 else ""
        return (f"批量处理 {len(items)} 条，动作分布：{breakdown}\n"
                f"目标：{'、'.join(previews)}{tail}\n"
                "逐条执行、逐条记账；失败的条目会单独列出原因。")

    if intent == "market_settle":
        with db.get_conn() as conn:
            row = conn.execute("SELECT * FROM markets WHERE id=?", (payload.get("market_id"),)).fetchone()
            if not row:
                raise AuthError("市场不存在", 404)
            side = "yes_shares" if str(payload.get("outcome", "")).upper() == "YES" else "no_shares"
            winners = conn.execute(
                f"SELECT COUNT(*) AS n, COALESCE(SUM({side}),0) AS s FROM positions WHERE market_id=? AND {side}>0",
                (row["id"],),
            ).fetchone()
        return (f"结算市场 #{row['id']}：{_excerpt(row['question'], 70)}\n"
                f"判定 {str(payload.get('outcome', '')).upper()}，获胜 {winners['n']} 人，"
                f"兑付约 {round(winners['s'], 1)} 虚拟积分；结算后份额归零，不可撤销。")

    raise AuthError(f"未知的确认类型：{intent}")


def prepare(admin_id: int, intent: str, payload: Any) -> dict[str, Any]:
    """第一步：生成绑定参数的一次性令牌，并把真实摘要交给调用方展示。"""
    from .auth import AuthError

    if intent not in INTENTS:
        raise AuthError(f"未知的确认类型：{intent}")
    summary = describe(intent, payload)
    token = secrets.token_urlsafe(18)
    expires = (datetime.now(timezone.utc) + timedelta(seconds=TTL_SECONDS)).isoformat(timespec="seconds")
    with db.get_conn() as conn:
        conn.execute("DELETE FROM admin_confirmations WHERE expires_at < ?", (db.now(),))
        conn.execute(
            "INSERT INTO admin_confirmations(token, admin_id, intent, fingerprint, summary, expires_at, created_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (token, admin_id, intent, _fingerprint(intent, payload), summary, expires, db.now()),
        )
    return {"token": token, "intent": intent, "summary": summary,
            "expires_at": expires, "ttl_seconds": TTL_SECONDS}


def consume(token: str | None, admin_id: int, intent: str, payload: Any) -> dict[str, Any]:
    """第二步：核对令牌并立即作废。任何不匹配都拒绝执行。"""
    from .auth import AuthError

    if not token:
        raise AuthError("该操作需要二次确认，请先获取确认令牌", 428)
    # 原子取出并作废：先 DELETE ... RETURNING 再校验，保证：
    # 1) 作废发生在独立提交里，不会被后续校验失败的异常回滚（sqlite3 在异常时 rollback）；
    # 2) 无论校验成败，令牌都只用一次，杜绝拿同一令牌反复试不同参数；
    # 3) 读+删在同一条语句里，无并发重放窗口。
    with db.get_conn() as conn:
        row = conn.execute(
            "DELETE FROM admin_confirmations WHERE token=? RETURNING *", (token,)
        ).fetchone()
    if not row:
        raise AuthError("确认令牌不存在或已使用，请重新确认", 400)
    if row["admin_id"] != admin_id:
        raise AuthError("确认令牌属于其他管理员", 403)
    if row["intent"] != intent or row["fingerprint"] != _fingerprint(intent, payload):
        raise AuthError("确认令牌与本次操作不匹配，请重新确认", 400)
    if row["expires_at"] <= db.now():
        raise AuthError("确认令牌已过期，请重新确认", 400)
    return {"summary": row["summary"], "intent": intent}
