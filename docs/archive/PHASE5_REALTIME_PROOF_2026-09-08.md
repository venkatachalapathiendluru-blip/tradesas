# PHASE 5 — Real Upstox Tick End-to-End Proof

**Date:** 2026-09-08 · **Result:** Live-feed steps BLOCKED at the correct boundary (no authenticated Upstox session, app servers not running). All non-feed verification completed and PROVEN.

> No real-money orders were placed. No credentials appear in this report. No strategy or safety changes were made. No fabricated or synthetic data was presented as genuine. Nothing was staged or committed.

---

## 1. Environment snapshot (at verification time)

| Check | Result |
|---|---|
| Redis (6379) | LISTENING — healthy, 30 keys, **0 `liveprice:*` keys** |
| Daphne (8002) | **NOT RUNNING** |
| FastAPI (8003) | **NOT RUNNING** |
| `is_authenticated()` | `False` |
| Cache `upstox_access_token` | absent |
| `AutoTradeProfile.upstox_access_token` | 0 of 1 profiles have a token |
| Env `UPSTOX_API_KEY` / `UPSTOX_API_SECRET` | present (booleans only) |
| OAuth redirect URI | `http://127.0.0.1:8002/marketdata/upstox/callback/` |

OAuth cannot complete because (a) the authorized callback target is not running and (b) the session itself requires an interactive Upstox login (password/OTP) which is out of scope for this agent. **No token was invented.**

---

## 2. Acceptance matrix

| Component | Status |
|---|---|
| Upstox authentication | **BLOCKED** |
| Instrument mapping | **BLOCKED** |
| Genuine broker WS | **BLOCKED** |
| Genuine broker tick | **BLOCKED** |
| Canonical tick envelope | **PROVEN** |
| Redis latest state | **PROVEN** |
| Redis Pub/Sub | **PROVEN** |
| FastAPI WS | **BLOCKED** (implementation PROVEN by inspection) |
| React live store | **PROVEN** (surgical merge; live render BLOCKED) |
| NIFTY | **BLOCKED** |
| SENSEX | **BLOCKED** |
| BANKNIFTY | **BLOCKED** |
| Position/P&L live update | **BLOCKED** (gating code PROVEN) |
| Execution genuine-quote gate | **PROVEN** |
| Failure/reconnect behavior | **PROVEN** (safety paths; live reconnect BLOCKED) |
| Latency P50/P95/P99 | **BLOCKED** (instrumented; zero genuine samples) |

---

## 3. Step-by-step evidence

### STEP 1 — Upstox auth → `NOT_AUTHENTICATED`, therefore **BLOCKED**
No session token in any store (cache, per-user DB, redis). Flow exists and is correct: `upstox_auth` (marketdata/views.py:15327) redirects to `auth_redirect_url()`, `upstox_callback` (views.py:15337) exchanges the code and stores the platform token in cache. Blocker is environmental + human: servers down and interactive Upstox login required.

### STEP 2 — Instrument mapping → `INSTRUMENT_MAPPING = BLOCKED`
Ran the existing `refresh_instruments()` (autotrade/services/instrument_lookup.py:122):
- 24 rows cached, all `FUT` (public instrument master, no auth) — NIFTY, SENSEX, BANKNIFTY each present (1 row/index).
- **0 CE/PE rows** — option-chain refresh logs `no Upstox token — option chain not refreshed`; option strikes require `GET /v2/option/chain` with a Bearer token.
- `get_instrument_key('NIFTY', 23650, 'CE')` → `(None, 65)`; same for SENSEX/BANKNIFTY.
Reason: no valid platform token. No option instrument keys exist to map.

### STEP 3 — Genuine broker WS → **BLOCKED**
`UpstoxRealtimeFeed` (optionchain/upstox_ws.py) requires `upstox_access_token` for the signed V3 feed URL. No ticks received because no authenticated connection.

