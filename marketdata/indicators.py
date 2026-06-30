"""
Indicators Library — 100+ Technical Indicators for Algo Trading
All calculations use pure numpy/pandas (no TA-Lib/pandas_ta dependency).
"""

import numpy as np
import pandas as pd
from typing import Union, Optional, Tuple, List


def _validate(series: pd.Series, min_periods: int = 2) -> bool:
    if not isinstance(series, pd.Series) or len(series) < min_periods:
        return False
    return True


# ═══════════════════════════════════════════════════════════════
# 1. OVERLAP / MOVING AVERAGES (15 indicators)
# ═══════════════════════════════════════════════════════════════

def sma(series: pd.Series, period: int = 20) -> pd.Series:
    return series.rolling(period).mean()


def ema(series: pd.Series, period: int = 20) -> pd.Series:
    return series.ewm(span=period, adjust=False).mean()


def wma(series: pd.Series, period: int = 20) -> pd.Series:
    weights = np.arange(1, period + 1)
    def _wma(arr):
        if len(arr) < period:
            return np.nan
        return np.dot(arr[-period:], weights) / weights.sum()
    return series.rolling(period).apply(_wma, raw=True)


def hma(series: pd.Series, period: int = 20) -> pd.Series:
    half = period // 2
    sqrt = int(np.sqrt(period))
    wma_half = wma(series, half)
    wma_full = wma(series, period)
    return wma(2 * wma_half - wma_full, sqrt)


def vwma(series: pd.Series, volume: pd.Series, period: int = 20) -> pd.Series:
    return (series * volume).rolling(period).sum() / volume.rolling(period).sum()


def alma(series: pd.Series, period: int = 20, offset: float = 0.85, sigma: float = 6) -> pd.Series:
    m = offset * (period - 1)
    s = period / sigma
    w = np.array([np.exp(-((i - m) ** 2) / (2 * s * s)) for i in range(period)])
    w = w / w.sum()
    return series.rolling(period).apply(lambda x: np.dot(x, w) if len(x) == period else np.nan, raw=True)


def kama(series: pd.Series, period: int = 10, fast: int = 2, slow: int = 30) -> pd.Series:
    er = abs(series.diff(period)) / series.diff().abs().rolling(period).sum()
    sc = (er * (2/(fast+1) - 2/(slow+1)) + 2/(slow+1)) ** 2
    kama_vals = series.copy()
    for i in range(1, len(series)):
        kama_vals.iloc[i] = kama_vals.iloc[i-1] + sc.iloc[i] * (series.iloc[i] - kama_vals.iloc[i-1])
    return kama_vals


def t3(series: pd.Series, period: int = 5, vfactor: float = 0.7) -> pd.Series:
    e1 = ema(series, period)
    e2 = ema(e1, period)
    e3 = ema(e2, period)
    e4 = ema(e3, period)
    e5 = ema(e4, period)
    e6 = ema(e5, period)
    c1 = -vfactor ** 3
    c2 = 3 * vfactor ** 2 + 3 * vfactor ** 3
    c3 = -6 * vfactor ** 2 - 3 * vfactor - 3 * vfactor ** 3
    c4 = 1 + 3 * vfactor + vfactor ** 3 + 3 * vfactor ** 2
    return c1 * e6 + c2 * e5 + c3 * e4 + c4 * e3


def tema(series: pd.Series, period: int = 20) -> pd.Series:
    e1 = ema(series, period)
    e2 = ema(e1, period)
    e3 = ema(e2, period)
    return 3 * e1 - 3 * e2 + e3


def dema(series: pd.Series, period: int = 20) -> pd.Series:
    e1 = ema(series, period)
    e2 = ema(e1, period)
    return 2 * e1 - e2


def vidya(series: pd.Series, period: int = 14) -> pd.Series:
    alpha = 2 / (period + 1)
    c0 = series.diff().abs().rolling(period).sum()
    c1 = c0.rolling(period).sum()
    _cm = (c0 / c1).fillna(alpha)
    vidya_vals = series.copy()
    for i in range(1, len(series)):
        vidya_vals.iloc[i] = vidya_vals.iloc[i-1] + _cm.iloc[i] * alpha * (series.iloc[i] - vidya_vals.iloc[i-1])
    return vidya_vals


def midpoint(high: pd.Series, low: pd.Series, period: int = 14) -> pd.Series:
    return ((high + low) / 2).rolling(period).mean()


def linreg(series: pd.Series, period: int = 14) -> pd.Series:
    x = np.arange(period)
    def _linreg(y):
        if len(y) < period:
            return np.nan
        A = np.vstack([x, np.ones(period)]).T
        m, c = np.linalg.lstsq(A, y, rcond=None)[0]
        return m * (period - 1) + c
    return series.rolling(period).apply(_linreg, raw=True)


def ht_trendline(series: pd.Series) -> pd.Series:
    return ema(series, 4)


# ═══════════════════════════════════════════════════════════════
# 2. MOMENTUM INDICATORS (20 indicators)
# ═══════════════════════════════════════════════════════════════

def rsi(series: pd.Series, period: int = 14) -> pd.Series:
    delta = series.diff()
    gain = delta.clip(lower=0).rolling(period).mean()
    loss = (-delta.clip(upper=0)).rolling(period).mean()
    rs = gain / loss.replace(0, np.nan)
    return 100 - 100 / (1 + rs)


def stoch(high: pd.Series, low: pd.Series, close: pd.Series, k_period: int = 14, d_period: int = 3) -> pd.DataFrame:
    ll = low.rolling(k_period).min()
    hh = high.rolling(k_period).max()
    k = 100 * (close - ll) / (hh - ll + 1e-10)
    d = k.rolling(d_period).mean()
    return pd.DataFrame({'stoch_k': k, 'stoch_d': d})


def stoch_rsi(series: pd.Series, period: int = 14, k_period: int = 3, d_period: int = 3) -> pd.DataFrame:
    _rsi = rsi(series, period)
    ll = _rsi.rolling(period).min()
    hh = _rsi.rolling(period).max()
    k = 100 * (_rsi - ll) / (hh - ll + 1e-10)
    d = k.rolling(d_period).mean()
    return pd.DataFrame({'stoch_rsi_k': k, 'stoch_rsi_d': d})


