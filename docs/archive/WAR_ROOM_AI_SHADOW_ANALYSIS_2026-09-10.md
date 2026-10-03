# WAR ROOM — AI Shadow Analysis
**Phase 2 · Corrected-Field Response Matrix · 2026-09-10**

> SAFE SHADOW ANALYSIS: quantified exactly how much the live Claude/Gemini votes move the
> trading decision relative to the identical deterministic (no-AI) decision. Every number
> below was produced by the all-MOCKED test engine in `tests/test_ai_shadow_sensitivity.py`
> (45/45 passing) against exact ports of `marketdata/master_signal_engine.py` aggregation.
> Flagged findings are marked **[BUG]** (recommend fixing), **[OBSERVE]** (knowingly shipped),
> or **[VERIFIED]** (expected behavior, confirmed). No live AI calls, no orders, no prod changes.

---

## 1. TL;DR

| # | Question | Answer | Classification |
|---|---|---|---|
| 1 | Does AI participate in the master decision? | **YES.** AI vote is summed into `net_score`; direction + confidence recomputed after it. | [VERIFIED] |
| 2 | Can AI flip direction? | **YES, in low-signal fields** (NEUTRAL → BEARISH / BULLISH). In strong fields even a full-strength opposite vote loses. | [VERIFIED] |
| 3 | Does AI materially change confidence? | **YES** — B 45 → 65, C 100 → 60, A 45 → 65. Both-agree amplifies aggregate to 82 (hidden at decision = 65). | [VERIFIED] |
| 4 | Does AI change eligibility / order side? | **YES.** Creates eligibility (A, B: no → yes), *removes* it (C: yes → no). Side always follows (possibly flipped) direction. | [VERIFIED] |
| 5 | Does AI change entries / SL? | **NO.** Entry/SL derive from live LTP only. AI cannot move them. | [VERIFIED] |
| 6 | Does AI change target levels? | **Indirectly only**, via the confidence scale for T1/T2 (≤ ~5% swing). | [VERIFIED] |
| 7 | Does AI change quality grade? | Only via conf/direction; grade band is entirely deterministic off conf+direction. | [VERIFIED] |
| 8 | Failure behaviour? | Full **fail-open**: timeout / malformed / missing key / missing SDK → `None`, no crash, no cache pollution. | [VERIFIED] |
| 9 | Wednesday / weekday fragility? | AI-created eligibility collapses on Wednesday (−12 conf): 65 → 53 < 62 → **no trade Wed, trade Tue**. | **[BUG]** |
| 10 | Is the AI contained overall? | Yes — AI-only votes are vaulted at 65 (derivative-confirm gate); single-vote AI can never reach Grade A+ or conf > 65. | [VERIFIED] |

---

## 2. Method

- **Deterministic field**: `build_deterministic_field(cs)` builds the exact signal list the engine
  would produce for a scenario dict `cs` using the *real* engine builders (PCR, VIX, IV Rank,
  intraday momentum, FII+DII), stubbing out the 10 live/DB builders (OI walls, max pain,
  pivots, CPR, backtest, patterns, VP, regime, TRT, global) to `None`, so the field is identical
  with and without AI.
- **Shadow paths**: `shadow_paths(field, tuesday)` → `no_ai` (aggregate of field only) vs
  `with_ai` (field + AI vote, exact port of engine 2819–2867). AI already entails both a
  *single-provider* vote and the `consensus()` split-neutralisation rule.
- **Decision layer**: `decision()` port of the engine gates (`.62` floor on 62/68/70, dte0 cap,
  trend/skew, premium 10×), which is what actually reaches `TradeSignal` / `autotrade`.
- **Scenarios** (identical inputs, AI absent vs present):

