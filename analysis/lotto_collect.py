"""One-off research: collect price paths and token facts for every lotto ticket so dead and
surviving tickets can be compared. Paper research only; changes nothing in the accounts.
Writes data/analysis/lotto_raw.json."""
import csv, json, os, sys, time, urllib.request
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import meme_trader as mt

GT = "https://api.geckoterminal.com/api/v2/networks/solana/"


def gt(path):
    for i in range(4):
        try:
            r = mt.get_url(GT + path)
            time.sleep(2.5)
            return r
        except Exception as e:
            print("gt retry", path, e, file=sys.stderr)
            time.sleep(10 * (i + 1))
    return None


buys = [r for r in csv.DictReader(open("data/lotto_trades.csv")) if r["side"] == "BUY"]
mints = list(dict.fromkeys(r["token"] for r in buys))
pairs = mt.pairs_for(mints, None)
RAW = "data/analysis/lotto_raw.json"
os.makedirs("data/analysis", exist_ok=True)
out = json.load(open(RAW)) if os.path.exists(RAW) else {}
t0 = time.time()
for r in buys:
    m = r["token"]
    if m + "|" + r["ts"] in out:
        continue
    if time.time() - t0 > 30 * 60:
        break
    rec = {"buy": r, "ds": pairs.get(m)}
    pool = (pairs.get(m) or {}).get("pairAddress")
    if not pool:
        g = gt(f"tokens/{m}/pools?page=1")
        try:
            pool = g["data"][0]["attributes"]["address"]
        except Exception:
            pool = None
    rec["pool"] = pool
    if pool:
        g = gt(f"pools/{pool}/ohlcv/minute?aggregate=5&limit=1000&currency=usd&token={m}")
        try:
            rec["ohlcv"] = g["data"]["attributes"]["ohlcv_list"]
        except Exception:
            rec["ohlcv"] = None
        g = gt(f"pools/{pool}")
        rec["gt_pool"] = (g or {}).get("data", {}).get("attributes")
    try:
        t1 = time.time(); rep = mt.get_url(mt.RC + m + "/report"); print("rc secs", round(time.time() - t1), file=sys.stderr)
        keep = ["score", "score_normalised", "risks", "totalHolders", "creator", "creatorBalance",
                "graphInsidersDetected", "insiderNetworks", "rugged", "launchpad", "verification",
                "totalMarketLiquidity", "totalLPProviders", "detectedAt", "transferFee", "token"]
        rec["rc"] = {k: rep.get(k) for k in keep}
        rec["rc"]["topHolders"] = (rep.get("topHolders") or [])[:20]
        rec["rc"]["markets"] = [{"marketType": x.get("marketType"), "lp": {k: (x.get("lp") or {}).get(k) for k in
                                 ("lpLockedPct", "lpLockedUSD", "quoteUSD", "baseUSD")}} for x in (rep.get("markets") or [])[:3]]
        time.sleep(1.5)
    except Exception as e:
        rec["rc"] = {"error": str(e)}
    out[m + "|" + r["ts"]] = rec
    json.dump(out, open(RAW, "w"))
    print(r["symbol"], pool, len(rec.get("ohlcv") or []), round(time.time() - t0), file=sys.stderr)
print("done", len(out))