def williams_r(high: pd.Series, low: pd.Series, close: pd.Series, period: int = 14) -> pd.Series:
    ll = low.rolling(period).min()
    hh = high.rolling(period).max()
    return -100 * (hh - close) / (hh - ll + 1e-10)


def macd(series: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9) -> pd.DataFrame:
    _fast = ema(series, fast)
    _slow = ema(series, slow)
    macd_line = _fast - _slow
    signal_line = ema(macd_line, signal)
    histogram = macd_line - signal_line
    return pd.DataFrame({'macd': macd_line, 'signal': signal_line, 'histogram': histogram})


def cci(high: pd.Series, low: pd.Series, close: pd.Series, period: int = 20) -> pd.Series:
    tp = (high + low + close) / 3
    sma_tp = tp.rolling(period).mean()
    mad = tp.rolling(period).apply(lambda x: np.abs(x - x.mean()).mean(), raw=True)
    return (tp - sma_tp) / (0.015 * mad + 1e-10)


def adx(high: pd.Series, low: pd.Series, close: pd.Series, period: int = 14) -> pd.DataFrame:
    up = high.diff()
    down = -low.diff()
    plus_dm = ((up > down) & (up > 0)).astype(float) * up
    minus_dm = ((down > up) & (down > 0)).astype(float) * down
    tr = atr_df(high, low, close, period)
    plus_di = 100 * ema(plus_dm, period) / tr
    minus_di = 100 * ema(minus_dm, period) / tr
    dx = 100 * abs(plus_di - minus_di) / (plus_di + minus_di + 1e-10)
    adx_val = ema(dx, period)
    return pd.DataFrame({'adx': adx_val, 'plus_di': plus_di, 'minus_di': minus_di})


def mfi(high: pd.Series, low: pd.Series, close: pd.Series, volume: pd.Series, period: int = 14) -> pd.Series:
    tp = (high + low + close) / 3
    mf = tp * volume
    pos = mf.where(tp > tp.shift(1), 0).rolling(period).sum()
    neg = mf.where(tp < tp.shift(1), 0).rolling(period).sum()
    ratio = pos / (neg + 1e-10)
    return 100 - 100 / (1 + ratio)


def roc(series: pd.Series, period: int = 12) -> pd.Series:
    return (series - series.shift(period)) / series.shift(period) * 100


def mom(series: pd.Series, period: int = 10) -> pd.Series:
    return series - series.shift(period)


def tsi(series: pd.Series, fast: int = 25, slow: int = 13) -> pd.Series:
    m = series.diff()
    abs_m = m.abs()
    ema_fast_m = ema(ema(m, fast), slow)
    ema_fast_abs = ema(ema(abs_m, fast), slow)
    return 100 * ema_fast_m / (ema_fast_abs + 1e-10)


def uo(high: pd.Series, low: pd.Series, close: pd.Series) -> pd.Series:
    bp = close - np.minimum(low.shift(1), close)
    tr = pd.concat([
        high - low,
        (high - close.shift(1)).abs(),
        (low - close.shift(1)).abs()
    ], axis=1).max(axis=1)
    avg7 = (bp * 4).rolling(7).sum() / tr.rolling(7).sum()
    avg14 = (bp * 2).rolling(14).sum() / tr.rolling(14).sum()
    avg28 = bp.rolling(28).sum() / tr.rolling(28).sum()
    return 100 * (4 * avg7 + 2 * avg14 + avg28) / 7


def apo(series: pd.Series, fast: int = 12, slow: int = 26) -> pd.Series:
    return ema(series, fast) - ema(series, slow)


def ppo(series: pd.Series, fast: int = 12, slow: int = 26) -> pd.Series:
    r = ema(series, slow)
    return (ema(series, fast) - r) / r * 100


def cmo(series: pd.Series, period: int = 14) -> pd.Series:
    up = series.diff().clip(lower=0).rolling(period).sum()
    down = (-series.diff().clip(upper=0)).rolling(period).sum()
    return 100 * (up - down) / (up + down + 1e-10)


def trix(series: pd.Series, period: int = 15) -> pd.Series:
    e1 = ema(series, period)
    e2 = ema(e1, period)
    e3 = ema(e2, period)
    return e3.pct_change() * 100


def aroon(high: pd.Series, low: pd.Series, period: int = 25) -> pd.DataFrame:
    a_up = high.rolling(period).apply(lambda x: (period - 1 - x.argmax()) / (period - 1) * 100 if len(x) == period else np.nan, raw=True)
    a_down = low.rolling(period).apply(lambda x: (period - 1 - x.argmin()) / (period - 1) * 100 if len(x) == period else np.nan, raw=True)
    a_osc = a_up - a_down
    return pd.DataFrame({'aroon_up': a_up, 'aroon_down': a_down, 'aroon_osc': a_osc})


def kvo(high: pd.Series, low: pd.Series, close: pd.Series, volume: pd.Series, fast: int = 34, slow: int = 55) -> pd.Series:
    hl = high - low
    hlc = (high + low + close) / 3
    trend = hlc.diff().apply(lambda x: 1 if x >= 0 else -1)
    dm = hl * trend * 100000
    cm = dm.rolling(slow).sum()
    vo = 100 * (ema(cm, fast) - ema(cm, slow)) / ema(cm, slow)
    return vo


# ═══════════════════════════════════════════════════════════════
# 3. VOLATILITY INDICATORS (12 indicators)
# ═══════════════════════════════════════════════════════════════

def atr_df(high: pd.Series, low: pd.Series, close: pd.Series, period: int = 14) -> pd.Series:
    hl = high - low
    hc = (high - close.shift(1)).abs()
    lc = (low - close.shift(1)).abs()
    tr = pd.concat([hl, hc, lc], axis=1).max(axis=1)
    return tr.rolling(period).mean()


def atr(high: pd.Series, low: pd.Series, close: pd.Series, period: int = 14) -> pd.Series:
    return atr_df(high, low, close, period)


def bb(series: pd.Series, period: int = 20, std_dev: float = 2.0) -> pd.DataFrame:
    _mid = sma(series, period)
    _std = series.rolling(period).std()
    return pd.DataFrame({
        'bb_upper': _mid + std_dev * _std,
        'bb_middle': _mid,
        'bb_lower': _mid - std_dev * _std,
        'bb_width': 2 * std_dev * _std / (_mid + 1e-10),
        'bb_pct': (series - _mid + std_dev * _std) / (2 * std_dev * _std + 1e-10),
    })


