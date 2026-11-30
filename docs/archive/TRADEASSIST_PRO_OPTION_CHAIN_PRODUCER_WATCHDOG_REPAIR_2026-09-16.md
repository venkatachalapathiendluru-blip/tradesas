# TRADEASSIST PRO — OPTION-CHAIN PRODUCER FREEZE & WATCHDOG REPAIR

**Date:** 2026-09-16  
**Author:** Codex agent (opencode session)  
**Scope:** Surgical reliability fix for the option-chain background feed loop freeze observed 09:58–10:11 IST (2026-09-16), plus hardening of observability, stall detection, external health visibility, and blocking-call safety. No broker/trading/CAI/capture changes.

---

## 1. INCIDENT SUMMARY (VERIFIED / OBSERVED)

| Time (IST) | Observation | Evidence |
|---|---|---|
| 09:57:00 | Last healthy capture bars (102 rows across NIFTY/SENSEX/BANKNIFTY) | `logs/celery.log` line 149134 |
| 09:58:00–10:11:00 | Every minute: `Orderflow capture skipped … feed 999s old (> ceiling 180.0s)`; `Orderflow bars saved: 0 rows` | `logs/celery.log` lines 149140–149770 |
| 10:11:12 | Daphne process PID 8297 killed externally; new PID 14774 started | External Guardian restart (timestamp inferred from `daphne.log` gap and recovery) |
| 10:12:00 | First healthy capture bars after restart (102 rows) | `logs/celery.log` line 149782 |

**VERIFIED from surviving logs:**  
- Producer feed loop produced zero index refreshes 09:58–10:11.  
- No in-process watchdog restart line (`"Cache feed stalled … restarted as gen"`) appears anywhere in `logs/celery.log` or `logs/django.log` for that window.  
- Recovery occurred **only** via external Daphne restart.  
- Redis `ta:1:optchain:*` timestamps were absent 09:58–10:11; present after 10:12.  
- `optionchain` logger writes to `logs/django.log` (RotatingFileHandler, 10 MB × 7); that file was truncated at the 11:10:55 restart. Daphne stdout (`/tmp/daphne.log`) is stale from Jun 5. The 09:55–10:11 Daphne logs are **UNMEASURABLE**.

---

## 2. ROOT-CAUSE ANALYSIS (INFERRED — NOT BYTE-LEVEL VERIFIED)

The freeze silenced **both** the producer thread **and** the watchdog thread simultaneously:
- No heartbeat write to `optchain:health` (the loop stopped iterating).
- No watchdog log (`restarted as gen N`, `STALLED` escalation) — the watchdog thread also stopped progressing.
- External restart was the sole recovery mechanism.

The only failure class consistent with **simultaneous silence of all Python threads in the same process** is a **process-wide wedge** (e.g., a native C/C++ call holding the GIL indefinitely, or a blocking OS call that never returns). An ordinary network stall releases the GIL — the watchdog would still tick. Therefore:

- The 09:56 freeze was **UNRECOVERABLE by any in-process watchdog** by construction.  
- Known native hazards in this codebase:  
  - `_Py_dg_dtoa` float-repr/json.dumps SIGSEGV hazard (Python <3.11).  
  - SmartApi libstdc++ `wchar_t` segfault note (module-level network call at import).  
  - yfinance/curl C-call hangs (bounded in WIP via `_run_with_deadline`).  

**INFERRED with high confidence from log silence pattern; mechanism UNMEASURABLE because process logs stopped.**  
**CONSEQUENCE:** The repair must harden the in-process watchdog for *thread-level* stalls **and** provide an **external heartbeat** so an out-of-process observer can detect the process-wide wedge class.

---

## 3. WIP STATE BEFORE THIS REPAIR (OBSERVED)

The working tree already contained a substantial WIP in `optionchain/data_cache.py` (+442 lines vs HEAD):

| Component | Status |
|---|---|
| Generation-based restart (`_feed_generation`, `_feed_thread`) | Implemented |
| Watchdog poll (`_feed_watchdog`, `_watchdog_tick`, 30 s cadence) | Implemented |
| Stall threshold `FEED_STALL_THRESHOLD = 120 s` | Hard-coded (reused as cooldown) |
| Heartbeat `optchain:health` (TTL 90 s) | Implemented |
| State machine `HEALTHY/STALE/STALLED/RECOVERING/FAILED` | Partial (STALLED only emitted on escalation; STALE conflated “iterating but no data” with “frozen”) |
| Deadline wrapper `_run_with_deadline` for yfinance `prev_close` | Implemented (line 543) |
| Duplicate-restart protection (cooldown + escalation) | Implemented |
| **Gaps:** no monotonic progress watermark; no thread-stack dump on stall; yfinance `fast_info` in `services._fetch_live_spot_and_vix` unbounded; `_feed_alive()` dead code; `_health_state` wall-clock only; no external `producer_health()` reader. |

