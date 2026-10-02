"""
sniper/intraday/spec.py

Strategy-specification constants and the explicit registry of
UNRESOLVED_STRATEGY_RULE entries inherited from the manual workbook.

The Intraday Sniper workbook (sni 8.xlsx) encodes the LEVEL mathematics exactly
but the right-hand "Focus CE / Focus PE" block is prose, not formulas.  Every
question Phase 3 asked about the trigger is recorded here so the engine never
claims a resolved signal where the source did not specify one.
"""

from __future__ import annotations

from typing import Dict, List

STRATEGY_NAME = "INTRADAY_SNIPER"
FORMULA_VERSION = "0.2.0"

# ── Underlying ───────────────────────────────────────────────────────────────
# Workbook header: "Based Nifty 1st 5 min candle" → NIFTY is the only documented
# underlying. The engine is index-parameterised for data availability.
DOCUMENTED_UNDERLYING = ["NIFTY"]
SUPPORTED_UNDERLYING = ["NIFTY", "SENSEX", "BANKNIFTY"]

# ── Reference candle ─────────────────────────────────────────────────────────
SESSION_START_IST = "09:15"
REFERENCE_WINDOW = (SESSION_START_IST, "09:20")  # inclusive start, exclusive end
REFERENCE_BARS = 5  # 1-minute bars

# ── IV Check gates (workbook S3 / T3) ────────────────────────────────────────
CE_IV_MIN = 20   # "value check for CE more that 20"
PE_IV_MIN = 100  # "Value check for PE more that 100"

# ── Focus-rule thresholds (workbook R14 / R18) ───────────────────────────────
FOCUS_CE_RULE_LABEL = "IF PE ITM close below"          # workbook R13
FOCUS_CE_THRESHOLD_REF = "average_premium"             # workbook R14 = Average value
FOCUS_PE_RULE_LABEL = "IF CE ATM/ITM close below"      # workbook R17 ("ID" = IF)
# v0.2.0: R18 (=L13) is the CE premium DISPLAY cell — it mirrors S14 (=M13, the
# PE premium) in the Focus-CE row. The sheet simply omits the threshold cell for
# the Focus-PE row; the symmetric reading is "CE close below the average" (L15).
# The v0.1 reading (CE below its own 09:20 price) fires on the first down-tick.
FOCUS_PE_THRESHOLD_REF = "average_premium"


def unresolved_rules() -> List[Dict[str, str]]:
    """Every rule the source does NOT pin down, with the default the engine uses.

    v0.2.0: the owner asked for the strategy to be implemented, so each gap now
    carries an explicit, conservative default. Change them here, not in code.
    """
    return [
        {
            "id": "TRIGGER_OPERATOR",
            "default": "strict '<' (below means below)",
            "question": "Focus rules use '<', '<=', '>' or '>='?",
            "source": "workbook labels use only the word 'below'; no operator cell exists",
        },
        {
            "id": "TRIGGER_OBJECT",
            "default": 'live LTP from the option-chain cache',
            "question": "Is the focus threshold compared against LTP or candle close?",
            "source": "workbook text 'close below' is ambiguous (close = LTP snapshot vs bar close)",
        },
        {
            "id": "TRIGGER_TIMEFRAME",
            "default": 'every poll / 1-minute Celery tick',
            "question": "Which timeframe does the closing candle use (5m/15m/any)?",
            "source": "not specified",
        },
        {
            "id": "TRIGGER_CONFIRMATION",
            "default": 'condition must hold on 2 consecutive evaluations (WATCHING -> TRIGGERED)',
            "question": "Does the crossing need one candle confirmation?",
            "source": "not specified",
        },
        {
            "id": "TRIGGER_VALIDITY_AFTER_CROSS",
            "default": 'if focus flips before confirmation, re-arm (back to LEVELS_CALCULATED)',
            "question": "Does the trigger remain valid after being crossed?",
            "source": "not specified",
        },
        {
            "id": "TRIGGER_REVERSAL",
            "default": 'no — one signal per index per day',
            "question": "Can the signal reverse (Focus CE -> Focus PE)?",
            "source": "not specified",
        },
        {
            "id": "TRIGGER_BOTH",
            "default": 'both premiums below average = decay, no directional move -> WAIT',
            "question": "What happens if both CE and PE conditions occur?",
            "source": "not specified",
        },
        {
            "id": "TRIGGER_NEITHER",
            "default": 'WAIT; no fresh signal after 14:30 IST -> EXPIRED',
            "question": "What happens if neither condition ever occurs?",
            "source": "not specified",
        },
        {
            "id": "STRIKE_DISTANCE",
            "default": 'CE = floor(spot/step)*step, PE = CE-side ceil + step (matches the example)',
            "question": "Exact relationship of PE strike to CE strike on all days?",
            "source": "single example pins CE=floor(spot) and PE=CE+2*step; selection cells are manual entries",
        },
        {
            "id": "IV_CHECK_GATE_ROLE",
            "default": "informational only — with this strike rule PE intrinsic is always <= 2*step (100), so 'PE > 100' can never pass",
            "question": "Do the IV-check gates (CE>20 / PE>100) gate the focus decision or block trading?",
            "source": "not specified",
        },
        {
            "id": "EXIT_SL_TARGET",
            "default": "entry = LTP at confirmation; SL = side base - step; T1/T2 = next two ladder levels (base, base+step, ...) at least step/2 above entry (see build_trade_plan)",
            "question": "Entry price, stop-loss, target rules?",
            "source": "not documented in workbook",
        },
        {
            "id": "EXPIRY_RESTRICTION",
            "default": 'any trading day',
            "question": "Is the strategy expiry-day only, or any session day?",
            "source": "not documented",
        },
    ]


# ── Trigger configuration (owner defaults, v0.2.0) ───────────────────────────
# Signal-only: nothing here places orders or writes TradeSignal rows.
PROVISIONAL_TRIGGER_CONFIG = {
    "enabled": True,
    "comparison": "<",
    "object": "ltp",
    "timeframe": "1m",
    "confirmation_bars": 2,  # WATCHING (1st hit) -> TRIGGERED (2nd consecutive hit)
    "valid_after_cross": False,  # focus flip before confirmation re-arms the watch
    "reversal_allowed": False,
    "both_sides": "WAIT",
    "neither": "WAIT",
    "no_new_signal_after": "14:30",  # IST; matches the platform's 2:30 PM exit rule
}
