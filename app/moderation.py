"""审核后台：处理送审内容、举报队列与操作审计。

设计原则
- 审核只改变内容可见性（visible / removed / review），不删除原始文本，便于申诉与追溯；
- 每个动作都写入 moderation_log，记录管理员、目标、动作与备注；
- 管理员看不到明文密码、明文 IP，也拿不到他人隐私开关以外的信息；
- 审核结论对作者可见（前端在帖子上显示状态），不做静默处理。
"""
from __future__ import annotations

import json
from typing import Any

from . import db

ACTIONS = {"approve", "remove", "restore"}
TARGET_TABLE = {"post": "posts", "comment": "post_comments"}


def _log(conn: Any, admin_id: int, target_type: str, target_id: int, action: str, note: str) -> None:
    conn.execute(
        "INSERT INTO moderation_log(admin_id, target_type, target_id, action, note, created_at) VALUES (?,?,?,?,?,?)",
        (admin_id, target_type, target_id, action, (note or "")[:200], db.now()),
    )


def _post_preview(conn: Any, post_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT id, title, body, channel, city, status, user_id, anonymous, created_at FROM posts WHERE id=?",
        (post_id,),
    ).fetchone()
    if not row:
        return None
    return {
        "id": row["id"],
        "title": row["title"],
        "body": row["body"],
        "channel": row["channel"],
        "city": row["city"],
        "status": row["status"],
        "anonymous": bool(row["anonymous"]),
        "author_id": None if row["anonymous"] else row["user_id"],
        "created_at": row["created_at"],
    }


def _comment_preview(conn: Any, comment_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        """SELECT c.id, c.post_id, c.body, c.status, c.user_id, c.anonymous, c.created_at, p.title
           FROM post_comments c LEFT JOIN posts p ON p.id=c.post_id WHERE c.id=?""",
        (comment_id,),
    ).fetchone()
    if not row:
        return None
    return {
        "id": row["id"],
        "post_id": row["post_id"],
        "post_title": row["title"],
        "body": row["body"],
        "status": row["status"],
        "anonymous": bool(row["anonymous"]),
        "author_id": None if row["anonymous"] else row["user_id"],
        "created_at": row["created_at"],
    }


def queue(limit: int = 20, offset: int = 0) -> dict[str, Any]:
    """待处理队列：送审帖子、送审评论、未处理举报，按时间统一倒序分页。

    分页而不是一次全给：审核台是唯一会出现「几百条」的界面，
    一次性渲染几百条 HTML 会明显卡顿，也没法稳定地做批量操作。
    """
    limit = max(1, min(100, int(limit)))
    offset = max(0, int(offset))

    with db.get_conn() as conn:
        total = {
            "posts": conn.execute("SELECT COUNT(*) AS n FROM posts WHERE status='review'").fetchone()["n"],
            "comments": conn.execute("SELECT COUNT(*) AS n FROM post_comments WHERE status='review'").fetchone()["n"],
            "reports": conn.execute("SELECT COUNT(*) AS n FROM reports WHERE status='open'").fetchone()["n"],
        }
        total["total"] = total["posts"] + total["comments"] + total["reports"]

        page_rows = conn.execute(
            """
            SELECT 'post' AS kind, id, created_at FROM posts WHERE status='review'
            UNION ALL
            SELECT 'comment' AS kind, id, created_at FROM post_comments WHERE status='review'
            UNION ALL
            SELECT 'report' AS kind, id, created_at FROM reports WHERE status='open'
            ORDER BY created_at DESC, kind ASC, id DESC
            LIMIT ? OFFSET ?
            """,
            (limit, offset),
        ).fetchall()

        items: list[dict[str, Any]] = []
        for row in page_rows:
            if row["kind"] == "post":
                target = _post_preview(conn, row["id"])
                if not target:
                    continue
                items.append({"kind": "post", "id": row["id"], "target_type": "post",
                              "target_id": row["id"], "created_at": row["created_at"], **target})
            elif row["kind"] == "comment":
                target = _comment_preview(conn, row["id"])
                if not target:
                    continue
                items.append({"kind": "comment", "id": row["id"], "target_type": "comment",
                              "target_id": row["id"], "created_at": row["created_at"], **target})
            else:
                rep = conn.execute("SELECT * FROM reports WHERE id=?", (row["id"],)).fetchone()
                if not rep:
                    continue
                target = (
                    _post_preview(conn, rep["target_id"])
                    if rep["target_type"] == "post"
                    else _comment_preview(conn, rep["target_id"])
                )
                items.append({
                    "kind": "report",
                    "id": rep["id"],
                    "target_type": "report",
                    "target_id": rep["id"],
                    "report_target_type": rep["target_type"],
                    "report_target_id": rep["target_id"],
                    "reason": rep["reason"],
                    "created_at": rep["created_at"],
                    # 举报人不暴露给其他用户；管理员只看到编号，用于去重
                    "reporter": f"用户#{rep['reporter_id']}",
                    "target": target,
                    "target_status": (target or {}).get("status", "已删除"),
                })

    loaded = offset + len(items)
    return {
        "items": items,
        # 兼容旧字段：当前页内按类型分组
        "posts": [i for i in items if i["kind"] == "post"],
        "comments": [i for i in items if i["kind"] == "comment"],
        "reports": [i for i in items if i["kind"] == "report"],
        "counts": total,
        "page": {
            "limit": limit,
            "offset": offset,
            "loaded": loaded,
            "returned": len(items),
            "total": total["total"],
            "has_more": loaded < total["total"],
        },
        "note": "送审内容仅作者本人与管理员可见；审核动作全部写入审计日志。",
    }


