# TradeAssist Pro — Project Structure and Trading Flow Audit

**Review date:** 2026-09-23  
**Scope:** Repository structure and high-risk end-to-end paths, with emphasis on signal generation, signal persistence, paper/live AutoTrade creation, monitoring, exits, and scheduled task configuration.  
**Review type:** Static code/configuration review, followed by item-by-item remediation.

## Remediation status

| Finding | Status | Notes |
|---|---|---|
| P0 — Signal levels diverge between persisted signal and execution | **FIXED — static review only** | Paper and live tasks now take entry, SL, T1, T2, and live entry-zone values from the persisted `TradeSignal`. Runtime verification remains outstanding because Django is unavailable in this checkout. |
| P1 — Scheduled signal attempts conflict with the engine's time gate | **FIXED — static review only** | The 9 AM beat now starts at 9:30 to match the engine hard gate. |
| P1 — Fast and legacy order paths differ | **OPEN — architectural/runtime work** | Celery intentionally falls back to legacy synchronous execution; unifying broker paths requires parity validation unavailable here. |
| P1 — Dispatch failures lack durable per-signal state | **OPEN — schema-dependent** | Proper recovery needs durable outbox/consumer state plus idempotency for copy and webhook delivery; no schema change was made without a runnable migration/verification environment. |
| P1 — Paper fan-out requires an existing AutoTradeProfile | **FIXED — static review only** | New users get safe-default profiles; paper dispatch also backfills missing profiles for existing active users. |
| P1 — Rolling-window signal fan-out can revisit older signals | **FIXED — static review only** | The generator now optionally collects exact created signal IDs; Celery copy/webhook dispatch queries only those IDs. |
| S1 — Architecture documentation is stale/incomplete | **PARTIALLY ADDRESSED** | This report now records the reviewed flow and areas, but a maintained project-wide ownership document remains future work. |
| S2 — Multiple signal producers/contracts need explicit ownership | **PARTIALLY ADDRESSED** | Producer inventory and authority notes added below; code-level consolidation is not attempted in this change set. |
| S3 — Runtime dependency check unavailable | **BLOCKED — environment** | The checkout has no `.venv/bin/python`; install/provision dependencies before runtime verification. |
| S4 — Pre-existing local changes complicate baseline validation | **OPEN — workspace state** | The existing changes were preserved. Establish the intended baseline before commit/deploy. |
| P1 — Signal log counted off-session TREND rows as live signals | **FIXED — static review only** | The signal log now excludes TREND rows outside 09:30–15:25 IST from performance figures while retaining them in the audit/demo section. |
| P1 — Signal losses were displayed as confirmed stop-loss hits | **FIXED — static review only** | Labels now say “Loss”; daily/stat explanations clarify this can include a close below entry even if the stop was not reached. Historical rows were not mutated. |
| P1 — Open-trades API converted refresh exceptions into an empty position list | **FIXED — static review only** | API failures now return 503 and the client preserves the last successful positions; quote metadata is derived from the same accepted quote used for P&L. The internal helper's unnecessary login decorator was also removed. |
| P1 — Open positions could merge different expiries/contracts | **FIXED — static review only** | Grouping now requires matching instrument token and expiry; rows without immutable identity are kept separate. |
| P1 — Open-trades quantity/P&L included already-exited quantity | **FIXED — static review only** | Cards and portfolio summary now use `remaining_open_qty()` for open exposure and unrealized P&L. |
| P1 — Open-trades P&L changes had no durable diagnostic context | **FIXED — static review only** | Throttled `position_pnl_mark` and `positions_pnl_summary` records capture quote acceptance/rejection, contract identity, quote age/source, quantity, entry, booked P&L, unrealized P&L, and missing quote trade IDs. No broker credentials are logged. |
| P1 — Open-trades Greeks used option premium as underlying spot | **FIXED — static review only** | Greeks now use fresh cached underlying spot, persisted contract expiry, and are hidden when required inputs are stale or unavailable. |
| P2 — Position mode badge reflected settings, not existing open exposure | **FIXED — static review only** | The badge now derives from actual open paper/live positions, so disabling new trading does not relabel existing live exposure as manual. |
| P1 — Exit All skipped hidden members of grouped positions | **FIXED — static review only** | Bulk exit now expands and deduplicates every underlying trade ID. |
| P0 — Manual live stop edit cancelled the broker SL without replacing it | **FIXED — static review only** | The endpoint now uses the selected broker adapter, places a replacement for the remaining quantity, and attempts to restore the old stop on failure; failed restoration activates the monitor's software-SL fallback and returns an error. |
| P1 — Live manual exit and non-Upstox reconciliation still need fill-state parity | **OPEN — broker-specific work** | The manual-exit endpoint marks a trade closed after order submission rather than confirmed fill, and the periodic reconciler currently only handles Upstox profiles. This needs broker-specific status/fill reconciliation before the page can claim broker-confirmed closure across all adapters. |
| P1 — Signal T2 was dropped and some paper entries had no T1 | **FIXED — static review only** | Main signal fan-out now passes both persisted targets through paper, legacy, fast, and WebSocket entry paths. Quick execute uses source-signal levels and a separate T1; single-target manual trades split the entry-to-target interval. |
| P1 — Concurrent engines could stack the same contract | **FIXED — static review only** | A shared per-user/per-contract/per-day cache claim complements the database check, which cannot serialize concurrent workers reliably on SQLite. |
| P2 — 45-minute time-stop may give back intratrade gains | **OPEN — needs path replay** | The 59 stored closes include 22 time-stops (10 positive, 12 negative; net −₹6,344.75). Several reached a favorable premium move before closing, but stored high/low extremes lack tick sequence and are not enough to validate a new trailing/timeout threshold. |

