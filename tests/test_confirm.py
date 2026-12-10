"""二次确认令牌：一次性、绑管理员、绑参数、过期失效。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app import confirm, db
from conftest import make_market, make_position, make_user


@pytest.fixture
def market_id():
    return make_market("confirm-target")


def _payload(mid: int, outcome: str = "YES") -> dict:
    return {"market_id": mid, "outcome": outcome, "source": "x"}


def _insert_token(token: str, admin_id: int, intent: str, fingerprint: str,
                  expires: str, summary: str = "测试摘要") -> None:
    with db.get_conn() as conn:
        conn.execute(
            "INSERT INTO admin_confirmations(token, admin_id, intent, fingerprint, summary, expires_at, created_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (token, admin_id, intent, fingerprint, summary, expires, db.now()),
        )


def test_prepare_then_consume_success(market_id):
    payload = _payload(market_id)
    prep = confirm.prepare(1, "market_settle", payload)
    assert prep["token"] and prep["ttl_seconds"] == 300
    assert "获胜" in prep["summary"]
    ok = confirm.consume(prep["token"], 1, "market_settle", payload)
    assert ok["intent"] == "market_settle"


def test_no_token_is_rejected(market_id):
    with pytest.raises(Exception) as exc:
        confirm.consume(None, 1, "market_settle", _payload(market_id))
    assert exc.value.status == 428


def test_token_cannot_be_replayed(market_id):
    payload = _payload(market_id)
    prep = confirm.prepare(1, "market_settle", payload)
    confirm.consume(prep["token"], 1, "market_settle", payload)
    with pytest.raises(Exception, match="已使用"):
        confirm.consume(prep["token"], 1, "market_settle", payload)


def test_token_cannot_be_reused_with_different_payload(market_id):
    prep = confirm.prepare(1, "market_settle", _payload(market_id))
    with pytest.raises(Exception, match="不匹配"):
        confirm.consume(prep["token"], 1, "market_settle", _payload(market_id, "NO"))
    # 第一次失败也应该作废，不允许拿同一个令牌继续试
    with pytest.raises(Exception, match="已使用|不存在"):
        confirm.consume(prep["token"], 1, "market_settle", _payload(market_id))


def test_token_is_bound_to_admin(market_id):
    payload = _payload(market_id)
    prep = confirm.prepare(1, "market_settle", payload)
    with pytest.raises(Exception) as exc:
        confirm.consume(prep["token"], 2, "market_settle", payload)
    assert exc.value.status == 403


def test_expired_token_is_rejected(market_id):
    past = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(timespec="seconds")
    payload = _payload(market_id)
    fp = confirm._fingerprint("market_settle", payload)
    _insert_token("expired-token", 1, "market_settle", fp, past)
    with pytest.raises(Exception, match="过期"):
        confirm.consume("expired-token", 1, "market_settle", payload)
    with db.get_conn() as conn:
        assert conn.execute("SELECT COUNT(*) AS n FROM admin_confirmations WHERE token='expired-token'").fetchone()["n"] == 0


def test_unknown_intent_rejected():
    with pytest.raises(Exception, match="未知"):
        confirm.prepare(1, "drop_database", {})


def test_summary_comes_from_db_not_client_text():
    u = make_user("summary@test.local", "摘要", credits=1000)
    mid = make_market("confirm-summary")
    make_position(u["id"], mid, yes=17, no=0, spent=17)
    payload = {"market_id": mid, "outcome": "YES", "source": "任意客户端文案"}
    prep = confirm.prepare(1, "market_settle", payload)
    assert "17" in prep["summary"], "摘要必须读出真实获胜份额，不能信前端文本"
