# TRADEASSIST PRO — TODAY FORENSIC: MARKET & P&L — 2026-09-18

**Session**: Friday, September 18, 2026 — Indian equity F&O day session (09:15–15:30 IST).
**Scope**: Read-only forensic analysis of TradeAssist Pro (`/home/venkat/trade`). No fixes applied.
**System live check**: Daphne + Celery running (logs active through 19:30 IST / Redis outage 16:04–19:01 covered below). Upstox auth present for the session.

---

## 1. TIME WINDOW (Session Frame)

| Boundary | IST | UTC |
|---|---|---|
| Market open | 09:15 | 03:45 |
| Pre-open auction print (NIFTY 09:00) | 09:00 | 03:30 |
| Market close | 15:30 | 10:00 |
| Signal generation window (first→last) | 09:37 → 14:55 | 04:07 → 09:25 |
| AutoTrade entries (first→last) | 09:38 → 14:10 | 04:08 → 08:40 |
| EOD signal resolution | 15:35 | 10:05 |
| Data capture stop (OrderFlowBar last) | 15:58 | 10:28 |
| Redis outage (Celery dead ~3h) | 16:04 → 19:01 | 10:34 → 13:31 |

Session phase: **LIVE** from 09:15–15:30 IST; **CLOSED** thereafter. Friday, no holiday.

---

## 2. SESSION STATE

- Market was a normal trading Friday. NIFTY weekly (22-Sep), SENSEX weekly (24-Sep), BANKNIFTY monthly (29-Sep) expiries all ~2–4 DTE.
- Mixed directional engine output all day (see §6): direction flip-flopped (SignalStateLog 126 rows; audit log 41 lines) while the underlying market consolidated within ±0.7% ranges.
- **Upstox/trading status**: AutoTrade paper-mode active; no live (broker) trades were placed. Zero real broker calls.

---

## 3. MARKET RECONSTRUCTION (from `traps.OISnapshot` / `OrderFlowBar` / `CaptureSession`)

Primary source: `traps.OISnapshot` — 28,342 rows today, provenance **REAL_LIVE** (WS-hydrated). `traps.OrderFlowBar` — 34,918 rows REAL_LIVE (last 15:58 IST). Capture sessions: **PARTIAL 81–83%** (gaps documented in §8).

| Index | Open | High | Low | Close/Last* | Range | Range % | Expiry | Verdict |
|---|---|---|---|---|---|---|---|---|
| **NIFTY 50** | 23,270.60 | 23,385.95 | 23,270.60 | 23,346.40 | 115.35 | **0.50%** | 22-Sep | Flat/consolidation |
| **SENSEX** | 74,314.59 | 74,719.54 | 74,294.96 | 74,559.97* | 424.58 | **0.57%** | 24-Sep | Flat/consolidation |
| **BANKNIFTY** | 56,172.85 | 56,477.00 | 56,101.15 | 56,358.70 | 375.85 | **0.67%** | 29-Sep | Flat/consolidation |

\* NIFTY last = frozen post-close 23,346.40. SENSEX close shown is the **last live read 74,559.97 at 15:25**; a post-close data artifact dumps SENSEX to 74,294.96 (−265) after 15:35 (see §8). BANKNIFTY close clean.

**Interpretive overlay (state-relevant):**
- All three indices ≤ 0.67% range → supply/demand roughly balanced; no directional edge in either direction.
- NIFTY PCR rose 0.86 → 1.17 (CE-heavy early, put-heavy late); max pain drifted 23,300 → 23,350.
- VIX ~11.9–12.3 during session, settling ~11.4 evening — low-volatility environment.
- Expiry magnets: NIFTY max pain 23,300→23,350 (spot closed 23,346.40 inside the magnet band); BANKNIFTY exerted mild upside pull; SENSEX closed mid-channel.
- **Session characterization: one-directional consolidation with mean-reversion at 23,340–23,385 NIFTY.**

---

## 4. SIGNAL TABLE (ALL 24 SIGNALS — `accounts.TradeSignal`, pk 34–57)

