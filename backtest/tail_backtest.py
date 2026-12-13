"""尾盘高概率合约回测。

问题：在已经结算的市场里，截止前 N 小时内以 0.97~0.995 成交的合约，
最后真正赢的比例是多少？每买 1 美元平均赚多少？按品类、离结算的时间分组统计。

数据来源（均为公开接口，不需要账号）：
  - Gamma API  : 已结算市场列表、结算结果、标签、手续费
  - Data API v2: 每个市场的逐笔成交

用法：
  python backtest/tail_backtest.py --days 30 --min-volume 20000
输出：
  backtest/out/fills.csv        每一笔符合条件的成交
  backtest/out/summary.csv      分组汇总
  backtest/out/losses.csv       买了高价却输掉的市场（重点人工复查）
"""

from __future__ import annotations

import argparse
import csv
import json
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

GAMMA = "https://gamma-api.polymarket.com/markets"
TRADES = "https://data-api.polymarket.com/v2/trades"
OUT = Path(__file__).parent / "out"

# 离结算（closedTime）多少小时：分桶
TIME_BUCKETS = [(0, 2, "0-2h"), (2, 6, "2-6h"), (6, 24, "6-24h"), (24, 72, "24-72h")]
PRICE_BUCKETS = [(0.97, 0.98, "0.97-0.98"), (0.98, 0.99, "0.98-0.99"), (0.99, 0.996, "0.99-0.995")]

session = requests.Session()


def get(url: str, params: dict, tries: int = 6):
    for i in range(tries):
        try:
            r = session.get(url, params=params, timeout=30)
            if r.status_code == 200:
                return r.json()
            if r.status_code in (429, 500, 502, 503, 504):
                time.sleep(2**i)
                continue
            raise RuntimeError(f"{r.status_code} {r.text[:200]}")
        except requests.RequestException:
            time.sleep(2**i)
    raise RuntimeError(f"giving up on {url} {params}")


def parse_ts(s: str) -> datetime:
    s = s.replace(" ", "T")
    if s.endswith("+00"):
        s += ":00"
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    return datetime.fromisoformat(s)


def category(tags: list[dict] | None) -> str:
    slugs = {t.get("slug", "") for t in tags or []}
    for key, name in [
        ("sports", "sports"),
        ("crypto", "crypto"),
        ("politics", "politics"),
        ("elections", "politics"),
        ("geopolitics", "politics"),
        ("economy", "finance"),
        ("finance", "finance"),
        ("business", "finance"),
        ("tech", "tech"),
        ("culture", "culture"),
        ("pop-culture", "culture"),
        ("weather", "weather"),
    ]:
        if key in slugs:
            return name
    return "other"


def fetch_markets(days: int, min_volume: float) -> list[dict]:
    """拉取最近 days 天内结算、成交额 >= min_volume、结果明确（一边为 1）的二元市场。"""
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    out, cursor, seen = [], None, 0
    while True:
        params = dict(
            closed="true",
            order="closedTime",
            ascending="false",
            limit=100,
            volume_num_min=min_volume,
            include_tag="true",
        )
        if cursor:
            params["after_cursor"] = cursor
        d = get(GAMMA + "/keyset", params)
        page, cursor = d.get("markets") or [], d.get("next_cursor")
        if not page:
            break
        seen += len(page)
        stop = False
        for m in page:
            if not m.get("closedTime"):
                continue
            closed = parse_ts(m["closedTime"])
            if closed < cutoff:
                stop = True
                break
            try:
                prices = [float(p) for p in json.loads(m["outcomePrices"])]
                tokens = json.loads(m["clobTokenIds"])
                outcomes = json.loads(m["outcomes"])
            except (KeyError, TypeError, ValueError):
                continue
            if len(prices) != 2 or sorted(prices) != [0.0, 1.0]:
                continue  # 未结算 / 50-50 / 非二元
            fee = m.get("feeSchedule") or {}
            out.append(
                dict(
                    id=m["id"],
                    condition=m["conditionId"],
                    question=m["question"],
                    event=(m.get("events") or [{}])[0].get("title", ""),
                    category=category(m.get("tags")),
                    closed_ts=closed.timestamp(),
                    end_ts=parse_ts(m["endDate"]).timestamp() if m.get("endDate") else None,
                    winner=tokens[prices.index(1.0)],
                    outcomes=dict(zip(tokens, outcomes)),
                    fee_rate=float(fee.get("rate", 0)) if m.get("feesEnabled") else 0.0,
                    auto=bool(m.get("automaticallyResolved")),
                    volume=float(m.get("volumeNum") or 0),
                )
            )
        if seen % 1000 == 0:
            print(f"  markets: scanned={seen} kept={len(out)} 最近={m.get('closedTime', '')[:16]}", flush=True)
        if stop or not cursor:
            break
    return out


def fetch_tail_fills(m: dict, lo: float, hi: float, window_h: float) -> list[dict]:
    """逐笔成交（新到旧），只取结算前 window_h 小时、价格在 [lo, hi] 的。"""
    since = m["closed_ts"] - window_h * 3600
    fills, seen, cursor = [], set(), None
    for _ in range(200):  # 安全上限
        params = dict(conditionId=m["condition"], limit=500)
        if cursor:
            params["cursor"] = cursor
        d = get(TRADES, params)
        rows = d.get("data", [])
        for t in rows:
            ts = t["timestamp"]
            if ts > m["closed_ts"] or ts < since:
                continue
            p = float(t["price"])
            if not (lo <= p <= hi):
                continue
            key = (t["transaction_hash"], t["token_id"], p, t["size"])
            if key in seen:
                continue
            seen.add(key)
            size = float(t["size"])
            fills.append(
                dict(
                    market_id=m["id"],
                    category=m["category"],
                    question=m["question"],
                    outcome=t.get("outcome") or m["outcomes"].get(t["token_id"], ""),
                    price=p,
                    shares=size,
                    notional=p * size,
                    hours_before_close=(m["closed_ts"] - ts) / 3600,
                    after_end=bool(m["end_ts"] and ts > m["end_ts"]),
                    won=t["token_id"] == m["winner"],
                    fee_rate=m["fee_rate"],
                    auto_resolved=m["auto"],
                )
            )
        pg = d.get("pagination") or {}
        if not rows or not pg.get("has_more") or rows[-1]["timestamp"] < since:
            break
        cursor = pg.get("next_cursor")
    return fills