## Executive summary

The project has substantial functionality, but its active system shape has outgrown the simplified architecture description in `AGENTS.md`. Signal and execution responsibilities are spread across Django apps, marketdata engines, Celery, a separate FastAPI process, websocket triggers, broker adapters, and multiple secondary signal producers. This makes it difficult to determine which component owns a signal, which task must run, and which record/UI is authoritative.

The audit identified a high-priority mismatch where accepted signal levels were rescaled and stored on `TradeSignal`, while paper/live tasks received the original values. This is now fixed by dispatching the saved row's prices; runtime verification remains pending. The change is at [accounts/signal_engine.py](/home/venkat/trade/accounts/signal_engine.py:1850).

The 2026-09-24 AutoTrade review found a second target-handoff defect: the master signal engine sent T1 in the legacy `target_price` slot, so T2 never reached AutoTrade. The monitor then treated the stored `target_price` as the final target and `t1_price` as the partial-exit level; quick paper execution also left `t1_price` null, causing T1 to fall back to T2. Both paths now persist the two stages separately, and the fast and WebSocket trigger paths carry T1 through to the same trade row. Quick execution uses the exact source signal's SL/T1/T2, with the existing 22%/50% intraday target cap; manual one-target entries split that distance into T1 and T2. A simple target-pair check and Python syntax compilation passed. Django `manage.py check`, application startup, and browser verification could not run here: Django is not installed, `.venv` is absent, and port 8002 refused the connection.

Read-only analysis of the local database found 59 closed trades across 17–23 September: 22 `TIMESTOP` exits netted −₹6,344.75 (10 winners, 12 losers), 19 `SL` exits netted −₹29,840.30, and 10 `TARGET` exits netted +₹42,126.50. That is not enough evidence to change the 45-minute timeout: a number of timed trades were profitable, and the database only stores max favorable/adverse prices, not their sequence. Historical stop/target prices and P&L were not modified. The existing cache claim prevents future same-day engine stacking; it does not alter prior records.

The signal-log review found that its trading-day grouping checked only the calendar date. Two local TREND rows at 07:48 IST therefore entered the canonical performance sample despite being outside the generator's session gate. The view now keeps such records visible for audit but excludes TREND rows outside 09:30–15:25 IST from performance calculations. The same review found the UI called every LOSS an “SL Hit”; resolver rules also classify a close below the entry zone as a loss, so the page now labels the outcome “Loss” and preserves the recorded resolution note for detail. Existing database outcomes and notes were left unchanged. These changes have static review only; runtime verification remains unavailable in this checkout.

