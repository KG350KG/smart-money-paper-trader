#!/usr/bin/env python3
"""
Fresh meme coin paper trader (Solana). PAPER ONLY: no wallet, no real orders.

$2,000 paper account, $100 per bet. Expect most bets to go to zero.

Each run:
  1. Discovery: newest Solana tokens with a DexScreener profile or boost (free API, no key).
  2. Entry filters (liquidity + early momentum):
       age 30 min to 24 h, liquidity >= $25k, market cap $100k to $5M, liquidity/market cap >= 5%,
       1h volume >= $25k, >= 200 trades in 1h, buys >= 1.2x sells in 1h, 1h price change between 0% and +1000%,
       not dumping in the last 5 min (> -25%), has a website or X account. One entry per token, ever.
  3. Exits (owner's rules): at 2x sell enough to recover the original $100 and let the rest ride;
     the rider exits 40% off its peak, or 25% off peak with sellers outnumbering buyers (proxy for
     'the wallets sell' until wallet tracking is added). Before 2x: -50% stop (widened from -25% on 2026-12-08), 72 h time exit.
     Pool liquidity under $5k = rug (sell at half the quoted price).
  4. Costs: 3% per side (DEX fee + slippage + priority fee on small pools).

Prices are only checked when the job runs, so stops and targets fill late, like a slow human would.

Usage: python meme_trader.py --data-dir data [--fixture meme_fixture.json]
"""
import argparse, csv, json, os, sys, time, urllib.request
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import smart_wallets as sw
from datetime import datetime, timezone

DS = "https://api.dexscreener.com"
UA = "Mozilla/5.0 (paper-trader research bot)"
CFG = {
    "start_cash": 2000.0, "bet": 100.0, "max_new_per_run": 5, "max_open": 15,
    "min_age_min": 60, "max_age_h": 24, "min_liq": 25_000, "min_mcap": 100_000, "max_mcap": 5_000_000,
    "min_liq_mcap": 0.05, "min_vol_h1": 25_000, "min_txns_h1": 200, "min_buy_sell": 1.2,
    "min_chg_h1": 0.0, "max_chg_h1": 1000.0, "min_chg_m5": -25.0,
    "tp1": 2.0, "stop": 0.50, "trail": 0.40, "max_hold_h": 72, "rug_liq": 5_000, "cost": 0.03,
    "min_smart": 1, "smart_bootstrap": 30, "winner_mcap": 1_000_000, "winner_mult": 5.0,
    "max_wallet_checks_per_run": 8, "max_checks_per_token": 4, "watch_days": 7, "after_days": 7,
    # anti-rug (2026-12-09): RugCheck must show LP >= 90% locked/burned, mint+freeze revoked,
    # top 10 holders (pools excluded) <= 25%, no "danger" risks; momentum picks paused
    "min_lp_locked": 70.0, "max_top10": 25.0, "max_rug_checks_per_run": 12, "momentum_picks": False,
    # loosened 2026-12-13 17:55 UTC (run 3 kept, no restart): no buy in 2 days. Only 15 smart wallets are
    # known, so 2 of them on one coin almost never happens, and the only 2 coins that got there failed the LP
    # lock (74%, 81%). min_smart 2 -> 1, min_lp_locked 90 -> 70. Danger flags, top-10 cap, blocked wallets unchanged.
    # 18:10 UTC: the new funnel log showed 0 of 94 scanned coins reach the wallet check (59 over 24h old,
    # 29 under $50k liquidity), so min_liq 50k -> 25k too.
    # blocked wallet group (2026-12-11): the same 3 wallets led us into CLAWDE, Cupsey, PQC,
    # BITPE and QLAUDIA in run 2 (net -$200 on $500, 4 of 5 lost over 50%). They never count as smart.
    "blocked_wallets": [
        "7NNzakXLFv2VfhUuoZ9i4Uy4f63BDJcR96tMCucXa6KL",
        "DhWHbyRna55vPQaSyMFVHuZWWatxqYNXztxRP9ruf9Z4",
        "Fn9n3ftUzjhcmoLwXbTqJdATzamCp3xPEu4LmLSS8ELr",
    ],
}
sw.BLOCKED.update(CFG["blocked_wallets"])


