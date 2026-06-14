"""
Condition Engine — evaluates user-defined JSON conditions against live market data.
Used by Strategy Builder for both paper and live execution.
"""

import logging
from typing import Tuple, Optional

logger = logging.getLogger(__name__)


class ConditionEngine:
    def __init__(self, index: str, timeframe: str = "5m"):
        self.index = index
        self.tf = timeframe
        self._cache = {}

    def evaluate_all(self, conditions: list) -> Tuple[bool, str]:
        if not conditions:
            return False, "No conditions defined"
        reasons = []
        for cond in conditions:
            passed, reason = self._evaluate_one(cond)
            reasons.append(f"{'✓' if passed else '✗'} {reason}")
            if not passed:
                return False, " | ".join(reasons)
        return True, " | ".join(reasons)

    def _evaluate_one(self, cond: dict) -> Tuple[bool, str]:
        ctype = cond.get("type", "")
        if ctype == "indicator":
            return self._check_indicator(cond)
        elif ctype == "price":
            return self._check_price(cond)
        elif ctype == "time":
            return self._check_time(cond)
        elif ctype == "signal":
            return self._check_platform_signal(cond)
        elif ctype == "oi":
            return self._check_oi(cond)
        elif ctype == "vix":
            return self._check_vix_direct(cond)
        elif ctype == "pcr":
            return self._check_pcr_direct(cond)
        return False, f"Unknown condition type: {ctype}"

    def _check_indicator(self, cond: dict) -> Tuple[bool, str]:
        ind    = cond.get("indicator", "").upper()
        comp   = cond.get("comparison", ">")
        value  = float(cond.get("value", 0))
        period = int(cond.get("period", 14))
        current = self._get_indicator_value(ind, period)
        if current is None:
            return False, f"{ind} data unavailable"
        passed = self._compare(current, comp, value)
        return passed, f"{ind}({period})={current:.2f} {comp} {value}"

    def _check_price(self, cond: dict) -> Tuple[bool, str]:
        comp  = cond.get("comparison", ">")
        value = float(cond.get("value", 0))
        spot  = self._get_spot()
        if not spot:
            return False, "Spot price unavailable"
        passed = self._compare(spot, comp, value)
        return passed, f"Spot={spot:.0f} {comp} {value}"

    def _check_time(self, cond: dict) -> Tuple[bool, str]:
        import pytz, datetime
        _tz = pytz.timezone("Asia/Kolkata")
        now = datetime.datetime.now(_tz)
        after  = cond.get("after",  "09:15")
        before = cond.get("before", "15:25")
        ah, am = map(int, after.split(":"))
        bh, bm = map(int, before.split(":"))
        cur_min = now.hour * 60 + now.minute
        ok = (ah * 60 + am) <= cur_min <= (bh * 60 + bm)
        return ok, f"Time {now.hour:02d}:{now.minute:02d} in [{after}–{before}]"

    def _check_platform_signal(self, cond: dict) -> Tuple[bool, str]:
        try:
            from accounts.models import TradeSignal
            from django.utils import timezone
            sig = (TradeSignal.objects
                   .filter(index=self.index, valid_until__gte=timezone.now())
                   .order_by("-created_at").first())
            if not sig:
                return False, "No active signal"
            direction  = cond.get("direction", "CE")
            min_conf   = cond.get("min_confidence", "HIGH")
            conf_order = {"LOW": 0, "MEDIUM": 1, "HIGH": 2}
            passed = (sig.direction == direction and
                      conf_order.get(sig.confidence, 0) >= conf_order.get(min_conf, 2))
            return passed, f"Signal {sig.direction} [{sig.confidence}]"
        except Exception as e:
            return False, f"Signal check error: {e}"

    def _check_oi(self, cond: dict) -> Tuple[bool, str]:
        try:
            from django.core.cache import cache
            cached = cache.get(f"oc:{self.index.upper()}")
            if not cached:
                return False, "OI data unavailable"
            ce_oi = sum(r.get("CE", {}).get("openInterest", 0) for r in cached.get("chain", []))
            pe_oi = sum(r.get("PE", {}).get("openInterest", 0) for r in cached.get("chain", []))
            pcr = pe_oi / max(ce_oi, 1)
            comp  = cond.get("comparison", ">")
            value = float(cond.get("value", 1.0))
            passed = self._compare(pcr, comp, value)
            return passed, f"PCR={pcr:.2f} {comp} {value}"
        except Exception as e:
            return False, f"OI check error: {e}"

    def _check_vix_direct(self, cond: dict) -> Tuple[bool, str]:
        try:
            from marketdata.models_indicators import VIXIndicator
            row = VIXIndicator.objects.order_by("-date").first()
            vix = float(row.vix_value) if row else 15.0
            comp  = cond.get("comparison", "<")
            value = float(cond.get("value", 20))
            passed = self._compare(vix, comp, value)
            return passed, f"VIX={vix:.2f} {comp} {value}"
        except Exception as e:
            return False, f"VIX check error: {e}"

    def _check_pcr_direct(self, cond: dict) -> Tuple[bool, str]:
        try:
            from optionchain.data_cache import get as _dc_get
            cached = _dc_get(self.index)
            pcr = float(cached.get("pcr", 1.0)) if cached else 1.0
            comp  = cond.get("comparison", ">")
            value = float(cond.get("value", 1.0))
            passed = self._compare(pcr, comp, value)
            return passed, f"PCR={pcr:.2f} {comp} {value}"
        except Exception as e:
            return False, f"PCR check error: {e}"

    def _compare(self, current, comp, value) -> bool:
        if comp == ">":   return current > value
        if comp == "<":   return current < value
        if comp == ">=":  return current >= value
        if comp == "<=":  return current <= value
        if comp == "==":  return abs(current - value) < 0.01
        if comp in ("crosses_above", "breaks_above"): return current > value
        if comp in ("crosses_below", "breaks_below"): return current < value
        if comp == "bullish": return current > 0
        if comp == "bearish": return current < 0
        if comp == "price_above":
            return self._get_spot() > current
        if comp == "price_below":
            return self._get_spot() < current
        return False

    def _get_spot(self) -> float:
        try:
            from optionchain.data_cache import get as _dc_get
            cached = _dc_get(self.index)
            return float(cached.get("spot", 0)) if cached else 0.0
        except Exception:
            return 0.0

    def _get_indicator_value(self, indicator: str, period: int) -> Optional[float]:
        key = f"{indicator}:{period}:{self.index}:{self.tf}"
        if key in self._cache:
            return self._cache[key]
        ohlcv = self._get_ohlcv()
        if ohlcv is None or len(ohlcv) < period + 5:
            return None
        close = ohlcv["close"]
        value = None
        if indicator == "RSI":
            value = self._calc_rsi(close, period)
        elif indicator == "EMA":
            value = float(close.ewm(span=period, adjust=False).mean().iloc[-1])
        elif indicator == "SMA":
            value = float(close.rolling(period).mean().iloc[-1])
        elif indicator == "MACD":
            exp1 = close.ewm(span=12, adjust=False).mean()
            exp2 = close.ewm(span=26, adjust=False).mean()
            value = float((exp1 - exp2).iloc[-1])
        elif indicator == "ATR":
            value = self._calc_atr(ohlcv, period)
        elif indicator == "VWAP":
            value = self._calc_vwap(ohlcv)
        elif indicator == "VIX":
            return self._get_vix()
        elif indicator == "PCR":
            return self._get_pcr()
        elif indicator == "SUPERTREND":
            value = self._calc_supertrend(ohlcv, period)
        if value is not None:
            self._cache[key] = value
        return value

    def _get_ohlcv(self):
        try:
            from marketdata.models import MarketRecord
            import pandas as pd
            records = (MarketRecord.objects
                       .filter(index=self.index, interval__in=["1d", "15m", "5m"])
                       .order_by("-date")[:250])
            if not records:
                return None
            df = pd.DataFrame(list(records.values("date", "open", "high", "low", "close", "volume")))
            df = df.sort_values("date").reset_index(drop=True)
            for col in ["open", "high", "low", "close"]:
                df[col] = pd.to_numeric(df[col], errors="coerce")
            return df.dropna(subset=["close"])
        except Exception:
            return None

    def _calc_rsi(self, close, period: int) -> Optional[float]:
        try:
            delta = close.diff()
            gain  = delta.clip(lower=0).rolling(period).mean()
            loss  = (-delta.clip(upper=0)).rolling(period).mean()
            rs    = gain / loss.replace(0, float("nan"))
            rsi   = 100 - 100 / (1 + rs)
            return float(rsi.iloc[-1])
        except Exception:
            return None

    def _calc_atr(self, df, period: int) -> Optional[float]:
        try:
            high, low, close = df["high"], df["low"], df["close"]
            hl = high - low
            hc = (high - close.shift(1)).abs()
            lc = (low - close.shift(1)).abs()
            tr = hl.combine(hc, max).combine(lc, max)
            return float(tr.rolling(period).mean().iloc[-1])
        except Exception:
            return None

    def _calc_vwap(self, df) -> Optional[float]:
        try:
            tp = (df["high"] + df["low"] + df["close"]) / 3
            vol = df["volume"].replace(0, 1)
            return float((tp * vol).cumsum().iloc[-1] / vol.cumsum().iloc[-1])
        except Exception:
            return None

    def _calc_supertrend(self, df, period: int = 7, multiplier: float = 3.0) -> Optional[float]:
        try:
            atr = self._calc_atr(df, period)
            if atr is None:
                return None
            close = float(df["close"].iloc[-1])
            hl2 = (float(df["high"].iloc[-1]) + float(df["low"].iloc[-1])) / 2
            upper = hl2 + multiplier * atr
            lower = hl2 - multiplier * atr
            # Simplified: return diff from close to midband
            return close - (upper + lower) / 2
        except Exception:
            return None

    def _get_vix(self) -> Optional[float]:
        try:
            from marketdata.models_indicators import VIXIndicator
            row = VIXIndicator.objects.order_by("-date").first()
            return float(row.vix_value) if row else None
        except Exception:
            return None

    def _get_pcr(self) -> Optional[float]:
        try:
            from optionchain.data_cache import get as _dc_get
            cached = _dc_get(self.index)
            return float(cached.get("pcr", 0)) if cached else None
        except Exception:
            return None
