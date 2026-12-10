"""账户体系：注册登录、会话令牌、订阅计划与配额、隐私设置、数据导出与注销。

设计原则
- 口令只存 scrypt 派生值，绝不落明文；比较用 compare_digest 防时序侧信道。
- 会话用随机令牌，数据库只存 SHA-256 摘要；Cookie 为 HttpOnly + SameSite=Lax。
- 不保存明文 IP，只保存加盐哈希前 16 位，用于风控去重而不是定位个人。
- 研究对话/记忆的 session_id 由服务端派生为 `u<user_id>`，客户端无法伪造他人空间。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from . import db
from .config import settings

COOKIE_NAME = "ei_session"
SESSION_DAYS = 14
_IP_SALT = os.getenv("PRIVACY_SALT", "estateintel-local-salt")

EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
NICK_RE = re.compile(r"^[\w\u4e00-\u9fa5·\-]{2,20}$")

# 订阅计划：limits 为“每日次数”。价格仅用于展示，本原型不接真实收款。
PLANS: dict[str, dict[str, Any]] = {
    "free": {
        "name": "免费版",
        "price": 0,
        "limits": {"chat": 20, "vision": 3, "post": 5, "trade": 50},
        "credits": 1000,
        "features": [
            "每日 20 次研究对话",
            "全球 12 个地段评分与比较",
            "宏观/房价指数 + 新闻线索",
            "广场发帖与评论",
            "预测市场 1000 虚拟积分",
        ],
    },
    "pro": {
        "name": "专业版",
        "price": 39,
        "limits": {"chat": 300, "vision": 40, "post": 60, "trade": 500},
        "credits": 8000,
        "features": [
            "每日 300 次研究对话",
            "户型图解读每日 40 张",
            "完整 RSL 审计日志与策略版本对比",
            "自定义评分权重（前端可视化）",
            "预测市场 8000 虚拟积分 + 广场高亮标识",
        ],
    },
    "team": {
        "name": "团队版",
        "price": 199,
        "limits": {"chat": 2000, "vision": 300, "post": 300, "trade": 5000},
        "credits": 30000,
        "features": [
            "每日 2000 次研究对话",
            "团队成员共享知识库（示例数据）",
            "批量比较与导出 CSV",
            "优先使用更大上下文模型",
            "预测市场 30000 虚拟积分",
        ],
    },
}

FEATURE_LABEL = {"chat": "研究对话", "vision": "户型图解读", "post": "广场发帖", "trade": "市场交易"}


class AuthError(Exception):
    """业务校验失败：带 HTTP 状态码与用户可读消息。"""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


class QuotaExceeded(AuthError):
    def __init__(self, feature: str, limit: int):
        super().__init__(f"今日「{FEATURE_LABEL.get(feature, feature)}」已达上限（{limit} 次），升级订阅可提高额度", 429)
        self.feature = feature
        self.limit = limit


# ---------------------------------------------------------------- 口令与会话

def _hash_password(password: str, *, n: int = 2**14, r: int = 8, p: int = 1) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=32)
    return "scrypt${}${}${}${}${}".format(
        n, r, p,
        base64.b64encode(salt).decode(),
        base64.b64encode(digest).decode(),
    )


def _verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt_b64, hash_b64 = stored.split("$")
        if scheme != "scrypt":
            return False
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(hash_b64)
        actual = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=int(n), r=int(r), p=int(p), dklen=len(expected))
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _ip_hash(ip: str | None) -> str:
    if not ip:
        return ""
    return hashlib.sha256((_IP_SALT + ip).encode("utf-8")).hexdigest()[:16]


def _today() -> str:
    # 按用户所在时区习惯用 UTC+8 自然日做配额窗口
    return (datetime.now(timezone.utc) + timedelta(hours=8)).strftime("%Y-%m-%d")


def mask_email(email: str) -> str:
    try:
        name, domain = email.split("@", 1)
    except ValueError:
        return "***"
    keep = name[:2] if len(name) > 2 else name[:1]
    return f"{keep}***@{domain}"


# ---------------------------------------------------------------- 用户查询

def _row_to_user(row: Any) -> dict[str, Any]:
    privacy = json.loads(row["privacy_json"] or "{}")
    return {
        "id": row["id"],
        "email": row["email"],
        "email_masked": mask_email(row["email"]),
        "nickname": row["nickname"],
        "plan": row["plan"],
        "plan_name": PLANS.get(row["plan"], PLANS["free"])["name"],
        "role": row["role"],
        "credits": row["credits"],
        "privacy": privacy,
        "status": row["status"],
        "created_at": row["created_at"],
        "last_login_at": row["last_login_at"],
    }


def get_user(user_id: int) -> dict[str, Any] | None:
    with db.get_conn() as conn:
        row = conn.execute("SELECT * FROM users WHERE id=? AND status='active'", (user_id,)).fetchone()
    return _row_to_user(row) if row else None


def session_namespace(user_id: int) -> str:
    """每个用户的对话/记忆命名空间，服务端派生，客户端不可指定。"""
    return f"u{user_id}"


# ---------------------------------------------------------------- 注册 / 登录

_FAILS: dict[str, list[float]] = {}
_FAILS_LOCK = threading.Lock()
_MAX_FAILS = 6
_FAIL_WINDOW = 600


def _check_rate(key: str) -> None:
    now = time.time()
    with _FAILS_LOCK:
        hits = [t for t in _FAILS.get(key, []) if now - t < _FAIL_WINDOW]
        _FAILS[key] = hits
        if len(hits) >= _MAX_FAILS:
            raise AuthError("尝试次数过多，请 10 分钟后再试", 429)


def _mark_fail(key: str) -> None:
    with _FAILS_LOCK:
        _FAILS.setdefault(key, []).append(time.time())


def register(email: str, password: str, nickname: str, invite: str = "") -> dict[str, Any]:
    email = (email or "").strip().lower()
    nickname = (nickname or "").strip()
    if not EMAIL_RE.match(email):
        raise AuthError("邮箱格式不正确")
    if len(password or "") < 8:
        raise AuthError("密码至少 8 位，建议包含字母和数字")
    if len(password) > 128:
        raise AuthError("密码过长")
    if not NICK_RE.match(nickname):
        raise AuthError("昵称需 2-20 位，可用中英文、数字、下划线或连字符")
    if settings.invite_code and invite.strip() != settings.invite_code:
        raise AuthError("邀请码不正确，当前为邀请制内测", 403)

    with db.get_conn() as conn:
        exist = conn.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone()
        if exist:
            raise AuthError("该邮箱已注册，请直接登录", 409)
        nick = conn.execute("SELECT id FROM users WHERE nickname=?", (nickname,)).fetchone()
        if nick:
            raise AuthError("昵称已被占用，换一个吧", 409)
        plan = "free"
        cur = conn.execute(
            """INSERT INTO users(email, nickname, password_hash, plan, role, credits, privacy_json, status, created_at)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (
                email, nickname, _hash_password(password), plan, "user",
                PLANS[plan]["credits"],
                json.dumps({"show_positions": False, "anonymous_by_default": False, "allow_profile": True}, ensure_ascii=False),
                "active", db.now(),
            ),
        )
        user_id = cur.lastrowid
        conn.execute(
            "INSERT INTO credit_ledger(user_id, delta, balance, reason, ref, created_at) VALUES (?,?,?,?,?,?)",
            (user_id, PLANS[plan]["credits"], PLANS[plan]["credits"], "注册赠送（虚拟积分）", "signup", db.now()),
        )
    return get_user(user_id) or {}


