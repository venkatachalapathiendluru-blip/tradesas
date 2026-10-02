# TRADEASSIST PRO — 2026-09-18 FORENSIC SAFE FIXES

> Scope: live workspace `/home/venkat/trade` only. P2-E workspaces untouched.
> Source of truth: `TRADEASSIST_PRO_TODAY_FORENSIC_MARKET_AND_PNL_2026-09-18.md`.
> No broker orders, no AI calls, no production Redis writes, no live market-data mutations, no
> historical/P&L rewrites. Trading stack never started.

---

## 1. DEFECT 1 — `max_open_trades` NOT ENFORCED ON TWO ENTRY PATHS

### 1a. `paper_trade_signal` (autotrade/tasks.py) — **FIXED AND VALIDATED**

**Root cause (traced):** `paper_trade_signal` (autotrade/tasks.py:845) iterated every active
`AutoTradeProfile` and created an OPEN paper `AutoTrade` with only two guards: same
index+strike+type+day dedupe (lines 977–985) and virtual-balance sufficiency (lines 991–1000).
There was **no** `max_open_trades` gate. On 2026-09-18 this allowed positions 26+27+28 to be
concurrently open (10:16–10:31), breaching the documented limit of 2 (AGENTS.md §AutoTrade Risk
Controls).

The canonical gate implementations all share the same inline semantics —
`AutoTrade.objects.filter(user=user, status="OPEN").count() >= profile.max_open_trades`:
- `autotrade/tasks.py:466–471` (`_execute_for_user`, legacy path, inside `select_for_update`)
- `autotrade/services/fast_orders.py:339–345` (`skip_reason="max open trades … reached"`)
- `autotrade/api_views.py:1313–1325` (`gate_status` "Trade slots" display)

**Fix (smallest, canonical):** added the identical open-count gate in `paper_trade_signal` before
trade creation (autotrade/tasks.py:987–1000). If `open_count >= max_open_trades` the profile is
skipped with an INFO log. Counts ALL `status="OPEN"` trades, including overnight NRML positions —
exactly matching the legacy paths. No schema change; no classification/threshold change.

**Validation:** new regression tests (0/1 open → opened; 2 open incl. an NRML slot → blocked while a
second user still opens ⇒ per-user semantics preserved; existing strike+type+day dedupe intact).

### 1b. `quick_execute` (autotrade/api_views.py) — **BLOCKED_NEEDS_DECISION**

**Traced (autotrade/api_views.py:865–1050):** `quick_execute` enforces market-hours
(`_entries_allowed_now`, line 870), engine auto-weight (lines 919–937, only for `WAR_ROOM_AUTO:`
refs), signal-contract validation, and the live quote gate — but **no** `max_open_trades` check for
either the paper or live branches.

**Reason for block, not fix:** `quick_execute` is a human-assisted manual surface. There is documented
precedent that explicit human one-click execution intentionally overrides engine-level gates —
TRADEASSIST_PRO_STOP_LOSS_FORENSIC_AUDIT_2026-09-15.md:187 recorded that trade 296 opened via
quick-execute *after* the kill switch tripped (`enabled=False`), and api_views.py:918 states
"explicit human clicks are never blocked". That precedent covers kill-switch/engine-pause, NOT the
max-open slot limit. Whether manual one-clicks are exempt from `max_open_trades` (deliberate human
override) or must respect it (hard risk control) is a **product/business decision** with no established
contract. Per the remediation mandate: no exemption was assumed, no gate was invented, and the path was
left untouched.

**Decision required of owner:**
> Should `quick_execute` (manual human click) respect `profile.max_open_trades`, or remain exempt as a
> deliberate human override (consistent with the kill-switch/engine-pause override precedent)?

Tests intentionally NOT added for the blocked path (no contract to assert).

---

## 2. DEFECT 2 — EOD LOSS NOTE UNCONDITIONALLY CLAIMED "Stop-loss hit"

