"""Agent 编排：记忆召回 → 工具决策 → RAG → 本地大模型生成 → RSL 评估与进化。"""
from __future__ import annotations

import json
from typing import Any, Callable

from . import db, tools, vision
from .config import settings
from .evolution import DISCLAIMER, evolution
from .llm import llm
from .memory import memory
from .rag import rag

TOOL_REGISTRY: dict[str, Callable[..., Any]] = {
    "list_locations": tools.list_locations,
    "get_location_metrics": tools.get_location_metrics,
    "score_location": tools.score_location,
    "compare_locations": tools.compare_locations,
    "search_knowledge": tools.search_knowledge,
    "recall_memory": tools.recall_memory,
    "remember_fact": tools.remember_fact,
    "get_evolution_status": tools.get_evolution_status,
    "get_realtime_context": tools.get_realtime_context,
    "fetch_latest_news": tools.fetch_latest_news,
    "get_freshness_status": tools.get_freshness_status,
}

ANALYSIS_WORDS = ("评分", "打分", "值不值", "适合", "投资", "推荐", "分析", "对比", "比较", "优劣", "长期持有")
LIST_WORDS = ("有哪些", "支持", "列表", "覆盖", "哪些城市", "所有地段")
FRESH_WORDS = ("最新", "最近", "实时", "现在", "当前", "政策", "新闻", "行情", "今年", "2026", "2025")


