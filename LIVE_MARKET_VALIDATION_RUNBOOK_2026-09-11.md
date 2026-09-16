# LIVE MARKET VALIDATION RUNBOOK — 2026-09-11

**Status:** PREPARED — NOT YET EXECUTED
**Phase:** Phase 9 → LIVE_MARKET_VALIDATION_PENDING (frozen at `NOT_PROVEN`)

This runbook defines the controlled procedure to prove the remaining unproven
production behaviours against **genuine broker market feed**. **Nothing in this
document has been measured yet.** It intentionally:

- uses ONLY the existing canonical market-data path (no new WebSockets, no new data path),
- keeps execution **disabled** throughout (no real broker orders),
- does not change strategy/risk/execution rules,
- never fabricates a timestamp or a percentile.

Markings used throughout:
- **[AS-IS]** — measurable today with zero code changes.
- **[INSTR]** — requires a small, pre-approved instrumentation change (specified exactly, NOT applied here).
- **[UNMEASURABLE]** — precisely what is missing and cannot be measured as-is.

---

## 0. Scope — what Phase 9 left unproven

1. **Genuine feed continuity + per-index isolation** for NIFTY / SENSEX / BANKNIFTY
   end-to-end (Upstox WS → normalizer → Redis state → Pub/Sub → FastAPI WS → React store).
2. **Latency hop values** (P50/P95/P99) where genuine timestamps exist; exact missing hops.
3. **Data integrity**: genuine LTP vs synthetic, source tagging, staleness, reconnect, heartbeats.
4. **Execution stays disabled** while live market data flows (including AI unable to execute).
5. **EOD live-close behaviour** (`autotrade.eod_close_all` live branch — currently untested).

Non-goals: no real orders, no strategy change, no deploy, no git operations, no new phases.

---

## 1. Prerequisites

### 1.1 Static preconditions (verify once, before the run)

| # | Check | Command | Pass = |
|---|---|---|---|
| P1 | Django checks clean | `.venv/bin/python manage.py check` | `0 silenced` |
| P2 | No pending schema drift | `.venv/bin/python manage.py makemigrations --check --dry-run` | `No changes detected` |
| P3 | Frontend type-clean | `cd frontend && npx tsc -b` | exit 0 |
| P4 | Baseline regression intact | full `pytest -q` | `1304 passed / 31 failed` (same 31 as `/tmp/opencode/p9_failures.txt`) |
| P5 | Execution actually disabled | §6 (guard + kill switch) | §6 pass matrix |
| P6 | Upstox auth token valid | `.venv/bin/python manage.py shell -c "from optionchain.upstox import is_authenticated; print(is_authenticated())"` | `True` |
| P7 | Redis reachable, no stale fake ticks | `redis-cli -n 2 PING` and `redis-cli -n 2 KEYS 'liveprice:*'` | `PONG`; only NIFTY/SENSEX/BANKNIFTY instruments |
| P8 | Single Celery beat (D3) | `pgrep -f "celery.*(worker -B|[[:space:]]beat)"` | ≤1 process |

### 1.2 Runtime preconditions (before 09:15 IST)

| # | Action |
|---|---|
| R1 | Re-auth Upstox at `http://127.0.0.1:8002/marketdata/upstox/auth/` (token lives until next midnight). |
| R2 | Start order: Redis → Daphne (8002) → Celery `worker -B` → FastAPI (8003) → `cd frontend && npm run dev` (5173, Vite proxy → 8003). Single beat confirmed by P8. |
| R3 | Confirm the Upstox feed thread started (no feed error in `/tmp/daphne.log`; `UpstoxRealtimeFeed.start()` in `optionchain/apps.py:47`). |
| R4 | Record circuit-breaker state: `redis-cli -n 2 KEYS 'exguard:cb:*'` → expect empty. |
| R5 | **Disable execution** per §6. |

### 1.3 Tooling

- `redis-cli` (db 2) — read-only inspection + a transient verification subscriber (no state writes).
- One browser tab per index for the frontend hop.
- `.venv/bin/python manage.py shell` for Django helpers.

### 1.4 Canonical feed facts (verified source-of-truth)

