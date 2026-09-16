# Sniper + Reversal Phase 1: Expiry Reconciliation

Date: 2026-09-14. Scope: canonical expiry consumers only.

## Canonical source

`marketdata/expiry_calendar.py` and `tests/test_expiry_calendar.py` were read;
neither was changed. Both were pre-existing untracked WIP.
This report describes the existing project rules, not independently verified
exchange rules. No external market-data requests were made.

| Index | Project cadence | Scheduled expiry |
| --- | --- | --- |
| NIFTY | Weekly | Tuesday |
| SENSEX | Weekly | Thursday |
| BANKNIFTY | Monthly | Last Tuesday |

- `next_expiry(index, n=0, today=None)` includes expiry day itself. Weekly
  selection advances by `n` weeks, then rolls a holiday backwards; BANKNIFTY
  selects the nth remaining monthly expiry and advances across year boundaries.
- `expiry_list(index, today=None, count=4)` formats those dates as upper-case
  `DD-MON-YYYY`; consumer wrappers preserve their existing `list[date]` outputs.
- Holidays/weekends roll backwards through `prev_trading_day`; monthly dates
  use `last_weekday_of_month`. No new weekday or holiday table was introduced.
- `dte_to_expiry` returns calendar days floored at zero. `dte_from_expiry`
  parses canonical strings/date/datetime and returns `None` for invalid input.
- Canonical `fallback_dte` remains the scheduled-weekday estimate, using seven
  on that weekday. It is not substituted for a known contract date.
- Existing limitation preserved: on a scheduled weekly holiday after its
  shifted expiry, `next_expiry` can return a past date (e.g. NIFTY on
  2026-11-10 returns 2026-11-09). DTE is zero. This phase does not change the
  canonical calendar's behavior or claim it always returns a future contract.
- The provided holiday set covers 2025/2026. Cross-year tests verify existing
  calendar mechanics, not exchange holiday completeness for 2027.

## Consumer mapping

| File | Function/path | Previous expiry logic | Canonical logic/action |
| --- | --- | --- | --- |
| `sniper/views.py` | `fetch_option_chain_for_sniper` | Imports `optionchain.services.fetch_option_chain` | Its `_next_expiry`/`_expiry_list` already delegate to canonical; unchanged |
| `sniper/views.py` | `_estimate_atm_premium` | Fixed five-day estimate | Explicitly deferred with synthetic/estimated premiums; unchanged |
| `sniper/tasks.py` | `compute_levels` | Calls Sniper view computation; no expiry calendar | Unchanged |
| `sniper/templates/*` | Dashboard | No independent expiry arithmetic; inherits base template | No local template changes |
| `option_reversal/option_utils.py` | `get_next_expiry_dates`, `get_nearest_expiry` | NIFTY Thursday weekly; SENSEX last-Thursday monthly; skips same-day; BANKNIFTY empty list | Delegate via helper to canonical `next_expiry`, preserving date-list interface |
| `option_reversal/option_utils.py` | `get_option_premium_with_fallback`, `calculate_entry_target_sl_with_expiry`, `format_expiry_for_display` | Local date subtraction, inconsistent negative-DTE handling | Use `dte_to_expiry`; price formulas, fallback policy and SL multipliers unchanged |
| `option_reversal/expiry_helper.py` | `get_nearest_expiry`, `get_next_n_expiries` | Thursday NIFTY, monthly SENSEX, no holidays, same-day skipped | Canonical selection; nth-expiry list avoids repeating holiday-shifted dates |
| `option_reversal/expiry_helper.py` | `get_monthly_expiry` | Local last-Thursday arithmetic | Canonical weekday and `last_weekday_of_month`; preserve explicit monthly intent and legacy SENSEX default; optional index |
| `option_reversal/expiry_helper.py` | `is_expiry_day`, `days_to_expiry` | Thursday test; potentially negative DTE | Canonical expiry equality and DTE; optional index defaults to NIFTY |
| `option_reversal/expiry_helper.py` | `get_auto_expiry_for_view` | ISO request parsing or legacy default | Default now canonical through existing helper; explicit ISO selection remains accepted |
| `option_reversal/calculators.py` | `recommend_expiry` | Thursday-only NIFTY for every index; local monthly calculation could return past expiry | Canonical nearest/following expiry or monthly wrapper; preserve strength branches; optional index defaults to NIFTY |
| `option_reversal/views.py` | `reversal_list` | Dropdown/default helpers plus NIFTY-only recommendation | Corrected helpers; pass selected index to recommendation |
| `option_reversal/backtest_engine.py` | `_fetch_option_data`, outcome processing | Stored expiry filter; elapsed-day lookback, no scheduled expiry calculation | Unchanged; contract-specific historical filtering/outcome semantics are outside this phase |
| `option_reversal/reliability_engine.py` | Reliability scoring | Stored facts and time windows; no expiry calendar | Unchanged |
| `option_reversal/live_reliability_engine.py` | `get_live_option_data` | Existing estimated time value; no expiry selector | Unchanged; synthetic-data issue deferred |
| `option_reversal/signals_listing.py` | Listing | Imports auto-expiry helper, no independent calendar | No changes |
| `option_reversal/templates/*` | Expiry dropdown/URL handling | Display and carry selected dates; no weekday calculation | Unchanged |
| `marketdata/templates/marketdata/base_trading.html` | `isHol`, `getExpiry` | Correct scheduled weekdays but local date converted to UTC holiday key; negative DTE possible | Use local calendar-date key and canonical zero DTE floor; preserve existing holiday tables and selection algorithm |

