"""
Lotto meme account (2026-12-12). PAPER TRADING ONLY: no real orders.

Idea: tiny tickets on very young Solana coins, no stop loss, hold for a rare 10x+.
Most tickets are expected to go to zero; the ticket size is the risk control.
Four books (all paper): lotto (A, below), lotto_dip, lotto_confirm (B) and lotto_early (C); see BOOKS.
The original lotto keeps its state in data/lotto_book_state.json; data/lotto_state.json is a combined
"watch view" for the 10-minute Cloudflare watcher (write_watch_view).
Second book "lotto_dip" (--book lotto_dip, files data/lotto_dip_*) uses the same tickets and exits but buys coins
that survived their first dump: 30 min-6 h old, 40-85% below their highest 5-min close, 20%+ off the low since,
buyers >= sellers over 1 h and 5 min.
Runs next to the main meme account (meme_trader.py), with its own $1,000 and its own files:
data/lotto_state.json, lotto_trades.csv, lotto_equity.csv, lotto_report.md.

Entry: pair 5-60 minutes old, liquidity $5k-$100k, market cap $10k-$300k, real trading in the
last hour, buyers >= sellers, and RugCheck shows mint + freeze authority revoked (so it can be sold).
Exits: at 5x sell 40% (gets the ticket back about twice), at 20x sell another 30%,
after 5x the rest rides until 60% off its peak; liquidity pulled = rug; 7-day time limit.
"""
import argparse, csv, json, os, sys, time
from datetime import datetime, timezone

import meme_trader as mt

CFG = {
    "start_cash": 5000.0, "ticket": 20.0, "cost": 0.05,
    "max_new_per_run": 3, "max_new_per_day": 10**6, "max_open": 250,  # no daily cap (2026-12-12)
    "min_age_min": 5, "max_age_min": 60, "min_liq": 5_000, "max_liq": 100_000,
    "min_mcap": 10_000, "max_mcap": 300_000, "min_txns_h1": 50, "min_chg_m5": -30.0,
    "tp1": 5.0, "tp1_frac": 0.40, "tp2": 20.0, "tp2_frac": 0.30, "trail": 0.60,
    "targets": [(5.0, 0.40), (20.0, 0.30)],  # (multiple, share of the ORIGINAL ticket sold there); each fires once
    "rug_liq": 1_000, "max_hold_h": 168, "max_rug_checks_per_run": 10,
}

# Second book, "lotto_dip" (2026-12-13): same tickets, exits and bankroll; only the entry differs.
# Buy coins that SURVIVED their first dump instead of buying into the first pump.
DIP_CFG = dict(CFG, start_cash=5000.0, min_age_min=30, max_age_min=360, max_liq=150_000, max_mcap=1_000_000,
               min_pullback=0.40,   # price at least 40% below its highest 5-min close since launch
               max_pullback=0.85,   # but not more than 85% below it (that is a dead coin, not a dip)
               min_bounce=0.20,     # and at least 20% above the lowest close since that peak (buyers came back)
               max_candle_checks=12)
# Books from the research doc "Solana Meme Lottos V2" (approved 2026-12-13). Thresholds stay fixed during the test.
# B "lotto_confirm": the same picks as A (lotto). Let the candle holding A's buy finish, then two full 5-min candles.
#   Skip if the second full candle closes below 80% of A's buy price, or if the coin was under 15 min old when
#   A picked it. Otherwise buy at a fresh quote. Rejected picks are not replaced. A's exits.
# C "lotto_early": exactly B's entries (copies B's buys at B's price). Sells 25% of the original ticket at 2.5x,
#   30% at 5x, 20% at 10x, 10% at 20x, leaving a 15% runner; same 60% trail, rug and 7-day rules.
CONFIRM_CFG = dict(CFG, min_age_at_pick=15, confirm_floor=0.80, late_after_min=20)
EARLY_CFG = dict(CONFIRM_CFG, targets=[(2.5, 0.25), (5.0, 0.30), (10.0, 0.20), (20.0, 0.10)])
# 2026-12-15 (Kevin approved): A and B are CLOSED to new tickets; their open tickets keep their normal exits.
# A still scans and B still runs its 80% check, but as SIGNALS only (data/lotto_signals.csv,
# data/lotto_confirm_signals.csv), because C copies B's entries and B follows A's picks.
# lotto_dip and C keep buying until 50 tickets each, then stop too (open tickets keep running).
CLOSED = {"lotto", "lotto_confirm"}
MAX_TICKETS = {"lotto_dip": 50, "lotto_early": 50}
SIG_COLS = ["ts", "portfolio", "side", "symbol", "token", "qty", "price", "notional_usd", "fee_usd", "reason", "pnl_usd"]
BOOKS = {"lotto": CFG, "lotto_dip": DIP_CFG, "lotto_confirm": CONFIRM_CFG, "lotto_early": EARLY_CFG}


