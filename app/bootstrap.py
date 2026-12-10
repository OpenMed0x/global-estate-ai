"""统一启动初始化。"""
from __future__ import annotations

from . import db
from .config import settings
from .rag import rag


def bootstrap(reembed: bool = True) -> None:
    db.init_db()
    rag.ensure_seeded()
    # 嵌入模型换过（例如 nomic-embed-text → bge-m3）时，旧向量维度不同会让余弦相似度失效，
    # 这里自动重建一次索引，避免检索悄悄退化成关键词匹配。
    if reembed and rag.index_stale():
        result = rag.reembed_all()
        print(
            f"[BOOTSTRAP] 嵌入模型变更为 {settings.embed_model}，"
            f"已重建 {result['updated']} 个分块（维度 {result['dim']}，失败 {result['failed']}）"
        )
