"""
Canonical Max Pain calculator — single source of truth.

Usage:
    from marketdata.max_pain import compute_max_pain

Three call styles supported:
  1. pain_map dict  {strike: (ce_oi, pe_oi), ...}
  2. list of dicts  [{"strike": K, "call_oi": N, "put_oi": N}, ...]
  3. two dicts      strikes=[K,...], call_oi={K:N,...}, put_oi={K:N,...}
"""
from __future__ import annotations


def compute_max_pain(
    pain_map: dict | list | None = None,
    *,
    strikes: list | None = None,
    call_oi: dict | None = None,
    put_oi: dict | None = None,
) -> float:
    """
    Return the strike price where total option-writer pain is minimised.

    Parameters
    ----------
    pain_map : dict {strike: (ce_oi, pe_oi)}  — from Upstox WS path
           OR  list [{"strike": K, "call_oi": N, "put_oi": N}]  — from REST API path
    strikes  : list of strikes  (used together with call_oi / put_oi kwargs)
    call_oi  : dict {strike: int}
    put_oi   : dict {strike: int}

    Returns
    -------
    float — best strike (0 if no data)
    """
    # ── Normalise input to list of (strike, ce_oi, pe_oi) tuples ─────────────
    rows: list[tuple[float, float, float]] = []

    if pain_map is not None:
        if isinstance(pain_map, dict):
            for k, v in pain_map.items():
                if isinstance(v, (list, tuple)) and len(v) >= 2:
                    rows.append((float(k), float(v[0]), float(v[1])))
        elif isinstance(pain_map, list):
            for item in pain_map:
                k  = float(item.get("strike", 0))
                ce = float(item.get("call_oi") or item.get("ce_oi") or 0)
                pe = float(item.get("put_oi") or item.get("pe_oi") or 0)
                rows.append((k, ce, pe))
    elif strikes is not None and call_oi is not None and put_oi is not None:
        for s in strikes:
            rows.append((float(s), float(call_oi.get(s, 0)), float(put_oi.get(s, 0))))

    if not rows:
        return 0.0

    # ── O(N²) pain sweep ─────────────────────────────────────────────────────
    best_strike = rows[0][0]
    best_pain   = float("inf")

    for candidate, _, _ in rows:
        total = 0.0
        for k, ce_oi, pe_oi in rows:
            total += ce_oi * max(0.0, candidate - k)  # CE writers lose when spot > their strike
            total += pe_oi * max(0.0, k - candidate)  # PE writers lose when spot < their strike
        if total < best_pain:
            best_pain   = total
            best_strike = candidate

    return best_strike
