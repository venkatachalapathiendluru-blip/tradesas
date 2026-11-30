"""
Price-action signal engine (index level, causal, pure).

Method — what a discretionary price-action trader does, written down:

  1. CONTEXT  trade only in the direction of the bigger trend:
       daily trend  = previous close vs daily EMA20 (±0.2% dead band — the same
                      definition as the counter-trend guards), and
       15m structure = last two swing highs/lows (HH+HL / LH+LL).
     Counter-trend entries lost money in the 2026-10-02 loss audit (CE bought
     into the day high below the daily EMA20: 2W/13L).
  2. LEVELS   previous-day high/low/close, today's opening range, swing pivots.
  3. TRIGGER  a candle that proves the level held, never the level alone:
       PULLBACK      trend pullback to EMA20 / a level + pin bar or engulfing
       BREAK_RETEST  displacement close through a level, retest holds
       SWEEP         wick through a swing low/high (stop run), close back inside
       ORB           first strong 5m close beyond the 09:15–09:30 range
  4. RISK     stop beyond the structure that invalidates the idea (with an ATR
     buffer), T1 = 1R, T2 = 2R, rejected when the stop is noise-tight
     (< 0.8 ATR) or huge (> 3 ATR) or the next obstacle leaves < 1R of room.

Everything is computed from bars up to and including the one just closed —
no look-ahead (pivots use marketdata.services.swing_detector, which only
confirms a swing after ``lookback`` later bars).

All prices are INDEX points. Mapping a setup to an option contract (entry
zone, premium stop/targets) is the caller's job.

VALIDATION STATUS (2026-10-02): NOT VALIDATED — DO NOT TRADE THIS.
  Tested with marketdata.price_action_backtest on 334 sessions of 1-minute
  NIFTY / BANKNIFTY / SENSEX candles, bar by bar, entry at the next 1-minute
  open, stop-first on ties, against a control using the same trend filter and
  stop/target geometry at random timing.

  * Mar–Oct 2026 (142 sessions, mostly a steady decline): with strict
    alignment, PULLBACK shorts looked strong (+0.67R, 33 trades).
  * That configuration was then FROZEN and run on 192 untouched sessions
    (Jun 2025 – Mar 2026): 20 trades, -0.45R gross / -0.58R after costs, 30%
    reached the first target, versus +0.05R for random timing.
  * The first result came from picking the setup, direction and cut-off on the
    same data it was scored on, in one market regime. No setup, direction or
    filter was profitable in both samples after costs.

  Kept as a research tool: use the backtest harness (train / hold-out /
  control) before any price-action idea gets near live money.
"""
from __future__ import annotations

import datetime as _dt
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from marketdata.services.swing_detector import detect_swings

SESSION_OPEN = _dt.time(9, 15)


@dataclass(frozen=True)
class Bar:
    t: _dt.datetime          # bar START time (IST)
    o: float
    h: float
    l: float
    c: float


@dataclass
class PAConfig:
    # context
    require_daily_trend: bool = True
    # strict: the daily trend must be decisive (UP/DOWN, not FLAT) AND the 15m
    # structure must agree with it (not MIXED). Loss audit + backtest: flat-daily
    # and mixed-structure entries lost money against random timing in BOTH
    # halves of the history.
    strict_alignment: bool = False
    daily_band: float = 0.002          # dead band around the daily EMA20
    swing_lookback_5m: int = 3
    swing_lookback_15m: int = 2
    # risk geometry (multiples of 5-minute ATR)
    atr_len: int = 14
    min_risk_atr: float = 0.8
    max_risk_atr: float = 3.0
    stop_buffer_atr: float = 0.15
    t1_r: float = 1.0
    t2_r: float = 2.0
    require_room: bool = True          # next obstacle must leave >= 1R
    # trigger candles
    pin_wick_frac: float = 0.5
    pin_close_frac: float = 0.6
    engulf_min_body_atr: float = 0.4
    # pullback
    pullback_depth_atr: float = 0.8
    ema_len: int = 20
    # break & retest
    disp_range_atr: float = 1.0
    retest_window: int = 12
    # orb
    orb_body_frac: float = 0.55
    orb_min_range_atr: float = 0.8
    # session
    first_entry: _dt.time = _dt.time(9, 30)
    last_entry: _dt.time = _dt.time(14, 30)
    enabled: Tuple[str, ...] = ("PULLBACK", "BREAK_RETEST", "SWEEP", "ORB")
    directions: Tuple[str, ...] = ("CE", "PE")


