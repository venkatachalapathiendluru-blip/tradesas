"""
backtesting/feature_flags.py — Feature flag system for all research features.

ALL flags default to False (disabled).
Production signal generation is completely unaffected when flags are OFF.

Usage:
    from backtesting.feature_flags import FLAGS
    if FLAGS.orderflow_gate:
        ...  # new logic here

Setting flags:
    In .env:  FEATURE_ORDERFLOW_GATE=true
    Or at runtime: FLAGS.orderflow_gate = True  (test only)
"""

from __future__ import annotations
import os
import logging

logger = logging.getLogger(__name__)


def _bool_env(key: str, default: bool = False) -> bool:
    """Read boolean from env var. Accepts 'true'/'1'/'yes' (case-insensitive)."""
    val = os.environ.get(key, "")
    return val.strip().lower() in ("true", "1", "yes")


class FeatureFlags:
    """
    Central feature flag registry.

    All flags are False by default.
    They can only be enabled via environment variables (set in .env).
    This prevents accidental activation in production.
    """

    def __init__(self):
        # Phase 5 — Orderflow validation gate
        self.orderflow_gate: bool = _bool_env("FEATURE_ORDERFLOW_GATE", False)

        # Phase 6 — Dynamic weight research (analysis only, no auto-apply)
        self.dynamic_weights: bool = _bool_env("FEATURE_DYNAMIC_WEIGHTS", False)

        # Phase 7 — Premium expansion filter research
        self.premium_expansion: bool = _bool_env("FEATURE_PREMIUM_EXPANSION", False)

        # Phase 8 — OI velocity signal research
        self.oi_velocity: bool = _bool_env("FEATURE_OI_VELOCITY", False)

        # Research dashboard (read-only analytics view)
        self.research_dashboard: bool = _bool_env("FEATURE_RESEARCH_DASHBOARD", False)

        # Run backtests automatically (disabled to prevent CPU load in prod)
        self.auto_backtest: bool = _bool_env("FEATURE_AUTO_BACKTEST", False)

        # Store orderflow validation results to analytics DB
        self.store_orderflow_analytics: bool = _bool_env(
            "FEATURE_STORE_ORDERFLOW", False
        )

        self._log_state()

    def _log_state(self):
        active = [
            k for k, v in vars(self).items() if not k.startswith("_") and v is True
        ]
        if active:
            logger.info("Feature flags enabled: %s", ", ".join(active))
        else:
            logger.debug("All feature flags disabled (research mode off)")

    def is_any_active(self) -> bool:
        return any(v for k, v in vars(self).items() if not k.startswith("_"))

    def as_dict(self) -> dict:
        return {k: v for k, v in vars(self).items() if not k.startswith("_")}


# Singleton — imported everywhere
FLAGS = FeatureFlags()


def get_flags_for_template() -> dict:
    """Safe dict for Django template context."""
    return {"feature_" + k: v for k, v in FLAGS.as_dict().items()}
