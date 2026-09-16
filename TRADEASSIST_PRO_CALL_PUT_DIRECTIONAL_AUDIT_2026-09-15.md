# TradeAssist Pro — CALL/CE vs PUT/PE Directional Audit

**Date:** 2026-09-15 (Tue, market day) · **Mode:** READ-ONLY diagnosis · **Region:** India F&O
**Question:** Platform shows CALL/CE signals while PUT/PE signals are "missed" (SENSEX BUY CE ~09:52, spot ~74,816 at ~09:59). Were PUTs missed because the market never satisfied the canonical PUT rules, or because an implementation/filter/data/UI defect suppressed valid PUT candidates?

---

## 1. EXECUTIVE FINDING

**Primary:** No systematic CE-over-PE suppression exists in the canonical master engine. Today's zero-PUT output is fully explainable by market state + design gates:
- SENSEX never produced a master `BEARISH` (stayed BULLISH 09:15–09:57, NEUTRAL 09:58+), so it generated **no PE candidate**; its CE was then correctly blocked by the EMA20 trend/no-trade gate.
- Master **did** emit PE candidates — BANKNIFTY PE repeatedly (09:55–10:10) — but every one was rejected by the 62% confidence floor (conf 16–22%).
- NIFTY flipped `BEARISH` at 09:58 (after expiry-day noon), but the expiry-day+low-confidence no-trade gate (`dte==0 and conf<68`) blocked it.

**However — one deterministic bug is PROVEN** (`BLOCKED_NEEDS_DECISION`): `master_signal_engine._build_hist_signal()` returns a **positive** score for a BEARISH 1-year regime, so the #18 "1Y History" factor can only ever push toward CALL. This is a real defect that inflates the net score toward BULLISH/CE and against BEARISH/PE. See Section 14 for the full bug write-up (file, function, current vs correct behaviour, minimal change, tests, risk, history impact).

**Secondary (behavioral, not deterministic):** The War Room page (`/marketdata/daily-setup/`) **auto-saves** its own TREND/MAIN `TradeSignal` rows on page-view (views.py:11855) using **weaker gates than the Celery path**. One such row (id 935, SENSEX CE 09:52:29, MEDIUM 65) was persisted ~2 min after Celery rejected the same SENSEX CE conf-65 signal under the DTE-2 caution gate — so the UI can display/save signals the canonical engine refused. This is the 09:52 CE the user likely saw.

---

## 2. SCOPE & EVIDENCE

**Canonical authority chain (unchanged):**
`accounts.tasks.generate_trade_signals` → `accounts.signal_engine.generate_signals_now` (line 1321) → `marketdata.master_signal_engine.generate_trade_signal_for_index` → `TradeSignal` (only 2 row-create sites: `accounts/signal_engine.py:1730` and `marketdata/secondary_signal_tasks.py:156`) → `buyer_setup` → War Room `unified_daily_setup`.

**Evidence read (read-only):**
- `logs/celery.log` — full 09:15–10:16 IST forensics (signal saves, gates, MarketState timeline, LIVE resolves).
- `accounts/signal_engine.py` (1310–1807) — entry point, expiry/DTE/floor/dedup gates, persistence, live-premium anchor.
- `marketdata/master_signal_engine.py` — `_W` weights, `_sig()` sign logic (497–517), VIX builder (568–617), PCR (520–565), hist signal (1834–1908), EMA20/no-trade/skew gates (2883–2953), aggregation/direction (2712–2774).
- `marketdata/secondary_signal_tasks.py` (1–458) — full secondary-engine persistence model.
- `marketdata/views.py` — unified_daily_setup autosave block (11793–11879), stats query (7221–7259).
- `accounts/models.py` — TradeSignal fields/defaults (331–447).
- `strategy/plugins/option_buying.py` (1–133) — futures-runner wrapper (cache-read only, no create).
- DB (SQLite, read-only queries) — rows 933–936, 90-day CE/PE counts, option-chain cache freshness.