def now():
    return datetime.now(timezone.utc)


def iso(t):
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def get(path):
    req = urllib.request.Request(DS + path, headers={"User-Agent": UA, "Accept": "application/json"})
    for i in range(3):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read())
        except Exception:
            if i == 2:
                raise
            time.sleep(2 * (i + 1))


RC = "https://api.rugcheck.xyz/v1/tokens/"


def get_url(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    for i in range(3):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read())
        except Exception:
            if i == 2:
                raise
            time.sleep(2 * (i + 1))


def _addrs(x, out):
    if isinstance(x, str) and 32 <= len(x) <= 44:
        out.add(x)
    elif isinstance(x, dict):
        for v in x.values():
            _addrs(v, out)
    elif isinstance(x, list):
        for v in x:
            _addrs(v, out)
    return out


def rug_check(mint, pair_addr, c):
    """RugCheck.xyz safety screen. Returns (ok, reason)."""
    rep = get_url(RC + mint + "/report")
    summ = get_url(RC + mint + "/report/summary")
    if rep.get("rugged"):
        return False, "flagged rugged"
    if rep.get("mintAuthority"):
        return False, "mint authority not revoked"
    if rep.get("freezeAuthority"):
        return False, "freeze authority not revoked"
    lp = summ.get("lpLockedPct")
    if lp is None or lp < c["min_lp_locked"]:
        return False, f"LP only {lp or 0:.0f}% locked"
    danger = [r.get("name", "?") for r in (summ.get("risks") or []) if r.get("level") == "danger"]
    if danger:
        return False, "danger: " + ", ".join(danger)[:80]
    pools = _addrs(rep.get("markets") or [], {pair_addr} if pair_addr else set())
    for a, v in (rep.get("knownAccounts") or {}).items():
        if isinstance(v, dict) and str(v.get("type", "")).upper() in ("AMM", "LOCKER"):
            pools.add(a)
    hold = [h for h in (rep.get("topHolders") or [])
            if h.get("owner") not in pools and h.get("address") not in pools][:10]
    top10 = sum(h.get("pct") or 0 for h in hold)
    if top10 > c["max_top10"]:
        return False, f"top 10 holders own {top10:.0f}%"
    return True, f"LP {lp:.0f}% locked, top10 {top10:.0f}%"


def candidates(fx):
    if fx:
        return fx["candidates"]
    addrs = []
    for path in ("/token-profiles/latest/v1", "/token-boosts/latest/v1", "/token-boosts/top/v1"):
        try:
            for x in get(path):
                if x.get("chainId") == "solana" and x["tokenAddress"] not in addrs:
                    addrs.append(x["tokenAddress"])
        except Exception as e:
            print(f"warn: {path} failed: {e}", file=sys.stderr)
    return addrs


def pairs_for(addrs, fx):
    """Best (most liquid) pair per token address."""
    if fx:
        raw = fx["pairs"]
    else:
        raw = []
        for i in range(0, len(addrs), 30):
            raw += get("/tokens/v1/solana/" + ",".join(addrs[i:i + 30])) or []
            time.sleep(0.3)
    best = {}
    for p in raw:
        a = p["baseToken"]["address"]
        liq = (p.get("liquidity") or {}).get("usd") or 0
        if a not in best or liq > ((best[a].get("liquidity") or {}).get("usd") or 0):
            best[a] = p
    return best


def passes(p, t, c):
    liq = (p.get("liquidity") or {}).get("usd") or 0
    mcap = p.get("marketCap") or p.get("fdv") or 0
    created = p.get("pairCreatedAt")
    if not created or not p.get("priceUsd"):
        return False, "no data"
    age_min = (t.timestamp() * 1000 - created) / 60000
    tx = (p.get("txns") or {}).get("h1") or {}
    buys, sells = tx.get("buys", 0), tx.get("sells", 0)
    ch = p.get("priceChange") or {}
    info = p.get("info") or {}
    checks = [
        (c["min_age_min"] <= age_min <= c["max_age_h"] * 60, "age"),
        (liq >= c["min_liq"], "liquidity"),
        (c["min_mcap"] <= mcap <= c["max_mcap"], "mcap"),
        (mcap and liq / mcap >= c["min_liq_mcap"], "liq/mcap"),
        (((p.get("volume") or {}).get("h1") or 0) >= c["min_vol_h1"], "volume"),
        (buys + sells >= c["min_txns_h1"], "txns"),
        (buys >= c["min_buy_sell"] * max(sells, 1), "buy pressure"),
        (c["min_chg_h1"] < (ch.get("h1") or 0) <= c["max_chg_h1"], "1h change"),
        ((ch.get("m5") or 0) > c["min_chg_m5"], "5m dump"),
        (bool(info.get("websites") or info.get("socials")), "socials"),
    ]
    for ok, name in checks:
        if not ok:
            return False, name
    return True, "ok"


