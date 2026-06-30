"""
Multi-instrument Scalp Scanner.

Runs every 5 minutes (9:15–15:30) via `run_scalp_scan` Celery task.
For each active instrument in ALL_INSTRUMENTS, scores 5 conditions and writes
one ScanResult row. The scanner dashboard reads the latest row per instrument.

Score thresholds → grade:
  80-100 = A+, 65-79 = A, 50-64 = B, 35-49 = C, <35 = D

Only index futures (NIFTY/BANKNIFTY/SENSEX) use the full scalp_engine.
Stocks + MCX + currency use a lighter 5-condition heuristic.
"""

from __future__ import annotations

import logging
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)


# ── Main entry point ──────────────────────────────────────────────────────────

def run_scan() -> List[dict]:
    """
    Score all tradeable instruments. Returns list of result dicts.
    Each dict mirrors ScanResult fields.
    Side-effect: writes ScanResult rows to DB.
    """
    from autotrade.futures_config import ALL_INSTRUMENTS, is_instrument_trading_now
    from autotrade.models import ScanResult

    results = []
    for instrument, cfg in ALL_INSTRUMENTS.items():
        if not is_instrument_trading_now(instrument):
            continue
        try:
            result = _score_instrument(instrument, cfg)
            ScanResult.objects.create(**result)
            results.append(result)
        except Exception as exc:
            logger.debug("[SCANNER] %s failed: %s", instrument, exc)

    logger.info("[SCANNER] Completed: %d instruments scanned", len(results))
    return results


def get_latest_scan(min_grade: Optional[str] = None, direction: Optional[str] = None) -> List[dict]:
    """
    Return the most-recent ScanResult row per instrument from the DB.
    Optionally filter by min_grade ('A+','A','B') or direction ('LONG','SHORT').
    """
    from django.db.models import Max
    from autotrade.models import ScanResult

    # Get the latest scanned_at per instrument
    latest_times = (
        ScanResult.objects
        .values("instrument")
        .annotate(latest=Max("scanned_at"))
    )
    # Build a single queryset of latest rows
    from django.db.models import Q
    q = Q()
    for row in latest_times:
        q |= Q(instrument=row["instrument"], scanned_at=row["latest"])

    qs = ScanResult.objects.filter(q).order_by("-score")

    if direction:
        qs = qs.filter(direction=direction)
    if min_grade:
        grade_order = ["A+", "A", "B", "C", "D"]
        allowed = grade_order[: grade_order.index(min_grade) + 1]
        qs = qs.filter(grade__in=allowed)

    return list(qs.values(
        "instrument", "direction", "score", "grade",
        "entry_price", "sl_price", "target_price", "spot",
        "rationale", "conditions_met", "conditions_total", "scanned_at",
    ))


# ── Per-instrument scoring ────────────────────────────────────────────────────

def _score_instrument(instrument: str, cfg: dict) -> dict:
    """
    Score one instrument. Returns a dict ready for ScanResult.objects.create().
    """
    index = cfg.get("index", instrument.replace("_FUT", "").replace("_MCX", ""))
    category = cfg.get("category", "NSE_INDEX")

    if category == "NSE_INDEX":
        return _score_via_scalp_engine(instrument, index)
    else:
        return _score_heuristic(instrument, cfg)


def _score_via_scalp_engine(instrument: str, index: str) -> dict:
    """Use the existing scalp_engine for NIFTY/BANKNIFTY/SENSEX index futures."""
    try:
        from marketdata.scalp_engine import compute_scalp_signal

        sig = compute_scalp_signal(index)
        if not sig:
            return _empty_result(instrument)

        direction = "LONG" if sig.get("direction") == "CE" else (
            "SHORT" if sig.get("direction") == "PE" else "WAIT"
        )
        score = sig.get("score", 0)
        grade = _score_to_grade(score)

        return {
            "instrument": instrument,
            "direction": direction,
            "score": score,
            "grade": grade,
            "entry_price": sig.get("entry"),
            "sl_price": sig.get("sl"),
            "target_price": sig.get("target"),
            "spot": sig.get("spot"),
            "rationale": sig.get("rationale", "")[:300],
            "conditions_met": sig.get("conditions_met", 0),
            "conditions_total": sig.get("conditions_total", 5),
        }
    except Exception as exc:
        logger.debug("[SCANNER] scalp_engine failed for %s: %s", instrument, exc)
        return _empty_result(instrument)


