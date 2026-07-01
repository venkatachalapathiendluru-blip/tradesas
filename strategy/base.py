"""
strategy/base.py — Plugin base class for all trading strategies.

Every strategy (ORB, VWAP, SmartMoney, Wyckoff, OptionBuying, ...) must
implement this ABC so the algo engine can call them interchangeably.

Usage:
    from strategy.base import BaseStrategy, SignalResult

    class MyStrategy(BaseStrategy):
        name = "My Custom Strategy"
        version = "1.0"

        def generate_signal(self, market_data: dict) -> SignalResult:
            ...

        def validate_entry(self, signal: SignalResult, market_data: dict) -> bool:
            ...

        def get_exit_rules(self, position: dict) -> dict:
            ...
"""

from __future__ import annotations

import abc
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class SignalResult:
    """
    Returned by BaseStrategy.generate_signal().

    direction : "BUY" | "SELL" | "WAIT"
    instrument : e.g. "NIFTY25JUL24500CE"
    entry_price : suggested entry (0 = market order)
    stop_loss   : absolute SL price
    targets     : list of take-profit prices [T1, T2, ...]
    confidence  : 0-100 score for this signal
    rationale   : human-readable reason (used by AI explanation layer)
    meta        : strategy-specific extra data
    """
    direction: str = "WAIT"            # "BUY" | "SELL" | "WAIT"
    instrument: str = ""
    index: str = "NIFTY"
    option_type: str = ""              # "CE" | "PE" | "" for futures
    strike: int = 0
    entry_price: float = 0.0
    stop_loss: float = 0.0
    targets: List[float] = field(default_factory=list)
    confidence: int = 0               # 0-100
    rationale: str = ""
    meta: Dict[str, Any] = field(default_factory=dict)

    @property
    def is_actionable(self) -> bool:
        return self.direction in ("BUY", "SELL") and self.confidence >= 40

    @property
    def primary_target(self) -> float:
        return self.targets[0] if self.targets else 0.0

    @property
    def risk_reward(self) -> float:
        if self.entry_price <= 0 or self.stop_loss <= 0:
            return 0.0
        risk = abs(self.entry_price - self.stop_loss)
        reward = abs(self.primary_target - self.entry_price) if self.primary_target else 0.0
        return round(reward / risk, 2) if risk > 0 else 0.0


class BaseStrategy(abc.ABC):
    """
    Abstract base for all trading strategies.

    Subclasses must implement:
        generate_signal()  — produce a SignalResult from market_data
        validate_entry()   — final gate before order placement
        get_exit_rules()   — dynamic SL/target for an open position

    Optional overrides:
        on_position_opened()  — called when a trade is entered
        on_position_closed()  — called when a trade exits
        describe()            — structured dict for UI/logging
    """

    #: Human-readable strategy name (set on the class, not instance)
    name: str = "Unnamed Strategy"
    version: str = "1.0"

    # ── Required interface ────────────────────────────────────────────────

    @abc.abstractmethod
    def generate_signal(self, market_data: dict) -> SignalResult:
        """
        Analyse market_data and return a SignalResult.

        market_data keys (provided by algo engine):
            spot          : float — current index spot price
            vix           : float
            pcr           : float
            atm           : int   — ATM strike
            oi_data       : dict  — CE/PE OI per strike
            candles_5m    : list  — last 20 five-minute OHLCV dicts
            candles_15m   : list
            candles_1h    : list
            vpie          : dict  — POC, VAH, VAL, HVN, LVN
            market_regime : str   — BULLISH|BEARISH|SIDEWAYS|VOLATILE
        """

    @abc.abstractmethod
    def validate_entry(self, signal: SignalResult, market_data: dict) -> bool:
        """
        Final pre-order gate. Return False to abort even if signal fires.

        Use for: time-of-day rules, spread checks, liquidity thresholds,
        conflicting market structure, etc.
        """

    @abc.abstractmethod
    def get_exit_rules(self, position: dict) -> dict:
        """
        Return dynamic exit parameters for an open position.

        position keys: entry_price, current_ltp, unrealised_pnl_pct,
                       minutes_open, half_exited, trailing_sl_price

        Return dict with any of:
            sl_price        : updated stop-loss
            targets         : updated [T1, T2] list
            exit_now        : bool — force immediate market exit
            exit_reason     : str
        """

    # ── Optional hooks ────────────────────────────────────────────────────

    def on_position_opened(self, position: dict) -> None:
        """Called by algo engine immediately after a trade is entered."""

    def on_position_closed(self, position: dict, exit_reason: str) -> None:
        """Called by algo engine immediately after a trade is exited."""

    # ── Metadata ──────────────────────────────────────────────────────────

    def describe(self) -> dict:
        """Return a structured description for logging, admin, and the UI."""
        return {
            "name": self.name,
            "version": self.version,
            "class": self.__class__.__name__,
        }

    def __repr__(self) -> str:
        return f"<Strategy: {self.name} v{self.version}>"


