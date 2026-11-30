"""
Backtest engine — replays our signal algorithm on historical data.

Data tiers (best → fallback):
  Tier 1 (BHAV): real NSE daily option chain → real PCR, OI walls, max pain
  Tier 2 (yfinance): spot OHLCV + VIX only   → VIX + EMA + momentum + DTE signals

Black-Scholes is used to estimate ATM option premiums at entry and exit.

Run: from marketdata.backtest_engine import run_backtest
     result = run_backtest("NIFTY", days=90)
"""

from __future__ import annotations

import logging
import math
from datetime import date, timedelta, datetime
from typing import Any, Optional

logger = logging.getLogger(__name__)

# ── Indian market constants ──────────────────────────────────────────────────
STEP_MAP = {"NIFTY": 50, "SENSEX": 100, "BANKNIFTY": 100}
LOT_MAP = {"NIFTY": 65, "SENSEX": 20, "BANKNIFTY": 30}
TICKER_MAP = {"NIFTY": "^NSEI", "SENSEX": "^BSESN", "BANKNIFTY": "^NSEBANK"}
RISK_FREE = 0.065  # India 10Y ~6.5%


# ── Normal CDF (pure Python — no scipy dependency) ──────────────────────────
def _ncdf(x: float) -> float:
    t = 1 / (1 + 0.2316419 * abs(x))
    poly = t * (
        0.319381530
        + t * (-0.356563782 + t * (1.781477937 + t * (-1.821255978 + t * 1.330274429)))
    )
    pdf = math.exp(-0.5 * x * x) / math.sqrt(2 * math.pi)
    cdf = 1 - pdf * poly
    return cdf if x >= 0 else 1 - cdf


def _bs(S: float, K: float, T: float, sigma: float) -> tuple[float, float]:
    """Black-Scholes CE and PE price."""
    if T <= 0:
        T = 1 / 365
    try:
        d1 = (math.log(S / K) + (RISK_FREE + sigma**2 / 2) * T) / (sigma * math.sqrt(T))
        d2 = d1 - sigma * math.sqrt(T)
        ce = S * _ncdf(d1) - K * math.exp(-RISK_FREE * T) * _ncdf(d2)
        pe = K * math.exp(-RISK_FREE * T) * _ncdf(-d2) - S * _ncdf(-d1)
        return max(0.05, round(ce, 2)), max(0.05, round(pe, 2))
    except (ValueError, ZeroDivisionError, OverflowError):
        return max(0.05, max(S - K, 0)), max(0.05, max(K - S, 0))


def bs_price(S: float, K: float, T: float, sigma: float, opt: str = "CE") -> float:
    """Public single-value wrapper around _bs().  Use this instead of duplicating the formula."""
    ce, pe = _bs(S, K, T, sigma)
    return ce if opt.upper() == "CE" else pe


# ── Expiry calendar helper ───────────────────────────────────────────────────
_HOLIDAY_CACHE: dict = {}


def _get_holidays(year: int):
    if year not in _HOLIDAY_CACHE:
        import holidays

        _HOLIDAY_CACHE[year] = holidays.India(years=range(year - 1, year + 2))
    return _HOLIDAY_CACHE[year]


