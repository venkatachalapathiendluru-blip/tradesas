"""
Market Analyst AI — pure prompt-building and response-parsing functions.

No I/O, no DB, no cache — fully unit-testable.

These functions:
  build_system_prompt()        → system message string
  build_market_context(data)   → structured text fed to the LLM
  build_user_prompt(ctx, idx)  → final user message
  parse_llm_response(text)     → dict with bull/bear/scenario/risks
  build_fallback_analysis(data)→ rule-based narrative (LLM unavailable)
"""

from __future__ import annotations

import json
import re
from typing import Dict, List, Optional, Tuple

# ─────────────────────────────────────────────────────────────────────────────
# System Prompt
# ─────────────────────────────────────────────────────────────────────────────


def build_system_prompt() -> str:
    return (
        "You are an expert Indian equity derivatives analyst specialising in "
        "NIFTY, BANKNIFTY, and SENSEX F&O option buying.\n"
        "Rules:\n"
        "1. Reference specific price levels (PDH, PDL, POC, VAH, VAL, swing points).\n"
        "2. Connect PCR, OI build-up, and FII positioning to likely price action.\n"
        "3. Liquidity sweeps and traps are high-priority signals — always mention them.\n"
        "4. Be concise: 2-3 sentences per case. No padding.\n"
        "5. Return ONLY valid JSON — no markdown, no text outside the JSON object.\n\n"
        "JSON schema (all fields required):\n"
        "{\n"
        '  "bull_case": "<string>",\n'
        '  "bear_case": "<string>",\n'
        '  "most_likely_scenario": "<string>",\n'
        '  "risk_factors": ["<string>", ...],\n'
        '  "analyst_verdict": "<string>",\n'
        '  "confidence": "High" | "Moderate" | "Low"\n'
        "}"
    )


# ─────────────────────────────────────────────────────────────────────────────
# Market Context Builder
# ─────────────────────────────────────────────────────────────────────────────


def _fmt(val, decimals=1, default="N/A"):
    if val is None or val == 0:
        return default
    try:
        if decimals == 0:
            return f"{val:,.0f}"
        return f"{val:.{decimals}f}"
    except (TypeError, ValueError):
        return default


def _fmt_price(val):
    return _fmt(val, 0)


def _events_list(data: dict) -> str:
    events = []
    if data.get("has_bos"):
        bos = data.get("bos_direction", "")
        events.append(f"BOS-{bos}" if bos else "BOS")
    if data.get("has_choch"):
        events.append("CHOCH")
    if data.get("has_sweep"):
        sweep = data.get("sweep_direction", "")
        events.append(f"SWEEP-{sweep}" if sweep else "SWEEP")
    if data.get("has_displacement"):
        disp = data.get("displacement_direction", "")
        events.append(f"DISP-{disp}" if disp else "DISP")
    if data.get("bull_trap"):
        events.append("BULL-TRAP")
    if data.get("bear_trap"):
        events.append("BEAR-TRAP")
    if data.get("orb"):
        events.append("ORB")
    if data.get("orbd"):
        events.append("ORBD")
    return ", ".join(events) if events else "none"


def _vpie_position(price: float, vah, poc, val) -> str:
    if not (price and poc):
        return "unknown"
    if vah and price > vah:
        return f"above VAH {_fmt_price(vah)} (buyer control)"
    if price > poc:
        return f"above POC {_fmt_price(poc)} (bullish bias)"
    if val and price < val:
        return f"below VAL {_fmt_price(val)} (seller control)"
    return f"below POC {_fmt_price(poc)} (bearish bias)"