def login(email: str, password: str, ua: str = "", ip: str | None = None) -> dict[str, Any]:
    email = (email or "").strip().lower()
    _check_rate(email or "anon")
    with db.get_conn() as conn:
        row = conn.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
    if not row or row["status"] != "active" or not _verify_password(password or "", row["password_hash"]):
        _mark_fail(email or "anon")
        raise AuthError("邮箱或密码不正确", 401)

    token = secrets.token_urlsafe(32)
    expires = (datetime.now(timezone.utc) + timedelta(days=SESSION_DAYS)).isoformat(timespec="seconds")
    with db.get_conn() as conn:
        conn.execute(
            "INSERT INTO auth_sessions(token_hash, user_id, ua, ip_hash, created_at, expires_at, revoked) VALUES (?,?,?,?,?,?,0)",
            (_token_hash(token), row["id"], (ua or "")[:180], _ip_hash(ip), db.now(), expires),
        )
        conn.execute("UPDATE users SET last_login_at=? WHERE id=?", (db.now(), row["id"]))
    return {"token": token, "expires_at": expires, "user": get_user(row["id"]) or {}}


def logout(token: str) -> None:
    if not token:
        return
    with db.get_conn() as conn:
        conn.execute("UPDATE auth_sessions SET revoked=1 WHERE token_hash=?", (_token_hash(token),))


