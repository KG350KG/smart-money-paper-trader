#!/usr/bin/env python3
"""
Crypto signal paper trader: runs several $10k paper portfolios side by side, each driven by
one kind of signal, so the data shows which (if any) has an edge after fees.

Portfolios (all LONG-ONLY SPOT, the only thing a Canadian retail trader can do on a
registered Canadian platform):
  smart_money  Consensus of ~100 consistently profitable Hyperliquid traders' open positions.
  perp_flow    Perp positioning flow: price up + open interest (in coins) up over 24h, funding not crowded.
  etf_flow     US spot ETF net flows (Farside) for BTC, ETH, SOL: hold while 5-day net flow is positive.
  combined     Hold a coin when at least 2 of the 3 signals above say long
               (both smart_money and perp_flow for coins with no ETF).
Plus a research-only "shadow long/short" book that follows smart money both ways (not
available to retail traders here), and two benchmarks: BTC buy-and-hold and an equal-weight hold.

Data: Hyperliquid public API and Farside's public tables. No API keys. No real orders, ever.
Standard library only.

Usage:
  python paper_trader.py --data-dir data
  python paper_trader.py --data-dir data --fixture snapshot.json   # offline test
"""
import argparse, csv, html, json, os, re, sys, time, urllib.request
from datetime import datetime, timezone

API = "https://api.hyperliquid.xyz/info"
LEADERBOARD = "https://stats-data.hyperliquid.xyz/Mainnet/leaderboard"
FARSIDE = {"BTC": "https://farside.co.uk/btc/", "ETH": "https://farside.co.uk/eth/", "SOL": "https://farside.co.uk/sol/"}
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"

BOOKS = ["smart_money", "perp_flow", "etf_flow", "combined", "perp_flow_steady", "smart_money_loose"]
# Added 2026-12-13 (paper only, the original four books are unchanged):
# - perp_flow_steady: perp_flow's own enter/exit rules, but each coin gets a fixed 20% slot bought from cash,
#   holdings are never trimmed or re-weighted when another coin enters or leaves, and a coin is held at least
#   24h before the exit rule can sell it. Tests whether perp_flow's churn (about $58 of fees in one day) costs it.
# - smart_money_loose: smart_money with a lower bar (consensus >= 0.15, breadth >= 0, exit below 0.05 or
#   breadth < 0). The cohort has been net short almost every coin; at this bar only ADA qualified in the
#   first 9 days.

CONFIG = {
    "start_cash_usd": 10_000.0,
    # Spot coins on Kraken / Coinbase Canada that also trade as Hyperliquid perps.
    "universe": ["BTC", "ETH", "SOL", "XRP", "DOGE", "ADA", "LINK", "AVAX", "LTC", "SUI", "DOT"],
    # smart money cohort
    "cohort_size": 100,
    "cohort_refresh_days": 7,
    "min_account_value": 100_000,
    "min_alltime_pnl": 500_000,
    "min_alltime_roi": 0.20,
    "max_month_turnover": 100,      # month volume / equity; above this looks like a market maker
    "min_holders": 5,
    "min_position_usd": 10_000,
    "enter_consensus": 0.25,
    "enter_breadth": 0.20,
    "exit_consensus": 0.10,
    # perp flow
    "pf_enter_price_chg": 0.01,     # 24h price change to enter
    "pf_enter_oi_chg": 0.03,        # 24h open-interest change (in coins) to enter
    "pf_exit_price_chg": -0.01,     # exit when 24h price change falls below this
    "pf_max_funding_ann": 0.25,     # don't enter when annualised funding is above 25% (crowded longs)
    "pf_exit_funding_ann": 0.60,    # exit when funding is extreme
    # etf flow
    "etf_days": 5,
    # portfolio
    "max_weight": 0.25,
    "rebalance_threshold": 0.03,
    "fee_rate": 0.0040,             # Kraken Pro starter taker fee per side
    "slippage": 0.0010,
    "max_drawdown_kill": 0.25,
    # perp_flow_steady
    "steady_slot": 0.20, "steady_max_coins": 5, "steady_min_hold_h": 24, "steady_min_buy_usd": 100,
}
LOOSE = {"enter_consensus": 0.15, "enter_breadth": 0.0, "exit_consensus": 0.05, "exit_breadth_min": 0.0}


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_ts(s):
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def post(body, retries=3):
    data = json.dumps(body).encode()
    for i in range(retries):
        try:
            req = urllib.request.Request(API, data=data, headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read())
        except Exception:
            if i == retries - 1:
                raise
            time.sleep(2 * (i + 1))


