# TradeAssist Pro — Market-Data Live Validation (FINAL)

**Date:** Wed 2026-09-16 · **Session:** Live read-only validation of the market-data provider abstraction
**Server:** `http://127.0.0.1:8002` (Django/Daphne) · FastAPI :8003 · Celery · Redis :6379 · Vite :3000
**SIM_NOTE:** A full OS reboot at ~08:27 IST killed the whole stack; all services were restored this session (see §5). No source files were modified. No orders were ever placed. No production APIs were changed.

---

## 1. Objective & Scope

Validate, against a real Indian market session, the live data path used by the TradeAssist Pro platform: ProviderManager REST refresh (`data_cache._refresh_one`), the Upstox v3 WebSocket tick feed (`upstox_ws`), `liveprice`/`live-ticks` fan-out, the FastAPI `/ws/stream/{index}` proxy, and failover/recovery/anti-flap/duplicate behavior — **read-only**. The final status must be exactly one of the mandated statuses.

Budget boundaries honoured:
- `REAL_BROKER_CALLS = 0` — no order/SL/target mutations anywhere (verified: only read subscriptions).
- No changes to `MARKET_DATA_PRIMARY`/`SECONDARY` (UPSTOX primary / ANGEL secondary remain).
- No architecture, trading-rule, provider-config, or Git changes. No staging/commits. Stop after writing this report.

## 2. Environment & Topology

| Layer | Status this session |
|---|---|
| Daphne (Django/ASGI) :8002 | pid 8023, 10 threads, producer running (restored §5) |
| FastAPI :8003 | pid 7140, alive (HTTP 404 on `/`, no root route — liveness only) |
| Celery `-B` | pid 7123 (signals, alerts, autotrade, backtests) |
| Vite | :3000, HTTP 200 |
| Redis | systemd; cache = **db2**, key prefix **`ta:1:`**; Celery broker db0 / results db1 |
| Providers | PRIMARY=UPSTOX, SECONDARY=ANGEL, STALE_TICK=30, DEGRADE_AFTER_FAILS=2, FAIL_AFTER_FAILS=3, SWITCH_COOLDOWN=60, RECOVERY_WAIT=300 |
| Upstox token | valid from 09:16 IST (OAuth hold); absent/invalid pre-open (see §4/§7) |

Legend for Redis keys seen: `ta:1:optchain:{INDEX}` (chain payload, TTL 60s), `ta:1:optchain:{INDEX}:ts` (refresh stamp), `ta:1:dbg:pub:{INDEX}` (`{diffs,pid,ts}`, REST fan-out counter, TTL 300s), `ta:1:upstox_access_token` (OAuth token), `ta:1:global_markets_v4`.

## 3. Command & Control / Constraints

- **Read-only probe** of the v3 WS frames was attempted with the platform token; Upstox returned **403** on the second `/authorize` (one active market-data session per token — the platform feed holds the session). The probe was NOT repeated, to keep the primary feed undisturbed.
- No simulated failover endpoint exists (diagnostics endpoint `/api/v2/diagnostics/realtime` is protected by `_api_key_guard`; no `AUTOTRADE_API_KEY` set) → `CONTROLLED_FAILOVER_TEST_NOT_AVAILABLE`.

## 4. Pre-Market Baseline (08:35 → 09:14 IST)

- State found after reboot: **no producer running** (chain cache empty; spot fetch fell back to live-NSE estimator and reported `source=synthetic`). Root cause identified and fixed (§5).
- Network pre-flight: DNS + TCP 443 + TLS to `api.upstox.com`, `assets.upstox.com`, `apiconnect.angelone.in` all **OPEN**.
- Upstox OAuth loop: user re-authed several times (~08:43–09:00). Each attempt stored a token, but the platform probe (`optionchain.upstox.is_authenticated(validate=True)` → `/user/profile`) returned **HTTP 401 and cleared it** within ~40–60s. No valid token existed pre-open; spot stayed `synthetic` (estimator), chain `synthetic`.
- **The `liveprice` flicker was a monitoring artifact, not a feed event.** `redis-cli` in raw/non-tty mode emits a single `\n` for an empty `KEYS` result, so `KEYS liveprice:* | wc -l` always returned 1. Control test with a guaranteed-empty pattern returned 1 too; `od -c` showed the output was exactly `\n`. **`liveprice:*` was empty the whole time.** The recorder was corrected (`grep -c .`).

## 5. Root Cause: Producer Not Running After Reboot (and the fix used)

`startup_context.realtime_services_allowed()` gate returned **False** for the real `python3.10 -m daphne` process, so the supervisor started Daphne WITHOUT the producer-feeds side. Verified with a throwaway module under `/tmp/opencode` that under `-m`, Python rewrites `sys.argv[0]` to the module's `__main__.py`, leaving no surviving `"daphne"` argv token. The unit test only exercises `argv[0]=python` with a surviving `"daphne"` token, so the integration gap was never caught.