def user_from_token(token: str | None) -> dict[str, Any] | None:
    if not token:
        return None
    with db.get_conn() as conn:
        row = conn.execute(
            """SELECT u.* FROM auth_sessions s JOIN users u ON u.id=s.user_id
               WHERE s.token_hash=? AND s.revoked=0 AND s.expires_at>? AND u.status='active'""",
            (_token_hash(token), datetime.now(timezone.utc).isoformat(timespec="seconds")),
        ).fetchone()
    return _row_to_user(row) if row else None


def revoke_all_sessions(user_id: int) -> None:
    with db.get_conn() as conn:
        conn.execute("UPDATE auth_sessions SET revoked=1 WHERE user_id=?", (user_id,))


# ---------------------------------------------------------------- 配额

def usage_snapshot(user: dict[str, Any]) -> dict[str, Any]:
    plan = PLANS.get(user["plan"], PLANS["free"])
    day = _today()
    with db.get_conn() as conn:
        rows = conn.execute("SELECT feature, count FROM usage_daily WHERE user_id=? AND day=?", (user["id"], day)).fetchall()
    used = {row["feature"]: row["count"] for row in rows}
    out = {}
    for feature, limit in plan["limits"].items():
        out[feature] = {
            "label": FEATURE_LABEL.get(feature, feature),
            "used": used.get(feature, 0),
            "limit": limit,
            "left": max(0, limit - used.get(feature, 0)),
        }
    return out


def enforce_quota(user: dict[str, Any], feature: str) -> None:
    if user.get("role") == "admin":
        return
    limits = PLANS.get(user["plan"], PLANS["free"])["limits"]
    if feature not in limits:
        return
    day = _today()
    with db.get_conn() as conn:
        row = conn.execute(
            "SELECT count FROM usage_daily WHERE user_id=? AND day=? AND feature=?", (user["id"], day, feature)
        ).fetchone()
    used = row["count"] if row else 0
    if used >= limits[feature]:
        raise QuotaExceeded(feature, limits[feature])


def record_usage(user_id: int, feature: str, amount: int = 1) -> None:
    with db.get_conn() as conn:
        conn.execute(
            """INSERT INTO usage_daily(user_id, day, feature, count) VALUES (?,?,?,?)
               ON CONFLICT(user_id, day, feature) DO UPDATE SET count=count+excluded.count""",
            (user_id, _today(), feature, amount),
        )


# ---------------------------------------------------------------- 订阅与积分

def upgrade(user_id: int, plan: str, code: str = "") -> dict[str, Any]:
    if plan not in PLANS or plan == "free":
        raise AuthError("无效的订阅计划")
    user = get_user(user_id)
    if not user:
        raise AuthError("用户不存在", 404)
    if user["plan"] == plan:
        raise AuthError(f"当前已是{PLANS[plan]['name']}")
    method = "demo"
    note = "演示模式：未接入真实支付，仅用于功能验证"
    if settings.redeem_codes:
        if code.strip() not in settings.redeem_codes:
            raise AuthError("兑换码无效", 403)
        method = "redeem_code"
        note = "通过兑换码开通（演示用途）"
    elif not settings.billing_demo:
        raise AuthError("支付通道未接入，请联系管理员", 501)

    with db.get_conn() as conn:
        conn.execute("UPDATE users SET plan=? WHERE id=?", (plan, user_id))
        conn.execute(
            "INSERT INTO billing_events(user_id, plan, amount, method, status, note, created_at) VALUES (?,?,?,?,?,?,?)",
            (user_id, plan, PLANS[plan]["price"], method, "demo", note, db.now()),
        )
    # 升级时补足到该计划额度（只补差额，避免反复降升刷积分）
    target = PLANS[plan]["credits"]
    if user["credits"] < target:
        add_credits(user_id, target - user["credits"], "订阅升级赠送（虚拟积分）", f"plan:{plan}")
    return {"plan": plan, "plan_name": PLANS[plan]["name"], "method": method, "note": note}