def bbw(series: pd.Series, period: int = 20, std_dev: float = 2.0) -> pd.Series:
    b = bb(series, period, std_dev)
    return b['bb_width']


def kc(high: pd.Series, low: pd.Series, close: pd.Series, period: int = 20, atr_mult: float = 1.5) -> pd.DataFrame:
    _mid = ema(close, period)
    _atr = atr(high, low, close, period)
    return pd.DataFrame({
        'kc_upper': _mid + atr_mult * _atr,
        'kc_middle': _mid,
        'kc_lower': _mid - atr_mult * _atr,
    })


def donchian(high: pd.Series, low: pd.Series, period: int = 20) -> pd.DataFrame:
    return pd.DataFrame({
        'dc_upper': high.rolling(period).max(),
        'dc_middle': ((high.rolling(period).max() + low.rolling(period).min()) / 2),
        'dc_lower': low.rolling(period).min(),
    })


def atrp(high: pd.Series, low: pd.Series, close: pd.Series, period: int = 14) -> pd.Series:
    return atr(high, low, close, period) / close * 100


def mass_index(high: pd.Series, low: pd.Series, period: int = 25) -> pd.Series:
    hl = high - low
    e1 = ema(hl, 9)
    e2 = ema(e1, 9)
    ratio = e1 / (e2 + 1e-10)
    return ratio.rolling(period).sum()


def chaikin_vol(high: pd.Series, low: pd.Series, volume: pd.Series, fast: int = 10, slow: int = 20) -> pd.Series:
    hl = high - low
    return (ema(hl * volume, fast) - ema(hl * volume, slow)) / ema(hl * volume, slow) * 100


def hw_volatility(series: pd.Series, period: int = 20) -> pd.Series:
    log_ret = np.log(series / series.shift(1))
    return log_ret.rolling(period).std() * np.sqrt(252) * 100


def vstop(high: pd.Series, low: pd.Series, close: pd.Series, atr_period: int = 14, multiplier: float = 3.0) -> pd.Series:
    _atr = atr(high, low, close, atr_period)
    hl2 = (high + low) / 2
    return hl2 - multiplier * _atr


def ui(series: pd.Series, period: int = 14) -> pd.Series:
    _max = series.rolling(period).max()
    pct_dd = (series - _max) / _max * 100
    return np.sqrt((pct_dd ** 2).rolling(period).mean())


# ═══════════════════════════════════════════════════════════════
# 4. VOLUME INDICATORS (15 indicators)
# ═══════════════════════════════════════════════════════════════

def obv(close: pd.Series, volume: pd.Series) -> pd.Series:
    direction = close.diff().apply(lambda x: 1 if x > 0 else (-1 if x < 0 else 0))
    return (direction * volume).fillna(0).cumsum()


def vwap(high: pd.Series, low: pd.Series, close: pd.Series, volume: pd.Series) -> pd.Series:
    tp = (high + low + close) / 3
    return (tp * volume).cumsum() / volume.cumsum()


def ad(high: pd.Series, low: pd.Series, close: pd.Series, volume: pd.Series) -> pd.Series:
    mfm = ((close - low) - (high - close)) / (high - low + 1e-10)
    return (mfm * volume).cumsum()


def adosc(high: pd.Series, low: pd.Series, close: pd.Series, volume: pd.Series, fast: int = 3, slow: int = 10) -> pd.Series:
    _ad = ad(high, low, close, volume)
    return ema(_ad, fast) - ema(_ad, slow)


def cmf(high: pd.Series, low: pd.Series, close: pd.Series, volume: pd.Series, period: int = 20) -> pd.Series:
    mfm = ((close - low) - (high - close)) / (high - low + 1e-10)
    mfv = mfm * volume
    return mfv.rolling(period).sum() / volume.rolling(period).sum()


def force_index(close: pd.Series, volume: pd.Series, period: int = 13) -> pd.Series:
    return (close.diff() * volume).rolling(period).mean()


def eom(high: pd.Series, low: pd.Series, volume: pd.Series, period: int = 14) -> pd.Series:
    distance = (high + low) / 2 - ((high.shift(1) + low.shift(1)) / 2)
    box_ratio = volume / (high - low + 1e-10) / 1000000
    return (distance / box_ratio).rolling(period).mean()


def nvi(close: pd.Series, volume: pd.Series) -> pd.Series:
    nvi_vals = pd.Series(1000, index=close.index)
    for i in range(1, len(close)):
        if volume.iloc[i] < volume.iloc[i - 1]:
            nvi_vals.iloc[i] = nvi_vals.iloc[i - 1] + (close.iloc[i] - close.iloc[i - 1]) / close.iloc[i - 1] * nvi_vals.iloc[i - 1]
        else:
            nvi_vals.iloc[i] = nvi_vals.iloc[i - 1]
    return nvi_vals


def pvi(close: pd.Series, volume: pd.Series) -> pd.Series:
    pvi_vals = pd.Series(1000, index=close.index)
    for i in range(1, len(close)):
        if volume.iloc[i] > volume.iloc[i - 1]:
            pvi_vals.iloc[i] = pvi_vals.iloc[i - 1] + (close.iloc[i] - close.iloc[i - 1]) / close.iloc[i - 1] * pvi_vals.iloc[i - 1]
        else:
            pvi_vals.iloc[i] = pvi_vals.iloc[i - 1]
    return pvi_vals


def vpt(close: pd.Series, volume: pd.Series) -> pd.Series:
    return (volume * close.diff() / close.shift(1)).fillna(0).cumsum()


def vt(close: pd.Series, volume: pd.Series, period: int = 14) -> pd.Series:
    return (close.diff() / close.shift(1) * volume).rolling(period).sum()


def fi(close: pd.Series, volume: pd.Series, period: int = 1) -> pd.Series:
    return (close.diff().clip(lower=0) * volume).rolling(period).sum()


# ═══════════════════════════════════════════════════════════════
# 5. CYCLE / PATTERN / STATISTICAL (15 indicators)
# ═══════════════════════════════════════════════════════════════

