"""
MBIE MarketState schemas — typed, serializable, deterministic.

Every field carries provenance: source module, observed_at, freshness.
Missing data is represented as None, never as zero.
Synthetic/fallback data is explicitly labelled.
"""
from __future__ import annotations

print("DEBUG: mbie.schemas module loaded")

import json
from dataclasses import dataclass, field, asdict
from datetime import datetime, date
from typing import Optional, Any


# ── Provenance ──────────────────────────────────────────────────────────────

FRESHNESS_FRESH = "FRESH"
FRESHNESS_STALE = "STALE"
FRESHNESS_MISSING = "MISSING"
FRESHNESS_SYNTHETIC = "SYNTHETIC"
FRESHNESS_HISTORICAL = "HISTORICAL"


@dataclass(frozen=True)
class Provenance:
    """Where a value came from, when it was observed, and its quality."""
    source: str
    observed_at: Optional[str] = None
    freshness: str = FRESHNESS_MISSING
    is_synthetic: bool = False
    detail: str = ""


@dataclass(frozen=True)
class FieldMeta:
    """A value with attached provenance."""
    value: Any
    provenance: Provenance

    def to_dict(self) -> dict:
        return {
            "value": self.value,
            "source": self.provenance.source,
            "observed_at": self.provenance.observed_at,
            "freshness": self.provenance.freshness,
            "is_synthetic": self.provenance.is_synthetic,
            "detail": self.provenance.detail,
        }


def _present(value: Any, source: str, observed_at: str = None,
             freshness: str = FRESHNESS_FRESH, is_synthetic: bool = False,
             detail: str = "") -> FieldMeta:
    """Shorthand for a present (non-None) value."""
    return FieldMeta(value=value, provenance=Provenance(
        source=source, observed_at=observed_at, freshness=freshness,
        is_synthetic=is_synthetic, detail=detail,
    ))


def _missing(source: str, detail: str = "") -> FieldMeta:
    """Shorthand for a missing value."""
    return FieldMeta(value=None, provenance=Provenance(
        source=source, freshness=FRESHNESS_MISSING, detail=detail,
    ))


def _synthetic(value: Any, source: str, observed_at: str = None,
               detail: str = "") -> FieldMeta:
    """Shorthand for a synthetic/fallback value."""
    return FieldMeta(value=value, provenance=Provenance(
        source=source, observed_at=observed_at,
        freshness=FRESHNESS_SYNTHETIC, is_synthetic=True, detail=detail,
    ))


# ── Domain Schemas ──────────────────────────────────────────────────────────

@dataclass
class Identity:
    index: str = ""
    timestamp: str = ""
    trading_date: str = ""
    session_phase: Optional[FieldMeta] = None


@dataclass
class Price:
    ltp: Optional[FieldMeta] = None
    change_pct: Optional[FieldMeta] = None
    day_high: Optional[FieldMeta] = None
    day_low: Optional[FieldMeta] = None
    day_open: Optional[FieldMeta] = None
    prev_close: Optional[FieldMeta] = None
    atr: Optional[FieldMeta] = None
    realized_vol: Optional[FieldMeta] = None


@dataclass
class MarketStructure:
    structure_type: Optional[FieldMeta] = None
    events: Optional[FieldMeta] = None
    bos: Optional[FieldMeta] = None
    choch: Optional[FieldMeta] = None
    bull_trap: Optional[FieldMeta] = None
    bear_trap: Optional[FieldMeta] = None
    liquidity_sweep: Optional[FieldMeta] = None
    displacement: Optional[FieldMeta] = None
    swing_highs: Optional[FieldMeta] = None
    swing_lows: Optional[FieldMeta] = None
    prev_day_high: Optional[FieldMeta] = None
    prev_day_low: Optional[FieldMeta] = None
    opening_range_high: Optional[FieldMeta] = None
    opening_range_low: Optional[FieldMeta] = None
    market_structure_score: Optional[FieldMeta] = None
    institutional_bias_score: Optional[FieldMeta] = None
    trade_readiness_score: Optional[FieldMeta] = None
    narrative: Optional[FieldMeta] = None


@dataclass
class VwapProfile:
    vwap: Optional[FieldMeta] = None
    poc: Optional[FieldMeta] = None
    vah: Optional[FieldMeta] = None
    val: Optional[FieldMeta] = None
    hvn: Optional[FieldMeta] = None
    lvn: Optional[FieldMeta] = None
    profile_bias: Optional[FieldMeta] = None
    has_data: Optional[FieldMeta] = None


