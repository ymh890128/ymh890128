"""Polymarket 公开只读接口：不需要账户、不需要私钥。"""

from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone

import requests

GAMMA = "https://gamma-api.polymarket.com"
CLOB = "https://clob.polymarket.com"

_s = requests.Session()
_s.headers["User-Agent"] = "tail-scanner/0.1"


def _req(method: str, url: str, tries: int = 5, **kw):
    for i in range(tries):
        try:
            r = _s.request(method, url, timeout=30, **kw)
            if r.status_code == 200:
                return r.json()
            if r.status_code in (429, 500, 502, 503, 504):
                time.sleep(2**i)
                continue
            raise RuntimeError(f"{url} -> {r.status_code} {r.text[:200]}")
        except requests.RequestException:
            if i == tries - 1:
                raise
            time.sleep(2**i)
    raise RuntimeError(f"giving up: {url}")


def iter_markets(**params):
    """Gamma /markets/keyset 全量翻页。"""
    cursor = None
    while True:
        p = dict(limit=500, include_tag="true", **params)
        if cursor:
            p["after_cursor"] = cursor
        d = _req("GET", f"{GAMMA}/markets/keyset", params=p)
        ms = d.get("markets") or []
        yield from ms
        cursor = d.get("next_cursor")
        if not cursor or not ms:
            return


def candidate_markets(min_volume: float, past_end_max_days: int) -> dict[str, dict]:
    """两类候选：A = UMA 已提案；B = 已过截止时间、还没关闭。按 market id 去重。"""
    now = datetime.now(timezone.utc)
    out: dict[str, dict] = {}
    for m in iter_markets(closed="false", uma_resolution_status="proposed", volume_num_min=min_volume):
        out[m["id"]] = m
    for m in iter_markets(
        closed="false",
        volume_num_min=min_volume,
        end_date_max=now.isoformat(),
        end_date_min=(now - timedelta(days=past_end_max_days)).isoformat(),
    ):
        out.setdefault(m["id"], m)
    return out


def get_market(market_id: str) -> dict:
    return _req("GET", f"{GAMMA}/markets/{market_id}")


def get_books(token_ids: list[str]) -> dict[str, dict]:
    """批量拉订单簿，返回 token_id -> book（asks 按价格升序）。"""
    out = {}
    for i in range(0, len(token_ids), 100):
        chunk = token_ids[i : i + 100]
        for b in _req("POST", f"{CLOB}/books", json=[{"token_id": t} for t in chunk]):
            b["asks"] = sorted(b.get("asks") or [], key=lambda x: float(x["price"]))
            b["bids"] = sorted(b.get("bids") or [], key=lambda x: -float(x["price"]))
            out[b["asset_id"]] = b
    return out


def best_ask(book: dict) -> float | None:
    return float(book["asks"][0]["price"]) if book.get("asks") else None


def fillable(book: dict, max_price: float, max_usd: float) -> tuple[float, float]:
    """按 ≤ max_price 吃卖单，最多花 max_usd，返回 (股数, 花费)。"""
    shares = cost = 0.0
    for lvl in book.get("asks") or []:
        p, sz = float(lvl["price"]), float(lvl["size"])
        if p > max_price:
            break
        take = min(sz, (max_usd - cost) / p)
        shares += take
        cost += take * p
        if cost >= max_usd - 1e-9:
            break
    return shares, cost


def jl(s, default=None):
    try:
        return json.loads(s) if isinstance(s, str) else (s if s is not None else default)
    except ValueError:
        return default