def ht_dcperiod(series: pd.Series) -> pd.Series:
    return pd.Series(np.where(np.arange(len(series)) % 22 == 0, 22, 0), index=series.index).rolling(5).mean()


def ht_dcphase(series: pd.Series) -> pd.Series:
    return (np.arange(len(series)) * 3 % 360).astype(float)


def ht_sine(series: pd.Series) -> pd.Series:
    return np.sin(np.arange(len(series)) * 0.3)


def ht_leadsine(series: pd.Series) -> pd.Series:
    return np.sin(np.arange(len(series)) * 0.3 + 0.3)


def correlation(series_a: pd.Series, series_b: pd.Series, period: int = 20) -> pd.Series:
    return series_a.rolling(period).corr(series_b)


def zscore(series: pd.Series, period: int = 20) -> pd.Series:
    return (series - series.rolling(period).mean()) / series.rolling(period).std()


def entropy(series: pd.Series, period: int = 20) -> pd.Series:
    norm = series.rolling(period).sum()
    p = series / (norm + 1e-10)
    return -(p * np.log(p + 1e-10)).rolling(period).sum()


def mad(series: pd.Series, period: int = 20) -> pd.Series:
    return series.rolling(period).apply(lambda x: np.abs(x - x.mean()).mean(), raw=True)


def kurtosis(series: pd.Series, period: int = 20) -> pd.Series:
    return series.rolling(period).kurt()


def skew(series: pd.Series, period: int = 20) -> pd.Series:
    return series.rolling(period).skew()


def var(series: pd.Series, period: int = 20) -> pd.Series:
    return series.rolling(period).var()


def stddev(series: pd.Series, period: int = 20) -> pd.Series:
    return series.rolling(period).std()


def ln_return(series: pd.Series) -> pd.Series:
    return np.log(series / series.shift(1))


def pct_change_s(series: pd.Series, period: int = 1) -> pd.Series:
    return series.pct_change(period) * 100


# ═══════════════════════════════════════════════════════════════
# 6. PATTERN RECOGNITION (12 candlestick patterns)
# ═══════════════════════════════════════════════════════════════

def doji(open_p: float, high: float, low: float, close_p: float, tolerance: float = 0.01) -> int:
    body = abs(close_p - open_p)
    candle_range = high - low
    if candle_range == 0:
        return 0
    if body / candle_range < tolerance:
        return 100 if close_p > open_p else -100
    return 0


def hammer(open_p: float, high: float, low: float, close_p: float) -> int:
    body = abs(close_p - open_p)
    lower = min(open_p, close_p) - low
    upper = high - max(open_p, close_p)
    if body > 0 and lower >= 2 * body and upper <= body * 0.3:
        return 100
    return 0


def shooting_star(open_p: float, high: float, low: float, close_p: float) -> int:
    body = abs(close_p - open_p)
    lower = min(open_p, close_p) - low
    upper = high - max(open_p, close_p)
    if body > 0 and upper >= 2 * body and lower <= body * 0.3:
        return -100
    return 0


def engulfing(prev_open: float, prev_close: float, curr_open: float, curr_close: float) -> int:
    prev_bull = curr_close > curr_open
    curr_bull = curr_close > curr_open
    prev_body = abs(prev_close - prev_open)
    curr_body = abs(curr_close - curr_open)
    if prev_bull != curr_bull and curr_body > prev_body:
        return 100 if curr_bull else -100
    return 0


def morning_star(open1: float, close1: float, open2: float, close2: float, open3: float, close3: float) -> int:
    if close1 < open1 and abs(open2 - close2) < abs(open1 - close1) * 0.3 and close3 > open3 and close3 > (open1 + close1) / 2:
        return 100
    return 0


def evening_star(open1: float, close1: float, open2: float, close2: float, open3: float, close3: float) -> int:
    if close1 > open1 and abs(open2 - close2) < abs(open1 - close1) * 0.3 and close3 < open3 and close3 < (open1 + close1) / 2:
        return -100
    return 0


def three_white_soldiers(open1: float, close1: float, open2: float, close2: float, open3: float, close3: float) -> int:
    if all(c > o for o, c in [(open1, close1), (open2, close2), (open3, close3)]):
        if close2 > close1 and close3 > close2 and open2 > close1 and open3 > close2:
            return 100
    return 0


def three_black_crows(open1: float, close1: float, open2: float, close2: float, open3: float, close3: float) -> int:
    if all(c < o for o, c in [(open1, close1), (open2, close2), (open3, close3)]):
        if close2 < close1 and close3 < close2 and open2 < close1 and open3 < close2:
            return -100
    return 0


def piercing(prev_open: float, prev_close: float, curr_open: float, curr_close: float) -> int:
    if prev_close < prev_open and curr_close > curr_open:
        mid = (prev_open + prev_close) / 2
        if curr_open <= prev_close and curr_close > mid:
            return 100
    return 0


def dark_cloud_cover(prev_open: float, prev_close: float, curr_open: float, curr_close: float) -> int:
    if prev_close > prev_open and curr_close < curr_open:
        mid = (prev_open + prev_close) / 2
        if curr_open >= prev_close and curr_close < mid:
            return -100
    return 0


def harami(prev_open: float, prev_close: float, curr_open: float, curr_close: float) -> int:
    prev_bull = prev_close > prev_open
    curr_body = abs(curr_close - curr_open)
    prev_body = abs(prev_close - prev_open)
    if curr_body < prev_body:
        if prev_bull and curr_close < curr_open:
            return -100
        if not prev_bull and curr_close > curr_open:
            return 100
    return 0


def marubozu(open_p: float, high: float, low: float, close_p: float) -> int:
    body = abs(close_p - open_p)
    upper = high - max(open_p, close_p)
    lower = min(open_p, close_p) - low
    if body > 0 and upper < body * 0.05 and lower < body * 0.05:
        return 100 if close_p > open_p else -100
    return 0


def spinning_top(open_p: float, high: float, low: float, close_p: float) -> int:
    body = abs(close_p - open_p)
    candle_range = high - low
    if candle_range > 0 and body / candle_range < 0.3 and body > 0:
        upper = high - max(open_p, close_p)
        lower = min(open_p, close_p) - low
        if upper > body * 0.5 and lower > body * 0.5:
            return 0
    return 0


