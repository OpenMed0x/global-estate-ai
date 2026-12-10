"""FastAPI 服务：账户、研究对话、投资者广场、预测市场与静态页面。

鉴权模型
- 会话令牌存 HttpOnly Cookie（SameSite=Lax），服务端仅保存 SHA-256 摘要；
- 所有研究对话/记忆以 `u<user_id>` 为命名空间，客户端传入的 session_id 一律忽略；
- 管理端接口（市场结算）要求 role=admin。
"""
from __future__ import annotations

import json
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from . import auth, change_audit, community, confirm, db, market, moderation, news, oracle, tools, vision
from .version import __version__
from .agent import agent
from .auth import AuthError
from .bootstrap import bootstrap
from .config import settings
from .data import get_source
from .data.realtime import refresh_all
from .evolution import evolution
from .llm import llm
from .memory import memory
from .rag import rag
from .scheduler import scheduler

STATIC_DIR = Path(__file__).resolve().parent / "static"
DISCLAIMER = "以上仅为研究参考，不构成投资建议。"


@asynccontextmanager
async def lifespan(_: FastAPI):
    bootstrap()
    auth.ensure_demo_account()
    auth.ensure_admin_account()
    community.seed_demo_content()
    market.seed_demo_markets()
    market.seed_rule_markets()
    scheduler.start()
    try:
        yield
    finally:
        scheduler.stop()


app = FastAPI(title="EstateIntel Agent", version=__version__, lifespan=lifespan)


@app.exception_handler(AuthError)
async def auth_error_handler(_: Request, exc: AuthError) -> JSONResponse:
    return JSONResponse(status_code=exc.status, content={"error": exc.message})


# ---------------------------------------------------------------- 鉴权依赖

def current_user(request: Request) -> dict | None:
    token = request.cookies.get(auth.COOKIE_NAME)
    if not token:
        header = request.headers.get("authorization", "")
        if header.lower().startswith("bearer "):
            token = header[7:].strip()
    return auth.user_from_token(token)


def require_user(request: Request) -> dict:
    user = current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="请先登录")
    return user


def require_admin(user: dict = Depends(require_user)) -> dict:
    if user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="需要管理员权限")
    return user


def _set_session(response: JSONResponse | RedirectResponse, token: str) -> None:
    response.set_cookie(
        auth.COOKIE_NAME,
        token,
        max_age=settings.session_days * 86400,
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
        path="/",
    )


def _me_payload(user: dict) -> dict:
    return {
        "user": user,
        "usage": auth.usage_snapshot(user),
        "plan": {
            "code": user["plan"],
            **{k: v for k, v in auth.PLANS.get(user["plan"], auth.PLANS["free"]).items()},
        },
        "plans": {code: {"code": code, **cfg} for code, cfg in auth.PLANS.items()},
        "ledger": auth.ledger(user["id"], 8),
        "namespace": auth.session_namespace(user["id"]),
        "plaza": community.plaza_stats(),
        "market": market.market_stats(),
        "billing_mode": "demo" if settings.billing_demo else "closed",
        # 仅管理员返回审核积压数，普通用户拿不到任何审核信息
        "moderation": moderation.stats() if user.get("role") == "admin" else None,
    }


# ---------------------------------------------------------------- 页面

@app.get("/")
def index(request: Request):
    if not current_user(request):
        return RedirectResponse("/login", status_code=302)
    return FileResponse(STATIC_DIR / "app.html")


@app.get("/login")
def login_page() -> FileResponse:
    return FileResponse(STATIC_DIR / "login.html")


@app.get("/app")
def app_page() -> FileResponse:
    return FileResponse(STATIC_DIR / "app.html")