# ── Strategy Registry ─────────────────────────────────────────────────────────

class StrategyRegistry:
    """
    Global registry of all available strategy plugins.

    Usage:
        # Register (usually at module level in the strategy file):
        registry.register(MyStrategy)

        # Retrieve by name:
        cls = registry.get("Opening Range Breakout")
        instance = cls()

        # List all:
        registry.list_names()
    """

    def __init__(self) -> None:
        self._strategies: Dict[str, type] = {}

    def register(self, cls: type) -> type:
        """Register a BaseStrategy subclass. Returns the class (usable as decorator)."""
        if not issubclass(cls, BaseStrategy):
            raise TypeError(f"{cls.__name__} must inherit from BaseStrategy")
        self._strategies[cls.name] = cls
        return cls

    def get(self, name: str) -> Optional[type]:
        return self._strategies.get(name)

    def list_names(self) -> List[str]:
        return sorted(self._strategies.keys())

    def list_all(self) -> List[Dict[str, str]]:
        return [cls().describe() for cls in self._strategies.values()]

    def __len__(self) -> int:
        return len(self._strategies)


#: Module-level singleton registry — import this everywhere
registry = StrategyRegistry()


# ── Enhanced Plugin Base with structured components ───────────────────────────

@dataclass
class Condition:
    """One checklist gate in a strategy's entry conditions."""
    label:  str
    met:    bool
    value:  str = ""
    detail: str = ""


class StrategyPlugin(BaseStrategy):
    """
    Enhanced base for all strategy plugins with structured entry conditions,
    AI explanation, risk params, time/market filters, and shared indicator helpers.

    Subclasses still implement generate_signal, validate_entry, get_exit_rules
    from BaseStrategy. Optionally override the structured methods below.
    """

    def entry_conditions(self, market_data: dict) -> List[Condition]:
        return []

    def confidence_score(self, market_data: dict) -> int:
        return 50

    def explain(self, signal: "SignalResult", market_data: dict) -> str:
        return signal.rationale or f"{self.name} signal"

    def risk_params(self) -> dict:
        return {"sl_pct": 25, "t1_pct": 35, "t2_pct": 65, "rr": 1.4}

    def time_filter(self) -> bool:
        return self._in_time_window(9, 15)

    def market_filter(self, market_data: dict) -> bool:
        return True

    # ── Shared helper utilities ───────────────────────────────────────────────

    @staticmethod
    def _in_time_window(start_h: int, end_h: int, start_m: int = 15, end_m: int = 30) -> bool:
        import pytz
        from django.utils import timezone
        now = timezone.now().astimezone(pytz.timezone("Asia/Kolkata"))
        t = now.hour * 60 + now.minute
        return (start_h * 60 + start_m) <= t <= (end_h * 60 + end_m)

    @staticmethod
    def _vix_ok(vix: float, max_vix: float = 20.0, min_vix: float = 0.0) -> bool:
        return min_vix <= vix <= max_vix

    @staticmethod
    def _pcr_ok(pcr: float, lo: float = 0.7, hi: float = 1.4) -> bool:
        return lo <= pcr <= hi

    @staticmethod
    def _ema(prices: List[float], period: int) -> float:
        if not prices:
            return 0.0
        n = min(period, len(prices))
        k = 2.0 / (n + 1)
        val = sum(prices[:n]) / n
        for p in prices[n:]:
            val = p * k + val * (1 - k)
        return val

    @staticmethod
    def _atr(highs: List[float], lows: List[float], closes: List[float], period: int = 14) -> float:
        if len(closes) < 2:
            return 0.0
        trs = [max(highs[j] - lows[j], abs(highs[j] - closes[j-1]), abs(lows[j] - closes[j-1]))
               for j in range(1, len(closes))]
        n = min(period, len(trs))
        return sum(trs[-n:]) / n if trs else 0.0

    @staticmethod
    def _closes(candles: List[dict]) -> List[float]:
        return [float(c.get("close") or c.get("c") or 0) for c in candles]

    @staticmethod
    def _highs(candles: List[dict]) -> List[float]:
        return [float(c.get("high") or c.get("h") or 0) for c in candles]

    @staticmethod
    def _lows(candles: List[dict]) -> List[float]:
        return [float(c.get("low") or c.get("l") or 0) for c in candles]

    @staticmethod
    def _bs_atm(spot: float, dte_days: int, vix: float) -> float:
        import math
        sigma = (vix / 100) * 0.78
        t = max(dte_days, 1) / 365
        return max(spot * sigma * math.sqrt(t) * 0.3989, 10.0)