def _close_reports(conn: Any, target_type: str, target_id: int, status: str) -> int:
    cur = conn.execute(
        "UPDATE reports SET status=? WHERE target_type=? AND target_id=? AND status='open'",
        (status, target_type, target_id),
    )
    return cur.rowcount or 0


def review(admin_id: int, target_type: str, target_id: int, action: str, note: str = "") -> dict[str, Any]:
    """审核单个目标。approve=放行，remove=下架，restore=恢复。"""
    from .auth import AuthError

    target_type = (target_type or "").lower()
    action = (action or "").lower()
    if target_type not in TARGET_TABLE:
        raise AuthError("审核对象只能是 post 或 comment")
    if action not in ACTIONS:
        raise AuthError("审核动作只能是 approve / remove / restore")

    table = TARGET_TABLE[target_type]
    new_status = {"approve": "visible", "restore": "visible", "remove": "removed"}[action]
    with db.get_conn() as conn:
        row = conn.execute(f"SELECT id, status FROM {table} WHERE id=?", (target_id,)).fetchone()
        if not row:
            raise AuthError("内容不存在或已删除", 404)
        before = row["status"]
        conn.execute(f"UPDATE {table} SET status=? WHERE id=?", (new_status, target_id))
        closed = 0
        if action == "remove":
            closed = _close_reports(conn, target_type, target_id, "actioned")
        elif action in {"approve", "restore"}:
            closed = _close_reports(conn, target_type, target_id, "dismissed")
        _log(conn, admin_id, target_type, target_id, action, note)
    return {
        "ok": True,
        "target_type": target_type,
        "target_id": target_id,
        "before": before,
        "status": new_status,
        "reports_closed": closed,
        "note": "已记录审核日志；下架内容对普通用户不可见，作者会看到状态说明。",
    }


def resolve_report(admin_id: int, report_id: int, action: str, note: str = "") -> dict[str, Any]:
    """处理举报单：dismiss=驳回举报，remove=采纳并下架被举报内容。"""
    from .auth import AuthError

    action = (action or "").lower()
    if action not in {"dismiss", "remove"}:
        raise AuthError("举报处理只能是 dismiss 或 remove")
    with db.get_conn() as conn:
        row = conn.execute("SELECT * FROM reports WHERE id=?", (report_id,)).fetchone()
        if not row:
            raise AuthError("举报不存在", 404)
        if row["status"] != "open":
            raise AuthError("该举报已处理")
        target_type = row["target_type"]
        target_id = row["target_id"]
    result: dict[str, Any] = {"ok": True, "report_id": report_id, "action": action}
    if action == "remove":
        removed = review(admin_id, target_type, target_id, "remove", note or "举报采纳")
        result["removed"] = removed
        with db.get_conn() as conn:
            _log(conn, admin_id, "report", report_id, "remove_target", note)
    else:
        with db.get_conn() as conn:
            conn.execute("UPDATE reports SET status='dismissed' WHERE id=?", (report_id,))
            _log(conn, admin_id, "report", report_id, "dismiss", note)
    return result