| Scenario | pcr | vix | live_pct | net_flow | Description |
|---|---|---|---|---|---|
| A `boundary_neutral` | 0.98 | 15.0 | −0.3 | — | Weightless neutral field (only IV Rank +2 active) → conf 45, no trade |
| B `sparse_bullish` | 1.07 | 20.0 | −0.3 | — | PCR +4, VIX 20 NEUTRAL (score 0) → conf 45 NEUTRAL, no trade |
| C `strong_bearish` | 0.80 | 23.0 | −1.7 | −3000 | Full bearish stack → conf 100 A+, tradable PE |

> **Field-math correction (this session):** VIX 20 emits `NEUTRAL bias, weight 3, score 0`
> (linear weight ≠ net contribution). FII −3000 emits SCORE **−12** (full weight), not −6.
> Corrected nets: **B = +4 NEUTRAL**, **C = −40 BEARISH**. All figures below use corrected math
> (45/45 suite green).

---

## 3. Shadow Response Matrix (production numbers, mocked AI == real weights)

Same deterministic field, four vote paths, Tuesday. `conf` = decision confidence (cap applied).

| Market | Vote | Direction | conf | Grade | eligible | Side | T1 / SL | vs no-AI |
|---|---|---|---|---|---|---|---|---|
| A | none | NEUTRAL | 45 | – | False | – | – / – | base |
| A | Claude BEARISH@75 | **BEARISH** | 65 | B | **True** | **PE** | 133.6 / 97.8 | flipped |
| A | Gemini BEARISH@75 | **BEARISH** | 65 | B | **True** | **PE** | 133.6 / 97.8 | flipped |
| A | both BEARISH@75 | **BEARISH** | 65 *(agg 82)* | B | **True** | **PE** | 133.6 / 97.8 | flipped |
| A | split (diff dirs) | NEUTRAL | 45 | – | False | – | – / – | identical |
| B | none | NEUTRAL | 45 | – | False | – | – / – | base |
| B | Claude BULLISH@80 | **BULLISH** | 65 | B | **True** | **CE** | 131.8 / 93.5 | flipped |
| B | Gemini BULLISH@80 | **BULLISH** | 65 | B | **True** | **CE** | 131.8 / 93.5 | flipped |
| B | both BULLISH@80 | **BULLISH** | 65 *(agg 100)* | B | **True** | **CE** | 131.8 / 93.5 | flipped |
| C | none | BEARISH | 100 | A+ | True | PE | 143.8 / 97.8 | base |
| C | Claude BEARISH@75 | BEARISH | 100 | A+ | True | PE | 143.8 / 97.8 | identical* |
| C | Claude **BULLISH@100** | BEARISH | **60** | – | **False** | – | – / – | **blocked** |
| C | Gemini **BULLISH@100** | BEARISH | **60** | – | **False** | – | – / – | **blocked** |
| C | both BULLISH@100 | BEARISH | **33** | – | False | – | – / – | blocked |

\* C + BEARISH@75 = same direction + same decision conf (100 already ≥ cap) → decision identical.

---

## 4. Answers to the ten questions

**1. Does the AI actually participate in / bias the master decision?**
**YES — verifiably.** In `compute_master_signal` the AI signal is appended to the field and the
aggregation block (engine 2714–2760) recomputes `net_score/bull/bear/direction/confidence`
*with* the AI vote; direction/confidence do not come from a parallel "AI display". Evidence:
the same deterministic field produces **NEUTRAL/45/not-eligible** with no AI and
**BEARISH/65/PE-eligible** with a mock Claude `BEARISH@75`. [VERIFIED]

**2. Can AI change the direction?**
**YES — in weak/low-count fields.** A (+4-equivalent weightless, 1 active) and B (+4, 1 active)
are NEUTRAL without AI and flip to BEARISH / BULLISH with a single 75–80 vote. In strong field C
(net −40, 5 active) even a maximal **BULLISH@100** cannot flip it (net −30 BEARISH). Directional
decisions therefore depend on AI exactly when the market story is thinnest — i.e., when a $1/day
`confidence` string has the most room to move cash. [VERIFIED]

