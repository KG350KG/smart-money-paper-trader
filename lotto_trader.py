"""
Lotto meme account (Kevin, 2026-12-12). PAPER TRADING ONLY: no real orders.

Idea: tiny tickets on very young Solana coins, no stop loss, hold for a rare 10x+.
Most tickets are expected to go to zero; the ticket size is the risk control.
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
import argparse, json, os, sys, time
from datetime import datetime, timezone

import meme_trader as mt

CFG = {
    "start_cash": 5000.0, "ticket": 20.0, "cost": 0.05,
    "max_new_per_run": 3, "max_new_per_day": 10**6, "max_open": 250,  # no daily cap (Kevin 2026-12-12)
    "min_age_min": 5, "max_age_min": 60, "min_liq": 5_000, "max_liq": 100_000,
    "min_mcap": 10_000, "max_mcap": 300_000, "min_txns_h1": 50, "min_chg_m5": -30.0,
    "tp1": 5.0, "tp1_frac": 0.40, "tp2": 20.0, "tp2_frac": 0.30, "trail": 0.60,
    "rug_liq": 1_000, "max_hold_h": 168, "max_rug_checks_per_run": 10,
}

# Second book, "lotto_dip" (Kevin, 2026-12-13): same tickets, exits and bankroll; only the entry differs.
# Buy coins that SURVIVED their first dump instead of buying into the first pump.
DIP_CFG = dict(CFG, start_cash=5000.0, min_age_min=30, max_age_min=360, max_liq=150_000, max_mcap=1_000_000,
               min_pullback=0.40,   # price at least 40% below its highest 5-min close since launch
               max_pullback=0.85,   # but not more than 85% below it (that is a dead coin, not a dip)
               min_bounce=0.20,     # and at least 20% above the lowest close since that peak (buyers came back)
               max_candle_checks=12)
BOOKS = {"lotto": CFG, "lotto_dip": DIP_CFG}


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
        o = gt_get(GT + pair + f"/ohlcv/minute?aggregate=5&limit=300&currency=usd&token={mint}")
        rows = o["data"]["attributes"]["ohlcv_list"]
        hs = [r[4] for r in rows if r[0] >= since_ts]
        return max(hs) if hs else None
    except Exception as e:
        print(f"warn: candles {pair}: {e}", file=sys.stderr)
        return None


LAST_RC = {}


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
    mt.append(os.path.join(d, f"{book}_entries.csv"),
              ["ts", "symbol", "token", "dex", "price", "age_min", "liq_usd", "mcap", "buys_m5", "sells_m5",
               "buys_h1", "sells_h1", "vol_m5", "vol_h1", "chg_m5", "chg_h1", "socials", "websites", "boosts",
               "holders", "top10_pct", "creator_balance", "insiders_detected", "rc_score", "rc_risks"], [row])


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


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", default="data")
    ap.add_argument("--exits-only", action="store_true")
    ap.add_argument("--book", default="lotto", choices=list(BOOKS))
    a = ap.parse_args()
    d, c, B = a.data_dir, BOOKS[a.book], a.book
    t = mt.now(); ts = mt.iso(t); day = ts[:10]
    sp = os.path.join(d, f"{B}_state.json")
    st = json.load(open(sp)) if os.path.exists(sp) else {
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
        hi = candle_high_since(p.get("pairAddress", ""), addr, since) if p.get("pairAddress") else None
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
            # at any point since the last run (from 5-min candle highs), else at the current price
            if peak >= c["tp1"] and not pos.get("tp1"):
                pos["tp1"] = True; st["winners_5x"] += 1
                fill = max(px, pos["entry_px"] * c["tp1"])
                sell(addr, c["tp1_frac"], fill, f"lotto hit {c['tp1']:.0f}x (peak {peak:.1f}x): sold {c['tp1_frac']:.0%}")
            if addr in st["open"] and peak >= c["tp2"] and not pos.get("tp2"):
                pos["tp2"] = True
                fill = max(px, pos["entry_px"] * c["tp2"])
                sell(addr, c["tp2_frac"] / (1 - c["tp1_frac"]), fill, f"lotto hit {c['tp2']:.0f}x (peak {peak:.1f}x): sold another {c['tp2_frac']:.0%}")
            if addr in st["open"] and pos.get("tp1") and px <= pos["peak_px"] * (1 - c["trail"]):
                sell(addr, 1.0, px, f"rider exit {mult:.1f}x (peak {peak:.1f}x)")

    # ---- buy new tickets
    notes = []
    if not a.exits_only:
        bought_today = st["daily"].get(day, 0)
        room = min(c["max_new_per_run"], c["max_new_per_day"] - bought_today, c["max_open"] - len(st["open"]),
                   int(st["cash"] // c["ticket"]))
        if room > 0:
            pool = mt.candidates(None)
            if B == "lotto_dip":  # older coins too: the ones the first lotto saw in recent runs
                lp = os.path.join(d, "lotto_state.json")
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
                st["cash"] -= c["ticket"]; st["fees"] += fee; st["tickets"] += 1
                st["open"][addr] = {"symbol": p["baseToken"]["symbol"], "qty": qty, "entry_px": px, "peak_px": px,
                                    "last_px": px, "cost_left": c["ticket"], "opened": ts, "url": p.get("url", "")}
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
    mt.append(os.path.join(d, f"{B}_trades.csv"),
              ["ts", "portfolio", "side", "symbol", "token", "qty", "price", "notional_usd", "fee_usd", "reason", "pnl_usd"], rows)
    held_v = sum(p["qty"] * p["last_px"] for p in st["open"].values())
    eq = st["cash"] + held_v
    mt.append(os.path.join(d, f"{B}_equity.csv"), ["ts", "equity", "cash", "open_positions", "realized_pnl"],
              [[ts, f"{eq:.2f}", f"{st['cash']:.2f}", len(st["open"]), f"{st['realized']:.2f}"]])
    json.dump(st, open(sp, "w"), indent=1)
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
