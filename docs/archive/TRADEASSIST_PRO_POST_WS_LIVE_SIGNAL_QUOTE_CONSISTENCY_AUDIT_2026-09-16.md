# TRADEASSIST PRO — POST-WS-REPAIR LIVE SIGNAL & QUOTE CONSISTENCY AUDIT

**Audit ID:** TRADEASSIST_PRO_POST_WS_LIVE_SIGNAL_QUOTE_CONSISTENCY_AUDIT_2026-09-16
**Date:** 2026-09-16 (Wed)
**Audit Window:** 09:15–11:35 IST (market open)
**Mode:** READ-ONLY forensic audit. No fixes, no broker calls, no restarts, no DB writes, no git operations.

---

## 1. Audit Objective & Scope

**Objective:** Verify that canonical TREND/MAIN signal generation and buyer-quote pipeline remain internally consistent after the Upstox WS tick-path repair, by cross-checking signal spot, option premium, entry zone, SL/T1/T2, and exit telemetry against live and cached sources.

**Scope:** Canonical TREND/MAIN signals only (942 NIFTY PE, 943 SENSEX PE). Supporting engines (SCALP/VOLPROFILE/SMARTMONEY/NIGHTPLAN) and research (HARMONICS) excluded from canonical population.

**Conclusion:** OBSERVED — Audit scope defined and executed against canonical population.

---

## 2. Infrastructure Precheck

Current stack (post-reboot 10:58 IST, guardian restart 11:10:52 IST):
- **Daphne PID 6767** — `python3.10 -m daphne -b 0.0.0.0 -p 8002 trading_assistant.asgi:application` (started 11:10:52)
- **Celery PID 6822 + pool 6916/6919/6929/6936/6938** — `-A trading_assistant worker -B` (started 11:10:57)
- **FastAPI PID 6894** — `run_fastapi.py` on port 8003 (started 11:11:01)
- **Vite PID 6985** — port 3000 (started 11:11:06)
- **Redis PID 727** — db2, prefix `ta:1:`, 157 keys
- **Upstox token** — `ta:1:upstox_access_token` present, TTL ~46026s

| Check | Result | Evidence |
|---|---|---|
| Redis connectivity | PASS | PONG on db2, 157 keys |
| Upstox token | PRESENT | `ta:1:upstox_access_token` (TTL 46026s) |
| `/tmp/daphne.log` | MISSING | File absent post-reboot |
| `/tmp/opencode/ws_validation/` | MISSING | Directory absent |
| Live WS heartbeat | ABSENT | django.log "No genuine LTP" at 11:19; exguard:cb:ws OPEN 24 trips |

**Conclusion:** OBSERVED — Infrastructure restarted post-reboot; Redis/token/present; `/tmp/daphne.log` missing; WS feeds empirically down.

---

## 3. Startup Gate Analysis (`startup_context.py`)

**Gate code (observed):**
- `_SERVING_TOKENS = {"daphne", "uvicorn", "gunicorn", "hypercorn"}` (line 62)
- `_serving_process(basename)` returns `True` if: `basename.startswith("daphne")` OR `basename in _SERVING_TOKENS` OR `any(str(t) in _SERVING_TOKENS for t in sys.argv)` (lines 94-99)
- `realtime_services_allowed()` returns `True` when any of the above conditions hold (line 130)

**For `-m daphne` invocation (`python3.10 -m daphne ...`):**
- `sys.argv` contains `"daphne"` → `any(str(t) in _SERVING_TOKENS for t in sys.argv)` = **True**
- `_serving_process("python3.10")` = **True**
- `realtime_services_allowed()` = **True**

**CRITICAL FINDING:** The `-m daphne` form **PASSES** the startup gate because `sys.argv` contains the token `"daphne"` which is in `_SERVING_TOKENS`. The earlier audit (`TRADEASSIST_PRO_UPSTOX_WS_TICK_PATH_REPAIR_AND_VALIDATION_2026-09-16.md`) concluded `-m daphne` was a feed-disabling bug — **this conclusion is INCORRECT** based on the actual `startup_context.py` code at revision current on disk.

**Implication:** Feeds are down for a reason OTHER than the `-m daphne` argv gate. The gate is satisfied; feeds fail to start/connect upstream of this gate (likely Upstox WS connection/auth or another gating layer). Root cause of feed downtime remains UNKNOWN.