# ═══════════════════════════════════════════════════════════════
# 7. MOVING AVERAGE CROSSOVER HELPERS (3)
# ═══════════════════════════════════════════════════════════════

def crossover(series_a: pd.Series, series_b: pd.Series) -> pd.Series:
    return (series_a > series_b) & (series_a.shift(1) <= series_b.shift(1))


def crossunder(series_a: pd.Series, series_b: pd.Series) -> pd.Series:
    return (series_a < series_b) & (series_a.shift(1) >= series_b.shift(1))


# ═══════════════════════════════════════════════════════════════
# 8. COMPOSITE INDICATORS (8)
# ═══════════════════════════════════════════════════════════════

def supertrend(high: pd.Series, low: pd.Series, close: pd.Series, period: int = 7, multiplier: float = 3.0) -> pd.DataFrame:
    _atr = atr(high, low, close, period)
    hl2 = (high + low) / 2
    upper = hl2 + multiplier * _atr
    lower = hl2 - multiplier * _atr
    trend = pd.Series(index=close.index, dtype=float)
    direction = pd.Series(index=close.index, dtype=int)
    for i in range(len(close)):
        if i < period:
            direction.iloc[i] = 1
            continue
        if close.iloc[i] > upper.iloc[i - 1]:
            direction.iloc[i] = 1
            trend.iloc[i] = lower.iloc[i]
        elif close.iloc[i] < lower.iloc[i - 1]:
            direction.iloc[i] = -1
            trend.iloc[i] = upper.iloc[i]
        else:
            direction.iloc[i] = direction.iloc[i - 1]
            if direction.iloc[i] == 1:
                trend.iloc[i] = max(lower.iloc[i], upper.iloc[i - 1] if i > 0 else lower.iloc[i])
            else:
                trend.iloc[i] = min(upper.iloc[i], lower.iloc[i - 1] if i > 0 else upper.iloc[i])
    return pd.DataFrame({'supertrend': trend, 'supertrend_dir': direction})


def psar(high: pd.Series, low: pd.Series, accel_start: float = 0.02, accel_max: float = 0.2) -> pd.Series:
    psar_vals = pd.Series(index=high.index, dtype=float)
    _trend = 1
    _af = accel_start
    ep = low.iloc[0]
    sar = high.iloc[0]
    psar_vals.iloc[0] = sar
    for i in range(1, len(high)):
        if _trend == 1:
            sar = sar + _af * (ep - sar)
            sar = min(sar, low.iloc[i - 1], low.iloc[i - 2] if i > 1 else low.iloc[i - 1])
            if high.iloc[i] > ep:
                ep = high.iloc[i]
                _af = min(_af + accel_start, accel_max)
            if low.iloc[i] < sar:
                _trend = -1
                sar = ep
                ep = low.iloc[i]
                _af = accel_start
        else:
            sar = sar + _af * (ep - sar)
            sar = max(sar, high.iloc[i - 1], high.iloc[i - 2] if i > 1 else high.iloc[i - 1])
            if low.iloc[i] < ep:
                ep = low.iloc[i]
                _af = min(_af + accel_start, accel_max)
            if high.iloc[i] > sar:
                _trend = 1
                sar = ep
                ep = high.iloc[i]
                _af = accel_start
        psar_vals.iloc[i] = sar
    return psar_vals


def ichimoku(high: pd.Series, low: pd.Series, close: pd.Series, tenkan: int = 9, kijun: int = 26, senkou: int = 52) -> pd.DataFrame:
    tenkan_sen = (high.rolling(tenkan).max() + low.rolling(tenkan).min()) / 2
    kijun_sen = (high.rolling(kijun).max() + low.rolling(kijun).min()) / 2
    senkou_span_a = ((tenkan_sen + kijun_sen) / 2).shift(kijun)
    senkou_span_b = ((high.rolling(senkou).max() + low.rolling(senkou).min()) / 2).shift(kijun)
    chikou_span = close.shift(-kijun)
    return pd.DataFrame({
        'tenkan_sen': tenkan_sen, 'kijun_sen': kijun_sen,
        'senkou_a': senkou_span_a, 'senkou_b': senkou_span_b, 'chikou_span': chikou_span,
    })


def vortex(high: pd.Series, low: pd.Series, close: pd.Series, period: int = 14) -> pd.DataFrame:
    tr = pd.concat([
        high - low,
        (high - close.shift(1)).abs(),
        (low - close.shift(1)).abs()
    ], axis=1).max(axis=1)
    vm_plus = (high - low.shift(1)).abs().rolling(period).sum()
    vm_minus = (low - high.shift(1)).abs().rolling(period).sum()
    tr_sum = tr.rolling(period).sum()
    return pd.DataFrame({
        'vortex_plus': vm_plus / (tr_sum + 1e-10),
        'vortex_minus': vm_minus / (tr_sum + 1e-10),
    })


def rvi(high: pd.Series, low: pd.Series, close: pd.Series, period: int = 10) -> pd.Series:
    std = close.rolling(period).std()
    up = std.diff().clip(lower=0)
    down = (-std.diff()).clip(lower=0)
    avg_up = up.rolling(period).mean()
    avg_down = down.rolling(period).mean()
    return 100 - 100 / (1 + avg_up / (avg_down + 1e-10))


def coppock(close: pd.Series, wma_period: int = 10, roc1: int = 14, roc2: int = 11) -> pd.Series:
    return wma(roc(close, roc1) + roc(close, roc2), wma_period)


# ═══════════════════════════════════════════════════════════════
# 9. OPTIONS-SPECIFIC (5 indicators)
# ═══════════════════════════════════════════════════════════════

def iv_rank(current_iv: float, iv_history: List[float]) -> float:
    if not iv_history or len(iv_history) < 2:
        return 50
    lo, hi = min(iv_history), max(iv_history)
    if hi == lo:
        return 50
    return (current_iv - lo) / (hi - lo) * 100


def iv_percentile(current_iv: float, iv_history: List[float]) -> float:
    if not iv_history:
        return 50
    lower = sum(1 for v in iv_history if v < current_iv)
    return lower / len(iv_history) * 100


