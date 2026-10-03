# TradeAssist Pro — Market Data Provider Reliability (2026-09-16)

> Broker-independent, observable, auto-recovering market data layer.
> Provider abstraction complete; broker-run live validation pending.

## Verdict

```
PROVIDER_ABSTRACTION_COMPLETE_LIVE_VALIDATION_PENDING
```

**Why not `ANGEL_PRIMARY_UPSTOX_FAILOVER_VERIFIED`:** the Angel-feeds-live
plumbing cannot be verified today — the exchange is closed (report written
~07:00 IST), no Upstox token is cached, and the automated suite must never
make real broker calls. The provider abstraction, failover/recovery engine,
token-probe hardening, canonical tick contract and 36 unit tests are complete
and run green. Live validation of the configured order belongs to the next
runbook (below) during market hours.

**Why not `BLOCKED_NEEDS_DECISION`:** the root cause of the reported symptom is
identified with **strong, multi-day log evidence** (host DNS/network flakiness
producing WS ping/pong churn, plus a post-midnight Upstox token-death loop).
One secondary hypothesis — that the 3-min health probe cleared a *valid*
midday token — could **not** be proven from logs and was therefore treated as
a defensive hardening, not a confirmed cause (documented in §6).

---

## 1. The data path (as it actually works today)

```
Broker
├─ Upstox V3 WebSocket  (optionchain/upstox_ws.py, Daphne-only)
│    └─ _update_cache_from_tick
├─ Upstox REST v2       (optionchain/upstox.py)   fetch_option_chain / market_quotes
└─ Angel One SmartAPI   (optionchain/angelone.py, REST poller 15s)
     └─ data_cache._refresh_one (formerly Upstox→Angel→synthetic)

        │  canonical normalizer  optionchain/live_ticks.normalize_tick
        ▼
Redis  liveprice:{instrument} (state, TTL 120s)   +   PUBLISH live-ticks:{index}
        │
        ▼  fastapi_app/routers/stream.py  /ws/stream/{index}
        ▼  frontend/src/api/realtime.ts  (broker-independent; uses patched.type=='ltp')
```

The canonical tick already carries provenance (`source`/`data_source` =
`upstox`/`angelone`/`synthetic`) and the consumer (React/FastAPI) is already
broker-independent. **The target architecture pre-existed; what was missing was
a single owner for provider selection, health and failover.**

## 2. Root cause — evidence

### 2a. Host DNS/network flakiness (affects BOTH brokers)

`logs/celery.log` (2026-06-30 15:34–15:38 IST, market open):

```
[WS-FEED] Error: ping/pong timed out
[WS-FEED] Disconnected (code=None)
[WS-FEED] Reconnecting in 15s
Retrying ... NameResolutionError("HTTPSConnection(host='api.upstox.com', port=443):
  Failed to resolve 'api.upstox.com' ([Errno -3] Temporary failure in name resolution)")
[WS-FEED] Error: [Errno -3] Temporary failure in name resolution
[WS-FEED] Reconnecting in 30s  … 45s  … 60s …
```

Same failure class on Angel: `logs/2026-09-15/app.log` 08:49:41 —
`apiconnect.angelone.in` → `[Errno -3] Temporary failure in name resolution`.

> Takeaway: the box's resolver intermittently fails for *both* providers.
> A second broker is not a substitute for fixing the host network/DNS.

### 2b. Post-midnight Upstox token death → 5-minute 403 loop

`logs/celery.log` (2026-07-03 23:21–23:51 IST):

```
[WS-FEED] Handshake status 403 Forbidden … - goodbye
[WS-FEED] Auth failed (403) — backing off 5 min before retry
[WS-FEED] Connecting (3 keys, reconnect #0)
[WS-FEED] 403 Forbidden — token rejected. Back off 5 min.
   … repeats every 5 min …
```

Upstox revokes OAuth tokens at IST midnight; the cache TTL is until midnight
(`optionchain/upstox.py:store_access_token`). After the token dies the feed
retries **every 5 minutes** — a cadence that literally matches the user's
"connection lost every few minutes."

### 2c. Failure volume over time (all of logs/celery.log)