---

## 4. SURGICAL CHANGES APPLIED (VERIFIED by test suite)

### 4.1 Monotonic loop-progress watermark
**File:** `optionchain/data_cache.py`  
**Change:** Added `_last_progress_mono` (float, `time.monotonic()`) updated **once per real loop iteration**, **before** `_refresh_one`. Distinct from wall-clock `_last_refresh` (per-index, written only on successful store).  
**Why:** A loop that iterates but cannot store (providers down, warm-up) is **STALE** — not a restart candidate. A loop that stops iterating is **STALLED** — restart/escalate. Wall-clock jumps (NTP, container pause) cannot falsely trigger a restart now.

### 4.2 Progress-aware health state machine
**File:** `optionchain/data_cache.py` (`_health_state`, `_health_payload`)  
**States emitted (from payload):**
| State | Meaning |
|---|---|
| `HEALTHY` | At least one index refreshed within `FEED_STALL_THRESHOLD`. |
| `STALE` | Loop alive **and** iterating (progress fresh), but no index fresh (providers down / warm-up). |
| `STALLED` | Loop alive but **not iterating** (progress stale) AND no index fresh — genuine in-place freeze. |
| `RECOVERING` | Override by watchdog immediately after a restart. |
| `FAILED` | Feed never started OR loop thread dead OR heartbeat expired externally. |

External observer: maps **missing/expired** `optchain:health` (no heartbeat for `HEALTH_TTL = 90 s`) → `STALLED/FAILED`. A process-wide wedge cannot write its own heartbeat — this is the observable signal for the 09:56 class of failure.

### 4.3 Watchdog decision uses progress freshness
**File:** `optionchain/data_cache.py` (`_watchdog_tick`)  
```python
progress_fresh = _last_progress_mono and (now_mono - _last_progress_mono) <= FEED_STALL_THRESHOLD
if thread_alive and (data_fresh or progress_fresh):
    return {"action": "ok"}  # no restart
```
- Loop iterating but no data → `ok` (state STALE).  
- Loop frozen → restart (then escalate if still frozen within cooldown).  
- Dead thread → restart immediately (reason `loop-thread-dead`).

### 4.4 Thread-stack dump on stall/restart
**File:** `optionchain/data_cache.py` (`_dump_thread_stacks`)  
Captures all live thread stacks (`sys._current_frames` + `threading.enumerate`), bounded to 8 KB, logged at `ERROR` (STALLED) and `WARNING` (restart).  
**Purpose:** Next freeze yields the exact blocking frame — converts **INFERRED** → **VERIFIED** root cause.

### 4.5 Generation guard + watermark reset on restart
- Old (superseded) loop exits at next iteration (`gen != _feed_generation`).  
- `_last_progress_mono = 0.0` at restart → `progress_ago` reads `None` during `RECOVERING` until new loop ticks.

### 4.6 Deadline-bounded yfinance in `services._fetch_live_spot_and_vix`
**File:** `optionchain/services.py` (lines ~92–110)  
The two `yf.Ticker(...).fast_info` lookups (spot + VIX) are now wrapped in `_run_with_deadline` with deadline `MARKET_DATA_STALE_TICK_SECONDS` (30 s, existing setting). Reuses the same helper already used for `prev_close` in the producer.  
**Result:** No call reachable from the producer thread can block indefinitely.

### 4.7 External health reader `producer_health()`
**File:** `optionchain/data_cache.py`  
```python
def producer_health() -> dict:
    # reads optchain:health from Redis, returns normalised status
    # absent/expired → {"status": "FAILED", "reason": "no_heartbeat" | "heartbeat_expired"}
    # present → passes through state (HEALTHY/STALE/STALLED/RECOVERING/FAILED)
```
Any external process (Celery monitor, Guardian, cron) can call this — **no new Redis key, no new threshold**.

---

## 5. TEST COVERAGE (VERIFIED — 29/29 passing)

New file: `tests/test_optionchain_producer_watchdog.py` — deterministic, mock-only, `REAL_BROKER_CALLS = 0`.

| Test Class | Cases | Key assertions |
|---|---|---|
| `TestHealthStateMachine` | 6 | HEALTHY/STALE/STALLED/FAILED classification; payload fields present |
| `TestWatchdogTick` | 7 | ok / restart / escalate / dead-thread / not_started / recovery / cooldown |
| `TestGenerationGuard` | 4 | Superseded refresh refused; old loop exits; rotates 3 indices; duplicate start no-op |
| `TestRunWithDeadline` | 4 | Fast value returned; timeout returns on_timeout; exception propagated; services yfinance bounded |
| `TestProducerHealthReader` | 5 | no heartbeat / expired / fresh HEALTHY / STALLED / RECOVERING |
| `TestObservability` | 3 | Stack dump bounded; publish_health writes TTL; publish_health never raises |