**Filed as:** `TRADEASSIST_PRO_CALL_PUT_DIRECTIONAL_AUDIT_2026-09-15.md`

---

## 3. TODAY'S SIGNAL TIMELINE (IST, 2026-09-15)

| # | Time | Index | Signal | Conf/Score | Source | Result |
|---|---|---|---|---|---|---|
| 933 | 09:20:31 | NIFTY | CE 23500 | HIGH 65 | TREND (master) | LOSS @09:55 (₹25.4) |
| 934 | 09:21:43 | SENSEX | CE 75200 | HIGH 100 | TREND (master) | LOSS @09:55 (₹230.1) |
| 935 | 09:52:29 | SENSEX | CE 74900 | MEDIUM 65 | **TREND (war-room autosave, views.py:11855)** | LOSS @10:10 |
| 936 | 10:25:12 | BANKNIFTY | CE 56300 | MEDIUM 70 | HARMONICS (secondary) | PENDING |

**Master direction timeline (MarketState logs):**
- SENSEX: BULLISH 09:15→09:57 (continuous) · NEUTRAL 09:58–09:59, 10:01+ · (BULLISH blip 10:00)
- NIFTY: BULLISH 09:17–09:28 · NEUTRAL 09:15–16 & 09:29–09:57 · **BEARISH 09:58+**
- BANKNIFTY: mostly NEUTRAL (BULLISH blips 09:15, 09:29)

**PE candidates that WERE produced and their fate:**
- BANKNIFTY PE ×6 (09:55–10:25): master produced, conf 16–22% < 62% floor → "Signal skipped (conf=%d%% < 62%% floor)".
- NIFTY BEARISH at 09:58: no-trade gate "Expiry day with only 35% signal confidence" (dte=0 and conf<68).
- Secondary Quick Scalp PE (SENSEX & BANKNIFTY 09:30–10:25): REJECTED by quality gate — low VIX 12.3, PCR >1.0 (calls favoured) / PCR 0.85–0.89 (puts underpriced), "PE buy contradicts direction", "inverted risk structure".
- Harmonics (BANKNIFTY): REJECTED — "SL below entry zone; catastrophic risk structure for long call" (that was a CE).

**Key blocking log lines:**
- 09:50:11 — `DTE 2 caution — SENSEX signal skipped (need conf≥70%, got 65%)` (signal_engine.py:1497)
- 09:50:11 — `Opening-range SL skip: SENSEX CE LTP ₹240 ≤ SL ₹296` / `NIFTY CE LTP ₹26 ≤ SL ₹47`
- 09:55:18 / 09:58:14 / 09:59:22 — `Master engine no-trade gate: SENSEX — CE blocked — spot X is ~2% below EMA20 76,278. Buying calls against a downtrend needs 72% confidence (current: 54%)`
- 09:58:04 — `Master engine no-trade gate: NIFTY — Expiry day with only 35% signal confidence`

---

## 4. CANONICAL PATH WALK

1. **Celery beat** `accounts.generate_trade_signals` every 5 min during 9:20–15:25 (tasks.py:12–70) → `generate_signals_now(rapid, index)` (signal_engine.py:1321).
2. **Gates:** `_market_open()` + hard IST window (1350–1357, "outside market hours 9:30–3:20" — note: msg says 9:30, AGENTS says 9:20; `_signal_time_window_open` governs) → expiry-day constants (1359–1373) → pre-warm global cache.
3. **Master engine** `generate_trade_signal_for_index(index)` builds ~24 sub-signals (master_signal_engine.py:2624–2711), aggregates net_score, direction, confidence, grade, trade_side (CE/PE/"").
4. **Back in `generate_signals_now`:** skip if no trade_side/WAIT → honour master `no_trade_reason` → expiry-day gate (`_dte<=1 & _on_expiry & conf<68` etc., 1445–1481) → DTE-1 afternoon block (1486) → **DTE-2/3 caution, conf≥70** (1495–1501) → duplicate dedup (1623–1634) → reversal guard + **62% floor** (1636–1652) → **persist** at 1730 (incl. live-premium anchor 1694–1728).
5. Persisted `TradeSignal` → War Room `unified_daily_setup` → hero card via `buyer_setup`.