**Conclusion:** MISMATCH — Earlier audit's `-m daphne` bug conclusion contradicted by actual `startup_context.py` gate code; feed downtime cause unresolved.

---

## 4. WS Circuit Breaker & Feed Status

**Observable state at audit time (11:35 IST):**
- `exguard:cb:ws` — `{"state": "OPEN", "tripped_at": 1789545900.8775804, "reason": "No index has a fresh WS heartbeat", "trips": 24}`
- `ta:1:all_indices_v2:stale` key present (compressed, marked stale)
- django.log lines 618–647 (11:19–11:35): repeated "No genuine LTP for NIFTY 23200 PE — trades marked stale (feed down/stale and no authentic REST quote)"
- `CircuitBreaker[ws] TRIPPED (trip #2)` at 11:35:00.679 (django.log line 2515)
- Zero live-ticks pubsub channels; 1 ambiguous `liveprice:*` key count

**Historical WS path verification (prior audit):**
- WS repair verified 10:11–10:20 IST (Daphne PID 14774, prior doc)
- `django.log` line ~10:50:39: `[WS-FEED] Connecting (105 keys reconnect #1) / Connected (v3) 105 instruments subscribed`
- `django.log` line ~10:52:02: last pre-reboot log entry

**Timeline:**
- 10:11–10:20: WS path VERIFIED working (105 instruments subscribed)
- 10:50:39–40: WS-FEED connected, 105 instruments subscribed (pre-reboot)
- 10:58:08: Machine reboot (6th reboot of day)
- 11:10:52: Guardian restarts Daphne with `-m daphne`
- 11:19: Stale warnings begin
- 11:25: Circuit breaker trips (exguard shows 24 cumulative trips)
- 11:35: Circuit breaker trip #2 confirmed, "No index has a fresh WS heartbeat"

**Conclusion:** BLOCKED — WS live tick path is NOT operational at audit time; circuit breaker OPEN with 24 trips; feeds down since 11:10 guardian restart; earlier WS-verified window (10:11–10:20) predates canonical signals 942/943.

---

## 5. Canonical Signal Population (TREND/MAIN)

Today's 15 TradeSignal rows filtered to `strategy_source=TREND` AND `signal_type=MAIN`:

| ID | Index | Direction | Confidence | Score | Spot | Strike | Entry Lo | Entry Hi | SL | T1 | T2 | Outcome | Generated (IST) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 942 | NIFTY | PE | HIGH | 78 | 23194.85 | 23200 | 147.9 | 160.2 | 126.3 | 184.9 | 209.5 | PENDING | 09:31:49 |
| 943 | SENSEX | PE | MEDIUM | 64 | 74229.48 | 74200 | 292.2 | 316.5 | 267.8 | 340.0 | 368.4 | LOSS | 09:34:17 |

All other 13 rows are SCALP/SMARTMONEY/NIGHTPLAN (supporting) or HARMONICS (research) — excluded from canonical population per audit scope.

**Signal 942 (NIFTY PE):** `reason` cites "PCR 0.79 shows excess call writing — bearish positioning from institutional writers. 6 bearish signal(s) align." Pattern "Strong Signal", grade A, VIX 15.0.

**Signal 943 (SENSEX PE):** `reason` cites "Near expiry (1d) — premiums decay fast. Book at T1, do not hold for T2. 7 bearish signal(s) align." Pattern "Tradable Setup", grade B, VIX 13.4. `failure_reason = SL_HIT`.

**Conclusion:** VERIFIED — Canonical TREND/MAIN population confirmed: exactly 2 signals (942, 943).

---

## 6. Signal 942 (NIFTY PE) — Full Provenance

**Generation:** `generated_at = 2026-09-16 04:01:49.044907+00:00` = **09:31:49 IST**

**Spot cross-check:**
- Signal spot: 23194.85
- MarketState price.ltp at 09:31:55: 23192.3 (observed_at 09:31:52, FRESH, source=optionchain.data_cache)
- Divergence: 23194.85 − 23192.3 = 2.55 (0.011%) → **CONSISTENT**

**Option premium cross-check:**
- Direct Upstox LTP (line 146440, 09:31:48.602): `NIFTY CE=182.7 PE=155.1`
- data_cache atm_pe_ltp (MarketState @ 09:31:55): 155.05 (observed_at 09:31:52, FRESH, source=upstox)
- Divergence: 155.1 − 155.05 = 0.05 (0.03%) → **CONSISTENT**