```text
ID |IST |Idx |Dir|Conf|Strike|EntryLo|EntryHi| SL | T1  | T2  |Outcome|Exit |PnL%|Src
```

| ID | IST | Index | Dir | Conf | Strike | Entry Lo | Entry Hi | SL | T1 | T2 | Outcome | Exit ₹ | PnL% | Type |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 34 | 09:37 | NIFTY | CE | 55 | 23300 | 118.9 | 126.3 | 91.9 | 165.5 | 202.3 | PENDING | – | – | MAIN (NIGHTPLAN) |
| 35 | 09:42 | NIFTY | CE | 80 | 23300 | 119.2 | 126.5 | 98.3 | 172.0 | 221.1 | EXPIRED | 126.0 | +2.5 | SCALP |
| 36 | 09:45 | SENSEX | CE | 65 | 74400 | 503.3 | 545.2 | 429.9 | 618.6 | 694.1 | EXPIRED | 530.5 | +1.2 | MAIN (TREND) |
| 37 | 10:05 | BANKNIFTY | CE | 80 | 56200 | 642.4 | 682.1 | 529.8 | 927.1 | 1192.0 | EXPIRED | 632.8 | −4.4 | SCALP |
| 38 | 10:15 | SENSEX | CE | 50 | 74500 | 489.9 | 499.7 | 470.1 | 519.5 | 534.4 | **LOSS** | 470.1 | −5.0 | SCALP (SL HIT 10:35) |
| 39 | 10:30 | NIFTY | CE | 80 | 23300 | 110.8 | 117.6 | 91.4 | 159.9 | 205.6 | EXPIRED | 111.7 | −2.2 | SCALP |
| 40 | 11:25 | BANKNIFTY | CE | 60 | 56100 | 648.2 | 661.2 | 615.4 | 700.5 | 733.3 | EXPIRED | 660.0 | +0.8 | SCALP |
| 41 | 12:15 | SENSEX | CE | 50 | 74500 | 469.2 | 478.6 | 450.2 | 497.6 | 511.8 | EXPIRED | 471.1 | −0.6 | SCALP |
| 42 | 12:45 | BANKNIFTY | CE | 50 | 56300 | 609.6 | 622.0 | 585.0 | 646.6 | 665.1 | EXPIRED | 641.2 | +4.1 | SCALP |
| 43 | 12:45 | BANKNIFTY | CE | 65 | 56300 | 591.1 | 640.4 | 504.9 | 726.6 | 815.3 | **LOSS** | 588.6 | −4.4 | MAIN (TREND) |
| 44 | 12:50 | SENSEX | CE | 80 | 74500 | 463.7 | 492.3 | 382.4 | 669.2 | 860.4 | EXPIRED | 505.8 | +5.8 | SCALP |
| 45 | 12:55 | NIFTY | CE | 80 | 23350 | 88.5 | 93.9 | 73.0 | 127.7 | 164.2 | EXPIRED | 91.2 | +0.1 | SCALP |
| 46 | 13:25 | SENSEX | CE | 80 | 74500 | 468.1 | 497.1 | 386.1 | 675.6 | 868.7 | EXPIRED | 439.5 | −8.9 | SCALP |
| 47 | 13:35 | BANKNIFTY | CE | 80 | 56300 | 568.2 | 603.4 | 468.6 | 820.1 | 1054.4 | EXPIRED | 586.2 | +0.1 | SCALP |
| 48 | 13:55 | BANKNIFTY | CE | 60 | 56300 | 580.3 | 592.1 | 551.0 | 627.2 | 656.5 | EXPIRED | 613.0 | +4.6 | SCALP |
| 49 | 14:00 | SENSEX | CE | 73 | 74500 | 447.7 | 475.3 | 346.1 | 623.0 | 761.5 | PENDING | – | – | MAIN (NIGHTPLAN) |
| 50 | 14:00 | BANKNIFTY | **PE** | 55 | 56300 | 398.3 | 422.9 | 308.0 | 554.3 | 677.5 | PENDING | – | – | MAIN (NIGHTPLAN) |
| 51 | 14:10 | NIFTY | CE | 65 | 23350 | 94.9 | 100.7 | 78.2 | 132.0 | 161.4 | EXPIRED | 103.7 | +6.0 | SCALP |
| 52 | 14:10 | NIFTY | CE | 65 | 23350 | 93.9 | 101.7 | 83.1 | 113.6 | 126.3 | **LOSS** | 91.9 | −6.0 | MAIN (TREND) |
| 53 | 14:10 | SENSEX | CE | 60 | 74600 | 450.4 | 459.6 | 427.7 | 486.9 | 509.6 | EXPIRED | 472.0 | +3.7 | SCALP |
| 54 | 14:10 | SENSEX | CE | 65 | 74600 | 441.3 | 468.7 | 364.0 | 614.2 | 750.8 | EXPIRED | 472.0 | +3.7 | SCALP |
| 55 | 14:30 | SENSEX | CE | 80 | 74700 | 404.3 | 429.4 | 333.5 | 583.6 | 750.3 | EXPIRED | 410.6 | −1.5 | SCALP |
| 56 | 14:45 | SENSEX | CE | 65 | 74700 | 405.4 | 430.4 | 334.3 | 564.2 | 689.5 | EXPIRED | 402.4 | −3.7 | SCALP |
| 57 | 14:55 | NIFTY | CE | 65 | 23400 | 81.3 | 86.3 | 67.0 | 113.1 | 138.3 | EXPIRED | 68.2 | **−18.6** | SCALP |

