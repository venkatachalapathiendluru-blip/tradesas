# sniper/views.py
# ==========================================================
# 📈 SNIPER DASHBOARD & API — Unified All-Index Updates (Fixed SENSEX)
# ==========================================================
from datetime import date, timedelta, datetime
import logging
import requests
from requests.adapters import HTTPAdapter, Retry
from concurrent.futures import ThreadPoolExecutor
from django.shortcuts import render, redirect
from django.http import JsonResponse
from django.db.models import Q
from django.core.paginator import Paginator
from django.contrib.auth.decorators import login_required
from accounts.decorators import preview_for_non_pro
from marketdata.models import SniperLevel, SniperTrade

logger = logging.getLogger(__name__)

# ==========================================================
# 🔗 HEADERS
# ==========================================================
NSE_HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://www.nseindia.com/option-chain",
}

BSE_HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://www.bseindia.com/",
}


# ==========================================================
# 🔗 FETCHERS
# ==========================================================
def fetch_option_chain_for_sniper(symbol: str):
    """Fetch option chain using synthetic Black-Scholes (NSE is Akamai-blocked)."""
    from optionchain.services import fetch_option_chain as _fetch_oc

    idx = "SENSEX" if symbol == "SENSEX" else "NIFTY"
    option_data, underlying, _, _, _, _, _ = _fetch_oc(index=idx)
    # Convert synthetic format to NSE-style records expected by sniper
    nse_style = []
    for row in option_data:
        nse_style.append(
            {
                "strikePrice": row["strikePrice"],
                "CE": {
                    "openInterest": row["call_oi"],
                    "impliedVolatility": row["call_iv"],
                },
                "PE": {
                    "openInterest": row["put_oi"],
                    "impliedVolatility": row["put_iv"],
                },
            }
        )
    return float(underlying), nse_style


def fetch_sensex_close():
    """Fetch SENSEX live value via NSE allIndices / yfinance."""
    from marketdata.free_live_data import get_index_quote

    try:
        q = get_index_quote("SENSEX")
        price = q.get("price", 0)
        if price and price > 1000:
            return float(price)
    except Exception as e:
        logger.error(f"SENSEX fetch failed: {e}")
    return None


# ==========================================================
# 🧮 SNIPER CALCULATION CORE
# ==========================================================
def calculate_sniper_value(option_data, atm):
    """Helper to calculate sniper value and bias from option data."""
    if not option_data:
        return 25, "Neutral"

    # Handle both list (from fetcher) and dict (from cache) formats
    if isinstance(option_data, dict):
        # Use fewer strikes (11 instead of 21) for more local sensitivity
        nearest_strikes = sorted(option_data.keys(), key=lambda x: abs(float(x) - atm))[
            :11
        ]
        nearest = []
        for k in nearest_strikes:
            row = option_data[k]
            nearest.append(
                {
                    "CE": {
                        "openInterest": row.get("ce_oi", 0),
                        "impliedVolatility": row.get("ce_iv", 0),
                    },
                    "PE": {
                        "openInterest": row.get("pe_oi", 0),
                        "impliedVolatility": row.get("put_iv", 0),
                    },
                    "strikePrice": float(k),
                }
            )
    else:
        nearest = sorted(option_data, key=lambda x: abs(x["strikePrice"] - atm))[:11]

    total_call_oi = sum((r.get("CE") or {}).get("openInterest", 0) for r in nearest)
    total_put_oi = sum((r.get("PE") or {}).get("openInterest", 0) for r in nearest)
    total_call_iv = sum(
        (r.get("CE") or {}).get("impliedVolatility", 0) for r in nearest if r.get("CE")
    )
    total_put_iv = sum(
        (r.get("PE") or {}).get("impliedVolatility", 0) for r in nearest if r.get("PE")
    )

    avg_call_iv = total_call_iv / max(1, len([r for r in nearest if r.get("CE")]))
    avg_put_iv = total_put_iv / max(1, len([r for r in nearest if r.get("PE")]))
    iv_weight = abs(avg_call_iv - avg_put_iv)
    oi_ratio = total_call_oi / (total_put_oi + 1) if total_put_oi else 1

    # Even higher sensitivity for synthetic/quiet data
    sniper_val = round(30 + (iv_weight * 12) + (abs(oi_ratio - 1) * 350), 2)
    sniper_val = max(25, min(sniper_val, 450))

    # Tighter bias thresholds for active signals
    if oi_ratio > 1.05:
        bias = "Bearish"
    elif oi_ratio < 0.95:
        bias = "Bullish"
    else:
        bias = "Neutral"

    return sniper_val, bias


