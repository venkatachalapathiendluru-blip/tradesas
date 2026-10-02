"""Static evidence-dependency map for signal sources.

Owner decision: "confluence" must count independent EVIDENCE, not engines.
Two engines that read the same underlying data are one confirmation.  Groups
below come from the actual imports/inputs of each engine (see
marketdata/secondary_signal_tasks.py and the engine modules); they are
metadata only and change no signal, score or threshold.

  CHAIN   - broker option-chain cache (spot, ATM premium, PCR, walls, OI, IV)
  TAPE    - yfinance 5m/15m EMA + momentum (scalp_engine helpers, tape gate)
  FLOW    - traps.* order-flow (CVD / smart-money / signal_composer)
  NEWS    - news articles + US futures / Gift Nifty
"""
from __future__ import annotations

SOURCE_EVIDENCE_GROUPS = {
    "TREND": frozenset({"CHAIN", "TAPE", "FLOW", "NEWS"}),
    "SCALP": frozenset({"CHAIN", "TAPE"}),
    "VOLPROFILE": frozenset({"CHAIN", "TAPE"}),
    "SMARTMONEY": frozenset({"CHAIN", "FLOW"}),
    "NIGHTPLAN": frozenset({"CHAIN", "FLOW"}),
    "HARMONICS": frozenset({"CHAIN", "TAPE", "FLOW"}),
    "OCCHAIN": frozenset({"CHAIN", "TAPE"}),
    "NEWS": frozenset({"NEWS", "TAPE"}),
}


def independent_evidence_groups(sources) -> frozenset:
    """Distinct evidence groups behind a set of agreeing sources."""
    groups = set()
    for s in sources:
        groups |= SOURCE_EVIDENCE_GROUPS.get(str(s).upper(), frozenset({f"UNKNOWN:{s}"}))
    return frozenset(groups)


def shared_dependencies(a: str, b: str) -> frozenset:
    """Evidence groups two sources have in common (empty => independent)."""
    return SOURCE_EVIDENCE_GROUPS.get(a.upper(), frozenset()) & SOURCE_EVIDENCE_GROUPS.get(b.upper(), frozenset())