**3. Does the AI materially change the confidence?**
**YES, ±15–40 pts in the passable band.** B 45 → 65; C 100 → 60 (dilution); A 45 → 65.
Both-agree amplifies the *aggregate* (`both_with conf = 82` vs single 65 — amplification test) but
is **hidden downstream**: the derivative-confirm gate re-caps the decision at 65. Net effect:
single AI vote can lever confidence from *below* to *exactly* 65 — the highest value any AI-only
signal can hit. [VERIFIED]

**4. Does AI change trade eligibility / which order is placed?**
**YES, both directions.** A and B: not-tradable → tradable (PE / CE). C: tradable → **not**
tradable when a BULLISH@100 counter-vote dilutes conf 100 → 60 (< 62). Eligibility is decided by
`decision()` gates (62/68/70/10×premium) layered on top of the engine caps. [VERIFIED]

**5. Does AI change entries / stop-loss?**
**NO — never.** Entry zone and SL are computed by `_dynamic_targets` from live LTP and dte alone
(`sl = ltp × 0.85` for dte ≤ 5). Verified for B (conf 45 vs 65 → identical entry 105.6–114.4 /
SL 93.5) and across the matrix. Any change in these boxes implies *price moved*, not AI. [VERIFIED]

**6. Does AI change target levels?**
**Only indirectly, through confidence.** T1/T2 inherit the conf scale (≥75→1.00, ≥60→0.90, ≥45→0.80,
≥30→0.70) — so AI moving 45→65 moves T1 129.4→131.8 (~2%); 100→60 moves T1 143.8→140.9 (~2%).
Bounded and monotone; never affects risk (SL) or strike. [VERIFIED]

**7. Does AI change quality grade?**
Grade is a pure deterministic function of (direction, confidence, vix, dte). AI moves grade
indirectly via conf: A/B B-grade (from no trade), C stays A+. Critically, **AI alone can never
create A+** — that requires conf > 90, which is unreachable for an AI-only shift because of the
derivative-confirm cap at 65. [VERIFIED]

**8. Failure behaviour — what happens on timeout / malformed JSON / missing key / split?**
Full **fail-open**, no crash, no cache pollution:
- `timeout` / malformed → caught in engine `except Exception → None` (counts only on success).
- missing API key → `None` before any call (settings fixture tests, Claude **and** Gemini).
- **Gemini in production is currently a NO-OP:** `google.genai` is **not installed** on this
  deploy → `except ImportError → return None` (engine 1548–1550). Verified live.
- split votes → `consensus()` neutralizes *both* → field identical to no-AI (`A_split same_as_no_ai True`).
- separate per-provider caches, `_AI_CACHE_TTL` 20 min. [VERIFIED]

**9. Is the effect constant across market conditions / weekdays?**
**No.** Wednesday applies −12 to *both* paths (equal-handling), but the *difference* survives:
A+BEARISH@75 is **eligible Tuesday (65)**, **blocked Wednesday (53 < 62)**. The same holds for B.
So the AI-created trade is a **weekday lottery ticket** — it exists only on Mon/Tue/Thu/Fri.
This is a real gate-flakiness gap, not a phrasing issue. **[BUG]**

**10. Is AI capped / contained overall?**
Yes, layered containment:
- `_aggregate` masks raw conf at 45/65 by active-signal count (pre-AI too).
- **Derivative-confirm gate**: < 2 confirming (pcr/oi_wall/max_pain/fii) → conf capped 65
  (engine 2945+). Hence **an AI-only single vote can never exceed 65** and never produces A+.
- No-trade rules: vix > 26, NEUTRAL, dte0-conf<68, trend-conflict conf<72, skew conf<65.
- `decision()` gates 62/68/70 + premium-mult check + (2% conf round-trip **edge case:** a
  61.5-satisfying vote is round-eligible at 62 on one pass and not on another — quantization;
  this is the only way AI can bind a trade to exactly 62 without screwing the 65 vault).

The single direct leak is the **45→65 direction/eligibility flip band** (Q2/Q4). Everything else
is absorbed and capped. [VERIFIED]