**Entry zone / SL / T1 / T2 derivation:**
- Prem ≈ 155.05 (data_cache, FRESH, matches direct LTP)
- Entry 147.9 = 155.05 × 0.954; Entry 160.2 = 155.05 × 1.033 → brackets prem ±4%
- SL 126.3 = 155.05 × 0.815
- T1 184.9 = 155.05 × 1.192; T2 209.5 = 155.05 × 1.351
- All derived from prem ≈155.05, which matches direct LTP 155.1 → **CONSISTENT**

**Paper execution trace (299-301):**
- 299: NIFTY 23200 PE, TIMESTOP, entry 155.05, exit 149.55, pnl −357.50 (created 04:01:57 UTC = 09:31:57 IST)
- 300: NIFTY 23200 PE, TIMESTOP, entry 155.05, exit 150.10, pnl −321.75 (created 04:01:57 UTC = 09:31:57 IST)
- 301: NIFTY 23200 PE, TIMESTOP, entry 155.05, exit 144.25, pnl −702.00 (created 04:02:06 UTC = 09:32:06 IST)
- Exit telemetry: REAL_LIVE upstox ticks (received_at present, age 0.18–0.98s), NSE_FO|56980/56981
- Paper fills at 155.05 match signal prem 155.05 → **CONSISTENT**

**Signal outcome:** PENDING (not yet resolved; `resolved_at = None`, `exit_price = None`, `pnl_pct = None`).

**Conclusion:** VERIFIED — Signal 942's spot, premium, entry zone, SL, T1, T2 all cross-check consistently against direct Upstox LTP and data_cache; paper fills match signal prem.

---

## 7. Signal 943 (SENSEX PE) — Full Provenance

**Generation:** `generated_at = 2026-09-16 04:04:17.172833+00:00` = **09:34:17 IST**

**Spot cross-check:**
- Signal spot: 74229.48
- MarketState price.ltp at 09:34:01 (line 147856): 74229.48 (observed_at 09:33:49, FRESH, source=optionchain.data_cache)
- Divergence: 0.00 (exact match) → **CONSISTENT**

**Option premium cross-check — CRITICAL MISMATCH:**
- Direct Upstox LTP (line 148233, 09:34:16.275): `SENSEX CE=327.9 PE=343.1`
- data_cache atm_pe_ltp (MarketState @ 09:34:01, line 147856): 304.35 (observed_at 09:33:49, FRESH, source=upstox)
- **Divergence: 343.1 − 304.35 = 38.75 (12.7%)** → **MISMATCH**
- The direct live PE LTP (343.1) is 12.7% ABOVE the cached PE LTP (304.35) used to build the signal.

**Entry zone / SL / T1 / T2 derivation:**
- Prem ≈ 304.35 (data_cache, FRESH, but 12.7% below direct LTP)
- Entry 292.2 = 304.35 × 0.960; Entry 316.5 = 304.35 × 1.040 → brackets prem ±4%
- SL 267.8 = 304.35 × 0.880
- T1 340.0 = 304.35 × 1.117; T2 368.4 = 304.35 × 1.210
- **All derived from prem ≈304.35, which is 12.7% BELOW the live market PE LTP of 343.1.**
- The entry zone (292.2–316.5) does NOT encompass the live market PE premium (343.1).

**Paper execution trace (302/303):**
- 302: SENSEX 74200 PE, SL, entry 296.75, exit 257.95, pnl −776.00 (created 04:04:17 UTC = 09:34:17 IST)
- 303: SENSEX 74200 PE, SL, entry 296.75, exit 257.95, pnl −776.00 (created 04:04:17 UTC = 09:34:17 IST)
- Paper fills at 296.75 are within the stale entry zone (292.2–316.5) but BELOW the live PE LTP (343.1).

**Signal outcome:** LOSS, `exit_price = 267.8` (= SL level), `pnl_pct = -12.0%`, `resolved_at = 2026-09-16 04:26:37.465334+00:00` = **09:56:37 IST**, `failure_reason = SL_HIT`.

**Resolution note (DB):** "SL HIT LIVE at 09:56 IST: LTP ₹258 ≤ SL ₹268. P&L: -12.0%"

**Exit telemetry discrepancy:** Resolution note claims "SL HIT LIVE" but exit telemetry (lines above) shows exit LTP 257.95 backed by a **FRESH_CACHE** upstox quote (BSE_FO|867901, age 31.885s, `received_at = NULL`). Not a live WS tick.