def batch(admin_id: int, items: list[dict[str, Any]], note: str = "") -> dict[str, Any]:
    """批量审核：一次处理多条，逐条返回结果，单条失败不影响其它条目。

    items 支持两类对象：
      {"target_type": "post"|"comment", "target_id": 12, "action": "approve"|"remove"|"restore"}
      {"target_type": "report", "target_id": 5, "action": "dismiss"|"remove"}
    批量操作最容易出错的地方是「一条失败整批回滚」——审核员会以为全都处理了。
    所以这里不做整体事务，而是逐条执行、逐条记账，把失败原因明确返回。
    """
    from .auth import AuthError

    if not isinstance(items, list) or not items:
        raise AuthError("批量操作至少需要一条目标")
    if len(items) > 100:
        raise AuthError("单次批量上限 100 条，请分批处理")

    results: list[dict[str, Any]] = []
    ok = 0
    failed = 0
    for raw in items:
        if not isinstance(raw, dict):
            results.append({"ok": False, "error": "条目格式错误"})
            failed += 1
            continue
        target_type = str(raw.get("target_type", "")).strip().lower()
        target_id = raw.get("target_id")
        action = str(raw.get("action", "")).strip().lower()
        try:
            target_id = int(target_id)
        except (TypeError, ValueError):
            results.append({"ok": False, "error": f"target_id 非法：{target_id!r}"})
            failed += 1
            continue

        try:
            if target_type == "report":
                # 举报没有「通过」语义：批量通过 = 驳回举报（内容保留）
                report_action = "dismiss" if action in {"approve", "restore"} else action
                done = resolve_report(admin_id, target_id, report_action, note or "批量审核")
                results.append({"ok": True, "target_type": target_type, "target_id": target_id,
                                "action": report_action})
                ok += 1
            elif target_type in {"post", "comment"}:
                done = review(admin_id, target_type, target_id, action, note or "批量审核")
                results.append({
                    "ok": True, "target_type": target_type, "target_id": target_id,
                    "action": action, "before": done["before"], "status": done["status"],
                    "reports_closed": done["reports_closed"],
                })
                ok += 1
            else:
                raise AuthError("target_type 只能是 post / comment / report")
        except AuthError as exc:
            results.append({"ok": False, "target_type": target_type, "target_id": target_id,
                            "action": action, "error": str(exc)})
            failed += 1
        except Exception as exc:  # noqa: BLE001 - 单条异常不能让整批中断
            results.append({"ok": False, "target_type": target_type, "target_id": target_id,
                            "action": action, "error": f"内部错误：{exc}"})
            failed += 1

    return {
        "ok": failed == 0,
        "requested": len(items),
        "succeeded": ok,
        "failed": failed,
        "results": results,
        "counts": stats(),
        "note": "逐条执行、逐条记账；失败条目已列出原因，可单独重试。",
    }


def stats() -> dict[str, Any]:
    with db.get_conn() as conn:
        pending_posts = conn.execute("SELECT COUNT(*) AS n FROM posts WHERE status='review'").fetchone()["n"]
        pending_comments = conn.execute("SELECT COUNT(*) AS n FROM post_comments WHERE status='review'").fetchone()["n"]
        open_reports = conn.execute("SELECT COUNT(*) AS n FROM reports WHERE status='open'").fetchone()["n"]
        removed = conn.execute("SELECT COUNT(*) AS n FROM posts WHERE status='removed'").fetchone()["n"]
        actions = conn.execute("SELECT COUNT(*) AS n FROM moderation_log").fetchone()["n"]
    return {
        "pending": pending_posts + pending_comments + open_reports,
        "pending_posts": pending_posts,
        "pending_comments": pending_comments,
        "open_reports": open_reports,
        "removed_posts": removed,
        "actions": actions,
    }


def recent_log(limit: int = 20) -> list[dict[str, Any]]:
    with db.get_conn() as conn:
        rows = conn.execute(
            """SELECT m.id, m.target_type, m.target_id, m.action, m.note, m.created_at, u.nickname
               FROM moderation_log m LEFT JOIN users u ON u.id=m.admin_id
               ORDER BY m.id DESC LIMIT ?""",
            (limit,),
        ).fetchall()
    return [
        {
            "id": r["id"],
            "target_type": r["target_type"],
            "target_id": r["target_id"],
            "action": r["action"],
            "note": r["note"],
            "admin": r["nickname"] or "管理员",
            "created_at": r["created_at"],
        }
        for r in rows
    ]


def export_audit(limit: int = 200) -> dict[str, Any]:
    """审核审计导出（JSON），供合规留档。"""
    return {
        "exported_at": db.now(),
        "stats": stats(),
        "logs": recent_log(limit),
        "note": "仅包含审核动作与目标编号，不含用户隐私字段。",
    }
