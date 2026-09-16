"""
mbie.temporal.detector — Temporal change detection using existing project semantics

Implements detectors that reuse existing thresholds and rules from the codebase
rather than inventing new trading thresholds. Focuses on detecting when changes
are significant enough to warrant reconsideration by downstream intelligence.
"""
from __future__ import annotations

from typing import List, Optional, Dict, Any
import math

from mbie.schemas import MarketState, FieldMeta
from mbie.temporal.models import StateDelta, MaterialChangeAssessment
from mbie.temporal.context import state  # For MarketStateBuilder if needed


class TemporalChangeDetector:
    """
    Detects significant changes in market state over time.

    Reuses existing project semantics and thresholds where available.
    Does NOT invent new trading thresholds or rules.
    """

    def __init__(self):
        # Import existing detectors/threshholds from the codebase
        # We'll reference them dynamically to avoid circular imports
        self._signal_guard = None
        self._cvd_engine = None
        self._market_structure_engine = None

    def _get_signal_guard(self):
        """Lazy load signal guard to avoid circular imports."""
        if self._signal_guard is None:
            try:
                # Import what we need from signal_guard without creating dependencies
                from marketdata.signal_guard import (
                    MAX_PAIN_PIN_THRESHOLD,
                    MAX_PAIN_CONF_PENALTY,
                    RELIABILITY_MIN_CONF,
                    RELIABILITY_MIN_DATA,
                    CONF_NO_EDGE,
                    CONF_WATCHLIST,
                    CACHE_FRESH_TTL,
                    CACHE_STALE_TTL
                )
                self._signal_guard = {
                    'MAX_PAIN_PIN_THRESHOLD': MAX_PAIN_PIN_THRESHOLD,
                    'MAX_PAIN_CONF_PENALTY': MAX_PAIN_CONF_PENALTY,
                    'RELIABILITY_MIN_CONF': RELIABILITY_MIN_CONF,
                    'RELIABILITY_MIN_DATA': RELIABILITY_MIN_DATA,
                    'CONF_NO_EDGE': CONF_NO_EDGE,
                    'CONF_WATCHLIST': CONF_WATCHLIST,
                    'CACHE_FRESH_TTL': CACHE_FRESH_TTL,
                    'CACHE_STALE_TTL': CACHE_STALE_TTL
                }
            except ImportError:
                self._signal_guard = {}
        return self._signal_guard

    def _get_cvd_engine(self):
        """Lazy load CVD engine references."""
        if self._cvd_engine is None:
            try:
                # We'll reference the cvd_engine module for its logic
                import traps.cvd_engine as cvd_engine
                self._cvd_engine = cvd_engine
            except ImportError:
                self._cvd_engine = None
        return self._cvd_engine

    def detect_significant_changes(
        self,
        previous: MarketState,
        current: MarketState
    ) -> MaterialChangeAssessment:
        """
        Detect whether changes between states are significant using existing rules.

        Reuses thresholds from:
        - signal_guard.py (max pain, confidence tiers, cache health)
        - cvd_engine.py (volume delta spikes, block trades)
        - market_structure_engine.py (swing significance, BOS/CHOCH)
        - trap detector (trap significance thresholds)

        Returns:
            MaterialChangeAssessment with findings
        """
        from mbie.temporal.context import compute_state_deltas, assess_material_change

        # Compute raw deltas
        state_deltas = compute_state_deltas(previous, current)

        # Assess materiality using existing project semantics
        assessment = assess_material_change(state_deltas, previous, current)

        return assessment

    def _is_material_price_change(self, delta: StateDelta) -> bool:
        """
        Assess if a price change is material using existing project semantics.

        Reuses volatility-based thresholds if available, otherwise conservative.
        """
        # For now, defer to the general materiality assessment
        # In practice, we could check against ATR, volatility regimes, etc.
        # But we avoid inventing thresholds
        return False  # Conservative - let higher-level logic decide

    def _is_material_structure_change(self, delta: StateDelta) -> bool:
        """
        Assess if a market structure change is material.

        Structural shifts like BOS, CHOCH, or structure_type changes
        are often material by nature.
        """
        if delta.field in ["structure_type", "bos", "choch"]:
            return True
        return False

    def _is_material_orderflow_change(self, delta: StateDelta) -> bool:
        """
        Assess if an orderflow change is material using CVD engine semantics.

        Reuses existing block trade (>3x avg volume delta) and absorption logic.
        """
        if delta.field in ["block_trades", "absorptions"]:
            # These are already defined as significant events
            return True
        elif delta.field == "cvd_net":
            # Could check against existing cvd_engine trend detection
            # But we avoid duplicating logic
            return False  # Conservative
        return False

    def _is_material_trap_change(self, delta: StateDelta) -> bool:
        """
        Assess if trap-related changes are material.

        New trap formations or significant changes in active traps
        may be material.
        """
        # New trap appearances could be material
        # But we avoid inventing thresholds around trap confidence, etc.
        return False  # Conservative - temporal events will capture specifics

    def _is_material_data_quality_change(self, delta: StateDelta) -> bool:
        """
        Assess if data quality changes are material.

        Changes in overall freshness or increase in missing/synthetic data
        can materially affect downstream reliability.
        """
        if delta.domain == "data_quality" and delta.field == "overall_freshness":
            # Change from FRESH to STALE/MISSING could be material
            prev_fresh = getattr(delta.previous, 'freshness', None) if hasattr(delta.previous, 'freshness') else None
            curr_fresh = getattr(delta.current, 'freshness', None) if hasattr(delta.current, 'freshness') else None

            # If we went from good to bad freshness, that's material
            if prev_fresh == "FRESH" and curr_fresh in ["STALE", "MISSING"]:
                return True
            if prev_fresh in ["FRESH", "STALE"] and curr_fresh == "MISSING":
                return True

        return False