class EstateAgent:
    def __init__(self) -> None:
        self.name = "EstateIntel Agent"

    def decide_tools(self, query: str) -> list[dict[str, Any]]:
        text = query or ""
        locations = tools.detect_locations(text)
        calls: list[dict[str, Any]] = []

        if len(locations) >= 2:
            calls.append({
                "name": "compare_locations",
                "args": {"queries": [loc["id"] for loc in locations[:5]]},
            })
        elif len(locations) == 1:
            loc_id = locations[0]["id"]
            if any(word in text for word in ANALYSIS_WORDS):
                calls.append({"name": "score_location", "args": {"query": loc_id}})
            else:
                calls.append({"name": "get_location_metrics", "args": {"query": loc_id}})
        elif any(word in text for word in LIST_WORDS):
            calls.append({"name": "list_locations", "args": {}})

        if locations and settings.enable_realtime:
            calls.append({"name": "get_realtime_context", "args": {"query": text}})
        if (locations or any(word in text for word in FRESH_WORDS)) and settings.enable_realtime:
            calls.append({"name": "fetch_latest_news", "args": {"query": text, "limit": 5}})

        if "进化" in text or ("策略" in text and "版本" in text):
            calls.append({"name": "get_evolution_status", "args": {}})

        return calls

    def _run_tools(
        self,
        calls: list[dict[str, Any]],
        query: str,
        contexts: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        for call in calls:
            name = call["name"]
            try:
                if name == "search_knowledge":
                    result = {
                        "count": len(contexts),
                        "items": [
                            {"index": i + 1, "title": c["title"], "text": c["text"], "similarity": c["score"]}
                            for i, c in enumerate(contexts)
                        ],
                    }
                else:
                    result = TOOL_REGISTRY[name](**call["args"])
                results.append({"name": name, "args": call["args"], "result": result, "ok": "error" not in result})
            except Exception as exc:
                results.append({"name": name, "args": call["args"], "result": {"error": str(exc)}, "ok": False})
        return results

    @staticmethod
    def _realtime_lines(tool_results: list[dict[str, Any]]) -> list[str]:
        lines: list[str] = []
        for item in tool_results:
            if item["name"] != "get_realtime_context":
                continue
            result = item.get("result") or {}
            for country in result.get("items", [])[:2]:
                if country.get("error"):
                    lines.append(f"- {country.get('country', '未知')}：实时数据不可用（{country['error']}）")
                    continue
                sources = " / ".join(country.get("sources") or [])
                suffix = "（缓存快照）" if country.get("stale") else ""
                lines.append(f"- {country['country']}：数据截止 {country.get('as_of')}；来源 {sources}{suffix}")
                for ind in country.get("indicators", [])[:5]:
                    lines.append(f"  · {ind['label']} {ind['value']}{ind['unit']}（{ind['period']}）")
                housing = country.get("housing")
                if housing:
                    yoy = f"，同比 {housing['yoy_pct']:+.2f}%" if housing.get("yoy_pct") is not None else ""
                    lines.append(f"  · 房价指数 {housing['value']}（{housing['period']}{yoy}；{housing['label']}）")
        return lines

    def _data_snapshot(self, tool_results: list[dict[str, Any]]) -> str:
        realtime_lines = self._realtime_lines(tool_results)
        news_lines = self._news_lines(tool_results)
        if not realtime_lines and not news_lines:
            return ""
        lines = ["【数据快照（系统生成，权威）】"]
        if realtime_lines:
            lines.append("实时数据：")
            lines.extend(realtime_lines)
        if news_lines:
            lines.append("最新新闻：")
            lines.extend(news_lines)
        return "\n".join(lines)

    @staticmethod
    def _news_lines(tool_results: list[dict[str, Any]]) -> list[str]:
        lines: list[str] = []
        for item in tool_results:
            if item["name"] != "fetch_latest_news":
                continue
            for news_item in item.get("result", {}).get("items", [])[:5]:
                published = (news_item.get("published_at") or "")[:10]
                lines.append(
                    f"- [{published}] {news_item['title']}（{news_item['source']}）{news_item.get('url', '')}"
                )
        return lines

    @staticmethod
    def _extract_facts(tool_results: list[dict[str, Any]]) -> dict[str, Any]:
        def tokens(row: dict[str, Any]) -> list[str]:
            parts = [p for p in str(row.get("name", "")).split("·") if p]
            return list(dict.fromkeys([row.get("name", "")] + parts[-2:]))

        facts: dict[str, Any] = {}
        for item in tool_results:
            result = item.get("result") or {}
            if item["name"] == "compare_locations" and result.get("ranked"):
                ranked = result["ranked"]
                winner = ranked[0]
                facts.update({
                    "ranking": " > ".join(f"{row['name']} {row['score']}分" for row in ranked),
                    "winner": winner["name"],
                    "winner_tokens": tokens(winner),
                    "top_score": str(winner["score"]),
                    "loser_tokens": [t for row in ranked[1:] for t in tokens(row)],
                })
                break
            if item["name"] == "score_location" and result.get("score") is not None:
                facts.update({
                    "ranking": f"{result['name']} {result['score']}分",
                    "winner": result["name"],
                    "winner_tokens": tokens(result),
                    "top_score": str(result["score"]),
                    "loser_tokens": [],
                })
                break

        for item in tool_results:
            if item["name"] == "get_realtime_context":
                result = item.get("result") or {}
                values: list[str] = []
                dates: list[str] = []
                for country in result.get("items", []):
                    if country.get("error"):
                        continue
                    if country.get("as_of"):
                        dates.append(str(country["as_of"]))
                    for indicator in country.get("indicators", []):
                        values.append(str(indicator.get("value")))
                        if indicator.get("period"):
                            dates.append(str(indicator["period"]))
                    housing = country.get("housing")
                    if housing:
                        values.append(str(housing.get("value")))
                        if housing.get("period"):
                            dates.append(str(housing["period"]))
                facts["realtime_as_of"] = result.get("as_of") or (max(dates) if dates else None)
                facts["realtime_values"] = list(dict.fromkeys(values))[:8]
                facts["realtime_dates"] = list(dict.fromkeys(dates))[:8]

            if item["name"] == "fetch_latest_news":
                result = item.get("result") or {}
                dates = [item["published_at"][:10] for item in result.get("items", []) if item.get("published_at")]
                facts["news_dates"] = list(dict.fromkeys(dates))[:5]
                facts["news_titles"] = [item["title"] for item in result.get("items", [])][:3]
        facts["allowed_dates"] = list(dict.fromkeys(
            (facts.get("realtime_dates") or []) + (facts.get("news_dates") or [])
        ))
        return facts

    def _build_prompt(
        self,
        query: str,
        contexts: list[dict[str, Any]],
        tool_results: list[dict[str, Any]],
        memories: list[dict[str, Any]],
        recent: list[dict[str, str]],
        facts: dict[str, Any] | None = None,
        vision: dict[str, Any] | None = None,
    ) -> tuple[str, str]:
        system = evolution.system_prompt() + (
            "\n实时数据规则：使用宏观或房价指数时必须写明“数据截止 XXXX-XX”与来源；"
            "新闻只能作为线索，必须标注发布日期，不得把新闻标题当作确定事实；"
            "若实时数据不可用，必须明确说明信息缺口，不得编造最新数据。"
        )
        parts = [f"用户问题：{query}", ""]
        if facts and facts.get("ranking"):
            parts.append("【硬性事实：不得违背，优先于常识】")
            parts.append("排序：" + facts["ranking"])
            parts.append("结论：按本示例模型评分，" + facts["winner"] + "的得分更高。")
            parts.append("说明：与直觉或外部印象冲突时，必须说明这是本模型示例数据的评分口径。")
            parts.append("")

        if vision and vision.get("text"):
            parts.append("【户型图解读：视觉模型输出，属硬性事实，不得与之矛盾】")
            parts.append(vision["text"])
            parts.append("纪律：只能依据以上解读谈论户型；图上没有的结构（朝向、层高、窗高、外机位等）必须写“图上无法确认”，不得虚构。"
                         "暗卫源于外墙无窗，不得建议“拆内墙改成明卫”。")
            parts.append("")

        realtime_lines = self._realtime_lines(tool_results)
        if realtime_lines:
            parts.append("【实时硬事实：以下数值、日期与来源必须原样引用，不得改写或省略】")
            parts.extend(realtime_lines)
            parts.append("")

        news_lines = self._news_lines(tool_results)
        if news_lines:
            parts.append("【最新新闻：仅作线索，必须至少引用一条并写出发布日期】")
            parts.extend(news_lines)
            parts.append("")

        parts.append("【检索资料】")
        if contexts:
            for i, ctx in enumerate(contexts, 1):
                parts.append(f"[{i}] {ctx['title']}（来源：{ctx['source']}）\n{ctx['text']}")
        else:
            parts.append("（无可用资料）")

        parts.append("\n【工具结果】")
        rendered_tools = [
            item for item in tool_results
            if item["name"] not in {"get_realtime_context", "fetch_latest_news"}
        ]
        if rendered_tools:
            for item in rendered_tools:
                parts.append(f"- {item['name']}: {json.dumps(item['result'], ensure_ascii=False)[:2200]}")
        else:
            parts.append("（未触发工具）")

        if memories:
            parts.append("\n【相关记忆】")
            for item in memories:
                parts.append(f"- [{item['kind']}] {item['content'][:200]}")

        if recent:
            parts.append("\n【最近对话】")
            for item in recent[-4:]:
                parts.append(f"- {item['role']}: {item['content'][:200]}")

        parts.append(
            "\n请基于上述资料与工具结果给出专业、克制、可执行的分析。"
            "用【1】【2】等真实编号标注引用来源，给出具体指标数值，并覆盖优势、风险与适合人群。"
            "回答开头必须复述【硬性事实】中的排序与分数（如有）。"
            "系统会在回答前统一插入【数据快照】，因此你只需要输出【模型分析】：结论、优势、风险、适合人群；"
            "不要重复罗列数据来源与日期，不要输出【实时硬事实】【最新新闻】等数据罗列段落，也不要编造数据快照之外的日期或数值。"
        )
        return system, "\n".join(parts)

    def _fallback_answer(
        self,
        query: str,
        tool_results: list[dict[str, Any]],
        contexts: list[dict[str, Any]],
    ) -> str:
        """本地模型不可用时的保底结构化回答，保证流程可演示且信息可追溯。"""
        lines: list[str] = [f"关于「{query}」，基于当前示例数据给出以下分析：", ""]
        for item in tool_results:
            result = item["result"]
            if item["name"] == "score_location" and "score" in result:
                lines.append(
                    f"{result['name']} 综合评分 {result['score']}（{result['grade']}）。"
                    f"优势：{'、'.join(result['strengths'])}；需关注：{'、'.join(result['watchouts'])}。"
                )
                for group in result["breakdown"]:
                    lines.append(f"- {group['label']}：{group['score']} 分，权重 {group['weight']}，贡献 {group['contribution']} 分。")
            elif item["name"] == "compare_locations" and "ranked" in result:
                for idx, row in enumerate(result["ranked"], 1):
                    lines.append(f"{idx}. {row['name']}：{row['score']} 分（{row['grade']}）")
            elif item["name"] == "get_location_metrics" and "metrics" in result:
                lines.append(f"{result['name']}：{result['summary']}")
                highlights = result["metrics"][:6]
                lines.append("关键指标：" + "；".join(f"{m['label']} {m['value']}{m['unit']}" for m in highlights))
            elif item["name"] == "list_locations" and "items" in result:
                lines.append("当前覆盖地段：" + "、".join(row["name"] for row in result["items"][:8]))
        realtime_lines = self._realtime_lines(tool_results)
        if realtime_lines:
            lines.extend(["", "【实时数据（公开年度/季度数据）】", *realtime_lines])
        news_lines = self._news_lines(tool_results)
        if news_lines:
            lines.extend(["", "【最新新闻（仅作线索）】", *news_lines])
        if contexts:
            lines.append("")
            lines.append(f"参考资料【1】：{contexts[0]['title']} — {contexts[0]['text'][:180]}...")
        lines.append("")
        lines.append("提示：示例数据不代表实时行情，实际决策请以官方统计与专业尽调为准。")
        lines.append("以上仅为研究参考，不构成投资建议。")
        return "\n".join(lines)

    def ask(
        self,
        query: str,
        session_id: str = "default",
        feedback: str | None = None,
        image: str | None = None,
    ) -> dict[str, Any]:
        query = (query or "").strip()
        if not query:
            return {"error": "问题不能为空"}

        policy = evolution.current()
        rag.ensure_seeded()

        memories = memory.recall(query, session_id, 3)
        recent = memory.get_recent(session_id, 6)
        contexts = rag.retrieve(query, int(policy.get("rag_top_k", settings.rag_top_k)))

        tool_calls = self.decide_tools(query)
        if contexts:
            tool_calls.append({"name": "search_knowledge", "args": {"query": query, "top_k": len(contexts)}})
        tool_results = self._run_tools(tool_calls, query, contexts)
        facts = self._extract_facts(tool_results)
        realtime_result = next(
            (item["result"] for item in tool_results if item["name"] == "get_realtime_context"), {}
        )
        news_result = next(
            (item["result"] for item in tool_results if item["name"] == "fetch_latest_news"), {}
        )
        news_items = news_result.get("items") or []
        freshness = {
            "realtime_as_of": realtime_result.get("as_of"),
            "realtime_countries": realtime_result.get("count", 0),
            "news_count": news_result.get("count", 0),
            "news_latest_at": max((item.get("published_at") or "" for item in news_items), default=None),
            "realtime_enabled": settings.enable_realtime,
        }

        vision_result: dict[str, Any] | None = None
        if image:
            try:
                vision_result = vision.analyze_image(image, query)
            except Exception as exc:  # 视觉不可用不能阻断整条链路
                vision_result = {"ok": False, "error": str(exc)}

        system, user_prompt = self._build_prompt(
            query, contexts, tool_results, memories, recent, facts, vision_result
        )
        llm_error: str | None = None
        try:
            answer = llm.chat([
                {"role": "system", "content": system},
                {"role": "user", "content": user_prompt},
            ])
        except Exception as exc:
            llm_error = str(exc)
            answer = self._fallback_answer(query, tool_results, contexts)

        model_answer = answer
        snapshot_parts: list[str] = []
        if vision_result and vision_result.get("text"):
            snapshot_parts.append(
                f"【户型图解读（视觉模型 {vision_result['model']} 生成，属图面事实，非投资结论）】\n"
                + vision_result["text"]
            )
        data_snapshot = self._data_snapshot(tool_results)
        if data_snapshot:
            snapshot_parts.append(data_snapshot)
        snapshot = "\n\n".join(snapshot_parts)
        if snapshot:
            # 模型有时会自己补一个【模型分析】标题，避免和代码加的那次重复
            body = answer.lstrip()
            if body.startswith("【模型分析】"):
                body = body[len("【模型分析】"):].lstrip()
            answer = snapshot + "\n\n【模型分析】\n" + body
        if vision_result and not vision_result.get("ok"):
            answer = f"【图片未能识别】{vision_result.get('error')}\n\n" + answer
        if DISCLAIMER not in answer:
            answer = answer.rstrip() + "\n\n以上仅为研究参考，不构成投资建议。"

        memory.append_message(session_id, "user", query + ("（附户型图）" if image else ""))
        memory.append_message(session_id, "assistant", answer)
        preference_saved = memory.remember_preferences(session_id, query)

        evaluation = evolution.evaluate(query, answer, contexts, tool_results, facts, freshness)
        evo_result = evolution.maybe_evolve(query, answer, evaluation, feedback)
        memory.log_episode(session_id, query, answer, score=evaluation["total"], feedback=feedback)

        sources = [
            {
                "index": i + 1,
                "title": c["title"],
                "source": c["source"],
                "text": c["text"],
                "similarity": c["score"],
                "doc_type": c.get("doc_type", "methodology"),
                "published_at": c.get("published_at"),
                "url": c.get("url"),
                "as_of": c.get("as_of"),
            }
            for i, c in enumerate(contexts)
        ]
        return {
            "session_id": session_id,
            "query": query,
            "answer": answer,
            "model_answer": model_answer,
            "snapshot": snapshot,
            "sources": sources,
            "tool_calls": tool_calls,
            "tool_results": tool_results,
            "memories": memories,
            "facts": facts,
            "vision": vision_result,
            "freshness": freshness,
            "evaluation": evaluation,
            "evolution": evo_result,
            "policy_version": policy["version"],
            "preference_saved": preference_saved,
            "llm_error": llm_error,
            "model": settings.ollama_model,
        }

    def feedback(self, session_id: str, query: str, feedback: str) -> dict[str, Any]:
        """对上一条回答补充反馈，触发一次针对性的 RSL 迭代。"""
        policy = evolution.current()
        contexts = rag.retrieve(query, int(policy.get("rag_top_k", settings.rag_top_k)))
        with db.get_conn() as conn:
            row = conn.execute(
                "SELECT answer FROM episodes WHERE session_id=? AND query=? ORDER BY id DESC LIMIT 1",
                (session_id, query),
            ).fetchone()
        answer = row["answer"] if row else ""
        evaluation = evolution.evaluate(query, answer, contexts, [])
        result = evolution.maybe_evolve(query, answer, evaluation, feedback)
        memory.log_episode(session_id, f"反馈：{query}", feedback, score=evaluation["total"], feedback=feedback)
        return result


agent = EstateAgent()
