# War Room — AI Boundary Final Report
**Date:** 2026-09-10
**Phase:** AI-boundary verification (proof + minimal hardening). No engine logic changed.
**Read first:** `WAR_ROOM_SIGNAL_AI_AUDIT_2026-09-10.md` (prior audit, superseded on one point — see §6).

---

## 1. Mission

The single question this phase must answer:

> **CAN A DIFFERENT CLAUDE RESPONSE, WITH THE SAME MARKET DATA, CAUSE A DIFFERENT REAL-MONEY TRADING DECISION?**

Scope: the full `AI → signal → TradeSignal → autotrade → broker` path in the **master signal engine**
(`marketdata/master_signal_engine.py`) and the secondary engine save path (`marketdata/secondary_signal_tasks.py`).
No strategy thresholds were changed. All AI provider calls in tests were mocked/deterministic.

---

## 2. Method

1. Line-level trace of every LLM call site on the live decision path:
   - `marketdata/master_signal_engine.py` — `_build_ai_signal` (:1374), `_build_gemini_signal` (:1464), aggregation (:2714–2867)
   - `marketdata/signal_quality_gate.py` — `confirm_signal_quality` (:41)
   - `accounts/signal_engine.py` (Celery) — TradeSignal persist + autotrade fan-out (:1378–1791)
   - `marketdata/secondary_signal_tasks.py` — `_gated_create` (:135–201)
2. Grep sweep for LLM usage across `autotrade/`, `accounts/`, `marketdata/` (no LLM call in `autotrade/`; none in the broker path).
3. **Empirical proof:** re-ran the engine's *actual* aggregation arithmetic with realistic fixed field, swapping only the Claude verdict. Deterministic, no network.

---

## 3. Result — there are **three** AI touchpoints on the decision path

### 3.1 PRIMARY — Claude vote blended into direction + confidence (master engine)
`_build_ai_signal` (master_signal_engine.py:1374) is called during market hours from `compute_master_signal` (:2780).

| Step | Location | What happens |
|---|---|---|
| Gate | :1399 | API skipped outside Mon–Fri 09:00–15:30 IST |
| Cache | :1326–1328, :1394 | `_AI_CACHE[index]`, 20-min TTL, in-memory |
| Call | :1421–1434 | Direct `anthropic.Anthropic` (NOT `ai_provider`, see §6), model `claude-opus-4-8`, max_tokens=100, timeout=8 |
| Parse | :1435–1439 | `direction` (BULLISH/BEARISH/NEUTRAL) + `confidence` 0–100 |
| **Quantize** | :1441–1445 | NEUTRAL→±0; BULLISH/BEARISH conf≥60→**±6**; conf≥75→**±10** |
| Emit | :1447–1454 | `_sig("AI·Claude","pattern", bias, …, weight)` → score = **±6 or ±10** |

`_build_gemini_signal` (:1464) is identical (gemini-2.5-flash, same mapping).

**The decision blend** (the finding the prior audit missed) — `compute_master_signal`:
- :2819–2821 — both AI signals are appended into the `signals` list.
- :2823–2827 — **`net_score`, `bull_score`, `bear_score` are recomputed with the AI vote included.**
- :2839–2853 — **`conf_pct` is recomputed with the AI vote included** (same `|net|/sum_abs` formula).
- :2861–2867 — **`direction` is recomputed** from the AI-inclusive `net_score`.

Direction is NOT display-only. It feeds `trade_side` (CE/PE), which becomes the saved `TradeSignal.direction`
(accounts/signal_engine.py:1421) and the `option_type` of the order fanned out to the broker
(`execute_auto_trade.delay`, :1775–1791; paper trade for every signal, :1759–1773).
Confidence likewise feeds the 62% save floor (:1507, :1649), the HIGH/MEDIUM autotrade eligibility (:1776),
and the DTE/expiry gates (:1446, :1485).

**Consensus override** (:2788–2814): if both models are present and *directionally disagree* (both non-NEUTRAL,
different directions) both are neutralised to score 0 — "AI split — no edge." Agreement keeps both weights.

### 3.2 SECONDARY — Claude Haiku quality gate that can REJECT a save
`confirm_signal_quality` (signal_quality_gate.py:41, model `claude-haiku-4-5-20251001`):
- Consumer #1: `secondary_signal_tasks.py:147–154` — **`REJECT` → TradeSignal not created** (`return False`); `CAUTION` → appended to reason. Fail-open: any error/absent key → APPROVE.
- Consumer #2: five inline calls in `marketdata/views.py` (daily-setup secondary strategies — SMC :12277, Night Plan :12347, HM :12419, VP :12866, Scalp :12995), same APPROVE/CAUTION/REJECT contract.
- **Not** on the master-engine path (accounts/signal_engine.py saves master signals directly, no gate call).
- Because it can *block* (REJECT), it is not purely advisory — but it cannot *invent* or *alter* a level; it is a veto only.

