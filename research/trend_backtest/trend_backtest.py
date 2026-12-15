"""One-off research: does simple trend following on BTC/ETH beat buy-and-hold after costs?

Daily closes (UTC) from Coinbase Exchange (fallback: Binance public data API). No lookahead:
the position held over day t+1 is decided from closes up to and including day t, and trades fill
at day t's close. Cash earns 0 (conservative for trend). Costs: COST per side on every switch.
Short side = -1x daily-reset exposure (like an inverse ETF) minus INV_FEE per year.
Outputs: results.md, equity.csv, yearly.csv in this folder.
"""
import csv, json, math, os, sys, time, urllib.request
from datetime import datetime, timezone, timedelta

OUT = os.path.dirname(os.path.abspath(__file__))
START = "2017-01-01"
COST = 0.003        # 0.3% per side (Kraken/Wealthsimple-ish taker + spread)
INV_FEE = 0.015     # 1.5%/yr inverse-ETF fee drag
UA = {"User-Agent": "paper-trader-research"}


def get(url):
    for i in range(5):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as r:
                return json.loads(r.read())
        except Exception as e:
            print("retry", url, e, file=sys.stderr); time.sleep(2 + 3 * i)
    raise RuntimeError("failed " + url)


def coinbase(product):
    out, end = {}, datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    stop = datetime(2015, 7, 1, tzinfo=timezone.utc)
    while end > stop:
        start = end - timedelta(days=299)
        rows = get(f"https://api.exchange.coinbase.com/products/{product}/candles?granularity=86400"
                   f"&start={start.isoformat()}&end={end.isoformat()}")
        if not rows:
            break
        for t, lo, hi, op, cl, vol in rows:
            out[datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d")] = float(cl)
        end = start - timedelta(days=1)
        time.sleep(0.35)
    return out


def binance(symbol):
    out, start = {}, int(datetime(2017, 8, 1, tzinfo=timezone.utc).timestamp() * 1000)
    while True:
        rows = get(f"https://data-api.binance.vision/api/v3/klines?symbol={symbol}&interval=1d&startTime={start}&limit=1000")
        if not rows:
            break
        for k in rows:
            out[datetime.fromtimestamp(k[0] / 1000, timezone.utc).strftime("%Y-%m-%d")] = float(k[4])
        start = rows[-1][0] + 86400000
        if len(rows) < 1000:
            break
    return out


def load(asset):
    try:
        px, src = coinbase(f"{asset}-USD"), "Coinbase"
        if len(px) < 1500:
            raise RuntimeError("short history")
    except Exception as e:
        print("coinbase failed", asset, e, file=sys.stderr)
        px, src = binance(f"{asset}USDT"), "Binance"
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    px.pop(today, None)  # today's candle is still open
    return px, src


# ---------- signals: return list of target positions (+1 long, 0 cash, -1 short) decided at close t ----------
def sig_tsmom(c, look, hold, short=False):
    pos, cur = [0] * len(c), 0
    for t in range(len(c)):
        if t >= look and (t - look) % hold == 0:
            cur = 1 if c[t] / c[t - look] - 1 > 0 else (-1 if short else 0)
        pos[t] = cur if t >= look else 0
    return pos


def sig_ma(c, n, short=False):
    pos, s = [0] * len(c), 0.0
    for t in range(len(c)):
        s += c[t]
        if t >= n:
            s -= c[t - n]
        if t >= n - 1:
            pos[t] = 1 if c[t] > s / n else (-1 if short else 0)
    return pos


def run(c, pos, delay=0):
    """Equity curve. pos[t] decided at close t; held over day t+1+delay."""
    eq, prev, trades, inmkt = [1.0], 0, 0, 0
    for t in range(len(c) - 1):
        p = pos[t - delay] if t - delay >= 0 else 0
        e = eq[-1]
        if p != prev:
            e *= (1 - COST * abs(p - prev))   # long->short = 2 sides
            trades += 1
        r = c[t + 1] / c[t] - 1
        if p == 1:
            e *= 1 + r
        elif p == -1:
            e *= 1 - r - INV_FEE / 365
        eq.append(e); prev = p; inmkt += p != 0
    return eq, trades, inmkt / max(1, len(c) - 1)


def stats(eq, dates):
    yrs = (len(eq) - 1) / 365.0
    cagr = eq[-1] ** (1 / yrs) - 1 if yrs > 0 and eq[-1] > 0 else -1
    rets = [eq[i + 1] / eq[i] - 1 for i in range(len(eq) - 1)]
    mu = sum(rets) / len(rets); sd = math.sqrt(sum((x - mu) ** 2 for x in rets) / len(rets))
    sharpe = mu / sd * math.sqrt(365) if sd else 0
    peak, mdd = eq[0], 0
    for x in eq:
        peak = max(peak, x); mdd = min(mdd, x / peak - 1)
    return {"total": eq[-1] - 1, "cagr": cagr, "sharpe": sharpe, "mdd": mdd,
            "calmar": cagr / abs(mdd) if mdd else 0}


def slice_eq(eq, dates, a, b):
    idx = [i for i, d in enumerate(dates) if a <= d <= b]
    if len(idx) < 30:
        return None
    base = eq[idx[0]]
    return [eq[i] / base for i in idx]


def main():
    data, srcs = {}, {}
    for a in ("BTC", "ETH"):
        data[a], srcs[a] = load(a)
    dates = sorted(d for d in set(data["BTC"]) & set(data["ETH"]) if d >= START)
    # check for gaps
    gaps = sum(1 for i in range(1, len(dates)) if (datetime.fromisoformat(dates[i]) - datetime.fromisoformat(dates[i-1])).days > 1)
    closes = {a: [data[a][d] for d in dates] for a in data}

    strategies = {"buy_hold": lambda c: [1] * len(c)}
    for L in (14, 28, 56, 90, 180):
        strategies[f"ts{L}_hold5"] = (lambda L: lambda c: sig_tsmom(c, L, 5))(L)
    strategies["ts28_daily"] = lambda c: sig_tsmom(c, 28, 1)
    strategies["ma140 (20wk)"] = lambda c: sig_ma(c, 140)
    strategies["ma200"] = lambda c: sig_ma(c, 200)
    strategies["ts28_hold5_LS"] = lambda c: sig_tsmom(c, 28, 5, short=True)
    strategies["ma140_LS"] = lambda c: sig_ma(c, 140, short=True)

    curves, rows = {}, []
    for name, fn in strategies.items():
        per = {}
        for a in ("BTC", "ETH"):
            for delay in (0, 1):
                eq, tr, im = run(closes[a], fn(closes[a]), delay)
                per[(a, delay)] = (eq, tr, im)
        for delay in (0, 1):
            # 50/50 portfolio, rebalanced daily (each sleeve independent; daily rebal of sleeves ~ small)
            e1, e2 = per[("BTC", delay)][0], per[("ETH", delay)][0]
            port = [1.0]
            for i in range(1, len(e1)):
                port.append(port[-1] * (1 + 0.5 * (e1[i] / e1[i-1] - 1) + 0.5 * (e2[i] / e2[i-1] - 1)))
            per[("50/50", delay)] = (port, per[("BTC", delay)][1] + per[("ETH", delay)][1],
                                     (per[("BTC", delay)][2] + per[("ETH", delay)][2]) / 2)
        for key, (eq, tr, im) in per.items():
            a, delay = key
            curves[(name, a, delay)] = eq
            s = stats(eq, dates)
            row = {"strategy": name, "asset": a, "delay": delay, "trades": tr, "in_market": im, **s}
            for lab, (p0, p1) in {"2017-2021": ("2017-01-01", "2021-12-31"), "2022-now": ("2022-01-01", "2099-12-31"),
                                   "bear_since_ATH": ("2025-10-06", "2099-12-31")}.items():
                sl = slice_eq(eq, dates, p0, p1)
                ss = stats(sl, None) if sl else None
                row[f"{lab}_total"] = ss["total"] if ss else None
                row[f"{lab}_mdd"] = ss["mdd"] if ss else None
                row[f"{lab}_sharpe"] = ss["sharpe"] if ss else None
            rows.append(row)

    # yearly returns
    years = sorted({d[:4] for d in dates})
    yearly = []
    for (name, a, delay), eq in curves.items():
        if delay:
            continue
        y = {"strategy": name, "asset": a}
        for yr in years:
            idx = [i for i, d in enumerate(dates) if d.startswith(yr)]
            if idx:
                b = eq[idx[0] - 1] if idx[0] > 0 else eq[0]
                y[yr] = eq[idx[-1]] / b - 1
        yearly.append(y)

    with open(os.path.join(OUT, "summary.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0])); w.writeheader(); w.writerows(rows)
    with open(os.path.join(OUT, "yearly.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["strategy", "asset"] + years); w.writeheader(); w.writerows(yearly)
    with open(os.path.join(OUT, "equity.csv"), "w", newline="") as f:
        keys = [k for k in curves if k[2] == 0]
        w = csv.writer(f); w.writerow(["date"] + [f"{k[0]}|{k[1]}" for k in keys])
        for i, d in enumerate(dates):
            w.writerow([d] + [f"{curves[k][i]:.5f}" for k in keys])

    pct = lambda x: "" if x is None else f"{x*100:+.0f}%"
    L = [f"# Trend backtest BTC/ETH ({dates[0]} to {dates[-1]})", "",
         f"Data: BTC {srcs['BTC']}, ETH {srcs['ETH']} daily closes; {len(dates)} days; date gaps: {gaps}. "
         f"Costs {COST*100:.1f}%/side, cash earns 0, short = -1x daily reset minus {INV_FEE*100:.1f}%/yr. "
         "delay 0 = trade at the signal close; delay 1 = one day later (robustness).", ""]
    for a in ("50/50", "BTC", "ETH"):
        L += [f"## {a}", "", "| strategy | delay | total | CAGR | Sharpe | max DD | trades | in mkt | 2017-21 | 2022-now | DD 2022-now | since ATH |",
              "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
        for r in rows:
            if r["asset"] == a:
                L.append(f"| {r['strategy']} | {r['delay']} | {pct(r['total'])} | {pct(r['cagr'])} | {r['sharpe']:.2f} | {pct(r['mdd'])} | "
                         f"{r['trades']} | {r['in_market']*100:.0f}% | {pct(r['2017-2021_total'])} | {pct(r['2022-now_total'])} | "
                         f"{pct(r['2022-now_mdd'])} | {pct(r['bear_since_ATH_total'])} |")
        L.append("")
    L += ["## Yearly returns (delay 0)", "", "| strategy | asset | " + " | ".join(years) + " |", "|---|---|" + "---:|" * len(years)]
    for y in yearly:
        L.append(f"| {y['strategy']} | {y['asset']} | " + " | ".join(pct(y.get(yr)) for yr in years) + " |")
    open(os.path.join(OUT, "results.md"), "w").write("\n".join(L) + "\n")
    print("\n".join(L[:40]))


if __name__ == "__main__":
    main()