def add_credits(user_id: int, delta: int, reason: str, ref: str = "") -> int:
    with db.get_conn() as conn:
        row = conn.execute("SELECT credits FROM users WHERE id=?", (user_id,)).fetchone()
        if not row:
            raise AuthError("用户不存在", 404)
        balance = max(0, int(row["credits"]) + int(delta))
        conn.execute("UPDATE users SET credits=? WHERE id=?", (balance, user_id))
        conn.execute(
            "INSERT INTO credit_ledger(user_id, delta, balance, reason, ref, created_at) VALUES (?,?,?,?,?,?)",
            (user_id, delta, balance, reason, ref, db.now()),
        )
    return balance


def spend_credits(user_id: int, amount: int, reason: str, ref: str = "") -> int:
    if amount <= 0:
        return 0
    with db.get_conn() as conn:
        row = conn.execute("SELECT credits FROM users WHERE id=?", (user_id,)).fetchone()
    if not row or int(row["credits"]) < amount:
        raise AuthError("虚拟积分不足，可在预测市场卖出持仓或提升订阅等级", 402)
    return add_credits(user_id, -amount, reason, ref)


def ledger(user_id: int, limit: int = 20) -> list[dict[str, Any]]:
    with db.get_conn() as conn:
        rows = conn.execute(
            "SELECT delta, balance, reason, created_at FROM credit_ledger WHERE user_id=? ORDER BY id DESC LIMIT ?",
            (user_id, limit),
        ).fetchall()
    return [dict(row) for row in rows]


# ---------------------------------------------------------------- 隐私

DEFAULT_PRIVACY = {
    "show_positions": False,      # 持仓是否对他人可见
    "anonymous_by_default": False,  # 发帖默认匿名
    "allow_profile": True,        # 是否展示个人主页（仅昵称+发帖数）
    "hide_holdings_in_export": False,
}


def update_privacy(user_id: int, patch: dict[str, Any]) -> dict[str, Any]:
    user = get_user(user_id)
    if not user:
        raise AuthError("用户不存在", 404)
    privacy = {**DEFAULT_PRIVACY, **(user.get("privacy") or {})}
    for key, value in (patch or {}).items():
        if key in DEFAULT_PRIVACY and isinstance(value, bool):
            privacy[key] = value
    with db.get_conn() as conn:
        conn.execute("UPDATE users SET privacy_json=? WHERE id=?", (json.dumps(privacy, ensure_ascii=False), user_id))
        conn.execute(
            "INSERT INTO privacy_events(user_id, action, detail, created_at) VALUES (?,?,?,?)",
            (user_id, "update_privacy", json.dumps(privacy, ensure_ascii=False), db.now()),
        )
    return privacy


def display_name(user_id: int, nickname: str, anonymous: bool = False) -> str:
    if anonymous:
        return "匿名投资者"
    user = get_user(user_id)
    if not user or not (user.get("privacy") or {}).get("allow_profile", True):
        return "已隐藏用户"
    return nickname


def export_data(user_id: int) -> dict[str, Any]:
    """导出本人全部数据；导出行为本身写入隐私审计。"""
    user = get_user(user_id)
    if not user:
        raise AuthError("用户不存在", 404)
    ns = session_namespace(user_id)
    with db.get_conn() as conn:
        posts = [dict(r) for r in conn.execute("SELECT id, channel, title, body, city, tags, status, like_count, comment_count, created_at FROM posts WHERE user_id=? ORDER BY id DESC", (user_id,)).fetchall()]
        comments = [dict(r) for r in conn.execute("SELECT id, post_id, body, created_at FROM post_comments WHERE user_id=? ORDER BY id DESC", (user_id,)).fetchall()]
        positions = [dict(r) for r in conn.execute("SELECT * FROM positions WHERE user_id=?", (user_id,)).fetchall()]
        trades = [dict(r) for r in conn.execute("SELECT * FROM trades WHERE user_id=? ORDER BY id DESC", (user_id,)).fetchall()]
        memories = [dict(r) for r in conn.execute("SELECT kind, key, content, created_at FROM memories WHERE session_id=?", (ns,)).fetchall()]
        conv = [dict(r) for r in conn.execute("SELECT role, content, created_at FROM conversations WHERE session_id=? ORDER BY id", (ns,)).fetchall()]
        watch = [r["location"] for r in conn.execute("SELECT location FROM watchlist WHERE user_id=?", (user_id,)).fetchall()]
    hide = bool((user.get("privacy") or {}).get("hide_holdings_in_export"))
    payload = {
        "exported_at": db.now(),
        "account": {"id": user["id"], "email": user["email"], "nickname": user["nickname"], "plan": user["plan"], "created_at": user["created_at"]},
        "privacy_settings": user.get("privacy"),
        "watchlist": watch,
        "research": {"conversations": conv, "memories": memories},
        "community": {"posts": posts, "comments": comments},
        "market": {} if hide else {"positions": positions, "trades": trades},
        "note": "本文件仅包含你本人的数据；服务端不保存明文密码与明文 IP。",
    }
    with db.get_conn() as conn:
        conn.execute(
            "INSERT INTO privacy_events(user_id, action, detail, created_at) VALUES (?,?,?,?)",
            (user_id, "export_data", "json", db.now()),
        )
    return payload