@dataclass
class Options:
    pcr: Optional[FieldMeta] = None
    max_pain: Optional[FieldMeta] = None
    ce_wall_strike: Optional[FieldMeta] = None
    pe_wall_strike: Optional[FieldMeta] = None
    total_call_oi: Optional[FieldMeta] = None
    total_put_oi: Optional[FieldMeta] = None
    atm_strike: Optional[FieldMeta] = None
    atm_ce_ltp: Optional[FieldMeta] = None
    atm_pe_ltp: Optional[FieldMeta] = None
    atm_iv: Optional[FieldMeta] = None
    expiry: Optional[FieldMeta] = None
    dte: Optional[FieldMeta] = None
    chain_source: Optional[FieldMeta] = None


@dataclass
class Orderflow:
    cvd: Optional[FieldMeta] = None
    cvd_net: Optional[FieldMeta] = None
    cvd_trend: Optional[FieldMeta] = None
    buy_pct: Optional[FieldMeta] = None
    sell_pct: Optional[FieldMeta] = None
    block_trades: Optional[FieldMeta] = None
    absorptions: Optional[FieldMeta] = None
    gex_total: Optional[FieldMeta] = None
    gex_flip_level: Optional[FieldMeta] = None
    gex_positive: Optional[FieldMeta] = None
    premium_flow: Optional[FieldMeta] = None
    footprint: Optional[FieldMeta] = None


@dataclass
class Traps:
    active_traps: Optional[FieldMeta] = None
    big_move_setups: Optional[FieldMeta] = None
    smart_money_levels: Optional[FieldMeta] = None


@dataclass
class Institutional:
    fii_flow: Optional[FieldMeta] = None
    dii_flow: Optional[FieldMeta] = None
    fii_trend: Optional[FieldMeta] = None
    institutional_score: Optional[FieldMeta] = None
    oi_interpretation: Optional[FieldMeta] = None


@dataclass
class SignalContext:
    master_direction: Optional[FieldMeta] = None
    confidence_pct: Optional[FieldMeta] = None
    quality_grade: Optional[FieldMeta] = None
    trade_side: Optional[FieldMeta] = None
    no_trade_reason: Optional[FieldMeta] = None
    bull_score: Optional[FieldMeta] = None
    bear_score: Optional[FieldMeta] = None
    guard_status: Optional[FieldMeta] = None
    data_completeness: Optional[FieldMeta] = None
    data_reliability: Optional[FieldMeta] = None
    stability_index: Optional[FieldMeta] = None
    safety_score: Optional[FieldMeta] = None
    sub_signals: Optional[FieldMeta] = None


@dataclass
class DataQuality:
    overall_freshness: str = FRESHNESS_MISSING
    domains: dict = field(default_factory=dict)


# ── MarketState ─────────────────────────────────────────────────────────────