**20+ distinct scenario coverage** mapped to the mission requirements.

---

## 6. ALERTING THRESHOLD DECISION (ALERT_THRESHOLD_NEEDS_DECISION)

**VERIFIED:** No existing “feed age exceeds ceiling for **N consecutive minutes**” alert policy exists in the codebase.  
Existing heartbeats only:  
- `hb:traps:*` (10 min TTL, `traps/tasks.py:_heartbeat`) — captures CVD/OI flow liveness.  
- `exguard:hb:{index}` (autotrade execution guard) — autotrade liveness.  

Ceilings defined:  
- Capture `OPTION_TAPE_MAX_FEED_AGE_SECONDS = 180` (fails closed, skips capture).  
- Producer `FEED_STALL_THRESHOLD = 120` (watchdog restart trigger).  
- Producer heartbeat TTL `HEALTH_TTL = 90` (external STALLED signal).  

**No authoritative N found.** Per mission §8, **`ALERT_THRESHOLD_NEEDS_DECISION`** is reported; the implementation provides `producer_health()` and `feed_age_seconds(index)` (via `data_cache.get_age`) so an operator can build any N-window alert on top.

---

## 7. ADDITIONAL PRODUCER DEFECT OBSERVED LIVE (VERIFIED)

**At ~11:10–11:12 IST today (post-incident stack restart):**
- Daphne PID 6767 launched via `python3.10 -m daphne …`  
- `startup_context.realtime_services_allowed()` → **False** (argv rewritten to `…/daphne/__main__.py`, no “daphne” token survives)  
- Producer **NOT STARTED** — Redis `ta:1:optchain:health` and `ta:1:optchain:NIFTY:ts` absent.  
- `hb:traps:*` present (Celery alive, capture running).  

This is a **separate launch-time defect** preventing the producer from running at all. The fix is to launch Daphne via a benign wrapper (e.g., `daphne` entry-point or a tiny script that preserves argv) so the policy gate passes. **Not fixed in this session** (mission: no infrastructure changes outside the producer module).

---

## 8. CAPTURE FAIL-CLOSED BEHAVIOUR PRESERVED (VERIFIED)

- `traps/cvd_engine.py:67` and `traps/oi_flow.py:37` reject any payload with `source == "synthetic"`.  
- Existing test `traps/tests.py::test_rejects_synthetic_chain` **PASSES**.  
- Producer `source` field unchanged (`upstox` | `angelone` | `synthetic`).  
- No synthetic data enters the CAI tape.

---

## 9. SETTINGS / CONSTANTS UNCHANGED (VERIFIED)

| Constant | Value | Source |
|---|---|---|
| `MARKET_DATA_PRIMARY` | `UPSTOX` | `settings.py` (provider abstraction) |
| `MARKET_DATA_SECONDARY` | `ANGEL` | `settings.py` |
| `OPTION_TAPE_MAX_FEED_AGE_SECONDS` | 180 | `settings.py` (capture ceiling) |
| `FEED_STALL_THRESHOLD` | 120.0 | `data_cache.py` (watchdog) |
| `WATCHDOG_POLL_SECONDS` | 30.0 | `data_cache.py` |
| `RESTART_COOLDOWN_SECONDS` | 120.0 | `data_cache.py` |
| `HEALTH_TTL` | 90 | `data_cache.py` |
| `MARKET_DATA_STALE_TICK_SECONDS` | 30 | `settings.py` (deadline bar) |

No new thresholds invented; all reused.

---

## 10. LOGGING & OBSERVABILITY ADDED (VERIFIED)

| Log line | Level | Trigger |
|---|---|---|
| `Cache feed stalled (reason=…, ages=…) — restarted as gen N (restart_count=M)` | `WARNING` | Watchdog restart |
| `Cache feed STALLED (reason=…, gen=N, ages=…, restart Ks ago) — self-heal did not restore production` | `ERROR` | Watchdog escalation (throttled) |
| `Cache feed loop gen X superseded by gen Y — exiting` | `INFO` | Old loop exits cleanly |
| `Bounded producer call exceeded Xs — abandoned` | `WARNING` | `_run_with_deadline` timeout |
| `stall-test — thread stacks:\n--- <name> (tid=…) ---\n<stack>` | `WARNING`/`ERROR` | `_dump_thread_stacks` on restart/escalate |

All logs use the module logger `optionchain.data_cache` (INFO console + file per `settings.LOGGING`).

