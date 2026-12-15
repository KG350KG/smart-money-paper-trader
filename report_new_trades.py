#!/usr/bin/env python3
"""Prints a short summary of paper trades since the last report, or NO_NEW_TRADES.
Usage: report_new_trades.py <repo_dir> <marker_file>"""
import csv, json, os, sys
repo, marker = sys.argv[1], sys.argv[2]  # optional 3rd arg --always: totals + open positions even with no trades
d = os.path.join(repo, "data")
last = open(marker).read().strip() if os.path.exists(marker) else ""
trades = list(csv.DictReader(open(os.path.join(d, "trades.csv")))) if os.path.exists(os.path.join(d, "trades.csv")) else []
new = [t for t in trades if t["ts"] > last]
mp = os.path.join(d, "meme_trades.csv")
meme = [t for t in csv.DictReader(open(mp)) if t["ts"] > last] if os.path.exists(mp) else []
LOTTO = ("lotto", "lotto_dip", "lotto_confirm", "lotto_early")
def lstate(B):  # the original lotto keeps its real state in lotto_book_state.json (lotto_state.json is the watcher's view)
    for f in ((["lotto_book_state.json"] if B == "lotto" else []) + [f"{B}_state.json"]):
        fp = os.path.join(d, f)
        if os.path.exists(fp):
            j = json.load(open(fp))
            if "note" not in j:
                return j
    return {}
for lf in [f"{B}_trades.csv" for B in LOTTO]:
    lp = os.path.join(d, lf)
    meme += [t for t in csv.DictReader(open(lp)) if t["ts"] > last] if os.path.exists(lp) else []
meme.sort(key=lambda t: t["ts"])
eq = list(csv.DictReader(open(os.path.join(d, "equity.csv"))))
latest = eq[-1]
always = "--always" in sys.argv
memeonly = "--meme-only" in sys.argv
lottoonly = "--lotto-only" in sys.argv  # 2026-12-13: main books and the $2k meme account are paused
if lottoonly:
    new = []
    meme = [t for t in meme if (t.get("portfolio") or "meme") in LOTTO]
moved = {t["portfolio"] for t in new}  # 2-hourly: meme + lotto, plus any main-book trade and that book's total
if not new and not meme and not always:
    print("NO_NEW_TRADES latest_run=" + latest["ts"])
    sys.exit(0)
start = 10000.0
out = []
for t in new:
    out.append(f"- {t['ts'][:16].replace('T',' ')} UTC · **{t['portfolio']}** {t['side']} {float(t['qty']):.6g} {t['coin']} @ ${(lambda x: f'{x:,.2f}' if x >= 100 else f'{x:.4g}')(float(t['price']))} = ${float(t['notional_usd']):,.2f} (fee ${float(t['fee_usd']):.2f})")
for t in meme:
    pnl = f", P&L ${t['pnl_usd']}" if t.get("pnl_usd") else ""
    out.append(f"- {t['ts'][:16].replace('T',' ')} UTC · **{t.get('portfolio') or 'meme'}** {t['side']} {t['symbol']} @ ${float(t['price']):.6g} = ${float(t['notional_usd']):,.2f} ({t['reason']}{pnl})")
if not new and not meme:
    out.append("No trades since the last report.")
out.append("")
out.append("Lotto books:" if lottoonly else "Where every book stands (" + latest["ts"][:16].replace("T", " ") + " UTC for the main books):")
hold_n = {}
stp0 = os.path.join(d, "state.json")
if os.path.exists(stp0):
    for b, v in json.load(open(stp0)).get("books", {}).items():
        hold_n[b] = sum(1 for q in (v.get("holdings") or {}).values() if q)
for k in ([] if lottoonly else ["smart_money", "perp_flow", "etf_flow", "combined", "perp_flow_steady", "smart_money_loose", "btc_hold", "ew_hold"]):
    if not latest.get(k):
        continue  # book added later: no value in this row yet
    v = float(latest[k])
    h = "" if k.endswith("_hold") else (lambda n: f", {n} coin{'s' if n != 1 else ''} held" if n else ", all cash")(hold_n.get(k, 0))
    out.append(f"- {k} ($10k{', benchmark' if k.endswith('_hold') else ''}): ${v:,.2f} ({v/start-1:+.2%}){h}")