def calculate_sniper_value_from_pcr(pcr, close, atm):
    """Fallback sniper calculation using only PCR."""
    oi_ratio = 1.0 / pcr if pcr > 0 else 1.0
    sniper_val = round(abs(oi_ratio - 1) * 400 + 50, 2)
    sniper_val = max(30, min(sniper_val, 350))
    if oi_ratio > 1.05:
        bias = "Bearish"
    elif oi_ratio < 0.95:
        bias = "Bullish"
    else:
        bias = "Neutral"
    return sniper_val, bias


def _estimate_atm_premium(index, atm, option_data):
    """
    Estimate ATM option premium in ₹.
    Priority: (1) live option chain lastPrice → (2) VIX-based B-S estimate.
    """
    import math

    # Try live option chain
    if option_data:
        if isinstance(option_data, list):
            for row in option_data:
                if row.get("strikePrice") == atm:
                    ce_ltp = (row.get("CE") or {}).get("lastPrice") or 0
                    pe_ltp = (row.get("PE") or {}).get("lastPrice") or 0
                    best = max(ce_ltp, pe_ltp)
                    if best >= 5:
                        return round(float(best), 2)
        elif isinstance(option_data, dict):
            entry = option_data.get(str(atm)) or option_data.get(atm)
            if entry:
                ce_ltp = entry.get("ce_ltp") or entry.get("lastPrice") or 0
                if ce_ltp >= 5:
                    return round(float(ce_ltp), 2)

    # VIX-based estimate (simplified ATM Black-Scholes approximation)
    try:
        from marketdata.models_indicators import VIXIndicator

        vix_row = VIXIndicator.objects.order_by("-date").first()
        vix = float(vix_row.vix_value) / 100 if vix_row else 0.14
        days = 5  # assume ~5 days to next expiry
        premium = atm * vix * math.sqrt(days / 365) * 0.4  # scaled for Indian options
        return round(max(premium, 20), 2)
    except Exception:
        pass

    # Hardcoded fallback by index
    defaults = {"NIFTY": 80, "SENSEX": 120, "BANKNIFTY": 200}
    return defaults.get(index, 80)


def _side_premium(index, atm, side):
    """Real ATM premium for one side from the live/last option-chain cache,
    else a Black-Scholes estimate with the real days to expiry. None if neither."""
    try:
        from optionchain import data_cache

        row = ((data_cache.get(index) or {}).get("chain") or {})
        row = row.get(str(int(atm))) or row.get(int(atm)) or row.get(float(atm)) or {}
        v = float(row.get("ce" if side == "CE" else "pe") or 0)
        if v >= 1:
            return round(v, 2)
    except Exception:
        pass
    try:
        import datetime as _d

        from marketdata.expiry_calendar import next_expiry
        from marketdata.models_indicators import VIXIndicator
        from optionchain.services import _bs_price

        vix_row = VIXIndicator.objects.order_by("-date").first()
        sigma = float(vix_row.vix_value) / 100 if vix_row else 0.14
        days = max((next_expiry(index) - _d.date.today()).days, 0.5)
        ce, pe, _iv = _bs_price(float(atm), float(atm), days / 365, 0.065, sigma)
        v = ce if side == "CE" else pe
        return round(float(v), 2) if v and v >= 1 else None
    except Exception:
        return None


