"""尾盘扫描器：找"结果已出、等待结算"且还有便宜卖单的市场，推送提醒并记录模拟盘。

只读公开数据，不下单。

用法（在仓库根目录）：
  python -m bot.scanner once      扫一次
  python -m bot.scanner run       每 poll_seconds 秒扫一次，一直运行
  python -m bot.scanner report    查看模拟盘：提醒过的机会、5 分钟后还能不能买、最终输赢
  python -m bot.scanner test-notify  发一条测试消息到已配置的通知渠道（邮件 / 微信 / LINE / Telegram）

候选分两级：
  A：UMA 已提案（结果已上报，挑战期通常 2 小时）
  B：已过截止时间（endDate），还没提案 —— 结果大概率已出，但要人工确认
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

from . import notify
from .pm_api import best_ask, candidate_markets, fillable, get_books, get_market, jl

ROOT = Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------- 配置 / 存储


def load_config(path: str | None) -> dict:
    p = Path(path) if path else ROOT / "bot" / "config.json"
    if not p.exists():
        p = ROOT / "bot" / "config.example.json"
    return json.loads(p.read_text(encoding="utf-8"))


SCHEMA = """
CREATE TABLE IF NOT EXISTS alerts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  market_id TEXT, token_id TEXT, outcome TEXT, question TEXT, level TEXT, url TEXT,
  alerted_at REAL, ask REAL, avg_price REAL, shares REAL, cost REAL, fee REAL,
  ask_after REAL, cost_after REAL, checked_after_at REAL,
  resolved INTEGER DEFAULT 0, won INTEGER, resolved_at REAL,
  UNIQUE(market_id, token_id)
);
"""


def db(cfg: dict) -> sqlite3.Connection:
    path = Path(cfg["db_path"])
    if not path.is_absolute():
        path = ROOT / path
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    return con


# ---------------------------------------------------------------- 筛选


def tag_slugs(m: dict) -> set[str]:
    return {t.get("slug", "") for t in m.get("tags") or []}


def classify(m: dict, cfg: dict) -> str | None:
    """返回 'A' / 'B'，不符合条件返回 None。"""
    if not m.get("acceptingOrders") or not m.get("enableOrderBook", True):
        return None
    tags = tag_slugs(m)
    if tags & set(cfg["exclude_tags"]):
        return None
    q = (m.get("question") or "").lower()
    if any(k in q for k in cfg["exclude_keywords"]):
        return None
    status = m.get("umaResolutionStatus")
    if status == "proposed":
        return "A"
    if status:  # disputed 等
        return None
    end = m.get("endDate")
    if not end or datetime.fromisoformat(end.replace("Z", "+00:00")) > datetime.now(timezone.utc):
        return None
    if tags & set(cfg["level_b_exclude_tags"]):
        return None
    return "B"


def fee_rate(m: dict) -> float:
    if not m.get("feesEnabled"):
        return 0.0
    return float((m.get("feeSchedule") or {}).get("rate") or 0)


def event_url(m: dict) -> str:
    ev = (m.get("events") or [{}])[0]
    slug = ev.get("slug") or m.get("slug")
    return f"https://polymarket.com/event/{slug}"


# ---------------------------------------------------------------- 一次扫描


def scan_once(cfg: dict, con: sqlite3.Connection) -> int:
    markets = candidate_markets(cfg["min_volume_usd"], cfg["past_end_max_days"])
    picks = []  # (market, level, token, outcome)
    for m in markets.values():
        level = classify(m, cfg)
        if not level:
            continue
        tokens, outcomes = jl(m.get("clobTokenIds"), []), jl(m.get("outcomes"), [])
        prices = [float(x) for x in jl(m.get("outcomePrices"), [])]
        for tok, out, pr in zip(tokens, outcomes, prices):
            if pr >= cfg["min_price"] - 0.03:  # 粗筛，真实价格以订单簿为准
                picks.append((m, level, tok, out))

    books = get_books([p[2] for p in picks]) if picks else {}
    new = 0
    for m, level, tok, out in picks:
        book = books.get(tok)
        ask = best_ask(book) if book else None
        if ask is None or not (cfg["min_price"] <= ask <= cfg["max_price"]):
            continue
        shares, cost = fillable(book, cfg["max_price"], cfg["max_stake_usd"])
        if cost < cfg["min_fill_usd"]:
            continue
        avg = cost / shares
        fee = fee_rate(m) * shares * avg * (1 - avg)
        url = event_url(m)
        try:
            con.execute(
                "INSERT INTO alerts(market_id, token_id, outcome, question, level, url, alerted_at, ask, avg_price, shares, cost, fee)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (m["id"], tok, out, m["question"], level, url, time.time(), ask, avg, shares, cost, fee),
            )
            con.commit()
        except sqlite3.IntegrityError:
            continue  # 已经提醒过
        new += 1
        profit = shares - cost - fee
        head = "🟢 [A · UMA 已提案]" if level == "A" else "🟡 [B · 已过截止，待提案，请人工确认结果]"
        end = m.get("endDate")
        days_left = (datetime.fromisoformat(end.replace("Z", "+00:00")) - datetime.now(timezone.utc)).days if end else 0
        if days_left > 7:
            head += f"\n⚠️ 离截止还有 {days_left} 天：可能是提前结算，也可能是错误提案，下单前务必核对"
        notify.send(
            f"{head}\n{m['question']}\n"
            f"买入：{out}   卖一 {ask:.3f}\n"
            f"≤{cfg['max_price']} 可买：${cost:,.0f}（{shares:,.0f} 股，均价 {avg:.4f}）\n"
            f"预计利润：${profit:,.2f}（{100 * profit / cost:.2f}%），已扣估算手续费 ${fee:.2f}\n"
            f"截止：{(m.get('endDate') or '')[:16]}   成交额 ${float(m.get('volumeNum') or 0):,.0f}\n"
            f"{url}",
            title=f"{'🟢' if level == 'A' else '🟡'} Polymarket 机会 {100 * profit / cost:.1f}%：{m['question'][:60]}",
        )
    return new


# ---------------------------------------------------------------- 模拟盘跟踪


def follow_up(cfg: dict, con: sqlite3.Connection) -> None:
    """① 提醒 N 分钟后再看一次价格：还能不能买到；② 检查是否已结算、输赢。"""
    due = time.time() - cfg["price_check_after_minutes"] * 60
    rows = con.execute("SELECT * FROM alerts WHERE checked_after_at IS NULL AND alerted_at <= ?", (due,)).fetchall()
    if rows:
        books = get_books([r["token_id"] for r in rows])
        for r in rows:
            b = books.get(r["token_id"]) or {}
            _, cost = fillable(b, cfg["max_price"], cfg["max_stake_usd"])
            con.execute(
                "UPDATE alerts SET ask_after=?, cost_after=?, checked_after_at=? WHERE id=?",
                (best_ask(b) if b else None, cost, time.time(), r["id"]),
            )
        con.commit()

    for r in con.execute("SELECT * FROM alerts WHERE resolved=0").fetchall():
        m = get_market(r["market_id"])
        prices = [float(x) for x in jl(m.get("outcomePrices"), [])]
        tokens = jl(m.get("clobTokenIds"), [])
        if not m.get("closed") or sorted(prices) != [0.0, 1.0]:
            continue
        won = int(tokens[prices.index(1.0)] == r["token_id"])
        con.execute("UPDATE alerts SET resolved=1, won=?, resolved_at=? WHERE id=?", (won, time.time(), r["id"]))
        con.commit()
        if not won:
            notify.send(
                f"🔴 模拟盘亏损：{r['question']}\n押 {r['outcome']} @ {r['avg_price']:.4f}，结果输了\n{r['url']}",
                title=f"🔴 模拟盘亏损：{r['question'][:60]}",
            )


def report(con: sqlite3.Connection) -> None:
    rows = con.execute("SELECT * FROM alerts ORDER BY alerted_at").fetchall()
    if not rows:
        print("还没有提醒记录。")
        return
    fmt = "%m-%d %H:%M"
    print(f"{'时间':<12}{'级':<3}{'押':<8}{'均价':>7}{'可买$':>8}{'5分钟后卖一':>12}{'结果':>6}  问题")
    pnl = cost_all = 0.0
    still, checked = 0, 0
    for r in rows:
        t = datetime.fromtimestamp(r["alerted_at"]).strftime(fmt)
        res = "—" if not r["resolved"] else ("赢" if r["won"] else "输")
        after = f"{r['ask_after']:.3f}" if r["ask_after"] else "—"
        print(f"{t:<12}{r['level']:<3}{r['outcome'][:7]:<8}{r['avg_price']:>7.4f}{r['cost']:>8.0f}{after:>12}{res:>6}  {r['question'][:60]}")
        if r["checked_after_at"]:
            checked += 1
            still += (r["cost_after"] or 0) >= 100
        if r["resolved"]:
            cost_all += r["cost"]
            pnl += (r["shares"] - r["cost"] - r["fee"]) if r["won"] else (-r["cost"] - r["fee"])
    resolved = [r for r in rows if r["resolved"]]
    print(f"\n提醒 {len(rows)} 次；已结算 {len(resolved)}，赢 {sum(r['won'] for r in resolved)}，输 {sum(1 - r['won'] for r in resolved)}")
    if cost_all:
        print(f"模拟盘（每次按可买金额全部买入）：投入 ${cost_all:,.0f}，盈亏 ${pnl:,.2f}（{100 * pnl / cost_all:.2f}%）")
    if checked:
        print(f"提醒后 5 分钟仍能买到 ≥$100：{still}/{checked}")


# ---------------------------------------------------------------- 入口


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["once", "run", "report", "test-notify"])
    ap.add_argument("--config")
    a = ap.parse_args()
    cfg = load_config(a.config)
    con = db(cfg)

    if a.cmd == "report":
        report(con)
        return
    if a.cmd == "test-notify":
        ch = notify.enabled()
        print("已配置的通知渠道：", "、".join(ch) or "无（只打印到终端）")
        notify.send("✅ Polymarket 扫描器测试消息：收到这条说明通知配置成功。", title="Polymarket 扫描器测试")
        return
    print("通知渠道：", "、".join(notify.enabled()) or "无（只打印到终端）", flush=True)
    while True:
        t0 = time.time()
        try:
            n = scan_once(cfg, con)
            follow_up(cfg, con)
            print(f"[{datetime.now():%H:%M:%S}] 扫描完成，新提醒 {n} 个，用时 {time.time() - t0:.0f}s", flush=True)
        except Exception:  # noqa: BLE001  —— 单次失败不退出
            traceback.print_exc()
        if a.cmd == "once":
            return
        time.sleep(max(5, cfg["poll_seconds"] - (time.time() - t0)))


if __name__ == "__main__":
    main()