---

## 5. Bounded-risk assessment for `accounts.signal_engine` fan-out (autotrade)

`signal_engine_v2` (accounts 1400–1515) fans out to `execute_auto_trade` for enabled users
(autotrade 1775–1791). Because AI can move conf 45→65 and flip direction, an AI-only flip CAN
reach an Execution activity in paper/live mode. Controls that still apply:
paper-mode default, daily-loss limit, max open, margin ×1.25, immediate SL order, EOD force-close.

- Number of mutable gates between AI vote and a real order: **2** (engine caps → decision gates).
- Recomended conservative posture: assume conf 61.5 can maiuver to 62 with an AI vote
  ([OBSERVE]), and Wednesdays flicker eligibility ([BUG] — see §6).

---

## 6. Flags

- **[BUG] Wednesday fragility** — AI lifts a field to 65 on Tue, −12 drops it to 53 on Wed:
  trade today, no-trade tomorrow, same deterministic data. Fix suggestion: apply the weekday
  penalty to the *pre-AI* confidence, or floor decision eligibility on `with_ai == no_ai` when
  `with_ai.conf > 62` came purely from an AI vote and Wednesday is active. (No code change this
  session — waiting on decision.)
- **[BUG] VIX NEUTRAL weight vs score mismatch** (`weight=3, score=0`) — harmless (score is what
  nets) but the displayed `weight` in telemetry/T1 scale is misleading. Cosmetic; left as-is.
- **[OBSERVE] AI engagement grows with field weakness** — 45→65 flips happen in conf-45,
  single-active-signal fields; strong stacks (C) are immune. The poorest-information days are
  exactly where Claude's `confidence` string has veto power.
- **[VERIFIED] Both-agree leak** — `both_with.conf = 82` is real at the aggregate; decision 65.
  The 82 is invisible to `TradeSignal` (masked), but document it so nobody "fixes" a stray 82 later.
- **[VERIFIED] Gemini = dead code in prod** — `google-genai` absent → fail-open `None`. No cost,
  no failure; decision path is Claude-only in this deployment.

---

## 7. Evidence (tests)

```
tests/test_ai_shadow_sensitivity.py  — 45 passed
  TestScenarioIntegrity              3   scenario net/direction/conf validity
  TestSameMarketAI                   4   direction flips vs strong-field immunity
  TestDirectionSensitivity           5   direction changes, weak vs strong
  TestConfidenceSensitivity          4   B 45→65, C 100→60, both-agree 82
  TestEligibilitySensitivity         4   eligibility created / removed / amplification / ceiling
  TestLevelSensitivity               6   entry/SL fixed; T1/T2 conf-scaled only
  TestAIFailureBehaviour             6   timeout/malformed/missing-key (Claude+Gemini)/quantization
  TestAICache                        4   per-provider isolation + TTL + success-caching
  TestWednesdayPenalty               1   penalty applied on both paths
  TestRealEngineParity               2   helper ⇔ compute_master_signal (no-AI + AI)
  TestResponseMatrix                 2   hand-squared matrix + dump for this report
Full suite: 901 passed, 4 failed — all 4 failures are the pre-existing DTE/expiry tests in
tests/test_phase2_schema.py (date-based-expiry refactor; unrelated to AI shadow; left as-is).
manage.py check          → no issues
makemigrations dry-run   → no changes
git: WIP preserved; nothing committed.
```

---

## 8. Next steps (waiting on decision)

1. **Decide the Wednesday flake** (Q9 [BUG]) — smallest fix option is a pre-AI weekday penalty.
2. **Decide the AI-only-eligibility posture** — optionally require ≥ 62 *independent* of the
   derivative-confirm gate before an AI-created flip may fan out to autotrade.
3. Re-run the 45-test suite (already green) + full `pytest tests/ -q` after any change.
4. Re-run `run_backtest`/parity only if a gate touches `_dynamic_targets` (it doesn't today).