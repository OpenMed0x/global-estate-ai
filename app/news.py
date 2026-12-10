"""新闻/政策检索：Google News RSS 抓取 → 去重入库 → 时效衰减检索。

说明：Google News RSS 官方条款仅允许个人、非商业阅读器使用；生产环境请替换为
有授权的新闻 API（如 Bing News、GNews、专业地产资讯源）。
"""
from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import quote_plus

import httpx

from . import db
from .config import settings
from .rag import rag

GOOGLE_NEWS_URL = "https://news.google.com/rss/search?q={query}&{locale}"
CHINESE_LOCALE = "hl=zh-CN&gl=CN&ceid=CN:zh-Hans"
ENGLISH_LOCALE = "hl=en-US&gl=US&ceid=US:en"


def _locale_for(query: str) -> str:
    return CHINESE_LOCALE if re.search(r"[\u4e00-\u9fff]", query) else ENGLISH_LOCALE


def clean_html(text: str) -> str:
    text = html.unescape(text or "")
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def parse_pubdate(value: str | None) -> str | None:
    if not value:
        return None
    try:
        dt = parsedate_to_datetime(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat(timespec="seconds")
    except Exception:
        return None


def fetch_google_news(query: str, limit: int = 12) -> list[dict[str, Any]]:
    url = GOOGLE_NEWS_URL.format(query=quote_plus(query), locale=_locale_for(query))
    try:
        resp = httpx.get(url, timeout=20, follow_redirects=True)
        resp.raise_for_status()
        root = ET.fromstring(resp.content)
    except Exception as exc:
        print(f"[News] 抓取失败 ({query}): {exc}")
        return []

    items: list[dict[str, Any]] = []
    for node in root.findall(".//item")[:limit]:
        title = clean_html(node.findtext("title") or "")
        source = clean_html(node.findtext("source") or "")
        if source and title.endswith(f" - {source}"):
            title = title[: -len(f" - {source}")].strip()
        title = re.sub(r"\s*[-–—]\s*$", "", title).strip()
        items.append({
            "title": title,
            "url": (node.findtext("link") or "").strip(),
            "source": source or "Google News",
            "published_at": parse_pubdate(node.findtext("pubDate")),
            "summary": clean_html(node.findtext("description") or "")[:600],
        })
    return [item for item in items if item["title"] and item["url"]]


def _prepare_docs(items: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    docs: list[dict[str, Any]] = []
    skipped = 0
    seen: set[str] = set()
    with db.get_conn() as conn:
        for item in items:
            key = item["url"] or item["title"]
            if key in seen:
                skipped += 1
                continue
            seen.add(key)
            exists = conn.execute(
                "SELECT 1 FROM documents WHERE url=? OR (title=? AND source=?) LIMIT 1",
                (item["url"], item["title"], item["source"]),
            ).fetchone()
            if exists:
                skipped += 1
                continue
            docs.append({
                "title": item["title"],
                "source": item["source"],
                "content": f"{item['title']}\n{item['summary']}",
                "doc_type": "news",
                "published_at": item["published_at"],
                "url": item["url"],
                "as_of": item["published_at"],
            })
    return docs, skipped


def ingest_news(query: str, limit: int = 12) -> dict[str, Any]:
    items = fetch_google_news(query, limit)
    docs, skipped = _prepare_docs(items)
    added_chunks = rag.ingest(docs) if docs else 0
    return {
        "query": query,
        "fetched": len(items),
        "added": len(docs),
        "skipped": skipped,
        "chunks": added_chunks,
        "items": items[:5],
    }


def refresh_default_news() -> dict[str, Any]:
    topics = [topic.strip() for topic in settings.news_topics.split("|") if topic.strip()]
    if not topics:
        topics = ["global housing market property prices"]
    per_topic = max(5, settings.news_max_items // len(topics))
    with ThreadPoolExecutor(max_workers=6) as pool:
        batches = list(pool.map(lambda topic: fetch_google_news(topic, per_topic), topics))
    items = [item for batch in batches for item in batch]
    docs, skipped = _prepare_docs(items)
    added_chunks = rag.ingest(docs) if docs else 0
    with db.get_conn() as conn:
        conn.execute(
            """INSERT INTO app_meta(key, value, updated_at) VALUES ('last_news_refresh', ?, ?)
               ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at""",
            (db.now(), db.now()),
        )
    return {
        "topics": len(topics),
        "fetched": len(items),
        "added": len(docs),
        "skipped": skipped,
        "chunks": added_chunks,
        "details": [{"topic": topic, "fetched": len(batch)} for topic, batch in zip(topics, batches)],
        "refreshed_at": db.now(),
    }


def _dedupe(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    unique: list[dict[str, Any]] = []
    for item in items:
        key = item.get("url") or item.get("title") or ""
        if key in seen:
            continue
        seen.add(key)
        unique.append(item)
    return unique


def search_news(query: str, top_k: int = 5) -> list[dict[str, Any]]:
    results = _dedupe(rag.retrieve(query, top_k * 2, doc_type="news", prefer_recent=True))[:top_k]
    if not results:
        results = latest_news(top_k)
    return results


def latest_news(limit: int = 5) -> list[dict[str, Any]]:
    with db.get_conn() as conn:
        rows = conn.execute(
            """SELECT c.id, c.content, c.published_at, c.url, d.title, d.source, d.as_of
               FROM chunks c JOIN documents d ON d.id = c.doc_id
               WHERE c.doc_type='news'
               ORDER BY c.published_at DESC, c.id DESC LIMIT ?""",
            (limit * 3,),
        ).fetchall()
    unique = _dedupe([
        {
            "id": row["id"],
            "title": row["title"],
            "source": row["source"],
            "text": row["content"],
            "published_at": row["published_at"],
            "as_of": row["as_of"],
            "url": row["url"],
            "similarity": 1.0,
            "recency": 1.0,
            "score": 1.0,
        }
        for row in rows
    ])
    return unique[:limit]


def news_stats() -> dict[str, Any]:
    with db.get_conn() as conn:
        count = conn.execute("SELECT COUNT(*) AS n FROM documents WHERE doc_type='news'").fetchone()["n"]
        latest = conn.execute("SELECT MAX(published_at) AS t FROM documents WHERE doc_type='news'").fetchone()["t"]
        meta = conn.execute("SELECT value FROM app_meta WHERE key='last_news_refresh'").fetchone()
    return {"items": count, "latest_published_at": latest, "last_refresh_at": meta["value"] if meta else None}