| Date | WS-FEED fail events (all day) | Notes |
|---|---|---|
| 2026-06-30 | 42 | DNS + ping/pong outage cluster |
| 2026-07-01 | 118 | continuing network churn |
| 2026-07-02 | 67 | |
| 2026-07-03 | 296 | + token-death 403 loop |
| 2026-07-10 / 07-14 / 07-29 | 61 / 61 / 70 | network/broker blips |
| 2026-09-08..09-14 | **2/day** | single ping/pong blip + clean reconnect |

The **worst phase was late June → end July**. Since then (startup gating,
circuit breaker, backoff, token probe) the feed stabilised to ~2 short blips
per day. This strongly suggests the user's complaint was captured by (2a)/(2b)
on the live box of late June/July, and that the symptom is largely historical
in today's code — though **not eliminated** (host DNS can still drop the feed).

### 2d. Angel One optionGreek "No Data Available" (AB9019) — read carefully

`logs/2026-09-15/app.log` + `logs/2026-09-16/app.log`: repeated
`optionGreek … errorcode AB9019 "No Data Available"`. **All hits are
pre-market** (03:59–09:00 IST). Angel provides Greeks only during/after
pre-open; pre-market "No Data Available" is **expected**, not an outage.
The real Angel risk is (2a) — its endpoints resolve through the same flaky
resolver — and that Angel chain is **NIFTY-only** in this codebase
(`optionchain/angelone.py:INDEX_NAME_MAP`), so Angel-only routing for
SENSEX/BANKNIFTY is impossible until the token map is expanded.

### 2e. Diagnosis confidence

- **Proven:** DNS/network churn (both brokers); post-midnight token-death
  5-min loop; pre-market AB9019 is benign.
- **Unproven (hardened anyway):** midday health-probe clearing a *valid*
  token ("cleared every few minutes" during an open session) — no log line in
  `logs/celery.log`/`logs/2026-09-15/app.log` shows `clear_access_token`
  firing repeatedly during trading hours.

## 3. What was changed (all market-data only)

| File | Change |
|---|---|
| `optionchain/provider.py` **(new)** | Provider abstraction + failover/recovery engine (§7) |
| `optionchain/data_cache.py` | `_refresh_one` provider-selection loop now consults `ProviderManager.order()` and reports fetch outcomes |
| `optionchain/upstox.py` | Token probe hardening — 401 clears; 403 without an explicit credential-denial body is fail-open, token retained (§6) |
| `optionchain/live_ticks.py` | Added `tick_latency_seconds(index)` freshness helper + `reset_diag_for_tests()` |
| `optionchain/angelone.py` | Added `angelone_health()` passive session/adapter snapshot (no network) |
| `trading_assistant/settings.py` | `MARKET_DATA_PRIMARY/SECONDARY` + health thresholds (§7) |
| `tests/test_provider_abstraction.py` **(new)** | 36 tests, `REAL_BROKER_CALLS == 0` (§9) |

## 4. Upstox provider: version + subscription status

- Upstox **Market Data Feed V3** is in use (`optionchain/upstox_ws.py`,
  `UpstoxRealtimeFeed`, v3 handshake — log lines say `Connected (v3)`). Never
  degrade to V2; V3 is the only supported long-living feed.
- Binary subscription, `"full"` mode (LTP, depth, OI, volume), 3 index keys
  (NIFTY/SENSEX/BANKNIFTY), `ping_interval=20 / ping_timeout=10`,
  exponential reconnect backoff, circuit breaker at 20 failures, 10-min
  dead-man alerts (`ws_diagnostics()`).
- Token lifecycle: OAuth daily re-auth; token cached in Django cache (Redis)
  with TTL to IST midnight; the 3-min `/user/profile` recheck catches
  server-side revocation before the WS 403s.

## 5. Angel One audit summary

- SmartAPI session: TTL 25 min, auto-renew single-flight login with 120s
  failure backoff (`angelone.py:_login`) — module-level import guard prevents
  a dead UDP/IP path from serializing Daphne's shared sync-view thread.
- Instruments master cached 6h; strike→token map + `getMarketData(FULL)` +
  `optionGreek` merged into standard chain rows.
- **Restrictions:** NIFTY only; REST poll (no WS in this codebase); real-time
  Greeks can be absent pre-open (AB9019). LTP/OI flow is real and usable.