@app.get("/map")
def map_page() -> HTMLResponse:
    """地段地图页：服务端注入最新评分与坐标，key 由服务端配置决定。"""
    html = (STATIC_DIR / "map.html").read_text(encoding="utf-8")
    payload = tools.list_locations()["items"]
    # 转义 < 防止数据里的 </script> 提前闭合 JSON 脚本块（XSS 纵深防御）
    locations_json = json.dumps(payload, ensure_ascii=False).replace("<", "\\u003c")
    html = html.replace("__LOCATIONS_JSON__", locations_json)
    if settings.tmap_key:
        html = html.replace(
            '{"mode":"proxy","key":""}',
            json.dumps({"mode": "key", "key": settings.tmap_key}, ensure_ascii=False),
            1,
        )
    return HTMLResponse(html)


@app.get("/api/map/config")
def map_config() -> dict:
    """只返回是否已配置 key，绝不回传 key 本身。"""
    return {"mode": "key" if settings.tmap_key else "proxy", "has_key": bool(settings.tmap_key)}


# ---------------------------------------------------------------- 账户

class RegisterRequest(BaseModel):
    email: str
    password: str
    nickname: str
    invite: str = ""


class LoginRequest(BaseModel):
    email: str
    password: str


class PrivacyRequest(BaseModel):
    show_positions: bool | None = None
    anonymous_by_default: bool | None = None
    allow_profile: bool | None = None
    hide_holdings_in_export: bool | None = None


class PlanRequest(BaseModel):
    plan: str
    code: str = ""


class DeleteRequest(BaseModel):
    password: str


@app.post("/api/auth/register")
def register(req: RegisterRequest, request: Request) -> JSONResponse:
    user = auth.register(req.email, req.password, req.nickname, req.invite)
    session = auth.login(req.email, req.password, request.headers.get("user-agent", ""), request.client.host if request.client else None)
    response = JSONResponse({"user": session["user"], "usage": auth.usage_snapshot(user)})
    _set_session(response, session["token"])
    return response


@app.post("/api/auth/login")
def login(req: LoginRequest, request: Request) -> JSONResponse:
    session = auth.login(req.email, req.password, request.headers.get("user-agent", ""), request.client.host if request.client else None)
    response = JSONResponse({"user": session["user"], "usage": auth.usage_snapshot(session["user"])})
    _set_session(response, session["token"])
    return response


@app.post("/api/auth/logout")
def logout(request: Request) -> JSONResponse:
    auth.logout(request.cookies.get(auth.COOKIE_NAME) or "")
    response = JSONResponse({"ok": True})
    response.delete_cookie(auth.COOKIE_NAME, path="/")
    return response


@app.get("/api/me")
def me(user: dict = Depends(require_user)) -> dict:
    return _me_payload(user)


@app.patch("/api/me/privacy")
def update_privacy(req: PrivacyRequest, user: dict = Depends(require_user)) -> dict:
    patch = {k: v for k, v in req.model_dump().items() if v is not None}
    privacy = auth.update_privacy(user["id"], patch)
    return {"privacy": privacy, "note": "隐私设置已即时生效，并记入隐私审计日志。"}


@app.get("/api/account/export")
def export_account(user: dict = Depends(require_user)) -> JSONResponse:
    payload = auth.export_data(user["id"])
    return JSONResponse(
        payload,
        headers={"Content-Disposition": f'attachment; filename="estateintel-export-{user["id"]}.json"'},
    )


@app.post("/api/account/delete")
def delete_account(req: DeleteRequest, user: dict = Depends(require_user)) -> JSONResponse:
    result = auth.delete_account(user["id"], req.password)
    response = JSONResponse(result)
    response.delete_cookie(auth.COOKIE_NAME, path="/")
    return response


@app.get("/api/billing/plans")
def billing_plans() -> dict:
    return {
        "plans": [{"code": code, **cfg} for code, cfg in auth.PLANS.items()],
        "mode": "demo" if settings.billing_demo else "closed",
        "note": "当前为演示订阅：不接真实支付。生产环境需接入持牌支付通道（微信支付/支付宝）并签署商户协议。",
    }


@app.post("/api/billing/upgrade")
def billing_upgrade(req: PlanRequest, user: dict = Depends(require_user)) -> dict:
    result = auth.upgrade(user["id"], req.plan, req.code)
    fresh = auth.get_user(user["id"]) or user
    return {**result, "user": fresh, "usage": auth.usage_snapshot(fresh)}


