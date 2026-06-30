"""
Wyckoff Phase Detection Engine

Detects Wyckoff market phases and key events on index OHLCV data.

Phases:
  Phase A — Stopping the prior trend (PS, SC, AR, ST)
  Phase B — Building the Cause (secondary tests, range-bound)
  Phase C — The Test (Spring or UTAD)
  Phase D — Markup/Markdown emerging (SOS/LPS or SOW/LPSY)
  Phase E — Trend in full force

Events:
  PS   — Preliminary Support
  SC   — Selling Climax
  AR   — Automatic Rally
  ST   — Secondary Test
  SPRING — False breakdown below trading range (high-volume reversal)
  SOS  — Sign of Strength (breakout on high volume)
  LPS  — Last Point of Support (pullback after SOS)
  UT   — Upthrust (false breakout above range)
  UTAD — Upthrust After Distribution
  SOW  — Sign of Weakness
  LPSY — Last Point of Supply

Usage:
    from marketdata.services.wyckoff_engine import run_wyckoff
    result = run_wyckoff("NIFTY", candles_df)
    # candles_df: DataFrame with columns [open, high, low, close, volume]
"""

from __future__ import annotations

import logging
from typing import Optional

import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)

# ── Configuration ─────────────────────────────────────────────────────────────
_MIN_BARS = 40          # minimum bars needed for reliable detection
_RANGE_WINDOW = 30      # bars to look back for trading range
_VOLUME_LOOKBACK = 20   # bars for volume comparison
_ATR_PERIOD = 14


def _atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    """Average True Range."""
    hl = df["high"] - df["low"]
    hc = (df["high"] - df["close"].shift()).abs()
    lc = (df["low"] - df["close"].shift()).abs()
    tr = pd.concat([hl, hc, lc], axis=1).max(axis=1)
    return tr.rolling(period).mean()


def _volume_spike(volume: pd.Series, lookback: int = 20, multiplier: float = 1.5) -> pd.Series:
    """True where volume is multiplier × rolling average."""
    avg = volume.rolling(lookback).mean()
    return volume > (avg * multiplier)


def _is_down_bar(df: pd.DataFrame) -> pd.Series:
    return df["close"] < df["open"]


def _is_up_bar(df: pd.DataFrame) -> pd.Series:
    return df["close"] > df["open"]


def _range_high(df: pd.DataFrame, window: int) -> pd.Series:
    return df["high"].rolling(window).max()


def _range_low(df: pd.DataFrame, window: int) -> pd.Series:
    return df["low"].rolling(window).min()


# ── Event detectors ───────────────────────────────────────────────────────────

def _detect_ps(df: pd.DataFrame) -> pd.Series:
    """
    Preliminary Support: first sign of buying in a downtrend.
    Price drops significantly, volume increases, close recovers from low.
    """
    close = df["close"]
    vol = df["volume"]
    vol_spike = _volume_spike(vol, 20, 1.3)
    # Bar closes in upper 40% of range (buying absorption)
    bar_range = df["high"] - df["low"]
    close_pos = (close - df["low"]) / (bar_range + 1e-9)
    in_downtrend = close < close.rolling(20).mean()
    return (vol_spike & (close_pos > 0.6) & in_downtrend).fillna(False)


def _detect_sc(df: pd.DataFrame) -> pd.Series:
    """
    Selling Climax: dramatic wide-spread down bar on very high volume
    with close in lower portion of bar, followed by immediate reversal.
    """
    close = df["close"]
    vol = df["volume"]
    bar_range = df["high"] - df["low"]
    atr = _atr(df, 14)
    # SC: bar spread > 1.5× ATR, high volume, down bar
    wide_spread = bar_range > atr * 1.5
    high_vol = _volume_spike(vol, 20, 2.0)
    down_bar = _is_down_bar(df)
    return (wide_spread & high_vol & down_bar).fillna(False)