def state_path(d, B):
    # The deployed Cloudflare watcher reads data/lotto_state.json, so that name now holds a combined "watch view"
    # of every lotto book (see write_watch_view); the original lotto book keeps its own state in lotto_book_state.json.
    return os.path.join(d, "lotto_book_state.json" if B == "lotto" else f"{B}_state.json")


def dip_ok(p, mint, c):
    """Pullback-and-bounce check from 5-min candles since the pool started. Returns (ok, why)."""
    pair = p.get("pairAddress")
    if not pair:
        return False, "no pool"
    o = gt_get(GT + pair + f"/ohlcv/minute?aggregate=5&limit=1000&currency=usd&token={mint}")
    rows = sorted(o["data"]["attributes"]["ohlcv_list"])
    if len(rows) < 6:
        return False, "too few candles"
    closes = [r[4] for r in rows]
    px = float(p["priceUsd"])
    i_pk = max(range(len(closes)), key=lambda i: closes[i]); peak = closes[i_pk]
    low = min(closes[i_pk:] + [px])
    off = 1 - px / peak; bounce = px / low - 1 if low else 0
    if off < c["min_pullback"]:
        return False, f"only {off:.0%} off its peak"
    if off > c["max_pullback"]:
        return False, f"{off:.0%} off its peak (dead)"
    if bounce < c["min_bounce"]:
        return False, f"no bounce yet (+{bounce:.0%} off the low)"
    return True, f"{off:.0%} off its peak, +{bounce:.0%} off the low"


def entry_ok(p, t, c):
    liq = (p.get("liquidity") or {}).get("usd") or 0
    mcap = p.get("marketCap") or p.get("fdv") or 0
    created = p.get("pairCreatedAt")
    if not created or not p.get("priceUsd"):
        return False, "no data"
    age = (t.timestamp() * 1000 - created) / 60000
    tx = (p.get("txns") or {}).get("h1") or {}
    b, s = tx.get("buys", 0), tx.get("sells", 0)
    m5 = (p.get("priceChange") or {}).get("m5") or 0
    tx5 = (p.get("txns") or {}).get("m5") or {}
    checks = [(c["min_age_min"] <= age <= c["max_age_min"], "age"),
              (c["min_liq"] <= liq <= c["max_liq"], "liquidity"),
              (c["min_mcap"] <= mcap <= c["max_mcap"], "mcap"),
              (b + s >= c["min_txns_h1"], "txns"), (b >= s, "sellers"), (m5 > c["min_chg_m5"], "5m dump")]
    if c.get("min_pullback"):  # dip book: buyers must outnumber sellers in the last 5 minutes too
        checks.append((tx5.get("buys", 0) > 0 and tx5.get("buys", 0) >= tx5.get("sells", 0), "5m sellers"))
    for ok, name in checks:
        if not ok:
            return False, name
    return True, f"{age:.0f} min old, liq ${liq:,.0f}, mcap ${mcap:,.0f}"


GT = "https://api.geckoterminal.com/api/v2/networks/solana/pools/"


def gt_get(url):
    """GeckoTerminal free tier allows ~30 calls a minute: pace calls and back off on 429."""
    for i in range(3):
        try:
            r = mt.get_url(url)
            time.sleep(2.5)
            return r
        except Exception as e:
            if "429" in str(e) and i < 2:
                time.sleep(30)
                continue
            raise


def candle_high_since(pair, mint, since_ts):
    """Highest 5-minute candle CLOSE (USD price of our coin) since the last run, from GeckoTerminal, or None.
    Lets take-profits fill like resting limit orders without checking every few minutes.
    Closes, not wicks: one-trade spikes on thin pools are not fills we could count on.
    Only candles that start after since_ts, so nothing from before we bought counts."""
    try:
        # the four lotto books often hold the same coin: share one fetch per coin per GitHub job (8 min cache)
        cp = os.path.join(os.environ.get("RUNNER_TEMP", "/tmp"), f"gt_{pair}_{mint}.json")
        if os.path.exists(cp) and time.time() - os.path.getmtime(cp) < 480:
            rows = json.load(open(cp))
        else:
            o = gt_get(GT + pair + f"/ohlcv/minute?aggregate=5&limit=300&currency=usd&token={mint}")
            rows = o["data"]["attributes"]["ohlcv_list"]
            json.dump(rows, open(cp, "w"))
        hs = [r[4] for r in rows if r[0] >= since_ts]
        return max(hs) if hs else None
    except Exception as e:
        print(f"warn: candles {pair}: {e}", file=sys.stderr)
        return None


