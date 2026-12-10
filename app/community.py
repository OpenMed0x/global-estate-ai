"""投资者广场：发帖、评论、点赞、举报与基础内容治理。

治理策略（可解释、可扩展）
- 硬拦截：手机号 / 微信号 / QQ / 拉群 / 私聊引流 / 外链二维码 —— 直接拒绝并给出原因。
- 送审：承诺收益、保本、内幕消息、首付贷、代持等高风险话术 —— 先置为 review，仅作者可见。
- 举报：任何用户可举报，累计 3 次自动转 review，管理员可下架。
- 每条帖子默认附免责声明，明确「个人观点，不构成投资建议」。
"""
from __future__ import annotations

import json
import re
from typing import Any

from . import db

CHANNELS = ["综合", "城市", "政策", "数据", "避坑", "新手"]

DISCLAIMER = "以上为个人观点，不构成投资建议。"

# 状态说明：让作者知道自己的内容发生了什么，而不是静默消失
STATUS_NOTE = {
    "visible": "",
    "review": "内容包含高风险表述，正在人工审核；审核通过后其他人才能看到。",
    "removed": "内容已被管理员下架。如认为处理有误，可在账户页导出数据后申诉。",
}

# 联系方式 / 引流：直接拒绝
BLOCK_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"(1[3-9]\d{9})"), "手机号"),
    (re.compile(r"(?i)(微信|weixin|wechat|vx|wx|v信|企微)\s*[:：]?\s*[\w\-]{4,}"), "微信号"),
    (re.compile(r"(?i)\bqq\s*[:：]?\s*\d{5,12}"), "QQ 号"),
    (re.compile(r"(?i)(加群|拉群|进群|私聊|私信我|扫码|二维码|whatsapp|telegram|tg\s*[:：])"), "引流方式"),
    (re.compile(r"https?://|www\.", re.I), "外部链接"),
]

# 高风险话术：送审，不直接封
REVIEW_WORDS = ["稳赚", "保本", "包赚", "翻倍", "零风险", "内幕", "包租", "返佣", "首付贷", "代持", "炒房团", "保证收益"]

MAX_TITLE = 80
MAX_BODY = 4000
MAX_COMMENT = 800


def _moderate(text: str) -> tuple[str, str]:
    """返回 (状态, 原因)。状态：visible / review。"""
    for pattern, label in BLOCK_PATTERNS:
        if pattern.search(text):
            from .auth import AuthError

            raise AuthError(f"内容包含{label}信息，广场不允许发布联系方式或引流内容，请修改后再发")
    for word in REVIEW_WORDS:
        if word in text:
            return "review", f"包含高风险表述「{word}」，已转入审核（仅你本人可见）"
    return "visible", ""


def _author(conn: Any, user_id: int, anonymous: int) -> dict[str, Any]:
    if anonymous:
        return {"nickname": "匿名投资者", "user_id": None}
    row = conn.execute("SELECT nickname, plan, privacy_json FROM users WHERE id=?", (user_id,)).fetchone()
    if not row:
        return {"nickname": "已注销用户", "user_id": None}
    privacy = json.loads(row["privacy_json"] or "{}")
    if not privacy.get("allow_profile", True):
        return {"nickname": "已隐藏用户", "user_id": None}
    return {"nickname": row["nickname"], "user_id": user_id, "plan": row["plan"]}


