"""
Candlestick pattern detection across 5-min, 15-min, and daily timeframes.
Returns Buy CE / Buy PE / Wait signals for a given index.
Completely isolated from the signal engine — visual indicator only.
Results cached in-memory for 5 min.
"""

import logging
import time
from typing import Optional

logger = logging.getLogger(__name__)

_CACHE: dict = {}
_TTL = 5 * 60  # 5 min — refresh at most once per 5 min per index

_TICKER = {
    "NIFTY": "^NSEI",
    "SENSEX": "^BSESN",
    "BANKNIFTY": "^NSEBANK",
}

_SIGNAL = {
    "Hammer": "BUY_CE",
    "Inverted Hammer": "BUY_CE",
    "Bullish Engulfing": "BUY_CE",
    "Morning Star": "BUY_CE",
    "Three White Soldiers": "BUY_CE",
    "Piercing Line": "BUY_CE",
    "Shooting Star": "BUY_PE",
    "Hanging Man": "BUY_PE",
    "Bearish Engulfing": "BUY_PE",
    "Evening Star": "BUY_PE",
    "Three Black Crows": "BUY_PE",
    "Dark Cloud Cover": "BUY_PE",
    "Doji": "WAIT",
    "Harami": "WAIT",
}

_DESC = {
    "Hammer": "Long lower shadow — buyers absorbed the dip",
    "Inverted Hammer": "Long upper wick after downtrend — potential reversal",
    "Bullish Engulfing": "Bull candle fully engulfs prior bear candle",
    "Morning Star": "3-candle bottom reversal with gap and recovery",
    "Three White Soldiers": "3 consecutive higher bull closes",
    "Piercing Line": "Bull candle closes above midpoint of prior bear candle",
    "Shooting Star": "Long upper shadow — rally rejected at the high",
    "Hanging Man": "Long lower shadow after uptrend — watch for breakdown",
    "Bearish Engulfing": "Bear candle fully engulfs prior bull candle",
    "Evening Star": "3-candle top reversal with gap and failure",
    "Three Black Crows": "3 consecutive lower bear closes",
    "Dark Cloud Cover": "Bear candle closes below midpoint of prior bull candle",
    "Doji": "Open ≈ Close — indecision, wait for confirmation",
    "Harami": "Inside candle — consolidation, wait for breakout",
}


def _to_rows(df) -> list:
    rows = []
    for _, row in df.iterrows():
        try:
            o = float(row["Open"])
            h = float(row["High"])
            l = float(row["Low"])
            c = float(row["Close"])
            if o > 0 and h > 0 and h >= l:
                rows.append({"o": o, "h": h, "l": l, "c": c})
        except Exception:
            pass
    return rows


def _detect_latest(candles: list) -> Optional[dict]:
    """
    Scan the last few candles for the most recent pattern.
    Returns one {name, signal, confidence} dict or None.
    """
    if len(candles) < 3:
        return None

    # Scan from newest backwards — stop on first hit
    for i in range(len(candles) - 1, max(len(candles) - 5, 1), -1):
        c0 = candles[i]
        c1 = candles[i - 1]
        c2 = candles[i - 2] if i >= 2 else c1

        body0 = abs(c0["c"] - c0["o"])
        body1 = abs(c1["c"] - c1["o"])
        body2 = abs(c2["c"] - c2["o"])
        rng0 = max(c0["h"] - c0["l"], 0.001)
        rng1 = max(c1["h"] - c1["l"], 0.001)

        bull0 = c0["c"] > c0["o"]
        bull1 = c1["c"] > c1["o"]
        bull2 = c2["c"] > c2["o"]
        bear0 = not bull0
        bear1 = not bull1

        lower0 = min(c0["o"], c0["c"]) - c0["l"]
        upper0 = c0["h"] - max(c0["o"], c0["c"])

        b0 = max(body0, rng0 * 0.01)  # avoid div-by-zero in comparisons

        # ── 3-candle patterns (highest priority) ────────────────
        mid_c2 = (c2["o"] + c2["c"]) / 2

        if (
            not bull2
            and body2 > 0
            and body1 < 0.35 * body2
            and bull0
            and c0["c"] > mid_c2
        ):
            return {"name": "Morning Star", "signal": "BUY_CE", "confidence": 85}

        if bull2 and body2 > 0 and body1 < 0.35 * body2 and bear0 and c0["c"] < mid_c2:
            return {"name": "Evening Star", "signal": "BUY_PE", "confidence": 85}

        if (
            bull0
            and bull1
            and bull2
            and c0["c"] > c1["c"] > c2["c"]
            and body0 > 0.5 * rng0
            and body1 > 0.5 * rng1
        ):
            return {
                "name": "Three White Soldiers",
                "signal": "BUY_CE",
                "confidence": 80,
            }

        if (
            bear0
            and not bull1
            and not bull2
            and c0["c"] < c1["c"] < c2["c"]
            and body0 > 0.5 * rng0
            and body1 > 0.5 * rng1
        ):
            return {"name": "Three Black Crows", "signal": "BUY_PE", "confidence": 80}

        # ── 2-candle patterns ────────────────────────────────────
        if (
            bear1
            and bull0
            and c0["o"] <= c1["c"]
            and c0["c"] >= c1["o"]
            and body0 > body1
        ):
            return {"name": "Bullish Engulfing", "signal": "BUY_CE", "confidence": 85}

        if (
            bull1
            and bear0
            and c0["o"] >= c1["c"]
            and c0["c"] <= c1["o"]
            and body0 > body1
        ):
            return {"name": "Bearish Engulfing", "signal": "BUY_PE", "confidence": 85}

        if (
            bear1
            and bull0
            and c0["o"] < c1["l"]
            and c0["c"] > (c1["o"] + c1["c"]) / 2
            and c0["c"] < c1["o"]
        ):
            return {"name": "Piercing Line", "signal": "BUY_CE", "confidence": 75}

        if (
            bull1
            and bear0
            and c0["o"] > c1["h"]
            and c0["c"] < (c1["o"] + c1["c"]) / 2
            and c0["c"] > c1["o"]
        ):
            return {"name": "Dark Cloud Cover", "signal": "BUY_PE", "confidence": 75}

        # Inside bar / Harami
        if c0["h"] < c1["h"] and c0["l"] > c1["l"] and body0 < body1 * 0.5:
            return {"name": "Harami", "signal": "WAIT", "confidence": 65}

        # ── Single-candle patterns ───────────────────────────────
        # Doji
        if body0 / rng0 < 0.1:
            return {"name": "Doji", "signal": "WAIT", "confidence": 70}

        # Hammer: after down move, long lower shadow ≥ 2× body, tiny upper shadow
        if bear1 and lower0 >= 2 * b0 and upper0 <= b0 and body0 / rng0 < 0.4:
            return {"name": "Hammer", "signal": "BUY_CE", "confidence": 75}

        # Shooting Star: after up move, long upper shadow ≥ 2× body
        if bull1 and upper0 >= 2 * b0 and lower0 <= b0 and body0 / rng0 < 0.4:
            return {"name": "Shooting Star", "signal": "BUY_PE", "confidence": 75}

        # Hanging Man: like hammer but after uptrend
        if bull1 and lower0 >= 2 * b0 and upper0 <= b0:
            return {"name": "Hanging Man", "signal": "BUY_PE", "confidence": 65}

        # Inverted Hammer: long upper wick after downtrend
        if bear1 and upper0 >= 2 * b0 and lower0 <= b0:
            return {"name": "Inverted Hammer", "signal": "BUY_CE", "confidence": 65}

    return None


