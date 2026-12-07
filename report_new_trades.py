#!/usr/bin/env python3
"""Prints a short summary of paper trades since the last report, or NO_NEW_TRADES.
Usage: report_new_trades.py <repo_dir> <marker_file>"""
import csv, os, sys
repo, marker = sys.argv[1], sys.argv[2]
d = os.path.join(repo, "data")
last = open(marker).read().strip() if os.path.exists(marker) else ""
trades = list(csv.DictReader(open(os.path.join(d, "trades.csv")))) if os.path.exists(os.path.join(d, "trades.csv")) else []
new = [t for t in trades if t["ts"] > last]
mp = os.path.join(d, "meme_trades.csv")
meme = [t for t in csv.DictReader(open(mp)) if t["ts"] > last] if os.path.exists(mp) else []
eq = list(csv.DictReader(open(os.path.join(d, "equity.csv"))))
latest = eq[-1]
if not new and not meme:
    print("NO_NEW_TRADES latest_run=" + latest["ts"])
    sys.exit(0)
start = 10000.0
out = []
for t in new:
    out.append(f"- {t['ts'][:16].replace('T',' ')} UTC · **{t['portfolio']}** {t['side']} {float(t['qty']):.6g} {t['coin']} @ ${(lambda x: f'{x:,.2f}' if x >= 100 else f'{x:.4g}')(float(t['price']))} = ${float(t['notional_usd']):,.2f} (fee ${float(t['fee_usd']):.2f})")
for t in meme:
    pnl = f", P&L ${t['pnl_usd']}" if t.get("pnl_usd") else ""
    out.append(f"- {t['ts'][:16].replace('T',' ')} UTC · **meme** {t['side']} {t['symbol']} @ ${float(t['price']):.6g} = ${float(t['notional_usd']):,.2f} ({t['reason']}{pnl})")
out.append("")
out.append("Totals as of " + latest["ts"][:16].replace("T", " ") + " UTC:")
for k in ["smart_money", "perp_flow", "etf_flow", "combined", "btc_hold", "ew_hold"]:
    v = float(latest[k]); out.append(f"- {k}: ${v:,.2f} ({v/start-1:+.2%})")
me = os.path.join(d, "meme_equity.csv")
if os.path.exists(me):
    m = list(csv.DictReader(open(me)))[-1]
    v = float(m["equity"])
    out.append(f"- meme ($2k account): ${v:,.2f} ({v/2000-1:+.1%}), {m['open_positions']} open")
print("\n".join(out))
print("MARKER=" + max(t["ts"] for t in new + meme))