def compute_sniper_for_index(record_date=None, index="NIFTY", force_update=False):
    today = date.today()
    record_date = record_date or today

    # Avoid overwriting past data with today's data unless forced
    if record_date < today and not force_update:
        existing = SniperLevel.objects.filter(date=record_date, index=index).first()
        if existing:
            return existing

    logger.info(f"🔄 Computing sniper for {index} ({record_date})")

    try:
        # For past dates, we can't get real option data easily, so we try to find a close price
        close_price = None
        option_data = None

        if record_date == today:
            close_price, option_data = fetch_option_chain_for_sniper(index)
        else:
            from marketdata.models import MarketRecord

            # Try 1d record first, then any record for that day (e.g. 2m)
            mr = MarketRecord.objects.filter(
                date=record_date, index=index, interval="1d"
            ).first()
            if not mr:
                mr = (
                    MarketRecord.objects.filter(date=record_date, index=index)
                    .order_by("-hour")
                    .first()
                )

            if mr:
                close_price = float(mr.close)
            else:
                # Fallback to current if no record found
                close_price, _ = fetch_option_chain_for_sniper(index)

        if not close_price:
            if index == "SENSEX":
                close_price = fetch_sensex_close()
            if not close_price:
                logger.warning(f"⚠ {index} value unavailable, skipping.")
                return None

        step = 100 if index == "SENSEX" else 50
        atm = round(close_price / step) * step

        if option_data:
            sniper_val, bias = calculate_sniper_value(option_data, atm)
        else:
            # If no option data, check if we have PCR in MarketRecord
            sniper_val = 60.0  # Default
            bias = "Neutral"
            if record_date < today:
                from marketdata.models import MarketRecord

                mr = MarketRecord.objects.filter(
                    date=record_date, index=index, interval="1d"
                ).first()
                if not mr:
                    mr = (
                        MarketRecord.objects.filter(date=record_date, index=index)
                        .order_by("-hour")
                        .first()
                    )

                if mr and mr.pcr:
                    pcr = float(mr.pcr)
                    sniper_val, bias = calculate_sniper_value_from_pcr(
                        pcr, close_price, atm
                    )

        sniper, _ = SniperLevel.objects.update_or_create(
            date=record_date,
            index=index,
            defaults={
                "close_price": close_price,
                "atm": atm,
                "sniper": sniper_val,
                "upper": atm + sniper_val * 1.5,
                "lower": atm - sniper_val * 1.5,
                "upper_double": atm + sniper_val * 3,
                "lower_double": atm - sniper_val * 3,
                "bias": bias,
            },
        )

        # Estimate realistic ATM option premium
        atm_premium = _estimate_atm_premium(index, atm, option_data)

        SniperTrade.objects.filter(sniper=sniper).delete()
        for side in ["CE", "PE"]:
            action = assign_action(side, sniper, close_price, bias)
            # Each side's OWN premium. Both rows used one number (the larger
            # of CE/PE, or a 5-day VIX guess): 12 Oct showed CE and PE both
            # ₹147.47 while the chain had CE ₹137 / PE ₹75.
            entry = _side_premium(index, atm, side) or atm_premium
            # Platform stop rule: never more than 12% below entry (stop_cap)
            from autotrade.services.stop_cap import cap_stop

            sl = cap_stop(entry, round(entry * 0.75, 2))
            t1 = round(entry * 1.35, 2)  # 35% target 1
            t2 = round(entry * 1.65, 2)  # 65% target 2
            SniperTrade.objects.create(
                sniper=sniper,
                side=side,
                strike=atm,
                entry=entry,
                stoploss=sl,
                target1=t1,
                target2=t2,
                confidence=90 if "Buy" in action else 60,
                note="Favoured" if "Buy" in action else "Avoid",
                action=action,
            )

        logger.info(
            f"✅ {index} sniper updated: close={close_price}, sniper={sniper_val}, bias={bias}"
        )
        return sniper

    except Exception as e:
        logger.error(f"❌ {index} compute failed: {e}")
        return None


def assign_action(side, sniper, close, bias):
    if bias == "Bullish" and side == "CE":
        if close >= sniper.upper_double:
            return "🚀 CE Breakout Strong"
        elif close >= sniper.upper:
            return "✅ CE Buy"
    elif bias == "Bearish" and side == "PE":
        if close <= sniper.lower_double:
            return "💥 PE Breakdown Strong"
        elif close <= sniper.lower:
            return "✅ PE Buy"
    return "⚖ Range Bound"