def get_text(url, timeout=120):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html,application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


# ================================================================ smart money
def select_cohort(rows, cfg):
    out = []
    for r in rows:
        w = {k: {kk: float(vv) for kk, vv in v.items()} for k, v in r["windowPerformances"]}
        av = float(r["accountValue"])
        if av < cfg["min_account_value"]:
            continue
        at, mo = w["allTime"], w["month"]
        if at["pnl"] < cfg["min_alltime_pnl"] or at["roi"] < cfg["min_alltime_roi"]:
            continue
        if mo["pnl"] <= 0 or mo["vlm"] <= 0 or mo["vlm"] / av > cfg["max_month_turnover"]:
            continue
        out.append({"address": r["ethAddress"], "account_value": av,
                    "alltime_pnl": at["pnl"], "month_pnl": mo["pnl"], "month_roi": mo["roi"]})
    out.sort(key=lambda x: -x["alltime_pnl"])
    return out[: cfg["cohort_size"]]


def fetch_positions(addresses):
    pos = {}
    for a in addresses:
        try:
            j = post({"type": "clearinghouseState", "user": a})
            pos[a] = [{"coin": p["position"]["coin"], "szi": float(p["position"]["szi"]),
                       "value": float(p["position"]["positionValue"])} for p in j.get("assetPositions", [])]
        except Exception as e:
            print(f"warn: positions for {a} failed: {e}", file=sys.stderr)
        time.sleep(0.15)
    return pos


def aggregate(positions, cfg):
    agg = {c: {"long_usd": 0.0, "short_usd": 0.0, "longs": 0, "shorts": 0} for c in cfg["universe"]}
    for plist in positions.values():
        for p in plist:
            c = p["coin"]
            if c not in agg or abs(p["value"]) < cfg["min_position_usd"]:
                continue
            side = "long" if p["szi"] > 0 else "short" if p["szi"] < 0 else None
            if side:
                agg[c][side + "_usd"] += abs(p["value"]); agg[c][side + "s"] += 1
    for a in agg.values():
        gross, holders = a["long_usd"] + a["short_usd"], a["longs"] + a["shorts"]
        a["holders"] = holders
        a["consensus"] = (a["long_usd"] - a["short_usd"]) / gross if gross else 0.0
        a["breadth"] = (a["longs"] - a["shorts"]) / holders if holders else 0.0
    return agg


def smc_longs(agg, held, cfg):
    out = set()
    for c, a in agg.items():
        enough = a["holders"] >= cfg["min_holders"]
        if c in held:
            if enough and a["consensus"] >= cfg["exit_consensus"] and a["breadth"] >= cfg.get("exit_breadth_min", 1e-9):
                out.add(c)
        elif enough and a["consensus"] >= cfg["enter_consensus"] and a["breadth"] >= cfg["enter_breadth"]:
            out.add(c)
    return out


# ================================================================ perp flow
def parse_ctxs(meta_ctxs, universe):
    meta, ctxs = meta_ctxs
    out = {}
    for u, cx in zip(meta["universe"], ctxs):
        if u["name"] in universe:
            out[u["name"]] = {"funding": float(cx["funding"]), "oi": float(cx["openInterest"]),
                              "mark": float(cx["markPx"]), "prev_day": float(cx["prevDayPx"])}
    return out


def perp_features(ctx, state, ts):
    """Adds 24h OI change using stored history (needs ~24h of runs before it works)."""
    hist = state.setdefault("oi_hist", {})
    now = parse_ts(ts)
    feats = {}
    for c, x in ctx.items():
        h = hist.setdefault(c, [])
        h.append([ts, x["oi"]])
        h[:] = [e for e in h if (now - parse_ts(e[0])).total_seconds() <= 30 * 3600]
        old = [e for e in h if (now - parse_ts(e[0])).total_seconds() >= 20 * 3600]
        oi_chg = (x["oi"] / old[0][1] - 1) if old and old[0][1] else None
        feats[c] = {"price_chg": x["mark"] / x["prev_day"] - 1 if x["prev_day"] else 0.0,
                    "oi_chg": oi_chg, "funding_ann": x["funding"] * 24 * 365}
    return feats