def _nse_expiries(index: str, from_date: date, count: int = 8) -> list[date]:
    """
    Generate the nearest `count` NSE expiry dates for the index.
    NIFTY: weekly Tuesday; SENSEX: weekly Thursday; BANKNIFTY: monthly last Tuesday.
    Handles public holidays by rolling back to previous trading day.
    Per SEBI Oct 2024 circular: BANKNIFTY weekly discontinued, monthly only.
    """
    nse_holidays = _get_holidays(from_date.year)

    if index == "BANKNIFTY":
        # Monthly expiry: last Tuesday of each month
        result, d = [], from_date
        while len(result) < count:
            # Find last Tuesday of current month
            import calendar
            year, month = d.year, d.month
            last_day = calendar.monthrange(year, month)[1]
            last_tuesday = date(year, month, last_day)
            while last_tuesday.weekday() != 1:  # 1 = Tuesday
                last_tuesday -= timedelta(days=1)
            # If this month's last Tuesday is before our start date, go to next month
            if last_tuesday < d:
                if month == 12:
                    year, month = year + 1, 1
                else:
                    month += 1
                last_day = calendar.monthrange(year, month)[1]
                last_tuesday = date(year, month, last_day)
                while last_tuesday.weekday() != 1:
                    last_tuesday -= timedelta(days=1)
            # Roll back if holiday
            rollback = 0
            while (last_tuesday in nse_holidays or last_tuesday.weekday() >= 5) and rollback < 6:
                last_tuesday -= timedelta(days=1)
                rollback += 1
            if last_tuesday not in result and last_tuesday.weekday() < 5 and last_tuesday not in nse_holidays:
                result.append(last_tuesday)
            # Move to next month for next iteration
            d = date(year, month, 1)
            if month == 12:
                d = date(year + 1, 1, 1)
            else:
                d = date(year, month + 1, 1)
        return result
    else:
        # Weekly expiry: NIFTY=Tuesday(1), SENSEX=Thursday(3)
        expiry_weekday = 3 if index == "SENSEX" else 1
        result, d = [], from_date
        while len(result) < count:
            # Find next expiry_weekday
            days_ahead = (expiry_weekday - d.weekday()) % 7
            if days_ahead == 0:
                days_ahead = 7
            exp = d + timedelta(days=days_ahead)
            # Roll back if holiday, but max 6 days to prevent infinite loop
            rollback = 0
            while (exp in nse_holidays or exp.weekday() >= 5) and rollback < 6:
                exp -= timedelta(days=1)
                rollback += 1
            if exp not in result and exp.weekday() < 5 and exp not in nse_holidays:
                result.append(exp)
                d = exp + timedelta(days=1)
            else:
                # Duplicate or invalid — skip forward a full week to escape
                d = d + timedelta(days=7)
        return result


def _nearest_expiry(index: str, ref_date: date) -> date:
    """Return the nearest upcoming (or same-day) expiry for index."""
    exps = _nse_expiries(index, ref_date, count=4)
    for e in exps:
        if e >= ref_date:
            return e
    return exps[-1]