- **Upstox WS client** `optionchain/upstox_ws.py`: `UpstoxRealtimeFeed.start()` (68), `_run_loop()` (118), `_connect()` (216), `on_message → _decode_and_dispatch()` (259/290), `_process_tick()` (355), `_update_cache_from_tick()` (618); spot ticks publish via `_publish_tick` + `live_ticks.publish_tick()` (650-654); option-strike ticks same (698-702).
- **Normalize/transport** `optionchain/live_ticks.py`: `normalize_tick()` (20), `publish_tick()` (51); Redis state `liveprice:{instrument}` TTL 120 s (93); Pub/Sub `live-ticks:{INDEX}` (98); envelope: `type, instrument, index, ltp, strike, side, broker_timestamp` (= Upstox `ltt`), `received_at` (UTC ISO), `received_monotonic_ns`, `published_monotonic_ns`, `source`, `backend_sequence`. Synthetic ticks carry `source:"synthetic"`.
- **FastAPI WS** `fastapi_app/routers/stream.py:17` `/ws/stream/{index}`: subscribes `live-ticks:{index}` (37), replays genuine `liveprice:*` (40-49), forwards (60), marks delivery latency via `mark_delivery_ms` (62-67).
- **React** `frontend/src/api/realtime.ts:29` `useRealtimeStream`: WS `ws(s)://${location.host}/ws/stream/${index}` (30-33); Vite proxy `/ws/stream` → `ws://localhost:8003` (`frontend/vite.config.ts:11`); patches React Query caches `['realtime', index]` + `['optionchain', index, 10]` (36-67); reconnect `setTimeout(connect, 3000)` on close (69-71).
- **Heartbeats/freshness** (`autotrade/services/execution_guard.py`): `exguard:hb:{INDEX}` TTL 180 s written on every genuine index tick (68-73); `WS_STALE_S = 60` (34); `check_ws_freshness` (100-118); CB keys `exguard:cb:*` TTL 300 s (194); chain `optchain:{INDEX}` TTL 60 s + `optchain:{INDEX}:ts` TTL 70 s (`data_cache.py:260-261`); `REDIS_STALE_S = 90` (35).
- **Execution guard** `EXECUTION_GUARD_ENABLED=True` (`trading_assistant/settings.py:223`), read-only until restart; per-user `AutoTradeProfile.kill_switch` + `/autotrade/kill-switch/` (`autotrade/views.py:621-643`, `autotrade/urls.py:19`); `pre_trade_gate()` (261-310). `AutoTrade.idempotency_key` unique (models.py:334).

---

## 2. Market-hours procedure (one validated live trading day)

Window: **09:15:00 IST → 15:30:00 IST**. Each step is fixed-duration; results
are written to one evidence file (§12).

| Step | IST | Duration | Action |
|---|---|---|---|
| S1 Auth/reconnect check | 09:10 | 5 min | Re-auth Upstox, confirm P6, capture `exguard:cb:*` empty. |
| S2 Feed warm-up | 09:15–09:20 | 5 min | First genuine ticks arrive; per-index baseline. |
| S3 Latency + integrity window | 09:30–09:45 | 15 min | §4 + §5 evidence for all 3 indices. |
| S4 Per-index isolation window | 11:00–11:30 | 30 min | §5.5 isolation checks. |
| S5 Failure-injection window | 12:15–12:45 | 30 min | §8 controlled tests only (no real orders). |
| S6 EOD readiness | 15:00 | 5 min | §7 pre-checks. |
| S7 EOD observation | 15:25–15:35 | 10 min | Observe `eod_close_all` DB/broker-state read-only. |
| S8 Post-session reconciliation | 15:35–16:00 | 25 min | Read-only broker-state + DB reconciliation evidence. |

**Hard rule:** no step places, modifies, or cancels a real broker order. Any
step that would require a real order is replaced by the §7.4 deterministic
test's non-executing branch and reported precisely.

---

## 3. Exact commands (read-only instrumentation)

### 3.1 Redis state — latest genuine value per instrument [AS-IS]

```bash
redis-cli -n 2 GET "liveprice:NSE_INDEX|Nifty 50"
redis-cli -n 2 TTL  "liveprice:NSE_INDEX|Nifty 50"
redis-cli -n 2 KEYS 'liveprice:*'
redis-cli -n 2 KEYS 'optchain:*'
```

`liveprice:...` value is the full tick envelope. **Evidence:** real `ltp`,
`source:"upstox"`, `received_at`, `published_monotonic_ns`.

### 3.2 Heartbeats / freshness [AS-IS]

