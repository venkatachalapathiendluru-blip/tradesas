"""Calibrated confidence — the honest win chance of a signal.

The engines print a confidence score, but on 2026-10-11 the graded record
showed "HIGH" signals winning about as often as "LOW" ones. This module
replaces the guess with each engine's own record:

  cell  = engine × time of day (open 9:15-11 / mid 11-13 / late 13-15:30)
                 × VIX regime (calm < 13 / normal 13-18 / fear > 18)
  p     = (wins + K·prior) / (n + K)       Beta shrinkage, K = 10
  prior = the same shrinkage one level up: engine-wide → all engines

A "win" is a graded signal that made money (pnl_pct > 0), not just T1 —
EXPIRED-in-profit counts, LOSS and EXPIRED-in-loss do not.

Gate (should_block): only when the cell has ≥ MIN_CELL_N graded signals AND
p < BLOCK_BELOW. Small cells never block — they are shown, not enforced.
"""
from __future__ import annotations

import datetime as _dt

import pytz
from django.core.cache import cache
from django.utils import timezone

IST = pytz.timezone("Asia/Kolkata")
K = 10
LOOKBACK_DAYS = 90
MIN_CELL_N = 20
BLOCK_BELOW = 0.40
CACHE_KEY = "conf_calibration:v1"
CACHE_TTL = 1800


def hour_bucket(dt):
    t = dt.astimezone(IST)
    m = t.hour * 60 + t.minute
    return "open" if m < 11 * 60 else "mid" if m < 13 * 60 else "late"


def vix_regime(vix):
    try:
        v = float(vix)
    except (TypeError, ValueError):
        return "normal"
    return "calm" if v < 13 else "fear" if v > 18 else "normal"


def _shrink(wins, n, prior):
    return (wins + K * prior) / (n + K)


def table(refresh=False):
    """{"global": (w, n, p), "engine": {E: (w, n, p)}, "cell": {(E, hour, vix): (w, n, p)}}."""
    if not refresh:
        hit = cache.get(CACHE_KEY)
        if hit:
            return hit
    from accounts.models import TradeSignal

    since = timezone.now() - _dt.timedelta(days=LOOKBACK_DAYS)
    rows = (TradeSignal.objects.filter(generated_at__gte=since, pnl_pct__isnull=False,
                                       outcome__in=["WIN_T1", "WIN_T2", "LOSS", "EXPIRED"])
            .exclude(reason__startswith="[DUP-CONTRACT #")
            .values_list("strategy_source", "generated_at", "vix", "pnl_pct"))
    g = [0, 0]
    eng, cell = {}, {}
    for src, at, vix, pnl in rows:
        e = str(src or "").strip().upper()
        win = 1 if float(pnl) > 0 else 0
        g[0] += win
        g[1] += 1
        if not e:   # unknown engine (C-2): counts toward the global prior only, never TREND
            continue
        c = (e, hour_bucket(at), vix_regime(vix))
        for bucket, key in ((eng, e), (cell, c)):
            bucket.setdefault(key, [0, 0])
            bucket[key][0] += win
            bucket[key][1] += 1
    gp = _shrink(g[0], g[1], 0.5)
    out = {"global": (g[0], g[1], round(gp, 3)), "engine": {}, "cell": {}}
    for e, (w, n) in eng.items():
        out["engine"][e] = (w, n, round(_shrink(w, n, gp), 3))
    for c, (w, n) in cell.items():
        ep = out["engine"][c[0]][2]
        out["cell"][c] = (w, n, round(_shrink(w, n, ep), 3))
    cache.set(CACHE_KEY, out, CACHE_TTL)
    return out


def calibrate(engine, at=None, vix=None, tbl=None):
    """{p, n, level, cell} — p is the calibrated win chance (0-1)."""
    tbl = tbl or table()
    e = (engine or "TREND").upper()
    at = at or timezone.now()
    c = (e, hour_bucket(at), vix_regime(vix))
    if c in tbl["cell"]:
        w, n, p = tbl["cell"][c]
        return {"p": p, "n": n, "level": "cell", "cell": c}
    if e in tbl["engine"]:
        w, n, p = tbl["engine"][e]
        return {"p": p, "n": 0, "level": "engine", "cell": c}
    return {"p": tbl["global"][2], "n": 0, "level": "global", "cell": c}


def should_block(engine, at=None, vix=None):
    """(block, reason). Blocks only on a well-sampled, losing cell."""
    try:
        c = calibrate(engine, at, vix)
    except Exception:
        return False, "calibration unavailable"
    label = f"{c['cell'][0]} · {c['cell'][1]} · VIX {c['cell'][2]}"
    if c["n"] >= MIN_CELL_N and c["p"] < BLOCK_BELOW:
        return True, f"{label}: calibrated win chance {c['p']:.0%} over {c['n']} graded signals (< {BLOCK_BELOW:.0%})"
    return False, f"{label}: {c['p']:.0%} (n={c['n']})"