# ── NSE BHAV downloader ──────────────────────────────────────────────────────
def download_bhav_for_date(dt: date) -> int:
    """
    Download NSE F&O BHAV copy for a specific date.
    Parses and stores HistoricalOptionSnapshot rows.
    Returns count of rows inserted.
    """
    import io, zipfile, csv, requests
    from .models import HistoricalOptionSnapshot

    # New NSE BhavCopy format (2024+): nsearchives.nseindia.com
    dt_str = dt.strftime("%Y%m%d")
    new_url = f"https://nsearchives.nseindia.com/content/fo/BhavCopy_NSE_FO_0_0_0_{dt_str}_F_0000.csv.zip"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Accept": "*/*",
        "Referer": "https://www.nseindia.com/",
    }
    try:
        resp = requests.get(new_url, headers=headers, timeout=15)
        if resp.status_code != 200:
            logger.warning("BHAV %s: HTTP %s from new URL", dt, resp.status_code)
            return 0
        zf = zipfile.ZipFile(io.BytesIO(resp.content))
        csv_name = zf.namelist()[0]
        raw_rows = list(
            csv.DictReader(
                io.StringIO(zf.read(csv_name).decode("utf-8", errors="ignore"))
            )
        )
    except Exception as e:
        logger.warning("BHAV download error %s: %s", dt, e)
        return 0

    # Detect new format by checking for 'TckrSymb' column (new) vs 'SYMBOL' (old)
    is_new_fmt = raw_rows and "TckrSymb" in raw_rows[0]

    to_create, seen = [], set()
    for row in raw_rows:
        if is_new_fmt:
            symbol = (row.get("TckrSymb") or "").strip().upper()
            fin_type = (row.get("FinInstrmTp") or "").strip()
            if fin_type != "IDO" or symbol not in ("NIFTY", "SENSEX", "BANKNIFTY"):
                continue
            opt_type = (row.get("OptnTp") or "").strip().upper()
            if opt_type not in ("CE", "PE"):
                continue
            try:
                strike = int(float(row.get("StrkPric", 0) or 0))
                close_p = float(row.get("ClsPric") or 0)
                open_int = int(float(row.get("OpnIntrst") or 0))
                chg_oi = int(float(row.get("ChngInOpnIntrst") or 0))
                exp_str = (row.get("XpryDt") or "").strip()  # YYYY-MM-DD
                expiry_dt = datetime.strptime(exp_str, "%Y-%m-%d").date()
            except (ValueError, TypeError):
                continue
        else:
            instrument = (row.get("INSTRUMENT") or "").strip()
            symbol = (row.get("SYMBOL") or "").strip().upper()
            if instrument != "OPTIDX" or symbol not in ("NIFTY", "SENSEX", "BANKNIFTY"):
                continue
            opt_type = (row.get("OPTION_TYP") or "").strip().upper()
            if opt_type not in ("CE", "PE"):
                continue
            try:
                strike = int(float(row.get("STRIKE_PR", 0) or 0))
                close_p = float(row.get("CLOSE") or 0)
                open_int = int(row.get("OPEN_INT") or 0)
                chg_oi = int(row.get("CHG_IN_OI") or 0)
                exp_str = (row.get("EXPIRY_DT") or "").strip()
                expiry_dt = datetime.strptime(exp_str, "%d-%b-%Y").date()
            except (ValueError, TypeError):
                continue

        key = (symbol, expiry_dt, strike, opt_type)
        if key in seen:
            continue
        seen.add(key)
        to_create.append(
            HistoricalOptionSnapshot(
                date=dt,
                index=symbol,
                expiry=expiry_dt,
                strike=strike,
                option_type=opt_type,
                close_price=close_p,
                open_int=open_int,
                chg_in_oi=chg_oi,
            )
        )

    if to_create:
        HistoricalOptionSnapshot.objects.bulk_create(
            to_create,
            update_conflicts=True,
            update_fields=["close_price", "open_int", "chg_in_oi"],
            unique_fields=["date", "index", "expiry", "strike", "option_type"],
        )
    logger.info("BHAV %s: stored %d rows", dt, len(to_create))
    return len(to_create)


def backfill_bhav(days: int = 90) -> int:
    """Download BHAV copies for the last `days` trading days (skips weekends)."""
    total = 0
    d = date.today() - timedelta(days=1)
    fetched = 0
    while fetched < days:
        if d.weekday() < 5:  # Mon–Fri only
            n = download_bhav_for_date(d)
            total += n
            fetched += 1
        d -= timedelta(days=1)
    return total


# ── CPR from previous day OHLC ───────────────────────────────────────────────
def _cpr_signal(
    prev_high: float, prev_low: float, prev_close: float, spot: float
) -> dict:
    """
    Returns CPR position and bias given previous day OHLC and today's spot.
    cpr_bias: 'BULLISH' | 'BEARISH' | 'NEUTRAL'
    """
    if not (prev_high and prev_low and prev_close and spot):
        return {"cpr_bias": "NEUTRAL", "TC": 0, "BC": 0}
    P = (prev_high + prev_low + prev_close) / 3
    bc_raw = (prev_high + prev_low) / 2
    tc_raw = 2 * P - bc_raw
    TC = max(tc_raw, bc_raw)
    BC = min(tc_raw, bc_raw)
    w_pct = (TC - BC) / P * 100
    if spot > TC:
        bias = "BULLISH"
    elif spot < BC:
        bias = "BEARISH"
    else:
        bias = "NEUTRAL"  # inside CPR — no directional edge
    return {
        "cpr_bias": bias,
        "TC": round(TC, 0),
        "BC": round(BC, 0),
        "PP": round(P, 0),
        "width_pct": round(w_pct, 3),
        "is_narrow": w_pct < 0.15,
    }


# ── Signal computation (mirrors data_cache._compute_signal) ─────────────────
def _compute_signal_backtest(
    spot: float,
    vix: float,
    pcr: float,
    dte: int,
    ce_wall: float = 0,
    pe_wall: float = 0,
    max_pain: float = 0,
    step: int = 50,
    # Enhanced signals (v2)
    ema20: float = 0,
    cpr_bias: str = "NEUTRAL",
    vix_cap: float = 20.0,
) -> dict:
    """
    Same 5-signal weighted algorithm as data_cache._compute_signal.
    All signals are available from BHAV+yfinance combination.
    """
    sigs = []

    # Signal 1: VIX level
    if vix > 22:
        sigs.append({"name": "VIX HIGH", "bias": "BEARISH", "w": 2})
    elif vix > 18:
        sigs.append({"name": "VIX MEDIUM", "bias": "NEUTRAL", "w": 1})
    elif vix < 13:
        sigs.append({"name": "VIX LOW", "bias": "BULLISH", "w": 2})
    elif vix < 16:
        sigs.append({"name": "VIX LOW", "bias": "BULLISH", "w": 1})
    else:
        sigs.append({"name": "VIX NEUTRAL", "bias": "NEUTRAL", "w": 1})

    # Signal 2: PCR
    if pcr > 0:
        if pcr >= 1.3:
            sigs.append({"name": "PCR BULL", "bias": "BULLISH", "w": 2})
        elif pcr >= 1.0:
            sigs.append({"name": "PCR BULL", "bias": "BULLISH", "w": 1})
        elif pcr <= 0.7:
            sigs.append({"name": "PCR BEAR", "bias": "BEARISH", "w": 2})
        elif pcr <= 0.9:
            sigs.append({"name": "PCR BEAR", "bias": "BEARISH", "w": 1})
        else:
            sigs.append({"name": "PCR NEUTRAL", "bias": "NEUTRAL", "w": 1})

    # Signal 3: Max pain gravity
    if max_pain and spot:
        gap_pct = (spot - max_pain) / spot * 100
        if gap_pct > 1.5:
            sigs.append({"name": "MAXPAIN BELOW", "bias": "BEARISH", "w": 1})
        elif gap_pct < -1.5:
            sigs.append({"name": "MAXPAIN ABOVE", "bias": "BULLISH", "w": 1})
        else:
            sigs.append({"name": "MAXPAIN NEAR", "bias": "NEUTRAL", "w": 1})

    # Signal 4: OI walls
    if ce_wall and pe_wall and spot:
        ce_dist = ce_wall - spot
        pe_dist = spot - pe_wall
        if ce_dist > 0 and pe_dist > 0:
            if ce_dist < pe_dist * 0.7:
                sigs.append({"name": "WALLS BEAR", "bias": "BEARISH", "w": 1})
            elif pe_dist < ce_dist * 0.7:
                sigs.append({"name": "WALLS BULL", "bias": "BULLISH", "w": 1})
            else:
                sigs.append({"name": "WALLS NEUT", "bias": "NEUTRAL", "w": 1})

    # Signal 5: DTE
    if dte <= 1:
        sigs.append({"name": "DTE LOW", "bias": "BEARISH", "w": 2})
    elif dte <= 3:
        sigs.append({"name": "DTE OK", "bias": "NEUTRAL", "w": 1})
    else:
        sigs.append({"name": "DTE GOOD", "bias": "BULLISH", "w": 1})

    # Signal 6: EMA20 trend filter (weight 2 — strong trend alignment)
    if ema20 and spot:
        if spot > ema20 * 1.002:  # 0.2% above EMA = uptrend
            sigs.append({"name": "EMA20 BULL", "bias": "BULLISH", "w": 2})
        elif spot < ema20 * 0.998:  # 0.2% below EMA = downtrend
            sigs.append({"name": "EMA20 BEAR", "bias": "BEARISH", "w": 2})
        else:
            sigs.append({"name": "EMA20 FLAT", "bias": "NEUTRAL", "w": 1})

    # Signal 7: CPR position (weight 2 — structural bias)
    if cpr_bias == "BULLISH":
        sigs.append({"name": "CPR BULL", "bias": "BULLISH", "w": 2})
    elif cpr_bias == "BEARISH":
        sigs.append({"name": "CPR BEAR", "bias": "BEARISH", "w": 2})
    # NEUTRAL = inside CPR → treated as no signal (skip)

    bull_w = sum(s["w"] for s in sigs if s["bias"] == "BULLISH")
    bear_w = sum(s["w"] for s in sigs if s["bias"] == "BEARISH")
    total_w = max(sum(s["w"] for s in sigs), 1)

    if bull_w > bear_w:
        direction = "CE"
        conf = round(50 + (bull_w - bear_w) / total_w * 50)
    elif bear_w > bull_w:
        direction = "PE"
        conf = round(50 + (bear_w - bull_w) / total_w * 50)
    else:
        direction = "WAIT"
        conf = 50

    conf = min(conf, 95)

    # Hard filters — override direction to WAIT even if signals say otherwise
    # 1. VIX too high → options too expensive for option buyers
    if vix > vix_cap:
        direction = "WAIT"
        conf = 50
        sigs.append({"name": f"VIX_BLOCK>{vix_cap:.0f}", "bias": "NEUTRAL", "w": 0})
    # 2. Inside CPR → no structural edge (price at equilibrium)
    if cpr_bias == "NEUTRAL" and cpr_bias != "":
        direction = "WAIT"
        conf = 50

    return {
        "direction": direction,
        "confidence": conf,
        "signals": sigs,
        "bull_w": bull_w,
        "bear_w": bear_w,
        "cpr_bias": cpr_bias,
    }


# ── BHAV data reader for a specific date ────────────────────────────────────
def _bhav_signal(index: str, dt: date, spot: float, step: int) -> Optional[dict]:
    """
    Load BHAV data available *at* decision time `dt` and compute PCR, max pain,
    OI walls from real OI. Returns None if no BHAV data available.

    ⚠ Leak guard (P1): NSE BHAV copies for a trading day are final/published
    only AFTER market close (~4:30 PM). The backtest decides + enters at day-dt
    close (spot = day-dt close), so using the same-day (date=dt) BHAV EOD OI
    would leak end-of-day data published only after the decision. We therefore
    use the most recent BHAV snapshot strictly BEFORE dt (i.e. the data an
    intraday trader would actually have at that moment).
    """
    from .models import HistoricalOptionSnapshot

    _prev = (
        HistoricalOptionSnapshot.objects.filter(date__lt=dt, index=index)
        .order_by("-date")
        .values_list("date", flat=True)
        .first()
    )
    if _prev is None:
        return None
    rows = list(HistoricalOptionSnapshot.objects.filter(date=_prev, index=index))
    if not rows:
        return None

    atm = round(spot / step) * step

    # Only use nearest expiry rows
    expiries = sorted(set(r.expiry for r in rows))
    near_exp = min((e for e in expiries if e >= dt), default=None)
    if not near_exp:
        return None
    rows = [r for r in rows if r.expiry == near_exp]

    # PCR
    total_ce_oi = sum(r.open_int for r in rows if r.option_type == "CE")
    total_pe_oi = sum(r.open_int for r in rows if r.option_type == "PE")
    pcr = round(total_pe_oi / total_ce_oi, 3) if total_ce_oi else 0

    # Max Pain — strike where total option buyer pain is minimised (writer's pinning)
    strikes = sorted(set(r.strike for r in rows))
    oi_by_strike = {}
    for r in rows:
        k = r.strike
        oi_by_strike.setdefault(k, {"CE": 0, "PE": 0})
        oi_by_strike[k][r.option_type] += int(r.open_int)

    max_pain = 0
    min_pain = float("inf")
    for s in strikes:
        pain = 0
        for k, ois in oi_by_strike.items():
            pain += max(0, s - k) * ois["CE"]  # CE holder pain if market settles at s
            pain += max(0, k - s) * ois["PE"]  # PE holder pain
        if pain < min_pain:
            min_pain, max_pain = pain, s

    # OI walls
    ce_oi = {r.strike: r.open_int for r in rows if r.option_type == "CE"}
    pe_oi = {r.strike: r.open_int for r in rows if r.option_type == "PE"}
    ce_strikes_above = [k for k in ce_oi if k > atm]
    pe_strikes_below = [k for k in pe_oi if k < atm]
    ce_wall = max(ce_strikes_above, key=lambda k: ce_oi[k], default=atm + step * 5)
    pe_wall = max(pe_strikes_below, key=lambda k: pe_oi[k], default=atm - step * 5)

    return {
        "pcr": pcr,
        "max_pain": max_pain,
        "ce_wall": ce_wall,
        "pe_wall": pe_wall,
        "expiry": near_exp,
    }


# ── EMA helpers (pure Python) ─────────────────────────────────────────────────
def _ema_series(closes: list[float], period: int) -> list[float]:
    if len(closes) < period:
        return closes[-1:] if closes else [0]
    k = 2 / (period + 1)
    ema = sum(closes[:period]) / period
    result = [ema]
    for c in closes[period:]:
        ema = c * k + ema * (1 - k)
        result.append(ema)
    return result


# ── Main backtest runner ──────────────────────────────────────────────────────
def run_backtest(
    index: str = "NIFTY", days: int = 90, vix_cap: float = 20.0, ce_only: bool = False
) -> dict:
    """
    Full backtest for `index` over last `days` calendar days.
    vix_cap: hard max VIX — trades are skipped if VIX > vix_cap (default 20).
    ce_only: when True only take CE (bullish) trades (BankNifty CE-bias mode).
    Returns dict with summary + per-trade list, ready to save to BacktestRun/BacktestTrade.
    """
    import warnings

    warnings.filterwarnings("ignore")

    try:
        import yfinance as yf
    except ImportError:
        return {"error": "yfinance not installed"}

    ticker = TICKER_MAP.get(index, "^NSEI")
    step = STEP_MAP.get(index, 50)

    # Download spot + VIX (extra 60 days for EMA warm-up)
    fetch_days = days + 60
    df = yf.download(
        ticker, period=f"{fetch_days}d", interval="1d", progress=False, auto_adjust=True
    )
    vix_df = yf.download(
        "^INDIAVIX",
        period=f"{fetch_days}d",
        interval="1d",
        progress=False,
        auto_adjust=True,
    )

    if df is None or len(df) < 20:
        return {"error": "Insufficient historical data from yfinance"}

    # Flatten MultiIndex columns (yfinance ≥0.2)
    for _df in (df, vix_df):
        if hasattr(_df.columns, "levels"):
            _df.columns = [
                col[0] if isinstance(col, tuple) else col for col in _df.columns
            ]

    # Align VIX to spot index
    vix_aligned = vix_df["Close"].reindex(df.index).ffill()

    closes = list(df["Close"].values)
    ema20_series = _ema_series(closes, 20)
    ema50_series = _ema_series(closes, 50)

    # Only backtest the last `days` rows (not the EMA warm-up)
    start_idx = max(len(df) - days, 50)
    test_rows = df.iloc[start_idx:-1]  # -1: need next day for outcome

    trades = []
    equity = 100.0  # starting notional 100%
    equity_pts = [{"date": str(df.index[start_idx].date()), "equity": 100.0}]

    for i, (ts, row) in enumerate(test_rows.iterrows()):
        abs_i = start_idx + i
        dt = ts.date() if hasattr(ts, "date") else ts
        spot = float(row["Close"])
        if spot <= 0:
            continue

        vix = float(vix_aligned.iloc[abs_i]) if abs_i < len(vix_aligned) else 15.0
        if math.isnan(vix) or vix <= 0:
            vix = 15.0

        _ema_idx = abs_i - start_idx + len(ema20_series) - len(test_rows) - 1
        ema20 = (
            ema20_series[_ema_idx]
            if ema20_series and 0 <= _ema_idx < len(ema20_series)
            else spot
        )
        ema50 = (
            ema50_series[_ema_idx]
            if ema50_series and 0 <= _ema_idx < len(ema50_series)
            else spot
        )

        # CPR from previous day OHLC (abs_i-1)
        _cpr = {"cpr_bias": "NEUTRAL"}
        if abs_i > 0:
            _pr = df.iloc[abs_i - 1]
            _cpr = _cpr_signal(
                float(_pr.get("High", 0) or 0),
                float(_pr.get("Low", 0) or 0),
                float(_pr.get("Close", 0) or 0),
                spot,
            )

        # DTE
        expiry = _nearest_expiry(index, dt)
        dte = max((expiry - dt).days, 1)

        # Try BHAV data first (Tier 1)
        bhav = _bhav_signal(index, dt, spot, step)
        if bhav:
            signal = _compute_signal_backtest(
                spot,
                vix,
                bhav["pcr"],
                dte,
                ce_wall=bhav["ce_wall"],
                pe_wall=bhav["pe_wall"],
                max_pain=bhav["max_pain"],
                step=step,
                ema20=ema20,
                cpr_bias=_cpr["cpr_bias"],
                vix_cap=vix_cap,
            )
            data_src = "bhav"
            pcr_used = bhav["pcr"]
        else:
            # Tier 2: VIX + approximate PCR (VIX-implied)
            approx_pcr = max(0.5, min(1.8, (vix - 10) / 10 + 0.7))
            signal = _compute_signal_backtest(
                spot,
                vix,
                approx_pcr,
                dte,
                step=step,
                ema20=ema20,
                cpr_bias=_cpr["cpr_bias"],
                vix_cap=vix_cap,
            )
            data_src = "yfinance"
            pcr_used = approx_pcr

        direction = signal["direction"]
        conf = signal["confidence"]

        if direction not in ("CE", "PE") or conf < 55:
            continue  # no trade
        if vix > vix_cap:
            continue  # VIX hard cap filter (elite mode)
        if ce_only and direction != "CE":
            continue  # CE-only mode

        # B-S option pricing at entry
        atm = round(spot / step) * step
        T_in = max(dte, 1) / 365
        sigma = (vix / 100) * math.sqrt(dte / 252) if dte > 0 else vix / 100
        sigma = max(sigma, 0.03)
        ce_p, pe_p = _bs(spot, atm, T_in, vix / 100)
        entry_prem = ce_p if direction == "CE" else pe_p

        # Smart entry zone (same rule as live system)
        if conf >= 70:
            entry_lo = round(entry_prem * 0.97, 1)
            entry_hi = round(entry_prem * 1.07, 1)
        else:
            entry_lo = round(entry_prem * 0.92, 1)
            entry_hi = round(entry_prem * 1.03, 1)

        # Next day outcome (use next-day close vs today's close for direction accuracy)
        next_row = df.iloc[abs_i + 1]
        spot_next = float(next_row["Close"])
        if spot_next <= 0:
            continue
        spot_chg = round((spot_next - spot) / spot * 100, 2)

        direction_correct = (direction == "CE" and spot_chg > 0) or (
            direction == "PE" and spot_chg < 0
        )

        # B-S option pricing at exit (next-day close, DTE reduced by 1)
        dte_next = max(dte - 1, 1)
        vix_next = (
            float(vix_aligned.iloc[abs_i + 1]) if abs_i + 1 < len(vix_aligned) else vix
        )
        if math.isnan(vix_next) or vix_next <= 0:
            vix_next = vix
        T_out = max(dte_next, 0.5) / 365
        ce_exit, pe_exit = _bs(spot_next, atm, T_out, vix_next / 100)
        exit_prem = ce_exit if direction == "CE" else pe_exit

        pnl_pct = (
            round((exit_prem - entry_prem) / entry_prem * 100, 1)
            if entry_prem > 0
            else 0
        )

        # Deduct realistic transaction costs from P&L
        # Bid-ask spread (~2% of premium for ATM), slippage (~0.5%), STT+charges (~0.05%)
        _spread_cost = abs(entry_prem) * 0.02  # 2% spread on entry
        _slippage_cost = abs(entry_prem) * 0.005  # 0.5% slippage
        _charges_pct = 0.05  # STT + transaction charges
        _net_pnl_pct = pnl_pct - (_spread_cost / entry_prem * 100) - (_slippage_cost / entry_prem * 100) - _charges_pct
        _net_pnl_pct = round(_net_pnl_pct, 1)

        # Outcome based on actual P&L, not just direction
        if direction_correct:
            outcome = "WIN" if _net_pnl_pct > 0 else "DIRECTION_WIN_LOSS"
        else:
            outcome = "LOSS"

        # Update equity curve using net P&L (after costs)
        if _net_pnl_pct > 0:
            equity *= 1 + abs(_net_pnl_pct) / 100 * 0.35  # 35% of 1-lot gain
        else:
            equity *= 1 - min(abs(_net_pnl_pct), 25) / 100 * 0.35

        equity_pts.append({"date": str(dt), "equity": round(equity, 2)})

        trades.append(
            {
                "date": str(dt),
                "signal_dir": direction,
                "confidence": conf,
                "spot_entry": round(spot, 2),
                "spot_exit": round(spot_next, 2),
                "spot_chg_pct": spot_chg,
                "option_entry": entry_prem,
                "option_exit": round(exit_prem, 2),
                "pnl_pct": pnl_pct,
                "net_pnl_pct": _net_pnl_pct,
                "entry_lo": entry_lo,
                "entry_hi": entry_hi,
                "outcome": outcome,
                "direction_correct": direction_correct,
                "vix": round(vix, 1),
                "pcr": round(pcr_used, 2),
                "dte": dte,
                "ema20": round(ema20, 2),
                "cpr_bias": _cpr.get("cpr_bias", "NEUTRAL"),
                "signals": signal["signals"],
                "data_source": data_src,
            }
        )

    if not trades:
        return {"error": "No trades generated — market likely closed or data issue"}

    wins = sum(1 for t in trades if t["outcome"] == "WIN")
    losses = sum(1 for t in trades if t["outcome"] == "LOSS")
    direction_wins = sum(1 for t in trades if t.get("direction_correct", False))
    accuracy = round(wins / len(trades) * 100, 1)
    direction_accuracy = round(direction_wins / len(trades) * 100, 1)
    avg_pnl = round(sum(t["net_pnl_pct"] for t in trades) / len(trades), 1)

    # Consecutive win/loss streaks
    max_streak_win = max_streak_loss = cur_win = cur_loss = 0
    for t in trades:
        if t["outcome"] == "WIN":
            cur_win += 1
            cur_loss = 0
        else:
            cur_loss += 1
            cur_win = 0
        max_streak_win = max(max_streak_win, cur_win)
        max_streak_loss = max(max_streak_loss, cur_loss)

    bhav_days = sum(1 for t in trades if t["data_source"] == "bhav")
    quality = "bhav+BS" if bhav_days > len(trades) / 2 else "yfinance+BS"

    return {
        "index": index,
        "period_days": days,
        "total_trades": len(trades),
        "wins": wins,
        "losses": losses,
        "direction_wins": direction_wins,
        "accuracy_pct": accuracy,
        "direction_accuracy_pct": direction_accuracy,
        "avg_pnl_pct": avg_pnl,
        "max_win_streak": max_streak_win,
        "max_loss_streak": max_streak_loss,
        "equity_final": round(equity, 2),
        "data_quality": quality,
        "bhav_days": bhav_days,
        "trades": trades,
        "equity_curve": equity_pts,
    }


def save_backtest_result(result: dict) -> Optional[Any]:  # returns BacktestRun instance
    """Persist result dict to BacktestRun + BacktestTrade models."""
    if "error" in result:
        return None
    from .models import BacktestRun, BacktestTrade

    run = BacktestRun.objects.create(
        index=result["index"],
        period_days=result["period_days"],
        status="DONE",
        total_trades=result["total_trades"],
        wins=result["wins"],
        losses=result["losses"],
        accuracy_pct=result["accuracy_pct"],
        total_pnl_pct=result.get("avg_pnl_pct", 0),
        data_quality=result["data_quality"],
    )
    bt_rows = []
    for t in result["trades"]:
        from datetime import date as _date

        bt_rows.append(
            BacktestTrade(
                run=run,
                trade_date=_date.fromisoformat(t["date"]),
                signal_dir=t["signal_dir"],
                confidence=t["confidence"],
                spot_entry=t["spot_entry"],
                spot_exit=t["spot_exit"],
                spot_chg_pct=t["spot_chg_pct"],
                option_entry=t["option_entry"],
                option_exit=t["option_exit"],
                pnl_pct=t["pnl_pct"],
                # Model choices are WIN/LOSS/SKIP (max_length=6). A correct
                # direction that still lost money after costs is a LOSS here;
                # "DIRECTION_WIN_LOSS" (18 chars) only survived because SQLite
                # ignores varchar length — PostgreSQL rejects the whole insert.
                outcome="LOSS" if t["outcome"] == "DIRECTION_WIN_LOSS" else t["outcome"],
                signals_used=t["signals"],
                vix=t["vix"],
                pcr=t["pcr"],
                data_source=t["data_source"],
            )
        )
    BacktestTrade.objects.bulk_create(bt_rows)
    return run
