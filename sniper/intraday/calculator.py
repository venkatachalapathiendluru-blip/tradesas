"""
sniper/intraday/calculator.py

Pure, deterministic implementation of the Intraday Sniper level calculations
reverse-engineered from the strategy workbook (`~/Downloads/sni 8.xlsx`).

This module is deliberately free of Django / DB / API / frontend concerns:
given the five strategy inputs it returns the exact same numbers the workbook
produces:

    CE intrinsic = spot_close - ce_strike
    PE intrinsic = pe_strike    - spot_close
    combined     = ce_premium + pe_premium
    average      = combined / 2
    CE base      = average + ce_intrinsic
    PE base      = average + pe_intrinsic
    CE levels    = [base - step, base, base + step]
    PE levels    = [base - step, base, base + step]

Source cells (see INTRADAY_SNIPER_STRATEGY_SPEC_2026-09-24.md):
    R4/R5, T5/S5, L14, L15, L18, L19, L17, L23, L24, L22
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List

FORMULA_VERSION = "0.1.0"

# ── Workbook-literal gate thresholds (IV Check block Q2:T6) ────────────────
IV_CHECK_CE_THRESHOLD = 20   # cell S3: "value check for CE more that 20"
IV_CHECK_PE_THRESHOLD = 100  # cell T3: "Value check for PE more that 100"


@dataclass(frozen=True)
class SniperInput:
    """The five strategy inputs, mirroring the workbook's input cells."""

    spot_close: float
    ce_strike: float
    pe_strike: float
    ce_premium: float
    pe_premium: float
    strike_step: float = 50.0

    def validate(self) -> None:
        """Raise ValueError on inputs the workbook formula cannot meaningfully process."""
        if self.strike_step <= 0:
            raise ValueError("strike_step must be positive")
        if self.spot_close is None or not self.spot_close > 0:
            raise ValueError("spot_close must be positive")
        if self.ce_strike is None or not self.ce_strike > 0:
            raise ValueError("ce_strike must be positive")
        if self.pe_strike is None or not self.pe_strike > 0:
            raise ValueError("pe_strike must be positive")
        for name, v in (
            ("ce_premium", self.ce_premium),
            ("pe_premium", self.pe_premium),
        ):
            if v is None:
                raise ValueError(f"{name} must be numeric")
            # 0 is allowed (a valid but unusable premium); negatives are invalid.
            if v < 0:
                raise ValueError(f"{name} must be >= 0 (got {v})")


@dataclass(frozen=True)
class SniperCalc:
    inputs: SniperInput
    ce_intrinsic: float
    pe_intrinsic: float
    combined_premium: float
    average_premium: float
    ce_base: float
    pe_base: float
    ce_levels: List[float] = field(default_factory=list)
    pe_levels: List[float] = field(default_factory=list)
    ce_iv_ok: bool = False
    pe_iv_ok: bool = False
    formula_version: str = FORMULA_VERSION

    def as_dict(self) -> Dict:
        return {
            "spot": self.inputs.spot_close,
            "ce_strike": self.inputs.ce_strike,
            "pe_strike": self.inputs.pe_strike,
            "ce_premium": self.inputs.ce_premium,
            "pe_premium": self.inputs.pe_premium,
            "strike_step": self.inputs.strike_step,
            "ce_intrinsic": self.ce_intrinsic,
            "pe_intrinsic": self.pe_intrinsic,
            "combined_premium": self.combined_premium,
            "average_premium": self.average_premium,
            "ce_base": self.ce_base,
            "pe_base": self.pe_base,
            "ce_levels": self.ce_levels,
            "pe_levels": self.pe_levels,
            "ce_iv_ok": self.ce_iv_ok,
            "pe_iv_ok": self.pe_iv_ok,
            "formula_version": self.formula_version,
        }


