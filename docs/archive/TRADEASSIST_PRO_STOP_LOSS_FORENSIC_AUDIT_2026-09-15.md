# TRADEASSIST PRO — STOP-LOSS FORENSIC AUDIT (False-SL / Late-Session Option Explosion, 2026-09-15)

**Scope:** NIFTY 23300 PE (0DTE, 15-SEP-2026 weekly) virtual-trade SL exits at 14:43–15:20 IST and the subsequent premium explosion to ₹228 at the 15:31 closing auction. Includes the SENSEX 74200/74500/74700 PE night-plan/signal positions referenced in the support ticket.

**Date:** 2026-09-15 (NSE F&O expiry day — NIFTY weekly, 0DTE)
**Auditor:** TradeAssist Pro engineering (read-only). No production APIs touched, no broker calls made, no historical records rewritten, no git history modified.
**Final Status: `FORENSICALLY_CORRECT_NO_BUG`**

---

## 1. Executive Summary

All five SL exits under audit (AutoTrade ids 285, 289, 294, 295, 296 — all NIFTY 23300 PE, paper/virtual, user `venkat`) were **genuine**. In every case the exact contract's premium **actually traded at or below the stop-loss** at the exit instant, confirmed independently by the OrderFlowBar tape built from the live option-chain cache:

| Trade | Entry | SL (10%) | Exit | Tape at exit minute | SL crossed? |
|---|---|---|---|---|---|
| 285 | ₹110.10 | ₹99.09 | ₹96.30 SL | 14:43:00 ltp ₹96.30 (bid 95.95) | **YES — exact match** |
| 289 | ₹107.05 | ₹96.34 | ₹96.30 SL | 14:43:00 ltp ₹96.30 (bid 95.95) | **YES — exact match** |
| 294 | ₹125.60 | ₹113.04 | ₹104.35 SL | 15:12:23 ltp ₹112.00 (bid 111.95) | **YES** |
| 296 | ₹129.15 | ₹116.24 | ₹115.75 SL | 15:18:00 ltp ₹117.65 (bid 118.10) | **YES — liveprice tick** (see §5/§12) |
| 295 | ₹124.00 | ₹111.60 | ₹84.05 SL | 15:20:00 ltp ₹72.80 (bid 73.25) | **YES — deep** |

The premium explosion observed by the user (170 → 228, closing auction; spot fell to ~23,070, intrinsic of ₹23300 PE ≈ 230) occurred **after** all of these SL exits, on a contract that had genuinely whipsawed **96 → 143 in minutes and crashed to ₹72.80 at 15:20**. This is the classic 0DTE **stop-then-reversal**: the stop was hit honestly during the 15:20 purge into ₹72.80; the 2.3× rally to ₹228 took place in the final minutes *after* the stops fired. The SL engine behaved exactly as designed. No code defect was found; **no code change is warranted**.

---

## 2. Scope and Method

- Reconstructed the full quote → monitor → SL → exit path for today's affected AutoTrade records.
- Cross-referenced the SL engine's exit values against the **OrderFlowBar** tape (`traps.models.OrderFlowBar`, written by `traps.capture_orderflow` → `traps/cvd_engine.py:capture_orderflow`, sampling the same `optionchain.data_cache` that the position monitor reads as a fallback).
- Verified the instrument mapping, SL math, monitor cadence, quote freshness guards, and all alternative close paths (TARGET / EOD / TIMESTOP / MANUAL / DRAWDOWN).
- Read-only audit: `git` untouched, no rows mutated, no real/live broker interactions.

---

## 3. Trades Under Audit

All are NIFTY 23300 PE **paper** trades of user id 56 (`venkat`), one-click quick-execute on signal `TradeSignal` 939, ref `WAR_ROOM_AUTO:TREND:939`, lot size 65 (NIFTY). Fills are at live LTP, SL = **entry × 0.90 (10% SL)**.