The `/autotrade/open-trades/` audit found an unsafe refresh failure mode: the API converted any exception while building the positions response into `positions=[]`, which caused the browser to remove still-open cards. The endpoint now returns 503 on refresh errors, and the client preserves the last good display. The internal `_position_provenance()` helper also had an unnecessary `login_required` decorator; because `AutoTrade` exposes its owner through `.user`, it happened to pass the wrapper in current calls, so it was removed as cleanup rather than treated as the proven trigger. The review also fixed contract grouping, partial-exit open quantity/P&L, grouped Exit All, and live stop edits. These are static changes only. Broker manual-exit fill confirmation and reconciliation for non-Upstox adapters remain open; do not treat this page as broker-confirmed for those paths until that work is completed.

After a reported change from a large morning P&L figure to an unavailable mark, throttled diagnostics were added at both the quote-mark and portfolio-summary layers. Search `logs/django.log` for `position_pnl_mark` (per-trade accepted mark or missing-quote reason) and `positions_pnl_summary` (invested, booked, unrealized, total, and affected trade IDs). Records are rate-limited to one per trade/status or user/summary state every five minutes to keep page polling from flooding the rotating log. Quote rejections retain a concise reason such as stale feed, synthetic quote, unresolved instrument, or contract identity mismatch. These changes have static review only; tomorrow's feed and runtime logs still need review.

The configured Celery signal schedule also starts at 9:20 IST, while the signal engine independently rejects all signal generation before 9:30. These scheduled runs are wasted and can make operators believe the morning signal task ran successfully even though it was time-gated. The schedule and gate are in [trading_assistant/settings.py](/home/venkat/trade/trading_assistant/settings.py:569) and [accounts/signal_engine.py](/home/venkat/trade/accounts/signal_engine.py:1352).

These findings do not establish that every production trade is broken. This was a static audit: no market session, broker account, Redis/Celery worker, production DB, or user-specific configuration was available for an end-to-end runtime check.

## High-priority findings

### P0 — Signal levels diverge between persisted signal and execution

**Original evidence (before fix):** `generate_signals_now()` constructed `_lvl`, rescaled those levels when the accepted option-chain LTP differed materially, and persisted `_lvl` to `TradeSignal`. The paper/live dispatch then used the original `sig[...]` price fields rather than saved normalized prices.

**Impact:** Signal history/UI can show one plan while paper/live execution uses another. This undermines P&L attribution and can produce invalid SL/target placement or inconsistent position monitoring. Downstream fill-based rescaling may repair some cases, but it cannot ensure equivalence with the stored signal in every path.

**Status: FIXED (static review only).** Paper and live dispatch now read `entry_lo`, `entry_hi`, stop loss, T1, and T2 from the persisted `_saved_signal` row, matching the canonical values shown by signal consumers. Quote anchoring therefore flows into both execution paths. A focused regression test is still recommended; automated tests could not be run in this checkout.

### P1 — Scheduled signal attempts conflict with the engine's time gate

**Original evidence (before fix):** Beat scheduled the morning task at 9:20 and 9:25. The signal engine has a hard 9:30–15:20 time-window gate, and `rapid=True` does not bypass it; rapid mode only bypasses a separate professional-entry time window after the hard gate.

**Impact:** At least the 9:20 and 9:25 jobs are guaranteed no-ops. Task success alone is not proof that a signal was evaluated. This complicates monitoring and creates avoidable Celery load.

**Suggested fix:** Align beat to the engine's actual 9:30 start, or deliberately revise the gate after validating the quote freshness and opening-auction policy. Expose a structured skip reason/metric (`outside_market_window`, `no_fresh_quote`, `no_candidate`) rather than reporting every run as an undifferentiated success.

### P1 — Execution has two materially different order paths

**Evidence:** `execute_auto_trade()` calls `run_fast_execute()`. That function explicitly returns an empty list in synchronous Celery/Django contexts, causing `_legacy_execute()` to run. The fast async path is available only when a running event loop exists. The fast and legacy flows have separate order submission, idempotency and state-update implementations.

**Impact:** “AutoTrade uses the fast async engine” is not true for the main Celery signal-generation path. Bugs and safety fixes can behave differently depending on whether callers use Celery or FastAPI. Operations may validate one path and assume the other was exercised.

**Suggested fix:** Document the active caller/path matrix and choose one canonical execution service. If both paths must remain, extract shared validation/state-transition logic and add parity tests for duplicate requests, broker timeout/unknown result, rejection, partial fill, and successful fill. Log a structured `execution_path` on each intent.

