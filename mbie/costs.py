"""
MBIE P10 support — a real transaction-cost / slippage model for research outcomes.

Why this module exists
----------------------
``mbie.robustness`` used to *record* cost and slippage perturbations without
ever applying a cost to an outcome, and reported a constant ``K_DEFAULT`` as
if it were a measured ``pattern_count``.  A sensitivity experiment that does
not change the measurement is not a sensitivity experiment.

This module supplies the arithmetic the experiments need, on top of the cost
parameters the repository already uses.  It is deliberately small and
deterministic — no broker API, no I/O, no DB access.

Cost parameters: where they come from
-------------------------------------
There is **no authoritative broker charge table** in this repository, so none
is invented here.  The defaults are the option-premium percentages the
repository's own option backtester already deducts, referenced rather than
re-derived:

* ``marketdata/backtest_engine.py`` (net-P&L block) deducts
  ``spread = 2% of entry premium``, ``slippage = 0.5% of entry premium`` and
  ``charges = 0.05% of entry premium``.
* ``autotrade.AutoTradeProfile.brokerage`` defaults to ``20`` (INR per lot),
  which is the same fallback ``autotrade/trade_memory_bridge.py`` applies.

Both are *research* parameters, not a broker contract.  They are dataclass
fields with defaults, so a caller (or a future config) can override every one
of them without touching this module.  The provenance string travels with every
result so a reader can never mistake these for a broker's actual charges.

Accounting convention
---------------------
Costs are expressed in **percentage points of the entry premium**, matching the
``return_pct`` unit that ``mbie.outcome`` produces.  By default they are
charged **once, on the entry premium**, which is the same convention
``marketdata/backtest_engine.py`` uses.  Set ``round_turn=True`` to charge the
entry and the exit premium instead.

The four buckets are always reported separately, never merged:

    GROSS   – what the strategy did with no costs at all
    COST    – spread + statutory/transaction charges
    SLIPPAGE– execution slippage
    NET     – GROSS − COST − SLIPPAGE
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Dict, Optional

from .outcome import (
    EVENT_STOP,
    EVENT_TARGET,
    EVENT_TIMEOUT,
    STOP_PCT_DEFAULT,
    TARGET_PCT_DEFAULT,
)


COST_MODEL_PROVENANCE = (
    "Research cost parameters, not broker charges. Percentages mirror the "
    "option-premium cost deduction already used by marketdata.backtest_engine "
    "(2% spread / 0.5% slippage / 0.05% charges of entry premium); the "
    "per-lot brokerage default mirrors autotrade.AutoTradeProfile.brokerage."
)

#: 1 basis point expressed in percentage points of premium (1 bp = 0.01%).
BPS_TO_PERCENT = 0.01


@dataclass(frozen=True)
class CostModel:
    """Configurable research cost/slippage parameters (all % of entry premium)."""

    spread_pct: float = 2.0
    slippage_pct: float = 0.5
    charges_pct: float = 0.05
    brokerage_per_lot: float = 0.0
    round_turn: bool = False
    provenance: str = COST_MODEL_PROVENANCE

    # ── derived buckets ────────────────────────────────────────────────
    @property
    def transaction_cost_pct(self) -> float:
        """COST bucket: spread + statutory/transaction charges, per charge event."""
        return float(self.spread_pct) + float(self.charges_pct)

    @property
    def slippage_total_pct(self) -> float:
        """SLIPPAGE bucket, per charge event."""
        return float(self.slippage_pct)

    @property
    def cost_pct_per_charge(self) -> float:
        return self.transaction_cost_pct + self.slippage_total_pct

    @property
    def total_cost_pct(self) -> float:
        """Total percentage points removed from ``return_pct`` per trade."""
        multiplier = 2.0 if self.round_turn else 1.0
        return self.cost_pct_per_charge * multiplier

    def with_bps(self, bps: float) -> "CostModel":
        """Copy of this model with ``bps`` basis points added to transaction cost."""
        return replace(
            self, spread_pct=float(self.spread_pct) + float(bps) * BPS_TO_PERCENT
        )

    def with_slippage_pct(self, slippage_pct: float) -> "CostModel":
        """Copy of this model with the slippage leg replaced."""
        return replace(self, slippage_pct=float(slippage_pct))

    def to_dict(self) -> Dict[str, Any]:
        return {
            "spread_pct": self.spread_pct,
            "slippage_pct": self.slippage_pct,
            "charges_pct": self.charges_pct,
            "brokerage_per_lot": self.brokerage_per_lot,
            "round_turn": bool(self.round_turn),
            "transaction_cost_pct": round(self.transaction_cost_pct, 6),
            "slippage_total_pct": round(self.slippage_total_pct, 6),
            "total_cost_pct": round(self.total_cost_pct, 6),
            "provenance": self.provenance,
        }


#: Default research cost model (see module docstring for provenance).
DEFAULT_COST_MODEL = CostModel()


def apply_cost_model(
    gross_return_pct: float,
    cost_model: Optional[CostModel] = None,
    *,
    entry_premium: Optional[float] = None,
    lot_size: Optional[int] = None,
    lots: int = 1,
) -> Dict[str, Any]:
    """Apply one cost model to a single gross outcome.

    Returns the four buckets separately: ``GROSS``, ``COST``, ``SLIPPAGE`` and
    ``NET``.  ``brokerage`` is only included when an entry premium *and* a lot
    size are both known — it is a rupee-per-lot charge and cannot be expressed
    as a premium percentage without them, so it is never guessed.
    """
    model = cost_model or DEFAULT_COST_MODEL
    gross = float(gross_return_pct)
    multiplier = 2.0 if model.round_turn else 1.0

    cost_pct = model.transaction_cost_pct * multiplier
    slippage_pct = model.slippage_total_pct * multiplier
    net = gross - cost_pct - slippage_pct

    brokerage = None
    if model.brokerage_per_lot and entry_premium and lot_size and entry_premium > 0:
        brokerage = float(model.brokerage_per_lot) * int(lots)
        # brokerage is per lot on a round turn, independent of round_turn flag
        net -= (brokerage / (float(entry_premium) * int(lot_size))) * 100.0

    return {
        "GROSS_return_pct": round(gross, 4),
        "COST_pct": round(cost_pct, 4),
        "SLIPPAGE_pct": round(slippage_pct, 4),
        "brokerage_inr_per_lot": round(brokerage, 2) if brokerage is not None else None,
        "NET_return_pct": round(net, 4),
        "total_drag_pct": round(gross - net, 4),
        "cost_model": model.to_dict(),
    }


def net_outcome_label(
    net_return_pct: float,
    *,
    target_pct: float = TARGET_PCT_DEFAULT,
    stop_pct: float = STOP_PCT_DEFAULT,
) -> str:
    """Re-derive the P6 first-touch label from a **net** return.

    The label vocabulary is reused from ``mbie.outcome`` so a net result is
    directly comparable with a gross one (``TARGET_FIRST`` / ``STOP_FIRST`` /
    ``TIMEOUT``).
    """
    value = float(net_return_pct)
    if value >= float(target_pct):
        return EVENT_TARGET
    if value <= float(stop_pct):
        return EVENT_STOP
    return EVENT_TIMEOUT


def entry_premium_from_outcome(outcome: Dict) -> Optional[float]:
    """Recover the entry premium from a P6 horizon result.

    ``mbie.outcome`` reports ``exit_premium`` and ``return_pct`` relative to the
    entry premium, so the entry premium is recoverable exactly; no assumption
    about strike, IV or lot size is needed for the percentage-only model.
    Returns ``None`` when the pair is not self-consistent.
    """
    if not isinstance(outcome, dict):
        return None
    exit_premium = outcome.get("exit_premium")
    return_pct = outcome.get("return_pct")
    if exit_premium is None or return_pct is None:
        return None
    try:
        factor = 1.0 + float(return_pct) / 100.0
        if factor <= 0:
            return None
        return float(exit_premium) / factor
    except (TypeError, ValueError):
        return None


def evaluate_members(
    members,
    cost_model: Optional[CostModel] = None,
    *,
    horizon: str = "EOD",
    target_pct: float = TARGET_PCT_DEFAULT,
    stop_pct: float = STOP_PCT_DEFAULT,
) -> Dict[str, Any]:
    """Apply a cost model across a P8 corpus and report the measured rollup.

    ``members`` are ``patterns._load_corpus_decisions`` rows.  Every member is
    processed exactly once.  A member with no numeric ``return_pct`` is
    **excluded and reported** (never re-paired with a neighbour), so the GROSS
    and NET label counts always refer to the same rows.

    Nothing is estimated: if no member has a usable return, the result is
    ``NOT_IMPLEMENTED``-shaped (``net_implemented: False``) rather than a
    fabricated zero.
    """
    model = cost_model or DEFAULT_COST_MODEL
    gross_rows = []
    excluded = []
    for position, member in enumerate(members):
        outcome = (member or {}).get("outcome") or {}
        raw = outcome.get("return_pct")
        if raw is None:
            excluded.append({"position": position, "reason": "MISSING_RETURN_PCT",
                             "day": (member or {}).get("day")})
            continue
        try:
            gross = float(raw)
        except (TypeError, ValueError):
            excluded.append({"position": position, "reason": "NON_NUMERIC_RETURN_PCT",
                             "day": (member or {}).get("day")})
            continue
        gross_rows.append((position, member, gross))

    usable = len(gross_rows)
    if not usable:
        return {
            "net_implemented": False,
            "reason": "NO_USABLE_OUTCOMES",
            "detail": "No corpus member carried a numeric return_pct; costs "
                      "cannot be applied to an outcome that does not exist.",
            "horizon": horizon,
            "sample_size": 0,
            "excluded": excluded,
            "cost_model": model.to_dict(),
        }

    gross_labels, net_labels = [], []
    gross_returns, net_returns = [], []
    cost_total = slippage_total = 0.0
    for _, member, gross in gross_rows:
        outcome = (member or {}).get("outcome") or {}
        applied = apply_cost_model(
            gross, model, entry_premium=entry_premium_from_outcome(outcome),
        )
        gross_labels.append(outcome.get("label"))
        gross_returns.append(applied["GROSS_return_pct"])
        net_returns.append(applied["NET_return_pct"])
        net_labels.append(net_outcome_label(
            applied["NET_return_pct"], target_pct=target_pct, stop_pct=stop_pct,
        ))
        cost_total += applied["COST_pct"]
        slippage_total += applied["SLIPPAGE_pct"]

    flips = [
        {
            "day": (gross_rows[i][1] or {}).get("day"),
            "decision_time": (gross_rows[i][1] or {}).get("decision_time"),
            "GROSS_label": gross_labels[i],
            "NET_label": net_labels[i],
            "GROSS_return_pct": gross_returns[i],
            "NET_return_pct": net_returns[i],
        }
        for i in range(usable)
        if gross_labels[i] != net_labels[i]
    ]

    return {
        "net_implemented": True,
        "horizon": horizon,
        "sample_size": usable,
        "GROSS": {
            "avg_return_pct": round(sum(gross_returns) / usable, 4),
            "target_count": sum(1 for l in gross_labels if l == EVENT_TARGET),
            "stop_count": sum(1 for l in gross_labels if l == EVENT_STOP),
            "timeout_count": sum(1 for l in gross_labels if l == EVENT_TIMEOUT),
            "win_rate": _rate(gross_labels, EVENT_TARGET),
        },
        "COST": {
            "avg_pct_points": round(cost_total / usable, 4),
            "per_trade_pct": round(model.transaction_cost_pct
                                   * (2.0 if model.round_turn else 1.0), 4),
        },
        "SLIPPAGE": {
            "avg_pct_points": round(slippage_total / usable, 4),
            "per_trade_pct": round(model.slippage_total_pct
                                   * (2.0 if model.round_turn else 1.0), 4),
        },
        "NET": {
            "avg_return_pct": round(sum(net_returns) / usable, 4),
            "target_count": sum(1 for l in net_labels if l == EVENT_TARGET),
            "stop_count": sum(1 for l in net_labels if l == EVENT_STOP),
            "timeout_count": sum(1 for l in net_labels if l == EVENT_TIMEOUT),
            "win_rate": _rate(net_labels, EVENT_TARGET),
        },
        "label_flips": len(flips),
        "label_flip_detail": flips[:20],
        "excluded": excluded,
        "cost_model": model.to_dict(),
        "target_pct": target_pct,
        "stop_pct": stop_pct,
    }


def _rate(labels, wanted: str) -> Optional[float]:
    if not labels:
        return None
    return round(sum(1 for l in labels if l == wanted) / len(labels), 4)


__all__ = [
    "BPS_TO_PERCENT",
    "COST_MODEL_PROVENANCE",
    "CostModel",
    "DEFAULT_COST_MODEL",
    "apply_cost_model",
    "entry_premium_from_outcome",
    "evaluate_members",
    "net_outcome_label",
]
