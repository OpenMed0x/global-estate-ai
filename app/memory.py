"""三层记忆：短期对话缓冲、长期事实/偏好、情节与经验反馈。"""
from __future__ import annotations

import json
from typing import Any

from . import db
from .llm import llm
from .rag import _keyword_score, cosine

PREFERENCE_MARKERS = ("关注", "偏好", "预算", "想找", "倾向", "需要", "计划", "希望", "我更")


class MemoryManager:
    def append_message(self, session_id: str, role: str, content: str) -> None:
        with db.get_conn() as conn:
            conn.execute(
                "INSERT INTO conversations(session_id, role, content, created_at) VALUES (?,?,?,?)",
                (session_id, role, content, db.now()),
            )

    def get_recent(self, session_id: str, limit: int = 6) -> list[dict[str, str]]:
        with db.get_conn() as conn:
            rows = conn.execute(
                "SELECT role, content FROM conversations WHERE session_id=? ORDER BY id DESC LIMIT ?",
                (session_id, limit),
            ).fetchall()
        return [{"role": row["role"], "content": row["content"]} for row in reversed(rows)]

    def remember(
        self,
        session_id: str,
        key: str,
        content: str,
        kind: str = "fact",
        importance: float = 0.6,
    ) -> None:
        try:
            vector = llm.embed(content)
            embedding = json.dumps(vector[0], ensure_ascii=False) if vector else ""
        except Exception:
            embedding = ""
        with db.get_conn() as conn:
            conn.execute(
                """INSERT INTO memories(session_id, kind, key, content, importance, embedding, created_at)
                   VALUES (?,?,?,?,?,?,?)
                   ON CONFLICT(session_id, kind, key) DO UPDATE SET
                     content=excluded.content, importance=excluded.importance,
                     embedding=excluded.embedding, created_at=excluded.created_at""",
                (session_id, kind, key, content, importance, embedding, db.now()),
            )

    def recall(self, query: str, session_id: str | None = None, limit: int = 3) -> list[dict[str, Any]]:
        with db.get_conn() as conn:
            if session_id:
                rows = conn.execute(
                    "SELECT * FROM memories WHERE session_id=? OR kind='lesson' ORDER BY id DESC LIMIT 100",
                    (session_id,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM memories ORDER BY id DESC LIMIT 100").fetchall()
        if not rows:
            return []

        try:
            query_vec = llm.embed(query)[0]
        except Exception:
            query_vec = []

        scored = []
        for row in rows:
            vector = json.loads(row["embedding"] or "[]")
            if query_vec and vector:
                score = cosine(query_vec, vector)
            else:
                score = _keyword_score(query, row["content"])
            weighted = score + float(row["importance"]) * 0.15
            scored.append({
                "id": row["id"],
                "kind": row["kind"],
                "key": row["key"],
                "content": row["content"],
                "importance": row["importance"],
                "score": round(weighted, 4),
            })
        scored.sort(key=lambda item: item["score"], reverse=True)
        return scored[:limit]

    def remember_preferences(self, session_id: str, query: str) -> bool:
        if not any(marker in query for marker in PREFERENCE_MARKERS):
            return False
        text = query.strip()
        if len(text) < 4 or len(text) > 160:
            return False
        self.remember(session_id, "preference_" + str(abs(hash(text)) % 100000), text, kind="preference", importance=0.8)
        return True

    def log_episode(
        self,
        session_id: str,
        query: str,
        answer: str,
        score: float | None = None,
        feedback: str | None = None,
    ) -> None:
        with db.get_conn() as conn:
            conn.execute(
                """INSERT INTO episodes(session_id, query, answer, score, feedback, created_at)
                   VALUES (?,?,?,?,?,?)""",
                (session_id, query, answer, score, feedback, db.now()),
            )

    def save_lesson(self, content: str, score: float) -> None:
        """RSL 回流：把「哪种回答不够好、如何调整」写成可检索的经验。"""
        self.remember("global", "lesson_" + str(abs(hash(content)) % 100000), content, kind="lesson", importance=0.9)
        self.log_episode("rsl", content, "", score=score, feedback="lesson")

    def stats(self) -> dict[str, Any]:
        with db.get_conn() as conn:
            messages = conn.execute("SELECT COUNT(*) AS n FROM conversations").fetchone()["n"]
            memories = conn.execute("SELECT COUNT(*) AS n FROM memories").fetchone()["n"]
            episodes = conn.execute("SELECT COUNT(*) AS n FROM episodes").fetchone()["n"]
        return {"messages": messages, "memories": memories, "episodes": episodes}


memory = MemoryManager()
