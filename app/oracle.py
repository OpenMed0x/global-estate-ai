"""结算预言机：把「官方公开数据」映射为市场结果，供调度器自动结算。

为什么要单独一层
- 预测市场最容易被质疑的是「谁说了算」。把结算依据显式声明成一条规则，规则里写明
  数据源、观测时点、变换方式与阈值，结果就能被任何人独立复算。
- 规则存在市场表的 rule_json 里，管理员可以改；每次判定（含失败的）都写 oracle_runs，
  能回答「这个结果从哪来、什么时候取的、当时数据是什么」。
- 拿不到数据一律返回 unavailable，让市场停在「待结算」等人工，绝不猜结果兑付积分。

支持的数据源（provider）
- fred：圣路易斯联储，用 series（如 MORTGAGE30US）；
- dbnomics：DBnomics 聚合网关（覆盖 BIS 房价指数 / OECD / Eurostat / IMF 等），
  用 dataset + series（如 dataset="BIS/WS_SPP", series="Q.SG.N.628"）。
  非美国市场（新加坡、日本、中国、韩国、香港、英国…）走这条路才能自动判定。

规则格式（markets.rule_json）
    {
      "provider": "fred",
      "dataset": "BIS/WS_SPP",       # 只有 dbnomics 需要
      "series": "MORTGAGE30US",
      "label": "美国 30 年期固定房贷利率（Freddie Mac PMMS）",
      "as_of": "2027-01-29",        # 观测截止日：取该日及之前最后一个观测
      "transform": "last",          # last=绝对值 / yoy=同比% / change=与一年前的差值
      "op": "<",                    # > >= < <=
      "threshold": 6.5,
      "unit": "%",
      "max_lag_days": 30,           # 数据新鲜度门槛：观测点距 as_of 超过该天数即视为未发布
      "url": "https://fred.stlouisfed.org/series/MORTGAGE30US"
    }

判定口径
- 条件成立 → YES，不成立 → NO；
- 观测点太旧（数据还没发布到 as_of 附近）→ unavailable，不结算。

也支持代码内注册解析器（用于非 FRED 来源）
    from .oracle import register
    register("my-slug", lambda row: ("YES", "官方公告原文截图 @2027-02-01"))
返回值 (outcome, source)；判定不了返回 None。
"""
from __future__ import annotations

import json
import time
from datetime import date, datetime, timedelta
from typing import Any, Callable

import httpx

from . import db
from .config import settings

FRED_CSV_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}"
FRED_SERIES_URL = "https://fred.stlouisfed.org/series/{series_id}"
DBNOMICS_SERIES_URL = "https://api.db.nomics.world/v22/series/{provider_code}/{dataset_code}/{series_code}"
DBNOMICS_PAGE_URL = "https://db.nomics.world/{provider_code}/{dataset_code}?q={series_code}"

SUPPORTED_PROVIDERS = {"fred", "dbnomics"}
TRANSFORMS = {"last", "yoy", "change"}
OPERATORS = {">", ">=", "<", "<="}
DEFAULT_MAX_LAG_DAYS = {"last": 30, "yoy": 75, "change": 75}

PROVIDER_LABEL = {
    "fred": "FRED（圣路易斯联储）",
    "dbnomics": "DBnomics（BIS/OECD/Eurostat 聚合）",
}

# 序列缓存键前缀，避免两个源的序列 ID 撞车
_CACHE_KEY = "{provider}:{dataset}:{series}"

Resolver = Callable[[Any], "tuple[str, str] | None"]

_RESOLVERS: dict[str, Resolver] = {}

# 序列观测的内存缓存：{series_id: {"rows": [(day, value)], "fetched_at": ts}}
_SERIES_CACHE: dict[str, dict[str, Any]] = {}


# ---------------------------------------------------------------- 代码内注册表

def register(slug: str, resolver: Resolver) -> None:
    _RESOLVERS[(slug or "").strip()] = resolver


def unregister(slug: str) -> None:
    _RESOLVERS.pop((slug or "").strip(), None)


def registry() -> list[str]:
    return sorted(_RESOLVERS)


# ---------------------------------------------------------------- 公开数据抓取