def _detect_ar(df: pd.DataFrame, sc_mask: pd.Series) -> pd.Series:
    """
    Automatic Rally: sharp recovery bounce after SC.
    High-volume up bar within 5 bars after SC.
    """
    ar = pd.Series(False, index=df.index)
    sc_indices = sc_mask[sc_mask].index
    for sc_idx in sc_indices:
        pos = df.index.get_loc(sc_idx)
        window = slice(pos + 1, min(pos + 6, len(df)))
        window_df = df.iloc[window]
        if len(window_df) == 0:
            continue
        high_vol = _volume_spike(df["volume"].iloc[window], 20, 1.2)
        up_bars = _is_up_bar(window_df)
        candidates = high_vol & up_bars
        if candidates.any():
            ar_idx = candidates[candidates].index[0]
            ar[ar_idx] = True
    return ar


def _detect_st(df: pd.DataFrame, sc_mask: pd.Series) -> pd.Series:
    """
    Secondary Test: price returns to SC area on lower volume.
    """
    st = pd.Series(False, index=df.index)
    sc_indices = sc_mask[sc_mask].index
    for sc_idx in sc_indices:
        pos = df.index.get_loc(sc_idx)
        sc_low = df["low"].iloc[pos]
        vol_at_sc = df["volume"].iloc[pos]
        # Look in next 10–30 bars for a lower-volume re-test of SC low
        window = slice(pos + 5, min(pos + 30, len(df)))
        window_df = df.iloc[window]
        for idx in window_df.index:
            row_pos = df.index.get_loc(idx)
            row = df.iloc[row_pos]
            near_sc = abs(row["low"] - sc_low) / (sc_low + 1e-9) < 0.02  # within 2%
            lower_vol = row["volume"] < vol_at_sc * 0.7
            if near_sc and lower_vol:
                st[idx] = True
                break
    return st


def _detect_spring(df: pd.DataFrame) -> pd.Series:
    """
    Spring: price breaks below trading range support then reverses sharply.
    This is the 'last gasp' of sellers — key buy signal in Wyckoff.
    """
    low = df["low"]
    close = df["close"]
    vol = df["volume"]
    range_low = _range_low(df, _RANGE_WINDOW)
    bar_range = df["high"] - df["low"]
    close_pos = (close - low) / (bar_range + 1e-9)

    # Spring: dips below 30-bar low but closes above it (reversal wick)
    breaks_low = low < range_low.shift(1)
    closes_above = close > range_low.shift(1)
    closes_strong = close_pos > 0.5     # closes in upper half
    # Spring volume can be high (test) or low (no supply)
    return (breaks_low & closes_above & closes_strong).fillna(False)


def _detect_sos(df: pd.DataFrame) -> pd.Series:
    """
    Sign of Strength: wide-spread up bar breaking above range high on high volume.
    Confirms accumulation is complete.
    """
    close = df["close"]
    vol = df["volume"]
    range_high = _range_high(df, _RANGE_WINDOW)
    bar_range = df["high"] - df["low"]
    atr = _atr(df, 14)

    wide_up = (bar_range > atr * 1.2) & _is_up_bar(df)
    breakout = close > range_high.shift(1)
    high_vol = _volume_spike(vol, 20, 1.4)
    return (wide_up & breakout & high_vol).fillna(False)


def _detect_lps(df: pd.DataFrame, sos_mask: pd.Series) -> pd.Series:
    """
    Last Point of Support: narrow-spread pullback on low volume after SOS.
    The last opportunity to enter before markup.
    """
    lps = pd.Series(False, index=df.index)
    sos_indices = sos_mask[sos_mask].index
    for sos_idx in sos_indices:
        pos = df.index.get_loc(sos_idx)
        sos_close = df["close"].iloc[pos]
        window = slice(pos + 1, min(pos + 10, len(df)))
        window_df = df.iloc[window]
        for idx in window_df.index:
            row_pos = df.index.get_loc(idx)
            row = df.iloc[row_pos]
            bar_range = row["high"] - row["low"]
            atr_val = df["high"].rolling(14).apply(lambda x: max(x) - min(x)).iloc[row_pos]
            narrow = bar_range < atr_val * 0.7
            low_vol = row["volume"] < df["volume"].rolling(20).mean().iloc[row_pos] * 0.8
            doesnt_breach_sos = row["close"] > sos_close * 0.98
            if narrow and low_vol and doesnt_breach_sos:
                lps[idx] = True
                break
    return lps