@dataclass
class DayContext:
    daily_trend: str = "FLAT"          # UP | DOWN | FLAT
    pdh: Optional[float] = None
    pdl: Optional[float] = None
    pdc: Optional[float] = None
    day_open: Optional[float] = None
    orh: Optional[float] = None
    orl: Optional[float] = None


@dataclass
class Setup:
    setup: str
    direction: str                     # "CE" (long index) | "PE" (short index)
    entry: float                       # trigger bar close
    stop: float
    t1: float
    t2: float
    risk: float
    atr: float
    level: Optional[float]
    bar_time: _dt.datetime
    reason: str = ""
    meta: Dict = field(default_factory=dict)


# ── primitives ───────────────────────────────────────────────────────────────

def ema(values: Sequence[float], n: int) -> List[float]:
    if not values:
        return []
    k = 2.0 / (n + 1)
    out, e = [], values[0]
    for v in values:
        e = v * k + e * (1 - k)
        out.append(e)
    return out


def atr(bars: Sequence[Bar], n: int = 14) -> float:
    """Mean true range of the last ``n`` bars (0 when fewer than 2 bars)."""
    if len(bars) < 2:
        return 0.0
    trs = []
    for i in range(max(1, len(bars) - n), len(bars)):
        b, p = bars[i], bars[i - 1]
        trs.append(max(b.h - b.l, abs(b.h - p.c), abs(b.l - p.c)))
    return sum(trs) / len(trs) if trs else 0.0


