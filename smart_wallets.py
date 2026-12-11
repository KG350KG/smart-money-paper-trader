"""
Smart-wallet layer for the meme coin paper trader (Helius, free tier).

Idea (Kevin's): copy wallets with a record of buying early into tokens that later ran.
  * A "winner" is a fresh Solana token that ran: market cap >= $1M and either >= 5x the market cap we
    first saw it at, or +500% in 24h while under 3 days old.
  * For each winner we read its first 100 transactions (oldest first) and credit every wallet whose
    balance of that token went up: those are its early buyers.
  * A "smart wallet" was early in >= 2 winners, and in at least 25% of all the fresh tokens it was seen
    early in (this drops snipers and bots that buy everything).
  * A candidate token is a buy when >= 2 smart wallets are among its early buyers.
  * Exit signal for the free-ride remainder: half or more of those smart wallets have sold.

Uses Helius getTransactionsForAddress (10 credits per call). Needs HELIUS_API_KEY in the environment.
"""
import json, os, time, urllib.request

KEY = os.environ.get("HELIUS_API_KEY", "").strip()
RPC = "https://mainnet.helius-rpc.com/?api-key="
# Wallets that never count as smart (set by meme_trader from CFG["blocked_wallets"]).
BLOCKED = set()


def enabled():
    return bool(KEY)


def _rpc(method, params):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    req = urllib.request.Request(RPC + KEY, data=body, headers={"Content-Type": "application/json"})
    for i in range(3):
        try:
            with urllib.request.urlopen(req, timeout=40) as r:
                j = json.loads(r.read())
            if "error" in j:
                raise RuntimeError(str(j["error"])[:200])
            return j["result"]
        except Exception:
            if i == 2:
                raise
            time.sleep(2 * (i + 1))


def _deltas(tx, mint):
    """owner -> change in raw token amount for this mint within one transaction."""
    meta = tx.get("meta") or {}
    if meta.get("err"):
        return {}
    bal = {}
    for side, sign in (("preTokenBalances", -1), ("postTokenBalances", 1)):
        for b in meta.get(side) or []:
            if b.get("mint") != mint or not b.get("owner"):
                continue
            amt = int((b.get("uiTokenAmount") or {}).get("amount") or 0)
            bal[b["owner"]] = bal.get(b["owner"], 0) + sign * amt
    return bal


def _txs(mint, order, limit=100):
    res = _rpc("getTransactionsForAddress", [mint, {"transactionDetails": "full", "sortOrder": order,
                                                     "limit": limit, "encoding": "json",
                                                     "maxSupportedTransactionVersion": 1}])
    return (res or {}).get("data") or []


def early_buyers(mint, n=100, exclude=()):
    """Wallets whose balance of `mint` rose in its first n transactions (pools excluded)."""
    txs = _txs(mint, "asc", n)
    ups, downs = {}, {}
    for tx in txs:
        for owner, d in _deltas(tx, mint).items():
            if d > 0:
                ups[owner] = ups.get(owner, 0) + 1
            elif d < 0:
                downs[owner] = downs.get(owner, 0) + 1
    # the pool/bonding curve sends tokens out on nearly every buy: drop accounts that mostly decrease
    pools = {o for o, k in downs.items() if k >= 0.3 * max(1, len(txs))}
    return [o for o in ups if o not in pools and o not in exclude]


def recent_sellers(mint, wallets, n=100):
    """Which of `wallets` reduced their balance in the latest n transactions."""
    ws, out = set(wallets), set()
    for tx in _txs(mint, "desc", n):
        for owner, d in _deltas(tx, mint).items():
            if owner in ws and d < 0:
                out.add(owner)
    return out


class Registry:
    def __init__(self, state):
        self.s = state.setdefault("wallets", {})        # wallet -> {"wins": n, "seen": n}
        self.winners = state.setdefault("winners", [])  # mints already credited
        self.credits = state.setdefault("helius_calls", 0)

    def _bump(self, w, key):
        e = self.s.setdefault(w, {"wins": 0, "seen": 0})
        e[key] += 1

    def add_winner(self, mint, exclude=()):
        if mint in self.winners:
            return 0
        buyers = early_buyers(mint, exclude=exclude); self.credits += 1
        for w in buyers:
            self._bump(w, "wins"); self._bump(w, "seen")
        self.winners.append(mint)
        return len(buyers)

    def is_smart(self, w):
        if w in BLOCKED:
            return False
        e = self.s.get(w)
        return bool(e) and e["wins"] >= 2 and e["wins"] / max(1, e["seen"]) >= 0.25

    def smart_count(self):
        return sum(1 for w in self.s if self.is_smart(w))

    def check_candidate(self, mint, first_check, exclude=()):
        """Returns the smart wallets among this token's early buyers."""
        buyers = early_buyers(mint, exclude=exclude); self.credits += 1
        if first_check:
            for w in buyers:
                if w in self.s:
                    self._bump(w, "seen")
        return [w for w in buyers if self.is_smart(w)]

    def prune(self, keep=20000):
        if len(self.s) > keep:
            ranked = sorted(self.s.items(), key=lambda kv: (-kv[1]["wins"], -kv[1]["seen"]))
            self.s.clear(); self.s.update(dict(ranked[:keep]))

    def save_into(self, state):
        state["helius_calls"] = self.credits
