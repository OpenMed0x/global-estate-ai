"""Agent 与 MCP Server 共用的工具函数。"""
from __future__ import annotations

from typing import Any

from . import news
from .config import settings
from .data import get_source
from .data.realtime import cache_stats as realtime_cache_stats
from .data.realtime import get_country_snapshot, refresh_all
from .data.sample_data import METRIC_DEFINITIONS
from .evolution import evolution
from .memory import memory
from .rag import rag
from .scoring import score_location as _score

_source = get_source()


def detect_locations(query: str) -> list[dict[str, Any]]:
    """从自然语言中识别地段，返回去重后的地段列表。"""
    text = (query or "").lower()
    found: list[dict[str, Any]] = []
    seen: set[str] = set()
    for location in _source.list_locations():
        candidates = [location["id"], location["city"], location["country"], location["region"],
                      location["neighborhood"], *location.get("aliases", [])]
        if any(candidate and str(candidate).lower() in text for candidate in candidates):
            if location["id"] not in seen:
                found.append(location)
                seen.add(location["id"])
    return found


def list_locations() -> dict[str, Any]:
    locations = _source.list_locations()
    items = []
    for loc in locations:
        result = _score(loc)
        items.append({
            "id": loc["id"],
            "name": result["name"],
            "score": result["score"],
            "grade": result["grade"],
            "summary": loc.get("summary", ""),
            "city": loc.get("city"),
            "country": loc.get("country"),
            "neighborhood": loc.get("neighborhood"),
            "geo": loc.get("geo"),
        })
    return {"count": len(items), "note": "示例数据，非实时行情", "items": items}


def get_location_metrics(query: str) -> dict[str, Any]:
    location = _source.get_location(query)
    if not location:
        return {"error": f"未找到匹配的地段：{query}", "available": [loc["id"] for loc in _source.list_locations()]}
    result = _score(location)
    metrics = []
    for key, value in (location.get("metrics") or {}).items():
        spec = METRIC_DEFINITIONS.get(key, {})
        metrics.append({
            "key": key,
            "label": spec.get("label", key),
            "value": value,
            "unit": spec.get("unit", ""),
            "good_direction": spec.get("good", "high"),
            "description": spec.get("desc", ""),
        })
    return {
        "id": location["id"],
        "name": result["name"],
        "summary": location.get("summary", ""),
        "metrics": metrics,
        "score": result["score"],
        "note": "示例数据，非实时行情",
    }


def score_location(query: str, weights: dict[str, float] | None = None) -> dict[str, Any]:
    location = _source.get_location(query)
    if not location:
        return {"error": f"未找到匹配的地段：{query}", "available": [loc["id"] for loc in _source.list_locations()]}
    return _score(location, weights)


def compare_locations(queries: list[str]) -> dict[str, Any]:
    results = []
    for query in queries:
        location = _source.get_location(query)
        if location:
            results.append(_score(location))
    results.sort(key=lambda item: item["score"], reverse=True)
    return {"count": len(results), "ranked": results, "note": "示例数据与研究模型，不构成投资建议"}


def search_knowledge(query: str, top_k: int | None = None) -> dict[str, Any]:
    rag.ensure_seeded()
    chunks = rag.retrieve(query, top_k)
    return {
        "count": len(chunks),
        "items": [
            {"index": i + 1, "title": c["title"], "source": c["source"], "text": c["text"], "similarity": c["score"]}
            for i, c in enumerate(chunks)
        ],
    }


def recall_memory(query: str, session_id: str | None = None) -> dict[str, Any]:
    items = memory.recall(query, session_id, 5)
    return {"count": len(items), "items": items}


def remember_fact(key: str, content: str, session_id: str = "default", kind: str = "fact") -> dict[str, Any]:
    memory.remember(session_id, key, content, kind=kind)
    return {"ok": True, "key": key, "kind": kind, "session_id": session_id}


def get_evolution_status() -> dict[str, Any]:
    return evolution.status()


def get_realtime_context(query: str) -> dict[str, Any]:
    """按地段/国家获取最新宏观与房价指数（缓存 24h，带数据截止时间）。"""
    if not settings.enable_realtime:
        return {"enabled": False, "items": [], "note": "实时数据已在配置中关闭"}
    locations = detect_locations(query)
    if not locations:
        location = _source.get_location(query)
        locations = [location] if location else []
    countries = list(dict.fromkeys(loc["country"] for loc in locations if loc.get("country")))[:2]
    if not countries:
        return {"enabled": True, "items": [], "note": "未识别到国家，无法查询实时宏观数据"}
    items = [get_country_snapshot(country) for country in countries]
    ok = [item for item in items if "error" not in item]
    return {
        "enabled": True,
        "count": len(ok),
        "as_of": max((item.get("as_of") or "" for item in ok), default=None),
        "items": items,
        "note": "公开年度/季度数据，非实时成交价；必须标注数据截止时间。",
    }


def fetch_latest_news(query: str, limit: int = 5) -> dict[str, Any]:
    """检索已入库的最新新闻/政策，按发布时间衰减排序。"""
    items = news.search_news(query, limit)
    return {
        "count": len(items),
        "items": [
            {
                "index": i + 1,
                "title": item["title"],
                "source": item["source"],
                "published_at": item.get("published_at"),
                "url": item.get("url"),
                "text": item.get("text", "")[:400],
                "score": item.get("score"),
            }
            for i, item in enumerate(items)
        ],
        "note": "新闻仅作为线索，需以官方公告与原始报道为准。",
    }


def refresh_realtime_data(query: str | None = None) -> dict[str, Any]:
    """手动刷新：宏观快照 + 新闻。query 为空时刷新全部示例国家与默认新闻主题。"""
    if not settings.enable_realtime:
        return {"enabled": False, "note": "实时数据已在配置中关闭"}
    if query:
        locations = detect_locations(query)
        news_result = news.ingest_news(query, min(12, settings.news_max_items))
        macro_result = refresh_all(locations, force=True)
    else:
        locations = _source.list_locations()
        news_result = news.refresh_default_news()
        macro_result = refresh_all(locations, force=False)
    return {
        "enabled": True,
        "macro": macro_result,
        "news": news_result,
        "refreshed_at": news_result.get("refreshed_at"),
    }


def get_freshness_status() -> dict[str, Any]:
    return {
        "realtime": {
            "enabled": settings.enable_realtime,
            "cache": realtime_cache_stats(),
            "cache_hours": settings.realtime_cache_hours,
        },
        "news": news.news_stats(),
        "rag": rag.stats(),
    }
