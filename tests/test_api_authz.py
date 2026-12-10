"""接口级鉴权：管理端必须管理员 + 结算必须令牌 + 隐藏市场对外不可见。"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import auth, db
from app.api import app
from conftest import make_market, make_position, make_user, session_token


@pytest.fixture
def client():
    # 不进 with：避免 lifespan 触发 bootstrap/种子/调度器污染测试库
    return TestClient(app)


ADMIN_PATHS = [
    ("GET", "/api/admin/overview"),
    ("GET", "/api/admin/moderation/queue"),
    ("GET", "/api/admin/markets"),
    ("GET", "/api/admin/oracle/catalog"),
    ("GET", "/api/admin/audit/export"),
    ("GET", "/api/admin/markets/1/rule"),
]


@pytest.mark.parametrize("method,path", ADMIN_PATHS)
def test_anonymous_cannot_read_admin(client, method, path):
    assert client.request(method, path).status_code == 401


@pytest.mark.parametrize("method,path", ADMIN_PATHS)
def test_normal_user_cannot_read_admin(client, method, path):
    u = make_user("guest@test.local", "普通用户")
    client.cookies.set(auth.COOKIE_NAME, session_token(u["id"]))
    assert client.request(method, path).status_code == 403


def test_admin_can_read_admin(client):
    admin = make_user("boss@test.local", "管理员", role="admin")
    client.cookies.set(auth.COOKIE_NAME, session_token(admin["id"]))
    assert client.get("/api/admin/overview").status_code == 200


def test_settle_endpoint_requires_confirm_token(client):
    admin = make_user("settler@test.local", "结算员", role="admin")
    make_market("api-settle")
    client.cookies.set(auth.COOKIE_NAME, session_token(admin["id"]))
    r = client.post("/api/market/markets/1/settle", json={"outcome": "YES", "source": "测试"})
    assert r.status_code == 428


def test_hidden_market_is_404_to_public(client):
    mid = make_market("hidden-one", visibility="hidden")
    assert client.get(f"/api/market/markets/{mid}").status_code == 404
    assert mid not in [m["id"] for m in
                       client.get("/api/market/markets?status=all").json()["items"]]


def test_hidden_market_visible_to_admin(client):
    admin = make_user("hidden-admin@test.local", "隐藏管理员", role="admin")
    mid = make_market("hidden-two", visibility="hidden")
    client.cookies.set(auth.COOKIE_NAME, session_token(admin["id"]))
    items = client.get("/api/admin/markets").json()["items"]
    assert any(m["id"] == mid for m in items)


def test_prepare_requires_admin(client):
    u = make_user("prep@test.local", "准备者")
    client.cookies.set(auth.COOKIE_NAME, session_token(u["id"]))
    r = client.post("/api/admin/confirm/prepare",
                    json={"intent": "market_settle", "payload": {"market_id": 1, "outcome": "YES"}})
    assert r.status_code == 403