def fetch_fred_series(series_id: str, force: bool = False) -> list[tuple[date, float]] | None:
    """抓 FRED 序列的 (日期, 数值)，带内存缓存。失败返回 None。"""
    series_id = (series_id or "").strip().upper()
    if not series_id:
        return None
    ttl = max(1, int(settings.oracle_cache_minutes)) * 60
    cached = _SERIES_CACHE.get(series_id)
    if cached and not force and (time.time() - cached["fetched_at"]) < ttl:
        return cached["rows"]

    url = FRED_CSV_URL.format(series_id=series_id)
    try:
        resp = httpx.get(url, timeout=20.0, follow_redirects=True)
        resp.raise_for_status()
        text = resp.text
    except Exception:
        return None
    if not text.startswith("observation_date"):
        return None

    rows: list[tuple[date, float]] = []
    for line in text.strip().splitlines()[1:]:
        parts = line.split(",")
        if len(parts) < 2 or parts[1] in {".", ""}:
            continue
        try:
            rows.append((date.fromisoformat(parts[0]), float(parts[1])))
        except ValueError:
            continue
    if not rows:
        return None
    rows.sort(key=lambda r: r[0])
    _SERIES_CACHE[series_id] = {"rows": rows, "fetched_at": time.time()}
    return rows


def _last_day_of_month(year: int, month: int) -> date:
    """该年该月的最后一天（用 calendar 算，避免 2 月/闰年手写天数出错）。"""
    import calendar

    return date(year, month, calendar.monthrange(year, month)[1])


def _period_to_date(period: str) -> date | None:
    """DBnomics 的期次 → 该期最后一天。

    支持 "2024"（年）/ "2024-Q4"（季）/ "2024-12"（月）/ "2024-12-31"（日）。
    统一映射到「期末」，这样「取 as_of 及之前最后一个观测」的语义对季频/年频也成立，
    也不会因为季度观测落在月中而让 max_lag_days 少算几天。
    """
    text = (period or "").strip()
    if not text:
        return None
    try:
        if "-Q" in text.upper():
            year_text, quarter_text = text.upper().split("-Q", 1)
            quarter = int(quarter_text)
            if quarter not in (1, 2, 3, 4):
                return None
            return _last_day_of_month(int(year_text), quarter * 3)
        parts = text.split("-")
        if len(parts) == 1:
            return date(int(parts[0]), 12, 31)
        if len(parts) == 2:
            return _last_day_of_month(int(parts[0]), int(parts[1]))
        return date.fromisoformat(text)
    except (ValueError, TypeError):
        return None


def split_dataset(dataset: str) -> tuple[str, str]:
    """把 "BIS/WS_SPP" 拆成 (BIS, WS_SPP)。不合法抛 ValueError。"""
    text = (dataset or "").strip()
    parts = [p for p in text.split("/") if p.strip()]
    if len(parts) != 2:
        raise ValueError("dbnomics 的 dataset 需写成「提供方/数据集」，例如 BIS/WS_SPP")
    return parts[0].strip().upper(), parts[1].strip().upper()


def fetch_dbnomics_series(dataset: str, series_code: str, force: bool = False) -> list[tuple[date, float]] | None:
    """抓 DBnomics 序列（BIS/OECD/Eurostat 等），期次统一转成期末日期。失败返回 None。"""
    series_code = (series_code or "").strip()
    if not series_code:
        return None
    provider_code, dataset_code = split_dataset(dataset)
    key = _CACHE_KEY.format(provider="dbnomics", dataset=f"{provider_code}/{dataset_code}", series=series_code)
    ttl = max(1, int(settings.oracle_cache_minutes)) * 60
    cached = _SERIES_CACHE.get(key)
    if cached and not force and (time.time() - cached["fetched_at"]) < ttl:
        return cached["rows"]

    url = DBNOMICS_SERIES_URL.format(
        provider_code=provider_code, dataset_code=dataset_code, series_code=series_code
    )
    try:
        resp = httpx.get(url, params={"observations": 1}, timeout=25.0, follow_redirects=True)
        resp.raise_for_status()
        docs = (resp.json().get("series") or {}).get("docs") or []
    except Exception:
        return None
    if not docs:
        return None
    doc = docs[0]
    periods = doc.get("period") or []
    values = doc.get("value") or []

    rows: list[tuple[date, float]] = []
    for period, value in zip(periods, values):
        if value is None:
            continue
        day = _period_to_date(str(period))
        if day is None:
            continue
        try:
            rows.append((day, float(value)))
        except (TypeError, ValueError):
            continue
    if not rows:
        return None
    rows.sort(key=lambda r: r[0])
    _SERIES_CACHE[key] = {"rows": rows, "fetched_at": time.time()}
    return rows