def calculate_sniper_levels(
    spot_close: float,
    ce_strike: float,
    pe_strike: float,
    ce_premium: float,
    pe_premium: float,
    strike_step: float = 50.0,
) -> SniperCalc:
    """Deterministic strategy calculation (workbook-formula faithful)."""
    inp = SniperInput(spot_close, ce_strike, pe_strike, ce_premium, pe_premium, strike_step)
    inp.validate()

    ce_intrinsic = round(spot_close - ce_strike, 4)
    pe_intrinsic = round(pe_strike - spot_close, 4)
    combined = round(ce_premium + pe_premium, 4)
    average = round(combined / 2, 4)
    ce_base = round(average + ce_intrinsic, 4)
    pe_base = round(average + pe_intrinsic, 4)

    # Workbook levels are base ± the NIFTY strike step (hardcoded 50 in the sheet).
    ce_levels = [
        round(ce_base - strike_step, 4),
        round(ce_base, 4),
        round(ce_base + strike_step, 4),
    ]
    pe_levels = [
        round(pe_base - strike_step, 4),
        round(pe_base, 4),
        round(pe_base + strike_step, 4),
    ]

    return SniperCalc(
        inputs=inp,
        ce_intrinsic=ce_intrinsic,
        pe_intrinsic=pe_intrinsic,
        combined_premium=combined,
        average_premium=average,
        ce_base=ce_base,
        pe_base=pe_base,
        ce_levels=ce_levels,
        pe_levels=pe_levels,
        ce_iv_ok=ce_intrinsic > IV_CHECK_CE_THRESHOLD,
        pe_iv_ok=pe_intrinsic > IV_CHECK_PE_THRESHOLD,
    )


def select_strikes(spot_close: float, strike_step: float = 50.0) -> Dict[str, int]:
    """
    Deterministic strike selection matching the workbook example
    (spot 23130, step 50 → CE 23100, PE 23200).

    CE = floor(spot / step) * step      (nearest ATM/ITM CE below the print)
    PE = ceil(spot / step) * step + step  (ITM PE; = CE + 2*step in the example)

    NOTE: the workbook stores these as MANUAL entry cells; only a single
    example pins the relationship. See UNRESOLVED_STRATEGY_RULE (strike distance)
    in the strategy spec. This encoder is the deterministic default.
    """
    if strike_step <= 0:
        raise ValueError("strike_step must be positive")
    if not spot_close or spot_close <= 0:
        raise ValueError("spot_close must be positive")
    import math

    ev = float(spot_close) / strike_step
    ce = math.floor(ev) * strike_step
    pe = (math.ceil(ev) + 1) * strike_step
    return {
        "ce_strike": int(ce),
        "pe_strike": int(pe),
        "strike_step": float(strike_step),
    }

def build_trade_plan(
    side: str,
    levels: Dict,
    entry: float,
    strike_step: float = 50.0,
    lot_size: int = 0,
) -> Dict:
    """
    Entry/SL/target plan for a triggered side, built only from the sheet's own
    three levels for that side: [base - step, base, base + step].

    The workbook has no SL/target cells, so (spec EXIT_SL_TARGET default):
        SL      = base - step (the lower level)
        T1 / T2 = the next two levels on the ladder base, base+step,
                  base+2*step, ... that sit at least step/2 above the entry
                  (a level a few points away is not a target — in the
                  workbook example entry 152 vs base 155 would give T1 = +3).
    An entry at/below the SL level is not tradeable (``valid`` False).
    """
    side = side.upper()
    lv = levels["ce_levels"] if side == "CE" else levels["pe_levels"]
    base = lv[1]
    sl = lv[0]
    ladder = [round(base + k * strike_step, 4) for k in range(0, 8)]
    ahead = [x for x in ladder if x >= entry + strike_step / 2]
    t1, t2 = ahead[0], ahead[1]
    valid = entry > sl
    risk = round(entry - sl, 2)
    plan = {
        "side": side,
        "strike": levels["ce_strike"] if side == "CE" else levels["pe_strike"],
        "entry": round(entry, 2),
        "sl": sl,
        "t1": t1,
        "t2": t2,
        "valid": valid,
        "note": None if valid else "premium already at/below the SL level — no entry",
        "risk_pts": risk,
        "rr_t1": round((t1 - entry) / risk, 2) if valid and risk > 0 else None,
        "lot_size": lot_size or None,
    }
    if lot_size and valid:
        plan["lot_risk"] = round(risk * lot_size)
        plan["lot_t1"] = round((t1 - entry) * lot_size)
        plan["lot_t2"] = round((t2 - entry) * lot_size)
        plan["capital_lot"] = round(entry * lot_size)
    return plan
