# QuantConnect RVOL + 9 EMA Strategy Prototype

A QuantConnect Algorithm Framework implementation that translates a discretionary intraday setup into explicit, inspectable rules.

The project focuses on the engineering problem behind systematic trading: turning phrases such as “high relative volume” and “an orderly pullback to the 9 EMA” into deterministic state, thresholds, risk controls, and execution behavior.

## Strategy flow

```mermaid
flowchart LR
    U[Fundamental universe] --> R[09:45 cumulative RVOL ranking]
    R --> E[2-minute 9 EMA setup]
    E -->|invalidated| F[5-minute backup setup]
    E --> B[Break of pullback high]
    F --> B
    B --> P[9% portfolio target]
    P --> X[Profit, loss, or EOD exit]
```

## Engineering highlights

- Filters for large-cap, profitable, liquid U.S. equities using QuantConnect fundamental data.
- Builds same-time cumulative-volume baselines from recent minute history and ranks the strongest RVOL candidates.
- Maintains per-symbol state with independent 2-minute and 5-minute consolidators, EMA state, pullback triggers, and daily invalidation flags.
- Limits each position to a 9% target allocation while preserving a 10% cash buffer.
- Exits at a 2% gain, a $1,000 unrealised loss, or the intraday closing schedule.
- Includes a heavily annotated implementation intended to make every design assumption reviewable.

## Repository contents

- `long_rvol_9ema_framework_annotated.py` — the complete annotated Algorithm Framework implementation.
- `pricing estimate.md` — a capacity and node-cost estimate for broad QuantConnect universes.
- `v1_Strat.ipynb` — an empty placeholder retained from the initial research setup.

## Research status

This repository contains strategy logic, not evidence of a profitable edge. No verified backtest export or performance claim is included here. The fixed percentage and dollar risk thresholds are research assumptions and may not generalise across instruments or portfolio sizes.

For the later audit with reproducible lifecycle tests, cost analysis, and an explicit negative verdict, see [trading-strategies](https://github.com/ziyadal/trading-strategies/tree/main/rvol_9ema_long_no_depth).

Research only. Not financial advice and not approved for live capital.