def _series_rows(rule: dict[str, Any], force: bool = False) -> list[tuple[date, float]] | None:
    """按 provider 分派取数，返回统一的 (日期, 数值) 序列。"""
    if rule["provider"] == "dbnomics":
        return fetch_dbnomics_series(rule["dataset"], rule["series"], force=force)
    return fetch_fred_series(rule["series"], force=force)


def _value_at(rows: list[tuple[date, float]], cutoff: date) -> tuple[date, float] | None:
    """取 cutoff 及之前最后一个观测（序列已按日期升序）。"""
    found = None
    for day, value in rows:
        if day <= cutoff:
            found = (day, value)
        else:
            break
    return found


def parse_rule(raw: Any) -> dict[str, Any]:
    """把 rule_json 解析成完整规则；不合法抛 ValueError（由调用方转成不可用原因）。"""
    if not raw:
        raise ValueError("未配置结算规则")
    if isinstance(raw, str):
        raw = json.loads(raw)
    if not isinstance(raw, dict):
        raise ValueError("结算规则必须是 JSON 对象")

    provider = str(raw.get("provider", "")).strip().lower()
    if provider not in SUPPORTED_PROVIDERS:
        raise ValueError(f"暂不支持的数据源 provider={provider or '(空)'}，可选：{'/'.join(sorted(SUPPORTED_PROVIDERS))}")
    series = str(raw.get("series", "")).strip()
    if not series:
        raise ValueError("规则缺少 series")
    # FRED 的序列 ID 不区分大小写；DBnomics 的 series_code 区分，不能擅自大写
    dataset = ""
    if provider == "dbnomics":
        dataset = str(raw.get("dataset", "")).strip()
        split_dataset(dataset)  # 校验格式，不合法直接抛
    else:
        series = series.upper()
    try:
        as_of = date.fromisoformat(str(raw.get("as_of", "")).strip())
    except ValueError as exc:
        raise ValueError("规则 as_of 需为 YYYY-MM-DD") from exc

    transform = str(raw.get("transform", "last")).strip().lower()
    if transform not in TRANSFORMS:
        raise ValueError("transform 只能是 last / yoy / change")
    op = str(raw.get("op", "")).strip()
    if op not in OPERATORS:
        raise ValueError("op 只能是 > >= < <=")
    try:
        threshold = float(raw.get("threshold"))
    except (TypeError, ValueError) as exc:
        raise ValueError("规则缺少数值型 threshold") from exc

    return {
        "provider": provider,
        "dataset": dataset,
        "series": series,
        "label": str(raw.get("label") or series),
        "as_of": as_of.isoformat(),
        "transform": transform,
        "op": op,
        "threshold": threshold,
        "unit": str(raw.get("unit") or ""),
        "max_lag_days": int(raw.get("max_lag_days") or DEFAULT_MAX_LAG_DAYS[transform]),
        "url": str(raw.get("url") or _default_url(provider, dataset, series)),
    }


def _default_url(provider: str, dataset: str, series: str) -> str:
    """规则的公开可查链接：让任何人能自己复算这条判定。"""
    if provider == "dbnomics":
        provider_code, dataset_code = split_dataset(dataset)
        return DBNOMICS_PAGE_URL.format(provider_code=provider_code, dataset_code=dataset_code, series_code=series)
    return FRED_SERIES_URL.format(series_id=series)


# ---------------------------------------------------------------- 判定

def _compare(value: float, op: str, threshold: float) -> bool:
    if op == ">":
        return value > threshold
    if op == ">=":
        return value >= threshold
    if op == "<":
        return value < threshold
    return value <= threshold


def _fmt(value: float) -> str:
    return f"{value:,.2f}".rstrip("0").rstrip(".") if abs(value) >= 1 else f"{value:.4f}"