---

## 5. GATE-BY-GATE ANALYSIS — WHY NO PUT TODAY

| Gate | Location | Applies to PE today? | Verdict |
|---|---|---|---|
| Master direction (net_score >5 / <−6) | master 2769–2774 | SENSEX never BEARISH → no candidate; NIFTY BEARISH at 09:58; BANKNIFTY PE produced (low conf) | Filters, not suppression |
| 62% confidence floor (signal_engine) | signal_engine 1649 | BANKNIFTY PE 16–22% → rejected (6×) | Filters |
| Expiry-day no-trade (dte==0 & conf<68) | master 2944 | NIFTY BEARISH @09:58 conf 35 → blocked | Filters |
| DTE-2/3 caution (conf≥70) | signal_engine 1497 | SENSEX is DTE-2 (Thu expiry); conf 62–65 < 70 → CE blocked repeatedly | Filters |
| EMA20 trend conflict (2% off EMA20, needs 72%) | master 2883–2910 | SENSEX CE blocked (spot < EMA20) | Filters (symmetric wording) |
| Secondary quality gate (VIX/PCR/structure) | secondary 156 | All secondary PE candidates rejected (low VIX, PCR>1.0 for SENSEX, PCR<0.9 put-underpriced for BANKNIFTY) | Filters |
| Opening-range SL skip until 09:50 | signal_engine | Both CEs skipped pre-09:50 | Filter (time) |

**Also verified NOT suppressed:** master emits BEARISH/PE (BANKNIFTY PE proven); no "default to CE" in master aggregation; threshold asymmetry is only **+5 vs −6** (intentional, commented 2762–2768). See Section 14 for the one real asymmetry found.

---

## 6. MASTER ENGINE DIRECTION SCORING

- Weights (`_W`): pcr 8, vix 6, oi_wall 15, fii_flow 12, day_trend 12, max_pain 10, pivot 4, cpr 8, backtest 5, pattern 5, vp 6, **regime 5**, tre 9 (lines 27–43).
- `_sig()` (497–517): `score = w if BULLISH else (−w if BEARISH else 0)`.
- Direction (2769–2774): BULLISH >5, BEARISH <−6, else NEUTRAL. **Intentional 1-point CE lean**; PE kept stricter due to IV-crush backtest.
- Confidence (2733–2746) + Wednesday penalty (2759–2760).
- VIX bucket (568–617): **VIX<13 → BULLISH full weight; 13–15 → BULLISH half** — always bullish for low VIX regardless of direction; today VIX 12.3 → standing +6 toward CE across all indices.
- PCR (520–565): ≥1.10 → BULLISH; ≤0.90 → BEARISH (what enabled BANKNIFTY/SENSEX PE candidates — they still died on confidence/structure gates).
- **#18 1Y History (1834–1908): sign bug — see Section 14.**

---

## 7. UI / WAR-ROOM CONSUMERS

- `unified_daily_setup` (marketdata/views.py:10170+) builds `decision`, `expert_plan`, `signal_stats`, `recent_signals`; hero card via `buyer_setup` (called ~13678) and master result cached at `ds_mse:{index}`.
- **AUTOSAVE (finding):** views.py:11793–11879 auto-creates a TREND/MAIN `TradeSignal` when the page is viewed during market hours and `decision.conf_pct>=62` and `entry>=30`. Gates are **weaker** than the Celery path:
  - `_save_dte_ok` only blocks (dte==0 & mins>=780), (dte==1 & mins>=840), (dte==0 & mins<630) — **no DTE-2/3 caution**, no EMA20/no-trade gate, no reversal guard, no master `no_trade_reason` check.
  - Dedup: skips if a PENDING same-direction signal within 2×step exists today; daily cap 3/index+direction; requires `decision.get("direction") in ("BULLISH","BEARISH")` (WAIT never saved — consistent with design).
  - **Row 935 is this path**: created 09:52:29, `strategy_source=TREND` (default), `pattern_score=0` / `valid_until=None` / `is_premium=False` (defaults — the signal_engine:1730 path always sets these). Saved conf 65 SENSEX CE that Celery rejected 2 min earlier at 09:50 (DTE-2 caution, conf 65<70).
