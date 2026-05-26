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
    idx = "BANKNIFTY" if symbol == "BANKNIFTY" else "NIFTY"
    option_data, underlying, _, _, _, _, _ = _fetch_oc(index=idx)
    # Convert synthetic format to NSE-style records expected by sniper
    nse_style = []
    for row in option_data:
        nse_style.append({
            "strikePrice": row["strikePrice"],
            "CE": {"openInterest": row["call_oi"], "impliedVolatility": row["call_iv"]},
            "PE": {"openInterest": row["put_oi"],  "impliedVolatility": row["put_iv"]},
        })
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
def compute_sniper_for_index(record_date=None, index="NIFTY"):
    today = date.today()
    record_date = record_date or today
    logger.info(f"🔄 Computing sniper for {index} ({record_date})")

    try:
        if index == "SENSEX":
            close_price = fetch_sensex_close()
            if not close_price:
                logger.warning("⚠ SENSEX value unavailable, skipping.")
                return None
            step = 100
            atm = round(close_price / step) * step
            sniper_val = 100
            bias = "Bullish" if close_price > atm else "Bearish"

        else:
            close_price, option_data = fetch_option_chain_for_sniper(index)
            step = 100 if index == "BANKNIFTY" else 50
            atm = round(close_price / step) * step

            nearest = sorted(option_data, key=lambda x: abs(x["strikePrice"] - atm))[:21]
            total_call_oi = sum((r.get("CE") or {}).get("openInterest", 0) for r in nearest)
            total_put_oi = sum((r.get("PE") or {}).get("openInterest", 0) for r in nearest)
            total_call_iv = sum((r.get("CE") or {}).get("impliedVolatility", 0) for r in nearest if r.get("CE"))
            total_put_iv = sum((r.get("PE") or {}).get("impliedVolatility", 0) for r in nearest if r.get("PE"))
            total_call_iv = total_call_iv / max(1, len(nearest))
            total_put_iv = total_put_iv / max(1, len(nearest))
            iv_weight = abs(total_call_iv - total_put_iv)
            oi_ratio = total_call_oi / (total_put_oi + 1) if total_put_oi else 1
            sniper_val = round((iv_weight * 3) + (abs(oi_ratio - 1) * 80), 2)
            sniper_val = max(25, min(sniper_val, 300))
            if oi_ratio > 1.15:
                bias = "Bearish"
            elif oi_ratio < 0.85:
                bias = "Bullish"
            else:
                bias = "Neutral"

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

        SniperTrade.objects.filter(sniper=sniper).delete()
        for side in ["CE", "PE"]:
            action = assign_action(side, sniper, close_price, bias)
            SniperTrade.objects.create(
                sniper=sniper,
                side=side,
                strike=atm,
                entry=round(sniper_val / 2, 2),
                stoploss=round(sniper_val * 0.3, 2),
                target1=round(sniper_val, 2),
                target2=round(sniper_val * 1.5, 2),
                confidence=90 if "Buy" in action else 60,
                note="Favoured" if "Buy" in action else "Avoid",
                action=action,
            )

        logger.info(f"✅ {index} sniper updated: close={close_price}, sniper={sniper_val}, bias={bias}")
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
    """Update NIFTY, BANKNIFTY, SENSEX together."""
    today = record_date or date.today()
    indexes = ["NIFTY", "BANKNIFTY", "SENSEX"]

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
@login_required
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

    snipers = SniperLevel.objects.filter(
        index=index, date__gte=date.today() - timedelta(days=days)
    ).order_by("-date")

    sniper_list = []
    for s in snipers:
        trades = s.trades.all()
        if side_filter:
            trades = trades.filter(side=side_filter)
        if min_conf:
            trades = trades.filter(confidence__gte=min_conf)
        if search:
            trades = trades.filter(Q(note__icontains=search) | Q(strike__icontains=search))
        sniper_list.append({"sniper": s, "trades": trades})

    paginator = Paginator(sniper_list, 30)
    page_obj = paginator.get_page(request.GET.get("page"))

    # Live context from cache
    live = {}
    try:
        from optionchain.data_cache import get as dc_get
        cached = dc_get(index) or {}
        sig = cached.get("signal") or {}
        live = {
            "spot":      cached.get("spot"),
            "atm":       cached.get("atm"),
            "pcr":       cached.get("pcr"),
            "direction": sig.get("direction", "WAIT"),
            "confidence": sig.get("confidence_label", "LOW"),
            "premium":   sig.get("premium"),
            "sl":        sig.get("sl"),
            "t1":        sig.get("t1"),
            "t2":        sig.get("t2"),
            "ce_wall":   cached.get("ce_wall"),
            "pe_wall":   cached.get("pe_wall"),
        }
    except Exception:
        pass

    return render(request, "sniper/sniper_dashboard.html",
                  {"active_nav": "sniper", "page_obj": page_obj, "days": days,
                   "index": index, "live": live})

def sniper_api(request):
    index = request.GET.get("index", "NIFTY")
    req_date = datetime.strptime(request.GET.get("date", str(date.today())), "%Y-%m-%d").date()
    sniper = SniperLevel.objects.filter(index=index, date=req_date).first()
    if not sniper:
        sniper = compute_sniper_for_index(req_date, index=index)
    return JsonResponse({
        "index": sniper.index,
        "date": str(sniper.date),
        "atm": sniper.atm,
        "sniper": sniper.sniper,
        "upper": sniper.upper,
        "lower": sniper.lower,
        "bias": sniper.bias,
    })
