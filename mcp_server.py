"""MCP Server：把房产指标、评分、检索、记忆与 RSL 状态暴露为标准工具。

运行：
    python mcp_server.py                 # stdio（供 MCP 客户端挂载）
    python mcp_server.py --http          # streamable HTTP，默认 127.0.0.1:8766
"""
from __future__ import annotations

import sys
from typing import Any

from mcp.server.mcpserver import MCPServer

from app import tools
from app.bootstrap import bootstrap
from app.config import settings
from app.version import __version__

server = MCPServer(
    name="estate-intel",
    version=__version__,
    instructions="全球房地产指标追踪与优质地段研究工具集（示例数据，不构成投资建议）",
)


@server.tool(name="list_locations", description="列出所有覆盖的城市与优质地段及其综合评分")
def mcp_list_locations() -> dict[str, Any]:
    return tools.list_locations()


@server.tool(name="get_location_metrics", description="按城市/地段名称查询标准化指标与定义")
def mcp_get_location_metrics(query: str) -> dict[str, Any]:
    return tools.get_location_metrics(query)


@server.tool(name="score_location", description="对单个地段做可解释的多维度加权评分（0-100）")
def mcp_score_location(query: str, weights: dict[str, float] | None = None) -> dict[str, Any]:
    return tools.score_location(query, weights)


@server.tool(name="compare_locations", description="对多个地段评分排序，输出对比结果")
def mcp_compare_locations(queries: list[str]) -> dict[str, Any]:
    return tools.compare_locations(queries)


@server.tool(name="search_knowledge", description="检索房产投资指标与优质地段方法论知识库")
def mcp_search_knowledge(query: str, top_k: int | None = None) -> dict[str, Any]:
    return tools.search_knowledge(query, top_k)


@server.tool(name="recall_memory", description="召回与问题相关的长期记忆、偏好与 RSL 经验")
def mcp_recall_memory(query: str, session_id: str | None = None) -> dict[str, Any]:
    return tools.recall_memory(query, session_id)


@server.tool(name="remember_fact", description="写入一条长期记忆或用户偏好")
def mcp_remember_fact(key: str, content: str, session_id: str = "default", kind: str = "fact") -> dict[str, Any]:
    return tools.remember_fact(key, content, session_id, kind)


@server.tool(name="get_evolution_status", description="查看 RSL 递归自进化层的当前策略版本与审计日志")
def mcp_get_evolution_status() -> dict[str, Any]:
    return tools.get_evolution_status()


@server.tool(name="get_realtime_context", description="查询地段所属国家的最新宏观指标与房价指数，返回数据截止时间和来源")
def mcp_get_realtime_context(query: str) -> dict[str, Any]:
    return tools.get_realtime_context(query)


@server.tool(name="fetch_latest_news", description="检索已入库的最新房地产新闻与政策，按发布日期时效衰减排序")
def mcp_fetch_latest_news(query: str, limit: int = 5) -> dict[str, Any]:
    return tools.fetch_latest_news(query, limit)


@server.tool(name="refresh_data", description="刷新宏观/房价缓存与新闻库；query 为空时刷新全部示例国家与默认新闻主题，耗时较长")
def mcp_refresh_data(query: str | None = None) -> dict[str, Any]:
    return tools.refresh_realtime_data(query)


@server.tool(name="get_freshness_status", description="查看实时数据缓存、新闻库与知识库的时效状态")
def mcp_get_freshness_status() -> dict[str, Any]:
    return tools.get_freshness_status()


if __name__ == "__main__":
    bootstrap()
    if "--http" in sys.argv:
        server.run(transport="streamable-http", host=settings.mcp_host, port=settings.mcp_port)
    else:
        server.run(transport="stdio")
