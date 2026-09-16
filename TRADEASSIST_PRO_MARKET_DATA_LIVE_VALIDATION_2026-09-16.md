# TradeAssist Pro — Live Market Data Provider Validation (2026-09-16)

> Phase: LIVE READ-ONLY VALIDATION ONLY. No architecture changes, no trading
> rule changes, no execution, no Git mutation.

## Final Status

```
LIVE_PROVIDER_VALIDATION_INCOMPLETE
```

Live-window result (per phase §11):

```
LIVE_MARKET_VALIDATION_PENDING
```

Reason: at observation time the market was **CLOSED** (07:27 IST, opens 09:15
IST). Per the phase rules, no tick/failover/recovery observations were
fabricated. Passive system state, transport diagnostics, and log evidence were
captured and are reported below. The configured `MARKET_DATA_PRIMARY` /
`MARKET_DATA_SECONDARY` were **not** changed (phase §12).

---

## 1. Executive Summary

- **Market closed** (Wed 2026-09-16, 07:27–07:29 IST, pre-open). No live tick
  stream existed during the observation window → live provider behaviour could
  not be validated today.
- **Transport was healthy at observation time for BOTH providers:** DNS
  resolved for `api.upstox.com`, `assets.upstox.com`, `apiconnect.angelone.in`
  (< 40 ms) and TCP/TLS handshakes to both API hosts succeeded. No DNS or TCP
  failures were observed *during this window*.
- **Critical operational finding (infrastructure, not broker):** the Django
  producer process **Daphne (port 8002) is NOT running**. FastAPI (8003) and
  Celery are up, but the feed producer (Upstox V3 WS + 15s refresh + Redis
  writer) is gated to the Daphne process by `startup_context` — with Daphne
  down there is **no producer at all** and therefore no live data regardless of
  provider health. This must be resolved before any provider can feed data.
- **No token, no auth flow performed:** Upstox token absent (expected
  pre-market); Angel session idle (not logged in). Credentials were NOT
  created/refreshed/deleted (phase §4/§10; `REAL_BROKER_CALLS = 0`; only
  system-resolver and TCP/TLS transport probes were used).
- Recommendation is evidence-limited: **do not change primary/secondary and do
  not claim failover works based on this window.** Re-run the validation
  runbook during market hours with a minimum multi-day observation window.

## 2. Exact Test Timestamp / Timezone

- UTC: `2026-09-16 01:57 – 01:59`
- IST (Asia/Kolkata): `2026-09-16 07:27 – 07:29`

## 3. Market-Open/Closed Status

- **CLOSED** (pre-market). NSE opens 09:15 IST.
- No synthetic/substitute prices were generated; provenance-none values are
  reported as `NULL/UNKNOWN`.

## 4. Configuration Observed (unchanged by this phase)

| Setting | Value (observed) |
|---|---|
| `MARKET_DATA_PRIMARY` | `UPSTOX` |
| `MARKET_DATA_SECONDARY` | `ANGEL` |
| `MARKET_DATA_STALE_TICK_SECONDS` | `30` |
| `MARKET_DATA_DEGRADE_AFTER_FAILS` | `2` |
| `MARKET_DATA_FAIL_AFTER_FAILS` | `3` |
| `MARKET_DATA_SWITCH_COOLDOWN_SECONDS` | `60` |
| `MARKET_DATA_RECOVERY_WAIT_SECONDS` | `300` |
| env overrides | none (`MARKET_DATA_PRIMARY`/`SECONDARY` unset) |

`provider_config()` (the enforcement point) reports the same values. Health
probe: `/user/profile` rechecked at most every 180 s (valid) / 60 s (rejected);
probe failure classification per `optionchain/upstox.py` (§ token probe). WS
reconnect: V3 feed with ping 20 s / timeout 10 s, exponential backoff 15–60 s+,
circuit breaker at 20 failures, 10-min dead-man alert.

## 5. Upstox Results (observed)

- Token cached: **none** (`upstox_access_token` absent in Redis db2).
  Expected pre-market; no auth flow was initiated.
- WS diagnostics: `state=DISCONNECTED`, `ticks_received=0`, `last_tick_at=null`.
- 403/reconnect loop today: **none** (no producer running; not observed).
- Historical 403-loop evidence (from logs, prior report): 2026-07-03 23:21–23:51,
  5-minute cadence after token death.

```
UPSTOX:
- successful connections observed today: 0 (producer not running)
- disconnects observed today: 0
- ticks observed today: 0
- observed token failures today: none observed (token absent, not exercised)
- observed DNS failures today: 0 (07:27 IST probe: resolved OK)
```

## 6. Angel One Results (observed)

- Credentials: configured. Session: **not logged in** (`logged_in=false`,
  `login_failed_ago_s=null`). SmartAPI import available.