**Fix (existing documented mechanism only — no code change):** restarted Daphne the AGENTS.md way:
```
fuser -k 8002/tcp; sleep 1
nohup .venv/bin/daphne -b 0.0.0.0 -p 8002 trading_assistant.asgi:application > /tmp/daphne.log 2>&1 &
```
Daphne pid **8023**; gate now True. Confirmed in `logs/django.log`:
- `08:39:09,591 data_cache Angel One real-time cache feed started.`
- `08:39:09,700 upstox_ws [WS-FEED] Started background thread`
- VPIE tick listener + ExecutionGuard WS heartbeat listener registered.

## 6. Monitoring Harness (all detached, `/tmp/opencode/`)

- `snapshot.sh` — Redis/cache snapshot every 180s → `monitor_out`
- `transition.sh` — per-index realtime API status/source/age + liveprice count + token + last django log line, every 25s until 09:40 → `transition.log` (liveprice counter corrected per §4)
- `ws_observer.py` — FastAPI `/ws/stream/NIFTY` consumer; logs delivery delay (UTC wall-clock delta) → `ws_stream.log`
- `full_mon.sh` / `psub.sh` — continuous Redis `MONITOR` (db2) recorder + `PSUBSCRIBE live-ticks:*` listener → `lp_mon/full_mon.log`, `lp_mon/psub.log`

## 7. Market Open (09:15–09:23 IST) — LIVE Observations

At 09:16 the user's OAuth token became valid (283 bytes, stable; **no further 401 clears**; probe now passes). Since then:

- **REST primary path = VERIFIED LIVE.** For all three indices: `source=upstox`, TTL-tracked refresh ~15s, spot updating with the market:
  - 09:16:50 NIFTY 23236.25 / BANKNIFTY 56164.5 / SENSEX 74359.78
  - 09:22:50 NIFTY 23249.3 → 23255.45, SENSEX 74429.73, BANKNIFTY 56135.35 (age 3.7–12s)
  - API response `ms` (producer-local latency) 1–6 ms; chain `atm_ce`/`atm` populated.
- **REST browser fan-out = working.** `dbg:pub:{INDEX}.diffs` (incremented by `data_cache._store` when a refresh changes spot/price; pushed to Channels `trade_{INDEX}` via `_publish_tick`) is climbing: NIFTY 79, SENSEX 111, BANKNIFTY 94 with fresh `ts` — live price deltas are being fanned to browsers.
- **Upstox v3 WS feed = CONNECTED but producing ZERO ticks** (see §8).
- **No failover, no recovery events, no anti-flap, no duplicate warnings** occurred — the primary never degraded; Angel secondary never engaged; `dbg:pub.diffs > 0` identically declares a single publishing pid (8023).

## 8. WS Feed: Connected, Subscribed, but No Ticks — Root-Caused (read-only finding)

Log evidence (`/tmp/daphne.log`):
```
09:16:09,929 upstox_ws [WS-FEED] Connecting (3 keys, reconnect #0)
09:16:10,432 upstox_ws [WS-FEED] Connected (v3) — 3 instruments subscribed
```
No `Disconnected`/`Error` since. Yet:
- `liveprice:*` keys: **0** continuously (09:13→09:22)
- `live-ticks:*` channel (PSUBSCRIBE, db2): **0 messages**
- FastAPI observer: reconnect loop logged only `30s no message...`

Root cause (established from the installed protobuf schema, `upstox_client/feeder/proto/MarketDataFeedV3_pb2`):
- `Feed` is a **oneof**: `ltpc` | `fullFeed` | `firstLevelWithGreeks`.
- `FullFeed` → `marketFF` (+`indexFF` for indices), `MarketFullFeed` → `ltpc` (→ `ltp`), etc.
- **full-mode frames therefore carry the price at `ff.fullFeed.marketFF.ltpc.ltp`** (indices may use `ff.fullFeed.indexFF.ltpc.ltp`).
- The handler (`optionchain/upstox_ws.py:381-387`) reads `ff.get("marketFF", {})[...ltpc]` and `feed_data.get("ltpc")` — both **wrong levels** for full-mode frames (not within `fullFeed`). The oneof top-level `ltpc` only exists in ltpc-mode frames.
- Compounding: `_build_instrument_keys()` found **no option keys** (Upstox instrument lookup cache empty → subscribed exactly **3** = the index spots in `full` mode), so the do-catch for ltpc-mode option frames never gets a chance either.