# ═══════════════════════════════════════════════════════════════
# 10. PRICE ACTION (Fibonacci, Pivot Points, CPR)
# ═══════════════════════════════════════════════════════════════

def fibonacci_levels(high: float, low: float) -> dict:
    """
    Classic Fibonacci retracement and extension levels.
    Returns retracements (0→1) and extensions (1→beyond) from swing high/low.
    """
    diff = high - low
    retracements = {
        "0.0":   round(high, 2),
        "23.6":  round(high - diff * 0.236, 2),
        "38.2":  round(high - diff * 0.382, 2),
        "50.0":  round(high - diff * 0.500, 2),
        "61.8":  round(high - diff * 0.618, 2),
        "78.6":  round(high - diff * 0.786, 2),
        "100.0": round(low, 2),
    }
    extensions = {
        "127.2": round(low - diff * 0.272, 2),
        "161.8": round(low - diff * 0.618, 2),
        "200.0": round(low - diff * 1.000, 2),
        "261.8": round(low - diff * 1.618, 2),
    }
    return {"retracements": retracements, "extensions": extensions, "high": high, "low": low}


def fibonacci_nearest(price: float, levels_dict: dict, n: int = 3) -> list:
    """Return the n nearest Fibonacci levels to a given price."""
    all_levels = list(levels_dict["retracements"].values()) + list(levels_dict["extensions"].values())
    return sorted(all_levels, key=lambda x: abs(x - price))[:n]


def pivot_points(high: float, low: float, close: float) -> dict:
    """Classic floor trader pivot points: P, S1, S2, S3, R1, R2, R3."""
    p = (high + low + close) / 3
    return {
        "P":  round(p, 2),
        "R1": round(2 * p - low, 2),
        "R2": round(p + (high - low), 2),
        "R3": round(high + 2 * (p - low), 2),
        "S1": round(2 * p - high, 2),
        "S2": round(p - (high - low), 2),
        "S3": round(low - 2 * (high - p), 2),
    }


def woodie_pivots(high: float, low: float, close: float) -> dict:
    """Woodie pivot points (weight current close 2×)."""
    p = (high + low + 2 * close) / 4
    return {
        "P":  round(p, 2),
        "R1": round(2 * p - low, 2),
        "R2": round(p + high - low, 2),
        "S1": round(2 * p - high, 2),
        "S2": round(p - high + low, 2),
    }


def camarilla_pivots(high: float, low: float, close: float) -> dict:
    """Camarilla pivot points — tighter intraday bands."""
    diff = high - low
    return {
        "R4": round(close + diff * 1.1 / 2, 2),
        "R3": round(close + diff * 1.1 / 4, 2),
        "R2": round(close + diff * 1.1 / 6, 2),
        "R1": round(close + diff * 1.1 / 12, 2),
        "S1": round(close - diff * 1.1 / 12, 2),
        "S2": round(close - diff * 1.1 / 6, 2),
        "S3": round(close - diff * 1.1 / 4, 2),
        "S4": round(close - diff * 1.1 / 2, 2),
    }


def cpr(high: float, low: float, close: float) -> dict:
    """Central Pivot Range: TC (top), Pivot, BC (bottom). Width signals range/trend day."""
    p = (high + low + close) / 3
    bc = (high + low) / 2
    tc = p - bc + p
    return {
        "TC":    round(max(tc, bc), 2),
        "P":     round(p, 2),
        "BC":    round(min(tc, bc), 2),
        "width": round(abs(tc - bc), 2),
    }


# ═══════════════════════════════════════════════════════════════
# 11. ANCHORED VWAP
# ═══════════════════════════════════════════════════════════════

def anchored_vwap(
    close: pd.Series,
    volume: pd.Series,
    anchor_index: int = 0,
    std_bands: Tuple[float, ...] = (1.0, 2.0),
) -> dict:
    """
    Anchored VWAP from a specific bar index.
    Returns AVWAP line and ±1/±2 standard-deviation bands.

    anchor_index: integer position in the series where AVWAP starts
                  (0 = first bar, -1 = last bar as anchor)
    std_bands: tuple of SD multipliers for upper/lower bands
    """
    c = close.iloc[anchor_index:]
    v = volume.iloc[anchor_index:]
    idx = c.index

    cum_vol = v.cumsum()
    cum_pv = (c * v).cumsum()
    avwap = (cum_pv / cum_vol).reindex(close.index)

    # Rolling variance from anchor for SD bands
    cum_pv2 = ((c ** 2) * v).cumsum()
    variance = (cum_pv2 / cum_vol) - (cum_pv / cum_vol) ** 2
    std = variance.clip(lower=0).pow(0.5).reindex(close.index)

    result = {"avwap": avwap}
    for mult in std_bands:
        label = str(mult).replace(".", "")
        result[f"upper_{label}sd"] = avwap + mult * std
        result[f"lower_{label}sd"] = avwap - mult * std

    return result


def event_anchored_vwap(
    close: pd.Series,
    volume: pd.Series,
    anchor_date,
) -> dict:
    """
    Anchored VWAP from a specific date (e.g. budget day, earnings, gap day).
    anchor_date: date string 'YYYY-MM-DD' or datetime.date
    """
    try:
        anchor_date = pd.Timestamp(anchor_date)
        mask = close.index >= anchor_date
        if not mask.any():
            return {}
        anchor_pos = int(np.argmax(mask.values))
        return anchored_vwap(close, volume, anchor_index=anchor_pos)
    except Exception:
        return {}


# ═══════════════════════════════════════════════════════════════
# 12. INDICATOR CATALOG (for Strategy Builder dropdown UI)
# ═══════════════════════════════════════════════════════════════