### STEP 4 — Canonical tick envelope → **PROVEN**
`optionchain/live_ticks.py:20 normalize_tick` produces exactly the required fields: `instrument, index, ltp, broker_timestamp, received_at, received_monotonic_ns, source, data_source, sequence` (plus `strike, side, backend_sequence, broker_sequence`). Values are validated (malformed instrument / invalid non-finite ltp / unknown index / unknown source → `ValueError`). Synthetic ticks are kept explicitly marked (`source="synthetic"`, `data_source="synthetic"`). Evidence: `tests/test_live_ticks.py` (`test_normalize_tick_preserves_provenance_and_unavailable_broker_time`, `test_invalid_ltp_is_rejected[0/-1/nan/inf]`, `test_synthetic_tick_remains_explicitly_synthetic`).

### STEP 5 — Redis → latest state **PROVEN**; live Pub/Sub **PROVEN**
`live_ticks.publish_tick` (live_ticks.py:51):
- Writes `liveprice:{instrument}` with `EX=STATE_TTL_SECONDS` (120s), JSON with `allow_nan=False` (cannot half-persist a bad tick).
- Publishes to `live-ticks:{index}` Pub/Sub channel, same canonical payload (no separate representation).
- Fail-safe: any Redis read/write/publish error returns `False` and counts a diagnostic; a strictly newer tick alone is accepted (dedup: `broker_sequence` → `broker_timestamp` → `received_monotonic_ns`).
Evidence: `test_publish_updates_latest_state_and_channel`, `test_older_tick_cannot_overwrite_newer_tick`.
*Live stamping (`broker_receive/redis_write/redis_publish`) is instrumented but unpopulated — no genuine ticks.*