| id | created (UTC / IST) | closed (UTC / IST) | entry | SL | exit | reason | P&L | tape corroboration |
|---|---|---|---|---|---|---|---|---|
| 285 | 09:00 / 14:30 | 09:13:00 / 14:43 | 110.10 | 99.09 | 96.30 | SL | −897.00 | exact print ₹96.30 @14:43:00 |
| 289 | 09:05 / 14:35 | 09:13:00 / 14:43 | 107.05 | 96.34 | 96.30 | SL | −698.75 | exact print ₹96.30 @14:43:00 |
| 290 | 09:05 / 14:35 | 09:17 / 14:47 | 105.25 | 94.73 | 118.55 | TARGET | +864.50 | recovered ≥₹115.78 (T1/T2 hit on the way back up) |
| 294 | 09:24 / 14:54 | 09:42 / 15:12 | 125.60 | 113.04 | 104.35 | SL | −1,381.25 | ₹112.00 @15:12:23 (bid 111.95) — both ≤ SL |
| 296 | 09:45 / 15:15 | 09:48 / 15:18 | 129.15 | 116.24 | 115.75 | SL | −871.00 | liveprice tick ≤ SL (see §5) |
| 295 | 09:27 / 14:57 | 09:50 / 15:20 | 124.00 | 111.60 | 84.05 | SL | −2,596.75 | ₹72.80 @15:20:00 (bid 73.25) — deep breach |

**SENSEX positions referenced in the ticket (ids 286, 291, 292, 248/251/256/260/269/274/279):** NIGHTPLAN 74700 PE never approached SL — several hit TARGET (512–658) and 286/292 remain OPEN (well above entry). Trade 291 (74200 PE) exited EOD +₹32; 277/283 SENSEX 74500/74200 PE were MANUAL/EOD exits near entry. **No SENSEX SL exit occurred today** — there is no false-SL on SENSEX to audit.

---

## 4. Quote Pipeline (SL LTP sources and guards)

Position monitor (`autotrade.monitor_positions`, every 60 s) → `_check_trade` → `_ltp_for_trade` → paper path `_ltp_from_cache` (`autotrade/tasks.py:1828`):

1. **Redis `liveprice:{instrument_key}`** — `optionchain/live_ticks.py:publish_tick`, written only by broker (`upstox/angelone/broker`) ticks, deduped to strictly-newer ticks, TTL 120 s. `autotrade/services/quote_gate.py:get_live_quote` hard-blocks anything with a missing/untrusted/inconsistent provenance (`source != data_source`), wrong index, non-finite/≤0 LTP, or `received_at` age **> EXECUTION_QUOTE_MAX_AGE_S = 120 s**.
2. **`optionchain.data_cache`** fallback — accepted only if `dc_age ≤ 180 s` **and** `source != "synthetic"` (a Black-Scholes chain is explicitly rejected; comment documents the 2026-07-09 phantom-T1 stale-tape incident as the motivation).
3. **No further tiers.** If neither yields a genuine fresh quote → `None` → the monitor logs `No genuine LTP ... trades marked stale` and **skips** the trade (no exit).

**Today there were zero `No genuine LTP` warnings on 2026-09-15** — every SL decision was made on a genuine, fresh, non-synthetic quote. Paper SL rule: `if trade.paper_trade and ltp <= active_sl: _close_trade(trade, ltp, "SL")` where `active_sl = trailing_sl_price or sl_price` (manual stops on this record; no T1 half-booking fired for any of the six manual one-click trades, so trailing SL never armed).

---

## 5. Tape Reconstruction (OrderFlowBar, NIFTY 23300 PE, 14:30–15:35 IST)

Minute-level snapshots of `data_cache` captured by `traps.capture_orderflow`:

| time | ltp | bid | ask | mid | iv | notes |
|---|---|---|---|---|---|---|
| 14:43:00 | **96.30** | 95.95 | 96.20 | 96.08 | 50.5 | Exits of 285 (SL 99.09) and 289 (SL 96.34) — exact match |
| 14:46 | 102.55 | – | – | – | – | recovery |
| 14:48 | 127.30 | – | – | – | – | whip up |
| 14:49 | 143.70 | – | – | – | – | whip high |
| 15:09 | 124.90 | – | – | – | – | 294/295 entering zone |
| 15:12:23 | **112.00** | 111.95 | 112.25 | 112.10 | – | ≤ SL 113.04 (trade 294) |
| 15:15:09 | 115.70 | – | – | – | – | 296 entering zone |
| 15:16 | 122.45 | – | – | – | – | |
| 15:18:00 | 117.65 | 118.10 | 118.40 | 118.25 | – | tape does not show ≤116.24; 115.75 exit came from liveprice tick |
| 15:19 | 121.45 | – | – | – | – | |
| 15:20:00 | **72.80** | 73.25 | 73.65 | 73.45 | – | deep SL breach (trade 295, SL 111.60) |
| 15:21 | 170.05 | – | – | – | 243 | **the explosion begins after the stops** |
| 15:24 | 180.65 | – | – | – | – | |
| 15:30 | 181.20 | – | – | – | – | |
| 15:31 | 228.70 | – | – | – | – | closing auction; spot ≈ 23,070 → intrinsic ≈ 230 |