def judge(rule: dict[str, Any], force: bool = False) -> dict[str, Any]:
    """按规则判定。返回 {status, outcome, evidence, url, value, observed_at}。"""
    series = rule["series"]
    source_name = PROVIDER_LABEL.get(rule["provider"], rule["provider"])
    if rule["provider"] == "dbnomics":
        source_name = f"DBnomics · {rule['dataset']}"
    # source_name 已含数据集，最终依据里只写序列码；报错信息里带上数据集，方便定位
    series_text = series
    series_full = f"{rule['dataset']} {series}" if rule["dataset"] else series
    rows = _series_rows(rule, force=force)
    if not rows:
        return {
            "status": "unavailable",
            "outcome": None,
            "evidence": f"无法获取 {source_name} 序列 {series_full}（网络失败或序列不存在），请人工核对",
            "url": rule["url"],
            "value": None,
            "observed_at": None,
        }

    as_of = date.fromisoformat(rule["as_of"])
    obs = _value_at(rows, as_of)
    if obs is None:
        return {
            "status": "unavailable",
            "outcome": None,
            "evidence": f"{source_name} 序列 {series_full} 尚无 {rule['as_of']} 及之前的观测",
            "url": rule["url"],
            "value": None,
            "observed_at": None,
        }

    obs_day, obs_value = obs
    lag = (as_of - obs_day).days
    if lag > rule["max_lag_days"]:
        return {
            "status": "unavailable",
            "outcome": None,
            "evidence": (
                f"数据未覆盖判定时点：{series_full} 最新观测为 {obs_day}，距 {rule['as_of']} "
                f"已 {lag} 天（上限 {rule['max_lag_days']} 天），疑为尚未发布，等待下一轮重试"
            ),
            "url": rule["url"],
            "value": obs_value,
            "observed_at": obs_day.isoformat(),
        }

    transform = rule["transform"]
    value = obs_value
    # 原始观测的单位不一定等于阈值单位（如 CPI 是指数、阈值是百分比），
    # 只有 transform=last 时两者才一致；否则不能给观测值硬套 %
    raw_unit = rule["unit"] if transform == "last" else ""
    detail = f"观测点 {obs_day} = {_fmt(obs_value)}{raw_unit}"
    if transform in {"yoy", "change"}:
        base_obs = _value_at(rows, obs_day - timedelta(days=365))
        if base_obs is None:
            return {
                "status": "unavailable",
                "outcome": None,
                "evidence": f"{series_full} 缺少 {obs_day} 前推一年的基期数据，无法计算同比",
                "url": rule["url"],
                "value": obs_value,
                "observed_at": obs_day.isoformat(),
            }
        base_day, base_value = base_obs
        months = (obs_day.year - base_day.year) * 12 + (obs_day.month - base_day.month)
        # 基期不一定正好 12 个月前（序列可能缺月，例如 2025-10 美国 CPI 曾停发），
        # 必须把真实基期与间隔写进依据，否则「同比」这个词会掩盖口径差异
        gap = "" if months == 12 else f"，间隔 {months} 个月（序列缺 12 个月前的观测）"
        if transform == "yoy":
            value = round((obs_value / base_value - 1) * 100, 4) if base_value else None
            detail += f"；基期 {base_day} = {_fmt(base_value)}{raw_unit}{gap}；同比 {_fmt(float(value or 0))}{rule['unit']}"
        else:
            value = round(obs_value - base_value, 4)
            detail += f"；基期 {base_day} = {_fmt(base_value)}{raw_unit}{gap}；差值 {_fmt(float(value))}{rule['unit']}"
        if value is None:
            return {
                "status": "unavailable",
                "outcome": None,
                "evidence": f"{series_full} 基期为 0，无法计算比值",
                "url": rule["url"],
                "value": None,
                "observed_at": obs_day.isoformat(),
            }

    passed = _compare(float(value), rule["op"], rule["threshold"])
    # 没有单独填名称时 label 会退回序列码，这种情况下不再重复写一遍
    label_text = "" if not rule["label"] or rule["label"] == series_text else f"（{rule['label']}）"
    evidence = (
        f"{source_name} {series_text}{label_text}{'' if label_text else '，'}{detail}，"
        f"判定条件 {rule['op']} {_fmt(rule['threshold'])}{rule['unit']} "
        f"{'成立' if passed else '不成立'} → {'YES' if passed else 'NO'}。"
        f"数据源：{rule['url']}"
    )
    return {
        "status": "resolved",
        "outcome": "YES" if passed else "NO",
        "evidence": evidence,
        "url": rule["url"],
        "value": round(float(value), 4),
        "observed_at": obs_day.isoformat(),
    }


