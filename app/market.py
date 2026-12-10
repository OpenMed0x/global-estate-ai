"""预测市场：LMSR 自动做市商，**仅使用虚拟积分**。

合规边界（务必保留）
- 积分只能由平台赠送，不能充值、不能提现、不能转让、不能兑换任何财物；
- 没有任何真实货币入口，因此不构成博彩或证券交易；
- 市场结果以公开官方数据结算，用于训练「概率化思考」而不是下注；
- 每个市场都标注结算依据与截止时间，前端常驻合规声明。
"""
from __future__ import annotations

import json
import math
from datetime import datetime, timedelta, timezone
from typing import Any

from . import auth, db

MAX_SHARES_PER_TRADE = 500.0
MIN_SHARES = 1.0

# 市场状态：open=交易中，closed=已截止待取数，awaiting=待人工结算，resolved=已结算
STATUS_LABEL = {
    "open": "交易中",
    "closed": "已截止",
    "awaiting": "待结算",
    "resolved": "已结算",
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _log_sum_exp(a: float, b: float) -> float:
    m = max(a, b)
    return m + math.log(math.exp(a - m) + math.exp(b - m))


def cost(q_yes: float, q_no: float, b: float) -> float:
    """LMSR 成本函数 C(q) = b·ln(e^{q_y/b} + e^{q_n/b})。"""
    return b * _log_sum_exp(q_yes / b, q_no / b)


def price_yes(q_yes: float, q_no: float, b: float) -> float:
    m = max(q_yes / b, q_no / b)
    ey = math.exp(q_yes / b - m)
    en = math.exp(q_no / b - m)
    return ey / (ey + en)


def _market_row(conn: Any, market_id: int) -> Any:
    row = conn.execute("SELECT * FROM markets WHERE id=?", (market_id,)).fetchone()
    if not row:
        from .auth import AuthError

        raise AuthError("市场不存在", 404)
    return row


def _oracle_view(row: Any) -> dict[str, Any]:
    """把市场的结算规则转成人话，前端用来解释「这个市场靠什么结算」。"""
    from . import oracle

    try:
        return oracle.describe(row)
    except Exception as exc:  # noqa: BLE001 - 展示层不能因为规则损坏而报错
        return {"configured": False, "summary": f"规则不可读：{exc}", "rule": None}


def _decorate(row: Any, viewer_id: int | None = None, conn: Any = None) -> dict[str, Any]:
    p = price_yes(row["q_yes"], row["q_no"], row["b"])
    close_at = row["close_at"]
    try:
        closes_in = (datetime.fromisoformat(close_at) - _now()).total_seconds() / 3600
    except Exception:
        closes_in = 0
    item = {
        "id": row["id"],
        "slug": row["slug"],
        "question": row["question"],
        "description": row["description"],
        "category": row["category"],
        "status": row["status"],
        "status_label": STATUS_LABEL.get(row["status"], row["status"]),
        "outcome": row["outcome"],
        "yes_price": round(p, 4),
        "no_price": round(1 - p, 4),
        "volume": round(row["volume"], 1),
        "close_at": close_at,
        "resolve_at": row["resolve_at"],
        "hours_left": round(closes_in, 1),
        "tradable": row["status"] == "open" and closes_in > 0,
        "resolution_source": row["resolution_source"],
        "created_at": row["created_at"],
        # 上下线状态：hidden 的市场对外不可见，但记录保留，管理端照常可查可结算
        "visibility": (row["visibility"] if "visibility" in row.keys() else "public") or "public",
        # 结算依据：谁判的、规则怎么说、上一轮为什么没成
        "resolved_by": row["resolved_by"] if "resolved_by" in row.keys() else None,
        "resolve_note": row["resolve_note"] if "resolve_note" in row.keys() else None,
        "resolve_attempts": row["resolve_attempts"] if "resolve_attempts" in row.keys() else 0,
        "oracle": _oracle_view(row),
        # 做市参数公开，前端可本地估算成本（LMSR 是确定性的）
        "b": row["b"],
        "q_yes": round(row["q_yes"], 3),
        "q_no": round(row["q_no"], 3),
    }
    if viewer_id and conn is not None:
        pos = conn.execute("SELECT * FROM positions WHERE user_id=? AND market_id=?", (viewer_id, row["id"])).fetchone()
        if pos:
            # 已结算市场的持仓已经兑付，不能再按概率计价，否则资产会被重复计算
            value = 0.0 if row["status"] == "resolved" else pos["yes_shares"] * p + pos["no_shares"] * (1 - p)
            item["my_position"] = {
                "yes_shares": round(pos["yes_shares"], 2),
                "no_shares": round(pos["no_shares"], 2),
                "spent": round(pos["spent"], 2),
                "realized": round(pos["realized"], 2),
                "value": round(value, 2),
                "pnl": round(value + pos["realized"] - pos["spent"], 2),
            }
    return item


def list_markets(viewer_id: int | None = None, status: str = "open", include_hidden: bool = False) -> dict[str, Any]:
    """市场列表。include_hidden 只给管理端用；对外默认过滤掉已下线的市场。"""
    with db.get_conn() as conn:
        where = "" if include_hidden else " WHERE COALESCE(visibility,'public')='public'"
        if status == "all":
            rows = conn.execute(
                f"SELECT * FROM markets{where} ORDER BY (status='open') DESC, id DESC"
            ).fetchall()
        else:
            clause = f"{where} AND status=?" if where else " WHERE status=?"
            rows = conn.execute(f"SELECT * FROM markets{clause} ORDER BY id DESC", (status,)).fetchall()
        items = [_decorate(row, viewer_id, conn) for row in rows]
    return {
        "items": items,
        "note": "虚拟积分市场：不可充值、不可提现、不可兑换财物，仅用于研究概率判断，不构成投资建议或博彩。",
    }


def get_market(market_id: int, viewer_id: int | None = None, include_hidden: bool = False) -> dict[str, Any]:
    with db.get_conn() as conn:
        row = _market_row(conn, market_id)
        # 已下线的市场对外一律 404：不给「换个 ID 也能看」的口子
        if not include_hidden and ((row["visibility"] if "visibility" in row.keys() else "public") or "public") != "public":
            from .auth import AuthError

            raise AuthError("市场不存在", 404)
        item = _decorate(row, viewer_id, conn)
        trades = conn.execute(
            "SELECT side, shares, cost, price_after, created_at FROM trades WHERE market_id=? ORDER BY id DESC LIMIT 20",
            (market_id,),
        ).fetchall()
        item["recent_trades"] = [
            {
                "side": t["side"],
                "shares": round(t["shares"], 2),
                "cost": round(t["cost"], 2),
                "price_after": round(t["price_after"], 4),
                "at": t["created_at"],
                # 不暴露交易者身份，避免跟单操纵与隐私泄露
            }
            for t in trades
        ]
        item["holders"] = conn.execute(
            "SELECT COUNT(*) AS n FROM positions WHERE market_id=? AND (yes_shares>0 OR no_shares>0)",
            (market_id,),
        ).fetchone()["n"]
    return item


def _max_affordable(q_yes: float, q_no: float, b: float, side: str, balance: int) -> float:
    """二分搜索在给定积分余额下可买的最大份额。"""
    lo, hi = 0.0, MAX_SHARES_PER_TRADE
    for _ in range(30):
        mid = (lo + hi) / 2
        c = _trade_cost(q_yes, q_no, b, side, mid)
        if c <= balance:
            lo = mid
        else:
            hi = mid
    return lo


def _trade_cost(q_yes: float, q_no: float, b: float, side: str, shares: float) -> float:
    before = cost(q_yes, q_no, b)
    if side == "yes":
        after = cost(q_yes + shares, q_no, b)
    else:
        after = cost(q_yes, q_no + shares, b)
    return after - before


def trade(user: dict[str, Any], market_id: int, side: str, shares: float) -> dict[str, Any]:
    from .auth import AuthError

    side = (side or "").lower()
    if side not in {"yes", "no"}:
        raise AuthError("方向只能是 yes 或 no")
    try:
        shares = float(shares)
    except (TypeError, ValueError):
        raise AuthError("份额必须是数字")
    if shares != shares or shares in (float("inf"), float("-inf")):
        raise AuthError("份额不合法")
    if abs(shares) < MIN_SHARES:
        raise AuthError("至少交易 1 份")
    if abs(shares) > MAX_SHARES_PER_TRADE:
        raise AuthError(f"单笔最多 {int(MAX_SHARES_PER_TRADE)} 份")

    with db.get_conn() as conn:
        row = _market_row(conn, market_id)
        if ((row["visibility"] if "visibility" in row.keys() else "public") or "public") != "public":
            raise AuthError("市场不存在", 404)
        if row["status"] != "open":
            raise AuthError("该市场已关闭，无法交易", 400)
        try:
            if datetime.fromisoformat(row["close_at"]) <= _now():
                raise AuthError("该市场已到截止时间", 400)
        except ValueError:
            pass

        pos = conn.execute(
            "SELECT * FROM positions WHERE user_id=? AND market_id=?", (user["id"], market_id)
        ).fetchone()
        held = (pos["yes_shares"] if side == "yes" else pos["no_shares"]) if pos else 0.0

        if shares < 0:
            if held <= 0:
                raise AuthError("你在这个方向没有持仓")
            shares = max(shares, -held)

        delta_cost = _trade_cost(row["q_yes"], row["q_no"], row["b"], side, shares)
        balance = int(user["credits"])
        if delta_cost > 0 and math.ceil(delta_cost) > balance:
            max_shares = _max_affordable(row["q_yes"], row["q_no"], row["b"], side, balance)
            raise AuthError(
                f"虚拟积分不足：本笔需 {delta_cost:.1f} 分，余额 {balance} 分。当前余额最多可买 {max_shares:.1f} 份",
                402,
            )

    # 成本与额度校验通过后再落库（避免长事务阻塞）
    new_yes = row["q_yes"] + (shares if side == "yes" else 0)
    new_no = row["q_no"] + (shares if side == "no" else 0)
    new_p = price_yes(new_yes, new_no, row["b"])
    credits_delta = -delta_cost
    # 积分是整数：买入向上取整（宁可多扣 1 分），卖出向下取整（不超额返还）
    if credits_delta >= 0:
        credit_units = math.floor(credits_delta + 1e-9)
    else:
        credit_units = -math.ceil(-credits_delta - 1e-9)

    with db.get_conn() as conn:
        conn.execute(
            "UPDATE markets SET q_yes=?, q_no=?, volume=volume+? WHERE id=?",
            (new_yes, new_no, abs(shares), market_id),
        )
        conn.execute(
            "INSERT INTO trades(market_id, user_id, side, shares, cost, price_after, created_at) VALUES (?,?,?,?,?,?,?)",
            (market_id, user["id"], side, shares, delta_cost, new_p, db.now()),
        )
        if pos:
            yes_shares = pos["yes_shares"] + (shares if side == "yes" else 0)
            no_shares = pos["no_shares"] + (shares if side == "no" else 0)
            spent = pos["spent"] + max(0.0, delta_cost)
            realized = pos["realized"] + max(0.0, -delta_cost)
            conn.execute(
                "UPDATE positions SET yes_shares=?, no_shares=?, spent=?, realized=? WHERE user_id=? AND market_id=?",
                (yes_shares, no_shares, spent, realized, user["id"], market_id),
            )
        else:
            yes_shares = shares if side == "yes" else 0
            no_shares = shares if side == "no" else 0
            conn.execute(
                "INSERT INTO positions(user_id, market_id, yes_shares, no_shares, spent, realized) VALUES (?,?,?,?,?,?)",
                (user["id"], market_id, yes_shares, no_shares, max(0.0, delta_cost), max(0.0, -delta_cost)),
            )

    reason = "买入" if shares > 0 else "卖出"
    label = "YES" if side == "yes" else "NO"
    # 积分变动（虚拟）：买入扣分、卖出返还
    new_balance = auth.add_credits(
        user["id"],
        int(credit_units),
        f"{reason} {label} {abs(shares):.1f} 份（虚拟积分）",
        f"market:{market_id}",
    )
    return {
        "market_id": market_id,
        "side": side,
        "shares": round(shares, 2),
        "cost": round(delta_cost, 2),
        "price_after": round(new_p, 4),
        "balance": new_balance,
        "note": "虚拟积分仅用于研究，不可提现或兑换。",
    }


def portfolio(user_id: int) -> dict[str, Any]:
    with db.get_conn() as conn:
        rows = conn.execute(
            """SELECT p.*, m.question, m.status, m.outcome, m.q_yes, m.q_no, m.b, m.close_at
               FROM positions p JOIN markets m ON m.id=p.market_id WHERE p.user_id=? ORDER BY m.id DESC""",
            (user_id,),
        ).fetchall()
        user = conn.execute("SELECT credits FROM users WHERE id=?", (user_id,)).fetchone()
    items = []
    total_value = 0.0
    total_pnl = 0.0
    open_pnl = 0.0
    for row in rows:
        p = price_yes(row["q_yes"], row["q_no"], row["b"])
        # 已结算的持仓已按结果兑付，市值归零，只保留盈亏记录
        value = 0.0 if row["status"] == "resolved" else row["yes_shares"] * p + row["no_shares"] * (1 - p)
        pnl = value + row["realized"] - row["spent"]
        total_value += value
        total_pnl += pnl
        if row["status"] != "resolved":
            open_pnl += pnl
        items.append({
            "market_id": row["market_id"],
            "question": row["question"],
            "status": row["status"],
            "outcome": row["outcome"],
            "yes_shares": round(row["yes_shares"], 2),
            "no_shares": round(row["no_shares"], 2),
            "yes_price": round(p, 4),
            "value": round(value, 1),
            "spent": round(row["spent"], 1),
            "pnl": round(pnl, 1),
            "close_at": row["close_at"],
        })
    credits = int(user["credits"]) if user else 0
    return {
        "credits": credits,
        "position_value": round(total_value, 1),
        "total_assets": round(credits + total_value, 1),
        # total_pnl 含已结算兑付；open_pnl 只算仍在市场里的持仓
        "total_pnl": round(total_pnl, 1),
        "open_pnl": round(open_pnl, 1),
        "unrealized_pnl": round(open_pnl, 1),
        "items": items,
        "note": "总资产 = 积分余额 + 持仓按当前概率折算的市值；全部为虚拟积分。",
    }


def leaderboard(limit: int = 10) -> dict[str, Any]:
    """排行榜按虚拟积分总资产排序，只展示昵称，不展示邮箱。"""
    with db.get_conn() as conn:
        users = conn.execute("SELECT id, nickname, credits, plan FROM users WHERE status='active'").fetchall()
        markets = {r["id"]: r for r in conn.execute("SELECT * FROM markets").fetchall()}
        positions = conn.execute("SELECT * FROM positions").fetchall()
    values: dict[int, float] = {}
    for pos in positions:
        market = markets.get(pos["market_id"])
        if not market or market["status"] == "resolved":
            continue
        p = price_yes(market["q_yes"], market["q_no"], market["b"])
        values[pos["user_id"]] = values.get(pos["user_id"], 0.0) + pos["yes_shares"] * p + pos["no_shares"] * (1 - p)
    rows = []
    for u in users:
        total = u["credits"] + values.get(u["id"], 0.0)
        rows.append({"nickname": u["nickname"], "plan": u["plan"], "assets": round(total, 1)})
    rows.sort(key=lambda r: r["assets"], reverse=True)
    return {"items": rows[:limit], "note": "按虚拟积分总资产排序；不涉及任何真实收益。"}


def settle(market_id: int, outcome: str, source: str = "", by: str = "admin") -> dict[str, Any]:
    """结算：winning share 每份兑付 1 积分。预言机与管理员都走这里，只是 by 不同。"""
    from .auth import AuthError

    outcome = (outcome or "").upper()
    if outcome not in {"YES", "NO"}:
        raise AuthError("结算结果只能是 YES 或 NO")
    now_iso = _now().isoformat(timespec="seconds")
    with db.get_conn() as conn:
        row = _market_row(conn, market_id)
        if row["status"] == "resolved":
            raise AuthError("该市场已结算")
        # 还在交易窗口内不允许结算，避免用未公开的数据提前兑付
        if row["status"] == "open" and row["close_at"] > now_iso:
            raise AuthError("市场仍在交易中，需到截止时间后才能结算", 400)
        positions = conn.execute(
            "SELECT * FROM positions WHERE market_id=? AND (yes_shares>0 OR no_shares>0)", (market_id,)
        ).fetchall()
        conn.execute(
            "UPDATE markets SET status='resolved', outcome=?, resolved_at=?, resolution_source=?, resolved_by=? "
            "WHERE id=?",
            (outcome, db.now(), source or row["resolution_source"] or "官方公开数据", by, market_id),
        )
    paid = 0.0
    winners = 0
    for pos in positions:
        payout = pos["yes_shares"] if outcome == "YES" else pos["no_shares"]
        # 份额在结算后归零，兑付计入已实现盈亏：否则持仓市值会被重复计算
        with db.get_conn() as conn:
            conn.execute(
                "UPDATE positions SET yes_shares=0, no_shares=0, realized=realized+? WHERE user_id=? AND market_id=?",
                (max(0.0, payout), pos["user_id"], market_id),
            )
        if payout > 0:
            winners += 1
            paid += payout
            auth.add_credits(
                pos["user_id"], int(round(payout)),
                f"市场结算兑付 {outcome}（虚拟积分）", f"market:{market_id}",
            )
    return {"market_id": market_id, "outcome": outcome, "winners": winners, "paid": round(paid, 1)}


def pending_resolution() -> dict[str, Any]:
    """待结算市场：已截止但还没有官方结果，需要人工确认或等预言机取到数据。"""
    from . import oracle

    now_iso = _now().isoformat(timespec="seconds")
    with db.get_conn() as conn:
        # 只有「已到结算时间」的才需要人工处理；单纯已截止、还没到结算日的不算积压
        rows = conn.execute(
            """SELECT * FROM markets
               WHERE status='awaiting' OR (status='closed' AND resolve_at <= ?)
               ORDER BY resolve_at ASC""",
            (now_iso,),
        ).fetchall()
        items = []
        for row in rows:
            item = _decorate(row)
            item["holders"] = conn.execute(
                "SELECT COUNT(*) AS n FROM positions WHERE market_id=? AND (yes_shares>0 OR no_shares>0)",
                (row["id"],),
            ).fetchone()["n"]
            item["last_oracle_run"] = (oracle.runs(row["id"], 1) or [None])[0]
            items.append(item)
    return {
        "items": items,
        "count": len(items),
        "note": "结算必须依据公开官方数据；取不到数据时保持待结算，不做猜测性兑付。",
    }


def set_rule(market_id: int, rule: dict[str, Any] | str | None,
             admin_id: int | None = None, note: str = "") -> dict[str, Any]:
    """给市场挂/换结算规则。规则必须能被预言机解析，否则拒绝（避免挂上永远判不了的规则）。

    变更前后快照与操作者写进 rule_audit，和业务 UPDATE 共用事务：
    改了规则却没留审计的情况在代码层面就不可能发生。
    """
    from . import change_audit, oracle
    from .auth import AuthError

    if rule in (None, "", {}):
        with db.get_conn() as conn:
            row = _market_row(conn, market_id)
            before = row["rule_json"]
            conn.execute("UPDATE markets SET rule_json=NULL, resolve_note=NULL WHERE id=?", (market_id,))
            change_audit.record(conn, market_id, admin_id, "rule_remove", before, None, note)
        return {"ok": True, "market_id": market_id, "configured": False, "summary": "已移除结算规则"}

    try:
        parsed = oracle.parse_rule(rule)
    except Exception as exc:  # noqa: BLE001
        raise AuthError(f"结算规则不合法：{exc}") from exc

    payload = json.dumps(parsed, ensure_ascii=False)
    with db.get_conn() as conn:
        row = _market_row(conn, market_id)
        if row["status"] == "resolved":
            raise AuthError("已结算市场不能再改结算规则", 400)
        before = row["rule_json"]
        conn.execute("UPDATE markets SET rule_json=? WHERE id=?", (payload, market_id))
        change_audit.record(conn, market_id, admin_id, "rule_set", before, payload, note)
        updated = _market_row(conn, market_id)
    view = oracle.describe(updated)
    return {"ok": True, "market_id": market_id, "configured": view["configured"], "summary": view["summary"]}


def set_visibility(market_id: int, visibility: str, admin_id: int | None = None) -> dict[str, Any]:
    """市场上下线。下线只是对外隐藏，持仓、成交与结算记录都保留，随时可恢复。

    预测市场的口碑来自「结算历史可查」，所以不做物理删除，只做可见性开关。
    """
    from . import change_audit
    from .auth import AuthError

    value = (visibility or "").strip().lower()
    if value not in {"public", "hidden"}:
        raise AuthError("visibility 只能是 public 或 hidden")
    with db.get_conn() as conn:
        row = _market_row(conn, market_id)
        before = (row["visibility"] if "visibility" in row.keys() else "public") or "public"
        conn.execute("UPDATE markets SET visibility=? WHERE id=?", (value, market_id))
        change_audit.record(conn, market_id, admin_id, "visibility", before, value, "市场上线状态变更")
        row = _market_row(conn, market_id)
    return {
        "ok": True,
        "market_id": market_id,
        "visibility": value,
        "visibility_label": "公开" if value == "public" else "已下线",
        "market": _decorate(row),
    }


def lifecycle() -> dict[str, Any]:
    """推进市场生命周期，由调度器周期调用。

    1) 到 close_at 的市场：open → closed（停止交易）
    2) 到 resolve_at 的市场：有预言机结果则直接结算；否则 closed → awaiting（转人工）
    """
    from . import oracle

    now_iso = _now().isoformat(timespec="seconds")
    closed: list[int] = []
    candidates: list[Any] = []

    with db.get_conn() as conn:
        due = conn.execute("SELECT id, close_at FROM markets WHERE status='open'").fetchall()
        for row in due:
            if row["close_at"] <= now_iso:
                conn.execute("UPDATE markets SET status='closed' WHERE id=? AND status='open'", (row["id"],))
                closed.append(row["id"])
        candidates = conn.execute(
            "SELECT * FROM markets WHERE status IN ('open','closed','awaiting') AND resolve_at <= ?",
            (now_iso,),
        ).fetchall()

    settled: list[dict[str, Any]] = []
    awaiting: list[dict[str, Any]] = []
    for row in candidates:
        result = oracle.attempt(row)
        if result["status"] == "resolved" and result.get("outcome"):
            try:
                done = settle(row["id"], result["outcome"], result["evidence"], by="oracle")
                done["evidence"] = result["evidence"]
                settled.append(done)
                continue
            except Exception as exc:  # noqa: BLE001 - 结算失败转人工，不让调度器整体失败
                awaiting.append({"id": row["id"], "question": row["question"],
                                 "reason": f"自动结算失败：{exc}"})
                continue
        awaiting.append({
            "id": row["id"],
            "question": row["question"],
            "reason": result.get("evidence") or result.get("status"),
        })

    if awaiting:
        with db.get_conn() as conn:
            for item in awaiting:
                conn.execute(
                    "UPDATE markets SET status='awaiting', resolve_attempts=resolve_attempts+1, resolve_note=? "
                    "WHERE id=? AND status IN ('open','closed','awaiting')",
                    ((item["reason"] or "")[:400], item["id"]),
                )
    return {"closed": closed, "settled": settled, "awaiting": awaiting}


def counts_by_status(include_hidden: bool = False) -> dict[str, int]:
    """按状态计数。对外统计默认不含已下线市场，否则「已结算 N 个」里会混进看不到的样例。"""
    where = "" if include_hidden else " WHERE COALESCE(visibility,'public')='public'"
    with db.get_conn() as conn:
        rows = conn.execute(f"SELECT status, COUNT(*) AS n FROM markets{where} GROUP BY status").fetchall()
    counts = {label: 0 for label in STATUS_LABEL}
    for row in rows:
        counts[row["status"]] = row["n"]
    return counts


# ---------------------------------------------------------------- 演示市场

SEED_MARKETS = [
    ("tokyo-2027-3pct", "2027 年东京都 23 区二手公寓价格指数同比涨幅将超过 3%？",
     "以日本不动产研究所（LIFULL HOME'S / 不动产流通推进中心）公布的 2027 年年度同比数据为准。",
     "宏观", 500),
    ("fed-2027-two-cuts", "美联储在 2027 年内将至少降息两次？",
     "以 FOMC 决议公告为准，降息一次按 25bp 计。",
     "宏观", 450),
    ("cn-tier1-volume-positive", "2027 年上半年中国一线城市二手房成交量同比将转正？",
     "以国家统计局 70 城数据与重点城市住建部门成交量口径为准。",
     "政策", 450),
    ("dubai-rent-2027", "2027 年迪拜住宅租金指数同比将上涨超过 5%？",
     "以 Dubai Land Department / RERA 租金指数年度数据为准。",
     "城市", 400),
    ("sg-cooling-relax", "2027 年底前新加坡将放松至少一项住宅降温措施？",
     "以新加坡金管局（MAS）或市区重建局（URA）公告为准。",
     "政策", 350),
]


def seed_demo_markets() -> None:
    with db.get_conn() as conn:
        if conn.execute("SELECT COUNT(*) AS n FROM markets").fetchone()["n"]:
            return
        base = _now()
        for slug, question, desc, category, b in SEED_MARKETS:
            conn.execute(
                """INSERT INTO markets(slug, question, description, category, close_at, resolve_at, status,
                                       b, q_yes, q_no, volume, resolution_source, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    slug, question, desc, category,
                    (base + timedelta(days=120)).isoformat(timespec="seconds"),
                    (base + timedelta(days=200)).isoformat(timespec="seconds"),
                    "open", float(b), 0.0, 0.0, 0.0,
                    "以官方年度统计或监管公告为准；本市场为研究性示例。",
                    db.now(),
                ),
            )


# 带「可复算结算规则」的市场：规则写明数据源、观测时点、变换与阈值，
# 到结算时间由预言机读公开数据判定，能自动结算且任何人可独立复算。
RULE_MARKETS: list[dict[str, Any]] = [
    {
        "slug": "fred-cpi-2026-10",
        "question": "2026 年 10 月美国 CPI 同比是否高于 3.0%？（复盘样例，默认下线）",
        "description": (
            "复盘标定用途：数据（FRED CPIAUCSL）已发布，市场到期后由预言机直接读取并结算，"
            "用来验证「规则 → 公开数据 → 自动判定 → 兑付」整条链路是否真的跑得通。"
            "这是内部样例，默认 visibility=hidden，不对外展示；结算记录保留可查。"
        ),
        "category": "复盘",
        "visibility": "hidden",
        "offset_close": -2,
        "offset_resolve": -1,
        "resolution_source": "FRED CPIAUCSL（美国劳工统计局 CPI-U，经季节调整），同比口径",
        "rule": {
            "provider": "fred",
            "series": "CPIAUCSL",
            "label": "美国 CPI-U（季调）同比",
            "as_of": "2026-10-31",
            "transform": "yoy",
            "op": ">",
            "threshold": 3.0,
            "unit": "%",
            "max_lag_days": 45,
        },
    },
    {
        "slug": "fred-mortgage-2027-01",
        "question": "到 2027 年 1 月底，美国 30 年期固定房贷利率是否已低于 6.5%？",
        "description": (
            "以 Freddie Mac 每周公布的 30 年期固定利率房贷平均利率为准（FRED: MORTGAGE30US）。"
            "取 2027-01-29 及之前最后一次观测值判定。"
        ),
        "category": "房贷利率",
        "offset_close": 51,
        "offset_resolve": 52,
        "resolution_source": "FRED MORTGAGE30US（Freddie Mac PMMS 周度数据）",
        "rule": {
            "provider": "fred",
            "series": "MORTGAGE30US",
            "label": "美国 30 年期固定房贷利率（Freddie Mac PMMS）",
            "as_of": "2027-01-29",
            "transform": "last",
            "op": "<",
            "threshold": 6.5,
            "unit": "%",
            "max_lag_days": 14,
        },
    },
    {
        "slug": "fred-caseshiller-2027-02",
        "question": "美国 Case-Shiller 全国房价指数同比，在 2027 年 2 月底是否低于 3%？",
        "description": (
            "以 S&P CoreLogic Case-Shiller 美国全国房价指数（FRED: CSUSHPINSA）同比为准，"
            "取 2027-02-28 及之前最后一次观测。这是判断海外房产周期最常用的公开指标之一。"
        ),
        "category": "房价指数",
        "offset_close": 79,
        "offset_resolve": 81,
        "resolution_source": "FRED CSUSHPINSA（S&P CoreLogic Case-Shiller 全国房价指数）",
        "rule": {
            "provider": "fred",
            "series": "CSUSHPINSA",
            "label": "Case-Shiller 美国全国房价指数同比",
            "as_of": "2027-02-28",
            "transform": "yoy",
            "op": "<",
            "threshold": 3.0,
            "unit": "%",
            "max_lag_days": 75,
        },
    },
    {
        "slug": "fred-fedfunds-2027-03",
        "question": "到 2027 年 3 月底，美联储联邦基金目标利率上限是否已降至 3.75% 及以下？",
        "description": (
            "以 FRED DFEDTARU（联邦基金目标利率区间上限）为准，取 2027-03-31 及之前最后一次观测。"
            "当前上限为 4.00%，因此该市场等价于「2027 年一季度前至少再降息一次」。"
        ),
        "category": "货币政策",
        "offset_close": 108,
        "offset_resolve": 112,
        "resolution_source": "FRED DFEDTARU（FOMC 联邦基金目标利率上限）",
        "rule": {
            "provider": "fred",
            "series": "DFEDTARU",
            "label": "美联储联邦基金目标利率上限",
            "as_of": "2027-03-31",
            "transform": "last",
            "op": "<=",
            "threshold": 3.75,
            "unit": "%",
            "max_lag_days": 14,
        },
    },
]


def seed_rule_markets() -> None:
    """按 slug 幂等补齐带规则的市场。已有同 slug 的只补规则，不改用户可交易字段。

    spec 里的 visibility=hidden 表示「内部样例，默认不对外」，重启时也会重申一次，
    避免手工改回 public 后被误当成在售市场。
    """
    base = _now()
    with db.get_conn() as conn:
        for spec in RULE_MARKETS:
            rule_json = json.dumps(spec["rule"], ensure_ascii=False)
            visibility = spec.get("visibility", "public")
            row = conn.execute("SELECT id FROM markets WHERE slug=?", (spec["slug"],)).fetchone()
            if row:
                conn.execute(
                    "UPDATE markets SET rule_json=?, resolution_source=?, visibility=? "
                    "WHERE id=? AND (rule_json IS NULL OR rule_json='' OR visibility != ?)",
                    (rule_json, spec["resolution_source"], visibility, row["id"], visibility),
                )
                continue
            conn.execute(
                """INSERT INTO markets(slug, question, description, category, close_at, resolve_at, status,
                                       b, q_yes, q_no, volume, resolution_source, created_at, rule_json, visibility)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    spec["slug"], spec["question"], spec["description"], spec["category"],
                    (base + timedelta(days=spec["offset_close"])).isoformat(timespec="seconds"),
                    (base + timedelta(days=spec["offset_resolve"])).isoformat(timespec="seconds"),
                    "open", 450.0, 0.0, 0.0, 0.0,
                    spec["resolution_source"], db.now(), rule_json, visibility,
                ),
            )


def market_stats(include_hidden: bool = False) -> dict[str, Any]:
    """对外统计：已下线样例不计入，避免「已结算」数字里混着看不到的市场。"""
    where = "" if include_hidden else " WHERE COALESCE(m.visibility,'public')='public'"
    with db.get_conn() as conn:
        open_n = conn.execute(
            f"SELECT COUNT(*) AS n FROM markets m{where} AND m.status='open'" if where
            else "SELECT COUNT(*) AS n FROM markets m WHERE m.status='open'"
        ).fetchone()["n"]
        resolved_n = conn.execute(
            f"SELECT COUNT(*) AS n FROM markets m{where} AND m.status='resolved'" if where
            else "SELECT COUNT(*) AS n FROM markets m WHERE m.status='resolved'"
        ).fetchone()["n"]
        trades = conn.execute("SELECT COUNT(*) AS n FROM trades").fetchone()["n"]
        volume = conn.execute("SELECT COALESCE(SUM(volume),0) AS v FROM markets").fetchone()["v"]
    return {"open": open_n, "resolved": resolved_n, "trades": trades, "volume": round(volume, 1)}