def build_market_context(data: dict) -> str:
    """
    Convert collected market data to a concise structured text block
    for the LLM prompt.
    """
    idx = data.get("index", "INDEX")
    price = data.get("current_price", 0)
    pdc = data.get("pdc", 0)
    pct = data.get("momentum_pct", 0.0)
    vix = data.get("vix", 0.0)
    pcr = data.get("pcr", 0.0)
    oi_lbl = data.get("oi_buildup_label", "Unchanged")
    mse_str = data.get("mse_structure", "RANGE")
    mse_conf = data.get("mse_confidence", 50)
    mss = data.get("mse_mss", 50)
    trs = data.get("mse_trs", 50)
    ibs = data.get("mse_ibs", 50)
    pdh = data.get("pdh")
    pdl = data.get("pdl")
    orh = data.get("orh")
    orl = data.get("orl")
    sh = data.get("swing_high")
    sl = data.get("swing_low")
    vah = data.get("vpie_vah")
    poc = data.get("vpie_poc")
    val = data.get("vpie_val")
    ide_sent = data.get("ide_sentiment", "Neutral")
    ide_sc = data.get("ide_score", 50)
    fii_r = data.get("fii_long_short_ratio")
    fii_net = data.get("fii_net", 0)
    ide_d = data.get("ide_drivers", [])[:3]
    tre_sc = data.get("tre_score", 50)
    tre_cat = data.get("tre_category", "Watch")
    direction = data.get("direction", "RANGE")
    risk = data.get("risk_level", "High")
    entry = data.get("entry_zone")
    inv = data.get("invalidation_price")

    entry_str = (
        f"{_fmt_price(entry['low'])}–{_fmt_price(entry['high'])}" if entry else "N/A"
    )

    return (
        f"=== {idx} MARKET DATA ===\n\n"
        f"PRICE: {_fmt_price(price)}  PDC: {_fmt_price(pdc)}  "
        f"Change: {pct:+.2f}%\n\n"
        f"VIX: {_fmt(vix)}  PCR: {_fmt(pcr, 2)}  OI Build-up: {oi_lbl}\n\n"
        f"MARKET STRUCTURE: {mse_str} (confidence {mse_conf}%)\n"
        f"  Scores — MSS: {mss}/100  TRS: {trs}/100  IBS: {ibs}/100\n"
        f"  Events: {_events_list(data)}\n"
        f"  Levels — PDH: {_fmt_price(pdh)}  PDL: {_fmt_price(pdl)}  PDC: {_fmt_price(pdc)}\n"
        f"  Opening Range — ORH: {_fmt_price(orh)}  ORL: {_fmt_price(orl)}\n"
        f"  Swing High: {_fmt_price(sh)}  Swing Low: {_fmt_price(sl)}\n\n"
        f"VOLUME PROFILE:\n"
        f"  VAH: {_fmt_price(vah)}  POC: {_fmt_price(poc)}  VAL: {_fmt_price(val)}\n"
        f"  Position: {_vpie_position(price, vah, poc, val)}\n\n"
        f"INSTITUTIONAL DATA: {ide_sent} (score {ide_sc}/100)\n"
        f"  FII L/S ratio: {_fmt(fii_r, 2)}  FII net futures: {fii_net:+,}\n"
        f"  Signals: {'; '.join(ide_d) if ide_d else 'insufficient data'}\n\n"
        f"TRADE READINESS: {tre_sc}/100 ({tre_cat})\n"
        f"  Direction: {direction}  Risk: {risk}\n"
        f"  Entry zone: {entry_str}  Invalidation: {_fmt_price(inv)}\n"
    )


def build_user_prompt(context: str, index: str) -> str:
    return (
        f"Analyse this {index} market data and produce your assessment.\n\n"
        f"{context}\n"
        "Return the JSON object now:"
    )


# ─────────────────────────────────────────────────────────────────────────────
# LLM Response Parser
# ─────────────────────────────────────────────────────────────────────────────

_REQUIRED_KEYS = {
    "bull_case",
    "bear_case",
    "most_likely_scenario",
    "risk_factors",
    "analyst_verdict",
    "confidence",
}
_VALID_CONFIDENCE = {"High", "Moderate", "Low"}


