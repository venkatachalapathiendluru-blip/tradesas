# TradeAssist Pro Signal Generation + EXPIRED Root-Cause Audit

Date: 2026-09-15  
Scope: repository audit, safe fix, regression verification  
Broker calls: REAL_BROKER_CALLS = 0

## 1. Executive Summary

CONFIRMED_DEFECT: `accounts.generate_trade_signals` created the canonical TREND signal, then selected every recent CE/PE `TradeSignal` from the last six minutes for copy-trading and webhook fan-out. Because secondary engines also persist `TradeSignal` rows, a secondary row created in the same window could be copied/webhooked as if it were canonical.

Fix applied: both fan-out queries now filter `strategy_source="TREND"`.

CONFIRMED_CORRECT: The high EXPIRED count in the local DB is mostly explained by secondary SCALP-class signals, especially `SMARTMONEY`, reaching their existing 15-minute scalp hold window without T1/SL. This is lifecycle behavior already present in `accounts.track_live_signal_outcomes`, not a strategy change candidate.

OBSERVED: Blank P&L EXPIRED rows are historical scalp expiries from before current code populated exit LTP/P&L on scalp auto-expiry. Current code records exit LTP/P&L when live quote data is available. I did not rewrite historical rows.

Final status: SIGNAL_AND_EXPIRY_LIFECYCLE_FIXED

## 2. Existing Signal Architecture

Canonical unattended path:

`trading_assistant/settings.py` beat schedule -> `accounts.generate_trade_signals` -> `accounts.signal_engine.generate_signals_now` -> `accounts.TradeSignal(strategy_source="TREND")` -> optional paper/live AutoTrade from inside the signal engine -> Signal Log / buyer setup / alerts.

Secondary evidence path:

`marketdata.generate_secondary_signals` and existing War Room page-side save blocks compute SCALP, VOLPROFILE, SMARTMONEY, NIGHTPLAN, HARMONICS rows. These rows feed War Room cards, Signal Log, analytics, AI context, and optional user/browser paper execution surfaces.

## 3. Complete Signal-Engine Inventory

| Engine | Source file | Task | Schedule | Indexes | Timeframe | Output model | Can create TradeSignal? | Can execute? | Can dispatch AutoTrade? | Can affect buyer_setup? | Can affect Signal Log? | Status |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Short-Term Signal / TREND | `accounts/signal_engine.py` | `accounts.generate_trade_signals` | 9:20-15:25 IST every 5 min | NIFTY/SENSEX/BANKNIFTY | intraday | `accounts.TradeSignal` | Yes | Yes, via guarded canonical path | Yes | Yes | Yes | KEEP - CANONICAL |
| Quick Scalp Signal / SCALP | `marketdata/scalp_engine.py`, persisted by `marketdata/secondary_signal_tasks.py` and War Room view | `marketdata.generate_secondary_signals` | 9:00-15:00 every 5 min, save window 9:30-15:15 | NIFTY/SENSEX/BANKNIFTY | ~15 min | `accounts.TradeSignal` | Yes | User/manual/paper surfaces only | No unattended AutoTrade dispatch in task | Card evidence only | Yes | KEEP - SUPPORTING |
| Volume Profile Signal / VOLPROFILE | `marketdata/pdvp_signal_engine.py` | `marketdata.generate_secondary_signals` | same as above | same | intraday context/scalp | `accounts.TradeSignal` | Yes | User/manual/paper surfaces only | No unattended AutoTrade dispatch in task | Card evidence only | Yes | KEEP - SUPPORTING |
| Smart Money Signal / SMARTMONEY | `traps/signal_composer.py` | `marketdata.generate_secondary_signals` | same as above | same | scalp/supporting | `accounts.TradeSignal` | Yes | User/manual/paper surfaces only | No unattended AutoTrade dispatch in task | Card evidence only | Yes | KEEP - SUPPORTING |
| Long-Time Signal / NIGHTPLAN | `marketdata/night_engine.py` | `marketdata.generate_secondary_signals` plus `accounts.night_plan_alert` | secondary save after 14:00, alert at 15:00 | same | overnight | `accounts.TradeSignal`, `NightPlanLog` | Yes | User/manual/paper surfaces only | No unattended AutoTrade dispatch in task | Card evidence only | Yes | KEEP - SUPPORTING |
| Harmonics Signal / HARMONICS | `marketdata/harmonics_engine.py` | `marketdata.generate_secondary_signals` | same as above | same | pattern/supporting | `accounts.TradeSignal` | Yes | User/manual/paper surfaces only | No unattended AutoTrade dispatch in task | Card evidence only | Yes | KEEP - RESEARCH/SUPPORTING |
| Sniper | `sniper/tasks.py`, `sniper/views.py`, `marketdata.models.SniperLevel` | `sniper.compute_levels` | every 15 min market hours | same | levels/evidence | `SniperLevel`, `SniperTrade` | No canonical `TradeSignal` creation found | No direct canonical path | No | Feeds score/evidence | Indirect only | KEEP - SUPPORTING |
| Reversals | `option_reversal/task.py`, `option_reversal/views.py` | `option_reversal.detect_reversals` not in beat schedule | Dormant/off schedule | same | reversal evidence | `OptionReversal` | No canonical `TradeSignal` creation found | No direct canonical path | No | Feeds guards/evidence | Indirect only | KEEP - RESEARCH/SUPPORTING |
| TradeAlert / alert engine | `marketdata/alert_engine.py` | `accounts.monitor_trade_alerts` | every 2 min market hours | same | alert lifecycle | `TradeAlert`, `TradeResult` | No | Alert lifecycle only | No canonical AutoTrade dispatch found | Separate alert UI | Separate alert results | KEEP - SUPPORTING |
| StockSignal | `accounts.tasks.resolve_stock_signal_outcomes` and stock screener | stock tasks | market-hours / EOD | equities | stock F&O/screener | `marketdata.StockSignal` | No index-option `TradeSignal` | No canonical path | No | No | Separate stock UI | KEEP - RESEARCH |

