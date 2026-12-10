"""集中配置：从 .env / 环境变量读取，提供合理默认值。"""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")


def _get(name: str, default: str) -> str:
    return os.getenv(name, default)


def _int(name: str, default: int) -> int:
    try:
        return int(_get(name, str(default)))
    except ValueError:
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(_get(name, str(default)))
    except ValueError:
        return default


def _bool(name: str, default: bool) -> bool:
    raw = _get(name, "true" if default else "false").strip().lower()
    return raw in {"1", "true", "yes", "on"}


class Settings:
    ollama_host: str = _get("OLLAMA_HOST", "http://127.0.0.1:11434")
    ollama_model: str = _get("OLLAMA_MODEL", "qwen3.5:latest")
    ollama_think: bool = _bool("OLLAMA_THINK", False)
    embed_model: str = _get("OLLAMA_EMBED_MODEL", "bge-m3")
    data_source: str = _get("DATA_SOURCE", "sample")

    # 多模态（户型图 / 房源截图）
    vision_model: str = _get("OLLAMA_VISION_MODEL", "qwen2.5vl:7b")
    vision_keep_alive: str = _get("VISION_KEEP_ALIVE", "30s")
    vision_max_image_mb: float = _float("VISION_MAX_IMAGE_MB", 8.0)

    db_path: Path = (ROOT / _get("DB_PATH", "./data/estate_agent.db")).resolve()
    rag_top_k: int = _int("RAG_TOP_K", 4)
    # 混合检索权重：纯向量会让长方法文档压过短新闻，掺入词面召回更稳
    hybrid_vector_weight: float = _float("HYBRID_VECTOR_WEIGHT", 0.75)
    hybrid_keyword_weight: float = _float("HYBRID_KEYWORD_WEIGHT", 0.25)
    score_threshold: float = _float("SCORE_THRESHOLD", 7.0)
    auto_evolve: bool = _bool("AUTO_EVOLVE", True)
    approve_prompt_changes: bool = _bool("APPROVE_PROMPT_CHANGES", True)

    web_host: str = _get("WEB_HOST", "127.0.0.1")
    web_port: int = _int("WEB_PORT", 8765)
    mcp_host: str = _get("MCP_HOST", "127.0.0.1")
    mcp_port: int = _int("MCP_PORT", 8766)

    # 实时数据（宏观 / 房价指数 / 新闻）
    enable_realtime: bool = _bool("ENABLE_REALTIME", True)
    realtime_cache_hours: int = _int("REALTIME_CACHE_HOURS", 24)
    news_refresh_hours: int = _int("NEWS_REFRESH_HOURS", 6)
    news_max_items: int = _int("NEWS_MAX_ITEMS", 60)
    news_topics: str = _get(
        "NEWS_TOPICS",
        "global housing market property prices|"
        "China real estate policy property market|"
        "中国 房地产 政策 房价|"
        "US mortgage rates housing market|"
        "Tokyo Japan real estate market|"
        "东京 房价 日本 楼市|"
        "Singapore property market cooling measures|"
        "Dubai real estate market",
    )
    auto_refresh_on_start: bool = _bool("AUTO_REFRESH_ON_START", False)

    # 地图：留空则走内置代理（无需 key，仅限 WorkBuddy 预览）；
    # 自行部署时填腾讯位置服务个人 key（免费额度足够自用）
    tmap_key: str = _get("TMAP_KEY", "")

    # 账户与订阅
    invite_code: str = _get("INVITE_CODE", "")          # 留空=开放注册
    redeem_codes: str = _get("REDEEM_CODES", "")        # 逗号分隔的演示兑换码
    billing_demo: bool = _bool("BILLING_DEMO", True)    # 未接真实支付时的演示开关
    cookie_secure: bool = _bool("COOKIE_SECURE", False) # 部署到 HTTPS 后置 true
    session_days: int = _int("SESSION_DAYS", 14)

    # 管理端账号：仅用于审核与市场结算，不具备业务特权以外的数据访问能力
    admin_email: str = _get("ADMIN_EMAIL", "admin@estate.local")
    admin_password: str = _get("ADMIN_PASSWORD", "admin12345")

    # 后台调度：市场生命周期、新闻过期刷新、积分对账
    scheduler_enabled: bool = _bool("SCHEDULER_ENABLED", True)
    scheduler_interval: int = _int("SCHEDULER_INTERVAL_SECONDS", 300)
    scheduler_run_on_start: bool = _bool("SCHEDULER_RUN_ON_START", True)

    # 结算预言机：公开数据序列的本地缓存时长（分钟），避免每轮调度都打数据源
    oracle_cache_minutes: int = _int("ORACLE_CACHE_MINUTES", 30)


settings = Settings()

# 让数据库父目录始终存在
settings.db_path.parent.mkdir(parents=True, exist_ok=True)