def _import_run(market_id: int | None, mode: str, result: dict[str, Any], duration_ms: int) -> None:
    try:
        with db.get_conn() as conn:
            conn.execute(
                "INSERT INTO oracle_runs(market_id, mode, status, outcome, evidence, duration_ms, created_at) "
                "VALUES (?,?,?,?,?,?,?)",
                (
                    int(market_id or 0), mode, result.get("status", "error"),
                    result.get("outcome"), (result.get("evidence") or "")[:600],
                    duration_ms, db.now(),
                ),
            )
    except Exception:
        pass


def attempt(market_row: Any, mode: str = "resolve", force: bool = False) -> dict[str, Any]:
    """对单个市场做一次判定尝试，并把结果留痕。

    返回 {status, outcome, evidence}；status ∈ resolved / unavailable / no_rule / error
    """
    started = time.perf_counter()
    market_id = market_row["id"] if "id" in market_row.keys() else None
    slug = (market_row["slug"] if "slug" in market_row.keys() else "") or ""

    resolver = _RESOLVERS.get(slug)
    if resolver:
        try:
            got = resolver(market_row)
        except Exception as exc:  # noqa: BLE001 - 数据源异常不能中断调度器
            result = {"status": "error", "outcome": None, "evidence": f"解析器异常：{exc}"}
            _import_run(market_id, mode, result, int((time.perf_counter() - started) * 1000))
            return result
        if not got:
            result = {"status": "unavailable", "outcome": None, "evidence": "已注册解析器但本次未能取到官方法据"}
        else:
            outcome = str(got[0]).upper()
            if outcome not in {"YES", "NO"}:
                result = {"status": "error", "outcome": None, "evidence": f"解析器返回非法结果 {got[0]}"}
            else:
                result = {"status": "resolved", "outcome": outcome, "evidence": str(got[1] or "官方公开数据")}
    else:
        raw = market_row["rule_json"] if "rule_json" in market_row.keys() else None
        try:
            rule = parse_rule(raw)
        except Exception as exc:  # noqa: BLE001
            result = {"status": "no_rule", "outcome": None, "evidence": str(exc)}
        else:
            try:
                result = judge(rule, force=force)
            except Exception as exc:  # noqa: BLE001
                result = {"status": "error", "outcome": None, "evidence": f"判定异常：{exc}"}

    _import_run(market_id, mode, result, int((time.perf_counter() - started) * 1000))
    return result


def probe(market_id: int, force: bool = False) -> dict[str, Any]:
    """只读试跑：看规则现在会判成什么，但不结算。"""
    with db.get_conn() as conn:
        row = conn.execute("SELECT * FROM markets WHERE id=?", (market_id,)).fetchone()
    if not row:
        from .auth import AuthError
        raise AuthError("市场不存在", 404)
    result = attempt(row, mode="probe", force=force)
    result["market_id"] = market_id
    result["slug"] = row["slug"]
    return result


# ---------------------------------------------------------------- 规则编辑器用的选项表

# BIS WS_SPP（BIS 居民住宅价格数据库）实测覆盖的区域。中国香港按国内口径标注。
_AREA_LABELS: dict[str, str] = {
    "SG": "新加坡", "JP": "日本", "CN": "中国", "KR": "韩国", "HK": "中国香港",
    "GB": "英国", "US": "美国", "AU": "澳大利亚", "CA": "加拿大", "DE": "德国",
    "FR": "法国", "IN": "印度", "TH": "泰国", "MY": "马来西亚", "ID": "印尼",
    "TR": "土耳其", "BR": "巴西", "MX": "墨西哥", "ES": "西班牙", "IT": "意大利",
    "NL": "荷兰", "CH": "瑞士", "SE": "瑞典", "NZ": "新西兰", "ZA": "南非",
}