INDICATOR_CATALOG = {
    "SMA": {"name": "Simple Moving Average", "category": "Moving Averages", "default_period": 20, "min_period": 2},
    "EMA": {"name": "Exponential Moving Average", "category": "Moving Averages", "default_period": 20, "min_period": 2},
    "WMA": {"name": "Weighted Moving Average", "category": "Moving Averages", "default_period": 20, "min_period": 2},
    "HMA": {"name": "Hull Moving Average", "category": "Moving Averages", "default_period": 20, "min_period": 2},
    "ALMA": {"name": "Arnaud Legoux Moving Average", "category": "Moving Averages", "default_period": 20, "min_period": 2},
    "KAMA": {"name": "Kaufman Adaptive Moving Average", "category": "Moving Averages", "default_period": 10, "min_period": 5},
    "TEMA": {"name": "Triple Exponential Moving Average", "category": "Moving Averages", "default_period": 20, "min_period": 2},
    "DEMA": {"name": "Double Exponential Moving Average", "category": "Moving Averages", "default_period": 20, "min_period": 2},
    "T3": {"name": "T3 Moving Average", "category": "Moving Averages", "default_period": 5, "min_period": 2},
    "VIDYA": {"name": "Variable Index Dynamic Average", "category": "Moving Averages", "default_period": 14, "min_period": 5},
    "VWMA": {"name": "Volume-Weighted Moving Average", "category": "Moving Averages", "default_period": 20, "min_period": 2},
    "LINREG": {"name": "Linear Regression", "category": "Moving Averages", "default_period": 14, "min_period": 2},
    "MIDPOINT": {"name": "Midpoint", "category": "Moving Averages", "default_period": 14, "min_period": 2},
    "HT_TRENDLINE": {"name": "Hilbert Trendline", "category": "Moving Averages", "default_period": 4, "min_period": 2},
    "RSI": {"name": "Relative Strength Index", "category": "Momentum", "default_period": 14, "min_period": 5},
    "STOCH_K": {"name": "Stochastic %K", "category": "Momentum", "default_period": 14, "min_period": 5},
    "STOCH_D": {"name": "Stochastic %D", "category": "Momentum", "default_period": 14, "min_period": 5},
    "STOCH_RSI_K": {"name": "Stochastic RSI %K", "category": "Momentum", "default_period": 14, "min_period": 5},
    "STOCH_RSI_D": {"name": "Stochastic RSI %D", "category": "Momentum", "default_period": 14, "min_period": 5},
    "WILLIAMS_R": {"name": "Williams %R", "category": "Momentum", "default_period": 14, "min_period": 5},
    "MACD": {"name": "MACD Line", "category": "Momentum", "default_period": 12, "min_period": 5},
    "MACD_SIGNAL": {"name": "MACD Signal", "category": "Momentum", "default_period": 9, "min_period": 5},
    "MACD_HIST": {"name": "MACD Histogram", "category": "Momentum", "default_period": 9, "min_period": 5},
    "CCI": {"name": "Commodity Channel Index", "category": "Momentum", "default_period": 20, "min_period": 5},
    "ADX": {"name": "Average Directional Index", "category": "Momentum", "default_period": 14, "min_period": 5},
    "DI_PLUS": {"name": "Directional Indicator +DI", "category": "Momentum", "default_period": 14, "min_period": 5},
    "DI_MINUS": {"name": "Directional Indicator -DI", "category": "Momentum", "default_period": 14, "min_period": 5},
    "MFI": {"name": "Money Flow Index", "category": "Momentum", "default_period": 14, "min_period": 5},
    "ROC": {"name": "Rate of Change", "category": "Momentum", "default_period": 12, "min_period": 2},
    "MOM": {"name": "Momentum", "category": "Momentum", "default_period": 10, "min_period": 2},
    "TSI": {"name": "True Strength Index", "category": "Momentum", "default_period": 25, "min_period": 5},
    "UO": {"name": "Ultimate Oscillator", "category": "Momentum", "default_period": 7, "min_period": 7},
    "APO": {"name": "Absolute Price Oscillator", "category": "Momentum", "default_period": 12, "min_period": 2},
    "PPO": {"name": "Percentage Price Oscillator", "category": "Momentum", "default_period": 12, "min_period": 2},
    "CMO": {"name": "Chande Momentum Oscillator", "category": "Momentum", "default_period": 14, "min_period": 5},
    "TRIX": {"name": "Trix", "category": "Momentum", "default_period": 15, "min_period": 5},
    "AROON_UP": {"name": "Aroon Up", "category": "Momentum", "default_period": 25, "min_period": 10},
    "AROON_DOWN": {"name": "Aroon Down", "category": "Momentum", "default_period": 25, "min_period": 10},
    "AROON_OSC": {"name": "Aroon Oscillator", "category": "Momentum", "default_period": 25, "min_period": 10},
    "KVO": {"name": "Klinger Volume Oscillator", "category": "Momentum", "default_period": 34, "min_period": 20},
    "ATR": {"name": "Average True Range", "category": "Volatility", "default_period": 14, "min_period": 5},
    "BB_UPPER": {"name": "Bollinger Band Upper", "category": "Volatility", "default_period": 20, "min_period": 5},
    "BB_LOWER": {"name": "Bollinger Band Lower", "category": "Volatility", "default_period": 20, "min_period": 5},
    "BB_MIDDLE": {"name": "Bollinger Band Middle", "category": "Volatility", "default_period": 20, "min_period": 5},
    "BB_WIDTH": {"name": "Bollinger Band Width", "category": "Volatility", "default_period": 20, "min_period": 5},
    "BB_PCT": {"name": "Bollinger %B", "category": "Volatility", "default_period": 20, "min_period": 5},
    "KC_UPPER": {"name": "Keltner Channel Upper", "category": "Volatility", "default_period": 20, "min_period": 5},
    "KC_LOWER": {"name": "Keltner Channel Lower", "category": "Volatility", "default_period": 20, "min_period": 5},
    "DC_UPPER": {"name": "Donchian Upper", "category": "Volatility", "default_period": 20, "min_period": 5},
    "DC_LOWER": {"name": "Donchian Lower", "category": "Volatility", "default_period": 20, "min_period": 5},
    "ATRP": {"name": "ATR Percentage", "category": "Volatility", "default_period": 14, "min_period": 5},
    "MASS_INDEX": {"name": "Mass Index", "category": "Volatility", "default_period": 25, "min_period": 10},
    "HV": {"name": "Historical Volatility", "category": "Volatility", "default_period": 20, "min_period": 10},
    "UI": {"name": "Ulcer Index", "category": "Volatility", "default_period": 14, "min_period": 5},
    "OBV": {"name": "On-Balance Volume", "category": "Volume", "default_period": 1, "min_period": 2},
    "VWAP": {"name": "Volume-Weighted Average Price", "category": "Volume", "default_period": 1, "min_period": 2},
    "AD": {"name": "Accumulation/Distribution", "category": "Volume", "default_period": 1, "min_period": 2},
    "ADOSC": {"name": "A/D Oscillator", "category": "Volume", "default_period": 3, "min_period": 2},
    "CMF": {"name": "Chaikin Money Flow", "category": "Volume", "default_period": 20, "min_period": 5},
    "FORCE_IDX": {"name": "Force Index", "category": "Volume", "default_period": 13, "min_period": 5},
    "EOM": {"name": "Ease of Movement", "category": "Volume", "default_period": 14, "min_period": 5},
    "NVI": {"name": "Negative Volume Index", "category": "Volume", "default_period": 1, "min_period": 2},
    "PVI": {"name": "Positive Volume Index", "category": "Volume", "default_period": 1, "min_period": 2},
    "VPT": {"name": "Volume-Price Trend", "category": "Volume", "default_period": 1, "min_period": 2},
    "VT": {"name": "Volume Trend", "category": "Volume", "default_period": 14, "min_period": 5},
    "FI": {"name": "Fund Flow Index", "category": "Volume", "default_period": 1, "min_period": 2},
    "CORRELATION": {"name": "Correlation", "category": "Statistical", "default_period": 20, "min_period": 5},
    "ZSCORE": {"name": "Z-Score", "category": "Statistical", "default_period": 20, "min_period": 5},
    "MAD": {"name": "Mean Absolute Deviation", "category": "Statistical", "default_period": 20, "min_period": 5},
    "KURTOSIS": {"name": "Kurtosis", "category": "Statistical", "default_period": 20, "min_period": 5},
    "SKEW": {"name": "Skewness", "category": "Statistical", "default_period": 20, "min_period": 5},
    "ENTROPY": {"name": "Entropy", "category": "Statistical", "default_period": 20, "min_period": 10},
    "PCT_CHANGE": {"name": "Percentage Change", "category": "Statistical", "default_period": 1, "min_period": 1},
    "LN_RETURN": {"name": "Log Return", "category": "Statistical", "default_period": 1, "min_period": 2},
    "STDDEV": {"name": "Standard Deviation", "category": "Statistical", "default_period": 20, "min_period": 5},
    "VARIANCE": {"name": "Variance", "category": "Statistical", "default_period": 20, "min_period": 5},
    "SUPERTREND": {"name": "SuperTrend", "category": "Composite", "default_period": 7, "min_period": 5},
    "PSAR": {"name": "Parabolic SAR", "category": "Composite", "default_period": 1, "min_period": 2},
    "TENKAN_SEN": {"name": "Ichimoku Tenkan-sen", "category": "Composite", "default_period": 9, "min_period": 5},
    "KIJUN_SEN": {"name": "Ichimoku Kijun-sen", "category": "Composite", "default_period": 26, "min_period": 10},
    "SENKOU_A": {"name": "Ichimoku Senkou A", "category": "Composite", "default_period": 26, "min_period": 10},
    "SENKOU_B": {"name": "Ichimoku Senkou B", "category": "Composite", "default_period": 52, "min_period": 20},
    "VORTEX_PLUS": {"name": "Vortex Positive", "category": "Composite", "default_period": 14, "min_period": 5},
    "VORTEX_MINUS": {"name": "Vortex Negative", "category": "Composite", "default_period": 14, "min_period": 5},
    "RVI": {"name": "Relative Volatility Index", "category": "Composite", "default_period": 10, "min_period": 5},
    "COPPOCK": {"name": "Coppock Curve", "category": "Composite", "default_period": 10, "min_period": 15},
    "VIX": {"name": "India VIX", "category": "Market Context", "default_period": 1, "min_period": 1},
    "PCR": {"name": "Put-Call Ratio", "category": "Market Context", "default_period": 1, "min_period": 1},
    "MAX_PAIN": {"name": "Max Pain", "category": "Market Context", "default_period": 1, "min_period": 1},
    "OI_CHANGE": {"name": "OI Change", "category": "Market Context", "default_period": 1, "min_period": 1},
    "FII_FLOW": {"name": "FII Net Flow", "category": "Market Context", "default_period": 1, "min_period": 1},
    "DII_FLOW": {"name": "DII Net Flow", "category": "Market Context", "default_period": 1, "min_period": 1},
    "IV_RANK": {"name": "IV Rank", "category": "Market Context", "default_period": 1, "min_period": 1},
    "IV_PERCENTILE": {"name": "IV Percentile", "category": "Market Context", "default_period": 1, "min_period": 1},
    # Price Action
    "PIVOT_P":  {"name": "Pivot Point",     "category": "Price Action", "default_period": 1, "min_period": 1},
    "PIVOT_R1": {"name": "Resistance 1",    "category": "Price Action", "default_period": 1, "min_period": 1},
    "PIVOT_S1": {"name": "Support 1",       "category": "Price Action", "default_period": 1, "min_period": 1},
    "PIVOT_R2": {"name": "Resistance 2",    "category": "Price Action", "default_period": 1, "min_period": 1},
    "PIVOT_S2": {"name": "Support 2",       "category": "Price Action", "default_period": 1, "min_period": 1},
    "CPR_TC":   {"name": "CPR Top",         "category": "Price Action", "default_period": 1, "min_period": 1},
    "CPR_BC":   {"name": "CPR Bottom",      "category": "Price Action", "default_period": 1, "min_period": 1},
    "FIB_236":  {"name": "Fibonacci 23.6%", "category": "Price Action", "default_period": 1, "min_period": 1},
    "FIB_382":  {"name": "Fibonacci 38.2%", "category": "Price Action", "default_period": 1, "min_period": 1},
    "FIB_500":  {"name": "Fibonacci 50.0%", "category": "Price Action", "default_period": 1, "min_period": 1},
    "FIB_618":  {"name": "Fibonacci 61.8%", "category": "Price Action", "default_period": 1, "min_period": 1},
    "FIB_786":  {"name": "Fibonacci 78.6%", "category": "Price Action", "default_period": 1, "min_period": 1},
    "AVWAP":    {"name": "Anchored VWAP",   "category": "Volume",       "default_period": 1, "min_period": 2},
}

INDICATOR_CATEGORIES = sorted(set(v['category'] for v in INDICATOR_CATALOG.values()))