**Conclusion:** MISMATCH — Signal 943's premium anchor (304.35 from data_cache) diverges 12.7% from direct Upstox LTP (343.1) at signal generation; entry zone does not encompass live market; resolution note says "LIVE" but exit telemetry shows FRESH_CACHE provenance (received_at=NULL).

---

## 8. Option Quote Source Divergence (943 Premium Anchor)

**Summary of the 943 quote divergence:**

| Source | PE LTP | Observed At | Freshness | Source Label |
|---|---|---|---|---|
| Direct Upstox REST (signal LTP) | 343.1 | 09:34:16.275 | Live | Upstox direct |
| data_cache ATM PE (MarketState) | 304.35 | 09:33:49 | FRESH | optionchain.data_cache |

- Time gap: 27 seconds (09:33:49 → 09:34:16)
- PE premium moved +38.75 (+12.7%) in 27s on a relatively flat SENSEX (+0.30% per MarketState)
- data_cache marked FRESH despite being 12.7% below live → **FRESH flag inconsistent with actual staleness**
- Signal built on data_cache value (304.35); direct LTP (343.1) not used for signal construction

**Possible causes (UNRESOLVED):**
1. data_cache returned stale data marked FRESH (cache bug)
2. data_cache and direct Upstox subscribing to different strike/expiry (both cite 74200, 17-SEP-2026 per MarketState)
3. Rapid market move in PE premium (unlikely on flat index, but possible)
4. data_cache using a different calculation basis (implied vol, interest rate)

**No definitive root cause determined** from available logs. The `optionchain.data_cache` source label is `upstox`, and the MarketState options block shows `chain_source = 'upstox'` (observed_at 09:33:49), so the data_cache itself claims Upstox origin but the value diverges from the direct Upstox REST call.

**Conclusion:** MISMATCH — 12.7% PE premium divergence between data_cache (marked FRESH) and direct Upstox REST; root cause unresolved; FRESH flag inconsistent with observed staleness.

---

## 9. Spot Price Cross-Check

| Signal | Signal Spot | MarketState spot (data_cache) | Divergence | Result |
|---|---|---|---|---|
| 942 (NIFTY) | 23194.85 | 23192.3 (obs 09:31:52) | 2.55 (0.011%) | VERIFIED |
| 943 (SENSEX) | 74229.48 | 74229.48 (obs 09:33:49) | 0.00 | VERIFIED |

Both signal spots match the data_cache MarketState spot exactly or within 0.011%.

**Conclusion:** VERIFIED — Signal spot values cross-check consistently against data_cache MarketState spot for both canonical signals.

---

## 10. Buyer Setup Consistency

The buyer_setup is a pure adaptor (per canonical doc `TRADEASSIST_PRO_CANONICAL_IMPLEMENTATION_2026-09-14.md`), consuming market data (VIX, PCR, max pain, ATM premium) and producing entry/SL/T1/T2 values.

**Signal 942 buyer_setup consistency:**
- VIX 15.0, PCR 0.79, max_pain 23300, ATM PE 155.05 → entry 147.9–160.2, SL 126.3, T1 184.9, T2 209.5
- All values derived from ATM PE 155.05 (matches direct LTP 155.1) → **CONSISTENT**

**Signal 943 buyer_setup consistency:**
- VIX 13.4, PCR 0.92, max_pain 74400, ATM PE 304.35 → entry 292.2–316.5, SL 267.8, T1 340.0, T2 368.4
- Values derived from ATM PE 304.35 (12.7% below direct LTP 343.1) → **INCONSISTENT** (buyer_setup built on stale premium)

**MarketState signal_context discrepancy:**
- MarketState @ 09:34:01: `master_direction = 'NEUTRAL'`, `quality_grade = 'D'` (line 147856)
- Signal 943 actual: `confidence = MEDIUM`, `confidence_score = 64`, `grade = B`
- The MarketState signal_context showed NEUTRAL/D at the same timestamp, while the signal engine produced a MEDIUM/B PE signal → **TIMING/CACHE MISMATCH** (MarketState signal_context lagged or diverged from the actual signal generation)

**Conclusion:** MISMATCH — Signal 943's buyer_setup built on stale premium (304.35 vs live 343.1); MarketState signal_context (NEUTRAL/D) diverged from actual signal (MEDIUM/B) at generation time.