# ---------------------------------------------------------------- 研究对话

class ChatRequest(BaseModel):
    query: str
    session_id: str = "default"  # 兼容旧客户端，实际忽略
    image: str | None = None


class VisionRequest(BaseModel):
    image: str
    question: str = ""


class FeedbackRequest(BaseModel):
    query: str
    feedback: str
    session_id: str = "default"


class RefreshRequest(BaseModel):
    scope: str = "all"
    query: str | None = None


@app.post("/api/chat")
def chat(req: ChatRequest, user: dict = Depends(require_user)) -> dict:
    ns = auth.session_namespace(user["id"])
    auth.enforce_quota(user, "chat")
    if req.image:
        auth.enforce_quota(user, "vision")
    result = agent.ask(req.query, ns, image=req.image)
    if result.get("error"):
        return result
    auth.record_usage(user["id"], "chat")
    if req.image and (result.get("vision") or {}).get("ok"):
        auth.record_usage(user["id"], "vision")
    fresh = auth.get_user(user["id"]) or user
    result["quota"] = auth.usage_snapshot(fresh)
    result["namespace"] = ns
    return result


@app.post("/api/vision")
def vision_only(req: VisionRequest, user: dict = Depends(require_user)) -> dict:
    auth.enforce_quota(user, "vision")
    try:
        result = vision.analyze_image(req.image, req.question)
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    if result.get("ok"):
        auth.record_usage(user["id"], "vision")
    return result


@app.post("/api/feedback")
def feedback(req: FeedbackRequest, user: dict = Depends(require_user)) -> dict:
    return agent.feedback(auth.session_namespace(user["id"]), req.query, req.feedback)


@app.get("/api/cities")
def cities() -> dict:
    return tools.list_locations()


@app.get("/api/evolution")
def get_evolution(user: dict = Depends(require_user)) -> dict:
    return evolution.status()


@app.post("/api/refresh")
def refresh(req: RefreshRequest, user: dict = Depends(require_user)) -> dict:
    if req.scope == "news":
        result = news.ingest_news(req.query, 12) if req.query else news.refresh_default_news()
    elif req.scope == "macro":
        result = refresh_all(get_source().list_locations())
    else:
        result = tools.refresh_realtime_data(req.query)
    return {"scope": req.scope, "result": result}


@app.get("/api/news")
def get_news(query: str | None = None, limit: int = 5) -> dict:
    if query:
        return tools.fetch_latest_news(query, limit)
    items = news.latest_news(limit)
    return {
        "count": len(items),
        "items": [
            {
                "index": i + 1,
                "title": item["title"],
                "source": item["source"],
                "published_at": item.get("published_at"),
                "url": item.get("url"),
                "text": item.get("text", "")[:400],
            }
            for i, item in enumerate(items)
        ],
        "note": "新闻仅作为线索，需以官方公告与原始报道为准。",
    }


@app.get("/api/realtime")
def get_realtime(query: str) -> dict:
    return tools.get_realtime_context(query)


@app.get("/api/status")
def status() -> dict:
    evo = evolution.status()
    freshness = tools.get_freshness_status()
    return {
        "product": "EstateIntel Agent",
        "version": "0.2.0",
        "model": llm.model,
        "embed_model": llm.embed_model,
        "ollama": llm.health(),
        "data_source": settings.data_source,
        "rag": rag.stats(),
        "memory": memory.stats(),
        "realtime": freshness["realtime"],
        "news": freshness["news"],
        "realtime_enabled": settings.enable_realtime,
        "policy_version": evo["active_version"],
        "rule_count": evo["rule_count"],
        "evolution_decisions": evo["decisions"],
        "plaza": community.plaza_stats(),
        "market": {**market.market_stats(), "by_status": market.counts_by_status()},
        "scheduler": {
            "enabled": settings.scheduler_enabled,
            "running": scheduler.running,
            "interval": settings.scheduler_interval,
            "last_run_at": scheduler.status()["last_run_at"],
        },
        "note": "实时宏观/房价为公开年度或季度数据；新闻仅为线索；不构成投资建议",
    }