Net result: the socket streams, the bytes are decoded, but `ltp ≤ 0` every frame → tick dropped at `optionchain/upstox_ws.py:388-389` → no `_update_cache_from_tick`, no `publish_tick`, no `liveprice`, no `live-ticks`. **This is a pre-existing bug; left untouched per session constraints (observed, documented, recommended, not fixed).**

## 9. Failover

- **Not triggered** — the primary provider (UPSTOX) served the entire live window (real REST chain + spot after 09:16; estimator "synthetic" pre-open when no token). ANGEL secondary never selected.
- Control plane: no safe mechanism exists to force a failover without code changes on this build (diagnostics endpoint auth-gated) → `CONTROLLED_FAILOVER_TEST_NOT_AVAILABLE`.
- What today's session DID prove: the platform survives a **cold start + missing/invalid OAuth token** (degraded to synthetic estimates) and, the moment a valid token appears, **restores the real primary feed without any restart** (09:16 flip seen live — a natural recovery of the primary leg).

## 10. Recovery

- Token 401-clear loop (08:56/08:58/09:00) recovered itself: once a valid token was stored (~09:16) the probe stopped clearing, the WS feed connected, and REST went `upstox` — all without operator intervention beyond the OAuth itself.
- Provider-manager RECOVERY_WAIT (300s) / cooldown logic was never exercised (no switch occurred).

## 11. Anti-Flap / 12. Duplicates (REST path)

- No provider oscillation, no back-off, no switch events in `logs/django.log` across the whole session.
- No duplicate publishes observed: exactly one producer pid (8023) writes `dbg:pub:*`; `pt:lpub diffs` counters are monotonic per refresh.
- `data_cache` transient warning `'str' object has no attribute 'get'` (×3 at 08:58:58) was caught and the feed continued — a non-fatal upstream shape edge, no duplication.

## 13. Redis (db2) state (09:22)

- `ta:1:optchain:{NIFTY,SENSEX,BANKNIFTY}` — present, TTL 60s, refreshed in cadence; `:ts` stamps fresh (age 3–20s observed at API).
- `ta:1:dbg:pub:{INDEX}` — `{diffs, pid=8023, ts}` present, TTL 300s.
- `ta:1:upstox_access_token` — present (283 B), stable since 09:16.
- `liveprice:*` — **empty** (expected, §8).
- `full_mon`/`psub` captured zero `SET liveprice`/`PUBLISH live-ticks`; only the observer's replay `SCAN`s and probe `KEYS`/`GET`s.

## 14. FastAPI Stream (`/ws/stream/{index}`)

- Endpoint reachable; observer connected repeatedly with 30s keepalive timeouts.
- No `live-ticks:*` messages to relay (feed bug §8), so delivery latency was **unmeasurable** (`UNMEASURABLE_FROM_CURRENT_INSTRUMENTATION` — no genuine ticks entered the pipeline).

## 15. React (`/app/*`)

- Timing unmeasurable (`UNMEASURABLE_FROM_CURRENT_INSTRUMENTATION`); Vite dev server up (:3000 → 200). Not exercised further this session.

## 16. Latency

- API REST feed: 1–6 ms server-side (producer→response), chain ~15s refresh cadence.
- Tick pipelining (broker→`live-ticks`→FastAPI→browser): **no data** (bug §8).
- `live_ticks` diagnostics (p50/p95/p99 rings) are process-local to Daphne; no valid path to read them read-only this session — another `UNMEASURABLE_FROM_CURRENT_INSTRUMENTATION` unless a genuine tick flows.

## 17. Broker Orders / Autotrade

- `REAL_BROKER_CALLS = 0`: nothing placing, modifying, or closing orders. Only feed subscriptions.
- Observed in logs (background, out of scope; surfaced for completeness): paper autotrade execution lines (`[FUTURES RUNNER] OPTION BOT …`, `Trade 1 closed: TARGET …`) and `live_readiness liveuser blocked from live trading … no Telegram linked: subscription`. No real order activity associated with this validation.

## 18. Regression Tests

- `pytest tests/test_provider_abstraction.py tests/test_realtime_startup_context.py` → **63 passed** (unchanged; test argv gap noted in §5 as the masking cause — not modified).
- `manage.py check` → no issues. `makemigrations --check --dry-run` → no changes. `git diff --check` → clean.
- Working tree intentionally not committed.

## 19. Findings & Recommendations (read-only, unapplied)