**Signal outcome distribution**: 18 EXPIRED, 3 LOSS (38/43/52), 3 PENDING (34/49/50 NIGHTPLAN), **0 WIN** at signal level.

**Signal-level stats (21 resolved)**: avg P&L ≈ −1.1%; worst signal 57 (−18.6%, NIFTY 23400 CE mid-afternoon → day-high fade), best 51 (+6.0%). All but one signal were **CE** (bull-side) on a flat day; single PE was a NIGHTPLAN.

---

## 5. SIGNAL PRODUCER CLASSIFICATION

| Producer | Signals | is_premium | Source path | Behavior |
|---|---|---|---|---|
| TREND engine (`accounts.signal_engine.py:1788-1820`) | 36, 43, 52 | True | Celery `generate_trade_signals` every 5 min | Auto-executes via `paper_trade_signal` (all 3 traded) |
| SCALP engine (secondary) | 35, 37–48, 51, 53–57 | False | `generate_secondary_signals` gate `_gated_create` (secondary_signal_tasks.py:193-216) | Evidence-only; never executes into AutoTrade; auto-expires ≥15 min |
| NIGHTPLAN | 34, 49, 50 | False | 34 = war-room view path (marketdata/views.py:12773); 49/50 = 14:00 secondary gate | Overnight hold, resolves next trading day |
| SMARTMONEY | 35-adjacent (browser card) | False | war-room view quick path | Executed via quick_execute |

Gates that ran every cycle: fresh chain ≤60 s, 9:30–15:15 window, 30-min dedup on (index,direction,strategy_source), 3-loss circuit breaker, tape alignment.

**SignalStateLog**: 126 rows today — direction flip-flopped WAIT→BUY_CE↔BUY_PE all day (e.g., NIFTY BUY_CE→BUY_PE at 10:29, conf 73→51). signal_audit.log 41 lines: confidence always trimmed by MAX_PAIN_PIN (74→62, 86→74, 65→53); BLOCKED NO_DIRECTIONAL_EDGE at 06:09/06:41/08:00 (bull=4 bear=4, gap=0); MAX_PAIN_BLOCK at 09:06 (conf 30 < 40). PredictionSnapshot ~6.7k rows flip-flopped BUY_PE/BUY_CE ~ every 10 min.

---

## 6. EXECUTION TABLE (5 AUTO PAPER TRADES TODAY)

```text
#ID|IST|Index|Strike|Qty|Entry |SL    |T1    |Target|Exit  |Status |Reason |P&L ₹
```