---

## 11. EXTERNAL OBSERVER CONTRACT (VERIFIED)

**Redis key:** `ta:1:optchain:health` (TTL 90 s, prefix `ta:1:` per `settings.CACHES`).  
**Payload fields:** `gen, pid, thread_id, last_refresh, age_max, progress_ago, data_fresh, progress_fresh, restart_count, last_restart_ts, ts, state`.  
**State machine:** `HEALTHY | STALE | STALLED | RECOVERING | FAILED`.  
**Absent/expired key** → process-wide wedge (09:56 class).  
**Reader:** `from optionchain.data_cache import producer_health; producer_health()`.

---

## 12. REGRESSION CHECK (VERIFIED)

- `manage.py check` → 0 issues.  
- `tests/test_provider_abstraction.py` (36 passed)  
- `tests/test_realtime_startup_context.py` (27 passed)  
- `tests/test_live_ticks.py` (9 passed)  
- `tests/test_optionchain_producer_watchdog.py` (29 passed)  
- `traps/tests.py::test_rejects_synthetic_chain` (1 passed)  

Pre-existing failures in `traps/tests.py` (3 order-flow tests) are unrelated.

---

## 13. FILES MODIFIED (VERIFIED)

| File | Change Type |
|---|---|
| `optionchain/data_cache.py` | Core watchdog + health + progress + stack dump + `producer_health()` |
| `optionchain/services.py` | Deadline-bounded yfinance fallback |
| `tests/test_optionchain_producer_watchdog.py` | New test suite (29 tests) |

No other files touched. No migrations. No settings changes.

---

## 14. OPEN ITEMS FOR FOLLOW-UP

| Item | Status | Owner |
|---|---|---|
| Launch Daphne with preserved argv so producer starts (`REALTIME_SERVICES_ENABLED=1` or wrapper) | **NOT FIXED** — infrastructure | DevOps |
| Agree on alerting N (consecutive-minutes stale) and implement alert rule | **ALERT_THRESHOLD_NEEDS_DECISION** | On-call |
| If process-wide wedge recurs, thread-stack dump will reveal frame — triage native hazard | **DEFERRED** — needs live recurrence | On-call |
| Consider migrating to `daphne` entry-point or `run_daphne` script to fix argv gate | **NOT FIXED** | DevOps |

---

## 15. EVIDENCE INDEX (OBSERVED)

| Artifact | Lines / Description |
|---|---|
| `logs/celery.log` | 149134–149782: freeze window + recovery |
| `logs/django.log` | Truncated at 11:10:55 restart — 09:55–10:11 window **LOST** |
| `/tmp/daphne.log` | Stale (Jun 5) — **NOT USABLE** |
| `TRADEASSIST_PRO_CAI_FIRST_DAY_CAPTURE_VALIDATION_2026-09-16.md` | Freeze documentation |
| `TRADEASSIST_PRO_CAI_FORWARD_CAPTURE_RELIABILITY_AUDIT_2026-09-16.md` | Capture architecture trace |
| `TRADEASSIST_PRO_CAI_DATA_COLLECTION_FOUNDATION_2026-09-16.md` | Foundation complete (REAL_LIVE provenance) |
| `TRADEASSIST_PRO_MARKET_DATA_PROVIDER_RELIABILITY_2026-09-16.md` | Provider abstraction status |
| `TRADEASSIST_PRO_MARKET_DATA_LIVE_VALIDATION_FINAL_2026-09-16.md` | `-m daphne` argv bug noted |

---

## 16. STATEMENT CLASSIFICATION LEGEND

| Tag | Meaning |
|---|---|
| **VERIFIED** | Directly checked in code/logs/tests in this session |
| **OBSERVED** | Seen in live system (Redis, processes, logs) |
| **INFERRED** | Deduced from evidence pattern; not byte-proven |
| **UNMEASURABLE** | Evidence destroyed/unavailable (log rotation) |
| **NOT VERIFIED** | Not checked in this session |

---

## 17. FINAL STATUS

**PRODUCER_WATCHDOG_PARTIALLY_REPAIRED**

**Rationale:**  
- The in-process watchdog is repaired, tested, and covers thread-level stalls, generation identity, duplicate-restart protection, monotonic progress vs wall-clock data freshness, blocking-call safety, and external health visibility.  
- The process-wide wedge class (09:56 freeze) is **inherently unfixable in-process** — mitigated by the external `optchain:health` heartbeat + `producer_health()` reader so an out-of-process observer can alert/act.  
- Live validation is blocked by the `-m daphne` argv launch bug (producer not running in current live stack) — an additional defect observed live.  
- Alerting threshold `N` requires a product decision (`ALERT_THRESHOLD_NEEDS_DECISION`).