## 4. Canonical Signal Authority Verification

CONFIRMED_CORRECT after fix: unattended copy-trading/webhook fan-out from `accounts.generate_trade_signals` now only sees `strategy_source="TREND"` rows.

CONFIRMED_DEFECT before fix: the query used only `direction__in=["CE","PE"]` and `generated_at >= now-6m`, so secondary rows in the same window were eligible.

SEMANTICS_UNCLEAR: War Room still has page-side persistence blocks for TREND and secondary rows. They are deduped and do not directly dispatch AutoTrade, but page-side persistence means `TradeSignal` creation is not exclusively Celery-owned. I did not remove this because it may be an intentional fallback and removing it is a product decision.

## 5. Secondary Signal Isolation Verification

CONFIRMED_CORRECT: `marketdata/secondary_signal_tasks._gated_create` persists rows and explicitly does not call `autotrade.execute_auto_trade`.

CONFIRMED_CORRECT: `quick_execute` with `paper:true` creates paper trades only. Live execution requires `paper:false`, idempotency key, live readiness, execution guard, fresh quote, and broker token.

OBSERVED: War Room browser “Auto Paper” can execute any strategy only after user/session toggle and sends `paper:true`; this is not an unattended live broker path.

## 6. Duplicate-Generation Analysis

Local DB query found 0 same-minute duplicate clusters for `(index, direction, strike, strategy_source, generated_at minute)`.

Canonical TREND has multiple duplicate guards: pending-signal gate, rolling cooldown, daily cap, strike-ladder guard, and atomic DB transaction around recent same-index/same-direction rows.

Secondary rows have per-strategy windows: 30 minutes for SCALP/VOLPROFILE/SMARTMONEY and 6 hours for NIGHTPLAN/HARMONICS. View-side and task-side persistence share cache/dedup behavior.

## 7. Signal-Generation Trace

CE/PE TREND: market/option-chain inputs -> `accounts.signal_engine.generate_signals_now` -> direction/score/levels -> live-premium guard/anchor -> atomic `TradeSignal` create -> optional guarded `paper_trade_signal`/`execute_auto_trade` -> buyer setup and Signal Log -> `track_live_signal_outcomes` intraday -> `resolve_signal_outcomes` EOD.

SCALP: option-chain cache -> `compute_scalp_signal` -> secondary quality gate -> `TradeSignal(signal_type="SCALP", strategy_source="SCALP")` -> Signal Log/card -> live tracker resolves T1/T2/SL or 15-minute EXPIRED.

SMARTMONEY: trap/orderflow context -> `traps.signal_composer.get_trading_signal` -> secondary quality gate -> `TradeSignal(signal_type="SCALP", strategy_source="SMARTMONEY")` -> same scalp lifecycle.

VOLPROFILE: PDVP context -> `get_pdvp_signal` -> secondary quality gate -> `TradeSignal(signal_type="SCALP", strategy_source="VOLPROFILE")` -> same scalp lifecycle.

NIGHTPLAN/HARMONICS: supporting engines save MAIN-class rows with strategy sources. NIGHTPLAN has explicit EOD skip on creation day and resolves on the next completed trading-day close.

## 8. Signal Log Statistics Analysis

Signal Log page population: selected index unless ALL, selected window default 30 days, optional server filters, only trading-day rows for performance figures, resolved denominator includes WIN_T1/WIN_T2/LOSS/EXPIRED and excludes PENDING.

Hero card population: currently selected strategy_source and index over 30 days via `_strategy_win_rate`.