def parse_llm_response(text: str) -> dict:
    """
    Parse JSON from LLM response.  Handles:
      - Clean JSON string
      - JSON embedded in markdown code fences
      - JSON with trailing text
    Returns parsed dict or raises ValueError.
    """
    if not text or not text.strip():
        raise ValueError("Empty LLM response")

    # Strip markdown fences
    cleaned = re.sub(r"```(?:json)?\s*", "", text).strip()
    cleaned = re.sub(r"```\s*$", "", cleaned).strip()

    # Try direct parse
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        # Try to extract first JSON object from text
        m = re.search(r"\{[\s\S]+\}", cleaned)
        if not m:
            raise ValueError(f"No JSON object found in response: {text[:200]}")
        parsed = json.loads(m.group(0))

    # Validate required keys
    missing = _REQUIRED_KEYS - set(parsed.keys())
    if missing:
        raise ValueError(f"LLM response missing keys: {missing}")

    # Normalise confidence
    conf = parsed.get("confidence", "Moderate")
    if conf not in _VALID_CONFIDENCE:
        parsed["confidence"] = "Moderate"

    # Ensure risk_factors is a list
    if isinstance(parsed["risk_factors"], str):
        parsed["risk_factors"] = [parsed["risk_factors"]]

    return parsed


# ─────────────────────────────────────────────────────────────────────────────
# Rule-Based Fallback Analysis
# ─────────────────────────────────────────────────────────────────────────────


def _pcr_desc(pcr: float) -> str:
    if pcr >= 1.5:
        return "extreme put writing (market bottom signal)"
    if pcr >= 1.2:
        return "elevated put writing (bullish contrarian)"
    if pcr >= 0.9:
        return "balanced PCR (neutral)"
    if pcr >= 0.7:
        return "elevated call writing (caution)"
    return "extreme call writing (bearish pressure)"


def _vix_desc(vix: float) -> str:
    if vix <= 0:
        return "VIX unavailable"
    if vix < 13:
        return "ultra-low fear — ideal for option buying"
    if vix < 15:
        return "low volatility — favourable premium environment"
    if vix < 18:
        return "moderate volatility — standard risk"
    if vix < 22:
        return "elevated volatility — reduce size"
    return "high fear — premium very expensive"


