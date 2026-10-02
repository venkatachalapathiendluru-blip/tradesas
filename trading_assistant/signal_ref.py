"""Canonical ``TradeSignal`` id extraction from an ``AutoTrade.signal_ref``.

Lives outside the ``autotrade`` package on purpose: both the trade-memory
bridge (which must not import engine modules) and read-side analytics need this
one normalization, and the architecture guards in
``tests/test_trade_memory_phase8.py`` forbid either of them from depending on
the other. One implementation, imported by both.
"""
from __future__ import annotations

from typing import Optional


def canonical_signal_id(trade) -> Optional[str]:
    """Normalize AutoTrade.signal_ref to the numeric TradeSignal PK.

    ``signal_ref`` may be ``TradeSignal:123``,
    ``WAR_ROOM_AUTO:SMARTMONEY:123``, a bare ``123`` string, or absent — all
    map to the plain PK string that ``TradeMemory.signal_id`` expects. Refs that
    carry no signal PK (``TERMINAL:NIFTY``, ``OC_MANUAL``, ``SIMULATOR``,
    ``war_room_manual:*``) return None: explicit unknown linkage, never a
    fabricated ref.
    """
    ref = str(getattr(trade, "signal_ref", "") or "").strip()
    if not ref:
        return None
    if ":" in ref:
        ref = ref.split(":")[-1]
    ref = ref.strip()
    if ref.isdigit():
        return ref
    return None