---

## 11. Signal Timing & Generation Sequence

**Signal 942 timeline:**
- 09:31:33: Orderflow bars saved (102 rows)
- 09:31:38: Orchestrator conf=70, News fetch (80 articles)
- 09:31:40: VPIE session reset, algo engine entries
- 09:31:45: HARMONICS saved BANKNIFTY CE 55900 @ 801.5 (research, not canonical)
- 09:31:48.602: Signal LTP from Upstox direct — NIFTY CE=182.7 PE=155.1
- 09:31:49.045: **Signal saved: NIFTY PE [HIGH] score=78 VIX=15.0 grade=A**
- 09:31:57.041: paper_trade_signal: 2 trades created for NIFTY 23200PE (299-301)

**Signal 943 timeline:**
- 09:33:49: data_cache ATM PE LTP observed (304.35)
- 09:34:01: MarketState built (SENSEX spot 74229.48, ATM PE 304.35, signal_context NEUTRAL/D)
- 09:34:09: Signal LTP from Upstox direct — NIFTY CE=185.8 PE=150.2 (NIFTY rescan, no save)
- 09:34:16.275: Signal LTP from Upstox direct — SENSEX CE=327.9 PE=343.1
- 09:34:17.182: **Signal saved: SENSEX PE [MEDIUM] score=64 VIX=13.4 grade=B**
- 09:34:17.308: paper_trade_signal: 2 trades created for SENSEX 74200PE (302/303)

**Timing deltas:**
- 942: LTP fetch (09:31:48.602) → signal save (09:31:49.045) = 0.443s → paper trades (09:31:57) = 7.99s after LTP fetch
- 943: LTP fetch (09:34:16.275) → signal save (09:34:17.182) = 0.907s → paper trades (09:34:17.308) = 1.03s after LTP fetch

**Signal generation rate:** Both signals generated within ~3 minutes of each other; paper trades created within ~2s of signal save.

**Conclusion:** VERIFIED — Signal timing and paper-trade creation sequence consistent; LTP fetch-to-signal-save latency <1s for both signals.

---

## 12. Paper AutoTrade Execution Trace (297–327)

**Canonical-linked paper trades:**

| ID | Index | Strike | Type | Status | Exit Reason | Entry | Exit | Pnl | Created (IST) | Exit Telemetry |
|---|---|---|---|---|---|---|---|---|---|---|
| 297 | NIFTY | 23250 | PE | CLOSED | MANUAL | 146.55 | 160.15 | +1768 | 09:19 | N/A (companion) |
| 298 | NIFTY | 23200 | CE | CLOSED | TIMESTOP | 183.05 | 184.25 | +78 | 09:31 | REAL_LIVE (age 0.24s) |
| 299 | NIFTY | 23200 | PE | CLOSED | TIMESTOP | 155.05 | 149.55 | −357.50 | 09:31 | REAL_LIVE (age 0.64s) |
| 300 | NIFTY | 23200 | PE | CLOSED | TIMESTOP | 155.05 | 150.10 | −321.75 | 09:31 | REAL_LIVE (age 0.18s) |
| 301 | NIFTY | 23200 | PE | CLOSED | TIMESTOP | 155.05 | 144.25 | −702.00 | 09:32 | REAL_LIVE (age 0.28s) |
| 302 | SENSEX | 74200 | PE | CLOSED | SL | 296.75 | 257.95 | −776.00 | 09:34 | **FRESH_CACHE** (age 31.9s, received_at=NULL) |
| 303 | SENSEX | 74200 | PE | CLOSED | SL | 296.75 | 257.95 | −776.00 | 09:34 | **FRESH_CACHE** (age 31.9s, received_at=NULL) |
| 304 | NIFTY | 23200 | PE | CLOSED | TIMESTOP | 145.00 | 148.70 | +240.50 | 09:34 | REAL_LIVE (age 0.98s) |
| 305 | NIFTY | 23200 | PE | CLOSED | MANUAL | 135.75 | 143.90 | +529.75 | 09:57 | REAL_LIVE |

**Companion CE trades (298):** NIFTY 23200 CE TIMESTOP +78, exit LTP 184.25 (REAL_LIVE, age 0.24s, NSE_FO|56980). This is the CE companion to signal 942's PE position.