# ---------------------------------------------------------------- 投资者广场

class PostRequest(BaseModel):
    title: str
    body: str
    channel: str = "综合"
    city: str = ""
    tags: str = ""
    anonymous: bool = False


class CommentRequest(BaseModel):
    body: str
    anonymous: bool = False


class ReportRequest(BaseModel):
    target_type: str = "post"
    target_id: int
    reason: str = ""


@app.get("/api/plaza/posts")
def plaza_posts(
    request: Request,
    channel: str | None = None,
    sort: str = "hot",
    limit: int = 20,
    offset: int = 0,
    author_id: int | None = None,
) -> dict:
    viewer = current_user(request)
    return community.list_posts(channel, sort, viewer["id"] if viewer else None, limit, offset, author_id)


@app.get("/api/plaza/posts/{post_id}")
def plaza_post(post_id: int, request: Request) -> dict:
    viewer = current_user(request)
    return community.get_post(post_id, viewer["id"] if viewer else None)


@app.post("/api/plaza/posts")
def plaza_create(req: PostRequest, user: dict = Depends(require_user)) -> dict:
    auth.enforce_quota(user, "post")
    result = community.create_post(
        user["id"], req.title, req.body, req.channel, req.city, req.tags, req.anonymous
    )
    auth.record_usage(user["id"], "post")
    return result


@app.post("/api/plaza/posts/{post_id}/comments")
def plaza_comment(post_id: int, req: CommentRequest, user: dict = Depends(require_user)) -> dict:
    return community.add_comment(post_id, user["id"], req.body, req.anonymous)


@app.post("/api/plaza/posts/{post_id}/like")
def plaza_like(post_id: int, user: dict = Depends(require_user)) -> dict:
    return community.toggle_like(post_id, user["id"])


@app.post("/api/plaza/report")
def plaza_report(req: ReportRequest, user: dict = Depends(require_user)) -> dict:
    return community.report(req.target_type, req.target_id, user["id"], req.reason)


# ---------------------------------------------------------------- 预测市场

class TradeRequest(BaseModel):
    side: str = Field(pattern="^(yes|no|YES|NO)$")
    shares: float


class SettleRequest(BaseModel):
    outcome: str
    source: str = ""
    confirm_token: str | None = None


@app.get("/api/market/markets")
def market_list(request: Request, status: str = "open") -> dict:
    viewer = current_user(request)
    return market.list_markets(viewer["id"] if viewer else None, status)


@app.get("/api/market/markets/{market_id}")
def market_detail(market_id: int, request: Request) -> dict:
    viewer = current_user(request)
    return market.get_market(market_id, viewer["id"] if viewer else None)


@app.post("/api/market/markets/{market_id}/trade")
def market_trade(market_id: int, req: TradeRequest, user: dict = Depends(require_user)) -> dict:
    auth.enforce_quota(user, "trade")
    result = market.trade(user, market_id, req.side, req.shares)
    auth.record_usage(user["id"], "trade")
    fresh = auth.get_user(user["id"]) or user
    result["quota"] = auth.usage_snapshot(fresh)
    return result


@app.get("/api/market/portfolio")
def market_portfolio(user: dict = Depends(require_user)) -> dict:
    return market.portfolio(user["id"])


@app.get("/api/market/leaderboard")
def market_leaders(limit: int = 10) -> dict:
    return market.leaderboard(limit)


@app.post("/api/market/markets/{market_id}/settle")
def market_settle(market_id: int, req: SettleRequest, user: dict = Depends(require_admin)) -> dict:
    outcome = req.outcome.upper()
    # 结算兑付积分且不可撤销：没有二次确认令牌直接拒绝
    confirm.consume(
        req.confirm_token, user["id"], "market_settle",
        {"market_id": market_id, "outcome": outcome, "source": req.source},
    )
    return market.settle(market_id, outcome, req.source)