LAST_RC = {}


def write_watch_view(d):
    """The deployed 10-minute Cloudflare watcher only reads meme_state.json and lotto_state.json and applies the
    original lotto rule to lotto_state.json["open"] (5x sell, then 20x sell, 60% trail, liquidity < $1k).
    To give every lotto book 10-minute exit checks without redeploying it, write lotto_state.json as one
    synthetic position per coin, priced so the watcher fires as soon as ANY book holding that coin hits ANY of
    its own rules: it is marked past 5x (tp1) so the watcher's "20x" line becomes the lowest next target of any
    book (entry_px = target price / 20), and its "60% trail" line the highest trail trigger of any book
    (peak_px = trigger / 0.4). The watcher then dispatches the exits run, where each book applies its own rules."""
    old = os.path.join(d, "lotto_state.json")
    if not os.path.exists(state_path(d, "lotto")) and os.path.exists(old) and "note" not in json.load(open(old)):
        return  # the original lotto state has not been moved yet: never overwrite it
    view = {}
    for B, c in BOOKS.items():
        sp = state_path(d, B)
        if not os.path.exists(sp):
            continue
        for addr, pos in json.load(open(sp)).get("open", {}).items():
            v = view.setdefault(addr, {"symbol": pos["symbol"], "up": [], "trail": [], "books": []})
            v["books"].append(B)
            hit = pos.get("hit") or (([5.0] if pos.get("tp1") else []) + ([20.0] if pos.get("tp2") else []))
            nxt = [m for m, _ in c["targets"] if m not in hit]
            if nxt:
                v["up"].append(pos["entry_px"] * min(nxt))
            if hit:
                v["trail"].append(pos["peak_px"] * (1 - c["trail"]))
    out = {}
    for addr, v in view.items():
        out[addr] = {"symbol": v["symbol"], "books": v["books"], "tp1": True, "tp2": False,
                     "entry_px": (min(v["up"]) / 20.0) if v["up"] else 1e30,
                     "peak_px": (max(v["trail"]) / 0.4) if v["trail"] else 0.0}
    json.dump({"note": "watch view for the Cloudflare watcher; real lotto state is lotto_book_state.json",
               "open": out}, open(os.path.join(d, "lotto_state.json"), "w"), indent=1)