def create_post(
    user_id: int,
    title: str,
    body: str,
    channel: str = "综合",
    city: str = "",
    tags: str = "",
    anonymous: bool = False,
) -> dict[str, Any]:
    from .auth import AuthError

    title = (title or "").strip()
    body = (body or "").strip()
    if len(title) < 4:
        raise AuthError("标题至少 4 个字")
    if len(title) > MAX_TITLE:
        raise AuthError(f"标题不超过 {MAX_TITLE} 字")
    if len(body) < 10:
        raise AuthError("正文至少 10 个字，讲清你的城市、预算和关注点更有帮助")
    if len(body) > MAX_BODY:
        raise AuthError(f"正文不超过 {MAX_BODY} 字")
    if channel not in CHANNELS:
        channel = "综合"
    status, reason = _moderate(title + "\n" + body)
    tag_list = [t.strip().lstrip("#") for t in re.split(r"[,，\s]+", tags or "") if t.strip()][:5]

    with db.get_conn() as conn:
        cur = conn.execute(
            """INSERT INTO posts(user_id, anonymous, channel, title, body, city, tags, status, created_at)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (user_id, 1 if anonymous else 0, channel, title, body, (city or "").strip()[:40], ",".join(tag_list), status, db.now()),
        )
        post_id = cur.lastrowid
    return {"id": post_id, "status": status, "moderation": reason, "disclaimer": DISCLAIMER}


def list_posts(
    channel: str | None = None,
    sort: str = "hot",
    viewer_id: int | None = None,
    limit: int = 20,
    offset: int = 0,
    author_id: int | None = None,
) -> dict[str, Any]:
    # 作者自己的送审稿与已下架内容留在列表里，并标注状态，便于申诉与追溯
    where = ["(status='visible' OR ((status='review' OR status='removed') AND user_id=?))"]
    params: list[Any] = [viewer_id or -1]
    if channel and channel in CHANNELS:
        where.append("channel=?")
        params.append(channel)
    if author_id:
        where.append("user_id=?")
        params.append(author_id)
    sql = f"SELECT * FROM posts WHERE {' AND '.join(where)} ORDER BY id DESC LIMIT 300"
    with db.get_conn() as conn:
        rows = conn.execute(sql, params).fetchall()
        liked = set()
        if viewer_id:
            liked = {
                r["post_id"]
                for r in conn.execute("SELECT post_id FROM post_likes WHERE user_id=?", (viewer_id,)).fetchall()
            }
        items = []
        for row in rows:
            author = _author(conn, row["user_id"], row["anonymous"])
            items.append({
                "id": row["id"],
                "title": row["title"],
                "excerpt": row["body"][:140] + ("…" if len(row["body"]) > 140 else ""),
                "channel": row["channel"],
                "city": row["city"],
                "tags": [t for t in (row["tags"] or "").split(",") if t],
                "author": author["nickname"],
                "author_plan": author.get("plan", "free"),
                "is_mine": viewer_id == row["user_id"],
                "anonymous": bool(row["anonymous"]),
                "status": row["status"],
                "likes": row["like_count"],
                "comments": row["comment_count"],
                "liked": row["id"] in liked,
                "created_at": row["created_at"],
            })

    def hot_score(item: dict[str, Any]) -> float:
        from datetime import datetime, timezone

        try:
            created = datetime.fromisoformat(item["created_at"])
            hours = max(0.5, (datetime.now(timezone.utc) - created).total_seconds() / 3600)
        except Exception:
            hours = 48
        return (item["likes"] * 2 + item["comments"] * 3 + 1) / (hours + 2) ** 0.8

    if sort == "hot":
        items.sort(key=hot_score, reverse=True)
    else:
        items.sort(key=lambda x: x["created_at"], reverse=True)
    total = len(items)
    return {
        "total": total,
        "channels": CHANNELS,
        "items": items[offset: offset + limit],
        "disclaimer": DISCLAIMER,
    }


def get_post(post_id: int, viewer_id: int | None = None) -> dict[str, Any]:
    from .auth import AuthError

    with db.get_conn() as conn:
        row = conn.execute("SELECT * FROM posts WHERE id=?", (post_id,)).fetchone()
        if not row:
            raise AuthError("帖子不存在或已删除", 404)
        # 下架内容只有作者本人能看到状态与正文，其他人一律 404
        if row["status"] == "removed" and row["user_id"] != viewer_id:
            raise AuthError("帖子已被下架", 404)
        if row["status"] == "review" and row["user_id"] != viewer_id:
            raise AuthError("帖子正在审核中", 403)
        author = _author(conn, row["user_id"], row["anonymous"])
        comments = conn.execute(
            "SELECT id, user_id, anonymous, body, status, created_at FROM post_comments WHERE post_id=? AND status='visible' ORDER BY id",
            (post_id,),
        ).fetchall()
        liked = bool(
            viewer_id
            and conn.execute("SELECT 1 FROM post_likes WHERE post_id=? AND user_id=?", (post_id, viewer_id)).fetchone()
        )
        comment_items = []
        for c in comments:
            ca = _author(conn, c["user_id"], c["anonymous"])
            comment_items.append({
                "id": c["id"],
                "author": ca["nickname"],
                "is_mine": viewer_id == c["user_id"],
                "body": c["body"],
                "created_at": c["created_at"],
            })
    return {
        "id": row["id"],
        "title": row["title"],
        "body": row["body"],
        "channel": row["channel"],
        "city": row["city"],
        "tags": [t for t in (row["tags"] or "").split(",") if t],
        "author": author["nickname"],
        "author_plan": author.get("plan", "free"),
        "is_mine": viewer_id == row["user_id"],
        "status": row["status"],
        "status_note": STATUS_NOTE.get(row["status"], ""),
        "likes": row["like_count"],
        "liked": liked,
        "comments": comment_items,
        "created_at": row["created_at"],
        "disclaimer": DISCLAIMER,
    }


def add_comment(post_id: int, user_id: int, body: str, anonymous: bool = False) -> dict[str, Any]:
    from .auth import AuthError

    body = (body or "").strip()
    if len(body) < 2:
        raise AuthError("评论太短")
    if len(body) > MAX_COMMENT:
        raise AuthError(f"评论不超过 {MAX_COMMENT} 字")
    status, reason = _moderate(body)
    with db.get_conn() as conn:
        post = conn.execute("SELECT id, status FROM posts WHERE id=?", (post_id,)).fetchone()
        if not post or post["status"] == "removed":
            raise AuthError("帖子不存在或已删除", 404)
        cur = conn.execute(
            "INSERT INTO post_comments(post_id, user_id, anonymous, body, status, created_at) VALUES (?,?,?,?,?,?)",
            (post_id, user_id, 1 if anonymous else 0, body, status, db.now()),
        )
        conn.execute("UPDATE posts SET comment_count=comment_count+1 WHERE id=?", (post_id,))
    return {"id": cur.lastrowid, "status": status, "moderation": reason}


def toggle_like(post_id: int, user_id: int) -> dict[str, Any]:
    from .auth import AuthError

    with db.get_conn() as conn:
        post = conn.execute("SELECT id FROM posts WHERE id=?", (post_id,)).fetchone()
        if not post:
            raise AuthError("帖子不存在", 404)
        exist = conn.execute("SELECT 1 FROM post_likes WHERE post_id=? AND user_id=?", (post_id, user_id)).fetchone()
        if exist:
            conn.execute("DELETE FROM post_likes WHERE post_id=? AND user_id=?", (post_id, user_id))
            conn.execute("UPDATE posts SET like_count=MAX(0, like_count-1) WHERE id=?", (post_id,))
            liked = False
        else:
            conn.execute("INSERT INTO post_likes(post_id, user_id, created_at) VALUES (?,?,?)", (post_id, user_id, db.now()))
            conn.execute("UPDATE posts SET like_count=like_count+1 WHERE id=?", (post_id,))
            liked = True
        count = conn.execute("SELECT like_count FROM posts WHERE id=?", (post_id,)).fetchone()["like_count"]
    return {"liked": liked, "likes": count}


def report(target_type: str, target_id: int, reporter_id: int, reason: str) -> dict[str, Any]:
    from .auth import AuthError

    if target_type not in {"post", "comment"}:
        raise AuthError("无效的举报对象")
    reason = (reason or "").strip()[:200] or "未填写原因"
    with db.get_conn() as conn:
        conn.execute(
            "INSERT INTO reports(target_type, target_id, reporter_id, reason, status, created_at) VALUES (?,?,?,?,?,?)",
            (target_type, target_id, reporter_id, reason, "open", db.now()),
        )
        count = conn.execute(
            "SELECT COUNT(*) AS n FROM reports WHERE target_type=? AND target_id=? AND status='open'",
            (target_type, target_id),
        ).fetchone()["n"]
        if count >= 3:
            table = "posts" if target_type == "post" else "post_comments"
            conn.execute(f"UPDATE {table} SET status='review' WHERE id=?", (target_id,))
    return {"ok": True, "open_reports": count, "note": "我们会在审核后处理；累计 3 次举报自动转人工审核。"}


def plaza_stats() -> dict[str, Any]:
    with db.get_conn() as conn:
        posts = conn.execute("SELECT COUNT(*) AS n FROM posts WHERE status='visible'").fetchone()["n"]
        comments = conn.execute("SELECT COUNT(*) AS n FROM post_comments WHERE status='visible'").fetchone()["n"]
        users = conn.execute("SELECT COUNT(*) AS n FROM users WHERE status='active'").fetchone()["n"]
    return {"posts": posts, "comments": comments, "members": users}


# ---------------------------------------------------------------- 演示内容

SEED_POSTS = [
    ("东京港区 vs 上海陆家嘴：我最后选了港区，说说理由",
     "预算 800 万人民币，两边都看过房。港区租售比大约 3.5%-4%，陆家嘴核心区 1.8%-2.2%。但陆家嘴的流动性明显更好，成交周期短。"
     "我的结论：要现金流看东京，要流动性和自住看陆家嘴。别只看租售比，还要算持有税、管理费、汇率。",
     "城市", "东京", "租售比,现金流", 12, 5),
    ("别被「包租」话术骗了：三个必须核实的点",
     "海外房产最常见的坑是承诺包租。核实三点：运营方是否有本地租赁牌照、包租条款写不写进产权合同、空置期谁承担。"
     "另外别忽略汇率和资本利得税，退出时的成本往往被低估。",
     "避坑", "迪拜", "包租,海外置业", 21, 9),
    ("求问：二线城市新区地铁盘，现在还能上车吗？",
     "家有学龄小孩，预算 300 万，看中一个新区地铁盘，规划有商业和学校，但目前入住率很低。担心买了站岗。",
     "新手", "成都", "地铁盘,学区", 4, 7),
    ("分享一个自用的地段打分表（7 个维度）",
     "价值、租金回报、需求、品质、流动性、可负担性、风险，各给权重。我的经验是流动性权重不要低于 10%，"
     "很多人只算收益不算退出难度，最后卡在卖不掉。",
     "数据", "全球", "评分模型,方法论", 31, 11),
    ("政策观察：保障房供给增加对核心区租金的影响",
     "保障房主要影响中低端租赁市场，对核心区高端租赁的替代性有限。但如果产业外迁，需求端会先松动。"
     "建议盯三个指标：写字楼空置率、常住人口净流入、租金挂牌价与成交价差值。",
     "政策", "上海", "保障房,租金", 9, 4),
]


def seed_demo_content() -> None:
    with db.get_conn() as conn:
        row = conn.execute("SELECT id FROM users WHERE email='demo@estate.local'").fetchone()
        if not row:
            return
        existing = conn.execute("SELECT COUNT(*) AS n FROM posts").fetchone()["n"]
        if existing:
            return
        demo_id = row["id"]
        # 造两个陪衬账号，让广场看起来不是一个人的独角戏
        from .auth import AuthError, register

        extra: list[int] = []
        for email, nick in [("value@estate.local", "价值派老陈"), ("tokyo@estate.local", "东京看房笔记")]:
            try:
                u = register(email, "demo1234", nick)
                extra.append(u["id"])
            except AuthError:
                pass
        authors = [demo_id, *(extra or [demo_id])]
        for idx, (title, body, channel, city, tags, likes, comments) in enumerate(SEED_POSTS):
            author = authors[idx % len(authors)]
            cur = conn.execute(
                """INSERT INTO posts(user_id, anonymous, channel, title, body, city, tags, status, like_count, comment_count, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (author, 0, channel, title, body, city, tags, "visible", likes, comments, db.now()),
            )
            post_id = cur.lastrowid
            for c in range(min(comments, 3)):
                who = authors[(idx + c) % len(authors)]
                conn.execute(
                    "INSERT INTO post_comments(post_id, user_id, anonymous, body, status, created_at) VALUES (?,?,?,?,?,?)",
                    (post_id, who, 0, [
                        "这个角度很实用，尤其流动性那部分。",
                        "补充一点：还要看当地的持有税费和空置成本。",
                        "我关注的是退出周期，能不能在半年内卖掉很关键。",
                    ][c], "visible", db.now()),
                )