- `_compute_signal` (legacy) still live in `accounts/views.py:1096, 1457-1464` (live-signal widget) — tie→CE at signal_engine.py:~609; consumes cache/master output for display, not persistence.
- `strategy/plugins/option_buying.py` reads `ds_mse:{index}` or cache `signal_unified` — read-only, no create.

---

## 8. SECONDARY ENGINES — DIAGNOSTIC COMPARISON

`marketdata.generate_secondary_signals` (secondary_signal_tasks.py:434) persists SCALP/VOLPROFILE/SMARTMONEY/NIGHTPLAN/HARMONICS **only** via `_gated_create` (line 156) with per-engine dedup windows (SCALP/VP/SM 30 min; NP/HM 6h), cold-today suppression, and an **AI quality gate that fails open/soft**. Save-window 09:30–15:15 IST. Today: HARMONICS persisted BANKNIFTY CE (row 936, 10:25:12); all SCALP PE candidates rejected by the quality gate (Section 3). NIGHTPLAN correctly did not persist pre-14:00. These are parallel/independent of the canonical master path.

---

## 9. OPTION CHAIN / DATA FRESHNESS (read-only, live cache)

| Index | spot | pcr | vix | max_pain | atm_ce | atm_pe | PE data? |
|---|---|---|---|---|---|---|---|
| NIFTY | 23,365.7 | 0.65 | 12.3 | 23,400 | 71.1 | 51.05 | Present (0.25–0.15 deep OTM PEs; full chain) |
| SENSEX | 74,721.7 | 0.91 | 12.3 | 74,900 | 397.1 | 382.2 | Present |
| BANKNIFTY | 56,263.7 | 0.83 | 12.3 | 57,300 | 715.65 | 557.8 | Present |

**PE side is not missing or stale.** Both straddle sides have live ATM premiums; earlier 10:01 SENSEX reads (CE 394 / PE 399.2) were also fresh. No data-tier defect explains missing PUTs.

---

## 10. RESOLUTION / OUTCOMES

- `resolve_signal_outcomes` / live resolve at 09:55: row 933 → LOSS (₹25.4), row 934 → LOSS (₹230.1); row 935 → LOSS at 10:10 ("LTP ₹335 ≤ SL ₹339. P&L −12.0%"). Row 936 PENDING.
- 90-day DB counts: 81 TradeSignals (49 CE / 32 PE); strategy_source=TREND only 6 (4 CE / 2 PE) — the counts are dominated by secondary/SCALP rows, so simple CE-vs-PE tallies are **not** evidence of canonical bias.

---

## 11. CLASSIFIED FINDINGS TABLE

| # | Finding | Classification |
|---|---|---|
| A | No PUT because SENSEX never went BEARISH today; no CE suppression (CE blocked by EMA20 gate after fall) | **MEASURED / NO_BUG_PROVEN** |
| B | Master DID produce PE candidates (BANKNIFTY ×6) — killed by 62% floor; NIFTY BEARISH killed by expiry+low-conf gate | **MEASURED / NO_BUG_PROVEN** |
| C | `_build_hist_signal` bearish sign inversion → +5 instead of −5 (net_score, direction threshold) | **DETERMINISTIC BUG → BLOCKED_NEEDS_DECISION** |
| D | War-room autosave weak gates — persisted row 935 (SENSEX CE conf 65) that Celery rejected (DTE-2) | **MEASURED behavior; decision needed** |
| E | VIX<15 fully BULLISH at weight 6 regardless of direction (today +6 to CE) | **MEASURED design** (backtest-rationale; not suppression) |
| F | Direction thresholds +5 CE / −6 PE (1-pt leaning), commented as intentional | **MEASURED design** |
| G | Secondary PE candidates: all rejected by quality gate (VIX/PCR/structure) | **MEASURED / FILTERED** |
| H | PE option-chain prices present & fresh on both sides all 3 indices | **AVAILABLE / NO BUG** |
| I | NIFTY expiry-day inconsistency: 09:20 CE (conf 65) passed master no-trade, 09:58 blocked (conf 35) — master auto-advance vs `dte==0` gate interplay | **MEASURED; needs optional follow-up review** |