def bucket(v, buckets):
    for a, b, name in buckets:
        if a <= v < b:
            return name
    return None


def summarize(fills: list[dict]) -> list[dict]:
    groups = defaultdict(list)
    for f in fills:
        tb, pb = bucket(f["hours_before_close"], TIME_BUCKETS), bucket(f["price"], PRICE_BUCKETS)
        if not tb or not pb:
            continue
        res = "res:auto" if f["auto_resolved"] else "res:uma"  # 自动结算 vs UMA 人工提案
        for key in [(res, tb, "ALL"), (res, "ALL", "ALL"), (f["category"], tb, pb), (f["category"], tb, "ALL"), (f["category"], "ALL", "ALL"), ("ALL", tb, "ALL"), ("ALL", "ALL", pb), ("ALL", "ALL", "ALL")]:
            groups[key].append(f)
    rows = []
    for (cat, tb, pb), fs in sorted(groups.items()):
        notional = sum(f["notional"] for f in fs)
        # 每股：赢 → 1-p，输 → -p；手续费按 rate*p*(1-p) 估算（只对吃单收取）
        pnl = sum(f["shares"] * ((1 - f["price"]) if f["won"] else -f["price"]) for f in fs)
        fee = sum(f["shares"] * f["fee_rate"] * f["price"] * (1 - f["price"]) for f in fs)
        lost_mkts = {f["market_id"] for f in fs if not f["won"]}
        rows.append(
            dict(
                category=cat,
                hours_before_close=tb,
                price=pb,
                fills=len(fs),
                markets=len({f["market_id"] for f in fs}),
                lost_markets=len(lost_mkts),
                notional_usd=round(notional),
                win_rate_by_usd=round(sum(f["notional"] for f in fs if f["won"]) / notional, 5) if notional else None,
                avg_price=round(sum(f["price"] * f["shares"] for f in fs) / sum(f["shares"] for f in fs), 4),
                return_pct=round(100 * pnl / notional, 3) if notional else None,
                return_after_taker_fee_pct=round(100 * (pnl - fee) / notional, 3) if notional else None,
            )
        )
    return rows


def write_csv(path: Path, rows: list[dict]):
    if not rows:
        path.write_text("")
        return
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=30, help="回看多少天内结算的市场")
    ap.add_argument("--min-volume", type=float, default=20000, help="市场最小总成交额（美元）")
    ap.add_argument("--lo", type=float, default=0.97)
    ap.add_argument("--hi", type=float, default=0.995)
    ap.add_argument("--window", type=float, default=72, help="只看结算前多少小时")
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--max-markets", type=int, default=0, help="调试用：只跑前 N 个市场")
    a = ap.parse_args()

    OUT.mkdir(exist_ok=True)
    print("拉取已结算市场…", flush=True)
    markets = fetch_markets(a.days, a.min_volume)
    if a.max_markets:
        markets = markets[: a.max_markets]
    print(f"共 {len(markets)} 个市场，开始拉逐笔成交…", flush=True)

    fills, done = [], 0
    with ThreadPoolExecutor(a.workers) as ex:
        futs = {ex.submit(fetch_tail_fills, m, a.lo, a.hi, a.window): m for m in markets}
        for fu in as_completed(futs):
            done += 1
            try:
                fills.extend(fu.result())
            except Exception as e:  # noqa: BLE001
                print(f"  跳过 {futs[fu]['id']}: {e}")
            if done % 100 == 0:
                print(f"  {done}/{len(markets)}  fills={len(fills)}", flush=True)

    write_csv(OUT / "fills.csv", fills)
    summary = summarize(fills)
    write_csv(OUT / "summary.csv", summary)

    losses = defaultdict(lambda: dict(notional=0.0, fills=0))
    for f in fills:
        if not f["won"]:
            l = losses[f["market_id"]]
            l.update(market_id=f["market_id"], category=f["category"], question=f["question"], outcome_bought=f["outcome"])
            l["notional"] += f["notional"]
            l["fills"] += 1
            l["min_hours_before_close"] = min(l.get("min_hours_before_close", 1e9), f["hours_before_close"])
    write_csv(OUT / "losses.csv", sorted(losses.values(), key=lambda r: -r["notional"]))

    print("\n=== 汇总（category × 离结算时间，全部价格段）===")
    print(f"{'品类':<10}{'时间':<9}{'市场':>7}{'输的市场':>9}{'成交额$':>13}{'胜率':>9}{'收益%':>8}{'扣费%':>8}")
    for r in summary:
        if r["price"] == "ALL":
            print(f"{r['category']:<10}{r['hours_before_close']:<9}{r['markets']:>7}{r['lost_markets']:>9}{r['notional_usd']:>13,}{r['win_rate_by_usd']:>9.4f}{r['return_pct']:>8.2f}{r['return_after_taker_fee_pct']:>8.2f}")
    print(f"\n明细写入 {OUT}/")


if __name__ == "__main__":
    main()
