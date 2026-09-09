"""Shared helpers for building SignalSchema values across routers."""


def phase2_unavailable_payload() -> dict:
    """Return the phase2 failure marker (no exception details leaked)."""
    return {"phase2_unavailable": True, "entry_state": "UNAVAILABLE"}


def canonical_dte(index: str, data: dict) -> int:
    """Return DTE from the cache expiry using the execution engine's helper."""
    from marketdata.execution_engine import _dte_from_expiry

    return _dte_from_expiry(str(data.get("expiry") or ""), index)


def stability_score01(data: dict, sig_raw: dict, index: str = "NIFTY") -> float:
    """Return market stability as a 0-1 float from the cached payload.

    The engine computes a 0-100 score; the React UI consumes it normalized
    to 0-1 (thresholds at 0.4 / 0.7). Reuses marketdata's canonical
    market_stability_index so the FastAPI layer matches the Django page.
    """
    try:
        from marketdata.master_signal_engine import market_stability_index

        dte = canonical_dte(index, data)
        score = market_stability_index(
            vix=float(data.get("vix") or 0),
            pcr=float(data.get("pcr") or 1),
            live_pct=float(data.get("change_pct") or 0),
            dte=dte,
        ).get("score") or 0
        return round(max(0.0, min(1.0, score / 100.0)), 3)
    except Exception:
        return 0.0