def get_pattern_signals(index: str) -> dict:
    """
    Returns candle pattern signals for 5-min, 15-min, and daily timeframes.
    Cached 5 min. Safe — returns empty structure on any failure.
    """
    now = time.time()
    cached = _CACHE.get(index)
    if cached and (now - cached[0]) < _TTL:
        return cached[1]

    _empty = {
        "patterns": [],
        "consensus": "NONE",
        "consensus_count": 0,
        "consensus_label": "—",
        "consensus_css": "wait",
        "total": 0,
        "fresh": False,
    }

    ticker = _TICKER.get(index)
    if not ticker:
        return _empty

    try:
        import warnings
        import yfinance as yf

        warnings.filterwarnings("ignore")

        timeframes = [
            ("5m", "5m", "2d", "5-min"),  # 2d so pre-market shows yesterday's candles
            ("15m", "15m", "5d", "15-min"),
            ("1d", "1d", "60d", "Daily"),
        ]

        patterns = []

        for _, interval, period, label in timeframes:
            try:
                df = yf.download(
                    ticker,
                    period=period,
                    interval=interval,
                    progress=False,
                    auto_adjust=True,
                    timeout=8,
                )
                if df is None or len(df) < 3:
                    continue

                # Flatten MultiIndex if present
                if hasattr(df.columns, "droplevel"):
                    try:
                        df.columns = df.columns.droplevel(1)
                    except Exception:
                        pass

                rows = _to_rows(df)
                hit = _detect_latest(rows)

                if hit:
                    sig = hit["signal"]
                    patterns.append(
                        {
                            "timeframe": label,
                            "name": hit["name"],
                            "signal": sig,
                            "confidence": hit["confidence"],
                            "description": _DESC.get(hit["name"], ""),
                            "label": (
                                "BUY CE"
                                if sig == "BUY_CE"
                                else ("BUY PE" if sig == "BUY_PE" else "WAIT")
                            ),
                            "css": (
                                "ce"
                                if sig == "BUY_CE"
                                else ("pe" if sig == "BUY_PE" else "neutral")
                            ),
                            "icon": (
                                "▲"
                                if sig == "BUY_CE"
                                else ("▼" if sig == "BUY_PE" else "●")
                            ),
                        }
                    )
            except Exception as e:
                logger.debug(
                    "Candle pattern fetch failed %s %s: %s", index, interval, e
                )

        # Consensus across timeframes
        ce = sum(1 for p in patterns if p["signal"] == "BUY_CE")
        pe = sum(1 for p in patterns if p["signal"] == "BUY_PE")

        if not patterns:
            consensus, count, c_label, c_css = "NONE", 0, "No Pattern", "neutral"
        elif ce > pe:
            consensus, count, c_label, c_css = "BUY_CE", ce, "BUY CE", "ce"
        elif pe > ce:
            consensus, count, c_label, c_css = "BUY_PE", pe, "BUY PE", "pe"
        elif ce == 0 and pe == 0:
            # All patterns are WAIT/neutral — no directional edge
            consensus, count, c_label, c_css = "WAIT", 0, "WAIT", "neutral"
        else:
            # CE and PE tied — conflicting signals
            consensus, count, c_label, c_css = "MIXED", 0, "MIXED", "neutral"

        result = {
            "patterns": patterns,
            "consensus": consensus,
            "consensus_count": count,
            "consensus_label": c_label,
            "consensus_css": c_css,
            "total": len(patterns),
            "ce_count": ce,
            "pe_count": pe,
            "fresh": True,
        }
        _CACHE[index] = (now, result)
        return result

    except Exception as e:
        logger.warning("get_pattern_signals(%s) failed: %s", index, e)
        _CACHE[index] = (now, _empty)
        return _empty
