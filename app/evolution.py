"""RSL 递归自进化层。

边界说明：只迭代「提示规则 / 检索参数 / 评分权重」，通过版本化策略、代理评估、
晋升或回滚与审计日志实现可追溯的自我改进；不修改大模型参数，不做在线微调。
"""
from __future__ import annotations

import copy
import json
import re
from typing import Any

from . import db
from .config import settings
from .llm import llm
from .memory import memory

DISCLAIMER = "不构成投资建议"
CITATION_MARKERS = ("【", "[来源", "来源：", "来源:")
NEGATIVE_FEEDBACK = ("差", "不准", "不够", "没用", "错误", "不对", "敷衍", "太长", "太短", "补充", "不具体")

RULES: dict[str, str] = {
    "facts": "必须严格使用【硬性事实】中的排序与分数，不得凭常识改写结论；与直觉不同时说明这是模型评分口径。",
    "realtime": "必须原样写出实时数据的数据截止日期、房价指数数值及其日期、来源，不得只写“2025年”这类模糊表述。",
    "news": "引用最新新闻时必须写出发布日期与来源，不得把方法文档或知识库内容当作新闻。",
    "no_conflict": "不得编造数据快照之外的日期或数值；如引用历史数据，必须来自给定资料并注明来源。",
    "citation": "回答中必须用【1】【2】等真实编号标注引用来源，且至少引用两条不同资料，禁止输出【n】占位符。",
    "disclaimer": "结尾必须包含固定免责声明：以上仅为研究参考，不构成投资建议。",
    "structure": "至少给出三点具体分析，每一点必须包含指标名称与具体数值。",
    "grounding": "只使用给定资料与工具结果中的事实；资料不足时明确说明信息缺口。",
    "quality": "当用户关注优质地段时，优先解释通勤、教育、治安与人口流入的证据。",
}


