"""结算资产守恒：结算后份额必须归零，兑付只进 realized + 积分，不能重复计算资产。"""
from __future__ import annotations

import pytest

from app import auth, db, market
from conftest import make_market, make_position, make_user


def _snapshot(user_id: int, market_id: int) -> dict:
    with db.get_conn() as conn:
        user = conn.execute("SELECT credits FROM users WHERE id=?", (user_id,)).fetchone()
        pos = conn.execute(
            "SELECT yes_shares, no_shares, spent, realized FROM positions WHERE user_id=? AND market_id=?",
            (user_id, market_id),
        ).fetchone()
        mkt = conn.execute("SELECT status, outcome, resolved_by FROM markets WHERE id=?", (market_id,)).fetchone()
        ledger = conn.execute(
            "SELECT COUNT(*) AS n FROM credit_ledger WHERE user_id=? AND ref=?",
            (user_id, f"market:{market_id}"),
        ).fetchone()["n"]
    return {
        "credits": user["credits"],
        "yes": pos["yes_shares"], "no": pos["no_shares"],
        "spent": pos["spent"], "realized": pos["realized"],
        "status": mkt["status"], "outcome": mkt["outcome"], "by": mkt["resolved_by"],
        "ledger": ledger,
    }


def test_settle_yes_pays_once_and_zeroes_shares():
    u = make_user("winner@test.local", "赢家", credits=1000)
    mid = make_market("settle-yes")
    make_position(u["id"], mid, yes=12, no=3, spent=15)

    result = market.settle(mid, "YES", "测试判定", by="oracle")
    assert result["outcome"] == "YES"
    assert result["winners"] == 1
    assert result["paid"] == 12

    s = _snapshot(u["id"], mid)
    assert s["status"] == "resolved" and s["outcome"] == "YES"
    assert s["by"] == "oracle"
    assert (s["yes"], s["no"]) == (0.0, 0.0), "结算后持仓必须归零，否则组合资产会重复计算"
    assert s["realized"] == 12.0, "兑付必须计入 realized"
    assert s["spent"] == 15.0, "原始投入保留用于算 PnL"
    assert s["credits"] == 1012 and s["ledger"] == 1, "积分只加一次"


def test_settle_no_pays_no_shares_only():
    u = make_user("no-side@test.local", "否方", credits=1000)
    mid = make_market("settle-no")
    make_position(u["id"], mid, yes=8, no=5, spent=13)

    market.settle(mid, "NO", "测试判定")
    s = _snapshot(u["id"], mid)
    assert s["realized"] == 5.0
    assert s["credits"] == 1005
    assert (s["yes"], s["no"]) == (0.0, 0.0)


def test_settle_is_idempotent_rejects_second_call():
    u = make_user("twice@test.local", "二次", credits=1000)
    mid = make_market("settle-twice")
    make_position(u["id"], mid, yes=10, no=0, spent=10)
    market.settle(mid, "YES", "首次")
    with pytest.raises(Exception, match="已结算"):
        market.settle(mid, "YES", "重复")


def test_settle_rejects_open_market_before_close():
    make_user("early@test.local", "提前", credits=1000)
    mid = make_market("settle-early", status="open", close_days_ago=-2, resolve_days_ago=-3)
    with pytest.raises(Exception, match="交易中"):
        market.settle(mid, "YES", "提前兑付")


def test_portfolio_does_not_double_count_after_settle():
    """结算后 open_pnl 应归零，total_pnl 才是已实现收益。"""
    u = make_user("pnl@test.local", "盈亏", credits=1000)
    mid = make_market("settle-pnl")
    make_position(u["id"], mid, yes=10, no=0, spent=10)
    market.settle(mid, "YES", "测试")
    data = market.portfolio(u["id"])
    assert data["total_pnl"] >= 0
    assert abs(data["open_pnl"]) < 1e-6, "已结算份额不能再按概率计入浮动盈亏"