# ---------------------------------------------------------------- 管理端：审核与运维

class ModerateRequest(BaseModel):
    action: str
    note: str = ""
    confirm_token: str | None = None


class ReportActionRequest(BaseModel):
    action: str
    note: str = ""
    confirm_token: str | None = None


class RunJobsRequest(BaseModel):
    jobs: list[str] = []


class BatchModerationRequest(BaseModel):
    items: list[dict] = []
    note: str = ""
    confirm_token: str | None = None


class ConfirmPrepareRequest(BaseModel):
    intent: str
    payload: dict = {}


class MarketRuleRequest(BaseModel):
    # 传 null/空对象表示移除规则；传对象则必须能被预言机解析
    rule: dict | None = None
    note: str = ""


class OraclePreviewRequest(BaseModel):
    # 试跑一条还没保存的规则：不写库、不结算
    rule: dict | None = None


class MarketVisibilityRequest(BaseModel):
    visibility: str = Field(pattern="^(public|hidden)$")


@app.post("/api/admin/confirm/prepare")
def admin_confirm_prepare(req: ConfirmPrepareRequest, user: dict = Depends(require_admin)) -> dict:
    """二次确认第一步：服务端按当前数据生成影响摘要，并签发绑定参数的一次性令牌。"""
    return confirm.prepare(user["id"], req.intent, req.payload)


@app.get("/api/admin/moderation/queue")
def admin_queue(limit: int = 20, offset: int = 0, user: dict = Depends(require_admin)) -> dict:
    return moderation.queue(limit, offset)


@app.post("/api/admin/moderation/batch")
def admin_batch(req: BatchModerationRequest, user: dict = Depends(require_admin)) -> dict:
    # 批量最容易误选：不论动作方向都要求先拿到绑定条目清单的令牌
    confirm.consume(req.confirm_token, user["id"], "moderation_batch", {"items": req.items})
    return moderation.batch(user["id"], req.items, req.note)


@app.get("/api/admin/overview")
def admin_overview(user: dict = Depends(require_admin)) -> dict:
    with db.get_conn() as conn:
        users = conn.execute("SELECT COUNT(*) AS n FROM users WHERE status='active'").fetchone()["n"]
        plans = conn.execute(
            "SELECT plan, COUNT(*) AS n FROM users WHERE status='active' GROUP BY plan"
        ).fetchall()
        sessions = conn.execute("SELECT COUNT(*) AS n FROM auth_sessions WHERE revoked=0").fetchone()["n"]
        rule_markets = conn.execute(
            "SELECT COUNT(*) AS n FROM markets WHERE rule_json IS NOT NULL AND rule_json != ''"
        ).fetchone()["n"]
        hidden_markets = conn.execute(
            "SELECT COUNT(*) AS n FROM markets WHERE COALESCE(visibility,'public')='hidden'"
        ).fetchone()["n"]
    return {
        "moderation": moderation.stats(),
        "markets": market.counts_by_status(include_hidden=True),
        "pending_markets": market.pending_resolution(),
        "scheduler": scheduler.status(),
        "oracle": {
            "resolvers": oracle.registry(),
            "count": len(oracle.registry()),
            "rule_markets": rule_markets,
            "providers": [p["code"] for p in oracle.catalog()["providers"]],
            "hidden_markets": hidden_markets,
            "note": "规则化市场到结算时间由调度器读公开数据自动判定；取不到数据则转待结算。",
        },
        "users": {
            "active": users,
            "sessions": sessions,
            "plans": {r["plan"]: r["n"] for r in plans},
        },
        "note": "管理端只能看到审核所需的内容与统计数据，不提供用户密码、明文 IP 或他人对话。",
    }


@app.post("/api/admin/moderation/reports/{report_id}")
def admin_report(report_id: int, req: ReportActionRequest, user: dict = Depends(require_admin)) -> dict:
    action = req.action.lower()
    if action == "remove":
        confirm.consume(req.confirm_token, user["id"], "moderation_report",
                        {"report_id": report_id, "action": action})
    return moderation.resolve_report(user["id"], report_id, action, req.note)


