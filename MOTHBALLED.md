# Mothballed 2026-12-15 02:47 UTC (paper only)

Everything is stopped, and all data and state are kept as they were. Nothing was deleted.

## Final lotto books ($5k each, $20 tickets, open tickets valued at their last price)

| Book | Value | P&L | Tickets | Open | P&L per ticket | Without best ticket |
|---|---:|---:|---:|---:|---:|---:|
| lotto (A, fresh coins 5-60 min) | $3,870.28 | -$1,129.72 | 90 | 80 | -$12.55 | -$1,220.47 |
| lotto_dip (buys after the first dump) | $4,931.42 | -$68.58 | 18 | 15 | -$3.81 | -$115.04 |
| lotto_confirm (B, A's picks that held 80%) | $4,668.26 | -$331.74 | 22 | 22 | -$15.08 | -$339.09 |
| lotto_early (C, B's entries, sells from 2.5x) | $4,730.74 | -$269.26 | 23 | 20 | -$11.71 | -$281.97 |

No book reached its ticket target (200 for A and B, 50 for dip and C). Every book is negative without its best ticket.

## Books paused earlier (2026-12-13 19:00 UTC), frozen at

smart_money $10,000 · perp_flow $9,728.71 · etf_flow $10,024.84 · combined $10,020.79 · perp_flow_steady $9,980 ·
smart_money_loose $9,987.50 · benchmarks btc_hold $9,501.40, ew_hold $9,422.58 · meme smart-wallet account $2,000 (run 3, no buys).

## What was switched off

- GitHub workflows `meme-paper.yml` and `paper-trade.yml` are disabled. Nothing can dispatch them, including the
  Cloudflare 10-minute watcher: its dispatches now get HTTP 422 and change nothing.
- The scheduled tasks "Hourly lotto scan + report" and "Lotto confirm check" are disabled, not deleted.

## How to resume

1. Re-enable the workflow: `gh api -X PUT repos/KG350KG/smart-money-paper-trader/actions/workflows/meme-paper.yml/enable`
   (and `paper-trade.yml` for the main books).
2. Re-enable the two scheduled tasks.
3. Open tickets are re-priced on the first run. Exits that would have fired while stopped fill at that run's price,
   except take-profits, which fill at their target if a 5-min candle close since the last check touched it.
4. To reopen A/B for buying, empty `CLOSED` in lotto_trader.py. dip and C stop at 50 tickets (`MAX_TICKETS`).
