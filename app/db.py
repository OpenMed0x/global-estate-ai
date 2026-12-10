"""SQLite 持久化层：文档向量、对话、记忆、情节、策略版本与进化审计。"""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator

from .config import settings

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    source TEXT NOT NULL,
    content TEXT NOT NULL,
    doc_type TEXT NOT NULL DEFAULT 'methodology',
    published_at TEXT,
    url TEXT,
    as_of TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS chunks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_id INTEGER NOT NULL,
    chunk_index INTEGER NOT NULL,
    content TEXT NOT NULL,
    embedding TEXT NOT NULL,
    doc_type TEXT NOT NULL DEFAULT 'methodology',
    published_at TEXT,
    url TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_chunks_doc ON chunks(doc_id);

CREATE TABLE IF NOT EXISTS macro_cache (
    country TEXT PRIMARY KEY,
    payload_json TEXT NOT NULL,
    fetched_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS app_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS conversations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_conv_session ON conversations(session_id, id);

CREATE TABLE IF NOT EXISTS memories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    key TEXT NOT NULL,
    content TEXT NOT NULL,
    importance REAL NOT NULL DEFAULT 0.5,
    embedding TEXT,
    created_at TEXT NOT NULL,
    UNIQUE(session_id, kind, key)
);

CREATE TABLE IF NOT EXISTS episodes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    query TEXT NOT NULL,
    answer TEXT NOT NULL,
    score REAL,
    feedback TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS policies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    version INTEGER NOT NULL UNIQUE,
    config_json TEXT NOT NULL,
    note TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS evolution_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    version INTEGER NOT NULL,
    reason TEXT NOT NULL,
    before_json TEXT NOT NULL,
    after_json TEXT NOT NULL,
    eval_before REAL NOT NULL,
    eval_after REAL NOT NULL,
    decision TEXT NOT NULL,
    created_at TEXT NOT NULL
);

-- ===== 账户体系 =====
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL UNIQUE COLLATE NOCASE,
    nickname TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    plan TEXT NOT NULL DEFAULT 'free',
    role TEXT NOT NULL DEFAULT 'user',
    credits INTEGER NOT NULL DEFAULT 1000,
    privacy_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'active',
    created_at TEXT NOT NULL,
    last_login_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_users_nick ON users(nickname);

CREATE TABLE IF NOT EXISTS auth_sessions (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    ua TEXT,
    ip_hash TEXT,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    revoked INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_auth_sessions_user ON auth_sessions(user_id);

CREATE TABLE IF NOT EXISTS usage_daily (
    user_id INTEGER NOT NULL,
    day TEXT NOT NULL,
    feature TEXT NOT NULL,
    count INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(user_id, day, feature)
);

CREATE TABLE IF NOT EXISTS billing_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    plan TEXT NOT NULL,
    amount REAL NOT NULL DEFAULT 0,
    method TEXT NOT NULL DEFAULT 'demo',
    status TEXT NOT NULL DEFAULT 'demo',
    note TEXT,
    created_at TEXT NOT NULL
);

-- ===== 投资者广场 =====
CREATE TABLE IF NOT EXISTS posts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    anonymous INTEGER NOT NULL DEFAULT 0,
    channel TEXT NOT NULL DEFAULT '综合',
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    city TEXT,
    tags TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'visible',
    like_count INTEGER NOT NULL DEFAULT 0,
    comment_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_posts_created ON posts(created_at DESC);

CREATE TABLE IF NOT EXISTS post_comments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    post_id INTEGER NOT NULL REFERENCES posts(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    anonymous INTEGER NOT NULL DEFAULT 0,
    body TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'visible',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_comments_post ON post_comments(post_id, id);

CREATE TABLE IF NOT EXISTS post_likes (
    post_id INTEGER NOT NULL REFERENCES posts(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    PRIMARY KEY(post_id, user_id)
);

CREATE TABLE IF NOT EXISTS reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    target_type TEXT NOT NULL,
    target_id INTEGER NOT NULL,
    reporter_id INTEGER NOT NULL,
    reason TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    created_at TEXT NOT NULL
);

-- ===== 预测市场（仅虚拟积分）=====
CREATE TABLE IF NOT EXISTS markets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    slug TEXT NOT NULL UNIQUE,
    question TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT '宏观',
    close_at TEXT NOT NULL,
    resolve_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    outcome TEXT,
    b REAL NOT NULL DEFAULT 120,
    q_yes REAL NOT NULL DEFAULT 0,
    q_no REAL NOT NULL DEFAULT 0,
    volume REAL NOT NULL DEFAULT 0,
    resolution_source TEXT,
    created_at TEXT NOT NULL,
    resolved_at TEXT,
    visibility TEXT NOT NULL DEFAULT 'public'
);