**Telemetry provenance summary:**
- NIFTY exits (298-301, 304-305): REAL_LIVE upstox ticks (received_at present, age 0.18–0.98s)
- SENSEX exits (302/303): FRESH_CACHE upstox quote (BSE_FO|867901, age 31.885s, received_at=NULL)
- NIFTY 23200 PE (304): REAL_LIVE (age 0.977s, NSE_FO|56981)
- BANKNIFTY (306/307): REAL_LIVE

**Key observation:** Signal 943's SENSEX exits (302/303) were backed by FRESH_CACHE quotes (not live WS ticks), while Signal 942's NIFTY exits (299-301) were backed by REAL_LIVE upstox ticks during the WS-verified window (10:11-10:20).

**Conclusion:** MISMATCH — SENSEX exits (302/303) backed by FRESH_CACHE (age 31.9s, received_at=NULL) vs NIFTY exits (299-301) backed by REAL_LIVE ticks; exit quote provenance differs between the two canonical signals.

---

## 13. SL/Target Forensic & Exit Trigger Telemetry

**Signal 943 SL forensic:**
- Signal SL: 267.8 (= 304.35 × 0.88)
- Actual exit LTP: 257.95 (FRESH_CACHE, BSE_FO|867901, age 31.885s)
- SL triggered: 257.95 ≤ 267.8 → YES
- Exit price recorded in signal: 267.8 (= SL level, NOT actual exit LTP 257.95)
- pnl_pct: −12.0% = (267.8 − 304.35) / 304.35 (computed on SL level, not actual exit)
- Actual P&L on paper trade: −776.00 = (257.95 − 296.75) × 20 (lot size) = −38.8 × 20 = −776

**Signal 943 resolution note discrepancy:**
- DB resolution_note: "SL HIT LIVE at 09:56 IST: LTP ₹258 ≤ SL ₹268"
- Exit telemetry: FRESH_CACHE quote, received_at=NULL, age 31.885s → NOT a live WS tick
- **"LIVE" in resolution_note is misleading** — the exit quote was FRESH_CACHE, not WS LIVE

**Signal 942 SL/T1/T2 status (PENDING):**
- SL 126.3, T1 184.9, T2 209.5
- Current PE LTP (last known from signal time): 155.1
- Signal still PENDING as of audit time; no exit triggered

**Conclusion:** MISMATCH — Signal 943's resolution_note claims "SL HIT LIVE" but exit telemetry shows FRESH_CACHE provenance (received_at=NULL); signal exit_price records SL level (267.8) not actual exit LTP (257.95); pnl_pct computed on SL level not actual exit.

---

## 14. Missing-Signal Classification & Confidence Gates

**Confidence gate: 62% floor** (signals with conf < 62% are skipped).

**Gaps in canonical TREND signals between 09:31 and 10:52:**

| Time (IST) | Event | Classification |
|---|---|---|
| 09:31:52 | BANKNIFTY PE skipped (conf 36% < 62%) | Confidence gate |
| 09:31:55 | SENSEX PE skipped (conf 52% < 62%) — NOTE: 943 had conf 64, which passed | Confidence gate |
| 09:31:55 | BANKNIFTY NEUTRAL conf=45 | No signal (below floor) |
| 09:35:04 | NIFTY PE skipped (conf 53% < 62%) | Confidence gate |
| 09:56:49 | NIFTY PE skipped (conf 18%); SENSEX PE skipped (conf 18%) | Confidence gate (AI AGREE: Claude+Gemini NEUTRAL) |
| 10:00:00 | No signal for all 3 indices (NEUTRAL/no cache data) | No signal |
| 10:02:00 | Orchestrator [NIFTY] failed: **database is locked** | Infrastructure error |
| 10:05:00 | No signal for all 3 indices | No signal |
| 10:25:16 | BANKNIFTY CE skipped (conf 0% < 62%) | Confidence gate |
| 10:28:00 | Orchestrator [SENSEX] failed: **database is locked** | Infrastructure error |
| 10:50:26 | OI snapshot skipped (feed 999s old) | Stale feed |

**No canonical TREND signals generated after 943 (09:34) until 10:50 SMARTMONEY saves (not canonical).**

**DB locked errors:** Two instances (10:02 NIFTY, 10:28 SENSEX) — SQLite corruption prevents orchestrator writes. This correlates with the known SQLite integrity issue.

**Conclusion:** OBSERVED — Confidence gate (62% floor) and DB-locked errors explain the absence of canonical TREND signals between 09:34 and 10:50; no structural signal-generation defect identified.