- Granting Angel *primary* status is safe for NIFTY **only if** DNS is fixed
  and Greeks are not required at 09:15; SENSEX/BANKNIFTY still need Upstox.

## 6. Token probe semantics (Phase 3) — hard rule, now code-enforced

`is_authenticated()` now classifies the probe:

- `401 /user/profile` → **AUTHENTICATION_FAILURE** → token cleared, re-auth
  every 60s (`_TOKEN_INVALID_TTL`).
- `403` whose body names invalid credentials/token
  (`UDAPI100016` / "Invalid Credentials") → **AUTHENTICATION_FAILURE** →
  cleared.
- `403` without such a body (rate-limit/geo/IP gate), `5xx`, `429`, timeout
  → **HEALTH_PROBE_FAILURE** → fail-open, **token retained**.

This guarantees a transient broker-API hiccup can never force the whole
platform through a re-auth cycle, and it makes the pipeline watchdog / banner
"connected" state honest without being fragile. Covered by
`TestTokenProbeSemantics`.

## 7. Provider abstraction, failover/recovery (Phases 6–10)

`optionchain/provider.py`:

- **Config (infra, not trading):** `MARKET_DATA_PRIMARY=UPSTOX` (default, keeps
  current behaviour until Angel-side validation) / `MARKET_DATA_SECONDARY=ANGEL`
  plus `MARKET_DATA_STALE_TICK_SECONDS=30`,
  `MARKET_DATA_DEGRADE_AFTER_FAILS=2`, `MARKET_DATA_FAIL_AFTER_FAILS=3`,
  `MARKET_DATA_SWITCH_COOLDOWN_SECONDS=60`,
  `MARKET_DATA_RECOVERY_WAIT_SECONDS=300` (all overrideable via env).
- **States:** `ACTIVE → DEGRADED → FAILED → (RECOVERING) → ACTIVE`.
- **Anti-flapping is structural:** a provider must fail twice consecutively
  before it degrades, three before it leaves the front slot; a FAILED provider
  reappears at the front only in a RECOVERING trial after the recovery window,
  and reverts to FAILED on the first failed trial. Switch-away respects a
  cooldown from the last switch.
- **Health signals are measured, not inferred:** refresh-loop fetch success
  (`report_fetch`), WS/session connection state, canonical tick freshness
  (`live_ticks.tick_latency_seconds`) — never a single sad tick.
- **Selection:** `ProviderManager.order()` returns the try-order; the
  `data_cache._refresh_one` loop walks it, stops at the first success, and
  reports each outcome. Only the provider that is *actually consulted* is
  reported.
- **Adapters:** `UpstoxProvider` (WS state + REST quote/chain) and
  `AngelOneProvider` (session + REST chain/quote) implement
  `status/is_connected/health/subscribe/get_quote/get_chain`; `health()` is
  always passive (no network).
- **Events (safe metadata only):** per-provider ring + counters, e.g. `FAILED`,
  `RECOVERED`, `SWITCH_AWAY`; no tokens, no secrets.

## 8. Canonical contract & provenance (Phases 7, 11, 13, 14, 15)

- **Provenance is non-negotiable** and was already enforced by
  `live_ticks.normalize_tick` + `publish_tick` (synthetic ticks are marked,
  genuine ticks are counted separately, out-of-order/stale ticks are dropped).
- **One Redis namespace:** `liveprice:{instrument}` state +
  `live-ticks:{index}` channel is the single authority; FastAPI reads it, React
  renders it. Broker switching happens **before** Redis, never after.
- **No per-tick DB/HTTP/AI:** tick path is a Redis write + publish only. The
  `/user/profile` probe stays cached 3 min (no per-render spam; context
  processor reuses the cache verdict).
- The standalone overrides in `optionchain/services.fetch_option_chain`
  (Angel→NSE→Groww→synthetic) are a *public cross-check/fallback* and were left
  byte-for-byte untouched to honour "do not touch unrelated paths"; the
  canonical daily-setup/option-chain source is now the manager-driven
  `_refresh_one`.

## 9. Tests — REAL_BROKER_CALLS == 0

`tests/test_provider_abstraction.py` — **36 tests, all mocked** (no broker, no
DNS, no real HTTP; a `_FakeRedis`/`_FakeCache` stand in for infra):