def liq_fail(p, t, c):
    """First reason passes_liq rejects a pair, or "" if it passes (for the funnel log)."""
    liq = (p.get("liquidity") or {}).get("usd") or 0
    mcap = p.get("marketCap") or p.get("fdv") or 0
    if not p.get("pairCreatedAt") or not p.get("priceUsd"):
        return "no_data"
    age_min = (t.timestamp() * 1000 - p["pairCreatedAt"]) / 60000
    if age_min < c["min_age_min"]:
        return "too_young"
    if age_min > c["max_age_h"] * 60:
        return "too_old"
    if liq < c["min_liq"]:
        return "low_liq"
    if not c["min_mcap"] <= mcap <= c["max_mcap"]:
        return "mcap_range"
    if liq / mcap < c["min_liq_mcap"]:
        return "liq_vs_mcap"
    if ((p.get("priceChange") or {}).get("m5") or 0) <= c["min_chg_m5"]:
        return "m5_dump"
    return ""


def passes_liq(p, t, c):
    """Liquidity and safety only (no momentum): used for the smart-wallet path."""
    liq = (p.get("liquidity") or {}).get("usd") or 0
    mcap = p.get("marketCap") or p.get("fdv") or 0
    created = p.get("pairCreatedAt")
    if not created or not p.get("priceUsd"):
        return False
    age_min = (t.timestamp() * 1000 - created) / 60000
    return (c["min_age_min"] <= age_min <= c["max_age_h"] * 60 and liq >= c["min_liq"]
            and c["min_mcap"] <= mcap <= c["max_mcap"] and liq / mcap >= c["min_liq_mcap"]
            and ((p.get("priceChange") or {}).get("m5") or 0) > c["min_chg_m5"])