def log_entry(d, ts, addr, p, rep, book="lotto"):
    """Research log: what we could see at the moment of each buy (no effect on trading).
    Lets dead and winning tickets be compared later on facts from buy time, not today's state."""
    tx = p.get("txns") or {}; vol = p.get("volume") or {}; ch = p.get("priceChange") or {}; info = p.get("info") or {}
    th = rep.get("topHolders") or []
    top10 = sum((h.get("pct") or 0) for h in th[:10]) if th else ""
    row = [ts, p["baseToken"]["symbol"], addr, p.get("dexId", ""), p.get("priceUsd"),
           round((datetime.now(timezone.utc).timestamp() * 1000 - (p.get("pairCreatedAt") or 0)) / 60000, 1),
           (p.get("liquidity") or {}).get("usd"), p.get("marketCap") or p.get("fdv"),
           (tx.get("m5") or {}).get("buys"), (tx.get("m5") or {}).get("sells"),
           (tx.get("h1") or {}).get("buys"), (tx.get("h1") or {}).get("sells"),
           vol.get("m5"), vol.get("h1"), ch.get("m5"), ch.get("h1"),
           len(info.get("socials") or []), len(info.get("websites") or []), (p.get("boosts") or {}).get("active", 0),
           rep.get("totalHolders", ""), round(top10, 2) if top10 != "" else "", rep.get("creatorBalance", ""),
           rep.get("graphInsidersDetected", ""), rep.get("score_normalised", ""),
           ";".join(r.get("name", "") for r in (rep.get("risks") or []))]
    # research doc item 5: pool, quote time, top-10 excluding pool/AMM accounts, linked-wallet hints, missing fields
    known = rep.get("knownAccounts") or {}
    amm = {k for k, v in known.items() if isinstance(v, dict) and str(v.get("type", "")).upper() in ("AMM", "POOL")}
    ex = [h for h in th if h.get("address") not in amm and h.get("owner") not in amm]
    top10_ex = round(sum((h.get("pct") or 0) for h in ex[:10]), 2) if th else ""
    nets = rep.get("insiderNetworks") or []
    row += [p.get("pairAddress", ""), ts, top10_ex, len(nets), sum(int(n.get("size") or 0) for n in nets if isinstance(n, dict)),
            ";".join(k for k, v in [("top_holders", th), ("rugcheck", rep), ("socials", info.get("socials")),
                                    ("txns_m5", tx.get("m5")), ("volume", vol)] if not v)]
    header = ["ts", "symbol", "token", "dex", "price", "age_min", "liq_usd", "mcap", "buys_m5", "sells_m5",
              "buys_h1", "sells_h1", "vol_m5", "vol_h1", "chg_m5", "chg_h1", "socials", "websites", "boosts",
              "holders", "top10_pct", "creator_balance", "insiders_detected", "rc_score", "rc_risks",
              "pool", "quote_ts", "top10_ex_pools_pct", "insider_networks", "insider_wallets", "missing"]
    fp = os.path.join(d, f"{book}_entries.csv")
    if os.path.exists(fp):  # older file with fewer columns: widen it once
        old = list(csv.reader(open(fp)))
        if old and len(old[0]) < len(header):
            with open(fp, "w", newline="") as f:
                csv.writer(f).writerows([header] + [r + [""] * (len(header) - len(r)) for r in old[1:]])
    mt.append(fp, header, [row])


def safe_to_sell(mint):
    rep = mt.get_url(mt.RC + mint + "/report")
    LAST_RC[mint] = rep
    if rep.get("rugged"):
        return False, "flagged rugged"
    if rep.get("mintAuthority"):
        return False, "mint authority not revoked"
    if rep.get("freezeAuthority"):
        return False, "freeze authority not revoked"
    return True, "ok"