# 已经接入市场、但公开房价库取不到的区域：写清楚，避免配了规则却永远判不了
_AREA_UNCOVERED: dict[str, str] = {
    "AE": "阿联酋（迪拜）",
    "TW": "中国台湾",
    "SA": "沙特",
    "VN": "越南",
}

FRED_CATALOG: list[dict[str, Any]] = [
    {"series": "MORTGAGE30US", "label": "美国 30 年期固定房贷利率（Freddie Mac PMMS）", "unit": "%", "region": "美国", "transform": "last"},
    {"series": "CPIAUCSL", "label": "美国 CPI 城市居民消费价格指数（同比需选 yoy）", "unit": "%", "region": "美国", "transform": "yoy"},
    {"series": "CSUSHPINSA", "label": "美国 Case-Shiller 全国房价指数", "unit": "%", "region": "美国", "transform": "yoy"},
    {"series": "DFEDTARU", "label": "美联储联邦基金目标利率上限", "unit": "%", "region": "美国", "transform": "last"},
    {"series": "QCNR628BIS", "label": "中国 BIS 名义房价指数（2010=100）", "unit": "%", "region": "中国", "transform": "yoy"},
    {"series": "QGBR628BIS", "label": "英国 BIS 名义房价指数（2010=100）", "unit": "%", "region": "英国", "transform": "yoy"},
    {"series": "QJPN628BIS", "label": "日本 BIS 名义房价指数（2010=100）", "unit": "%", "region": "日本", "transform": "yoy"},
    {"series": "QAER628BIS", "label": "阿联酋 BIS 名义房价指数（2010=100）", "unit": "%", "region": "阿联酋", "transform": "yoy"},
    {"series": "QCAN628BIS", "label": "加拿大 BIS 名义房价指数（2010=100）", "unit": "%", "region": "加拿大", "transform": "yoy"},
    {"series": "QDER628BIS", "label": "德国 BIS 名义房价指数（2010=100）", "unit": "%", "region": "德国", "transform": "yoy"},
]


OECD_DATASET = "OECD/DSD_RHPI_TARGET@DF_RHPI_TARGET"

# 只收录实测能取到数的 OECD 序列：月度粒度比 BIS 季频更适合「某月底之前」这类判定
OECD_CATALOG: list[dict[str, Any]] = [
    {"series": "COU.JPN.M.RHPI.IX.N._Z._T._T", "label": "日本 OECD 月度房价指数（名义）", "unit": "指数", "region": "日本", "transform": "last"},
    {"series": "COU.JPN.M.RHPI.PA.N.GY._T._T", "label": "日本 OECD 月度房价同比", "unit": "%", "region": "日本", "transform": "last"},
    {"series": "COU.GBR.M.RHPI.IX.N._Z._T._T", "label": "英国 OECD 月度房价指数（名义）", "unit": "指数", "region": "英国", "transform": "last"},
]


def _catalog_series() -> list[dict[str, Any]]:
    """规则编辑器下拉用的序列清单：FRED 精选 + BIS 各国指数/同比。"""
    items: list[dict[str, Any]] = []
    for entry in FRED_CATALOG:
        items.append(
            {
                "provider": "fred",
                "dataset": "",
                "series": entry["series"],
                "label": entry["label"],
                "unit": entry["unit"],
                "region": entry["region"],
                "transform": entry["transform"],
            }
        )
    for entry in OECD_CATALOG:
        items.append(
            {
                "provider": "dbnomics",
                "dataset": OECD_DATASET,
                "series": entry["series"],
                "label": entry["label"],
                "unit": entry["unit"],
                "region": entry["region"],
                "transform": entry["transform"],
            }
        )
    for area, name in _AREA_LABELS.items():
        items.append(
            {
                "provider": "dbnomics",
                "dataset": "BIS/WS_SPP",
                "series": f"Q.{area}.N.628",
                "label": f"{name} BIS 名义房价指数（2010=100）",
                "unit": "指数",
                "region": name,
                "transform": "last",
            }
        )
        items.append(
            {
                "provider": "dbnomics",
                "dataset": "BIS/WS_SPP",
                "series": f"Q.{area}.N.771",
                "label": f"{name} BIS 房价同比（BIS 口径）",
                "unit": "%",
                "region": name,
                "transform": "last",
            }
        )
    return items


