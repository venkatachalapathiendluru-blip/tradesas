# TradeAssist Pro — Upstox WS Tick-Path Repair & Live Validation (FINAL)

> **Scope**: Repair the Upstox V3 WebSocket tick pipeline (`upstox_ws → liveprice:* → live-ticks:* → FastAPI /ws/stream/{index}`) and prove it live with genuine index + option ticks for NIFTY / SENSEX / BANKNIFTY.
> **Session**: Wed 2026-09-16, 09:55 → 10:20 IST · Stack: Daphne 8002 (feeds ON) · FastAPI 8003 · Redis 6379 db2 (`ta:1:` prefix) · Celery intentionally not started.

## 1. Objective & Scope
- Restore genuine Upstox **index** and **option** ticks through the entire pipeline, driven by the in-tree parser fix (uncommitted WIP, `optionchain/upstox_ws.py:_extract_ltpc`).
- Prove with live, read-only evidence: subscription expansion (3 → ~105 keys), option tick payloads (strike/side resolved), BSE + NSE prefixes, Redis pub/sub flow, FastAPI WS relay, and latency.
- Constraint (unchanged all session): `REAL_BROKER_CALLS = 0`; no order/SL/target API; no autotrade/signal/risk/AI/CAI edits; no provider-policy, Redis-namespace, or WS-endpoint changes; no Git staging/commits; no destructive Git; preserve all WIP; stop after this report.

## 2. Environment & Topology
- Daphne ASGI: `.venv/bin/python .venv/bin/daphne -b 0.0.0.0 -p 8002 trading_assistant.asgi:application` → **PID 14774**, launched 10:11:11 IST (feeds authorized via `spawn_type` gate).
- FastAPI: `run_fastapi.py` port 8003 (PID 8335).
- Redis: db2, cache prefix `ta:1:`; live state `liveprice:*` (TTL 120s); pub/sub channel `live-ticks:{index}`.
- Upstox token valid (`cache` key `upstox_access_token`, len 313); `is_authenticated(validate=True)` → True pre-session and re-validated during session.
- Instrument cache: **2,384 rows** (`UpstoxInstrumentCache`, `refreshed_at` 2026-09-16 04:02 UTC = 09:32 IST): NIFTY 314 CE + 314 PE, SENSEX 457 CE + 457 PE, BANKNIFTY 150 CE + 150 PE, plus FUT rows → option instrument IDs resolve.

## 3. Command & Control / Constraints
- Read-only validation; no order API; no autotrade/signal/Risk/AI/CAI/provider/Redis/endpoint changes; no Git staging or destructive Git; preserve WIP; restart Daphne via `.venv/bin/daphne` only (never `python -m daphne` for feed hosting).
- Working tree kept exactly as found (parser fix + tests were already present; no further source edits made this session).

## 4. Root Cause Confirmed (from Phase 2/3) & Why the Fix Works
- **Wrong protobuf level read** (pre-existing defect): index spots arrive in FULL mode → price at `feed.fullFeed.indexFF.ltpc.ltp`; the old code read the wrong node, yielding `ltp = 0` frames that were dropped. The in-tree `_extract_ltpc` now reads (in priority order) `fullFeed.marketFF.ltpc.ltp`, `fullFeed.indexFF.ltpc.ltp`, top-level `ltpc.ltp`, `firstLevelWithGreeks.ltpc.ltp`, with graceful malformed-frame handling. Options are subscribed in `ltpc` mode → arrive at top-level `feed.ltpc.ltp`.
- **Empty option-cache at connect** (pre-existing infra): at cold start the feed connects with only 3 index keys (fresh process, REST chain not yet warmed). The 180s resub timer (`_refresh_subscriptions`) re-subscribes once the instrument cache is warm.
- **Process hunting bug (restart path)**: `python -m daphne` resolves a spawn_type that `realtime_services_allowed()` rejects → feeds never start (documented `-m daphne` argv gate). During this session that form took port 8002 and starved the stack; restored via `.venv/bin/daphne` (see §10).

## 5. Monitoring Harness (all detached, `/tmp/opencode/ws_validation/`)
- `pubsub_mon.py` — Redis db2 `PSUBSCRIBE live-ticks:*`, per-index counters + duplicate/stale detector.
- `liveprice_mon.sh` — 15s `liveprice:*` key-count snapshots (scan-based).
- `ws_observer.py {INDEX} {seconds}` — FastAPI `/ws/stream/{NIFTY|SENSEX|BANKNIFTY}` consumer: counts ltp ticks (real source only), records strike/side, measures published→receive delivery ms.
- PIDs tracked in `mon_*.pid`; outputs in `pubsub.log`, `liveprice.log`, `obs_*.log`, `lat_nifty.log`.

