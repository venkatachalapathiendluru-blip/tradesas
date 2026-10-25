"""Trade Command Center — real-time live trading dashboard with full session handling."""

import warnings

warnings.filterwarnings("ignore")
import json, time, threading
from datetime import datetime, date, timedelta
from django.http import JsonResponse
from django.views.decorators.http import require_GET
from django.shortcuts import render


# ── Market Session Manager ────────────────────────────────────────────────────
def get_market_session():
    """
    Returns dict with session info:
      session: PRE_SESSION | PRE_OPEN | OPENING_RANGE | MARKET_OPEN |
               DEAD_ZONE | POST_CLOSE | AFTER_HOURS | WEEKEND | HOLIDAY
      can_trade: bool
      countdown_secs: seconds to next event
      next_event: label for what's next
      message: user-friendly message
    """
    import pytz

    # NSE trading calendar (marketdata.holidays), not the generic national
    # holiday list: holidays.India put Dussehra on 15 Oct 2026 (NSE: 20 Oct).
    try:
        from marketdata.holidays import get_holidays

        in_holidays = get_holidays()
    except Exception:
        in_holidays = {}

    IST = pytz.timezone("Asia/Kolkata")
    now = datetime.now(IST)
    today = now.date()
    h = now.hour + now.minute / 60 + now.second / 3600

    def _secs_to(hour, minute=0):
        target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        diff = (target - now).total_seconds()
        return max(0, int(diff))

    def _next_trading_day():
        d = today + timedelta(days=1)
        while d.weekday() >= 5 or d in in_holidays:
            d += timedelta(days=1)
        return d

    # Weekend
    if now.weekday() >= 5:
        next_day = _next_trading_day()
        delta_days = (next_day - today).days
        return {
            "session": "WEEKEND",
            "can_trade": False,
            "countdown_secs": delta_days * 86400,
            "next_event": f'Market opens {next_day.strftime("%A %d %b")} 9:15 AM',
            "message": f'Market closed — Weekend. Next session: {next_day.strftime("%A, %d %b")}',
            "now_ist": now.strftime("%H:%M:%S"),
            "today": str(today),
        }

    # Holiday
    if today in in_holidays:
        holiday_name = in_holidays.get(today, "Holiday")
        next_day = _next_trading_day()
        return {
            "session": "HOLIDAY",
            "can_trade": False,
            "countdown_secs": 86400,
            "next_event": f'Next session {next_day.strftime("%d %b")}',
            "message": f'Market closed — {holiday_name}. Next session: {next_day.strftime("%d %b")}',
            "now_ist": now.strftime("%H:%M:%S"),
            "today": str(today),
        }

    # Pre-session (before 9 AM)
    if h < 9.0:
        return {
            "session": "PRE_SESSION",
            "can_trade": False,
            "countdown_secs": _secs_to(9, 15),
            "next_event": "Pre-open starts 9:00 AM",
            "message": "Pre-session: Study GIFT Nifty & global cues. Plan your trade.",
            "now_ist": now.strftime("%H:%M:%S"),
            "today": str(today),
        }

    # Pre-open (9:00 - 9:15 AM)
    if 9.0 <= h < 9.25:
        return {
            "session": "PRE_OPEN",
            "can_trade": False,
            "countdown_secs": _secs_to(9, 15),
            "next_event": "Market opens 9:15 AM",
            "message": "Pre-open session: Price discovery in progress. Do NOT trade yet.",
            "now_ist": now.strftime("%H:%M:%S"),
            "today": str(today),
        }

    # Opening range (9:15 - 9:30 AM)
    if 9.25 <= h < 9.5:
        return {
            "session": "OPENING_RANGE",
            "can_trade": False,
            "countdown_secs": _secs_to(9, 30),
            "next_event": "First candle closes 9:30 AM",
            "message": "Opening Range: Watch first 15-min candle. Enter only after 9:30 AM.",
            "now_ist": now.strftime("%H:%M:%S"),
            "today": str(today),
        }

    # Market open (9:30 - 11:00 AM — prime time)
    if 9.5 <= h < 11.0:
        return {
            "session": "MARKET_OPEN",
            "can_trade": True,
            "countdown_secs": _secs_to(15, 30),
            "next_event": f"Market closes at 3:30 PM ({_secs_to(15,30)//60} min left)",
            "message": "Prime trading window: 9:30–11:00 AM. Best risk:reward.",
            "now_ist": now.strftime("%H:%M:%S"),
            "today": str(today),
        }

    # Dead zone (11:00 AM - 1:00 PM)
    if 11.0 <= h < 13.0:
        return {
            "session": "DEAD_ZONE",
            "can_trade": False,
            "countdown_secs": _secs_to(13, 0),
            "next_event": "Afternoon session opens 1:00 PM",
            "message": "Dead Zone: Low volume, choppy moves. Avoid new positions.",
            "now_ist": now.strftime("%H:%M:%S"),
            "today": str(today),
        }

    # Afternoon session (1:00 PM - 2:30 PM)
    if 13.0 <= h < 14.5:
        return {
            "session": "MARKET_OPEN",
            "can_trade": True,
            "countdown_secs": _secs_to(15, 30),
            "next_event": f"Market closes 3:30 PM ({_secs_to(15,30)//60} min left)",
            "message": "Afternoon session: FII order flow active. Good for trend trades.",
            "now_ist": now.strftime("%H:%M:%S"),
            "today": str(today),
        }

    # Expiry hour (2:30 PM - 3:30 PM)
    if 14.5 <= h < 15.5:
        return {
            "session": "EXPIRY_HOUR",
            "can_trade": True,
            "countdown_secs": _secs_to(15, 30),
            "next_event": f"Market closes in {_secs_to(15,30)//60} min",
            "message": f"Last hour: Trail stops aggressively. Exit all by 3:15 PM.",
            "now_ist": now.strftime("%H:%M:%S"),
            "today": str(today),
        }

    # Post-close (3:30 - 4:00 PM)
    if 15.5 <= h < 16.0:
        return {
            "session": "POST_CLOSE",
            "can_trade": False,
            "countdown_secs": _secs_to(16, 0),
            "next_event": "Closing session ends 4:00 PM",
            "message": "Market closed. Review today's trades. Record in Prediction Log.",
            "now_ist": now.strftime("%H:%M:%S"),
            "today": str(today),
        }

    # After hours (after 4 PM)
    next_day = _next_trading_day()
    delta = (
        datetime.combine(next_day, datetime.min.time().replace(hour=9, minute=15))
        - now.replace(tzinfo=None)
    ).total_seconds()
    return {
        "session": "AFTER_HOURS",
        "can_trade": False,
        "countdown_secs": max(0, int(delta)),
        "next_event": f'Next session {next_day.strftime("%d %b")} 9:15 AM',
        "message": f'After hours. Study GIFT Nifty for tomorrow. Next session: {next_day.strftime("%A %d %b")}.',
        "now_ist": now.strftime("%H:%M:%S"),
        "today": str(today),
    }