@app.post("/api/admin/moderation/{target_type}/{target_id}")
def admin_moderate(target_type: str, target_id: int, req: ModerateRequest, user: dict = Depends(require_admin)) -> dict:
    action = req.action.lower()
    if action == "remove":
        confirm.consume(req.confirm_token, user["id"], "moderation_review",
                        {"target_type": target_type.lower(), "target_id": target_id, "action": action})
    return moderation.review(user["id"], target_type, target_id, action, req.note)


@app.get("/api/admin/moderation/log")
def admin_log(limit: int = 30, user: dict = Depends(require_admin)) -> dict:
    return {"items": moderation.recent_log(limit)}


@app.get("/api/admin/audit/export")
def admin_audit_export(user: dict = Depends(require_admin)) -> JSONResponse:
    payload = moderation.export_audit()
    # 规则/上下线变更也纳入同一份合规留档
    payload["rule_changes"] = change_audit.export()
    payload["note"] = "审核动作与规则变更均只记目标编号和操作者，不含用户隐私字段。"
    return JSONResponse(
        payload,
        headers={"Content-Disposition": 'attachment; filename="estateintel-moderation-audit.json"'},
    )


@app.post("/api/admin/jobs/run")
def admin_run_jobs(req: RunJobsRequest, user: dict = Depends(require_admin)) -> dict:
    results = scheduler.run_once(req.jobs or None)
    return {"results": results, "scheduler": scheduler.status()}


@app.get("/api/admin/markets")
def admin_markets(user: dict = Depends(require_admin)) -> dict:
    # 管理端要看到已下线的市场，否则下线后就再也调不出来
    data = market.list_markets(None, "all", include_hidden=True)
    for item in data["items"]:
        item["rule_history"] = change_audit.history(item["id"], 5)
    return {**data, "pending": market.pending_resolution(),
            "counts": market.counts_by_status(include_hidden=True),
            "stats": market.market_stats(include_hidden=True)}


@app.get("/api/admin/oracle/catalog")
def admin_oracle_catalog(user: dict = Depends(require_admin)) -> dict:
    """规则表单的选项：数据源、变换、运算符、默认滞后门槛、已核实的序列清单。"""
    return {**oracle.catalog(), "registry": oracle.registry()}


@app.post("/api/admin/oracle/preview")
def admin_oracle_preview(req: OraclePreviewRequest, user: dict = Depends(require_admin)) -> dict:
    """试跑未保存的规则：只读，不写 oracle_runs，不结算。"""
    return oracle.preview(req.rule)


@app.post("/api/admin/markets/{market_id}/visibility")
def admin_market_visibility(market_id: int, req: MarketVisibilityRequest, user: dict = Depends(require_admin)) -> dict:
    return market.set_visibility(market_id, req.visibility, user["id"])


@app.get("/api/admin/markets/{market_id}/rule")
def admin_market_rule(market_id: int, user: dict = Depends(require_admin)) -> dict:
    with db.get_conn() as conn:
        row = conn.execute("SELECT * FROM markets WHERE id=?", (market_id,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="市场不存在")
    return {
        "market_id": market_id,
        "slug": row["slug"],
        "oracle": oracle.describe(row),
        "runs": oracle.runs(market_id, 10),
        "history": change_audit.history(market_id, 20),
    }


@app.post("/api/admin/markets/{market_id}/rule")
def admin_set_market_rule(market_id: int, req: MarketRuleRequest, user: dict = Depends(require_admin)) -> dict:
    return market.set_rule(market_id, req.rule, user["id"], req.note)


@app.post("/api/admin/markets/{market_id}/probe")
def admin_probe_market(market_id: int, force: bool = False, user: dict = Depends(require_admin)) -> dict:
    """只读试跑：现在按规则会判成什么？不结算，用于结算前核对数据。"""
    return oracle.probe(market_id, force=force)