---

## 12. INCIDENT-LEVEL ANSWER

**Q: Were the PUTs "missed" due to an implementation defect?**
A: Not for the direction/floor logic. Given SENSEX never reached master `BEARISH` and NIFTY's 09:58 BEARISH was low-confidence on its expiry day, canonical PE output today should be **zero** — and it was. The **09:52 CE the user saw is a War-Room autosave row on weakened gates (finding D), not a canonical signal.** The one genuine defect affecting CE/PE balance is finding C (hist-signal sign), which biases toward CE but did NOT create today's CE signals (their bullish scores were driven by VIX 12.3 + PCR + HFI flows).

**Q: Any systematic "all-CE / no-PE" suppression?** A: No. Master emits both directions and PE candidates appeared today (BANKNIFTY). Sub-signal asymmetries (C, E, F) tilt the scale but are not categorical.

---

## 13. NOT-IMPLEMENTED / DATA-QUALITY NOTES

- BHAV Tier-1 (real NSE option-chain snapshots) still not populated — `HistoricalOptionSnapshot` empty; backtest/morning context falls back to yfinance/BS estimates and formula premiums. Affects confidence/grade fidelity, not PE availability.
- `reason` (ai_coach) not populated on the autosave path (row 935 empty reason).
- Option-chain cache `ts`/`stored_at` not exposed in the in-memory `get()` wrapper (unmeasurable-here), though WS heartbeats and freshness of ATM premiums confirm live data during market hours.

---

## 14. DETERMINISTIC BUG — BLOCKED_NEEDS_DECISION

**Bug (F1 / finding C):** Net-score sign inversion for a bearish 1-year regime.

- **File/function:** `marketdata/master_signal_engine.py` → `_build_hist_signal(hist, spot)` (lines 1834–1908), returned at line 2696 as sub-signal #18, aggregated into `net_score` at 2717 → direction at 2769–2774 and confidence at 2733–2746.
- **Current behaviour:** BULLISH branch passes `_W["regime"]` (+5) with bias BULLISH → `_sig` returns +5 (correct). BEARISH branch passes `-_W["regime"]` (−5) with bias BEARISH → `_sig()` (line 507) computes `-w = -(-5) = +5`. **A bearish 1-year history contributes +5 toward BULLISH/CE** (a 10-point relative swing vs the intended −5 toward BEARISH/PE).
- **Correct behaviour:** pass `_W["regime"]` (positive) for the BEARISH branch so `_sig` produces −5; or remove the leading minus in the caller and let `_sig` sign it. (Same pattern is used correctly every else- where in the file — this is the single outlier.)
- **Minimal change (proposed, NOT applied):** `marketdata/master_signal_engine.py:1904` — change `-_W["regime"],` → `_W["regime"],`. No schema, no migration.
- **Tests:** add a unit test asserting `_build_hist_signal({...bearish factors...}, spot)["score"] == -_W["regime"]` and that net-score aggregation flips sign; verify existing `tests/test_signal_log_contract.py` / `tests/test_signal_quality_gate.py` still pass.
- **Risk of changing:** low — 1 token; affects direction threshold only when hist bears disagree with other sub-signals near the ±5/±6 boundary. On days where the market is genuinely bearish with mixed short-term signals, fixing this makes BEARISH/PE reachable where it is currently suppressed.
- **History impact:** bug exists in HEAD (and prior); any day where 3+ hist factors were bearish got +5 instead of −5, potentially flipping NEUTRAL→BULLISH or BULLISH-threshold. Backtest-derived PE win/data anomalies noted in comments (2762–2768) may have masked this.
- **Verification already done:** `_W["regime"]=5` (line 39); `_sig` logic (line 507) double-negates; net_score sums `s["score"]` (2717); direction uses net_score (2769). Working-tree diff does not touch this region (pre-existing in HEAD: `git show HEAD:... | rg regime` → line 1904 `-_W["regime"],`).