### P1 — Signal dispatch failures are logged but not durably retried or visible on the signal

**Evidence:** In `accounts/signal_engine.py`, failures to enqueue paper and live AutoTrade are caught and logged; the signal remains persisted. A queue/broker error can therefore leave a valid signal with no corresponding execution intent. The signal task returns the number of saved signals, not dispatch outcomes.

**Impact:** Operators can see a signal and assume execution was attempted, while no trade exists. A log-only failure can be missed, and there is no durable outbox/replay marker tied to the source signal.

**Suggested fix:** Persist a dispatch state per execution consumer (paper/live/copy/webhook) or write durable outbox rows transactionally with the signal, then retry idempotently. Until that is implemented, include dispatch failures in task return/health metrics and provide a reconciliation report for actionable signals without an execution attempt.

### P1 — “Paper trade for all users” depends on AutoTradeProfile existing

**Original evidence (before fix):** The engine enqueued `paper_trade_signal` for every CE/PE signal, but the task iterated existing `AutoTradeProfile` rows only. It also has eligibility gates (source signal terminal status, engine weight, balance, duplicate, max open trades).

**Impact:** Paper trade coverage is not actually universal, and a missing trade can be mistaken for an execution failure even though the user never qualified for the paper fan-out.

**Suggested fix:** Decide and document the product contract: per-user paper simulation requires an explicitly created profile, or profiles should be provisioned reliably at onboarding. Record per-user skip reasons and report counts (eligible, opened, skipped by reason) from the task.

### P1 — Signal generation reports newly saved count, while downstream fan-out queries a rolling time window

**Evidence:** Previously, `accounts.tasks.generate_trade_signals()` dispatched copy trades and webhooks by querying all qualifying TREND signals from the last six minutes when `count > 0`; it did not use IDs created by that invocation. Overlapping scheduled/rapid invocations could revisit earlier signals in that window.

**Impact:** Downstream processing is coupled to time-window deduplication instead of the signal that was just accepted. Existing consumers may be idempotent, but repeat queue work and duplicate notifications remain possible and consumer behavior differs.

**Status: FIXED (static review only).** `generate_signals_now()` accepts an optional `created_signal_ids` collector and appends each newly saved row's ID. The Celery task passes that collector and limits copy-trade and webhook fan-out to those exact IDs. The optional argument preserves existing callers that still consume the integer count.

### Signal producer ownership inventory

| Producer/path | Current role observed | Execution boundary |
|---|---|---|
| `accounts.signal_engine.generate_signals_now` | Scheduled master index signals; persists `accounts.TradeSignal` | Queues paper trades and HIGH/MEDIUM live AutoTrade; fans out copy/webhook from Celery |
| `marketdata.master_signal_engine.generate_trade_signal_for_index` | Decision engine called by the canonical scheduled producer | Returns a candidate; persistence and execution fan-out remain in `accounts.signal_engine` |
| `marketdata.secondary_signal_tasks` | Secondary signal strategies | Separate signal production path; review each strategy's execution consumer before enabling real orders |
| `optionchain.signal_engine_v2` and `marketdata.signal_engine` | Additional/legacy signal logic present in the tree | Authority and execution eligibility need a dedicated audit; do not assume they are canonical TradeSignal producers |
| `strategy.run_algo_engine` | User-deployed strategy execution | Independent deployment/position lifecycle; not a `TradeSignal` fan-out |
| `copytrade.copy_trade_signal` | Replicates an existing `TradeSignal` to subscribers | Consumer of canonical signals; should remain downstream and idempotent |

This inventory documents the observed boundaries; it does not consolidate the engines or certify every secondary path.

## Structure and operating risks

### S1 — Architecture documentation is stale/incomplete relative to the repository

The current tree includes `strategy`, `copytrade`, `portfolio`, `publicapi`, `mbie`, `knowledge`, `cai`, separate `fastapi_app`, multiple signal engines, and many secondary producers, none of which are fully represented in the short architecture map. The project root also contains many dated audit/implementation reports, making the source of truth difficult to identify.

**Suggested fix:** Maintain one current architecture/ownership map listing canonical signal producer, canonical signal model, execution entrypoints, task ownership, broker state authority, and UI/API readers. Mark old reports as historical and link them from an index rather than treating each as current guidance.

