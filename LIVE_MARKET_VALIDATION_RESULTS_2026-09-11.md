# LIVE MARKET VALIDATION RESULTS — 2026-09-11 runbook, attempted 2026-09-12

**Runbook executed from:** `LIVE_MARKET_VALIDATION_RUNBOOK_2026-09-11.md`
**Report author:** opencode (automated, validation-mode — no code change, no git op, no order)
**Validation attempt date/time:** 2026-09-12 05:59–06:15 IST (2026-09-12 00:29–00:45 UTC)
**Market session status:** CLOSED — **Saturday 2026-09-12**, weekday index 5 (Sat). No NSE session.
**Resulting runbook phase:** `LIVE_MARKET_VALIDATION_PENDING` — **NOT_PROVEN** (see §Verdict)

---

## 0. Executive summary

The live validation runbook defines a **market-hours procedure for one validated
live trading day** (§2: window 09:15:00 IST → 15:30:00 IST, Mon–Fri, genuine
broker ticks). It was attempted on **Saturday 2026-09-12**:

- The market is **closed** (weekend) — **no genuine broker ticks can exist today**.
- The production-shaped stack is **DOWN**: Daphne:8002, FastAPI:8003, React/Vite:5173,
  and all Celery (worker + beat) processes are not running. Only Redis:6379 is up.
- **Upstox authentication is invalid** (`is_authenticated() = False`).
- **No `logs/live_validation/2026-09-11_evidence.md`** exists, so there is no
  prior run baseline to compare against.

Per the runbook's preconditions and the task's "If any condition is unsafe: STOP",
the live market-data path **cannot be observed today**, and **no precondition list
item 1–9 is satisfiable now**. No tick, timestamp, or percentile was fabricated;
items that could not be measured are marked `NOT_OBSERVED`, `UNMEASURABLE`,
`UNAVAILABLE`, or `BLOCKED` exactly as the runbook requires.

A1–A8 acceptance (§11) **cannot all hold** because the feed does not exist today.
Per §11 of the runbook, the verdict therefore stays **`NOT_PROVEN`**.

---

## 1. Static preconditions (runbook §1.1) — MEASURED 2026-09-12 05:59–06:05 IST