me = os.path.join(d, "meme_equity.csv")
if os.path.exists(me) and not lottoonly:
    m = list(csv.DictReader(open(me)))[-1]
    v = float(m["equity"])
    sp = os.path.join(d, "meme_state.json")
    ms = json.load(open(sp)) if os.path.exists(sp) else {}
    nb = sum(1 for t in csv.DictReader(open(mp)) if t["side"] == "BUY") if os.path.exists(mp) else 0
    per = f", ${(v-2000)/nb:+,.2f} per bet" if nb else ""
    out.append(f"- meme ($2k, $100 bets, run 3): ${v:,.2f} ({v/2000-1:+.1%}), {m['open_positions']} open, {nb} bets{per}")
    a = ms.get("after_summary")
    if a:
        out.append(f"- meme sold coins ({a['n']}): sold for ${a['sold']:,.2f}, worth ${a['held']:,.2f} now if held")
for B, label in (("lotto", "lotto (A)"), ("lotto_dip", "lotto_dip (buys after the first dump)"), ("lotto_confirm", "lotto_confirm (B: A's picks that held 80%)"), ("lotto_early", "lotto_early (C: B's entries, sells from 2.5x)")):
    le = os.path.join(d, f"{B}_equity.csv")
    ls = lstate(B)
    cap = float(ls.get("capital", 5000.0)); n = ls.get("tickets", 0)
    if os.path.exists(le):
        m = list(csv.DictReader(open(le)))[-1]; v = float(m["equity"]); no = m["open_positions"]
    else:
        v, no = cap, 0
    pnl = v - cap; per = pnl / n if n else 0.0
    # P&L per ticket = what its sells brought in + what is left now - $20; then the total without the best ticket
    tk = {}
    tp = os.path.join(d, f"{B}_trades.csv")
    for t in (csv.DictReader(open(tp)) if os.path.exists(tp) else []):
        tk.setdefault(t["token"], 0.0)
        tk[t["token"]] += (float(t["notional_usd"]) - float(t["fee_usd"])) if t["side"] == "SELL" else -float(t["notional_usd"])
    for a, p in ls.get("open", {}).items():
        tk[a] = tk.get(a, 0.0) + p["qty"] * p["last_px"]
    best = max(tk.values()) if tk else 0.0
    ex = f", without best ticket ${pnl - best:+,.2f}" if len(tk) > 1 else ""
    # 2026-12-15: A and B closed to new tickets (open ones run out); lotto_dip and C stop at 50 tickets
    goal = {"lotto_dip": 50, "lotto_early": 50}.get(B, 200)
    ok = "on track" if pnl > 0 and n >= goal else ("profitable so far" if pnl > 0 else "not there yet")
    if B in ("lotto", "lotto_confirm"):
        ok = "CLOSED to new buys, open tickets running out"
    elif n >= goal:
        ok += f", reached {goal} tickets: no new buys"
    out.append(f"- {label} (${cap/1000:g}k, $20 tickets): ${v:,.2f}, {no} open, {n}/{goal} tickets, P&L ${pnl:+,.2f} (${per:+,.2f} per ticket{ex}), {ok}")
cl = os.path.join(d, "lotto_confirm_log.csv")
if os.path.exists(cl):
    from collections import Counter
    cc = Counter(r["decision"] for r in csv.DictReader(open(cl)))
    if cc:
        out.append("- lotto_confirm checks so far: " + ", ".join(f"{k} {v}" for k, v in sorted(cc.items())))
# open positions
held = []
stp = os.path.join(d, "state.json")
if os.path.exists(stp):
    for b, v in json.load(open(stp)).get("books", {}).items():
        for coin, q in (v.get("holdings") or {}).items():
            if q and (not memeonly or b in moved) and not lottoonly:
                held.append(f"{b} {q:.6g} {coin}")
for name in (() if lottoonly else ("meme",)) + LOTTO:
    st_ = lstate(name) if name != "meme" else (json.load(open(os.path.join(d, "meme_state.json"))) if os.path.exists(os.path.join(d, "meme_state.json")) else {})
    if st_:
        for p in st_.get("open", {}).values():
            if p.get("_mirror"):
                continue
            held.append(f"{name} {p['symbol']} {p['last_px'] / p['entry_px']:.2f}x (${p['qty'] * p['last_px']:,.2f})")
out.append("")
out.append("Open: " + ("; ".join(held) if held else "all cash"))
print("\n".join(out))
print("MARKER=" + (max(t["ts"] for t in new + meme) if new or meme else last))