### S2 — There are multiple signal producers and signal tables/contracts

The repo contains `accounts.signal_engine`, `marketdata.master_signal_engine`, `marketdata.signal_engine`, `optionchain.signal_engine_v2`, and `marketdata.secondary_signal_tasks`, alongside `TradeSignal` and additional strategy/signal models. This is not inherently wrong, but authority and execution eligibility must be explicit for each producer.

**Suggested fix:** Create a producer matrix: source → canonical record → permitted consumer(s) → allowed execution mode → dedup key → outcome resolver. Make secondary producers opt-in to execution only through one audited adapter, and ensure UI labels distinguish advisory, canonical, and executable signals.

### S3 — Runtime dependency check unavailable in this workspace

`.venv/bin/python manage.py check` could not run because `.venv/bin/python` does not exist, and system `python3` has no Django installed.

**Suggested fix:** Run the framework check and migration drift check in the project’s provisioned Python environment before treating this static report as runtime-verified. Keep the exact command and output in the next verification report.

### S4 — Repository has extensive pre-existing local changes

At review time `git status --short` showed many modified and untracked files across signal generation, models, AutoTrade, settings, templates, migrations, and tests. Those changes predate this audit; none were edited by this review. This means the checkout may differ from the last committed or deployed revision.

**Suggested fix:** Before implementing audit items, identify the intended baseline and review the existing local diff for overlapping edits. Do not use a clean-branch assumption when validating or deploying fixes.

## End-to-end flow map reviewed

1. Celery beat in `trading_assistant/settings.py` schedules `accounts.generate_trade_signals`.
2. `accounts/tasks.py` calls `accounts.signal_engine.generate_signals_now()`.
3. That function checks market/time gates and calls `marketdata.master_signal_engine.generate_trade_signal_for_index()`.
4. Accepted signals are normalized and saved as `accounts.TradeSignal`, including accepted contract identity fields.
5. Signal-context shadow evaluation may be queued.
6. Paper trade dispatch is queued for CE/PE signals; live AutoTrade dispatch is queued only for HIGH/MEDIUM confidence.
7. AutoTrade may use fast async execution for async callers or fall through to legacy synchronous execution in Celery.
8. Paper/live trade rows are stored in `autotrade.AutoTrade`; live orders can be accepted before fill is confirmed.
9. `autotrade.monitor_positions`, fill verification, reconciliation, SL protection, and EOD close tasks progress trade state.
10. Signal outcomes are resolved separately from execution trade outcomes; these are distinct lifecycles and should not be used interchangeably in UI/reporting.

## Recommended remediation order

1. **Add durable signal-to-consumer dispatch state/outbox** and end-to-end idempotency for retries, copy-trade, and webhook delivery.
2. **Prove fast/legacy execution parity** for duplicate requests, broker timeout/unknown result, rejection, partial fill, and SL protection.
3. **Expand and maintain the architecture ownership map** once product/code owners confirm which secondary signal paths remain active.
4. **Provision the Python environment**, run Django/migration checks, and validate the fixes in paper mode before live-mode verification.

## Validation status and limits

- Read the signal task, signal engine persistence/fan-out, AutoTrade task, fast order wrapper, paper trade task, user profile provisioning, position monitor, Celery schedule, Django settings, URL roots, and representative project/test structure.
- `manage.py check`: **attempted but unavailable**; configured `.venv` interpreter is absent and system Python reports `ModuleNotFoundError: No module named 'django'`.
- Automated tests: **not run**. This report is based on static inspection and does not claim test or live-broker verification.
- Python compilation passed for the modified signal and AutoTrade modules. Target-pair smoke checks confirmed ordered T1/T2 values; `git diff --check` passed on the files changed for this fix.
- The local SQLite database was opened read-only for aggregate historical exit analysis; no database row or broker state was modified. Port 8002 was unavailable, so live page/browser verification could not be performed.
- Source changes for this review: `accounts/signal_engine.py`, `autotrade/api_views.py`, `autotrade/tasks.py`, `autotrade/services/fast_orders.py`, `autotrade/services/ws_trigger.py`, and `autotrade/services/target_levels.py`; prior audit changes were preserved.
- Existing user changes in the working tree were preserved; no commit was created because the checkout contains extensive unrelated local changes.