- Angel is a REST poller in this codebase (no WS-centric measurement applies).
- `AB9019 "No Data Available"` events today: **3**, all pre-market
  (06:51:36, 06:51:37, 07:14:17 IST) → classified **PRE_MARKET_NO_DATA**, not
  provider outage. Same pattern on 2026-09-15 (120 events, all ≤ 09:00 IST).

```
ANGEL:
- observed AB9019 events today: 3 (all PRE_MARKET_NO_DATA, pre-open)
- observed DNS failures today: 0 (07:27 IST probe: resolved OK)
- logged-in state: false (session idle)
- ticks observed today: 0
```

## 7. DNS Results (explicit 4-layer distinction)

| Layer | api.upstox.com | assets.upstox.com | apiconnect.angelone.in |
|---|---|---|---|
| DNS (getent ahosts) | OK → 172.64.147.179 (Cloudflare) | OK → 108.158.251.84 | OK → 103.82.178.77 |
| DNS lookup time | ~instant (< 40 ms) | ~instant | ~instant |
| TCP :443 | OK | OK | OK |
| TLS handshake | OK | (not probed) | OK |
| AUTH / token | not exercised | n/a | not exercised |
| Broker DATA | not exercised (closed) | n/a | AB9019 pre-market expected |

At 07:27–07:28 IST the **host resolver was healthy for all three hosts**.
Historical transient DNS failures (`[Errno -3] Temporary failure in name
resolution`) hit both providers — `api.upstox.com` (2026-06-30 15:34+) and
`apiconnect.angelone.in` (2026-09-15 08:49). A simultaneous
same-resolver DNS failure is a **host/network** fault, not a provider fault.
No simultaneous DNS failure occurred during this window.

## 8. Authentication Results

- Upstox: token **absent**; `is_authenticated(validate=False)` = False. No
  probe calls made (no token to validate; `REAL_BROKER_CALLS = 0`).
- Hardened probe classification (from code review, not live): 401 → definitive
  credential rejection (clear); 403 with explicit invalid-credentials body →
  clear; 403 without → fail-open, token **kept**; 5xx/429/timeout → fail-open.
- Angel: SmartAPI session idle; no login performed (credentials present in env).

## 9. WebSocket Results

- No feed session existed (producer down). Today: **no WS connection events**.
- Historical (celery.log last events): 2026-09-14 21:03 IST ping/pong timeout →
  disconnect → clean reconnect success (`Connected (v3) — 3 instruments
  subscribed`). In-market-hour WS fail events across history: 157 total
  (worst clusters Jun 30 – Jul 29; reduced to ~2/day Sep 08–14).

## 10. Tick Counts

- Today: **0 genuine ticks** (no producer; market closed). Zero synthetic ticks
  were generated by this phase.

## 11. Freshness

- `live_ticks.diagnostics()`: empty per-process state
  (`last_genuine_index={}`, `stale_seconds_ago=null`).
- `tick_latency_seconds("NIFTY")` = `NULL` (= no signal, not stale).
- Redis `liveprice:*` keys in db2: **0**.

## 12. Reconnect / Disconnect Evidence

- Today: none captured (no producer session).
- Historical (not re-counted as live): last VCWS event 09-14 in celery.log was a
  ping/pong blip with clean reconnect; the 5-min 403 loop was 2026-07-03.

## 13. ProviderManager State Transitions

Observed live snapshot at 07:27 IST:

```
preferred: UPSTOX          order(): [UPSTOX, ANGEL]
UPSTOX: state=ACTIVE, consecutive_failures=0, last_success/last_failure=NULL
ANGEL : state=ACTIVE, consecutive_failures=0, last_success/last_failure=NULL
```

**No transitions occurred** during the window (no fetch loop / no producer).
ACTIVE/DEGRADED/FAILED/RECOVERING transitions were **not exercised live**
(unmeasurable today). They remain covered by the 36 unit tests.

## 14. Failover Evidence

- **None captured** (no data-source activity; market closed). No claim made.

## 15. Recovery Evidence

- **None captured.** No claim made.

## 16. Anti-Flap Evidence

- **None captured live.** Anti-flap is structural (2 consecutive fails to
  degrade, 3 to fail, recovery window + RECOVERING trial, switch cooldown 60 s)
  and unit-tested — not validated against live traffic today.

## 17. Duplicate-Data Evidence

- No ticks/today → no duplicate observations. Single-producer guard
  (`startup_context.realtime_services_allowed()` restricts feed start to the
  HTTP-serving process) remains in place; currently no producer is running.

## 18. Redis Evidence (read-only)

- db2 `dbsize` = **2**.
- `upstox*` keys: 0 · `liveprice:*`: 0 · `optchain:*`: 0.

## 19. FastAPI Evidence

- `run_fastapi.py` running (pid 28029) on **127.0.0.1:8003**.
- `/diagnostics/realtime` is auth-gated (`AUTOTRADE_API_KEY`); the key was
  intentionally **not** read/used to preserve security isolation → endpoint
  **not measured**.