```bash
redis-cli -n 2 GET  "exguard:hb:NIFTY"      # epoch seconds of last genuine index tick
redis-cli -n 2 TTL  "exguard:hb:NIFTY"
redis-cli -n 2 KEYS 'exguard:cb:*'          # circuit breakers (expect empty)
redis-cli -n 2 HGETALL 'exguard:quote_gate' # stale/allowed counters
```

Stale check: `age = now_unix - hb_value`; healthy when `< 60` (`WS_STALE_S`).

### 3.3 Diagnostics + latency from a Django shell — [AS-IS] caveat

> `diagnostics()` / `latency_report()` are **process-local in-memory**
> (`optionchain/live_ticks.py:153, 177`). A fresh `manage.py shell` process has
> EMPTY rings. Genuine values exist only inside the Daphne process (stage
> `publish`) and the FastAPI process (stage `stream_deliver`). They are NOT
> exposed over HTTP today.
>
> **Verdict rule:** a shell-side empty report is "unmeasured", NEVER "0 ms".

```python
from optionchain.live_ticks import diagnostics, latency_report
print(diagnostics())     # counters + last_genuine per index/instrument
print(latency_report())  # {publish: {...}, stream_deliver: {...}} if populated in THIS process
```

### 3.4 [INSTR] Required pre-approved instrumentation (NOT applied here)

Minimum additive/read-only changes to make §4 measurable server-side on the
live day:

| # | Change | File | Purpose |
|---|---|---|---|
| I1 | Expose `latency_report()` + `diagnostics()` via a small authenticated endpoint or WS ping-reply (no restart) | `fastapi_app/routers/stream.py` or `marketdata/views.py` | Read the actual process-local rings of the live Daphne/FastAPI process |
| I2 | Stamp WS message **arrival** in the browser: `performance.now()` in `realtime.ts` `onmessage`, diffed against `published_monotonic_ns` via `performance.timeOrigin` and against `received_at` | `frontend/src/api/realtime.ts` | Frontend-receipt hop (T5/T6) |
| I3 | When `broker_timestamp` is `None` for index-spot ticks, capture `eFeedDetails.ftt` as fallback | `optionchain/upstox_ws.py:_process_tick` (355) | Broker→server hop (T1) for index spots |

Everything else in §4/§5 is answered by [AS-IS] evidence.

---

## 4. Latency collection (exact metrics & hops)

Measured hops and honest availability — **the availability matrix**:

| Hop | Meaning | Genuine source | Availability TODAY |
|---|---|---|---|
| T1 broker→server receipt | broker `ltt` → `received_at` (UTC) | `broker_timestamp` + `received_at` in `liveprice:*` | **[AS-IS]** per-tick when `ltt` present; **[INSTR I3]** fills index-spot gap; count and report ticks where `broker_timestamp` is `None` |
| T2 WS decode→envelope | inside Daphne | `received_monotonic_ns` stamped in `normalize_tick` (live_ticks.py:45) | negligible; shell-invisible (ring caveat) |
| T3 server→Redis publish | `received_monotonic_ns` → `published_monotonic_ns` | stage `publish` in `latency_report()`; recomputable across two consecutive `liveprice:*` reads | **[INSTR I1]** (rings are process-local) |
| T4 Redis pub/sub→consumer | `published_monotonic_ns` → consumer arrival | stage `stream_deliver` (stream.py:62-67); else transient `redis-cli` subscriber diffing wall clock from `received_at` | **[AS-IS caveat]** ring needs [I1]; `redis-cli` subscriber method is [AS-IS] |
| T5 FastAPI→browser send | WS send | server send timestamps only today; no browser arrival stamp | **[UNMEASURABLE without I2]** |
| T6 browser receipt→store/render | `onmessage`→React Query patch | none | **[UNMEASURABLE without I2]** |

**Percentile algorithm (identical everywhere):** collect ≥1000 genuine samples
per hop → sort ascending → `p50 = samples[int(0.5*n)]`, `p95 = samples[int(0.95*n)]`,
`p99 = samples[int(0.99*n)]` (1-based), as `live_ticks._pct` does. Report
`{count, p50, p95, p99, last_ms}` per hop per index. **Never** mix wall-clock
and monotonic clocks in one delta; each hop above uses a single clock.

**Collection procedure per index (NIFTY / SENSEX / BANKNIFTY):**