**Status: FIXED AND VALIDATED**

**Root cause:** `accounts/tasks.py:resolve_signal_outcomes` produced LOSS via three genuine branches:
- Stop-hunt — SL hit intraday then market reversed (`sl_hit_intraday and close_val >= target1`,
  line 382); `close_val` is overwritten to the worst intraday option price (≤ SL by construction).
- True SL breach — `close_val <= sig.stop_loss` (line 398).
- Below-entry-low — `close_val < sig.entry_lo` with the SL **never** breached (line 399); signals 43/52
  were this case (EOD 588.6/91.9 vs SL 504.9/83.1).

The note at old lines 445–449 wrote "Stop-loss hit." for **every** LOSS, mislabelling the
below-entry-low branch which was never stopped out.

**Fix (accounts/tasks.py:445–464, note text only):** the note now reflects the actual branch.
`close_val <= stop_loss` (true SL breach AND stop-hunt — where `close_val` was overwritten to the
≤-SL worst price) keeps the original "exited at SL … Stop-loss hit." wording verbatim. Otherwise
(below-entry-low) it writes "closed below entry zone (SL ₹… not hit)".

LOSS/WIN/EXPIRED classification, thresholds, exit_val/P&L math (lines 410–419), and resolution
timestamps are unchanged. `failure_reason`/`trap_type` post-mortem analysis untouched.

**Validation:** new regression tests — close strictly between SL and entry_lo ⇒ outcome still `LOSS`,
note contains "below entry zone" + "not hit", and does NOT contain "Stop-loss hit"; close ≤ SL keeps
the SL wording; intraday stop-hunt keeps the SL wording with `STOP_HUNT` failure reason.

---

## 3. DEFECT 3 — SENSEX POST-CLOSE FROZEN VALUE FED TO PredictionSnapshot

**Status: BLOCKED_NEEDS_DECISION**

**Trace:** `optionchain/data_cache.py:_refresh_one` (line 402) runs on a continuous round-robin feed
with no market-close stop. Post-close it fetches spot from the broker chain (Upstox
`fetch_market_quotes` → Angel → synthetic → `_fetch_live_spot_and_vix`), computes a signal, stores the
payload with `"status": _market_status()` (line 822) — but **always** calls `log_prediction_snapshot`
(line 693) unconditionally, live or post-close, regardless of `_market_status()`.

Post-close artifact on 2026-09-18: the frozen SENSEX value 74,294.96 (≈ −265 from the last live
74,559.97 @15:25) flowed from the post-close cache refresh into `PredictionSnapshot` rows 15:50–20:00
as a BUY_PE signal. `PredictionSnapshot` (optionchain/models.py:5) stores `spot_price` + signal with no
market-status/provenance label, and `log_prediction_snapshot` has no freshness gate.

Existing freshness contract: `optionchain/quote_provenance.py:payload_age` and the payload's
`observed_at`/`status` fields are established staleness helpers consumed only by cache **readers**
(optionchain/views.py:877, autotrade quote gates, marketdata/night_engine.py:370). The
**producer-side** logging path (`log_prediction_snapshot`) never consults them, and no freeze/close
policy exists for that writing side.

**Reason for block, not fix:** the correct freeze/close policy is not defined anywhere in code or docs —
whether post-close refreshes should (a) be suppressed from `PredictionSnapshot`, (b) be labelled/refused
for post-close writes, or (c) reuse the last validated live observation. Inventing a 15:30/15:35
threshold from one day's observation is explicitly prohibited. The payload already carries `status` and
`observed_at` which would support whichever policy the owner chooses.

**Decision required of owner:**
> Define the post-close freeze policy for `PredictionSnapshot` writes (suppress/label/reuse-last-live)
> and which existing helper (`_market_status()`, `payload_age`) is authoritative.

No historical rows were rewritten; only prospective writes would be affected.

---