def build_fallback_analysis(data: dict) -> dict:
    """
    Rule-based narrative when LLM is unavailable.
    Generates substantive, level-specific bull/bear/scenario/risks.
    """
    index = data.get("index", "Market")
    price = data.get("current_price", 0)
    direction = data.get("direction", "RANGE")
    category = data.get("tre_category", "Watch")
    tre_score = data.get("tre_score", 50)

    vix = data.get("vix", 0.0)
    pcr = data.get("pcr", 0.0)
    oi_buildup = data.get("oi_buildup", "UNCHANGED")
    oi_lbl = data.get("oi_buildup_label", "Unchanged")
    ide_sent = data.get("ide_sentiment", "Neutral")
    ide_score = data.get("ide_score", 50)
    mse_str = data.get("mse_structure", "RANGE")
    ibs = data.get("mse_ibs", 50)
    has_bos = data.get("has_bos", False)
    has_choch = data.get("has_choch", False)
    has_sweep = data.get("has_sweep", False)
    bull_trap = data.get("bull_trap", False)
    bear_trap = data.get("bear_trap", False)

    pdh = data.get("pdh")
    pdl = data.get("pdl")
    vah = data.get("vpie_vah")
    poc = data.get("vpie_poc")
    val = data.get("vpie_val")
    sh = data.get("swing_high")
    sl = data.get("swing_low")
    inv = data.get("invalidation_price")
    ez = data.get("entry_zone")
    fii_r = data.get("fii_long_short_ratio")
    pct = data.get("momentum_pct", 0.0)

    def p(v):
        return f"{v:,.0f}" if v else "N/A"

    # ── Bull Case ─────────────────────────────────────────────────────────
    bull: List[str] = []

    if pcr >= 1.2:
        bull.append(
            f"PCR at {pcr:.2f} ({_pcr_desc(pcr)}) shows smart money expecting "
            f"{'a bounce from current levels' if price else 'higher prices'} — "
            f"historically a contrarian buy signal above PCR 1.2."
        )
    if oi_buildup in ("LONG_BUILDUP", "SHORT_COVERING"):
        bull.append(
            f"Futures OI shows {oi_lbl.lower()} — "
            + (
                "institutional longs being added, confirming directional conviction."
                if oi_buildup == "LONG_BUILDUP"
                else "shorts being squared off, removing supply overhead."
            )
        )
    if poc and price and price >= poc:
        bull.append(
            f"{index} holding above POC {p(poc)} indicates buyers are in control of "
            f"this session's distribution; a sustained close above {p(vah or poc)} unlocks upside."
        )
    if has_bos and mse_str == "BULLISH":
        bull.append(
            f"Break of Structure confirmed to the upside — the market has made a higher high, "
            f"signaling trend continuation with next resistance at {p(pdh or sh)}."
        )
    if ide_sent in ("Strong Bullish", "Bullish") or (fii_r and fii_r > 1.3):
        ratio_txt = f" (FII L/S ratio {fii_r:.2f})" if fii_r else ""
        bull.append(
            f"Institutional data shows {ide_sent.lower()} positioning{ratio_txt} — "
            f"FII smart money is net long, providing a tailwind for CE buyers."
        )
    if not bull:
        reclaim = p(poc or (price * 1.005 if price else 0))
        bull.append(
            f"A reclaim of {reclaim} with volume would shift momentum bullish; "
            f"watch for PCR expansion above 1.0 as a leading confirmation signal."
        )

    # ── Bear Case ─────────────────────────────────────────────────────────
    bear: List[str] = []

    if has_sweep:
        sweep_dir = data.get("sweep_direction", "")
        bear.append(
            f"Liquidity sweep {'above' if sweep_dir == 'BUY_SIDE' else 'below'} detected — "
            f"smart money has absorbed retail stop orders; a reversal move is the higher-probability outcome."
        )
    if bull_trap:
        bear.append(
            f"Bull trap pattern active — price breached a key high but failed to sustain; "
            f"trapped longs provide fuel for a sharp reversal lower, targeting {p(poc or pdl)}."
        )
    if oi_buildup in ("SHORT_BUILDUP", "LONG_UNWINDING"):
        bear.append(
            f"Futures OI shows {oi_lbl.lower()} — "
            + (
                "institutional shorts being added at current levels."
                if oi_buildup == "SHORT_BUILDUP"
                else "longs are exiting, removing key demand support."
            )
        )
    if pcr < 0.8:
        bear.append(
            f"PCR at {pcr:.2f} shows {_pcr_desc(pcr)} — "
            f"complacency at highs is a bearish signal; PE buyers may be right."
        )
    if vah and price and price < vah:
        bear.append(
            f"Price rejected at VAH {p(vah)} — the value area high is acting as distribution resistance; "
            f"a failure to reclaim it within the session points to a test of POC {p(poc)}."
        )
    if ide_sent in ("Strong Bearish", "Bearish") or (fii_r and fii_r < 0.8):
        ratio_txt = f" (FII L/S ratio {fii_r:.2f})" if fii_r else ""
        bear.append(
            f"Institutional data shows {ide_sent.lower()} positioning{ratio_txt} — "
            f"FII positioning net short, creating institutional headwind."
        )
    if not bear:
        support = p(val or poc or (price * 0.995 if price else 0))
        bear.append(
            f"A sustained close below {support} would confirm bearish continuation, "
            f"with accelerated downside possible if PDL {p(pdl)} gives way."
        )

    # ── Most Likely Scenario ──────────────────────────────────────────────
    if direction == "BULLISH" and category in ("Strong", "High Conviction"):
        ml = f"{index} is positioned for a bullish continuation (TRS {tre_score}/100). "
        if ez:
            ml += f"Ideal CE entry on pullback to {p(ez['low'])}–{p(ez['high'])}. "
        ml += f"Thesis holds above {p(inv)}; breach of that level requires immediate exit."

    elif direction == "BEARISH" and category in ("Strong", "High Conviction"):
        ml = f"{index} is biased lower with institutional alignment confirming the move (TRS {tre_score}/100). "
        if ez:
            ml += f"Buy PE on bounces into {p(ez['low'])}–{p(ez['high'])}. "
        ml += f"Stop above {p(inv)} — a close there negates the bear thesis."

    elif has_choch:
        ml = (
            f"Change of Character suggests a potential trend reversal is underway in {index}. "
            f"Market is transitioning — avoid fresh directional bets until new structure forms above "
            f"{p(pdh)} (bull) or below {p(pdl)} (bear). Wait for one clean 15-min candle "
            f"confirming the new direction."
        )
    elif category in ("Watch", "Moderate"):
        anchor = p(poc or price)
        ml = (
            f"{index} is in a decision zone around POC {anchor} — no strong directional edge (TRS {tre_score}/100). "
            f"Watch for a 30-min close beyond {p(vah)} to go long or below {p(val)} to go short. "
            f"Avoid forcing trades in this chop zone."
        )
    else:
        ml = (
            f"Conditions in {index} are unfavourable for option buyers (TRS {tre_score}/100 — {category}). "
            f"Stay on the sidelines until VIX settles, structure clarifies, or TRS improves above 51."
        )

    # ── Risk Factors ──────────────────────────────────────────────────────
    risks: List[str] = []

    if vix > 0:
        risks.append(
            f"VIX {vix:.1f} — {_vix_desc(vix)}; option premiums are {('cheap' if vix < 15 else 'elevated')}."
        )
    if has_choch:
        risks.append(
            "Change of Character (CHOCH) detected — market structure is transitioning; "
            "trend-following entries are high-risk until a new swing forms."
        )
    if bull_trap:
        risks.append(
            "Active bull trap — false breakout pattern in play; wait for a confirmed re-break above "
            f"{p(pdh or sh)} before any CE entries."
        )
    if bear_trap:
        risks.append(
            "Active bear trap — false breakdown in play; wait for a re-break below "
            f"{p(pdl or sl)} before fresh PE entries."
        )
    if has_sweep:
        risks.append(
            "Liquidity sweep active — retail stop-hunts likely; use wider-than-normal "
            "entry triggers and do not chase price."
        )
    if ide_score < 30 or ide_score > 70:
        extreme_side = "bullish" if ide_score > 70 else "bearish"
        risks.append(
            f"Institutional positioning is at extremes ({ide_sent}) — "
            f"when smart money is this {extreme_side}, mean-reversion snapbacks can be violent."
        )
    # Universal risks
    risks.append(
        "Intraday option decay accelerates after 1:30 PM IST — "
        "any position held past 2:30 PM risks full theta loss; set hard exit time."
    )
    if len(risks) < 3:
        risks.append(
            f"PCR at {pcr:.2f} — watch for a rapid shift in put/call ratio as a leading "
            "indicator of institutional sentiment change."
        )

    # ── Verdict ───────────────────────────────────────────────────────────
    if direction == "BULLISH" and category in ("Strong", "High Conviction"):
        verdict = (
            f"Bullish — initiate CE positions with stops below {p(inv)}. "
            f"TRS {tre_score}/100 supports standard allocation."
        )
    elif direction == "BEARISH" and category in ("Strong", "High Conviction"):
        verdict = (
            f"Bearish — initiate PE positions with stops above {p(inv)}. "
            f"TRS {tre_score}/100 supports standard allocation."
        )
    elif category == "Avoid":
        verdict = (
            f"Avoid — TRS {tre_score}/100 signals conditions hostile for option buyers. "
            "Protect capital and wait."
        )
    elif category in ("Watch", "Moderate"):
        verdict = (
            f"{category} — partial allocation only. Wait for TRS to cross 70 before full sizing. "
            f"Current score: {tre_score}/100."
        )
    else:
        verdict = f"Neutral — no clear setup. TRS {tre_score}/100 ({category}). Monitor for change."

    confidence = (
        "High"
        if category == "High Conviction"
        else "Moderate" if category == "Strong" else "Low"
    )

    return {
        "bull_case": " ".join(bull[:2]),
        "bear_case": " ".join(bear[:2]),
        "most_likely_scenario": ml,
        "risk_factors": risks[:5],
        "analyst_verdict": verdict,
        "confidence": confidence,
    }