| # | IST | Index | Strike | Qty | Entry | SL | T1 | Target | Exit | Status | Exit Reason | P&L ₹ |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 26 | 09:38 | NIFTY | 23300CE | 65 | 122.60 | 91.95 | – | 165.51 | – | **OPEN** | (NRML overnight) | unrealized |
| 27 | 09:43 | NIFTY | 23300CE | 65 | 125.60 | 100.48 | – | 175.84 | 113.40 | CLOSED | TIMESTOP | **−793.00** |
| 28 | 09:45 | SENSEX | 74400CE | 20 | 524.25 | 429.90 | 571.42 | 618.60 | 523.55 | CLOSED | TIMESTOP | **−14.00** |
| 29 | 12:45 | BANKNIFTY | 56300CE | 30 | 615.75 | 504.90 | 671.17 | 726.60 | 590.10 | CLOSED | TIMESTOP | **−769.50** |
| 30 | 14:10 | NIFTY | 23350CE | 65 | 97.80 | 83.10 | 105.70 | 113.60 | 102.25 | CLOSED | T1 + TRAIL_SL | **+454.05** |

**Close #27** — session was at 23300 area; entry 125.60 (09:43) → TIME STOP at 45-min (10:29): exit 113.40.
**Close #28** — SENSEX 74400 CE 524.25 → flat drift; TIMESTOP 10:31 at 523.55 (mini loss, ~breakeven).
**Close #29** — BANKNIFTY 56300 CE 615.75 (12:45) → TIMESTOP 13:31 at 590.10 (theta bleed on consolidation).
**Close #30** — NIFTY 23350 CE 97.80 (14:10) → T1 105.70 hit (half booked @10.4 pnl), then trail SL → exit 102.25, +454.05. **(The only winner.)**

**Realized gross P&L = −1,122.45 ₹**
**Brokerage = 80 ₹ (20 × 4 fills)** → **Realized net P&L = −1,202.45 ₹**
`DailyPnLSnapshot` id=1: gross −1122.45, net −1202.45, brokerage 80, trades_count 4, wins 1, losses 3, paper_mode=True.

**Open positions at EOD (NRML overnight, carried to next trading day):**

| # | Opened | Index | Strike | Entry | EOD LTP (15:30) | Unrealized ₹ |
|---|---|---|---|---|---|---|
| 19 | 09-17 14:00 | NIFTY | 23250CE | 137.30 | 156.70 | **+1261.00** |
| 22 | 09-17 15:23 | NIFTY | 23250CE | 145.55 | 156.70 | **+724.75** |
| 26 | 09-18 09:38 | NIFTY | 23300CE | 122.60 | 122.55 | **−3.25** |
| | | | | | **Total unrealized** | **+1982.50** |

Note: #19/#22 are prior-day (09-17) NIGHTPLAN entries; #26 is today's NIGHTPLAN entry. None are included in today's realized daily P&L.

---

## 7. EXIT CLASSIFICATION

| Trade | Exit | Classification | Trigger logic |
|---|---|---|---|
| 27 | TIMESTOP | **STRATEGY/EXPECTED LOSS** | `TIME_STOP_MINUTES=45` & ltp < entry×1.03 & ltp > SL (tasks.py:1679-1722). By-design anti-theta hold cap. |
| 28 | TIMESTOP | **STRATEGY/EXPECTED LOSS (near-flat)** | Same 45-min rule; exit −0.13% only. |
| 29 | TIMESTOP | **STRATEGY/EXPECTED LOSS** | Same 45-min rule; bleed in consolidation. |
| 30 | T1 + TRAIL_SL | **WIN — by design** | Phase-1 T1 half-exit + 20% trail below high-water (`trailing_sl.py`). |
| 26 | open | **NIGHTPLAN overnight hold** | NRML product, exempt from EOD MIS square-off. |

No trade exited via broker SL. No SL / target proximity issue in any exit. All four closed exits were correct applications of documented rules on a flat day.

---

## 8. DATA QUALITY ISSUES (MARKET DATA + LOGS)

