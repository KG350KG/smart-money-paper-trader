# Crypto signal paper trader

PAPER TRADING ONLY: no exchange account, no real orders, no API keys.

Every 4 hours (GitHub Actions) it runs four $10,000 paper portfolios side by side, all long-only
spot on 11 coins available in Canada, with 0.40% fees + 0.10% slippage per trade:

| Portfolio | Signal |
|---|---|
| smart_money | Combined open positions of ~100 consistently profitable Hyperliquid traders |
| perp_flow | 24h price up and open interest up, funding not crowded (Hyperliquid data) |
| etf_flow | 5-day net flows into US spot BTC / ETH / SOL ETFs (Farside) |
| combined | Long when at least 2 of the 3 signals agree |

Benchmarks: BTC buy-and-hold, equal-weight hold of all 11 coins, and a research-only
long/short version of smart_money. Each portfolio stops trading after a 25% drawdown.

Results: `data/report.md` (latest), `data/equity.csv`, `data/trades.csv`, `data/signals.csv`.
Run by hand: `python paper_trader.py --data-dir data` (Python 3.9+, standard library only).
Rules live in the `CONFIG` block at the top of `paper_trader.py`.