## 4. DEFERRED — NEWS_IMPACT (owner decision)

**NOT CHANGED.** NEWS_IMPACT policy and any post-FOMC calendar stamping remain exactly as shipped.
Recorded as a deferred owner decision; out of scope for this remediation pod. No evidence in today's
failures implicated the NEWS_IMPACT logic.

---

## 5. DEFERRED — TIME_STOP (owner decision)

**NOT CHANGED.** `TIME_STOP_MINUTES=45` / `TIME_STOP_MIN_GAIN_PCT=3` (autotrade/tasks.py:44–45) and the
per-trade TIMESTOP logic (lines 1679–1722; today's wraps #27 −793.00, #28 −14.00, #29 −769.50) are
strategy policy. Remaining risk: a 45-minute time-stop with a 3% profit floor behaves like a hard stop
on slow drift days (small loss, e.g. #28 −14.00). Changing it is strategy tuning, not a safe defect fix.

---

## 6. TESTS

### New regression suite (2026-09-18)
`tests/test_forensic_safe_fixes_2026_09_18.py` — **6 passed, 0 failed.**

| Test | Covers |
|---|---|
| `test_paper_trade_signal_opens_within_max_slots` | 0 and 1 open (max=2) ⇒ paper trade opens for both users |
| `test_paper_trade_signal_blocks_at_max_open_including_nrml` | 2 open incl. NRML ⇒ blocked; another user still opens (per-user gate) |
| `test_paper_trade_signal_existing_dedupe_still_holds` | existing strike+type+day dedupe unaffected |
| `test_loss_note_below_entry_low_not_stop_loss_hit` | close between SL and entry_lo ⇒ LOSS kept; note = "below entry zone", NOT "Stop-loss hit" |
| `test_loss_note_genuine_sl_breach_keeps_wording` | close ≤ SL ⇒ note keeps "Stop-loss hit" |
| `test_loss_note_stop_hunt_intraday_keeps_sl_wording` | intraday stop-hunt ⇒ LOSS + `STOP_HUNT` reason + SL wording preserved |

### Existing suites run
| Suite | Result | Notes |
|---|---|---|
| `test_forensic_collection_fixes.py` | 18 passed | incl. quick_execute idempotency/identity regressions |
| `test_paper_trade_flow.py` | passed | paper flow unchanged |
| `test_sl_scenarios.py` | passed | SL/quote path unchanged |
| `test_signal_consensus.py`, `test_signal_quality_gate.py`, `test_secondary_signal_execution_boundary.py`, `test_account_deletion.py` | 26 passed | accounts-task surface |
| `test_signal_log_contract.py` | **42 failed** | **PRE-EXISTING ENVIRONMENTAL**: every failure is `ValueError: Missing staticfiles manifest entry for 'accounts/favicon.svg'` (126 occurrences) — `STATICFILES_STORAGE = whitenoise.storage.CompressedManifestStaticFilesStorage` (settings.py:865) but `staticfiles/` was never collected. All failures are template `{% static %}` renders in `/signal-log/`; none touches `resolve_signal_outcomes` or the changed note lines. Deterministic on an untouched tree via missing staticfiles dir (`ls staticfiles` → no such dir). |

### Static / build checks
- `venv/bin/python -m py_compile autotrade/tasks.py accounts/tasks.py tests/test_forensic_safe_fixes_2026_09_18.py` → **COMPILE OK**
- `venv/bin/python manage.py check` → **System check identified no issues (0 silenced).**

---

## 7. SAFETY ACCOUNTING

| Guard | Value |
|---|---|
| `REAL_BROKER_CALLS` | 0 — no `upstox_orders`; no order placement/modification/cancellation |
| `AI_CALLS` | 0 — no AI provider invoked |
| `PRODUCTION_REDIS_CALLS` | 0 — no cache health keys read/written by these changes/tests |
| `LIVE_MARKET_DATA_MUTATIONS` | 0 — tests patch `_get_live_ltp`, `_live_strike_ltp`, `_fetch_live_spot_and_vix`, `_next_expiry`, `_check_intraday_sl_hit` |
| Trade executions | none — in-memory test DB, paper paths only, mocked quotes |
| Production/historical P&L | not rewritten; only prospective code paths changed |
| Test fixtures | mocked/offline via `unittest.mock.patch` |
| Trading stack | **NOT started**; no Daphne/Celery/Redis processes launched |

Changed files do not start the producer feed, touch broker adapters, or reroute any live execution path.

---

## 8. FILES CHANGED

| File | Location | Change |
|---|---|---|
| `accounts/tasks.py` | `resolve_signal_outcomes` (~445–464) | Branch-aware EOD LOSS note; below-entry-low no longer labelled "Stop-loss hit"; genuine SL/stop-hunt branches keep original wording. Classification, thresholds, P&L untouched. |
| `autotrade/tasks.py` | `paper_trade_signal` (~987–1000) | Added canonical `max_open_trades` gate (count `status="OPEN"`, incl. NRML) before trade creation; per-user skip with INFO log. |
| `tests/test_forensic_safe_fixes_2026_09_18.py` | NEW — 6 regression tests | Defects 1a + 2 coverage per §6. |

No schema/migration changes. No template/view/static changes. `quick_execute`, `fast_orders.py`,
`api_views.py`, `PredictionSnapshot`/`prediction_service.py`, `data_cache.py`, `quote_provenance.py`
were **read-only** in this remediation.

---

## 9. REMAINING RISKS

1. **quick_execute max_open (open decision)** — manual one-click can still open a 3rd+ concurrent
   position until the owner rules on the exemption question (§1b). Today's 26+27+28 concurrency
   involved the paper signal path (now gated) AND quick-execute; quick-execute remains the sole
   ungated manual surface until decision + implementation.
2. **SENSEX post-close PredictionSnapshot pollution (open decision)** — post-close cache refreshes
   still write stale frozen SENSEX quotes as predictive rows until the owner chooses the freeze
   policy (§3).
3. **Pre-existing test-env breakage** — 42 `test_signal_log_contract.py` failures from
   `CompressedManifestStaticFilesStorage` without a collected `staticfiles/` dir. Unrelated to this
   pod; clears with `manage.py collectstatic` (or a test-storage override). Logged so it is not
   mistaken for a regression.
4. **TIME_STOP behavior on slow days** — flat-drift small losses (#28 −14.00) persist until the owner
   tunes the 45-min / 3%-floor policy (§5).

---

## 10. FINAL STATUS

### **PARTIALLY_FIXED**

| Item | Status |
|---|---|
| Defect 1 — `paper_trade_signal` max_open | **FIXED_AND_VALIDATED** |
| Defect 1 — `quick_execute` max_open | **BLOCKED_NEEDS_DECISION** (is a manual one-click exempt or must respect the slot cap?) |
| Defect 2 — EOD LOSS note | **FIXED_AND_VALIDATED** |
| Defect 3 — SENSEX post-close freeze policy | **BLOCKED_NEEDS_DECISION** (no existing producer-side freeze policy; threshold invention prohibited) |
| NEWS_IMPACT | Deferred owner decision — unchanged |
| TIME_STOP | Deferred owner decision — unchanged |

6 new regression tests pass; 44 existing tests across 7 relevant suites pass;
`py_compile` and `manage.py check` clean; zero broker/AI/network/live-market interactions. The 42
`test_signal_log_contract.py` failures are a pre-existing staticfiles environment issue, not a
regression.

**Next actions for the owner (decisions only):**
1. Rule on `quick_execute` max_open exemption, then the gate can be added with matching tests.
2. Choose the post-close PredictionSnapshot freeze policy (suppress / label / reuse-last-live).
3. Optional: `manage.py collectstatic` to clear the environmental test failures.