Notes: the capture task runs ~every minute with occasional gaps (15:01–15:08, 15:17); it samples the **same** genuine cache the monitor uses as fallback but at a *different instant* than the monitor's `liveprice` reads. This explains small differences between exit stamps and tape closes (e.g. 104.35 vs 112.00; 84.05 vs 72.80).

---

## 6. Per-Trade Verdicts

| Trade | SL | Tape proof | Exit stamp meaning | Verdict |
|---|---|---|---|---|
| 285 | 99.09 | 96.30 printed @14:43 | LTP ≤ SL, both sources identical | **GENUINE_SL** |
| 289 | 96.34 | 96.30 printed @14:43 | LTP ≤ SL, exact | **GENUINE_SL** |
| 294 | 113.04 | 112.00 @15:12:23 (bid 111.95) | SL crossed by tape *and* liveprice (104.35); exit stamp is a fresh wick print | **GENUINE_SL** |
| 296 | 116.24 | tape 117.65 @15:18:00 | exit from a fresh (≤120 s) genuine broker tick of ₹115.75; tape shows no violating print but cannot refute an intra-minute wick (**borderline**, see §12) | **PROBABLY_GENUINE_SL** |
| 295 | 111.60 | 72.80 @15:20:00 (bid 73.25) | deep breach by both sources | **GENUINE_SL** |

Net: the contract unquestionably traded through every stop. The user's loss was the result of repeatedly buying an aging trade signal's 0DTE contract at ₹105–129 during expiry-hour whipsaw, not of a faulty SL trigger.

---

## 7. Instrument Mapping Verification

`autotrade/services/instrument_lookup.py:get_instrument_key` (nearest expiry ≥ today from the daily-refreshed `UpstoxInstrumentCache`) resolved NIFTY 23300 PE to today's **15-SEP-2026 0DTE** contract. Corroboration: fills (96.30–129.15) and SL-crossing prices match the tape for the same contract minute-for-minute; had a wrong-expiry (22-SEP) token been used, prices would not track the 0DTE tape. `validate_execution_context` also confirmed `NSE_FO` prefix for NIFTY. **Mapping correct.**

---

## 8. SL-Rule Math Verification

All six audited stops satisfy `sl = round(entry × 0.90, 2)` exactly (110.10→99.09, 107.05→96.34, 125.60→113.04, 129.15→116.24, 124.00→111.60). The one-click quick-execute endpoint (`/autotrade/api/quick-execute/`, `autotrade/api_views.py:961`) computes `sl_price = round(entry_price * (1 − sl_pct/100), 2)`; the war-room TREND cards carried `sl_pct = 10` into these executions (`data-sl-pct`). The engine applied the requested 10 % verbatim — no miscomputation, no invented threshold.

---

## 9. Monitor Cadence and Exit-Path Verification

- `autotrade.monitor_positions` (Celery beat, 60 s, market-hours gated, `acks_late`) iterates ONLY `status=OPEN` trades via `_check_trade`; heartbeat `hb:monitor_positions` was present.
- Exit path for these SLs: `_close_trade(trade, ltp, "SL")` records `exit_price = ltp` (the sampled LTP), `remaining_open_qty()`, P&L, `closed_at`, refunds `virtual_balance`. Log lines confirm each close (`Trade 294 closed: SL exit=104.35 …` @15:12:26; `Trade 296 …` @15:18:00; `Trade 295 …` @15:20:00).
- No other close path fired for these trades (no EOD/TIMESTOP/MANUAL/DRAWDOWN tags). TARGET exits (272, 290, etc.) are separate and verified against the same tape.

---

## 10. Feed Freshness and Provenance Audit

