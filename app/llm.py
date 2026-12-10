"""本地 Ollama 客户端：对话与向量嵌入。"""
from __future__ import annotations

from typing import Any

import httpx

from .config import settings


class OllamaError(RuntimeError):
    pass


class OllamaClient:
    def __init__(self, host: str | None = None, model: str | None = None, embed_model: str | None = None) -> None:
        self.host = (host or settings.ollama_host).rstrip("/")
        self.model = model or settings.ollama_model
        self.embed_model = embed_model or settings.embed_model

    def _post(self, path: str, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
        try:
            with httpx.Client(timeout=timeout) as client:
                resp = client.post(f"{self.host}{path}", json=payload)
                resp.raise_for_status()
                return resp.json()
        except Exception as exc:
            raise OllamaError(f"Ollama 请求失败 ({path}): {exc}") from exc

    def chat(
        self,
        messages: list[dict[str, Any]],
        temperature: float = 0.3,
        max_tokens: int = 1200,
        model: str | None = None,
        keep_alive: str | int | None = None,
    ) -> str:
        active_model = model or self.model
        payload: dict[str, Any] = {
            "model": active_model,
            "messages": messages,
            "stream": False,
            "options": {"temperature": temperature, "num_predict": max_tokens},
        }
        if keep_alive is not None:
            payload["keep_alive"] = keep_alive
        if active_model.split(":")[0].startswith("qwen3"):
            payload["think"] = settings.ollama_think
        data = self._post("/api/chat", payload, timeout=180.0)
        message = data.get("message") or {}
        content = message.get("content")
        if not content:
            # qwen3 系模型在本机 Ollama 上可能把整段输出放进 thinking 字段，
            # 此时 content 为空但答案其实存在，不能直接判为失败。
            content = message.get("thinking")
        if not content:
            raise OllamaError("Ollama 返回空内容")
        return str(content).strip()

    def embed(self, inputs: list[str] | str, model: str | None = None) -> list[list[float]]:
        items = [inputs] if isinstance(inputs, str) else list(inputs)
        if not items:
            return []
        try:
            data = self._post(
                "/api/embed",
                {"model": model or self.embed_model, "input": items},
                timeout=120.0,
            )
            vectors = data.get("embeddings")
            if vectors and len(vectors) == len(items):
                return [[float(v) for v in vec] for vec in vectors]
        except OllamaError:
            # 兼容旧版 Ollama 的 /api/embeddings 单条接口
            vectors = []
            for item in items:
                data = self._post("/api/embeddings", {"model": model or self.embed_model, "prompt": item}, timeout=120.0)
                vectors.append([float(v) for v in data.get("embedding", [])])
            return vectors
        raise OllamaError("嵌入模型返回结果数量不匹配")

    def health(self) -> dict[str, Any]:
        try:
            with httpx.Client(timeout=5.0) as client:
                resp = client.get(f"{self.host}/api/tags")
                resp.raise_for_status()
                names = [m.get("name", "") for m in resp.json().get("models", [])]
                return {
                    "ok": True,
                    "host": self.host,
                    "model": self.model,
                    "model_installed": any(self.model.split(":")[0] in n for n in names),
                    "embed_model": self.embed_model,
                    "embed_installed": any(self.embed_model.split(":")[0] in n for n in names),
                    "vision_model": settings.vision_model,
                    "vision_installed": any(settings.vision_model.split(":")[0] in n for n in names),
                }
        except Exception as exc:
            return {"ok": False, "host": self.host, "error": str(exc)}


llm = OllamaClient()

__all__ = ["OllamaClient", "OllamaError", "llm"]