def confirm_entries(d, c, st, t, ts, open_ticket):
    """lotto_confirm (B): queue each new lotto (A) buy, then decide once two full 5-min candles after the candle
    holding A's buy have closed. Every decision, including rejections and missing data, goes to
    lotto_confirm_log.csv so they can be counted."""
    now = t.timestamp()
    q = st.setdefault("pending", {})
    cur_ts = st.setdefault("cursor", st["started"])
    a_rows = []
    for fn in ("lotto_trades.csv", "lotto_signals.csv"):  # A's real buys, then A's signal-only picks once closed
        ap_ = os.path.join(d, fn)
        if os.path.exists(ap_):
            a_rows += list(csv.DictReader(open(ap_)))
    if a_rows:
        for r in a_rows:
            if r["side"] in ("BUY", "SIGNAL") and r["portfolio"] == "lotto" and r["ts"] > cur_ts:
                age = r["reason"].split(" min old")[0]
                q[r["token"] + "|" + r["ts"]] = {"mint": r["token"], "symbol": r["symbol"], "a_ts": r["ts"],
                                                 "p0": float(r["price"]), "age_at_pick": float(age) if age.replace(".", "").isdigit() else None}
                st["cursor"] = max(st["cursor"], r["ts"])
    log = []

    def decide(k, it, decision, **kw):
        log.append([ts, it["a_ts"], it["symbol"], it["mint"], it["p0"], it.get("age_at_pick"), decision,
                    kw.get("c2_close", ""), kw.get("ratio", ""), kw.get("candle", ""), kw.get("quote", ""),
                    kw.get("age_now", ""), kw.get("mins_after_c2", ""), kw.get("note", "")])
        q.pop(k, None)

    ready = {}
    for k, it in list(q.items()):
        a_t = datetime.strptime(it["a_ts"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
        c0 = int(a_t // 300) * 300
        it["c2_start"], it["c2_end"] = c0 + 600, c0 + 900
        if it.get("age_at_pick") is None or it["age_at_pick"] < c["min_age_at_pick"]:
            decide(k, it, "reject_age", note=f"{it.get('age_at_pick')} min old at pick"); continue
        if now < it["c2_end"] + 15:
            continue  # second full candle not closed yet
        ready[k] = it
    pairs = mt.pairs_for(list({it["mint"] for it in ready.values()}), None) if ready else {}
    for k, it in ready.items():
        p = pairs.get(it["mint"])
        late = round((now - it["c2_end"]) / 60, 1)
        if not p or not p.get("priceUsd") or not p.get("pairAddress"):
            decide(k, it, "no_quote", mins_after_c2=late); continue
        try:
            o = gt_get(GT + p["pairAddress"] + f"/ohlcv/minute?aggregate=5&limit=60&currency=usd&token={it['mint']}")
            rows = sorted(o["data"]["attributes"]["ohlcv_list"])
        except Exception as e:
            decide(k, it, "missing_candles", mins_after_c2=late, note=str(e)[:80]); continue
        exact = [r for r in rows if r[0] == it["c2_start"]]
        prior = [r for r in rows if it["c2_start"] - 1800 <= r[0] <= it["c2_start"]]
        if exact:
            cc, how = exact[0][4], "exact"
        elif prior:
            cc, how = prior[-1][4], "carried (no trades in that candle)"
        else:
            decide(k, it, "missing_candles", mins_after_c2=late, note="no candle near C2"); continue
        ratio = cc / it["p0"]
        px = float(p["priceUsd"])
        if not 1 / 3 <= px / cc <= 3:  # price moved >3x since the candle (e.g. a rug mid-check): ask once more, then skip
            time.sleep(5)
            p2 = mt.pairs_for([it["mint"]], None).get(it["mint"]) or {}
            px2 = float(p2.get("priceUsd") or 0)
            if px2 and 1 / 3 <= px2 / cc <= 3:
                p, px = p2, px2
            else:
                decide(k, it, "price_moved", c2_close=cc, ratio=round(ratio, 3), candle=how, quote=px, mins_after_c2=late,
                       note=f"quote {px:.4g} vs candle close {cc:.4g}"); continue
        age_now = round((now * 1000 - (p.get("pairCreatedAt") or 0)) / 60000, 1)
        kw = dict(c2_close=cc, ratio=round(ratio, 3), candle=how, quote=px, age_now=age_now, mins_after_c2=late)
        if ratio < c["confirm_floor"]:
            decide(k, it, "reject_price", **kw); continue
        if st["cash"] < c["ticket"]:
            decide(k, it, "no_cash", **kw); continue
        try:
            ok, why = safe_to_sell(it["mint"])
        except Exception:
            time.sleep(30)  # RugCheck errors are usually brief: one more try before giving up on the ticket
            try:
                ok, why = safe_to_sell(it["mint"])
            except Exception as e:
                ok, why = False, f"rugcheck failed twice: {e}"
        if not ok:
            decide(k, it, "reject_safety", note=why, **kw); continue
        open_ticket(it["mint"], it["symbol"], px,
                    f"confirmed: 2nd candle closed at {ratio:.2f}x of lotto's price, {age_now:.0f} min old"
                    + (f", {late:.0f} min late" if late > c["late_after_min"] else ""), p.get("url", ""))
        try:
            log_entry(d, ts, it["mint"], p, LAST_RC.get(it["mint"]) or {}, "lotto_confirm")
        except Exception as e:
            print(f"warn: entry log: {e}", file=sys.stderr)
        decide(k, it, "late_buy" if late > c["late_after_min"] else "buy", **kw)
    mt.append(os.path.join(d, "lotto_confirm_log.csv"),
              ["ts", "lotto_buy_ts", "symbol", "token", "lotto_price", "age_at_pick_min", "decision", "c2_close",
               "c2_vs_lotto_price", "c2_candle", "quote", "age_now_min", "mins_after_c2_close", "note"], log)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", default="data")
    ap.add_argument("--exits-only", action="store_true")
    ap.add_argument("--book", default="lotto", choices=list(BOOKS))
    a = ap.parse_args()
    d, c, B = a.data_dir, BOOKS[a.book], a.book
    t = mt.now(); ts = mt.iso(t); day = ts[:10]
    sp = state_path(d, B)
    old = os.path.join(d, "lotto_state.json")
    if B == "lotto" and not os.path.exists(sp) and os.path.exists(old) and "note" not in json.load(open(old)):
        sp_load = old  # one-time move of the original lotto state to lotto_book_state.json
    else:
        sp_load = sp
    st = json.load(open(sp_load)) if os.path.exists(sp_load) else {
        "started": ts, "runs": 0, "cash": c["start_cash"], "open": {}, "fees": 0.0, "realized": 0.0,
        "tickets": 0, "winners_5x": 0, "rugs": 0, "seen": [], "daily": {}, "capital": c["start_cash"]}
    st.setdefault("capital", 1000.0)  # money put in so far; raising start_cash tops the account up
    if c["start_cash"] > st["capital"]:
        st["cash"] += c["start_cash"] - st["capital"]
        st.setdefault("topups", []).append([ts, c["start_cash"] - st["capital"]])
        st["capital"] = c["start_cash"]
    st["runs"] += 1
    rows = []

    def sell(addr, frac, price, why):
        pos = st["open"][addr]
        qty = pos["qty"] * frac
        gross = qty * price; fee = gross * c["cost"]
        st["cash"] += gross - fee; st["fees"] += fee
        basis = pos["cost_left"] * frac
        pnl = gross - fee - basis
        pos["qty"] -= qty; pos["cost_left"] -= basis; st["realized"] += pnl
        rows.append([ts, B, "SELL", pos["symbol"], addr, f"{qty:.6g}", f"{price:.6g}",
                     f"{gross:.2f}", f"{fee:.2f}", why, f"{pnl:+.2f}"])
        if pos["qty"] <= 1e-12 or frac >= 0.999:
            del st["open"][addr]

    # ---- manage open tickets
    held = list(st["open"])
    cur = mt.pairs_for(held, None) if held else {}
    for addr in held:
        pos = st["open"][addr]; p = cur.get(addr)
        if not p or not p.get("priceUsd"):
            pos["missing"] = pos.get("missing", 0) + 1
            if pos["missing"] >= 3:
                st["rugs"] += 1; sell(addr, 1.0, 0.0, "delisted")
            continue
        pos["missing"] = 0
        px = float(p["priceUsd"]); liq = (p.get("liquidity") or {}).get("usd") or 0
        since = pos.get("checked_ts") or datetime.strptime(pos["opened"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
        # skip the candle lookup for dead tickets (under 0.1x with nothing sold): a run from there to the next
        # target and back inside one hour is not worth ~45 extra rate-limited calls per run
        dead = px < 0.1 * pos["entry_px"] and not pos.get("hit") and not pos.get("tp1")
        # a quote 10x+ above the last price must show up in real trades (GeckoTerminal candles), else it is a
        # bad DexScreener quote (XTC 2026-12-14: 0.001005 quoted while every trade printed ~2e-06) and is skipped
        jump = px > 10 * max(pos.get("last_px") or 0, pos["peak_px"])
        hi = candle_high_since(p.get("pairAddress", ""), addr, since) if p.get("pairAddress") and (jump or not dead) else None
        if jump and (not hi or hi < 0.5 * px):
            print(f"warn: ignoring unconfirmed quote {px} for {pos['symbol']} (candle high {hi})", file=sys.stderr)
            continue
        pos["checked_ts"] = t.timestamp()
        if hi and hi > 50 * max(px, pos["peak_px"]):
            print(f"warn: ignoring implausible candle {hi} for {pos['symbol']}", file=sys.stderr); hi = None
        pos["last_px"] = px; pos["peak_px"] = max(pos["peak_px"], px, hi or 0)
        mult = px / pos["entry_px"]; peak = pos["peak_px"] / pos["entry_px"]
        held_h = (t - datetime.strptime(pos["opened"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)).total_seconds() / 3600
        if liq < c["rug_liq"]:
            st["rugs"] += 1; sell(addr, 1.0, px * 0.5, f"rug (liquidity ${liq:,.0f})")
        elif held_h >= c["max_hold_h"]:
            sell(addr, 1.0, px, f"time exit {mult:.2f}x")
        else:
            # take-profits act like resting limit orders: filled at the target if the price touched it
            # at any point since the last run (from 5-min candle closes), else at the current price
            if "hit" not in pos:  # positions opened before targets were generic (lotto, lotto_dip)
                pos["hit"] = ([5.0] if pos.get("tp1") else []) + ([20.0] if pos.get("tp2") else [])
                pos["qty0"] = pos["qty"] / (0.3 if pos.get("tp2") else 0.6 if pos.get("tp1") else 1.0)
            for m, f in sorted(c["targets"]):
                if addr not in st["open"] or m in pos["hit"] or peak < m:
                    continue
                if m >= 5 and not any(h >= 5 for h in pos["hit"]):
                    st["winners_5x"] += 1
                pos["hit"].append(m); pos["tp1"] = True
                frac = min(1.0, f * pos["qty0"] / pos["qty"])
                sell(addr, frac, max(px, pos["entry_px"] * m),
                     f"{B} hit {m:g}x (peak {peak:.1f}x): sold {f:.0%} of the ticket")
            if addr in st["open"] and pos["hit"] and px <= pos["peak_px"] * (1 - c["trail"]):
                sell(addr, 1.0, px, f"rider exit {mult:.1f}x (peak {peak:.1f}x)")

    # ---- buy new tickets
    notes = []

    sig_rows = []

    def open_ticket(addr, sym, px, why, url=""):
        fee = c["ticket"] * c["cost"]; qty = (c["ticket"] - fee) / px
        if B in CLOSED:  # closed to new tickets: record the entry as a signal for the books that follow it
            sig_rows.append([ts, B, "SIGNAL", sym, addr, f"{qty:.6g}", f"{px:.6g}", "0.00", "0.00", why, ""])
            return
        st["cash"] -= c["ticket"]; st["fees"] += fee; st["tickets"] += 1
        st["open"][addr] = {"symbol": sym, "qty": qty, "entry_px": px, "peak_px": px, "last_px": px,
                            "cost_left": c["ticket"], "opened": ts, "url": url, "hit": [], "qty0": qty}
        rows.append([ts, B, "BUY", sym, addr, f"{qty:.6g}", f"{px:.6g}", f"{c['ticket']:.2f}", f"{fee:.2f}", why, ""])

    if B == "lotto_confirm" and not a.exits_only:
        confirm_entries(d, c, st, t, ts, open_ticket)
    elif B == "lotto_early" and not a.exits_only:
        # exactly B's entries: copy lotto_confirm's buys at lotto_confirm's price
        b_rows = []
        for fn in ("lotto_confirm_trades.csv", "lotto_confirm_signals.csv"):  # B's buys, then B's signals once closed
            bp = os.path.join(d, fn)
            if os.path.exists(bp):
                b_rows += list(csv.DictReader(open(bp)))
        b_rows.sort(key=lambda r: r["ts"])
        cur_ts = st.setdefault("cursor", st["started"])
        if b_rows:
            for r in b_rows:
                if r["side"] in ("BUY", "SIGNAL") and r["ts"] > cur_ts and r["token"] not in st["open"]:
                    if st["tickets"] >= MAX_TICKETS.get(B, 10**9):
                        st["cursor"] = max(st["cursor"], r["ts"]); continue
                    if st["cash"] < c["ticket"]:
                        notes.append(f"no cash for {r['symbol']}"); continue
                    open_ticket(r["token"], r["symbol"], float(r["price"]), "same entry as lotto_confirm: " + r["reason"])
                    st["cursor"] = max(st["cursor"], r["ts"])
    if not a.exits_only and B in ("lotto", "lotto_dip"):
        bought_today = st["daily"].get(day, 0)
        room = min(c["max_new_per_run"], c["max_new_per_day"] - bought_today, c["max_open"] - len(st["open"]),
                   int(st["cash"] // c["ticket"]), MAX_TICKETS.get(B, 10**9) - st["tickets"])
        if room > 0:
            pool = mt.candidates(None)
            if B == "lotto_dip":  # older coins too: the ones the first lotto saw in recent runs
                lp = state_path(d, "lotto")
                if os.path.exists(lp):
                    pool += [x for x in json.load(open(lp)).get("seen", [])[-60:] if x not in pool]
            addrs = [x for x in pool if x not in st["seen"] and x not in st["open"]]
            pairs = mt.pairs_for(addrs, None) if addrs else {}
            picks = []
            for addr, p in pairs.items():
                ok, why = entry_ok(p, t, c)
                if ok:
                    tx = (p.get("txns") or {}).get("h1") or {}
                    picks.append((tx.get("buys", 0) + tx.get("sells", 0), addr, p, why))
            picks.sort(reverse=True)
            checks = candles = 0
            for _, addr, p, why in picks:
                if room <= 0 or checks >= c["max_rug_checks_per_run"]:
                    break
                if c.get("min_pullback"):
                    if candles >= c["max_candle_checks"]:
                        break
                    candles += 1
                    try:
                        ok, dwhy = dip_ok(p, addr, c)
                    except Exception as e:
                        ok, dwhy = False, f"candles failed: {e}"
                    if not ok:
                        notes.append(f"not yet {p['baseToken']['symbol']}: {dwhy}")
                        continue  # not marked seen: it can qualify on a later run
                    why += ", " + dwhy
                st["seen"].append(addr); checks += 1
                try:
                    ok, rc = safe_to_sell(addr)
                except Exception as e:
                    ok, rc = False, f"rugcheck failed: {e}"
                if not ok:
                    notes.append(f"skipped {p['baseToken']['symbol']}: {rc}")
                    continue
                px = float(p["priceUsd"]); fee = c["ticket"] * c["cost"]
                qty = (c["ticket"] - fee) / px
                if B in CLOSED:  # signal only: B (and through B, C) still follow A's picks
                    sig_rows.append([ts, B, "SIGNAL", p["baseToken"]["symbol"], addr, f"{qty:.6g}", f"{px:.6g}",
                                     "0.00", "0.00", why, ""])
                    room -= 1
                    continue
                st["cash"] -= c["ticket"]; st["fees"] += fee; st["tickets"] += 1
                st["open"][addr] = {"symbol": p["baseToken"]["symbol"], "qty": qty, "entry_px": px, "peak_px": px,
                                    "last_px": px, "cost_left": c["ticket"], "opened": ts, "url": p.get("url", ""),
                                    "hit": [], "qty0": qty}
                try:
                    log_entry(d, ts, addr, p, LAST_RC.get(addr) or {}, B)
                except Exception as e:
                    print(f"warn: entry log {addr}: {e}", file=sys.stderr)
                rows.append([ts, B, "BUY", p["baseToken"]["symbol"], addr, f"{qty:.6g}", f"{px:.6g}",
                             f"{c['ticket']:.2f}", f"{fee:.2f}", why, ""])
                st["daily"][day] = st["daily"].get(day, 0) + 1; room -= 1
            st["seen"] = st["seen"][-3000:]
    st["daily"] = {k: v for k, v in st["daily"].items() if k >= day[:8] + "01" or k == day}

    # ---- save
    if sig_rows:
        mt.append(os.path.join(d, f"{B}_signals.csv"), SIG_COLS, sig_rows)
    mt.append(os.path.join(d, f"{B}_trades.csv"),
              ["ts", "portfolio", "side", "symbol", "token", "qty", "price", "notional_usd", "fee_usd", "reason", "pnl_usd"], rows)
    held_v = sum(p["qty"] * p["last_px"] for p in st["open"].values())
    eq = st["cash"] + held_v
    mt.append(os.path.join(d, f"{B}_equity.csv"), ["ts", "equity", "cash", "open_positions", "realized_pnl"],
              [[ts, f"{eq:.2f}", f"{st['cash']:.2f}", len(st["open"]), f"{st['realized']:.2f}"]])
    json.dump(st, open(sp, "w"), indent=1)
    try:
        write_watch_view(d)
    except Exception as e:
        print(f"warn: watch view: {e}", file=sys.stderr)
    lines = [f"# {B} meme account (paper only)", "",
             f"Last run {ts}. Started {st['started']}; ${st['capital']:,.0f} put in; ${c['ticket']:.0f} tickets.", "",
             f"Equity ${eq:,.2f} ({eq / st['capital'] - 1:+.1%}) · P&L ${eq - st['capital']:+,.2f} · cash ${st['cash']:,.2f} · open {len(st['open'])} · "
             f"tickets bought {st['tickets']} · hit 5x {st['winners_5x']} · rugs {st['rugs']}", "",
             "| Coin | Opened | Entry | Now | Peak | Value |", "|---|---|---:|---:|---:|---:|"]
    for addr, p in sorted(st["open"].items(), key=lambda kv: -kv[1]["last_px"] / kv[1]["entry_px"]):
        lines.append(f"| {p['symbol']} | {p['opened'][:16]} | {p['entry_px']:.4g} | {p['last_px'] / p['entry_px']:.2f}x | "
                     f"{p['peak_px'] / p['entry_px']:.2f}x | ${p['qty'] * p['last_px']:,.2f} |")
    if notes:
        lines += ["", "Skipped this run:"] + [f"- {n}" for n in notes]
    open(os.path.join(d, f"{B}_report.md"), "w").write("\n".join(lines) + "\n")
    print(f"{B}: equity {eq:.2f}, open {len(st['open'])}, trades this run {len(rows)}")


if __name__ == "__main__":
    main()
