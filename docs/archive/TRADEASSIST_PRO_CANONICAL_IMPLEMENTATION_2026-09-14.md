# TradeAssist Pro — Canonical Implementation Record

Date: 2026-09-14

## Verified Prior State

- Primary signal authority: `accounts.generate_trade_signals` -> master signal -> `TradeSignal` -> guarded execution.
- Secondary signals persist supporting evidence only and cannot dispatch `AutoTrade` or reach `FastExecEngine`.
- Execution boundary verification: **EXECUTION_BOUNDARY_VERIFIED**.
- Prior full regression: **1448 passed**; broker calls: **0**.

## Canonical Market Data Foundation

`marketdata.expiry_calendar` is the live-options expiry/DTE authority:

- NIFTY: weekly Tuesday.
- SENSEX: weekly Thursday.
- BANKNIFTY: monthly last Tuesday.
- Holiday adjustment and calendar-day DTE are centralized there.

Live option consumers routed through the canonical calendar include
`optionchain.services`, `optionchain.data_cache`,
`option_reversal.expiry_helper`, `option_reversal.option_utils`,
`marketdata.execution_engine`, `marketdata.models.get_next_expiry`, and the
live trap detector. Futures, stock-option, and offline historical/backtest
calendars remain separate.

`optionchain.data_cache` remains the runtime option-data layer.
`marketdata.buyer_setup` is a pure buyer-facing adaptor. It maps existing
market/setup values and never calculates a strike, premium, entry, stop,
target, quantity, risk, or P&L. Missing values remain `None`.

Provenance states are explicit: `REAL_LIVE`, `FRESH_CACHE`, `STALE_CACHE`,
`HISTORICAL`, `THEORETICAL`, `ESTIMATED`, `SYNTHETIC`, `PLACEHOLDER`, and
`UNKNOWN`. Only fresh broker-backed data can populate current option LTP,
bid, ask, and spread. Synthetic/theoretical/historical values cannot become
live execution quotes.

## Buyer Plan Ownership

The approved owner is the existing master signal plan:

`unified_daily_setup.short_term_trade` -> `TradeSignal` -> `buyer_setup`.

Entry, SL, T1, T2, T3, R:R, planned quantity, and planned risk remain
planned values. Broker order state, fills, exits, and realized P&L remain
owned by AutoTrade, the broker, reconciliation, and TradeMemory.

The Option Chain no longer constructs a competing `primary_trade` plan or
selects a buyer strike. It projects the current pending primary `TradeSignal`
through `buyer_setup`; PCR, OI, IV, Greeks, max pain, and instrument
inspection remain available. The War Room hero plan and execution payload
consume `buyer_setup` for strike, option side, Entry, SL, T1, and T2.

T3 and R:R remain unavailable in Option Chain when the authoritative master
source does not provide them. No substitute formula was introduced.

## Files Changed For This Work

- `marketdata/buyer_setup.py`
- `marketdata/models.py`
- `marketdata/execution_engine.py`
- `traps/detector.py`
- `marketdata/views.py`
- `marketdata/templates/marketdata/unified_setup.html`
- `optionchain/views.py`
- `optionchain/templates/optionchain/option_chain.html`
- `tests/test_buyer_setup_contract.py`

No historical records, execution guards, quote gates, broker behavior,
strategy formulas, thresholds, risk parameters, or signal outcomes were
changed. No migrations were required.

## Tests and Checks

- Fresh baseline before owner implementation: **1451 passed, 161 warnings**.
- Focused ownership/provenance/expiry/War Room suite: **153 passed, 122 warnings**.
- Final full regression: **1457 passed, 161 warnings**.
- `python manage.py check`: passed; no issues.
- `python manage.py makemigrations --check --dry-run`: **No changes detected**.
- `cd frontend && npx tsc -b --pretty false`: passed.
- `git diff --check`: passed.
- `REAL_BROKER_CALLS = 0`.

All broker-facing tests were mocked. No real order, broker API, live AI
provider, or deployment call was made.

## Remaining Limitations

- Sniper remains supporting-only and Reversal remains advanced/dormant.
- Full runtime tenant-isolation verification across every private path and
  measured realtime performance remain outstanding.
- Existing secondary evidence and instrument analytics are not primary buyer
  plans and must not be promoted into execution authority.

Final status: **CANONICAL_BUYER_SETUP_COMPLETE**.

No new phase, performance optimization, sidebar work, UI redesign, or AI
phase was started. Nothing was staged or committed; existing WIP was
preserved.