def _detect_ut(df: pd.DataFrame) -> pd.Series:
    """
    Upthrust: price breaks above range high but closes back inside (false breakout).
    Distribution analog of Spring.
    """
    close = df["close"]
    high = df["high"]
    range_high = _range_high(df, _RANGE_WINDOW)
    vol = df["volume"]

    breaks_high = high > range_high.shift(1)
    closes_inside = close < range_high.shift(1)
    # Bar closes in lower half (rejection at highs)
    bar_range = high - df["low"]
    close_pos = (close - df["low"]) / (bar_range + 1e-9)
    rejection = close_pos < 0.4
    high_vol = _volume_spike(vol, 20, 1.3)
    return (breaks_high & closes_inside & rejection & high_vol).fillna(False)


def _detect_utad(df: pd.DataFrame) -> pd.Series:
    """UTAD: second upthrust in distribution, higher high, even more decisive rejection."""
    close = df["close"]
    high = df["high"]
    range_high = _range_high(df, _RANGE_WINDOW)
    bar_range = high - df["low"]
    close_pos = (close - df["low"]) / (bar_range + 1e-9)
    return (
        (high > range_high.shift(1)) &
        (close < range_high.shift(1)) &
        (close_pos < 0.3) &
        _volume_spike(df["volume"], 20, 1.5)
    ).fillna(False)


def _detect_sow(df: pd.DataFrame) -> pd.Series:
    """Sign of Weakness: wide-spread down bar breaking below range support on high volume."""
    close = df["close"]
    vol = df["volume"]
    range_low = _range_low(df, _RANGE_WINDOW)
    bar_range = df["high"] - df["low"]
    atr = _atr(df, 14)

    wide_down = (bar_range > atr * 1.2) & _is_down_bar(df)
    breakdown = close < range_low.shift(1)
    high_vol = _volume_spike(vol, 20, 1.4)
    return (wide_down & breakdown & high_vol).fillna(False)


# ── Phase classifier ──────────────────────────────────────────────────────────

def _classify_phase(
    events: dict,
    df: pd.DataFrame,
) -> dict:
    """
    Given detected events, determine the current Wyckoff phase for the most recent bars.
    Returns {"phase": "A"|"B"|"C"|"D"|"E", "bias": "ACCUMULATION"|"DISTRIBUTION"|"NEUTRAL", "confidence": 0-100}
    """
    n = len(df)
    if n < _MIN_BARS:
        return {"phase": "UNKNOWN", "bias": "NEUTRAL", "confidence": 0}

    recent = df.index[-20:]
    has_spring = events["spring"].loc[recent].any() if not events["spring"].empty else False
    has_sos = events["sos"].loc[recent].any() if not events["sos"].empty else False
    has_lps = events["lps"].loc[recent].any() if not events["lps"].empty else False
    has_ut = events["ut"].loc[recent].any() if not events["ut"].empty else False
    has_utad = events["utad"].loc[recent].any() if not events["utad"].empty else False
    has_sow = events["sow"].loc[recent].any() if not events["sow"].empty else False
    has_sc = events["sc"].any()
    has_ar = events["ar"].any()

    # Determine trend of recent 20 bars
    recent_df = df.iloc[-20:]
    recent_trend = recent_df["close"].iloc[-1] - recent_df["close"].iloc[0]

    # Phase E: strong directional trend, clear breakout
    if has_sos and has_lps and recent_trend > 0:
        return {"phase": "E", "bias": "ACCUMULATION", "confidence": 80}
    if has_sow and recent_trend < 0:
        return {"phase": "E", "bias": "DISTRIBUTION", "confidence": 75}

    # Phase D: SOS/LPS forming or SOW/LPSY forming
    if has_sos and not has_lps:
        return {"phase": "D", "bias": "ACCUMULATION", "confidence": 70}
    if has_sow:
        return {"phase": "D", "bias": "DISTRIBUTION", "confidence": 65}

    # Phase C: Spring or UTAD — the decisive test
    if has_spring:
        return {"phase": "C", "bias": "ACCUMULATION", "confidence": 75}
    if has_utad or has_ut:
        return {"phase": "C", "bias": "DISTRIBUTION", "confidence": 70}

    # Phase B: range-bound after AR, building cause
    if has_sc and has_ar:
        return {"phase": "B", "bias": "NEUTRAL", "confidence": 55}

    # Phase A: stopping action still unfolding
    if has_sc:
        return {"phase": "A", "bias": "NEUTRAL", "confidence": 50}

    return {"phase": "UNKNOWN", "bias": "NEUTRAL", "confidence": 20}