---

## 15. Infrastructure Interruption Correlation

**Feed downtime vs signal times:**

| Period | WS Path | Canonical Signals | Notes |
|---|---|---|---|
| 09:15–09:34 | REST-based (data_cache) | 942, 943 generated | Signals built on data_cache (REST-fed) premiums |
| 09:34–10:11 | Unknown (data_cache only) | No canonical TREND | Confidence gate + stale data |
| 10:11–10:20 | **VERIFIED WORKING** (105 instruments) | No canonical TREND | WS live ticks available; exits 298-301 REAL_LIVE |
| 10:20–10:58 | Data_cache (pre-reboot) | No canonical TREND | WS-FEED connected 10:50:39 |
| 10:58:08 | **Machine reboot** | — | 6th reboot of day |
| 11:10:52 | **Guardian restart, feeds DOWN** | — | Daphne `-m daphne`; gate passes but feeds don't run |
| 11:19–11:35 | **DOWN** (circuit breaker OPEN) | — | Stale warnings; "No genuine LTP" |

**Critical finding:** Canonical signals 942/943 were generated at 09:31/09:34, **before** the WS-verified window (10:11–10:20). Therefore, the post-WS-repair live tick path was NOT exercised during canonical signal generation. The signals were built on data_cache (REST-fed) premiums, not WS live ticks.

**Implication:** The audit cannot confirm whether WS live ticks would have produced different signal values at generation time, because no canonical signals were generated during the WS-verified window.

**Conclusion:** BLOCKED — Canonical signals 942/943 predate the WS-verified window; post-repair live tick path not exercised during signal generation; infrastructure interruption (reboot 10:58, feeds down 11:10) prevents live validation at audit time.

---

## 16. SQLite Integrity & Safety

**Integrity check (observed):**
- `PRAGMA quick_check` → Error: "database disk image is malformed (11)"
- `PRAGMA integrity_check` → pages 53408–53415 `btreeInitPage()` error code 11
- db.sqlite3 WAL files present; DB writes occurred until ~10:52

**Readability test:**
- `accounts_tradesignal` (15 rows today) → **READABLE** ✓
- `autotrade_autotrade` (18 rows today) → **READABLE** ✓
- `marketdata.HistoricalOptionSnapshot` → empty (BHAV not populated)

**Integrity-recovery audit doc:** `TRADEASSIST_PRO_SQLITE_INTEGRITY_RECOVERY_FORENSIC_AUDIT_2026-09-16.md` EXISTS (created 12:00 IST). Contains findings on SQLite corruption but no repair attempted.

**Repair attempted:** NO. Per audit mandate: "SQLite safety (no repair)".

**DB-locked errors:** Two instances (10:02 NIFTY, 10:28 SENSEX) in celery orchestrator — SQLite corruption prevents concurrent writes.

**Conclusion:** OBSERVED — SQLite integrity still malformed (btreeInitPage code 11); key tables readable; no repair attempted per mandate; DB-locked errors correlate with corruption.

---

## 17. Loss Analysis (Signal 943)

**Signal 943 P&L breakdown:**

| Metric | Value | Source |
|---|---|---|
| Signal confidence | MEDIUM (64) | TradeSignal DB |
| Entry zone | 292.2–316.5 | Derived from ATM PE 304.35 |
| Paper fill (302/303) | 296.75 | AutoTrade DB |
| Signal SL | 267.8 | = 304.35 × 0.88 |
| Actual exit LTP | 257.95 | FRESH_CACHE (BSE_FO\|867901) |
| Exit price recorded | 267.8 | = SL level (not actual LTP) |
| pnl_pct (signal) | −12.0% | = (267.8 − 304.35)/304.35 |
| Paper P&L (302/303) | −776.00 each | = (257.95 − 296.75) × 20 |
| Outcome | LOSS | TradeSignal DB |
| Resolution time | 09:56:37 IST | 22 min after generation |

**Loss attribution:**
1. **Premium anchor error:** Signal built on ATM PE 304.35 (data_cache), 12.7% below direct LTP 343.1 → entry zone too low
2. **Exit quote staleness:** Exit backed by FRESH_CACHE quote (age 31.9s, received_at=NULL), not live WS tick
3. **Resolution note inaccuracy:** "SL HIT LIVE" claim contradicted by FRESH_CACHE exit telemetry
4. **Signal exit_price vs actual exit:** Signal recorded exit_price=267.8 (=SL), but actual exit LTP was 257.95

