# EstateIntel Agent

全球房地产指标追踪与优质地段研究 Agent 原型。本地大模型（Ollama）驱动，带可解释评分、混合检索、RSL 递归自进化、投资者广场与**虚拟积分**预测市场。

> **免责声明**：本项目仅用于研究方法验证。评分与新闻为示例/公开数据加工结果，不构成投资建议。预测市场使用**虚拟积分**，不可充值、提现、转让或兑换财物，也不接入任何真实支付。

## 当前版本

**v0.3.0**（2026-12-10）— 危险操作二次确认、规则变更审计、自动化测试与地图页 XSS 修复。版本历史见 [CHANGELOG.md](CHANGELOG.md)，已完成与待办清单见 [ROADMAP.md](ROADMAP.md)。

## 技术栈

| 层次 | 选型 | 说明 |
| --- | --- | --- |
| 应用 | Python 3.11 + FastAPI + Uvicorn | 单进程 Web 服务 |
| 大模型 | 本地 Ollama `qwen3.5:latest` | 文本推理，默认关闭 thinking 控延迟；`qwen2.5:7b` 可回退 |
| 视觉 | Ollama `qwen2.5vl:7b` | 户型图解读，约 32–47s，`keep_alive=30s` 避免与文本模型争显存 |
| 嵌入 | Ollama `bge-m3`（1024 维） | 中文/多语优于通用英文嵌入；换模型自动重建索引 |
| 存储 | SQLite + WAL | 文档、向量（JSON）、会话、市场、审计全部本地落库 |
| 检索 | 余弦相似度 + 二元语法召回 | `0.75 × 余弦 + 0.25 × 语法`，不引入外部向量库 |
| 数据 | World Bank / FRED / BIS / DBnomics / Google News RSS | 24h 缓存，新闻时效衰减；权威数据快照由代码生成，模型只做分析 |
| 地图 | 腾讯地图 GL JS | 代理模式免 key（仅 WorkBuddy 预览）；自部署需自备个人 key |
| 协议 | MCP SDK 2.x（`MCPServer`） | stdio 与 streamable HTTP 两种传输 |
| 测试 | pytest（48 个用例） | 临时数据库隔离，不触碰真实数据 |

> **RSL** 在本项目指 **递归自进化**（Recursive Self-Evolution），不是行级安全或检索安全层。RSL 只迭代提示规则、检索条数与评分权重，走版本化策略 + 代理评估 + 审计日志，**不修改模型参数**。

## 快速开始

### 1. 环境

```bash
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env          # 按需调整；不要把任何密钥写进 .env
```

Ollama 需预先拉取模型：

```bash
ollama pull qwen3.5:latest
ollama pull bge-m3
ollama pull qwen2.5vl:7b
```

### 2. 三种运行方式

```bash
# Web 研究台（默认 127.0.0.1:8765）
.venv/bin/python main.py --serve

# MCP Server（stdio，供 MCP 客户端挂载）
.venv/bin/python mcp_server.py
# 或 streamable HTTP（默认 127.0.0.1:8766）
.venv/bin/python mcp_server.py --http

# CLI 单次提问 / 交互模式 / 刷新数据
.venv/bin/python main.py "东京 23 区 vs 新加坡核心区，哪个租金回报更高？"
.venv/bin/python main.py --refresh
```

### 3. 入口页面

| 路径 | 用途 |
| --- | --- |
| `/login` | 落地与登录（首次启动自动创建演示账号与管理员账号） |
| `/app` | 四标签研究台：对话 / 广场 / 预测市场 / 审核台（仅管理员） |
| `/map` | 地段地图与周边配套（腾讯地图） |
| `/docs` | FastAPI 自动生成的接口文档 |

默认管理员：`admin@estate.local` / `admin12345`（由 `ADMIN_EMAIL` / `ADMIN_PASSWORD` 覆盖，部署时必须修改）。演示账号注册后赠送 8000 虚拟积分。

## 功能清单

### 研究核心
- **可解释评分**：多维度加权，输出分项得分与权重依据。
- **户型图解读**：视觉模型读图，输出布局要点与潜在问题。
- **混合知识检索**：文档切块 + 向量余弦 + 二元语法召回，同一文档只保留一个分块避免来源位被占满。
- **实时数据快照**：World Bank 宏观 + FRED/BIS 房价指数 + 中英文新闻；回答前由代码生成权威快照，7B 模型只做分析，并做事实一致性检查。
- **RSL 自进化**：版本化策略、代理评估、审计日志；只读指标迭代，不改权重参数。

### 账户与内容
- scrypt 口令哈希 + HttpOnly 令牌（服务端仅存 SHA-256 摘要）+ 登录限速。
- 对话命名空间 `u<user_id>` 由服务端派生，**永不信任客户端 session_id**。
- 订阅为**演示模式**（`BILLING_DEMO`），未接真实支付。
- 投资者广场：发帖/评论/点赞/举报；联系方式与引流硬拦截，稳赚/保本/内幕类转 review（仅作者可见）。