# ── Public API ────────────────────────────────────────────────────────────────

def run_wyckoff(index: str, df: pd.DataFrame) -> dict:
    """
    Run the full Wyckoff detection pipeline on OHLCV data.

    Parameters:
        index: "NIFTY" | "SENSEX" | "BANKNIFTY"
        df:    DataFrame with columns [open, high, low, close, volume], DatetimeIndex

    Returns:
        {
          "phase":      "A"|"B"|"C"|"D"|"E"|"UNKNOWN",
          "bias":       "ACCUMULATION"|"DISTRIBUTION"|"NEUTRAL",
          "confidence": 0-100,
          "events":     {"ps": [...dates], "sc": [...], "ar": [...], "st": [...],
                         "spring": [...], "sos": [...], "lps": [...],
                         "ut": [...], "utad": [...], "sow": [...]},
          "latest_event": {"type": str, "date": str, "description": str} | None,
          "trading_signal": "BUY_CALL"|"BUY_PUT"|"WAIT",
          "notes": [str, ...]
        }
    """
    if df is None or len(df) < _MIN_BARS:
        return {
            "phase": "UNKNOWN", "bias": "NEUTRAL", "confidence": 0,
            "events": {}, "latest_event": None,
            "trading_signal": "WAIT", "notes": [f"Need ≥{_MIN_BARS} bars for Wyckoff analysis"]
        }

    try:
        df = df.copy()
        for col in ["open", "high", "low", "close", "volume"]:
            df[col] = pd.to_numeric(df[col], errors="coerce")
        df = df.dropna(subset=["open", "high", "low", "close", "volume"])
        if len(df) < _MIN_BARS:
            raise ValueError("Not enough clean bars")

        ps_mask   = _detect_ps(df)
        sc_mask   = _detect_sc(df)
        ar_mask   = _detect_ar(df, sc_mask)
        st_mask   = _detect_st(df, sc_mask)
        spring    = _detect_spring(df)
        sos_mask  = _detect_sos(df)
        lps_mask  = _detect_lps(df, sos_mask)
        ut_mask   = _detect_ut(df)
        utad_mask = _detect_utad(df)
        sow_mask  = _detect_sow(df)

        events = {
            "ps": ps_mask, "sc": sc_mask, "ar": ar_mask, "st": st_mask,
            "spring": spring, "sos": sos_mask, "lps": lps_mask,
            "ut": ut_mask, "utad": utad_mask, "sow": sow_mask,
        }

        phase_info = _classify_phase(events, df)

        # Build event date lists for response
        event_dates = {}
        event_labels = {
            "ps": "Preliminary Support",
            "sc": "Selling Climax",
            "ar": "Automatic Rally",
            "st": "Secondary Test",
            "spring": "Spring (Buy Signal)",
            "sos": "Sign of Strength",
            "lps": "Last Point of Support",
            "ut": "Upthrust",
            "utad": "Upthrust After Distribution",
            "sow": "Sign of Weakness",
        }
        latest_event = None
        latest_date = None

        for key, mask in events.items():
            dates = [str(d.date()) if hasattr(d, "date") else str(d) for d in mask[mask].index]
            event_dates[key] = dates
            if dates:
                last = dates[-1]
                if latest_date is None or last > latest_date:
                    latest_date = last
                    latest_event = {
                        "type": key.upper(),
                        "date": last,
                        "description": event_labels[key],
                    }

        # Trading signal from phase
        bias = phase_info["bias"]
        phase = phase_info["phase"]
        conf = phase_info["confidence"]

        if bias == "ACCUMULATION" and phase in ("C", "D", "E") and conf >= 65:
            trading_signal = "BUY_CALL"
        elif bias == "DISTRIBUTION" and phase in ("C", "D", "E") and conf >= 65:
            trading_signal = "BUY_PUT"
        else:
            trading_signal = "WAIT"

        notes = []
        if phase == "C" and bias == "ACCUMULATION":
            notes.append("Spring detected — highest-probability CE entry zone in Wyckoff")
        if phase == "C" and bias == "DISTRIBUTION":
            notes.append("UTAD detected — highest-probability PE entry zone in Wyckoff")
        if phase == "D" and bias == "ACCUMULATION":
            notes.append("SOS breakout — consider CE entry on LPS pullback")
        if phase == "E":
            notes.append("Trend in full force — trail stop loss aggressively")
        if phase == "B":
            notes.append("Building cause in range — wait for Phase C Spring/UTAD")
        if not notes:
            notes.append(f"Wyckoff Phase {phase}: {bias}")

        return {
            "phase": phase,
            "bias": bias,
            "confidence": conf,
            "events": event_dates,
            "latest_event": latest_event,
            "trading_signal": trading_signal,
            "notes": notes,
        }

    except Exception as e:
        logger.warning("Wyckoff engine error for %s: %s", index, e)
        return {
            "phase": "UNKNOWN", "bias": "NEUTRAL", "confidence": 0,
            "events": {}, "latest_event": None,
            "trading_signal": "WAIT", "notes": [f"Detection error: {e}"]
        }