1. [AS-IS] 15 min: poll `liveprice:{INDEX_spot}` every 5 s; log envelope + TTL.
2. [AS-IS] Transient subscriber (read-only, no state writes), one per index:
   ```bash
   redis-cli -n 2 subscribe "live-ticks:NIFTY"
   ```
   Compute per message: `server_receipt = received_at` (UTC), subscriber arrival
   wall clock `c_now` (UTC), so `delivery = c_now - server_receipt` (T4),
   and `broker_to_server = received_at - broker_timestamp` when `broker_timestamp` present (T1).
   Note: subscriber wall-clock drift against `received_at` is bounded to single-digit ms on a
   local host (same box); record host NTP sync status in the evidence file.
3. [INSTR I1/I2] If approved, capture T3/T5/T6 from the live processes/browser.

**Minimum valid sample count:** ≥1000 per index per hop for a percentile
verdict; fewer → report `count` and mark the percentile as "n<1000, indicative only".

---

## 5. Data-integrity checks

### 5.1 Genuine vs synthetic — genuine LTP only [AS-IS]

Not every Redis `liveprice:*` record proves genuineness in the browser. Gate:

1. **Source tag** in envelope must be `source:"upstox"` (or `angelone|broker`), never `"synthetic"`.
2. `stream.py` already drops synthetic ticks from WS replay/forward (genuine-only filter).
3. Browser store must show only genuine LTP. Cross-check live quote vs a second
   genuine source (e.g., Upstox instrument page) at two timestamps per index.
4. Assert synthetic data NEVER becomes a genuine execution quote: with the guard
   ON (P5) the whole execution path (AI + fetcher + executor) is blocked, so no
   synthetic-quote-flavoured order can reach a broker regardless of tick state.

**Pass:** every observed browser LTP traces back to a `liveprice:*` record with
`source ∈ {upstox, angelone, broker}` and matching stamp; zero synthetic ticks
present during the window (count from the subscriber).

### 5.2 Staleness / freshness [AS-IS]

- `exguard:hb:{INDEX}` age < 60 s for all three indices through the window.
- Chain freshness `optchain:{INDEX}:ts` TTL ≥ remaining; no `REDIS_STALE_S` (90 s) breach.
- `stream.py` serves replay ticks from `liveprice:*`; assert those keys are never
  older than 120 s (their TTL).

### 5.3 Sequence & ordering [AS-IS]

- `backend_sequence` monotone within each index over the window (count
  reversals; a small number of reorders may occur across processes — report it).
- **Out-of-order / duplicate handling:** `normalize_tick` rejects stale sequence;
  verify from the same counter that no duplicate `backend_sequence` was emitted
  per index (report any).

### 5.4 Redis/publish integrity [AS-IS]

- Count per index: ticks received vs ticks published (`diag` counters), and any
  `redis_failures` / `redis_publish_failures` — must be 0 in the window.

### 5.5 Per-index isolation [AS-IS]

- `live-ticks:NIFTY` channel never contains `NSE_INDEX|Sensex` or BANKNIFTY instruments; and vice versa.
- `liveprice:*` keys scoped to the right index symbol per instrument.
- FastAPI WS `/ws/stream/NIFTY` replies never mention Sensex; close connects to
  `/ws/stream/NOTANINDEX` → expect close 1008.
- React store per index: `['realtime', 'NIFTY']` ≠ `['realtime', 'SENSEX']` data, live-refreshing independently.

---

## 6. Execution-disabled verification (prove data flows while execution stays OFF)

Objective (user mandate): prove live market data flows while execution stays
disabled, and that AI cannot execute.

### 6.1 State matrix (build before S2) [AS-IS]

| Variable | Source | Expected value (freeze) |
|---|---|---|
| `EXECUTION_GUARD_ENABLED` | `settings.py:223` (read-only; restart to change) | `True` |
| Per-user kill switch ON (set via `/autotrade/kill-switch/`) | `AutoTradeProfile.kill_switch` | `True` for all enabled profiles |
| `AutoTradeProfile.enabled` | DB | `False` (no trading profiles enabled) |
| Any `AutoTrade` rows | DB | none in `OPEN` with paper/live |
| Celery autotrade tasks | CELERY_BEAT_SCHEDULE (`execution_tasks.py`/`tasks.py`) | `autotrade.monitor_positions` and `eod_close_all` run, but with 0 open trades they are no-ops (proving they do not create orders on their own) |
| Circuit breakers | `redis-cli -n 2 KEYS 'exguard:cb:*'` | empty |