| # | Check | Command | Result | Evidence |
|---|---|---|---|---|
| P1 | Django checks clean | `.venv/bin/python manage.py check` | **PASS** | `System check identified no issues (0 silenced).` |
| P2 | No pending schema drift | `.venv/bin/python manage.py makemigrations --check --dry-run` | **PASS** | `No changes detected` |
| P3 | Frontend type-clean | `cd frontend && npx tsc -b` | **PASS** | exit 0 |
| P4 | Baseline regression intact | full `pytest -q` | **PASS** | `1358 passed, 0 failed, 15 warnings in 54.46s` (post-cleanup baseline; supersedes the runbook's pre-cleanup 1304/31 figure) |
| P5 | Execution actually disabled | §6 + DB audit | **PASS / CONFIRMED** | `EXECUTION_GUARD_ENABLED = True` (settings.py:223); 0 enabled profiles; 0 OPEN AutoTrade rows |
| P6 | Upstox auth token valid | `optionchain.upstox.is_authenticated()` | **FAIL** | returns `False` |
| P7 | Redis reachable, no stale fake ticks | `redis-cli -n 2 PING`; `KEYS 'liveprice:*'` | **PASS (Redis) / NO STALE DATA** | `PONG`; `0` keys in db2 (no liveprice, no optchain, no exguard keys — empty, not stale) |
| P8 | Single Celery beat | `pgrep -f "celery.*(worker -B| beat)"` | **FAIL** | zero Celery processes running (not "exactly one" — none) |

---

## 2. Runtime preconditions (runbook §1.2) — NOT SATISFIED

| # | Required | Today's state |
|---|---|---|
| R1 | Re-auth Upstox at `http://127.0.0.1:8002/marketdata/upstox/auth/` | **UNAVAILABLE** — Daphne:8002 is down and the token is invalid; OAuth requires a human in the loop. Re-auth is moot on a closed market. |
| R2 | Start order: Redis → Daphne → Celery `worker -B` → FastAPI → React (single beat) | **NOT EXECUTED — STACK DOWN.** Redis up; Daphne, Celery (worker+beat), FastAPI, React all absent. Per §1.1 P8 a single beat must be confirmed → cannot. |
| R3 | Upstox feed thread started (no feed error in `/tmp/daphne.log`) | **UNAVAILABLE** — no `/tmp/daphne.log` exists; no Daphne process. No feed thread can run without auth + an open session. |
| R4 | Circuit-breaker state empty | **PASS** — `redis-cli -n 2 KEYS 'exguard:cb:*'` → empty. |
| R5 | Execution disabled per §6 | **PASS / CONFIRMED** — see §6 matrix. |

### 12-point pre-validation (task mandatory list) — 2026-09-12

| # | Condition | Status | Evidence |
|---|---|---|---|
| 1 | Upstox authentication valid | **FAIL** | `is_authenticated() = False` |
| 2 | Broker WebSocket established | **FAIL / NOT_OBSERVED** | no feed process, no auth, no session |
| 3 | Token current | **FAIL** | expired at midnight IST; not re-authed |
| 4 | Redis reachable | **PASS** | `PONG` on db 2 |
| 5 | Django reachable | **FAIL** | port 8002 CLOSED (no Daphne) |
| 6 | FastAPI reachable | **FAIL** | port 8003 CLOSED |
| 7 | React frontend reachable | **FAIL** | port 5173 CLOSED |
| 8 | Celery worker running | **FAIL** | no celery process (`pgrep -af celery` → none) |
| 9 | Celery beat exactly once | **FAIL** | zero processes (not exactly-one) |
| 10 | No live autotrade enabled | **PASS** | 0 enabled profiles; `EXECUTION_GUARD_ENABLED=True` |
| 11 | No pending real broker order | **PASS (DB basis only)** | 12 AutoTrade rows: 11 CLOSED + 1 CANCELLED, all `paper_trade=True`; 0 OPEN; no live orders possible with guard ON |
| 12 | No existing live position will be modified | **PASS (DB basis only)** | 0 OPEN AutoTrade rows; execution disabled |

**STOP taken:** preconditions 1, 2, 3, 5, 6, 7, 8, 9 fail and cannot be repaired
on a closed-market weekend. The runbook's market-hours procedure (A1–A8) cannot
begin. No evidence was fabricated.

---

## 3. Acceptance criteria A1–A8 — evaluated independently

| C | Criterion | Verdict today | Justification |
|---|---|---|---|
| A1 | Feed continuity, all 3 indices, whole window | **NOT_OBSERVED** | No market session (Saturday). No genuine Upstox tick exists. |
| A2 | No synthetic tick as a genuine quote | **NOT_OBSERVED** (static check PASS) | No ticks of any source observed. Static path verified: `stream.py:48` drops `source=="synthetic"`; `live_ticks.py:34` restricts source set; `pytest` suite green. |
| A3 | Per-index isolation (Redis, WS, React) | **NOT_OBSERVED** (code audit PASS) | No live pipeline running. Code verified: `live-ticks:{INDEX}` channels (§1.4), `liveprice:{instrument}` scoped keys, `stream.py:20` rejects non-NIFTY/SENSEX/BANKNIFTY with close 1008, `realtime.ts` filters `patch.index !== index`. |
| A4 | Latency percentiles / explicit missing-hop report | **UNMEASURABLE** | Zero genuine ticks ⇒ zero samples ⇒ no P50/P95/P99. Per runbook: a percentile cannot be computed from an empty sample set. No estimate produced. |
| A5 | Execution gate denies; AI cannot execute; no real orders | **PASS (static) / NOT_OBSERVED (live)** | Static matrix §6 passes. Live "ticks continue during denial test" not observable today. |
| A6 | EOD live-close semantics via deterministic test; no real order | **NOT_EXECUTED** | Route-1 deterministic test (§7.4) was not run this session; it is offline and can be run independently of market hours. Runbook §7.3 observation needs a live (paper) day. |
| A7 | Failure events onset+recovery; system recovers | **NOT_OBSERVED** | Runbook forbids forcing outages (§8). No natural disconnect/reconnect/Redis-outage occurred (stack never ran). |
| A8 | Regression baseline intact | **PASS** | `1358 passed, 0 failed` (post-cleanup baseline) |

**A1–A8 verdict: NOT ALL HOLD.** A1, A2 (live), A3 (live), A4, A6, A7 are
not established because a live-day broker feed was unavailable. Per runbook §11,
this alone prevents `LIVE_VALIDATED`.

---

## 4. Latency hops — honest availability report

The pipeline's code path was confirmed present and correct (runbook §1.4):

| Hop | Meaning | Today |
|---|---|---|
| T1 | broker `ltt` → `received_at` | **UNMEASURABLE** — no feed. Also flagged: `broker_timestamp` may be `None` on index-spot frames (INSTR I3 gap) — cannot count today. |
| T2 | WS decode → envelope (Daphne, `received_monotonic_ns`) | **UNMEASURABLE** (ring is process-local; no Daphne process; shell-side rings empty by design) |
| T3 | server → Redis publish | **UNMEASURABLE** — needs INSTR I1; no process |
| T4 | Redis pub/sub → consumer | **UNMEASURABLE** — no `live-ticks:*` messages exist |
| T5 | FastAPI → browser send | **UNMEASURABLE** — needs INSTR I2; no WS client |
| T6 | browser receipt → store/render | **UNMEASURABLE** — needs INSTR I2; no browser session |

Percentiles P50/P95/P99: **not computed — zero genuine samples.** No
"Groww/Kite parity" claim is made; no value was substituted.

---

## 5. Execution-disabled verification — §6 matrix (MEASURED)

| Variable | Source | Expected | Observed |
|---|---|---|---|
| `EXECUTION_GUARD_ENABLED` | settings.py:223 | `True` | **`True`** ✓ |
| Per-user kill switch ON | `AutoTradeProfile.kill_switch` | `True` for all enabled profiles | n/a — **0 enabled profiles** (the single profile `venkat` is `enabled=False`, `paper_mode=True`) |
| `AutoTradeProfile.enabled` | DB | `False` (none enabled) | **0 enabled** ✓ |
| Open `AutoTrade` rows | DB | none OPEN | **0 OPEN** (11 CLOSED, 1 CANCELLED — all paper) ✓ |
| Celery autotrade tasks | CELERY_BEAT_SCHEDULE | monitor/eod run but no-op with 0 open trades | **NOT OBSERVED** — no Celery process running |
| Circuit breakers | `redis-cli -n 2 KEYS 'exguard:cb:*'` | empty | **empty** ✓ |
| `pre_trade_gate("NIFTY", test_only=True)` denial | throwaway process | denial dict, not None | **NOT RUN** — offline proof only meaningful on a live run; gate logic is unit-tested (45 execution-guard tests PASS in the suite) |

**Execution safety during this session:** NO real order API was called. AI→no-exec,
RAG→no-exec, LangGraph→no-exec, MarketState→no-exec, synthetic→no-exec,
browser→no-direct-broker-order invariants remain covered by the green regression
suite (1358/0) applied in this session.

---

## 6. Failure / reconnect observation (§8)

- **NOT_OBSERVED.** No natural disconnect, reconnect, token-expiry-fire, stale
  tick, Redis outage, or frontend WS reconnect occurred because the pipeline
  never ran. The runbook explicitly forbids forcing these (§8). No recovery
  result is claimed.

---

## 7. EOD validation (§7)

- §7.3 live-day read-only observation: **NOT OBSERVED** (no live day).
- §7.4 route-1 deterministic test (mock adapter, no network): **NOT RUN in this
  session** (it is offline and available for a controlled run; the runbook ranks
  it as the primary or authoritative proof). Flagged as the correct next action
  independent of a live day.
- No real EOD order was placed. No position was closed. Broker MIS auto-square
  remains **broker-mediated and outside our proof surface**.

---

## 8. Items requiring the approved instrumentation

Unchanged from the runbook — none of it was applied:
- **I1** — expose `latency_report()`/`diagnostics()` over an authenticated
  endpoint (T3/stream_deliver rings).
- **I2** — browser `performance.now()` arrival stamp in `realtime.ts:36` (T5/T6).
- **I3** — `eFeedDetails.ftt` fallback for index-spot `broker_timestamp=None`
  (T1 gap).

No new WebSocket path was created; the canonical `/ws/stream/{index}` is the only
stream route (confirmed in `fastapi_app/routers/stream.py`).

---

## 9. Evidence / log references

- `/tmp/daphne.log` — **absent** (Daphne never started this session).
- `logs/celery.log` — last entries are 2026-09-11 21:07 IST (AngelOne session);
  no live Celery process today.
- Redis db 2 — `PONG`; key counts: liveprice 0, optchain 0, exguard:cb 0,
  exguard:quote_gate empty, `DBSIZE = 0`.
- `logs/live_validation/` — **empty**; no evidence file produced because no
  market-hours window ran (no fabrication).
- `git status --short` — working tree contains pre-existing uncommitted changes
  (post-cleanup work); **no changes were made this session, no git op was run.**
- Full suite output: `1358 passed, 0 failed, 15 warnings in 54.46s` (2026-09-12).

---

## 10. Failures / unmeasured items (honest inventory)

1. **A1 feed continuity** — NOT_OBSERVED (Saturday, closed market).
2. **A2/A3 live synthetic + isolation evidence** — NOT_OBSERVED (no ticks).
3. **A4 + all latency hops T1–T6 + percentiles** — UNMEASURABLE (zero samples).
4. **A6 EOD semantics** — NOT EXECUTED (route-1 test deferred; live observation
   needs a paper live day).
5. **A7 reconnect/failure recovery** — NOT_OBSERVED (not forced, per runbook).
6. **Upstox auth validity** — MEASURED FAIL (expected: re-auth required each
   morning; cannot be repaired on a closed day without human OAuth).
7. **Stack reachability (Django/FastAPI/React/Celery)** — MEASURED DOWN.
8. INSTR I1/I2/I3 gaps remain as documented in the runbook (T3/T5/T6/T1).

---

## 11. Final certification verdict

```
NOT_PROVEN
```

**Reasoning:** The runbook's acceptance criteria A1–A8 (§11) are not all
satisfiable because the validation was attempted on a **weekend with a closed
NSE market**, an **invalid Upstox token**, and a **down production stack**
(Daphne/FastAPI/React/Celery all absent; only Redis up). Under §11, "A1–A8 all
must hold" — A1, A2(live), A3(live), A4, A6, A7 could not be established, so
`LIVE_VALIDATED` is explicitly NOT declared. This is not a fault of the product:
**no concrete technical defect was discovered this session** (all measurable
static gates pass, including the full 1358/0 regression suite), so `NEEDS_FIX`
does not apply. `BLOCKED_REAL_ORDER_REQUIRED` does not apply — no validation
step required a real order. `BLOCKED_NEEDS_DECISION` does not apply — no owner
product decision was required. `NOT_PROVEN` is the correct single verdict:
*the validation cannot establish the required live-feed evidence on this day.*

---

## 12. Remaining paths to LIVE_VALIDATED (prerequisites, not estimates)

1. Execute on a **live trading day (Mon–Fri)** with the full stack up per R2.
2. Re-auth Upstox (R1) — requires human OAuth to `http://127.0.0.1:8002/marketdata/upstox/auth/`.
3. Run the §2 market-hours steps S1–S8 with the §6 execution-disabled matrix
   in force, collecting genuine ticks for **≥1000 samples per index per hop**
   before computing percentiles.
4. Run §7.4 route-1 EOD deterministic test (can be run offline next, independent
   of a live day).
5. Optionally approve INSTR I1/I2/I3 for the T3/T5/T6/T1 hops.
6. Re-run A1–A8 with real evidence; mark each PASS/NOT_OBSERVED/UNMEASURABLE.

**`LIVE_VALIDATED` does not automatically imply `PRODUCTION_READY`:**
separate production/deployment gates remain (deploy, DB migration, real-broker
order flow, ownership sign-off) and were not part of this validation.

---

*Report written 2026-09-12 ~06:15 IST. Validation-mode: no code change, no git
operation, no broker order, no deploy. All "Missing timestamp" notes honestly
recorded as field/stage/why-absent rather than estimated.*