@dataclass
class MarketState:
    """
    Deterministic, serializable snapshot of TradeAssist Pro market state at time T.

    Read-only. Never mutates source state. JSON-serializable.
    """
    identity: Identity
    price: Price
    market_structure: MarketStructure
    vwap_profile: VwapProfile
    options: Options
    orderflow: Orderflow
    traps: Traps
    institutional: Institutional
    signal_context: SignalContext
    data_quality: DataQuality

    def to_dict(self) -> dict:
        """Serialize to a plain dict (JSON-safe)."""
        return _serialize(self)

    def to_json(self, indent: int = 2) -> str:
        """Serialize to JSON string."""
        return json.dumps(self.to_dict(), indent=indent, default=str)

    def summary(self) -> dict:
        """Compact summary for quick inspection."""
        def _val(fm: Optional[FieldMeta]):
            return fm.value if fm and fm.value is not None else None

        return {
            "index": self.identity.index,
            "timestamp": self.identity.timestamp,
            "trading_date": self.identity.trading_date,
            "session_phase": _val(self.identity.session_phase),
            "ltp": _val(self.price.ltp),
            "change_pct": _val(self.price.change_pct),
            "pcr": _val(self.options.pcr),
            "max_pain": _val(self.options.max_pain),
            "vwap": _val(self.vwap_profile.vwap),
            "cvd_net": _val(self.orderflow.cvd_net),
            "master_direction": _val(self.signal_context.master_direction),
            "confidence_pct": _val(self.signal_context.confidence_pct),
            "quality_grade": _val(self.signal_context.quality_grade),
            "data_quality": self.data_quality.overall_freshness,
        }

    @classmethod
    def from_dict(cls, data: dict) -> 'MarketState':
        """
        Reconstruct a MarketState from a dictionary (typically from JSON).

        This method uses the _deserialize helper to convert JSON-safe primitives
        back to the appropriate dataclass instances, then constructs the
        MarketState object with all nested structures properly initialized.

        Args:
            data: Dictionary representation of MarketState (typically from to_dict())

        Returns:
            Reconstructed MarketState object with all FieldMeta and Provenance objects intact
        """
        # Deserialize the input data to convert FieldMeta and Provenance dicts back to objects
        deserialized_data = _deserialize(data)
        # Debug: Print what we got after deserialization
        print(f"DEBUG: deserialized_data keys: {list(deserialized_data.keys())}")
        print(f"DEBUG: deserialized_data['identity']: {deserialized_data.get('identity')}")
        print(f"DEBUG: deserialized_data['price']: {deserialized_data.get('price')}")

        # Now construct the MarketState using the deserialized data
        # We need to handle each field appropriately since _deserialize returns raw dicts for dataclasses
        identity_data = deserialized_data.get('identity', {})
        price_data = deserialized_data.get('price', {})
        market_structure_data = deserialized_data.get('market_structure', {})
        vwap_profile_data = deserialized_data.get('vwap_profile', {})
        options_data = deserialized_data.get('options', {})
        orderflow_data = deserialized_data.get('orderflow', {})
        traps_data = deserialized_data.get('traps', {})
        institutional_data = deserialized_data.get('institutional', {})
        signal_context_data = deserialized_data.get('signal_context', {})
        data_quality_data = deserialized_data.get('data_quality', {})

        # Debug: Print what we're extracting
        print(f"DEBUG: identity_data: {identity_data}")
        print(f"DEBUG: price_data: {price_data}")

        # Construct nested objects with proper type conversion
        identity = Identity(**identity_data) if identity_data else Identity()
        price = Price(**price_data) if price_data else Price()
        market_structure = MarketStructure(**market_structure_data) if market_structure_data else MarketStructure()
        vwap_profile = VwapProfile(**vwap_profile_data) if vwap_profile_data else VwapProfile()
        options = Options(**options_data) if options_data else Options()
        orderflow = Orderflow(**orderflow_data) if orderflow_data else Orderflow()
        traps = Traps(**traps_data) if traps_data else Traps()
        institutional = Institutional(**institutional_data) if institutional_data else Institutional()
        signal_context = SignalContext(**signal_context_data) if signal_context_data else SignalContext()
        data_quality = DataQuality(**data_quality_data) if data_quality_data else DataQuality()

        # Debug: Print what we constructed
        print(f"DEBUG: constructed identity: {identity} (type: {type(identity)})")
        print(f"DEBUG: constructed price: {price} (type: {type(price)})")

        result = cls(
            identity=identity,
            price=price,
            market_structure=market_structure,
            vwap_profile=vwap_profile,
            options=options,
            orderflow=orderflow,
            traps=traps,
            institutional=institutional,
            signal_context=signal_context,
            data_quality=data_quality
        )
        # Debug: Print the result
        print(f"DEBUG: final result: {result}")
        print(f"DEBUG: final result identity: {result.identity} (type: {type(result.identity)})")
        return result


# ── Serialization helpers ───────────────────────────────────────────────────

def _serialize(obj: Any) -> Any:
    """Recursively serialize dataclass tree to JSON-safe primitives."""
    if isinstance(obj, FieldMeta):
        return obj.to_dict()
    if isinstance(obj, Provenance):
        return asdict(obj)
    if hasattr(obj, "__dataclass_fields__"):
        result = {}
        for fname in obj.__dataclass_fields__:
            val = getattr(obj, fname)
            result[fname] = _serialize(val)
        return result
    if isinstance(obj, dict):
        return {k: _serialize(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_serialize(v) for v in obj]
    if isinstance(obj, (str, int, float, bool, type(None))):
        return obj
    if isinstance(obj, date):
        return obj.isoformat()
    return str(obj)


def _deserialize(data: Any) -> Any:
    """
    Recursively deserialize JSON-safe primitives to dataclass objects.

    This is the inverse of _serialize, converting dictionaries back to
    the appropriate dataclass instances with proper FieldMeta and Provenance objects.
    """
    if isinstance(data, dict):
        # Check if this looks like a FieldMeta
        if "value" in data and "source" in data and "freshness" in data:
            return FieldMeta(
                value=data["value"],
                provenance=Provenance(
                    source=data["source"],
                    observed_at=data.get("observed_at"),
                    freshness=data.get("freshness", FRESHNESS_MISSING),
                    is_synthetic=data.get("is_synthetic", False),
                    detail=data.get("detail", "")
                )
            )

        # Check if this looks like a Provenance
        if "source" in data and "freshness" in data:
            # But not a FieldMeta (missing 'value' key or it's not the primary key)
            if "value" not in data or len(data) > 3:  # Likely a Provenance if it has other fields
                return Provenance(
                    source=data["source"],
                    observed_at=data.get("observed_at"),
                    freshness=data.get("freshness", FRESHNESS_MISSING),
                    is_synthetic=data.get("is_synthetic", False),
                    detail=data.get("detail", "")
                )

        # Otherwise, recursively deserialize the values in the dict
        # and return a new dict with the deserialized values
        return {k: _deserialize(v) for k, v in data.items()}

    if isinstance(data, (list, tuple)):
        return [_deserialize(item) for item in data]

    # Primitives and None are returned as-is
    return data