def _score_heuristic(instrument: str, cfg: dict) -> dict:
    """
    5-condition heuristic for stocks, MCX, currency futures.

    Conditions:
        1. Trend: price above/below 20-period EMA
        2. Momentum: last bar change > 0.1%
        3. Volume: volume > 1.1× average volume (last 20 bars)
        4. Volatility gate: ATR < 3% of price (not too wild)
        5. Market hours: trading now
    """
    from autotrade.services.candle_service import get_candles_5m, get_instrument_key_for_futures

    instrument_key = get_instrument_key_for_futures(instrument)
    if not instrument_key:
        return _empty_result(instrument)

    candles = get_candles_5m(instrument_key, n_bars=25)
    if len(candles) < 10:
        return _empty_result(instrument)

    closes = [c["close"] for c in candles]
    highs = [c["high"] for c in candles]
    lows = [c["low"] for c in candles]
    volumes = [c.get("volume", 0) for c in candles]

    last_close = closes[-1]
    prev_close = closes[-2]

    # EMA20
    ema20 = _ema(closes, 20)
    above_ema = last_close > ema20

    # Momentum
    chg_pct = (last_close - prev_close) / prev_close * 100 if prev_close else 0
    bullish_mom = chg_pct > 0.1
    bearish_mom = chg_pct < -0.1

    # Volume
    avg_vol = sum(volumes[-20:]) / 20 if volumes[-20:] else 0
    high_vol = volumes[-1] > avg_vol * 1.1 if avg_vol > 0 else False

    # ATR14 volatility gate
    atr = _atr14(highs, lows, closes)
    atr_pct = (atr / last_close * 100) if last_close else 0
    not_too_wild = atr_pct < 3.0

    # Score
    long_conditions = [above_ema, bullish_mom, high_vol, not_too_wild, True]  # 5th: market hours (already filtered)
    short_conditions = [not above_ema, bearish_mom, high_vol, not_too_wild, True]

    long_met = sum(long_conditions)
    short_met = sum(short_conditions)

    if long_met > short_met and long_met >= 3:
        direction = "LONG"
        conditions_met = long_met
        score = _conditions_to_score(long_met, 5)
    elif short_met > long_met and short_met >= 3:
        direction = "SHORT"
        conditions_met = short_met
        score = _conditions_to_score(short_met, 5)
    else:
        direction = "WAIT"
        conditions_met = max(long_met, short_met)
        score = 25

    grade = _score_to_grade(score)

    # Entry/SL/target based on ATR
    if direction == "LONG":
        entry = last_close
        sl = round(last_close - atr, 2)
        target = round(last_close + atr * 1.5, 2)
    elif direction == "SHORT":
        entry = last_close
        sl = round(last_close + atr, 2)
        target = round(last_close - atr * 1.5, 2)
    else:
        entry = sl = target = last_close

    rationale = (
        f"EMA20={ema20:.0f} Chg={chg_pct:+.2f}% Vol={'HIGH' if high_vol else 'LOW'} "
        f"ATR%={atr_pct:.1f} Cond={conditions_met}/5"
    )

    return {
        "instrument": instrument,
        "direction": direction,
        "score": score,
        "grade": grade,
        "entry_price": round(entry, 2),
        "sl_price": round(sl, 2),
        "target_price": round(target, 2),
        "spot": round(last_close, 2),
        "rationale": rationale,
        "conditions_met": conditions_met,
        "conditions_total": 5,
    }


# ── Math helpers ──────────────────────────────────────────────────────────────

def _ema(prices: list, period: int) -> float:
    if len(prices) < period:
        return prices[-1] if prices else 0
    k = 2 / (period + 1)
    ema = sum(prices[:period]) / period
    for p in prices[period:]:
        ema = p * k + ema * (1 - k)
    return ema


def _atr14(highs: list, lows: list, closes: list, period: int = 14) -> float:
    if len(highs) < 2:
        return 0
    trs = []
    for i in range(1, min(len(highs), period + 1)):
        tr = max(highs[i] - lows[i], abs(highs[i] - closes[i-1]), abs(lows[i] - closes[i-1]))
        trs.append(tr)
    return sum(trs) / len(trs) if trs else 0


def _score_to_grade(score: int) -> str:
    if score >= 80:
        return "A+"
    if score >= 65:
        return "A"
    if score >= 50:
        return "B"
    if score >= 35:
        return "C"
    return "D"


def _conditions_to_score(met: int, total: int) -> int:
    return round((met / total) * 100) if total else 0


def _empty_result(instrument: str) -> dict:
    return {
        "instrument": instrument,
        "direction": "WAIT",
        "score": 0,
        "grade": "D",
        "entry_price": None,
        "sl_price": None,
        "target_price": None,
        "spot": None,
        "rationale": "No data",
        "conditions_met": 0,
        "conditions_total": 5,
    }