def get_wyckoff_cached(index: str) -> dict:
    """
    Return cached Wyckoff result from Redis, or compute fresh if missing.
    Cache TTL: 15 minutes (updated by Celery task every 15 min during market hours).
    """
    from django.core.cache import cache
    cache_key = f"wyckoff:{index.upper()}"
    cached = cache.get(cache_key)
    if cached:
        return cached

    try:
        import yfinance as yf
        ticker_map = {"NIFTY": "^NSEI", "SENSEX": "^BSESN", "BANKNIFTY": "^NSEBANK"}
        ticker = ticker_map.get(index.upper(), "^NSEI")
        df = yf.download(ticker, period="6mo", interval="1d", progress=False, auto_adjust=True)
        if df.empty:
            return {"phase": "UNKNOWN", "bias": "NEUTRAL", "confidence": 0,
                    "trading_signal": "WAIT", "notes": ["No data"]}

        df.columns = [c.lower() for c in df.columns]
        df = df.rename(columns={"adj close": "close"})
        df = df[["open", "high", "low", "close", "volume"]]

        result = run_wyckoff(index, df)
        cache.set(cache_key, result, timeout=900)  # 15 min
        return result
    except Exception as e:
        logger.warning("Wyckoff cache fetch error: %s", e)
        return {"phase": "UNKNOWN", "bias": "NEUTRAL", "confidence": 0,
                "trading_signal": "WAIT", "notes": [str(e)]}
