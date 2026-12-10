"""RAG：知识/新闻文档分块 → Ollama 向量化 → SQLite 存储 → 余弦 + 时效衰减检索。"""
from __future__ import annotations

import json
import math
import re
from datetime import datetime, timezone
from typing import Any

from . import db
from .config import settings
from .data import KNOWLEDGE_DOCS
from .llm import llm

CHUNK_SIZE = 280
CHUNK_OVERLAP = 50


def cosine(a: list[float], b: list[float]) -> float:
    if not a or not b:
        return 0.0
    n = min(len(a), len(b))
    dot = sum(a[i] * b[i] for i in range(n))
    na = math.sqrt(sum(v * v for v in a[:n]))
    nb = math.sqrt(sum(v * v for v in b[:n]))
    return dot / (na * nb) if na and nb else 0.0


def _keyword_score(query: str, text: str) -> float:
    """嵌入不可用时的兜底检索打分：基于二元语法召回率。"""
    def bigrams(value: str) -> set[str]:
        v = re.sub(r"\s+", "", value.lower())
        return {v[i:i + 2] for i in range(len(v) - 1)}

    q = bigrams(query)
    t = bigrams(text)
    return len(q & t) / len(q) if q else 0.0


def _freshness_factor(published_at: str | None) -> float:
    """新闻时效衰减：当天 1.0，约 4 个月后降至 0.55 下限；无日期资料按 1.0。"""
    if not published_at:
        return 1.0
    try:
        dt = datetime.fromisoformat(str(published_at).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        age_days = max(0.0, (datetime.now(timezone.utc) - dt).total_seconds() / 86400)
        return round(0.55 + 0.45 * (0.5 ** (age_days / 120)), 3)
    except Exception:
        return 0.9


def _split(text: str, size: int = CHUNK_SIZE, overlap: int = CHUNK_OVERLAP) -> list[str]:
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= size:
        return [text] if text else []
    chunks: list[str] = []
    start = 0
    while start < len(text):
        end = min(start + size, len(text))
        if end < len(text):
            pivot = max(text.rfind("。", start, end), text.rfind("；", start, end), text.rfind("，", start, end))
            if pivot > start + size // 2:
                end = pivot + 1
        chunks.append(text[start:end].strip())
        if end >= len(text):
            break
        start = max(end - overlap, start + 1)
    return [c for c in chunks if c]


class RAGStore:
    def __init__(self) -> None:
        self._seeded = False

    def ensure_seeded(self) -> None:
        if self._seeded:
            return
        with db.get_conn() as conn:
            count = conn.execute(
                "SELECT COUNT(*) AS n FROM chunks WHERE doc_type='methodology'"
            ).fetchone()["n"]
        if count == 0:
            self.ingest(KNOWLEDGE_DOCS)
        self._seeded = True

    def ingest(self, docs: list[dict[str, Any]]) -> int:
        """写入文档与分块；docs 可携带 doc_type/published_at/url/as_of。

        所有分块一次性批量嵌入，避免新闻批量入库时逐条调用模型。
        """
        entries: list[tuple[int, int, str]] = []
        for doc_index, doc in enumerate(docs):
            for chunk_index, chunk in enumerate(_split(doc.get("content", ""))):
                entries.append((doc_index, chunk_index, chunk))
        if not entries:
            return 0

        try:
            vectors = llm.embed([entry[2] for entry in entries])
            if len(vectors) != len(entries):
                raise ValueError("向量数量不匹配")
        except Exception as exc:
            print(f"[RAG] 嵌入失败，改用关键词检索兜底: {exc}")
            vectors = [[] for _ in entries]

        created = db.now()
        with db.get_conn() as conn:
            doc_ids: dict[int, int] = {}
            for doc_index, doc in enumerate(docs):
                if not any(entry[0] == doc_index for entry in entries):
                    continue
                cur = conn.execute(
                    """INSERT INTO documents(title, source, content, doc_type, published_at, url, as_of, created_at)
                       VALUES (?,?,?,?,?,?,?,?)""",
                    (
                        doc.get("title", "未命名"),
                        doc.get("source", "未知来源"),
                        doc.get("content", ""),
                        doc.get("doc_type", "methodology"),
                        doc.get("published_at"),
                        doc.get("url"),
                        doc.get("as_of") or doc.get("published_at"),
                        created,
                    ),
                )
                doc_ids[doc_index] = cur.lastrowid

            conn.executemany(
                """INSERT INTO chunks(doc_id, chunk_index, content, embedding, doc_type, published_at, url, created_at)
                   VALUES (?,?,?,?,?,?,?,?)""",
                [
                    (
                        doc_ids[doc_index],
                        chunk_index,
                        chunk,
                        json.dumps(vector, ensure_ascii=False),
                        docs[doc_index].get("doc_type", "methodology"),
                        docs[doc_index].get("published_at"),
                        docs[doc_index].get("url"),
                        created,
                    )
                    for (doc_index, chunk_index, chunk), vector in zip(entries, vectors)
                ],
            )
        if any(vectors):
            self._set_meta("embed_model", settings.embed_model)
            self._set_meta("embed_dim", str(len(vectors[0])))
        return len(entries)

    # ---- 嵌入索引元数据与重建 ----
    def _get_meta(self, key: str) -> str | None:
        with db.get_conn() as conn:
            row = conn.execute("SELECT value FROM app_meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else None

    def _set_meta(self, key: str, value: str) -> None:
        with db.get_conn() as conn:
            conn.execute(
                """INSERT INTO app_meta(key, value, updated_at) VALUES (?,?,?)
                   ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at""",
                (key, value, db.now()),
            )

    def index_stale(self) -> bool:
        """索引是由别的嵌入模型生成的，需要重建。"""
        with db.get_conn() as conn:
            total = conn.execute("SELECT COUNT(*) AS n FROM chunks").fetchone()["n"]
        if not total:
            return False
        return (self._get_meta("embed_model") or "") != settings.embed_model

    def reembed_all(self, batch_size: int = 16) -> dict[str, Any]:
        """用当前嵌入模型重建全部分块的向量，供切换嵌入模型后调用。"""
        with db.get_conn() as conn:
            rows = conn.execute("SELECT id, content FROM chunks ORDER BY id").fetchall()
        if not rows:
            self._set_meta("embed_model", settings.embed_model)
            return {"updated": 0, "failed": 0, "dim": 0, "model": settings.embed_model}

        updated = 0
        failed = 0
        dim = 0
        for start in range(0, len(rows), batch_size):
            part = rows[start:start + batch_size]
            try:
                vectors = llm.embed([row["content"] for row in part])
                if len(vectors) != len(part) or not vectors:
                    raise ValueError("向量数量不匹配")
            except Exception as exc:
                print(f"[RAG] 重建向量失败（{len(part)} 块）: {exc}")
                failed += len(part)
                continue
            dim = len(vectors[0])
            with db.get_conn() as conn:
                conn.executemany(
                    "UPDATE chunks SET embedding=? WHERE id=?",
                    [(json.dumps(vec, ensure_ascii=False), row["id"]) for row, vec in zip(part, vectors)],
                )
            updated += len(part)
        if updated:
            self._set_meta("embed_model", settings.embed_model)
            self._set_meta("embed_dim", str(dim))
        return {"updated": updated, "failed": failed, "dim": dim, "model": settings.embed_model}

    def retrieve(
        self,
        query: str,
        top_k: int | None = None,
        doc_type: str | None = None,
        prefer_recent: bool = True,
    ) -> list[dict[str, Any]]:
        k = top_k or settings.rag_top_k
        sql = """SELECT c.id, c.content, c.doc_type, c.published_at, c.url,
                        d.title, d.source, d.as_of, c.embedding
                 FROM chunks c JOIN documents d ON d.id = c.doc_id"""
        params: list[Any] = []
        if doc_type:
            sql += " WHERE c.doc_type = ?"
            params.append(doc_type)
        with db.get_conn() as conn:
            rows = conn.execute(sql, params).fetchall()
        if not rows:
            return []

        try:
            query_vec = llm.embed(query)[0]
        except Exception:
            query_vec = []

        scored: list[dict[str, Any]] = []
        vw = settings.hybrid_vector_weight
        kw = settings.hybrid_keyword_weight
        for row in rows:
            vector = json.loads(row["embedding"] or "[]")
            lexical = _keyword_score(query, row["content"])
            # 维度不一致说明索引由别的嵌入模型生成，余弦结果无意义，退回关键词
            same_dim = bool(query_vec) and len(vector) == len(query_vec)
            vector_sim = cosine(query_vec, vector) if same_dim else 0.0
            similarity = vw * vector_sim + kw * lexical if same_dim else lexical
            recency = _freshness_factor(row["published_at"]) if prefer_recent else 1.0
            scored.append({
                "id": row["id"],
                "title": row["title"],
                "source": row["source"],
                "text": row["content"],
                "doc_type": row["doc_type"],
                "published_at": row["published_at"],
                "as_of": row["as_of"],
                "url": row["url"],
                "vector_similarity": round(float(vector_sim), 4),
                "keyword_score": round(float(lexical), 4),
                "similarity": round(float(similarity), 4),
                "recency": recency,
                "score": round(float(similarity) * recency, 4),
            })
        scored.sort(key=lambda item: item["score"], reverse=True)
        # 去重策略：同一篇文档最多保留 1 个分块。
        # 方法论文档常把所有城市名列一遍，任何提问都能命中，若不去重会占满全部来源位，
        # 把真正的新闻和地段资料挤出去。
        seen: set[str] = set()
        unique: list[dict[str, Any]] = []
        for item in scored:
            if item["title"] in seen:
                continue
            seen.add(item["title"])
            unique.append(item)
        return unique[:k]

    def stats(self) -> dict[str, Any]:
        with db.get_conn() as conn:
            docs = conn.execute("SELECT COUNT(*) AS n FROM documents").fetchone()["n"]
            chunks = conn.execute("SELECT COUNT(*) AS n FROM chunks").fetchone()["n"]
            news = conn.execute("SELECT COUNT(*) AS n FROM documents WHERE doc_type='news'").fetchone()["n"]
            latest = conn.execute(
                "SELECT MAX(published_at) AS t FROM documents WHERE doc_type='news'"
            ).fetchone()["t"]
        return {
            "documents": docs,
            "chunks": chunks,
            "news_items": news,
            "latest_news_at": latest,
            "embed_model": settings.embed_model,
            "index_embed_model": self._get_meta("embed_model"),
            "embed_dim": self._get_meta("embed_dim"),
            "index_stale": self.index_stale(),
        }


rag = RAGStore()