def perp_longs(feats, held, cfg):
    out = set()
    for c, f in feats.items():
        if c in held:
            if f["price_chg"] > cfg["pf_exit_price_chg"] and f["funding_ann"] < cfg["pf_exit_funding_ann"]:
                out.add(c)
        elif f["oi_chg"] is not None and f["price_chg"] >= cfg["pf_enter_price_chg"] \
                and f["oi_chg"] >= cfg["pf_enter_oi_chg"] and f["funding_ann"] < cfg["pf_max_funding_ann"]:
            out.add(c)
    return out


# ================================================================ etf flow
def parse_farside(page):
    """Returns [(date_str, total_flow_usd_m)] for reported days, oldest first."""
    m = re.search(r'<table[^>]*class="[^"]*etf[^"]*"[^>]*>(.*?)</table>', page, re.S | re.I)
    if not m:
        raise ValueError("Farside table not found")
    rows = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", m.group(1), re.S | re.I):
        cells = [html.unescape(re.sub(r"<[^>]+>", "", td)).strip()
                 for td in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", tr, re.S | re.I)]
        if len(cells) < 2 or not re.match(r"\d{1,2} \w{3} \d{4}$", cells[0]):
            continue
        if all(v in ("-", "") for v in cells[1:-1]):
            continue  # day not reported yet
        v = cells[-1].replace(",", "")
        neg = v.startswith("(")
        v = v.strip("()")
        try:
            rows.append((cells[0], -float(v) if neg else float(v)))
        except ValueError:
            continue
    return rows


def etf_signals(flows, cfg):
    out = {}
    for c, rows in flows.items():
        last = rows[-cfg["etf_days"]:]
        out[c] = {"sum": sum(v for _, v in last), "last_day": last[-1][0] if last else None}
    return out


def etf_longs(sig):
    return {c for c, s in sig.items() if s["sum"] > 0}


# ================================================================ portfolio
def new_book(cfg):
    s = cfg["start_cash_usd"]
    return {"cash": s, "holdings": {}, "fees_paid": 0.0, "peak": s, "killed": False, "trades": 0, "note": ""}


def equity(book, mids):
    return book["cash"] + sum(q * mids[c] for c, q in book["holdings"].items())


def targets_for(longs, cfg):
    if not longs:
        return {}
    w = min(cfg["max_weight"], 1.0 / len(longs))
    return {c: w for c in sorted(longs)}


def rebalance(name, book, targets, mids, cfg, ts):
    trades, eq = [], equity(book, mids)
    cost = cfg["fee_rate"] + cfg["slippage"]
    plan = []
    for c in set(book["holdings"]) | set(targets):
        cur = book["holdings"].get(c, 0.0) * mids[c]
        delta = targets.get(c, 0.0) * eq - cur
        full_exit = c not in targets and cur > 0
        if full_exit or abs(delta) > cfg["rebalance_threshold"] * eq:
            plan.append((c, delta, full_exit))
    for c, delta, full_exit in sorted(plan, key=lambda x: x[1]):  # sells first
        px = mids[c]
        if delta < 0:
            have = book["holdings"].get(c, 0.0)
            qty = have if full_exit else min(-delta / px, have)
            notional = qty * px; fee = notional * cost
            book["cash"] += notional - fee
            book["holdings"][c] = have - qty
            if book["holdings"][c] <= 1e-12:
                book["holdings"].pop(c)
            side = "SELL"
        else:
            notional = min(delta, book["cash"] / (1 + cost))
            if notional <= 0:
                continue
            fee = notional * cost; qty = notional / px
            book["cash"] -= notional + fee
            book["holdings"][c] = book["holdings"].get(c, 0.0) + qty
            side = "BUY"
        book["fees_paid"] += fee; book["trades"] += 1
        trades.append([ts, name, side, c, f"{qty:.8f}", f"{px:.6f}", f"{notional:.2f}", f"{fee:.2f}"])
    return trades


def steady_rebalance(name, book, longs, mids, cfg, ts):
    """perp_flow_steady: sell only on the exit rule after the minimum hold (or the kill switch); buy new coins
    with cash into fixed slots; never resize what is already held."""
    trades, cost = [], cfg["fee_rate"] + cfg["slippage"]
    opened = book.setdefault("opened", {})
    eq = equity(book, mids)
    for c in sorted(book["holdings"]):
        held_h = (parse_ts(ts) - parse_ts(opened.get(c, ts))).total_seconds() / 3600
        if book["killed"] or (c not in longs and held_h >= cfg["steady_min_hold_h"]):
            qty = book["holdings"].pop(c); px = mids[c]
            notional = qty * px; fee = notional * cost
            book["cash"] += notional - fee; book["fees_paid"] += fee; book["trades"] += 1
            opened.pop(c, None)
            trades.append([ts, name, "SELL", c, f"{qty:.8f}", f"{px:.6f}", f"{notional:.2f}", f"{fee:.2f}"])
    if book["killed"]:
        return trades
    for c in sorted(longs):
        if c in book["holdings"] or len(book["holdings"]) >= cfg["steady_max_coins"]:
            continue
        notional = min(cfg["steady_slot"] * eq, book["cash"] / (1 + cost))
        if notional < cfg["steady_min_buy_usd"]:
            break
        px = mids[c]; fee = notional * cost; qty = notional / px
        book["cash"] -= notional + fee; book["fees_paid"] += fee; book["trades"] += 1
        book["holdings"][c] = qty; opened[c] = ts
        trades.append([ts, name, "BUY", c, f"{qty:.8f}", f"{px:.6f}", f"{notional:.2f}", f"{fee:.2f}"])
    return trades


def update_shadow_ls(state, agg, mids, cfg):
    """Research only: follows smart money long AND short with perps (not available to retail here)."""
    b = state.setdefault("shadow_ls", {"equity": cfg["start_cash_usd"], "pos": {}, "last_px": {}, "fees": 0.0})
    for c, notional in b["pos"].items():
        if c in mids and c in b["last_px"]:
            b["equity"] += notional * (mids[c] / b["last_px"][c] - 1)
    picks = {}
    for c, a in agg.items():
        if a["holders"] >= cfg["min_holders"] and abs(a["consensus"]) >= cfg["enter_consensus"] \
                and abs(a["breadth"]) >= cfg["enter_breadth"] and (a["consensus"] > 0) == (a["breadth"] > 0):
            picks[c] = 1 if a["consensus"] > 0 else -1
    w = min(cfg["max_weight"], 1.0 / len(picks)) if picks else 0
    new = {c: s * w * b["equity"] for c, s in picks.items()}
    cost = 0.00045 + cfg["slippage"]
    turnover = sum(abs(new.get(c, 0) - b["pos"].get(c, 0)) for c in set(new) | set(b["pos"]))
    b["equity"] -= turnover * cost; b["fees"] += turnover * cost
    b["pos"], b["last_px"] = new, dict(mids)
    return b


# ================================================================ io
def append_csv(path, header, rows):
    if os.path.exists(path):  # header changed (new books added): rewrite the old rows under the new header once
        old = list(csv.reader(open(path)))
        if old and old[0] != header:
            idx = {h: i for i, h in enumerate(old[0])}
            with open(path, "w", newline="") as f:
                csv.writer(f).writerows([header] + [[r[idx[h]] if h in idx and idx[h] < len(r) else "" for h in header]
                                                    for r in old[1:]])
    new = not os.path.exists(path)
    with open(path, "a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(header)
        w.writerows(rows)


def write_report(d, state, mids, cfg, ts, sig, longs_by_book, warnings):
    start = cfg["start_cash_usd"]
    b = state["bench"]
    btc = b["btc_qty"] * mids["BTC"]
    ew = sum(q * mids[c] for c, q in b["ew_qty"].items() if c in mids)
    L = ["# Crypto signal paper trading report", "",
         f"Last run: {ts} UTC. Started: {state['started']}. Runs: {state['runs']}. PAPER TRADING ONLY: no real orders.", ""]
    if warnings:
        L += ["Data warnings this run: " + "; ".join(warnings), ""]
    L += ["| Portfolio | Value (USD) | Return | Drawdown from peak | Fees paid | Trades | Holding |",
          "|---|---:|---:|---:|---:|---:|---|"]
    for name in BOOKS:
        bk = state["books"][name]; eq = equity(bk, mids)
        hold = ", ".join(sorted(bk["holdings"])) or "cash"
        if bk["killed"]:
            hold += " (KILL SWITCH: stopped)"
        L.append(f"| {name} | {eq:,.2f} | {eq/start-1:+.2%} | {1-eq/bk['peak']:.1%} | {bk['fees_paid']:,.2f} | {bk['trades']} | {hold} |")
    ls = state["shadow_ls"]["equity"]
    L += [f"| BTC buy and hold (benchmark) | {btc:,.2f} | {btc/start-1:+.2%} | | | | BTC |",
          f"| Equal-weight hold (benchmark) | {ew:,.2f} | {ew/start-1:+.2%} | | | | all 11 |",
          f"| Shadow long/short smart money (research only) | {ls:,.2f} | {ls/start-1:+.2%} | | {state['shadow_ls']['fees']:,.2f} | | |",
          "", "## Signals this run", "",
          "| Coin | Price | Smart money consensus (longs/shorts) | 24h price | 24h OI | Funding (ann.) | ETF 5-day flow ($M) | Votes |",
          "|---|---:|---|---:|---:|---:|---:|---|"]
    for c in cfg["universe"]:
        a = sig["agg"].get(c); f = sig["perp"].get(c); e = sig["etf"].get(c)
        votes = [n for n in ("smart_money", "perp_flow", "etf_flow") if c in longs_by_book.get(n, set())]
        px = mids[c]
        L.append(f"| {c} | " + (f"{px:,.2f}" if px >= 100 else f"{px:.4g}") + " | "
                 + (f"{a['consensus']:+.2f} ({a['longs']}/{a['shorts']})" if a else "n/a") + " | "
                 + (f"{f['price_chg']:+.1%} | " + (f"{f['oi_chg']:+.1%}" if f['oi_chg'] is not None else "building") + f" | {f['funding_ann']:+.1%}" if f else "n/a | n/a | n/a")
                 + " | " + (f"{e['sum']:+,.0f}" if e else "") + f" | {', '.join(votes) or '-'} |")
    L += ["", f"Smart money cohort: {state['cohort_size']} traders, refreshed {state['cohort_refreshed']}. "
          "24h open-interest change needs about a day of runs before perp_flow can enter."]
    with open(os.path.join(d, "report.md"), "w") as fh:
        fh.write("\n".join(L) + "\n")


# ================================================================ main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", default="data")
    ap.add_argument("--fixture")
    args = ap.parse_args()
    cfg, d = dict(CONFIG), args.data_dir
    os.makedirs(d, exist_ok=True)
    ts = now_iso()
    sp = os.path.join(d, "state.json")
    state = json.load(open(sp)) if os.path.exists(sp) else None
    fx = json.load(open(args.fixture)) if args.fixture else None
    warnings = []

    # ---- prices + perp contexts (required)
    mc = fx["meta_ctxs"] if fx else post({"type": "metaAndAssetCtxs"})
    ctx = parse_ctxs(mc, cfg["universe"])
    mids = {c: x["mark"] for c, x in ctx.items()}
    missing = [c for c in cfg["universe"] if c not in mids]
    if missing:
        warnings.append(f"no price for {missing}")
        cfg["universe"] = [c for c in cfg["universe"] if c in mids]

    if state is None:
        s = cfg["start_cash_usd"]; per = s / len(cfg["universe"])
        state = {"started": ts, "runs": 0, "cohort": [], "cohort_refreshed": None, "cohort_size": 0,
                 "books": {}, "bench": {"btc_qty": s / mids["BTC"], "ew_qty": {c: per / mids[c] for c in cfg["universe"]}}}
    if "books" not in state:  # migrate from the single-portfolio version
        old = {k: state.pop(k) for k in ("cash", "holdings", "fees_paid", "killed", "peak") if k in state}
        state["books"] = {"smart_money": {**new_book(cfg), **old}}
    for n in BOOKS:
        state["books"].setdefault(n, new_book(cfg))

    # ---- smart money
    agg = {}
    try:
        stale = True
        if state["cohort_refreshed"]:
            stale = (parse_ts(ts) - parse_ts(state["cohort_refreshed"])).total_seconds() / 86400 >= cfg["cohort_refresh_days"]
        if stale or not state["cohort"]:
            if fx and "cohort" in fx:
                cohort = fx["cohort"]
            else:
                rows = fx["leaderboard_rows"] if fx else json.loads(get_text(LEADERBOARD))["leaderboardRows"]
                cohort = select_cohort(rows, cfg)
            state.update(cohort=[c["address"] for c in cohort], cohort_refreshed=ts, cohort_size=len(cohort))
            with open(os.path.join(d, "cohort.json"), "w") as fh:
                json.dump({"refreshed": ts, "traders": cohort}, fh, indent=1)
        positions = fx["positions"] if fx else fetch_positions(state["cohort"])
        agg = aggregate(positions, cfg)
    except Exception as e:
        warnings.append(f"smart money data failed ({e}); smart_money book held")

    # ---- perp flow
    feats = perp_features(ctx, state, ts)

    # ---- etf flow
    flows = {}
    for c, url in FARSIDE.items():
        try:
            page = fx["farside"][c] if fx else get_text(url, timeout=60)
            flows[c] = parse_farside(page)
            if not flows[c]:
                raise ValueError("no rows parsed")
        except Exception as e:
            warnings.append(f"ETF flow {c} failed ({e})")
    esig = etf_signals(flows, cfg)

    # ---- decide per book (a book whose data failed keeps its holdings)
    held = {n: set(state["books"][n]["holdings"]) for n in BOOKS}
    longs = {}
    if agg:
        longs["smart_money"] = smc_longs(agg, held["smart_money"], cfg)
    longs["perp_flow"] = perp_longs(feats, held["perp_flow"], cfg)
    longs["perp_flow_steady"] = perp_longs(feats, held["perp_flow_steady"], cfg)
    if agg:
        longs["smart_money_loose"] = smc_longs(agg, held["smart_money_loose"], {**cfg, **LOOSE})
    if len(flows) == len(FARSIDE):
        longs["etf_flow"] = etf_longs(esig)
    if "smart_money" in longs:
        comb = set()
        for c in cfg["universe"]:
            votes = (c in longs["smart_money"]) + (c in longs["perp_flow"])
            if c in FARSIDE:
                if c not in esig:
                    continue
                votes += c in etf_longs(esig)
                if votes >= 2:
                    comb.add(c)
            elif votes == 2:
                comb.add(c)
        longs["combined"] = comb

    all_trades = []
    for n in BOOKS:
        bk = state["books"][n]
        eq0 = equity(bk, mids)
        bk["peak"] = max(bk["peak"], eq0)
        if not bk["killed"] and eq0 < bk["peak"] * (1 - cfg["max_drawdown_kill"]):
            bk["killed"] = True
        if n == "perp_flow_steady":
            all_trades += steady_rebalance(n, bk, longs[n], mids, cfg, ts)
            bk["peak"] = max(bk["peak"], equity(bk, mids))
            continue
        if bk["killed"]:
            tg = {}
        elif n in longs:
            tg = targets_for(longs[n], cfg)
        else:
            continue  # data missing: hold
        all_trades += rebalance(n, bk, tg, mids, cfg, ts)
        bk["peak"] = max(bk["peak"], equity(bk, mids))

    ls = update_shadow_ls(state, agg, mids, cfg) if agg else state.setdefault(
        "shadow_ls", {"equity": cfg["start_cash_usd"], "pos": {}, "last_px": {}, "fees": 0.0})
    state["runs"] += 1

    b = state["bench"]
    append_csv(os.path.join(d, "equity.csv"),
               ["ts"] + BOOKS + ["btc_hold", "ew_hold", "shadow_long_short", "btc_price"],
               [[ts] + [f"{equity(state['books'][n], mids):.2f}" for n in BOOKS]
                + [f"{b['btc_qty']*mids['BTC']:.2f}", f"{sum(q*mids[c] for c, q in b['ew_qty'].items() if c in mids):.2f}",
                   f"{ls['equity']:.2f}", mids["BTC"]]])
    append_csv(os.path.join(d, "signals.csv"),
               ["ts", "coin", "price", "sm_consensus", "sm_longs", "sm_shorts", "price_chg_24h", "oi_chg_24h",
                "funding_ann", "etf_5d_flow_usd_m"] + [f"long_{n}" for n in BOOKS],
               [[ts, c, mids[c],
                 f"{agg[c]['consensus']:.3f}" if agg else "", agg[c]["longs"] if agg else "", agg[c]["shorts"] if agg else "",
                 f"{feats[c]['price_chg']:.4f}", "" if feats[c]["oi_chg"] is None else f"{feats[c]['oi_chg']:.4f}",
                 f"{feats[c]['funding_ann']:.4f}", f"{esig[c]['sum']:.1f}" if c in esig else ""]
                + [int(c in longs.get(n, set())) for n in BOOKS] for c in cfg["universe"]])
    if all_trades:
        append_csv(os.path.join(d, "trades.csv"),
                   ["ts", "portfolio", "side", "coin", "qty", "price", "notional_usd", "fee_usd"], all_trades)
    with open(sp, "w") as fh:
        json.dump(state, fh, indent=1)
    write_report(d, state, mids, cfg, ts, {"agg": agg, "perp": feats, "etf": esig}, longs, warnings)
    for w in warnings:
        print("warn:", w, file=sys.stderr)
    print(f"{ts} " + " ".join(f"{n}={equity(state['books'][n], mids):.2f}" for n in BOOKS) + f" trades={len(all_trades)}")


if __name__ == "__main__":
    main()