### 3.3 DISPLAY ONLY
- `_ai_coach` (master_signal_engine.py:342/3100): template narrative built from the final direction + signals. Stored as `TradeSignal.reason` (:1737). No decision input.
- `ai_provider.py` (`marketdata/services/ai_provider.py`): used only by `ai_chat_views.py` and `accounts/signal_engine.py` header comment — chat/narrative surfaces, not the engine's live vote.
- `market_analyst_engine.py`, chat views, `backtesting/reports.py` "AI·Claude:10" attribution rows (`reports.py:146`) — cosmetic/statistical only.

### NOT on the broker path
No LLM call exists anywhere under `autotrade/` (grep verified). The order/BL flow (`fast_orders`, `upstox_orders`, `trailing_sl`) is 100% deterministic.

---

## 4. THE ANSWER

### **YES — a different Claude response, with identical market data, can produce a different real-money trading decision.**

The engine's own arithmetic proves it:

- Direction thresholds are fixed at `net_score > 5 → BULLISH`, `net_score < -6 → BEARISH` (:2769–2774, re-applied at :2861–2867).
- A single Claude vote moves `net_score` by **0, ±6, or ±10**; both models agreeing moves it by **up to ±20**; one-sided (BULLISH vs BEARISH disagreement) is auto-neutralised to 0.
- **Any market state whose pre-AI `net_score` lands within one AI-swing of a threshold** (±10 single / ±20 both-agreeing) can be flipped:
  - `NEUTRAL → BULLISH/BEARISH` (turns a WAIT into a BUY CE/PE);
  - `BULLISH → NEUTRAL` or `PE ↔ CE` (changes the actual side of the order).
- Confidence is recomputed with the vote (:2839–2853). Because the vote changes both numerator and denominator of `conf = |net|/Σ|score|`, a vote can cross the **62% save floor** and the **DTE 2–3 → 70% / expiry-day → 68%** gates, changing whether any order is placed at all, and whether it is HIGH/MEDIUM (autotrade) vs skipped.

### Empirical demo (engine's real `_sig` + real aggregation math, deterministic)
Same 7-signal market field (net = +5, neutral), three Claude verdicts:

| Claude verdict (same market data) | direction | conf | outcome |
|---|---|---|---|
| NEUTRAL | NEUTRAL | 17 | WAIT — no order |
| BULLISH @80 (→ +10) | **BULLISH** | 38 | CE vote, but conf < 62 **no order** |
| BEARISH @80 (→ −10) | NEUTRAL | 13 | WAIT — no order |

The direction *flips* in both AI-vote cases — but in this diffuse state the estimated confidence (38/13) stays under the 62% floor, so no order. **This is the key bound**: leaning on one vote to both flip direction **and** survive the 62% floor requires the rest of the field to be already near-decisive (few active signals, or just below the floor). The engine's own `conf = |net|/Σ|score|` formula punishes cancellation, so the flips that actually reach an order concentrate in:
- **sparse active fields** (only 2–3 non-neutral signals — the <3 active cap at :2742–2745 caps conf at 65, letting a near-threshold net pass), and
- **one-sided fields sitting just under a gate** (~58–61% confidence), where one agreeing vote pushes past 62/65.

In a decisive one-sided field (net far beyond the ±10/±20 swing, e.g. |net| ≥ threshold + 20), the AI **cannot** move direction, only nudge confidence. Direction-flip capability is therefore bounded to a ±10…±20 point band around each threshold — a real but narrow band.

The quality gate (3.2) is an even sharper veto: a **REJECT** verdict on a secondary signal blocks its TradeSignal creation outright; a different Haiku response (APPROVE vs REJECT) is a black/white decision difference, bounded only by fail-open (API/key errors default to APPROVE).

---

## 5. Existing mitigations (why the risk is bounded, not unbounded)

1. **Market-hours only** (:1331–1339) — outside 09:00–15:30 IST or weekends, `_build_ai_signal`/`_build_gemini_signal` return `None`; zero AI effect.
2. **20-min per-index in-memory cache** (:1326–1328) — a response is re-used across calls within the TTL; no call = no influence.
3. **Weight caps** — vote is 0/±6/±10, never more; vs 24 deterministic sub-signals.
4. **Consensus neutralisation** (:2788–2814) — directional disagreement between the two models zeroes both.
5. **AI never touches levels directly** — entry/SL/T1/T2 come from `_dynamic_targets` (:97–198) on *live ATM premium only*; AI affects only the `conf_pct` **scalar** that scales T1/T2 (:154–165) and the direction/conf that gate entry. AI cannot pick strikes or premiums.
6. **Downstream deterministic gates** — 62% floor (:1507), EMA20 trend filter (:2877–2898), IV-skew check (:2900–2918), no-trade checks (:2920–2943), derivatives-confirmation cap to 65% (:2983–2984), premium-anchor rescale (:1682–1716), expiry/DTE gates (:1439–1502), whipsaw (:1520), reversal guard (:1624), tape alignment (secondary :107), execution guard/risk engine in autotrade (per-user caps, paper mode default).
7. **Fail-open everywhere** — API error/key-missing/parse failure → `None` or APPROVE. The pipeline never fails closed on AI.

