"""Canonical buyer-facing view of already-computed market and trade facts.

This module is an adaptor, not a signal engine. It deliberately does not
choose a strike, calculate a premium, or change any trading levels. Missing
values remain ``None`` so callers cannot mistake an unavailable quote for a
real market value.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Mapping, Optional

from mbie.schemas import (
    FRESHNESS_FRESH,
    FRESHNESS_HISTORICAL,
    FRESHNESS_MISSING,
    FRESHNESS_STALE,
    FRESHNESS_SYNTHETIC,
)

REAL_SOURCES = frozenset({"upstox", "angelone"})
PROVENANCE_VALUES = frozenset(
    {
        "REAL_LIVE",
        "FRESH_CACHE",
        "STALE_CACHE",
        "HISTORICAL",
        "THEORETICAL",
        "ESTIMATED",
        "SYNTHETIC",
        "PLACEHOLDER",
        "UNKNOWN",
    }
)


def _source(payload: Mapping[str, Any] | None) -> str:
    payload = payload or {}
    return str(payload.get("source") or payload.get("data_source") or "").strip().lower()


def option_provenance(
    payload: Mapping[str, Any] | None,
    age_seconds: Optional[float] = None,
    max_age_seconds: float = 60.0,
    direct: bool = False,
) -> dict[str, Any]:
    """Return explicit provenance for a cache snapshot.

    ``data_cache`` is a runtime cache, not proof of live data. Broker-backed
    data is therefore ``FRESH_CACHE`` only while its established freshness
    window is satisfied. No timestamp is fabricated when the payload lacks
    one.
    """
    source = _source(payload)
    observed_at = (payload or {}).get("observed_at")
    if isinstance(observed_at, (datetime, date)):
        observed_at = observed_at.isoformat()

    if source in REAL_SOURCES:
        if age_seconds is None:
            provenance = "UNKNOWN"
            freshness = FRESHNESS_MISSING
        elif age_seconds <= max_age_seconds:
            provenance = "REAL_LIVE" if direct else "FRESH_CACHE"
            freshness = FRESHNESS_FRESH
        else:
            provenance = "STALE_CACHE"
            freshness = FRESHNESS_STALE
    elif source in {"synthetic", "simulated"}:
        provenance, freshness = "SYNTHETIC", FRESHNESS_SYNTHETIC
    elif source in {"historical", "bhav", "yfinance"}:
        provenance, freshness = "HISTORICAL", FRESHNESS_HISTORICAL
    elif source in {"theoretical", "black_scholes", "bs"}:
        provenance, freshness = "THEORETICAL", FRESHNESS_MISSING
    elif source in {"estimated", "fallback"}:
        provenance, freshness = "ESTIMATED", FRESHNESS_MISSING
    elif source in {"placeholder", "default"}:
        provenance, freshness = "PLACEHOLDER", FRESHNESS_MISSING
    else:
        provenance, freshness = "UNKNOWN", FRESHNESS_MISSING

    return {
        "source": source or None,
        "observed_at": observed_at,
        "age_seconds": age_seconds,
        "freshness": freshness,
        "provenance": provenance,
        "is_synthetic": provenance == "SYNTHETIC",
    }


def _row_for(
    option_data: list[Mapping[str, Any]] | None,
    payload: Mapping[str, Any] | None,
    strike: Any,
) -> Mapping[str, Any]:
    """Find an existing option row without synthesising one."""
    try:
        wanted = float(strike)
    except (TypeError, ValueError):
        return {}
    for row in option_data or []:
        try:
            if float(row.get("strikePrice", row.get("strike", 0))) == wanted:
                return row
        except (TypeError, ValueError):
            continue
    chain = (payload or {}).get("chain") or {}
    return chain.get(str(int(wanted))) or chain.get(int(wanted)) or {}


def build_buyer_setup(
    *,
    index: str,
    spot: Any = None,
    market_regime: Any = None,
    direction: Any = None,
    option_side: Any = None,
    strike: Any = None,
    expiry: Any = None,
    dte: Any = None,
    decision: Mapping[str, Any] | None = None,
    trade_plan: Mapping[str, Any] | None = None,
    option_data: list[Mapping[str, Any]] | None = None,
    cache_payload: Mapping[str, Any] | None = None,
    cache_age_seconds: Optional[float] = None,
    direct: bool = False,
    source_signal: Any = None,
) -> dict[str, Any]:
    """Map existing War Room values into the canonical buyer contract.

    Contract identity (audit 2026-09-17): when a ``source_signal`` TradeSignal
    is provided, its persisted immutable identity FULLY OWNS the ``identity``
    block. ``expiry``/``instrument_key``/``exchange_segment``/``lot_size`` are
    never re-derived from the browser selection, the current nearest-expiry,
    or the cache. If the signal has an unknown identity it stays absent — the
    adaptor does not fabricate one.
    """
    decision = decision or {}
    trade_plan = trade_plan or decision.get("short_term_trade") or {}
    side = (option_side or trade_plan.get("side") or "").upper() or None
    selected_strike = strike if strike is not None else trade_plan.get("strike")
    row = _row_for(option_data, cache_payload, selected_strike)
    meta = option_provenance(cache_payload, cache_age_seconds, direct=direct)

    prefix = "call" if side == "CE" else "put" if side == "PE" else None
    def value(name: str) -> Any:
        if not prefix:
            return None
        value = row.get(f"{prefix}_{name}")
        if value is not None:
            return value
        # data_cache uses compact ce/pe keys; normalized service rows use the
        # expanded call_/put_ names. Read either without manufacturing data.
        if name == "ltp":
            return row.get("ce" if prefix == "call" else "pe")
        return row.get(f"{prefix[:2]}_{name}")

    live_quote = meta["provenance"] in {"FRESH_CACHE", "REAL_LIVE"}
    option_ltp = value("ltp") if live_quote else None
    bid = value("bid") if live_quote else None
    ask = value("ask") if live_quote else None
    spread = (ask - bid) if bid is not None and ask is not None else None

    # ── Immutable contract identity from the source signal ────────────────
    # The source signal's own persisted expiry/instrument_key/segment/lot are
    # authoritative. Browser-selected expiry (``expiry`` arg) must NEVER
    # silently override the source signal's expiry.
    _signal_id = getattr(source_signal, "pk", None)
    _sig_expiry = getattr(source_signal, "expiry", None)
    _sig_ikey = getattr(source_signal, "instrument_key", None)
    _sig_eseg = getattr(source_signal, "exchange_segment", None)
    _sig_lot = getattr(source_signal, "lot_size", None)
    if _signal_id:
        # The signal owns the identity — no cache/browser/knowledge-lookup.
        identity_expiry = _sig_expiry
        identity_ikey = _sig_ikey or ""
        identity_eseg = _sig_eseg or ""
        identity_lot = _sig_lot
    else:
        # No source signal: the cache row can carry genuinely-sourced identity
        # facts, but only the *accepted quote's* key/expiry (never a "nearest
        # expiry" reconstruction). Without a broker key we keep it absent.
        identity_expiry = (expiry or (cache_payload or {}).get("expiry"))
        identity_ikey = (
            row.get("call_instrument_key" if prefix == "call" else "put_instrument_key")
            if prefix else None
        )
        identity_eseg = (
            identity_ikey.split("|")[0] if identity_ikey and "|" in str(identity_ikey) else ""
        )
        identity_lot = None

    return {
        "identity": {
            "signal_id": _signal_id,
            "index": index,
            "spot": spot,
            "market_regime": market_regime or decision.get("market_regime"),
            "direction": direction or decision.get("direction"),
            "option_side": side,
            "strike": selected_strike,
            "expiry": identity_expiry,
            "instrument_key": identity_ikey or None,
            "exchange_segment": identity_eseg or None,
            "lot_size": identity_lot,
            "dte": dte,
            # Explicit provenance of the identity block: does it come from an
            # immutable signal, the accepted quote, or is it unavailable?
            "identity_source": (
                "SOURCE_SIGNAL" if _signal_id
                else "ACCEPTED_QUOTE" if identity_ikey
                else "UNAVAILABLE"
            ),
        },
        "option_market_data": {
            "option_ltp": option_ltp,
            "bid": bid,
            "ask": ask,
            "spread": spread,
            "volume": value("volume"),
            "oi": value("oi"),
            "oi_change": value("chg_oi"),
            "iv": value("iv"),
            "greeks": {
                key: value(key)
                for key in ("delta", "gamma", "theta", "vega")
                if value(key) is not None
            },
        },
        "trade_plan": {
            "entry_min": trade_plan.get("entry_lo", trade_plan.get("entry_min")),
            "entry_max": trade_plan.get("entry_hi", trade_plan.get("entry_max")),
            "stop_loss": trade_plan.get("sl", trade_plan.get("stop_loss")),
            "target_1": trade_plan.get("t1", trade_plan.get("target_1")),
            "target_2": trade_plan.get("t2", trade_plan.get("target_2")),
            "target_3": trade_plan.get("t3", trade_plan.get("target_3")),
            "risk_reward": trade_plan.get("rr", trade_plan.get("risk_reward")),
            "quantity": trade_plan.get("quantity"),
            "risk": trade_plan.get("risk"),
        },
        "quality": {
            "confidence": decision.get("conf_pct", decision.get("confidence")),
            "trap_state": decision.get("trap_state"),
            "confirmation_state": decision.get("confirmation_state"),
            "invalidation": decision.get("invalidation"),
            "decision": decision.get("action_code", decision.get("decision")),
        },
        "provenance": meta,
        "limitations": [
            "Live option quote is unavailable unless a fresh broker-backed cache snapshot exists."
        ] if not live_quote else [],
    }