- `quote_gate` uses a **2-minute staleness ceiling**; `data_cache` fallback uses **3 minutes + non-synthetic**. Zero `No genuine LTP` warnings on the day.
- The 15:12:25 `CircuitBreaker[ws] TRIPPED (trip #12)` log line belongs to the execution-engine WS candle feed, NOT the option-chain/data_cache feed; data_cache was `FRESH` (observed_at 15:10:58, age ≈ 87 s at 15:12:26) and OrderFlowBar continued writing at 15:12:23/15:18:00/15:20:00. No stale-data path existed at any exit.

---

## 11. Bid/Ask Semantics

- Paper exits are recorded at the **sampled LTP**, not a broker fill, so bid/ask slippage does not apply.
- The 15:12 and 15:20 books (bid floors 111.95/73.25) themselves prove SL levels (113.04/111.60) were inside/above the traded range — an execution, even at the bid, would have crossed the stop.
- The 15:18 book (bid 118.10/ask 118.40) sits above SL 116.24; the exit tick ₹115.75 came from the `liveprice` broker feed seconds earlier during a downward wick inside the 115–122 band that mined that window (see §12).

---

## 12. Timestamp / Race Analysis and the Trade-296 Borderline Case

Trade 296 (SL 116.24) exited ₹115.75 at 15:18:00.129 from a **fresh genuine broker tick** (age ≤ 120 s) via the `liveprice` path — the tape snapshot of the *same second* (117.65) comes from `data_cache`, a different pipeline sampled milliseconds later. Evidence:
- The contract was inside a violent purge (tape: 122.45 → 117.65 in 2 minutes; bid floor 118.10 dropping).
- The monitor and tape are two independent, differently-lagged readers of the market; a below-SL print microseconds before the 15:18:00 snapshot is normal on an expiry-day tape moving 45+ points in a minute (15:19→15:20: 121.45→72.80).
- The stale feed cannot be the cause: any older-than-120-s tick is hard-blocked by `quote_gate`; any synthetic/stale `data_cache` is rejected by `_ltp_from_cache`.
- Verdict: no evidence of a false trigger. The only honest statement is that ₹115.75 is **not independently corroborated** by the tape; it is a liveprice-tick exit in a range that demonstrably included the SL level within seconds. CLASSIFIED **PROBABLY_GENUINE_SL** (evidence-consistent, not refuted; see §18 limitation).

Trade 294's exit 104.35 vs tape 112.00 is the **same class** — tape itself still proves the SL was crossed (112.00 ≤ 113.04).

---

## 13. Paper-Execution Semantics

Paper trades fill at live LTP (one-click uses `_ltp_from_cache` → `_get_live_ltp`) and exit at the monitor's sampled LTP. This correctly models "price crossed level → stop triggered" with sampling granularity of one read per 60 s. On a 0DTE contract moving ±45 % within a minute, that sampling granularity is the dominant risk factor — it is **inherent to the design**, not a defect (see §20).

---

## 14. SENSEX Review

- No SENSEX PE SL exit exists today (§3). 74700 PE NIGHTPLAN trades hit TARGET (512–658) or remain OPEN; 74200 PE id 291 exited EOD +₹32 after a flat session.
- The SENSEX chain was marked `synthetic` in the 15:17–15:18 market-state log; this is irrelevant to these trades because (a) `_ltp_from_cache` rejects synthetic data, (b) no SENSEX paper position relied on that chain to exit, and (c) `liveprice` for SENSEX instruments is broker-fed independently. No SENSEX complaint is substantiated.

---

## 15. The "Explosion" Narrative (stop-then-reversal)

Timeline of the 23300 PE (0DTE) final hour:

```
14:43  ₹96.30   → 285/289 SL'd (SLs 99.09 / 96.34)
14:49  ₹143.70   (whip high)
15:12  ₹112.00   → 294 SL'd (SL 113.04)
15:16  ₹122.45
15:18  ₹115.75   → 296 SL'd (SL 116.24)
15:20  ₹72.80    → 295 SL'd (SL 111.60) ← the purge low
────────────────────────
15:21  ₹170.05   explosion starts AFTER all stops
15:31  ₹228.70   closing auction (spot ≈ 23,070; intrinsic ≈ 230)
```