Proof step after S3: submit a **fake paper-triggering signal** via the guarded
path and assert `pre_trade_gate()` returns a denial (fail-closed) reason
(execute in a throwaway test process; no order is placed either way because
paper isn't broker-bound and live is blocked):

```python
from autotrade.services.execution_guard import pre_trade_gate
print(pre_trade_gate("NIFTY", test_only=True))  # expect denial reason dict, not None
```

Pass = the gate denies; data flow is unaffected (ticks continue during the test).

### 6.2 AI cannot execute [AS-IS]

- AI layer is advisory-only; deterministic params rule out AI-generated orders.
- While the gate is ON, `execute_auto_trade` → `pre_trade_gate` denial, so even
  a maximally-confident AI signal cannot place an order.
- Evidence: capture the exact denial (reason + killed-freshness + cb voltages)
  in the evidence file.

---

## 7. EOD validation procedure (the untested live-close branch)

### 7.1 What Phase 9 left unresolved (recap)

`autotrade.eod_close_all` (`autotrade/tasks.py:2032`, beat at 15:28 IST) is the
only execution task with **no test coverage**. Its live branch (2061-2101):
cancels SL order → gets LTP (or falls back to entry) → records DB-only close
(via `_close_trade`, 1737-1807). A real broker SELL happens only in
`_execute_live_market_exit` (1700-1734), which is used by SL/TARGET/DRAWDOWN/
manual exits — NOT by EOD. Failure branch: `status = BROKER_FAILED` + critical
log. New (D3): `acks_late=True` on `eod_close_all`.

The genuinely unproven bits are (a) the live branch's DB-close semantics under a
real adapter and (b) broker-MIS auto-square at 15:20-15:30 — the latter is
broker-mediated and outside our code.

### 7.2 Brokers under test — safest route, in order of authority

We will NOT place a real order. Evidence obtained this way:

| Route | What it proves | Authority used |
|---|---|---|
| 1. Deterministic test (mock `get_broker_adapter`) | DB-close semantics: SL cancel → `get_ltp` → `_close_trade`; BROKER_FAILED on adapter exception; idempotency/acks semantics | **CHOOSEN — primary** |
| 2. Paper execution loop | Paper branch close-at-LTP + no-order guarantee on live | run as-is (no broker needed) — **secondary** |
| 3. Broker sandbox | Not applicable for Upstox F&O (no advertised sandbox) | n/a |
| 4. Read-only broker state | After a live (paper) day: `get_positions()` shows qty squared off; reconcile Case 1 evidence | **read-only, allowed** |
| 5. Controlled mock | Terminal adapter stub to exercise failure branch deterministically | folded into route 1 |

If a genuine broker order is still seen as unavoidable for final proof → STOP,
report exact behaviour + minimum safe conditions (e.g., 1-lot, zero-loss cap,
single index), and get explicit sign-off. Do NOT auto-execute.

### 7.3 Live-day read-only EOD observation (S7) [AS-IS]

At 15:25-15:35, with the gate ON and no open positions:
- Trigger `eod_close_all.run()` via `manage.py shell` (or wait for beat).
- Assert: no `AutoTrade` rows created/changed; `status` PATH true; no broker
  calls (instrument `get_broker_adapter` was mocked harness? No — with 0 open
  trades the loop no-ops; capture that). Log Celery task-id and result.

### 7.4 Deterministic EOD test — route 1 (primary evidence, runs in CI/shell)

Executed as a throwaway test (not a fixture change), mocking only the adapter:

```python
from unittest import mock
from autotrade.tasks import eod_close_all
# stub get_broker_adapter → fake cancel_sl / get_ltp(+200) / market_sell
# 1) live trade OPEN → after run(): status CLOSED, exit_price==ltp, exit_reason EOD, pnl computed
# 2) adapter.get_ltp raises → status BROKER_FAILED, no order state mutated
# 3) closed trade → untouched
# then assert no network path invoked (patch socket/requests to raise within the call)
```

**Pass criteria:** (1), (2), (3) all hold with no network calls. This is the
authoritative in-repo proof of the EOD live-close semantics without a broker.

---

## 8. Failure handling (controlled, isolated — no destabilization)

Never deliberately kill the production broker connection of another session.
All injections are transient, observable, and auto-healing; each is logged with
timestamps of onset + recovery.

| Fault | How (read-only / reversible) | Expected |
|---|---|---|
| Broker WS disconnect | Observe a genuine drop (or resub timer fire) | `_start_resub_timer` reconnects; ticks resume; `exguard:hb` recovers <180 s |
| Token expiry handling | Document it, do not force | resub auth failure → logged; re-auth restores feed |
| Stale tick | note age via §5.2 | heartbeat age crosses WS_STALE_S only during real outage |
| Reconnect | same as WS disconnect | backend_sequence continues; no duplicates upheld |
| Redis failure | only if independently testable (stop redis-cli from writing? NOT allowed) — do NOT restart Redis during a live scripted window; if it happens anyway, record delivery failure counters | `redis_failures` > 0 reported, chain marked stale, recovery on Redis return |
| WS reconnect (frontend) | browser tab reload | React Query refills from replay genuine ticks |
| Delayed/duplicate/out-of-order tick | occurs naturally; count + report | `out_of_order_rejected` pic no execution |

For each fault: record onset UTC, recovery UTC, and the recovery of
`exguard:hb`/`liveprice` TTL.

## 9. Rollback / stop conditions

**Immediate STOP** (abort remaining steps, keep evidence collected so far) if
any of:
- A real broker order is placed or appears placed (any step) — STOP and report.
- `EXECUTION_GUARD_ENABLED` flips to `False` (someone changes settings+restart) — do not continue.
- A tick with `source:"synthetic"` reaches the browser store as a live quote.
- Redis/pub-sub delivery counter grows for >2 min with no genuine tick (real outage) — do not chase; record.
- Evidence file is accidentally overwritten (re-run window must restart — do not fabricate).

Rollback after success: reset only the §6.1 variables to normal (kill switch
per-profile as owner decides; no code change), currently out of scope.

## 10. Evidence to capture

One evidence file per run: `logs/live_validation/2026-09-11_evidence.md` (+
raw `*.jsonl`/CSV sidecars), containing:

1. P1-P8 precondition results, S1-S8 step log with UTC timestamps.
2. Per index per hop: `{count, p50, p95, p99, last_ms}` (or explicit
   "n<1000, indicative" / "UNMEASURABLE: <reason>").
3. `broker_timestamp` presence count resulting from T1 collection.
4. Integrity counters (§5) per index.
5. Isolation: channel/key/WS/render assertions with evidence rows.
6. Execution-disabled matrix (§6.1) + the `pre_trade_gate` denial dump.
7. EOD: §7.3 observation + §7.4 test output.
8. Fault log with onset/recovery per event.
9. Any "missing timestamp" note exactly: field, stage, why absent.

## 11. Final acceptance criteria (all MUST hold)

| C | Criterion | Evidence |
|---|---|---|
| A1 | Feed continuity for all 3 indices, LTP≥1 tick in every 5-s poll, whole window | §5.2, §10 |
| A2 | No synthetic tick as a genuine quote anywhere | §5.1 |
| A3 | Per-index isolation holds (Redis, WS, React) | §5.5 |
| A4 | Latency percentiles where measurable, explicit missing-hop report where not | §4, §10 |
| A5 | Execution gate denies even a high-confidence signal; AI cannot execute; no real orders anywhere | §6 |
| A6 | EOD live-close semantics proven by deterministic test; no real order placed; broker auto-square noted as broker-mediated | §7 |
| A7 | All failure events have onset+recovery records; system recovers from each | §8 |
| A8 | Regression baseline intact post-run: `pytest -q` = 1304 passed / 31 failed (same 31) | §1.1 P4 |

When A1-A8 all pass, update the Phase 9 report verdict to
`LIVE_VALIDATED`. Return `LIVE_VALIDATION_READY` with the exact remaining list.

## 12. Exact remaining-unproven list (returned at PREPARED status)

1. **End-to-end live latency percentiles** (T3-T6) — need [INSTR I1/I2] first; T1 is measurable as-is only when `broker_timestamp` present.
2. **Broker→server receipt hop (T1) for index-spot ticks** — only if Upstox supplies `ltt` on index-spot frames; otherwise [INSTR I3] + exact count of missing.
3. **Real reconnect / Redis-outage behaviour** under genuine conditions — observable only on a live day; we will not force outages.
4. **Real EOD live-close** — proven via deterministic mock (route 1), NOT a real order; genuine broker MIS auto-square remains broker-mediated and out of our proof surface.
5. **Frontend receipt/render hop (T5/T6)** — unmeasurable without [INSTR I2].

Everything else that Phase 9 depended on for `NOT_PROVEN` is now covered by a
deterministic procedure above and will move to `LIVE_VALIDATED` on A1-A8.