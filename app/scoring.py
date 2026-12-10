"""可解释的地段评分引擎：归一化 → 分组加权 → 0~100 分与逐项依据。"""
from __future__ import annotations

from typing import Any

from .data.sample_data import METRIC_DEFINITIONS

# (min, max, good) 用于把原始指标线性映射到 0~1 的「越大约好」分数
NORMALIZATION: dict[str, tuple[float, float, str]] = {
    "price_to_rent": (10, 60, "low"),
    "gross_yield": (1, 8, "high"),
    "price_to_income": (5, 40, "low"),
    "vacancy": (1, 15, "low"),
    "pop_growth": (-1, 5, "high"),
    "infra": (0, 10, "high"),
    "school": (0, 10, "high"),
    "safety": (0, 10, "high"),
    "liquidity": (0, 10, "high"),
    "affordability": (0, 10, "high"),
    "regulatory_risk": (0, 10, "low"),
    "climate": (0, 10, "high"),
}

GROUPS: dict[str, dict[str, Any]] = {
    "value": {"label": "估值与租售比", "metrics": ["price_to_rent", "price_to_income"], "reason": "租售比与房价收入比越低，估值越友好"},
    "yield": {"label": "现金流回报", "metrics": ["gross_yield"], "reason": "毛租金回报率决定持有期现金流"},
    "demand": {"label": "需求动能", "metrics": ["vacancy", "pop_growth"], "reason": "低空置率与人口流入支撑租赁需求"},
    "quality": {"label": "地段质量", "metrics": ["infra", "school", "safety"], "reason": "通勤、教育与治安构成优质地段的核心"},
    "liquidity": {"label": "流动性", "metrics": ["liquidity"], "reason": "成交活跃度决定退出能力"},
    "affordability": {"label": "可负担性", "metrics": ["affordability"], "reason": "决定目标买家与租客池的广度"},
    "risk": {"label": "风险调整", "metrics": ["regulatory_risk", "climate"], "reason": "政策风险与气候韧性影响长期持有成本"},
}

GROUP_LABELS = {key: value["label"] for key, value in GROUPS.items()}


def _clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


def normalize(metric: str, value: float | None) -> float | None:
    spec = NORMALIZATION.get(metric)
    if spec is None or value is None:
        return None
    low, high, direction = spec
    ratio = _clamp((float(value) - low) / (high - low))
    return 1.0 - ratio if direction == "low" else ratio


def score_location(location: dict[str, Any], weights: dict[str, float] | None = None) -> dict[str, Any]:
    """对单个地段评分。weights 覆盖默认权重后自动归一化。"""
    raw_weights = dict(weights or {k: 1.0 for k in GROUPS})
    total_w = sum(max(0.0, float(v)) for v in raw_weights.values()) or 1.0
    normalized_weights = {k: max(0.0, float(v)) / total_w for k, v in raw_weights.items()}

    metrics = location.get("metrics") or {}
    breakdown: list[dict[str, Any]] = []
    final = 0.0

    for group_key, group in GROUPS.items():
        values = [normalize(m, metrics.get(m)) for m in group["metrics"]]
        values = [v for v in values if v is not None]
        group_score = sum(values) / len(values) if values else 0.0
        contribution = group_score * normalized_weights.get(group_key, 0.0) * 100
        final += contribution
        detail = []
        for metric in group["metrics"]:
            value = metrics.get(metric)
            if value is None:
                continue
            detail.append({
                "key": metric,
                "label": METRIC_DEFINITIONS.get(metric, {}).get("label", metric),
                "value": value,
                "unit": METRIC_DEFINITIONS.get(metric, {}).get("unit", ""),
                "normalized": round((normalize(metric, value) or 0.0) * 100, 1),
            })
        breakdown.append({
            "group": group_key,
            "label": group["label"],
            "score": round(group_score * 100, 1),
            "weight": round(normalized_weights.get(group_key, 0.0), 3),
            "contribution": round(contribution, 1),
            "reason": group["reason"],
            "metrics": detail,
        })

    ranked = sorted(breakdown, key=lambda item: item["score"], reverse=True)
    strengths = [item["label"] for item in ranked[:2]]
    weaknesses = [item["label"] for item in ranked[-2:]]

    return {
        "id": location.get("id"),
        "name": f"{location.get('country', '')}·{location.get('city', '')}·{location.get('neighborhood', '')}".strip("·"),
        "score": round(final, 1),
        "grade": "A" if final >= 75 else "B" if final >= 62 else "C" if final >= 50 else "D",
        "breakdown": breakdown,
        "strengths": strengths,
        "watchouts": weaknesses,
        "weights": {k: round(v, 3) for k, v in normalized_weights.items()},
        "disclaimer": "示例数据与研究模型，不构成投资建议。",
    }
