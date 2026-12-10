"""测试夹具：所有测试跑在临时 SQLite 上，绝不触碰 data/estate_agent.db。"""
from __future__ import annotations

import secrets
import shutil
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import auth, db  # noqa: E402
from app.config import settings  # noqa: E402


@pytest.fixture(autouse=True)
def isolated_db(monkeypatch):
    """每个测试独享一个空库；用 mkdtemp 绕开沙箱下 pytest tmp_path 的目录冲突。"""
    folder = Path(tempfile.mkdtemp(prefix="estate-test-"))
    monkeypatch.setattr(settings, "db_path", folder / "test.db")
    monkeypatch.setattr(settings, "invite_code", "")
    monkeypatch.setattr(settings, "scheduler_enabled", False)
    db.init_db()
    auth._FAILS.clear()
    yield
    auth._FAILS.clear()
    shutil.rmtree(folder, ignore_errors=True)


def make_user(email: str, nickname: str, role: str = "user", credits: int = 1000) -> dict:
    """直接建用户，绕开口令限速；返回 auth.get_user 结构。"""
    with db.get_conn() as conn:
        cur = conn.execute(
            """INSERT INTO users(email, nickname, password_hash, plan, role, credits, privacy_json, status, created_at)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (email, nickname, "test-hash", "free", role, credits, "{}", "active", db.now()),
        )
        uid = cur.lastrowid
        conn.execute(
            "INSERT INTO credit_ledger(user_id, delta, balance, reason, ref, created_at) "
            "VALUES (?,?,?,?,?,?)",
            (uid, credits, credits, "测试初始积分", "test", db.now()),
        )
    return auth.get_user(uid)


def session_token(user_id: int) -> str:
    """为测试用户直接签发会话令牌，绕开口令验证与限速。"""
    token = secrets.token_urlsafe(32)
    expires = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(timespec="seconds")
    with db.get_conn() as conn:
        conn.execute(
            "INSERT INTO auth_sessions(token_hash, user_id, ua, ip_hash, created_at, expires_at, revoked) "
            "VALUES (?,?,?,?,?,?,0)",
            (auth._token_hash(token), user_id, "pytest", "", db.now(), expires),
        )
    return token


def make_market(slug: str, *, status: str = "closed", close_days_ago: int = 3,
                resolve_days_ago: int = 1, rule: dict | None = None,
                visibility: str = "public") -> int:
    import json

    now = datetime.now(timezone.utc)
    with db.get_conn() as conn:
        cur = conn.execute(
            """INSERT INTO markets(slug, question, description, category, close_at, resolve_at, status,
                                   b, q_yes, q_no, volume, created_at, rule_json, visibility)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (slug, f"测试市场 {slug}", "测试用", "复盘",
             (now - timedelta(days=close_days_ago)).isoformat(timespec="seconds"),
             (now - timedelta(days=resolve_days_ago)).isoformat(timespec="seconds"),
             status, 450.0, 0.0, 0.0, 0.0, db.now(),
             json.dumps(rule, ensure_ascii=False) if rule else None, visibility),
        )
        return cur.lastrowid


def make_position(user_id: int, market_id: int, yes: float = 0, no: float = 0,
                  spent: float = 0, realized: float = 0) -> None:
    with db.get_conn() as conn:
        conn.execute(
            "INSERT INTO positions(user_id, market_id, yes_shares, no_shares, spent, realized) "
            "VALUES (?,?,?,?,?,?)",
            (user_id, market_id, yes, no, spent, realized),
        )