OBSERVED: A screenshot can show `100% Win Rate · 30d` on the hero while the visible Signal Log contains LOSS/EXPIRED rows if the hero strategy has a different population than the full table. The Signal Log template tooltip correctly defines win rate as wins divided by wins + losses + expired.

## 9. Complete EXPIRED Assignment Inventory

| File/function | Condition | Source timestamp | Source price | Source status | Why EXPIRED |
|---|---|---|---|---|---|
| `accounts.tasks.resolve_signal_outcomes` | close premium is above SL/entry floor but below T1/T2 | signal `generated_at`; resolution date close | live LTP today or B-S/historical close | `TradeSignal.PENDING` | EOD terminal state: neither target nor SL hit |
| `accounts.tasks.track_live_signal_outcomes` | `signal_type="SCALP"` age >= 15 min | signal `generated_at` and current time | live strike LTP if available | `TradeSignal.PENDING` | scalp hold window ended before T1/SL |
| `accounts.signal_engine._auto_resolve_previous` | new opposite TREND signal arrives and estimated current premium is between entry/SL and T1 | old signal generation and new signal time | B-S estimated live premium | opposite pending `TradeSignal` | previous idea is closed by reversal without win/loss |
| `accounts.tasks.resolve_stock_signal_outcomes` | stock close between SL and T1/T2 | signal date close | yfinance close | `StockSignal.PENDING` | separate stock signal terminal state |
| `marketdata.views` NightPlanLog resolver | next-day estimated premium between SL and target | next trading-day close | estimated option premium | `NightPlanLog.PENDING` | overnight plan neither hit target nor SL |
| `marketdata.views` quick-trade status API | current LTP already hit T1 | current request | live cache LTP | display-only status | do not chase; not `TradeSignal.outcome` |
| `marketdata.alert_engine` | alert older than signal_date + 2 days | current monitor time | current alert price | `TradeAlert` | alert expired |
| `traps.detector.save_signals` | active trap older than 45 min | current detector time | none | `TrapSignal.ACTIVE` | trap signal TTL |
| `traps.views` | active trap `expires_at < now` | page request time | none | `TrapSignal.ACTIVE` | trap signal TTL |
| `marketdata.management.commands.historical_backtest` | reconstructed premium between SL and T1/T2 | historical date | reconstructed premium | offline backtest trade | analysis-only historical outcome |

## 10. EXPIRED Root-Cause Analysis

Local DB evidence:

Total CE/PE `TradeSignal` rows: 77. Outcomes: EXPIRED 52, LOSS 11, WIN_T1 10, WIN_T2 4.

By strategy/outcome: SMARTMONEY has 43 EXPIRED, SCALP has 8 EXPIRED, HARMONICS has 1 EXPIRED. TREND has 0 EXPIRED in the local DB sample.

CONFIRMED_CORRECT: most EXPIRED rows are short-hold scalp/supporting rows that did not hit T1 or SL before their existing hold window. They are not being falsely converted from losses or wins by the current resolver.

OBSERVED: 26 EXPIRED rows have `pnl_pct IS NULL`; all are SCALP/SMARTMONEY historical rows with resolution notes like “Scalp auto-expired after 19min - T1 not reached in hold window.” Current code now records exit LTP/P&L when available; historical blanks remain because rewriting old records was prohibited.

## 11. Monitoring/Task Analysis

CONFIRMED_CORRECT: `track-live-signal-outcomes` is scheduled every 5 minutes from 9:00-15:00 hours and internally gates to 9:15-15:30. It checks all same-day pending CE/PE `TradeSignal` rows, resolves live T2/T1/SL, and scalp EXPIRED.

CONFIRMED_CORRECT: `resolve-signal-outcomes` runs 15:35 IST and resolves today plus stale pending rows from the past 7 days, while leaving same-day NIGHTPLAN pending until the next completed trading-day close.

CONFIRMED_CORRECT: `autotrade.monitor_positions` is separate from `TradeSignal` outcome resolution and monitors actual AutoTrade positions.

## 12. Market-Session Analysis

Market-hours logic uses Asia/Kolkata. Canonical generation starts 9:20 and ends 15:25; secondary save window is 9:30-15:15; live outcome tracking internally allows 9:15-15:30.

CONFIRMED_CORRECT: task windows avoid pre-open stale premiums and continue monitoring after no-new-entry cutoff.

## 13. Expiry/DTE Analysis

Canonical expiry/DTE source exists in `marketdata/expiry_calendar.py`: NIFTY weekly Tuesday, SENSEX weekly Thursday, BANKNIFTY monthly last Tuesday, holiday rollback to previous trading day, DTE floored at zero.

CONFIRMED_CORRECT: `option_reversal/expiry_helper.py` delegates to this calendar. `optionchain.services._next_expiry/_expiry_list` also delegates to canonical functions.