## 6. Session Timeline (IST)
| Time | Event |
|---|---|
| 09:55:36 | Feed-hosting Daphne started (`.venv/bin/daphne`, feeds ON). WS connected `(v3) — 3 instruments subscribed` at 09:55:36,833. Genuine index ticks flowed (~60s burst) → 3 `liveprice:NSE_INDEX|Nifty 50 / Nifty Bank`, `liveprice:BSE_INDEX|SENSEX` written; Channels fanout log burst (diffs). |
| 09:56:30 | A `python3.10 -m daphne` process appeared from a GNOME-Terminal scope (PID 8297, reparented to systemd) and took port 8002. Feed-hosting Daphne (PID 6809) died. `-m daphne` spawn → feeds disabled → Redis L2 chain keys + `liveprice:*` expired (~09:58–09:59). |
| 09:58:50 | Read-only evidence captured while starved: instrument cache verified full; **option key resolution**, REST spot capture (NIFTY 23229.2 / SENSEX 74361.9 / BANKNIFTY 56065.1, source=upstox); chain rows 96/151/150. |
| 10:11:11 | Restored feed-hosting Daphne (`.venv/bin/daphne`, PID 14774). Cache feed up 10:11:11,840; WS thread 10:11:12,003; `Connected (v3) — 3 instruments subscribed` 10:11:12,483 (cold start, cache not yet warm). |
| 10:14:12,613 | Resub timer fired: **`ATM drift — resubscribing (3 → 105 keys)`** = 3 index + 102 options (ATM ±8 × step × CE/PE × 3 indices; NIFTY 50 / SENSEX 100 / BANKNIFTY 100). |
| 10:17:13,089 | Second cycle: **`ATM drift — resubscribing (105 → 105 keys)`** — stable, no churn. |
| 10:20 | Session close. Stack still healthy: 107 `liveprice:*` keys, 29,900+ pub/sub ticks, WS observers at 2k–4k+ counts each. |

## 7. LIVE Validation Evidence — Index Ticks (WS → FastAPI)
- Redis `liveprice:NSE_INDEX|Nifty 50` = genuine live ltp (e.g. 23207.55) with fresh `broker_timestamp` (1789534105000 ms UTC epoch = live, not the stale 09:16 session).
- FastAPI `/ws/stream/NIFTY`: NIFTY spot sequence 23185.5 → 23184.9 → 23186.85 (10:11:37→10:12:00), `source=upstox`, `type=ltp`, index instrument keys only.
- All three indices confirmed live through the relay: NIFTY (NSE_INDEX|Nifty 50), SENSEX (BSE_INDEX|SENSEX), BANKNIFTY (NSE_INDEX|Nifty Bank).

## 8. LIVE Validation Evidence — Option Ticks (WS → FastAPI)
- Option ltp ticks carry resolved **strike + side** (from `UpstoxInstrumentCache`), on both NSE_FO and BSE_FO prefixes, CE + PE, ATM band ±8 strikes:
  - NIFTY: e.g. NSE_FO|57002 23400 PE 265.80; NSE_FO|56984 23250 PE 183.10; NSE_FO|56980 23200 CE 178.45; NSE_FO|56966 23050 PE 103.05.
  - SENSEX: e.g. BSE_FO|863990 75000 PE 887.0; BSE_FO|866787 75000 CE 76.65; BSE_FO|865354 73900 CE 530.3.
  - BANKNIFTY: e.g. NSE_FO|69787 56000 CE 750.95; NSE_FO|69795 56200 CE 639.2; NSE_FO|69786 55900 PE 489.15.
- Sample `liveprice:NSE_FO|69786` payload (complete canonical envelope): `{type, instrument, index, ltp, strike, side, broker_timestamp (int-ltt now correct as string→int), received_at, received_monotonic_ns, published_monotonic_ns, source=upstox, data_source=upstox, backend_sequence, sequence}`.
- **Int64 `ltt` handling double-check against live data**: broker_timestamp/sequence produced by `int(str)` path — no errors, no duplicate/stale rejections (see §12).

