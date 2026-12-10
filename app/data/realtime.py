"""实时/最新数据接入：World Bank 宏观指标 + FRED/BIS 房价指数。

特点：
- 免费、无需 API Key；
- 每个国家快照缓存 24 小时，避免频繁请求；
- 所有返回都带 source / period / as_of，回答中必须标注数据截止时间；
- 任一源失败不影响其他源，整体失败时返回 error 供 Agent 降级说明。
"""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from typing import Any

import httpx

from .. import db
from ..config import settings

WORLD_BANK_URL = "https://api.worldbank.org/v2/country/{iso3}/indicator/{indicator}"
FRED_CSV_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}"
BIS_URL = "https://api.db.nomics.world/v22/series/BIS/WS_SPP/{series}?observations=1"

COUNTRY_CODES: dict[str, dict[str, str | None]] = {
    "中国": {"iso3": "CHN", "iso2": "CN", "fred": "QCNR628BIS"},
    "美国": {"iso3": "USA", "iso2": "US", "fred": "CSUSHPINSA"},
    "英国": {"iso3": "GBR", "iso2": "GB", "fred": "QGBR628BIS"},
    "日本": {"iso3": "JPN", "iso2": "JP", "fred": "QJPN628BIS"},
    "新加坡": {"iso3": "SGP", "iso2": "SG", "fred": None},
    "澳大利亚": {"iso3": "AUS", "iso2": "AU", "fred": None},
    "加拿大": {"iso3": "CAN", "iso2": "CA", "fred": "QCAN628BIS"},
    "德国": {"iso3": "DEU", "iso2": "DE", "fred": "QDER628BIS"},
    "阿联酋": {"iso3": "ARE", "iso2": "AE", "fred": "QAER628BIS"},
}

WB_INDICATORS: list[tuple[str, str, str]] = [
    ("NY.GDP.PCAP.CD", "人均GDP", "美元"),
    ("SP.POP.GROW", "人口增速", "%"),
    ("SP.URB.GROW", "城镇人口增速", "%"),
    ("SL.UEM.TOTL.ZS", "失业率", "%"),
    ("FP.CPI.TOTL.ZG", "通胀率", "%"),
]

FRED_LABELS = {
    "CSUSHPINSA": "美国 Case-Shiller 全国房价指数",
    "QCNR628BIS": "中国 BIS 名义房价指数",
    "QGBR628BIS": "英国 BIS 名义房价指数",
    "QJPN628BIS": "日本 BIS 名义房价指数",
    "QCAN628BIS": "加拿大 BIS 名义房价指数",
    "QDER628BIS": "德国 BIS 名义房价指数",
    "QAER628BIS": "阿联酋 BIS 名义房价指数",
}


def _get(url: str, timeout: float = 20.0) -> httpx.Response | None:
    try:
        resp = httpx.get(url, timeout=timeout, follow_redirects=True)
        resp.raise_for_status()
        return resp
    except Exception:
        return None


def fetch_worldbank(iso3: str, indicator: str, label: str, unit: str) -> dict[str, Any] | None:
    resp = _get(WORLD_BANK_URL.format(iso3=iso3, indicator=indicator) + "?format=json&per_page=30&date=2018:2026")
    if resp is None:
        return None
    try:
        payload = resp.json()
        rows = [row for row in (payload[1] or []) if row.get("value") is not None]
        if not rows:
            return None
        rows.sort(key=lambda row: row.get("date", ""), reverse=True)
        latest = rows[0]
        return {
            "indicator": indicator,
            "label": label,
            "value": round(float(latest["value"]), 2),
            "unit": unit,
            "period": latest.get("date"),
            "source": "World Bank",
            "as_of": latest.get("date"),
        }
    except Exception:
        return None


def fetch_fred(series_id: str) -> dict[str, Any] | None:
    resp = _get(FRED_CSV_URL.format(series_id=series_id))
    if resp is None or not resp.text.startswith("observation_date"):
        return None
    rows: list[tuple[str, float]] = []
    for line in resp.text.strip().splitlines()[1:]:
        parts = line.split(",")
        if len(parts) >= 2 and parts[1] not in {".", ""}:
            try:
                rows.append((parts[0], float(parts[1])))
            except ValueError:
                continue
    if not rows:
        return None
    latest_date, latest_value = rows[-1]
    base = None
    try:
        target = date.fromisoformat(latest_date) - timedelta(days=365)
        for day, value in reversed(rows[:-1]):
            if date.fromisoformat(day) <= target:
                base = value
                break
    except Exception:
        base = None
    yoy = round((latest_value / base - 1) * 100, 2) if base else None
    return {
        "series_id": series_id,
        "label": FRED_LABELS.get(series_id, series_id),
        "value": round(latest_value, 2),
        "unit": "指数",
        "period": latest_date,
        "yoy_pct": yoy,
        "source": "FRED / BIS",
        "as_of": latest_date,
    }