## 20. React / Browser Evidence

- No tick flow existed → no WebSocket delivery to React.
- **UNMEASURABLE_FROM_CURRENT_INSTRUMENTATION** for this window.

## 21. Measured Latency (observed values only)

| Probe | Value |
|---|---|
| DNS resolution, all three hosts @07:27:56 IST | OK, < 40 ms each |
| TCP connect api.upstox.com:443 @07:28:05 | OK (≈31 ms) |
| TCP connect apiconnect.angelone.in:443 @07:28:05 | OK (≈31 ms) |
| TLS handshake api.upstox.com @07:28:06 | OK |
| TLS handshake apiconnect.angelone.in @07:28:06 | OK |

## 22. Unmeasurable Metrics (no fabrication)

- Broker tick arrival, normalization time, Redis write/pub-sub delivery,
  FastAPI processing, WebSocket delivery, React receipt/render: all
  **UNMEASURABLE_FROM_CURRENT_INSTRUMENTATION** (no tick flow, auth-gated
  diagnostics, market closed). No latency numbers are invented or claimed.

## 23. Test Results (§13, run after validation)

- `pytest tests/test_provider_abstraction.py tests/test_realtime_startup_context.py`
  → **63 passed, 2 warnings**.
- `python manage.py check` → System check identified **no issues**.
- `python manage.py makemigrations --check --dry-run` → **No changes detected**.
- `git diff --check` → exit 0 (no whitespace errors).

## 24. Existing Unrelated Failures

- Pre-existing (unchanged, not caused by this phase): 9 AI-boundary /
  shadow-sensitivity / warroom failures (`assert conf_pct == 45`-class scoring
  assertions). They do not touch the provider layer. Full suite baseline:
  1614 passed / 9 failed.

## 25. Security / Execution Isolation Confirmation

- No orders, order modifications, or cancellations. No AutoTrade, FastExec,
  paper-trade, or webhook execution.
- No token created/refreshed/replaced/deleted. No credentials deleted.
- `AUTOTRADE_API_KEY` not read; auth-gated diagnostics not accessed.
- No synthetic ticks generated; no theoretical prices substituted.
- No Git staging/commit; no destructive Git commands.
- Secrets visible in broker log dumps are redacted in this report.
- `REAL_BROKER_CALLS = 0`: only system-resolver lookups (`getent ahosts`) and
  raw TCP/TLS transport probes were used; no broker HTTP API was invoked.

## 26. Final Recommendation (based ONLY on observed evidence)

1. **Operational blocker first:** Daphne (port 8002) — the single permitted
   producer process — is **not running**. Until it is restored during market
   hours, no provider can deliver ticks and no failover can be exercised.
   (Infrastructure gap, not a broker defect.)
2. **Transport status at this instant is healthy for both providers**
   (DNS + TCP + TLS all OK). No provider-outage evidence exists *right now*.
3. **The configured failover policy is NOT activated/confirmed** — the phase
   required a minimum observation window during market hours; none was possible
   today. Per §12, `MARKET_DATA_PRIMARY`/`MARKET_DATA_SECONDARY` remain
   **unchanged** (`UPSTOX` / `ANGEL`).
4. Next: with Daphne running and market open 09:15–15:30 IST, run the read-only
   validation runbook across ≥ 2–3 sessions (ticks, freshness, failover via
   killing the primary feed, recovery, anti-flap, duplicate-free canonical
   flow), then re-grade to `LIVE_PROVIDER_VALIDATION_VERIFIED` /
   `LIVE_PROVIDER_FAILOVER_VERIFIED` / `LIVE_PROVIDER_RECOVERY_VERIFIED`.
5. Re-confirm Angel AB9019 disappears after 09:15 IST (expected PRE_MARKET_NO_DATA
   only); if AB9019 persists during the session, classify ANGEL as degraded
   with evidence.

---

## Evidence Inventory (all timestamps IST, 2026-09-16)

```
07:27  market_open = False (pre-market; NSE opens 09:15)
07:27  config: PRIMARY=UPSTOX SECONDARY=ANGEL (no env override)
07:27  ProviderManager: both ACTIVE, preferred=UPSTOX, order=[UPSTOX,ANGEL]
07:27  Upstox token absent; WS DISCONNECTED; live_ticks empty
07:27  Angel: logged_in=false, credentials configured, AB9019 x3 pre-market
07:27:56  DNS OK: api.upstox.com→172.64.147.179; apiconnect.angelone.in→103.82.178.77; assets.upstox.com→108.158.251.84
07:28:05  TCP OK :443 for all three hosts
07:28:06  TLS OK for api.upstox.com and apiconnect.angelone.in
07:28    Redis db2: dbsize=2, liveprice:=0, optchain:=0, upstox*=0
07:29    FastAPI up on :8003; Daphne :8002 NOT listening
07:30    tests 63 passed; manage.py check clean; makemigrations clean; git diff --check clean
```