def _get_presession_data():
    """Fetch GIFT Nifty + global data for pre-session view."""
    try:
        import yfinance as yf
    except Exception:
        return {}
    data = {}
    try:
        # Previous day NIFTY OHLCV
        t = yf.Ticker("^NSEI")
        h = t.history(period="5d", interval="1d")
        if not h.empty:
            last = h.iloc[-1]
            data["prev_close"] = round(float(last["Close"]), 2)
            data["prev_open"] = round(float(last["Open"]), 2)
            data["prev_high"] = round(float(last["High"]), 2)
            data["prev_low"] = round(float(last["Low"]), 2)
            data["prev_date"] = str(h.index[-1].date())

        # Previous day SENSEX
        ts = yf.Ticker("^BSESN")
        hs = ts.history(period="2d", interval="1d")
        if not hs.empty:
            data["sensex_prev_close"] = round(float(hs["Close"].iloc[-1]), 2)

        # India VIX
        vi = yf.Ticker("^INDIAVIX")
        vh = vi.history(period="2d", interval="1d")
        if not vh.empty:
            data["vix"] = round(float(vh["Close"].iloc[-1]), 2)

        # Global markets (US close)
        for sym, name in [
            ("^GSPC", "SP500"),
            ("^DJI", "DOW"),
            ("^IXIC", "NASDAQ"),
            ("CL=F", "Crude"),
            ("GC=F", "Gold"),
        ]:
            try:
                gt = yf.Ticker(sym)
                gh = gt.history(period="2d", interval="1d")
                if len(gh) >= 2:
                    c, p = float(gh["Close"].iloc[-1]), float(gh["Close"].iloc[-2])
                    data[name] = {
                        "price": round(c, 2),
                        "pct": round((c - p) / p * 100, 2),
                    }
            except (KeyError, IndexError, ValueError, TypeError):
                pass

        # GIFT Nifty (approximation via fast_info)
        gn = yf.Ticker("^NSEI")
        try:
            fi = gn.fast_info
            gift = float(fi.last_price)
            prev_c = data.get("prev_close", 0)
            data["gift_nifty"] = round(gift, 2)
            data["gift_nifty_chg"] = round(gift - prev_c, 2) if prev_c else 0
            data["gift_nifty_pct"] = (
                round((gift - prev_c) / prev_c * 100, 2) if prev_c else 0
            )
        except (AttributeError, ValueError, TypeError):
            pass

        # Pivot points for today
        if data.get("prev_high") and data.get("prev_low") and data.get("prev_close"):
            ph, pl, pc = data["prev_high"], data["prev_low"], data["prev_close"]
            pp = round((ph + pl + pc) / 3, 2)
            data["pivot"] = pp
            data["r1"] = round(2 * pp - pl, 2)
            data["r2"] = round(pp + ph - pl, 2)
            data["s1"] = round(2 * pp - ph, 2)
            data["s2"] = round(pp - ph + pl, 2)

    except Exception as e:
        data["error"] = str(e)[:80]
    return data