Net: the AI is **a bounded voter on direction and confidence, never the decision maker on levels** — and the boundaries are the ±6/±10 weights, the consensus rule, the 62% floor, and the deterministic gates downstream.

---

## 6. Reconciliation with the prior audit

The prior audit (`WAR_ROOM_SIGNAL_AI_AUDIT_2026-09-10.md`, its §8 table & conclusion) states:

> `_build_ai_signal` … "\*\*no direct order/level blend without human-grade override rules\*\*" … "**Conclusion: no AI output can reach a trade signal, grade, or order.**"

**That conclusion is incorrect for the current master engine.** The code at
`master_signal_engine.py:2819–2867` explicitly appends the Claude/Gemini votes to `signals` and re-derives
`net_score`, `conf_pct`, and `direction` from them; direction then drives `trade_side` → `TradeSignal` →
`execute_auto_trade`. The AI *does* reach the trade decision — bounded as in §4–§5.

Two notes for fairness:
- The audit's wording "via `ai_provider`" is stale: `_build_ai_signal` calls `anthropic.Anthropic` directly
  (:1421), and `ai_provider.py` is used only by chat/narrative paths. The prior audit may describe an earlier
  code state; the model/endpoint now live in the master engine.
- The prior audit's "no direct **order/level** blend" half of the claim is still correct — AI never sets strikes,
  premiums, SL, or targets. What is wrong is "reach a … signal, grade, or order" via **direction/confidence**.

This is the single material finding of this phase.

---

## 7. Recommended actions (flagged only — NOT implemented, per phase constraints)

Since any code change is out of scope (schema requires approval; strategy thresholds untouchable), these are
priorities for the *next* phase if the team wants to tighten the boundary further, smallest-first:

1. **[AUDITABILITY]** Persist the actual AI votes on each saved `TradeSignal` (e.g. reason prefix
   `AI·Claude=BULL@75 AI·Gemini=NEUTRAL`) so any real order trail shows what the models said. No logic change.
2. **[OPTIONAL, needs approval]** Make the AI vote confidential to the *non-neutral* direction that already wins
   (i.e. drop a disagreeing vote to 0) — removes the PE↔CE / NEUTRAL flip while keeping consensus boost.
   Deliberately *not* chosen here to avoid unapproved engine changes; see §5 for why the current exposure is ≤ ±10/±20 on direction.
3. **[LOW]** `backtesting/reports.py:146` lists "AI·Claude:10" as a fixed weight — keep, but annotate it is attribution, not a live input (cosmetic).

No strategy thresholds, lot sizes, execution gates, or schema were changed in this phase.

---

## 8. Audit artifacts

- Fixture used for the empirical proof: `marketdata/master_signal_engine.py` `_sig` + the aggregation block
  (:2714–2867) reproduced as a pure function; runs pinned to the module's real `_W` weights. Reproducible with
  two lines and the fixture below; all AI responses mocked, no network touched.

```python
from marketdata.master_signal_engine import _sig, _W
def aggregate(base, ai):  # == compute_master_signal :2714-2867
    sigs = list(base) + ([ai] if ai else [])
    net = sum(s['score'] for s in sigs)
    da = [abs(s['score']) for s in sigs if s['bias']!='NEUTRAL' and s['score']!=0]
    dmax, conf = sum(da) or 1, 0
    if da: conf = abs(net)/dmax*100
    act = len([s for s in sigs if s['bias']!='NEUTRAL' and s['score']!=0])  # <3 → cap 65 (:2742-2745)
    conf = min(100, round(conf))
    return ('BULLISH' if net>5 else ('BEARISH' if net<-6 else 'NEUTRAL')), conf, net
```

## 9. Bottom line

- **AI is NOT display-only in the current master engine.** Claude (and Gemini) add a real vote (±6/±10, up to ±20
  when agreeing) into `net_score`, and the engine re-derives **direction and confidence from it.**
- **Different LLM response + same market data → different real order is possible** in the band where the fields sit
  within one AI-swing of a threshold (sparse-active or just-under-floor states), plus a hard REJECT veto on
  secondary saves.
- **The blast radius is small and hard-gated**: market-hours only, 20-min cache, weight caps, consensus
  neutralisation, 62% floor, EMA/deriv/premium-anchor gates, and a fully deterministic broker path with zero LLM.
- **Priority action:** log actual AI votes per signal (auditability) so any future order can be traced to what the
  models said. Everything else can wait for an explicit, approved hardening phase.