class EvolutionLayer:
    def current(self) -> dict[str, Any]:
        with db.get_conn() as conn:
            row = conn.execute("SELECT version, config_json FROM policies WHERE active=1 ORDER BY version DESC LIMIT 1").fetchone()
        config = json.loads(row["config_json"]) if row else copy.deepcopy(db.DEFAULT_POLICY)
        config.setdefault("rules", [])
        config.setdefault("weights", copy.deepcopy(db.DEFAULT_POLICY["weights"]))
        config["version"] = row["version"] if row else 1
        return config

    def system_prompt(self) -> str:
        policy = self.current()
        rules = policy.get("rules") or []
        return (
            "你是全球房地产投资研究助手，面向普通购房者提供基于指标的可解释分析。\n"
            "严格区分事实与判断，不承诺收益，不给出确定性投资指令。\n"
            + policy.get("prompt_extra", "")
            + ("\n当前生效的进化规则：" + " ".join(f"({i+1}){r}" for i, r in enumerate(rules)) if rules else "")
        )

    @staticmethod
    def _facts_consistent(answer: str, facts: dict[str, Any] | None) -> bool:
        if not facts or not facts.get("ranking"):
            return True
        tokens = facts.get("winner_tokens") or []
        if tokens and not any(token and token in answer for token in tokens):
            return False
        top_score = str(facts.get("top_score", ""))
        if top_score and top_score not in answer:
            return False
        for loser in facts.get("loser_tokens", []):
            for match in re.finditer(rf"{re.escape(loser)}[^。；\n]{{0,30}}(更高|优于|更适合|高于|胜过)", answer):
                clause = answer[max(0, match.start() - 30):match.end()]
                if not any(token in clause for token in tokens):
                    return False
        return True

    @staticmethod
    def _date_present(answer: str, value: str | None) -> bool:
        if not value:
            return False
        for candidate in {value, value[:10], value[:7], value[:4]}:
            if candidate and candidate in answer:
                return True
        return False

    @staticmethod
    def _full_dates(text: str) -> set[str]:
        """抽取完整日期并归一化为 YYYY-MM-DD。"""
        dates: set[str] = set()
        for match in re.finditer(r"(20\d{2})[-/年.](\d{1,2})[-/月.](\d{1,2})日?", text):
            dates.add(f"{match.group(1)}-{int(match.group(2)):02d}-{int(match.group(3)):02d}")
        return dates

    def _date_conflict(self, answer: str, facts: dict[str, Any] | None) -> bool:
        allowed: set[str] = set()
        for value in (facts or {}).get("allowed_dates", []):
            allowed |= self._full_dates(str(value))
        found = self._full_dates(answer)
        if not found or not allowed:
            return True
        return not (found - allowed)

    def _heuristic_checks(
        self,
        answer: str,
        contexts: list[dict[str, Any]],
        tool_results: list[dict[str, Any]],
        facts: dict[str, Any] | None = None,
        freshness: dict[str, Any] | None = None,
    ) -> tuple[list[dict[str, Any]], float]:
        minimum = int(self.current().get("min_answer_chars", 120))
        has_numbers = bool(re.search(r"\d+(\.\d+)?\s*(%|倍|分|年)?", answer))
        realtime_as_of = (facts or {}).get("realtime_as_of")
        realtime_values = (facts or {}).get("realtime_values") or []
        realtime_ok = True
        if realtime_as_of or realtime_values:
            realtime_ok = self._date_present(answer, realtime_as_of) and any(
                str(value) in answer for value in realtime_values
            )
        news_dates = (facts or {}).get("news_dates") or []
        news_ok = True if not news_dates else any(date in answer for date in news_dates)
        checks = [
            {"name": "事实一致", "passed": self._facts_consistent(answer, facts), "detail": "排序与分数是否和工具结果一致"},
            {"name": "内容充分", "passed": len(answer) >= minimum, "detail": f"字数 {len(answer)} / 门槛 {minimum}"},
            {"name": "来源标注", "passed": any(marker in answer for marker in CITATION_MARKERS) and "【n】" not in answer,
             "detail": "是否使用真实来源编号（禁止【n】占位符）"},
            {"name": "风险提示", "passed": DISCLAIMER in answer, "detail": "是否包含免责声明"},
            {"name": "指标支撑", "passed": has_numbers, "detail": "是否出现具体数值"},
            {"name": "证据可用", "passed": bool(contexts or tool_results), "detail": f"资料 {len(contexts)} 条 / 工具 {len(tool_results)} 条"},
        ]
        if (facts or {}).get("allowed_dates"):
            checks.append({
                "name": "数据无冲突",
                "passed": self._date_conflict(answer, facts),
                "detail": "是否出现数据快照之外的完整日期",
            })
        if realtime_as_of or realtime_values:
            checks.append({
                "name": "实时标注",
                "passed": realtime_ok,
                "detail": f"是否写出截止日期与实时数值（{realtime_as_of or '未触发'}）",
            })
        if news_dates:
            checks.append({
                "name": "新闻标注",
                "passed": news_ok,
                "detail": f"是否写出至少一个新闻发布日期（{news_dates[:1]}）",
            })
        score = round(10.0 * sum(1 for item in checks if item["passed"]) / len(checks), 2)
        return checks, score

    def _llm_critique(self, query: str, answer: str, contexts: list[dict[str, Any]]) -> float | None:
        context_text = "\n".join(f"[{i+1}] {c['text'][:300]}" for i, c in enumerate(contexts[:3]))
        prompt = (
            "你是质量评审员。请只输出 JSON，不要输出其他文字。\n"
            "评估下面回答的 groundedness(依据充分性)、coverage(问题覆盖度)、clarity(表达清晰度)，各 0-10 分。\n"
            f"问题：{query}\n参考资料：{context_text or '（无）'}\n回答：{answer[:1800]}\n"
            '输出格式：{"groundedness": 8, "coverage": 7, "clarity": 8}'
        )
        try:
            raw = llm.chat([{"role": "user", "content": prompt}], temperature=0.0, max_tokens=200)
            match = re.search(r"\{.*?\}", raw, re.S)
            if not match:
                return None
            data = json.loads(match.group(0))
            values = [float(data[k]) for k in ("groundedness", "coverage", "clarity") if k in data]
            return sum(values) / len(values) if len(values) == 3 else None
        except Exception:
            return None

    def evaluate(
        self,
        query: str,
        answer: str,
        contexts: list[dict[str, Any]],
        tool_results: list[dict[str, Any]],
        facts: dict[str, Any] | None = None,
        freshness: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        checks, heuristic = self._heuristic_checks(answer, contexts, tool_results, facts, freshness)
        critique = self._llm_critique(query, answer, contexts)
        raw_total = 0.65 * heuristic + 0.35 * critique if critique is not None else float(heuristic)
        total = round(min(10.0, raw_total), 2)
        return {
            "total": total,
            "heuristic": heuristic,
            "critique": critique,
            "checks": checks,
            "threshold": self.current().get("score_threshold", settings.score_threshold),
        }

    def _propose(self, policy: dict[str, Any], evaluation: dict[str, Any], feedback: str | None) -> dict[str, Any]:
        candidate = copy.deepcopy(policy)
        candidate.setdefault("rules", [])
        failed = {item["name"] for item in evaluation["checks"] if not item["passed"]}
        reasons: list[str] = []

        if "事实一致" in failed:
            candidate["rules"] = list(dict.fromkeys([RULES["facts"]] + candidate["rules"]))
            reasons.append("结论与工具数据不一致 → 强制使用硬性事实")
        if "数据无冲突" in failed:
            candidate["rules"] = list(dict.fromkeys([RULES["no_conflict"]] + candidate["rules"]))
            reasons.append("出现快照之外的日期 → 禁止编造日期/数值")
        if "实时标注" in failed:
            candidate["rules"] = list(dict.fromkeys([RULES["realtime"]] + candidate["rules"]))
            reasons.append("未写出实时数据截止日期或数值 → 强化实时引用规则")
        if "新闻标注" in failed:
            candidate["rules"] = list(dict.fromkeys([RULES["news"]] + candidate["rules"]))
            reasons.append("未写出新闻发布日期 → 强化新闻标注规则")
        if "来源标注" in failed:
            candidate["rules"] = list(dict.fromkeys(candidate["rules"] + [RULES["citation"]]))
            reasons.append("缺失来源标注 → 增加引用规则")
        if "风险提示" in failed:
            candidate["rules"] = list(dict.fromkeys(candidate["rules"] + [RULES["disclaimer"]]))
            reasons.append("缺失免责声明 → 增加风险提示规则")
        if "内容充分" in failed:
            candidate["rules"] = list(dict.fromkeys(candidate["rules"] + [RULES["structure"]]))
            reasons.append("内容过短 → 增加结构化展开规则")
        if "指标支撑" in failed:
            candidate["rules"] = list(dict.fromkeys(candidate["rules"] + [RULES["grounding"]]))
            reasons.append("缺少指标数值 → 强化证据约束")
        if "证据可用" in failed:
            candidate["rag_top_k"] = min(8, int(candidate.get("rag_top_k", 4)) + 1)
            reasons.append("可用证据不足 → 检索条数 +1")
        if feedback and any(word in feedback for word in NEGATIVE_FEEDBACK):
            candidate["rules"] = list(dict.fromkeys(candidate["rules"] + [RULES["quality"]]))
            reasons.append("用户负反馈 → 强化地段质量证据")
        if not reasons:
            candidate["weights"]["quality"] = round(min(0.35, candidate["weights"].get("quality", 0.22) + 0.02), 3)
            reasons.append("质量接近阈值 → 微调地段质量权重")

        candidate["rules"] = candidate["rules"][-6:]
        return {"candidate": candidate, "reasons": reasons}

    def _proxy_utility(self, policy: dict[str, Any], failed: set[str], feedback: str | None) -> float:
        """轻量代理评估：对已知缺陷按规则可修复程度打分，避免每轮都调用大模型。"""
        rules = set(policy.get("rules") or [])
        utility = 0.0
        if "事实一致" in failed and RULES["facts"] in rules:
            utility += 2.0
        if "数据无冲突" in failed and RULES["no_conflict"] in rules:
            utility += 1.6
        if "实时标注" in failed and RULES["realtime"] in rules:
            utility += 1.8
        if "新闻标注" in failed and RULES["news"] in rules:
            utility += 1.4
        if "来源标注" in failed and RULES["citation"] in rules:
            utility += 1.5
        if "风险提示" in failed and RULES["disclaimer"] in rules:
            utility += 1.5
        if "内容充分" in failed and RULES["structure"] in rules:
            utility += 1.2
        if "指标支撑" in failed and RULES["grounding"] in rules:
            utility += 1.0
        if "证据可用" in failed:
            utility += 0.8 * (int(policy.get("rag_top_k", 4)) - 4)
        if feedback and any(word in feedback for word in NEGATIVE_FEEDBACK) and RULES["quality"] in rules:
            utility += 1.3
        if not failed:
            utility += policy["weights"].get("quality", 0.22)
        return round(utility, 2)

    def maybe_evolve(
        self,
        query: str,
        answer: str,
        evaluation: dict[str, Any],
        feedback: str | None = None,
    ) -> dict[str, Any]:
        policy = self.current()
        threshold = float(policy.get("score_threshold", settings.score_threshold))
        negative = bool(feedback and any(w in feedback for w in NEGATIVE_FEEDBACK))
        if not settings.auto_evolve:
            return {"action": "disabled", "reason": "AUTO_EVOLVE=false", "version": policy["version"]}
        critical_failed = any(
            item["name"] in {"事实一致", "来源标注", "风险提示", "指标支撑", "实时标注", "新闻标注", "数据无冲突"} and not item["passed"]
            for item in evaluation["checks"]
        )
        if evaluation["total"] >= threshold and not negative and not critical_failed:
            return {"action": "keep", "version": policy["version"], "score": evaluation["total"]}

        proposal = self._propose(policy, evaluation, feedback)
        candidate = proposal["candidate"]
        failed = {item["name"] for item in evaluation["checks"] if not item["passed"]}
        before = self._proxy_utility(policy, failed, feedback)
        after = self._proxy_utility(candidate, failed, feedback)

        prompt_changed = candidate.get("rules") != policy.get("rules")
        if prompt_changed and not settings.approve_prompt_changes:
            decision = "pending_approval"
        elif after > before:
            decision = "promoted"
        else:
            decision = "rolled_back"

        version = int(policy["version"]) + 1
        with db.get_conn() as conn:
            if decision == "promoted":
                conn.execute("UPDATE policies SET active=0 WHERE active=1")
                conn.execute(
                    "INSERT INTO policies(version, config_json, note, active, created_at) VALUES (?,?,?,?,?)",
                    (version, json.dumps(candidate, ensure_ascii=False), "；".join(proposal["reasons"]), 1, db.now()),
                )
            conn.execute(
                """INSERT INTO evolution_log(version, reason, before_json, after_json,
                                            eval_before, eval_after, decision, created_at)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (
                    version if decision == "promoted" else policy["version"],
                    "；".join(proposal["reasons"]) or f"评分 {evaluation['total']} 低于阈值 {threshold}",
                    json.dumps(policy, ensure_ascii=False),
                    json.dumps(candidate, ensure_ascii=False),
                    before, after, decision, db.now(),
                ),
            )

        if decision != "keep":
            memory.save_lesson(
                f"问题类型={list(failed) or ['质量接近阈值']}；评分={evaluation['total']}；调整={proposal['reasons']}；决策={decision}",
                evaluation["total"],
            )
        return {
            "action": decision,
            "version": policy["version"] if decision != "promoted" else version,
            "from_version": policy["version"],
            "to_version": version if decision == "promoted" else policy["version"],
            "score": evaluation["total"],
            "reasons": proposal["reasons"],
            "eval_before": before,
            "eval_after": after,
        }

    def status(self) -> dict[str, Any]:
        policy = self.current()
        with db.get_conn() as conn:
            logs = conn.execute(
                "SELECT version, reason, decision, eval_before, eval_after, created_at FROM evolution_log ORDER BY id DESC LIMIT 8"
            ).fetchall()
            counts = conn.execute(
                "SELECT decision, COUNT(*) AS n FROM evolution_log GROUP BY decision"
            ).fetchall()
        return {
            "active_version": policy["version"],
            "policy": policy,
            "rule_count": len(policy.get("rules") or []),
            "decisions": {row["decision"]: row["n"] for row in counts},
            "recent_logs": [dict(row) for row in logs],
            "auto_evolve": settings.auto_evolve,
            "approve_prompt_changes": settings.approve_prompt_changes,
            "scope": "提示规则/检索参数/评分权重；不修改模型参数",
        }


evolution = EvolutionLayer()
