"""预言机判定时序：观测点选择、新鲜度闸门、期次折算、同比基期。全部离线，不联网。"""
from __future__ import annotations

from datetime import date

import pytest

from app import oracle


def test_value_at_takes_last_observation_on_or_before_cutoff():
    rows = [
        (date(2025, 1, 1), 100.0),
        (date(2025, 2, 1), 110.0),
        (date(2025, 3, 1), 120.0),
    ]
    assert oracle._value_at(rows, date(2025, 2, 15)) == (date(2025, 2, 1), 110.0)
    assert oracle._value_at(rows, date(2025, 2, 1)) == (date(2025, 2, 1), 110.0)
    assert oracle._value_at(rows, date(2024, 12, 31)) is None


@pytest.mark.parametrize("period,expected", [
    ("2024", date(2024, 12, 31)),
    ("2024-Q1", date(2024, 3, 31)),
    ("2024-Q4", date(2024, 12, 31)),
    ("2024-02", date(2024, 2, 29)),   # 闰年 2 月末不能错算成 3 月
    ("2023-02", date(2023, 2, 28)),
    ("2024-12-31", date(2024, 12, 31)),
    ("bad", None),
])
def test_period_to_date_folds_to_period_end(period, expected):
    assert oracle._period_to_date(period) == expected


def test_parse_rule_rejects_bad_inputs():
    base = {"provider": "fred", "series": "CPIAUCSL", "as_of": "2026-01-31",
            "transform": "last", "op": ">", "threshold": 3}
    with pytest.raises(ValueError, match="provider"):
        oracle.parse_rule({**base, "provider": "unknown"})
    with pytest.raises(ValueError, match="as_of"):
        oracle.parse_rule({**base, "as_of": "not-a-date"})
    with pytest.raises(ValueError, match="transform"):
        oracle.parse_rule({**base, "transform": "bad"})
    with pytest.raises(ValueError, match="op"):
        oracle.parse_rule({**base, "op": "=="})
    with pytest.raises(ValueError, match="threshold"):
        oracle.parse_rule({**base, "threshold": "abc"})
    with pytest.raises(ValueError):
        oracle.parse_rule({**base, "provider": "dbnomics", "dataset": "BIS"})


def test_parse_rule_keeps_dbnomics_series_case():
    rule = oracle.parse_rule({"provider": "dbnomics", "dataset": "BIS/WS_SPP",
                              "series": "Q.SG.N.628", "as_of": "2026-01-31",
                              "op": ">", "threshold": 1})
    assert rule["series"] == "Q.SG.N.628", "DBnomics 序列码大小写敏感，不能擅自大写"
    assert rule["max_lag_days"] == 30


def test_judge_blocks_stale_observation(monkeypatch):
    """max_lag_days 是防「用未发布数据提前兑付」的闸门，必须挡住。"""
    rows = [(date(2025, 8, 1), 100.0), (date(2025, 10, 1), 105.0)]
    monkeypatch.setattr(oracle, "_series_rows", lambda rule, force=False: rows)
    rule = oracle.parse_rule({"provider": "fred", "series": "TEST", "as_of": "2026-01-31",
                              "transform": "last", "op": ">", "threshold": 1,
                              "max_lag_days": 30})
    result = oracle.judge(rule)
    assert result["status"] == "unavailable"
    assert result["outcome"] is None
    assert "上限 30 天" in result["evidence"]


def test_judge_accepts_fresh_observation(monkeypatch):
    rows = [(date(2026, 1, 15), 4.5)]
    monkeypatch.setattr(oracle, "_series_rows", lambda rule, force=False: rows)
    rule = oracle.parse_rule({"provider": "fred", "series": "TEST", "as_of": "2026-01-31",
                              "transform": "last", "op": ">", "threshold": 4.0,
                              "max_lag_days": 30, "unit": "%"})
    result = oracle.judge(rule)
    assert result["status"] == "resolved"
    assert result["outcome"] == "YES"
    assert "2026-01-15" in result["evidence"]


def test_judge_yoy_uses_explicit_base_period(monkeypatch):
    """基期可能不是整 12 个月（缺月），依据里必须写明基期与间隔，不能谎称同比。"""
    rows = [(date(2024, 10, 1), 100.0), (date(2025, 11, 1), 104.08)]
    monkeypatch.setattr(oracle, "_series_rows", lambda rule, force=False: rows)
    rule = oracle.parse_rule({"provider": "fred", "series": "TEST", "as_of": "2025-11-30",
                              "transform": "yoy", "op": ">", "threshold": 3.0,
                              "max_lag_days": 60, "unit": "%"})
    result = oracle.judge(rule)
    assert result["status"] == "resolved"
    assert result["outcome"] == "YES"
    assert "基期" in result["evidence"] and "13" in result["evidence"]


def test_judge_yoy_without_base_is_unavailable(monkeypatch):
    monkeypatch.setattr(oracle, "_series_rows",
                        lambda rule, force=False: [(date(2025, 11, 1), 104.0)])
    rule = oracle.parse_rule({"provider": "fred", "series": "TEST", "as_of": "2025-11-30",
                              "transform": "yoy", "op": ">", "threshold": 3.0})
    result = oracle.judge(rule)
    assert result["status"] == "unavailable"
    assert "基期" in result["evidence"]


def test_judge_no_rows_is_unavailable(monkeypatch):
    monkeypatch.setattr(oracle, "_series_rows", lambda rule, force=False: [])
    rule = oracle.parse_rule({"provider": "fred", "series": "TEST", "as_of": "2026-01-31",
                              "op": ">", "threshold": 1})
    assert oracle.judge(rule)["status"] == "unavailable"