def catalog() -> dict[str, Any]:
    """给规则表单用的元数据：可选数据源、变换、运算符、默认滞后门槛、序列清单。"""
    return {
        "providers": [
            {
                "code": "fred",
                "label": PROVIDER_LABEL["fred"],
                "needs_dataset": False,
                "series_hint": "FRED 序列 ID，例如 MORTGAGE30US",
            },
            {
                "code": "dbnomics",
                "label": PROVIDER_LABEL["dbnomics"],
                "needs_dataset": True,
                "dataset_hint": "BIS/WS_SPP",
                "series_hint": "DBnomics 序列代码，例如 Q.SG.N.628",
            },
        ],
        "transforms": [
            {"code": "last", "label": "该时点的观测值"},
            {"code": "yoy", "label": "同比（相对一年前的百分比变化）"},
            {"code": "change", "label": "与一年前的差值"},
        ],
        "operators": [
            {"code": ">", "label": "大于"},
            {"code": ">=", "label": "大于等于"},
            {"code": "<", "label": "小于"},
            {"code": "<=", "label": "小于等于"},
        ],
        "defaults": {"max_lag_days": DEFAULT_MAX_LAG_DAYS},
        "series": _catalog_series(),
        "uncovered": _AREA_UNCOVERED,
        "coverage_note": (
            "BIS/WS_SPP 覆盖 35 个经济体；阿联酋、中国台湾、沙特、越南暂无公开房价序列，"
            "这些地区的市场只能人工判定，不要为了「自动」硬配一条取不到数的规则。"
            "另需注意：DBnomics 镜像比 FRED 滞后（BIS 季频通常落后半年以上），"
            "配置前先用「试跑」看观测点日期，滞后超过 max_lag_days 会被判为未发布而不结算。"
        ),
    }


def preview(raw: Any, force: bool = True) -> dict[str, Any]:
    """试跑一条还没保存的规则：只读、不写 oracle_runs、不结算。"""
    try:
        rule = parse_rule(raw)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"规则不合法：{exc}", "rule": None, "result": None}
    try:
        result = judge(rule, force=force)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"判定异常：{exc}", "rule": rule, "result": None}
    return {"ok": True, "error": None, "rule": rule, "result": result}


def runs(market_id: int, limit: int = 5) -> list[dict[str, Any]]:
    with db.get_conn() as conn:
        rows = conn.execute(
            "SELECT mode, status, outcome, evidence, duration_ms, created_at "
            "FROM oracle_runs WHERE market_id=? ORDER BY id DESC LIMIT ?",
            (market_id, limit),
        ).fetchall()
    return [dict(r) for r in rows]


def resolve(market_row: Any) -> tuple[str, str] | None:
    """兼容旧接口：能判定就返回 (outcome, evidence)，否则 None。"""
    result = attempt(market_row)
    if result.get("status") == "resolved" and result.get("outcome"):
        return result["outcome"], result["evidence"]
    return None


def describe(market_row: Any) -> dict[str, Any]:
    """给前端/管理端看的人话描述：这条市场靠什么结算。"""
    raw = market_row["rule_json"] if "rule_json" in market_row.keys() else None
    if not raw:
        return {"configured": False, "summary": "未配置自动结算规则，需人工判定", "rule": None}
    try:
        rule = parse_rule(raw)
    except Exception as exc:  # noqa: BLE001
        return {"configured": False, "summary": f"规则无效：{exc}", "rule": None}
    kind = {
        "last": "在该时点的观测值",
        "yoy": "在该时点的同比",
        "change": "在该时点与一年前的差值",
    }[rule["transform"]]
    return {
        "configured": True,
        "summary": (
            f"[{PROVIDER_LABEL.get(rule['provider'], rule['provider'])}] {rule['label']}"
            f"（{rule['dataset'] + ' ' if rule['dataset'] else ''}{rule['series']}）{kind} "
            f"{rule['op']} {_fmt(rule['threshold'])}{rule['unit']} 则 YES"
            f"（观测截止 {rule['as_of']}，数据滞后上限 {rule['max_lag_days']} 天）"
        ),
        "rule": rule,
    }