def _bis_series(iso2: str, measure: str) -> dict[str, Any] | None:
    series = f"Q.{iso2}.N.{measure}"
    resp = _get(BIS_URL.format(series=series))
    if resp is None:
        return None
    try:
        docs = resp.json().get("series", {}).get("docs", [])
        if not docs:
            return None
        doc = docs[0]
        periods = doc.get("period", [])
        values = doc.get("value", [])
        pairs = [(p, v) for p, v in zip(periods, values) if v is not None]
        if not pairs:
            return None
        period, value = pairs[-1]
        return {"period": period, "value": float(value), "series_name": doc.get("series_name", series)}
    except Exception:
        return None


def fetch_bis(iso2: str) -> dict[str, Any] | None:
    index = _bis_series(iso2, "628")
    if not index:
        return None
    yoy = _bis_series(iso2, "771")
    return {
        "series_id": f"BIS/WS_SPP/Q.{iso2}.N.628",
        "label": index.get("series_name", "BIS 名义房价指数"),
        "value": round(index["value"], 2),
        "unit": "指数 (2010=100)",
        "period": index["period"],
        "yoy_pct": round(yoy["value"], 2) if yoy else None,
        "source": "BIS via DBnomics",
        "as_of": index["period"],
    }


def _cache_fresh(fetched_at: str | None) -> bool:
    if not fetched_at:
        return False
    try:
        dt = datetime.fromisoformat(fetched_at.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - dt).total_seconds() < settings.realtime_cache_hours * 3600
    except Exception:
        return False


def get_country_snapshot(country: str, force: bool = False) -> dict[str, Any]:
    country = (country or "").strip()
    cfg = COUNTRY_CODES.get(country)
    if not cfg:
        return {"country": country, "error": f"暂未配置实时数据源的国家：{country}"}

    if not force:
        with db.get_conn() as conn:
            row = conn.execute(
                "SELECT payload_json, fetched_at FROM macro_cache WHERE country=?", (country,)
            ).fetchone()
        if row and _cache_fresh(row["fetched_at"]):
            payload = json.loads(row["payload_json"])
            payload["cached"] = True
            payload["stale"] = False
            return payload

    with ThreadPoolExecutor(max_workers=5) as pool:
        fetched = list(pool.map(
            lambda spec: fetch_worldbank(str(cfg["iso3"]), spec[0], spec[1], spec[2]),
            WB_INDICATORS,
        ))
    indicators = [item for item in fetched if item]

    housing = None
    if cfg.get("fred"):
        housing = fetch_fred(str(cfg["fred"]))
    if not housing and cfg.get("iso2"):
        housing = fetch_bis(str(cfg["iso2"]))

    if not indicators and not housing:
        with db.get_conn() as conn:
            cached = conn.execute(
                "SELECT payload_json, fetched_at FROM macro_cache WHERE country=?", (country,)
            ).fetchone()
        if cached:
            payload = json.loads(cached["payload_json"])
            payload["cached"] = True
            payload["stale"] = True
            payload["note"] = f"实时源暂不可达，使用缓存快照（抓取于 {cached['fetched_at']}）。"
            return payload
        return {"country": country, "error": "实时数据源暂不可达，请稍后重试"}

    periods = [item.get("period") for item in indicators if item.get("period")]
    if housing and housing.get("period"):
        periods.append(housing["period"])
    as_of = max(periods) if periods else None
    payload = {
        "country": country,
        "iso3": cfg["iso3"],
        "as_of": as_of,
        "indicators": indicators,
        "housing": housing,
        "sources": sorted({item["source"] for item in indicators} | ({housing["source"]} if housing else set())),
        "fetched_at": db.now(),
        "cached": False,
        "stale": False,
        "note": "年度/季度公开数据，非实时成交价；不同国家口径与滞后不同。",
    }
    with db.get_conn() as conn:
        conn.execute(
            """INSERT INTO macro_cache(country, payload_json, fetched_at) VALUES (?,?,?)
               ON CONFLICT(country) DO UPDATE SET payload_json=excluded.payload_json, fetched_at=excluded.fetched_at""",
            (country, json.dumps(payload, ensure_ascii=False), db.now()),
        )
    return payload


def refresh_all(locations: list[dict[str, Any]], force: bool = True) -> dict[str, Any]:
    countries = sorted({loc.get("country", "") for loc in locations if loc.get("country")})
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda country: get_country_snapshot(country, force=force), countries))
    ok = [item for item in results if "error" not in item]
    return {
        "countries": len(countries),
        "ok": len(ok),
        "failed": [item["country"] for item in results if "error" in item],
        "as_of": max((item.get("as_of") or "" for item in ok), default=None),
        "items": results,
    }


def cache_stats() -> dict[str, Any]:
    with db.get_conn() as conn:
        rows = conn.execute("SELECT country, fetched_at FROM macro_cache ORDER BY country").fetchall()
    return {"countries": len(rows), "entries": [dict(row) for row in rows]}