**Live market-data gaps today (capture is PARTIAL 81–83%):**
- **WS feed stale all session.** Watchdog recorded 16-min staleness (SENSEX 09:20, NIFTY 09:30/11:30). CircuitBreaker for WS feed tripped repeatedly (09:15–09:34 pattern).
- Option-LTP stale flags: "No genuine LTP for NIFTY 23250CE/23300CE — trades marked stale" repeated ~170–218× across the day.
- Orderflow capture skipped 221×: "feed 999s old (> ceiling 180.0s)".
- CaptureSession = PARTIAL for all indices (81–83% coverage) — gaps in specific min-slices (e.g., NIFTY silent 09:25–09:40).

**Data-recording holes (not drives of today's trades, but real):**
- `MarketRecord` — **0 rows today** (latest 09-17). `MarketSnapshot`, `VIXIndicator`, ATR, `MarketStructure`, `OpenInterestData` all empty. Today's market reconstruction relied entirely on traps tables.
- **SENSEX post-close artifact**: after 15:35 SENSEX spot cache froze at 74,294.96 (≈ −265 from last live 74,559.97 at 15:25). PredictionSnapshot rows 15:50–20:00 show BUY_PE 55 driven by this stale close — flagged DATA_QUALITY.
- NIFTY spot frozen at 23,346.40 after 15:30 (correct value, benign).
- IV bloom at 09:15 first sync (expected calibration artifact).

**Log/realtime infrastructure:**
- Redis outage 16:04→19:01 (Celery effectively dead ~3 h; beat tasks missed post-close window).
- Celery worker received SIGTERM bursts ~13:55/14:05 IST (kept respawning).
- SQLite "database is locked" ×16 (~15:45 IST window) — killed Orchestrator + `daily_pnl_snapshot`.
- `celery.log` = 248 MB / 84,744 lines today, ~82k are WARNING-flood of DEBUG-payload dumps — logs effectively unusable.
- AI provider failures: Anthropic 401 (~nodata), NVIDIA missing-config ~400×, "Provenance object has no attribute 'to_dict'" ~20×, "not JSON serializable" ×9 → **AI fell back to rules all day**.

**Provenance audit**: signal fill quotes came with `data_source: upstox` (+ age_s 15.1–97.3 s, FRESH_CACHE) — signal/execution inputs were fresh. No STALE-provenance signal was executed.

---

## 9. NEWS IMPACT ANALYSIS (CAUSALITY)

Elapsed daily: Macro calendar seeded **`MarketEvent: POST_FOMC`, severity MEDIUM, expected_bias VOLATILE** (calendar-driven, `accounts/market_events.py:65-89`, penalty 8). `_record_event_move` logged actual_nifty_move_pct = **+0.33%** (yfinance ^NSEI) — **the POST_FOMC "volatility" did NOT materialize.**

**NEWS_IMPACT verdict: NO_CAUSAL_EVIDENCE.** Signals 43 & 52 carry `trap_type=NEWS_IMPACT` + `failure_reason="Post-FOMC drift day 1 — watch USD/global cues. Big players and FIIs repositioned aggressively…"` — but this banner is **datestamp-conditional, not causal**: the system stamps any LOSS resolved on an event date with the label, regardless of whether the news moved the market. Today's market was low-volatility consolidation (ranges ≤0.67%); losses were theta/consolidation bleed, not FOMC-driven moves. No news-driven sell-off occurred intraday.

**These labels are an OWNER DECISION item** (blunt severity/penalty constant; not evidence-based).

---

## 10. CLASSIFICATION OF LOSSES

**A. Signal-level LOSS (3):**
1. **38** (SENSEX 74500CE, −5.0%): genuine SL breach — SENSEX drift below entry triggered SL 470.1 live at 10:35. **STRATEGY/EXPECTED**.
2. **43** (BANKNIFTY 56300CE, −4.4%): EOD 588.6 < entry_low 591.1 → classified LOSS per resolution contract (`close_val < entry_lo`). Stored SL 504.9 **never breached**. Note text mislabels as "Stop-loss hit" (see §12, Safe Fix 1).
3. **52** (NIFTY 23350CE, −6.0%): EOD 91.9 < entry_low 93.9 → LOSS per same rule. Stored SL 83.1 **never breached**. Same mislabel.
   - **Divergence**: signal 52 resolved LOSS at EOD, but its actual paper trade **#30 WON +₹454** (T1+trail). Zone-mid bookkeeping vs reality — a reporting-informational inconsistency, not an execution fault.

**B. Execution-level (paper) losses (3 closed):** all TIMESTOP — **STRATEGY/EXPECTED losses** on a flat day (theta bleed + the 45-min hold cap). Not bugs.

**C. Root-cause buckets:**
- **STRATEGY/EXPECTED MARKET LOSS**: −₹1,122.45 realized (2026-09-18 paper). Long-CE-into-consolidation on a ≤0.67% range day with VIX ~12.
- **SYSTEM DEFECT (reporting, no money impact)**: EOD "Stop-loss hit" text unconditional; signal-vs-execution divergence (#52); SENSEX frozen close 74,294.96 used by PredictionSnapshot post-close.
- **SYSTEM DEFECT (risk-control gap, material)**: `max_open_trades=2` NOT enforced on the two entry paths actually used today — `paper_trade_signal` (autotrade/tasks.py:973, iterates all users with only strike+type+day dedupe) and `quick_execute` (autotrade/api_views.py:865, only market-hours check). At 10:16–10:31 three paper positions were open concurrently (26+27+28), exceeding the documented limit. Legacy `_execute_for_user` (tasks.py:466-471) and `services/fast_orders.py:340` DO enforce it — inconsistent.
- **INFRASTRUCTURE**: Redis outage, SQLite locks, WS-feed staleness, AI provider failures — degraded monitoring/reporting, none directly caused a single trade's loss.
- **No mispricing, no SL-failure, no double-order, no live-broker exposure.**

---

## 11. RECONCILIATION (CLOSED P&L)

```
AutoTrade closed trades (4):   27 −793.00 + 28 −14.00 + 29 −769.50 + 30 +454.05 = −1,122.45  ✓
DailyPnLSnapshot id=1 gross:    −1,122.45  ✓
Brokerage (20×4 fills):          −80.00
Net realized:                    −1,202.45  ✓ (snapshot matches)
User-observed dashboard ≈        −1,100 (±rounding of profile.daily_pnl/gross)  ✓ (≈gross −1,122.45)
DailyPnLSnapshot trades_count=4, wins=1, losses=3  ✓
Open (unrealized, NRML):         +1,982.50 (#19 23250CE +1,261; #22 +724.75; #26 −3.25)
```

**Reconciled. No unbudgeted slippage, no missing fill, no orphan order.** The difference observed by the user (≈ −1,100 vs −1,202.45 net) is accounted for by gross-vs-net (brokerage) display and rounding; the platform's internal net −1,202.45 is internally consistent.

---

## 12. SYSTEM ISSUES → FIX CANDIDATES

### SAFE CODE FIX (clearly incorrect with an existing intended behavior; regression-testable)
1. **EOD LOSS note mislabels every LOSS as "Stop-loss hit"** — `accounts/tasks.py:447` writes the string unconditionally, even when the LOSS came from `close_val < entry_lo` (signals 43, 52) or EOD BS-close below entry-zone, with SL never breached. → Write the actual trigger branch (SL_BREACH / BELOW_ENTRY_LOW / EOD_BS_CLOSE) in the note. Regression test: resolve a synthetic signal with close between SL and entry_lo → assert no "Stop-loss hit" text.
2. **`max_open_trades` not enforced on `paper_trade_signal`** (`autotrade/tasks.py:845`) **and `quick_execute`** (`autotrade/api_views.py:865`) entry paths — the documented risk control only runs on legacy paths. → Enforce `auto_trades open count >= profile.max_open_trades` before creating any new paper trade (and count NRML overnight positions). Regression test: pre-open 2 OPEN + attempt 3rd → assert skip. (War-room/human click behavior may be exempted deliberately — confirm owner preference.)
3. **Celery log flood** — ~82k WARNING lines/day of DEBUG-payload dumps (248 MB log). → Log-level/handler hygiene. Regression: config-level, no logic.
4. **`ai_eod_summary` import error** (`cannot import name 'get_ai_provider' from 'marketdata.services.ai_provider'`, ~15:50 activity). → Fix broken import; regression: task runs without ImportError.

### OWNER DECISION REQUIRED (policy/product, not clear-cut "bug")
1. **NEWS_IMPACT datestamp-based stamping** on any LOSS on an event date (POST_FOMC) regardless of causal evidence (today: 43, 52). Choose: require directional/move evidence, or accept calendar labeling.
2. **EOD signal-resolution vs actual-execution methodology** — zone-mid/EOD BS close bookkeeping diverges from real fills (signal 52: LOSS −6% vs trade +454). Decide signal-level P&L semantics.
3. **TIMESTOP 45-min / +3% policy** — cuts 3 of 4 positions today; it is the biggest realized-loss lever. Policy instrument (`TIME_STOP_MINUTES=45`, `TIME_STOP_MIN_GAIN_PCT=3`, tasks.py:44-45).
4. **NIGHTPLAN overnight NRML carries** — weekend/future expiry exposures (#19/22/26) bypass same-day daily-loss/max-open accounting (tied to fix candidate 2).
5. **SENSEX post-close frozen-quote artifact (74,294.96)** feeding PredictionSnapshot post-close BUY_PE — data-quality remediation (freeze-guard / ignore post-15:35 cache without fresh provenance).
6. **Scalp signals on consolidation days** — 18 of 24 signals were evidence-only SCALP rows that never trade; consider trading-cadence throttle during low-edge sessions.

### DO NOT CHANGE
- TIMESTOP engine logic itself — correct by design (only policy knobs, see owner #3).
- Scalp 15-min auto-expire (tasks.py:626-655), LOSS/EXPIRED classification contract (`close ≤ SL` OR `close < entry_lo`), entry/SL/T1/T2 multipliers, dedup windows, engine-weight auto-disable.

---

## 13. SAFETY FINAL ACCOUNTING (2026-09-18)

| Check | Value |
|---|---|
| Genuine live broker orders placed today | **0** |
| Accidental real-money order risk | None — all trades paper (`paper_trade=True`) |
| DB rows modified by this audit | **0** |
| Redis keys written by this audit | **0** |
| Signal/order/result data tampered | **0** |
| SLA / protection regression observed | `max_open_trades` gap (§12-2), NEWS_IMPACT stamping (§12-1) |
| Snapshots/OISnapshot/OrderFlowBar written during audit | **0** |
| Unauthorized/duplicate executions | 0 |
| Known open-money risk at EOD | Only 3 paper NRML positions (#19/#22/#26) |

---

## FINAL REPORT

**Today (2026-09-18): a flat, low-volatility session (all indices ≤ 0.67% range, NIFTY close 23,346.40) over a platform degraded in data/ops (WS staleness, 81–83% capture, Redis outage, SQLite locks, AI fallback).**

**Signals: 24 (21 resolved — 18 EXPIRED, 3 LOSS, 0 WIN).** Signals flip-flopped direction all day; ~96% were CE on a flat day.

**Trades: 5 paper trades — 4 closed: 3 TIMESTOP losses and 1 T1+trail win. Realized NET −₹1,202.45 (gross −₹1,122.45 + ₹80 brokerage) — fully reconcilable to DailyPnLSnapshot and the user-observed ≈ −₹1,100.**

**The rupee losses are STRATEGY/EXPECTED: long-CE-into-consolidation plus theta bleed, cut by the documented 45-min TIMESTOP. Not bugs.**

**Three real defects surfaced from the code/evidence:**
1. **EOD LOSS notes mislabel** every loss "Stop-loss hit" even when SL was never breached (signals 43/52). → SAFE FIX.
2. **`max_open_trades` risk control is bypassed** on `paper_trade_signal` and `quick_execute` paths (3 concurrent positions breach the documented 2-limit). → SAFE FIX (confirm human-click exempt).
3. **NEWS_IMPACT is stamp-and-stamp calendar labeling** — stamped on 43/52 with no causal evidence (market: low-vol, +0.33% move). → OWNER DECISION.

No mispricing, no SL failure, no duplicate/double order, no live-broker exposure, no data tampering. All safety counters = 0.

TODAY'S FORENSIC ANALYSIS COMPLETE — WAITING FOR FIX AUTHORIZATION.