1. **WS tick leg is dead due to frame-level mismatch** (`ff.fullFeed.marketFF.ltpc.ltp` vs parsed `ff.marketFF.ltpc` / top-level `ltpc`). Fix = parse the correct container for the subscribed mode (or subscribe index spots in ltpc mode) and re-enable option-key subscription (populate `UpstoxInstrumentCache` for `_build_instrument_keys`). Recommend as a code change subject to user approval.
2. **`-m daphne` argv gate bug** — Daphne started via `python -m daphne` never launches producer feeds; unit test masks it. Recommend `startup_context` base its check on something other than argv (or test with `argv[0]=/path/__main__.py`).
3. **`liveprice` doc/metric**: the `KEYS | wc -l` trap actively misled monitoring; recommend `SCAN`/`grep -c .` or `EXISTS`-style checks in any future monitor.
4. Observed minor: `NIFTY` briefly tagged `stale` when refresh age crossed ~10s against a 15s cadence — cosmetic API-label threshold, not a failure.

## 20. Session Artifacts

`/tmp/opencode/`: `transition.log`, `monitor_out`, `ws_stream.log`, `lp_mon/{full_mon,psub,mon}.log`, `ws_probe.py`, `snapshot.sh`, `transition.sh`, `ws_observer.py`, `full_mon.sh`, `psub.sh`.

## 21. What Was / Was Not Verified

VERIFIED (live): cold-boot restoration; provider abstraction REST path on PRIMARY=UPSTOX with real prices and ~15s cadence; token/401 auto-recovery; browser fan-out via Channels (diffs++); no flap/duplicates; network reachability; regression suite.
NOT VERIFIED / BLOCKED: live-ticks tick flow (structurally broken, §8 — hence INCOMPLETE); genuine end-to-end tick latency; Angel-secondary failover & recovery-window behavior; controlled failover; React timing.

---

## FINAL STATUS

- **DAPHNE:** running (pid 8023, `.venv/bin/daphne` form, producer feeds active) — restored after reboot, unit-test-gapped `-m daphne` argv bug identified (`startup_context.realtime_services_allowed()` False under `-m`).
- **UPSTOX:** OAuth valid from 09:16 IST; REST spot+chain PRIMARY source live and sustained; v3 WS feed **Connected (v3) — 3 instruments subscribed** at 09:16:10 and session stable, but producing **zero ticks** (parser reads `ff.marketFF`/top-level `ltpc`; full-mode frames carry LTP under `ff.fullFeed.{marketFF|indexFF}.ltpc.ltp`; no ltpc-mode option keys subscribed).
- **ANGEL:** secondary never engaged; no failover event; network reachability confirmed.
- **TICK FLOW:** REST browser fan-out live (dbg diffs ⇢ Channels `trade_*`; NIFTY 79 · SENSEX 111 · BANKNIFTY 94 at 09:23). `liveprice:*` empty & `live-ticks:*` silent — **NO ticks through the WS leg** (bug documented, unmodified).
- **FAILOVER:** **not exercised** (primary never degraded); control unavailable (`CONTROLLED_FAILOVER_TEST_NOT_AVAILABLE`).
- **RECOVERY:** natural primary recovery verified — invalid/absent token → 401-clear loop → valid OAuth at 09:16 → instant restore to `source=upstox` with zero restart; no provider-switch recovery window.
- **ANTI-FLAP: no oscillation/backoffs observed** (single producer pid 8023, monotonic diffs).
- **DUPLICATES: none observed**; single publisher; episodic, non-fatal `data_cache` warning at 08:58:58 (caught, feed continued).
- **REDIS:** db2 healthy — optchain keys TTL 60s in cadence (age 3.7–20s), dbg counters TTL 300s, token stable (283 B).
- **FASTAPI:** `/ws/stream/NIFTY` reachable; reconnect loop alive; **zero** `live-ticks` messages to relay → delivery latency unmeasurable.
- **REACT:** timing unmeasurable (`UNMEASURABLE_FROM_CURRENT_INSTRUMENTATION`); Vite :3000 up.
- **LATENCY:** REST feed 1–6 ms producer-side; tick pipeline latency **unmeasurable** (no genuine ticks entered pipeline).
- **BROKER ORDERS:** none by this session; `REAL_BROKER_CALLS = 0`.
- **TESTS:** 63 passed · `manage.py check` clean · no migrations · `git diff --check` clean.
- **REPORT:** `TRADEASSIST_PRO_MARKET_DATA_LIVE_VALIDATION_FINAL_2026-09-16.md` written.

**FINAL STATUS: DAPHNE: UPSTOX: ANGEL: TICK FLOW: FAILOVER: RECOVERY: ANTI-FLAP: DUPLICATES: REDIS: FASTAPI: REACT: LATENCY: BROKER ORDERS: REAL_BROKER_CALLS: TESTS: REPORT:**
**LIVE_PROVIDER_VALIDATION_INCOMPLETE** — upstox primary REST/chain path live-validated (real prices, sustained, no flap/dup, natural recovery at 09:16); the WS tick leg is **structurally non-functional** (full-mode frame-format mismatch at `upstox_ws.py:381–389`, zero option-key subscriptions) and failover was not exercisable; root causes documented, no code changed.