# ── In-memory price store — updated by background thread every 1 second ──────
# Format: { 'NIFTY': {'price':..,'change':..,'pct':..,'open':..,'high':..,'low':..,'prev_close':..,'ts':..} }
_LIVE = {}
_LOCK = threading.Lock()
_FETCHER_STARTED = False


def _fetch_all_prices():
    """Background worker — fetches all 3 index prices every 1 second."""
    import os, sys

    sys.path.insert(0, "/home/venkat/trade/trading_assistant")
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "trading_assistant.settings")
    try:
        import django

        django.setup()
    except Exception:
        pass

    while True:
        try:
            from marketdata.free_live_data import get_index_quote

            for idx in ["NIFTY", "SENSEX"]:
                try:
                    q = get_index_quote(idx)
                    if q and q.get("price", 0) > 1000:
                        with _LOCK:
                            prev = _LIVE.get(idx, {})
                            _LIVE[idx] = {
                                "price": round(float(q["price"]), 2),
                                "change": round(float(q.get("change", 0)), 2),
                                "pct": round(float(q.get("change_pct", 0)), 2),
                                "open": float(q.get("open") or 0),
                                "high": float(q.get("high") or 0),
                                "low": float(q.get("low") or 0),
                                "prev_close": float(q.get("prev_close") or 0),
                                "prev_price": prev.get(
                                    "price", 0
                                ),  # for flash direction
                                "ts": datetime.now().strftime("%H:%M:%S"),
                                "up": float(q.get("change", 0)) >= 0,
                            }
                except Exception:
                    pass
        except Exception:
            pass
        time.sleep(1)


def _ensure_fetcher():
    """Start background fetcher thread once."""
    global _FETCHER_STARTED
    if not _FETCHER_STARTED:
        _FETCHER_STARTED = True
        t = threading.Thread(target=_fetch_all_prices, daemon=True)
        t.start()


def trade_now(request):
    _ensure_fetcher()
    return render(request, "dashboard/trade_now.html")


@require_GET
def session_api(request):
    """Returns current market session + pre-session data if applicable."""
    sess = get_market_session()
    if sess["session"] in (
        "PRE_SESSION",
        "AFTER_HOURS",
        "WEEKEND",
        "HOLIDAY",
        "PRE_OPEN",
    ):
        sess["presession"] = _get_presession_data()
    return JsonResponse(sess)


@require_GET
def live_price_api(request):
    """
    Instant endpoint — reads from in-memory store updated by background thread.
    Returns in <1ms. No API call on request.
    """
    _ensure_fetcher()
    with _LOCK:
        data = dict(_LIVE)
    result = {}
    for name in ["NIFTY", "SENSEX"]:
        d = data.get(name, {})
        result[name] = {
            "price": d.get("price", 0),
            "change": d.get("change", 0),
            "pct": d.get("pct", 0),
            "open": d.get("open", 0),
            "high": d.get("high", 0),
            "low": d.get("low", 0),
            "prev_close": d.get("prev_close", 0),
            "prev_price": d.get("prev_price", 0),
            "up": d.get("up", True),
            "ts": d.get("ts", "--:--:--"),
        }
    result["ts"] = datetime.now().strftime("%H:%M:%S")
    return JsonResponse(result)


_TRADE_NOW_CACHE_KEY = "trade_now_api:payload"
_TRADE_NOW_CACHE_TTL = 8  # page polls every 10 s; payload is the same for all users
_trade_now_lock = threading.Lock()


@require_GET
def trade_now_api(request):
    # Each build makes ~7 blocking yfinance calls (1–5 s), so every open tab
    # shares one cached payload and concurrent misses wait for one rebuild.
    from django.core.cache import cache
    from django.http import HttpResponse

    body = cache.get(_TRADE_NOW_CACHE_KEY)
    if body is None:
        with _trade_now_lock:
            body = cache.get(_TRADE_NOW_CACHE_KEY)
            if body is None:
                resp = _build_trade_now(request)
                if resp.status_code != 200:
                    return resp
                body = resp.content
                cache.set(_TRADE_NOW_CACHE_KEY, body, _TRADE_NOW_CACHE_TTL)
    return HttpResponse(body, content_type="application/json")