# ==========================================================
# 🔄 UNIFIED UPDATE WRAPPER
# ==========================================================
def update_all_indexes(record_date=None, days=0):
    """Update NIFTY and SENSEX together."""
    today = record_date or date.today()
    indexes = ["NIFTY", "SENSEX"]

    def safe_task(idx):
        try:
            compute_sniper_for_index(record_date=today, index=idx)
        except Exception as e:
            logger.error(f"Error in {idx}: {e}")

    if days > 0:
        for i in range(days):
            d = date.today() - timedelta(days=i)
            with ThreadPoolExecutor() as executor:
                executor.map(safe_task, indexes)
    else:
        with ThreadPoolExecutor() as executor:
            executor.map(safe_task, indexes)


# ==========================================================
# 🖥 DASHBOARD + API
# ==========================================================
@preview_for_non_pro
def sniper_dashboard(request, index="NIFTY"):
    index = request.GET.get("index", index)
    days = int(request.GET.get("days", 30))
    search = request.GET.get("search", "")
    side_filter = request.GET.get("side", "")
    min_conf = request.GET.get("min_conf", "")

    if "update_sniper" in request.POST:
        update_all_indexes()
        return redirect(f"/sniper/dashboard/?index={index}")
    if "update_30days" in request.POST:
        update_all_indexes(days=30)
        return redirect(f"/sniper/dashboard/?index={index}")

    today = date.today()
    # Auto-compute for today if missing or stale (if market is live)
    from optionchain.data_cache import _market_status

    is_live = _market_status() == "live"

    existing_today = SniperLevel.objects.filter(index=index, date=today).first()
    if not existing_today:
        compute_sniper_for_index(record_date=today, index=index)
    elif is_live:
        # Force update if older than 5 minutes during market hours
        from django.core.cache import cache

        cache_key = f"sniper_last_update:{index}"
        if not cache.get(cache_key):
            compute_sniper_for_index(record_date=today, index=index, force_update=True)
            cache.set(cache_key, True, 300)

    snipers = SniperLevel.objects.filter(
        index=index, date__gte=today - timedelta(days=days)
    ).order_by("-date")

    # Live context from cache
    live = {}
    try:
        from optionchain.data_cache import get as dc_get

        cached = dc_get(index) or {}
        sig = cached.get("signal") or {}

        # Real-time Sniper calculation
        live_sniper = None
        chain_map = cached.get("chain")
        spot = cached.get("spot")
        if chain_map and spot:
            step = 100 if index == "SENSEX" else 50
            atm = round(spot / step) * step
            live_sniper, live_bias = calculate_sniper_value(chain_map, atm)

        live = {
            "spot": spot,
            "atm": cached.get("atm"),
            "pcr": cached.get("pcr"),
            "direction": sig.get("direction", "WAIT"),
            "confidence": sig.get("confidence_label", "LOW"),
            "premium": sig.get("premium"),
            "sl": sig.get("sl"),
            "t1": sig.get("t1"),
            "t2": sig.get("t2"),
            "ce_wall": cached.get("ce_wall"),
            "pe_wall": cached.get("pe_wall"),
            "sniper": live_sniper,
            "bias": live_bias if chain_map else None,
        }
    except Exception:
        pass

    # One call per page: the platform's main engine (War Room), not the quick
    # cache signal — 12 Oct the Sniper said BUY PE beside the War Room's BUY CALL.
    main_call = None
    try:
        from django.core.cache import cache as _c

        h = _c.get(f"wr:hero:{index.upper()}") or {}
        if h.get("side") in ("CE", "PE"):
            main_call = {"side": h["side"], "strike": h.get("strike"), "conf": h.get("conf_pct"),
                         "when": f"today {h.get('at', '')}".strip(), "stale": bool(h.get("premarket"))}
        else:
            from accounts.models import TradeSignal
            from django.utils import timezone as _tz

            ts = (TradeSignal.objects.filter(index=index.upper(), signal_type="MAIN", direction__in=["CE", "PE"])
                  .exclude(reason__startswith="[DUP-CONTRACT #").order_by("-generated_at").first())
            if ts:
                at = _tz.localtime(ts.generated_at)
                # Raw engine score (e.g. 91) is not a win chance — show the
                # engine's calibrated record instead (confidence_calibration).
                try:
                    from accounts.confidence_calibration import calibrate as _calib

                    _win = round(_calib(ts.strategy_source or "TREND", ts.generated_at, ts.vix)["p"] * 100)
                except Exception:
                    _win = None
                main_call = {"side": ts.direction, "strike": ts.strike, "win": _win,
                             "when": at.strftime("%a %d %b %H:%M"), "stale": at.date() != _tz.localdate()}
    except Exception:
        main_call = None

    try:
        from marketdata.holidays import is_trading_day as _is_td
    except Exception:
        _is_td = None

    sniper_list = []
    for s in snipers:
        # Weekend/holiday rows are rebuilt from the last session's data —
        # nothing to trade, so they only add noise for a buyer.
        if _is_td is not None and not _is_td(s.date):
            continue
        trades = s.trades.all()

        # DYNAMIC LIVE TRADES for today's record
        if s.date == today and live.get("spot"):
            dynamic_trades = []
            live_bias_to_use = live.get("bias") or s.bias
            for t in trades:
                # Re-calculate action based on live spot and live bias
                new_action = assign_action(t.side, s, live["spot"], live_bias_to_use)
                t.action = new_action
                t.is_live = True
                dynamic_trades.append(t)
            trades = dynamic_trades

        if side_filter:
            trades = [t for t in trades if t.side == side_filter]
        if min_conf:
            trades = [t for t in trades if t.confidence >= int(min_conf)]
        if search:
            trades = [
                t
                for t in trades
                if search.lower() in t.note.lower()
                or search.lower() in str(t.strike).lower()
            ]

        sniper_list.append({"sniper": s, "trades": trades})

    paginator = Paginator(sniper_list, 30)
    page_obj = paginator.get_page(request.GET.get("page"))

    return render(
        request,
        "sniper/sniper_dashboard.html",
        {
            "active_nav": "sniper",
            "page_obj": page_obj,
            "days": days,
            "index": index,
            "live": live,
            "main_call": main_call,
        },
    )