### 预测市场（虚拟积分）
- LMSR 做市（`b=350~500`），单笔上限 500 份。
- 状态机：`open → closed（close_at）→ awaiting（到 resolve_at 无官方法据）→ resolved`。
- 结算必须走公开数据预言机或管理员人工判定，**绝不猜结果兑付**；结算时份额归零、兑付计入 `realized`，避免组合资产重复计算。
- 市场可上下线（`public`/`hidden`）：隐藏市场对外列表过滤、详情与交易一律 404，管理端仍可见可结算。

### 预言机（双数据源）
- `fred`：序列 ID 不区分大小写，如 `MORTGAGE30US`、`CPIAUCSL`、`DFEDTARU`。
- `dbnomics`：`dataset` 写「提供方/数据集」（如 `BIS/WS_SPP`），序列码**大小写敏感**（如 `Q.SG.N.628`）。期次（年/季/月/日）统一折算**期末**。
- `max_lag_days` 是防"拿未发布数据提前兑付"的闸门：观测点距判定日超过上限即判 `unavailable`，宁可停在 `awaiting` 也不猜。
- BIS 覆盖 35 个经济体，**不含 AE/TW/SA/VN**；这些市场只能人工判定。
- 判定留痕 `oracle_runs`，口径变更留痕 `rule_audit`。

### 管理与审计
- 审核台：三类队列 UNION 分页、勾选批量（上限 100，逐条事务、逐条返回失败原因）。
- 规则表单编辑器：数据源 / 序列 / 口径 / 运算符 / 阈值 / 单位 / 滞后上限，带只读试跑。
- 危险动作二次确认：批量审核、下架、举报采纳、市场结算都要服务端一次性令牌（5 分钟、绑管理员+动作+参数指纹、用过即废）；摘要由服务端读库生成，不信前端文本。
- 调度器：市场生命周期、新闻过期刷新、积分对账三个任务，`job_runs` 留痕，失败隔离。
- 审计：`moderation_log`（内容处置）、`oracle_runs`（判定结果）、`rule_audit`（口径变更）、`GET /api/admin/audit/export`（合并导出）。

## 测试

```bash
.venv/bin/python -m pytest
```

48 个用例覆盖结算资产守恒、确认令牌防重放、预言机判定时序（`max_lag_days`、闰年月末、缺基期）、接口鉴权、地图页 XSS 回归。所有测试跑在 `tempfile.mkdtemp()` 创建的临时数据库，真实 `data/*.db` 不受影响。

## 目录结构

```
├── main.py                 # CLI / Web / MCP 三种入口
├── mcp_server.py           # MCP Server（12 个工具）
├── app/
│   ├── api.py              # FastAPI 路由与鉴权依赖
│   ├── agent.py            # 问答编排（检索 → 快照 → 模型 → 事实检查）
│   ├── auth.py             # 账户、会话、配额、积分流水
│   ├── market.py           # LMSR 交易、结算、生命周期
│   ├── oracle.py           # FRED / DBnomics 取数与判定
│   ├── moderation.py       # 审核队列、批量、举报
│   ├── confirm.py          # 危险动作一次性令牌
│   ├── change_audit.py     # 规则与上下线变更留痕
│   ├── scheduler.py        # 定时任务
│   ├── db.py / config.py   # SQLite 存储与配置
│   └── static/             # 登录页 / 研究台 / 地图页
├── tests/                  # pytest 回归测试
├── data/                   # 本地数据库与示例素材（不入库）
└── requirements.txt
```

## 配置要点

完整配置项见 `.env.example`。几个容易踩坑的：

- `TMAP_KEY`：留空走代理模式，仅 WorkBuddy 预览可用；自部署必须填个人 key。
- `BILLING_DEMO=true`：订阅演示模式。**不要接真实支付**。
- `ADMIN_EMAIL` / `ADMIN_PASSWORD`：部署前必须改，默认账号仅供本地开发。
- `SCHEDULER_ENABLED` / `SCHEDULER_INTERVAL_SECONDS`：调度器开关与周期（默认 300s）。
- `ORACLE_CACHE_MINUTES`：预言机取数缓存（默认 30 分钟）。

## 合规边界

1. 地图只用腾讯/高德/百度/天地图，**禁止 Google/OSM/Mapbox**。
2. 国内坐标 GCJ-02，海外 WGS84。
3. Google News RSS 仅限个人非商业使用，生产环境需换授权新闻 API。
4. 预测市场只有虚拟积分，**任何真实货币入口都不要接**。
5. 结算只认公开官方数据或管理员人工判定，取不到数据就停在 `awaiting`。