def delete_account(user_id: int, password: str) -> dict[str, Any]:
    """注销：撤销全部会话，匿名化个人标识，保留匿名化后的社区内容（避免破坏他人讨论上下文）。"""
    with db.get_conn() as conn:
        row = conn.execute("SELECT password_hash FROM users WHERE id=? AND status='active'", (user_id,)).fetchone()
    if not row or not _verify_password(password or "", row["password_hash"]):
        raise AuthError("密码不正确，无法注销", 401)
    with db.get_conn() as conn:
        conn.execute(
            "UPDATE users SET status='deleted', email=?, nickname=?, privacy_json=? WHERE id=?",
            (f"deleted-{user_id}-{secrets.token_hex(4)}@removed.local", f"已注销用户{user_id}", json.dumps({}), user_id),
        )
        conn.execute("UPDATE auth_sessions SET revoked=1 WHERE user_id=?", (user_id,))
        conn.execute("UPDATE posts SET anonymous=1 WHERE user_id=?", (user_id,))
        conn.execute("UPDATE post_comments SET anonymous=1 WHERE user_id=?", (user_id,))
        conn.execute("DELETE FROM positions WHERE user_id=?", (user_id,))
        conn.execute(
            "INSERT INTO privacy_events(user_id, action, detail, created_at) VALUES (?,?,?,?)",
            (user_id, "delete_account", "anonymized", db.now()),
        )
    return {"deleted": True, "note": "账号已注销并匿名化，历史社区内容保留为匿名状态。"}


# ---------------------------------------------------------------- 演示账号

DEMO_EMAIL = "demo@estate.local"
DEMO_PASSWORD = "demo1234"


def ensure_demo_account() -> None:
    with db.get_conn() as conn:
        row = conn.execute("SELECT id FROM users WHERE email=?", (DEMO_EMAIL,)).fetchone()
    if row:
        return
    try:
        user = register(DEMO_EMAIL, DEMO_PASSWORD, "演示用户", invite=settings.invite_code)
        with db.get_conn() as conn:
            conn.execute("UPDATE users SET plan='pro' WHERE id=?", (user["id"],))
        add_credits(user["id"], PLANS["pro"]["credits"] - PLANS["free"]["credits"], "演示账号额度", "demo")
    except AuthError:
        pass


def ensure_admin_account() -> None:
    """按环境变量创建/提升管理员账号；未配置时不创建，避免默认口令进入生产。"""
    email = (settings.admin_email or "").strip().lower()
    if not email or not settings.admin_password:
        return
    with db.get_conn() as conn:
        row = conn.execute("SELECT id, role FROM users WHERE email=?", (email,)).fetchone()
    if row:
        if row["role"] != "admin":
            with db.get_conn() as conn:
                conn.execute("UPDATE users SET role='admin' WHERE id=?", (row["id"],))
        return
    try:
        user = register(email, settings.admin_password, "审核管理员", invite=settings.invite_code)
    except AuthError:
        return
    with db.get_conn() as conn:
        conn.execute("UPDATE users SET role='admin', plan='team' WHERE id=?", (user["id"],))
    add_credits(user["id"], PLANS["team"]["credits"] - PLANS["free"]["credits"], "管理员账号额度", "admin")