## Exact contradictions

On 2026-09-14, old NIFTY Python defaults selected 17 September instead of
15 September. Old SENSEX defaults selected 24 September instead of 17 September.
The recommendation helper ignored SENSEX's index entirely. BANKNIFTY did not
have a valid date-list implementation in `option_utils`.

The frontend also had a reproducible timezone defect: `toISOString()` converted
local midnight 15 September in Asia/Kolkata to UTC 14 September. Its holiday
lookup therefore rolled Tuesday back to Monday incorrectly. Running the actual
template JavaScript before the fix produced:

| Reference date | UTC browser result / DTE | Asia/Kolkata browser result / DTE |
| --- | --- | --- |
| 2026-09-14 | 2026-09-15 / 1 | 2026-09-14 / 0 |
| 2026-09-15 | 2026-09-15 / 0 | 2026-09-14 / -1 |

After the narrow template correction, both timezone results agree with Python:
15 September / 1 on Monday, and 15 September / 0 on Tuesday.
The canonical set includes Monday 14 September as a holiday, but not Tuesday
15 September. A holiday on Monday does not shift Tuesday's expiry.

## Files changed in this phase

1. `option_reversal/expiry_helper.py`: wrappers described above.
2. `option_reversal/option_utils.py`: expiry list and DTE consumers.
3. `option_reversal/calculators.py`: index-aware canonical recommendation.
4. `option_reversal/views.py`: pass index; correct stale expiry comment.
5. `marketdata/templates/marketdata/base_trading.html`: holiday date key and DTE
   floor only, in addition to pre-existing unrelated sidebar WIP.
6. `tests/test_reversal_expiry_consumers.py`: new focused tests.
7. This report.

No Sniper production file, model, migration, canonical calendar, broker module,
Upstox integration, Redis implementation, Celery configuration, execution guard,
signal formula, risk parameter, or stored database row was edited.

## Verification

Commands are prefixed with `rtk proxy unshare -Urn` to run inside a new user and
network namespace. There is no route to external services or host TCP services.
This also isolates subprocesses. Broker/AI providers cannot be reached.
Focused price-consumer tests mock premium retrieval and estimation; they do not
query live data. The new tests do not require a database fixture.

| Command after isolation prefix | Result |
| --- | --- |
| `.venv/bin/python -m pytest tests/test_reversal_expiry_consumers.py tests/test_expiry_calendar.py -q` | 79 passed, 2 warnings, 0.91s; exit 0 |
| `.venv/bin/python manage.py check` | System check identified no issues (0 silenced); exit 0 |
| `.venv/bin/python manage.py makemigrations --check --dry-run` | No changes detected; exit 0 |
| `npx --no-install tsc -b` (in `frontend/`) | No output; exit 0. Run because shared-template JavaScript changed; no npm download |
| `.venv/bin/python -m pytest -q` | 9 failed, 1434 passed, 161 warnings in 88.67s; exit 1 |
| `rtk proxy git diff --check` (no namespace needed) | No output; exit 0 |

The new test file contributes 45 cases; the existing canonical suite contributes
34 cases. Focused coverage includes all three indices, multiple expiries, same-day
inclusion, holiday rollback, expiry/month/year rollover, DTE, legacy signatures,
ISO request compatibility, existing strength selection, unchanged price
multipliers, and actual template JavaScript parity in UTC/Asia-Kolkata.
The new frontend tests require the installed Node runtime.
Repository search found no remaining Thursday-based NIFTY calculation in
Sniper/Reversal Python. Remaining weekday calls are unrelated session filters
or canonical helpers.

`REAL_BROKER_CALLS = 0` for this task; no real orders or external market-data
requests were made. Tests and management commands ran network-isolated.
The first full-suite attempt lost its process handle following a continuation;
it has no claimed result. The repeat writes its output to
`/tmp/sniper-reversal-phase1-pytest-20260914.log`.

## Deliberately preserved behavior and deferred findings