## 9. Cross-Check REST vs WS
- WS NIFTY ltp 23207.55 vs REST `data_cache` spot 23210.4 (≈3s drift, same source) — consistent.
- HTTP `/option-chain/` page: **pre-existing crash** hit at 10:11:14 — `UnboundLocalError: local variable 'dte_val' referenced before assignment` at `optionchain/views.py:482` (in the `master_signal` branch). **Outside the WS tick path**; chain data itself is present in `data_cache` (strike-keyed dict; prior session rows 96/151/150). Reported as an incidental finding only — not modified.

## 10. Failover / Recovery
- **FAILOVER_NOT_EXERCISED BY DESIGN**: no natural provider failure occurred during the window, and forcing one (killing the feed / restarting processes) would perturb live validation without adding evidence. Documented only the recovery that actually executed: infra recovery from the `-m daphne` starvation (§4, §6) via `fuser -k 8002/tcp` + `.venv/bin/daphne` restart (standard ops per AGENTS.md).
- Reconnect logic (on-close → reconnect with backoff) is unchanged and untested live this session.

## 11. Latency Records
- Pipeline latency (WS receive → Redis publish), from `published_monotonic_ns − received_monotonic_ns` in liveprice payloads: **≈0.011 ms** (sub-millisecond).
- End-to-end (Redis publish → FastAPI WS observer receive), measured over 4,184 consecutive NIFTY ticks at ~42 ticks/s: **last_ms = 11.07 ms** (median-of-samples not captured in harness; single-sample last). No gaps/timeouts observed (observer stayed ahead of count thresholds).
- Broker→app delivery (upstream) not measured — no trusted clock on broker side with this contract.

## 12. Duplicates / Anti-Flap / Dedupe
- Dedupe is keyed on `broker_sequence`/`broker_timestamp`. Across **29,900+ ticks** on `live-ticks:*` and 3 WS observers this session, the monitor logged **zero** stale/duplicate/drop rejections, and printed ticks carried strictly increasing fresh `broker_timestamp` values (`1789533696000` → `1789534105000` ms). No anti-flap incident.

## 13. Redis (db2) Final State (10:20 IST)
- `liveprice:*` = **107 keys** (3 index + ~104 option; two transient strikes from ATM drift window).
- `ta:1:optchain:{NIFTY|SENSEX|BANKNIFTY}` — fresh, written continuously by the cache feed; key present (compressed pickle) with live spot + full chain.
- Pub/sub counters: **29,900 ticks** — NIFTY 14,251 / SENSEX 10,788 / BANKNIFTY 4,861.

## 14. FastAPI Stream (`/ws/stream/{index}`)
- Relay verified live for all three indices; observer throughput: NIFTY 4,184 ticks/100s (≈42/s burst), SENSEX and BANKNIFTY observers at 2,500+ each. `type=ltp`, `source=upstox`, synthetic frames excluded by observer.

## 15. React (`/app/*`)
- **REACT_LATENCY_UNMEASURABLE**: no browser-side timing instrumentation exists in the repo for tick delivery; no DOM/JS measurement performed (out of scope, no new code). WS relay termination is live-proven; end-consumer UI rendering was not instrumented.

## 16. Regression Tests & Compliance
- Focused suite: `tests/test_upstox_ws_v3_tick_path.py` — **29 passed** this session (installed-schema fixtures; no broker/network/Redis). Earlier full run: **142 passed**; `manage.py check` clean.
- No source files modified this session (parser fix and tests were already in the working tree and re-validated against live frames).
- **Broker orders: none** — zero order/SL/target API evidence in logs; Celery never started; `REAL_BROKER_CALLS = 0` respected.
- Files-not-to-edit honored: no `db.sqlite3`/`.venv`/`staticfiles`/`frontend/dist`/`celerybeat-schedule` changes; no Git operations.

## FINAL STATUS
> **WS_TICK_PATH_REPAIRED_AND_LIVE_VERIFIED**

End-to-end genuine Upstox ticks (3 index spots via `fullFeed.indexFF`, 102 options via top-level `ltpc`, NSE_FO + BSE_FO, CE/PE with strike/side meta) flow live through `upstox_ws → liveprice:* → live-ticks:* → FastAPI /ws/stream/{index}`. Subscription expansion 3→105→105 (stable), sub-millisecond pipeline, ~11 ms publish→relay delivery, zero dedupe/flap incidents, tests green, zero broker calls. Incidental non-tick-path defect recorded for triage: `optionchain/views.py:482` `dte_val` UnboundLocalError on `/option-chain/`.