**Loss magnitude:** −12.0% signal pnl_pct; −776 per lot on paper trades (2 lots = −1552 total for 302/303).

**Conclusion:** OBSERVED — Loss driven by stale premium anchor (data_cache 304.35 vs live 343.1) and FRESH_CACHE exit quote; resolution-note "LIVE" claim inaccurate; signal exit_price recorded as SL level not actual LTP.

---

## 18. Final Status & Findings Summary

### Final Status: **FOUND_SIGNAL_DATA_MISMATCH**

### Evidence Summary

| Check | Signal 942 (NIFTY PE) | Signal 943 (SENSEX PE) |
|---|---|---|
| Spot cross-check | VERIFIED (0.011% divergence) | VERIFIED (exact match) |
| Premium cross-check | VERIFIED (155.1 direct = 155.05 cache) | **MISMATCH** (343.1 direct vs 304.35 cache, 12.7%) |
| Entry zone consistency | VERIFIED (brackets live prem) | **MISMATCH** (below live prem 343.1) |
| SL/T1/T2 derivation | VERIFIED (from prem 155.05) | MISMATCH (from stale prem 304.35) |
| Paper fill vs signal prem | VERIFIED (155.05 = prem) | **MISMATCH** (296.75 within stale zone, below live 343.1) |
| Exit quote provenance | REAL_LIVE (age 0.18–0.98s) | **FRESH_CACHE** (age 31.9s, received_at=NULL) |
| Resolution note accuracy | N/A (PENDING) | **MISMATCH** ("LIVE" vs FRESH_CACHE) |
| Signal outcome | PENDING | LOSS (−12.0%) |

### Key Findings

1. **Signal 943 premium anchor mismatch (PRIMARY FINDING):** The signal's entry zone, SL, T1, T2 were all derived from data_cache ATM PE LTP 304.35 (marked FRESH, observed_at 09:33:49), but the direct Upstox REST quote at signal generation time (09:34:16.275) showed PE=343.1 — a 12.7% divergence. The entry zone (292.2–316.5) does not encompass the live market premium.

2. **Exit quote provenance discrepancy:** Signal 943's SL exit (302/303) was backed by a FRESH_CACHE upstox quote (BSE_FO|867901, age 31.885s, received_at=NULL), not a live WS tick. The resolution_note claims "SL HIT LIVE" which is contradicted by the exit telemetry.

3. **Startup gate contradiction:** `startup_context.py` gate code shows `-m daphne` PASSES `realtime_services_allowed()` (sys.argv contains "daphne" ∈ _SERVING_TOKENS). The earlier audit's conclusion that `-m daphne` was a feed-disabling bug is **incorrect** based on actual code. Feeds are down for an unresolved reason.

4. **WS path status:** The WS live tick path is NOT operational at audit time (circuit breaker OPEN, 24 trips). The WS-verified window (10:11–10:20) predates canonical signal generation (09:31/09:34), so post-repair live validation was not exercised during signal generation.

5. **Infrastructure:** Current stack restarted at 11:10:52 after 10:58 reboot; feeds down; `/tmp/daphne.log` missing; `all_indices_v2:stale` flag set; sqlite corruption persists (btreeInitPage code 11) but key tables readable.

### Mandatory Compliance
- **REAL_BROKER_CALLS = 0** ✓ — No broker orders placed or requested
- **No fixes applied** ✓ — All findings documented, no corrections made
- **No git staging/commits** ✓ — No git operations performed
- **Read-only audit** ✓ — All evidence from DB/Redis/log inspection only
- **SQLite safety (no repair)** ✓ — No repair attempted; corruption documented

### Recommendations (no action taken)
1. Investigate root cause of feed downtime (NOT `-m daphne` gate — gate passes; upstream connection/auth issue suspected)
2. Audit `optionchain.data_cache` freshness logic — FRESH flag inconsistent with 12.7% staleness for 943
3. Align `resolve_signal_outcomes` exit_price recording with actual exit LTP (currently records SL level)
4. Correct resolution_note "SL HIT LIVE" to reflect actual FRESH_CACHE provenance
5. Consider whether data_cache and direct Upstox REST are subscribing to the same strike/expiry combination

---

*Report generated: 2026-09-16 11:35+ IST. Audit complete. No further action.*