- Synthetic NSE chain fallback, NIFTY IV=0, SENSEX rows at 30.0, estimated ATM
  premiums (including Sniper's five-day assumption), hero/card contradiction,
  and listing `current_premium=0` are deferred. No stored data was rewritten.
- Explicit ISO dates in query parameters remain accepted without checking
  membership in the selected index's canonical list. Existing cross-index links
  carry that parameter. Changing that request-validation policy was not part of
  replacing conflicting calendar calculations.
- STRONG/MODERATE/WEAK selection branches remain nearest/following/monthly.
  Monthly selection now uses the correct index weekday and rolls to next month
  when the current month's expiry has passed. SENSEX monthly remains available
  for explicit monthly requests; its default nearest expiry is weekly.
- No API, AI integration, signal redesign, persistence pipeline, or Phase 2 work.
- No live service was restarted: verification did not start a process capable
  of accessing a broker. The shared template's cached loader requires a
  controlled Daphne restart before an already-running service shows the change.

## Git / WIP preservation

`git status --short` was inspected before editing and after verification.
The starting tree contained 31 modified tracked files and numerous untracked
reports/modules/tests, including the canonical calendar, its tests, and the
execution-guard backup. None was removed, restored, staged, or committed.
The four Reversal Python files were clean before this phase. The shared base
template already had sidebar/navigation edits: those hunks remain intact;
only the separate expiry JavaScript hunk was added.

Pre-existing modified tracked paths:

```text
accounts/api_views.py
accounts/tasks.py
accounts/templates/accounts/signals.html
accounts/urls.py
accounts/views.py
autotrade/api_views.py
autotrade/services/position_reconciler.py
autotrade/services/ws_trigger.py
autotrade/tasks.py
copytrade/tasks.py
fastapi_app/main.py
frontend/src/components/widgets/index.ts
frontend/src/pages/TradingCockpit.tsx
frontend/src/store/widgetStore.ts
marketdata/master_signal_engine.py
marketdata/signal_guard.py
marketdata/templates/marketdata/base_trading.html
marketdata/templates/marketdata/signal_history.html
marketdata/templates/marketdata/unified_setup.html
marketdata/urls.py
marketdata/views.py
optionchain/angelone.py
optionchain/data_cache.py
optionchain/services.py
optionchain/upstox.py
requirements.txt
start_trading.sh
strategy/views.py
tests/test_execution_guard.py
tests/test_phase2_schema.py
trading_assistant/settings.py
```

## Full-suite failures requiring separate investigation

| Exact test ID | Observed failure |
| --- | --- |
| `tests/test_phase2_schema.py::test_no_signal_keeps_phase2_available[/api/v2/optionchain/NIFTY]` | HTTP 503 rather than 200 |
| `tests/test_phase2_schema.py::test_engine_failure_flags_unavailable_no_leak[/api/v2/realtime/NIFTY]` | `phase2_unavailable` false rather than true |
| `tests/test_phase2_schema.py::test_engine_failure_flags_unavailable_no_leak[/api/v2/optionchain/NIFTY]` | HTTP 503 rather than 200 |
| `tests/test_phase2_schema.py::test_dte_reflects_selected_expiry_on_endpoints[NIFTY-08-SEP-2026-0]` | Option-chain endpoint HTTP 503 rather than 200 |
| `tests/test_phase2_schema.py::test_dte_reflects_selected_expiry_on_endpoints[SENSEX-10-SEP-2026-2]` | Realtime DTE 0 rather than 2 |
| `tests/test_phase2_schema.py::test_dte_reflects_selected_expiry_on_endpoints[BANKNIFTY-29-SEP-2026-21]` | Realtime DTE 0 rather than 21 |
| `tests/test_warroom_audit_contracts.py::test_dte_template_does_not_replace_expiry_day_zero` | Missing `data-val="{{ dte }}"` in `unified_setup.html` |
| `tests/test_warroom_quality.py::test_war_room_exposes_synthetic_source` | Empty source rather than `synthetic` |
| `tests/test_warroom_quality.py::test_war_room_exposes_genuine_source` | Empty source rather than `upstox` |

These assertions exercise other endpoints and a different template from the
expiry consumers changed here. `unified_setup.html` already had substantial WIP
before this task and was not edited. The endpoint tests use cache fixtures;
network isolation denies access to host Redis, which can affect those paths.
No completed pre-edit full-suite run in the same isolated environment exists,
so their classification as pre-existing, environment-induced, or order-dependent
is not proven here. The earlier conversation's baseline is not substituted for
current evidence. These failures were recorded, not repaired in this phase.

Final tracked state: the original 31 modified paths remain, plus the four
Reversal Python files (35 modified tracked paths total). The new test and this
report are untracked. Existing untracked WIP, including the execution-guard
backup and canonical calendar, remains present. No staged entries or deletions.

## Verdict

Expiry reconciliation and focused verification are complete, but the requested
full-suite acceptance is not green. Further work on the nine failures requires
separate scope; no next remediation phase was started.

NEEDS_FIX