OBSERVED: `marketdata/expiry_calendar.py` documents remaining deliberate divergences in older offline/backtest/banner paths. I did not consolidate them because no live EXPIRED defect traced to them in this audit.

## 14. Outcome-Resolution Analysis

WIN_T2: live/EOD premium >= target2.  
WIN_T1: live/EOD premium >= target1.  
LOSS: live/EOD premium <= SL, or EOD premium below entry floor, or intraday SL evidence.  
EXPIRED: premium remains between loss and target thresholds at terminal time/window.

CONFIRMED_CORRECT: Missing historical spot data in EOD resolver causes a skip/continue, not EXPIRED. Missing live quote in live tracker causes continue, not EXPIRED. Scalp EXPIRED attempts to add live exit LTP/P&L, but may leave P&L blank if quote is unavailable.

## 15. P&L Analysis

P&L is calculated from stored entry midpoint and exit price. For losses, current EOD resolver books at SL price rather than zero/decayed close. For live scalp EXPIRED, current code stores exit LTP and P&L when `_live_strike_ltp` returns a quote.

OBSERVED: Historical null P&L rows were not mutated.

## 16. Screenshot Symptom Mapping

Many EXPIRED rows: BACKEND CORRECT for SCALP/SMARTMONEY rows that timed out by defined hold window.  
Blank P&L: BACKEND HISTORICAL ARTIFACT; current code improves forward behavior but old rows remain untouched.  
Mixed LOSS/T1/T2/EXPIRED: UI CORRECT; these are distinct outcomes.  
`100% Win Rate · 30d`: UI POSSIBLY CORRECT if hero strategy population differs from all-row table; Signal Log stats are explicitly all resolved rows.  
WAIT card: UI CORRECT if buyer setup has no actionable canonical setup.  
Multiple signal-engine cards: UI CORRECT; secondary/supporting engines are surfaced as separate strategy cards.

## 17. Changes Made

`accounts/tasks.py`: added `strategy_source="TREND"` to the copy-trading and outbound webhook recent-signal queries inside `generate_trade_signals`.

`tests/test_secondary_signal_execution_boundary.py`: added regression coverage proving a recent secondary row is ignored by canonical copy/webhook fan-out.

## 18. Why Each Change Was Safe

The fix does not alter trading formulas, thresholds, DTE, SL, target, entry, strike, quantity, market data, broker reconciliation, authentication, or risk gates.

It only restricts unattended fan-out from the canonical task to canonical TREND rows, matching the documented authority boundary. Secondary rows remain persisted for evidence/history/UI analytics.

## 19. Tests Added

Added `test_canonical_generation_fanout_ignores_recent_secondary_rows`.

The test creates one recent TREND row and one recent SMARTMONEY row, mocks canonical generation to report a new signal, and verifies only the TREND id is sent to copy-trading and webhook fan-out.

## 20. Test Results

PASS: `rtk .venv/bin/pytest -q tests/test_secondary_signal_execution_boundary.py tests/test_signal_log_contract.py`  
43 passed.

PASS: `rtk .venv/bin/pytest -q tests/test_execution_guard.py tests/test_expiry_calendar.py tests/test_reversal_expiry_consumers.py tests/test_ws_trigger_execute_fix.py`  
131 passed.

PASS: `rtk .venv/bin/python manage.py check`  
0 issues.

PASS: `rtk .venv/bin/python manage.py makemigrations --check --dry-run`  
No changes detected.

PASS: `rtk npm --prefix frontend run build`  
TypeScript build and Vite build completed. Vite reported only the pre-existing large chunk warning.

PASS: `rtk .venv/bin/pytest -q`  
1492 passed.

## 21. Full Regression Results

Full pytest: 1492 passed, 162 warnings. Warnings were deprecations/known naive datetime warnings in tests; no failures.

## 22. Remaining Issues

OBSERVED: War Room page-side persistence still exists for TREND and secondary engines. It is deduped and does not directly dispatch unattended AutoTrade, but it means page traffic can persist rows. Whether to remove page-side persistence now that scheduled secondary persistence exists is a product/architecture decision.

OBSERVED: `accounts.signal_engine.py` is marked deprecated but still used by `accounts.generate_trade_signals`. That is existing architecture and was not changed.

OBSERVED: Historical EXPIRED rows with null P&L remain in the DB. Rewriting them would violate the audit constraints.

## 23. Decisions Required

BLOCKED_NEEDS_DECISION only for future cleanup: decide whether War Room page-side persistence should remain as a fallback or be converted to read-only computation now that Celery persistence exists.

No decision is required for the defect fixed in this audit.

## 24. Final Status

SIGNAL_AND_EXPIRY_LIFECYCLE_FIXED