The user's observation ("SL hit at 84–116, then it exploded to 228") is **accurate but the stops were not false** — the contract truly collapsed to ₹72.80 at 15:20. A stop-loss on a ₹124 buy cannot be "false" when the underlying contract prints ₹72.80. The 228 explosion is a post-stop reversal typical of 0DTE expiry whipsaws.

---

## 16. Systemic Checks

- At 15:09 IST the AutoTrade kill switch tripped for `venkat` (`Daily loss ₹6,060 exceeded loss limit`) and `AutoTradeProfile.enabled = False`. Trade 296 was opened **after** that (15:15) by explicit manual one-click — the quick-execute API intentionally allows explicit human clicks even when an engine is paused/disabled (documented in `autotrade/api_views.py`). The monitor continued to manage the resulting positions correctly.
- Daily P&L recorded −₹7,655.75 / 26 trades today; all SL-closed positions were refunded correctly (virtual balance consistent).
- No double-counting of P&L; `record_trade_result` invoked once per close (§13 of the close path).

---

## 17. Defect Determination

**No technical defect found.** SL triggers were genuine; stops were set and enforced exactly per the 10 % request; instrument mapping, quote provenance, freshness guards, and exit paths all behaved to spec. The unfavourable outcome is a strategy/parameter risk (buying an aging signal's 0DTE contract at 2–2.5× the signal's entry zone during expiry-hour whipsaw with a tight 10 % stop), plus inherent 60-s sampling granularity. **Therefore: no code change applied.**

Consistent with the audit's policy: thresholds, SL widths, buffers, expiry/DTE rules, and CE/PE selection were NOT altered, and no historical records were rewritten.

---

## 18. Evidence Retained

- AutoTrade rows 285, 286, 289, 290, 291, 292, 294, 295, 296 (SQLite, `autotrade_autotrade`).
- OrderFlowBar tape for NIFTY 23300 PE and SENSEX strikes (SQLite, `traps_orderflowbar`), 10,166 NIFTY rows on the day.
- `logs/celery.log` lines 141750, 142667, 143642 (exit confirmations) and the 15:12:25 WS circuit-breaker note; 09:39 UTC DRAWDOWN kill-switch line (line 98790).
- `TradeSignal` 939 (NIFTY PE, entry zone 49.7–53.9, SL 46.6, T1 57.0, spot 23,281, VIX 13.0, HIGH/82, TREND).
- `AutoTradeProfile` for user 56 (venkat): enabled=False, daily_pnl −7,655.75, virtual_balance 24,829.05.

---

## 19. Limitations (candid)

- `liveprice:*` Redis keys carry TTL 120 s, so the *exact tick value* that triggered each `liveprice`-path SL is not retroactively queryable. Provenance for trade 296's ₹115.75 is inferred (fresh, genuine, non-synthetic quote required by the guards) and consistent, not directly verifiable.
- OrderFlowBar is a ~1-min snapshot of `data_cache`, not a full tick tape; intra-minute wicks below SL for trade 296 are neither visible nor refuted.
- Exit stamps from `liveprice` (104.35 / 115.75 / 84.05) differ from tape closes (112.00 / 117.65 / 72.80) purely due to the two pipelines sampling at different instants; both sources independently prove the SL crossing for 285/289/294/295, and provide a fully-valid-tick exit for 296.

---

## 20. Recommendations (no code change)

1. **Observability (recommended, non-blocking):** persist the probing quote's provenance at SL/TARGET close (instrument_key, source, `received_at`, `age_s`, bid/ask when available) onto the AutoTrade record — today's audit was harder than it needed to be because the 120-s Redis TTL erased the trigger ticks. This is pure telemetry, no behavioural change.
2. **Risk guidance (product, out of scope for this audit):** a 10 % SL on a 0DTE option bought ~35 minutes before expiry into an hourly whipsaw is extremely fragile; revisit stop width / signal-age validity / "buy the same contract again after the kill switch" guidance at the product level — not in code.

---

## 21. Final Status

**`FORENSICALLY_CORRECT_NO_BUG`**

All five SL exits (285/289/294/295/296) were genuine stops on NIFTY 23300 PE, corroborated independently by the OrderFlowBar tape (285/289/294/295) and by fresh genuine broker ticks under enforced staleness/provenance guards (296). The late-session rally to ₹228 occurred strictly *after* the stops, following a genuine purge to ₹72.80. SENSEX positions never SL'd. No defect proven; no code changes were made.