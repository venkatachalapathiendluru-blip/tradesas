"""
sniper/intraday/replay.py

Deterministic replay capability for the Intraday Sniper.

Given historical 1-minute index bars plus a historical CE/PE LTP series, replay
reproduces the exact reference candle, levels, state path and (provisional)
focus outcomes the engine would have produced through the day.

This is a deterministic reproduction tool — it makes NO profitability claim and
does not optimise thresholds (strategy Phase 18).
"""

from __future__ import annotations

import datetime
import logging
from typing import Dict, List, Optional

from .candle import now_ist
from .engine import LiveProvider, compute_intraday_sniper
from .state_machine import DictBackend

logger = logging.getLogger(__name__)

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))


class ReplayProvider:
    """In-memory provider that serves historical bars and LTP snapshots."""

    def __init__(
        self,
        bars: List[Dict],
        ltp_series: List[Dict],
        stop_data_params: Dict,
    ):
        self._bars = bars
        self._ltp = sorted(
            ltp_series,
            key=lambda r: r.get("ts", ""),
        )
        self._steps = stop_data_params.get("strike_step", 50.0)
        self._meta = stop_data_params.get("meta", {})

    def intraday_candles(self, index: str) -> List[Dict]:
        return self._bars

    def live_cache(self, index: str) -> Optional[Dict]:
        if not self._ltp:
            return None
        latest = self._ltp[-1]
        chain = {int(k): v for k, v in (latest.get("chain") or {}).items()}
        return {
            "spot": latest.get("spot"),
            "source": latest.get("source") or "upstox",
            "chain": chain,
            "expiry": latest.get("expiry"),
            "observed_at": latest.get("ts"),
            "_age_s": float(latest.get("age_s") or 0.0),
        }

    def index_config(self, index: str) -> Dict:
        return {
            "strike_step": self._steps,
            "lot_size": int(self._meta.get("lot_size") or 0),
        }

    def market_session(self, trading_day) -> str:
        # Replay always assumes the bars exist ⇒ a real session happened.
        return "live"


def _pts(ts) -> datetime.datetime:
    if isinstance(ts, datetime.datetime):
        return ts.astimezone(IST)
    return datetime.datetime.fromisoformat(str(ts)).astimezone(IST)


def replay(
    index: str,
    day_bars: List[Dict],
    ltp_series: List[Dict],
    *,
    step: float = 50.0,
    provisional: Optional[Dict] = None,
) -> Dict:
    """
    Replay the strategy across a historical day.

    Args:
        index:       "NIFTY" (or any supported index).
        day_bars:    1-minute bars [{ts, open, high, low, close, volume}].
        ltp_series:  chronological [{ts, spot, chain:{strike:{ce,pe}}}].
        provisional: provisional trigger config override (default off).
    Returns:
        {reference_candle, levels, state, evaluations:[...], formula_version}
    """
    if not day_bars or not ltp_series:
        raise ValueError("replay requires day_bars and ltp_series")

    series = sorted(ltp_series, key=lambda r: r.get("ts", ""))
    first = _pts(series[0]["ts"])
    last = _pts(series[-1]["ts"])

    backend = DictBackend()

    # ── Reference capture + level computation at the earliest point ─────────
    step_provider = ReplayProvider(
        day_bars, [series[0]], {"strike_step": step, "meta": {}}
    )
    base = compute_intraday_sniper(
        index,
        now=first,
        provider=step_provider,
        backend=backend,
        persist=True,
        provisional=provisional,
    )

    # ── Walk the whole day on ONE shared state machine ─────────────────────
    evaluations = []
    for pt in series:
        pt_provider = ReplayProvider(
            day_bars, [pt], {"strike_step": step, "meta": {}}
        )
        ev = compute_intraday_sniper(
            index,
            now=_pts(pt["ts"]),
            provider=pt_provider,
            backend=backend,
            persist=True,
            provisional=provisional,
        )
        evaluations.append(
            {
                "ts": pt.get("ts"),
                "spot": pt.get("spot"),
                "state": ev["state"],
                "signal_status": ev["signal_status"],
                "signal": ev["signal"],
                "focus_ce": ev["focus_rules"]["provisional_results"].get("focus_ce"),
                "focus_pe": ev["focus_rules"]["provisional_results"].get("focus_pe"),
                "trigger_reason": ev["focus_rules"]["provisional_results"].get(
                    "trigger_reason"
                ),
            }
        )

    final = evaluations[-1] if evaluations else {}
    return {
        "index": index.upper(),
        "reference_candle": base["reference_candle"],
        "levels": base["levels"],
        "calculations": base["calculations"],
        "iv_check": base["iv_check"],
        "focus_rules": base["focus_rules"],
        "formula_version": base["formula_version"],
        "state": final.get("state"),
        "signal": final.get("signal"),
        "signal_status": final.get("signal_status"),
        "evaluations": evaluations,
        "note": "Deterministic reproduction only — no profitability claim.",
    }