### STEP 6 — FastAPI `/ws/stream/{index}` → **BLOCKED** (implementation PROVEN)
`fastapi_app/routers/stream.py`: index whitelist (1008 on bad index), subscribe `live-ticks:{index}`, initial-state recovery from `liveprice:*` filtered to the index and `source != "synthetic"`, timed Pub/Sub reads, per-connection task isolation (slow clients can't block others), cleanup on disconnect. Verified by inspection; **live connect/send not tested because the server is not running and there are no ticks.**

### STEP 7 — React live store → surgical merge **PROVEN**
`frontend/src/api/realtime.ts`:
- Per-index query key `['realtime', index]` (line 11).
- Spot-only patch when no strike: replaces just `spot` (lines 44–45).
- Strike-level surgical merge: `chain.map` replaces only the row whose `strike` matches (`row.strike !== patch.strike || row[side] === patch.ltp` → keep row) (lines 48–49; `strikes` variant lines 57–64). The option chain is **not** re-rendered wholesale.
- HTTP polling **retained** as fallback: `refetchInterval: 2000` (line 13) — not disabled.
- Reconnect on WS close (3s) present.
*Live render of genuine ticks is not observable without a feed; a green suite does not prove rendering.*

### STEP 8 — Position/P&L live update → gating code **PROVEN**, live **BLOCKED**
`autotrade/position_publisher.py _build_position_data`:
- Non-paper trades use broker-confirmed `fill_qty_actual` + `fill_price_actual`; P&L is only computed when `fill_known` AND the canonical live quote is `allowed` (fresh, genuine).
- Without a genuine fresh quote: all P&L fields are `None` (never fabricated as 0), `is_stale=True`. Unknown LTP remains unknown.
- Synthetic LTP can never become a position LTP (quote gate rejects `source="synthetic"`).
No positions were created or mutated to fake a result.

### STEP 9 — NIFTY / SENSEX / BANKNIFTY → **BLOCKED** (no feed for any index). No assumption of cross-index equivalence; each row blocked on auth.

### STEP 10 — Latency → **BLOCKED**
Instrumentation exists and is exported: `published_monotonic_ns` (publish side) and `latency_report()` with `_pct` p50/p95/p99 + max/last + `mark_delivery_ms` (stream side). Zero genuine samples → no number reported. No claim "same as Groww/Kite".

### STEP 11 — Failure/reconnect behavior → safety **PROVEN**, live reconnect **BLOCKED**
Focused run: `tests/test_quote_gate.py tests/test_live_ticks.py tests/test_execution_guard.py tests/test_p0_guard_and_latency.py tests/test_copytrade_live_exit_safety.py` → **82 passed**.
- stale tick → blocked (`test_stale_quote_is_blocked`; `TestWsFreshness`; `test_check_redis_freshness_blocks_stale_stamp`)
- synthetic data → rejected / execution blocked (`test_synthetic_missing_and_unknown_provenance_are_blocked`; `test_check_redis_freshness_rejects_synthetic_source`; normalize keeps synthetic explicit)
- missing instrument/quote → blocked (`blocked_instrument` / `blocked_no_quote`; `test_check_redis_freshness_blocks_missing_key`)
- out-of-order tick → rejected (`test_older_tick_cannot_overwrite_newer_tick`)
- Redis unavailable → quote gate BLOCK + `publish_tick` fail-safe `False` (no fabricated or half-persisted price)
- execution blocked when genuine quote unavailable → `TestCopyTradeLiveExitStaleQuote`, `TestCopyTradeLiveExitGuardFailure`
- polling fallback availability → PROVEN in code (realtime.ts:13), not disabled
- Upstox disconnect / FastAPI WS disconnect / browser reconnect → code paths verified (backoff, breaker, reconnect) but **not live-verified** (no feed) — BLOCKED.

### STEP 12 — Execution safety → **PROVEN**
Full trace (`autotrade/services/quote_gate.py`):
exe_quote → `check_execution_quote` (quote_gate.py:152) → `validate_execution_context` (exchange/prefix sanity) → `get_live_quote` (line 63), an 8-step fail-closed chain: key format `|` → valid index → `liveprice:{instrument}` exists → `source` AND `data_source` ∈ `{upstox, angelone, broker}` → `source == data_source` (no cross-contamination) → `index` matches → `ltp` positive finite → age ≤ `EXECUTION_QUOTE_MAX_AGE_S` (120s). Any failure returns `allowed=False` (BLOCK) and the caller must not proceed; `claim_idempotency` (line 176) is atomic (`cache.add` SET-NX, TTL 900s).
**A synthetic quote cannot reach broker execution** — `source="synthetic"` fails the trusted-sources step. Evidence: 82 focused tests above (+ full suite).

### STEP 13 — Gates → all pass
- `.venv/bin/python -m pytest tests/` → **835 passed** (61.8s)
- `.venv/bin/python manage.py check` → no issues
- `.venv/bin/python manage.py makemigrations --check --dry-run` → no changes
- Frontend unchanged in Phase 5 → build not re-run (matches instruction "if frontend code was changed").

### STEP 14 — Diff ownership
Nothing staged. Nothing committed. WIP fully preserved.
- Modified tracked files: **75** (incl. all prior-phase work; the one Phase-4 fix touching live routes, `accounts/routing.py`, removes the `/ws/stream/{index}` → `TradeConsumer` mapping and documents FastAPI ownership of `/ws/stream`).
- Untracked new files: **29** (new modules/services implemented in prior phases: `live_ticks.py`, `quote_gate.py`, `portfolio_feed.py`, `order_reconciliation.py`, migrations 0030/0031/0004, tests, report docs, `scripts/`).
- **Files changed by Phase 5 itself: none** — this phase was live-feed verification only.

---

## 4. BLOCKED boundary — why, and how to unblock

**Why:** genuine Upstox ticks require (1) an authenticated session and (2) a running app to receive the OAuth callback and stream ticks. Today: no token anywhere, Daphne/FastAPI down, market closed (20:47 IST). No evidence was fabricated to paper over this — a green test suite does not prove live broker connectivity, and this report does not claim it does.

**Resume recipe (when you're ready):**
```
bash start_trading.sh        # Redis → Daphne(8002) → Celery → FastAPI(8003)
# browser: open http://127.0.0.1:8002/marketdata/upstox/auth/  → Upstox login → callback
```
Then verify: `is_authenticated()` True · `refresh_instruments()` yields CE/PE rows · `upstox_ws` connects · `latency_report()` has samples. Re-run Steps 3–10. For option-strike ticks per index, do it during 9:15–15:30 IST.