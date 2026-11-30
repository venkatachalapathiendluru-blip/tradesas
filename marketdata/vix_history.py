"""India VIX daily closes → ``VIXIndicator`` (one row per trading day).

52 readers (risk checks, night plan, safety score, premium estimates …) look up
``VIXIndicator``; on 16 Oct 2026 the table was empty, so every one of them fell
back to its hard-coded default. ``IndicatorUpdater.update_vix`` was never
scheduled, and its NSE source is blocked. This syncs real daily closes from
yfinance ``^INDIAVIX`` (the 15 Oct close 14.03 matches Upstox) and computes each
day's analysis from the days before it, exactly as ``update_vix`` does.
Never invents a value: a day without a close gets no row.
"""
from __future__ import annotations

import logging
from decimal import Decimal

logger = logging.getLogger(__name__)

TICKER = "^INDIAVIX"
HISTORY_DAYS = 252


def _download(period: str) -> list:
    """[(date, close)] oldest first; [] when the download fails."""
    try:
        import yfinance as yf

        df = yf.download(TICKER, period=period, interval="1d", progress=False, auto_adjust=False)
    except Exception as exc:
        logger.warning("vix history: download failed: %s", exc)
        return []
    if df is None or df.empty:
        return []
    close = df["Close"]
    if hasattr(close, "columns"):       # multi-index frame from newer yfinance
        close = close.iloc[:, 0]
    out = []
    for ts, v in close.dropna().items():
        v = float(v)
        if v > 0:
            out.append((ts.date(), round(v, 2)))
    return out


def store_closes(closes: list) -> int:
    """Upsert [(date, close)] (any order). Returns rows written."""
    from marketdata.models_indicators import VIXIndicator
    from marketdata.safety_calculations import VIXAnalyzer

    closes = sorted(closes)
    known = dict(VIXIndicator.objects.values_list("date", "vix_value"))
    series = {d: float(v) for d, v in known.items()}
    series.update(dict(closes))
    days = sorted(series)
    written = 0
    for day, value in closes:
        i = days.index(day)
        hist = [series[d] for d in reversed(days[max(0, i - HISTORY_DAYS):i + 1])]   # newest first, incl. today
        if len(hist) < 2:
            hist = [value, value]
        a = VIXAnalyzer.analyze_vix(value, hist)
        if not a:
            continue
        VIXIndicator.objects.update_or_create(date=day, defaults={
            "vix_value": Decimal(str(a["vix_value"])),
            "vix_change": Decimal(str(round(a["vix_change"], 2))),
            "vix_change_percent": Decimal(str(round(a["vix_change_percent"], 2))),
            "vix_5day_avg": Decimal(str(round(a["vix_5day_avg"], 2))),
            "vix_20day_avg": Decimal(str(round(a["vix_20day_avg"], 2))),
            "vix_52week_high": Decimal(str(round(a["vix_52week_high"], 2))),
            "vix_52week_low": Decimal(str(round(a["vix_52week_low"], 2))),
            "vix_percentile": Decimal(str(round(a["vix_percentile"], 2))),
            "trend": a["trend"], "trend_strength": a["trend_strength"], "vix_state": a["vix_state"],
            "safe_for_buying": a["safe_for_buying"], "alert_message": a["alert_message"],
        })
        written += 1
    return written


def sync(period: str = "1mo") -> int:
    """Download recent closes and store them (backfill with period='1y')."""
    return store_closes(_download(period))