def aggregate_bars(bars: Sequence[Bar], minutes: int, base_minutes: int = 5) -> List[Bar]:
    """Roll ``bars`` up to ``minutes`` buckets aligned to 09:15. Only COMPLETE
    buckets are returned, so the in-progress candle never leaks in."""
    need = minutes // base_minutes
    out: List[Bar] = []
    bucket: List[Bar] = []
    key = None
    for b in bars:
        off = (b.t.hour * 60 + b.t.minute) - (SESSION_OPEN.hour * 60 + SESSION_OPEN.minute)
        k = (b.t.date(), off // minutes)
        if k != key:
            bucket, key = [], k
        bucket.append(b)
        if len(bucket) == need:
            out.append(Bar(bucket[0].t, bucket[0].o, max(x.h for x in bucket),
                           min(x.l for x in bucket), bucket[-1].c))
    return out


def _collapse_plateaus(swings: List[Tuple[int, float]], lookback: int) -> List[Tuple[int, float]]:
    """A flat top/bottom is ONE swing: drop a pivot that repeats the previous
    pivot's exact price within ``lookback`` bars (detect_swings counts both)."""
    out: List[Tuple[int, float]] = []
    for i, p in swings:
        if out and p == out[-1][1] and i - out[-1][0] <= lookback:
            continue
        out.append((i, p))
    return out


def structure(bars: Sequence[Bar], lookback: int) -> str:
    """UP (HH+HL) / DOWN (LH+LL) / MIXED from the last two confirmed swings."""
    sh, sl = detect_swings([b.h for b in bars], [b.l for b in bars], lookback)
    sh, sl = _collapse_plateaus(sh, lookback), _collapse_plateaus(sl, lookback)
    if len(sh) < 2 or len(sl) < 2:
        return "MIXED"
    if sh[-1][1] > sh[-2][1] and sl[-1][1] > sl[-2][1]:
        return "UP"
    if sh[-1][1] < sh[-2][1] and sl[-1][1] < sl[-2][1]:
        return "DOWN"
    return "MIXED"


def daily_trend(prev_close: Optional[float], ema20: Optional[float], band: float = 0.002) -> str:
    if not prev_close or not ema20:
        return "FLAT"
    if prev_close > ema20 * (1 + band):
        return "UP"
    if prev_close < ema20 * (1 - band):
        return "DOWN"
    return "FLAT"


def htf_bias(daily: str, struct15: str, require_daily: bool = True, strict: bool = False) -> Optional[str]:
    """Direction we are allowed to trade, or None."""
    if strict:
        return daily if daily in ("UP", "DOWN") and struct15 == daily else None
    if daily in ("UP", "DOWN"):
        return daily if struct15 != ("DOWN" if daily == "UP" else "UP") else None
    if require_daily:
        # flat daily trend: only trade when the 15m structure is decisive
        return struct15 if struct15 in ("UP", "DOWN") else None
    return struct15 if struct15 in ("UP", "DOWN") else None


# ── candle patterns ──────────────────────────────────────────────────────────

def pin_bar(b: Bar, bullish: bool, cfg: PAConfig) -> bool:
    rng = b.h - b.l
    if rng <= 0:
        return False
    body = max(abs(b.c - b.o), 0.1 * rng)
    if bullish:
        wick = min(b.o, b.c) - b.l
        return wick >= cfg.pin_wick_frac * rng and wick >= 2 * body and b.c >= b.l + cfg.pin_close_frac * rng
    wick = b.h - max(b.o, b.c)
    return wick >= cfg.pin_wick_frac * rng and wick >= 2 * body and b.c <= b.h - cfg.pin_close_frac * rng


def engulfing(prev: Bar, b: Bar, bullish: bool, a: float, cfg: PAConfig) -> bool:
    body, pbody = abs(b.c - b.o), abs(prev.c - prev.o)
    if body < cfg.engulf_min_body_atr * a or body < pbody:
        return False
    if bullish:
        return prev.c < prev.o and b.c > b.o and b.o <= prev.c and b.c >= prev.o
    return prev.c > prev.o and b.c < b.o and b.o >= prev.c and b.c <= prev.o


# ── levels ───────────────────────────────────────────────────────────────────

def levels(bars: Sequence[Bar], ctx: DayContext, cfg: PAConfig) -> List[Tuple[float, str]]:
    """Key price levels known at the close of the last bar."""
    out: List[Tuple[float, str]] = []
    sh, sl = detect_swings([b.h for b in bars], [b.l for b in bars], cfg.swing_lookback_5m)
    out += [(p, "SWING_H") for _, p in sh[-6:]]
    out += [(p, "SWING_L") for _, p in sl[-6:]]
    for name, v in (("PDH", ctx.pdh), ("PDL", ctx.pdl), ("PDC", ctx.pdc),
                    ("ORH", ctx.orh), ("ORL", ctx.orl)):
        if v:
            out.append((v, name))
    return out


def _room_ok(entry: float, risk: float, long: bool, lv: List[Tuple[float, str]], cfg: PAConfig) -> bool:
    if not cfg.require_room:
        return True
    need = cfg.t1_r * risk
    for p, _ in lv:
        d = (p - entry) if long else (entry - p)
        if 0.1 * risk < d < need:     # an obstacle sits inside the first 1R
            return False
    return True


def _build(name: str, long: bool, bar: Bar, stop: float, a: float, level: Optional[float],
           lv: List[Tuple[float, str]], cfg: PAConfig, reason: str) -> Optional[Setup]:
    entry = bar.c
    risk = (entry - stop) if long else (stop - entry)
    if risk < cfg.min_risk_atr * a or risk > cfg.max_risk_atr * a:
        return None
    if not _room_ok(entry, risk, long, lv, cfg):
        return None
    sign = 1 if long else -1
    return Setup(name, "CE" if long else "PE", entry, stop,
                 entry + sign * cfg.t1_r * risk, entry + sign * cfg.t2_r * risk,
                 risk, a, level, bar.t, reason)


# ── setups ───────────────────────────────────────────────────────────────────

def _pullback(bars, i, a, e20, ctx, lv, bias, cfg) -> Optional[Setup]:
    b, long = bars[i], bias == "UP"
    prev = bars[i - 1]
    recent = bars[max(0, i - 12): i]
    if not recent:
        return None
    if long:
        depth = max(x.h for x in recent) - b.l
        near_ema = e20 - 0.75 * a <= b.l <= e20 + 0.25 * a
        near_lvl = any(k in ("SWING_L", "PDL", "PDC", "ORH", "ORL") and abs(b.l - p) <= 0.35 * a for p, k in lv)
        trig = pin_bar(b, True, cfg) or engulfing(prev, b, True, a, cfg)
        reclaimed = b.c > e20
        stop = min(x.l for x in bars[i - 2: i + 1]) - cfg.stop_buffer_atr * a
    else:
        depth = b.h - min(x.l for x in recent)
        near_ema = e20 - 0.25 * a <= b.h <= e20 + 0.75 * a
        near_lvl = any(k in ("SWING_H", "PDH", "PDC", "ORH", "ORL") and abs(b.h - p) <= 0.35 * a for p, k in lv)
        trig = pin_bar(b, False, cfg) or engulfing(prev, b, False, a, cfg)
        reclaimed = b.c < e20
        stop = max(x.h for x in bars[i - 2: i + 1]) + cfg.stop_buffer_atr * a
    if depth < cfg.pullback_depth_atr * a or not (near_ema or near_lvl) or not trig or not reclaimed:
        return None
    return _build("PULLBACK", long, b, stop, a, e20, lv, cfg, "trend pullback held + rejection candle")


def _break_retest(bars, i, a, ctx, lv, bias, cfg) -> Optional[Setup]:
    b, long = bars[i], bias == "UP"
    for k in range(2, cfg.retest_window + 1):
        j = i - k
        if j < 8:
            break
        bj, bp = bars[j], bars[j - 1]
        aj = atr(bars[: j + 1], cfg.atr_len) or a
        rng = bj.h - bj.l
        if rng < cfg.disp_range_atr * aj:
            continue
        sh, sl = detect_swings([x.h for x in bars[: j + 1]], [x.l for x in bars[: j + 1]], cfg.swing_lookback_5m)
        cands = [p for _, p in (sh[-4:] if long else sl[-4:])]
        cands += [v for v in ((ctx.pdh, ctx.orh) if long else (ctx.pdl, ctx.orl)) if v]
        for L in cands:
            if long:
                broke = bp.c <= L < bj.c and bj.c >= bj.l + 0.65 * rng
                held = min(x.l for x in bars[j + 1: i + 1]) >= L - 0.6 * aj
                retest = b.l <= L + 0.3 * a and b.c > L and b.c > b.o
                if broke and held and retest:
                    stop = min(x.l for x in bars[j + 1: i + 1] + [b]) - cfg.stop_buffer_atr * a
                    s = _build("BREAK_RETEST", True, b, min(stop, L - 0.2 * a), a, L, lv, cfg, "break of level held on retest")
                    if s:
                        return s
            else:
                broke = bp.c >= L > bj.c and bj.c <= bj.h - 0.65 * rng
                held = max(x.h for x in bars[j + 1: i + 1]) <= L + 0.6 * aj
                retest = b.h >= L - 0.3 * a and b.c < L and b.c < b.o
                if broke and held and retest:
                    stop = max(x.h for x in bars[j + 1: i + 1] + [b]) + cfg.stop_buffer_atr * a
                    s = _build("BREAK_RETEST", False, b, max(stop, L + 0.2 * a), a, L, lv, cfg, "break of level held on retest")
                    if s:
                        return s
    return None


def _sweep(bars, i, a, ctx, lv, bias, cfg) -> Optional[Setup]:
    b, long = bars[i], bias == "UP"
    rng = b.h - b.l
    if rng <= 0:
        return None
    if long:
        for p, k in lv:
            if k in ("SWING_L", "PDL", "ORL") and b.l < p - 0.05 * a and b.c > p \
                    and (min(b.o, b.c) - b.l) >= 0.5 * rng:
                stop = b.l - cfg.stop_buffer_atr * a
                s = _build("SWEEP", True, b, stop, a, p, lv, cfg, "stop-run below support, closed back above")
                if s:
                    return s
    else:
        for p, k in lv:
            if k in ("SWING_H", "PDH", "ORH") and b.h > p + 0.05 * a and b.c < p \
                    and (b.h - max(b.o, b.c)) >= 0.5 * rng:
                stop = b.h + cfg.stop_buffer_atr * a
                s = _build("SWEEP", False, b, stop, a, p, lv, cfg, "stop-run above resistance, closed back below")
                if s:
                    return s
    return None


def _orb(bars, i, a, ctx, lv, bias, cfg) -> Optional[Setup]:
    if not (ctx.orh and ctx.orl):
        return None
    b, long = bars[i], bias == "UP"
    rng = b.h - b.l
    width = ctx.orh - ctx.orl
    if rng < cfg.orb_min_range_atr * a or not (0.6 * a <= width <= 4 * a):
        return None
    today = [x for x in bars if x.t.date() == b.t.date()]
    prior = [x for x in today if x.t < b.t and x.t.time() >= _dt.time(9, 30)]
    body = abs(b.c - b.o)
    if long:
        if any(x.c > ctx.orh for x in prior):
            return None                         # only the FIRST break
        if b.c > ctx.orh + 0.05 * a and b.c > b.o and body >= cfg.orb_body_frac * rng and b.c >= b.l + 0.7 * rng:
            stop = (ctx.orh + ctx.orl) / 2 - cfg.stop_buffer_atr * a
            return _build("ORB", True, b, stop, a, ctx.orh, lv, cfg, "first strong close above opening range")
    else:
        if any(x.c < ctx.orl for x in prior):
            return None
        if b.c < ctx.orl - 0.05 * a and b.c < b.o and body >= cfg.orb_body_frac * rng and b.c <= b.h - 0.7 * rng:
            stop = (ctx.orh + ctx.orl) / 2 + cfg.stop_buffer_atr * a
            return _build("ORB", False, b, stop, a, ctx.orl, lv, cfg, "first strong close below opening range")
    return None


# ── public entry point ───────────────────────────────────────────────────────

def find_setups(bars: Sequence[Bar], ctx: DayContext, cfg: Optional[PAConfig] = None) -> List[Setup]:
    """Setups that complete on the LAST bar of ``bars`` (5-minute bars, oldest
    first, completed candles only, spanning at least the previous session so
    swings and the EMA have history). Returns [] when nothing qualifies."""
    cfg = cfg or PAConfig()
    n = len(bars)
    if n < 40:
        return []
    i = n - 1
    t = bars[i].t.time()
    if not (cfg.first_entry <= t <= cfg.last_entry):
        return []
    a = atr(bars, cfg.atr_len)
    if a <= 0:
        return []
    struct15 = structure(aggregate_bars(bars, 15), cfg.swing_lookback_15m)
    bias = htf_bias(ctx.daily_trend, struct15, cfg.require_daily_trend, cfg.strict_alignment)
    if bias is None:
        return []
    e20 = ema([b.c for b in bars[-120:]], cfg.ema_len)[-1]
    lv = levels(bars, ctx, cfg)
    out: List[Setup] = []
    for name, fn in (
        ("PULLBACK", lambda: _pullback(bars, i, a, e20, ctx, lv, bias, cfg)),
        ("BREAK_RETEST", lambda: _break_retest(bars, i, a, ctx, lv, bias, cfg)),
        ("SWEEP", lambda: _sweep(bars, i, a, ctx, lv, bias, cfg)),
        ("ORB", lambda: _orb(bars, i, a, ctx, lv, bias, cfg)),
    ):
        if name in cfg.enabled:
            s = fn()
            if s and s.direction in cfg.directions:
                s.meta = {"bias": bias, "struct15": struct15, "daily": ctx.daily_trend}
                out.append(s)
    return out