**→ Per audit contract: STOP. Report `BLOCKED_NEEDS_DECISION`. No change applied.**

---

## 15. IMPACT ASSESSMENT (if bug C is fixed)

- Direction threshold for BEARISH is −6; hist factor is ±5/±10-swing. With VIX<13 always +6 (finding E) and hist +5 (bug) on a bear-tilt day, net_score could be credible on the CE side while genuinely bearish short-term signals are suppressed. Fixing C removes only the hist component of that skew; E and F are intentional/backtest-driven and should **not** be touched without a separate approved decision.
- Would NOT have changed today's three CE saves (09:20/09:21 bullish-scored independently; 09:52 is an autosave artifact). It would primarily matter on neutral-hang bearish rotations.

---

## 16. RECOMMENDED NEXT STEPS (require user approval — NOT executed)

1. **Decide on finding C** (minimal 1-line fix in master_signal_engine.py:1904 + unit test) — deterministic bug, low risk.
2. **Decide on finding D** (War-room autosave gates): either align autosave with Celery gates (add DTE-2/3 caution, EMA20/no-trade check, revert reason), or expose the autosave clearly, or disable duplicate TREND persistence from the page. Consider saving with `strategy_source="AUTOSAVE"`/signal_type clearly distinct so canonical rows are unambiguous.
3. Optional review of NIFTY expiry-day gate inconsistency (finding I) — master `dte==0` no-trade vs auto-advance contract selection.
4. No threshold changes, no synthetic PE signals, no CE/PE rebalancing unless separately approved.

---

## 17. REPRODUCIBILITY (read-only checks)

```bash
# Direction/gate expectations for the exact sub-signal mix (illustrative):
cd /home/venkat/trade/trading_assistant && .venv/bin/python manage.py shell -c "
from marketdata.master_signal_engine import _build_hist_signal, _W
bear_hist = {'ema_trend':'BEARISH','fii_trend':'BEARISH','vix_regime':'EXPENSIVE','w52_pct':30,
             'w52_high':0,'w52_low':0,'nearest_resistance':0,'nearest_support':0,'vix_pct':80,'fii_5d':-500}
out = _build_hist_signal(bear_hist, 100.0)
print('bias=', out['bias'], 'score=', out['score'], 'expected=', -_W['regime'])
"
# Expect: bias=BEARISH but score=+5 (BUG). Correct = -5.

# War-room autosave gate (views.py:11797-11818) — DTE-2 caution is NOT part of _save_dte_ok; verify via code read.
```

---

## 18. GIT STATUS

- **Working tree is dirty with prior WIP** (many `M` Python/template/API files incl. `master_signal_engine.py`, `accounts/signal_engine.py`, `marketdata/views.py`, `secondary_signal_tasks.py`; numerous `D` frontend files; many untracked audit/impl docs). **No new file changes were made by this audit beyond this report.** Nothing staged, nothing committed, no resets.
- HEAD: `b9b6744 Ignore local database files` (preceded by `6d72639 Initial commit`).
- `manage.py check` baseline passes; no DB writes were performed during this audit (queries read-only).

---

*End of audit — read-only, diagnostic. `BLOCKED_NEEDS_DECISION` reported for finding C. Stopping per protocol: no fixes, no gate changes, no thresholds, no commits.*