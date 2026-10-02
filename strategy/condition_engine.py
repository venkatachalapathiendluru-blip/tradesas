"""
Condition Engine — evaluates user-defined JSON conditions against live market data.
Uses the full 100+ indicator library from marketdata.indicators.
"""

import logging
from typing import Tuple, Optional, Any

import pandas as pd
import numpy as np
from django.utils import timezone
import pytz

logger = logging.getLogger(__name__)

_IST = pytz.timezone("Asia/Kolkata")


class ConditionEngine:
    """Evaluates strategy conditions using live or cached market data.

    Supports: indicator (94+ types), price, time, signal, vix, pcr, oi.
    """

    def __init__(self, index: str, timeframe: str = "5m", ohlcv_data=None):
        self.index = index.upper()
        self.tf = timeframe
        self._cache = {}
        self._ohlcv_data = ohlcv_data  # injected by backtester for historical evaluation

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
        handlers = {
            "indicator": self._check_indicator,
            "price": self._check_price,
            "time": self._check_time,
            "signal": self._check_platform_signal,
            "oi": self._check_oi,
            "vix": self._check_vix_direct,
            "pcr": self._check_pcr_direct,
        }
        handler = handlers.get(ctype)
        if handler is None:
            return False, f"Unknown condition type: {ctype}"
        return handler(cond)

    # ── Indicator checks ──────────────────────────────────────────────────

    def _check_indicator(self, cond: dict) -> Tuple[bool, str]:
        ind = cond.get("indicator", "").upper()
        comp = cond.get("comparison", ">")
        value = float(cond.get("value", 0))
        period = int(cond.get("period", 14))
        current = self._get_indicator_value(ind, period)
        if current is None:
            return False, f"{ind} data unavailable"
        passed = self._compare(current, comp, value)
        return passed, f"{ind}({period})={current:.2f} {comp} {value}"

    def _check_price(self, cond: dict) -> Tuple[bool, str]:
        comp = cond.get("comparison", ">")
        value = float(cond.get("value", 0))
        spot = self._get_spot()
        if not spot:
            return False, "Spot price unavailable"
        passed = self._compare(spot, comp, value)
        return passed, f"Spot={spot:.0f} {comp} {value}"

    def _check_time(self, cond: dict) -> Tuple[bool, str]:
        now = timezone.now().astimezone(_IST)
        after = cond.get("after", "09:15")
        before = cond.get("before", "15:25")
        ah, am = map(int, after.split(":"))
        bh, bm = map(int, before.split(":"))
        cur_min = now.hour * 60 + now.minute
        ok = (ah * 60 + am) <= cur_min <= (bh * 60 + bm)
        return ok, f"Time {now.hour:02d}:{now.minute:02d} in [{after}–{before}]"

    def _check_platform_signal(self, cond: dict) -> Tuple[bool, str]:
        try:
            from accounts.models import TradeSignal

            sig = (
                # Execution-adjacent: only the primary (TREND) source is an
                # execution authority; secondary engines incl. NEWS are
                # evidence only (see secondary_signal_tasks._gated_create).
                TradeSignal.objects.filter(
                    index=self.index, valid_until__gte=timezone.now(),
                    strategy_source="TREND", direction__in=["CE", "PE"],
                )
                .order_by("-created_at")
                .first()
            )
            if not sig:
                return False, "No active signal"
            direction = cond.get("direction", "CE")
            min_conf = cond.get("min_confidence", "HIGH")
            conf_order = {"LOW": 0, "MEDIUM": 1, "HIGH": 2}
            passed = sig.direction == direction and conf_order.get(
                sig.confidence, 0
            ) >= conf_order.get(min_conf, 2)
            return passed, f"Signal {sig.direction} [{sig.confidence}]"
        except Exception as e:
            return False, f"Signal check error: {e}"

    def _check_oi(self, cond: dict) -> Tuple[bool, str]:
        try:
            from django.core.cache import cache

            cached = cache.get(f"oc:{self.index}")
            if not cached:
                return False, "OI data unavailable"
            chain = cached.get("chain", [])
            ce_oi = sum(r.get("CE", {}).get("openInterest", 0) for r in chain)
            pe_oi = sum(r.get("PE", {}).get("openInterest", 0) for r in chain)
            pcr = pe_oi / max(ce_oi, 1)
            comp = cond.get("comparison", ">")
            value = float(cond.get("value", 1.0))
            passed = self._compare(pcr, comp, value)
            return passed, f"OI-PCR={pcr:.2f} {comp} {value}"
        except Exception as e:
            return False, f"OI check error: {e}"

    def _check_vix_direct(self, cond: dict) -> Tuple[bool, str]:
        try:
            from marketdata.models_indicators import VIXIndicator

            row = VIXIndicator.objects.order_by("-date").first()
            vix = float(row.vix_value) if row else 15.0
            comp = cond.get("comparison", "<")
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
            comp = cond.get("comparison", ">")
            value = float(cond.get("value", 1.0))
            passed = self._compare(pcr, comp, value)
            return passed, f"PCR={pcr:.2f} {comp} {value}"
        except Exception as e:
            return False, f"PCR check error: {e}"

    # ── Comparison ─────────────────────────────────────────────────────────

    def _compare(self, current: float, comp: str, value: float) -> bool:
        operations = {
            ">": lambda c, v: c > v,
            "<": lambda c, v: c < v,
            ">=": lambda c, v: c >= v,
            "<=": lambda c, v: c <= v,
            "==": lambda c, v: abs(c - v) < 0.01,
            "crosses_above": lambda c, v: c > v,
            "breaks_above": lambda c, v: c > v,
            "crosses_below": lambda c, v: c < v,
            "breaks_below": lambda c, v: c < v,
            "bullish": lambda c, v: c > 0,
            "bearish": lambda c, v: c < 0,
        }
        op = operations.get(comp)
        if op:
            return op(current, value)
        if comp == "price_above":
            spot = self._get_spot()
            return spot > current if spot else False
        if comp == "price_below":
            spot = self._get_spot()
            return spot < current if spot else False
        return False

    # ── Live data helpers ──────────────────────────────────────────────────

    def _get_spot(self) -> Optional[float]:
        try:
            from optionchain.data_cache import get as _dc_get

            cached = _dc_get(self.index)
            return float(cached.get("spot", 0)) if cached else None
        except Exception:
            return None

    def _get_vix_value(self) -> Optional[float]:
        try:
            from marketdata.models_indicators import VIXIndicator

            row = VIXIndicator.objects.order_by("-date").first()
            return float(row.vix_value) if row else None
        except Exception:
            return None

    def _get_pcr_value(self) -> Optional[float]:
        try:
            from optionchain.data_cache import get as _dc_get

            cached = _dc_get(self.index)
            return float(cached.get("pcr", 0)) if cached else None
        except Exception:
            return None

    # ── Indicator computation ──────────────────────────────────────────────

    def _get_indicator_value(self, indicator: str, period: int) -> Optional[float]:
        key = f"{indicator}:{period}:{self.index}:{self.tf}"
        if key in self._cache:
            return self._cache[key]

        # Market context indicators — no OHLCV needed
        if indicator == "VIX":
            return self._get_vix_value()
        if indicator == "PCR":
            return self._get_pcr_value()
        if indicator in ("MAX_PAIN", "OI_CHANGE", "FII_FLOW", "DII_FLOW"):
            return self._get_market_context(indicator)
        if indicator in ("IV_RANK", "IV_PERCENTILE"):
            return 50.0  # fallback

        ohlcv = self._get_ohlcv()
        if ohlcv is None or len(ohlcv) < max(period, 5) + 5:
            return None

        value = self._compute(indicator, period, ohlcv)
        if value is not None:
            self._cache[key] = value
        return value

    def _get_market_context(self, indicator: str) -> Optional[float]:
        try:
            from optionchain.data_cache import get as _dc_get
            cached = _dc_get(self.index)
            if not cached:
                return None
            mapping = {
                "MAX_PAIN": "max_pain",
                "OI_CHANGE": "oi_change",
                "FII_FLOW": "fii_net",
                "DII_FLOW": "dii_net",
            }
            key = mapping.get(indicator)
            if key:
                return float(cached.get(key, 0))
            return None
        except Exception:
            return None

    def _compute(self, indicator: str, period: int, ohlcv: pd.DataFrame) -> Optional[float]:
        """Dispatch to marketdata.indicators functions."""
        try:
            from marketdata import indicators as ind

            close = ohlcv["close"]
            high = ohlcv["high"]
            low = ohlcv["low"]
            volume = ohlcv["volume"] if "volume" in ohlcv.columns else pd.Series(0, index=close.index)

            # ── Moving Averages ──
            ma_dispatch = {
                "SMA": lambda: ind.sma(close, period),
                "EMA": lambda: ind.ema(close, period),
                "WMA": lambda: ind.wma(close, period),
                "HMA": lambda: ind.hma(close, period),
                "ALMA": lambda: ind.alma(close, period),
                "KAMA": lambda: ind.kama(close, period),
                "TEMA": lambda: ind.tema(close, period),
                "DEMA": lambda: ind.dema(close, period),
                "T3": lambda: ind.t3(close, period),
                "VIDYA": lambda: ind.vidya(close, period),
                "VWMA": lambda: ind.vwma(close, volume, period),
                "LINREG": lambda: ind.linreg(close, period),
                "MIDPOINT": lambda: ind.midpoint(high, low, period),
                "HT_TRENDLINE": lambda: ind.ht_trendline(close),
            }
            fn = ma_dispatch.get(indicator)
            if fn:
                result = fn()
                if isinstance(result, pd.Series) and len(result) > 0:
                    return float(result.iloc[-1])

            # ── Momentum ──
            if indicator == "RSI":
                result = ind.rsi(close, period)
                return float(result.iloc[-1]) if isinstance(result, pd.Series) and len(result) > 0 else None
            if indicator == "STOCH_K":
                result = ind.stoch(high, low, close, period)
                return float(result["stoch_k"].iloc[-1]) if len(result) > 0 else None
            if indicator == "STOCH_D":
                result = ind.stoch(high, low, close, period)
                return float(result["stoch_d"].iloc[-1]) if len(result) > 0 else None
            if indicator == "STOCH_RSI_K":
                result = ind.stoch_rsi(close, period)
                return float(result["stoch_rsi_k"].iloc[-1]) if len(result) > 0 else None
            if indicator == "STOCH_RSI_D":
                result = ind.stoch_rsi(close, period)
                return float(result["stoch_rsi_d"].iloc[-1]) if len(result) > 0 else None
            if indicator == "WILLIAMS_R":
                result = ind.williams_r(high, low, close, period)
                return float(result.iloc[-1]) if isinstance(result, pd.Series) and len(result) > 0 else None
            if indicator == "MACD":
                result = ind.macd(close)
                return float(result["macd"].iloc[-1]) if len(result) > 0 else None
            if indicator == "MACD_SIGNAL":
                result = ind.macd(close)
                return float(result["signal"].iloc[-1]) if len(result) > 0 else None
            if indicator == "MACD_HIST":
                result = ind.macd(close)
                return float(result["histogram"].iloc[-1]) if len(result) > 0 else None
            if indicator == "CCI":
                result = ind.cci(high, low, close, period)
                return float(result.iloc[-1]) if isinstance(result, pd.Series) and len(result) > 0 else None
            if indicator == "ADX":
                result = ind.adx(high, low, close, period)
                return float(result["adx"].iloc[-1]) if len(result) > 0 else None
            if indicator == "DI_PLUS":
                result = ind.adx(high, low, close, period)
                return float(result["plus_di"].iloc[-1]) if len(result) > 0 else None
            if indicator == "DI_MINUS":
                result = ind.adx(high, low, close, period)
                return float(result["minus_di"].iloc[-1]) if len(result) > 0 else None
            if indicator == "MFI":
                result = ind.mfi(high, low, close, volume, period)
                return float(result.iloc[-1]) if isinstance(result, pd.Series) and len(result) > 0 else None
            if indicator == "ROC":
                result = ind.roc(close, period)
                return float(result.iloc[-1]) if isinstance(result, pd.Series) and len(result) > 0 else None
            if indicator == "MOM":
                result = ind.mom(close, period)
                return float(result.iloc[-1]) if isinstance(result, pd.Series) and len(result) > 0 else None
            if indicator == "TSI":
                result = ind.tsi(close)
                return float(result.iloc[-1]) if isinstance(result, pd.Series) and len(result) > 0 else None
            if indicator == "UO":
                result = ind.uo(high, low, close)
                return float(result.iloc[-1]) if isinstance(result, pd.Series) and len(result) > 0 else None
            if indicator == "APO":
                result = ind.apo(close)
                return float(result.iloc[-1]) if isinstance(result, pd.Series) and len(result) > 0 else None
            if indicator == "PPO":
                result = ind.ppo(close)
                return float(result.iloc[-1]) if isinstance(result, pd.Series) and len(result) > 0 else None
            if indicator == "CMO":
                result = ind.cmo(close, period)
                return float(result.iloc[-1]) if isinstance(result, pd.Series) and len(result) > 0 else None
            if indicator == "TRIX":
                result = ind.trix(close, period)
                return float(result.iloc[-1]) if isinstance(result, pd.Series) and len(result) > 0 else None
            if indicator == "AROON_UP":
                result = ind.aroon(high, low, period)
                return float(result["aroon_up"].iloc[-1]) if len(result) > 0 else None
            if indicator == "AROON_DOWN":
                result = ind.aroon(high, low, period)
                return float(result["aroon_down"].iloc[-1]) if len(result) > 0 else None
            if indicator == "AROON_OSC":
                result = ind.aroon(high, low, period)
                return float(result["aroon_osc"].iloc[-1]) if len(result) > 0 else None
            if indicator == "KVO":
                result = ind.kvo(high, low, close, volume)
                return float(result.iloc[-1]) if isinstance(result, pd.Series) and len(result) > 0 else None

            # ── Volatility ──
            if indicator == "ATR":
                result = ind.atr(high, low, close, period)
                return float(result.iloc[-1]) if isinstance(result, pd.Series) and len(result) > 0 else None
            if indicator in ("BB_UPPER", "BB_LOWER", "BB_MIDDLE", "BB_WIDTH", "BB_PCT"):
                result = ind.bb(close, period)
                col_map = {"BB_UPPER": "bb_upper", "BB_LOWER": "bb_lower", "BB_MIDDLE": "bb_middle", "BB_WIDTH": "bb_width", "BB_PCT": "bb_pct"}
                return float(result[col_map[indicator]].iloc[-1]) if len(result) > 0 else None
            if indicator in ("KC_UPPER", "KC_LOWER"):
                result = ind.kc(high, low, close, period)
                col_map = {"KC_UPPER": "kc_upper", "KC_LOWER": "kc_lower"}
                return float(result[col_map[indicator]].iloc[-1]) if len(result) > 0 else None
            if indicator in ("DC_UPPER", "DC_LOWER"):
                result = ind.donchian(high, low, period)
                col_map = {"DC_UPPER": "dc_upper", "DC_LOWER": "dc_lower"}
                return float(result[col_map[indicator]].iloc[-1]) if len(result) > 0 else None
            if indicator == "ATRP":
                result = ind.atrp(high, low, close, period)
                return float(result.iloc[-1]) if isinstance(result, pd.Series) and len(result) > 0 else None
            if indicator == "MASS_INDEX":
                result = ind.mass_index(high, low, period)
                return float(result.iloc[-1]) if isinstance(result, pd.Series) and len(result) > 0 else None
            if indicator == "HV":
                result = ind.hw_volatility(close, period)
                return float(result.iloc[-1]) if isinstance(result, pd.Series) and len(result) > 0 else None
            if indicator == "UI":
                result = ind.ui(close, period)
                return float(result.iloc[-1]) if isinstance(result, pd.Series) and len(result) > 0 else None

            # ── Volume ──
            volume_single_dispatch = {
                "OBV": lambda: ind.obv(close, volume),
                "VWAP": lambda: ind.vwap(high, low, close, volume),
                "AD": lambda: ind.ad(high, low, close, volume),
                "ADOSC": lambda: ind.adosc(high, low, close, volume),
                "CMF": lambda: ind.cmf(high, low, close, volume, period),
                "FORCE_IDX": lambda: ind.force_index(close, volume, period),
                "EOM": lambda: ind.eom(high, low, volume, period),
                "NVI": lambda: ind.nvi(close, volume),
                "PVI": lambda: ind.pvi(close, volume),
                "VPT": lambda: ind.vpt(close, volume),
                "VT": lambda: ind.vt(close, volume, period),
                "FI": lambda: ind.fi(close, volume),
            }
            fn = volume_single_dispatch.get(indicator)
            if fn:
                result = fn()
                if isinstance(result, pd.Series) and len(result) > 0:
                    return float(result.iloc[-1])

            # ── Statistical ──
            stat_dispatch = {
                "ZSCORE": lambda: ind.zscore(close, period),
                "MAD": lambda: ind.mad(close, period),
                "KURTOSIS": lambda: ind.kurtosis(close, period),
                "SKEW": lambda: ind.skew(close, period),
                "ENTROPY": lambda: ind.entropy(close, period),
                "PCT_CHANGE": lambda: ind.pct_change_s(close, period),
                "LN_RETURN": lambda: ind.ln_return(close),
                "STDDEV": lambda: ind.stddev(close, period),
                "VARIANCE": lambda: ind.var(close, period),
            }
            fn = stat_dispatch.get(indicator)
            if fn:
                result = fn()
                if isinstance(result, pd.Series) and len(result) > 0:
                    return float(result.iloc[-1])

            # ── Composite ──
            if indicator == "SUPERTREND":
                result = ind.supertrend(high, low, close, period)
                if len(result) > 0:
                    return float(result["supertrend_dir"].iloc[-1])
                return None
            if indicator == "PSAR":
                result = ind.psar(high, low)
                return float(result.iloc[-1]) if isinstance(result, pd.Series) and len(result) > 0 else None
            if indicator in ("TENKAN_SEN", "KIJUN_SEN", "SENKOU_A", "SENKOU_B"):
                result = ind.ichimoku(high, low, close)
                col_map = {"TENKAN_SEN": "tenkan_sen", "KIJUN_SEN": "kijun_sen", "SENKOU_A": "senkou_a", "SENKOU_B": "senkou_b"}
                return float(result[col_map[indicator]].iloc[-1]) if len(result) > 0 else None
            if indicator == "VORTEX_PLUS":
                result = ind.vortex(high, low, close, period)
                return float(result["vortex_plus"].iloc[-1]) if len(result) > 0 else None
            if indicator == "VORTEX_MINUS":
                result = ind.vortex(high, low, close, period)
                return float(result["vortex_minus"].iloc[-1]) if len(result) > 0 else None
            if indicator == "RVI":
                result = ind.rvi(high, low, close, period)
                return float(result.iloc[-1]) if isinstance(result, pd.Series) and len(result) > 0 else None
            if indicator == "COPPOCK":
                result = ind.coppock(close)
                return float(result.iloc[-1]) if isinstance(result, pd.Series) and len(result) > 0 else None

            return None
        except Exception as e:
            logger.warning(f"Indicator compute error {indicator}: {e}")
            return None

    # ── OHLCV data ─────────────────────────────────────────────────────────

    def _get_ohlcv(self) -> Optional[pd.DataFrame]:
        if self._ohlcv_data is not None:
            return self._ohlcv_data
        try:
            from marketdata.models import MarketRecord

            records = MarketRecord.objects.filter(
                index=self.index, interval__in=["1d", "15m", "5m"]
            ).order_by("-date")[:250]
            if not records.exists():
                return None
            df = pd.DataFrame(
                list(records.values("date", "open", "high", "low", "close", "volume"))
            )
            if df.empty:
                return None
            df = df.sort_values("date").reset_index(drop=True)
            for col in ["open", "high", "low", "close"]:
                df[col] = pd.to_numeric(df[col], errors="coerce")
            df["volume"] = pd.to_numeric(df.get("volume", pd.Series(0, index=df.index)), errors="coerce").fillna(0)
            return df.dropna(subset=["close"])
        except Exception as e:
            logger.warning(f"OHLCV fetch error: {e}")
            return None