CREATE TABLE IF NOT EXISTS trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    market_id INTEGER NOT NULL REFERENCES markets(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    side TEXT NOT NULL,
    shares REAL NOT NULL,
    cost REAL NOT NULL,
    price_after REAL NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_trades_market ON trades(market_id, id);

CREATE TABLE IF NOT EXISTS positions (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    market_id INTEGER NOT NULL REFERENCES markets(id) ON DELETE CASCADE,
    yes_shares REAL NOT NULL DEFAULT 0,
    no_shares REAL NOT NULL DEFAULT 0,
    spent REAL NOT NULL DEFAULT 0,
    realized REAL NOT NULL DEFAULT 0,
    PRIMARY KEY(user_id, market_id)
);

CREATE TABLE IF NOT EXISTS credit_ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    delta INTEGER NOT NULL,
    balance INTEGER NOT NULL,
    reason TEXT NOT NULL,
    ref TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS watchlist (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    location TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY(user_id, location)
);

CREATE TABLE IF NOT EXISTS privacy_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    action TEXT NOT NULL,
    detail TEXT,
    created_at TEXT NOT NULL
);

-- ===== 审核与运维 =====
CREATE TABLE IF NOT EXISTS moderation_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    admin_id INTEGER NOT NULL,
    target_type TEXT NOT NULL,
    target_id INTEGER NOT NULL,
    action TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_modlog_created ON moderation_log(created_at DESC);

CREATE TABLE IF NOT EXISTS job_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'ok',
    detail TEXT NOT NULL DEFAULT '',
    duration_ms INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_jobruns_job ON job_runs(job, id DESC);

-- 预言机：每次自动判定/试跑的结果留痕，便于审计「这个结果从哪来」
CREATE TABLE IF NOT EXISTS oracle_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    market_id INTEGER NOT NULL,
    mode TEXT NOT NULL DEFAULT 'resolve',      -- resolve=真实结算尝试 / probe=只读试跑
    status TEXT NOT NULL DEFAULT 'skipped',    -- resolved / unavailable / no_rule / error
    outcome TEXT,
    evidence TEXT NOT NULL DEFAULT '',
    duration_ms INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_oracle_market ON oracle_runs(market_id, id DESC);

-- 危险管理动作的一次性确认令牌：服务端先见摘要、再放行执行
CREATE TABLE IF NOT EXISTS admin_confirmations (
    token TEXT PRIMARY KEY,
    admin_id INTEGER NOT NULL,
    intent TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_confirm_expiry ON admin_confirmations(expires_at);

-- 规则与上下线变更：谁在什么时候把什么改成了什么
CREATE TABLE IF NOT EXISTS rule_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    market_id INTEGER NOT NULL,
    admin_id INTEGER NOT NULL DEFAULT 0,
    action TEXT NOT NULL,
    before_json TEXT,
    after_json TEXT,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ruleaudit_market ON rule_audit(market_id, id DESC);
"""

DEFAULT_POLICY: dict[str, Any] = {
    "prompt_extra": (
        "先给出明确结论，再给出可解释的评分依据；引用资料时用【1】【2】等真实编号标注来源；"
        "涉及投资判断时必须至少给出一条风险提示；结尾使用固定免责声明："
        "“以上仅为研究参考，不构成投资建议。”"
    ),
    "rag_top_k": 4,
    "score_threshold": 7.0,
    "min_answer_chars": 120,
    "rules": [],
    "weights": {
        "value": 0.22,
        "yield": 0.18,
        "demand": 0.15,
        "quality": 0.22,
        "liquidity": 0.10,
        "affordability": 0.07,
        "risk": 0.06,
    },
}


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def get_conn() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(settings.db_path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, ddl: str) -> None:
    columns = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
    if column not in columns:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")


def migrate(conn: sqlite3.Connection) -> None:
    """向后兼容旧数据库：补齐时效元数据列与结算规则列。"""
    for column, ddl in [
        ("doc_type", "TEXT NOT NULL DEFAULT 'methodology'"),
        ("published_at", "TEXT"),
        ("url", "TEXT"),
        ("as_of", "TEXT"),
    ]:
        _ensure_column(conn, "documents", column, ddl)
    for column, ddl in [
        ("doc_type", "TEXT NOT NULL DEFAULT 'methodology'"),
        ("published_at", "TEXT"),
        ("url", "TEXT"),
    ]:
        _ensure_column(conn, "chunks", column, ddl)
    # 市场结算规则（JSON）：声明「用哪个公开数据源、哪个时点、什么阈值」，供预言机读取
    for column, ddl in [
        ("rule_json", "TEXT"),
        ("resolved_by", "TEXT"),
        ("resolve_attempts", "INTEGER NOT NULL DEFAULT 0"),
        ("resolve_note", "TEXT"),
        # 上下线：隐藏的市场对外 404，但管理端仍可查看与结算（审计记录不删）
        ("visibility", "TEXT NOT NULL DEFAULT 'public'"),
    ]:
        _ensure_column(conn, "markets", column, ddl)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_docs_url ON documents(url)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_chunks_type ON chunks(doc_type)")


def init_db() -> None:
    with get_conn() as conn:
        conn.executescript(SCHEMA)
        migrate(conn)
        row = conn.execute("SELECT COUNT(*) AS n FROM policies").fetchone()
        if row["n"] == 0:
            conn.execute(
                "INSERT INTO policies(version, config_json, note, active, created_at) VALUES (?,?,?,?,?)",
                (1, json.dumps(DEFAULT_POLICY, ensure_ascii=False), "初始策略", 1, now()),
            )
