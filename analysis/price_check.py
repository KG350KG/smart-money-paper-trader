"""One-off: print every DexScreener pair and recent GeckoTerminal 5-min candles for a mint (quote sanity check)."""
import json, sys, urllib.request
mint = sys.argv[1]
def get(u):
    r = urllib.request.Request(u, headers={"User-Agent": "paper-trader", "Accept": "application/json"})
    return json.load(urllib.request.urlopen(r, timeout=30))
pairs = get(f"https://api.dexscreener.com/tokens/v1/solana/{mint}")
for p in pairs:
    print("PAIR", p.get("dexId"), p.get("pairAddress"), "base", p["baseToken"]["symbol"], "quote", p["quoteToken"]["symbol"],
          "px", p.get("priceUsd"), "liq", (p.get("liquidity") or {}).get("usd"), "fdv", p.get("fdv"), "mcap", p.get("marketCap"),
          "vol24", (p.get("volume") or {}).get("h24"), "chg", p.get("priceChange"))
for p in pairs:
    pa = p.get("pairAddress")
    try:
        o = get(f"https://api.geckoterminal.com/api/v2/networks/solana/pools/{pa}/ohlcv/minute?aggregate=5&limit=144&currency=usd&token=base")
        for c in reversed(o["data"]["attributes"]["ohlcv_list"]):
            print("C5", pa[:6], *c)
    except Exception as e:
        print("gecko fail", pa, e)
