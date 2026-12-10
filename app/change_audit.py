"""结算规则与市场上线状态的变更留痕。

判定结果记在 oracle_runs（「结果从哪来」），这里记的是「谁改了规则」
（rule_json / visibility 的前后快照）。两者合起来才能回答：
某个结算结果是由谁在什么时候定下的口径判出来的。
"""
from __future__ import annotations

import json
from typing import Any

from . import db


def _text(value: Any) -> str | None:
    if value in (None, ""):
        return None
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return str(value)


def record(conn: Any, market_id: int, admin_id: int | None, action: str,
           before: Any, after: Any, note: str = "") -> None:
    """与业务 UPDATE 共用同一个连接，保证「改了就一定有记录」。"""
    conn.execute(
        "INSERT INTO rule_audit(market_id, admin_id, action, before_json, after_json, note, created_at) "
        "VALUES (?,?,?,?,?,?,?)",
        (market_id, int(admin_id or 0), action, _text(before), _text(after), (note or "")[:200], db.now()),
    )


def history(market_id: int, limit: int = 10) -> list[dict[str, Any]]:
    with db.get_conn() as conn:
        rows = conn.execute(
            """SELECT a.id, a.market_id, a.admin_id, a.action, a.before_json, a.after_json,
                      a.note, a.created_at, u.nickname
               FROM rule_audit a LEFT JOIN users u ON u.id=a.admin_id
               WHERE a.market_id=? ORDER BY a.id DESC LIMIT ?""",
            (market_id, max(1, min(50, int(limit)))),
        ).fetchall()
    return [
        {
            "id": r["id"],
            "market_id": r["market_id"],
            "admin": r["nickname"] or ("系统" if not r["admin_id"] else f"管理员#{r['admin_id']}"),
            "action": r["action"],
            "before": r["before_json"],
            "after": r["after_json"],
            "note": r["note"],
            "created_at": r["created_at"],
        }
        for r in rows
    ]


def export(limit: int = 200) -> list[dict[str, Any]]:
    with db.get_conn() as conn:
        rows = conn.execute(
            """SELECT a.*, u.nickname FROM rule_audit a LEFT JOIN users u ON u.id=a.admin_id
               ORDER BY a.id DESC LIMIT ?""",
            (max(1, min(1000, int(limit))),),
        ).fetchall()
    return [
        {
            "id": r["id"], "market_id": r["market_id"], "admin": r["nickname"] or "系统",
            "action": r["action"], "before": r["before_json"], "after": r["after_json"],
            "note": r["note"], "created_at": r["created_at"],
        }
        for r in rows
    ]