def append(path, header, rows):
    new = not os.path.exists(path)
    with open(path, "a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(header)
        w.writerows(rows)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", default="data")
    ap.add_argument("--fixture")
    ap.add_argument("--exits-only", action="store_true",
                    help="quick price check of open positions only (no scanning, no buys)")
    ap.add_argument("--probe", help="print early buyers of a mint via Helius and exit")
    a = ap.parse_args()
    if a.probe:
        b = sw.early_buyers(a.probe); print(f"probe {a.probe}: {len(b)} early buyers, e.g. {b[:3]}"); return
    c, d = CFG, a.data_dir
    os.makedirs(d, exist_ok=True)
    fx = json.load(open(a.fixture)) if a.fixture else None
    t = datetime.fromtimestamp(fx["now"] / 1000, timezone.utc) if fx and "now" in fx else now(); ts = iso(t)
    sp = os.path.join(d, "meme_state.json")
    st = json.load(open(sp)) if os.path.exists(sp) else {
        "started": ts, "runs": 0, "cash": c["start_cash"], "open": {}, "seen": [], "fees": 0.0,
        "realized": 0.0, "wins": 0, "losses": 0}
    rc_log = st.setdefault("rule_changes", [])
    if not any(r.get("id") == "loosen-2026-12-13" for r in rc_log):
        rc_log.append({"id": "loosen-2026-12-13", "ts": "2026-12-13T17:55:00Z",
                       "change": "min_smart 2->1, min_lp_locked 90->70 (no buys since run 3 began)"})
    if not any(r.get("id") == "loosen-liq-2026-12-13" for r in rc_log):
        rc_log.append({"id": "loosen-liq-2026-12-13", "ts": "2026-12-13T18:10:00Z",
                       "change": "min_liq 50k->25k (0 of 94 coins reached the wallet check)"})
    trades = []

    def sell(addr, frac, price, why):
        pos = st["open"][addr]
        qty = pos["qty"] * frac
        gross = qty * price
        fee = gross * c["cost"]
        st["cash"] += gross - fee; st["fees"] += fee
        pnl = gross - fee - pos["cost_basis"] * frac
        st["realized"] += pnl
        pos["qty"] -= qty; pos["cost_basis"] *= (1 - frac)
        trades.append([ts, "meme", "SELL", pos["symbol"], addr, f"{qty:.6g}", f"{price:.10g}",
                       f"{gross:.2f}", f"{fee:.2f}", why, f"{pnl:+.2f}"])
        if pos["qty"] <= 1e-12 or frac >= 0.999:
            st["wins" if pos.get("took_profit") or pnl > 0 else "losses"] += 1
            # keep watching the coin after we sell it, to see whether holding would have done better
            st.setdefault("after", {})[addr] = {
                "symbol": pos["symbol"], "entry_px": pos["entry_px"], "exit_px": price, "exit_ts": ts,
                "why": why, "qty": pos.get("qty0", qty), "last_px": price, "peak_px": price, "url": pos.get("url", "")}
            del st["open"][addr]

    reg = sw.Registry(st)
    notes = []

    # ---- manage open positions
    held = list(st["open"])
    cur = pairs_for(held, {"pairs": fx["held_pairs"]} if fx and "held_pairs" in fx else None) if held else {}
    for addr in held:
        pos = st["open"][addr]
        p = cur.get(addr)
        if not p or not p.get("priceUsd"):
            pos["missing"] = pos.get("missing", 0) + 1
            if pos["missing"] >= 3:  # pair delisted: count as total loss
                sell(addr, 1.0, 0.0, "delisted")
            continue
        pos["missing"] = 0
        px = float(p["priceUsd"]); liq = (p.get("liquidity") or {}).get("usd") or 0
        pos["last_px"] = px
        mult = px / pos["entry_px"]
        held_h = (t - datetime.strptime(pos["opened"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)).total_seconds() / 3600
        pos["peak_px"] = max(pos.get("peak_px", pos["entry_px"]), px)
        if liq < c["rug_liq"]:
            sell(addr, 1.0, px * 0.5, f"rug (liquidity ${liq:,.0f})")
        elif not pos.get("took_profit"):
            if mult >= c["tp1"]:
                # sell just enough to get the original $100 back, after costs
                frac = min(1.0, c["bet"] / (pos["qty"] * px * (1 - c["cost"])))
                pos["took_profit"] = True
                sell(addr, frac, px, f"took out original $100 at {mult:.1f}x")
            elif mult <= c["stop"]:
                sell(addr, 1.0, px, f"stop loss {mult:.2f}x")
            elif held_h >= c["max_hold_h"]:
                sell(addr, 1.0, px, f"time exit {mult:.2f}x")
        else:
            tx = (p.get("txns") or {}).get("h1") or {}
            # the free-ride remainder exits when the run looks over: 40% off its peak,
            # or sellers outnumber buyers while price is 25%+ off the peak
            off_peak = 1 - px / pos["peak_px"]
            sold_frac = 0.0
            if sw.enabled() and pos.get("smart"):
                try:
                    gone = sw.recent_sellers(addr, pos["smart"]); reg.credits += 1
                    pos["smart_sold"] = sorted(set(pos.get("smart_sold", [])) | gone)
                    sold_frac = len(pos["smart_sold"]) / len(pos["smart"])
                except Exception as e:
                    print(f"warn: seller check {addr}: {e}", file=sys.stderr)
            if sold_frac >= 0.5:
                sell(addr, 1.0, px, f"rider exit {mult:.1f}x (smart wallets sold)")
            elif off_peak >= c["trail"]:
                sell(addr, 1.0, px, f"rider exit {mult:.1f}x ({off_peak:.0%} off peak)")
            elif off_peak >= 0.25 and tx.get("sells", 0) > tx.get("buys", 0):
                sell(addr, 1.0, px, f"rider exit {mult:.1f}x (sellers took over)")

    # ---- after-sale tracking: what would holding have done?
    after = st.setdefault("after", {})
    if not st.get("after_backfilled"):
        st["after_backfilled"] = True
        tp = os.path.join(d, "meme_trades.csv")
        if os.path.exists(tp):
            buys = {}
            for r in csv.DictReader(open(tp)):
                if r["side"] == "BUY":
                    buys[r["token"]] = r
                elif r["token"] in buys and r["token"] not in st["open"] and r["token"] not in after:
                    b = buys[r["token"]]
                    after[r["token"]] = {"symbol": r["symbol"], "entry_px": float(b["price"]),
                                         "exit_px": float(r["price"]), "exit_ts": r["ts"], "why": r["reason"],
                                         "qty": float(b["qty"]), "last_px": float(r["price"]),
                                         "peak_px": float(r["price"]), "url": ""}
    for a_ in [a_ for a_, x in after.items() if (t - datetime.strptime(x["exit_ts"], "%Y-%m-%dT%H:%M:%SZ")
               .replace(tzinfo=timezone.utc)).days >= c["after_days"]]:
        after[a_]["done"] = True
    live_after = [] if a.exits_only else [a_ for a_, x in after.items() if not x.get("done")]
    if live_after and not fx:
        try:
            ap_ = pairs_for(live_after, None)
            for a_ in live_after:
                p = ap_.get(a_)
                if p and p.get("priceUsd"):
                    x = after[a_]; x["last_px"] = float(p["priceUsd"]); x["last_ts"] = ts
                    x["peak_px"] = max(x["peak_px"], x["last_px"])
                    x["liq"] = (p.get("liquidity") or {}).get("usd") or 0
                    x["url"] = x.get("url") or p.get("url", "")
        except Exception as e:
            print(f"warn: after-sale tracking failed: {e}", file=sys.stderr)

    # ---- new entries
    try:
        all_addrs = [] if a.exits_only else candidates(fx)
        all_pairs = pairs_for(all_addrs, fx) if all_addrs else {}
        new_pairs = {a: p for a, p in all_pairs.items() if a not in st["seen"] and a not in st["open"]}
    except Exception as e:
        print(f"warn: discovery failed: {e}", file=sys.stderr); new_pairs = {}; all_pairs = {}
    watch = st.setdefault("watch", {})
    for addr, p in new_pairs.items():
        mc = p.get("marketCap") or p.get("fdv") or 0
        if p.get("pairCreatedAt") and mc:
            watch[addr] = {"mcap0": mc, "t0": ts, "checks": 0, "sym": p["baseToken"]["symbol"]}
    # drop old watch entries
    for addr in [a for a, w in watch.items()
                 if (t - datetime.strptime(w["t0"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)).days >= c["watch_days"]]:
        del watch[addr]

    picks = []
    scanning = not a.exits_only  # (the name a is reused as a token address in the loops below)
    funnel = dict(live=0, pass_liq=0, eligible=0, wallet_checked=0, smart_0=0, smart_1=0, smart_2plus=0,
                  rug_checked=0, rug_fail=0, bought=0)
    if sw.enabled() and not a.exits_only:
        try:
            # 1) winners: refresh watched tokens (oldest first, 90 per run) + anything fresh that already ran
            ids = sorted(watch, key=lambda a: watch[a].get("last_check", ""))[:90]
            live = dict(all_pairs)
            live.update(pairs_for([a for a in ids if a not in live], None) if not fx else {})
            for a in ids:
                watch[a]["last_check"] = ts
            for addr, p in live.items():
                mc = p.get("marketCap") or p.get("fdv") or 0
                mc0 = (watch.get(addr) or {}).get("mcap0") or mc
                age_d = (t.timestamp() * 1000 - (p.get("pairCreatedAt") or 0)) / 86400000
                h24 = (p.get("priceChange") or {}).get("h24") or 0
                if mc >= c["winner_mcap"] and (mc >= c["winner_mult"] * mc0 or (age_d <= 3 and h24 >= 500)) \
                        and addr not in reg.winners and len(reg.winners) < 10_000:
                    n = reg.add_winner(addr, exclude={p.get("pairAddress")})
                    notes.append(f"winner {p['baseToken']['symbol']} ({n} early buyers credited)")
            # 2) candidates: liquid fresh tokens, checked for smart early buyers (limited per run)
            cands = [(a, p) for a, p in live.items() if a in watch and passes_liq(p, t, c)
                     and watch[a]["checks"] < c["max_checks_per_token"] and a not in st["open"]
                     and a not in st.setdefault("bought", [])]
            funnel.update(live=len(live), pass_liq=sum(1 for a_, p_ in live.items() if a_ in watch and passes_liq(p_, t, c)),
                          eligible=len(cands))
            for a_, p_ in live.items():
                r_ = liq_fail(p_, t, c) if a_ in watch else "not_watched"
                if r_:
                    funnel["x_" + r_] = funnel.get("x_" + r_, 0) + 1
            for addr, p in cands[: c["max_wallet_checks_per_run"]]:
                smart = reg.check_candidate(addr, watch[addr]["checks"] == 0, exclude={p.get("pairAddress")})
                watch[addr]["checks"] += 1
                funnel["wallet_checked"] += 1
                funnel["smart_" + ("2plus" if len(smart) >= 2 else str(len(smart)))] += 1
                if len(smart) >= c["min_smart"]:
                    picks.append((len(smart), addr, p, smart))
        except Exception as e:
            print(f"warn: smart wallet layer failed: {e}", file=sys.stderr)
            notes.append(f"wallet layer error: {str(e)[:120]}")
    # bootstrap: until enough smart wallets are known, also take momentum picks
    if c["momentum_picks"] and (not sw.enabled() or reg.smart_count() < c["smart_bootstrap"]):
        for addr, p in new_pairs.items():
            ok, why = passes(p, t, c)
            if ok and addr not in [x[1] for x in picks]:
                picks.append((0, addr, p, []))
    picks.sort(key=lambda x: (-x[0], -(((x[2].get("volume") or {}).get("h1")) or 0)))
    rc_left = c["max_rug_checks_per_run"]; n_new = 0
    for nsmart, addr, p, smart in picks:
        if n_new >= c["max_new_per_run"] or len(st["open"]) >= c["max_open"] or st["cash"] < c["bet"]:
            break
        if not fx:
            if rc_left <= 0:
                break
            rc_left -= 1; funnel["rug_checked"] += 1
            try:
                ok, why_rc = rug_check(addr, p.get("pairAddress"), c)
            except Exception as e:
                ok, why_rc = False, f"rugcheck error {str(e)[:60]}"
            if not ok:
                funnel["rug_fail"] += 1
                notes.append(f"skipped {p['baseToken']['symbol']} ({nsmart} smart wallets): {why_rc}")
                st.setdefault("bought", []).append(addr)  # do not re-check every run
                continue
        n_new += 1; funnel["bought"] += 1
        px = float(p["priceUsd"])
        fee = c["bet"] * c["cost"]
        qty = (c["bet"] - fee) / px
        st["cash"] -= c["bet"]; st["fees"] += fee
        st["open"][addr] = {"symbol": p["baseToken"]["symbol"], "qty": qty, "qty0": qty, "entry_px": px, "last_px": px,
                            "cost_basis": c["bet"], "opened": ts, "url": p.get("url", ""), "smart": smart}
        st.setdefault("bought", []).append(addr)
        why = f"{nsmart} smart wallets" if nsmart else "momentum (wallet list still building)"
        trades.append([ts, "meme", "BUY", p["baseToken"]["symbol"], addr, f"{qty:.6g}", f"{px:.10g}",
                       f"{c['bet']:.2f}", f"{fee:.2f}",
                       f"{why}; liq ${p['liquidity']['usd']:,.0f}, mcap ${p.get('marketCap') or p.get('fdv'):,.0f}", ""])
    if scanning:  # where candidates drop out, one row per scan
        base = [k for k in funnel if not k.startswith("x_")]
        why = " ".join(f"{k[2:]}={v}" for k, v in sorted(funnel.items()) if k.startswith("x_"))
        fp_ = os.path.join(d, "meme_funnel.csv"); hdr = ["ts"] + base + ["dropped_before_wallet_check"]
        if os.path.exists(fp_):
            old = list(csv.reader(open(fp_)))
            if old and old[0] != hdr:  # first version had no reasons column: widen it once
                with open(fp_, "w", newline="") as f_:
                    csv.writer(f_).writerows([hdr] + [r + [""] * (len(hdr) - len(r)) for r in old[1:]])
        append(fp_, hdr,
               [[ts] + [funnel[k] for k in base] + [why]])
    # remember everything we looked at so we never chase a token later
    st["seen"] = (st["seen"] + list(new_pairs))[-5000:]

    open_val = sum(pos["qty"] * pos["last_px"] for pos in st["open"].values())
    eq = st["cash"] + open_val
    st["runs"] += 1
    append(os.path.join(d, "meme_equity.csv"), ["ts", "equity", "cash", "open_positions", "realized_pnl"],
           [[ts, f"{eq:.2f}", f"{st['cash']:.2f}", len(st["open"]), f"{st['realized']:.2f}"]])
    if trades:
        append(os.path.join(d, "meme_trades.csv"),
               ["ts", "portfolio", "side", "symbol", "token", "qty", "price", "notional_usd", "fee_usd", "reason", "pnl_usd"], trades)
    reg.prune(); reg.save_into(st)
    json.dump(st, open(sp, "w"))
    lines = [f"# Meme coin paper account", "", f"Last run {ts} UTC. PAPER ONLY.", "",
             f"Equity ${eq:,.2f} ({eq/c['start_cash']-1:+.1%}) · cash ${st['cash']:,.2f} · open {len(st['open'])} · "
             f"realized P&L ${st['realized']:+,.2f} · fees ${st['fees']:,.2f} · closed wins/losses {st['wins']}/{st['losses']}", "",
             f"Wallet layer: {'on' if sw.enabled() else 'off (no HELIUS_API_KEY)'} · winners logged {len(reg.winners)} · "
             f"wallets tracked {len(reg.s)} · smart wallets {reg.smart_count()} · Helius calls so far {reg.credits}", ""]
    lines += [f"- {n}" for n in notes] + ([""] if notes else []) + [
             "| Token | Entry | Now | x | Value | Opened |", "|---|---:|---:|---:|---:|---|"]
    for addr, pos in st["open"].items():
        lines.append(f"| [{pos['symbol']}]({pos['url']}) | {pos['entry_px']:.6g} | {pos['last_px']:.6g} | "
                     f"{pos['last_px']/pos['entry_px']:.2f} | ${pos['qty']*pos['last_px']:,.2f} | {pos['opened']} |")
    af = st.get("after", {})
    if af:
        sold_v = held_v = 0.0
        lines += ["", "## Sold coins: what holding would have done (tracked 7 days after the sale)", "",
                  "| Token | Sold | Why | Entry | Sold at | Now | Best since | Now vs entry | Best vs entry |",
                  "|---|---|---|---:|---:|---:|---:|---:|---:|"]
        for addr, x in sorted(af.items(), key=lambda kv: kv[1]["exit_ts"]):
            e = x["entry_px"]
            lines.append(f"| {x['symbol']} | {x['exit_ts'][:16].replace('T', ' ')} | {x['why']} | {e:.4g} | "
                         f"{x['exit_px']:.4g} | {x['last_px']:.4g} | {x['peak_px']:.4g} | {x['last_px']/e:.2f}x | {x['peak_px']/e:.2f}x |")
            sold_v += x["qty"] * x["exit_px"]; held_v += x["qty"] * x["last_px"]
        lines += ["", f"Sold for ${sold_v:,.2f} in total; holding every one to now would be worth ${held_v:,.2f} "
                      f"({'holding better' if held_v > sold_v else 'selling better'} by ${abs(held_v - sold_v):,.2f}, before costs)."]
        st["after_summary"] = {"sold": round(sold_v, 2), "held": round(held_v, 2), "n": len(af)}
        json.dump(st, open(sp, "w"))
    open(os.path.join(d, "meme_report.md"), "w").write("\n".join(lines) + "\n")
    print(f"{ts} meme equity={eq:.2f} open={len(st['open'])} trades={len(trades)}")


if __name__ == "__main__":
    main()