def sniper_api(request):
    index = request.GET.get("index", "NIFTY")
    req_date = datetime.strptime(
        request.GET.get("date", str(date.today())), "%Y-%m-%d"
    ).date()
    sniper = SniperLevel.objects.filter(index=index, date=req_date).first()
    if not sniper:
        sniper = compute_sniper_for_index(req_date, index=index)
    return JsonResponse(
        {
            "index": sniper.index,
            "date": str(sniper.date),
            "atm": sniper.atm,
            "sniper": sniper.sniper,
            "upper": sniper.upper,
            "lower": sniper.lower,
            "bias": sniper.bias,
        }
    )


# ==========================================================
# 🎯 INTRADAY SNIPER (first 5-minute candle strategy)
# ==========================================================
_CARD_INDEXES = ("NIFTY", "SENSEX", "BANKNIFTY")


def _intraday_sniper_payload(index):
    from sniper.intraday.engine import compute_intraday_sniper

    return compute_intraday_sniper(index)


@preview_for_non_pro
def sniper_intraday_card(request, index="NIFTY"):
    """Server-rendered Intraday Sniper signal card (polled by JS)."""
    index = request.GET.get("index", index).upper()
    if index not in _CARD_INDEXES:
        index = "NIFTY"
    payload = _intraday_sniper_payload(index)
    return render(
        request,
        "sniper/intraday_sniper_card.html",
        {
            "active_nav": "sniper",
            "index": index,
            "card_indexes": _CARD_INDEXES,
            "p": payload,
            "provisional_on": bool(payload["focus_rules"]["provisional_enabled"]),
        },
    )


@__import__("marketdata.live_lock", fromlist=["x"]).locked_json("sniper")
def sniper_intraday_api(request):
    """JSON endpoint for the Intraday Sniper strategy card."""
    index = request.GET.get("index", "NIFTY").upper()
    if index not in _CARD_INDEXES:
        index = "NIFTY"
    payload = _intraday_sniper_payload(index)
    return JsonResponse(payload)