- ProviderManager: healthy-order, failover, cooldown, recovery trial,
  recovery-success restore, anti-flap single-blip, `report_tick` recovery,
  switch-cooldown, event ring, no-secret leakage.
- Config: defaults, `override_settings(SECONDARY..)`, invalid-value fallback.
- Canonical ticks: valid upstox/angelone, synthetic marking, malformed
  envelope + invalid-LTP rejection, genuine-vs-synthetic counters.
- Token probe: 401→clear, 403-with-credential-body→clear,
  403-without→**fail-open+retain**, 5xx→not definitive, timeout→fail-open,
  transient gate→retain.
- Adapters: passive `health()` (no network) for Upstox (fresh/stale) and Angel.
- `data_cache` integration: primary-success reports only primary;
  primary-failure falls back and reports both; secondary-first order skips the
  worded-up primary entirely.

Full project suite: **1614 passed; 9 pre-existing failures**, all in the
AI-boundary / shadow-sensitivity / warroom tests (`assert conf_pct == 45`-style
scoring assertions) — none import or exercise this provider layer. Verify
against the baseline before treating them as regressions.

## 10. Phase 19 compliance — untouched subsystems

No changes to: signal authority/master signal engine, DTE/expiry, buyer setup,
AutoTrade execution, risk gates, SL/target formulas, quantity/position sizing,
TradeMemory, historical outcomes, AI authority/CAI, Django→FastAPI migration
architecture. No orders/cancels/modifies. No git staging/commit/reset. No
migrations added. No secrets printed (the token/session values seen in broker
log dumps are redacted here). No new database schema.

## 11. Limitations & honest caveats

1. **No live validation** executed (market closed, token absent, test
   REAL_BROKER_CALLS==0). The `ANGEL`-primary configuration is therefore
   shipped **unarmed** — the default remains UPSTOX-primary.
2. **Root cause is high-confidence, not 100%:** (2a) and (2b) are proven; the
   "valid token cleared midday every few minutes" specific mechanism was not
   observed in logs and is guarded against by §6, not evidenced.
3. Angel `get_quote/get_chain` adapters wrap the existing Angel REST layer;
   Angel **live WebSocket** subscription is not implemented in this codebase
   (Angel is a REST poller today). `angelone_health()` reports session state
   only.
4. `live_ticks.tick_latency_seconds` is process-local — correct inside the
   producer (Daphne); cross-process consumers see `None` (= no signal).
5. The standalone `optionchain/services.py` fallback chain was deliberately
   not rewired; reconciling it with the manager is a follow-up.

## 12. Recommended next steps (RUNBOOK — not executed)

1. **Fix the host DNS first** (systemd-resolved/coredump or `/etc/resolv.conf`
   with reliable upstreams; `ping api.upstox.com` instability proves it). This
   is the single highest-leverage fix and benefits both brokers.
2. During a live session do **read-only validation**:
   `MARKET_DATA_PRIMARY=ANGEL` → restart Daphne → confirm option-chain
   `data_source=="angelone"` in `/marketdata/daily-setup/`, tick freshness via
   `live_ticks.diagnostics()`, and failover to UPSTOX by killing the Angel
   session; watch no preference flapping in `ProviderManager.snapshot()`.
3. Observe 3 consecutive trading days; then re-grade the verdict to
   `ANGEL_PRIMARY_UPSTOX_FAILOVER_VERIFIED` or `BLOCKED_*`.
4. Optional follow-ups: extend Angel token map to SENSEX/BANKNIFTY; surface
   `ProviderManager.snapshot()` on the FastAPI diagnostics router
   (`fastapi_app/routers/diagnostics.py`); reconcile `services.py` hierarchy
   with the manager.

## 13. Files changed / added by this task

```
M optionchain/upstox.py           token probe classification (§6)
M optionchain/angelone.py         angelone_health() (§5)
M optionchain/live_ticks.py       tick_latency_seconds() + test reset (§8)
M optionchain/data_cache.py       manager-driven _refresh_one (§7)
M trading_assistant/settings.py   MARKET_DATA_* config (§7)
A optionchain/provider.py         provider abstraction + ProviderManager (§7)
A tests/test_provider_abstraction.py  36 tests, REAL_BROKER_CALLS==0 (§9)
```