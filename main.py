"""命令行入口：直接提问、启动 Web 服务或 MCP Server。"""
from __future__ import annotations

import argparse
import json

from app.agent import agent
from app.bootstrap import bootstrap
from app.config import settings


def print_result(data: dict) -> None:
    print("\n" + "=" * 68)
    print(data.get("answer", data.get("error", "")))
    print("-" * 68)
    print(f"模型: {data.get('model')} | 策略: v{data.get('policy_version')} | "
          f"质量: {data.get('evaluation', {}).get('total')} | "
          f"RSL: {data.get('evolution', {}).get('action')}")
    if data.get("sources"):
        print("\n引用来源:")
        for source in data["sources"][:4]:
            print(f"  [{source['index']}] {source['title']} ({source['similarity']})")
    if data.get("llm_error"):
        print(f"\n[提示] 本地模型调用失败，已使用保底回答: {data['llm_error']}")


def main() -> None:
    parser = argparse.ArgumentParser(description="EstateIntel Agent")
    parser.add_argument("query", nargs="*", help="要问的问题；留空进入交互模式")
    parser.add_argument("--session", default="cli", help="会话 ID")
    parser.add_argument("--serve", action="store_true", help="启动 Web 服务")
    parser.add_argument("--mcp", action="store_true", help="以 stdio 方式启动 MCP Server")
    parser.add_argument("--refresh", action="store_true", help="刷新宏观/房价缓存与新闻库")
    args = parser.parse_args()

    if args.refresh:
        bootstrap()
        from app.tools import refresh_realtime_data
        result = refresh_realtime_data(None)
        print(json.dumps(result, ensure_ascii=False, indent=2)[:6000])
        return

    if args.mcp:
        import mcp_server
        mcp_server.server.run(transport="stdio")
        return

    if args.serve:
        import uvicorn
        uvicorn.run("app.api:app", host=settings.web_host, port=settings.web_port, reload=False)
        return

    bootstrap()
    if args.query:
        print_result(agent.ask(" ".join(args.query), args.session))
        return

    print("EstateIntel Agent（输入 exit 退出）")
    while True:
        try:
            query = input("\n> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if query.lower() in {"exit", "quit", "q"}:
            break
        if query:
            print_result(agent.ask(query, args.session))


if __name__ == "__main__":
    main()