def _build_trade_now(request):
    try:
        import yfinance as yf
        import pandas as pd
        import numpy as np
    except Exception as _e:
        from django.http import JsonResponse as _J

        return _J(
            {"error": "Data libraries unavailable", "detail": str(_e)}, status=503
        )

    now = datetime.now()
    now_h = now.hour + now.minute / 60

    # Session info included in every response
    session_info = get_market_session()

    result = {
        "timestamp": now.strftime("%H:%M:%S"),
        "market_open": 9.25 <= now_h <= 15.5,
        "session": session_info,
        "indices": {},
        "option_chain": {},
        "trade": {},
        "vix": {},
    }

    # ── VIX ──────────────────────────────────────────────────────────────────
    # No data (empty frame, feed outage, no network) → VIX is reported as
    # UNAVAILABLE. Never substitute a made-up value: it used to read 18.0
    # "NORMAL", and an empty frame (IndexError) or a network error raised
    # through to HTTP 500.
    try:
        vt = yf.Ticker("^INDIAVIX")
        vh = vt.history(period="2d", interval="1d")
        if vh is None or vh.empty or "Close" not in vh:
            raise ValueError("no India VIX data returned")
        vix = float(vh["Close"].iloc[-1])
        vix_prev = float(vh["Close"].iloc[-2]) if len(vh) > 1 else vix
        result["vix"] = {
            "value": round(vix, 2),
            "prev": round(vix_prev, 2),
            "rising": vix > vix_prev,
            "state": (
                "LOW"
                if vix < 15
                else "NORMAL" if vix < 20 else "HIGH" if vix < 25 else "EXTREME"
            ),
        }
    except Exception as _vix_err:  # empty frame, parse error, network/feed failure
        result["vix"] = {
            "value": None,
            "state": "UNAVAILABLE",
            "rising": None,
            "available": False,
            "error": str(_vix_err)[:100],
        }

    vix_val = result["vix"]["value"]  # None when VIX is unavailable

    # ── Indices ───────────────────────────────────────────────────────────────
    def _lot_for(idx):
        try:
            from marketdata.models import get_index_config
            return get_index_config(idx)["lot_size"]
        except Exception:
            return {"NIFTY": 65, "SENSEX": 20, "BANKNIFTY": 30}.get(idx, 65)

    cfg = {
        "NIFTY": ("^NSEI", _lot_for("NIFTY"), 50),
        "SENSEX": ("^BSESN", _lot_for("SENSEX"), 100),
    }

    for name, (tk, lot, step) in cfg.items():
        try:
            t = yf.Ticker(tk)
            h5 = t.history(period="1d", interval="5m")  # today only, 5min
            h1m = t.history(
                period="1d", interval="1m"
            )  # today only, 1min for freshest price
            h1d = t.history(period="5d", interval="1d")
            if h1d.empty:
                continue
            if h5.empty:
                h5 = h1m  # fallback

            # Today's candles
            today_mask = h5.index.date == date.today()
            h_today = h5[today_mask]
            if h_today.empty:
                h_today = h5.tail(20)

            c5 = h_today["Close"]
            # yfinance baseline first; the live quote below refines it
            open_ = float(h_today["Open"].iloc[0])
            day_hi = float(h_today["High"].max())
            day_lo = float(h_today["Low"].min())
            prev_close = float(h1d["Close"].iloc[-2]) if len(h1d) > 1 else None
            # Use get_index_quote for freshest spot price (NSE API for NIFTY/BNF)
            try:
                from marketdata.free_live_data import get_index_quote

                q = get_index_quote(name)
                spot = float(q.get("price", 0)) or float(c5.iloc[-1])
                prev_close = float(q.get("prev_close", 0)) or prev_close
                # Also update day hi/lo from live data
                if q.get("high"):
                    day_hi = max(day_hi, float(q["high"]))
                if q.get("low"):
                    day_lo = min(day_lo, float(q["low"]))
                if q.get("open"):
                    open_ = float(q["open"])
            except Exception:
                h1m_today = (
                    h1m[h1m.index.date == date.today()] if not h1m.empty else h_today
                )
                spot = (
                    float(h1m_today["Close"].iloc[-1])
                    if not h1m_today.empty
                    else float(c5.iloc[-1])
                )
            if not prev_close:
                prev_close = spot

            gap = spot - prev_close
            gap_pct = gap / prev_close * 100
            recovery = spot - day_lo
            recovery_ratio = recovery / max(abs(gap), 1)
            atm = round(spot / step) * step

            # EMA (5min)
            ema9 = float(c5.ewm(span=9).mean().iloc[-1])
            ema20 = float(c5.ewm(span=20).mean().iloc[-1])
            ema_bull = ema9 > ema20

            # RSI (5min)
            delta = c5.diff()
            gain = delta.clip(lower=0).rolling(14).mean()
            loss = (-delta).clip(lower=0).rolling(14).mean()
            rsi_s = 100 - 100 / (1 + gain / loss)
            rsi = float(rsi_s.iloc[-1]) if not pd.isna(rsi_s.iloc[-1]) else 50.0

            # Momentum (3 candles)
            mom3 = float(c5.iloc[-1] - c5.iloc[-4]) if len(c5) >= 4 else 0.0

            # ATR (5min)
            tr = pd.concat(
                [
                    h_today["High"] - h_today["Low"],
                    (h_today["High"] - h_today["Close"].shift()).abs(),
                    (h_today["Low"] - h_today["Close"].shift()).abs(),
                ],
                axis=1,
            ).max(axis=1)
            atr = float(tr.rolling(5).mean().iloc[-1]) if len(tr) >= 5 else float(step)

            # ── Scenario Detection ─────────────────────────────────────────
            # Time-based checks FIRST — they override all technical signals
            scenario_name = "NORMAL"
            scenario_desc = ""

            if 9.25 <= now_h < 9.75:
                scenario_name = "OPENING_RANGE"
                scenario_desc = "First 15 min — observe only. Wait for 9:30 candle to confirm direction."
            elif 11.0 <= now_h <= 13.0:
                # Dead zone override — technical signals still shown but no trade
                scenario_name = "DEAD_ZONE"
                scenario_desc = (
                    "11AM–1PM dead zone. Low volume, fake moves. Reduce size or avoid."
                )
            elif now_h >= 15.0:
                scenario_name = "EXPIRY_ACCEL"
                scenario_desc = "After 3PM — exit all open positions. No new trades."
            # Price-action scenarios (only outside dead/opening/close zones)
            elif gap_pct < -0.8 and recovery_ratio < 0.25:
                scenario_name = "PANIC_SELL"
                scenario_desc = (
                    "Sharp gap-down with no recovery. Bears in full control."
                )
            elif gap_pct < -0.5 and recovery_ratio > 0.5 and ema_bull:
                scenario_name = "V_BOUNCE"
                scenario_desc = (
                    "Gap-down but strong recovery. Buyers defending. Bullish setup."
                )
            elif gap_pct > 0.5 and ema_bull and mom3 > 0:
                scenario_name = "GAP_UP_BULL"
                scenario_desc = "Gap-up with momentum. Bullish continuation. Buy dips."
            elif abs(gap_pct) < 0.2 and abs(spot - atm) < step * 0.4:
                scenario_name = "MAX_PAIN_PIN"
                scenario_desc = (
                    "Market stuck at max pain. Option writers defending. Avoid trading."
                )
            elif rsi > 68 and mom3 < 5:
                scenario_name = "OVERBOUGHT"
                scenario_desc = "RSI overbought. Rally fading. Wait for pullback before entering CE."
            elif rsi < 32 and mom3 > -5:
                scenario_name = "OVERSOLD_BOUNCE"
                scenario_desc = (
                    "RSI oversold. Bounce likely. Watch for green candle entry."
                )
            elif ema_bull and mom3 > atr * 0.3 and rsi > 45:
                scenario_name = "TREND_UP"
                scenario_desc = "EMA bullish + momentum. Uptrend active. Buy dips."
            elif not ema_bull and mom3 < -atr * 0.3 and rsi < 55:
                scenario_name = "TREND_DOWN"
                scenario_desc = "EMA bearish + negative momentum. Downtrend active."

            # ── Signal Score ────────────────────────────────────────────────
            score = 0
            signals = []

            # EMA
            if ema_bull:
                score += 1
                signals.append(("bull", "EMA9 > EMA20 → Uptrend on 5min"))
            else:
                score -= 1
                signals.append(("bear", "EMA9 < EMA20 → Downtrend on 5min"))

            # Momentum
            if mom3 > atr * 0.3:
                score += 1
                signals.append(("bull", f"Positive momentum (+{mom3:.0f} pts)"))
            elif mom3 < -atr * 0.3:
                score -= 1
                signals.append(("bear", f"Negative momentum ({mom3:.0f} pts)"))
            else:
                signals.append(("neu", "Momentum flat"))

            # RSI
            if rsi < 38:
                score += 1
                signals.append(("bull", f"RSI {rsi:.0f} — Oversold, bounce likely"))
            elif rsi > 65:
                score -= 1
                signals.append(("bear", f"RSI {rsi:.0f} — Overbought, avoid CE"))
            else:
                signals.append(("neu", f"RSI {rsi:.0f} — Neutral zone"))

            # Recovery
            if gap_pct < -0.4 and recovery_ratio > 0.5:
                score += 1
                signals.append(
                    ("bull", f"V-bounce: recovered {recovery:.0f} pts from low")
                )
            elif gap_pct < -0.6 and recovery_ratio < 0.2:
                score -= 1
                signals.append(("bear", "Gap down — no recovery, sellers in control"))

            # VIX
            if vix_val is None:
                signals.append(("neu", "VIX unavailable — volatility not assessed"))
            elif vix_val > 22:
                signals.append(
                    ("bear", f"VIX {vix_val} HIGH — options expensive, keep size small")
                )
            elif vix_val < 15:
                signals.append(
                    ("bull", f"VIX {vix_val} LOW — cheap options, good to buy")
                )

            # Scenario overrides
            if scenario_name in (
                "OPENING_RANGE",
                "MAX_PAIN_PIN",
                "DEAD_ZONE",
                "OVERBOUGHT",
                "EXPIRY_ACCEL",
            ):
                score = min(score, 1)  # cap — force WAIT
            if scenario_name == "PANIC_SELL":
                score = min(score, -2)  # force BUY PE

            # ── Trade Setup ─────────────────────────────────────────────────
            if scenario_name == "OPENING_RANGE":
                direction = "WAIT"
                color = "yellow"
                wait_msg = "Wait for 9:30 AM candle to close. Then re-check."
            elif score >= 2:
                direction = "BUY CE"
                color = "green"
                wait_msg = ""
            elif score <= -2:
                direction = "BUY PE"
                color = "red"
                wait_msg = ""
            else:
                direction = "WAIT"
                color = "yellow"
                wait_msg = "Signals mixed. Wait for clearer setup."

            # Strike and premium. The VIX-based placeholder needs a real VIX;
            # without one the premium stays 0 until real option-chain data
            # (below) fills it — premium_source says which applies.
            if direction == "BUY CE":
                strike = atm + step
                # Use ATM CE as proxy for premium (we'll get from OC)
                base_prem = max(vix_val * spot / 100 * 0.004, step * 0.3) if vix_val is not None else 0
            elif direction == "BUY PE":
                strike = atm - step
                base_prem = max(vix_val * spot / 100 * 0.004, step * 0.3) if vix_val is not None else 0
            else:
                strike = atm
                base_prem = 0
            premium_source = (
                "none" if direction not in ("BUY CE", "BUY PE")
                else "vix_estimate" if base_prem else "unavailable"
            )

            # Entry / target / SL (will be overwritten by real OC data below)
            entry_low = round(base_prem * 0.9)
            entry_high = round(base_prem * 1.1)
            target1 = round(base_prem * 1.40)  # +40% → R:R 2.0
            target2 = round(base_prem * 1.80)  # +80%
            sl = round(base_prem * 0.80)  # 20% SL

            # Index level SL (more useful for beginners)
            if direction == "BUY CE":
                index_sl = round(spot - atr * 1.5 / step) * step
                index_t1 = round(spot + atr * 1.0 / step) * step
                index_t2 = round(spot + atr * 2.0 / step) * step
            elif direction == "BUY PE":
                index_sl = round(spot + atr * 1.5 / step) * step
                index_t1 = round(spot - atr * 1.0 / step) * step
                index_t2 = round(spot - atr * 2.0 / step) * step
            else:
                index_sl = index_t1 = index_t2 = 0

            # PnL
            entry_avg = (entry_low + entry_high) / 2
            pnl_t1 = round((target1 - entry_avg) * lot)
            pnl_t2 = round((target2 - entry_avg) * lot)
            pnl_sl = round((sl - entry_avg) * lot)

            result["indices"][name] = {
                "price": round(spot, 2),
                "open": round(open_, 2),
                "high": round(day_hi, 2),
                "low": round(day_lo, 2),
                "prev_close": round(prev_close, 2),
                "change": round(gap, 2),
                "change_pct": round(gap_pct, 2),
                "recovery": round(recovery, 2),
                "recovery_ratio": round(recovery_ratio, 2),
                "atm": int(atm),
                "lot": lot,
                "step": step,
                "ema9": round(ema9, 2),
                "ema20": round(ema20, 2),
                "rsi": round(rsi, 1),
                "mom3": round(mom3, 2),
                "atr": round(atr, 2),
                "bullish": gap >= 0,
            }

            # ── Hold Time Logic ─────────────────────────────────────────────
            if direction == "WAIT":
                hold_time = "—"
                hold_note = "No trade right now"
                exit_by = "—"
            else:
                if scenario_name == "OVERSOLD_BOUNCE":
                    hold_time = "15–20 min"
                    exit_by = "Book fast, risky bounce"
                elif scenario_name in ("V_BOUNCE",):
                    hold_time = "20–30 min"
                    exit_by = "Exit if momentum fades"
                elif scenario_name in ("TREND_UP", "TREND_DOWN"):
                    hold_time = "30–45 min"
                    exit_by = "Trail SL every 15 min"
                elif scenario_name in ("GAP_UP_BULL",):
                    hold_time = "30–45 min"
                    exit_by = "Exit before 11:30 AM"
                elif scenario_name == "PANIC_SELL":
                    hold_time = "15–20 min"
                    exit_by = "Quick scalp only"
                elif scenario_name == "EXPIRY_ACCEL":
                    hold_time = "10–15 min"
                    exit_by = "Exit by 3:00 PM sharp"
                elif 13.0 <= now_h < 14.0:
                    hold_time = "20–30 min"
                    exit_by = "Post-lunch momentum trade"
                elif 14.0 <= now_h < 15.0:
                    hold_time = "15–20 min"
                    exit_by = "Exit by 3:10 PM"
                else:
                    hold_time = "30–45 min"
                    exit_by = "Trail SL, exit by 3:15 PM"

                # Hard exit time
                from datetime import datetime as _dt

                _now = _dt.now()
                _close = _now.replace(hour=15, minute=15, second=0)
                _mins_left = int((_close - _now).total_seconds() / 60)
                if _mins_left < 60:
                    hold_time = f"{min(_mins_left, 20)}–{min(_mins_left, 30)} min"
                    exit_by = f"Market closes in {_mins_left} min — exit by 3:15 PM"

            # ── Trigger levels for WAIT state ──────────────────────────────
            # When WAIT, tell user exactly what price to watch to enter
            # Simple: resistance = trigger for CE, support = trigger for PE
            trigger_ce = int(atm + step)
            trigger_pe = int(atm - step)

            result["trade"][name] = {
                "direction": direction,
                "color": color,
                "scenario": scenario_name,
                "scenario_desc": scenario_desc,
                "score": score,
                "signals": signals,
                "strike": int(strike),
                "lot": lot,
                "entry_low": int(entry_low),
                "entry_high": int(entry_high),
                "target1": int(target1),
                "target2": int(target2),
                "sl": int(sl),
                "index_sl": int(index_sl),
                "index_t1": int(index_t1),
                "index_t2": int(index_t2),
                "pnl_t1": int(pnl_t1),
                "pnl_t2": int(pnl_t2),
                "pnl_sl": int(pnl_sl),
                "wait_msg": wait_msg,
                "premium_source": premium_source,
                "atm": int(atm),
                "hold_time": hold_time,
                "exit_by": exit_by,
                "trigger_ce": trigger_ce,
                "trigger_pe": trigger_pe,
                "day_open": round(open_, 2),
                "day_high": round(day_hi, 2),
                "day_low": round(day_lo, 2),
            }

        except Exception as e:
            import traceback

            result["indices"][name] = {"error": str(e)}
            result["trade"][name] = {"direction": "ERROR", "error": str(e)[:100]}

    # ── Option Chain (enriches premium data) ──────────────────────────────────
    try:
        import django, os, sys

        sys.path.insert(0, "/home/venkat/trade/trading_assistant")
        os.environ.setdefault("DJANGO_SETTINGS_MODULE", "trading_assistant.settings")
        django.setup()
    except (ImportError, ModuleNotFoundError):
        pass

    for idx in ["NIFTY", "SENSEX"]:
        try:
            from optionchain.services import fetch_option_chain

            rows, spot, expiries, pcr, max_pain, step, note = fetch_option_chain(idx)

            # For SENSEX: the OI rows are synthetic/NIFTY-based.
            # Override spot/atm/resistance/support with SENSEX's own price data.
            if idx == "SENSEX":
                import math

                ind_data = result["indices"].get("SENSEX", {})
                real_spot = ind_data.get("price", spot)
                s_step = ind_data.get("step", 100)
                real_atm = round(real_spot / s_step) * s_step
                _vix_now = result["vix"].get("value")
                if _vix_now is None:
                    # The SENSEX premium below is a VIX-based estimate; with no
                    # VIX there is nothing honest to estimate from.
                    result["option_chain"][idx] = {
                        "error": "VIX unavailable — SENSEX premium not estimated"
                    }
                    continue
                vix_v = _vix_now / 100
                # ATM premium: Black-Scholes approximation for 6-day expiry (26 May)
                T_days = 6 / 252
                # Formula: S * σ * sqrt(T) * 0.4 for ATM option
                ce_approx = round(real_spot * vix_v * math.sqrt(T_days) * 0.4, 2)
                pe_approx = ce_approx
                result["option_chain"][idx] = {
                    "spot": round(real_spot, 2),
                    "pcr": round(pcr, 2),
                    "max_pain": int(real_atm),
                    "expiry": (
                        expiries[1]
                        if expiries and len(expiries) > 1
                        else expiries[0] if expiries else "N/A"
                    ),
                    "resistance": int(real_atm + s_step * 2),
                    "support": int(real_atm - s_step * 2),
                    "atm_strike": int(real_atm),
                    "atm_ce_ltp": ce_approx,
                    "atm_pe_ltp": pe_approx,
                    "otm_ce_ltp": ce_approx,
                    "otm_pe_ltp": pe_approx,
                    "pcr_bias": (
                        "Bullish"
                        if pcr > 1.1
                        else "Bearish" if pcr < 0.9 else "Neutral"
                    ),
                }
                # ── Also update SENSEX trade premiums with correct values ──
                tr = result["trade"].get("SENSEX", {})
                if tr and tr.get("direction") in ("BUY CE", "BUY PE"):
                    real_prem = ce_approx if tr["direction"] == "BUY CE" else pe_approx
                    lot_s = tr.get("lot", 20)
                    tr["entry_low"] = int(real_prem * 0.92)
                    tr["entry_high"] = int(real_prem * 1.08)
                    tr["target1"] = int(real_prem * 1.40)  # +40%
                    tr["target2"] = int(real_prem * 1.80)  # +80%
                    tr["sl"] = int(real_prem * 0.80)  # 20% SL
                    ea = (tr["entry_low"] + tr["entry_high"]) / 2
                    tr["pnl_t1"] = int((tr["target1"] - ea) * lot_s)
                    tr["pnl_t2"] = int((tr["target2"] - ea) * lot_s)
                    tr["pnl_sl"] = int((tr["sl"] - ea) * lot_s)
                    tr["premium_source"] = "vix_estimate"
                continue  # skip NIFTY OC enrichment for SENSEX

            top_ce = sorted(rows, key=lambda x: x["call_oi"], reverse=True)
            top_pe = sorted(rows, key=lambda x: x["put_oi"], reverse=True)
            atm_row = min(rows, key=lambda x: abs(x["strikePrice"] - spot))

            result["option_chain"][idx] = {
                "spot": round(spot, 2),
                "pcr": round(pcr, 2),
                "max_pain": int(max_pain),
                "expiry": expiries[0],
                "resistance": int(top_ce[0]["strikePrice"]),
                "support": int(top_pe[0]["strikePrice"]),
                "atm_strike": int(atm_row["strikePrice"]),
                "atm_ce_ltp": round(atm_row["call_ltp"], 2),
                "atm_pe_ltp": round(atm_row["put_ltp"], 2),
                "otm_ce_ltp": round(top_ce[0]["call_ltp"], 2),
                "otm_pe_ltp": round(top_pe[0]["put_ltp"], 2),
                "pcr_bias": (
                    "Bullish" if pcr > 1.1 else "Bearish" if pcr < 0.9 else "Neutral"
                ),
            }

            # Update trade with real premium data
            tr = result["trade"].get(idx, {})
            if tr and "direction" in tr and tr["direction"] != "ERROR":
                if tr["direction"] == "BUY CE":
                    real_prem = atm_row["call_ltp"]
                elif tr["direction"] == "BUY PE":
                    real_prem = atm_row["put_ltp"]
                else:
                    real_prem = 0

                if real_prem > 0:
                    lot = tr["lot"]
                    tr["entry_low"] = int(real_prem * 0.92)
                    tr["entry_high"] = int(real_prem * 1.08)
                    tr["target1"] = int(real_prem * 1.40)  # +40%
                    tr["target2"] = int(real_prem * 1.80)  # +80%
                    tr["sl"] = int(real_prem * 0.80)  # 20% SL
                    ea = (tr["entry_low"] + tr["entry_high"]) / 2
                    tr["pnl_t1"] = int((tr["target1"] - ea) * lot)
                    tr["pnl_t2"] = int((tr["target2"] - ea) * lot)
                    tr["pnl_sl"] = int((tr["sl"] - ea) * lot)
                    tr["premium_source"] = "option_chain"

                # PCR signal
                if pcr > 1.15:
                    tr["score"] = min(tr["score"] + 1, 4)
                    tr["signals"].append(
                        ("bull", f"PCR {pcr:.2f} → Bullish (put writers dominating)")
                    )
                elif pcr < 0.85:
                    tr["score"] = max(tr["score"] - 1, -4)
                    tr["signals"].append(
                        ("bear", f"PCR {pcr:.2f} → Bearish (call writers dominating)")
                    )
                else:
                    tr["signals"].append(("neu", f"PCR {pcr:.2f} → Neutral"))

                # Max pain
                sp = result["indices"].get(idx, {}).get("price", 0)
                if sp and abs(sp - max_pain) < step:
                    tr["signals"].append(
                        ("neu", f"Spot near Max Pain {max_pain} — pin likely")
                    )

        except Exception as e:
            result["option_chain"][idx] = {"error": str(e)[:80]}

    return JsonResponse(result)
