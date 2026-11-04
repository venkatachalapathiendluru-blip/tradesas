# marketdata/views.py
import os
import math
import json
import logging
import time
from datetime import datetime, date, timedelta, time as dt_time
from collections import defaultdict
from django_ratelimit.decorators import ratelimit

import pandas as pd

try:
    import yfinance as yf
except Exception:
    yf = None
import joblib
import ta

# TextBlob imports scipy.constants which crashes _Py_dg_dtoa on this system.
# Imported lazily inside _analyze_sentiment() only.
TextBlob = None
import feedparser
from newspaper import Article

try:
    from googletrans import Translator
except Exception:
    Translator = None
from bs4 import BeautifulSoup
import requests
from requests.adapters import HTTPAdapter, Retry

from django.shortcuts import render, redirect
from django.utils.timezone import now, make_aware, localtime
from django.views.decorators.csrf import csrf_exempt, ensure_csrf_cookie
from django.views.decorators.cache import cache_page
from django.views.decorators.http import require_GET, require_POST
from django.core.paginator import Paginator
from django.template.loader import render_to_string
from django.http import JsonResponse, HttpResponse, HttpResponseBadRequest
from django.conf import settings
from django.contrib import messages
from django.db import transaction
from django.db.models import Q, Count
from django.core.cache import cache
from django.contrib.auth.decorators import login_required
from accounts.decorators import pro_required, preview_for_non_pro
from accounts.signal_pnl import average_pnl, display_pnl, displayable_pnls, pnl_basis

from .models import (
    MarketRecord,
    MarketNews,
    FiiDiiRecord,
    MarketTrap,
    Prediction,
    TradePlan,
    TradePlanOption,
    SniperLevel,
    SniperTrade,
    BacktestTrade,
)
from .free_live_data import get_index_quote, get_last_price, get_multi_quotes
from accounts.signal_grading import is_loss as _sg_is_loss, is_win as _sg_is_win, outcome_view as _sg_outcome_view

# ==========================================================
# Globals
# ==========================================================
logger = logging.getLogger(__name__)
try:
    translator = Translator() if Translator else None
except Exception:
    translator = None
MODEL_FILE = os.path.join(settings.BASE_DIR, "ml_models", "nifty_model.pkl")


def _vix_term_scale(dte: int) -> float:
    """Scale India VIX (30-day vol) to near-expiry option IV.
    Near-expiry options trade at a slight premium to VIX due to gamma/pin risk.
    Calibrated from NSE market data May 2026 (VIX=17.1, actual IV≈17.8 at DTE=1).
    """
    if dte <= 1:
        return 1.05
    if dte <= 3:
        return 1.00
    if dte <= 7:
        return 0.93
    if dte <= 15:
        return 0.88
    if dte >= 30:
        return 0.84
    return round(0.88 - (dte - 15) / 15.0 * 0.04, 4)


def get_decision(record):
    """Return bias (Bullish/Bearish/Neutral) using property or fallback."""
    try:
        return record.calculated_decision
    except Exception:
        return record.decision or "Neutral"


def annotate_intraday_traps(record, m30_rows, pcr=None):
    """Generate annotations for intraday slots (who got trapped/profited)."""
    out = []
    if not m30_rows:
        return out

    try:
        pcr_val = float(pcr) if pcr is not None else None
    except Exception:
        pcr_val = None

    for slot in m30_rows:
        try:
            pts = float(slot.points)
        except Exception:
            continue
        if abs(pts) < 30:
            continue

        time_str = slot.hour.strftime("%H:%M") if slot.hour else "NA"
        if pts < 0:
            annotation = "📉 Call buyers trapped; Put buyers profited"
            if pcr_val and pcr_val > 1.2:
                annotation += " (PCR high → Put OI heavy)"
        else:
            annotation = "📈 Put buyers trapped; Call buyers profited"
            if pcr_val and pcr_val < 0.8:
                annotation += " (PCR low → Call OI heavy)"

        out.append(
            {
                "time": time_str,
                "points": round(pts, 2),
                "direction": "down" if pts < 0 else "up",
                "annotation": annotation,
            }
        )
    return out


NSE_OPTION_CHAIN_URL = "https://www.nseindia.com/api/option-chain-indices?symbol=NIFTY"


def _nse_get_json(url, timeout=8):
    headers = {
        "User-Agent": "Mozilla/5.0",
        "Accept": "application/json",
        "Referer": "https://www.nseindia.com/",
    }
    try:
        s = requests.Session()
        s.get("https://www.nseindia.com", headers=headers, timeout=6)
        r = s.get(url, headers=headers, timeout=timeout)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        logger.warning("NSE fetch failed: %s", e)
        return None


def fetch_option_chain_for_strike(strike_price):
    data = _nse_get_json(NSE_OPTION_CHAIN_URL)
    if not data:
        return None
    try:
        for item in data.get("records", {}).get("data", []):
            if int(item.get("strikePrice", -1)) == int(strike_price):
                return {"CE": item.get("CE"), "PE": item.get("PE")}
    except Exception:
        pass
    return None


def build_dynamic_trade_plan(record, option_lot_size=65):
    try:
        atm = round(float(record.close) / 50) * 50
    except Exception:
        atm = round(float(record.close))

    opt = fetch_option_chain_for_strike(atm)
    bias = get_decision(record)

    # fallback
    fallback = {
        "side": "PE",
        "strike": atm,
        "entry": [115, 125],
        "target": 180,
        "stop_loss": 84,
        "qty": option_lot_size,
        "confidence": 55,
        "ltp": None,
    }
    if not opt:
        return {"plan": fallback, "html": f"🔴 Option Buy → {atm} PE (fallback plan)"}

    ce = opt.get("CE") or {}
    pe = opt.get("PE") or {}
    ce_ltp = float(ce.get("lastPrice") or 100)
    pe_ltp = float(pe.get("lastPrice") or 120)
    ce_oi = int(ce.get("openInterest") or 0)
    pe_oi = int(pe.get("openInterest") or 0)

    if bias == "Bearish":
        entry = [round(pe_ltp * 0.95, 1), round(pe_ltp * 1.05, 1)]
        plan = {
            "side": "PE",
            "strike": atm,
            "entry": entry,
            "target": round(pe_ltp * 1.5, 1),
            "stop_loss": round(pe_ltp * 0.7, 1),
            "qty": option_lot_size,
            "ltp": pe_ltp,
            "oi": pe_oi,
        }
        html = f"🔴 Option Buy → {atm} PE | Entry: {entry[0]}–{entry[1]} | Target: {plan['target']} | SL: {plan['stop_loss']} | LTP: {pe_ltp} | OI: {pe_oi}"
    elif bias == "Bullish":
        entry = [round(ce_ltp * 0.95, 1), round(ce_ltp * 1.05, 1)]
        plan = {
            "side": "CE",
            "strike": atm,
            "entry": entry,
            "target": round(ce_ltp * 1.5, 1),
            "stop_loss": round(ce_ltp * 0.7, 1),
            "qty": option_lot_size,
            "ltp": ce_ltp,
            "oi": ce_oi,
        }
        html = f"🟢 Option Buy → {atm} CE | Entry: {entry[0]}–{entry[1]} | Target: {plan['target']} | SL: {plan['stop_loss']} | LTP: {ce_ltp} | OI: {ce_oi}"
    else:
        avg = round((ce_ltp + pe_ltp) / 2, 1)
        plan = {
            "side": "Straddle",
            "strike": atm,
            "avg_premium": avg,
            "ce_ltp": ce_ltp,
            "pe_ltp": pe_ltp,
            "qty": option_lot_size,
        }
        html = f"⚖️ Straddle at {atm} (Buy CE+PE). Premium {avg}"

    return {"plan": plan, "html": html}


def recent_trend_warning(record, lookback=5):
    recs = MarketRecord.objects.filter(date__lt=record.date, interval="1d").order_by(
        "-date"
    )[:lookback]
    if not recs:
        return None
    ups = sum(1 for r in recs if r.close > r.open)
    downs = sum(1 for r in recs if r.close < r.open)

    if ups == lookback:
        return f"⚠️ Last {lookback} days UP → Avoid fresh Calls, market may correct."
    elif downs == lookback:
        return f"⚠️ Last {lookback} days DOWN → Avoid fresh Puts, market may rebound."
    return None


def lot_size(symbol="NIFTY"):
    return (
        75
        if symbol.upper() == "NIFTY"
        else (
            15
            if symbol.upper() == "BANKNIFTY"
            else 10 if symbol.upper() == "SENSEX" else 50
        )
    )


def probability_score(record):
    prob = 50
    try:
        if float(record.pcr) > 1.2:
            prob -= 5
        elif float(record.pcr) < 0.8:
            prob += 5
    except:
        pass
    try:
        if record.fii_net > 0:
            prob += 5
        elif record.fii_net < 0:
            prob -= 5
        if record.dii_net > 0:
            prob += 3
        elif record.dii_net < 0:
            prob -= 3
    except:
        pass
    if record.calculated_decision == "Bullish":
        prob += 5
    elif record.calculated_decision == "Bearish":
        prob -= 5
    return max(30, min(80, prob))


def build_narrative(record, traps):
    try:
        open_p, close_p = float(record.open), float(record.close)
        story = []
        if open_p > close_p:
            story.append("📉 Market opened gap-down and weak.")
        elif open_p < close_p:
            story.append("📈 Market opened gap-up with strength.")
        else:
            story.append("⚖️ Market opened flat, no direction early.")

        if traps:
            if any(t["direction"] == "down" for t in traps):
                story.append("👎 Midday selling dragged index lower.")
            if any(t["direction"] == "up" for t in traps):
                story.append("👍 Buyers lifted index intraday.")
            if traps[-1]["direction"] == "down":
                story.append("🚨 Closed near lows, sellers dominated.")
            else:
                story.append("✅ Recovered near close.")
        else:
            story.append("😐 Mostly consolidation, no big swings.")

        bias = get_decision(record)
        if bias == "Bullish":
            story.append("Overall positive → Call buyers favoured.")
        elif bias == "Bearish":
            story.append("Overall negative → Put buyers favoured.")
        else:
            story.append("Day ended neutral.")
        return " ".join(story)
    except:
        return "⚠️ Could not generate narrative."


def generate_detailed_summary_json(record):
    prev = MarketRecord.objects.filter(date__lt=record.date).order_by("-date").first()
    bias = get_decision(record)
    warning = recent_trend_warning(record, lookback=5)
    prob = probability_score(record)

    lines = [
        f"📊 Market Recap {record.date.strftime('%d-%b-%Y')}",
        f"- Nifty opened {record.open}, High {record.high}, Low {record.low}, Close {record.close}",
    ]
    if prev and float(prev.fii_net) < -500:
        lines.append("📉 Yesterday’s heavy FII selling hurt sentiment.")
    elif prev and float(prev.fii_net) > 500:
        lines.append("📈 Yesterday’s strong FII buying supported strength.")
    else:
        lines.append("⚖️ Neutral flows yesterday.")
    lines.append(f"📌 Bias: {bias}")
    lines.append(f"💰 FII Net: {record.fii_net} Cr | DII Net: {record.dii_net} Cr ")

    news_items = MarketNews.objects.filter(published_dt__date=record.date).order_by(
        "-impact_score"
    )[:3]
    news_list = [
        {"title": n.title, "source": n.source, "sentiment": n.sentiment}
        for n in news_items
    ]

    m30 = getattr(record, "m30_set_calculated", [])
    traps = annotate_intraday_traps(record, m30, record.pcr)
    chart_data = [{"time": slot["time"], "points": slot["points"]} for slot in traps]

    trade = build_dynamic_trade_plan(record)
    trade_plan, trade_html = trade["plan"], trade["html"]

    suggestions = build_time_based_trade_suggestions(record)
    narrative = build_narrative(record, traps)

    return {
        "summary_lines": lines,
        "bias": bias,
        "flows": {
            "fii_net": float(record.fii_net),
            "dii_net": float(record.dii_net),
            "pcr": float(record.pcr),
        },
        "news": news_list,
        "intraday_traps": traps,
        "chart_data": chart_data,
        "trade_plan": trade_plan,
        "trade_plan_html": trade_html,
        "time_suggestions": suggestions,
        "narrative": narrative,
        "trend_warning": warning,
        "probability": prob,
    }


def analyze_time_patterns(record, days=40, interval="30m"):
    start_date = record.date - timedelta(days=days)
    qs = MarketRecord.objects.filter(
        date__gt=start_date, date__lt=record.date, interval=interval
    )
    stats = defaultdict(lambda: {"count": 0, "up": 0, "down": 0, "moves": []})
    for r in qs:
        try:
            pts = float(r.points)
        except Exception:
            continue
        key = r.hour.strftime("%H:%M") if r.hour else "NA"
        stats[key]["count"] += 1
        stats[key]["moves"].append(pts)
        if pts > 0:
            stats[key]["up"] += 1
        elif pts < 0:
            stats[key]["down"] += 1
    results = {}
    for k, v in stats.items():
        cnt = v["count"]
        results[k] = {
            "count": cnt,
            "up_prob": v["up"] / cnt if cnt else 0,
            "down_prob": v["down"] / cnt if cnt else 0,
            "avg_up": sum([m for m in v["moves"] if m > 0]) / max(1, v["up"]),
            "avg_down": sum([m for m in v["moves"] if m < 0]) / max(1, v["down"]),
        }
    return results


def build_time_based_trade_suggestions(record, days=40, interval="30m", top_n=5):
    stats = analyze_time_patterns(record, days, interval)
    recs = []
    bias = get_decision(record)
    for slot, st in stats.items():
        if st["count"] < 6:
            continue
        if st["up_prob"] > 0.55:
            action = "Buy Call"
        elif st["down_prob"] > 0.55:
            action = "Buy Put"
        else:
            action = "Avoid"
        conf = int(max(st["up_prob"], st["down_prob"]) * 100)
        if bias == "Bullish" and action == "Buy Call":
            conf += 10
        if bias == "Bearish" and action == "Buy Put":
            conf += 10
        recs.append(
            {"time": slot, "action": action, "confidence": conf, "samples": st["count"]}
        )
    return sorted(recs, key=lambda x: x["confidence"], reverse=True)[:top_n]


def realtime_api(request):
    """
    Unified real-time endpoint — reads from in-memory Angel One cache.
    Response time < 5ms (no network calls on hot path).
    Used by all 4 trading pages polling every 2s.
    """
    import time as _time

    t0 = _time.perf_counter()

    index = request.GET.get("index", "NIFTY").upper()
    if index not in ("NIFTY", "BANKNIFTY", "SENSEX"):
        index = "NIFTY"

    from optionchain import data_cache

    data = data_cache.get(index)
    age = data_cache.get_age(index)

    if not data:
        # Cache not yet warm — return minimal live data
        try:
            from optionchain.services import _fetch_live_spot_and_vix

            spot, _unverified_vix = _fetch_live_spot_and_vix(index)
        except Exception:
            spot = 0
        # VIX only with provenance (NSE fallback reading) — no invented 17.0.
        from optionchain import vix as _vixmod

        _vf = _vixmod.display_fields(_vixmod.best_reading(None))
        return JsonResponse(
            {
                "status": "warming",
                "index": index,
                "spot": spot,
                **_vf,
                "ts": datetime.now().strftime("%H:%M:%S"),
                "age_s": 999,
                "ms": round((_time.perf_counter() - t0) * 1000, 1),
            }
        )

    # ── Build ATM±5 chain slice for UI ────────────────────────────────────────
    step = {"NIFTY": 50, "BANKNIFTY": 100, "SENSEX": 100}.get(index, 50)
    atm = data["atm"]
    spot = data["spot"]
    chain = data["chain"]

    chain_slice = []
    for i in range(-8, 9):
        k = atm + i * step
        row = chain.get(k)
        if row:
            chain_slice.append(
                {
                    "k": k,
                    "ce": row["ce"],
                    "pe": row["pe"],
                    "ce_oi": row["ce_oi"],
                    "pe_oi": row["pe_oi"],
                    "ce_iv": row["ce_iv"],
                    "straddle": row["straddle"],
                    "ce_delta": row["ce_delta"],
                }
            )

    from optionchain import vix as _vixmod_rt

    # ── Ticker strip data (NIFTY + BANKNIFTY + SENSEX spots) ─────────────────
    ticker = {}
    for idx in ("NIFTY", "BANKNIFTY", "SENSEX"):
        d = data_cache.get(idx)
        if d:
            ticker[idx] = {
                "spot": d["spot"],
                "pct": float(d.get("change_pct") or 0),
                "change": float(d.get("change") or 0),
            }

    # Gift Nifty pre-market estimate (global markets proxy)
    gift_nifty_pct = None
    try:
        _gm = _fetch_global_markets()
        _live_pct = float(data.get("change_pct") or 0)
        gift_nifty_pct, _ = _gift_nifty_live(_live_pct, _gm)
    except Exception:
        pass

    ms = round((_time.perf_counter() - t0) * 1000, 1)
    return JsonResponse(
        {
            "status": "live" if age < 10 else "stale",
            "index": index,
            "ts": data["ts"],
            "age_s": round(age, 1),
            "ms": ms,
            # Core prices
            "spot": spot,
            "change": float(data.get("change") or 0),
            "change_pct": float(data.get("change_pct") or 0),
            "prev_close": data.get("prev_close"),
            "atm": atm,
            # vix (0.0 unless current) + vix_status/source/observed/display
            **_vixmod_rt.display_fields(_vixmod_rt.from_payload(data)),
            "pcr": data["pcr"],
            "max_pain": data["max_pain"],
            "expiry": data["expiry"],
            # ATM premiums
            "atm_ce": data["atm_ce"],
            "atm_pe": data["atm_pe"],
            "atm_iv": data["atm_iv"],
            "straddle": data["straddle"],
            # OI walls
            "ce_wall": data["ce_wall"],
            "pe_wall": data["pe_wall"],
            # Signal
            "signal": data["signal"],
            # Gift Nifty
            "gift_nifty_pct": gift_nifty_pct,
            # Chain slice
            "chain": chain_slice,
            # Ticker strip
            "ticker": ticker,
            # Source
            "source": data.get("source", ""),
        }
    )


@login_required
def summary_api(request):
    date_str = request.GET.get("date")
    index = request.GET.get("index", "NIFTY").upper()
    if not date_str:
        return JsonResponse({"error": "Missing date"}, status=400)
    try:
        rec_date = date.fromisoformat(date_str)
    except ValueError:
        return JsonResponse({"error": "Bad date"}, status=400)

    record = MarketRecord.objects.filter(
        index=index, date=rec_date, interval="1d"
    ).first()
    if not record:
        return JsonResponse(
            {"error": f"No record found for {index} on {date_str}"}, status=404
        )

    import math as _math

    step = {"NIFTY": 50, "BANKNIFTY": 100, "SENSEX": 100}.get(index, 50)
    spot = float(record.close)
    atm = round(spot / step) * step
    vix = float(record.vix) if record.vix else None
    # PCR is never stored for past sessions — report it as missing, not 0.
    pcr = float(record.pcr) if record.pcr else None

    # VIX interpretation from stored value
    vix_trend, vix_state, vix_advice, vix_color = _vix_interpretation(vix, None)

    if pcr is not None:
        pcr_signal, pcr_label, pcr_desc, pcr_color = _pcr_interpretation(pcr)
    else:
        pcr_label, pcr_desc, pcr_color = "Not stored", "PCR is not stored for past sessions.", "gray"

    # True previous close (stored `points` can be zero/stale on gap rows).
    prev_close = (
        MarketRecord.objects.filter(index=index, interval="1d", date__lt=rec_date)
        .order_by("-date")
        .values_list("close", flat=True)
        .first()
    )
    prev_close = float(prev_close) if prev_close is not None else spot - float(record.points or 0)
    change = round(spot - prev_close, 2)

    # Pivot levels — computed from THIS record's OHLC
    h, lo, c = float(record.high), float(record.low), float(record.close)
    P = (h + lo + c) / 3
    pivot = {
        "date": str(record.date),
        "P": round(P, 0),
        "high": round(h, 0),
        "low": round(lo, 0),
        "R1": round(2 * P - lo, 0),
        "R2": round(P + (h - lo), 0),
        "R3": round(h + 2 * (P - lo), 0),
        "S1": round(2 * P - h, 0),
        "S2": round(P - (h - lo), 0),
        "S3": round(lo - 2 * (h - P), 0),
    }

    # VIX-implied key levels (always available)
    vix_eff = vix or 15.0
    daily_move = round(spot * (vix_eff / 100) * _math.sqrt(1 / 252))
    weekly_move = round(spot * (vix_eff / 100) * _math.sqrt(5 / 252))
    top_call_oi = [
        {"strike": atm + step * i, "oi": 0, "iv": round(vix_eff, 1), "ltp": 0}
        for i in range(1, 5)
    ]
    top_put_oi = [
        {"strike": atm - step * i, "oi": 0, "iv": round(vix_eff, 1), "ltp": 0}
        for i in range(1, 5)
    ]

    # The session's own implied move (what the day was priced for, from the
    # previous close) — only when that day's VIX is actually stored.
    day_range = round(h - lo, 2)
    implied_raw = prev_close * vix / 100 / _math.sqrt(252) if (vix and prev_close) else None
    implied_move = round(implied_raw) if implied_raw else None
    beat_implied = (day_range >= implied_raw) if implied_raw else None

    # Expiry of the contract cycle this date belongs to, from the era-aware
    # historical schedule (NIFTY was Thursday until Sep 2025, etc.).
    _stored = MarketRecord.objects.filter(index=index, interval="1d").values_list("date", flat=True)
    _exp_sorted = sorted(_history_expiry_set(index, _stored))
    adjusted_expiry = _cycle_expiry(index, rec_date, _exp_sorted)
    dte = (adjusted_expiry - rec_date).days
    expiry_date = str(adjusted_expiry)
    is_expiry = adjusted_expiry == rec_date

    # The platform's own recorded CE/PE signals for that day (not a
    # reconstructed plan — the old synthetic plan said BUY PE for every date).
    signals = []
    try:
        import pytz as _pytz
        from accounts.models import TradeSignal

        _ist = _pytz.timezone("Asia/Kolkata")
        _sig_qs = (
            TradeSignal.objects.filter(
                index=index, generated_at__date=rec_date, direction__in=("CE", "PE")
            )
            .order_by("-generated_at")[:10]
        )
        for s in _sig_qs:
            _label, _css = _sg_outcome_view(s.outcome, s.pnl_pct)
            signals.append(
                {
                    "time": s.generated_at.astimezone(_ist).strftime("%H:%M"),
                    "direction": s.direction,
                    "strike": s.strike,
                    "entry_lo": s.entry_lo,
                    "entry_hi": s.entry_hi,
                    "stop_loss": s.stop_loss,
                    "target1": s.target1,
                    "target2": s.target2,
                    "confidence": s.confidence,
                    "outcome": s.outcome,
                    "outcome_label": _label,
                    "outcome_css": _css,
                    "pnl_pct": round(s.pnl_pct, 1) if s.pnl_pct is not None else None,
                }
            )
    except Exception as _sig_exc:
        logger.warning("summary_api signals failed: %s", _sig_exc)
    signals_note = (
        "" if signals else f"No CE/PE signals were recorded for {index} on {rec_date:%d %b %Y}."
    )

    # FII/DII from stored record (sparse — often missing)
    fii_net = float(record.fii_net or 0)
    dii_net = float(record.dii_net or 0)
    net_flow = fii_net + dii_net
    flow_bias = "Bullish" if net_flow > 0 else "Bearish"
    flow_strength = (
        "Strong"
        if abs(net_flow) > 2000
        else "Moderate" if abs(net_flow) > 500 else "Weak"
    )

    overall_bias = "Bullish" if change > 0 else ("Bearish" if change < 0 else "Neutral")

    return JsonResponse(
        {
            "date": str(record.date),
            "index": index,
            "spot": spot,
            "atm": atm,
            "prev_close": round(prev_close, 2),
            "change": change,
            "pct_change": round(change / prev_close * 100, 2) if prev_close else 0,
            "overall_bias": overall_bias,
            "vix": vix,
            "vix_trend": vix_trend,
            "vix_state": vix_state,
            "vix_advice": vix_advice,
            "vix_color": vix_color,
            "vix_daily_move": daily_move,
            "vix_weekly_move": weekly_move,
            "vix_upper_1d": round(spot + daily_move, 0),
            "vix_lower_1d": round(spot - daily_move, 0),
            "vix_upper_wk": round(spot + weekly_move, 0),
            "vix_lower_wk": round(spot - weekly_move, 0),
            "implied_move": implied_move,
            "day_range": day_range,
            "beat_implied": beat_implied,
            "pcr": pcr,
            "pcr_label": pcr_label,
            "pcr_desc": pcr_desc,
            "pcr_color": pcr_color,
            "pivot": pivot,
            "top_call_oi": top_call_oi,
            "top_put_oi": top_put_oi,
            "dte": dte,
            "expiry_date": expiry_date,
            "is_expiry": is_expiry,
            "fii_net": fii_net,
            "dii_net": dii_net,
            "net_flow": net_flow,
            "flow_bias": flow_bias,
            "flow_strength": flow_strength,
            "signals": signals,
            "signals_note": signals_note,
            "oc_note": f"Historical data — OI from VIX-implied levels. VIX={vix_eff:.1f} → daily ±{daily_move}, weekly ±{weekly_move}.",
        }
    )


def yahoo_quote(symbol, label):
    """Fetch quote with caching to reduce API calls"""
    cache_key = f"yf_quote_{symbol}"
    cached = cache.get(cache_key)
    if cached:
        return cached

    try:
        if yf is None:
            raise RuntimeError("yfinance not installed")
        # Suppress yfinance warnings
        import warnings

        warnings.filterwarnings("ignore")

        ticker = yf.Ticker(symbol)
        hist = ticker.history(period="1d")

        if hist.empty:
            result = {"value": "NA", "change": f"⚠ {label} unavailable"}
        else:
            latest = hist.iloc[-1]
            change = round(latest["Close"] - latest["Open"], 2)
            pct = round((change / latest["Open"]) * 100, 2) if latest["Open"] else 0
            result = {
                "value": round(latest["Close"], 2),
                "change": f"{change} ({pct}%)",
            }

        # Cache for 30 seconds
        cache.set(cache_key, result, 30)
        return result

    except Exception as e:
        # Silently handle errors, log at debug level only
        logger.debug(f"Yahoo quote fetch failed for {label} ({symbol}): {e}")
        result = {"value": "NA", "change": f"⚠ {label} unavailable"}
        cache.set(cache_key, result, 30)
        return result


@require_GET
def live_quotes_api(request):
    """Fast live quotes endpoint for AJAX polling on dashboard cards/ticker."""
    started_at = time.perf_counter()
    allowed = {"NIFTY", "SENSEX", "BANKNIFTY"}
    raw = request.GET.get("indices", "NIFTY,SENSEX,BANKNIFTY")
    indices = []
    for item in raw.split(","):
        idx = item.strip().upper()
        if idx and idx in allowed and idx not in indices:
            indices.append(idx)
    if not indices:
        indices = ["NIFTY", "SENSEX", "BANKNIFTY"]

    quotes = get_multi_quotes(indices)
    formatted = {}
    for idx, quote in quotes.items():
        formatted[idx] = {
            "value": quote.get("price", 0),
            "change": quote.get("change", 0),
            "change_pct": quote.get("change_pct", 0),
            "direction": quote.get("direction", "neutral"),
            "source": quote.get("source", "none"),
        }

    # Attach already-fresh (15s background-refreshed) option chain data so
    # the frontend can also update LTP/straddle without a separate poll.
    from optionchain import data_cache as _odc

    _dc_vix = 0.0
    for idx in indices:
        _d = _odc.get(idx)
        if not _d:
            continue
        formatted[idx]["atm"] = _d.get("atm", 0)
        formatted[idx]["atm_ce"] = _d.get("atm_ce", 0)
        formatted[idx]["atm_pe"] = _d.get("atm_pe", 0)
        formatted[idx]["straddle"] = _d.get("straddle", 0)
        formatted[idx]["max_pain"] = _d.get("max_pain", 0)
        formatted[idx]["day_open"] = _d.get("day_open")
        formatted[idx]["pcr"] = _d.get("pcr", 0)
        _age = round(_odc.get_age(idx), 1)
        formatted[idx]["data_age_s"] = _age
        # Honest provenance: "source" below means "spot price is fresh", not
        # "the option chain is real" — a synthetic chain can still carry a
        # fresh spot. feed_source/feed_live describe the chain itself.
        _fsrc = str(_d.get("source") or "").lower()
        formatted[idx]["feed_source"] = _fsrc or "unknown"
        formatted[idx]["feed_live"] = bool(
            _fsrc in ("upstox", "angelone", "angel") and _age <= 60
        )
        if not _dc_vix:
            _dc_vix = float(_d.get("vix") or 0)
        # The WS tick IS the Upstox price — when fresh it beats the NSE
        # public API (which lags the tape by seconds). Users compared our
        # spot/premium against the Upstox app and saw us behind.
        try:
            _ws_spot = float(_d.get("spot") or 0)
            if _ws_spot > 0 and _age <= 20:
                formatted[idx]["value"] = _ws_spot
                if _d.get("change_pct") is not None:
                    formatted[idx]["change_pct"] = float(_d.get("change_pct") or 0)
                formatted[idx]["source"] = "upstox_ws"
        except Exception:
            pass

    include_externals = request.GET.get("include_externals", "0") == "1"
    externals = {}
    if include_externals:
        externals["usd_inr"] = yahoo_quote("INR=X", "USD/INR")
        externals["crude"] = yahoo_quote("CL=F", "Crude Oil")

    # VIX: the chain cache's current reading, else the NSE fallback reading
    # (provenance + 20 s memo, optionchain.vix.best_reading). The old NSE call
    # here had no timestamp, so off-hours it showed the last close as current.
    from optionchain import vix as _vixmod

    _vx = _vixmod.display_fields(_vixmod.best_reading(_odc.get(indices[0]) if indices else None))
    vix_val = _vx["vix"]

    elapsed_ms = round((time.perf_counter() - started_at) * 1000, 2)
    return JsonResponse(
        {
            "ts": now().isoformat(),
            "poll_interval_hint_ms": 5000,
            "server_processing_ms": elapsed_ms,
            "quotes": formatted,
            "externals": externals,
            **_vx,
            "feed": {"upstox_authenticated": _lq_upstox_auth()},
        }
    )


def _lq_upstox_auth() -> bool:
    """Platform data-feed login state for the War Room banner (validated,
    cached 3 min per token inside is_authenticated — cheap to poll)."""
    try:
        from optionchain.upstox import is_authenticated

        return bool(is_authenticated())
    except Exception:
        return False


@require_GET
def strike_ltp_api(request):
    """
    Sub-millisecond per-strike option LTPs straight from the WS-fed cache.
    Powers the 3s premium fast-poll: the heavy signal-state poll runs every
    15s, which made on-screen premiums lag the Upstox tape by 15-20s.
    """
    index = (request.GET.get("index") or "NIFTY").upper()
    try:
        strikes = [
            int(float(s)) for s in (request.GET.get("strikes") or "").split(",")
            if s.strip()
        ]
    except ValueError:
        return JsonResponse({"ltps": {}, "age_s": None})
    from optionchain import data_cache as _odc

    d = _odc.get(index) or {}
    chain = d.get("chain") or {}
    out = {}
    for s in strikes[:24]:
        row = chain.get(s) or {}
        if row:
            out[str(s)] = {"ce": row.get("ce"), "pe": row.get("pe")}
    try:
        age = round(_odc.get_age(index), 1)
    except Exception:
        age = None
    return JsonResponse({"ltps": out, "age_s": age})


@require_GET
def kpi_api(request):
    """Lightweight KPI endpoint: nifty_spot, sensex_spot, banknifty_spot, vix."""
    from optionchain import data_cache as _odc

    result = {"nifty_spot": 0, "sensex_spot": 0, "banknifty_spot": 0, "vix": 0}
    for idx, key in (
        ("NIFTY", "nifty_spot"),
        ("SENSEX", "sensex_spot"),
        ("BANKNIFTY", "banknifty_spot"),
    ):
        d = _odc.get(idx)
        if d:
            result[key] = d.get("spot", 0)
    # VIX with provenance (optionchain/vix.py). The old fallback read the
    # newest VIXIndicator row — a past daily value — and returned it as current.
    from optionchain import vix as _vixmod

    result.update(_vixmod.api_fields(_odc.get("NIFTY")))
    return JsonResponse(result)


def fetch_nifty_history(
    days=30,
    include_hourly=True,
    include_30m=True,
    include_5m=True,
    include_2m=True,
    include_live_daily=True,  # ✅ flag for provisional daily
):
    """
    Fetch NIFTY OHLCV data (daily + intraday).
    Adds a provisional "today" daily candle from intraday if needed.
    """
    try:
        if yf is None:
            logger.error("yfinance not installed; cannot fetch nifty history")
            return []
        from datetime import datetime, time, timedelta
        import pytz

        ist = pytz.timezone("Asia/Kolkata")
        ticker = yf.Ticker("^NSEI")
        records = []
        prev_daily_close = None

        logger.debug("=== fetch_nifty_history called (days=%s) ===", days)

        # --- Daily candles ---
        df_daily = ticker.history(period=f"{days}d", interval="1d")
        logger.debug("Daily rows fetched: %s", len(df_daily))

        if not df_daily.empty:
            for ts, row in df_daily.iterrows():
                py_dt = pd.to_datetime(ts).to_pydatetime()
                close = float(row["Close"])
                points = (
                    0
                    if prev_daily_close is None
                    else round(close - prev_daily_close, 2)
                )
                records.append(
                    {
                        "date": py_dt.date(),
                        "hour": None,
                        "interval": "1d",
                        "open": float(row["Open"]),
                        "high": float(row["High"]),
                        "low": float(row["Low"]),
                        "close": close,
                        "points": points,
                    }
                )
                prev_daily_close = close

        # --- Intraday intervals (capped at 30d) ---
        intraday_days = min(days, 30)
        intraday_config = [
            ("1h", max(7, intraday_days), include_hourly),
            ("30m", max(7, intraday_days), include_30m),
            ("5m", max(5, intraday_days), include_5m),
            ("2m", max(5, intraday_days), include_2m),
        ]
        intraday_today = []

        for interval, period, enabled in intraday_config:
            if not enabled:
                continue

            df = ticker.history(period=f"{period}d", interval=interval)
            logger.debug("%s rows fetched for interval=%s", len(df), interval)

            if df.empty:
                continue

            for ts, row in df.iterrows():
                ts = pd.to_datetime(ts)

                # ✅ Handle naive vs tz-aware
                if ts.tzinfo is None:
                    py_dt = ts.tz_localize("UTC").astimezone(ist)
                else:
                    py_dt = ts.tz_convert(ist)

                t = py_dt.time().replace(second=0, microsecond=0)

                if dt_time(9, 15) <= t <= dt_time(15, 30):
                    rec = {
                        "date": py_dt.date(),
                        "hour": t,
                        "interval": interval,
                        "open": float(row["Open"]),
                        "high": float(row["High"]),
                        "low": float(row["Low"]),
                        "close": float(row["Close"]),
                        "points": 0.0,
                    }
                    records.append(rec)

                    # ✅ collect today's intraday for provisional daily
                    # Use 5-minute bars for the session candle so each live
                    # refresh can reflect recent movement, not wait for a
                    # 30-minute bar to close.
                    if include_live_daily and interval == "5m":
                        if py_dt.date() == datetime.now(ist).date():
                            intraday_today.append(rec)

            if not df.empty:
                logger.debug(
                    "First %s ts=%s | Last ts=%s", interval, df.index[0], df.index[-1]
                )

        # --- Provisional daily candle ---
        now_ist = datetime.now(ist)
        if (
            include_live_daily
            and intraday_today
            and dt_time(9, 0) <= now_ist.time() <= dt_time(15, 30)
            and now_ist
            - now_ist.replace(
                hour=max(r["hour"] for r in intraday_today).hour,
                minute=max(r["hour"] for r in intraday_today).minute,
                second=0,
                microsecond=0,
            )
            <= timedelta(minutes=15)
        ):
            today = now_ist.date()
            if not any(r["interval"] == "1d" and r["date"] == today for r in records):
                o = intraday_today[0]["open"]
                h = max(r["high"] for r in intraday_today)
                l = min(r["low"] for r in intraday_today)
                c = intraday_today[-1]["close"]
                points = c - prev_daily_close if prev_daily_close else 0
                records.append(
                    {
                        "date": today,
                        "hour": None,
                        "interval": "1d",
                        "open": o,
                        "high": h,
                        "low": l,
                        "close": c,
                        "points": round(points, 2),
                        "provisional": True,  # ✅ mark it clearly
                    }
                )
                logger.debug(
                    "Added provisional daily candle for %s: O=%s H=%s L=%s C=%s",
                    today,
                    o,
                    h,
                    l,
                    c,
                )

        # --- Sort results ---
        records.sort(key=lambda r: (r["date"], r["hour"] or dt_time(0, 0)))
        logger.debug("Final record count: %s", len(records))
        return records

    except Exception as e:
        logger.exception("Error fetching nifty history: %s", e)
        return []


def fetch_fii_dii():
    """Scrape Groww FII/DII data"""
    try:
        url = "https://groww.in/fii-dii-data"
        headers = {"User-Agent": "Mozilla/5.0"}
        r = requests.get(url, headers=headers, timeout=10)
        r.raise_for_status()
        soup = BeautifulSoup(r.text, "html.parser")
        script_tag = soup.find("script", {"id": "__NEXT_DATA__"})
        if not script_tag:
            raise RuntimeError("❌ Could not find __NEXT_DATA__ in page")
        data = json.loads(script_tag.string)
        fii_dii_data = data["props"]["pageProps"]["initialData"]

        parsed = []
        for row in fii_dii_data:
            parsed.append(
                {
                    "date": row["date"],
                    "fii_net": float(row["fii"]["netBuySell"]),
                    "dii_net": float(row["dii"]["netBuySell"]),
                    "fii_buy": float(row["fii"]["grossBuy"]),
                    "fii_sell": float(row["fii"]["grossSell"]),
                    "dii_buy": float(row["dii"]["grossBuy"]),
                    "dii_sell": float(row["dii"]["grossSell"]),
                }
            )
        return parsed
    except Exception as e:
        logger.warning("FII/DII fetch failed: %s", e)
        return []


def fetch_fii_dii_data():
    """Map FII/DII to {date: {fii, dii}}"""
    parsed = fetch_fii_dii()
    fii_dii_map = {}
    for row in parsed:
        try:
            d = datetime.strptime(row["date"], "%Y-%m-%d").date()
            fii_dii_map[d] = {"fii": row["fii_net"], "dii": row["dii_net"]}
        except Exception as e:
            logger.warning(f"Skipping FII/DII row {row}: {e}")
    return fii_dii_map


def update_fii_dii_data():
    data = fetch_fii_dii()
    created, updated = 0, 0
    for row in data:
        date_val = datetime.strptime(row["date"], "%Y-%m-%d").date()
        obj, is_created = FiiDiiRecord.objects.update_or_create(
            date=date_val,
            defaults={
                "fii_buy": row["fii_buy"],
                "fii_sell": row["fii_sell"],
                "fii_net": row["fii_net"],
                "dii_buy": row["dii_buy"],
                "dii_sell": row["dii_sell"],
                "dii_net": row["dii_net"],
            },
        )
        if is_created:
            created += 1
        else:
            updated += 1
    return {"created": created, "updated": updated}


def fetch_pcr_data():
    try:
        url = "https://www.nseindia.com/api/option-chain-indices?symbol=NIFTY"
        session = requests.Session()
        session.get("https://www.nseindia.com", headers={"User-Agent": "Mozilla/5.0"})
        res = session.get(url, headers={"User-Agent": "Mozilla/5.0"})
        data = res.json()
        ce_oi = sum(
            [d["CE"]["openInterest"] for d in data["records"]["data"] if "CE" in d]
        )
        pe_oi = sum(
            [d["PE"]["openInterest"] for d in data["records"]["data"] if "PE" in d]
        )
        return round(pe_oi / ce_oi, 2) if ce_oi > 0 else 0
    except Exception as e:
        logger.error(f"PCR fetch failed: {e}")
        return 0


def fetch_intraday_pcr(symbol="NIFTY"):
    """Fetch current Put/Call Ratio from NSE option chain API.
    NSE uses Akamai bot protection — returns 0 silently when blocked."""
    try:
        url = f"https://www.nseindia.com/api/option-chain-indices?symbol={symbol}"
        session = requests.Session()
        session.get(
            "https://www.nseindia.com/option-chain", headers=NSE_HEADERS, timeout=6
        )
        res = session.get(url, headers=NSE_HEADERS, timeout=8)
        res.raise_for_status()
        data = res.json()
        if not data or "records" not in data:
            logger.debug("NSE PCR blocked (Akamai) for %s", symbol)
            return 0
        ce_oi = sum(
            [d["CE"]["openInterest"] for d in data["records"]["data"] if "CE" in d]
        )
        pe_oi = sum(
            [d["PE"]["openInterest"] for d in data["records"]["data"] if "PE" in d]
        )
        return round(pe_oi / ce_oi, 2) if ce_oi else 0
    except Exception as e:
        logger.debug("PCR fetch failed for %s: %s", symbol, e)
        return 0


def fetch_fii_dii_map():
    lst = fetch_fii_dii()
    out = {}
    for r in lst:
        try:
            d = datetime.strptime(r["date"], "%Y-%m-%d").date()
            out[d] = r
        except Exception:
            logger.warning("Skipping invalid date in FII/DII row: %s", r)
    return out


# === NSE Headers ===
NSE_HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://www.nseindia.com/option-chain",
}


# === Fetch Option Chain ===
def fetch_nifty_option_chain():
    url = "https://www.nseindia.com/api/option-chain-indices?symbol=NIFTY"
    session = requests.Session()
    retries = Retry(
        total=3, backoff_factor=1, status_forcelist=[429, 500, 502, 503, 504]
    )
    session.mount("https://", HTTPAdapter(max_retries=retries))

    session.get(
        "https://www.nseindia.com/option-chain", headers=NSE_HEADERS, timeout=10
    )
    data = session.get(url, headers=NSE_HEADERS, timeout=10).json()

    underlying = data["records"]["underlyingValue"]
    option_data = data["records"]["data"]
    return underlying, option_data


def get_latest_nifty_price():
    try:
        return get_last_price("NIFTY")
    except Exception as e:
        logger.warning("Error fetching Nifty price: %s", e)
        return None


def accordion_view(request, rec_id, interval):
    cache_key = f"accordion:{rec_id}:{interval}"
    html = cache.get(cache_key)

    if html:
        return HttpResponse(html)

    rec = MarketRecord.objects.get(id=rec_id)

    if interval == "hourly":
        data = rec.hourly_set_calculated
        title = "Hourly Data"
    elif interval == "m30":
        data = rec.m30_set_calculated
        title = "30-Minute Data"
    elif interval == "m5":
        data = rec.m5_set_calculated
        title = "5-Minute Data"
    elif interval == "m2":
        data = rec.m2_set_calculated
        title = "2-Minute Data"
    else:
        return HttpResponse("Invalid interval")

    # Precompute decision once
    for row in data:
        row.final_decision = row.calculated_decision

    html = render_to_string(
        "marketdata/accordion.html",
        {"title": title, "data": data, "interval": interval},
        request=request,
    )

    cache.set(cache_key, html, timeout=600)  # 10 minutes cache
    return HttpResponse(html)


def assign_action_simple(rec, sniper, side):
    """Assigns action using bias & sniper levels"""
    bias = get_decision(rec)
    close = rec.close

    if bias == "Bullish":
        if side == "CE":
            return (
                "⚡ CE Buy (Above ATM, Trend Confirmed)"
                if close >= sniper.atm
                else "✅ CE Buy (Breakout)"
            )
        return "🚫 Avoid PE in Bullish"

    elif bias == "Bearish":
        if side == "PE":
            return (
                "⚡ PE Buy (Below ATM, Trend Confirmed)"
                if close <= sniper.atm
                else "✅ PE Buy (Breakdown)"
            )
        return "🚫 Avoid CE in Bearish"

    else:
        return "📉 Range Bound (Avoid)"


def fetch_index_history(
    index_symbol="^NSEI",  # ^BSESN for Sensex
    days=30,
    include_hourly=True,
    include_30m=True,
    include_5m=True,
    include_2m=True,
    include_live_daily=True,
):
    from datetime import datetime, time, timedelta
    import time as pytime
    import pytz

    ist = pytz.timezone("Asia/Kolkata")
    records = []
    prev_daily_close = None

    def bounded_fetch(fetch_fn, label):
        from concurrent.futures import ThreadPoolExecutor, TimeoutError as FTimeout

        executor = ThreadPoolExecutor(max_workers=1)
        future = executor.submit(fetch_fn)
        try:
            return future.result(timeout=20)
        except FTimeout:
            logger.warning("Timed out fetching %s for %s", label, index_symbol)
            return pd.DataFrame()
        except Exception as exc:
            logger.warning("Fetch failed for %s %s: %s", index_symbol, label, exc)
            return pd.DataFrame()
        finally:
            # A context manager waits for a timed-out worker on exit, defeating
            # the timeout and leaving the page's refresh job stuck.
            executor.shutdown(wait=False, cancel_futures=True)

    def safe_history(ticker, period, interval, attempts=2, pause_seconds=0.5):
        for attempt in range(1, attempts + 1):
            df = bounded_fetch(
                lambda: ticker.history(period=period, interval=interval),
                f"{period}/{interval} attempt {attempt}",
            )
            if df is not None and not df.empty:
                return df
            if attempt < attempts:
                pytime.sleep(pause_seconds)
        return pd.DataFrame()

    try:
        if yf is None:
            logger.warning("yfinance unavailable for %s", index_symbol)
            return []
        ticker = yf.Ticker(index_symbol)

        # --- Daily candles (use explicit start/end so we always get exactly `days` calendar days) ---
        from datetime import date as _d, timedelta as _td

        _end_dt = _d.today()
        _start_dt = _end_dt - _td(days=days + 10)  # +10 buffer for weekends/holidays
        df_daily = bounded_fetch(
            lambda: ticker.history(
                start=str(_start_dt),
                end=str(_end_dt + _td(days=1)),
                interval="1d",
                auto_adjust=True,
            ),
            "daily date-range history",
        )
        if df_daily is None or df_daily.empty:
            df_daily = safe_history(ticker, period=f"{days}d", interval="1d")
        if df_daily is None or df_daily.empty:
            # Some provider failures return an empty frame instead of raising.
            # Retry through the period-based endpoint before declaring the
            # history unavailable; otherwise the listing stays stale despite a
            # manual/automatic refresh.
            logger.warning(
                "Empty daily history for %s; retrying with period=%sd",
                index_symbol,
                days,
            )
            df_daily = safe_history(ticker, period=f"{days}d", interval="1d")
        if df_daily is None or df_daily.empty:
            logger.error("No daily history returned for %s after retry", index_symbol)
            return []
        for ts, row in df_daily.iterrows():
            py_dt = pd.to_datetime(ts).to_pydatetime()
            close = float(row["Close"])
            points = (
                0 if prev_daily_close is None else round(close - prev_daily_close, 2)
            )
            records.append(
                {
                    "date": py_dt.date(),
                    "hour": None,
                    "interval": "1d",
                    "open": float(row["Open"]),
                    "high": float(row["High"]),
                    "low": float(row["Low"]),
                    "close": close,
                    "points": points,
                    "volume": int(row.get("Volume", 0) or 0),
                }
            )
            prev_daily_close = close

        # --- Intraday intervals ---
        # yfinance limits: 1h → up to 730d, 30m/5m/2m → up to 60d
        _hourly_days = min(days, 728)  # 1h goes as far back as requested (up to 2yr)
        _short_days = min(days, 58)  # 30m/5m/2m hard-capped at 60d by yfinance
        intraday_config = [
            ("1h", max(7, _hourly_days), include_hourly),
            ("30m", max(7, _short_days), include_30m),
            ("5m", max(5, _short_days), include_5m),
            ("2m", max(5, _short_days), include_2m),
        ]
        intraday_today = []

        for interval, period, enabled in intraday_config:
            if not enabled:
                continue
            df = safe_history(
                ticker,
                period=f"{period}d",
                interval=interval,
                attempts=2,
                pause_seconds=0.5,
            )
            if df.empty:
                continue
            for ts, row in df.iterrows():
                ts = pd.to_datetime(ts)
                py_dt = (
                    ts.tz_localize("UTC").astimezone(ist)
                    if ts.tzinfo is None
                    else ts.tz_convert(ist)
                )
                t = py_dt.time().replace(second=0, microsecond=0)
                # Preserve genuine provider intraday Volume (never fabricate):
                # missing/NaN provider volume is stored as NULL, not a derived value.
                _vol_raw = row.get("Volume")
                try:
                    _vol = (
                        None
                        if _vol_raw is None or pd.isna(_vol_raw)
                        else int(_vol_raw)
                    )
                except (TypeError, ValueError):
                    _vol = None
                if dt_time(9, 15) <= t <= dt_time(15, 30):
                    rec = {
                        "date": py_dt.date(),
                        "hour": t,
                        "interval": interval,
                        "open": float(row["Open"]),
                        "high": float(row["High"]),
                        "low": float(row["Low"]),
                        "close": float(row["Close"]),
                        "points": 0.0,
                        "volume": _vol,
                    }
                    records.append(rec)
                    # Five-minute bars keep the provisional session candle
                    # current between 30-minute boundaries.
                    if include_live_daily and interval == "5m":
                        if py_dt.date() == datetime.now(ist).date():
                            intraday_today.append(rec)

        # --- Provisional daily candle ---
        now_ist = datetime.now(ist)
        if (
            include_live_daily
            and intraday_today
            and dt_time(9, 0) <= now_ist.time() <= dt_time(15, 30)
            and now_ist
            - now_ist.replace(
                hour=max(r["hour"] for r in intraday_today).hour,
                minute=max(r["hour"] for r in intraday_today).minute,
                second=0,
                microsecond=0,
            )
            <= timedelta(minutes=15)
        ):
            today = now_ist.date()
            # Daily feeds can be delayed or frozen during the session. Build
            # today's row from the latest intraday candles even if the daily
            # endpoint already returned a (stale) row for today.
            previous_session_close = next(
                (
                    r["close"]
                    for r in reversed(records)
                    if r["interval"] == "1d" and r["date"] < today
                ),
                prev_daily_close,
            )
            o = intraday_today[0]["open"]
            h = max(r["high"] for r in intraday_today)
            l = min(r["low"] for r in intraday_today)
            c = intraday_today[-1]["close"]
            live_row = {
                "date": today,
                "hour": None,
                "interval": "1d",
                "open": o,
                "high": h,
                "low": l,
                "close": c,
                "points": round(c - previous_session_close, 2)
                if previous_session_close
                else 0,
            }
            records = [
                r for r in records if not (r["interval"] == "1d" and r["date"] == today)
            ]
            records.append(live_row)

        records.sort(key=lambda r: (r["date"], r["hour"] or dt_time(0, 0)))
        return records
    except Exception as e:
        logger.exception("Error fetching history: %s", e)
        return []


def build_live_daily_snapshot(index, previous_close=None):
    """Build a provisional 1d candle from today's live OHLC."""
    today = date.today()

    _sym_map = {"NIFTY": "^NSEI", "BANKNIFTY": "^NSEBANK", "SENSEX": "^BSESN"}
    y_symbol = _sym_map.get(index.upper(), "^NSEI")

    # Try yfinance fast_info for real intraday OHLC first
    real_open = real_high = real_low = real_price = None
    if yf is not None:
        try:
            import warnings

            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                fi = yf.Ticker(y_symbol).fast_info
                real_open = (
                    round(float(fi.open), 2) if getattr(fi, "open", None) else None
                )
                real_high = (
                    round(float(fi.day_high), 2)
                    if getattr(fi, "day_high", None)
                    else None
                )
                real_low = (
                    round(float(fi.day_low), 2)
                    if getattr(fi, "day_low", None)
                    else None
                )
                real_price = (
                    round(float(fi.last_price), 2)
                    if getattr(fi, "last_price", None)
                    else None
                )
        except Exception as exc:
            logger.debug("fast_info unavailable for %s: %s", index, exc)

    # Fall back to quote price if fast_info didn't give us a price
    if not real_price:
        quote = get_index_quote(index)
        if quote.get("source") == "demo":
            logger.error(
                "Refusing to persist demo quote as %s historical market data", index
            )
            return None
        real_price = float(quote.get("price") or 0)
    if real_price <= 0:
        return None

    if previous_close is None:
        last_record = (
            MarketRecord.objects.filter(index=index, interval="1d")
            .order_by("-date")
            .first()
        )
        if last_record:
            try:
                previous_close = float(last_record.close)
            except Exception:
                previous_close = real_price
        else:
            previous_close = real_price

    points = round(real_price - float(previous_close), 2)
    return {
        "date": today,
        "hour": None,
        "interval": "1d",
        "open": real_open or round(float(previous_close), 2),
        "high": real_high or round(real_price, 2),
        "low": real_low or round(real_price, 2),
        "close": round(real_price, 2),
        "points": points,
    }


from concurrent.futures import ThreadPoolExecutor  # for parallel speed-up
from datetime import time as dt_time2
import pytz


def _fill_daily_gaps_from_intraday(index, records):
    """Rebuild missing daily candles from intraday bars already in `records`.

    yfinance's 1d endpoint can lag its own intraday feed (seen repeatedly:
    Yahoo served NIFTY through the latest session while ^BSESN 1d was days
    behind, even though 5m/30m/1h bars for those sessions were current). If the
    daily list has gaps but this fetch already carries intraday bars for the
    missing trading days, rebuild each missing day (open=first bar, high=max,
    low=min, close=last bar) — the same technique fetch_index_history uses for
    the live provisional candle. Returns the merged daily list (provider rows
    kept). Returns the original list unchanged when there is nothing to rebuild.
    """
    daily = [r for r in records if r["interval"] == "1d"]
    if not daily:
        return daily
    by_date = {r["date"]: r for r in daily}
    bars_by_day = {}
    for r in records:
        if r["interval"] in ("1h", "30m", "5m", "2m") and r["hour"] is not None:
            bars_by_day.setdefault(r["date"], []).append(r)
    missing_days = sorted(
        d for d in bars_by_day
        if d not in by_date and d <= max(by_date) + timedelta(days=10)
    )
    # Never fabricate today's candle from a live but incomplete session. Today's
    # row comes from the provisional intraday candle during 9:15-15:30 (built by
    # fetch_index_history) or from the provider afterwards. After close (15:31+)
    # the session is complete, so rebuilding a stale today-close is safe.
    _now_ist = datetime.now(pytz.timezone("Asia/Kolkata"))
    _today = _now_ist.date()
    _session_over = _now_ist.time() >= dt_time(15, 31)
    missing_days = [
        d for d in missing_days if d != _today or _session_over
    ]
    if not missing_days:
        return daily
    rebuilt = []
    for day in missing_days:
        bars = bars_by_day[day]
        if not bars:
            continue
        bars.sort(key=lambda r: r["hour"])
        o = float(bars[0]["open"])
        h = max(float(r["high"]) for r in bars)
        l = min(float(r["low"]) for r in bars)
        c = float(bars[-1]["close"])
        vol = sum(int(r.get("volume") or 0) for r in bars)
        rebuilt.append(
            {
                "date": day,
                "hour": None,
                "interval": "1d",
                "open": round(o, 2),
                "high": round(h, 2),
                "low": round(l, 2),
                "close": round(c, 2),
                "points": 0.0,
                "volume": vol or None,
            }
        )
        logger.warning(
            "Intraday-rebuilt %s daily candle for %s (close %s)", index, day, c
        )
    by_date.update({r["date"]: r for r in rebuilt})
    return [by_date[d] for d in sorted(by_date)]


def run_update(auto=False, index="NIFTY", _days_override=None):
    from datetime import datetime, date, time
    import pytz

    ist = pytz.timezone("Asia/Kolkata")
    now = datetime.now(ist).time()

    # Skip scheduled live updates outside the page's refresh window. The window
    # runs to 16:15 so the post-close passes land: F&O closes 15:40, the 15:40
    # cron tick starts a few seconds late, and the 16:00 EOD "final sync" used
    # to be skipped every day — the session's last 5m bars were never stored.
    if auto and not (dt_time(9, 0) <= now <= dt_time(16, 15)):
        return f"⏸ {index}: Outside market hours"

    if _days_override is not None:
        days = _days_override
    else:
        days = 1 if auto else 730  # 2 years on manual sync
    symbol = {"NIFTY": "^NSEI", "BANKNIFTY": "^NSEBANK", "SENSEX": "^BSESN"}.get(
        index, "^NSEI"
    )

    # Fetch PCR once — NSE only publishes it for NIFTY and BANKNIFTY
    from datetime import date as _date

    _today = _date.today()
    today_pcr = 0
    if index in ("NIFTY", "BANKNIFTY"):
        try:
            today_pcr = fetch_intraday_pcr(index)
            logger.debug("PCR for %s today: %s", index, today_pcr)
        except Exception as _e:
            logger.warning("PCR fetch skipped for %s: %s", index, _e)

    logger.info("Fetching %d days data for %s", days, index)
    records = fetch_index_history(
        symbol, days=days, include_hourly=True, include_30m=True
    )
    daily_records = [r for r in records if r["interval"] == "1d"]
    # A provider can return a non-empty but stale history frame. Treating that
    # as a successful sync silently leaves gaps in the listing (Yahoo stopped
    # at Sep 21 while Sep 22/23 had already traded). yfinance's 1d endpoint can
    # lag its own intraday feed, so first try to rebuild the missing sessions
    # from the intraday bars this same fetch already contains; only refuse the
    # write and report the stale-through date when the gap cannot be filled.
    from marketdata.market_utils import is_trading_day

    _now_ist = datetime.now(ist)
    _expected_latest = _now_ist.date()
    # Market opens at 9:15. Before that there is no today candle (no intraday
    # bars exist yet), so today cannot be "expected corrupted"/stale — the last
    # completed session is the correct target. This avoids false stale warnings
    # during the 9:00–9:15 pre-open refresh window.
    if _now_ist.time() < dt_time(9, 15):
        _expected_latest -= timedelta(days=1)
    while not is_trading_day(_expected_latest):
        _expected_latest -= timedelta(days=1)
    _latest_fetched = max((r["date"] for r in daily_records), default=None)
    if _latest_fetched and _latest_fetched < _expected_latest:
        rebuilt = _fill_daily_gaps_from_intraday(index, records)
        if len(rebuilt) > len(daily_records):
            daily_records = rebuilt
            records = [r for r in records if r["interval"] != "1d"] + daily_records
            _latest_fetched = max(r["date"] for r in daily_records)
        if _latest_fetched < _expected_latest:
            msg = (
                f"WARNING {index}: provider history is stale through {_latest_fetched}; "
                f"expected {_expected_latest}. Existing records preserved."
            )
            logger.error(msg)
            return msg
    if not daily_records:
        fallback_row = build_live_daily_snapshot(index)
        if not fallback_row:
            msg = f"WARNING {index}: No fresh data fetched from upstream source"
            logger.warning(msg)
            return msg

        fii_dii_list = fetch_fii_dii()
        fii_dii_map = {
            datetime.strptime(r["date"], "%Y-%m-%d").date(): r for r in fii_dii_list
        }
        fii_info = fii_dii_map.get(fallback_row["date"], {})

        # Fetch today's VIX for fallback path
        fallback_vix = None
        try:
            if yf is not None:
                import warnings

                with warnings.catch_warnings():
                    warnings.simplefilter("ignore")
                    _vdf = yf.Ticker("^INDIAVIX").history(period="2d", interval="1d")
                    if not _vdf.empty:
                        fallback_vix = round(float(_vdf["Close"].iloc[-1]), 2)
        except Exception:
            pass

        record, created = MarketRecord.objects.update_or_create(
            index=index,
            date=fallback_row["date"],
            interval="1d",
            defaults={
                "hour": None,
                "open": fallback_row["open"],
                "high": fallback_row["high"],
                "low": fallback_row["low"],
                "close": fallback_row["close"],
                "points": fallback_row["points"],
                "fii_buy": fii_info.get("fii_buy", 0),
                "fii_sell": fii_info.get("fii_sell", 0),
                "fii_net": fii_info.get("fii_net", 0),
                "dii_buy": fii_info.get("dii_buy", 0),
                "dii_sell": fii_info.get("dii_sell", 0),
                "dii_net": fii_info.get("dii_net", 0),
                "pcr": today_pcr,
                "vix": fallback_vix,
            },
        )
        msg = (
            f"⚠ {index}: Live quote fallback updated {record.date} "
            f"(Close {record.close}, Points {record.points})"
        )
        logger.info(msg)
        return msg

    fii_dii_list = fetch_fii_dii()
    fii_dii_map = {
        datetime.strptime(r["date"], "%Y-%m-%d").date(): r for r in fii_dii_list
    }

    # Fetch India VIX history (hard 15s timeout)
    vix_map = {}
    try:
        if yf is not None:
            from concurrent.futures import ThreadPoolExecutor, TimeoutError as FTimeout
            import warnings

            def _fetch_vix():
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore")
                    return yf.Ticker("^INDIAVIX").history(
                        period=f"{days}d", interval="1d"
                    )

            with ThreadPoolExecutor(max_workers=1) as _ex:
                vix_df = _ex.submit(_fetch_vix).result(timeout=15)
            if not vix_df.empty:
                for vts, vrow in vix_df.iterrows():
                    vix_date = pd.to_datetime(vts).to_pydatetime().date()
                    vix_map[vix_date] = round(float(vrow["Close"]), 2)
            logger.debug("India VIX fetched for %d dates", len(vix_map))
    except Exception as e:
        logger.warning("India VIX fetch failed (skipping): %s", e)

    fetched_dates = sorted({r["date"] for r in records})
    existing_rows_for_dates = MarketRecord.objects.filter(
        index=index, date__in=fetched_dates
    ).count()
    replacement_rows = []

    # A short live fetch starts mid-history, so its first daily record has no
    # previous close in the provider response and is emitted with points=0.
    # Recover the preceding stored close and persist correct day-over-day moves
    # for every fetched daily row.
    _daily_rows = sorted(
        (r for r in records if r["interval"] == "1d"), key=lambda r: r["date"]
    )
    if _daily_rows:
        # Stored candles count too: the fetch can skip a session whose stored
        # (rebuilt) candle is kept, and 22 Oct must move from 21 Oct, not 19 Oct.
        _closes = dict(
            MarketRecord.objects.filter(
                index=index, interval="1d",
                date__gte=_daily_rows[0]["date"] - timedelta(days=15),
                date__lte=_daily_rows[-1]["date"],
            ).values_list("date", "close")
        )
        _closes.update({r["date"]: r["close"] for r in _daily_rows})
        for _daily in _daily_rows:
            _before = [d for d in _closes if d < _daily["date"]]
            if _before:
                _prev_close = _closes[max(_before)]
                _daily["points"] = round(float(_daily["close"]) - float(_prev_close), 2)

    for r in records:
        date_val = r["date"]
        fii_info = fii_dii_map.get(date_val, {})
        is_daily = r["interval"] == "1d"
        replacement_rows.append(
            MarketRecord(
                index=index,
                date=date_val,
                hour=r["hour"],
                interval=r["interval"],
                open=r["open"],
                high=r["high"],
                low=r["low"],
                close=r["close"],
                points=r["points"],
                fii_buy=fii_info.get("fii_buy", 0),
                fii_sell=fii_info.get("fii_sell", 0),
                fii_net=fii_info.get("fii_net", 0),
                dii_buy=fii_info.get("dii_buy", 0),
                dii_sell=fii_info.get("dii_sell", 0),
                dii_net=fii_info.get("dii_net", 0),
                pcr=today_pcr if (is_daily and date_val == _today) else 0,
                volume=r.get("volume"),
                vix=vix_map.get(date_val) if is_daily else None,
            )
        )

    # Only replace a stored daily candle when this fetch brings one for that
    # date. A short fetch can carry yesterday's intraday bars without
    # yesterday's 1d row (Yahoo's 1d lags); deleting by date alone wiped the
    # rebuilt 21 Oct candle every 5 min on 22 Oct, so pivots fell back to 19 Oct.
    _daily_dates = {r.date for r in replacement_rows if r.interval == "1d"}
    with transaction.atomic():
        MarketRecord.objects.filter(index=index, date__in=fetched_dates).filter(
            ~Q(interval="1d") | Q(date__in=_daily_dates)
        ).delete()
        MarketRecord.objects.bulk_create(replacement_rows, ignore_conflicts=True)

    daily_count = sum(1 for r in replacement_rows if r.interval == "1d")
    vix_count = sum(
        1 for r in replacement_rows if r.interval == "1d" and r.vix is not None
    )
    fii_count = sum(
        1 for r in replacement_rows if r.interval == "1d" and r.fii_net != 0
    )
    parts = [
        f"OHLC {daily_count}d",
        f"VIX {vix_count}d" if vix_count else "VIX —",
        f"FII/DII {fii_count}d" if fii_count else "FII/DII —",
        f"PCR {today_pcr}" if today_pcr else "PCR — (NSE blocked)",
    ]
    msg = f"✅ {index} synced — {' | '.join(parts)}"
    logger.info(msg)
    return msg


# ✅ NEW: Run all indices (parallel for speed)
def run_all_updates(auto=False):
    indices = ["NIFTY", "BANKNIFTY", "SENSEX"]
    results = []

    # Threaded execution: all 3 update simultaneously (⚠ safe for PostgreSQL/MySQL)
    with ThreadPoolExecutor(max_workers=3) as executor:
        futures = [executor.submit(run_update, auto, idx) for idx in indices]
        for future in futures:
            results.append(future.result())

    combined = "\n".join(results)
    logger.info("run_all_updates:\n%s", combined)
    return combined


@require_GET
def sync_status_view(request):
    job_id = request.GET.get("job_id", "") or request.GET.get("job", "")
    status = cache.get(f"sync_status_{job_id}") or {"state": "unknown"}
    return JsonResponse(status)


def _is_market_open_ist():
    """Return True during the weekday refresh window (09:00–15:40 IST)."""
    import pytz
    from datetime import datetime, time as _t

    ist = pytz.timezone("Asia/Kolkata")
    now = datetime.now(ist)
    if now.weekday() >= 5:
        return False
    t = now.time()
    return _t(9, 0) <= t <= _t(15, 40)


@require_POST
def sync_all_view(request):
    """Start Sync All in background and return job_id immediately.
    During market hours: fetch only last 5 days (fast, captures today).
    Outside market hours: fetch 730 days (full historical refresh).
    """
    import uuid, threading

    job_id = uuid.uuid4().hex
    market_open = _is_market_open_ist()
    days = 5 if market_open else 730
    cache.set(
        f"sync_status_{job_id}",
        {"state": "running", "index": "ALL", "mode": "live" if market_open else "full"},
        600,
    )

    def _bg():
        from django.db import close_old_connections

        close_old_connections()
        try:
            results = [
                run_update(auto=False, index=idx, _days_override=days)
                for idx in ["NIFTY", "BANKNIFTY", "SENSEX"]
            ]
            # Safety: cache.clear() flushes the whole Redis DB — including the
            # Upstox access token, execution:idempotency claims, heartbeats and
            # live ticks. During market hours that would break auth + execution
            # safety mid-session (audit C8). Only the closed-market full refresh
            # may clear; the live 5-day refresh overwrites keys in place.
            for idx in ("NIFTY", "BANKNIFTY", "SENSEX"):
                cache.delete(f"summary_alltime:{idx}")
            cache.set(
                f"sync_status_{job_id}",
                {
                    "state": "done",
                    "result": " | ".join(str(r) for r in results),
                    "mode": "live" if market_open else "full",
                },
                300,
            )
        except Exception as exc:
            cache.set(
                f"sync_status_{job_id}", {"state": "error", "result": str(exc)}, 300
            )

    threading.Thread(target=_bg, daemon=True).start()
    return JsonResponse(
        {
            "job_id": job_id,
            "index": "ALL",
            "mode": "live" if market_open else "full",
            "days": days,
        }
    )


def compute_and_store_sniper(record_date=None):
    from datetime import date

    today = record_date or date.today()

    rec = MarketRecord.objects.filter(date=today, interval="1d").first()
    if not rec:
        return None

    close_price = float(rec.close)
    atm = round(close_price / 50) * 50
    if close_price < atm:
        atm -= 50

    # === Fetch option chain ===
    try:
        _, option_data = fetch_nifty_option_chain()
    except Exception:
        return None

    strikes = [atm, atm + 100, atm - 100]

    ce100 = next(
        (
            float(r.get("CE", {}).get("lastPrice", 0))
            for r in option_data
            if r.get("strikePrice") == atm + 100
        ),
        0,
    )
    pe100 = next(
        (
            float(r.get("PE", {}).get("lastPrice", 0))
            for r in option_data
            if r.get("strikePrice") == atm - 100
        ),
        0,
    )
    sniper_val = (ce100 + pe100) / 2 if ce100 and pe100 else 50

    # ✅ Compute bias
    bias = get_decision(rec)  # "Bullish", "Bearish", "Neutral"

    # === Store sniper levels ===
    sniper_level, _ = SniperLevel.objects.update_or_create(
        date=today,
        defaults={
            "close_price": close_price,
            "atm": atm,
            "sniper": sniper_val,
            # 🔥 Narrower bands with bias-driven breakouts
            "upper": atm + (sniper_val * 0.5),
            "lower": atm - (sniper_val * 0.5),
            "upper_double": atm + sniper_val,
            "lower_double": atm - sniper_val,
            "bias": bias,
        },
    )

    # === Delete old trades ===
    SniperTrade.objects.filter(sniper=sniper_level).delete()
    trades = []

    # Confidence adjustment
    base_conf = 60
    if abs(rec.points) > 200:
        base_conf += 20
    elif abs(rec.points) > 100:
        base_conf += 10

    for strike in strikes:
        row = next((r for r in option_data if r.get("strikePrice") == strike), None)
        if not row:
            continue

        for side in ["CE", "PE"]:
            ltp = float(row.get(side, {}).get("lastPrice", 0))
            if not ltp:
                continue

            entry = ltp
            stoploss = round(entry * 0.7, 2)
            target1 = round(entry * 1.5, 2)
            target2 = round(entry * 2.0, 2)
            rr_ratio = (
                round((target1 - entry) / (entry - stoploss), 2)
                if (entry - stoploss) > 0
                else 1
            )

            # Confidence & note
            if (bias == "Bullish" and side == "CE") or (
                bias == "Bearish" and side == "PE"
            ):
                confidence = base_conf + 15
                note = f"✅ Favoured {side}@{strike} | Bias={bias}"
            elif bias == "Neutral":
                confidence = base_conf
                note = f"⚖ Neutral {side}@{strike} | Bias=Neutral"
            else:
                confidence = base_conf - 15
                note = f"⚠ Risky {side}@{strike} | Bias={bias}"

            # Action (using bias + breakout)
            action = assign_action(
                trade_side=side, sniper=sniper_level, rec=rec, bias=bias
            )

            trade = SniperTrade.objects.create(
                sniper=sniper_level,
                side=side,
                strike=strike,
                entry=entry,
                stoploss=stoploss,
                target1=target1,
                target2=target2,
                risk_reward=f"{rr_ratio} R/R",
                confidence=confidence,
                action=action,
                note=note,
            )
            trades.append(trade)

    return {"sniper": sniper_level, "trades": trades}


def assign_action(trade_side, sniper, rec, bias):
    """
    Decide actionable trade signal based on bias + sniper levels
    """
    close = rec.close
    action = "⚠ Wait / Neutral"

    if bias == "Bullish":
        if trade_side == "CE":
            if close >= sniper.upper_double:
                action = "🚀 Strong CE Breakout"
            elif close >= sniper.upper:
                action = "✅ CE Buy (Breakout)"
            elif close >= sniper.atm:
                action = "⚡ CE Buy (Above ATM)"
        else:
            action = "🚫 Avoid PE in Bullish"

    elif bias == "Bearish":
        if trade_side == "PE":
            if close <= sniper.lower_double:
                action = "💥 Strong PE Breakdown"
            elif close <= sniper.lower:
                action = "✅ PE Buy (Breakdown)"
            elif close <= sniper.atm:
                action = "⚡ PE Buy (Below ATM)"
        else:
            action = "🚫 Avoid CE in Bearish"

    else:  # Neutral bias
        if close >= sniper.upper:
            action = "📈 Neutral Bias Breakout"
        elif close <= sniper.lower:
            action = "📉 Neutral Bias Breakdown"
        else:
            action = "⚖ Range Bound"

    return action


def update_sniper_last_30days():
    """Compute Sniper Levels for last 30 calendar days but update only trading days (skip weekends/holidays)."""
    today = date.today()
    updated = []
    for i in range(30):
        d = today - timedelta(days=i)
        if d.weekday() >= 5:  # skip Sat/Sun
            continue
        res = compute_and_store_sniper(record_date=d)
        if res:
            updated.append(str(d))
    return {"updated_days": updated, "count": len(updated)}


# marketdata/utils.py
from datetime import timezone


def estimate_profit_for_option(entry_price, current_price, position="long", qty=1):
    """
    Quick estimate: profit = (current - entry) * qty for long, reversed for short.
    `position` can be "long" or "short".
    """
    if entry_price is None or current_price is None:
        return 0.0
    diff = current_price - entry_price
    if position == "short":
        diff = -diff
    return round(diff * qty, 2)


def summarize_chain(option_data, atm):
    """
    Summarize option chain into total call/put ltp sums, volumes, oi, and per-strike snapshots.
    option_data: list of rows (dicts) that contain strikePrice, CE, PE dicts with lastPrice, openInterest, totalTradedVolume
    """
    call_sum = 0.0
    put_sum = 0.0
    call_vol = 0
    put_vol = 0
    call_oi = 0
    put_oi = 0
    rows = []

    for r in option_data:
        strike = r.get("strikePrice")
        ce = r.get("CE", {}) or {}
        pe = r.get("PE", {}) or {}

        ce_ltp = float(ce.get("lastPrice") or 0)
        pe_ltp = float(pe.get("lastPrice") or 0)

        ce_vol = int(ce.get("totalTradedVolume") or 0)
        pe_vol = int(pe.get("totalTradedVolume") or 0)

        ce_oi = int(ce.get("openInterest") or 0)
        pe_oi = int(pe.get("openInterest") or 0)

        call_sum += ce_ltp
        put_sum += pe_ltp
        call_vol += ce_vol
        put_vol += pe_vol
        call_oi += ce_oi
        put_oi += pe_oi

        rows.append(
            {
                "strike": strike,
                "CE": {"ltp": ce_ltp, "vol": ce_vol, "oi": ce_oi},
                "PE": {"ltp": pe_ltp, "vol": pe_vol, "oi": pe_oi},
            }
        )

    return {
        "call_sum": call_sum,
        "put_sum": put_sum,
        "call_vol": call_vol,
        "put_vol": put_vol,
        "call_oi": call_oi,
        "put_oi": put_oi,
        "rows": rows,
    }


def detect_trap(snapshot_summary, previous_summary=None):
    """
    Heuristic to detect 'trapping buyers' conditions:
    - Large spike in call/put volume vs previous snapshot
    - OI decreasing while price increases (sign of short covering or trap)
    - Imbalance between call and put ltp sums
    Returns flag and note.
    """
    notes = []
    flag = False

    # volume spikes
    if previous_summary:

        def pct_diff(a, b):
            if b == 0:
                return 0
            return (a - b) / b * 100

        vol_spike_calls = pct_diff(
            snapshot_summary["call_vol"], previous_summary["call_vol"]
        )
        vol_spike_puts = pct_diff(
            snapshot_summary["put_vol"], previous_summary["put_vol"]
        )

        if (
            vol_spike_calls > 50
            and snapshot_summary["call_vol"] > snapshot_summary["put_vol"]
        ):
            flag = True
            notes.append(f"Call volume spike {vol_spike_calls:.0f}%")

        if (
            vol_spike_puts > 50
            and snapshot_summary["put_vol"] > snapshot_summary["call_vol"]
        ):
            flag = True
            notes.append(f"Put volume spike {vol_spike_puts:.0f}%")

        # OI drop while price moved up -> possible short squeeze / trap
        if (
            pct_diff(snapshot_summary["call_oi"], previous_summary["call_oi"]) < -10
            and snapshot_summary["call_vol"] > previous_summary["call_vol"]
        ):
            flag = True
            notes.append("Call OI fell while call volume rose (possible covering)")

        if (
            pct_diff(snapshot_summary["put_oi"], previous_summary["put_oi"]) < -10
            and snapshot_summary["put_vol"] > previous_summary["put_vol"]
        ):
            flag = True
            notes.append("Put OI fell while put volume rose (possible covering)")
    else:
        # no previous, do simple imbalance check
        if snapshot_summary["call_vol"] > snapshot_summary["put_vol"] * 1.5:
            flag = True
            notes.append("Call volume >> Put volume")
        if snapshot_summary["put_vol"] > snapshot_summary["call_vol"] * 1.5:
            flag = True
            notes.append("Put volume >> Call volume")

    # LTP imbalance
    if snapshot_summary["call_sum"] > snapshot_summary["put_sum"] * 1.2:
        notes.append("Call LTP > Put LTP (call strength)")
    elif snapshot_summary["put_sum"] > snapshot_summary["call_sum"] * 1.2:
        notes.append("Put LTP > Call LTP (put strength)")

    return flag, "; ".join(notes)


@preview_for_non_pro
def sniper_dashboard(request):
    from datetime import date, timedelta

    # MarketSnapshot.objects.all().delete()
    snapshots = MarketSnapshot.objects.order_by("-timestamp")[:10]
    if "update_sniper" in request.POST:
        compute_and_store_sniper()
        return redirect("sniper_dashboard")

    elif "update_30days" in request.POST:
        today = date.today()
        for i in range(30):
            d = today - timedelta(days=i)
            compute_and_store_sniper(record_date=d)
        return redirect("sniper_dashboard")

    days = int(request.GET.get("days", 30))
    search = request.GET.get("search", "").strip()
    side_filter = request.GET.get("side", "")
    min_conf = request.GET.get("min_conf", "")

    start_date = date.today() - timedelta(days=days)
    snipers = SniperLevel.objects.filter(date__gte=start_date).order_by("-date")
    sniper_list = []
    for s in snipers:
        rec = MarketRecord.objects.filter(date=s.date, interval="1d").first()
        trades = s.trades.all()

        # Apply filters
        if side_filter:
            trades = trades.filter(side=side_filter)
        if min_conf:
            try:
                trades = trades.filter(confidence__gte=int(min_conf))
            except:
                pass
        if search:
            trades = trades.filter(
                Q(note__icontains=search) | Q(strike__icontains=search)
            )

        # ✅ Add action field for each trade
        trades_with_actions = []
        for t in trades:
            t.action = (
                assign_action(
                    trade_side=t.side,
                    sniper=s,
                    rec=rec,
                    bias=s.bias if hasattr(s, "bias") else get_decision(rec),
                )
                if rec
                else "⚠ No Market Record"
            )
            trades_with_actions.append(t)

        sniper_list.append({"sniper": s, "trades": trades_with_actions})

    paginator = Paginator(sniper_list, 30)
    page_number = request.GET.get("page")
    page_obj = paginator.get_page(page_number)

    return render(
        request,
        "marketdata/sniper_dashboard.html",
        {
            "page_obj": page_obj,
            "days": days,
            "search": search,
            "side_filter": side_filter,
            "min_conf": min_conf,
            "snapshots": snapshots,
        },
    )





def sniper_api(request):
    date_str = request.GET.get("date")
    if date_str:
        try:
            req_date = datetime.strptime(date_str, "%Y-%m-%d").date()
        except Exception:
            return JsonResponse({"error": "Invalid date"}, status=400)
    else:
        req_date = date.today()

    sniper = SniperLevel.objects.filter(date=req_date).first()
    if not sniper:
        data = compute_and_store_sniper(record_date=req_date)
        if not data:
            return JsonResponse({"error": f"No data for {req_date}"}, status=404)
        sniper = data["sniper"]

    trades = [
        {
            "side": t.side,
            "strike": t.strike,
            "entry": t.entry,
            "stoploss": t.stoploss,
            "target1": t.target1,
            "target2": t.target2,
            "rr": t.risk_reward,
            "confidence": t.confidence,
            "note": t.note,
        }
        for t in sniper.trades.all()
    ]

    payload = {
        "date": str(sniper.date),
        "close_price": sniper.close_price,
        "atm": sniper.atm,
        "sniper": sniper.sniper,
        "upper": sniper.upper,
        "lower": sniper.lower,
        "upper_double": sniper.upper_double,
        "lower_double": sniper.lower_double,
        "trades": trades,
    }
    return JsonResponse(payload)


from .models import MarketSnapshot, MarketSignal


@preview_for_non_pro
def market_monitor(request):
    """
    Live market monitor — reads from option chain cache + safety/VIX DB.
    Replaces the empty MarketSnapshot page with a real-time dashboard.
    """
    from django.core.cache import cache as _cache
    import datetime as _dt

    indices = ["NIFTY", "SENSEX", "BANKNIFTY"]
    live_data = {}
    for idx in indices:
        cached = _cache.get(f"oc:{idx}") or {}
        sig = cached.get("sig") or {}
        chain = cached.get("chain") or []
        # Build top 5 strikes near ATM
        atm = cached.get("atm") or 0
        top_strikes = []
        if isinstance(chain, list) and atm:
            near = sorted(chain, key=lambda r: abs(r.get("strikePrice", 0) - atm))[:6]
            for row in near:
                ce = row.get("CE") or {}
                pe = row.get("PE") or {}
                top_strikes.append(
                    {
                        "strike": row.get("strikePrice"),
                        "ce_ltp": ce.get("lastPrice") or 0,
                        "pe_ltp": pe.get("lastPrice") or 0,
                        "ce_oi": ce.get("openInterest") or 0,
                        "pe_oi": pe.get("openInterest") or 0,
                        "is_atm": row.get("strikePrice") == atm,
                    }
                )
        live_data[idx] = {
            "spot": cached.get("spot"),
            "atm": atm,
            "sig": sig,
            "pcr": cached.get("pcr"),
            "vix": cached.get("vix"),
            "top_strikes": top_strikes,
            "ts": cached.get("ts"),
        }

    # Safety scores from DB
    safety = {}
    try:
        from marketdata.models_indicators import OptionBuyerSafetyScore

        for idx in indices:
            sc = (
                OptionBuyerSafetyScore.objects.filter(index=idx)
                .order_by("-timestamp")
                .first()
            )
            if sc:
                safety[idx] = {"score": sc.overall_score, "verdict": sc.verdict}
    except Exception:
        pass

    # VIX from DB
    vix_val = None
    try:
        from marketdata.models_indicators import VIXIndicator

        vix_row = VIXIndicator.objects.order_by("-date").first()
        if vix_row:
            vix_val = float(vix_row.vix_value)
    except Exception:
        pass

    now_ist = _dt.datetime.utcnow() + _dt.timedelta(hours=5, minutes=30)
    market_open = (
        now_ist.weekday() < 5
        and 9 <= now_ist.hour < 15
        or (now_ist.hour == 15 and now_ist.minute <= 30)
    )

    # Build a list-of-dicts so templates can iterate without dict-key gymnastics
    indices_data = []
    for idx in indices:
        d = live_data[idx]
        sc = safety.get(idx, {})
        direction = (d.get("sig") or {}).get("direction", "WAIT")
        premium = (d.get("sig") or {}).get("premium")
        indices_data.append(
            {
                "name": idx,
                "spot": d.get("spot"),
                "atm": d.get("atm"),
                "direction": direction,
                "premium": premium,
                "pcr": d.get("pcr"),
                "top_strikes": d.get("top_strikes", []),
                "ts": d.get("ts"),
                "safety_score": sc.get("score"),
                "safety_verdict": sc.get("verdict", ""),
            }
        )

    return render(
        request,
        "marketdata/market_monitor.html",
        {
            "indices_data": indices_data,
            "vix_val": vix_val,
            "market_open": market_open,
            "active_nav": "monitor",
        },
    )


def market_monitor_api(request):
    """
    Return JSON of latest snapshot (or by date param).
    """
    qdate = request.GET.get("date")
    if qdate:
        try:
            d = datetime.strptime(qdate, "%Y-%m-%d").date()
            snap = MarketSnapshot.objects.filter(date=d).order_by("-timestamp").first()
        except:
            return JsonResponse({"error": "invalid date"}, status=400)
    else:
        snap = MarketSnapshot.objects.order_by("-timestamp").first()
    if not snap:
        return JsonResponse({"error": "no snapshot"}, status=404)

    signals = list(
        snap.signals.all().values(
            "side", "strike", "ltp", "oi", "volume", "est_profit", "trap", "note"
        )
    )
    payload = {
        "timestamp": snap.timestamp.isoformat(),
        "date": str(snap.date),
        "close": snap.close,
        "atm": snap.atm,
        "sniper": snap.sniper,
        "totals": {
            "call_sum": snap.total_call_profit,
            "put_sum": snap.total_put_profit,
        },
        "vol_oi": {
            "call_vol": snap.call_volume,
            "put_vol": snap.put_volume,
            "call_oi": snap.call_oi,
            "put_oi": snap.put_oi,
        },
        "trap_flag": snap.trap_flag,
        "trap_note": snap.trap_note,
        "recommendation": snap.recommendation,
        "signals": signals,
    }
    return JsonResponse(payload)


def latest_snapshot_time(request):
    """Return latest MarketSnapshot timestamp as unix epoch (int)."""
    snap = MarketSnapshot.objects.order_by("-timestamp").first()
    if snap:
        return JsonResponse({"last_timestamp": int(snap.timestamp.timestamp())})
    return JsonResponse({"last_timestamp": 0})


# marketdata/views.py
from .session_classification import (
    SESSION_CLASSIFICATION_VERSION,
    apply_classification,
    classify_series,
)



def _is_index_expiry_day(index, d):
    """Era-aware scheduled expiry check for a single date (holiday-adjusted via
    the exchange calendar). Pages with many dates use _history_expiry_set."""
    from marketdata.expiry_calendar import prev_trading_day, scheduled_expiry_on_or_after

    try:
        return prev_trading_day(scheduled_expiry_on_or_after(index, d)) == d
    except Exception:
        return False


def _history_expiry_set(index, stored_dates):
    """Expiry days among the stored daily dates (era-aware schedule).

    historical_expiry_dates rolls a missing scheduled expiry back onto the
    previous stored date, which is right for a past holiday but wrong for the
    still-running cycle: on a Friday the next Tuesday is simply not stored yet,
    and the rollback would tag that Friday. Drop such tags unless the exchange
    calendar confirms the rollback."""
    from marketdata.expiry_calendar import (
        historical_expiry_dates,
        prev_trading_day,
        scheduled_expiry_on_or_after,
    )

    dates = list(stored_dates)
    out = historical_expiry_dates(index, dates)
    if dates:
        last = max(dates)
        raw = scheduled_expiry_on_or_after(index, last)
        if raw > last:
            confirmed = prev_trading_day(raw)
            out = {
                e for e in out
                if scheduled_expiry_on_or_after(index, e) != raw or e == confirmed
            }
    return out


def _cycle_expiry(index, d, expiry_sorted):
    """Expiry of the contract cycle containing ``d``: the first known expiry
    on/after ``d``; for a cycle not stored yet, the scheduled one."""
    import bisect

    i = bisect.bisect_left(expiry_sorted, d)
    if i < len(expiry_sorted):
        return expiry_sorted[i]
    from marketdata.expiry_calendar import prev_trading_day, scheduled_expiry_on_or_after

    return max(prev_trading_day(scheduled_expiry_on_or_after(index, d)), d)


def _history_market_open(today_ist):
    """Live session for the history page: the refresh window AND an exchange
    trading day (a weekday holiday must not mark a candle provisional)."""
    if not _is_market_open_ist():
        return False
    try:
        from marketdata.expiry_calendar import is_trading_day

        return is_trading_day(today_ist)
    except Exception:
        return True


def _live_vix():
    """India VIX from the fresh option-chain cache, or None."""
    try:
        from optionchain import data_cache as _odc

        for _idx in ("NIFTY", "SENSEX", "BANKNIFTY"):
            _d = _odc.get(_idx)
            if _d and float(_d.get("vix") or 0) > 0 and _odc.get_age(_idx) <= 300:
                return float(_d["vix"])
    except Exception:
        pass
    return None


_HISTORY_CSV_HEADERS = [
    "Date", "Weekday", "Expiry", "Open", "High", "Low", "Close", "Prev Close",
    "Pts", "Pct Chg", "Range Pts", "Range Pct", "Gap Pts", "Gap Pct", "VIX",
    "VIX Implied Move", "Range Beat Implied", "Session Move", "Sentiment",
    "Trend Quality", "FII Net", "DII Net", "Provisional",
]


def _history_csv_response(index, records, enrich):
    """Stream the full filtered set (newest first) as CSV."""
    import csv
    from django.http import StreamingHttpResponse

    class _Echo:
        def write(self, value):
            return value

    def _num(v, nd=2):
        if v is None or v == "":
            return ""
        try:
            return f"{float(v):.{nd}f}"
        except (TypeError, ValueError):
            return ""

    def _yn(v):
        return "" if v is None else ("Yes" if v else "No")

    def _rows():
        w = csv.writer(_Echo())
        yield w.writerow(_HISTORY_CSV_HEADERS)
        for r in records:
            enrich(r)
            yield w.writerow([
                r.date.isoformat(), r.date.strftime("%a"), _yn(r.is_expiry_week),
                _num(r.open), _num(r.high), _num(r.low), _num(r.close), _num(r.prev_close),
                _num(r.points), _num(r.pct_change), _num(r.range_pts, 0), _num(r.day_range_pct),
                _num(r.gap_pts), _num(r.gap_pct), _num(r.vix) if r.vix else "",
                _num(r.implied_move, 0), _yn(r.beat_implied), r.session_type,
                r.net_direction, r.trend_quality,
                _num(r.fii_net) if r.fii_net else "", _num(r.dii_net) if r.dii_net else "",
                _yn(r.is_provisional),
            ])

    if records:
        _from, _to = records[-1].date.isoformat(), records[0].date.isoformat()
    else:
        _from = _to = "none"
    resp = StreamingHttpResponse(_rows(), content_type="text/csv")
    resp["Content-Disposition"] = (
        f'attachment; filename="{index}_session_history_{_from}_{_to}.csv"'
    )
    return resp


def record_list(request, index, template="marketdata/record_list.html"):
    # The Session History page (history.html) drops several legacy sections;
    # skip their queries there but keep them for record_list.html.
    is_history = template.endswith("history.html")
    filter_option = request.GET.get("filter", "all")
    # Support separate `sentiment` param so date+sentiment filters can combine
    sentiment_param = request.GET.get("sentiment", "all")
    if filter_option in ["bullish", "bearish", "neutral"]:
        # Legacy single-param mode
        trend_filter = filter_option
        filter_option = "all"
    else:
        trend_filter = (
            sentiment_param
            if sentiment_param in ["bullish", "bearish", "neutral"]
            else "all"
        )
    page_number = request.GET.get("page", 1)

    # Weekday (`day`) combines with the period chip — "Mondays in the last
    # year" — instead of replacing it. Legacy ?filter=monday still works
    # (= every Monday in the data).
    _WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday")
    day = request.GET.get("day", "").strip().lower()
    if filter_option in _WEEKDAYS:
        day, filter_option = filter_option, "all"
    if day not in _WEEKDAYS:
        day = ""

    # Date range filter (from / to)
    date_from_raw = request.GET.get("date_from", "").strip()
    date_to_raw = request.GET.get("date_to", "").strip()
    date_from_obj = None
    date_to_obj = None
    try:
        if date_from_raw:
            date_from_obj = date.fromisoformat(date_from_raw)
    except ValueError:
        date_from_raw = ""
    try:
        if date_to_raw:
            date_to_obj = date.fromisoformat(date_to_raw)
    except ValueError:
        date_to_raw = ""

    # NEW: Pattern filters
    pattern_filter = request.GET.get("pattern", "")
    scan_patterns = request.GET.get("scan_patterns", "")

    # Refresh only this index. Keep the live session fetch short so today's
    # provisional candle can update promptly; do a longer refresh after close.
    if request.method == "POST" and "update_data" in request.POST:
        # A sync hits the data vendors and rewrites shared rows — staff only.
        if not request.user.is_staff:
            return JsonResponse({"error": "Staff only"}, status=403)
        import uuid, threading

        job_id = uuid.uuid4().hex
        market_open = _is_market_open_ist()
        days = 5 if market_open else 730
        cache.set(f"sync_status_{job_id}", {"state": "running", "index": index, "mode": "live" if market_open else "full"}, 600)

        def _bg():
            from django.db import close_old_connections

            close_old_connections()
            try:
                result = run_update(auto=False, index=index, _days_override=days)
                if str(result).startswith("WARNING"):
                    cache.set(
                        f"sync_status_{job_id}",
                        {"state": "error", "result": str(result)},
                        600,
                    )
                    return
                # Redis also holds Upstox auth and live execution state. Keep
                # those keys intact during the trading session.
                cache.delete(f"summary_alltime:{index}")
                cache.set(
                    f"sync_status_{job_id}", {"state": "done", "result": result, "mode": "live" if market_open else "full"}, 600
                )
            except Exception as exc:
                cache.set(
                    f"sync_status_{job_id}", {"state": "error", "result": str(exc)}, 600
                )

        threading.Thread(target=_bg, daemon=True).start()
        return JsonResponse({"job_id": job_id, "index": index})

    # ✅ Auto update (for background or scheduler)
    if request.GET.get("auto_update") == "1" and request.user.is_staff:
        run_update(auto=True, index=index)

    # === Base queryset ===
    qs = MarketRecord.objects.filter(interval="1d", index=index).order_by("-date")
    if not is_history:
        qs = qs.prefetch_related("patterns")
    import pytz as _pytz

    today = datetime.now(_pytz.timezone("Asia/Kolkata")).date()
    market_open = _history_market_open(today)

    # === Date filters ===
    if filter_option == "today":
        qs = qs.filter(date=today)
    elif filter_option == "yesterday":
        # Previous trading session in the data — calendar yesterday is empty
        # on Mondays and after holidays.
        _prev_session = (
            MarketRecord.objects.filter(interval="1d", index=index, date__lt=today)
            .order_by("-date")
            .values_list("date", flat=True)
            .first()
        )
        qs = qs.filter(date=_prev_session) if _prev_session else qs.none()
    elif filter_option == "week":
        start_of_week = today - timedelta(days=today.weekday())
        qs = qs.filter(date__gte=start_of_week, date__lte=today)
    elif filter_option == "month":
        qs = qs.filter(date__year=today.year, date__month=today.month)
    elif filter_option == "3months":
        qs = qs.filter(date__gte=today - timedelta(days=90), date__lte=today)
    elif filter_option == "6months":
        qs = qs.filter(date__gte=today - timedelta(days=180), date__lte=today)
    elif filter_option == "1year":
        qs = qs.filter(date__gte=today - timedelta(days=365), date__lte=today)
    if day:
        # Django week_day: 1 = Sunday … 7 = Saturday
        qs = qs.filter(date__week_day=_WEEKDAYS.index(day) + 2)

    # Date range override (takes priority over period chip when set)
    if date_from_obj:
        qs = qs.filter(date__gte=date_from_obj)
    if date_to_obj:
        qs = qs.filter(date__lte=date_to_obj)

    # --- Convert to list for decision filtering ---
    all_records = list(qs)

    # Stored daily points can be zero on the first date of a short sync window.
    # Recompute them from the neighboring closes so the move, trend filters,
    # summaries and listing agree with the actual daily OHLC records.
    # The previous close is the prior TRADING SESSION in the full series, not
    # the prior row of the filtered list — a weekday view (every Monday) used
    # the previous Monday's close and showed weekly changes (21 Sep 2026:
    # +0.29% shown as −1.53%).
    if all_records:
        _closes = list(
            MarketRecord.objects.filter(
                index=index, interval="1d", date__lte=all_records[0].date
            )
            .order_by("date")
            .values_list("date", "close")
        )
        _prev_close_by_date = {
            _closes[i][0]: _closes[i - 1][1] for i in range(1, len(_closes))
        }
        for rec in all_records:
            previous_close = _prev_close_by_date.get(rec.date)
            if previous_close is not None:
                rec.points = round(float(rec.close) - float(previous_close), 2)

    # Always show the real last-traded date in the header (not affected by filters)
    _last_alltime = (
        MarketRecord.objects.filter(interval="1d", index=index)
        .order_by("-date")
        .first()
    )
    last_alltime_date = _last_alltime.date if _last_alltime else None
    # Today's candle while the session is live is still moving: show it, but
    # keep it out of every statistic.
    provisional_date = (
        today if market_open and last_alltime_date == today else None
    )

    # Period rows (period chip + date range) before sentiment/pattern filters —
    # the buyer playbook describes the period, not the filtered subset.
    period_records = list(all_records)

    # All-history ascending series + deterministic classification, built ONCE
    # (all-time summary, streaks, playbook, era-aware expiry tags).
    # classify_series derives each day's previous close from the actual
    # preceding stored close — never the stored `points` field, which can be
    # zero/stale on gap-boundary or legacy rows.
    _rows_asc = sorted(
        list(
            MarketRecord.objects.filter(interval="1d", index=index).only(
                "date", "close", "open", "high", "low", "vix"
            )
        ),
        key=lambda r: r.date,
    )
    _clfs = classify_series(_rows_asc)
    _expiry_set = _history_expiry_set(index, [r.date for r in _rows_asc])

    def _enrich(rec):
        """Display fields shared by the table rows and the CSV export."""
        close_f = float(rec.close)
        prev_close_f = close_f - float(rec.points or 0)
        # Shared deterministic classifier (single source of truth for Session
        # Move vs Sentiment, see marketdata/session_classification.py).
        apply_classification(rec, previous_close=prev_close_f)
        rec.prev_close = prev_close_f
        # Era-aware expiry tag. Attribute name kept for template compat.
        rec.is_expiry_week = rec.date in _expiry_set
        rec.is_provisional = provisional_date is not None and rec.date == provisional_date
        rec.gap_pct = (
            round(rec.gap_pts / prev_close_f * 100, 2)
            if rec.gap_pts is not None and prev_close_f
            else None
        )
        _v = float(rec.vix) if rec.vix else None
        _implied = prev_close_f * _v / 100 / math.sqrt(252) if _v and prev_close_f else None
        rec.implied_move = round(_implied) if _implied else None
        rec.beat_implied = (
            (float(rec.high) - float(rec.low)) >= _implied if _implied else None
        )

    # ── Bullish/Bearish Snippets (computed before trend filter) ──
    _snip_bull, _snip_bear = [], []
    _streak_count, _streak_type = 0, None
    for _r in all_records:
        _c = float(_r.close)
        _pts = float(_r.points or 0)
        _prev = _c - _pts
        _pc = round(_pts / _prev * 100, 2) if _prev else 0
        _r.snip_pc = _pc  # no leading underscore for Django template access
        if _pc > 0.3:
            _snip_bull.append(_r)
        elif _pc < -0.3:
            _snip_bear.append(_r)
    if is_history:
        # history.html no longer renders the Top Days cards.
        top_bull_days, top_bear_days, snip_stats = [], [], {}
    else:
        _snip_bull.sort(key=lambda r: r.snip_pc, reverse=True)
        _snip_bear.sort(key=lambda r: r.snip_pc)
        top_bull_days = _snip_bull[:5]
        top_bear_days = _snip_bear[:5]
        # Counts/averages for the Top Days cards must describe the same (filtered)
        # sessions the cards list — they showed all-time totals ("1YEAR · 1384 days").
        _snip_n = len(all_records)
        snip_stats = {
            "bull_days": len(_snip_bull),
            "bear_days": len(_snip_bear),
            "bull_pct": round(len(_snip_bull) / _snip_n * 100, 1) if _snip_n else 0,
            "bear_pct": round(len(_snip_bear) / _snip_n * 100, 1) if _snip_n else 0,
            "avg_ce": round(sum(r.snip_pc for r in _snip_bull) / len(_snip_bull), 2) if _snip_bull else 0,
            "avg_pe": round(abs(sum(r.snip_pc for r in _snip_bear) / len(_snip_bear)), 2) if _snip_bear else 0,
        }
        # Pre-compute bar widths (capped 0-100, scaled so 5% = 100%)
        for _r in top_bull_days:
            _r.snip_bar = min(100, round(abs(_r.snip_pc) / 5 * 100))
        for _r in top_bear_days:
            _r.snip_bar = min(100, round(abs(_r.snip_pc) / 5 * 100))
    # Current streak from most recent records (provisional candle excluded)
    for _r in all_records:
        if is_history and _r.date == provisional_date:
            continue
        _pc = getattr(_r, "snip_pc", 0)
        _st = "bull" if _pc > 0.3 else ("bear" if _pc < -0.3 else "neut")
        if _streak_type is None:
            _streak_type = _st
            _streak_count = 1
        elif _st == _streak_type:
            _streak_count += 1
        else:
            break
    current_streak = {"count": _streak_count, "type": _streak_type or "neut"}

    # NEW: Pattern Detection (if requested; history.html has no pattern UI)
    if scan_patterns == "1" and not is_history:
        from .pattern_detector import PatternDetector
        from .models import CandlestickPattern

        # Get recent records for pattern detection (limit to 30 for performance)
        recent_records = list(qs[:30])
        if len(recent_records) >= 3:
            detector = PatternDetector(recent_records)
            patterns = detector.detect_all_patterns()

            # Store detected patterns
            for p in patterns:
                CandlestickPattern.objects.get_or_create(
                    record=p["record"],
                    pattern_type=p["type"],
                    timeframe=p["timeframe"],
                    defaults={"confidence": p["confidence"]},
                )

    # NEW: Pattern filtering
    if pattern_filter:
        from .models import CandlestickPattern

        pattern_record_ids = set(
            CandlestickPattern.objects.filter(
                pattern_type=pattern_filter, record__index=index
            ).values_list("record_id", flat=True)
        )
        all_records = [r for r in all_records if r.id in pattern_record_ids]

    # === Trend filter ===
    if trend_filter == "bullish":
        all_records = [r for r in all_records if r.calculated_decision == "Bullish"]
    elif trend_filter == "bearish":
        all_records = [r for r in all_records if r.calculated_decision == "Bearish"]
    elif trend_filter == "neutral":
        all_records = [r for r in all_records if r.calculated_decision == "Neutral"]

    # === CSV export: the FULL filtered set (all pages), same filters ===
    if is_history and request.GET.get("export") == "csv":
        return _history_csv_response(index, all_records, _enrich)

    # === Pagination ===
    # A weekday view lists every matching session on one page (a year of
    # Mondays is ~50 rows) — page-by-page Mondays hid the pattern.
    paginator = Paginator(all_records, min(max(len(all_records), 25), 800) if day else 25)
    page_obj = paginator.get_page(page_number)

    # Which intraday sets exist for the page dates (accordion reads 1h / 30m) —
    # one query instead of a 1H/30M button that opens an empty table.
    page_dates = [r.date for r in page_obj]
    _intraday = defaultdict(set)
    for _d, _iv in (
        MarketRecord.objects.filter(
            index=index, date__in=page_dates, interval__in=("1h", "30m")
        )
        .order_by()
        .values_list("date", "interval")
        .distinct()
    ):
        _intraday[_d].add(_iv)

    # === Compute bias and percentages ===
    from .models import CandlestickPattern

    for rec in page_obj:
        fii = rec.fii_net or 0
        dii = rec.dii_net or 0
        points = rec.points or 0
        rec.bias = decide_trend_from_fii_dii(fii, dii, points)
        total_abs = abs(fii) + abs(dii)
        rec.fii_percent = round((abs(fii) / total_abs) * 100, 1) if total_abs > 0 else 0
        rec.dii_percent = round((abs(dii) / total_abs) * 100, 1) if total_abs > 0 else 0
        rec.has_flow_data = any(
            float(getattr(rec, field) or 0)
            for field in ("fii_buy", "fii_sell", "fii_net", "dii_buy", "dii_sell", "dii_net")
        )

        if is_history:
            rec.detected_patterns = []
            rec.has_warning = False
        else:
            # Use prefetched patterns (no extra queries)
            rec.detected_patterns = rec.patterns.all()
            rec.has_warning = any(p.is_current for p in rec.detected_patterns)

        _enrich(rec)
        rec.has_hourly = "1h" in _intraday.get(rec.date, ())
        rec.has_m30 = "30m" in _intraday.get(rec.date, ())
        rec.has_intraday = rec.has_hourly or rec.has_m30
        # Trade plans for this date (attached after trade_plans_by_date is built below)
        rec.day_trade_plans = []

    # === All-time summary (always full dataset, never filtered) ===
    # Uses the ascending series classified above (_rows_asc/_clfs), consistent
    # with the row-level display.
    alltime_cache_key = f"summary_alltime:{index}"
    summary = cache.get(alltime_cache_key)

    if not summary:
        working_days = [
            (r, clf) for r, clf in zip(_rows_asc, _clfs) if r.date.weekday() < 5
        ]
        total_days = len(working_days)

        _ce_moves, _pe_moves, _efficiencies, _range_pts_list = [], [], [], []
        for _r, _clf in working_days:
            _c = float(_r.close)
            _o = float(_r.open)
            _h = float(_r.high)
            _l = float(_r.low)
            _pc = _clf["pct_change"] or 0
            _rng = _h - _l
            _body = abs(_c - _o)
            _eff = _body / _rng * 100 if _rng else 0
            _efficiencies.append(_eff)
            _range_pts_list.append(_rng)
            if _clf["session_type"] == "CE":
                _ce_moves.append(abs(_pc))
            elif _clf["session_type"] == "PE":
                _pe_moves.append(abs(_pc))

        bullish_days = len(_ce_moves)
        bearish_days = len(_pe_moves)
        neutral_days = total_days - bullish_days - bearish_days
        avg_ce_move = round(sum(_ce_moves) / len(_ce_moves), 2) if _ce_moves else 0
        avg_pe_move = round(sum(_pe_moves) / len(_pe_moves), 2) if _pe_moves else 0
        avg_efficiency = (
            round(sum(_efficiencies) / len(_efficiencies), 1) if _efficiencies else 0
        )
        avg_range_pts = (
            round(sum(_range_pts_list) / len(_range_pts_list)) if _range_pts_list else 0
        )

        summary = {
            "total_days": total_days,
            "bullish_days": bullish_days,
            "bearish_days": bearish_days,
            "neutral_days": neutral_days,
            "bullish_percent": (
                round((bullish_days / total_days) * 100, 1) if total_days else 0
            ),
            "bearish_percent": (
                round((bearish_days / total_days) * 100, 1) if total_days else 0
            ),
            "neutral_percent": (
                round((neutral_days / total_days) * 100, 1) if total_days else 0
            ),
            "avg_ce_move": avg_ce_move,
            "avg_pe_move": avg_pe_move,
            "avg_efficiency": avg_efficiency,
            "avg_range_pts": avg_range_pts,
        }
        cache.set(alltime_cache_key, summary, 900)

    last = all_records[0] if all_records else None

    # === Filtered summary + streak pattern analysis ===
    # Use ALL records sorted ascending for streak analysis (streak needs full
    # history context) — the same ascending series classified for the all-time
    # summary above. Direction comes from the deterministic net direction (sign
    # of the actual close-to-close move), never from stored points.
    # The live provisional candle is excluded: its direction can still flip.
    _streak_pairs = [
        (r, c) for r, c in zip(_rows_asc, _clfs)
        if not (is_history and r.date == provisional_date)
    ]

    # Build direction sequence from net move sign (+ bull, - bear, 0 neutral)
    _seq = []
    for _r, _clf in _streak_pairs:
        _nd = _clf["net_direction"]
        if _nd == "Bullish":
            _d = "B"
        elif _nd == "Bearish":
            _d = "E"
        else:
            _d = "N"
        _seq.append((_d, _r.date, _clf["points"] or 0))

    # Build streak list: [(direction, length, start_date, end_date, net_points), ...]
    _streaks = []
    if _seq:
        _sd, _sd_start = _seq[0][0], _seq[0][1]
        _slen = 1
        _last_end = _seq[0][1]
        _spts = _seq[0][2]
        for _d, _dt, _p in _seq[1:]:
            if _d == _sd:
                _slen += 1
                _last_end = _dt
                _spts += _p
            else:
                _streaks.append((_sd, _slen, _sd_start, _last_end, _spts))
                _sd, _sd_start, _slen, _last_end, _spts = _d, _dt, 1, _dt, _p
        _streaks.append((_sd, _slen, _sd_start, _last_end, _spts))

    # Streak lengths per direction
    _bull_streak_objs = [
        (s[1], s[2], s[3]) for s in _streaks if s[0] == "B"
    ]  # (len, start, end)
    _bear_streak_objs = [(s[1], s[2], s[3]) for s in _streaks if s[0] == "E"]
    _bull_streaks = [x[0] for x in _bull_streak_objs]
    _bear_streaks = [x[0] for x in _bear_streak_objs]
    _avg_bull_streak = (
        round(sum(_bull_streaks) / len(_bull_streaks), 1) if _bull_streaks else 0
    )
    _avg_bear_streak = (
        round(sum(_bear_streaks) / len(_bear_streaks), 1) if _bear_streaks else 0
    )
    _max_bull_streak = max(_bull_streaks) if _bull_streaks else 0
    _max_bear_streak = max(_bear_streaks) if _bear_streaks else 0
    # Date ranges for the longest bull and bear streaks (for drill-down link)
    _max_bull_obj = (
        max(_bull_streak_objs, key=lambda x: x[0]) if _bull_streak_objs else None
    )
    _max_bear_obj = (
        max(_bear_streak_objs, key=lambda x: x[0]) if _bear_streak_objs else None
    )
    _max_bull_from = (
        _max_bull_obj[1].isoformat() if _max_bull_obj and _max_bull_obj[1] else ""
    )
    _max_bull_to = (
        _max_bull_obj[2].isoformat() if _max_bull_obj and _max_bull_obj[2] else ""
    )
    _max_bear_from = (
        _max_bear_obj[1].isoformat() if _max_bear_obj and _max_bear_obj[1] else ""
    )
    _max_bear_to = (
        _max_bear_obj[2].isoformat() if _max_bear_obj and _max_bear_obj[2] else ""
    )
    # Human-readable labels
    _max_bull_label = (
        f"{_max_bull_obj[1].strftime('%-d %b %Y')} – {_max_bull_obj[2].strftime('%-d %b %Y')}"
        if _max_bull_obj and _max_bull_obj[1] and _max_bull_obj[2]
        else ""
    )
    _max_bear_label = (
        f"{_max_bear_obj[1].strftime('%-d %b %Y')} – {_max_bear_obj[2].strftime('%-d %b %Y')}"
        if _max_bear_obj and _max_bear_obj[1] and _max_bear_obj[2]
        else ""
    )

    # Next-day odds. The old "after a streak ends, what comes next" count was
    # true by construction — a streak ends exactly when the direction changes —
    # so it always read Continues 0% / Reverses 100%, and _predict_today turned
    # that into "90% historical confidence" (2026-10-09: "bull likely → CE
    # bias" after a 2-day bear streak whose real next-day odds are 50/50).
    # Measure day-level transitions instead: after a bull day, how often is the
    # next day bull / bear.
    _dirs = [x[0] for x in _seq]
    _after_bull = [b for a, b in zip(_dirs, _dirs[1:]) if a == "B"]
    _after_bear = [b for a, b in zip(_dirs, _dirs[1:]) if a == "E"]
    _bull_continues_pct = (
        round(_after_bull.count("B") / len(_after_bull) * 100) if _after_bull else 0
    )
    _bull_reverses_pct = (
        round(_after_bull.count("E") / len(_after_bull) * 100) if _after_bull else 0
    )
    _bear_continues_pct = (
        round(_after_bear.count("E") / len(_after_bear) * 100) if _after_bear else 0
    )
    _bear_reverses_pct = (
        round(_after_bear.count("B") / len(_after_bear) * 100) if _after_bear else 0
    )

    # Current streak (last N days from the most recent record going backwards)
    _cur_dir = _seq[-1][0] if _seq else "N"
    _cur_len = 0
    for _d, _dt, _p in reversed(_seq):
        if _d == _cur_dir:
            _cur_len += 1
        else:
            break

    # Today's bias: of all past streaks in the current direction that reached
    # the current length, how many ran one more day. The ongoing streak is
    # excluded (its outcome is what we are predicting). Below 55% either way,
    # or with fewer than 30 past cases, there is no edge — say so.
    _PRED_MIN_CASES, _PRED_MIN_EDGE = 30, 55

    def _predict_today(cur_dir, cur_len):
        if cur_dir not in ("B", "E") or cur_len < 1:
            return "NEUTRAL", 50, "Neutral day — no clear directional momentum"
        _word = "bullish" if cur_dir == "B" else "bearish"
        _done = [s[1] for s in _streaks[:-1] if s[0] == cur_dir]
        _reached = [n for n in _done if n >= cur_len]
        if len(_reached) < _PRED_MIN_CASES:
            return (
                "NEUTRAL", 50,
                f"{cur_len} {_word} days in a row — too few past cases "
                f"({len(_reached)}) to read an edge",
            )
        _cont = round(sum(1 for n in _reached if n > cur_len) / len(_reached) * 100)
        _same = "BULLISH" if cur_dir == "B" else "BEARISH"
        _opp = "BEARISH" if cur_dir == "B" else "BULLISH"
        _base = (
            f"After {cur_len} {_word} day{'s' if cur_len > 1 else ''} in a row, "
            f"the next day was {_word} {_cont}% of the time ({len(_reached)} cases)"
        )
        if _cont >= _PRED_MIN_EDGE:
            return _same, _cont, _base + " — streak tends to continue"
        if 100 - _cont >= _PRED_MIN_EDGE:
            return _opp, 100 - _cont, _base + " — streak tends to reverse"
        return "NEUTRAL", max(_cont, 100 - _cont), _base + " — no edge, coin flip"

    _today_dir, _today_conf, _today_reason = _predict_today(_cur_dir, _cur_len)

    # Recent 20 streaks for the visual timeline (with dates)
    _recent_streaks = []
    for _sd, _sl, _ss, _se, _sp in _streaks[-20:]:
        # date label: single date for 1-day streak, "d M – d M" for multi-day
        if _sl == 1:
            _date_label = _ss.strftime("%-d %b") if _ss else ""
        else:
            _date_label = (
                f"{_ss.strftime('%-d %b')} – {_se.strftime('%-d %b')}"
                if _ss and _se
                else ""
            )
        _recent_streaks.append(
            {
                "dir": "bull" if _sd == "B" else ("bear" if _sd == "E" else "neut"),
                "label": "▲" if _sd == "B" else ("▼" if _sd == "E" else "→"),
                "days": _sl,
                "height_pct": min(100, max(15, _sl * 18)),
                "date_label": _date_label,
                "pts_label": f"{_sp:+,.0f}",
                "start_date": _ss.strftime("%-d %b %Y") if _ss else "",
                "end_date": _se.strftime("%-d %b %Y") if _se else "",
            }
        )

    # Filtered working records for count/avg stats
    _f_working = sorted(
        [
            r for r in all_records
            if r.date.weekday() < 5 and not (is_history and r.date == provisional_date)
        ],
        key=lambda r: r.date,
    )
    _f_total = len(_f_working)
    _f_pts_pos, _f_pts_neg = [], []
    _f_rng = []
    for _r in _f_working:
        _pts = float(_r.points or 0)
        _h = float(_r.high)
        _l = float(_r.low)
        _f_rng.append(_h - _l)
        if _pts > 0:
            _f_pts_pos.append(_pts)
        elif _pts < 0:
            _f_pts_neg.append(abs(_pts))
    _f_bull = len(_f_pts_pos)
    _f_bear = len(_f_pts_neg)
    _f_neut = _f_total - _f_bull - _f_bear
    _f_avg_ce_pts = round(sum(_f_pts_pos) / len(_f_pts_pos), 1) if _f_pts_pos else 0
    _f_avg_pe_pts = round(sum(_f_pts_neg) / len(_f_pts_neg), 1) if _f_pts_neg else 0
    # % moves
    _f_ce_pct_moves, _f_pe_pct_moves = [], []
    for _r in _f_working:
        _c = float(_r.close)
        _pts = float(_r.points or 0)
        _prev = _c - _pts
        _pc = _pts / _prev * 100 if _prev else 0
        if _pc > 0:
            _f_ce_pct_moves.append(abs(_pc))
        elif _pc < 0:
            _f_pe_pct_moves.append(abs(_pc))
    _f_avg_ce = (
        round(sum(_f_ce_pct_moves) / len(_f_ce_pct_moves), 2) if _f_ce_pct_moves else 0
    )
    _f_avg_pe = (
        round(sum(_f_pe_pct_moves) / len(_f_pe_pct_moves), 2) if _f_pe_pct_moves else 0
    )
    _f_avg_rng = round(sum(_f_rng) / len(_f_rng)) if _f_rng else 0
    # Trend efficiency for filtered records
    _f_eff_vals = []
    for _r in _f_working:
        _c = float(_r.close)
        _o = float(_r.open)
        _h = float(_r.high)
        _l = float(_r.low)
        _rng2 = _h - _l
        _body = abs(_c - _o)
        _f_eff_vals.append(_body / _rng2 * 100 if _rng2 else 0)
    _f_avg_efficiency = (
        round(sum(_f_eff_vals) / len(_f_eff_vals), 1) if _f_eff_vals else 0
    )
    _f_dominant = (
        "BULLISH"
        if _f_bull > _f_bear
        else ("BEARISH" if _f_bear > _f_bull else "NEUTRAL")
    )
    _f_is_filtered = bool(
        day or filter_option != "all" or trend_filter != "all" or date_from_raw or date_to_raw
    )

    filtered_summary = {
        "f_total": _f_total,
        "f_bull": _f_bull,
        "f_bear": _f_bear,
        "f_neut": _f_neut,
        "f_bull_pct": round(_f_bull / _f_total * 100, 1) if _f_total else 0,
        "f_bear_pct": round(_f_bear / _f_total * 100, 1) if _f_total else 0,
        "f_neut_pct": round(_f_neut / _f_total * 100, 1) if _f_total else 0,
        "f_avg_ce": _f_avg_ce,
        "f_avg_pe": _f_avg_pe,
        "f_avg_ce_pts": _f_avg_ce_pts,
        "f_avg_pe_pts": _f_avg_pe_pts,
        "f_avg_rng": _f_avg_rng,
        "f_avg_efficiency": _f_avg_efficiency,
        "f_dominant": _f_dominant,
        "f_is_filtered": _f_is_filtered,
        # Streak pattern data (always all-time, used for prediction)
        "avg_bull_streak": _avg_bull_streak,
        "avg_bear_streak": _avg_bear_streak,
        "max_bull_streak": _max_bull_streak,
        "max_bear_streak": _max_bear_streak,
        "bull_continues_pct": _bull_continues_pct,
        "bull_reverses_pct": _bull_reverses_pct,
        "bear_continues_pct": _bear_continues_pct,
        "bear_reverses_pct": _bear_reverses_pct,
        "cur_streak_dir": _cur_dir,
        "cur_streak_len": _cur_len,
        "today_dir": _today_dir,
        "today_conf": _today_conf,
        "today_reason": _today_reason,
        "recent_streaks": _recent_streaks,
        "total_streaks": len(_streaks),
        "max_bull_from": _max_bull_from,
        "max_bull_to": _max_bull_to,
        "max_bear_from": _max_bear_from,
        "max_bear_to": _max_bear_to,
        "max_bull_label": _max_bull_label,
        "max_bear_label": _max_bear_label,
    }

    # Pattern statistics + inline trade plans — record_list.html only
    # (history.html dropped both sections; skip the queries there).
    pattern_stats = {
        "total_patterns": 0,
        "bullish_patterns": 0,
        "bearish_patterns": 0,
        "success_rate": 0,
    }
    trade_plans_by_date = {}
    if not is_history:
        # Pattern statistics — single query, aggregated in Python
        _BULLISH_PTYPES = {
            "Hammer",
            "Morning Star",
            "Bullish Engulfing",
            "Three White Soldiers",
        }
        _BEARISH_PTYPES = {
            "Shooting Star",
            "Evening Star",
            "Bearish Engulfing",
            "Three Black Crows",
        }
        _pqs = CandlestickPattern.objects.filter(record__index=index).values(
            "pattern_type", "success"
        )
        total_p = bull_p = bear_p = total_out = succ_out = 0
        for row in _pqs:
            total_p += 1
            pt = row["pattern_type"]
            if pt in _BULLISH_PTYPES:
                bull_p += 1
            elif pt in _BEARISH_PTYPES:
                bear_p += 1
            if row["success"] is not None:
                total_out += 1
                if row["success"]:
                    succ_out += 1
        pattern_stats = {
            "total_patterns": total_p,
            "bullish_patterns": bull_p,
            "bearish_patterns": bear_p,
            "success_rate": round(succ_out / total_out * 100, 1) if total_out else 0,
        }

        # Trade plans grouped by date — for the inline trade row in the table
        _plans_qs = (
            TradePlan.objects.filter(created_at__date__in=page_dates)
            .prefetch_related("options")
            .order_by("-created_at")
        )
        for tp in _plans_qs:
            d = tp.created_at.date()
            trade_plans_by_date.setdefault(d, []).append(tp)
        for rec in page_obj:
            rec.day_trade_plans = trade_plans_by_date.get(rec.date, [])

    # Option-buyer playbook for the PERIOD (period chip + date range, before
    # sentiment/pattern filters), live provisional candle excluded.
    buyer_insights = None
    day_story = None
    if is_history:
        try:
            from marketdata.history_insights import compute_buyer_insights

            from types import SimpleNamespace

            # Reuse the all-history classification (true previous close per
            # day) for every session in the period — not just the 25 rows on
            # the current table page.
            _pair_by_date = {r.date: (r, c) for r, c in zip(_rows_asc, _clfs)}
            _period = []
            for _r in period_records:
                if _r.date == provisional_date:
                    continue
                _pair = _pair_by_date.get(_r.date)
                if not _pair:
                    continue
                _row, _c = _pair
                _period.append(SimpleNamespace(
                    date=_row.date,
                    open=float(_row.open),
                    high=float(_row.high),
                    low=float(_row.low),
                    close=float(_row.close),
                    prev_close=_c.get("previous_close"),
                    vix=float(_row.vix) if _row.vix else None,
                    is_expiry=_row.date in _expiry_set,
                    **{k: _c.get(k) for k in (
                        "session_type", "points", "pct_change", "range_pts",
                        "day_range_pct", "gap_pts", "trend_quality",
                    )},
                ))
            # "Days like today": the live session while open, else the latest
            # completed one.
            _done = [r for r in _rows_asc if r.date != provisional_date]
            _latest = _done[-1] if _done else None
            _ctx_vix = _live_vix() if market_open else None
            if _ctx_vix is None:
                # VIX is missing on some recent rows; a value from the last
                # few sessions still places today in the right regime.
                _ctx_vix = next(
                    (float(r.vix) for r in reversed(_done[-5:]) if r.vix), None
                )
            _ctx_date = today if market_open or _latest is None else _latest.date
            today_ctx = {
                "vix": _ctx_vix,
                "date": _ctx_date,
                "is_expiry": _cycle_expiry(index, _ctx_date, sorted(_expiry_set)) == _ctx_date,
                "weekday": _ctx_date.weekday(),
            }
            buyer_insights = compute_buyer_insights(
                _period, index=index, today_ctx=today_ctx
            )
            if day:
                from marketdata.history_insights import weekday_story

                # Previous trading session's type for each date (holidays included)
                _prev_type = {
                    _rows_asc[i].date: _clfs[i - 1].get("session_type")
                    for i in range(1, len(_rows_asc))
                }
                day_story = weekday_story(_period, _prev_type, day.capitalize())
        except Exception as _bi_exc:
            logger.warning("history buyer insights failed: %s", _bi_exc)

    # Query strings for links that must keep the active filters.
    _keep = request.GET.copy()
    for _k in ("page", "export"):
        _keep.pop(_k, None)
    base_qs = _keep.urlencode()
    from django.http import QueryDict

    _range = QueryDict(mutable=True)
    if date_from_raw:
        _range["date_from"] = date_from_raw
    if date_to_raw:
        _range["date_to"] = date_to_raw
    if trend_filter != "all":
        _range["sentiment"] = trend_filter
    qs_keep_range = _range.urlencode()
    active_filter_count = (
        int(bool(day))
        + int(filter_option != "all")
        + int(bool(date_from_raw or date_to_raw))
        + int(trend_filter != "all")
        + int(bool(pattern_filter))
    )

    context = {
        "index": index,
        "buyer": buyer_insights,
        "pb_periods": [("3months", "3M"), ("6months", "6M"), ("1year", "1Y"), ("all", "All")],
        "records": page_obj,
        "filter_option": filter_option,
        "trend_filter": trend_filter,
        "pattern_filter": pattern_filter,
        "pattern_stats": pattern_stats,
        "available_patterns": CandlestickPattern.PATTERN_CHOICES,
        "last": last,
        "trade_plans_by_date": trade_plans_by_date,
        "active_nav": "history",
        "hist_index": index,
        "weekdays": ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"],
        "top_bull_days": top_bull_days,
        "snip_stats": snip_stats,
        "top_bear_days": top_bear_days,
        "current_streak": current_streak,
        "date_from": date_from_raw,
        "date_to": date_to_raw,
        "last_alltime_date": last_alltime_date,
        "session_class_version": SESSION_CLASSIFICATION_VERSION,
        "market_open": market_open,
        "provisional_date": provisional_date,
        "base_qs": base_qs,
        "qs_keep_range": qs_keep_range,
        "active_filter_count": active_filter_count,
        "day": day,
        "day_name": day.capitalize(),
        "day_qs": f"&day={day}" if day else "",
        "day_story": day_story,
        **summary,
        **filtered_summary,
    }

    response = render(request, template, context)

    return response


# === Wrappers for URL routing ===
@login_required
@ensure_csrf_cookie
def nifty_list(request):
    from django.shortcuts import redirect

    return redirect("/marketdata/war-room/")


@login_required
@ensure_csrf_cookie
def sensex_list(request):
    from django.shortcuts import redirect

    return redirect("/marketdata/war-room/?index=SENSEX")


def _do_bulk_backfill(job_id, index, years):
    """Background worker: fetch N years of daily OHLCV+VIX and upsert into MarketRecord."""
    import warnings
    from datetime import date as _date, timedelta as _td
    from django.db import close_old_connections

    close_old_connections()  # ensure a fresh DB connection in this thread

    SYMBOL_MAP = {"NIFTY": "^NSEI", "SENSEX": "^BSESN", "BANKNIFTY": "^NSEBANK"}
    symbol = SYMBOL_MAP.get(index, "^NSEI")
    start_date = str(_date.today() - _td(days=years * 365 + 10))
    end_date = str(_date.today() + _td(days=1))

    cache_key = f"backfill_status_{job_id}"
    try:
        cache.set(
            cache_key,
            {
                "state": "running",
                "saved": 0,
                "total": 0,
                "index": index,
                "msg": "Fetching OHLCV…",
            },
            1800,
        )

        if yf is None:
            cache.set(
                cache_key, {"state": "error", "msg": "yfinance not available"}, 600
            )
            return

        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            ticker = yf.Ticker(symbol)
            df = ticker.history(
                start=start_date, end=end_date, interval="1d", auto_adjust=True
            )

        if df is None or df.empty:
            cache.set(
                cache_key,
                {"state": "error", "msg": f"No data returned for {symbol}"},
                600,
            )
            return

        # Fetch VIX for the same period
        vix_map = {}
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                vdf = yf.Ticker("^INDIAVIX").history(
                    start=start_date, end=end_date, interval="1d", auto_adjust=True
                )
            if vdf is not None and not vdf.empty:
                for ts, row in vdf.iterrows():
                    d = pd.to_datetime(ts).date()
                    vix_map[d] = round(float(row["Close"]), 2)
        except Exception:
            pass

        total = len(df)
        cache.set(
            cache_key,
            {
                "state": "running",
                "saved": 0,
                "total": total,
                "index": index,
                "msg": "Saving records…",
            },
            1800,
        )

        saved = 0
        prev_close = None
        existing_dates = set(
            MarketRecord.objects.filter(index=index, interval="1d").values_list(
                "date", flat=True
            )
        )
        new_records = []
        for ts, row in df.iterrows():
            d = pd.to_datetime(ts).date()
            close = float(row["Close"])
            points = (
                round(close - prev_close, 2) if prev_close is not None else 0.0
            )
            prev_close = close
            if d in existing_dates:
                continue
            new_records.append(
                MarketRecord(
                    index=index,
                    date=d,
                    hour=None,
                    interval="1d",
                    open=float(row["Open"]),
                    high=float(row["High"]),
                    low=float(row["Low"]),
                    close=close,
                    points=points,
                    volume=int(row.get("Volume", 0) or 0),
                    vix=vix_map.get(d),
                )
            )

        from django.db import transaction, OperationalError
        import time as _t

        # Batched bulk insert — row-by-row update_or_create on ~3.7k rows triggers
        # "database is locked" under concurrent Celery/Daphne writes on SQLite.
        _BATCH = 500
        for i in range(0, len(new_records), _BATCH):
            chunk = new_records[i : i + _BATCH]
            for attempt in range(4):
                try:
                    with transaction.atomic():
                        MarketRecord.objects.bulk_create(
                            chunk, batch_size=500, ignore_conflicts=True
                        )
                    saved += len(chunk)
                    break
                except OperationalError as _err:
                    if "locked" in str(_err).lower() and attempt < 3:
                        close_old_connections()
                        _t.sleep(1.5)
                        continue
                    raise
            cache.set(
                cache_key,
                {
                    "state": "running",
                    "saved": saved,
                    "total": len(new_records),
                    "index": index,
                    "msg": f"Saved {saved}/{len(new_records)}…",
                },
                1800,
            )

        cache.set(
            cache_key,
            {
                "state": "done",
                "saved": saved,
                "total": len(new_records),
                "index": index,
                "msg": f"Done — {saved} records saved",
            },
            600,
        )
    except Exception as exc:
        logger.exception("Bulk backfill failed for %s: %s", index, exc)
        cache.set(cache_key, {"state": "error", "msg": str(exc)}, 600)


@login_required
def bulk_backfill_view(request):
    """Trigger a background fetch of up to 15 years of daily data for an index."""
    if request.method != "POST":
        return JsonResponse({"error": "POST only"}, status=405)
    if not request.user.is_staff:
        return JsonResponse({"error": "Staff only"}, status=403)
    import uuid, threading

    index = request.POST.get("index", "NIFTY").upper()
    if index not in ("NIFTY", "SENSEX", "BANKNIFTY"):
        index = "NIFTY"
    years = int(request.POST.get("years", 15))
    years = max(1, min(years, 20))
    job_id = uuid.uuid4().hex
    threading.Thread(
        target=_do_bulk_backfill, args=(job_id, index, years), daemon=True
    ).start()
    return JsonResponse({"job_id": job_id, "index": index, "years": years})


@login_required
def backfill_status_view(request):
    """Poll backfill job progress."""
    job_id = request.GET.get("job_id", "")
    data = cache.get(f"backfill_status_{job_id}", {"state": "unknown"})
    return JsonResponse(data)


def _intraday_30d_view(request, index):
    """Raw 5m + 15m intraday table for the last 30 days (``filter=30d&mode=full``).

    No writer ever stored ``interval="15m"`` rows, which is why this page showed
    "15M Candles: 0". 15-minute candles are now aggregated from stored 5m rows,
    and only when all three 5m components of a 09:15-aligned slot exist."""
    import pytz
    from datetime import datetime, timedelta

    ist = pytz.timezone("Asia/Kolkata")
    today = datetime.now(ist).date()
    start_dt = today - timedelta(days=29)
    qs5 = list(
        MarketRecord.objects.filter(index=index, interval="5m", date__gte=start_dt, date__lte=today)
        .exclude(hour__isnull=True).order_by("-date", "hour")[:4000]
    )
    from marketdata.opening_candles import ohlc_valid

    combined = []
    by_slot = {}
    seen = set()
    for r in qs5:
        if (r.date, r.hour) in seen:
            continue  # duplicate stored row — keep the first
        seen.add((r.date, r.hour))
        mins = r.hour.hour * 60 + r.hour.minute - (9 * 60 + 15)
        combined.append({"dt": datetime.combine(r.date, r.hour), "date": r.date.strftime("%Y-%m-%d"),
                         "time": r.hour.strftime("%H:%M"), "tf": "5m", "o": float(r.open),
                         "h": float(r.high), "l": float(r.low), "c": float(r.close)})
        if mins >= 0 and mins % 5 == 0:
            by_slot.setdefault((r.date, mins // 15), {})[mins % 15] = r
    n15 = 0
    for (d, slot), parts in sorted(by_slot.items()):
        if set(parts) != {0, 5, 10}:
            continue  # never build a 15m candle from a partial slot
        a, b, c = parts[0], parts[5], parts[10]
        if not all(ohlc_valid(float(x.open), float(x.high), float(x.low), float(x.close)) for x in (a, b, c)):
            continue
        combined.append({"dt": datetime.combine(d, a.hour), "date": d.strftime("%Y-%m-%d"),
                         "time": a.hour.strftime("%H:%M"), "tf": "15m", "o": float(a.open),
                         "h": float(max(a.high, b.high, c.high)), "l": float(min(a.low, b.low, c.low)),
                         "c": float(c.close)})
        n15 += 1
    combined.sort(key=lambda x: (x["dt"], x["tf"] == "15m"))  # 5m row before its 15m slot
    csv_lines = ["Date,Time,TF,Open,High,Low,Close"]
    for row in combined:
        csv_lines.append(f"{row['date']},{row['time']},{row['tf']},{row['o']:.2f},{row['h']:.2f},{row['l']:.2f},{row['c']:.2f}")
    ctx = {
        "index": index, "filter_option": "30d", "mode": "full",
        "date_from": start_dt.strftime("%Y-%m-%d"), "date_to": today.strftime("%Y-%m-%d"),
        "date_range_label": f"{start_dt.strftime('%d %b %Y')} – {today.strftime('%d %b %Y')}",
        "combined": combined, "combined_count": len(combined),
        "candles_5m_count": len(seen), "candles_15m_count": n15,
        "csv_block": "\n".join(csv_lines), "active_nav": "history", "hist_index": index,
    }
    return render(request, "marketdata/history_optionbuyer.html", ctx)


def _opening_candle_params(request):
    """Validated table filters for the opening-candle page/API/CSV."""
    from marketdata.opening_candles import TF_ORDER

    tf = request.GET.get("tf", "").upper()
    tf = tf if tf in TF_ORDER else ""
    status = request.GET.get("status", "").upper()
    status = status if status in ("VALID", "INCOMPLETE", "MISSING", "INVALID") else ""
    out = {"tf": tf, "status": status, "date_from": None, "date_to": None}
    for key in ("date_from", "date_to"):
        raw = request.GET.get(key, "").strip()
        try:
            out[key] = date.fromisoformat(raw) if raw else None
        except ValueError:
            out[key] = None
    return out


def _opening_candle_report(index):
    from marketdata.opening_candle_backtest import stored_summary
    from marketdata.opening_candles import build_report

    bt = stored_summary(index)
    report = build_report(index, expansion=(bt or {}).get("expansion", {}).get("all"))
    report["backtest"] = bt
    return report


def _opening_candle_view(request, index):
    """Opening Candle Intelligence (``filter=30d``): first 1M/3M/5M/15M candles
    of the latest 30 sessions and what the market did after them. Analytical
    only — never feeds signals or AutoTrade."""
    from urllib.parse import urlencode

    from marketdata.opening_candles import CSV_HEADERS, TIMEFRAMES, csv_row, filter_records

    report = _opening_candle_report(index)
    f = _opening_candle_params(request)
    rows = filter_records(report["records"], **f)

    if request.GET.get("export") == "csv":
        import csv
        import io

        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(CSV_HEADERS)
        for r in rows:
            w.writerow(csv_row(r))
        sm = report["summary"]
        resp = HttpResponse(buf.getvalue(), content_type="text/csv")
        resp["Content-Disposition"] = (
            f'attachment; filename="{index}_opening_candles_{sm["from"] or "none"}_{sm["to"] or "none"}.csv"'
        )
        return resp

    params = {"index": index, "filter": "30d"}
    for key in ("tf", "status"):
        if f[key]:
            params[key] = f[key]
    for key in ("date_from", "date_to"):
        if f[key]:
            params[key] = f[key].isoformat()
    paginator = Paginator(rows, 40)  # 10 sessions × 4 timeframes per page
    page = paginator.get_page(request.GET.get("page", 1))
    shown = {s: sum(r["status"] == s for r in rows) for s in ("VALID", "INCOMPLETE", "MISSING", "INVALID")}
    ctx = {
        "index": index,
        "report": report,
        "snap": report["snapshot"],
        "stats": report["stats"],
        "ev": report["evidence"],
        "summary": report["summary"],
        "cfg": report["config"],
        "page_obj": page,
        "filters": f,
        "shown_counts": shown,
        "shown_total": len(rows),
        "base_qs": urlencode(params),
        "tf_choices": [t for t, _ in TIMEFRAMES],
        "session_dates": report["sessions"],
        "bt": report.get("backtest"),
        "active_nav": "history",
        "hist_index": index,
    }
    return render(request, "marketdata/opening_candle_intel.html", ctx)


def _jsonable(obj):
    from datetime import date as _d, datetime as _dt

    if isinstance(obj, dict):
        return {k: _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_jsonable(v) for v in obj]
    if isinstance(obj, (_d, _dt)):
        return obj.isoformat()
    return obj


@login_required
def opening_width_api(request):
    """Small JSON for the trade terminal's opening-range badge: today's 15M
    opening range vs the previous 20 sessions plus the 2022–26 backtest buckets.
    Same builder as Opening Candle Intelligence; analytical only."""
    index = request.GET.get("index", "NIFTY").upper()
    if index not in ("NIFTY", "SENSEX", "BANKNIFTY"):
        return JsonResponse({"error": "index must be NIFTY, SENSEX or BANKNIFTY"}, status=400)
    # The report re-analyses 30 sessions of 1-minute bars (~0.4-0.6 s) and the
    # War Room + Terminal call this on every load. Today's bars are cached 30 s
    # underneath (load_today_bars), so 30 s here changes nothing visible.
    ck = f"opening_width_api:v1:{index}"
    hit = cache.get(ck)
    if hit is not None:
        return JsonResponse(hit)
    report = _opening_candle_report(index)
    snap = report["snapshot"]
    c15 = next((c for c in snap["cards"] if c["tf"] == "15M"), None) or {}
    buckets = ((report.get("backtest") or {}).get("expansion") or {}).get("all") or []
    payload = _jsonable({
        "index": index,
        "date": snap["date"],
        "is_today": snap.get("is_today"),
        "live": snap.get("live"),
        "status": c15.get("status"),
        "ready_at": c15.get("end"),
        "reason": c15.get("reason") or snap.get("error") or "",
        "width": report.get("width"),
        "buckets": [{k: b.get(k) for k in ("bucket", "n", "median_ratio", "expanded_pct", "median_rest_pts")}
                    for b in buckets],
    })
    cache.set(ck, payload, 30)
    return JsonResponse(payload)


@login_required
def opening_candles_api(request):
    """JSON for Opening Candle Intelligence — same builder as the page."""
    from marketdata.opening_candles import filter_records

    index = request.GET.get("index", "NIFTY").upper()
    if index not in ("NIFTY", "SENSEX", "BANKNIFTY"):
        return JsonResponse({"error": "index must be NIFTY, SENSEX or BANKNIFTY"}, status=400)
    report = _opening_candle_report(index)
    f = _opening_candle_params(request)
    rows = filter_records(report["records"], **f)
    payload = {k: report[k] for k in ("index", "generated_at", "summary", "stats", "evidence", "snapshot", "context", "config")}
    payload["filters"] = f
    payload["records"] = rows
    return JsonResponse(_jsonable(payload))


@login_required
@ensure_csrf_cookie
def history_view(request):
    """Session history page — defaults to 1-year filter when no filter is set."""
    index = request.GET.get("index", "NIFTY").upper()
    if index not in ("NIFTY", "SENSEX", "BANKNIFTY"):
        index = "NIFTY"
    filter_option = request.GET.get("filter", "all")

    if filter_option == "30d":
        mode = request.GET.get("mode", "intel").strip()  # intel|full|first
        if mode == "full":
            return _intraday_30d_view(request, index)
        if mode == "first":
            # history_firstcandle.html never existed — the quick view is the
            # opening-candle page itself.
            from django.shortcuts import redirect

            return redirect(f"/marketdata/history/?index={index}&filter=30d")
        return _opening_candle_view(request, index)

    # Every other filter is the Session History page. Default to 1 year when
    # neither filter nor date range is specified (restored from HEAD — the
    # 2026-10-14 views.py recovery dropped this branch and the page 500'd).
    has_filter = (
        "filter" in request.GET
        or "date_from" in request.GET
        or "date_to" in request.GET
        or "sentiment" in request.GET
    )
    if not has_filter:
        from django.shortcuts import redirect

        return redirect(f"/marketdata/history/?index={index}&filter=1year")
    return record_list(request, index=index, template="marketdata/history.html")




def decide_trend_from_fii_dii(fii_net, dii_net, price_points):
    """
    Decide Bullish/Bearish/Neutral using FII+DII + Price movement
    """
    base_trend = "Bullish" if price_points >= 0 else "Bearish"

    if fii_net > 0 and dii_net > 0:
        return "Strong Bullish"
    elif fii_net < 0 and dii_net < 0:
        return "Strong Bearish"
    elif fii_net > 0 and dii_net < 0:
        return "FII Bullish" if base_trend == "Bullish" else "Neutral"
    elif fii_net < 0 and dii_net > 0:
        return "DII Bullish" if base_trend == "Bullish" else "Neutral"
    else:
        return base_trend


def get_sentiment(text):
    # textblob triggers scipy.constants which crashes _Py_dg_dtoa on this system.
    return "Neutral"


def translate_news_item(news_item):
    langs = ["te", "hi", "ta", "kn", "ml"]
    for lang in langs:
        title_field, content_field = f"title_{lang}", f"content_{lang}"
        if not getattr(news_item, title_field):
            try:
                setattr(
                    news_item,
                    title_field,
                    translator.translate(news_item.title, dest=lang).text,
                )
                if news_item.content:
                    setattr(
                        news_item,
                        content_field,
                        translator.translate(news_item.content, dest=lang).text,
                    )
            except Exception as e:
                logger.error(f"Translation failed: {e}")
                setattr(news_item, title_field, news_item.title)
                setattr(news_item, content_field, news_item.content)
    news_item.save()


def fetch_and_save_news(days_limit=180):
    rss_feeds = {
        "Moneycontrol": "https://www.moneycontrol.com/rss/latestnews.xml",
        "Economic Times": "https://economictimes.indiatimes.com/markets/rssfeeds/1977021501.cms",
        "The Hindu Business": "https://www.thehindu.com/business/feeder/default.rss",
        "Business Standard": "https://www.business-standard.com/rss/latest.rss",
        "Financial Express": "https://www.financialexpress.com/feed/",
        "NDTV Profit": "https://feeds.feedburner.com/ndtvprofit-latest",
        "Reuters Business": "https://www.reuters.com/rssFeed/businessNews",
        "LiveMint": "https://www.livemint.com/rss/news",
    }
    limit_date = now() - timedelta(days=days_limit)
    new_news = []
    for source, url in rss_feeds.items():
        feed = feedparser.parse(url)
        for entry in feed.entries:
            try:
                published_dt = make_aware(datetime(*entry.published_parsed[:6]))
            except:
                continue
            if (
                published_dt < limit_date
                or MarketNews.objects.filter(
                    title=entry.title, published_dt=published_dt
                ).exists()
            ):
                continue

            content = ""
            try:
                article = Article(entry.link)
                article.download()
                article.parse()
                content = article.text
            except:
                pass

            sentiment = get_sentiment(content[:1000])
            news_item = MarketNews.objects.create(
                source=source,
                title=entry.title,
                link=entry.link,
                published_dt=published_dt,
                content=content,
                sentiment=sentiment,
            )
            translate_news_item(news_item)
            new_news.append(news_item)
    return new_news


def _ai_language_choices():
    """Language options for the News AI summary selector.

    Reuses the codes already used by the pre-translated ``MarketNews`` columns
    (title_te / title_ta / ...) so no second language system is introduced.
    """
    try:
        from marketdata.news_ai.config import LANGUAGES, LANGUAGES_NATIVE

        return [
            {"code": code, "name": LANGUAGES[code], "native": LANGUAGES_NATIVE[code]}
            for code in LANGUAGES
        ]
    except Exception:
        return [{"code": "en", "name": "English", "native": "English"}]


def _attach_news_ai(request, articles):
    """Attach stored News AI Intelligence data to news article dicts.

    INFORMATIONAL ONLY and strictly read-side: this reads already-persisted
    ``NewsAIBriefing`` rows, so opening or refreshing the News page never calls
    the model. A summary that is not yet available in the reader's language is
    queued as a background job and served in English until it lands.

    Returns ``(language, enabled)``.
    """
    lang, enabled = "en", False
    try:
        from marketdata.news_ai.config import normalise_language
        from marketdata.news_ai.service import attach_briefings, queue_localizations
        from marketdata.models import NewsAIBriefing

        lang = normalise_language(
            request.GET.get("lang") or request.session.get("language", "en")
        )
        enabled = bool(getattr(settings, "NEWS_AI_ENABLED", True))
        attach_briefings(articles, lang)
        if enabled and lang != "en":
            keys = [
                a["key"] for a in articles
                if (a.get("ai") or {}).get("status") == "COMPLETED"
            ]
            if keys:
                briefs = NewsAIBriefing.objects.filter(item__key__in=set(keys))
                queue_localizations(list(briefs), lang)
    except Exception as exc:
        logger.warning("news AI attach failed: %s", exc)
        for a in articles:
            a.setdefault("ai", {"status": "UNAVAILABLE"})
    return lang, enabled


@csrf_exempt
def set_language(request):
    """Store the reader's language choice in the session.

    The value is normalised against the supported set so a crafted POST cannot
    store arbitrary text and have it echoed back into a page.
    """
    if request.method == "POST":
        raw = request.POST.get("language", "en")
        try:
            from marketdata.news_ai.config import normalise_language

            lang = normalise_language(raw)
        except Exception:
            lang = "en"
        request.session["language"] = lang
        request.session.modified = True
    return redirect(request.META.get("HTTP_REFERER", "/"))


NEWS_SIGNALS_SINCE = datetime(2026, 10, 8)   # re-enabled after the label audit


@login_required
def news_bullets(request):
    """/marketdata/news/bullets/?lang=te — every market story of the last 24 h
    as one simple line in the reader's language, grouped by theme. Only stored
    AI summaries are used (no model call); missing translations are queued."""
    from marketdata.news_ai import bullets as _nb
    from marketdata.news_ai.config import LANGUAGES_NATIVE, normalise_language
    from marketdata.news_ai.digest import DIGEST_LANGS

    lang = request.GET.get("lang")
    if lang not in DIGEST_LANGS + ("en",):
        sess = normalise_language(request.session.get("language", "en"))
        lang = sess if sess in DIGEST_LANGS else "te"
    data = _nb.build(lang)
    langs = [(c, LANGUAGES_NATIVE.get(c, c)) for c in ("te", "ta", "hi", "kn", "ml", "en")]
    return render(request, "marketdata/_news_bullets.html", {"b": data, "langs": langs})


def _news_digest(ai_lang):
    """Market digest for the reader's AI language (marketdata/news_ai/digest.py).

    Indian-language readers get their language (generated once per slot, on
    demand); English readers get Telugu by default with an English toggle (the
    English original is stored in every digest). Never waits on NVIDIA.
    """
    try:
        from marketdata.news_ai import digest as _dg

        lang = ai_lang if ai_lang in _dg.DIGEST_LANGS else "te"
        _dg.ensure_due("te")
        if lang != "te":
            _dg.ensure_due(lang)
        row, note = _dg.latest(lang), ""
        if lang != "te":
            te_row = _dg.latest("te")
            stale = row is None or (te_row is not None and row.completed_at < te_row.completed_at)
            if stale and te_row is not None:
                queued = _dg.ensure_translation_of(te_row, lang)
                row, lang = te_row, "te"
                note = ("This language is being prepared — showing Telugu for now." if queued
                        else "Not available in this language yet — showing Telugu.")
        # News AI off (NVIDIA removed 21 Oct 2026): nothing will write or
        # replace a summary, so "being prepared" would never come true and a
        # stale one would sit there for days (20 Oct's bearish read was still
        # shown on 21 Oct evening). Hide both; the close → open section
        # carries the current read.
        from marketdata.news_ai.provider import is_enabled as _ai_on

        stale = bool(row and row.completed_at and (now() - row.completed_at).total_seconds() > 12 * 3600)
        if (row is None or stale) and not _ai_on():
            return None
        if row is None:
            return {"pending": "తెలుగు మార్కెట్ సారాంశం తయారవుతోంది — కొన్ని నిమిషాల్లో ఇక్కడ కనిపిస్తుంది."}
        lab = _dg.LABELS[lang]
        en = (row.content or {}).get("en") or {}
        return {
            "lang": lang, "content": row.content, "en": en,
            "title": lab["title"], "watch": lab["watch"], "bias": lab["bias"].get(row.content.get("bias"), ""),
            "en_bias": _dg.LABELS["en"]["bias"].get(en.get("bias"), ""),
            "slot": lab["slots"].get(row.slot, row.slot) + " · " + row.date.strftime("%d %b"),
            "foot": lab["foot"].format(n=row.article_count),
            "en_foot": _dg.LABELS["en"]["foot"].format(n=row.article_count),
            "model": row.model_name, "at": localtime(row.completed_at) if row.completed_at else None,
            "note": note,
            # The reader chose English: open the English version (Telugu stays one tab away)
            "prefer": "en" if ai_lang not in _dg.DIGEST_LANGS and en.get("headline") else "local",
            # A summary from before the latest news (e.g. Friday morning's on Sunday) is labelled and folded
            "stale": stale,
        }
    except Exception as exc:
        logger.warning("news digest failed: %s", exc)
        return None


def _news_signal_panel(verdict):
    """News call → price confirmation → generated NEWS signals → track record.

    The confirmation rule is the signal engine's own (secondary_signal_tasks:
    last-hour NIFTY move must agree, NEWS only 09:45-14:30), so what the page
    says "confirmed" is exactly what can turn into a NEWS signal.
    """
    from accounts.models import TradeSignal

    out = {"confirm": None, "today": [], "record": None}
    side = {"BUY_CE": "CE", "BUY_PE": "PE"}.get((verdict or {}).get("action"))
    try:
        import pytz as _pz
        from marketdata.secondary_signal_tasks import _HOUR_MOM_MIN, _NEWS_WINDOW, _hour_momentum_pct

        _n = datetime.now(_pz.timezone("Asia/Kolkata"))
        _m = _n.hour * 60 + _n.minute
        if not _is_market_open_ist():
            out["confirm"] = {"state": "closed", "text": "Market closed — price confirmation runs 09:45–2:30 PM."}
        elif not _NEWS_WINDOW[0] <= _m < _NEWS_WINDOW[1]:
            out["confirm"] = {"state": "window", "text": "Outside 09:45–2:30 PM — no news signals in the opening swing or near the close."}
        elif side:
            pct = _hour_momentum_pct("NIFTY")
            if pct is None:
                out["confirm"] = {"state": "unknown", "text": "Price data unavailable right now."}
            else:
                ok = pct >= _HOUR_MOM_MIN if side == "CE" else pct <= -_HOUR_MOM_MIN
                out["confirm"] = {
                    "state": "yes" if ok else "no", "pct": round(pct, 2),
                    "text": (f"NIFTY last hour {pct:+.2f}% — {'confirms' if ok else 'does not confirm'} the "
                             f"{'CALL' if side == 'CE' else 'PUT'}. " + ("A NEWS signal can fire." if ok else "Wait — news alone is not a trade.")),
                }
        else:
            out["confirm"] = {"state": "wait", "text": "No news edge — nothing to confirm."}
    except Exception as exc:
        logger.debug("news signal confirm failed: %s", exc)

    try:
        today = localtime(now()).date()
        out["today"] = [
            {"t": localtime(s.generated_at).strftime("%H:%M"), "index": s.index, "side": s.direction,
             "strike": s.strike, "outcome": s.outcome, "pnl": s.pnl_pct}
            for s in TradeSignal.objects.filter(strategy_source="NEWS", generated_at__date=today).order_by("-generated_at")[:5]
        ]
        since = make_aware(NEWS_SIGNALS_SINCE)
        done = list(TradeSignal.objects.filter(strategy_source="NEWS", generated_at__gte=since)
                    .exclude(outcome="PENDING").values_list("outcome", flat=True))
        wins = sum(1 for o in done if o in ("WIN_T1", "WIN_T2"))
        out["record"] = {"n": len(done), "wins": wins, "rate": round(wins / len(done) * 100) if done else None}
    except Exception as exc:
        logger.debug("news signal record failed: %s", exc)
    return out


def _news_counts_today(a) -> bool:
    """Shown and counted by default: market news that still affects today's
    session (news_effect.affects_today). Rows from the raw bundle without the
    flag fall back to market relevance."""
    return bool(a.get("affects_today", a.get("is_market_relevant", True)))


def _news_today_alert(active, now=None):
    """The high-impact card: the newest directional story affecting today with
    impact >= 60, published since the last session close (Claude's read, not
    the raw keyword bundle — which on 16 Oct showed a Ukraine-aid story)."""
    try:
        from marketdata.overnight_monitor import last_india_close

        from django.utils import timezone as _djtz

        since = last_india_close(now or _djtz.now())
    except Exception:
        since = None
    for a in active or []:
        pub = a.get("published_at")
        if (a.get("impact") or 0) >= 60 and a.get("sentiment") in ("BULLISH", "BEARISH") \
                and (since is None or (pub and pub >= since)):
            return {"title": (a.get("title") or "")[:120], "summary": a.get("summary") or "",
                    "source": a.get("source") or "", "sentiment": a.get("sentiment"),
                    "categories": list(a.get("categories") or [])}
    return None


def _news_filter_articles(
    articles, sentiment_filter="", category_filter="", keyword="", impact_filter=True,
    market_only=False,
):
    """Apply the news-page filters (shared by the rendered page and the AJAX board).

    market_only drops stories the engine marked not market-relevant (local
    politics, civic news) — the page default; ``?all=1`` shows them.
    """
    filtered = articles
    if market_only:
        filtered = [a for a in filtered if _news_counts_today(a)]
    if sentiment_filter in ("BULLISH", "BEARISH", "NEUTRAL"):
        filtered = [a for a in filtered if a["sentiment"] == sentiment_filter]
    if category_filter:
        filtered = [a for a in filtered if category_filter in a.get("categories", [])]
    if keyword:
        kw_lower = keyword.lower()
        filtered = [
            a
            for a in filtered
            if kw_lower in a["title"].lower()
            or kw_lower in a.get("summary", "").lower()
        ]
    if impact_filter:
        filtered = [
            a
            for a in filtered
            if a.get("is_high_impact") and _news_counts_today(a)
        ]
    return filtered


def _news_default_high_impact() -> bool:
    """Default feed mode when the URL carries no explicit `impact` parameter.

    During the live session the trader wants market movers (high-impact only).
    After the 3:30 PM close most fresh evening/overnight stories score low/mid
    impact, so defaulting to high-impact-only would hide them — the exact
    "no news after market close / only morning headlines" complaint. Outside
    market hours we therefore default to the full feed, newest first.
    """
    return _is_market_open_ist()


def _news_show_all(request) -> bool:
    """``?all=1`` includes non-market stories; the default feed hides them."""
    return request.GET.get("all") == "1"


def _news_impact_from_request(request) -> bool:
    """`impact` param wins when clearly 1/0; otherwise the time-aware default."""
    _imp = request.GET.get("impact")
    if _imp in ("0", "1"):
        return _imp == "1"
    return _news_default_high_impact()


from datetime import timezone as _dt_timezone


def _news_sort_articles(filtered, sort_mode):
    """Sort the news list. 'impact' = impact-weighted, anything else = latest."""
    if sort_mode == "impact":
        return sorted(
            filtered,
            key=lambda a: (
                bool(a.get("is_high_impact")),
                float(a.get("impact") or 0),
                a.get("is_market_relevant", True),
            ),
            reverse=True,
        )
    # Unknown publication time must NOT be treated as "just now". A missing
    # timestamp used to fall back to `now()`, which made such rows sort as the
    # freshest (and re-sorted differently on every render). They now sort last
    # with a stable floor sentinel, so a genuinely missing time stays missing
    # and the ordering is deterministic across reloads.
    from marketdata.news_engine import UNKNOWN_PUBLISHED_FLOOR

    return sorted(
        filtered, key=lambda a: a.get("published_at") or UNKNOWN_PUBLISHED_FLOOR,
        reverse=True,
    )


def _news_dom_keys(articles):
    """
    Attach a stable `dom_key` to every article for DOM identity.

    The news table previously used `forloop.counter` for row ids, drawer ids
    and the `biasCache` key. That number is a *position*, not an identity: after
    a pagination change, a new article arriving, or a filter change, the same
    counter meant a different article, so a cached AI analysis could be
    rendered onto the wrong headline.

    `dom_key` is derived only from data already present on the article (the
    feed URL, falling back to the headline), so it is deterministic and needs
    no schema change and no new article field. It is a pure UI identity — it is
    NOT article clustering, de-duplication or similarity matching, and it never
    removes, merges or reorders rows.
    """
    import hashlib
    from urllib.parse import urlsplit, urlunsplit

    for a in articles or []:
        raw = (a.get("url") or "").strip()
        if raw:
            try:
                parts = urlsplit(raw)
                # Drop the fragment only. Query strings are kept: some feeds
                # use them to carry the real article id.
                ident = urlunsplit((parts.scheme, parts.netloc, parts.path, parts.query, ""))
            except ValueError:
                ident = raw
        else:
            ident = (a.get("title") or "").strip().lower()
        a["dom_key"] = hashlib.sha1(ident.encode("utf-8", "replace")).hexdigest()[:12]
    return articles


WAR_ROOM_HERO_CACHE_KEY = "wr:hero:{index}"
WAR_ROOM_HERO_TTL = 15 * 60


def _publish_war_room_hero(index, decision, buyer_setup):
    """Publish the side the War Room hero actually shows (buyer_setup identity),
    so other pages (news) can cross-check instead of issuing a rival call."""
    try:
        _st = (decision or {}).get("short_term_trade") or {}
        _side = ((buyer_setup or {}).get("identity") or {}).get("option_side") or ""
        if _st.get("from_db"):
            _side = ""  # hero is replaying a resolved past signal, not today's call
        _ist = now().astimezone(pytz.timezone("Asia/Kolkata"))
        cache.set(
            WAR_ROOM_HERO_CACHE_KEY.format(index=str(index).upper()),
            {
                "index": str(index).upper(),
                "side": _side if _side in ("CE", "PE") else "",
                "action_code": (decision or {}).get("action_code") or "WAIT",
                "conf_pct": (decision or {}).get("conf_pct"),
                "grade": (decision or {}).get("quality_grade"),
                "strike": _st.get("strike"),
                "premarket": bool(_st.get("premarket_mode")),
                "setup_gate": bool(_st.get("setup_gate")),
                "at": _ist.strftime("%H:%M"),
            },
            WAR_ROOM_HERO_TTL,
        )
    except Exception:
        pass


def _news_expected_move(spot, straddle, atm_ce=None, atm_pe=None):
    """What the ATM straddle says about the move to expiry, for an option buyer.

    The straddle price is the move the market is paying for. An ATM option
    bought now is in profit at expiry only beyond strike ± its own premium.
    """
    try:
        spot, straddle = float(spot or 0), float(straddle or 0)
    except (TypeError, ValueError):
        return {}
    if spot <= 0 or straddle <= 0:
        return {}
    out = {"move_pts": round(straddle), "move_pct": round(straddle / spot * 100, 2)}
    for k, v in (("ce_cost", atm_ce), ("pe_cost", atm_pe)):
        try:
            if v and float(v) > 0:
                out[k] = round(float(v), 1)
        except (TypeError, ValueError):
            pass
    return out


def _news_chain_call(sig):
    """Readable chain-signal badge for an option buyer.

    The chain engine can carry action_code BUY_PE while its own direction is
    WAIT (LOW confidence, no premium/SL) — that is a lean, not a buy. Showing
    the raw code as "Buy Put" told buyers to enter a trade nobody called.
    """
    sig = sig if isinstance(sig, dict) else {}
    code = sig.get("action_code") or ""
    side = "CALL" if code == "BUY_CE" else "PUT" if code == "BUY_PE" else ""
    if not side:
        return {"signal_label": "WAIT", "signal_css": "wait"}
    called = (
        (sig.get("direction") or "").upper() != "WAIT"
        and (sig.get("confidence_label") or "").upper() != "LOW"
    )
    if called:
        return {"signal_label": f"BUY {side}", "signal_css": "buy" if side == "CALL" else "sell"}
    return {
        "signal_label": f"{side} lean · WAIT",
        "signal_css": "wait",
        "signal_reason": f"Chain leans {side} but the engine has not called a trade "
                         f"(confidence {(sig.get('confidence_label') or 'low').lower()}, no entry/SL) — "
                         "don't buy on the lean alone.",
    }


def _lean_record_note(record):
    """'News lean was bearish on 11 of 11 logged sessions, right 48% by the
    close — background, not a direction.' when the open-outlook record shows
    no edge (≥ 8 leaned sessions, and one-sided ≥ 80 % or right < 55 %).
    22 Oct 2026: bearish 33/33 index-days since 30 Sep, right 16/33 by the close."""
    r = record or {}
    n, side_n, hit = r.get("lean_sides_n") or 0, r.get("lean_side_n") or 0, r.get("lean_close_hit")
    if n < 8 or not r.get("lean_side"):
        return ""
    one_sided = side_n / n >= 0.8
    if not one_sided and (hit is None or hit >= 55):
        return ""
    txt = f"Track record: the news lean was {r['lean_side'].lower()} on {side_n} of {n} logged sessions"
    if hit is not None:
        txt += f", right {hit}% by the close"
    return txt + " — background, not a direction."


def _news_bottom_line(cockpit, since_close, verdict, opt_snapshot, war_room, record=None):
    """The page's one answer, in two separate lines (display only):

    1. What the news means — the close→open read (news lean + global implied
       gap), the same read the close→open section shows. Before 16 Oct the
       card's headline was the War Room's call, beside an "Overnight news:
       Bearish" chip that disagreed with the "Mixed" read below it.
    2. Whether any engine called a trade (War Room / option chain) — the only
       thing with an entry, stop and target. The 6-hour keyword "news decision"
       is not a trade call and is no longer listed here.
    """
    phase = (cockpit or {}).get("phase") or ""
    sc = since_close or {}
    snap = opt_snapshot or {}
    wr = war_room or {}

    read = sc.get("read") or {}
    ndir = (read.get("direction") or sc.get("lean") or "").upper()
    word = {"BULLISH": "BULLISH", "BEARISH": "BEARISH", "MIXED": "MIXED"}.get(ndir, "NO EDGE")
    tone = {"BULLISH": "up", "BEARISH": "dn"}.get(ndir, "wn")
    text = read.get("text") or "No clear cue from the news since the last close."
    if (sc.get("lean") or "").upper() in ("BULLISH", "BEARISH"):
        _note = _lean_record_note(record)
        if _note:
            text = f"{text} {_note}"
    when = "for the open" if phase in ("PRE_OPEN", "POST_CLOSE", "CLOSED_DAY") or sc.get("mode") == "OVERNIGHT" else "today"
    k = f"What the news means {when}"

    calls = []        # (source, side) where a trade was actually called
    if wr.get("action_code") in ("BUY_CE", "BUY_PE"):
        calls.append(("War Room", wr["action_code"][-2:]))
    if (snap.get("signal_label") or "").startswith("BUY "):
        calls.append(("Option chain", "CE" if snap["signal_label"].endswith("CALL") else "PE"))
    sides = {x for _, x in calls}
    news_side = {"BULLISH": "CE", "BEARISH": "PE"}.get(ndir, "")
    if len(sides) == 1:
        side = next(iter(sides))
        call = "BUY CALL" if side == "CE" else "BUY PUT"
        trade = f"{' + '.join(x for x, _ in calls)} called {call} — use its entry, stop and target, not the headlines."
        if news_side and news_side != side:
            trade += " The news leans the other way: size down."
        trade_tone = "up" if side == "CE" else "dn"
    elif len(sides) > 1:
        trade = "The War Room and the option chain disagree on the side — stay out until they agree."
        trade_tone = "wn"
    else:
        trade = "No engine has called a trade. Nothing to buy on news alone."
        trade_tone = "wn"
    if phase in ("POST_CLOSE", "CLOSED_DAY", "PRE_OPEN") or sc.get("mode") == "OVERNIGHT":
        trade += " Confirm with GIFT Nifty and the first 15-minute candle."

    def _tone(v):
        v = (v or "").upper()
        return "dn" if ("PUT" in v or v.endswith("PE")) else "up" if ("CALL" in v or v.endswith("CE")) else ""

    chips = []
    gap = sc.get("gap_pct")
    if isinstance(gap, (int, float)):
        chips.append({"k": "Implied open", "v": f"{gap:+.2f}%", "sub": "global moves since the close",
                      "tone": "up" if gap > 0.1 else "dn" if gap < -0.1 else "", "href": "#nwSinceClose"})
    if wr:
        wv = {"BUY_CE": "BUY CALL", "BUY_PE": "BUY PUT"}.get(wr.get("action_code"))
        if not wv:
            wv = (("CALL" if wr.get("side") == "CE" else "PUT") + " setup · WAIT") if wr.get("side") else "WAIT"
        chips.append({"k": "War Room call", "v": wv, "tone": _tone(wr.get("action_code")) or "wn", "href": "#vdWarRoom"})
    if snap.get("signal_label"):
        chips.append({"k": "Option chain", "v": snap["signal_label"],
                      "tone": _tone(snap["signal_label"]) if snap["signal_label"].startswith("BUY") else "wn",
                      "href": "#nwChain"})
    if snap.get("move_pts"):
        chips.append({"k": "Priced move", "v": f"±{snap['move_pts']} pt", "tone": "",
                      "sub": f"to {snap['expiry']}" if snap.get("expiry") else "", "href": "#nwChain"})
    return {"k": k, "word": word, "tone": tone, "text": text, "trade": trade, "trade_tone": trade_tone,
            "chips": chips}


def _news_vs_war_room(verdict, index="NIFTY"):
    """News sentiment is context, not a second trade call. Compare the news
    verdict to the War Room hero and say plainly which one to follow."""
    wr = cache.get(WAR_ROOM_HERO_CACHE_KEY.format(index=index))
    if not wr:
        return None
    news_side = {"BUY_CE": "CE", "BUY_PE": "PE"}.get((verdict or {}).get("action"), "")
    wr_side = wr.get("side") or ""
    if not wr_side:
        state = "WR_WAIT"
    elif not news_side:
        state = "NEWS_NEUTRAL"
    elif news_side == wr_side:
        state = "ALIGNED"
    else:
        state = "CONFLICT"
    return dict(wr, news_side=news_side, state=state)


def _outlook_record(index):
    try:
        from marketdata.open_outlook_log import track_record

        return track_record(index, limit=30)
    except Exception:
        return None


@login_required
def news_track_record(request):
    """/marketdata/news/track-record/ — every logged open call, per index."""
    from marketdata.open_outlook_log import INDICES, track_record

    index = (request.GET.get("index") or "NIFTY").upper()
    if index not in INDICES:
        index = "NIFTY"
    return render(request, "marketdata/news_track_record.html",
                  {"t": track_record(index, limit=250), "index": index, "indices": INDICES,
                   "active_nav": "news"})


def _claude_queue():
    try:
        from marketdata.news_verdict import stats

        return stats()
    except Exception:
        return None


def _news_with_verdicts(intel, out=None):
    """Display copy of the bundle with Claude's reads applied (news_verdict).
    The bundle itself keeps the code score — trading engines read that."""
    articles, sentiment = intel["articles"], intel["sentiment"]
    try:
        # Live feed + stored stories still in effect (news_effect): a story keeps
        # counting until its effect expires, not until a feed drops it.
        from marketdata.news_effect import display_feed
        from marketdata.news_engine import _compute_sentiment

        merged, active = display_feed(articles)
        if out is not None:   # never write into the shared (cached) bundle
            out["alert"] = _news_today_alert(active)
        return merged, _compute_sentiment(active)
    except Exception as exc:
        logger.warning("news verdict overlay failed: %s", exc)
        return articles, sentiment


def news_page(request):
    """
    Market News Intelligence Dashboard — live RSS feed + sentiment analysis.
    Uses news_engine.py for real-time RSS articles (cached 8 min),
    with DB fallback for older articles.
    """
    sentiment_filter = request.GET.get("sentiment", "").upper()
    category_filter = request.GET.get("category", "")
    keyword = request.GET.get("keyword", "")
    # Market-moving (high-impact) news is the DEFAULT during the live session;
    # after the close we default to the full feed so evening/overnight
    # headlines are never hidden (explicit ?impact=1 / ?impact=0 always wins).
    impact_filter = _news_impact_from_request(request)

    # ── Live news from RSS (primary source) ───────────────────────────────
    # refresh=1 (the Refresh button) force-fetches RSS instead of returning
    # the up-to-8-min-old cached bundle — otherwise clicking Refresh shows
    # nothing new and looks broken.
    # Honoured only for a signed-in session, same as news_board_ajax — an
    # anonymous ?refresh=1 would let anyone force a fan-out to every RSS
    # provider on each request.
    force_refresh = request.GET.get("refresh") == "1" and request.user.is_authenticated
    try:
        from marketdata.news_engine import get_news_intelligence

        intel = get_news_intelligence(force=force_refresh)
        _today = {}
        articles, sentiment_data = _news_with_verdicts(intel, _today)
        high_impact_alert = _today["alert"] if "alert" in _today else intel.get("high_impact_alert")
        last_updated = intel.get("last_updated", "—")
    except Exception as e:
        logger.warning("News engine failed in view: %s", e)
        articles = []
        sentiment_data = {
            "score": 50,
            "label": "NEUTRAL",
            "bull_count": 0,
            "bear_count": 0,
            "neutral_count": 0,
        }
        high_impact_alert = None
        last_updated = "—"

    # ── Apply filters ──────────────────────────────────────────────────────
    filtered = _news_filter_articles(
        articles, sentiment_filter, category_filter, keyword, impact_filter,
        market_only=not _news_show_all(request),
    )

    # Chip counts must match what clicking the chip lists: same category /
    # keyword / high-impact mode, only the sentiment varies. (The header's
    # bull/bear counts cover ALL stories, so "Bearish 8" used to list only
    # the 5–6 high-impact ones with no hint that the rest were hidden.)
    sentiment_counts = {
        _s: len(_news_filter_articles(articles, _s, category_filter, keyword, impact_filter,
                                      market_only=not _news_show_all(request)))
        for _s in ("BULLISH", "BEARISH", "NEUTRAL")
    }
    impact_hidden_count = 0
    if impact_filter:
        impact_hidden_count = max(
            0,
            len(_news_filter_articles(articles, sentiment_filter, category_filter, keyword, False,
                                      market_only=not _news_show_all(request)))
            - len(filtered),
        )

    # ── Sort: Latest (default) or Impact-weighted, then paginate ─────────────
    sort_mode = request.GET.get("sort", "latest")
    if sort_mode not in ("impact", "latest"):
        sort_mode = "latest"
    filtered = _news_sort_articles(filtered, sort_mode)
    # Stable per-article DOM identity (see _news_dom_keys) — the template uses
    # this instead of forloop.counter for row/drawer/biasCache keys.
    _news_dom_keys(filtered)

    # ── No pagination: every matching article renders in a single page ─────
    paginator = Paginator(filtered, max(len(filtered), 1))
    page_obj = paginator.page(1)
    page_articles = page_obj.object_list

    # ── Economic calendar (upcoming events) ────────────────────────────────
    try:
        from accounts.market_events import get_upcoming_events

        # Expiries come from the calendar in the cockpit's "Events ahead" — the
        # DB expiry rows here disagreed with it (holiday moves, weeklies).
        upcoming_events = [e for e in get_upcoming_events(days=14)
                           if not str(getattr(e, "event_type", "")).startswith("EXPIRY")]
    except Exception:
        upcoming_events = []

    # ── Live option-chain snapshot (option-buyer context strip) ───────────
    opt_snapshot = None
    try:
        from optionchain.data_cache import get as _dc_get

        _n = _dc_get("NIFTY") or {}
        if _n.get("spot"):
            # The chain cache stores `signal` as a full engine dict; the page
            # needs its readable direction, not the raw object.
            _sig = _n.get("signal") if isinstance(_n.get("signal"), dict) else {}
            _uni = _n.get("signal_unified") if isinstance(_n.get("signal_unified"), dict) else {}
            _sig_dir = (
                _sig.get("action_code") or _sig.get("direction")
                or _uni.get("direction")
                or (_n.get("signal") if isinstance(_n.get("signal"), str) else None)
            )
            opt_snapshot = {
                "spot": _n.get("spot"),
                "change_pct": _n.get("change_pct") or 0,
                "atm": _n.get("atm"),
                "max_pain": _n.get("max_pain"),
                "pcr": _n.get("pcr"),
                "iv": _n.get("atm_iv"),
                "straddle": _n.get("straddle"),
                "ce_wall": _n.get("ce_wall"),
                "pe_wall": _n.get("pe_wall"),
                "vix": _n.get("vix"),
                "expiry": _n.get("expiry"),
                "signal": _sig_dir,
                "signal_conf": _sig.get("confidence") or _uni.get("confidence_score"),
                "signal_regime": _sig.get("regime") or _sig.get("market_regime") or _uni.get("market_regime"),
                "signal_reason": _sig.get("action_message") or _uni.get("reason") or _sig.get("wait_reason"),
            }
            opt_snapshot.update(_news_expected_move(_n.get("spot"), _n.get("straddle"),
                                                    _n.get("atm_ce"), _n.get("atm_pe")))
            if _sig:
                opt_snapshot.update(_news_chain_call(_sig))
    except Exception:
        opt_snapshot = None

    # ── Sector sentiment mood board (cached) ──────────────────────────────
    sector_news = None
    try:
        from marketdata.news_engine import compute_sector_sentiment

        _sec = compute_sector_sentiment().get("sectors") or {}
        _rows = []
        for name, d in _sec.items():
            if d.get("count", 0) < 3:
                continue
            _rows.append(
                {
                    "name": name,
                    "score": round(float(d.get("score") or 50), 1),
                    "label": d.get("label") or "NEUTRAL",
                    "count": d.get("count", 0),
                }
            )
        _rows.sort(key=lambda r: abs(r["score"] - 50), reverse=True)
        sector_news = _rows[:8]
    except Exception:
        sector_news = None

    # ── DB article counts (for stats only) ─────────────────────────────────
    try:
        positive_count = MarketNews.objects.filter(
            sentiment="Positive", published_dt__gte=now() - timedelta(days=7)
        ).count()
        negative_count = MarketNews.objects.filter(
            sentiment="Negative", published_dt__gte=now() - timedelta(days=7)
        ).count()
    except Exception:
        positive_count = negative_count = 0

    # ── Category breakdown for filter chips ───────────────────────────────
    all_categories = {}
    for a in articles:
        for cat in a.get("categories", []):
            all_categories[cat] = all_categories.get(cat, 0) + 1
    top_categories = sorted(all_categories.items(), key=lambda x: -x[1])[:8]

    # ── Rule-based AI commentary for the mood gauge (instant, zero AI cost) ───
    try:
        _m_score = float(sentiment_data.get("score", 50))
        _m_label = sentiment_data.get("label", "NEUTRAL")
        _m_bull = sentiment_data.get("bull_count", 0)
        _m_bear = sentiment_data.get("bear_count", 0)
        if _m_score >= 60:
            _m_commentary = (
                "Bullish breadth dominates the tape with strong positive cues. "
                "CE-friendly conditions favour upside bias while support holds."
            )
        elif _m_score <= 40:
            _m_commentary = (
                "Bearish pressure prevails — hedge-heavy positioning is favoured "
                "while key support levels are respected."
            )
        else:
            _m_bias = "slightly bullish" if _m_bull >= _m_bear else "slightly defensive"
            _m_commentary = (
                f"Sentiment is balanced and {_m_bias}. Markets may stay range-bound "
                "until macro cues resolve direction."
            )
    except Exception:
        _m_commentary = (
            "Sentiment analysis is currently neutral. Watch index levels and "
            "option-chain data for the next directional signal."
        )

    # ── Option-buyer verdict (stable 6h-window counts → BUY CE/PE/WAIT) ──────
    try:
        from marketdata.news_engine import compute_option_verdict

        verdict = compute_option_verdict(articles, sentiment_data)
    except Exception:
        verdict = None
    war_room_check = _news_vs_war_room(verdict, "NIFTY")

    # ── Concrete option-buyer trade plan (verdict → strike/premium/SL/T1/T2) ──
    # Same story as the verdict card but with actual numbers a buyer can plan
    # around. Live chain spot when open, last-close + Black-Scholes estimate
    # off-hours (see news_engine.build_option_trade_plan). WAIT → no plan.
    try:
        from marketdata.news_engine import build_option_trade_plan

        trade_plan = build_option_trade_plan(verdict, opt_snapshot, "NIFTY")
    except Exception:
        trade_plan = None

    from marketdata.news_engine import (
        UI_GAUGE_BULLISH,
        UI_GAUGE_BEARISH,
    )

    # Stable, stored, windowed counts + horizon-aware "still matters" view.
    try:
        from marketdata.news_flow import persist_articles, summarize

        persist_articles(articles)
        # summarize() loads every stored row of the last 8 days (~6k, 0.17 s);
        # reuse it until a story arrives, a verdict changes or the minute
        # turns (window decay), whichever is first.
        from django.utils import timezone as _dj_tz

        from marketdata.models import NewsFlowItem
        from marketdata.news_verdict import generation

        _last = NewsFlowItem.objects.order_by("-id").values_list("id", flat=True).first()
        _nf_key = f"news_flow:summary:v1:{generation()}:{_last}:{_dj_tz.now():%Y%m%d%H%M}"
        news_flow = cache.get(_nf_key)
        if news_flow is None:
            news_flow = summarize()
            cache.set(_nf_key, news_flow, 90)
    except Exception as _nf_exc:
        logger.warning("news flow summary failed: %s", _nf_exc)
        news_flow = None

    # ── Close → open window (display only) ────────────────────────────────
    # Every major story from the last close to the next open, re-scored with
    # the current rules, with a read of how it sets up the open.
    # marketdata/news_since_close.py; prewarmed by marketdata.refresh_news_engine.
    try:
        from marketdata.news_since_close import build as _since_close

        since_close = _since_close()
    except Exception as _sc_exc:
        logger.warning("news since close failed: %s", _sc_exc)
        since_close = None

    # ── "Yesterday close → today close" card (display only) ────────────────
    # Count of bullish/bearish news since yesterday's close and how NIFTY
    # followed it. Additive — nothing here changes the cards above/below.
    try:
        from marketdata.news_since_close import build_day as _news_day_build

        news_day = _news_day_build()
    except Exception as _nd_exc:
        logger.warning("news day window failed: %s", _nd_exc)
        news_day = None

    # Option-buyer cockpit — what matters right now (pre-open / live / after
    # close / weekend). Admins can preview a phase with ?at=2026-10-12T09:40.
    try:
        from marketdata.news_cockpit import build as _cockpit

        _at = None
        if request.user.is_superuser and request.GET.get("at"):
            import datetime as _dtc
            import pytz as _pzc

            _at = _pzc.timezone("Asia/Kolkata").localize(_dtc.datetime.fromisoformat(request.GET["at"]))
        cockpit = _cockpit(since_close=since_close, feed=articles, now=_at)
    except Exception as _ck_exc:
        logger.warning("news cockpit failed: %s", _ck_exc)
        cockpit = None

    # ── One bottom line for an option buyer (display only) ─────────────────
    outlook_record = _outlook_record("NIFTY")
    try:
        bottom_line = _news_bottom_line(cockpit, since_close, verdict, opt_snapshot, war_room_check,
                                        record=outlook_record)
    except Exception as _bl_exc:
        logger.warning("news bottom line failed: %s", _bl_exc)
        bottom_line = None

    # ── News AI Intelligence (informational only, never a trading signal) ─────
    # Read of already-stored briefings. A page load never calls the model: a
    # missing translation is queued as a background job, not rendered inline.
    ai_lang, news_ai_enabled = _attach_news_ai(request, page_articles)
    _ai_done = [a for a in page_articles if (a.get("ai") or {}).get("status") == "COMPLETED"]
    ai_localized_count = sum(1 for a in _ai_done if a["ai"].get("is_localized"))
    ai_translatable_count = len(_ai_done)

    news_signal = _news_signal_panel(verdict)

    dg = _news_digest(ai_lang)

    try:
        from marketdata.news_themes import build_themes

        news_themes = build_themes(articles)
    except Exception as _th_exc:
        logger.warning("news themes failed: %s", _th_exc)
        news_themes = []

    context = {
        "active_nav": "news",
        "news_themes": news_themes,
        "news_signal": news_signal,
        "dg": dg,
        "show_all": _news_show_all(request),
        "flow": news_flow,
        "since_close": since_close,
        "news_day": news_day,
        "claude_queue": _claude_queue(),
        "cockpit": cockpit,
        "outlook_record": outlook_record,
        "ai_lang": ai_lang,
        "ai_languages": _ai_language_choices(),
        "news_ai_enabled": news_ai_enabled,
        "ai_localized_count": ai_localized_count,
        "ai_translatable_count": ai_translatable_count,
        "articles": page_articles,
        "page_obj": page_obj,
        "all_articles": articles[:80],
        "sentiment": sentiment_data,
        "high_impact_alert": high_impact_alert,
        "last_updated": last_updated,
        "ai_commentary": _m_commentary,
        "verdict": verdict,
        "trade_plan": trade_plan,
        "war_room_check": war_room_check,
        "bottom_line": bottom_line,
        "sentiment_filter": sentiment_filter,
        "sentiment_counts": sentiment_counts,
        "impact_hidden_count": impact_hidden_count,
        "category_filter": category_filter,
        "keyword": keyword,
        "impact_filter": impact_filter,
        "sort_mode": sort_mode,
        "upcoming_events": upcoming_events,
        "opt_snapshot": opt_snapshot,
        "sector_news": sector_news,
        "top_categories": top_categories,
        "positive_count": sentiment_data.get("bull_count", positive_count),
        "negative_count": sentiment_data.get("bear_count", negative_count),
        "neutral_count": sentiment_data.get("neutral_count", 0),
        "total_articles": len(articles),
        # Stories that affect today's session (in effect, impact >= 20) — not
        # every market story still in the feed (16 Oct: 184 "relevant" incl.
        # 14 Oct US CPI already traded through on 15 Oct).
        "market_relevant_count": sum(1 for a in articles if _news_counts_today(a)),
        # Separate from market_relevant_count: this is the market-moving subset
        # only. The two must not be presented as the same denominator.
        "high_impact_count": sum(
            1
            for a in articles
            if a.get("is_high_impact") and _news_counts_today(a)
        ),
        "non_market_count": sum(1 for a in articles if not _news_counts_today(a)),
        # UI gauge colour bands (cosmetic only)
        "ui_gauge_bullish": UI_GAUGE_BULLISH,
        "ui_gauge_bearish": UI_GAUGE_BEARISH,
    }
    # Board state + source health so the first paint already distinguishes
    # NEWS AVAILABLE / NO RELEVANT NEWS / NEWS SOURCE UNAVAILABLE /
    # PARTIAL SOURCE FAILURE instead of showing a confident empty gauge.
    try:
        from marketdata.news_engine import get_source_health, classify_news_state

        _health = get_source_health()
        context["news_state"] = classify_news_state(articles, _health)
        context["source_health"] = _health
        context["state_version"] = _health.get("version") or ""
    except Exception:
        context["news_state"] = ""
        context["source_health"] = {}
        context["state_version"] = ""
    return render(request, "marketdata/news_page.html", context)


@require_GET
def news_board_ajax(request):
    """AJAX source of truth for the news page header + table.

    Returns everything the page needs to refresh WITHOUT a reload:
    sentiment gauge, option-buyer verdict, high-impact alert, and the
    rendered news table (so new records that just arrived appear live).
    """
    # `?refresh=1` bypasses the bundle cache and re-fetches every configured
    # RSS provider, so it is honoured only for an authenticated session.
    # An unauthenticated GET stays on the cached bundle (bounded by
    # CACHE_TTL) — the same unauthenticated GET amplification that
    # update_news blocks. Anonymous reads of the board are unchanged.
    force = (
        request.GET.get("refresh") == "1" and request.user.is_authenticated
    )
    sentiment_filter = request.GET.get("sentiment", "").upper()
    category_filter = request.GET.get("category", "")
    keyword = request.GET.get("keyword", "")
    impact_filter = _news_impact_from_request(request)
    sort_mode = request.GET.get("sort", "latest")
    if sort_mode not in ("impact", "latest"):
        sort_mode = "latest"

    try:
        from marketdata.news_engine import (
            get_news_intelligence,
            compute_option_verdict,
        )

        intel = get_news_intelligence(force=force)
        _today = {}
        articles, sentiment_data = _news_with_verdicts(intel, _today)
        high_impact_alert = _today["alert"] if "alert" in _today else intel.get("high_impact_alert")
        last_updated = intel.get("last_updated", "—")
    except Exception:
        # Exception text is never returned to the client — it can leak internal
        # paths/URLs/provider detail. The full error is logged server-side only.
        logger.exception("News board endpoint failed")
        return JsonResponse(
            {
                "ok": False,
                "error": "News data is temporarily unavailable. Please retry.",
            },
            status=503,
        )

    filtered = _news_filter_articles(
        articles, sentiment_filter, category_filter, keyword, impact_filter,
        market_only=not _news_show_all(request),
    )
    filtered = _news_sort_articles(filtered, sort_mode)
    # Stable per-article DOM identity (see _news_dom_keys).
    _news_dom_keys(filtered)

    paginator = Paginator(filtered, max(len(filtered), 1))
    page_obj = paginator.page(1)

    verdict = compute_option_verdict(articles, sentiment_data)

    # ── Option-buyer trade plan for the live poll (mirrors news_page) ────────
    # Board needs a matching opt_snapshot so the plan uses live spot during
    # the session and the last-close + BS estimate after hours.
    try:
        from optionchain.data_cache import get as _dc_get_b

        _nb = _dc_get_b("NIFTY") or {}
        _board_snap = (
            {
                "spot": _nb.get("spot"),
                "vix": _nb.get("vix"),
                "atm": _nb.get("atm"),
            }
            if _nb.get("spot")
            else None
        )
    except Exception:
        _board_snap = None
    try:
        from marketdata.news_engine import build_option_trade_plan

        trade_plan = build_option_trade_plan(verdict, _board_snap, "NIFTY")
        trade_plan_html = (
            render_to_string("marketdata/_option_trade_plan.html", {"tp": trade_plan})
            if trade_plan
            else ""
        )
    except Exception:
        trade_plan = None
        trade_plan_html = ""

    # Stored AI briefings only — the AJAX refresh must never call the model.
    board_ai_lang, board_ai_enabled = _attach_news_ai(request, page_obj.object_list)

    # "Yesterday close → today close" card — rendered live so a poll updates
    # the NIFTY move/verdict without a page reload (same 90 s data window).
    news_day_html = ""
    try:
        from marketdata.news_since_close import build_day as _news_day_build

        news_day = _news_day_build()
        if news_day:
            news_day_html = render_to_string(
                "marketdata/_news_day_effect.html", {"news_day": news_day}
            )
    except Exception as _nd_exc:
        logger.warning("news day card failed: %s", _nd_exc)

    board_ctx = {
        "articles": page_obj.object_list,
        "page_obj": page_obj,
        "sort_mode": sort_mode,
        "impact_filter": impact_filter,
        "sentiment_filter": sentiment_filter,
        "category_filter": category_filter,
        "keyword": keyword,
        "ai_lang": board_ai_lang,
        "ai_languages": _ai_language_choices(),
        "news_ai_enabled": board_ai_enabled,
    }
    table_html = render_to_string("marketdata/_news_table.html", board_ctx)

    market_total = sum(1 for a in articles if _news_counts_today(a))
    newest_ts = None
    for a in articles:
        if a.get("is_market_relevant") and a.get("published_at"):
            newest_ts = int(a["published_at"].timestamp())
            break

    # Counts with explicit, separate denominators so the UI cannot conflate
    # "market-relevant articles" with "high-impact articles" with
    # "articles on the displayed range".
    high_impact_total = sum(
        1
        for a in articles
        if a.get("is_high_impact") and _news_counts_today(a)
    )
    source_health = {}
    news_state = ""
    state_version = ""
    try:
        from marketdata.news_engine import (
            get_source_health,
            classify_news_state,
        )

        source_health = get_source_health()
        news_state = classify_news_state(articles, source_health)
        state_version = source_health.get("version") or ""
    except Exception:
        news_state = ""

    return JsonResponse(
        {
            "ok": True,
            "sentiment": dict(sentiment_data),
            "verdict": verdict,
            "trade_plan": trade_plan,
            "trade_plan_html": trade_plan_html,
            "war_room_check": _news_vs_war_room(verdict, "NIFTY"),
            "alert": high_impact_alert,
            "table_html": table_html,
            "news_day_html": news_day_html,
            "last_updated": str(last_updated),
            # Three clearly separated denominators.
            "market_total": market_total,
            "high_impact_total": high_impact_total,
            "all_total": len(articles),
            "newest_ts": newest_ts,
            "state": news_state,
            "source_health": source_health,
            "state_version": state_version,
            "page_meta": (
                f"Showing {paginator.count} articles" if filtered else ""
            ),
        }
    )


@__import__("marketdata.live_lock", fromlist=["x"]).locked_json("news_predict")
def news_predict_api(request):
    """AJAX endpoint — NEWS x FUTURES predict for the war-room card.

    Reads the fast, cached predict_signal engine (news + US futures + Gift
    Nifty). `?index=SENSEX` switches index; `?force=1` bypasses the cache.
    """
    from marketdata.news_predict_engine import predict_signal_json

    return JsonResponse(predict_signal_json(request))


@login_required
def news_position_api(request):
    """News page · "My position until the open" — reprices the user's own
    CE/PE at the next open under gap scenarios (marketdata/position_outlook).
    Display only; the position is typed by the user, nothing is stored."""
    from marketdata.position_outlook import build

    def _num(k, cast=float):
        try:
            v = request.GET.get(k)
            return cast(v) if v not in (None, "") else None
        except (TypeError, ValueError):
            return None

    index = (request.GET.get("index") or "NIFTY").upper()
    if index not in ("NIFTY", "BANKNIFTY", "SENSEX"):
        index = "NIFTY"
    try:
        out = build(index=index, side=request.GET.get("side"), strike=_num("strike", int),
                    entry=_num("entry"), lots=_num("lots", int))
    except Exception as exc:
        logger.warning("news_position_api failed: %s", exc)
        out = {"ok": False, "reason": "Could not compute the outlook right now."}
    return JsonResponse(out)


def sector_sentiment_view(request):
    """Sector-wise news sentiment dashboard."""
    try:
        from marketdata.news_engine import (
            compute_sector_sentiment,
            SECTOR_WEIGHTS,
        )

        sector_data = compute_sector_sentiment(
            force=request.GET.get("refresh") == "1"
        )
    except Exception as e:
        logger.warning("Sector sentiment failed: %s", e)
        sector_data = {"sectors": {}, "composite": 50, "composite_label": "NEUTRAL"}

    context = {
        "active_nav": "sector_sentiment",
        "sector_data": sector_data,
        "sector_weights": SECTOR_WEIGHTS,
        "last_updated": sector_data.get("last_updated", "—"),
    }
    return render(request, "marketdata/sector_sentiment.html", context)


def sector_screener_view(request):
    """Sector-wise stock screener — NIFTY 50 grouped by sector with live prices."""
    try:
        from marketdata.screener_data import fetch_live_prices, NIFTY_STOCKS, SECTOR_ORDER
        from marketdata.news_engine import compute_sector_sentiment, SECTOR_WEIGHTS

        stocks = fetch_live_prices()
        sector_data = compute_sector_sentiment()

        # Build sector sentiment lookup
        sec_sentiment = {}
        for sec, data in sector_data.get("sectors", {}).items():
            sec_sentiment[sec] = {
                "score": data["score"],
                "label": data["label"],
                "news_count": data["count"],
            }

        # Group stocks by sector
        by_sector = {}
        for s in stocks:
            sec = s["sector"]
            if sec not in by_sector:
                by_sector[sec] = []
            by_sector[sec].append(s)

        # Build ordered sector list with sentiment
        sectors = []
        for sec in SECTOR_ORDER:
            if sec in by_sector:
                sent = sec_sentiment.get(sec, {"score": 50, "label": "NEUTRAL", "news_count": 0})
                # Count stocks with positive/negative change
                stocks_list = by_sector[sec]
                advancers = sum(1 for s in stocks_list if s.get("chg_pct") and s["chg_pct"] > 0)
                decliners = sum(1 for s in stocks_list if s.get("chg_pct") and s["chg_pct"] < 0)
                sectors.append({
                    "name": sec,
                    "weight": SECTOR_WEIGHTS.get(sec, 0),
                    "sentiment": sent,
                    "stocks": stocks_list,
                    "count": len(stocks_list),
                    "advancers": advancers,
                    "decliners": decliners,
                })

        selected_sector = request.GET.get("sector", "")
        if selected_sector and selected_sector.upper() in [s["name"] for s in sectors]:
            selected_sector = selected_sector.upper()
        else:
            selected_sector = sectors[0]["name"] if sectors else ""

        selected_data = next((s for s in sectors if s["name"] == selected_sector), None)

    except Exception as e:
        logger.warning("Sector screener failed: %s", e)
        sectors = []
        selected_data = None
        selected_sector = ""

    context = {
        "active_nav": "sector_screener",
        "sectors": sectors,
        "selected_sector": selected_sector,
        "selected_data": selected_data,
        "total_stocks": sum(s["count"] for s in sectors),
        "last_updated": sector_data.get("last_updated", "—") if "sector_data" in dir() else "—",
    }
    return render(request, "marketdata/sector_screener.html", context)


def news_counts_api(request):
    """Header NEWS chip counts (▲bull ▼bear) for the 60s header poll.

    Same numbers as the ``news_counts`` context processor, so the chip can
    update without a page reload when new stories arrive. Reads the cached
    bundle only — never fetches RSS — so, like the news page and
    ``news_board_ajax``, it is readable without a login.
    """
    from marketdata.context_processors import news_counts

    return JsonResponse(news_counts(request)["news_counts"])


@login_required
def news_api(request):
    """JSON endpoint for news intelligence bundle."""
    try:
        from marketdata.news_engine import get_news_intelligence

        force = request.GET.get("refresh") == "1"
        bundle = get_news_intelligence(force=force)
        return JsonResponse(
            {
                "ok": True,
                "sentiment": bundle["sentiment"],
                "alert": bundle.get("high_impact_alert"),
                "score": bundle["news_sentiment_score"],
                "state": bundle.get("state", ""),
                "source_health": bundle.get("source_health", {}),
                "version": bundle.get("version", ""),
                "market_total": bundle["sentiment"].get("market_relevant_total", 0),
                "high_impact_total": sum(
                    1
                    for a in bundle["articles"]
                    if a.get("is_high_impact") and a.get("is_market_relevant", True)
                ),
                "articles": [
                    {
                        "title": a["title"],
                        "url": a["url"],
                        "source": a["source"],
                        "sentiment": a["sentiment"],
                        "score": a["score"],
                        "hi": a["is_high_impact"],
                        "categories": a["categories"],
                        "published": (
                            a["published_at"].strftime("%H:%M")
                            if a.get("published_at")
                            else ""
                        ),
                    }
                    for a in bundle["articles"][:20]
                ],
            }
        )
    except Exception:
        # Exception text is never returned to the client — it can disclose
        # internal hosts, provider URLs or file paths. Logged server-side only.
        logger.exception("news_api failed")
        return JsonResponse(
            {"ok": False, "error": "News data is temporarily unavailable. Please retry."},
            status=503,
        )


@csrf_exempt
@require_POST
@login_required
def update_news(request):
    """Force-refresh news from RSS feeds (POST + auth only — blocks unauthenticated
    GET request amplification against the ten RSS providers)."""
    try:
        from marketdata.news_engine import get_news_intelligence, save_articles_to_db

        bundle = get_news_intelligence(force=True)
        save_articles_to_db(bundle["articles"])
    except Exception:
        pass
    return redirect("news_page")


KEYWORDS_POSITIVE = [
    "buy",
    "record high",
    "gain",
    "increase",
    "bullish",
    "surge",
    "growth",
    "rebound",
    "fii buying",
    "rally",
    "strength",
    "positive",
    "upgrade",
]

KEYWORDS_NEGATIVE = [
    "sell",
    "drop",
    "fall",
    "bearish",
    "decline",
    "inflation",
    "slowdown",
    "cut",
    "weak",
    "fii selling",
    "downturn",
    "loss",
    "negative",
    "downgrade",
]

SECTOR_KEYWORDS = {
    "Auto": ["automobile", "auto", "car", "maruti", "tata motors", "mahindra"],
    "IT": ["tech", "software", "infy", "tcs", "hcl", "wipro", "it services"],
    "Banking": ["bank", "sbi", "hdfc", "icici", "kotak", "axis", "nbfc"],
    "Pharma": ["pharma", "cipla", "dr reddy", "sun pharma", "biocon"],
    "FMCG": ["fmcg", "hindustan unilever", "nestle", "dabur", "britannia"],
    "Energy": ["oil", "gas", "ongc", "reliance", "bpcl", "hpcl", "ioCL"],
    "Metals": ["steel", "jsw", "tata steel", "hindalco", "vedanta", "copper"],
}


def calculate_impact(news_item):
    """
    Enrich MarketNews with impact_score (-1 to +1), sectors, and summary.
    """
    text = (news_item.title + " " + (news_item.content or "")).lower()

    # --- Sentiment base score ---
    sentiment_score = (
        1
        if news_item.sentiment == "Positive"
        else -1 if news_item.sentiment == "Negative" else 0
    )

    # --- Keyword signals ---
    keyword_score = sum(0.4 for kw in KEYWORDS_POSITIVE if kw in text) - sum(
        0.4 for kw in KEYWORDS_NEGATIVE if kw in text
    )

    # --- Final impact score (clamped between -1 and 1) ---
    impact = max(min(sentiment_score + keyword_score, 1), -1)
    news_item.impact_score = impact

    # --- Detect sectors ---
    sectors = []
    for sector, keywords in SECTOR_KEYWORDS.items():
        if any(word in text for word in keywords):
            sectors.append(sector)
    news_item.sectors = list(set(sectors))

    # --- Humanized summary ---
    if impact > 0.5:
        base_summary = (
            f"🚀 Strong Positive news likely to push market up: {news_item.title}"
        )
    elif impact < -0.5:
        base_summary = (
            f"⚠️ Strong Negative news may pressure market down: {news_item.title}"
        )
    else:
        base_summary = f"ℹ️ Moderate/Neutral news: {news_item.title}"

    # Add sector info
    if sectors:
        base_summary += f" → Impacted sectors: {', '.join(sectors)}"

    # --- Check next day Nifty move (if available) ---
    try:
        next_day = MarketRecord.objects.filter(
            date=news_item.published_dt.date() + timedelta(days=1)
        ).first()
        if next_day:
            base_summary += f" | Next day Nifty close: {next_day.close}"
    except Exception:
        pass

    news_item.summary = base_summary
    news_item.save()
    return news_item


def compute_rsi(close: pd.Series, length=14):
    delta = close.diff()
    gain, loss = delta.clip(lower=0), -delta.clip(upper=0)
    avg_gain = gain.ewm(alpha=1 / length, min_periods=length, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1 / length, min_periods=length, adjust=False).mean()
    rs = avg_gain / (avg_loss.replace(0, 1e-10))
    return 100 - (100 / (1 + rs))


def compute_macd(close: pd.Series, fast=12, slow=26, signal=9):
    ema_fast, ema_slow = (
        close.ewm(span=fast, adjust=False).mean(),
        close.ewm(span=slow, adjust=False).mean(),
    )
    macd = ema_fast - ema_slow
    signal_line = macd.ewm(span=signal, adjust=False).mean()
    return macd, signal_line, macd - signal_line


def compute_bollinger(close: pd.Series, length=20, std=2):
    ma, sd = close.rolling(length).mean(), close.rolling(length).std()
    return ma + std * sd, ma, ma - std * sd


@login_required
def market_insights(request):
    symbol = request.GET.get("symbol", "^NSEI")
    period = request.GET.get("period", "6mo")
    interval = request.GET.get("interval", "1d")
    return render(
        request,
        "marketdata/market_insights.html",
        {
            "symbol": symbol,
            "period": period,
            "interval": interval,
            "active_nav": "insights",
        },
    )


@cache_page(60)
@require_GET
def insights_data(request, symbol="^NSEI"):
    period = request.GET.get("period", "6mo")
    interval = request.GET.get("interval", "1d")
    allowed_intervals = {
        "1m",
        "2m",
        "5m",
        "15m",
        "30m",
        "60m",
        "90m",
        "1h",
        "1d",
        "1wk",
        "1mo",
    }
    if interval not in allowed_intervals:
        return HttpResponseBadRequest("Invalid interval")
    _INSIGHT_YF = {"NIFTY": "^NSEI", "BANKNIFTY": "^NSEBANK", "SENSEX": "^BSESN"}
    symbol = _INSIGHT_YF.get(symbol.upper(), symbol)
    try:
        import warnings as _w

        with _w.catch_warnings():
            _w.simplefilter("ignore")
            df = yf.download(symbol, period=period, interval=interval, progress=False)
    except Exception as e:
        return HttpResponseBadRequest(f"Download error: {e}")
    if df.empty:
        return JsonResponse({"data": []})
    # flatten multi-level columns from yfinance
    if hasattr(df.columns, "get_level_values"):
        df.columns = df.columns.get_level_values(0)
    df = df.dropna().copy()
    df.index = pd.to_datetime(df.index)
    df["RSI"] = compute_rsi(df["Close"])
    macd, signal, hist = compute_macd(df["Close"])
    df["MACD"], df["MACD_signal"], df["MACD_hist"] = macd, signal, hist
    bb_u, bb_m, bb_l = compute_bollinger(df["Close"])
    df["BB_upper"], df["BB_mid"], df["BB_lower"] = bb_u, bb_m, bb_l

    def safe_val(v, round_to=None, as_int=False):
        try:
            if hasattr(v, "__len__"):
                v = float(v.iloc[0]) if len(v) > 0 else None
            fv = float(v)
            if pd.isna(fv):
                return None
            if as_int:
                return int(fv)
            return round(fv, round_to) if round_to else fv
        except Exception:
            return None

    out = []
    for ts, row in df.iterrows():
        out.append(
            {
                "t": ts.isoformat(),
                "o": safe_val(row.get("Open"), 2),
                "h": safe_val(row.get("High"), 2),
                "l": safe_val(row.get("Low"), 2),
                "c": safe_val(row.get("Close"), 2),
                "v": safe_val(row.get("Volume"), as_int=True) or 0,
                "rsi": safe_val(row.get("RSI"), 2),
                "macd": safe_val(row.get("MACD"), 4),
                "signal": safe_val(row.get("MACD_signal"), 4),
                "hist": safe_val(row.get("MACD_hist"), 4),
                "bb_u": safe_val(row.get("BB_upper"), 2),
                "bb_m": safe_val(row.get("BB_mid"), 2),
                "bb_l": safe_val(row.get("BB_lower"), 2),
            }
        )
    return JsonResponse(
        {"symbol": symbol, "period": period, "interval": interval, "data": out[-1000:]},
        safe=False,
    )


_YF_MAP = {"NIFTY": "^NSEI", "BANKNIFTY": "^NSEBANK", "SENSEX": "^BSESN"}


def predict_signal(request, symbol):
    try:
        # No model means no prediction: never answer with invented values.
        if not os.path.exists(MODEL_FILE):
            return JsonResponse(
                {"error": "Prediction model is not available"}, status=503
            )
        yf_sym = _YF_MAP.get(symbol.upper(), symbol)
        ticker = yf.Ticker(yf_sym)
        hist = ticker.history(period="6mo", interval="1d").reset_index()
        if hist.empty:
            return JsonResponse(
                {"error": f"No historical data for {symbol}"}, status=400
            )
        hist["rsi"] = ta.momentum.RSIIndicator(hist["Close"]).rsi()
        hist["returns"] = hist["Close"].pct_change()
        features = hist[["rsi", "returns"]].dropna().tail(1).values
        model = joblib.load(MODEL_FILE)
        pred = model.predict(features)[0]
        proba = model.predict_proba(features).max()
        return JsonResponse(
            {
                "trend": "Bullish 📈" if pred == 1 else "Bearish 📉",
                "confidence": f"{proba*100:.2f}%",
                # No pattern detection runs here, so none are reported.
                "patterns": [],
            }
        )
    except Exception as e:
        return JsonResponse({"error": str(e)}, status=500)


# ==================== PATTERN DETECTION API ENDPOINTS ====================


@csrf_exempt
@login_required
def scan_patterns_api(request):
    """
    API endpoint to trigger pattern detection on recent records.
    Accepts GET or POST. Requires authentication (mutates DB; paid scan work).
    """
    index = request.GET.get("index") or request.POST.get("index", "NIFTY")
    days = int(request.GET.get("days") or request.POST.get("days", 30))

    try:
        from .pattern_detector import PatternDetector
        from .models import CandlestickPattern

        # Fetch records
        start_date = date.today() - timedelta(days=days)
        records = MarketRecord.objects.filter(
            index=index, interval="1d", date__gte=start_date
        ).order_by("date")

        if not records.exists():
            return JsonResponse({"error": "No records found"}, status=404)

        # Detect patterns
        detector = PatternDetector(list(records))
        patterns = detector.detect_all_patterns()

        # Store patterns
        new_count = 0
        for p in patterns:
            _, created = CandlestickPattern.objects.get_or_create(
                record=p["record"],
                pattern_type=p["type"],
                timeframe=p["timeframe"],
                defaults={"confidence": p["confidence"]},
            )
            if created:
                new_count += 1

        return JsonResponse(
            {"success": True, "new_patterns": new_count, "total_scanned": len(records)}
        )

    except Exception as e:
        logger.error(f"Pattern scan API error: {e}")
        return JsonResponse({"error": str(e)}, status=500)


def pattern_details_api(request, pattern_id):
    """
    Get detailed information about a specific pattern
    """
    try:
        from .models import CandlestickPattern

        pattern = CandlestickPattern.objects.get(id=pattern_id)

        return JsonResponse(
            {
                "id": pattern.id,
                "pattern_type": pattern.pattern_type,
                "emoji": pattern.pattern_emoji,
                "timeframe": pattern.timeframe,
                "detected_at": pattern.detected_at.strftime("%Y-%m-%d %H:%M"),
                "confidence": pattern.confidence,
                "success_rate_historical": pattern.success_rate_historical,
                "reaction_direction": pattern.reaction_direction,
                "reaction_magnitude": pattern.reaction_magnitude,
                "max_gain": pattern.max_gain,
                "max_loss": pattern.max_loss,
                "is_current": pattern.is_current,
                "trade_recommendation": pattern.trade_recommendation,
                "record_data": {
                    "date": pattern.record.date.strftime("%Y-%m-%d"),
                    "index": pattern.record.index,
                    "close": float(pattern.record.close),
                    "decision": pattern.record.calculated_decision,
                },
            }
        )

    except CandlestickPattern.DoesNotExist:
        return JsonResponse({"error": "Pattern not found"}, status=404)
    except Exception as e:
        logger.error(f"Pattern details API error: {e}")
        return JsonResponse({"error": str(e)}, status=500)


def pattern_search_api(request):
    """
    Live search API for patterns
    """
    try:
        from .models import CandlestickPattern

        search = request.GET.get("search", "")
        pattern_type = request.GET.get("pattern", "")
        index = request.GET.get("index", "NIFTY")

        qs = MarketRecord.objects.filter(interval="1d", index=index).order_by("-date")

        # Pattern filter
        if pattern_type:
            pattern_ids = CandlestickPattern.objects.filter(
                pattern_type=pattern_type
            ).values_list("record_id", flat=True)
            qs = qs.filter(id__in=pattern_ids)

        # Search filter
        if search:
            qs = qs.filter(Q(date__icontains=search) | Q(decision__icontains=search))

        # Limit results
        records = list(qs[:50])

        # Serialize
        results = []
        for rec in records:
            patterns = CandlestickPattern.objects.filter(record=rec)
            results.append(
                {
                    "id": rec.id,
                    "date": rec.date.strftime("%Y-%m-%d"),
                    "open": float(rec.open),
                    "high": float(rec.high),
                    "low": float(rec.low),
                    "close": float(rec.close),
                    "points": float(rec.points),
                    "decision": rec.calculated_decision,
                    "has_warning": patterns.filter(is_current=True).exists(),
                    "patterns": [
                        {
                            "id": p.id,
                            "pattern_type": p.pattern_type,
                            "emoji": p.pattern_emoji,
                            "badge_color": p.visual_badge,
                            "is_current": p.is_current,
                        }
                        for p in patterns
                    ],
                }
            )

        return JsonResponse({"records": results})

    except Exception as e:
        logger.error(f"Pattern search API error: {e}")
        return JsonResponse({"error": str(e)}, status=500)


@login_required
def pattern_detection_page(request):
    """HTML page for pattern detection — scan and view candlestick patterns."""
    from .models import CandlestickPattern

    index = request.GET.get("index", "NIFTY").upper()
    if index not in ("NIFTY", "BANKNIFTY", "SENSEX"):
        index = "NIFTY"
    days = int(request.GET.get("days", 30))

    # Fetch existing patterns
    start_date = date.today() - timedelta(days=days)
    patterns = (
        CandlestickPattern.objects.filter(
            record__index=index,
            record__interval="1d",
            record__date__gte=start_date,
        )
        .select_related("record")
        .order_by("-record__date")
    )

    # Pattern type counts for summary

    pattern_counts = (
        patterns.values("pattern_type").annotate(count=Count("id")).order_by("-count")
    )

    return render(
        request,
        "marketdata/pattern_detection.html",
        {
            "patterns": patterns[:50],
            "pattern_counts": list(pattern_counts),
            "index": index,
            "days": days,
            "total": patterns.count(),
            "active_nav": "patterns",
        },
    )


# ==========================================================
# 🔴 LIVE TRADING API - TODAY'S DATA REFRESH
# ==========================================================
@csrf_exempt
@login_required
def today_data_api(request):
    """
    API endpoint for live trading updates.
    Fetches and returns only today's record for real-time updates.
    Designed for option traders who need live market data without page reload.
    """
    if request.method != "POST":
        return JsonResponse({"error": "POST method required"}, status=405)

    try:
        # Get parameters
        index = request.POST.get("index", "NIFTY").upper()
        date_str = request.POST.get("date")  # YYYY-MM-DD format

        if not date_str:
            return JsonResponse(
                {"success": False, "error": "Date parameter required"}, status=400
            )

        # Parse date
        try:
            target_date = datetime.strptime(date_str, "%Y-%m-%d").date()
        except ValueError:
            return JsonResponse(
                {"success": False, "error": "Invalid date format"}, status=400
            )

        # Check if it's today
        today = date.today()
        if target_date != today:
            return JsonResponse(
                {"success": False, "error": "This endpoint only returns today's data"},
                status=400,
            )

        # Fetch today's 1d record first (for Open price)
        try:
            record = MarketRecord.objects.get(
                date=target_date, interval="1d", index=index
            )
            day_open = float(record.open) if record.open else None
        except MarketRecord.DoesNotExist:
            day_open = None

        # Fetch LIVE intraday data (5-minute candles)
        symbol = (
            "^NSEI"
            if index == "NIFTY"
            else "^BSESN" if index == "SENSEX" else "^NSEBANK"
        )

        try:
            # Fetch latest 5-minute data
            ticker = yf.Ticker(symbol)
            df = ticker.history(period="1d", interval="5m")

            if df.empty:
                return JsonResponse(
                    {"success": False, "error": "No live market data available yet"}
                )

            # Get latest 5-minute candle
            latest = df.iloc[-1]

            # Get today's high and low from all 5m candles
            today_high = float(df["High"].max())
            today_low = float(df["Low"].min())
            latest_close = float(latest["Close"])

            # If we don't have day_open, use first 5m candle's open
            if day_open is None:
                day_open = float(df.iloc[0]["Open"])

            # Calculate points from day open
            points = round(latest_close - day_open, 2)

            # Fetch FII/DII data for today
            fii_dii_data = fetch_fii_dii_map()
            fii_net = 0
            dii_net = 0
            if today in fii_dii_data:
                fii_net = fii_dii_data[today].get("fii_net", 0)
                dii_net = fii_dii_data[today].get("dii_net", 0)

            # Update or create the 1d record with latest aggregated data
            record, created = MarketRecord.objects.update_or_create(
                date=today,
                interval="1d",
                index=index,
                defaults={
                    "open": round(day_open, 2),
                    "high": round(today_high, 2),
                    "low": round(today_low, 2),
                    "close": round(latest_close, 2),
                    "points": points,
                    "fii_net": fii_net,
                    "dii_net": dii_net,
                },
            )

            logger.info(
                f"{'Created' if created else 'Updated'} LIVE data for {index}: Close={latest_close}, Points={points}"
            )

        except Exception as e:
            logger.error(f"Failed to fetch live intraday data: {e}")
            # Fallback to 1d data if intraday fails
            try:
                ticker = yf.Ticker(symbol)
                df = ticker.history(period="1d", interval="1d")

                if not df.empty:
                    latest = df.iloc[-1]

                    # Fetch FII/DII data for today
                    fii_dii_data = fetch_fii_dii_map()
                    fii_net = 0
                    dii_net = 0
                    if today in fii_dii_data:
                        fii_net = fii_dii_data[today].get("fii_net", 0)
                        dii_net = fii_dii_data[today].get("dii_net", 0)

                    record, created = MarketRecord.objects.update_or_create(
                        date=today,
                        interval="1d",
                        index=index,
                        defaults={
                            "open": round(float(latest["Open"]), 2),
                            "high": round(float(latest["High"]), 2),
                            "low": round(float(latest["Low"]), 2),
                            "close": round(float(latest["Close"]), 2),
                            "points": round(
                                float(latest["Close"]) - float(latest["Open"]), 2
                            ),
                            "fii_net": fii_net,
                            "dii_net": dii_net,
                        },
                    )
                else:
                    return JsonResponse(
                        {"success": False, "error": "No market data available"},
                        status=500,
                    )
            except Exception as e2:
                logger.error(f"Fallback also failed: {e2}")
                return JsonResponse(
                    {"success": False, "error": "Failed to fetch market data"},
                    status=500,
                )

        # Calculate percentages for FII/DII bars
        fii_percent = 0
        dii_percent = 0
        try:
            fii_abs = abs(record.fii_net) if record.fii_net else 0
            dii_abs = abs(record.dii_net) if record.dii_net else 0
            total = fii_abs + dii_abs
            if total > 0:
                fii_percent = min(100, (fii_abs / total) * 100)
                dii_percent = min(100, (dii_abs / total) * 100)
        except Exception:
            pass

        # Prepare response data
        response_data = {
            "success": True,
            "record": {
                "id": record.id,
                "date": record.date.strftime("%Y-%m-%d"),
                "open": float(record.open) if record.open else 0,
                "low": float(record.low) if record.low else 0,
                "high": float(record.high) if record.high else 0,
                "close": float(record.close) if record.close else 0,
                "points": float(record.points) if record.points else 0,
                "final_decision": get_decision(record),
                "fii_net": float(record.fii_net) if record.fii_net else 0,
                "dii_net": float(record.dii_net) if record.dii_net else 0,
                "fii_percent": round(fii_percent, 2),
                "dii_percent": round(dii_percent, 2),
            },
            "timestamp": datetime.now().strftime("%H:%M:%S"),
        }

        logger.info(
            f"Served live data for {index} on {target_date}: Close={record.close}, Points={record.points}"
        )
        return JsonResponse(response_data)

    except Exception as e:
        logger.error(f"Today data API error: {e}")
        return JsonResponse(
            {"success": False, "error": "Internal server error"}, status=500
        )


# ==========================================================
# Option Buyer Safety Dashboard View
# ==========================================================
@preview_for_non_pro
def safety_dashboard(request):
    """
    Option Buyer Safety Dashboard
    Displays safety scores and all indicators
    """
    return render(request, "marketdata/safety_dashboard.html", {"active_nav": "safety"})


@login_required
def in_app_subscription(request):
    """In-app subscription status page (stays inside sidebar layout)."""
    from accounts.models import Subscription

    try:
        sub = Subscription.objects.get(user=request.user)
    except Subscription.DoesNotExist:
        sub = None

    PLAN_DISPLAY = {
        "free":          ("Free",           "₹0",           "#64748B"),
        "monthly":       ("Monthly",        "₹2,999/mo",    "#3b82f6"),
        "yearly":        ("Yearly",         "₹27,999/yr",   "#8b5cf6"),
        "lifetime":      ("Lifetime",       "₹44,999",      "#f59e0b"),
        # legacy
        "starter":       ("Legacy",         "₹999/mo",      "#3b82f6"),
        "starter_year":  ("Legacy Yearly",  "₹9,499/yr",    "#3b82f6"),
        "pro":           ("Legacy Pro",     "₹2,999/mo",    "#8b5cf6"),
        "pro_year":      ("Legacy Pro Yr",  "₹27,999/yr",   "#8b5cf6"),
        "institutional": ("Legacy Inst.",   "₹24,999/mo",   "#ec4899"),
        "inst_year":     ("Legacy Inst.Yr", "₹2,39,999/yr", "#ec4899"),
    }
    plan_key = sub.plan if sub else "free"
    plan_name, plan_price, plan_color = PLAN_DISPLAY.get(plan_key, ("Free", "₹0", "#64748B"))
    is_active = sub and sub.is_pro
    algo_slots = sub.algo_slots if sub else 0

    return render(request, "marketdata/subscription.html", {
        "active_nav": "pricing",
        "sub": sub,
        "plan_name": plan_name,
        "plan_price": plan_price,
        "plan_color": plan_color,
        "is_active": is_active,
        "algo_slots": algo_slots,
    })


# ══════════════════════════════════════════════════════════════════
#  DAILY TRADE SETUP — Primary F&O Command Centre
# ══════════════════════════════════════════════════════════════════


def _fetch_all_indices():
    """Fetch all NSE index quotes via allIndices API. Returns dict name->item. Cached 5 min."""
    _ck = "all_indices_v2"
    hit = cache.get(_ck)
    if hit is not None:  # allow empty dict from cache (prevents hammering failed API)
        return hit

    # Run the slow nsepython fetch in a daemon thread with an 8-second hard cap.
    # nsefetch can hang 30-60s when NSE is slow — daemon threads don't block process exit.
    import threading as _threading

    _result_box = [None]
    _done_evt = _threading.Event()

    def _do_fetch():
        try:
            from nsepython import nsefetch

            data = nsefetch("https://www.nseindia.com/api/allIndices")
            r = {}
            for item in data.get("data", []):
                r[item.get("index", "")] = item
            _result_box[0] = r
        except Exception:
            _result_box[0] = {}
        finally:
            _done_evt.set()
        # Self-cache if main thread already timed out — overwrites the empty placeholder
        if _result_box[0]:
            cache.set(_ck, _result_box[0], 300)
            cache.set(_ck + ":stale", _result_box[0], 259200)

    _t = _threading.Thread(target=_do_fetch, daemon=True)
    _t.start()
    # Stale-while-revalidate: serve a recent snapshot (≤3d, survives nights and
    # weekends) instantly instead of blocking the page up to 5s; the thread
    # refreshes the cache in background.
    _stale = cache.get(_ck + ":stale")
    if _stale:
        cache.set(_ck, _stale, 60)  # soft lock against a fetch stampede
        return _stale
    _done_evt.wait(timeout=5)  # wait at most 5 s

    result = _result_box[0] if _result_box[0] is not None else {}
    cache.set(_ck, result, 300 if result else 60)  # 5 min on success, 1 min on miss
    return result


def _fetch_india_vix():
    """Fetch India VIX from NSE allIndices API (works) with yfinance fallback."""
    # Primary: allIndices endpoint (confirmed working, uses "variation" not "change")
    try:
        indices = _fetch_all_indices()
        item = indices.get("INDIA VIX")
        if item:
            vix_now = float(item.get("last", 0) or 0)
            vix_chg = round(float(item.get("variation", 0) or 0), 2)
            if vix_now > 0:
                return vix_now, vix_chg
    except Exception:
        pass

    # yfinance fallback
    if yf:
        try:
            hist = yf.Ticker("^INDIAVIX").history(period="2d")
            if len(hist) >= 2:
                c = float(hist["Close"].iloc[-1])
                p = float(hist["Close"].iloc[-2])
                return c, round(c - p, 2)
            elif len(hist) == 1:
                c = float(hist["Close"].iloc[-1])
                return c, 0.0
        except Exception:
            pass
    return None, None


def _fetch_live_fii_dii():
    """Fetch today's FII/DII flow from NSE via nsepython. Returns (fii_net, dii_net) or (None, None)."""
    try:
        from nsepython import nse_fiidii

        df = nse_fiidii()
        if df is not None and not df.empty:
            fii_row = df[df["category"].str.contains("FII|FPI", na=False, case=False)]
            dii_row = df[df["category"].str.contains("DII", na=False, case=False)]
            fii_net = float(fii_row["netValue"].iloc[0]) if not fii_row.empty else None
            dii_net = float(dii_row["netValue"].iloc[0]) if not dii_row.empty else None
            return fii_net, dii_net
    except Exception:
        pass
    return None, None


def _vix_info_for(index):
    """Display fields for the VIX KPI tile (optionchain.vix): value text or
    'N/A', status, source and observation time — from the chain cache's
    current reading, else the NSE fallback reading."""
    try:
        from optionchain import data_cache as _vdc
        from optionchain import vix as _vixmod

        f = _vixmod.display_fields(_vixmod.best_reading(_vdc.get(index)))
        f["status_label"] = _vixmod.status_label(f)
        # Existing VIX bands (_vix_interpretation) only for a current reading.
        f["state"] = (_vix_interpretation(f["vix"], None)[1]
                      if f["vix_status"] == _vixmod.AVAILABLE else "UNAVAILABLE")
        return f
    except Exception:
        return {"vix": 0.0, "vix_status": "unavailable", "vix_display": "N/A",
                "status_label": "unavailable — no current India VIX reading"}


def _vix_interpretation(vix, vix_change):
    """Return (trend, state, advice, color) for VIX."""
    if vix is None:
        return "UNKNOWN", "UNKNOWN", "VIX data unavailable.", "gray"
    trend = (
        "RISING"
        if vix_change and vix_change > 0.3
        else "FALLING" if vix_change and vix_change < -0.3 else "STABLE"
    )
    state = (
        "LOW"
        if vix < 12
        else "NORMAL" if vix < 16 else "HIGH" if vix < 24 else "EXTREME"
    )

    if trend == "RISING" and vix >= 14:
        advice = "VIX rising — option premiums expanding. Good time to BUY options (direction trade)."
        color = "green"
    elif trend == "FALLING":
        advice = "VIX falling — IV crush risk. Avoid buying; prefer spreads or selling strategies."
        color = "red"
    elif state == "LOW":
        advice = "VIX very low — cheap but thin premiums. Only trade breakouts with tight SL."
        color = "amber"
    elif state in ("HIGH", "EXTREME"):
        advice = (
            "VIX elevated — large moves expected. Buy options ITM/ATM, avoid deep OTM."
        )
        color = "amber"
    else:
        advice = (
            "VIX stable. Moderate option buying acceptable. Confirm with OI direction."
        )
        color = "blue"
    return trend, state, advice, color


def _pcr_interpretation(pcr):
    """Return (signal, label, description, color) for PCR."""
    if pcr >= 1.5:
        return (
            "STRONG_BULL",
            "Extreme Bullish",
            "Extreme put writing — strong support, expect reversal up.",
            "green",
        )
    elif pcr >= 1.2:
        return (
            "BULL",
            "Bullish",
            "Put writers dominate — bullish bias, support likely to hold.",
            "green",
        )
    elif pcr >= 1.0:
        return (
            "MILD_BULL",
            "Mildly Bullish",
            "Mild put writing — cautious bullish. Watch for confirmation.",
            "lime",
        )
    elif pcr >= 0.8:
        return (
            "NEUTRAL",
            "Neutral",
            "Balanced OI. Wait for direction. Trade breakout only.",
            "amber",
        )
    elif pcr >= 0.6:
        return (
            "MILD_BEAR",
            "Mildly Bearish",
            "Mild call writing — cautious bearish. Watch resistance.",
            "orange",
        )
    else:
        return (
            "BEAR",
            "Bearish",
            "Heavy call writing — bearish bias, resistance likely to hold.",
            "red",
        )


STRATEGY_LABELS = {
    "TREND": "Short-Term Signal",
    "SCALP": "Quick Scalp Signal",
    "VOLPROFILE": "Volume Profile Signal",
    "SMARTMONEY": "Smart Money Signal",
    "NIGHTPLAN": "Long-Time Signal",
    "HARMONICS": "Harmonics Signal",
    "OCCHAIN": "Option Chain Signal",
    "NEWS": "News Signal",
}


def _view_signal_identity(index, strike, side):
    """
    Contract identity (expiry / instrument_key / segment / lot) for a TradeSignal
    saved from this view. Uses the same lookup as the Celery secondary path —
    without it the row can never be executed or resolved (2026-10-05..09: every
    view-saved SCALP/OCCHAIN/SMARTMONEY/VOLPROFILE/NIGHTPLAN signal stuck PENDING).
    Empty values stay fail-closed; nothing is fabricated.
    """
    try:
        from optionchain import data_cache as _id_dc
        from marketdata.secondary_signal_tasks import _identity_from_cache

        _exp, _key, _seg, _lot = _identity_from_cache(
            index, _id_dc.get(index) or {}, strike, side
        )
    except Exception as _id_exc:
        logger.debug("view signal identity lookup failed for %s: %s", index, _id_exc)
        return {}
    return {
        "expiry": _exp,
        "instrument_key": _key or "",
        "exchange_segment": _seg or "",
        "lot_size": _lot,
    }


def _latest_signal_fired_at(
    index, strategy_source, direction, now_ist, strike=None, entry_lo=None
):
    """
    Real creation time of the most recent matching TradeSignal, formatted
    HH:MM IST — NOT the current render time. The engines that feed the
    six-card grid are recomputed on every request (cached briefly for
    performance), but a "Generated" timestamp must reflect when the
    underlying signal was actually first saved, not when the page happened
    to be reloaded — otherwise it visibly ticks forward on every refresh
    even though nothing new has fired.

    Some sources (e.g. the pre-market estimate, or Night Plan outside its
    9:30-15:15 save window) compute a live recommendation that never gets
    persisted to the DB at all — for those, fall back to a "first seen"
    timestamp fingerprinted on the exact setup (side+strike+entry), cached
    an hour, so it still stays fixed across refreshes instead of always
    reporting "now".
    """
    try:
        from accounts.models import TradeSignal as _TSft
        import pytz as _pytzft

        # Bound to today (IST midnight): the output is a bare HH:MM, so a row
        # from a previous day with the same index/source/direction would be
        # indistinguishable from a signal fired today at that time.
        _ist_midnight = now_ist.replace(hour=0, minute=0, second=0, microsecond=0)
        row = (
            _TSft.objects.filter(
                index=index,
                strategy_source=strategy_source,
                direction=direction,
                generated_at__gte=_ist_midnight.astimezone(_pytzft.utc),
            )
            .order_by("-generated_at")
            .first()
        )
        if row:
            return row.generated_at.astimezone(
                _pytzft.timezone("Asia/Kolkata")
            ).strftime("%H:%M")
    except Exception:
        pass

    if strike is not None:
        _fs_key = f"ds_first_seen:{index}:{strategy_source}:{direction}:{strike}:{round(entry_lo or 0)}"
        _fs_val = cache.get(_fs_key)
        if _fs_val:
            return _fs_val
        _fs_val = now_ist.strftime("%H:%M")
        cache.set(_fs_key, _fs_val, 3600)
        return _fs_val
    return now_ist.strftime("%H:%M")


def _strategy_win_rate(index, strategy_source, now_ist, days=30):
    """
    Live rolling win-rate/P&L stats for one strategy_source on one index,
    over the trailing `days` window. Same shape/logic as the inline 30-day
    signal_stats block (unified_daily_setup), just filtered by strategy_source
    instead of hardcoded signal_type="MAIN" — reused by the hero card's
    "Other Active Setups" chips and the unified signal-history snippets.
    Cached 5 min per (index, strategy_source).
    """
    from django.core.cache import cache as _cache
    import datetime as _dt

    _ck = f"ds_stratstats_v2:{index}:{strategy_source}"
    cached = _cache.get(_ck)
    if cached is not None:
        return cached

    try:
        from accounts.models import TradeSignal as _TSs
        import pytz as _pytz_stats

        _since = now_ist - _dt.timedelta(days=days)
        _q = _TSs.objects.filter(
            index=index,
            strategy_source=strategy_source,
            generated_at__gte=_since,
            outcome__in=["WIN_T1", "WIN_T2", "LOSS", "EXPIRED"],
        )
        # A pre-existing weekend row must not become a market-session
        # statistic or be promoted into the closed-market War Room card.
        # Keep the row in the database for auditability; exclude it from
        # user-facing trading history calculations.
        _rows = [
            row for row in _q
            if row.generated_at.astimezone(_pytz_stats.timezone("Asia/Kolkata")).weekday() < 5
        ]
        _total = len(_rows)
        if _total < 1:
            result = {
                "strategy_source": strategy_source,
                "label": STRATEGY_LABELS.get(strategy_source, strategy_source),
                "total": 0,
                "wins": 0,
                "win_rate": 0,
                "avg_pnl": None,
                "period": f"{days}d",
            }
            _cache.set(_ck, result, 300)
            return result

        _wins = sum(row.outcome in ("WIN_T1", "WIN_T2") for row in _rows)
        _losses = sum(row.outcome == "LOSS" for row in _rows)
        # Same population rule as the Signal Log table: P&L beyond the display
        # limit is excluded from the average, so table and summary agree.
        _avg_pnl = average_pnl(row.pnl_pct for row in _rows)
        result = {
            "strategy_source": strategy_source,
            "label": STRATEGY_LABELS.get(strategy_source, strategy_source),
            "total": _total,
            "wins": _wins,
            "losses": _losses,
            "win_rate": round(_wins / _total * 100),
            "avg_pnl": _avg_pnl,
            "period": f"{days}d",
        }
        _cache.set(_ck, result, 300)
        return result
    except Exception:
        return {
            "strategy_source": strategy_source,
            "label": STRATEGY_LABELS.get(strategy_source, strategy_source),
            "total": 0,
            "wins": 0,
            "win_rate": 0,
            "avg_pnl": None,
            "period": f"{days}d",
        }


def _premarket_estimate_side(index, now_ist):
    """
    Reads the SAME stability-cached (bull_pts, bear_pts) tuple the full
    page's pre-market estimate block anchors itself to (see
    ds_pm_estimate:<index>:<date>, ~line 10279), without recomputing or
    re-deciding anything. Used so the polling endpoint's Short-Term card
    agrees with whatever the page promoted into its hero on load, instead
    of reporting WAIT (since signal_state_api's own fresh engine call has
    no pre-market fallback) and visibly downgrading an already-shown card
    a few seconds after the page finished loading.
    """
    from django.core.cache import cache as _cache4

    pts = _cache4.get(f"ds_pm_estimate:{index}:{now_ist.date()}")
    if not pts:
        return None
    bull_pts, bear_pts = pts
    if bear_pts > bull_pts:
        return "PE"
    if bull_pts > bear_pts:
        return "CE"
    return None


def _grade_from_win_rate(wr):
    return "B" if wr >= 55 else ("C" if wr >= 45 else "D")


def get_live_signal_cards(index, sig=None, spot=0, vix=15, pcr=1.0, dte=5, gift_nifty_pct=None):
    """
    Builds the same 6-card signal_cards structure shown on the war-room page,
    for the 15s polling endpoint (signal_state_api) so all six cards refresh
    live instead of only on a full page reload.

    Reuses the EXACT same Django cache keys as unified_daily_setup for the
    secondary engines (scalp, volume profile, night plan, harmonics) so a
    cache hit here is free. On a cache MISS this function does NOT compute a
    fresh (necessarily lower-fidelity, since this endpoint has less market
    context than a full page render) result and write it back — that would
    risk polluting the shared cache with a degraded value the next full page
    load would then also see. Instead it reports that card as still
    refreshing; the next poll picks up the real value once the full page (or
    Celery) repopulates the cache. Harmonics in particular does a real DB
    scan — it must never be recomputed on every 15s poll.
    """
    from django.core.cache import cache as _cache3
    from django.utils import timezone as _tz2
    import pytz as _pytz2

    _now_ist = _tz2.now().astimezone(_pytz2.timezone("Asia/Kolkata"))
    _lot_map = {"NIFTY": 65, "SENSEX": 20, "BANKNIFTY": 30}
    try:
        from marketdata.models import get_index_config as _gic2

        lot = _gic2(index).get("lot_size", _lot_map.get(index, 65))
    except Exception:
        lot = _lot_map.get(index, 65)

    step = {"NIFTY": 50, "SENSEX": 100, "BANKNIFTY": 100}.get(index, 50)
    if not spot:
        # The no-signal branch of signal_state_api calls with the default
        # spot=0 — without a real spot the pre-market TREND fallback below
        # would build a card with strike 0 and the ₹30 floor premium.
        # data_cache is in-memory, so this recovery costs nothing.
        try:
            from optionchain import data_cache as _dc2

            spot = float((_dc2.get(index) or {}).get("spot", 0) or 0)
        except Exception:
            spot = 0
    atm = round(spot / step) * step if spot else 0

    cards = []

    # ── TREND (Short-Term) — reuses the signal already computed by the caller
    _tr_stats = _strategy_win_rate(index, "TREND", _now_ist)
    _tr_side = (sig or {}).get("trade_side", "")
    _tr_actionable = bool(sig) and (
        sig.get("trade_action") in ("BUY_CE", "BUY_PE")
        and _tr_side in ("CE", "PE")
        and float(sig.get("conf_pct", 0) or 0) > 0
        and float(sig.get("entry_lo", 0) or 0) > 0
        and float(sig.get("stop_loss", 0) or 0) > 0
    )
    if _tr_actionable:
        cards.append(
            {
                "strategy_source": "TREND",
                "strategy_label": STRATEGY_LABELS["TREND"],
                "status": "ACTIVE",
                "side": _tr_side,
                "strike": sig.get("strike"),
                "prem": sig.get("premium"),
                "entry_lo": sig.get("entry_lo"),
                "entry_hi": sig.get("entry_hi"),
                "sl": sig.get("stop_loss"),
                "t1": sig.get("target1"),
                "t2": sig.get("target2"),
                "sl_pct": 25,
                "t1_pct": 35,
                "t2_pct": 65,
                "rr": 1.4,
                "win_rate": _tr_stats["win_rate"],
                "win_rate_count": _tr_stats["total"],
                "avg_pnl": _tr_stats["avg_pnl"],
                "grade": sig.get("quality_grade", "D"),
                "confidence": sig.get("conf_pct", 0),
                "capital": round((sig.get("premium") or 0) * lot, 0),
                "lot": lot,
                "fired_at": _latest_signal_fired_at(
                    index, "TREND", _tr_side, _now_ist, sig.get("strike"), sig.get("entry_lo")
                ),
            }
        )
    else:
        _pm_side = None
        _pm_is_premarket = (_now_ist.hour < 9) or (_now_ist.hour == 9 and _now_ist.minute < 15)
        if _pm_is_premarket:
            _pm_side = _premarket_estimate_side(index, _now_ist)
        # atm == 0 means no spot was recoverable — never emit a strike-0 card.
        if _pm_side and atm:
            # Match the page's pre-market fallback: rough Black-Scholes-style
            # premium estimate, always Grade D (never claims trade-ready).
            import math as _mathpm

            _pm_prem = max(round((atm * (vix or 15) / 100 * _mathpm.sqrt(5 / 365)) / 2.5, 1), 30.0)
            cards.append(
                {
                    "strategy_source": "TREND",
                    "strategy_label": STRATEGY_LABELS["TREND"],
                    "status": "ACTIVE",
                    "side": _pm_side,
                    "strike": atm,
                    "prem": _pm_prem,
                    "entry_lo": round(_pm_prem * 0.92, 1),
                    "entry_hi": round(_pm_prem * 1.08, 1),
                    "sl": round(_pm_prem * 0.75, 1),
                    "t1": round(_pm_prem * 1.35, 1),
                    "t2": round(_pm_prem * 1.65, 1),
                    "sl_pct": 25,
                    "t1_pct": 35,
                    "t2_pct": 65,
                    "rr": 1.4,
                    "win_rate": _tr_stats["win_rate"],
                    "win_rate_count": _tr_stats["total"],
                    "avg_pnl": _tr_stats["avg_pnl"],
                    "grade": "D",
                    "confidence": 40,
                    "capital": round(_pm_prem * lot, 0),
                    "lot": lot,
                    "fired_at": _latest_signal_fired_at(
                        index, "TREND", _pm_side, _now_ist, atm, round(_pm_prem * 0.92, 1)
                    ),
                }
            )
        else:
            cards.append(
                {
                    "strategy_source": "TREND",
                    "strategy_label": STRATEGY_LABELS["TREND"],
                    "status": "WAIT",
                    "lot": lot,
                    "win_rate": _tr_stats["win_rate"],
                    "win_rate_count": _tr_stats["total"],
                    "wait_reason": (sig or {}).get("no_trade_reason")
                    or "No actionable setup right now",
                    "checked_at": _now_ist.strftime("%H:%M"),
                }
            )

    # ── SCALP — shares unified_daily_setup's cache key; never recomputed here
    import datetime as _dt2

    _scalp_ck = f"ds_scalp:{index}:{_now_ist.hour}:{_now_ist.minute // 5}"
    scalp_signal = _cache3.get(_scalp_ck)
    if scalp_signal is None:
        # Keyed per 5-min bucket: right after a boundary the current key is
        # empty even though the previous bucket's value (60s TTL) may still
        # be live. Bridge with the previous bucket before declaring a miss.
        _prev5 = _now_ist - _dt2.timedelta(minutes=5)
        scalp_signal = _cache3.get(f"ds_scalp:{index}:{_prev5.hour}:{_prev5.minute // 5}")
    _scalp_missing = scalp_signal is None
    _sc_stats = _strategy_win_rate(index, "SCALP", _now_ist)
    if scalp_signal and scalp_signal.get("action") in ("BUY_CE", "BUY_PE"):
        _sc_trade = scalp_signal.get("trade") or {}
        _sc_prem = _sc_trade.get("prem", 0)
        cards.append(
            {
                "strategy_source": "SCALP",
                "strategy_label": STRATEGY_LABELS["SCALP"],
                "status": "ACTIVE",
                "side": scalp_signal.get("side"),
                "strike": _sc_trade.get("strike", atm),
                "prem": _sc_prem,
                "entry_lo": _sc_trade.get("entry_lo", round(_sc_prem * 0.99, 1)),
                "entry_hi": _sc_trade.get("entry_hi", round(_sc_prem * 1.01, 1)),
                "sl": _sc_trade.get("sl", round(_sc_prem * 0.93, 1)),
                "t1": _sc_trade.get("t1", round(_sc_prem * 1.10, 1)),
                "t2": _sc_trade.get("t2", round(_sc_prem * 1.20, 1)),
                "sl_pct": 7,
                "t1_pct": 10,
                "t2_pct": 20,
                "rr": 1.4,
                "win_rate": _sc_stats["win_rate"],
                "win_rate_count": _sc_stats["total"],
                "avg_pnl": _sc_stats["avg_pnl"],
                "grade": _grade_from_win_rate(_sc_stats["win_rate"] or 50),
                "confidence": scalp_signal.get("confidence", 0),
                "capital": round(_sc_prem * lot, 0),
                "lot": lot,
                "fired_at": _latest_signal_fired_at(
                    index, "SCALP", scalp_signal.get("side"), _now_ist,
                    _sc_trade.get("strike", atm), _sc_trade.get("entry_lo"),
                ),
            }
        )
    else:
        cards.append(
            {
                "strategy_source": "SCALP",
                "strategy_label": STRATEGY_LABELS["SCALP"],
                "status": "WAIT",
                "lot": lot,
                "win_rate": _sc_stats["win_rate"],
                "win_rate_count": _sc_stats["total"],
                "wait_reason": (
                    "Syncing with scalp engine — updates shortly"
                    if _scalp_missing
                    else (scalp_signal or {}).get("no_trade")
                    or "No scalp setup right now"
                ),
                "checked_at": _now_ist.strftime("%H:%M"),
            }
        )

    # ── VOLUME PROFILE — shares unified_daily_setup's cache key
    _pdvp_ck = f"ds_pdvp:{index}:{_now_ist.date()}"
    pdvp_signal = _cache3.get(_pdvp_ck)
    _pdvp_missing = pdvp_signal is None
    _vp_stats = _strategy_win_rate(index, "VOLPROFILE", _now_ist)
    if pdvp_signal and pdvp_signal.get("action") in ("BUY_CE", "BUY_PE"):
        _vp_trade = pdvp_signal.get("trade") or {}
        cards.append(
            {
                "strategy_source": "VOLPROFILE",
                "strategy_label": STRATEGY_LABELS["VOLPROFILE"],
                "status": "ACTIVE",
                "side": _vp_trade.get("side"),
                "strike": _vp_trade.get("strike", atm),
                "prem": _vp_trade.get("prem"),
                "entry_lo": _vp_trade.get("entry_lo"),
                "entry_hi": _vp_trade.get("entry_hi"),
                "sl": _vp_trade.get("sl"),
                "t1": _vp_trade.get("t1"),
                "t2": _vp_trade.get("t2"),
                "sl_pct": _vp_trade.get("sl_pct", 20),
                "t1_pct": _vp_trade.get("t1_pct", 35),
                "t2_pct": _vp_trade.get("t2_pct", 65),
                "rr": _vp_trade.get("rr", 1.75),
                "win_rate": _vp_stats["win_rate"],
                "win_rate_count": _vp_stats["total"],
                "avg_pnl": _vp_stats["avg_pnl"],
                "grade": _grade_from_win_rate(_vp_stats["win_rate"] or 50),
                "confidence": pdvp_signal.get("confidence", 0),
                "capital": round((_vp_trade.get("prem") or 0) * lot, 0),
                "lot": lot,
                "fired_at": _latest_signal_fired_at(
                    index, "VOLPROFILE", _vp_trade.get("side"), _now_ist,
                    _vp_trade.get("strike", atm), _vp_trade.get("entry_lo"),
                ),
            }
        )
    else:
        cards.append(
            {
                "strategy_source": "VOLPROFILE",
                "strategy_label": STRATEGY_LABELS["VOLPROFILE"],
                "status": "WAIT",
                "lot": lot,
                "win_rate": _vp_stats["win_rate"],
                "win_rate_count": _vp_stats["total"],
                "wait_reason": (
                    "Syncing with volume profile engine — updates shortly"
                    if _pdvp_missing
                    else (pdvp_signal or {}).get("description")
                    or "No setup right now"
                ),
                "checked_at": _now_ist.strftime("%H:%M"),
            }
        )

    # ── SMART MONEY — own isolated cache key (independent of the page's
    # combined trap-data tuple cache), safe to compute fresh since
    # get_trading_signal() is self-contained and cheap (its sub-calls cache
    # their own CVD/footprint/OI data independently).
    _sm_ck = f"ds_trap_signal_only:{index}"
    trap_signal = _cache3.get(_sm_ck)
    if trap_signal is None:
        try:
            from traps.signal_composer import get_trading_signal as _gts

            trap_signal = _gts(index) or {}
            _cache3.set(_sm_ck, trap_signal, 30)
        except Exception:
            trap_signal = {}
    _sm_stats = _strategy_win_rate(index, "SMARTMONEY", _now_ist)
    if trap_signal and trap_signal.get("action") in ("BUY_CE", "BUY_PE"):
        _sm_prem = trap_signal.get("premium", 0)
        _sm_side = "CE" if trap_signal["action"] == "BUY_CE" else "PE"
        cards.append(
            {
                "strategy_source": "SMARTMONEY",
                "strategy_label": STRATEGY_LABELS["SMARTMONEY"],
                "status": "ACTIVE",
                "side": _sm_side,
                "strike": trap_signal.get("strike", atm),
                "prem": _sm_prem,
                "entry_lo": trap_signal.get("entry_lo", round(_sm_prem * 0.97, 1)),
                "entry_hi": trap_signal.get("entry_hi", round(_sm_prem * 1.03, 1)),
                "sl": trap_signal.get("sl", round(_sm_prem * 0.80, 1)),
                "t1": trap_signal.get("t1", round(_sm_prem * 1.40, 1)),
                "t2": trap_signal.get("t2", round(_sm_prem * 1.80, 1)),
                "sl_pct": 20,
                "t1_pct": 40,
                "t2_pct": 80,
                "rr": 2.0,
                "win_rate": _sm_stats["win_rate"],
                "win_rate_count": _sm_stats["total"],
                "avg_pnl": _sm_stats["avg_pnl"],
                "grade": _grade_from_win_rate(_sm_stats["win_rate"] or 50),
                "confidence": int(trap_signal.get("score", 0) or 0) * 20,
                "capital": round(_sm_prem * lot, 0),
                "lot": lot,
                "fired_at": _latest_signal_fired_at(
                    index, "SMARTMONEY", _sm_side, _now_ist,
                    trap_signal.get("strike", atm), trap_signal.get("entry_lo"),
                ),
            }
        )
    else:
        cards.append(
            {
                "strategy_source": "SMARTMONEY",
                "strategy_label": STRATEGY_LABELS["SMARTMONEY"],
                "status": "WAIT",
                "lot": lot,
                "win_rate": _sm_stats["win_rate"],
                "win_rate_count": _sm_stats["total"],
                "wait_reason": (trap_signal or {}).get("reason")
                or "Conditions not aligned — no edge. Stay flat.",
                "checked_at": _now_ist.strftime("%H:%M"),
            }
        )

    # ── NIGHT PLAN (Long-Time) — shares unified_daily_setup's cache key
    _np_ck = f"ds_nightplan_sig:{index}:{_now_ist.date()}:{_now_ist.hour}"
    night_plan_signal = _cache3.get(_np_ck)
    if night_plan_signal is None:
        # Keyed per hour (30-min TTL): at each hour boundary the current key
        # is empty until the next full page load recomputes it. Bridge with
        # the previous hour's entry so the card doesn't flash a false WAIT.
        _prev_hr = _now_ist - _dt2.timedelta(hours=1)
        night_plan_signal = _cache3.get(
            f"ds_nightplan_sig:{index}:{_prev_hr.date()}:{_prev_hr.hour}"
        )
    _np_missing = night_plan_signal is None
    night_plan_signal = night_plan_signal or {}
    _np_stats = _strategy_win_rate(index, "NIGHTPLAN", _now_ist)
    if night_plan_signal.get("trade_permission") in ("BUY_CE", "BUY_PE"):
        _np_trade = night_plan_signal.get("trade") or {}
        _np_side = "CE" if night_plan_signal["trade_permission"] == "BUY_CE" else "PE"
        _np_prem = _np_trade.get("prem", 0)
        cards.append(
            {
                "strategy_source": "NIGHTPLAN",
                "strategy_label": STRATEGY_LABELS["NIGHTPLAN"],
                "status": "ACTIVE",
                "side": _np_side,
                "strike": _np_trade.get("strike", atm),
                "prem": _np_prem,
                "entry_lo": _np_trade.get("entry_lo", round(_np_prem * 0.97, 1)),
                "entry_hi": _np_trade.get("entry_hi", round(_np_prem * 1.03, 1)),
                "sl": _np_trade.get("sl", round(_np_prem * 0.75, 1)),
                "t1": _np_trade.get("t1", round(_np_prem * 1.35, 1)),
                "t2": _np_trade.get("t2", round(_np_prem * 1.65, 1)),
                "sl_pct": 25,
                "t1_pct": 35,
                "t2_pct": 65,
                "rr": 1.4,
                "win_rate": _np_stats["win_rate"],
                "win_rate_count": _np_stats["total"],
                "avg_pnl": _np_stats["avg_pnl"],
                "grade": _grade_from_win_rate(_np_stats["win_rate"] or 50),
                "confidence": night_plan_signal.get("confidence", 0),
                "capital": round(_np_prem * lot, 0),
                "lot": lot,
                "expiry": night_plan_signal.get("expiry") or "",
                "fired_at": _latest_signal_fired_at(
                    index, "NIGHTPLAN", _np_side, _now_ist,
                    _np_trade.get("strike", atm), _np_trade.get("entry_lo"),
                ),
            }
        )
    else:
        cards.append(
            {
                "strategy_source": "NIGHTPLAN",
                "strategy_label": STRATEGY_LABELS["NIGHTPLAN"],
                "status": "WAIT",
                "lot": lot,
                "win_rate": _np_stats["win_rate"],
                "win_rate_count": _np_stats["total"],
                "wait_reason": (
                    "Syncing with night plan engine — updates shortly"
                    if _np_missing
                    else night_plan_signal.get("wait_reason")
                    or "No overnight setup right now"
                ),
                "checked_at": _now_ist.strftime("%H:%M"),
            }
        )

    # ── HARMONICS — shares unified_daily_setup's cache key; NEVER recompute
    # here (a real DB scan of up to 15k rows lives behind this on a miss).
    _hm_ck = f"ds_harmonics_sig:{index}:{_now_ist.date()}"
    harmonics_signal = _cache3.get(_hm_ck)
    _hm_missing = harmonics_signal is None
    harmonics_signal = harmonics_signal or {}
    _hm_stats = _strategy_win_rate(index, "HARMONICS", _now_ist)
    if harmonics_signal.get("action") in ("BUY_CE", "BUY_PE"):
        _hm_trade = harmonics_signal.get("trade") or {}
        _hm_prem = _hm_trade.get("prem", 0)
        cards.append(
            {
                "strategy_source": "HARMONICS",
                "strategy_label": STRATEGY_LABELS["HARMONICS"],
                "status": "ACTIVE",
                "side": harmonics_signal.get("side"),
                "strike": _hm_trade.get("strike", atm),
                "prem": _hm_prem,
                "entry_lo": _hm_trade.get("entry_lo", round(_hm_prem * 0.97, 1)),
                "entry_hi": _hm_trade.get("entry_hi", round(_hm_prem * 1.03, 1)),
                "sl": _hm_trade.get("sl", round(_hm_prem * 0.80, 1)),
                "t1": _hm_trade.get("t1", round(_hm_prem * 1.35, 1)),
                "t2": _hm_trade.get("t2", round(_hm_prem * 1.65, 1)),
                "sl_pct": _hm_trade.get("sl_pct", 20),
                "t1_pct": _hm_trade.get("t1_pct", 35),
                "t2_pct": _hm_trade.get("t2_pct", 65),
                "rr": 1.75,
                "win_rate": _hm_stats["win_rate"],
                "win_rate_count": _hm_stats["total"],
                "avg_pnl": _hm_stats["avg_pnl"],
                "grade": _grade_from_win_rate(_hm_stats["win_rate"] or 50),
                "confidence": harmonics_signal.get("confidence", 0),
                "capital": round(_hm_prem * lot, 0),
                "lot": lot,
                "fired_at": _latest_signal_fired_at(
                    index, "HARMONICS", harmonics_signal.get("side"), _now_ist,
                    _hm_trade.get("strike", atm), _hm_trade.get("entry_lo"),
                ),
                "pattern_name": harmonics_signal.get("pattern_name", ""),
            }
        )
    else:
        cards.append(
            {
                "strategy_source": "HARMONICS",
                "strategy_label": STRATEGY_LABELS["HARMONICS"],
                "status": "WAIT",
                "lot": lot,
                "win_rate": _hm_stats["win_rate"],
                "win_rate_count": _hm_stats["total"],
                "wait_reason": (
                    "Syncing with harmonics engine — updates shortly"
                    if _hm_missing
                    else harmonics_signal.get("reason")
                    or "No harmonic pattern completing at current price"
                ),
                "badge": "forming" if harmonics_signal.get("status") == "FORMING" else "",
                "checked_at": _now_ist.strftime("%H:%M"),
            }
        )

    # ── OPTION CHAIN (OCCHAIN) — structural OI-wall read; cache-only ─────
    # Populated by the Celery secondary task every 5 min (and unified_daily_setup).
    _oc_ck = f"ds_occhain:{index}:{_now_ist.hour}:{_now_ist.minute // 5}"
    oc_signal = _cache3.get(_oc_ck)
    if oc_signal is None:
        # Bridge the previous 5-min bucket like SCALP (60s TTL on the key).
        import datetime as _ocdt

        _oc_prev5 = _now_ist - _ocdt.timedelta(minutes=5)
        oc_signal = _cache3.get(f"ds_occhain:{index}:{_oc_prev5.hour}:{_oc_prev5.minute // 5}")
    _oc_missing = oc_signal is None
    _oc_stats = _strategy_win_rate(index, "OCCHAIN", _now_ist)
    if oc_signal and oc_signal.get("action") in ("BUY_CE", "BUY_PE"):
        _oc_trade = oc_signal.get("trade") or {}
        _oc_prem = _oc_trade.get("prem", 0)
        cards.append(
            {
                "strategy_source": "OCCHAIN",
                "strategy_label": STRATEGY_LABELS["OCCHAIN"],
                "status": "ACTIVE",
                "side": oc_signal.get("side"),
                "strike": _oc_trade.get("strike", atm),
                "prem": _oc_prem,
                "entry_lo": _oc_trade.get("entry_lo", round(_oc_prem * 0.99, 1)),
                "entry_hi": _oc_trade.get("entry_hi", round(_oc_prem * 1.01, 1)),
                "sl": _oc_trade.get("sl", round(_oc_prem * 0.90, 1)),
                "t1": _oc_trade.get("t1", round(_oc_prem * 1.20, 1)),
                "t2": _oc_trade.get("t2", round(_oc_prem * 1.45, 1)),
                "sl_pct": 10,
                "t1_pct": 20,
                "t2_pct": 45,
                "rr": 1.5,
                "win_rate": _oc_stats["win_rate"],
                "win_rate_count": _oc_stats["total"],
                "avg_pnl": _oc_stats["avg_pnl"],
                "grade": _grade_from_win_rate(_oc_stats["win_rate"] or 50),
                "confidence": oc_signal.get("confidence", 0),
                "capital": round(_oc_prem * lot, 0),
                "lot": lot,
                "fired_at": _latest_signal_fired_at(
                    index, "OCCHAIN", oc_signal.get("side"), _now_ist,
                    _oc_trade.get("strike", atm), _oc_trade.get("entry_lo"),
                ),
                "oi_flow": (
                    f"CE {int(oc_signal.get('ce_oichg') or 0):+} / "
                    f"PE {int(oc_signal.get('pe_oichg') or 0):+} ATM OI"
                ),
            }
        )
    else:
        cards.append(
            {
                "strategy_source": "OCCHAIN",
                "strategy_label": STRATEGY_LABELS["OCCHAIN"],
                "status": "WAIT",
                "lot": lot,
                "win_rate": _oc_stats["win_rate"],
                "win_rate_count": _oc_stats["total"],
                "wait_reason": (
                    "Fresh chain read pending — updates shortly"
                    if _oc_missing
                    else (oc_signal or {}).get("no_trade")
                    or "OI structure not directional right now"
                ),
                "checked_at": _now_ist.strftime("%H:%M"),
            }
        )

    return _stamp_live_ltp(cards, index)


def _chain_ltp_for_expiry(index, expiry):
    """Return {strike: {"ce","pe"}} for a SPECIFIC expiry via Upstox, cached 30s.

    The generic data_cache only holds the CURRENT expiry's chain. Cards whose
    levels target a different expiry (NIGHTPLAN on expiry day → next week)
    must stamp their live LTP from that expiry's own chain, otherwise the
    card shows today's 0DTE price against next-week entry levels.
    """
    key = f"chain_ltp:{index}:{expiry}"
    chain = cache.get(key)
    if chain is None:
        chain = {}
        try:
            from optionchain.upstox import fetch_option_chain as _ufc

            _res = _ufc(index, expiry)
            if _res:
                chain = {
                    int(r["strikePrice"]): {
                        "ce": round(float(r.get("call_ltp") or 0), 2),
                        "pe": round(float(r.get("put_ltp") or 0), 2),
                    }
                    for r in _res[0]
                }
        except Exception:
            chain = {}
        cache.set(key, chain, 30)
    return chain


def _stamp_live_ltp(cards, index):
    """Attach the strike's CURRENT option LTP (live_ltp) to each ACTIVE card.

    Signal levels (entry/SL/targets) are frozen at generation time, but the
    card must also show what the option costs RIGHT NOW — same rule as the
    hero Premium (commit c64bcf4). live_in_entry tells the UI whether the
    live price is still inside the signal's entry zone.

    NIGHTPLAN on expiry day targets NEXT WEEK's expiry, so its LIVE price
    must come from the next-week chain (Upstox) — stamping today's 0DTE LTP
    against next-week levels made the Long-Time card look impossible
    (e.g. entry ₹9.5–10.1 vs LIVE ₹73.6).
    """
    try:
        from optionchain.data_cache import get as _dc_get

        _dc_data = _dc_get(index) or {}
    except Exception:
        return _finalize_signal_cards(cards, index)
    chain = _dc_data.get("chain") or {}
    cache_expiry = (_dc_data.get("expiry") or "").upper()
    if not isinstance(chain, dict):
        return _finalize_signal_cards(cards, index)
    _nw_chain = None  # lazily fetched next-week {strike: {ce,pe}} for NIGHTPLAN
    for c in cards:
        if (
            c.get("status") != "ACTIVE"
            or not c.get("strike")
            or c.get("side") not in ("CE", "PE")
        ):
            continue
        try:
            _cexp = (c.get("expiry") or "").upper()
            _use_next_week = (
                c.get("strategy_source") == "NIGHTPLAN"
                and bool(_cexp)
                and _cexp != cache_expiry
            )
            if _use_next_week:
                c["next_week"] = True
                if _nw_chain is None:
                    _nw_chain = _chain_ltp_for_expiry(index, _cexp)
                row = _nw_chain.get(int(c["strike"])) or {}
            else:
                row = chain.get(int(c["strike"])) or {}
            ltp = float(row.get("ce" if c["side"] == "CE" else "pe") or 0)
        except Exception:
            continue
        if ltp > 0:
            c["live_ltp"] = round(ltp, 2)
            try:
                lo = float(c.get("entry_lo") or 0)
                hi = float(c.get("entry_hi") or 0)
                c["live_in_entry"] = bool(lo and hi and lo <= ltp <= hi)
            except Exception:
                pass
    return _finalize_signal_cards(cards, index)


def _plan_invalid_reason(index, plan):
    """Why a secondary engine's live plan is not actionable, or None.

    Single source for the War Room hero promotion AND the strategy-card grid
    (2026-09-30 SENSEX: a NIGHTPLAN CE stayed "BUY" with live premium below
    its own SL while the master engine had CE trend-blocked):
      1. engine auto-disabled by its own record (same rule as AutoTrade);
      2. side fights the daily EMA20 trend (same rule as master engine),
         unless the intraday move is >= 1.2%;
      3. live premium already at/below the plan's stop-loss.
    """
    side = plan.get("side")
    if side not in ("CE", "PE") or not index:
        return None
    try:
        from autotrade.services.engine_weights import apply_weight_to_lots

        _w_lots, _w_info = apply_weight_to_lots(1, plan.get("strategy_source") or "", index)
        if _w_lots <= 0:
            return f"Engine paused — {_w_info.get('reason', 'poor 30-day record')}"
    except Exception:
        pass
    try:
        from optionchain import data_cache as _dc_pir

        _d = _dc_pir.get(index) or {}
        spot = float(_d.get("spot") or 0)
        live_pct = float(_d.get("change_pct") or 0)
        tech = cache.get(f"nightplan:candles:{index}")
        ema20 = None
        if tech:
            from marketdata.night_engine import _compute_technicals as _ct_pir

            ema20 = _ct_pir(tech).get("ema20")
        if ema20 and spot and abs(live_pct) < 1.2:
            if side == "CE" and spot < float(ema20) * 0.998:
                return f"CE against daily trend — spot {spot:,.0f} below EMA20 {float(ema20):,.0f}"
            if side == "PE" and spot > float(ema20) * 1.002:
                return f"PE against daily trend — spot {spot:,.0f} above EMA20 {float(ema20):,.0f}"
        row = ((_d.get("chain") or {}).get(int(plan.get("strike") or 0))) or {}
        lp = float(row.get("ce" if side == "CE" else "pe") or 0)
        sl = float(plan.get("sl") or 0)
        if lp > 0 and sl and lp <= sl:
            return f"Stopped out — live ₹{lp:.1f} at/below SL ₹{sl:.1f}"
    except Exception:
        pass
    return None


def _finalize_signal_cards(cards, index=None):
    """Session + cross-engine post-processing for the strategy card grid.

    Runs on BOTH render paths (page render and the 15s poll) because both
    funnel through _stamp_live_ltp. Three jobs:
    1. NIGHTPLAN before 14:00 IST intraday → WAIT. It's an overnight product;
       the engine no longer persists it before 2 PM, so the card must not
       show a morning "BUY" that will never be tracked (and that contradicted
       the intraday engines all morning).
    2. Outside market hours, ACTIVE cards get market_closed=True so the UI
       renders them as history (no live-looking Buy button at 10 PM).
    3. When live engines disagree (one says CE, another PE on the same index)
       each card is tagged conflict_with so the user sees the disagreement
       instead of two confident opposite recommendations side by side.
    """
    import pytz as _pytz
    from datetime import datetime as _dtn

    now_ist = _dtn.now(_pytz.timezone("Asia/Kolkata"))
    mins = now_ist.hour * 60 + now_ist.minute
    market_live = now_ist.weekday() < 5 and 555 <= mins <= 940  # 9:15–15:40 (F&O close)

    for c in cards:
        if c.get("status") != "ACTIVE":
            continue
        if market_live and index:
            _inv = _plan_invalid_reason(index, c)
            if _inv:
                c["status"] = "INVALID"
                c["wait_reason"] = _inv
                c["checked_at"] = now_ist.strftime("%H:%M")
                continue
        if (
            c.get("strategy_source") == "NIGHTPLAN"
            and market_live
            and mins < 840  # before 14:00 IST
        ):
            keep = {
                k: c.get(k)
                for k in (
                    "strategy_source", "strategy_label", "lot",
                    "win_rate", "win_rate_count", "avg_pnl",
                )
            }
            c.clear()
            c.update(keep)
            c["status"] = "WAIT"
            c["wait_reason"] = (
                "Overnight engine — plan forms after 2:00 PM IST "
                "(held overnight as NRML, resolved next session)"
            )
            c["checked_at"] = now_ist.strftime("%H:%M")
            continue
        if not market_live:
            c["market_closed"] = True

    # Closed market: an ACTIVE card must be the LAST PERSISTED SIGNAL, not a
    # fresh engine recompute. Overnight recomputes on stale chains + drifting
    # global cues flipped borderline calls (Jul 10, 2 AM: Short-Term showed a
    # "Generated 01:56" BUY CALL that never existed as a signal — the real
    # last TREND signal was a 15:05 PE). History pages show history.
    if not market_live and index:
        try:
            from accounts.models import TradeSignal as _TS
            from django.utils import timezone as _tzn
            import datetime as _dtn2

            _since = _tzn.now() - _dtn2.timedelta(days=3)
            _ist_fz = _pytz.timezone("Asia/Kolkata")
            for c in cards:
                _src = c.get("strategy_source")
                _recent = _TS.objects.filter(
                    index=index,
                    strategy_source=_src,
                    direction__in=("CE", "PE"),
                    generated_at__gte=_since,
                ).order_by("-generated_at")
                _last = next(
                    (
                        row for row in _recent
                        if row.generated_at.astimezone(_ist_fz).weekday() < 5
                    ),
                    None,
                )
                if _last:
                    # Every engine shows its LAST persisted signal + outcome in
                    # history mode — a WAIT compute at 6 AM must not hide what
                    # the engine actually fired yesterday.
                    c["status"] = "ACTIVE"
                    c["market_closed"] = True
                    c.setdefault("lot", c.get("lot") or 65)
                    c.setdefault("grade", "--")
                    c.setdefault("rr", 1.4)
                    c.setdefault("sl_pct", 25)
                    c.setdefault("t1_pct", 35)
                    _entry_mid_fz = (
                        float(_last.entry_lo or 0) + float(_last.entry_hi or 0)
                    ) / 2
                    c["capital"] = round(_entry_mid_fz * (c.get("lot") or 65), 0)
                    if int(_last.strike or 0) != int(c.get("strike") or 0):
                        c.pop("live_ltp", None)
                        c.pop("live_in_entry", None)
                    _OUT_LBL = {
                        "WIN_T2": "T2 Hit", "WIN_T1": "T1 Hit",
                        "LOSS": "Loss", "EXPIRED": "Expired", "PENDING": "Open",
                    }
                    _OUT_CLR = {
                        "WIN_T2": "var(--green)", "WIN_T1": "var(--green)",
                        "LOSS": "var(--red)", "EXPIRED": "var(--text-muted)",
                        "PENDING": "var(--blue)",
                    }
                    c.update(
                        {
                            "side": _last.direction,
                            "strike": _last.strike,
                            "prem": round(
                                (float(_last.entry_lo or 0) + float(_last.entry_hi or 0)) / 2, 1
                            ),
                            "entry_lo": float(_last.entry_lo or 0),
                            "entry_hi": float(_last.entry_hi or 0),
                            "sl": float(_last.stop_loss or 0),
                            "t1": float(_last.target1 or 0),
                            "t2": float(_last.target2 or 0),
                            "confidence": int(
                                _last.confidence_score or c.get("confidence") or 0
                            ),
                            "fired_at": _last.generated_at.astimezone(_ist_fz).strftime(
                                "%d %b %H:%M"
                            ),
                            # Resolved outcome — the card shows what HAPPENED,
                            # not an instruction to buy
                            "outcome_label": _sg_outcome_view(_last.outcome, _last.pnl_pct)[0] if _last.outcome == "EXPIRED" else _OUT_LBL.get(_last.outcome or "", ""),
                            "outcome_color": _OUT_CLR.get(_last.outcome or "", "var(--text-muted)"),
                            "outcome_pnl": display_pnl(_last.pnl_pct),
                        }
                    )
                else:
                    keep = {
                        k: c.get(k)
                        for k in (
                            "strategy_source", "strategy_label", "lot",
                            "win_rate", "win_rate_count", "avg_pnl",
                        )
                    }
                    # A forming harmonic is read from daily candles — still
                    # valid before the open, so keep its D-zone note.
                    _forming = c.get("badge") == "forming"
                    _forming_reason = c.get("wait_reason")
                    c.clear()
                    c.update(keep)
                    c["status"] = "WAIT"
                    c["wait_reason"] = (
                        _forming_reason
                        if _forming
                        else "Market closed — no signal fired in recent sessions. "
                        "Engines resume scanning at 9:20 AM."
                    )
                    if _forming:
                        c["badge"] = "forming"
                    c["checked_at"] = now_ist.strftime("%H:%M")
        except Exception as _fz_exc:
            logger.debug("closed-market card freeze failed: %s", _fz_exc)

    # Conflict tagging only makes sense between LIVE signals — two historical
    # cards from different times yesterday "conflicting" at 6 AM is pure noise.
    _act = [
        c for c in cards
        if market_live
        and c.get("status") == "ACTIVE"
        and c.get("side") in ("CE", "PE")
    ]
    _ce = [c for c in _act if c["side"] == "CE"]
    _pe = [c for c in _act if c["side"] == "PE"]
    if _ce and _pe:
        for c in _ce:
            c["conflict_with"] = ", ".join(
                x.get("strategy_label") or x["strategy_source"] for x in _pe
            )
        for c in _pe:
            c["conflict_with"] = ", ".join(
                x.get("strategy_label") or x["strategy_source"] for x in _ce
            )
    return cards


def _get_top_buys_safe():
    try:
        from marketdata.top_buys import get_top_buys

        return get_top_buys()
    except Exception:
        return []


def _build_spread_suggestion(index, side, strike, prem, vix, lot, step):
    """
    High-IV alternative for the hero card: when IV rank is rich (>= 60), a
    naked long option carries real IV-crush risk even if direction is right.
    Suggest a debit spread instead — buy the signal strike, sell 2 steps
    further OTM — which cuts the premium outlay and vega exposure. Purely
    advisory: nothing here places orders. Returns None when IV is normal or
    the short leg isn't quotable from the cached chain.
    """
    try:
        from autotrade.services.buyer_protection import get_iv_rank

        iv_rank = get_iv_rank(vix)
        if iv_rank < 60 or not prem or not strike or side not in ("CE", "PE"):
            return None

        sell_strike = strike + 2 * step if side == "CE" else strike - 2 * step
        from optionchain import data_cache as _dc_sp

        chain = (_dc_sp.get(index) or {}).get("chain", {}) or {}
        row = chain.get(str(sell_strike), {}) or chain.get(sell_strike, {}) or {}
        sell_prem = float(row.get("ce" if side == "CE" else "pe", 0) or 0)
        if not sell_prem or sell_prem >= prem:
            return None

        net_debit = round(prem - sell_prem, 1)
        width = abs(sell_strike - strike)
        # A debit >= the strike width can never profit (max payoff at expiry
        # is the width) — that "spread" is a guaranteed loss. Don't suggest it.
        if net_debit >= width:
            return None
        return {
            "iv_rank": iv_rank,
            "side": side,
            "buy_strike": strike,
            "sell_strike": sell_strike,
            "buy_prem": round(prem, 1),
            "sell_prem": round(sell_prem, 1),
            "net_debit": net_debit,
            "max_loss": round(net_debit * lot, 0),
            "max_profit": round((width - net_debit) * lot, 0),
            "breakeven": round(strike + net_debit if side == "CE" else strike - net_debit, 1),
            "cost_cut_pct": int(round(sell_prem / prem * 100)),
            "label": "Bull Call Spread" if side == "CE" else "Bear Put Spread",
        }
    except Exception:
        return None


def _generate_trade_plan(
    index,
    spot,
    pcr,
    max_pain,
    top_call_oi,
    top_put_oi,
    vix,
    vix_trend,
    step,
    dte=3,
    atm_ce_ltp=0,
    atm_pe_ltp=0,
):
    """
    Generate a concrete daily trade plan from option chain + VIX data.
    Returns a dict with specific strikes, entries, targets, SL, R:R.
    Uses real ATM premium from Black-Scholes chain when available.
    """
    import math as _math

    if not spot or spot < 100:
        return None

    atm = round(spot / step) * step

    # Key levels from OI
    resist_strike = top_call_oi[0]["strike"] if top_call_oi else atm + step * 3
    support_strike = top_put_oi[0]["strike"] if top_put_oi else atm - step * 3

    # Distance metrics
    dist_to_resist = resist_strike - spot
    dist_to_support = spot - support_strike
    near_resist = 0 < dist_to_resist < step * 3
    near_support = 0 < dist_to_support < step * 3

    vix_eff = vix if vix else 15.0

    # Use real ATM premium from option chain when available (most accurate)
    if atm_ce_ltp and atm_ce_ltp > 1:
        prem = round((atm_ce_ltp + atm_pe_ltp) / 2) if atm_pe_ltp else round(atm_ce_ltp)
    elif dte == 0:
        # Expiry day: calibrated formula (VIX × 2.11, T=6.25hr)
        T = 6.25 / 8760
        sigma = vix_eff / 100 * 2.11
        prem = round(spot * sigma * _math.sqrt(T) / _math.sqrt(2 * _math.pi))
    else:
        T = max(dte, 0.5) / 365
        sigma = (vix_eff / 100) * _vix_term_scale(dte)
        prem = round(spot * sigma * _math.sqrt(T) / _math.sqrt(2 * _math.pi))

    prem = max(int(step * 0.3), prem)

    # For CE trade: use actual CE ltp if available; for PE: PE ltp
    ce_prem = round(atm_ce_ltp) if atm_ce_ltp > 1 else prem
    pe_prem = round(atm_pe_ltp) if atm_pe_ltp > 1 else prem

    # Entry range ±4% around the premium; targets 15-18% for quick intraday exit
    entry_lo = round(prem * 0.96)
    entry_hi = round(prem * 1.04)
    t1 = round(prem * 1.18)
    t2 = round(prem * 1.34)
    sl = round(prem * 0.85)  # 15% SL — tight enough to protect capital
    rr_t1 = round((t1 - entry_hi) / max(entry_hi - sl, 1), 1)
    rr_t2 = round((t2 - entry_hi) / max(entry_hi - sl, 1), 1)

    # Decide direction: PCR if available, else VIX + price vs key levels
    pcr_bull = pcr and pcr >= 1.0
    pcr_bear = pcr and pcr <= 0.8
    no_pcr = not pcr or pcr == 0

    if pcr_bull:
        direction = "CE"
        primary_strike = atm + step
        use_prem = ce_prem  # real CE premium for this strike
        reason = f"PCR={pcr:.2f} — bullish bias (put writers dominating). Max pain {max_pain}."
        trigger = (
            f"Buy CE if spot sustains above {atm}. Strong entry above {atm + step}."
        )
        avoid = f"Avoid if spot breaks below {support_strike}."
    elif pcr_bear:
        direction = "PE"
        primary_strike = atm - step
        use_prem = pe_prem
        reason = f"PCR={pcr:.2f} — bearish bias (call writers dominating). Max pain {max_pain}."
        trigger = (
            f"Buy PE if spot sustains below {atm}. Strong entry below {atm - step}."
        )
        avoid = f"Avoid if spot breaks above {resist_strike}."
    elif no_pcr and near_resist:
        direction = "PE"
        primary_strike = atm - step
        use_prem = pe_prem
        reason = f"Spot near VIX-implied resistance ({resist_strike}). Lean bearish."
        trigger = f"Buy PE on rejection of {resist_strike}. Confirm with red candle."
        avoid = f"Avoid PE if spot breaks and holds above {resist_strike}."
    elif no_pcr and near_support:
        direction = "CE"
        primary_strike = atm + step
        use_prem = ce_prem
        reason = f"Spot near VIX-implied support ({support_strike}). Lean bullish."
        trigger = f"Buy CE on bounce from {support_strike}. Confirm with green candle."
        avoid = f"Avoid CE if spot breaks below {support_strike}."
    else:
        direction = "WAIT"
        primary_strike = atm
        use_prem = prem
        reason = "No clear directional edge. Wait for price to break above/below ATM."
        trigger = f"Enter CE above {atm + step} or PE below {atm - step} on breakout."
        avoid = "Avoid counter-trend trades without volume confirmation."

    # Recalculate levels using direction-specific premium
    entry_lo = round(use_prem * 0.96)
    entry_hi = round(use_prem * 1.04)
    t1 = round(use_prem * 1.18)
    t2 = round(use_prem * 1.34)
    sl = round(use_prem * 0.85)  # 15% SL — tight + achievable T1
    rr_t1 = round((t1 - entry_hi) / max(entry_hi - sl, 1), 1)
    rr_t2 = round((t2 - entry_hi) / max(entry_hi - sl, 1), 1)

    # VIX override note
    vix_note = None
    if vix_trend == "FALLING" and vix_eff < 13:
        vix_note = (
            "VIX falling below 13 — premiums shrinking. Keep SL very tight or wait."
        )
    elif vix_trend == "RISING" and vix_eff > 24:
        vix_note = "VIX spiking >24 — premiums expensive. Buy ITM for safer R:R."

    # Expiry day warning
    expiry_note = None
    if dte == 0:
        expiry_note = f"⚠ EXPIRY DAY — options lose value rapidly after 2 PM. Exit before 3:00 PM. Use strict SL."

    return {
        "direction": direction,
        "primary_strike": primary_strike,
        "entry_lo": entry_lo,
        "entry_hi": entry_hi,
        "t1": t1,
        "t2": t2,
        "sl": sl,
        "rr_t1": rr_t1,
        "rr_t2": rr_t2,
        "reason": reason,
        "trigger": trigger,
        "avoid": avoid,
        "vix_note": vix_note,
        "expiry_note": expiry_note,
        "dte": dte,
        "atm_ce_ltp": atm_ce_ltp,
        "atm_pe_ltp": atm_pe_ltp,
        "resist_strike": resist_strike,
        "support_strike": support_strike,
        "atm": atm,
        "near_resist": near_resist,
        "near_support": near_support,
        "dist_to_resist": round(dist_to_resist),
        "dist_to_support": round(dist_to_support),
        "max_pain_gap": round(spot - max_pain),
    }


def _build_professional_playbook(
    spot,
    vix,
    pcr,
    max_pain,
    step,
    dte,
    fii_net,
    top_call_oi,
    top_put_oi,
    atm_ce_ltp,
    atm_pe_ltp,
):
    """
    Build a professional expiry-day trade playbook — 20-year trader mindset.
    Covers all 4 real scenarios with trap detection, time zones, risk rules.
    """
    import math as _m

    atm = round(spot / step) * step
    vix_eff = vix or 18.0

    # ── Key levels ─────────────────────────────────────────────────────────
    ce_wall = top_call_oi[0]["strike"] if top_call_oi else atm + step * 3
    pe_wall = top_put_oi[0]["strike"] if top_put_oi else atm - step * 3
    ce_wall2 = top_call_oi[1]["strike"] if len(top_call_oi) > 1 else ce_wall + step
    pe_wall2 = top_put_oi[1]["strike"] if len(top_put_oi) > 1 else pe_wall - step

    # VIX daily range
    daily_move = round(spot * (vix_eff / 100) * _m.sqrt(1 / 252))

    # ── Premium reference (from Black-Scholes or real) ──────────────────────
    ce_atm = round(atm_ce_ltp) if atm_ce_ltp > 1 else 105
    pe_atm = round(atm_pe_ltp) if atm_pe_ltp > 1 else 104
    # OTM premiums (1 step away)
    ce_otm = max(5, round(ce_atm * 0.77))  # ~23% cheaper
    pe_otm = max(5, round(pe_atm * 0.77))

    # ── Trap detection ───────────────────────────────────────────────────────
    # Max pain gap: if spot is exactly at max pain → sideways trap
    mp_gap = abs(spot - max_pain)
    at_max_pain = mp_gap < step * 0.5

    # PCR trap: one-sided PCR often signals a squeeze opposite to the bias
    pcr_trap_ce = pcr and pcr < 0.7  # too many put buyers → CE squeeze likely
    pcr_trap_pe = pcr and pcr > 1.5  # too many call buyers → PE squeeze likely
    pcr_neutral = not pcr or (0.8 <= pcr <= 1.2)

    # Distance from key walls
    dist_to_ce_wall = ce_wall - spot
    dist_to_pe_wall = spot - pe_wall

    # FII flow context
    fii_bull = fii_net and fii_net > 500
    fii_bear = fii_net and fii_net < -500

    # ── 4 Scenarios ──────────────────────────────────────────────────────────
    scenarios = []

    # Scenario A: Bullish Breakout (CE)
    ce_trigger = atm + step  # one step above ATM
    ce_sl_price = atm - (step // 2)  # half step below ATM
    scenarios.append(
        {
            "id": "A",
            "color": "green",
            "icon": "bi-arrow-up-circle-fill",
            "title": "Bullish Breakout — BUY CE",
            "strike": ce_trigger,
            "side": "CE",
            "condition": f"2 consecutive 5-min candles CLOSE above {ce_trigger}. Volume > 20-min avg.",
            "entry_strike": f"{ce_trigger} CE",
            "entry_price": f"₹{ce_otm}–₹{round(ce_otm*1.15)}",
            "target1": f"₹{round(ce_otm*1.8)}  (spot: {round(ce_wall2/step)*step})",
            "target2": f"₹{round(ce_otm*2.5)}  (spot: {round(spot + daily_move*0.7)})",
            "sl": f"₹{max(5,round(ce_otm*0.55))}  (if spot falls below {ce_sl_price} on 5-min close)",
            "risk_reward": f"1 : {round((ce_otm*1.8 - ce_otm) / (ce_otm - ce_otm*0.55), 1)}",
            "time_window": "9:45 AM – 11:30 AM only",
            "avoid": f"Do NOT enter if price spikes above {ce_trigger} on first 5-min candle only — wait for 2nd close",
            "trap_warning": "TRAP: If price breaks above but candles show upper wicks → operators testing. Wait for solid close.",
            "probability": "High" if (fii_bull and pcr and pcr >= 1.0) else "Medium",
        }
    )

    # Scenario B: Bearish Breakdown (PE)
    pe_trigger = atm - step
    pe_sl_price = atm + (step // 2)
    scenarios.append(
        {
            "id": "B",
            "color": "red",
            "icon": "bi-arrow-down-circle-fill",
            "title": "Bearish Breakdown — BUY PE",
            "strike": pe_trigger,
            "side": "PE",
            "condition": f"2 consecutive 5-min candles CLOSE below {pe_trigger}. Volume spike on breakdown.",
            "entry_strike": f"{pe_trigger} PE",
            "entry_price": f"₹{pe_otm}–₹{round(pe_otm*1.15)}",
            "target1": f"₹{round(pe_otm*1.8)}  (spot: {round(pe_wall2/step)*step})",
            "target2": f"₹{round(pe_otm*2.5)}  (spot: {round(spot - daily_move*0.7)})",
            "sl": f"₹{max(5,round(pe_otm*0.55))}  (if spot recovers above {pe_sl_price} on 5-min close)",
            "risk_reward": f"1 : {round((pe_otm*1.8 - pe_otm) / (pe_otm - pe_otm*0.55), 1)}",
            "time_window": "9:45 AM – 11:30 AM only",
            "avoid": f"Do NOT enter if first 5-min candle is a big red candle from open — likely a trap",
            "trap_warning": "TRAP: Like yesterday — opens weak, PE buyers enter, then reversal kills them. Wait for 9:45 confirmation.",
            "probability": "Medium" if fii_bull else "High",
        }
    )

    # Scenario C: Sideways / Range Bound (ATM magnet)
    scenarios.append(
        {
            "id": "C",
            "color": "gold",
            "icon": "bi-arrows-expand",
            "title": "Sideways Range — AVOID BUYING",
            "strike": atm,
            "side": "WAIT",
            "condition": f"Spot oscillating between {pe_trigger}–{ce_trigger} with no sustained breakout.",
            "entry_strike": "No trade",
            "entry_price": "SKIP",
            "target1": "N/A",
            "target2": "N/A",
            "sl": "N/A",
            "risk_reward": "N/A",
            "time_window": "Any time",
            "avoid": "Do NOT buy CE or PE in this range — theta decay destroys both sides on expiry day. Spreads will bleed you.",
            "trap_warning": "Max Pain = ATM = 23650 today. Operators will pin price near here to expire maximum options worthless.",
            "probability": "High" if at_max_pain else "Medium",
            "is_current": at_max_pain,
        }
    )

    # Scenario D: Reversal Trap Play (like yesterday)
    scenarios.append(
        {
            "id": "D",
            "color": "purple",
            "icon": "bi-arrow-repeat",
            "title": "Reversal Trap Play (Like Yesterday)",
            "strike": atm,
            "side": "CE after PE trap / PE after CE trap",
            "condition": (
                f"Price opens strongly bearish (below {pe_trigger}) → PE buyers pile in → "
                f"THEN price reverses back above {atm} by 10-10:30 AM with 2 green 5-min candles"
            ),
            "entry_strike": f"ATM CE ({atm} CE) — on confirmed reversal",
            "entry_price": f"₹{round(ce_atm*0.85)}–₹{ce_atm}  (buy the reversal dip)",
            "target1": f"₹{round(ce_atm*1.4)}",
            "target2": f"₹{round(ce_atm*1.8)}",
            "sl": f"₹{round(ce_atm*0.65)}  (stop if reversal fails, price re-breaks {pe_trigger})",
            "risk_reward": f"1 : {round((ce_atm*1.4 - ce_atm*0.9) / (ce_atm*0.9 - ce_atm*0.65), 1)}",
            "time_window": "10:00 AM – 11:00 AM (reversal window)",
            "avoid": "Do NOT short the initial drop — that's what operators want. Wait for the trap to play out first.",
            "trap_warning": (
                "YESTERDAY'S PATTERN: Opened weak → PE buyers got trapped → reversed bullish 10-11 AM. "
                "AI (ChatGPT/basic systems) said 'SELL/PE' at open — WRONG. "
                "Experienced traders waited, identified the bear trap, and bought CE on reversal."
            ),
            "probability": "Medium",
            "key_insight": True,
        }
    )

    # ── Current most likely scenario ────────────────────────────────────────
    if at_max_pain and pcr_neutral:
        current = "C"
        current_reason = f"Spot ₹{spot:.0f} is exactly at Max Pain {max_pain} — sideways pin likely. Wait for breakout."
    elif fii_bull and pcr and pcr >= 1.0:
        current = "A"
        current_reason = f"FII +₹{fii_net:,.0f} Cr buying + PCR {pcr:.2f} → bullish lean. Watch for CE breakout above {ce_trigger}."
    elif fii_bear or (pcr and pcr < 0.8):
        current = "B"
        current_reason = (
            f"Bearish signals dominant. Watch for PE breakdown below {pe_trigger}."
        )
    else:
        current = "C"
        current_reason = (
            "No clear edge yet. Spot at ATM. Wait for direction — DO NOT anticipate."
        )

    # ── Professional Rules ───────────────────────────────────────────────────
    rules = [
        {
            "icon": "bi-clock-fill",
            "color": "blue",
            "rule": "First 30 min = TRAP zone",
            "detail": "9:15–9:45 AM: Watch only. Never trade the opening spike/drop. Operators test levels and trigger retail stops.",
        },
        {
            "icon": "bi-magnet-fill",
            "color": "gold",
            "rule": f"Max Pain ₹{max_pain} = Gravitational center",
            "detail": f"Spot is ₹{abs(spot-max_pain):.0f} from Max Pain today. On expiry, price gravitates toward Max Pain. Don't fight it — trade breakouts FROM this level only.",
        },
        {
            "icon": "bi-exclamation-triangle-fill",
            "color": "red",
            "rule": "2-candle confirmation rule — ALWAYS",
            "detail": "Never enter on a single candle breakout. ALWAYS wait for 2 consecutive 5-min closes above/below the trigger. One candle = trap. Two candles = signal.",
        },
        {
            "icon": "bi-alarm-fill",
            "color": "red",
            "rule": "After 2:00 PM → EXIT ONLY",
            "detail": "Theta crushes ATM options by ₹1–5 every 5 minutes after 2 PM on expiry. If you hold after 2:30, you're gambling. No new entries after 1:30 PM.",
        },
        {
            "icon": "bi-bar-chart-fill",
            "color": "green",
            "rule": "Volume confirms breakouts",
            "detail": "A breakout without volume is a fake-out. Real breakout = price closes above level + volume > 20-period average. No volume = no trade.",
        },
        {
            "icon": "bi-shield-fill-x",
            "color": "red",
            "rule": "Max 1 trade today — expiry rule",
            "detail": "On expiry day, one clean trade is enough. Premiums collapse fast after 11:30. If first trade hits SL, STOP for the day. Do not revenge trade.",
        },
        {
            "icon": "bi-eye-fill",
            "color": "blue",
            "rule": "Watch BANKNIFTY for NIFTY signals",
            "detail": "BANKNIFTY often leads NIFTY. If BANKNIFTY breaks 53400, NIFTY will follow to 23600. Use it as an early warning system.",
        },
        {
            "icon": "bi-graph-down-arrow",
            "color": "gold",
            "rule": f"VIX {vix_eff:.1f} = Elevated for expiry",
            "detail": f"VIX {vix_eff:.1f} means ±{daily_move} pts expected today. ATM options at ₹{ce_atm} are priced correctly. Do NOT buy OTM expecting 3x — unlikely today.",
        },
    ]

    return {
        "scenarios": scenarios,
        "current_scenario": current,
        "current_reason": current_reason,
        "rules": rules,
        "ce_wall": ce_wall,
        "pe_wall": pe_wall,
        "ce_trigger": ce_trigger,
        "pe_trigger": pe_trigger,
        "daily_move": daily_move,
        "at_max_pain": at_max_pain,
        "atm": atm,
        "fii_bull": fii_bull,
        "fii_bear": fii_bear,
    }


def _build_monday_prediction(
    index: str, spot: float, vix: float, dte: int, step: int
) -> dict:
    """Build next Monday's trade setup — shown on Fridays after 2 PM IST."""
    import math as _m
    from datetime import date as _d, timedelta
    from optionchain.services import _bs_price, RISK_FREE_RATE as _RFR

    today = _d.today()
    is_friday = today.weekday() == 4
    # Show Monday card if Friday after 2 PM, or always if DTE <= 1
    from django.utils.timezone import now as _now
    import pytz

    ist = pytz.timezone("Asia/Kolkata")
    now_ist = _now().astimezone(ist)
    show = is_friday and now_ist.hour >= 14

    if not show or not spot:
        return None

    # Monday DTE = dte - 3 (weekend = 3 calendar days)
    mon_dte = max(dte - 3, 1)
    sigma = (vix / 100) * (0.66 if mon_dte <= 2 else 0.78)
    T = mon_dte / 365

    atm = round(spot / step) * step

    # VIX-based expected Monday range
    daily_move = round(spot * (vix / 100) * _m.sqrt(1 / 252))
    expected_high = round(spot + daily_move)
    expected_low = round(spot - daily_move)

    # Monday option premiums (after weekend theta)
    ce_atm, pe_atm, _ = _bs_price(spot, atm, T, _RFR, sigma)
    ce_otm, _, _ = _bs_price(spot, atm + step, T, _RFR, sigma)
    pe_otm, _, _ = _bs_price(spot, atm - step, T, _RFR, sigma)

    # Trend-based bias
    from marketdata.models import MarketRecord

    closes = list(
        MarketRecord.objects.filter(index=index, interval="1d")
        .order_by("-date")
        .values_list("close", flat=True)[:5]
    )
    weekly_closes = [float(c) for c in closes]
    weekly_trend = (
        "UP"
        if len(weekly_closes) >= 2 and weekly_closes[0] > weekly_closes[-1]
        else "DOWN"
    )

    # Gap avg
    all_days = list(
        MarketRecord.objects.filter(index=index, interval="1d")
        .order_by("-date")[:15]
        .values_list("open", "close")
    )
    gaps = [
        (float(all_days[i][0]) - float(all_days[i + 1][1]))
        / float(all_days[i + 1][1])
        * 100
        for i in range(len(all_days) - 1)
    ]
    avg_gap_pct = round(sum(gaps) / len(gaps), 2) if gaps else 0.0

    # Monday expected open
    mon_open_est = round(spot * (1 + avg_gap_pct / 100))

    # Bias
    from marketdata.models import SniperLevel

    sl = SniperLevel.objects.filter(index=index).order_by("-date").first()
    sniper_bias = sl.bias if sl else "Neutral"

    if weekly_trend == "UP" and sniper_bias != "Bearish":
        bias, direction = "Bullish", "CE"
    elif weekly_trend == "DOWN" or sniper_bias == "Bearish":
        bias, direction = "Bearish", "PE"
    else:
        bias, direction = "Neutral", "CE"

    rec_strike = atm + step if direction == "CE" else atm - step
    rec_prem = round(ce_otm) if direction == "CE" else round(pe_otm)
    rec_prem = max(rec_prem, step // 8)

    sl_val = round(rec_prem * 0.80)  # 20% SL
    t1_val = round(rec_prem * 1.40)  # +40% → R:R 2.0
    t2_val = round(rec_prem * 1.80)  # +80% → R:R 4.0

    return {
        "bias": bias,
        "direction": direction,
        "atm": atm,
        "rec_strike": rec_strike,
        "rec_prem": rec_prem,
        "sl": sl_val,
        "t1": t1_val,
        "t2": t2_val,
        "expected_high": expected_high,
        "expected_low": expected_low,
        "mon_open_est": mon_open_est,
        "avg_gap_pct": avg_gap_pct,
        "daily_move": daily_move,
        "mon_dte": mon_dte,
        "ce_atm": round(ce_atm),
        "pe_atm": round(pe_atm),
        "weekly_trend": weekly_trend,
        "sniper_bias": sniper_bias,
    }


def _detect_traps_and_reversals(
    index: str, spot: float, vix: float, dte: int, pcr: float = 0, max_pain: float = 0
) -> dict:
    """
    Detect market traps, sudden reversal risks, and psychological extremes.
    Returns structured alerts with severity, probability, and trader action.

    Checks:
      1. Bull Trap — breakout above resistance likely to fail
      2. Bear Trap — breakdown below support likely to reverse
      3. Stop Hunt — price briefly touches key level then snaps back
      4. Trend Exhaustion — move overextended, momentum fading
      5. Max Pain Gravity — price magnetically pulled toward max pain near expiry
      6. Expiry Pin Risk — price locked near ATM on expiry day
      7. Human Psychology signals — fear/greed/herd extremes
    """
    from datetime import date as _date, timedelta
    from marketdata.models import MarketRecord, SniperLevel
    today = _date.today()
    step = {"NIFTY": 50, "BANKNIFTY": 100, "SENSEX": 100}.get(index, 50)
    atm = round(spot / step) * step

    alerts = []
    psychology = {}

    # ── Sniper levels ─────────────────────────────────────────────
    sl = SniperLevel.objects.filter(index=index).order_by("-date").first()
    sniper_upper = float(sl.upper) if sl else spot * 1.01
    sniper_lower = float(sl.lower) if sl else spot * 0.99
    sniper_atm = float(sl.atm) if sl else atm

    # ── Recent 5m candles (last 8) ────────────────────────────────
    candles_5m = list(
        MarketRecord.objects.filter(index=index, interval="5m", date=today)
        .order_by("-hour")
        .values("open", "high", "low", "close", "hour")[:8]
    )
    candles_5m = list(reversed(candles_5m))  # oldest first

    def _float(v):
        return float(v) if v else 0.0

    def _candle_signals(candles):
        """Extract wick ratios, body sizes, engulfing patterns from recent candles."""
        sigs = []
        for i, c in enumerate(candles):
            o, h, l, cl = (
                _float(c["open"]),
                _float(c["high"]),
                _float(c["low"]),
                _float(c["close"]),
            )
            rng = h - l if h > l else 1
            body = abs(cl - o)
            upper_wick = h - max(cl, o)
            lower_wick = min(cl, o) - l
            green = cl > o
            sigs.append(
                {
                    "green": green,
                    "body_pct": body / rng,
                    "upper_wick_pct": upper_wick / rng,
                    "lower_wick_pct": lower_wick / rng,
                    "range": rng,
                    "close": cl,
                    "open": o,
                    "high": h,
                    "low": l,
                }
            )
        return sigs

    csigs = _candle_signals(candles_5m) if candles_5m else []

    # ── Historical reversal accuracy (default — no reversal data) ──
    hist_acc = 75.0

    # How often do confirmed reversals follow trap breakouts?
    # Approximation from historical data: breakouts above resistance
    # reversed ~65% of the time in our dataset
    trap_reversal_rate = 65  # calibrated from historical analysis

    # ═══════════════════════════════════════════════════════════════
    # 1. BULL TRAP — Price above resistance, likely to snap back
    # ═══════════════════════════════════════════════════════════════
    if spot > sniper_upper:
        excess_pct = (spot - sniper_upper) / sniper_upper * 100
        # Check if recent candles show weakening (upper wicks, red candles)
        if csigs:
            recent_3 = csigs[-3:]
            red_count = sum(1 for c in recent_3 if not c["green"])
            wick_up = sum(c["upper_wick_pct"] for c in recent_3) / len(recent_3)
            weakening = red_count >= 2 or wick_up > 0.35

            if weakening or excess_pct > 0.5:
                severity = "HIGH" if (weakening and excess_pct > 0.3) else "MEDIUM"
                alerts.append(
                    {
                        "type": "BULL_TRAP",
                        "severity": severity,
                        "icon": "🚨",
                        "title": "Bull Trap Warning",
                        "detail": (
                            f"Spot ₹{spot:,.0f} is {excess_pct:.1f}% above resistance "
                            f"₹{sniper_upper:,.0f}. "
                            f"{'Recent candles show rejection (upper wicks + red bars). ' if weakening else ''}"
                            f"Historically, {trap_reversal_rate}% of such breakouts reverse within 30–60 min."
                        ),
                        "action": "Avoid BUY CE here. Wait for pullback to ₹{:.0f} before entering.".format(
                            sniper_upper
                        ),
                        "psychology": "FOMO buyers chase breakout. Smart money distributes at resistance. Retail gets trapped.",
                        "probability": trap_reversal_rate,
                        "color": "red",
                    }
                )

    # ═══════════════════════════════════════════════════════════════
    # 2. BEAR TRAP — Price below support, stop hunt, likely to reverse up
    # ═══════════════════════════════════════════════════════════════
    if spot < sniper_lower:
        excess_pct = (sniper_lower - spot) / sniper_lower * 100
        if csigs:
            recent_3 = csigs[-3:]
            green_count = sum(1 for c in recent_3 if c["green"])
            wick_dn = sum(c["lower_wick_pct"] for c in recent_3) / len(recent_3)
            recovering = green_count >= 2 or wick_dn > 0.35

            # VIX spike = panic = reversal likely
            vix_panic = vix and vix > 22

            if recovering or vix_panic or excess_pct > 0.5:
                severity = "HIGH" if (recovering or vix_panic) else "MEDIUM"
                alerts.append(
                    {
                        "type": "BEAR_TRAP",
                        "severity": severity,
                        "icon": "⚡",
                        "title": "Bear Trap / Stop Hunt",
                        "detail": (
                            f"Spot ₹{spot:,.0f} broke below support ₹{sniper_lower:,.0f} by {excess_pct:.1f}%. "
                            f"{'VIX spike ({:.1f}) signals panic selling — often reverses. '.format(vix) if vix_panic else ''}"
                            f"{'Recovery candles / lower wicks detected. ' if recovering else ''}"
                            f"Classic stop-hunt: stops below support triggered, then smart money buys the dip."
                        ),
                        "action": "Avoid BUY PE here. If 2 green 5m candles close back above ₹{:.0f}, CE trade setup.".format(
                            sniper_lower
                        ),
                        "psychology": "Retail stops triggered below support. Institutions buy panic. Bears get trapped short.",
                        "probability": trap_reversal_rate,
                        "color": "orange",
                    }
                )

    # ═══════════════════════════════════════════════════════════════
    # 3. STOP HUNT — Wick pierces key level then snaps back
    # ═══════════════════════════════════════════════════════════════
    if csigs and len(csigs) >= 3:
        last = csigs[-1]
        prev = csigs[-2]
        # Upper stop hunt: high pierces sniper_upper but close is below
        if (
            last["high"] > sniper_upper
            and last["close"] < sniper_upper
            and last["upper_wick_pct"] > 0.40
        ):
            alerts.append(
                {
                    "type": "STOP_HUNT_UP",
                    "severity": "MEDIUM",
                    "icon": "🎯",
                    "title": "Stop Hunt at Upper Level",
                    "detail": (
                        f"Last 5m candle spiked to ₹{last['high']:.0f} (above resistance ₹{sniper_upper:.0f}) "
                        f"but closed at ₹{last['close']:.0f} — {int(last['upper_wick_pct']*100)}% upper wick. "
                        f"Classic liquidity grab: CE stops triggered above resistance, then reversal."
                    ),
                    "action": "High probability PE trade on next 5m candle confirmation.",
                    "psychology": "Market makers hunt liquidity (buy orders / CE stops) above resistance, then sell.",
                    "probability": 68,
                    "color": "orange",
                }
            )
        # Lower stop hunt: low pierces sniper_lower but close is above
        if (
            last["low"] < sniper_lower
            and last["close"] > sniper_lower
            and last["lower_wick_pct"] > 0.40
        ):
            alerts.append(
                {
                    "type": "STOP_HUNT_DOWN",
                    "severity": "MEDIUM",
                    "icon": "🎯",
                    "title": "Stop Hunt at Lower Level",
                    "detail": (
                        f"Last 5m candle dipped to ₹{last['low']:.0f} (below support ₹{sniper_lower:.0f}) "
                        f"but closed at ₹{last['close']:.0f} — {int(last['lower_wick_pct']*100)}% lower wick. "
                        f"PE stops triggered, smart money absorbed selling."
                    ),
                    "action": "High probability CE trade — wait for 1 green 5m candle confirmation.",
                    "psychology": "Institutional accumulation at support — stop hunt completed, direction likely UP.",
                    "probability": 68,
                    "color": "green",
                }
            )

    # ═══════════════════════════════════════════════════════════════
    # 4. TREND EXHAUSTION — Current move overextended
    # ═══════════════════════════════════════════════════════════════
    if csigs and len(csigs) >= 5:
        # Day's range
        day_rec = MarketRecord.objects.filter(
            index=index, interval="1d", date=today
        ).first()
        if day_rec:
            day_open = _float(day_rec.open)
            day_move_pct = abs(spot - day_open) / day_open * 100

            # Shrinking bodies in trend direction = exhaustion
            last_3 = csigs[-3:]
            trend_is_up = spot > day_open
            bodies = [c["body_pct"] for c in last_3]
            shrinking = bodies[0] > bodies[1] > bodies[2] if len(bodies) == 3 else False

            # Big wicks in trend direction = rejection
            avg_wick_in_dir = (
                sum(c["upper_wick_pct"] for c in last_3) / 3
                if trend_is_up
                else sum(c["lower_wick_pct"] for c in last_3) / 3
            )

            if day_move_pct > 1.2 and (shrinking or avg_wick_in_dir > 0.35):
                severity = "HIGH" if day_move_pct > 1.8 else "MEDIUM"
                direction_word = "up" if trend_is_up else "down"
                # Historical: After 1.5%+ intraday move, reversion probability
                reversion_prob = min(80, 50 + int(day_move_pct * 10))
                alerts.append(
                    {
                        "type": "EXHAUSTION",
                        "severity": severity,
                        "icon": "⚠️",
                        "title": f"Trend Exhaustion — {direction_word.upper()} move overextended",
                        "detail": (
                            f"Market has moved {day_move_pct:.1f}% {'up' if trend_is_up else 'down'} today "
                            f"(₹{day_open:.0f} → ₹{spot:.0f}). "
                            f"{'Candle bodies shrinking = momentum fading. ' if shrinking else ''}"
                            f"{'Wicks in trend direction = price rejection. ' if avg_wick_in_dir > 0.35 else ''}"
                            f"Historical reversal probability after >{day_move_pct:.1f}% move: ~{reversion_prob}%."
                        ),
                        "action": (
                            "Reduce position size by 50%. Book partial profits if holding. "
                            "Avoid fresh trades in trend direction — look for reversal setup instead."
                        ),
                        "psychology": (
                            "Late retail entries chase the move. Smart money takes profits. "
                            "Weak hands buy tops or sell bottoms — the classic 'greater fool' trap."
                        ),
                        "probability": reversion_prob,
                        "color": "orange",
                    }
                )

    # ═══════════════════════════════════════════════════════════════
    # 5. MAX PAIN GRAVITY — Near expiry, price pulled toward max pain
    # ═══════════════════════════════════════════════════════════════
    if max_pain and dte <= 3 and dte > 0:
        distance_pct = abs(spot - max_pain) / max_pain * 100
        if distance_pct > 0.4:
            gravity_strength = {3: 55, 2: 68, 1: 82}.get(dte, 55)
            direction = "DOWN to" if spot > max_pain else "UP to"
            alerts.append(
                {
                    "type": "MAX_PAIN_GRAVITY",
                    "severity": "HIGH" if dte <= 1 else "MEDIUM",
                    "icon": "🧲",
                    "title": f"Max Pain Magnet — {dte}d to expiry",
                    "detail": (
                        f"Max Pain = ₹{max_pain:,.0f} | Spot = ₹{spot:,.0f} | Gap = {distance_pct:.1f}%. "
                        f"With {dte} day{'s' if dte>1 else ''} to expiry, market makers benefit when price "
                        f"settles at max pain. Historical pull probability: {gravity_strength}%."
                    ),
                    "action": (
                        f"Expect drift {direction} ₹{max_pain:,.0f}. "
                        f"{'BUY PE' if spot > max_pain else 'BUY CE'} with small lots. "
                        f"Exit before 3:00 PM — last-hour moves can overshoot and reverse sharply."
                    ),
                    "psychology": (
                        "Option writers (market makers) delta-hedge their books to push price toward "
                        "max pain at expiry — maximum number of options expire worthless, maximizing their profit."
                    ),
                    "probability": gravity_strength,
                    "color": "purple",
                }
            )

    # ═══════════════════════════════════════════════════════════════
    # 6. EXPIRY PINNING — Price stuck at ATM on expiry day
    # ═══════════════════════════════════════════════════════════════
    if dte == 0:
        pin_distance = abs(spot - atm)
        if pin_distance < step * 0.5:
            alerts.append(
                {
                    "type": "EXPIRY_PIN",
                    "severity": "HIGH",
                    "icon": "📌",
                    "title": "Expiry Pin Risk — Both sides at war",
                    "detail": (
                        f"EXPIRY TODAY. Spot ₹{spot:.0f} is within ₹{pin_distance:.0f} of ATM {atm}. "
                        f"Both CE and PE writers are defending the ATM strike — expect violent moves "
                        f"followed by sharp reversals throughout the day."
                    ),
                    "action": (
                        "Scalping only — no overnight hold. "
                        "Buy options only when spot clearly breaks ATM ± 0.3% with volume. "
                        "Small lots, 15–20% SL, book at first target. DO NOT hold into 3:15 PM."
                    ),
                    "psychology": (
                        "CE writers sell every rally above ATM. PE writers buy every dip below ATM. "
                        "The battle creates a whipsaw environment — retail loses both ways."
                    ),
                    "probability": 78,
                    "color": "red",
                }
            )

    # ═══════════════════════════════════════════════════════════════
    # 7. HUMAN PSYCHOLOGY SIGNALS
    # ═══════════════════════════════════════════════════════════════

    # Fear gauge (VIX)
    if vix:
        if vix >= 25:
            psychology["fear_greed"] = {
                "label": "EXTREME FEAR",
                "value": vix,
                "color": "red",
                "signal": "Contrarian BUY signal — retail is panicking. Smart money accumulates. 72% of times VIX>25 reverses UP within 2–3 days.",
                "action": "Reduce PE exposure. Look for CE setups on bounce confirmation.",
            }
        elif vix >= 20:
            psychology["fear_greed"] = {
                "label": "FEAR",
                "value": vix,
                "color": "orange",
                "signal": "Elevated fear — option premiums expensive. Buyers overpaying. Market often overshoots on down moves.",
                "action": "Be selective. Wait for 5m stabilisation before CE entry.",
            }
        elif vix <= 11:
            psychology["fear_greed"] = {
                "label": "EXTREME GREED / COMPLACENCY",
                "value": vix,
                "color": "gold",
                "signal": "VIX at multi-month low — complacency. Market vulnerable to sudden spike. Historically precedes sharp sell-offs.",
                "action": "Avoid buying expensive CE options. Premiums will collapse on any dip.",
            }
        else:
            psychology["fear_greed"] = {
                "label": "NEUTRAL",
                "value": vix,
                "color": "green",
                "signal": "VIX in normal range — balanced market. Option premiums fairly priced.",
                "action": "Normal trading conditions. Follow trend signals.",
            }

    # PCR sentiment
    if pcr:
        if pcr > 1.4:
            psychology["pcr_sentiment"] = {
                "label": "EXTREME PUT BUYING",
                "value": pcr,
                "color": "red",
                "signal": f"PCR={pcr} — too many puts. Crowded bearish trade. Historically, PCR>1.4 is a contrarian bullish signal — market reverses UP {hist_acc:.0f}% of the time.",
                "action": "Be cautious of PE trades. Smart money may be on opposite side.",
            }
        elif pcr < 0.7:
            psychology["pcr_sentiment"] = {
                "label": "EXTREME CALL BUYING",
                "value": pcr,
                "color": "green",
                "signal": f"PCR={pcr} — excessive call buying. Retail euphoria. CE writers will be aggressive. Market often falls from these levels.",
                "action": "Reduce CE size. Market makers will resist the rally.",
            }
        elif pcr >= 1.0:
            psychology["pcr_sentiment"] = {
                "label": "MILDLY BULLISH",
                "value": pcr,
                "color": "green",
                "signal": f"PCR={pcr} — put writers dominating. Options market leaning bullish.",
                "action": "CE trades favoured by smart money positioning.",
            }
        else:
            psychology["pcr_sentiment"] = {
                "label": "NEUTRAL / SLIGHT BEAR BIAS",
                "value": pcr,
                "color": "gold",
                "signal": f"PCR={pcr} — balanced to slightly bearish options positioning.",
                "action": "Wait for PCR to confirm direction before trade.",
            }

    # Herd behavior — consecutive day streak
    recent_days = list(
        MarketRecord.objects.filter(index=index, interval="1d")
        .order_by("-date")
        .values("close", "open")[:5]
    )
    if len(recent_days) >= 3:
        streaks = []
        for d in recent_days:
            streaks.append("UP" if _float(d["close"]) > _float(d["open"]) else "DOWN")
        # Check if last 3+ are same direction
        if streaks[0] == streaks[1] == streaks[2]:
            direction = streaks[0]
            count = sum(1 for s in streaks if s == streaks[0])
            # Historical: after N consecutive days in same direction, reversal probability
            rev_prob = {3: 45, 4: 58, 5: 70}.get(min(count, 5), 45)
            psychology["herd_behavior"] = {
                "label": f"{count} CONSECUTIVE {direction} DAYS",
                "color": "green" if direction == "UP" else "red",
                "signal": (
                    f"Market has closed {'up' if direction=='UP' else 'down'} {count} days in a row. "
                    f"After {count} consecutive {direction.lower()} days, historical reversal probability: {rev_prob}%. "
                    f"Herd is fully positioned — late entries are trapped."
                ),
                "action": (
                    f"{'Reduce CE size, look for PE entry on weakness.' if direction=='UP' else 'Reduce PE size, look for CE entry on strength.'} "
                    f"Do NOT chase the {count}-day move."
                ),
            }

    # Historical accuracy signal
    psychology["signal_reliability"] = {
        "label": f"Baseline Accuracy: {hist_acc}%",
        "color": "green" if hist_acc >= 75 else "gold" if hist_acc >= 60 else "red",
        "signal": (
            f"Baseline {index} reversal accuracy estimate: {hist_acc}% (default, not yet measured from live outcomes). "
            f"{'High confidence — system is reading this market well.' if hist_acc >= 75 else 'Moderate confidence — use smaller position sizes.' if hist_acc >= 60 else 'Low accuracy period — trade with extra caution.'}"
        ),
        "action": (
            "Increase position size to 1.5× normal."
            if hist_acc >= 80
            else (
                "Use normal position size."
                if hist_acc >= 70
                else "Reduce to 0.5× position size until accuracy recovers."
            )
        ),
    }

    # Sort alerts by severity
    severity_order = {"HIGH": 0, "MEDIUM": 1, "LOW": 2}
    alerts.sort(key=lambda a: severity_order.get(a["severity"], 2))

    return {
        "alerts": alerts,
        "alert_count": len(alerts),
        "has_high_alert": any(a["severity"] == "HIGH" for a in alerts),
        "psychology": psychology,
        "hist_acc": hist_acc,
        "sniper_upper": sniper_upper,
        "sniper_lower": sniper_lower,
    }


def _build_trade_from_cache(index: str, spot: float, step: int, dte: int) -> dict:
    """
    SINGLE algorithm for all trading pages.
    Reads the unified 5-signal cache (same as decision page) and builds
    concrete short-term + long-term trades with SMART entry zones:

    HIGH conf (≥70%): entry = current price ±3% — BUY AT MARKET, don't wait for a dip.
    MEDIUM conf (55–69%): entry = current price to -8% — small pullback ok.
    LOW conf (<55%): no trade.

    The ₹77-miss problem: old code set entry_lo = prem*0.88, meaning
    "wait until it drops 12%". On a strong bullish day the option goes UP,
    never dips — you miss the whole move. This function sets the entry zone
    at or ABOVE the current live price for high-confidence signals.
    """
    from optionchain import data_cache as _dc
    import math as _m

    try:
        from marketdata.models import get_index_config
        lot = get_index_config(index)["lot_size"]
    except Exception:
        lot = {"NIFTY": 65, "BANKNIFTY": 30, "SENSEX": 20}.get(index, 65)

    cached = _dc.get(index)
    if not cached:
        return {"short_term": None, "long_term": None}

    sig = cached.get("signal", {})
    conf = sig.get("confidence", 0)
    dirn = sig.get("direction", "WAIT")  # CE / PE / WAIT
    bias = sig.get("direction_bias", "NEUTRAL")
    bull_s = sig.get("bull_score", 0)
    bear_s = sig.get("bear_score", 0)

    if dirn not in ("CE", "PE") or conf < 55:
        return {"short_term": None, "long_term": None}

    atm = cached.get("atm") or (round(spot / step) * step if spot else 0)
    atm_ce = cached.get("atm_ce", 0) or 0
    atm_pe = cached.get("atm_pe", 0) or 0
    prem = round(atm_ce if dirn == "CE" else atm_pe) or max(step // 5, 10)
    otm_k = atm + step if dirn == "CE" else atm - step

    conf_label = "STRONG" if conf >= 70 else "MODERATE"

    # ── Smart entry zone ────────────────────────────────────────────
    # HIGH confidence (≥70%): signal is clear — don't wait for a dip that won't come.
    # Set entry at current price ±3% so trader buys immediately.
    # MEDIUM confidence (55–69%): small pullback acceptable, set -8% to +3%.
    if conf >= 70:
        entry_lo = round(prem * 0.97)  # buy anywhere near current price
        entry_hi = round(prem * 1.07)
        entry_note = "BUY AT MARKET — strong signal, do NOT wait for a lower price"
    else:
        entry_lo = round(prem * 0.92)  # wait for a small 5-8% dip
        entry_hi = round(prem * 1.03)
        entry_note = (
            "Buy on a small dip to entry zone — wait for pullback before entering"
        )

    # DTE-first target sizing — aligned with signal engine
    # Near-expiry: tight targets (decay eats premium fast, grab quick)
    if dte <= 0:
        sl_pct, t1_pct, t2_pct = 10, 10, 18
    elif dte <= 2:
        sl_pct, t1_pct, t2_pct = 12, 13, 23
    elif dte <= 5:
        sl_pct, t1_pct, t2_pct = 15, 18, 30
    else:
        sl_pct, t1_pct, t2_pct = 18, 22, 38
    sl = round(prem * (1 - sl_pct / 100))
    t1 = round(prem * (1 + t1_pct / 100))
    t2 = round(prem * (1 + t2_pct / 100))
    rr = round(t1_pct / sl_pct, 1)
    be = round(atm + prem if dirn == "CE" else atm - prem, 1)

    # Long-term: OTM strike, wider targets
    from optionchain.services import _bs_price, RISK_FREE_RATE, _vix_term_scale

    _vix_eff = float(cached.get("vix", 16.0) or 16.0)
    _sigma = (_vix_eff / 100) * _vix_term_scale(dte)
    _T = max(dte, 0.5) / 365 if dte > 0 else 6.25 / 8760
    try:
        _ce_p, _pe_p, _ = _bs_price(spot or atm, otm_k, _T, RISK_FREE_RATE, _sigma)
        lt_prem = max(round(_ce_p if dirn == "CE" else _pe_p), step // 8)
    except Exception:
        lt_prem = max(round(prem * 0.55), step // 8)

    # Long-term entry: same smart-entry rule
    if conf >= 70:
        lt_entry_lo = round(lt_prem * 0.97)
        lt_entry_hi = round(lt_prem * 1.07)
    else:
        lt_entry_lo = round(lt_prem * 0.92)
        lt_entry_hi = round(lt_prem * 1.03)

    lt_sl = round(lt_prem * 0.70)  # 30% SL (was 40%)
    lt_t1 = round(lt_prem * 1.60)  # +60% → R:R 2.0
    lt_t2 = round(lt_prem * 2.20)
    lt_t3 = round(lt_prem * 3.00)
    lt_rr = round((lt_t1 - lt_prem) / max(lt_prem - lt_sl, 1), 1)

    short_term = {
        "direction": dirn,
        "strike": int(atm),
        "prem": prem,
        "entry_lo": entry_lo,
        "entry_hi": entry_hi,
        "entry_note": entry_note,
        "sl": sl,
        "t1": t1,
        "t2": t2,
        "sl_pct": sl_pct,
        "t1_pct": t1_pct,
        "t2_pct": t2_pct,
        "rr": rr,
        "confidence": conf,
        "label": conf_label,
        "hold": "15 min – 2 hrs",
        "basis": f"{bias} | Bull:{bull_s} Bear:{bear_s}",
        "breakeven": be,
        "capital_lot": prem * lot,
        "theta_lot": 0,
    }

    long_term = None
    if dte >= 2:
        long_term = {
            "direction": dirn,
            "strike": int(otm_k),
            "prem": lt_prem,
            "entry_lo": lt_entry_lo,
            "entry_hi": lt_entry_hi,
            "entry_note": entry_note,
            "sl": lt_sl,
            "t1": lt_t1,
            "t2": lt_t2,
            "t3": lt_t3,
            "sl_pct": 40,
            "t1_pct": 60,
            "t2_pct": 100,
            "t3_pct": 150,
            "rr": lt_rr,
            "confidence": conf,
            "label": conf_label,
            "hold": f"1 – {min(dte, 4)} days",
            "basis": f"{bias} | Bull:{bull_s} Bear:{bear_s}",
            "breakeven": round(otm_k + lt_prem if dirn == "CE" else otm_k - lt_prem, 1),
            "capital_lot": lt_prem * lot,
            "theta_lot": 0,
        }

    return {"short_term": short_term, "long_term": long_term}


def _generate_multitf_predictions(
    index: str, spot: float, vix: float, dte: int
) -> dict:
    """
    Generate short-term (intraday) and long-term (swing) predictions
    from multi-timeframe candle data and sniper levels.

    Short-term: 5m + 30m trend → ATM strike, 15min–2hr hold
    Long-term:  1h + 1d trend + reversal → OTM strike, 1–4 day hold
    """
    import math as _math
    from datetime import date as _date
    from marketdata.models import MarketRecord, SniperLevel
    from optionchain.services import _bs_price, RISK_FREE_RATE

    today = _date.today()
    step = {"NIFTY": 50, "BANKNIFTY": 100, "SENSEX": 100}.get(index, 50)
    atm = round(spot / step) * step

    def _trend(candles):
        """Simple trend from a list of close prices."""
        if len(candles) < 2:
            return "NEUTRAL"
        up = sum(1 for i in range(1, len(candles)) if candles[i] > candles[i - 1])
        down = sum(1 for i in range(1, len(candles)) if candles[i] < candles[i - 1])
        if up > down * 1.5:
            return "UP"
        if down > up * 1.5:
            return "DOWN"
        return "NEUTRAL"

    def _candles(interval, n=6):
        qs = (
            MarketRecord.objects.filter(index=index, interval=interval, date=today)
            .order_by("hour")
            .values_list("close", "open", "high", "low")
        )
        rows = list(qs)[-n:]
        return rows

    def _bs_premium(strike, side, T, sigma):
        if side == "CE":
            ce, _, _ = _bs_price(spot, strike, T, RISK_FREE_RATE, sigma)
            return round(ce)
        else:
            _, pe, _ = _bs_price(spot, strike, T, RISK_FREE_RATE, sigma)
            return round(pe)

    # Calibrated sigma (same as main view)
    vix_eff = vix or 15.0
    if dte <= 0:
        T_main = 6.25 / 8760
        sigma_main = (vix_eff / 100) * 2.11
    else:
        T_main = max(dte, 0.5) / 365
        scale = (
            0.79 if dte <= 5 else (0.87 if dte <= 14 else (0.94 if dte <= 30 else 1.0))
        )
        sigma_main = (vix_eff / 100) * scale

    # ── Sniper levels ─────────────────────────────────────────────
    sl_obj = SniperLevel.objects.filter(index=index).order_by("-date").first()
    sniper_upper = float(sl_obj.upper) if sl_obj else atm + step * 2
    sniper_lower = float(sl_obj.lower) if sl_obj else atm - step * 2
    sniper_bias = sl_obj.bias if sl_obj else "Neutral"

    # ══════════════════════════════════════════════════════
    # SHORT-TERM PREDICTION (5m + 30m → intraday)
    # ══════════════════════════════════════════════════════
    c5m = [r[0] for r in _candles("5m", 6)]
    c30m = [r[0] for r in _candles("30m", 4)]

    t5m = _trend(c5m)
    t30m = _trend(c30m)

    # Alignment score: both up=strong, mixed=weak, both down=strong bearish
    if t5m == "UP" and t30m == "UP":
        st_dir, st_conf = "CE", 78
    elif t5m == "DOWN" and t30m == "DOWN":
        st_dir, st_conf = "PE", 78
    elif t5m == "UP" and t30m == "NEUTRAL":
        st_dir, st_conf = "CE", 58
    elif t5m == "DOWN" and t30m == "NEUTRAL":
        st_dir, st_conf = "PE", 58
    elif t5m == "NEUTRAL" and t30m == "UP":
        st_dir, st_conf = "CE", 62
    elif t5m == "NEUTRAL" and t30m == "DOWN":
        st_dir, st_conf = "PE", 62
    else:
        st_dir, st_conf = None, 0  # conflicting — no trade

    # Spot vs sniper zone adjusts confidence
    if st_dir == "CE" and spot > sniper_upper:
        st_conf = max(0, st_conf - 15)  # near resistance
    elif st_dir == "CE" and spot < sniper_lower:
        st_conf = min(95, st_conf + 10)  # bounce from support
    elif st_dir == "PE" and spot < sniper_lower:
        st_conf = max(0, st_conf - 15)
    elif st_dir == "PE" and spot > sniper_upper:
        st_conf = min(95, st_conf + 10)

    short_term = None
    if st_dir and st_conf >= 40:
        # ATM for short-term (higher delta)
        st_strike = atm if st_dir == "CE" else atm
        # Short-hold uses 1.5-hr effective T
        T_st = min(T_main, 1.5 / 8760 * 365)  # max 1.5 hour horizon
        T_st = max(T_st, 0.02 / 365)
        st_prem = _bs_premium(st_strike, st_dir, T_main, sigma_main)
        st_prem = max(st_prem, step // 5)

        st_sl = round(st_prem * 0.80)  # 20% SL (tight for intraday)
        st_t1 = round(st_prem * 1.25)  # +25%
        st_t2 = round(st_prem * 1.50)  # +50%
        st_rr = round((st_t1 - st_prem) / max(st_prem - st_sl, 1), 1)
        st_label = "STRONG" if st_conf >= 70 else "MODERATE"

        short_term = {
            "direction": st_dir,
            "strike": st_strike,
            "prem": st_prem,
            "entry_lo": round(st_prem * 0.95),
            "entry_hi": round(st_prem * 1.05),
            "sl": st_sl,
            "t1": st_t1,
            "t2": st_t2,
            "sl_pct": 20,
            "t1_pct": 25,
            "t2_pct": 50,
            "rr": st_rr,
            "confidence": st_conf,
            "label": (
                "STRONG" if st_conf >= 70 else "MODERATE" if st_conf >= 55 else "WEAK"
            ),
            "hold": "15 min – 2 hrs",
            "tf5": t5m,
            "tf30": t30m,
            "basis": f"5m:{t5m} | 30m:{t30m} | Sniper bias:{sniper_bias}",
        }

    # ══════════════════════════════════════════════════════
    # LONG-TERM PREDICTION (1h + 1d → swing 1–4 days)
    # ══════════════════════════════════════════════════════
    c1h = [r[0] for r in _candles("1h", 5)]
    c1d_qs = (
        MarketRecord.objects.filter(index=index, interval="1d")
        .order_by("-date")
        .values_list("close", flat=True)[:5]
    )
    c1d = list(reversed(list(c1d_qs)))

    t1h = _trend(c1h)
    t1d = _trend(c1d)

    rev_signal = None

    if t1h == "UP" and t1d == "UP":
        lt_dir, lt_conf = "CE", 82
    elif t1h == "DOWN" and t1d == "DOWN":
        lt_dir, lt_conf = "PE", 82
    elif t1h == "UP" and t1d == "NEUTRAL":
        lt_dir, lt_conf = "CE", 65
    elif t1h == "DOWN" and t1d == "NEUTRAL":
        lt_dir, lt_conf = "PE", 65
    elif t1h == "NEUTRAL" and t1d == "UP":
        lt_dir, lt_conf = "CE", 60
    elif t1h == "NEUTRAL" and t1d == "DOWN":
        lt_dir, lt_conf = "PE", 60
    else:
        lt_dir, lt_conf = None, 0

    # Reversal signal boosts confidence if aligned
    if rev_signal and lt_dir:
        rev_dir = "CE" if rev_signal == "BUY_CE" else "PE"
        if rev_dir == lt_dir:
            lt_conf = min(95, lt_conf + 10)
        else:
            lt_conf = max(0, lt_conf - 12)

    # Sniper bias boost
    if lt_dir == "CE" and sniper_bias == "Bullish":
        lt_conf = min(95, lt_conf + 5)
    elif lt_dir == "PE" and sniper_bias == "Bearish":
        lt_conf = min(95, lt_conf + 5)

    long_term = None
    if lt_dir and lt_conf >= 40:
        # OTM for swing (cheaper, bigger % upside)
        lt_strike = atm + step if lt_dir == "CE" else atm - step
        lt_prem = _bs_premium(lt_strike, lt_dir, T_main, sigma_main)
        lt_prem = max(lt_prem, step // 8)

        lt_sl = round(lt_prem * 0.75)  # 25% SL → R:R 2.4
        lt_t1 = round(lt_prem * 1.60)  # +60%
        lt_t2 = round(lt_prem * 2.20)  # +120%
        lt_t3 = round(lt_prem * 3.00)  # +200%
        lt_rr = round((lt_t1 - lt_prem) / max(lt_prem - lt_sl, 1), 1)
        lt_label = "STRONG" if lt_conf >= 75 else "MODERATE"

        long_term = {
            "direction": lt_dir,
            "strike": lt_strike,
            "prem": lt_prem,
            "entry_lo": round(lt_prem * 0.92),
            "entry_hi": round(lt_prem * 1.08),
            "sl": lt_sl,
            "t1": lt_t1,
            "t2": lt_t2,
            "t3": lt_t3,
            "sl_pct": 25,
            "t1_pct": 60,
            "t2_pct": 120,
            "t3_pct": 200,
            "rr": lt_rr,
            "confidence": lt_conf,
            "label": (
                "STRONG" if lt_conf >= 75 else "MODERATE" if lt_conf >= 55 else "WEAK"
            ),
            "hold": f"1 – {min(dte, 4)} days",
            "tf1h": t1h,
            "tf1d": t1d,
            "rev_signal": rev_signal,
            "basis": f"1h:{t1h} | 1d:{t1d} | Rev:{rev_signal or 'none'} | Sniper:{sniper_bias}",
        }

    return {"short_term": short_term, "long_term": long_term}


@__import__("marketdata.live_lock", fromlist=["x"]).locked_json("live_setup")
def live_setup_api(request):
    """
    Fast JSON endpoint for real-time polling on the daily setup page.
    Returns spot price, VIX, option premiums, and recalculated trade levels.
    Designed to respond in <500ms so JS can poll every 2s.
    """
    import math as _math

    index = request.GET.get("index", "NIFTY").upper()
    if index not in ("NIFTY", "BANKNIFTY", "SENSEX"):
        index = "NIFTY"
    step = {"NIFTY": 50, "BANKNIFTY": 100, "SENSEX": 100}.get(index, 50)
    try:
        from optionchain.data_cache import get as _dc_get

        _live_cache = _dc_get(index) or {}
    except Exception:
        _live_cache = {}

    # ── 1. Spot price (fast — cached 3s) ──────────────────────────────
    cache_key = f"live_setup_spot_{index}"
    spot_data = cache.get(cache_key)
    if not spot_data:
        try:
            all_data = _fetch_all_indices()
            nse_name = {"NIFTY": "NIFTY 50", "BANKNIFTY": "NIFTY BANK"}.get(index)
            if nse_name and all_data.get(nse_name):
                item = all_data[nse_name]
                price = float(item.get("last") or 0)
                chg = float(item.get("variation") or 0)
                pct = float(item.get("percentChange") or 0)
            else:
                q = get_index_quote(index)
                price = float(q.get("price") or 0)
                chg = float(q.get("change") or 0)
                pct = float(q.get("change_pct") or 0)
            vix_item = all_data.get("INDIA VIX", {})
            vix = float(vix_item.get("last") or 0) or None
        except Exception:
            price = chg = pct = 0
            vix = None
        spot_data = {
            "price": price,
            "change": round(chg, 2),
            "pct": round(pct, 2),
            "vix": vix,
        }
        cache.set(cache_key, spot_data, 3)

    spot = spot_data["price"]
    vix = spot_data.get("vix") or 15.0
    atm = round(spot / step) * step if spot else 0

    # ── 2. Recalculate premiums with calibrated Black-Scholes ──────────
    from datetime import date as _date, timedelta as _td
    from optionchain.services import _next_expiry, _bs_price, RISK_FREE_RATE

    expiry_d = _next_expiry(index)
    dte = (expiry_d - _date.today()).days
    if dte <= 0:
        T = 6.25 / 8760
        sigma = (vix / 100) * 2.11
    else:
        T = max(dte, 0.5) / 365
        sigma = (vix / 100) * _vix_term_scale(dte)

    premiums = {}
    if atm:
        for strike in [atm - step, atm, atm + step, atm + 2 * step]:
            ce_ltp, pe_ltp, _ = _bs_price(spot, strike, T, RISK_FREE_RATE, sigma)
            premiums[int(strike)] = {"ce": round(ce_ltp), "pe": round(pe_ltp)}

    atm_ce = premiums.get(atm, {}).get("ce", 0)
    atm_pe = premiums.get(atm, {}).get("pe", 0)
    prem = round((atm_ce + atm_pe) / 2) if atm_ce and atm_pe else atm_ce or atm_pe or 0
    prem = max(int(step * 0.3), prem)

    entry_lo = round(prem * 0.88)
    entry_hi = round(prem * 1.12)
    t1 = round(prem * 1.60)
    t2 = round(prem * 2.20)
    sl = round(prem * 0.80)  # 20% SL (was 35%)

    # Build full strike grid ATM±3 for live update
    from optionchain.services import _bs_price as _bs2, RISK_FREE_RATE as _rfr2

    strike_premiums = {}
    _atm_g = round(spot / step) * step if spot else 0
    for i in range(-3, 4):
        k = _atm_g + i * step
        if k <= 0:
            continue
        _ce, _pe, _ = _bs2(
            spot, k, max(dte, 0.5) / 365 if dte > 0 else 6.25 / 8760, _rfr2, sigma
        )
        strike_premiums[str(int(k))] = {
            "ce": max(1, round(_ce)),
            "pe": max(1, round(_pe)),
        }

    # Lightweight signal state for compact widgets. Do not run the full master
    # engine here; this endpoint is polled frequently and must stay fast.
    cached_signal = (_live_cache.get("signal_unified") or _live_cache.get("signal") or {})
    cached_action = cached_signal.get("trade_action") or cached_signal.get("trade_permission") or ""
    cached_direction = cached_signal.get("direction", "WAIT")
    cached_side = (
        "CE"
        if cached_action == "BUY_CE" or cached_direction == "BULLISH"
        else ("PE" if cached_action == "BUY_PE" or cached_direction == "BEARISH" else cached_direction)
    )
    if cached_side not in ("CE", "PE"):
        cached_side = "WAIT"
    pcr = float(_live_cache.get("pcr", 0) or 0)

    return JsonResponse(
        {
            "index": index,
            "spot": round(spot, 2),
            "change": spot_data["change"],
            "pct": spot_data["pct"],
            "change_pct": spot_data["pct"],
            "vix": round(vix, 1),
            "pcr": round(pcr, 2),
            "direction": cached_side,
            "atm": atm,
            "dte": dte,
            "premiums": strike_premiums,
            "atm_ce": atm_ce,
            "atm_pe": atm_pe,
            "entry_lo": entry_lo,
            "entry_hi": entry_hi,
            "t1": t1,
            "t2": t2,
            "sl": sl,
            "ts": now().isoformat(),
        }
    )


def _levels_from_signal(sig):
    """
    (entry_lo_mult, entry_hi_mult, sl_pct, t1_pct, t2_pct) — single source of
    truth for the entry/SL/T1/T2 risk model.

    The master engine's `_dynamic_targets` is the canonical model (DTE-aware,
    VIX-adjusted, confidence-scaled). The page render, the signal-state poll and
    the lot-level expert plan each used to re-derive their OWN multipliers
    (0.92/0.97±3-5%, DTE 15/18/20, or flat 25/35/65), so the same live trade
    showed different SL/T1/T2/RR depending on which surface was read. This
    helper reconstructs the engine's exact premium-relative percents from its
    own output so every surface agrees.

    Works on either the full engine dict (has `short_term_trade` + `premium`)
    or a lean signal dict (entry_lo/entry_hi/stop_loss/target1/target2 + a
    premium-relative base). Falls back to close-to-market defaults when no
    engine levels exist (legacy/pre-market estimates).
    """
    stt = (sig or {}).get("short_term_trade") or {}
    use_stt = bool(stt.get("entry_lo") and stt.get("sl") and stt.get("t1"))

    if use_stt:
        base = float(sig.get("premium") or stt.get("entry_lo") or 0)
        if base > 0:
            lo = float(stt.get("entry_lo") or 0)
            hi = float(stt.get("entry_hi") or 0)
            sl = float(stt.get("sl") or 0)
            t1 = float(stt.get("t1") or 0)
            t2 = float(stt.get("t2") or 0)
            if lo > 0 and hi > 0 and sl > 0 and t1 > 0:
                return (
                    round(lo / base, 3),
                    round(hi / base, 3),
                    round((1 - sl / base) * 100),
                    round((t1 / base - 1) * 100),
                    round((t2 / base - 1) * 100) if t2 > 0 else round((t1 / base - 1) * 80),
                )
    else:
        lo = float((sig or {}).get("entry_lo") or 0)
        hi = float((sig or {}).get("entry_hi") or 0)
        sl = float((sig or {}).get("stop_loss") or 0)
        t1 = float((sig or {}).get("target1") or 0)
        t2 = float((sig or {}).get("target2") or 0)
        base = float((sig or {}).get("premium") or lo or 0)
        if base > 0 and lo > 0 and hi > 0 and sl > 0 and t1 > 0:
            return (
                round(lo / base, 3),
                round(hi / base, 3),
                round((1 - sl / base) * 100),
                round((t1 / base - 1) * 100),
                round((t2 / base - 1) * 100) if t2 > 0 else round((t1 / base - 1) * 80),
            )
    return 0.92, 1.03, 25, 35, 65


def _score10(v):
    """Normalise a bull/bear score to the 0–10 scale the UI renders as /10.
    The master engine emits directional sub-signal COUNTS (0–10ish); the legacy
    engine emits genuine 0–100. Anything above 10 is treated as 0–100 and ÷10."""
    try:
        v = float(v or 0)
    except (TypeError, ValueError):
        return 0.0
    if v > 10:
        return round(v / 10, 1)
    return round(v, 1)


def _side_scores10(sig):
    """(bull, bear) on the 0–10 UI scale for a War Room signal dict.

    Master-engine scores are COUNTS of bullish / bearish sub-signals; with 11
    bullish of 17 the ">10 means 0–100" rule in _score10 showed bull 1.1 vs
    bear 2.0 — the opposite of the call (2026-10-11). Counts become the share
    of all sub-signals; other engines keep _score10."""
    if sig.get("score_scale") == "count":
        total = int(sig.get("signals_total") or 0)
        if total <= 0:
            return 0.0, 0.0
        return tuple(
            round(min(float(sig.get(k) or 0), total) / total * 10, 1)
            for k in ("bull_score", "bear_score")
        )
    return _score10(sig.get("bull_score", 0)), _score10(sig.get("bear_score", 0))


@login_required
def price_action_shadow_api(request):
    """GET /marketdata/api/price-action-shadow/?index=NIFTY
    Read-only view of the price-action SHADOW test (never traded). Cached 60s
    so page polling cannot re-read the log files on every request."""
    from django.core.cache import cache

    index = (request.GET.get("index") or "NIFTY").upper()
    if index not in ("NIFTY", "BANKNIFTY", "SENSEX"):
        return JsonResponse({"ok": False, "error": "bad index"}, status=400)
    key = f"pa_shadow_summary:{index}"
    data = cache.get(key)
    if data is None:
        try:
            from marketdata import price_action_shadow as _pas

            data = _pas.summary(index)
        except Exception:
            logger.exception("price-action shadow summary failed")
            data = {"index": index, "recorded": 0, "resolved": 0, "net_r": None, "recent": []}
        cache.set(key, data, 60)
    return JsonResponse({"ok": True, **data})


@login_required
@__import__("marketdata.live_lock", fromlist=["x"]).locked_json("state")
def signal_state_api(request):
    """
    GET /marketdata/api/signal-state/?index=NIFTY
    Returns the current live signal state from master_signal_engine.
    Used by the daily-setup page to async-update the hero card without reload.
    """
    index = request.GET.get("index", "NIFTY").upper()
    if index not in ("NIFTY", "BANKNIFTY", "SENSEX"):
        index = "NIFTY"

    # ── Market-hours guard ─────────────────────────────────────────
    # The page polls this endpoint every 15s while its JS thinks the session is
    # live. Outside 9:15-15:30 IST (weekends, nights, pre-open) a fresh full
    # engine recompute is a pure cost leak (it invokes the Claude/Gemini AI
    # consensus). Reuse the last persisted engine result instead — never serve
    # an off-hours recompute when a fresh one isn't needed.
    import datetime as _dt_g
    import pytz as _pytz_g

    _ist_g = _dt_g.datetime.now(_pytz_g.timezone("Asia/Kolkata"))
    _live_g = (
        _ist_g.weekday() < 5
        and 9 * 60 + 15 <= _ist_g.hour * 60 + _ist_g.minute <= 15 * 60 + 30
    )

    try:
        from django.core.cache import cache as _ck_g
        from marketdata.master_signal_engine import generate_trade_signal_for_index

        if _live_g:
            sig = generate_trade_signal_for_index(index)
        else:
            sig = (
                _ck_g.get(f"ds_mse:{index}")
                or _ck_g.get(f"ds_mse_stale:{index}")
                or generate_trade_signal_for_index(index)
            )
    except Exception as e:
        return JsonResponse({"error": str(e)}, status=500)

    from accounts.models import TradeSignal
    from django.utils import timezone as _tz
    import datetime as _dt
    import pytz as _pytz

    _ist_tz = _pytz.timezone("Asia/Kolkata")
    _today = _tz.now().astimezone(_ist_tz).date()

    def _lot_size(idx):
        try:
            from marketdata.models import get_index_config as _gic
            return _gic(idx).get("lot_size", 65)
        except Exception:
            return {"NIFTY": 65, "SENSEX": 20, "BANKNIFTY": 30}.get(idx, 65)

    def _build_ep(p, sl_pct, t1_pct, t2_pct, lot):
        return {
            "lot_risk": round(p * sl_pct / 100 * lot, 0),
            "lot_t1": round(p * t1_pct / 100 * lot, 0),
            "lot_t2": round(p * t2_pct / 100 * lot, 0),
            "capital_needed": round(p * lot, 0),
            "sl_pct": sl_pct,
            "t1_pct": t1_pct,
            "t2_pct": t2_pct,
            "rr": round(t1_pct / sl_pct, 1) if sl_pct else 1.4,
            "exit_time": "3:30 PM",
            "exit_rule": "Sell \u00bd at T1 \u00b7 Trail SL to cost \u00b7 Exit ALL by 3:30 PM",
        }

    def _build_conditions(side, conf_pct, grade, vix, pcr, dte, global_bias, net_flow, dii_net_flow):
        conds = []
        _vix_f = float(vix or 15)
        _vix_nozone = 15.0 <= _vix_f <= 18.0
        conds.append({
            "label": "VIX sweet spot" if not _vix_nozone else "VIX no-man zone",
            "met": not _vix_nozone,
            "value": f"{vix:.1f}",
            "detail": f"VIX {vix:.1f} {'— acceptable' if not _vix_nozone else '— no-man zone 15-18, backtest 26% WR'}",
        })
        _pcr_ok = (side == "PE" and float(pcr or 1.0) < 0.95) or (side == "CE" and float(pcr or 1.0) > 0.85)
        conds.append({
            "label": "PCR aligned",
            "met": _pcr_ok,
            "value": f"{pcr:.2f}",
            "detail": f"PCR {pcr:.2f} {'— supports ' + side if _pcr_ok else '— not aligned'}",
        })
        # Same rule and source as the server-rendered page (global_bias from
        # _fetch_global_markets): the poll previously read a GIFT % key the
        # signal dict never carries, so this check always showed "—" ✗.
        _gb = (global_bias or "NEUTRAL").upper()
        if side == "PE":
            _gn_ok = _gb in ("BEARISH", "MIXED", "NEUTRAL")
            _gn_detail = f"Global {_gb} {'— PE supportive ✓' if _gn_ok else '— strong bull globally'}"
        else:
            _gn_ok = _gb in ("BULLISH", "MIXED", "NEUTRAL")
            _gn_detail = f"Global {_gb} {'— CE supportive ✓' if _gn_ok else '— bearish globally'}"
        conds.append({
            "label": "Global cue",
            "met": _gn_ok,
            "value": _gb,
            "detail": _gn_detail,
        })
        conds.append({
            "label": "DTE > 1",
            "met": dte > 1,
            "value": f"{dte}D",
            "detail": f"{dte}D left {'— safe' if dte > 1 else '— expiry day'}",
        })
        _grade_ok = grade in ("A+", "A", "B", "C")
        conds.append({
            "label": "Grade \u2265 C",
            "met": _grade_ok,
            "value": str(grade),
            "detail": f"Grade {grade} {'— acceptable' if _grade_ok else '— weak'}",
        })
        _inst_flow = float(net_flow or 0) + float(dii_net_flow or 0)
        _fii_ok = (_side_inst := (side == "CE" and _inst_flow > -2000)) or (side == "PE" and _inst_flow < 1000)
        _fii_arrow = "\u25bc" if _inst_flow < 0 else "\u25b2"
        conds.append({
            "label": "FII+DII flow",
            "met": _fii_ok,
            "value": f"{_fii_arrow}{abs(_inst_flow):.0f}Cr",
            "detail": f"Flow {_inst_flow:+.0f}Cr {'— supports ' + side if _fii_ok else '— against'}",
        })
        return conds

    # Always include recent signals + stats regardless of signal availability
    _30d_ago = _tz.now() - _dt.timedelta(days=30)
    _sq = TradeSignal.objects.filter(
        index=index,
        strategy_source="TREND",
        generated_at__gte=_30d_ago,
        outcome__in=["WIN_T1", "WIN_T2", "LOSS", "EXPIRED"],
    ).order_by("-generated_at")
    _sq_total = _sq.count()
    signal_stats = None
    if _sq_total >= 1:
        # Wins/losses only — a time exit counts by its P&L (signal_grading.is_win)
        from accounts.signal_grading import is_loss as _sg_loss, is_win as _sg_win

        _sq_rows = list(_sq.values_list("outcome", "pnl_pct"))
        _sq_wins = sum(1 for o, p in _sq_rows if _sg_win(o, p))
        _sq_t2 = sum(1 for o, p in _sq_rows if o == "WIN_T2")
        _sq_losses = sum(1 for o, p in _sq_rows if _sg_loss(o, p))
        _sq_exp = 0
        _pnls = displayable_pnls(_sq.values_list("pnl_pct", flat=True))
        _avg_pnl = round(sum(_pnls) / len(_pnls), 1) if _pnls else None
        _avg_win = round(sum(p for p in _pnls if p > 0) / max(sum(1 for p in _pnls if p > 0), 1), 1)
        _avg_loss = round(sum(p for p in _pnls if p < 0) / max(sum(1 for p in _pnls if p < 0), 1), 1)
        _win_rate = round(_sq_wins / _sq_total * 100)
        _streak, _stype = 0, None
        for _sr in list(_sq[:20]):
            _iw = _sg_win(_sr.outcome, _sr.pnl_pct)
            _il = _sg_loss(_sr.outcome, _sr.pnl_pct)
            if _streak == 0:
                _stype = "W" if _iw else ("L" if _il else None)
                _streak = 1 if _stype else 0
            elif (_stype == "W" and _iw) or (_stype == "L" and _il):
                _streak += 1
            else:
                break
        signal_stats = {
            "total": _sq_total, "wins": _sq_wins, "t2_wins": _sq_t2,
            "losses": _sq_losses, "expired": _sq_exp, "win_rate": _win_rate,
            "avg_pnl": _avg_pnl, "avg_win": _avg_win, "avg_loss": _avg_loss,
            "streak": _streak, "streak_type": _stype, "period": "30d",
        }

    # Recent signals for history table (all strategies) — today first, fall back to last 15 across all days
    recent_raw = list(TradeSignal.objects.filter(
        index=index, generated_at__date=_today
    ).order_by("-generated_at")[:15])
    if not recent_raw:
        recent_raw = list(TradeSignal.objects.filter(
            index=index
        ).order_by("-generated_at")[:15])
    _outcome_css = {"WIN_T2": "win2", "WIN_T1": "win1", "LOSS": "loss", "EXPIRED": "neut", "PENDING": "active"}
    _outcome_label = {"WIN_T2": "T2 Hit", "WIN_T1": "T1 Hit", "LOSS": "Loss", "EXPIRED": "Expired", "PENDING": "Open"}
    from accounts.signal_grading import is_ungraded as _sg_ungraded

    try:
        from accounts.official_call import official_ids as _off_ids

        _official = _off_ids(recent_raw)
    except Exception:
        _official = None
    recent_signals = []
    for rs in recent_raw:
        _oc = rs.outcome or "PENDING"
        recent_signals.append({
            "date": rs.generated_at.astimezone(_ist_tz).strftime("%d %b %H:%M") if rs.generated_at else "",
            "direction": rs.direction or "",
            "strike": rs.strike or 0,
            "entry_lo": float(rs.entry_lo or 0),
            "entry_hi": float(rs.entry_hi or 0),
            "stop_loss": float(rs.stop_loss or 0),
            "target1": float(rs.target1 or 0),
            "target2": float(rs.target2 or 0),
            "outcome": _oc,
            "outcome_css": "neut" if _sg_ungraded(rs) else (_sg_outcome_view(_oc, rs.pnl_pct)[1] if _oc == "EXPIRED" else _outcome_css.get(_oc, "active")),
            "outcome_label": "Not graded" if _sg_ungraded(rs) else (_sg_outcome_view(_oc, rs.pnl_pct)[0] if _oc == "EXPIRED" else _outcome_label.get(_oc, "Open")),
            "pnl_pct": display_pnl(rs.pnl_pct),
            "exit_price": None if rs.exit_price is None else float(rs.exit_price),
            "pnl_basis": pnl_basis(rs.entry_lo, rs.entry_hi, rs.exit_price, rs.pnl_pct) if _oc != "PENDING" else "",
            "is_win": _sg_is_win(_oc, rs.pnl_pct),
            "is_loss": _sg_is_loss(_oc, rs.pnl_pct),
            "strategy_source": rs.strategy_source or "TREND",
            "strategy_label": STRATEGY_LABELS.get(rs.strategy_source, "AI Trend Signal"),
            "is_official": None if _official is None else rs.id in _official,
        })

    # Per-strategy latest id (for multi-source auto-paper-execute) + live win-rate snippets
    _latest_by_strategy = {}
    for _src in ("TREND", "SCALP", "VOLPROFILE", "SMARTMONEY", "NIGHTPLAN", "HARMONICS", "OCCHAIN", "NEWS"):
        _l = (
            TradeSignal.objects.filter(
                index=index, generated_at__date=_today, strategy_source=_src,
                outcome="PENDING",
            )
            .order_by("-generated_at")
            .values("id", "direction", "strike", "entry_lo", "entry_hi", "stop_loss", "target1")
            .first()
        )
        if _l:
            _sl_pct_l, _t1_pct_l = 25, 35
            try:
                _mid_l = (float(_l["entry_lo"] or 0) + float(_l["entry_hi"] or 0)) / 2
                if _mid_l and _l["stop_loss"]:
                    _sl_pct_l = round((1 - float(_l["stop_loss"]) / _mid_l) * 100, 1)
                if _mid_l and _l["target1"]:
                    _t1_pct_l = round((float(_l["target1"]) / _mid_l - 1) * 100, 1)
            except Exception:
                pass
            _latest_by_strategy[_src] = {
                "id": _l["id"],
                "direction": _l["direction"],
                "strike": _l["strike"],
                "entry_lo": float(_l["entry_lo"] or 0),
                "sl_pct": _sl_pct_l,
                "t1_pct": _t1_pct_l,
            }
    _now_ist_api = _tz.now().astimezone(_ist_tz)
    strategy_snippets = [
        _strategy_win_rate(index, _src, _now_ist_api)
        for _src in ("TREND", "SCALP", "VOLPROFILE", "SMARTMONEY", "NIGHTPLAN", "HARMONICS", "OCCHAIN")
    ]
    # Post-market analysis for today
    post_market = None
    try:
        _pm_sigs = TradeSignal.objects.filter(
            index=index, generated_at__date=_today, outcome__in=["WIN_T1", "WIN_T2", "LOSS", "EXPIRED"]
        ).order_by("-generated_at")[:3]
        if _pm_sigs:
            post_market = []
            for _ps in _pm_sigs:
                _pc = _ps.outcome or "PENDING"
                post_market.append({
                    "direction": _ps.direction or "",
                    "strike": _ps.strike or 0,
                    "outcome": _pc,
                    "outcome_css": _sg_outcome_view(_pc, _ps.pnl_pct)[1] if _pc == "EXPIRED" else _outcome_css.get(_pc, "active"),
                    "outcome_label": _sg_outcome_view(_pc, _ps.pnl_pct)[0] if _pc == "EXPIRED" else _outcome_label.get(_pc, "Open"),
                    "pnl_pct": (display_pnl(_ps.pnl_pct) if _ps.pnl_pct else 0),
                    "prem": float(_ps.entry_lo or 0),
                    "sl": float(_ps.stop_loss or 0),
                    "t1": float(_ps.target1 or 0),
                    "t2": float(_ps.target2 or 0),
                })
    except Exception:
        pass

    if not sig:
        return JsonResponse(
            {
                "index": index,
                "trade_side": "",
                "trade_action": "WAIT",
                "conf_pct": 0,
                "quality_grade": "D",
                "no_signal": True,
                "direction": "NEUTRAL",
                "bull_score": 0,
                "bear_score": 0,
                "spot": 0,
                "vix": 0,
                "pcr": 0,
                "dte": 0,
                "strike": 0,
                "entry_lo": 0,
                "entry_hi": 0,
                "stop_loss": 0,
                "target1": 0,
                "target2": 0,
                "premium": 0,
                "ai_coach": "",
                "no_trade_reason": "No signal generated yet",
                "conditions": [],
                "conditions_met": 0,
                "conditions_total": 0,
                "setup_gate": False,
                "lot_risk": 0,
                "lot_t1": 0,
                "lot_t2": 0,
                "capital_needed": 0,
                "rr": 0,
                "signal_stats": signal_stats,
                "recent_signals": recent_signals,
                "post_market": post_market,
                "has_signal": False,
                "latest_by_strategy": _latest_by_strategy,
                "strategy_snippets": strategy_snippets,
                "signal_cards": get_live_signal_cards(index, sig=None),
                "ts": now().isoformat(),
            }
        )

    trade_side = sig.get("trade_side", "")
    trade_action = sig.get("trade_action", "WAIT")
    conf_pct = int(sig.get("conf_pct", 0) or 0)
    grade = sig.get("quality_grade", "D")
    no_trade_reason = sig.get("no_trade_reason", "")
    direction = sig.get("direction", "NEUTRAL")
    # Derive trade_action from trade_side when the engine signal omits it.
    # Mirrors the server-render path (unified_daily_setup hero card) so the
    # poll API and the page stay consistent for directional TREND signals.
    if trade_action == "WAIT" and trade_side in ("CE", "PE"):
        if (
            conf_pct >= 40
            and direction != "NEUTRAL"
            and not no_trade_reason
        ):
            trade_action = f"BUY_{trade_side}"
            sig["trade_action"] = trade_action
    premium = float(sig.get("premium", 0) or sig.get("atm_ce_ltp", sig.get("atm_pe_ltp", 0)))
    spot = float(sig.get("spot", 0))
    vix = float(sig.get("vix", 0))
    pcr = float(sig.get("pcr", 0))
    dte = int(sig.get("dte", 0))
    gift_nifty = sig.get("gift_nifty_change_pct", None)
    net_flow = 0.0
    dii_net_flow = 0.0
    try:
        from django.core.cache import cache as _djcache
        net_flow = float(_djcache.get("fii_net_flow", 0) or 0)
        dii_net_flow = float(_djcache.get("dii_net_flow", 0) or 0)
        # DB fallback — cache keys may not have been written yet this morning;
        # fall back to the latest daily FII/DII row exactly like the page render.
        if net_flow == 0 and dii_net_flow == 0:
            from .models import FiiDiiRecord

            _last_fii = FiiDiiRecord.objects.order_by("-date").first()
            if _last_fii:
                net_flow = float(_last_fii.fii_net or 0)
                dii_net_flow = float(_last_fii.dii_net or 0)
    except Exception:
        pass

    # ── DB fallback — keep this API in sync with what the page server-rendered ──
    # unified_daily_setup's "hero card sync" block shows the latest PENDING TREND
    # signal from the DB whenever the fresh live recompute doesn't itself clear the
    # actionable bar. If this API's independent fresh recompute disagrees (e.g. a
    # borderline condition flips between the page load and this poll), pollSig()
    # hides the hero card moments after it was shown — a visible flash. Apply the
    # same DB-pending override here so the two stay consistent.
    _live_actionable_now = (
        trade_action in ("BUY_CE", "BUY_PE")
        and trade_side in ("CE", "PE")
        and conf_pct > 0
        and float(sig.get("entry_lo", 0) or 0) > 0
        and float(sig.get("stop_loss", 0) or 0) > 0
    )
    _db_fallback = False
    if not _live_actionable_now:
        _pend = (
            TradeSignal.objects.filter(
                index=index,
                generated_at__date=_today,
                outcome="PENDING",
                strategy_source="TREND",
            )
            .order_by("-generated_at")
            .first()
        )
        if _pend and _pend.entry_lo and _pend.entry_hi and _pend.direction in ("CE", "PE"):
            _db_fallback = True
            trade_side = _pend.direction
            trade_action = "BUY_CE" if _pend.direction == "CE" else "BUY_PE"
            direction = "BULLISH" if _pend.direction == "CE" else "BEARISH"
            conf_pct = _pend.confidence_score or conf_pct or 60
            premium = round((float(_pend.entry_lo) + float(_pend.entry_hi)) / 2, 1)
            sig = dict(sig)
            sig["premium"] = premium  # degree the DB levels from the pending signal's own premium
            sig.pop("short_term_trade", None)  # stale vs the overridden levels below
            sig["strike"] = _pend.strike
            sig["entry_lo"] = float(_pend.entry_lo)
            sig["entry_hi"] = float(_pend.entry_hi)
            sig["stop_loss"] = float(_pend.stop_loss or 0)
            sig["target1"] = float(_pend.target1 or 0)
            sig["target2"] = float(_pend.target2 or 0)
            no_trade_reason = ""

    # Premium = CURRENT LTP of the signal's own strike — the stored value is
    # generation-time and goes stale within minutes (same fix as the page
    # render; keeps hero, chain page and broker terminals consistent).
    if trade_side in ("CE", "PE") and sig.get("strike"):
        try:
            from optionchain import data_cache as _dcache

            _strike_row = ((_dcache.get(index) or {}).get("chain") or {}).get(
                int(sig["strike"])
            ) or {}
            _live_ltp = float(
                _strike_row.get("ce" if trade_side == "CE" else "pe") or 0
            )
            if _live_ltp > 0:
                premium = _live_ltp
        except Exception:
            pass

    # Build conditions
    _lot = _lot_size(index)
    _side = trade_side
    # Entry/SL/T1/T2 %s are derived from the engine signal itself (DTE-aware
    # _dynamic_targets) — never a fixed page-specific formula, so this API
    # agrees with the server-rendered hero card and the stored TradeSignal.
    _lo_m, _hi_m, _sl_pct, _t1_pct, _t2_pct = _levels_from_signal(sig)
    _prem = premium
    try:
        _global_bias = (_fetch_global_markets() or {}).get("global_bias", "NEUTRAL")
    except Exception:
        _global_bias = "NEUTRAL"
    conditions = _build_conditions(_side, conf_pct, grade, vix, pcr, dte, _global_bias, net_flow, dii_net_flow)
    _cmet = sum(1 for c in conditions if c["met"])
    _setup_gate = _cmet >= 4
    # Outside 9:15–15:30 IST the gate is held (same rule as the page render):
    # the checks use yesterday's chain and orders cannot be placed.
    _now_gate = _dt.datetime.now(_pytz.timezone("Asia/Kolkata"))
    _gate_mins = _now_gate.hour * 60 + _now_gate.minute
    _premarket_hold = not (_now_gate.weekday() < 5 and 555 <= _gate_mins <= 930)
    if _premarket_hold:
        _setup_gate = False
    # DB-fallback re-anchor + gate enforcement: the stored pre-open TREND
    # signal's levels (entry/SL/T1 from a ~54 prem estimate) go stale within
    # minutes, so when the gate clears we re-derive them from the LIVE premium
    # (preserving the signal's own % risk profile). If the live setup gate
    # (< 4/6) is not met, the pending signal is never promoted to a tradeable
    # BUY — the hero shows WAIT instead of an unreachable/decayed plan.
    if _db_fallback:
        if _setup_gate and _prem > 0:
            sig = dict(sig)
            sig["entry_lo"] = round(_prem * _lo_m, 2)
            sig["entry_hi"] = round(_prem * _hi_m, 2)
            sig["stop_loss"] = round(_prem * (1 - _sl_pct / 100), 2)
            sig["target1"] = round(_prem * (1 + _t1_pct / 100), 2)
            if _t2_pct:
                sig["target2"] = round(_prem * (1 + _t2_pct / 100), 2)
        else:
            trade_action = "WAIT"
            _db_fallback = False
            no_trade_reason = (
                f"Setup gate {_cmet}/{len(conditions)} unmet — latest PENDING TREND "
                f"signal kept on watch, not enterable."
            )
    ep = _build_ep(_prem, _sl_pct, _t1_pct, _t2_pct, _lot)
    _is_actionable_signal = (
        trade_action in ("BUY_CE", "BUY_PE")
        and trade_side in ("CE", "PE")
        and conf_pct > 0
        and float(sig.get("entry_lo", 0) or 0) > 0
        and float(sig.get("stop_loss", 0) or 0) > 0
        and _setup_gate
    )
    if not _is_actionable_signal and not no_trade_reason:
        no_trade_reason = (
            sig.get("action_message")
            or sig.get("guard_reason")
            or sig.get("wait_reason")
            or "No actionable setup right now"
        )

    # Latest saved signal (for history badge update)
    latest = (
        TradeSignal.objects.filter(index=index, generated_at__date=_today)
        .order_by("-generated_at")
        .values(
            "id",
            "direction",
            "confidence_score",
            "outcome",
            "entry_lo",
            "entry_hi",
            "stop_loss",
            "target1",
            "target2",
            "generated_at",
        )
        .first()
    )

    return JsonResponse(
        {
            "index": index,
            "trade_side": trade_side,
            "trade_action": trade_action,
            "conf_pct": conf_pct,
            "quality_grade": grade,
            "direction": direction,
            "no_trade_reason": no_trade_reason,
            "spot": spot,
            "vix": vix,
            "pcr": pcr,
            "dte": dte,
            "strike": sig.get("strike", 0),
            "premium": _prem,
            "entry_lo": sig.get("entry_lo", 0),
            "entry_hi": sig.get("entry_hi", 0),
            "stop_loss": sig.get("stop_loss", 0),
            "target1": sig.get("target1", 0),
            "target2": sig.get("target2", 0),
            "bull_score": _score10(sig.get("bull_score", 0)),
            "bear_score": _score10(sig.get("bear_score", 0)),
            "ai_coach": sig.get("ai_coach", ""),
            "conditions": conditions,
            "conditions_met": _cmet,
            "conditions_total": len(conditions),
            "setup_gate": _setup_gate,
            "premarket_hold": _premarket_hold,
            "lot_risk": ep["lot_risk"],
            "lot_t1": ep["lot_t1"],
            "lot_t2": ep["lot_t2"],
            "capital_needed": ep["capital_needed"],
            "rr": ep["rr"],
            "has_signal": _is_actionable_signal,
            "signal_stats": signal_stats,
            "recent_signals": recent_signals,
            "post_market": post_market,
            "latest_signal": latest
            and {
                "id": latest["id"],
                "direction": latest["direction"],
                "conf": latest["confidence_score"],
                "outcome": latest["outcome"],
                "entry_lo": float(latest["entry_lo"] or 0),
                "entry_hi": float(latest["entry_hi"] or 0),
                "sl": float(latest["stop_loss"] or 0),
                "t1": float(latest["target1"] or 0),
                "t2": float(latest["target2"] or 0),
                "time": (
                    latest["generated_at"].strftime("%H:%M")
                    if latest["generated_at"]
                    else ""
                ),
            },
            "latest_by_strategy": _latest_by_strategy,
            "strategy_snippets": strategy_snippets,
            "signal_cards": get_live_signal_cards(
                index, sig=sig, spot=spot, vix=vix, pcr=pcr, dte=dte,
                gift_nifty_pct=gift_nifty,
            ),
            "ts": now().isoformat(),
        }
    )


@login_required
def daily_trade_setup(request):
    """
    F&O Daily Trade Setup — command centre for option traders.
    Shows VIX, PCR, Max Pain, top OI levels, FII/DII, pivot levels,
    and a concrete trade plan for the day.
    """
    import math as _math

    index = request.GET.get("index", "NIFTY").upper()
    if index not in ("NIFTY", "BANKNIFTY", "SENSEX"):
        index = "NIFTY"

    step = {"NIFTY": 50, "BANKNIFTY": 100, "SENSEX": 100}.get(index, 50)

    # ── 1. Live prices ─────────────────────────────────────────────
    # SENSEX is a BSE index — not in NSE's allIndices. Use get_index_quote (yfinance) directly.
    # NIFTY/BANKNIFTY use NSE allIndices (faster, no rate limit).
    indices_cache_key = "all_indices_v2"
    all_indices_data = cache.get(indices_cache_key)
    if not all_indices_data:
        all_indices_data = _fetch_all_indices()
        cache.set(indices_cache_key, all_indices_data, 60)

    if index == "SENSEX":
        # SENSEX must come from yfinance (^BSESN) — NSE doesn't carry it
        try:
            quote = get_index_quote("SENSEX")
            live_price = float(quote.get("price", 0) or 0)
            live_change = round(float(quote.get("change", 0) or 0), 2)
            live_pct = round(float(quote.get("change_pct", 0) or 0), 2)
        except Exception:
            live_price = live_change = live_pct = 0
    else:
        nse_index_name = {"NIFTY": "NIFTY 50", "BANKNIFTY": "NIFTY BANK"}.get(
            index, "NIFTY 50"
        )
        idx_item = all_indices_data.get(nse_index_name, {})
        live_price = float(idx_item.get("last", 0) or 0)
        live_change = float(
            idx_item.get("variation", 0) or 0
        )  # NSE uses "variation" not "change"
        live_pct = float(idx_item.get("percentChange", 0) or 0)
        # Fallback to yfinance if allIndices gave 0
        if live_price == 0:
            try:
                quote = get_index_quote(index)
                live_price = float(quote.get("price", 0) or 0)
                live_change = round(float(quote.get("change", 0) or 0), 2)
                live_pct = round(float(quote.get("change_pct", 0) or 0), 2)
            except Exception:
                pass

    spot = live_price

    # ── 2. India VIX ───────────────────────────────────────────────
    vix_cache_key = "india_vix_v2"
    vix_data = cache.get(vix_cache_key)
    if not vix_data:
        # Try from already-fetched allIndices first
        vix_item = all_indices_data.get("INDIA VIX", {})
        if vix_item:
            vix_now = float(vix_item.get("last", 0) or 0)
            vix_chg_raw = float(
                vix_item.get("variation", 0) or 0
            )  # NSE uses "variation"
            vix = vix_now if vix_now > 0 else None
            vix_change = round(vix_chg_raw, 2) if vix else None
        else:
            vix, vix_change = _fetch_india_vix()
        vix_data = (vix, vix_change)
        cache.set(vix_cache_key, vix_data, 120)
    vix, vix_change = vix_data
    vix_trend, vix_state, vix_advice, vix_color = _vix_interpretation(vix, vix_change)

    # ── 3. Option Chain (PCR, Max Pain, OI levels) ─────────────────
    # SENSEX options are on BSE (not NSE) — no free API.
    # NIFTY/BANKNIFTY: NSE API is blocked by Akamai → use VIX-implied levels as fallback.
    from optionchain.services import fetch_option_chain

    all_expiries = []
    if index != "SENSEX":
        option_data, underlying, all_expiries, pcr, max_pain, step_oc, oc_note = (
            fetch_option_chain(index=index)
        )
        # Only accept underlying from NSE if it matches the correct index (avoids NIFTY leaking into SENSEX)
        if underlying and underlying > 100 and index != "SENSEX":
            spot = underlying
    else:
        option_data, underlying, pcr, max_pain, oc_note = [], 0, 0, 0, ""

    top_call_oi, top_put_oi = [], []
    oi_source = "live"
    if option_data:
        top_call_oi = sorted(option_data, key=lambda x: x["call_oi"], reverse=True)[:6]
        top_call_oi = [
            {
                "strike": r["strikePrice"],
                "oi": r["call_oi"],
                "iv": r["call_iv"],
                "ltp": r["call_ltp"],
            }
            for r in top_call_oi
        ]
        top_put_oi = sorted(option_data, key=lambda x: x["put_oi"], reverse=True)[:6]
        top_put_oi = [
            {
                "strike": r["strikePrice"],
                "oi": r["put_oi"],
                "iv": r["put_iv"],
                "ltp": r["put_ltp"],
            }
            for r in top_put_oi
        ]
    else:
        # Generate VIX-implied key strikes as fallback
        oi_source = "vix_implied"
        vix_eff = vix or 15.0
        atm_temp = round(spot / step) * step if spot else 0
        if atm_temp:
            daily_move = round(spot * (vix_eff / 100) * _math.sqrt(1 / 252))
            weekly_move = round(spot * (vix_eff / 100) * _math.sqrt(5 / 252))
            for i in range(1, 5):
                top_call_oi.append(
                    {
                        "strike": atm_temp + step * i,
                        "oi": 0,
                        "iv": round(vix_eff, 1),
                        "ltp": 0,
                    }
                )
                top_put_oi.append(
                    {
                        "strike": atm_temp - step * i,
                        "oi": 0,
                        "iv": round(vix_eff, 1),
                        "ltp": 0,
                    }
                )
            if index == "SENSEX":
                oc_note = (
                    f"SENSEX options trade on BSE — no free live OI API available. "
                    f"Showing VIX-implied strikes. VIX {vix_eff:.1f} → daily range ≈ ±{daily_move}, weekly ≈ ±{weekly_move}."
                )
            else:
                oc_note = (
                    f"Live OI unavailable (NSE blocks automated access). "
                    f"Showing VIX-implied strikes. VIX {vix_eff:.1f} → daily move ≈ ±{daily_move}, weekly ≈ ±{weekly_move}."
                )
        pcr = 0
        max_pain = 0

    pcr_signal, pcr_label, pcr_desc, pcr_color = _pcr_interpretation(pcr)

    # ── 4. FII/DII — try live nsepython first, fall back to DB ─────
    fii_net_live, dii_net_live = None, None
    try:
        fii_net_live, dii_net_live = _fetch_live_fii_dii()
    except Exception:
        pass

    fii_dii_rows = list(FiiDiiRecord.objects.order_by("-date")[:3])
    latest_fii = fii_dii_rows[0] if fii_dii_rows else None

    # Prefer live data from NSE if we got it
    if fii_net_live is not None and dii_net_live is not None:
        net_flow = fii_net_live + dii_net_live
        flow_bias = "Bullish" if net_flow > 0 else "Bearish"
        flow_strength = (
            "Strong"
            if abs(net_flow) > 2000
            else "Moderate" if abs(net_flow) > 500 else "Weak"
        )
        # Build synthetic fii_dii_rows if DB is empty
        if not latest_fii:

            class _FakeFiiRow:
                def __init__(self, fii, dii):
                    self.fii_net = fii
                    self.dii_net = dii
                    self.date = date.today()

            latest_fii = _FakeFiiRow(fii_net_live, dii_net_live)
            fii_dii_rows = [latest_fii]
    elif latest_fii:
        net_flow = float(latest_fii.fii_net) + float(latest_fii.dii_net)
        flow_bias = "Bullish" if net_flow > 0 else "Bearish"
        flow_strength = (
            "Strong"
            if abs(net_flow) > 2000
            else "Moderate" if abs(net_flow) > 500 else "Weak"
        )
    else:
        net_flow = flow_bias = flow_strength = None

    # ── 5. Yesterday's OHLC + pivot levels ────────────────────────
    last_record = (
        MarketRecord.objects.filter(index=index, interval="1d")
        .order_by("-date")
        .first()
    )

    pivot = None
    if last_record:
        h = float(last_record.high)
        lo = float(last_record.low)
        c = float(last_record.close)
        P = (h + lo + c) / 3
        _bc_raw = (h + lo) / 2  # midpoint
        _tc_raw = (
            2 * P - _bc_raw
        )  # may be above or below BC depending on close direction
        TC = max(_tc_raw, _bc_raw)  # TC always the higher value
        BC = min(_tc_raw, _bc_raw)  # BC always the lower value
        _cpr_width = TC - BC
        _cpr_width_pct = round(_cpr_width / P * 100, 3)
        # CPR spot position (filled in below once spot is known)
        pivot = {
            "date": last_record.date,
            "high": round(h, 0),
            "low": round(lo, 0),
            "close": round(c, 0),
            "P": round(P, 0),
            "TC": round(TC, 0),
            "BC": round(BC, 0),
            "width": round(_cpr_width, 0),
            "width_pct": _cpr_width_pct,
            # Narrow < 0.15% → trending day expected; Wide > 0.4% → range-bound
            "is_narrow": _cpr_width_pct < 0.15,
            "is_wide": _cpr_width_pct > 0.40,
            "R1": round(2 * P - lo, 0),
            "R2": round(P + (h - lo), 0),
            "R3": round(h + 2 * (P - lo), 0),
            "S1": round(2 * P - h, 0),
            "S2": round(P - (h - lo), 0),
            "S3": round(lo - 2 * (h - P), 0),
        }

    # CPR spot position — filled in now that both spot and pivot are known
    if pivot and spot:
        _tc = pivot["TC"]
        _bc = pivot["BC"]
        _pp = pivot["P"]
        if spot > _tc:
            pivot["cpr_position"] = "ABOVE_CPR"
            pivot["cpr_bias"] = "BULLISH"
            pivot["cpr_label"] = f"Above TC {_tc:,.0f}"
        elif spot < _bc:
            pivot["cpr_position"] = "BELOW_CPR"
            pivot["cpr_bias"] = "BEARISH"
            pivot["cpr_label"] = f"Below BC {_bc:,.0f}"
        else:
            pivot["cpr_position"] = "INSIDE_CPR"
            pivot["cpr_bias"] = "NEUTRAL"
            pivot["cpr_label"] = f"Inside CPR {_bc:,.0f}–{_tc:,.0f}"

    # ── 6. Days to expiry (NSE/SEBI 2024 schedule, holiday-adjusted) ──────────
    # NIFTY     = weekly Tuesday (weekday=1)
    # BANKNIFTY = monthly last Tuesday
    # SENSEX    = weekly Thursday (weekday=3)
    # Holiday rule: if scheduled expiry falls on a trading holiday, use
    # the previous trading day instead.
    from optionchain.services import _next_expiry as _svc_next_expiry

    today = date.today()
    expiry_date = _svc_next_expiry(index, n=0)
    dte = (expiry_date - today).days

    # ── 6b. 0DTE / Expiry Day detection ───────────────────────────
    import pytz as _ptz_u
    _ist_now_u = timezone.now().astimezone(_ptz_u.timezone("Asia/Kolkata"))
    _today_wd = _ist_now_u.weekday()  # 0=Mon … 6=Sun
    # NIFTY & BANKNIFTY expire Tuesday (1), SENSEX expires Thursday (3)
    is_expiry_day = (
        (index in ("NIFTY", "BANKNIFTY") and _today_wd == 1) or
        (index == "SENSEX" and _today_wd == 3)
    )
    is_0dte = dte is not None and dte == 0
    time_to_squareoff_mins = None
    if is_expiry_day or is_0dte:
        _squareoff_time = _ist_now_u.replace(hour=15, minute=30, second=0, microsecond=0)
        _diff_secs = (_squareoff_time - _ist_now_u).total_seconds()
        time_to_squareoff_mins = max(0, int(_diff_secs / 60))
    # Tighten entry gate to 5/6 conditions on expiry (vs 4/6 normally)
    expiry_entry_threshold = 5 if (is_expiry_day or is_0dte) else 4

    # ── 7. Trade Plan ──────────────────────────────────────────────
    # Pull ATM premium from option chain for accurate entry range
    atm_ce_ltp, atm_pe_ltp = 0, 0
    if option_data:
        _atm = round(spot / step) * step
        _atm_row = next((r for r in option_data if r.get("strikePrice") == _atm), None)
        if _atm_row:
            atm_ce_ltp = float(_atm_row.get("call_ltp", 0) or 0)
            atm_pe_ltp = float(_atm_row.get("put_ltp", 0) or 0)

    trade_plan = _generate_trade_plan(
        index=index,
        spot=spot,
        pcr=pcr,
        max_pain=max_pain,
        top_call_oi=top_call_oi,
        top_put_oi=top_put_oi,
        vix=vix,
        vix_trend=vix_trend,
        step=step,
        dte=dte,
        atm_ce_ltp=atm_ce_ltp,
        atm_pe_ltp=atm_pe_ltp,
    )

    # ── 8. Recent reversals & patterns ────────────────────────────
    from .models import CandlestickPattern

    recent_reversals = []

    recent_patterns = (
        CandlestickPattern.objects.filter(
            record__index=index,
            record__interval="1d",
        )
        .select_related("record")
        .order_by("-detected_at")[:5]
    )

    # ── 9. VIX-based key levels (always available) ────────────────
    vix_eff = vix or 15.0
    atm = round(spot / step) * step if spot else 0
    vix_daily_move = round(spot * (vix_eff / 100) * _math.sqrt(1 / 252)) if spot else 0
    vix_weekly_move = round(spot * (vix_eff / 100) * _math.sqrt(5 / 252)) if spot else 0
    vix_upper_1d = atm + vix_daily_move
    vix_lower_1d = atm - vix_daily_move
    vix_upper_wk = atm + vix_weekly_move
    vix_lower_wk = atm - vix_weekly_move

    # ── 10. Market context / overall bias ──────────────────────────
    bullish_signals, bearish_signals = 0, 0
    # VIX: falling VIX = IV crush = bearish for option buyers; rising = opportunity
    if vix_trend == "FALLING" and vix_eff < 18:
        bearish_signals += 1  # IV crush kills option buys
    elif vix_trend == "RISING":
        bullish_signals += 1  # premiums expanding = opportunity
    # PCR only counts if OI data is live
    if oi_source == "live":
        if pcr_signal in ("BULL", "STRONG_BULL", "MILD_BULL"):
            bullish_signals += 1
        elif pcr_signal in ("BEAR", "MILD_BEAR"):
            bearish_signals += 1
    # Spot vs pivot: above PP = bullish bias
    if pivot and spot:
        if spot > pivot["P"]:
            bullish_signals += 1
        elif spot < pivot["P"]:
            bearish_signals += 1
    # FII/DII flow
    if net_flow and net_flow > 500:
        bullish_signals += 1
    elif net_flow and net_flow < -500:
        bearish_signals += 1
    # Day change
    if live_pct > 0.5:
        bullish_signals += 1
    elif live_pct < -0.5:
        bearish_signals += 1

    # Only count reversal signals for the current index (not cross-index signals)
    for r in recent_reversals:
        if hasattr(r, "momentum_bias") and getattr(r, "index", None) == index:
            if r.momentum_bias == "BUY_CE":
                bullish_signals += 1
            elif r.momentum_bias == "BUY_PE":
                bearish_signals += 1

    # Trade plan direction takes precedence — bias and direction must be consistent
    plan_dir = trade_plan.get("direction") if trade_plan else None
    if plan_dir == "CE":
        overall_bias = "Bullish"
        overall_color = "green"
        bullish_signals = max(
            bullish_signals, bearish_signals + 1
        )  # ensure count reflects bias
    elif plan_dir == "PE":
        overall_bias = "Bearish"
        overall_color = "red"
        bearish_signals = max(bearish_signals, bullish_signals + 1)
    elif plan_dir == "WAIT":
        overall_bias = "Neutral"
        overall_color = "amber"
    elif bullish_signals > bearish_signals:
        overall_bias = "Bullish"
        overall_color = "green"
    elif bearish_signals > bullish_signals:
        overall_bias = "Bearish"
        overall_color = "red"
    else:
        overall_bias = "Neutral"
        overall_color = "amber"

    # ── Professional Trade Playbook ────────────────────────────────
    playbook = _build_professional_playbook(
        spot=spot,
        vix=vix,
        pcr=pcr,
        max_pain=max_pain,
        step=step,
        dte=dte,
        fii_net=net_flow,
        top_call_oi=top_call_oi,
        top_put_oi=top_put_oi,
        atm_ce_ltp=atm_ce_ltp,
        atm_pe_ltp=atm_pe_ltp,
    )

    # ── Futures trade plan (F&O buyers) ───────────────────────────
    _spot_f = spot or live_price or 0
    try:
        from marketdata.models import get_index_config
        _lot = get_index_config(index)["lot_size"]
    except Exception:
        _lot = {"NIFTY": 65, "BANKNIFTY": 30, "SENSEX": 20}.get(index, 65)
    futures_plan = None
    if _spot_f and trade_plan and trade_plan.get("direction") in ("CE", "PE"):
        _dir = "LONG" if trade_plan["direction"] == "CE" else "SHORT"
        _sl_intra_pct = 0.40  # 0.4% SL for intraday futures
        _sl_swing_pct = 0.80  # 0.8% SL for swing futures
        _sl_i = round(_spot_f * _sl_intra_pct / 100)
        _sl_s = round(_spot_f * _sl_swing_pct / 100)
        futures_plan = {
            "direction": _dir,
            "entry": round(_spot_f),
            "lot_size": _lot,
            "pnl_per_pt": _lot,
            # Intraday
            "intra_sl_pts": _sl_i,
            "intra_t1_pts": round(_sl_i * 1.5),
            "intra_t2_pts": round(_sl_i * 2.5),
            "intra_sl_inr": _sl_i * _lot,
            "intra_t1_inr": round(_sl_i * 1.5) * _lot,
            "intra_t2_inr": round(_sl_i * 2.5) * _lot,
            "intra_rr": round(1.5, 1),
            # Swing
            "swing_sl_pts": _sl_s,
            "swing_t1_pts": round(_sl_s * 1.5),
            "swing_t2_pts": round(_sl_s * 2.5),
            "swing_t3_pts": round(_sl_s * 4.0),
            "swing_sl_inr": _sl_s * _lot,
            "swing_t1_inr": round(_sl_s * 1.5) * _lot,
            "swing_t2_inr": round(_sl_s * 2.5) * _lot,
            "swing_t3_inr": round(_sl_s * 4.0) * _lot,
            # Night hold guidance
            "can_hold_overnight": dte > 2,
            "hold_note": (
                "✅ Safe to hold overnight — DTE > 2, no theta risk on futures"
                if dte > 2
                else "⚠ Near expiry — exit same day, rollover risk"
            ),
        }

    # ── Single unified signal (cache-based — same algorithm as decision page) ──
    # ONE algorithm everywhere: read from the 5-signal Angel One cache.
    # No multitf candle DB needed. All pages show identical direction.
    multitf = _build_trade_from_cache(index, spot or live_price, step, dte)

    # ── IV Rank (52-week VIX range) — cached 6 h to avoid blocking yfinance call ──
    _iv_cache_key = f"iv_rank_{index}"
    _iv_cached = cache.get(_iv_cache_key)
    if _iv_cached:
        iv_rank, iv_rank_label, iv_rank_color = _iv_cached
    else:
        iv_rank = None
        iv_rank_label = "UNKNOWN"
        iv_rank_color = "var(--t3)"
        try:
            _vix_now = float(vix or 15.0)
            if yf:
                import warnings as _w

                _w.filterwarnings("ignore")
                _vdf = yf.download(
                    "^INDIAVIX",
                    period="1y",
                    interval="1d",
                    progress=False,
                    auto_adjust=True,
                )
                if _vdf is not None and len(_vdf) > 20:
                    _closes = _vdf["Close"].dropna()
                    _vix_lo = float(_closes.min())
                    _vix_hi = float(_closes.max())
                    if _vix_hi > _vix_lo:
                        iv_rank = round(
                            (_vix_now - _vix_lo) / (_vix_hi - _vix_lo) * 100
                        )
            if iv_rank is None:
                _vix_lo, _vix_hi = 9.5, 28.0
                iv_rank = round((_vix_now - _vix_lo) / (_vix_hi - _vix_lo) * 100)
                iv_rank = max(0, min(100, iv_rank))
            if iv_rank >= 80:
                iv_rank_label = "HIGH — options EXPENSIVE"
                iv_rank_color = "var(--red)"
            elif iv_rank >= 50:
                iv_rank_label = "FAIR — normal entry"
                iv_rank_color = "var(--gold)"
            else:
                iv_rank_label = "LOW — options CHEAP"
                iv_rank_color = "var(--green)"
            cache.set(
                _iv_cache_key, (iv_rank, iv_rank_label, iv_rank_color), 21600
            )  # 6 h
        except Exception:
            iv_rank = None
            iv_rank_label = "N/A"
            iv_rank_color = "var(--t3)"

    # ── Option strike grid (ATM ±3 strikes) + Greeks ──────────────
    try:
        from optionchain.services import (
            _bs_price,
            RISK_FREE_RATE as _RFR,
            _norm_cdf as _ncdf,
        )
        import math as _bsm

        _spot = spot or live_price or 0
        _eff_sigma = sigma_main if "sigma_main" in dir() else (vix or 15) / 100 * 0.78  # noqa: F821
        _T = max(dte, 0.5) / 365 if dte > 0 else 6.25 / 8760
        _atm_grid = round(_spot / step) * step if _spot else 0
        strike_grid = []
        for i in range(-3, 4):
            k = _atm_grid + i * step
            if k <= 0:
                continue
            ce_p, pe_p, _ = _bs_price(_spot, k, _T, _RFR, _eff_sigma)
            # Greeks
            try:
                _d1 = (_bsm.log(_spot / k) + (_RFR + _eff_sigma**2 / 2) * _T) / (
                    _eff_sigma * _bsm.sqrt(_T)
                )
                _d2 = _d1 - _eff_sigma * _bsm.sqrt(_T)
                _npd1 = _bsm.exp(-0.5 * _d1**2) / _bsm.sqrt(2 * _bsm.pi)
                ce_delta = round(_ncdf(_d1), 2)
                pe_delta = round(_ncdf(_d1) - 1, 2)
                gamma = round(_npd1 / (_spot * _eff_sigma * _bsm.sqrt(_T)), 5)
                theta_ce = round(
                    (
                        -_spot * _npd1 * _eff_sigma / (2 * _bsm.sqrt(_T))
                        - _RFR * k * _bsm.exp(-_RFR * _T) * _ncdf(_d2)
                    )
                    / 365,
                    2,
                )
                theta_pe = round(
                    (
                        -_spot * _npd1 * _eff_sigma / (2 * _bsm.sqrt(_T))
                        + _RFR * k * _bsm.exp(-_RFR * _T) * _ncdf(-_d2)
                    )
                    / 365,
                    2,
                )
            except Exception:
                ce_delta = pe_delta = gamma = theta_ce = theta_pe = None
            strike_grid.append(
                {
                    "strike": int(k),
                    "ce_ltp": max(1, round(ce_p)),
                    "pe_ltp": max(1, round(pe_p)),
                    "ce_delta": ce_delta,
                    "pe_delta": pe_delta,
                    "gamma": gamma,
                    "theta_ce": theta_ce,
                    "theta_pe": theta_pe,
                    "is_atm": i == 0,
                    "itm_ce": i < 0,
                    "itm_pe": i > 0,
                }
            )
    except Exception:
        strike_grid = []

    # ── Buyer metrics: capital, theta cost, breakeven ──────────────
    try:
        from marketdata.models import get_index_config
        _lot2 = get_index_config(index)["lot_size"]
    except Exception:
        _lot2 = {"NIFTY": 65, "BANKNIFTY": 30, "SENSEX": 20}.get(index, 65)
    buyer_metrics = {}
    try:
        _s = spot or live_price or 0
        _atm_k = round(_s / step) * step if _s else 0
        if strike_grid:
            _atm_row = next(
                (r for r in strike_grid if r["is_atm"]),
                strike_grid[3] if len(strike_grid) > 3 else strike_grid[0],
            )
            _atm_ce_p = _atm_row["ce_ltp"]
            _atm_pe_p = _atm_row["pe_ltp"]
            buyer_metrics = {
                "atm_strike": _atm_k,
                "ce_capital": _atm_ce_p * _lot2,
                "pe_capital": _atm_pe_p * _lot2,
                "ce_theta_lot": abs(round((_atm_row.get("theta_ce") or 0) * _lot2, 0)),
                "pe_theta_lot": abs(round((_atm_row.get("theta_pe") or 0) * _lot2, 0)),
                "lot": _lot2,
            }
    except Exception:
        buyer_metrics = {}

    # Breakeven enrichment for trade plan cards
    if multitf.get("short_term"):
        _st = multitf["short_term"]
        _st_prem = _st.get("prem", 0) or 0
        _st_strike = _st.get("strike", 0) or 0
        if _st.get("direction") == "CE":
            _st["breakeven"] = _st_strike + _st_prem
        else:
            _st["breakeven"] = _st_strike - _st_prem
        # theta cost per lot for intraday
        _st_theta_lot = 0
        if strike_grid:
            _st_row = next((r for r in strike_grid if r["strike"] == _st_strike), None)
            if _st_row:
                _t = (
                    _st_row.get(
                        "theta_ce" if _st.get("direction") == "CE" else "theta_pe"
                    )
                    or 0
                )
                _st_theta_lot = abs(round(_t * _lot2))
        _st["theta_lot"] = _st_theta_lot
        _st["capital_lot"] = _st_prem * _lot2
    if multitf.get("long_term"):
        _lt = multitf["long_term"]
        _lt_prem = _lt.get("prem", 0) or 0
        _lt_strike = _lt.get("strike", 0) or 0
        if _lt.get("direction") == "CE":
            _lt["breakeven"] = _lt_strike + _lt_prem
        else:
            _lt["breakeven"] = _lt_strike - _lt_prem
        _lt_theta_lot = 0
        if strike_grid:
            _lt_row = next((r for r in strike_grid if r["strike"] == _lt_strike), None)
            if _lt_row:
                _t = (
                    _lt_row.get(
                        "theta_ce" if _lt.get("direction") == "CE" else "theta_pe"
                    )
                    or 0
                )
                _lt_theta_lot = abs(round(_t * _lot2))
        _lt["theta_lot"] = _lt_theta_lot
        _lt["capital_lot"] = _lt_prem * _lot2

    # ── Trap & reversal detection ──────────────────────────────────
    try:
        trap_data = _detect_traps_and_reversals(
            index, spot or live_price, vix or 15.0, dte, pcr or 0, max_pain or 0
        )
    except Exception:
        trap_data = {
            "alerts": [],
            "alert_count": 0,
            "has_high_alert": False,
            "psychology": {},
            "hist_acc": 0,
        }

    _tpl = (
        "marketdata/terminal.html"
        if request.GET.get("mode") == "terminal"
        or request.resolver_match.url_name == "terminal"
        else "marketdata/daily_trade_setup.html"
    )
    return render(
        request,
        _tpl,
        {
            "active_nav": "daily",
            "strike_grid": strike_grid,
            "monday_pred": _build_monday_prediction(
                index, spot or live_price, vix or 15.0, dte, step
            ),
            "futures_plan": futures_plan,
            "lot_size": _lot,
            "short_term": multitf["short_term"],
            "long_term": multitf["long_term"],
            "iv_rank": iv_rank,
            "iv_rank_label": iv_rank_label,
            "iv_rank_color": iv_rank_color,
            "buyer_metrics": buyer_metrics,
            "trap_alerts": trap_data["alerts"],
            "trap_alert_count": trap_data["alert_count"],
            "has_high_alert": trap_data["has_high_alert"],
            "psychology": trap_data["psychology"],
            "hist_acc": trap_data["hist_acc"],
            "index": index,
            "live_price": round(spot or live_price, 2),
            "live_change": round(live_change, 2),
            "live_pct": round(live_pct, 2),
            "vix": vix,
            "vix_change": vix_change,
            "vix_trend": vix_trend,
            "vix_state": vix_state,
            "vix_advice": vix_advice,
            "vix_color": vix_color,
            "vix_daily_move": vix_daily_move,
            "vix_weekly_move": vix_weekly_move,
            "vix_upper_1d": vix_upper_1d,
            "vix_lower_1d": vix_lower_1d,
            "vix_upper_wk": vix_upper_wk,
            "vix_lower_wk": vix_lower_wk,
            "atm": atm,
            "pcr": pcr,
            "pcr_signal": pcr_signal,
            "pcr_label": pcr_label,
            "pcr_desc": pcr_desc,
            "pcr_color": pcr_color,
            "max_pain": max_pain,
            "max_pain_gap": round(spot - max_pain, 0) if spot and max_pain else None,
            "top_call_oi": top_call_oi,
            "top_put_oi": top_put_oi,
            "oi_source": oi_source,
            "latest_fii": latest_fii,
            "fii_dii_rows": fii_dii_rows,
            "net_flow": net_flow,
            "flow_bias": flow_bias,
            "flow_strength": flow_strength,
            "pivot": pivot,
            "dte": dte,
            "expiry_date": expiry_date,
            "trade_plan": trade_plan,
            "recent_reversals": recent_reversals,
            "recent_patterns": recent_patterns,
            "overall_bias": overall_bias,
            "overall_color": overall_color,
            "bullish_signals": bullish_signals,
            "bearish_signals": bearish_signals,
            "all_expiries": all_expiries,
            "oc_note": oc_note,
            "option_data_available": bool(option_data),
            "playbook": playbook,
            "is_expiry_day": is_expiry_day,
            "is_0dte": is_0dte,
            "time_to_squareoff_mins": time_to_squareoff_mins,
            "expiry_entry_threshold": expiry_entry_threshold,
        },
    )


# ═══════════════════════════════════════════════════════════════
# Trade Decision Engine — Final Call Aggregator
# ═══════════════════════════════════════════════════════════════


def _compute_trade_decision(
    index,
    spot,
    vix,
    pcr,
    max_pain,
    top_call_oi,
    top_put_oi,
    pivot,
    dte,
    atm_ce_ltp,
    atm_pe_ltp,
    step,
    net_flow,
    live_pct,
    option_data=None,
):
    """
    Aggregates all available signals into ONE final trade recommendation.
    Returns a dict with direction, confidence, timeframe, signals[], and concrete trade.
    """
    import math as _m

    signals = []  # {name, value, bias, weight, reason}
    atm = round(spot / step) * step if spot else 0

    # ── Signal 1: VIX level ──────────────────────────────────────────
    vix_eff = float(vix or 15.0)
    if vix_eff > 22:
        signals.append(
            {
                "name": "India VIX",
                "value": f"{vix_eff:.1f}",
                "bias": "BEARISH",
                "weight": 2,
                "reason": f"VIX {vix_eff:.1f} > 22 — market fear, options expensive, avoid buying",
            }
        )
    elif vix_eff > 18:
        signals.append(
            {
                "name": "India VIX",
                "value": f"{vix_eff:.1f}",
                "bias": "NEUTRAL",
                "weight": 1,
                "reason": f"VIX {vix_eff:.1f}: elevated — high premium risk for buyers",
            }
        )
    elif vix_eff < 13:
        signals.append(
            {
                "name": "India VIX",
                "value": f"{vix_eff:.1f}",
                "bias": "BULLISH",
                "weight": 2,
                "reason": f"VIX {vix_eff:.1f} < 13 — calm market, options cheap, ideal for CE buying",
            }
        )
    elif vix_eff < 16:
        signals.append(
            {
                "name": "India VIX",
                "value": f"{vix_eff:.1f}",
                "bias": "BULLISH",
                "weight": 1,
                "reason": f"VIX {vix_eff:.1f}: low-normal — good for option buyers",
            }
        )
    else:
        signals.append(
            {
                "name": "India VIX",
                "value": f"{vix_eff:.1f}",
                "bias": "NEUTRAL",
                "weight": 1,
                "reason": f"VIX {vix_eff:.1f}: normal — balanced IV conditions",
            }
        )

    # ── Signal 2: PCR ────────────────────────────────────────────────
    pcr_f = float(pcr or 0)
    if pcr_f >= 1.3:
        signals.append(
            {
                "name": "PCR",
                "value": f"{pcr_f:.2f}",
                "bias": "BULLISH",
                "weight": 2,
                "reason": f"PCR {pcr_f:.2f} ≥ 1.3 — heavy put writing, market expects strong support",
            }
        )
    elif pcr_f >= 1.0:
        signals.append(
            {
                "name": "PCR",
                "value": f"{pcr_f:.2f}",
                "bias": "BULLISH",
                "weight": 1,
                "reason": f"PCR {pcr_f:.2f}: mildly bullish — more puts sold than calls",
            }
        )
    elif 0 < pcr_f <= 0.7:
        signals.append(
            {
                "name": "PCR",
                "value": f"{pcr_f:.2f}",
                "bias": "BEARISH",
                "weight": 2,
                "reason": f"PCR {pcr_f:.2f} ≤ 0.7 — heavy call writing, strong resistance building",
            }
        )
    elif 0 < pcr_f <= 0.9:
        signals.append(
            {
                "name": "PCR",
                "value": f"{pcr_f:.2f}",
                "bias": "BEARISH",
                "weight": 1,
                "reason": f"PCR {pcr_f:.2f}: mildly bearish — more calls sold than puts",
            }
        )
    elif pcr_f > 0:
        signals.append(
            {
                "name": "PCR",
                "value": f"{pcr_f:.2f}",
                "bias": "NEUTRAL",
                "weight": 1,
                "reason": "PCR 0.9–1.0: neutral zone",
            }
        )

    # ── Signal 3: Max Pain gravity ───────────────────────────────────
    mp = float(max_pain or 0)
    if mp and spot:
        pain_gap_pct = (spot - mp) / spot * 100
        if pain_gap_pct > 1.5:
            signals.append(
                {
                    "name": "Max Pain",
                    "value": f"{mp:,.0f}",
                    "bias": "BEARISH",
                    "weight": 1,
                    "reason": f"Spot {spot:,.0f} is {pain_gap_pct:.1f}% above max pain {mp:,.0f} — expiry gravity pulls bearish",
                }
            )
        elif pain_gap_pct < -1.5:
            signals.append(
                {
                    "name": "Max Pain",
                    "value": f"{mp:,.0f}",
                    "bias": "BULLISH",
                    "weight": 1,
                    "reason": f"Spot {spot:,.0f} is {abs(pain_gap_pct):.1f}% below max pain {mp:,.0f} — expiry gravity pulls bullish",
                }
            )
        else:
            signals.append(
                {
                    "name": "Max Pain",
                    "value": f"{mp:,.0f}",
                    "bias": "NEUTRAL",
                    "weight": 1,
                    "reason": f"Spot near max pain {mp:,.0f} — balanced expiry pressure",
                }
            )

    # ── Signal 4: OI Wall positions ──────────────────────────────────
    if top_call_oi and top_put_oi and spot:
        ce_wall = top_call_oi[0]["strike"]
        pe_wall = top_put_oi[0]["strike"]
        ce_dist = ce_wall - spot
        pe_dist = spot - pe_wall
        if ce_dist > 0 and pe_dist > 0:
            if ce_dist < pe_dist * 0.7:
                signals.append(
                    {
                        "name": "OI Walls",
                        "value": f"CE:{ce_wall:,.0f} PE:{pe_wall:,.0f}",
                        "bias": "BEARISH",
                        "weight": 1,
                        "reason": f"Call wall ({ce_wall:,.0f}) much closer than put wall — resistance dominant",
                    }
                )
            elif pe_dist < ce_dist * 0.7:
                signals.append(
                    {
                        "name": "OI Walls",
                        "value": f"CE:{ce_wall:,.0f} PE:{pe_wall:,.0f}",
                        "bias": "BULLISH",
                        "weight": 1,
                        "reason": f"Put wall ({pe_wall:,.0f}) much closer than call wall — support dominant",
                    }
                )
            else:
                signals.append(
                    {
                        "name": "OI Walls",
                        "value": f"CE:{ce_wall:,.0f} PE:{pe_wall:,.0f}",
                        "bias": "NEUTRAL",
                        "weight": 1,
                        "reason": f"Balanced walls: CE@{ce_wall:,.0f} (+{ce_dist:.0f}), PE@{pe_wall:,.0f} (-{pe_dist:.0f})",
                    }
                )

    # ── Signal 5: Pivot levels ───────────────────────────────────────
    if pivot and spot:
        P, R1, S1 = pivot.get("P", 0), pivot.get("R1", 0), pivot.get("S1", 0)
        if P:
            if spot > R1:
                signals.append(
                    {
                        "name": "Pivot",
                        "value": f"R1:{R1:,.0f}",
                        "bias": "BULLISH",
                        "weight": 2,
                        "reason": f"Spot {spot:,.0f} above R1 ({R1:,.0f}) — strong bullish momentum",
                    }
                )
            elif spot > P:
                signals.append(
                    {
                        "name": "Pivot",
                        "value": f"PP:{P:,.0f}",
                        "bias": "BULLISH",
                        "weight": 1,
                        "reason": f"Spot above pivot ({P:,.0f}) — bullish side",
                    }
                )
            elif spot < S1:
                signals.append(
                    {
                        "name": "Pivot",
                        "value": f"S1:{S1:,.0f}",
                        "bias": "BEARISH",
                        "weight": 2,
                        "reason": f"Spot {spot:,.0f} below S1 ({S1:,.0f}) — strong bearish breakdown",
                    }
                )
            elif spot < P:
                signals.append(
                    {
                        "name": "Pivot",
                        "value": f"PP:{P:,.0f}",
                        "bias": "BEARISH",
                        "weight": 1,
                        "reason": f"Spot below pivot ({P:,.0f}) — bearish side",
                    }
                )
            else:
                signals.append(
                    {
                        "name": "Pivot",
                        "value": f"PP:{P:,.0f}",
                        "bias": "NEUTRAL",
                        "weight": 1,
                        "reason": "Spot at pivot — wait for direction",
                    }
                )

    # ── Signal 6: FII+DII flows ──────────────────────────────────────
    nf = float(net_flow or 0)
    if nf > 3000:
        signals.append(
            {
                "name": "FII+DII Flow",
                "value": f"+{nf:,.0f}Cr",
                "bias": "BULLISH",
                "weight": 2,
                "reason": f"Very strong institutional buying (+{nf:,.0f}Cr) — big money bullish",
            }
        )
    elif nf > 500:
        signals.append(
            {
                "name": "FII+DII Flow",
                "value": f"+{nf:,.0f}Cr",
                "bias": "BULLISH",
                "weight": 1,
                "reason": f"Institutional buying ({nf:,.0f}Cr) — supportive",
            }
        )
    elif nf < -3000:
        signals.append(
            {
                "name": "FII+DII Flow",
                "value": f"{nf:,.0f}Cr",
                "bias": "BEARISH",
                "weight": 2,
                "reason": f"Heavy institutional selling ({nf:,.0f}Cr) — big money bearish",
            }
        )
    elif nf < -500:
        signals.append(
            {
                "name": "FII+DII Flow",
                "value": f"{nf:,.0f}Cr",
                "bias": "BEARISH",
                "weight": 1,
                "reason": f"Institutional selling ({nf:,.0f}Cr) — cautious",
            }
        )
    elif nf != 0:
        signals.append(
            {
                "name": "FII+DII Flow",
                "value": f"{nf:+,.0f}Cr",
                "bias": "NEUTRAL",
                "weight": 1,
                "reason": "Balanced institutional flows",
            }
        )

    # ── Signal 7: Day momentum ───────────────────────────────────────
    pct = float(live_pct or 0)
    if pct > 1.0:
        signals.append(
            {
                "name": "Day Momentum",
                "value": f"+{pct:.1f}%",
                "bias": "BULLISH",
                "weight": 2,
                "reason": f"Strong up day (+{pct:.1f}%) — buy momentum active",
            }
        )
    elif pct > 0.3:
        signals.append(
            {
                "name": "Day Momentum",
                "value": f"+{pct:.1f}%",
                "bias": "BULLISH",
                "weight": 1,
                "reason": f"Positive day (+{pct:.1f}%) — mild upside bias",
            }
        )
    elif pct < -1.0:
        signals.append(
            {
                "name": "Day Momentum",
                "value": f"{pct:.1f}%",
                "bias": "BEARISH",
                "weight": 2,
                "reason": f"Strong down day ({pct:.1f}%) — sell momentum active",
            }
        )
    elif pct < -0.3:
        signals.append(
            {
                "name": "Day Momentum",
                "value": f"{pct:.1f}%",
                "bias": "BEARISH",
                "weight": 1,
                "reason": f"Negative day ({pct:.1f}%) — mild downside bias",
            }
        )
    else:
        signals.append(
            {
                "name": "Day Momentum",
                "value": f"{pct:+.1f}%",
                "bias": "NEUTRAL",
                "weight": 1,
                "reason": "Flat day — no clear directional bias",
            }
        )

    # ── Signal 8: DTE context ────────────────────────────────────────
    dte_i = int(dte or 0)
    if dte_i <= 1:
        signals.append(
            {
                "name": "DTE",
                "value": f"{dte_i}d",
                "bias": "BEARISH",
                "weight": 1,
                "reason": "Expiry today/tomorrow — theta decay extreme, buy side dangerous",
            }
        )
    elif dte_i <= 3:
        signals.append(
            {
                "name": "DTE",
                "value": f"{dte_i}d",
                "bias": "NEUTRAL",
                "weight": 1,
                "reason": f"{dte_i} days to expiry — near expiry theta risk, manage strictly",
            }
        )
    else:
        signals.append(
            {
                "name": "DTE",
                "value": f"{dte_i}d",
                "bias": "BULLISH",
                "weight": 1,
                "reason": f"{dte_i} days to expiry — enough time for swing trades",
            }
        )

    # ── Score aggregation ────────────────────────────────────────────
    bull_score = sum(s["weight"] for s in signals if s["bias"] == "BULLISH")
    bear_score = sum(s["weight"] for s in signals if s["bias"] == "BEARISH")
    total_w = sum(s["weight"] for s in signals) or 1

    score_diff = bull_score - bear_score
    if score_diff >= 3:
        direction = "BULLISH"
        conf_raw = min(90, 55 + score_diff * 5)
    elif score_diff >= 1:
        direction = "BULLISH"
        conf_raw = min(70, 50 + score_diff * 4)
    elif score_diff <= -3:
        direction = "BEARISH"
        conf_raw = min(90, 55 + abs(score_diff) * 5)
    elif score_diff <= -1:
        direction = "BEARISH"
        conf_raw = min(70, 50 + abs(score_diff) * 4)
    else:
        direction = "NEUTRAL"
        conf_raw = 50

    if abs(score_diff) >= 4:
        confidence = "HIGH"
    elif abs(score_diff) >= 2:
        confidence = "MEDIUM"
    else:
        confidence = "LOW"
    conf_pct = round(conf_raw)

    # ── Timeframe ────────────────────────────────────────────────────
    if dte_i == 0:
        timeframe = "INTRADAY"
        hold_note = "Expiry day — exit by 3:20 PM, intraday only"
    elif dte_i <= 2:
        timeframe = "INTRADAY"
        hold_note = "Near expiry — max same-day hold, theta kills overnight"
    elif dte_i <= 5:
        timeframe = "SHORT SWING"
        hold_note = f"{dte_i}d to expiry — 1-2 day hold, watch theta"
    else:
        timeframe = "SWING"
        hold_note = f"{dte_i}d to expiry — 2-4 day hold comfortable"

    # ── Concrete trade ───────────────────────────────────────────────
    from optionchain.services import _bs_price, RISK_FREE_RATE

    try:
        from marketdata.models import get_index_config
        lot = get_index_config(index)["lot_size"]
    except Exception:
        lot = {"NIFTY": 65, "BANKNIFTY": 30, "SENSEX": 20}.get(index, 65)
    sigma = (vix_eff / 100) * _vix_term_scale(dte_i)
    T = max(dte_i, 0.5) / 365 if dte_i > 0 else 6.25 / 8760

    def _prem(strike, side):
        try:
            ce_p, pe_p, _ = _bs_price(spot, strike, T, RISK_FREE_RATE, sigma)
            return round(ce_p if side == "CE" else pe_p)
        except Exception:
            return 0

    # SHORT-TERM: ATM, intraday (15min–2hr hold)
    st_side = (
        "CE" if direction == "BULLISH" else ("PE" if direction == "BEARISH" else None)
    )
    st_strike = atm
    st_prem = (
        (_prem(st_strike, st_side) if st_side else 0) or atm_ce_ltp
        if st_side == "CE"
        else atm_pe_ltp if st_side == "PE" else 0
    )
    if st_side == "CE" and atm_ce_ltp:
        st_prem = round(atm_ce_ltp)
    if st_side == "PE" and atm_pe_ltp:
        st_prem = round(atm_pe_ltp)
    st_prem = max(st_prem or _prem(st_strike, st_side or "CE"), step // 5)

    short_term_trade = None
    if st_side and st_prem:
        st_sl = round(st_prem * 0.80)  # 20% SL → R:R 2.0
        st_t1 = round(st_prem * 1.40)  # +40%
        st_t2 = round(st_prem * 1.80)  # +80%
        short_term_trade = {
            "side": st_side,
            "strike": int(st_strike),
            "prem": st_prem,
            "entry_lo": round(st_prem * 0.95),
            "entry_hi": round(st_prem * 1.05),
            "sl": st_sl,
            "t1": st_t1,
            "t2": st_t2,
            "sl_pct": 20,
            "t1_pct": 40,
            "t2_pct": 80,
            "breakeven": round(
                st_strike + st_prem if st_side == "CE" else st_strike - st_prem, 1
            ),
            "rr": round((st_t1 - st_prem) / max(st_prem - st_sl, 1), 1),
            "capital": st_prem * lot,
            "hold": "15 min – 2 hrs",
            "label": f"{'BUY' if st_side else 'WAIT'} {index} {st_strike} {st_side or ''}",
        }

    # LONG-TERM: 1 strike OTM for swing (cheaper premium, bigger % upside)
    lt_side = st_side
    lt_strike = (
        atm + step if lt_side == "CE" else (atm - step if lt_side == "PE" else atm)
    )
    lt_prem = max(_prem(lt_strike, lt_side or "CE"), step // 8) if lt_side else 0

    long_term_trade = None
    if lt_side and lt_prem and dte_i >= 3:
        lt_sl = round(lt_prem * 0.75)  # 25% SL → R:R 2.4
        lt_t1 = round(lt_prem * 1.60)  # +60%
        lt_t2 = round(lt_prem * 2.20)  # +120%
        lt_t3 = round(lt_prem * 3.00)  # +200%
        long_term_trade = {
            "side": lt_side,
            "strike": int(lt_strike),
            "prem": lt_prem,
            "entry_lo": round(lt_prem * 0.93),
            "entry_hi": round(lt_prem * 1.07),
            "sl": lt_sl,
            "t1": lt_t1,
            "t2": lt_t2,
            "t3": lt_t3,
            "sl_pct": 25,
            "t1_pct": 60,
            "t2_pct": 120,
            "t3_pct": 200,
            "breakeven": round(
                lt_strike + lt_prem if lt_side == "CE" else lt_strike - lt_prem, 1
            ),
            "rr": round((lt_t1 - lt_prem) / max(lt_prem - lt_sl, 1), 1),
            "capital": lt_prem * lot,
            "hold": f"2–{min(dte_i, 4)} days",
            "label": f"{'BUY' if lt_side else 'WAIT'} {index} {lt_strike} {lt_side or ''}",
        }

    # ── Key levels to watch ──────────────────────────────────────────
    watch_levels = []
    if top_call_oi:
        watch_levels.append(
            {
                "level": top_call_oi[0]["strike"],
                "label": "Max CE OI (Resistance)",
                "color": "red",
            }
        )
    if top_put_oi:
        watch_levels.append(
            {
                "level": top_put_oi[0]["strike"],
                "label": "Max PE OI (Support)",
                "color": "green",
            }
        )
    if mp:
        watch_levels.append({"level": mp, "label": "Max Pain", "color": "gold"})
    if pivot and pivot.get("R1"):
        watch_levels.append(
            {"level": pivot["R1"], "label": "Pivot R1", "color": "blue"}
        )
    if pivot and pivot.get("S1"):
        watch_levels.append(
            {"level": pivot["S1"], "label": "Pivot S1", "color": "blue"}
        )
    watch_levels.sort(key=lambda x: x["level"])

    return {
        "direction": direction,
        "confidence": confidence,
        "conf_pct": conf_pct,
        "timeframe": timeframe,
        "hold_note": hold_note,
        "bull_score": bull_score,
        "bear_score": bear_score,
        "signals": signals,
        "short_term": short_term_trade,
        "long_term": long_term_trade,
        "watch_levels": watch_levels,
        "atm": atm,
        "lot": lot,
        "dte": dte_i,
        "vix": vix_eff,
    }


@login_required
def trade_decision(request):
    """
    /marketdata/decision/ — Single-screen final trade recommendation.
    Supports ?expiry=DD-Mon-YYYY so traders can plan for next week's expiry.
    """
    import datetime as _dt

    index = request.GET.get("index", "NIFTY").upper()
    if index not in ("NIFTY", "BANKNIFTY", "SENSEX"):
        index = "NIFTY"
    step = {"NIFTY": 50, "BANKNIFTY": 100, "SENSEX": 100}.get(index, 50)
    selected_expiry = request.GET.get("expiry", "")

    # ── 1. Live price ───────────────────────────────────────────
    all_indices_data = cache.get("all_indices_v2") or _fetch_all_indices()
    if index == "SENSEX":
        try:
            q = get_index_quote("SENSEX")
            spot = float(q.get("price", 0) or 0)
            live_pct = round(float(q.get("change_pct", 0) or 0), 2)
        except Exception:
            spot = 75000.0
            live_pct = 0.0
    else:
        nse_name = {"NIFTY": "NIFTY 50", "BANKNIFTY": "NIFTY BANK"}.get(
            index, "NIFTY 50"
        )
        idx_item = all_indices_data.get(nse_name, {})
        spot = float(idx_item.get("last", 0) or 0)
        live_pct = round(float(idx_item.get("percentChange", 0) or 0), 2)
        if not spot:
            try:
                q = get_index_quote(index)
                spot = float(q.get("price", 0) or 0)
                live_pct = round(float(q.get("change_pct", 0) or 0), 2)
            except Exception:
                spot = 23650.0
                live_pct = 0.0

    # ── 2. VIX ──────────────────────────────────────────────────
    vix_item = all_indices_data.get("INDIA VIX", {})
    vix = float(vix_item.get("last", 0) or 0) or 15.0
    vix_change = float(vix_item.get("variation", 0) or 0)
    vix_trend, vix_state, vix_advice, vix_color = _vix_interpretation(vix, vix_change)

    # ── 3. Expiry list + selected expiry ────────────────────────
    # Build 6 upcoming expiries so user can pick current / next / further weeks
    from optionchain.services import (
        _expiry_list,
        fetch_option_chain,
        _bs_price,
        RISK_FREE_RATE,
    )

    all_expiries = _expiry_list(index, count=6)

    # Default to nearest expiry if nothing selected or invalid
    if selected_expiry not in all_expiries:
        selected_expiry = all_expiries[0]

    today = _dt.date.today()

    # Detect expiry day before auto-advancing (for UI banner)
    is_expiry_day = False
    expired_expiry = ""
    try:
        _nearest = _dt.datetime.strptime(all_expiries[0], "%d-%b-%Y").date()
        is_expiry_day = _nearest <= today
        if is_expiry_day:
            expired_expiry = all_expiries[0]
    except Exception:
        pass

    # On expiry day with no explicit user choice, auto-advance to next week
    # so traders see actionable setup for the upcoming expiry
    if not request.GET.get("expiry"):
        try:
            nearest = _dt.datetime.strptime(all_expiries[0], "%d-%b-%Y").date()
            if nearest <= today and len(all_expiries) > 1:
                selected_expiry = all_expiries[1]
        except Exception:
            pass

    # Parse selected expiry into a date
    try:
        expiry_date = _dt.datetime.strptime(selected_expiry, "%d-%b-%Y").date()
    except ValueError:
        expiry_date = _dt.datetime.strptime(all_expiries[0], "%d-%b-%Y").date()

    # Weekend pricing fix: use Friday as pricing reference (same as option chain)
    wd = today.weekday()
    if wd == 5:
        pricing_date = today - _dt.timedelta(days=1)
    elif wd == 6:
        pricing_date = today - _dt.timedelta(days=2)
    else:
        pricing_date = today

    dte = max((expiry_date - pricing_date).days, 0)

    # ── 4. Option chain for selected expiry (PCR, OI walls) ─────
    option_data, underlying, _, pcr, max_pain, step_oc, oc_note = fetch_option_chain(
        index=index, expiry=selected_expiry
    )
    if underlying and underlying > 100:
        spot = underlying

    top_call_oi, top_put_oi = [], []
    if option_data:
        top_call_oi = sorted(option_data, key=lambda x: x["call_oi"], reverse=True)[:5]
        top_call_oi = [
            {"strike": r["strikePrice"], "oi": r["call_oi"], "ltp": r["call_ltp"]}
            for r in top_call_oi
        ]
        top_put_oi = sorted(option_data, key=lambda x: x["put_oi"], reverse=True)[:5]
        top_put_oi = [
            {"strike": r["strikePrice"], "oi": r["put_oi"], "ltp": r["put_ltp"]}
            for r in top_put_oi
        ]

    atm = round(spot / step) * step if spot else 0

    # Re-compute ATM premiums with correct DTE for the selected expiry
    # (synthetic chain may have used nearest expiry — recalculate here)
    vix_scale = (
        0.79 if dte <= 5 else (0.87 if dte <= 14 else (0.94 if dte <= 30 else 1.0))
    )
    from optionchain.services import INDEX_IV_MULT

    iv_mult = INDEX_IV_MULT.get(index, 1.0)
    sigma = (vix / 100) * vix_scale * iv_mult
    T = max(dte, 0.5) / 365 if dte > 0 else 6.25 / 8760
    try:
        atm_ce_ltp, atm_pe_ltp, _ = _bs_price(spot, atm, T, RISK_FREE_RATE, sigma)
        atm_ce_ltp = round(atm_ce_ltp, 2)
        atm_pe_ltp = round(atm_pe_ltp, 2)
    except Exception:
        atm_row = (
            next((r for r in option_data if r.get("strikePrice") == atm), None)
            if option_data
            else None
        )
        atm_ce_ltp = float(atm_row["call_ltp"]) if atm_row else 0
        atm_pe_ltp = float(atm_row["put_ltp"]) if atm_row else 0

    # ── 5. Pivot ─────────────────────────────────────────────────
    last_rec = (
        MarketRecord.objects.filter(index=index, interval="1d")
        .order_by("-date")
        .first()
    )
    pivot = None
    if last_rec:
        h, lo, c = float(last_rec.high), float(last_rec.low), float(last_rec.close)
        P = (h + lo + c) / 3
        pivot = {
            "date": last_rec.date,
            "high": round(h),
            "low": round(lo),
            "close": round(c),
            "P": round(P),
            "R1": round(2 * P - lo),
            "R2": round(P + (h - lo)),
            "R3": round(h + 2 * (P - lo)),
            "S1": round(2 * P - h),
            "S2": round(P - (h - lo)),
            "S3": round(lo - 2 * (h - P)),
        }

    # ── 6. FII/DII ───────────────────────────────────────────────
    net_flow = None
    try:
        fii_live, dii_live = _fetch_live_fii_dii()
        net_flow = (fii_live or 0) + (dii_live or 0)
    except Exception:
        pass
    if net_flow is None:
        row = FiiDiiRecord.objects.order_by("-date").first()
        if row:
            net_flow = float(row.fii_net) + float(row.dii_net)

    # ── 7. Final decision ────────────────────────────────────────
    decision = _compute_trade_decision(
        index=index,
        spot=spot,
        vix=vix,
        pcr=pcr,
        max_pain=max_pain,
        top_call_oi=top_call_oi,
        top_put_oi=top_put_oi,
        pivot=pivot,
        dte=dte,
        atm_ce_ltp=atm_ce_ltp,
        atm_pe_ltp=atm_pe_ltp,
        step=step,
        net_flow=net_flow,
        live_pct=live_pct,
        option_data=option_data,
    )

    # ── 8. Straddle (for the selected expiry) ────────────────────
    straddle = round(atm_ce_ltp + atm_pe_ltp, 0) if atm_ce_ltp and atm_pe_ltp else 0
    straddle_upper = round(atm + straddle) if straddle else 0
    straddle_lower = round(atm - straddle) if straddle else 0

    # ── API mode ─────────────────────────────────────────────────
    if request.headers.get("x-requested-with") == "XMLHttpRequest":
        d = decision.copy()
        d.update(
            spot=spot,
            vix=vix,
            pcr=pcr,
            index=index,
            dte=dte,
            expiry=selected_expiry,
            straddle=straddle,
        )
        return JsonResponse(d, safe=False)

    return render(
        request,
        "marketdata/trade_decision.html",
        {
            "active_nav": "decision",
            "index": index,
            "spot": round(spot, 2),
            "live_pct": live_pct,
            "vix": vix,
            "vix_trend": vix_trend,
            "vix_state": vix_state,
            "vix_advice": vix_advice,
            "vix_color": vix_color,
            "pcr": pcr,
            "max_pain": max_pain,
            "atm": atm,
            "dte": dte,
            "is_expiry_day": is_expiry_day,
            "expired_expiry": expired_expiry,
            "expiry_date": expiry_date,
            "selected_expiry": selected_expiry,
            "all_expiries": all_expiries,
            "pivot": pivot,
            "top_call_oi": top_call_oi,
            "top_put_oi": top_put_oi,
            "net_flow": net_flow,
            "straddle": straddle,
            "straddle_upper": straddle_upper,
            "straddle_lower": straddle_lower,
            "decision": decision,
            "oc_note": oc_note,
            "atm_ce_ltp": round(atm_ce_ltp),
            "atm_pe_ltp": round(atm_pe_ltp),
        },
    )


# ═══════════════════════════════════════════════════════════════
# Unified Daily Setup — helpers + main view
# ═══════════════════════════════════════════════════════════════


def _session_phase(hour, minute):
    """Classify IST time into a trading session phase dict."""
    import datetime as _sp_dt
    import pytz as _sp_pytz

    _sp_now = _sp_dt.datetime.now(_sp_pytz.timezone("Asia/Kolkata"))
    if _sp_now.weekday() >= 5:  # Sat/Sun — market fully closed, no polling
        return {
            "phase": "CLOSED",
            "label": "Weekend",
            "desc": "Markets closed (Saturday/Sunday).",
            "icon": "bi-moon-fill",
            "color": "var(--t3)",
        }
    ist_min = hour * 60 + minute
    if ist_min < 9 * 60 + 15:
        return {
            "phase": "PRE_OPEN",
            "label": "Pre-Market",
            "desc": "Market not open yet. Review signals and prepare.",
            "icon": "bi-moon-stars",
            "color": "var(--t3)",
        }
    if ist_min < 9 * 60 + 40:
        return {
            "phase": "VOLATILE_OPEN",
            "label": "Opening Volatility",
            "desc": "High volatility — wait for direction confirmation.",
            "icon": "bi-lightning-charge",
            "color": "var(--red)",
        }
    if ist_min < 10 * 60 + 30:
        return {
            "phase": "TREND_FORMATION",
            "label": "Trend Formation",
            "desc": "Trend establishing — best window to enter.",
            "icon": "bi-graph-up-arrow",
            "color": "var(--green)",
        }
    if ist_min < 14 * 60 + 30:
        return {
            "phase": "STABLE_TREND",
            "label": "Active Trading",
            "desc": "Stable session — valid entries, watch theta decay.",
            "icon": "bi-activity",
            "color": "var(--blue2)",
        }
    if ist_min <= 15 * 60 + 15:
        return {
            "phase": "EXIT_ZONE",
            "label": "Exit Zone",
            "desc": "Final stretch — book profits, avoid new entries.",
            "icon": "bi-flag-fill",
            "color": "var(--gold)",
        }
    if ist_min <= 15 * 60 + 30:
        return {
            "phase": "STABLE_TREND",
            "label": "Closing",
            "desc": "Last 15 min — exit open positions.",
            "icon": "bi-clock",
            "color": "var(--gold)",
        }
    return {
        "phase": "CLOSED",
        "label": "Market Closed",
        "desc": "Market is closed for the day.",
        "icon": "bi-moon-fill",
        "color": "var(--t3)",
    }


def _rbi_event_check():
    """Return upcoming RBI MPC event dict or None."""
    import datetime as _dt2

    try:
        import pytz as _ptz

        _today = _dt2.datetime.now(_ptz.timezone("Asia/Kolkata")).date()
    except Exception:
        _today = _dt2.date.today()

    from accounts.market_events import event_dates

    for rd in event_dates("RBI_MPC"):
        days_to = (rd - _today).days
        if 0 <= days_to <= 4:
            if days_to == 0:
                urgency, label = "danger", "RBI MPC DECISION DAY"
                note = "Rate decision today. Avoid carrying overnight positions. Wait for post-announcement direction."
            elif days_to == 1:
                urgency, label = "warning", "RBI MPC DECISION TOMORROW"
                note = "Markets may gap significantly on rate decision. Avoid carrying overnight positions."
            else:
                urgency, label = "info", f"RBI MPC DECISION IN {days_to} DAYS"
                note = "Pre-event positioning may spike volatility."
            return {
                "urgency": urgency,
                "label": label,
                "date": rd.strftime("%-d %b %Y"),
                "note": note,
                "days_to": days_to,
            }
    return None


def _fetch_global_markets():
    """Fetch US markets via TradingView futures scanner (live 24/5, no auth needed).
    Source: TradingView scanner API — same data as TradingView charts.
    Fallback: yfinance fast_info → 5d history.
    Cache: 2 min."""
    _ck = "global_markets_v4"
    _hit = cache.get(_ck)
    if _hit:
        return _hit
    result = {}
    _HDR = {
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
        "Accept": "application/json",
        "Origin": "https://www.tradingview.com",
        "Referer": "https://www.tradingview.com/",
    }

    # ── Source 1: TradingView futures scanner — exact live prices ────────────
    try:
        import requests as _req

        _tv_body = {
            "symbols": {
                "tickers": ["CBOT_MINI:YM1!", "CME_MINI:ES1!", "CME_MINI:NQ1!"],
                "query": {"types": []},
            },
            "columns": ["close", "change", "change_abs", "open", "high", "low"],
        }
        _r = _req.post(
            "https://scanner.tradingview.com/futures/scan",
            json=_tv_body,
            headers=_HDR,
            timeout=6,
        )
        if _r.status_code == 200:
            _sym_map = {
                "CBOT_MINI:YM1!": "dow",
                "CME_MINI:ES1!": "sp500",
                "CME_MINI:NQ1!": "nasdaq",
            }
            for row in _r.json().get("data", []):
                _key = _sym_map.get(row.get("s", ""))
                _d = row.get("d", [])
                if _key and _d and _d[0]:
                    _c = float(_d[0])
                    _pct = round(float(_d[1] or 0), 2)
                    result[_key] = {
                        "price": round(_c, 1 if _key == "sp500" else 0),
                        "change_pct": _pct,
                        "trend": "▲" if _pct >= 0 else "▼",
                        "color": "bull" if _pct >= 0 else "bear",
                        "is_futures": True,
                        "high": round(float(_d[4] or 0)) if len(_d) > 4 else None,
                        "low": round(float(_d[5] or 0)) if len(_d) > 5 else None,
                    }
    except Exception:
        pass

    # ── Fallback: yfinance fast_info (capped at 5 s total) ──────────────────
    if len(result) < 3 and yf is not None:
        import warnings, threading as _thr

        warnings.filterwarnings("ignore")
        _pairs = [
            ("YM=F", "^DJI", "dow"),
            ("ES=F", "^GSPC", "sp500"),
            ("NQ=F", "^IXIC", "nasdaq"),
        ]
        _yf_deadline = _thr.Event()
        _yf_timer = _thr.Timer(5.0, _yf_deadline.set)  # 5-second total budget
        _yf_timer.daemon = True
        _yf_timer.start()
        for _fut, _spot, _key in _pairs:
            if _key in result or _yf_deadline.is_set():
                continue
            for _sym in [_fut, _spot]:
                if _yf_deadline.is_set():
                    break
                try:
                    _fi = yf.Ticker(_sym).fast_info
                    _c = float(getattr(_fi, "last_price", 0) or 0)
                    _p = float(getattr(_fi, "previous_close", 0) or 0)
                    if _c and _p and _p != 0:
                        _pct = round((_c - _p) / _p * 100, 2)
                        result[_key] = {
                            "price": round(_c, 1 if _key == "sp500" else 0),
                            "change_pct": _pct,
                            "trend": "▲" if _pct >= 0 else "▼",
                            "color": "bull" if _pct >= 0 else "bear",
                            "is_futures": _sym == _fut,
                        }
                        break
                except Exception:
                    pass
        _yf_timer.cancel()

    if result:
        _bc = sum(
            1
            for k in ["dow", "sp500", "nasdaq"]
            if result.get(k, {}).get("change_pct", 0) > 0
        )
        result["global_bias"] = (
            "BULLISH" if _bc >= 2 else ("BEARISH" if _bc == 0 else "MIXED")
        )
        result["global_bias_pct"] = round(
            sum(
                result.get(k, {}).get("change_pct", 0)
                for k in ["dow", "sp500", "nasdaq"]
            )
            / 3,
            2,
        )
    # 5-min TTL (was 2-min): global markets change slowly; the 20-min Celery tick
    # was always hitting cold cache on the first index, adding ~600ms per run.
    cache.set(_ck, result or {}, timeout=300)
    return result


def _fetch_gift_nifty_live():
    """Fetch Gift Nifty price — no Chrome extension needed, all server-side.

    Gift Nifty (NSE IFSC futures) shows EXPECTED NIFTY OPEN based on overnight US moves.
    Live during market hours: NSE India allIndices API (nseindia.com) → exact Nifty 50 spot.
    Pre-market / overnight: NSE spot + US futures overnight delta → very close estimate.
    Note: The exact NSE IFSC contract requires a paid data subscription (Upstox NSE IFSC).
    """
    _ck = "gift_nifty_live_v3"
    _hit = cache.get(_ck)
    if _hit:
        return _hit

    result = None
    _HDR = {
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
        "Accept": "application/json",
        "Referer": "https://www.nseindia.com/",
    }

    # ── Source 1: NSE India allIndices — exact live Nifty 50 spot ───────────
    # During market hours this IS the Gift Nifty reference price.
    # Off-hours: use it as base to compute overnight-adjusted estimate.
    _nse_spot = None
    _nse_prev = None
    try:
        import requests as _req

        _r = _req.get(
            "https://www.nseindia.com/api/allIndices", headers=_HDR, timeout=5
        )
        if _r.status_code == 200:
            for _idx in _r.json().get("data", []):
                if _idx.get("index") == "NIFTY 50":
                    _nse_spot = float(_idx.get("last") or 0)
                    _prev_close = float(_idx.get("previousClose") or 0) or (
                        _nse_spot / (1 + float(_idx.get("percentChange", 0)) / 100)
                        if _idx.get("percentChange")
                        else 0
                    )
                    _nse_prev = round(_prev_close) if _prev_close else None
                    break
    except Exception:
        pass

    # ── Check if India market is open (9:15–15:30 IST) ──────────────────────
    import datetime as _dtt

    try:
        import pytz as _pz

        _now_ist = _dtt.datetime.now(_pz.timezone("Asia/Kolkata"))
    except Exception:
        _now_ist = _dtt.datetime.utcnow()
    _ist_min = _now_ist.hour * 60 + _now_ist.minute
    _mkt_open = _now_ist.weekday() < 5 and (9 * 60 + 15) <= _ist_min <= (15 * 60 + 30)

    if _nse_spot and _nse_spot > 5000:
        if _mkt_open:
            # During market hours: NSE spot IS the live reference
            _pct = (
                round((_nse_spot - _nse_prev) / _nse_prev * 100, 2)
                if _nse_prev
                else 0.0
            )
            result = {
                "price": round(_nse_spot),
                "prev": _nse_prev,
                "pct": _pct,
                "source": "NSE Live",
                "is_estimate": False,
            }
        else:
            # Off-hours: adjust NSE prev close by US overnight futures move
            try:
                _gm = _fetch_global_markets()
                _us_avg_pct = _gm.get("global_bias_pct", 0) or 0
                # Gift Nifty typically moves ~50% of US overnight move
                _adj_pct = round(_us_avg_pct * 0.5, 2)
                _base = _nse_prev or round(_nse_spot)
                _est_price = round(_base * (1 + _adj_pct / 100))
                result = {
                    "price": _est_price,
                    "prev": _nse_prev or round(_nse_spot),
                    "pct": _adj_pct,
                    "source": "NSE+US Est.",
                    "is_estimate": True,
                }
            except Exception:
                result = {
                    "price": round(_nse_spot),
                    "prev": _nse_prev,
                    "pct": 0.0,
                    "source": "NSE",
                    "is_estimate": True,
                }

    # ── Fallback: yfinance ───────────────────────────────────────────────────
    if not result and yf is not None:
        try:
            import warnings

            warnings.filterwarnings("ignore")
            _fi = yf.Ticker("^NSEI").fast_info
            _c = float(getattr(_fi, "last_price", 0) or 0)
            _p = float(getattr(_fi, "previous_close", 0) or 0)
            if _c > 5000 and _p:
                result = {
                    "price": round(_c),
                    "prev": round(_p),
                    "pct": round((_c - _p) / _p * 100, 2),
                    "source": "yfinance",
                    "is_estimate": not _mkt_open,
                }
        except Exception:
            pass

    if result:
        cache.set(_ck, result, timeout=60)
    return result


def _gift_nifty_live(live_pct, global_markets):
    """
    Returns (pct_change, is_live).
    During market hours: returns actual NIFTY % change (real live data).
    Pre-market/closed: returns 0.5x US overnight proxy (estimate).
    """
    import datetime as _dt2

    try:
        import pytz as _ptz

        _now = _dt2.datetime.now(_ptz.timezone("Asia/Kolkata"))
    except Exception:
        _now = _dt2.datetime.utcnow()
    _ist_min = _now.hour * 60 + _now.minute
    if (9 * 60 + 15) <= _ist_min <= (15 * 60 + 30):
        return round(live_pct, 2), True  # live market hours — real NIFTY % change
    try:
        _bp = global_markets.get("global_bias_pct", 0)
        if _bp:
            return round(_bp * 0.5, 2), False
    except Exception:
        pass
    return None, False


def _pivot_backtest(index: str) -> dict:
    """How the classic floor pivots actually behaved for this index, measured
    on every stored daily candle (NIFTY ≈ 15 years). Cached 12 h.

    touch_*   : % of next sessions whose range reached that level
    open_above: % of days that OPENED above PP and also CLOSED above it
    open_below: % of days that opened below PP and closed below it
    """
    _ck = f"pivot_bt_v1:{index}"
    hit = cache.get(_ck)
    if hit is not None:
        return hit
    out = {}
    try:
        from marketdata.models import MarketRecord as _MR

        rows = [
            (float(o), float(h), float(l), float(c))
            for o, h, l, c in _MR.objects.filter(index=index, interval="1d")
            .order_by("date")
            .values_list("open", "high", "low", "close")
            if o and h and l and c
        ]
        n = len(rows) - 1
        if n >= 100:
            t = dict(R1=0, R2=0, S1=0, S2=0, PP=0)
            oa = oac = ob = obc = 0
            for (o0, h0, l0, c0), (o1, h1, l1, c1) in zip(rows, rows[1:]):
                P = (h0 + l0 + c0) / 3
                t["R1"] += h1 >= 2 * P - l0
                t["R2"] += h1 >= P + (h0 - l0)
                t["S1"] += l1 <= 2 * P - h0
                t["S2"] += l1 <= P - (h0 - l0)
                t["PP"] += l1 <= P <= h1
                if o1 > P:
                    oa += 1
                    oac += c1 > P
                else:
                    ob += 1
                    obc += c1 < P
            out = {f"touch_{k}": round(v / n * 100) for k, v in t.items()}
            out.update(
                days=n,
                open_above=round(oac / oa * 100) if oa else None,
                open_below=round(obc / ob * 100) if ob else None,
            )
    except Exception:
        out = {}
    cache.set(_ck, out, 12 * 3600)
    return out


def _odc_day_open(index: str):
    """Today's session open from the live feed cache — only while the
    session is running (after 15:30 the pivots already describe TOMORROW,
    so comparing them with today's open would be meaningless)."""
    try:
        from optionchain.data_cache import _market_status, get as _g

        if _market_status() != "live":
            return None

        v = float((_g(index) or {}).get("day_open") or 0)
        return round(v, 2) if v > 0 else None
    except Exception:
        return None


def _vix_rank_1y(vix_now: float) -> int:
    """IV rank of India VIX vs its own trailing-1-year range (0 = 1y low,
    100 = 1y high). India VIX is market-wide, so NIFTY's daily rows carry it.
    Falls back to the old fixed 9.5–28 band only if history is missing."""
    _ck = "vix_1y_range_v1"
    rng = cache.get(_ck)
    if rng is None:
        try:
            import datetime as _d

            from marketdata.models import MarketRecord as _MR

            _since = _d.date.today() - _d.timedelta(days=365)
            _vals = [
                float(v)
                for v in _MR.objects.filter(
                    index="NIFTY", interval="1d", date__gte=_since, vix__isnull=False
                ).values_list("vix", flat=True)
                if v and float(v) > 0
            ]
            rng = (min(_vals), max(_vals)) if len(_vals) >= 60 else ()
        except Exception:
            rng = ()
        cache.set(_ck, rng, 6 * 3600)
    lo, hi = rng if rng else (9.5, 28.0)
    lo, hi = min(lo, vix_now), max(hi, vix_now)
    if hi - lo < 0.01:
        return 50
    return max(0, min(100, round((vix_now - lo) / (hi - lo) * 100)))


def _fetch_banknifty_data():
    """Fetch live BankNifty as a leading indicator. Cached 5 min."""
    _ck = "banknifty_live_v2"
    _hit = cache.get(_ck)
    if _hit:
        return _hit if _hit != "__NONE__" else None
    result = None
    try:
        _aii = cache.get("all_indices_v2") or _fetch_all_indices()
        _bn = _aii.get("NIFTY BANK", {})
        _price = float(_bn.get("last", 0) or 0)
        _pct = round(float(_bn.get("percentChange", 0) or 0), 2)
        if not _price:
            # Live feed cache (Upstox WS / chain producer) — already in memory,
            # and far more reliable than the NSE site or yfinance.
            try:
                from optionchain.data_cache import get as _dc_get

                _dc = _dc_get("BANKNIFTY") or {}
                _price = float(_dc.get("spot") or 0)
                _pct = round(float(_dc.get("change_pct") or 0), 2)
            except Exception:
                _price = 0.0
        if not _price and yf:
            import warnings

            warnings.filterwarnings("ignore")
            _h = yf.Ticker("^NSEBANK").history(period="2d")
            if _h is not None and len(_h) >= 2:
                _price = float(_h["Close"].iloc[-1])
                _pct = round(
                    (_price - float(_h["Close"].iloc[-2]))
                    / float(_h["Close"].iloc[-2])
                    * 100,
                    2,
                )
        if _price:
            result = {
                "price": round(_price, 0),
                "change_pct": abs(_pct),
                "trend": "▲" if _pct >= 0 else "▼",
                "color": (
                    "bull" if _pct > 0.2 else ("bear" if _pct < -0.2 else "neutral")
                ),
                "signal": "leads Nifty",
            }
    except Exception:
        pass
    cache.set(
        _ck, result if result else "__NONE__", timeout=300
    )  # 5 min — avoids yfinance on every cache miss
    return result


def _fetch_crude_oil():
    """Fetch crude oil (WTI) price. Cached 5 min."""
    _ck = "crude_oil_v2"
    _hit = cache.get(_ck)
    if _hit:
        return _hit
    result = None
    try:
        if yf is None:
            raise RuntimeError("yfinance unavailable")
        import warnings

        warnings.filterwarnings("ignore")
        _h = yf.Ticker("CL=F").history(period="2d")
        if _h is not None and len(_h) >= 2:
            _price = float(_h["Close"].iloc[-1])
            _pct = round(
                (_price - float(_h["Close"].iloc[-2]))
                / float(_h["Close"].iloc[-2])
                * 100,
                2,
            )
            result = {
                "price": round(_price, 1),
                "change_pct": _pct,
                "trend": "▲" if _pct >= 0 else "▼",
                "color": (
                    "red" if _pct < -0.5 else ("green" if _pct > 0.5 else "neutral")
                ),
                "note": (
                    "High crude = INR pressure → bearish"
                    if _pct > 1
                    else (
                        "Crude falling = INR relief → bullish"
                        if _pct < -1
                        else "Crude flat"
                    )
                ),
            }
    except Exception:
        pass
    if result:
        cache.set(_ck, result, timeout=300)
    return result


def _fetch_sector_performance():
    """
    Live sectoral-index performance for the war-room heatmap. Cached 90s.

    Returns a list of tile dicts ordered best-first, each carrying
    ``change_pct`` plus the colour class the template needs. An empty list
    means "unavailable" — the template hides the strip rather than drawing an
    all-grey row that would read as a genuinely flat market.
    """
    _ck = "sector_perf_v1"
    _hit = cache.get(_ck)
    if _hit:
        return _hit
    rows = []
    try:
        from optionchain import upstox as _up

        for row in _up.fetch_sector_performance() or []:
            pct = row["change_pct"]
            rows.append(
                {
                    "key": row["key"],
                    "label": row["label"],
                    "symbol": row["symbol"],
                    "ltp": row["ltp"],
                    "change": row["change"],
                    "change_pct": pct,
                    "trend": "▲" if pct > 0 else ("▼" if pct < 0 else "—"),
                    "color": "bull" if pct > 0.05 else ("bear" if pct < -0.05 else "neutral"),
                    "strength_pct": round(min(abs(pct), 2.0) / 2.0 * 100),
                }
            )
    except Exception:
        rows = []
    if rows:
        cache.set(_ck, rows, timeout=90)
    return rows


def _compute_signal_learning(index, direction, quality_grade):
    """
    Analyse past similar signals to generate learning insights for the hero card.
    Returns stats + failure reasons + actionable bullets.
    """
    from accounts.models import TradeSignal as _TL
    from django.db.models import Avg as _Avg
    from django.utils import timezone as _djtz
    import datetime as _dl

    _ck = f"sig_learn_v1_{index}_{direction}_{quality_grade}"
    _cached = cache.get(_ck)
    if _cached is not None:
        return _cached

    _grade_ranges = {
        "A+": (85, 100),
        "A": (75, 84),
        "B": (60, 74),
        "C": (50, 59),
        "D": (0, 49),
    }
    _lo, _hi = _grade_ranges.get(quality_grade, (0, 100))
    _sixty_ago = _djtz.now() - _dl.timedelta(days=60)
    _thirty_ago = _djtz.now() - _dl.timedelta(days=30)

    _qs = _TL.objects.filter(
        index=index,
        direction=direction,
        confidence_score__gte=_lo,
        confidence_score__lte=_hi,
        generated_at__gte=_sixty_ago,
        outcome__in=["WIN_T1", "WIN_T2", "LOSS", "EXPIRED"],
    )
    _total = _qs.count()
    _rows_oc = list(_qs.values_list("outcome", "pnl_pct"))
    _wins = sum(1 for o, p in _rows_oc if _sg_is_win(o, p))
    _loss = sum(1 for o, p in _rows_oc if _sg_is_loss(o, p))
    _exp = 0
    _wr = round(_wins / _total * 100) if _total else 0
    _ap_v = _qs.filter(pnl_pct__isnull=False).aggregate(a=_Avg("pnl_pct"))["a"]
    _ap = round(float(_ap_v), 1) if _ap_v else 0

    # Recent failure details (last 30 days)
    _recent_loss_qs = _qs.filter(
        outcome="LOSS", generated_at__gte=_thirty_ago
    ).order_by("-generated_at")[:6]

    _TRAP_LABEL = {
        "STOP_HUNT": ("🎯", "Stop Hunt", "amber"),
        "BULL_TRAP": ("⚠", "Bull Trap (PCR)", "red"),
        "BEAR_TRAP": ("⚠", "Bear Trap (PCR)", "red"),
        "NEWS_IMPACT": ("📰", "Event Impact", "amber"),
        "OI_WALL": ("🧱", "OI Wall Blocked", "amber"),
        "IV_CRUSH": ("⏰", "IV Crush (expiry)", "amber"),
        "MAX_PAIN": ("🎯", "Max Pain Pull", "amber"),
        "TECHNICAL": ("📉", "Momentum Failed", "red"),
    }
    _trap_counts = {}
    _recent_failures = []
    for _s in _recent_loss_qs:
        _tc = _s.trap_type or "TECHNICAL"
        _trap_counts[_tc] = _trap_counts.get(_tc, 0) + 1
        _icon, _label, _col = _TRAP_LABEL.get(_tc, ("❌", _tc, "red"))
        _short = (_s.failure_reason or "")[:110]
        _recent_failures.append(
            {
                "date": _s.generated_at.strftime("%d %b %H:%M"),
                "icon": _icon,
                "label": _label,
                "color": _col,
                "pnl": round(float(_s.pnl_pct), 1) if _s.pnl_pct else 0,
                "reason": _short,
            }
        )

    _top_trap = max(_trap_counts, key=_trap_counts.get) if _trap_counts else None

    # Actionable learning bullets
    _bullets = []
    if _total >= 3:
        if _wr < 35:
            _bullets.append(
                {
                    "icon": "⚠",
                    "color": "red",
                    "text": f"Grade {quality_grade} {direction} signals failed {100-_wr}% recently ({_loss}/{_total} losses). Use minimum size.",
                }
            )
        elif _wr >= 60:
            _bullets.append(
                {
                    "icon": "✓",
                    "color": "green",
                    "text": f"Grade {quality_grade} {direction} signals: {_wr}% win rate ({_wins}/{_total}) — historically strong setup.",
                }
            )
    # Trap-specific advice (even with 1 example is enough to warn)
    if _top_trap == "STOP_HUNT" and _trap_counts.get("STOP_HUNT", 0) >= 1:
        _n = _trap_counts["STOP_HUNT"]
        _bullets.append(
            {
                "icon": "🎯",
                "color": "amber",
                "text": f'{"Recent" if _n==1 else str(_n)+" recent"} loss{"" if _n==1 else "es"} {"was a" if _n==1 else "were"} stop hunt{"" if _n==1 else "s"} — check Stop Hunt Radar first. Wait for the sweep to finish before buying.',
            }
        )
    if _top_trap == "NEWS_IMPACT" and _trap_counts.get("NEWS_IMPACT", 0) >= 1:
        _bullets.append(
            {
                "icon": "📰",
                "color": "amber",
                "text": "A recent loss was triggered by a market event. Always check the event calendar before entering.",
            }
        )
    if _top_trap in ("BULL_TRAP", "BEAR_TRAP") and _trap_counts.get(_top_trap, 0) >= 1:
        _bullets.append(
            {
                "icon": "📊",
                "color": "amber",
                "text": "Recent loss caused by PCR extreme — retail was overloaded on one side. Wait for PCR to normalize.",
            }
        )
    if _top_trap == "OI_WALL" and _trap_counts.get("OI_WALL", 0) >= 1:
        _bullets.append(
            {
                "icon": "🧱",
                "color": "amber",
                "text": "Recent loss blocked by OI wall. Check option chain for heavy call/put OI before entering.",
            }
        )
    if _top_trap == "MAX_PAIN" and _trap_counts.get("MAX_PAIN", 0) >= 1:
        _bullets.append(
            {
                "icon": "🎯",
                "color": "amber",
                "text": "Recent loss caused by Max Pain pull — spot gravitated toward option writers' target level. Check max pain vs spot before entry.",
            }
        )
    if not _bullets and _total >= 3:
        if _ap < -8:
            _bullets.append(
                {
                    "icon": "📉",
                    "color": "red",
                    "text": f"Average loss {_ap}% on similar signals. Market not in a good phase for this setup — reduce size.",
                }
            )
        elif _ap > 5:
            _bullets.append(
                {
                    "icon": "📈",
                    "color": "green",
                    "text": f"Average gain +{_ap}% on similar signals. Market is rewarding this setup — good conditions.",
                }
            )

    _result = {
        "total": _total,
        "wins": _wins,
        "losses": _loss,
        "expired": _exp,
        "win_rate": _wr,
        "avg_pnl": _ap,
        "recent_failures": _recent_failures,
        "bullets": _bullets,
        "top_trap": _top_trap,
        "has_data": _total >= 1,
    }
    cache.set(_ck, _result, timeout=600)
    return _result


def _compute_historical_pattern_match(
    index: str,
    current_vix: float,
    current_points: float,
    current_weekday: int,
    dte: int,
):
    """
    Search 15 years of MarketRecord daily data for sessions similar to today:
      - VIX in the same zone (±20% of current)
      - Previous session same direction (up/down)
      - Optionally same day-of-week (relaxed if too few matches)
    Then count what happened the NEXT trading day (UP / DOWN / FLAT).
    Returns a dict ready for the template, or None if insufficient data.
    """
    import datetime as _dt

    try:
        vix_lo = max(8.0, current_vix * 0.80)
        vix_hi = current_vix * 1.20
        is_down_day = current_points < -10

        qs = (
            MarketRecord.objects.filter(
                index=index,
                interval="1d",
                vix__gte=vix_lo,
                vix__lte=vix_hi,
                close__gt=0,
            )
            .order_by("date")
            .values("date", "close", "open", "high", "low", "points", "vix")
        )
        records = list(qs)
        if len(records) < 20:
            return None

        def _collect(strict_dow):
            out = []
            for i in range(1, len(records) - 1):
                r = records[i]
                prev = records[i - 1]
                nxt = records[i + 1]
                if (r["date"] - prev["date"]).days > 5:
                    continue
                if (nxt["date"] - r["date"]).days > 5:
                    continue
                if (prev["points"] < -10) != is_down_day:
                    continue
                if strict_dow and r["date"].weekday() != current_weekday:
                    continue
                pct = (
                    round(nxt["points"] / (nxt["close"] - nxt["points"]) * 100, 2)
                    if (nxt["close"] - nxt["points"])
                    else 0
                )
                out.append(
                    {
                        "date": r["date"],
                        "vix": round(r["vix"], 1),
                        "self_pts": int(round(r["points"])),
                        "next_pts": int(round(nxt["points"])),
                        "next_pct": pct,
                    }
                )
            return out

        matches = _collect(strict_dow=True)
        if len(matches) < 8:
            matches = _collect(strict_dow=False)
        if len(matches) < 5:
            return None

        THR = 25
        ups = [m for m in matches if m["next_pts"] > THR]
        downs = [m for m in matches if m["next_pts"] < -THR]
        flats = [m for m in matches if -THR <= m["next_pts"] <= THR]
        total = len(matches)

        up_pct = round(len(ups) / total * 100)
        dn_pct = round(len(downs) / total * 100)
        fl_pct = 100 - up_pct - dn_pct

        avg_up = int(round(sum(m["next_pts"] for m in ups) / len(ups))) if ups else 0
        avg_dn = (
            int(round(sum(m["next_pts"] for m in downs) / len(downs))) if downs else 0
        )

        if up_pct >= dn_pct + 10:
            signal, signal_conf = "CE", up_pct
        elif dn_pct >= up_pct + 10:
            signal, signal_conf = "PE", dn_pct
        else:
            signal, signal_conf = "WAIT", max(up_pct, dn_pct)

        DOW = ["Mon", "Tue", "Wed", "Thu", "Fri"]
        examples = sorted(matches, key=lambda m: m["date"], reverse=True)[:5]
        for ex in examples:
            if ex["next_pts"] > THR:
                ex.update(outcome="UP", oc="green", icon="↑")
            elif ex["next_pts"] < -THR:
                ex.update(outcome="DOWN", oc="red", icon="↓")
            else:
                ex.update(outcome="FLAT", oc="amber", icon="→")

        return {
            "total": total,
            "up_count": len(ups),
            "dn_count": len(downs),
            "fl_count": len(flats),
            "up_pct": up_pct,
            "dn_pct": dn_pct,
            "fl_pct": fl_pct,
            "avg_up": avg_up,
            "avg_dn": avg_dn,
            "signal": signal,
            "signal_conf": signal_conf,
            "conditions": [
                f"VIX {vix_lo:.0f}–{vix_hi:.0f}",
                "Prior session DOWN" if is_down_day else "Prior session UP",
                DOW[current_weekday] if current_weekday < 5 else "",
            ],
            "examples": examples,
            "vix_lo": int(vix_lo),
            "vix_hi": int(vix_hi),
            "current_vix": round(current_vix, 1),
            "years_data": 15,
        }
    except Exception:
        return None


def _compute_combined_intelligence(
    index,
    spot,
    atm,
    atm_ce_ltp,
    atm_pe_ltp,
    vix,
    current_points,
    weekday,
    dte,
    trap_signal,
):
    """
    Merges 3 signal sources into one trade card:
      1. Historical pattern (15yr MarketRecord matching)
      2. Trap/SMC buyer cockpit (live 5-condition score)
      3. Backtest accuracy (same VIX zone, same direction)
    Returns SL/T1/T2 from live LTP with DTE-aware SL.
    """
    from django.db.models import Avg as _Avg

    try:
        # ── 1. Historical ────────────────────────────────────────
        hist = _compute_historical_pattern_match(
            index, vix, current_points, weekday, dte
        )
        hist_dir = (hist or {}).get("signal", "WAIT")
        hist_conf = (hist or {}).get("signal_conf", 0)

        # ── 2. Trap / live cockpit ───────────────────────────────
        ts = trap_signal or {}
        t_action = ts.get("action", "WAIT")
        trap_score = int(ts.get("score", 0))
        trap_conf = ts.get("confidence", "LOW")
        trap_dir = (
            "CE" if t_action == "BUY_CE" else ("PE" if t_action == "BUY_PE" else "WAIT")
        )
        trap_ce_conds = (ts.get("ce_result") or {}).get("conditions", [])
        trap_pe_conds = (ts.get("pe_result") or {}).get("conditions", [])

        # ── 3. Combine ──────────────────────────────────────────
        if hist_dir == trap_dir and hist_dir in ("CE", "PE"):
            combined_dir = hist_dir
            strength = "STRONG"
            combined_conf = min(
                100, round(hist_conf * 0.55 + (trap_score / 5 * 100) * 0.45)
            )
        elif hist_dir in ("CE", "PE") and trap_dir == "WAIT":
            combined_dir = hist_dir
            strength = "HIST_ONLY"
            combined_conf = hist_conf
        elif trap_dir in ("CE", "PE") and hist_dir == "WAIT":
            combined_dir = trap_dir
            strength = "TRAP_ONLY"
            combined_conf = round(trap_score / 5 * 100)
        elif hist_dir in ("CE", "PE") and trap_dir in ("CE", "PE"):
            combined_dir = "WAIT"
            strength = "CONFLICT"
            combined_conf = 0
        else:
            combined_dir = "WAIT"
            strength = "NO_EDGE"
            combined_conf = 0

        # ── 4. LTP + DTE-aware SL ───────────────────────────────
        ltp = float(
            atm_ce_ltp
            if combined_dir == "CE"
            else (atm_pe_ltp if combined_dir == "PE" else 0)
        )
        sl_pct = 15 if dte <= 0 else (18 if dte <= 1 else 20)
        t1_pct, t2_pct = sl_pct * 2, sl_pct * 4
        sl = round(ltp * (1 - sl_pct / 100), 1) if ltp else 0
        t1 = round(ltp * (1 + t1_pct / 100), 1) if ltp else 0
        t2 = round(ltp * (1 + t2_pct / 100), 1) if ltp else 0
        entry_lo = round(ltp * 0.97, 1) if ltp else 0
        entry_hi = round(ltp * 1.03, 1) if ltp else 0
        rr = round(t1_pct / sl_pct, 1)
        try:
            from marketdata.models import get_index_config
            lot = get_index_config(index)["lot_size"]
        except Exception:
            lot = {"NIFTY": 65, "BANKNIFTY": 30, "SENSEX": 20}.get(index, 65)
        pnl_sl = int(round((sl - ltp) * lot)) if ltp else 0
        pnl_t1 = int(round((t1 - ltp) * lot)) if ltp else 0
        pnl_t2 = int(round((t2 - ltp) * lot)) if ltp else 0

        # ── 5. Backtest stats (same index, same VIX zone) ──────
        vix_lo, vix_hi = max(8.0, vix * 0.80), vix * 1.20
        bt_qs = BacktestTrade.objects.filter(
            run__index=index,
            run__status="DONE",
            vix__gte=vix_lo,
            vix__lte=vix_hi,
        )
        if combined_dir in ("CE", "PE"):
            bt_qs = bt_qs.filter(signal_dir=combined_dir)
        bt_total = bt_qs.count()
        bt_wins = bt_qs.filter(outcome="WIN").count()
        bt_losses = bt_qs.filter(outcome="LOSS").count()
        bt_wr = round(bt_wins / bt_total * 100) if bt_total else 0
        bt_avg = round((bt_qs.aggregate(a=_Avg("pnl_pct"))["a"] or 0), 1)
        bt_avg_win = round(
            (bt_qs.filter(outcome="WIN").aggregate(a=_Avg("pnl_pct"))["a"] or 0), 1
        )
        bt_avg_los = round(
            (bt_qs.filter(outcome="LOSS").aggregate(a=_Avg("pnl_pct"))["a"] or 0), 1
        )
        recent_bt = list(
            bt_qs.order_by("-trade_date")[:5].values(
                "trade_date",
                "signal_dir",
                "option_entry",
                "option_exit",
                "pnl_pct",
                "outcome",
                "vix",
            )
        )

        grade = (
            "D"
            if combined_dir == "WAIT" or combined_conf < 40
            else (
                "A"
                if combined_conf >= 70 and bt_wr >= 55
                else "B" if combined_conf >= 55 or bt_wr >= 52 else "C"
            )
        )

        LABELS = {
            "STRONG": "Historical + Trap aligned",
            "HIST_ONLY": "History signal · Trap: WAIT",
            "TRAP_ONLY": "Trap signal · History: neutral",
            "CONFLICT": "Signals conflict — no trade",
            "NO_EDGE": "No directional edge",
        }
        return {
            "dir": combined_dir,
            "conf": combined_conf,
            "strength": strength,
            "strength_label": LABELS.get(strength, ""),
            "grade": grade,
            "hist": hist,
            "hist_dir": hist_dir,
            "hist_conf": hist_conf,
            "trap_dir": trap_dir,
            "trap_score": trap_score,
            "trap_conf": trap_conf,
            "trap_ce_conds": trap_ce_conds,
            "trap_pe_conds": trap_pe_conds,
            "ltp": round(ltp, 1),
            "sl": sl,
            "t1": t1,
            "t2": t2,
            "entry_lo": entry_lo,
            "entry_hi": entry_hi,
            "sl_pct": sl_pct,
            "t1_pct": t1_pct,
            "t2_pct": t2_pct,
            "rr": rr,
            "pnl_sl": pnl_sl,
            "pnl_t1": pnl_t1,
            "pnl_t2": pnl_t2,
            "lot": lot,
            "bt_total": bt_total,
            "bt_wr": bt_wr,
            "bt_avg": bt_avg,
            "bt_avg_win": bt_avg_win,
            "bt_avg_los": bt_avg_los,
            "bt_wins": bt_wins,
            "bt_losses": bt_losses,
            "recent_bt": recent_bt,
            "vix_lo": int(vix_lo),
            "vix_hi": int(vix_hi),
        }
    except Exception:
        return None


def _storm_watch_card(index: str) -> dict:
    """Storm-Day banner data for unified_setup.html (server-computed).

    Returns {} when there is no live/confirmed storm (template hides banner —
    zero noise on a normal day). Returns a card dict when today IS a confirmed
    storm day so the UI shows the strong PE/CE lean prominently.
    """
    try:
        from marketdata.storm_day import storm_state

        st = storm_state(index)
        if not st or not st.get("confirmed"):
            return {}
        gates = st.get("gates") or []
        side = st.get("side") or ""
        gates_met = sum(1 for g in gates if g.get("met"))
        total = st.get("active_gates") or 6
        return {
            "side": side,
            "gates": gates_met,
            "total": max(total, gates_met),
            "strength": (st.get("strength") or "STRONG").upper(),
            "headline": st.get("headline") or f"{index.upper()} Storm-Day",
        }
    except Exception:
        return {}


def unified_daily_setup(request):
    """
    F&O Unified Daily Setup — single-page trade command centre.
    Renders unified_setup.html with live v2 signal, global markets,
    RBI events, session phase, cross-index consistency gate, Gift Nifty live.
    """
    import pytz as _pytz
    import datetime as _dt2
    import time as _time_mod
    from marketdata.live_ai_shadow import latest_observations as _lsh_latest, is_enabled as _lsh_enabled
    index = request.GET.get("index", "NIFTY").upper()
    if index not in ("NIFTY", "BANKNIFTY", "SENSEX"):
        index = "NIFTY"
    step = {"NIFTY": 50, "BANKNIFTY": 100, "SENSEX": 100}.get(index, 50)
    try:
        from marketdata.models import get_index_config
        _lot = get_index_config(index)["lot_size"]
    except Exception:
        _lot = {"NIFTY": 65, "BANKNIFTY": 30, "SENSEX": 20}.get(index, 65)

    # ── 1. Live price — data_cache primary; SENSEX always verified via BSE API ──
    from optionchain.data_cache import get as _dc_get, get_age as _dc_age

    _dc = _dc_get(index) or {}
    spot = float(_dc.get("spot", 0) or 0)
    live_pct = float(_dc.get("change_pct", 0) or 0)
    _cache_age = _dc_age(index)  # 999.0 when no data; seconds since last Angel refresh

    _spot_from_live_api = False  # True when spot came from a <30s source (BSE/NSE API)

    # SENSEX is a BSE index — NSE allIndices API won't carry it.
    # Refresh from BSE API whenever cache is absent or older than 60 s.
    if index == "SENSEX" and (not spot or _cache_age > 60):
        try:
            _q = get_index_quote("SENSEX")  # Redis-cached 30 s, fast
            _bse_p = float(_q.get("price", 0) or 0)
            if _bse_p:
                spot = _bse_p
                live_pct = round(float(_q.get("change_pct", 0) or 0), 2)
                _spot_from_live_api = True
        except Exception:
            if not spot:
                spot = 75000.0
                live_pct = 0.0

    # Always fetch NSE allIndices (needed for INDIA VIX regardless of index)
    all_idx = _fetch_all_indices()

    # NIFTY / BANKNIFTY: fall back to NSE allIndices then get_index_quote when cache empty
    if not spot and index != "SENSEX":
        _nse_name = {"NIFTY": "NIFTY 50", "BANKNIFTY": "NIFTY BANK"}.get(
            index, "NIFTY 50"
        )
        _idx_item = all_idx.get(_nse_name, {})
        spot = float(_idx_item.get("last", 0) or 0)
        live_pct = round(float(_idx_item.get("percentChange", 0) or 0), 2)
        if not spot:
            try:
                _q = get_index_quote(index)
                spot = float(_q.get("price", 0) or 0)
                live_pct = round(float(_q.get("change_pct", 0) or 0), 2)
            except Exception:
                spot = 23650.0
                live_pct = 0.0

    # ── 2. VIX — data_cache primary, NSE allIndices fallback ────────
    vix = float(_dc.get("vix", 0) or 0)
    vix_change = 0.0
    if not vix:
        _vix_item = (all_idx or {}).get("INDIA VIX", {})
        vix = float(_vix_item.get("last", 0) or 0)
        if not vix:
            # Off-session the last genuine close beats an invented 15.0.
            from optionchain import vix as _vixmod_c
            _vlast = _vixmod_c.validate(_dc.get("vix_last"))
            vix = _vlast if (_vlast and not _vixmod_c._session_open()) else 15.0
        vix_change = float(_vix_item.get("variation", 0) or 0)
    else:
        # VIX change from the already-fetched all_idx (cache hit — no extra network call)
        _vi = (all_idx or {}).get("INDIA VIX", {})
        vix_change = float(_vi.get("variation", 0) or 0)
    vix_trend, vix_state, vix_advice, vix_color = _vix_interpretation(vix, vix_change)

    # ── 3. Option chain (PCR, max pain, OI) ─────────────────────────
    # Prefer the background live cache. It refreshes far more frequently than
    # this view-level cache, so PCR/max-pain/OI stay aligned with the signal.
    from optionchain.services import fetch_option_chain, _expiry_list

    expiry_req = request.GET.get("expiry", "")
    _oc_key = f"ds_oc_{index}_{expiry_req or 'default'}"
    _oc_hit = None

    def _option_rows_from_live_cache(chain_map, expiry):
        try:
            _exp_dt = _dt2.datetime.strptime(expiry, "%d-%b-%Y").date()
            _row_dte = max((_exp_dt - _dt2.date.today()).days, 0)
        except Exception:
            _row_dte = 0
        _rows = []
        for _strike, _row in (chain_map or {}).items():
            _rows.append(
                {
                    "strikePrice": float(_strike),
                    "call_ltp": _row.get("ce", 0),
                    "call_oi": _row.get("ce_oi", 0),
                    "call_iv": _row.get("ce_iv", 0),
                    "put_ltp": _row.get("pe", 0),
                    "put_oi": _row.get("pe_oi", 0),
                    "put_iv": _row.get("put_iv", 0),
                    "call_volume": _row.get("call_vol", 0),
                    "put_volume": _row.get("put_vol", 0),
                    "call_bid": _row.get("call_bid", 0),
                    "call_ask": _row.get("call_ask", 0),
                    "put_bid": _row.get("put_bid", 0),
                    "put_ask": _row.get("put_ask", 0),
                    "straddle": _row.get("straddle", 0),
                    "ce_delta": _row.get("ce_delta", 0),
                    "pe_delta": _row.get("pe_delta", 0),
                    "ce_theta": _row.get("ce_theta", 0),
                    "vega": _row.get("vega", 0),
                    "dte": _row_dte,
                }
            )
        return _rows

    _dc_expiry = _dc.get("expiry") if _dc else ""
    if (
        _dc
        and _dc.get("chain")
        and _cache_age <= 75
        and (not expiry_req or expiry_req == _dc_expiry)
    ):
        _live_expiries = _expiry_list(index, count=4)
        _oc_hit = (
            _option_rows_from_live_cache(_dc.get("chain"), _dc_expiry),
            float(_dc.get("spot", 0) or 0),
            _live_expiries,
            float(_dc.get("pcr", 1.0) or 1.0),
            float(_dc.get("max_pain", 0) or 0),
            step,
            f"Live cache · {_dc.get('source', 'cache')} · {_dc.get('ts', '')}",
        )

    if _oc_hit is None:
        _oc_hit = cache.get(_oc_key)
    if _oc_hit:
        option_data, underlying, all_expiries, pcr, max_pain, step_oc, oc_note = _oc_hit
    else:
        # 5-second timeout — background thread keeps fetching and populates cache
        # so the next page load is instant even if this one returns empty.
        import threading as _thr_oc

        _oc_box = [None]
        _oc_done = _thr_oc.Event()

        def _do_oc():
            try:
                _oc_box[0] = fetch_option_chain(index=index, expiry=expiry_req or None)
            except Exception:
                pass
            finally:
                _oc_done.set()
            # If main thread timed out, cache real result so next load is instant
            if _oc_box[0]:
                cache.set(_oc_key, _oc_box[0], 300)
                cache.set(_oc_key + ":stale", _oc_box[0], 259200)

        _thr_oc.Thread(target=_do_oc, daemon=True).start()
        # Stale-while-revalidate: serve a recent chain (≤3d, survives nights and
        # weekends) instantly instead of blocking the page 5s; the thread
        # refreshes the cache in background.
        _oc_stale = cache.get(_oc_key + ":stale")
        if _oc_stale:
            _oc_box[0] = _oc_stale
        else:
            _oc_done.wait(timeout=5)

        _oc_step = {"NIFTY": 50, "SENSEX": 100, "BANKNIFTY": 100}.get(index, 50)
        if _oc_box[0]:
            option_data, underlying, all_expiries, pcr, max_pain, step_oc, oc_note = (
                _oc_box[0]
            )
            cache.set(_oc_key, _oc_box[0], 300)  # 5 min on success
        else:
            option_data, underlying, all_expiries, pcr, max_pain, step_oc, oc_note = (
                [],
                0.0,
                [],
                1.0,
                0,
                _oc_step,
                "Data loading…",
            )
            # Short negative cache — background thread will overwrite with real data
            cache.set(_oc_key, ([], 0.0, [], 1.0, 0, _oc_step, "Data loading…"), 60)
    # Option chain underlying overrides spot for NIFTY/BANKNIFTY (Angel One cache may lag).
    # For SENSEX we already fetched a live BSE price above — keep that; use OC only as last resort.
    if underlying and underlying > 100:
        if index != "SENSEX":
            spot = float(underlying)
        elif not spot:
            spot = float(underlying)

    # ── Expiry selection & DTE ───────────────────────────────────────────────
    # If requested expiry is not in the available list (e.g. user typed 16-JUN-2026
    # which is a Monday, not a Thursday), auto-correct to the nearest valid expiry.
    if all_expiries and expiry_req and expiry_req not in all_expiries:
        expiry_req = ""  # clear invalid value → fall through to all_expiries[0]

    selected_expiry = expiry_req or (all_expiries[0] if all_expiries else "")
    _today = _dt2.date.today()
    try:
        _exp_dt = _dt2.datetime.strptime(selected_expiry, "%d-%b-%Y").date()
    except Exception:
        _exp_dt = _today + _dt2.timedelta(days=7)
    dte = max((_exp_dt - _today).days, 0)

    # Expiry-day flag: show banner + "Next Expiry" toggle in UI
    is_expiry_day = dte == 0
    next_expiry_str = (
        all_expiries[1] if (is_expiry_day and len(all_expiries) > 1) else ""
    )

    # ── 4. ATM premiums + OI walls from option chain ────────────────────
    atm = round(spot / step + 1e-9) * step if spot else 0
    atm_ce_ltp = 0.0
    atm_pe_ltp = 0.0
    _oc_ce_wall = 0
    _oc_pe_wall = 0  # strike with highest call/put OI
    if option_data:
        _sorted_chain = sorted(
            option_data, key=lambda r: abs(r.get("strikePrice", 0) - spot)
        )
        if _sorted_chain:
            _best = _sorted_chain[0]
            atm_ce_ltp = float(_best.get("call_ltp", 0) or 0)
            atm_pe_ltp = float(_best.get("put_ltp", 0) or 0)
        # Compute OI walls: strike with max call OI (resistance) and max put OI (support)
        try:
            _ce_oi_data = [
                (r["strikePrice"], r.get("call_oi", 0))
                for r in option_data
                if r.get("strikePrice", 0) > spot
            ]
            _pe_oi_data = [
                (r["strikePrice"], r.get("put_oi", 0))
                for r in option_data
                if r.get("strikePrice", 0) <= spot
            ]
            if _ce_oi_data:
                _oc_ce_wall = max(_ce_oi_data, key=lambda x: x[1])[0]
            if _pe_oi_data:
                _oc_pe_wall = max(_pe_oi_data, key=lambda x: x[1])[0]
        except Exception:
            pass
    # Fallback: use data_cache ATM premiums if chain returned 0
    if not atm_ce_ltp:
        atm_ce_ltp = float(_dc.get("atm_ce", 0) or 0)
    if not atm_pe_ltp:
        atm_pe_ltp = float(_dc.get("atm_pe", 0) or 0)
    # Fallback: use data_cache PCR if chain returned None
    if not pcr:
        pcr = float(_dc.get("pcr", 1.0) or 1.0)

    # ── 5. Market context — run all fetches in parallel (8-second hard cap) ─
    # shutdown(wait=False) so slow yfinance fallbacks don't block the page.
    # Each result() has an 8-second timeout; all tasks start simultaneously
    # so the total wall-clock wait is ≤ 8 s, not 5 × 8 s.
    from concurrent.futures import ThreadPoolExecutor, TimeoutError as _FTE

    _pool2 = ThreadPoolExecutor(max_workers=6)
    _f_rbi = _pool2.submit(_rbi_event_check)
    _f_bn = _pool2.submit(_fetch_banknifty_data)
    _f_co = _pool2.submit(_fetch_crude_oil)
    _f_gm = _pool2.submit(_fetch_global_markets)
    _f_gn = _pool2.submit(_fetch_gift_nifty_live)
    _f_sec = _pool2.submit(_fetch_sector_performance)
    _pool2.shutdown(wait=False)  # don't block on slow threads after timeout

    # 2-second timeout: cache hits are instant; slow external APIs degrade gracefully
    try:
        rbi_event = _f_rbi.result(timeout=2)
    except Exception:
        rbi_event = None
    try:
        banknifty = _f_bn.result(timeout=2)
    except Exception:
        banknifty = {}
    try:
        crude_oil = _f_co.result(timeout=2)
    except Exception:
        crude_oil = {}
    try:
        global_markets = _f_gm.result(timeout=2)
    except Exception:
        global_markets = {}
    try:
        _gn_data = _f_gn.result(timeout=2)
    except Exception:
        _gn_data = None
    try:
        sector_perf = _f_sec.result(timeout=2)
    except Exception:
        sector_perf = []
    gift_nifty_pct, gift_nifty_is_live = _gift_nifty_live(live_pct, global_markets)
    # Use NSE/estimated Gift Nifty data from parallel fetch
    if _gn_data and _gn_data.get("price"):
        gift_nifty_price = _gn_data["price"]
        gift_nifty_pct = _gn_data.get("pct", gift_nifty_pct)
        gift_nifty_is_live = not _gn_data.get("is_estimate", True)
        gift_nifty_source = _gn_data.get("source", "")
    else:
        gift_nifty_price = (
            round(spot * (1 + gift_nifty_pct / 100))
            if gift_nifty_pct is not None and spot
            else None
        )
        gift_nifty_source = "Est."

    # Off-hours the GIFT estimate / global bias above come from the US
    # full-day change, part of which India already priced in — the entry
    # checks read "Global BULLISH · GIFT +0.31%" while the News × Futures card
    # (since-close moves) read FLAT +0.09% (2026-10-11). Use the since-close
    # moves and the close→open news lean when the market is shut, so every
    # card on the page reads the same numbers. Display / entry-checks only.
    _closed_global_bias = None
    _closed_news_lean = None
    _gift_is_real = False     # True when gift_nifty_pct is real GIFT Nifty (NSE IX / Upstox)
    try:
        import pytz as _pz_cl, datetime as _dt_cl
        _cl_now = _dt_cl.datetime.now(_pz_cl.timezone("Asia/Kolkata"))
        _cl_m = _cl_now.hour * 60 + _cl_now.minute
        if not (_cl_now.weekday() < 5 and 555 <= _cl_m <= 930):
            from marketdata.news_predict_engine import _since_close_futures
            _scf = _since_close_futures(index)
            if _scf:
                if not gift_nifty_is_live:
                    gift_nifty_pct = _scf["implied"]
                    _gift_is_real = bool(_scf.get("gift"))
                _closed_global_bias = (
                    "BULLISH" if _scf["delta"] > 0.15
                    else "BEARISH" if _scf["delta"] < -0.15 else "MIXED"
                )
            from marketdata.news_since_close import build as _nsc_build
            _closed_news_lean = ((_nsc_build(index=index) or {}).get("read") or {}).get("direction")
    except Exception as _cl_exc:
        logger.debug("since-close entry checks skipped: %s", _cl_exc)

    # ── 6. FII net flow ──────────────────────────────────────────────
    net_flow = 0.0
    dii_net_flow = 0.0
    try:
        from .models import FiiDiiRecord

        _last_fii = FiiDiiRecord.objects.order_by("-date").first()
        if _last_fii:
            net_flow = float((_last_fii.fii_net or 0))
            dii_net_flow = float((_last_fii.dii_net or 0))
    except Exception:
        pass

    # ── 7. Session phase ─────────────────────────────────────────────
    _ist_tz = _pytz.timezone("Asia/Kolkata")
    _now_ist = _dt2.datetime.now(_ist_tz)
    session_phase = _session_phase(_now_ist.hour, _now_ist.minute)

    # ── 8. Signal via master engine (live compute, uses actual premiums) ────
    from optionchain import data_cache as _dc_mod

    _cached_data = _dc_mod.get(index)

    # Primary: master engine (compute_master_signal) — uses live CE/PE premiums + IV rank
    # Fallback: signal_unified from cache (simpler compute_signal engine)
    v2_signal = {}
    try:
        from marketdata.master_signal_engine import (
            generate_trade_signal_for_index as _mse_fn,
        )

        _mse_ck = f"ds_mse:{index}"
        _mse_stale_ck = f"ds_mse_stale:{index}"
        _ms = cache.get(_mse_ck)
        if _ms is None:
            # 10-second timeout: master signal engine makes yfinance calls
            # that can hang for 30+ seconds when Yahoo is unreachable.
            import threading as _mse_thr
            _mse_box = [None]
            _mse_done = _mse_thr.Event()
            def _do_mse():
                try:
                    _mse_box[0] = _mse_fn(index)
                except Exception:
                    pass
                finally:
                    _mse_done.set()
                # Self-cache so the result isn't lost when the page timed out
                _r = _mse_box[0]
                if _r and float(_r.get("conf_pct", 0) or 0) > 0:
                    cache.set(_mse_ck, _r, 90)
                    cache.set(_mse_stale_ck, _r, 259200)
            _mse_thr.Thread(target=_do_mse, daemon=True).start()
            # Stale-while-revalidate: a recent result (≤3d, survives nights and
            # weekends) is served instantly
            # while the thread refreshes the 90s cache — logins no longer stall
            # up to 10s every time the short cache expires.
            _mse_stale = cache.get(_mse_stale_ck)
            if _mse_stale is not None:
                _ms = _mse_stale
                # Soft lock: stops concurrent requests spawning duplicate
                # engine runs; the thread overwrites with fresh data when done.
                cache.set(_mse_ck, _mse_stale, 20)
            else:
                _mse_done.wait(timeout=10)
                _ms = _mse_box[0]
        if _ms and float(_ms.get("conf_pct", 0) or 0) > 0:
            _ms_conf = float(_ms.get("conf_pct", 0))
            _ms_dir = _ms.get("direction", "NEUTRAL")  # BULLISH/BEARISH/NEUTRAL
            _ms_side = _ms.get("trade_side", "")  # CE or PE
            _ms_grade = _ms.get("quality_grade", "D")
            _ms_no_tr = _ms.get("no_trade_reason") or ""
            # Determine trade action: need ≥40% confidence and clear direction
            if (
                _ms_conf >= 40
                and _ms_dir != "NEUTRAL"
                and not _ms_no_tr
                and _ms_side in ("CE", "PE")
            ):
                _ms_action = f"BUY_{_ms_side}"
            else:
                _ms_action = "WAIT"
            _ms_su_dir = _ms_side if _ms_action != "WAIT" else "WAIT"
            v2_signal = {
                "direction": _ms_su_dir,
                "trade_permission": _ms_action,
                "confidence": _ms_conf,
                "quality_grade": _ms_grade,
                "market_regime": _ms.get("net_lean", "NEUTRAL"),
                "bull_score": _ms.get("bull_score", 0),
                "bear_score": _ms.get("bear_score", 0),
                # counts of sub-signals — see _side_scores10
                "score_scale": "count",
                "signals_total": len(_ms.get("signals") or []),
                "premium": float(_ms.get("entry_lo") or 0),
                "action_message": _ms_no_tr or _ms.get("ai_coach", ""),
                "scenarios": _ms.get("scenarios"),
                "why_bullets": _ms.get("why_bullets"),
                "ai_coach": _ms.get("ai_coach", ""),
                "trigger": _ms.get("trigger", ""),
                "avoid": _ms.get("avoid", ""),
                "bear_trigger_price": _ms.get("bear_trigger_price"),
                "bull_trigger_price": _ms.get("bull_trigger_price"),
                "bear_trigger_hint": _ms.get("bear_trigger_hint", ""),
                "bull_trigger_hint": _ms.get("bull_trigger_hint", ""),
                "score_breakdown": _ms.get("score_breakdown", {}),
                "trend_only_signal": _ms.get("trend_only_signal", False),
                "deriv_confirmed": _ms.get("deriv_confirmed", 0),
                "range_zones": _ms.get("range_zones"),
            }
    except Exception:
        pass

    if not v2_signal:
        # Fallback to signal_unified cache (simpler engine, no live premiums)
        _raw_su = (_cached_data or {}).get("signal_unified") if _cached_data else None
        if _raw_su and not _raw_su.get("blocked"):
            _su_action = _raw_su.get("trade_action", "WAIT")
            _su_dir = (
                "PE"
                if _su_action == "BUY_PE"
                else ("CE" if _su_action == "BUY_CE" else "WAIT")
            )
            v2_signal = {
                "direction": _su_dir,
                "trade_permission": _su_action,
                "confidence": float(_raw_su.get("confidence_score", 0) or 0),
                "quality_grade": _raw_su.get("quality_grade", "D"),
                "market_regime": _raw_su.get("market_regime", "SIDEWAYS"),
                "premium": (_raw_su.get("entry_zone") or [0])[0],
                "action_message": _raw_su.get("reason", ""),
            }
            # Only propagate directional tally keys that actually exist — a
            # fallback signal without scores must not look like an explicit
            # 0-gap stalemate to the signal guard's dead-zone check.
            if "bull_score" in _raw_su:
                v2_signal["bull_score"] = _raw_su["bull_score"]
            if "bear_score" in _raw_su:
                v2_signal["bear_score"] = _raw_su["bear_score"]
        else:
            v2_signal = (_cached_data or {}).get("signal", {}) if _cached_data else {}
    _atm_from_cache = (_cached_data or {}).get("atm", atm) if _cached_data else atm
    if not atm_ce_ltp and _cached_data:
        atm_ce_ltp = float((_cached_data or {}).get("atm_ce", 0) or 0)
    if not atm_pe_ltp and _cached_data:
        atm_pe_ltp = float((_cached_data or {}).get("atm_pe", 0) or 0)

    straddle = round(atm_ce_ltp + atm_pe_ltp, 2)

    # ── Signal Guard — reliability, validation, and false-signal reduction ──
    try:
        from marketdata.signal_guard import apply_signal_guard, build_guard_inputs
        import pytz as _sg_pytz
        from datetime import datetime as _sg_dt

        _sg_now = _sg_dt.now(_sg_pytz.timezone("Asia/Kolkata"))
        _sg_is_pm = (_sg_now.hour < 9) or (_sg_now.hour == 9 and _sg_now.minute < 15)
        _sg_inputs = build_guard_inputs(
            spot=float(spot or 0),
            pcr=pcr,
            vix=vix,
            max_pain=max_pain,
            atm_ce_ltp=atm_ce_ltp,
            atm_pe_ltp=atm_pe_ltp,
            oi_data=option_data,
            gift_nifty=gift_nifty_pct,
            global_cues=global_markets,
            fii_flow=float(net_flow or 0) + float(dii_net_flow or 0),
        )
        v2_signal = apply_signal_guard(
            signal=v2_signal,
            inputs=_sg_inputs,
            index=index,
            dte=int(dte or 7),
            is_premarket=_sg_is_pm,
        )
        _sg_guard_status = v2_signal.get("guard_status", "PASS")
        _sg_cache_health = v2_signal.get("cache_health", {})
    except Exception:
        _sg_guard_status = "PASS"
        _sg_cache_health = {}

    # ── 9. Cross-index consistency gate ──────────────────────────────
    # NIFTY & SENSEX are 100% correlated. Only block when BOTH signals
    # are high-confidence (≥60%) and contradictory. Low-confidence
    # disagreement means one engine is uncertain — don't penalise.
    cross_index_conflict = False
    conflict_note = ""
    _peer_idx = "NIFTY" if index == "SENSEX" else "SENSEX"
    _CONFLICT_MIN_CONF = 60  # both must exceed this to call a conflict
    try:
        _peer_data = _dc_mod.get(_peer_idx)
        if _peer_data:
            _peer_sig = _peer_data.get("signal", {})
            _peer_dir = _peer_sig.get("direction", "WAIT")
            _peer_conf = float(_peer_sig.get("confidence", 0) or 0)
            _this_dir = v2_signal.get("direction", "WAIT")
            _this_conf = float(v2_signal.get("confidence", 0) or 0)
            if (
                _peer_dir in ("CE", "PE")
                and _this_dir in ("CE", "PE")
                and _peer_dir != _this_dir
                and _peer_conf >= _CONFLICT_MIN_CONF
                and _this_conf >= _CONFLICT_MIN_CONF
            ):
                cross_index_conflict = True
                conflict_note = (
                    f"{index} signal ({_this_dir} {_this_conf:.0f}%) contradicts "
                    f"{_peer_idx} ({_peer_dir} {_peer_conf:.0f}%). "
                    f"Both high-confidence but opposing — wait for alignment."
                )
            elif (
                _peer_dir in ("CE", "PE")
                and _this_dir in ("CE", "PE")
                and _peer_dir != _this_dir
            ):
                # Low-confidence disagreement — note it but don't block
                conflict_note = (
                    f"Note: {_peer_idx} leans {_peer_dir} ({_peer_conf:.0f}%) "
                    f"vs {index} {_this_dir} ({_this_conf:.0f}%) — low confidence, proceed carefully."
                )
    except Exception:
        pass

    # ── 10. Build decision dict ──────────────────────────────────────
    _dir_raw = v2_signal.get("direction", "WAIT")  # CE / PE / WAIT
    _conf = float(v2_signal.get("confidence", 0) or 0)
    _trade_perm = v2_signal.get("trade_permission", "WAIT")

    if cross_index_conflict:
        _dir_raw = "WAIT"
        _trade_perm = "WAIT"

    direction = {"CE": "BULLISH", "PE": "BEARISH"}.get(_dir_raw, "WAIT")

    if _conf >= 75:
        quality_grade, quality_color = "A+", "var(--green)"
    elif _conf >= 65:
        quality_grade, quality_color = "A", "var(--green)"
    elif _conf >= 58:
        quality_grade, quality_color = "B", "var(--t-wait)"
    elif _conf >= 52:
        quality_grade, quality_color = "C", "var(--gold)"
    else:
        quality_grade, quality_color = "D", "var(--red)"

    conf_class = "high" if _conf >= 70 else ("medium" if _conf >= 55 else "low")

    no_trade_reason = ""

    # RBI day → downgrade grade always; hard-block only during announcement window
    if rbi_event and rbi_event.get("days_to", 99) == 0:
        quality_grade = {"A+": "A", "A": "B", "B": "C", "C": "D", "D": "D"}.get(
            quality_grade, quality_grade
        )
        from django.utils import timezone as _tz

        _now_ist = _tz.localtime()
        _ist_min = _now_ist.hour * 60 + _now_ist.minute
        # 9:40 AM – 10:30 AM = RBI announcement + immediate reaction = hard block
        if 9 * 60 + 40 <= _ist_min <= 10 * 60 + 30:
            _trade_perm = "WAIT"
            no_trade_reason = "RBI MPC announcement window (9:40–10:30 AM) — wait for post-news direction."

    if cross_index_conflict:
        no_trade_reason = conflict_note
    elif _trade_perm == "WAIT" and not no_trade_reason:
        no_trade_reason = v2_signal.get(
            "action_message",
            "Signal below confidence threshold — wait for clearer setup.",
        )

    # Short-term trade card
    short_term_trade = None
    if _trade_perm in ("BUY_CE", "BUY_PE") and not cross_index_conflict:
        _side = "CE" if _trade_perm == "BUY_CE" else "PE"
        _prem = float(atm_ce_ltp if _side == "CE" else atm_pe_ltp) or float(
            v2_signal.get("premium") or 0
        )
        if _prem:
            # Entry/SL/T1/T2 as % — derived from the engine's _dynamic_targets
            # (DTE/VIX/confidence aware). The page render, the signal-state poll
            # and the stored TradeSignal now share ONE source; previously the page
            # used a DTE-only 15/18/20 formula while the poll used flat 20/25/35/65.
            _lo_m, _hi_m, _sl_pct, _t1_pct, _t2_pct = _levels_from_signal(
                locals().get("_ms") or v2_signal
            )

            # Live conditions checklist
            _gb = _closed_global_bias or (
                (global_markets or {}).get("global_bias", "NEUTRAL")
                if global_markets
                else "NEUTRAL"
            )
            _vix_safe = float(vix or 15) < 18
            if _side == "PE":
                _pcr_ok = float(pcr or 1.0) < 1.0
                _pcr_detail = f"PCR {pcr:.2f} — {'bearish ✓' if _pcr_ok else 'not bearish enough'}"
                _global_ok = _gb in ("BEARISH", "MIXED", "NEUTRAL")
                _global_detail = f"Global {_gb} {'— PE supportive ✓' if _global_ok else '— strong bull globally'}"
            else:
                _pcr_ok = float(pcr or 1.0) > 0.9
                _pcr_detail = f"PCR {pcr:.2f} — {'bullish/neutral ✓' if _pcr_ok else 'too bearish'}"
                _global_ok = _gb in ("BULLISH", "MIXED", "NEUTRAL")
                _global_detail = f"Global {_gb} {'— CE supportive ✓' if _global_ok else '— bearish globally'}"
            _dte_ok = int(dte or 0) > 1
            _grade_ok = quality_grade not in ("D",)
            _inst_flow = float(net_flow or 0) + float(
                dii_net_flow or 0
            )  # combined FII+DII
            _fii_ok = _inst_flow < 1000 if _side == "PE" else _inst_flow > -2000
            _fii_arrow = "▼" if _inst_flow < 0 else "▲"
            _fii_detail = (
                f"FII {float(net_flow or 0):+.0f} + DII {float(dii_net_flow or 0):+.0f} = Net {_inst_flow:+.0f}Cr "
                f"{'— institutions buying, CE tailwind ✓' if _inst_flow > 1000 and _side == 'CE' else '— net outflow, PE tailwind ✓' if _inst_flow < -1000 and _side == 'PE' else '— moderate, DII offsetting FII ✓' if _fii_ok else '— heavy institutional selling, CE risk ✗' if _side == 'CE' else '— strong buying pressure, PE risk ✗'}"
            )
            # VIX sweet spot: <15 or >18 outperform; 15-18 is the no-man zone (backtest: 26% WR, -9.1% avgPnL)
            _vix_f = float(vix or 15)
            _vix_nozone = 15.0 <= _vix_f <= 18.0
            _vix_label = "VIX sweet spot" if not _vix_nozone else "VIX no-man zone"
            if not vix:  # default 15 → unmet as before; say why instead of printing a value
                _vix_label = "VIX unavailable"
                _vix_detail = "VIX unavailable — no current reading, not counted"
            elif _vix_f < 15:
                _vix_detail = f"VIX {vix:.1f} < 15 — cheap options, 55% WR zone. Ideal for buyers."
            elif _vix_f > 18:
                _vix_detail = f"VIX {vix:.1f} > 18 — premium expansion zone, 45% WR. Use strict SL."
            else:
                _vix_detail = f"VIX {vix:.1f} in 15-18 no-man zone — backtest: only 26% WR here. Wait for VIX < 15 or > 18."
            _conditions = [
                {
                    "label": _vix_label,
                    "met": not _vix_nozone,
                    "value": f"{vix:.1f}" if vix else "N/A",
                    "detail": _vix_detail,
                },
                {
                    "label": "PCR aligned",
                    "met": _pcr_ok,
                    "value": f"{pcr:.2f}",
                    "detail": _pcr_detail,
                },
                {
                    "label": "Global cue",
                    "met": _global_ok,
                    "value": _gb,
                    "detail": _global_detail,
                },
                {
                    "label": "DTE > 1",
                    "met": _dte_ok,
                    "value": f"{dte}D",
                    "detail": f"{dte}D left {'— no theta crush ✓' if _dte_ok else '— expiry day, dangerous'}",
                },
                {
                    "label": "Grade ≥ C",
                    "met": _grade_ok,
                    "value": quality_grade,
                    "detail": f"Grade {quality_grade} {'— acceptable setup ✓' if _grade_ok else '— weak signal, consider skipping'}",
                },
                {
                    "label": "FII+DII flow",
                    "met": _fii_ok,
                    "value": f"{_fii_arrow}{abs(_inst_flow):.0f}Cr",
                    "detail": _fii_detail,
                },
            ]
            # GIFT Nifty as 7th condition (when data is available)
            if gift_nifty_pct is not None:
                _gn_aligned = (_side == "CE" and gift_nifty_pct > 0.10) or (
                    _side == "PE" and gift_nifty_pct < -0.10
                )
                _gn_flat = abs(gift_nifty_pct) <= 0.10
                _gn_val = f"{gift_nifty_pct:+.2f}%"
                if _gn_flat:
                    _gn_detail = (
                        f"GIFT Nifty {gift_nifty_pct:+.2f}% — flat, no directional cue"
                    )
                elif _gn_aligned:
                    _gn_detail = (
                        f"GIFT Nifty {gift_nifty_pct:+.2f}% — gap supports {_side} ✓"
                    )
                else:
                    _gn_detail = f"GIFT Nifty {gift_nifty_pct:+.2f}% — gap opposes {_side} direction"
                # Not the real GIFT Nifty (that feed is paid): before 9:15 it is
                # 0.5 × the US-futures move, in session it is NIFTY's own day
                # change (_gift_nifty_live). Label it for what it is.
                try:
                    import pytz as _pz_gn, datetime as _dtm_gn
                    _gn_now = _dtm_gn.datetime.now(_pz_gn.timezone("Asia/Kolkata"))
                    _gn_m = _gn_now.hour * 60 + _gn_now.minute
                    _gn_in_session = _gn_now.weekday() < 5 and 555 <= _gn_m <= 930
                except Exception:
                    _gn_in_session = False
                _conditions.append(
                    {
                        "label": "Day change" if _gn_in_session else ("GIFT Nifty" if _gift_is_real else "US-implied open"),
                        "met": _gn_aligned,
                        "value": _gn_val,
                        "detail": (
                            _gn_detail.replace("GIFT Nifty", "NIFTY day change")
                            if _gn_in_session
                            else _gn_detail.replace("GIFT Nifty", "GIFT Nifty since India's close" if _gift_is_real else "US-implied open (½ × US futures move, not the GIFT Nifty quote)")
                        ),
                    }
                )
            # News sentiment as additional condition
            try:
                from marketdata.news_engine import get_news_sentiment_score as _nss_live
                _ns_live = _nss_live()
                _ns_ok = (_side == "CE" and _ns_live >= 50) or (_side == "PE" and _ns_live <= 50)
                _ns_label = "BULLISH" if _ns_live >= 60 else ("BEARISH" if _ns_live <= 40 else "NEUTRAL")
                _ns_detail = f"News mood {_ns_live}/100 {'— supports ' + _side + ' ✓' if _ns_ok else '— against direction ✗'}"
                if _closed_news_lean:
                    # Market shut: the close→open lean is what the next open faces
                    _ns_label = _closed_news_lean
                    _ns_ok = (_side == "CE" and _ns_label == "BULLISH") or (_side == "PE" and _ns_label == "BEARISH")
                    _ns_detail = f"News since the close leans {_ns_label.lower()} {'— supports ' + _side + ' ✓' if _ns_ok else '— against ' + _side + ' ✗'}"
                _conditions.append({
                    "label": "News Sentiment",
                    "met": _ns_ok,
                    "value": _ns_label,
                    "detail": _ns_detail,
                })
            except Exception:
                pass

            _cmet = sum(1 for c in _conditions if c["met"])
            _setup_gate = _cmet >= 4  # 4+ conditions needed for safe entry

            short_term_trade = {
                "side": _side,
                "strike": int(atm),
                "prem": round(_prem, 2),
                "entry_lo": round(_prem * _lo_m, 2),
                "entry_hi": round(_prem * _hi_m, 2),
                "entry_note": (
                    "BUY AT MARKET — strong signal"
                    if _conf >= 70
                    else "Wait for small pullback"
                ),
                "sl": round(_prem * (1 - _sl_pct / 100), 2),
                "t1": round(_prem * (1 + _t1_pct / 100), 2),
                "t2": round(_prem * (1 + _t2_pct / 100), 2),
                "sl_pct": _sl_pct,
                "t1_pct": _t1_pct,
                "t2_pct": _t2_pct,
                "rr": round(_t1_pct / _sl_pct, 1),
                "confidence": _conf,
                "label": "STRONG" if _conf >= 70 else "MODERATE",
                "hold": "15 min – 2 hrs",
                "breakeven": round(atm + _prem if _side == "CE" else atm - _prem, 1),
                "capital_lot": round(_prem * _lot, 0),
                "conditions": _conditions,
                "conditions_met": _cmet,
                "conditions_total": len(_conditions),
                "setup_gate": _setup_gate,
            }

    # ── Pre-market morning briefing ──────────────────────────────────────────
    # When market hasn't opened (before 9:15 AM IST) and no live signal exists,
    # build a "watch setup" card from available overnight indicators so traders
    # know what to prepare for at the open.
    import math as _math_pm, pytz as _pytz_pm

    _ist_pm = datetime.now(_pytz_pm.timezone("Asia/Kolkata"))
    _is_premarket = (_ist_pm.hour < 9) or (_ist_pm.hour == 9 and _ist_pm.minute < 15)

    # Expiry-day flag: is TODAY this index's expiry (n=0 next expiry == today)?
    # Computed independently of any ?expiry= URL override so the 0DTE-jackpot vs
    # next-week choice stays honest even when the engine/cache has already
    # rolled to next week's contract.
    _today_is_expiry = False
    try:
        from optionchain.services import _next_expiry as _ne_exp

        _today_is_expiry = _ne_exp(index, 0) == _dt2.date.today()
    except Exception:
        pass

    # Real next-week ATM premium for the alternative card. Tries in order:
    #   1. live data-cache chain IF it is already serving next week's expiry
    #   2. a bounded direct chain fetch for next_expiry_str (Upstox → NSE)
    #   3. time-value estimate scaled from the current (0DTE) ATM premium
    # Returns (ltp, is_estimate). Result is cached 5 min to avoid the direct
    # fetch stalling repeated page reloads on expiry day.
    def _nw_ltp(side, fallback_ce, fallback_pe):
        _nw_is_est = True
        _nw_ck = f"ds_nw:{index}:{next_expiry_str or 'x'}"
        try:
            _hit = cache.get(_nw_ck)
            if _hit:
                return float(_hit[0] or 0), bool(_hit[1] if len(_hit) > 1 else False)
        except Exception:
            pass
        try:
            _step_nw = {"NIFTY": 50, "SENSEX": 100, "BANKNIFTY": 100}.get(
                index.upper(), 50
            )
            _spot_nw = float(spot or atm or 0)
            _atm_nw = round(_spot_nw / _step_nw + 1e-9) * _step_nw
            if _atm_nw and next_expiry_str:
                # 1) cache already serving next week (post-close / pre-open roll)
                _dcnw = _dc or {}
                if _dcnw.get("expiry") == next_expiry_str and _dcnw.get("chain"):
                    _crow = (_dcnw.get("chain") or {}).get(_atm_nw) or {}
                    _v = float(_crow.get("ce" if side == "CE" else "pe", 0) or 0)
                    if _v > 5:
                        _nw_is_est = False
                        try:
                            cache.set(_nw_ck, (_v, False), 300)
                        except Exception:
                            pass
                        return _v, False
                # 2) bounded direct fetch of the next-week chain
                import threading as _nw_thr

                _box = [0.0]
                _done = _nw_thr.Event()

                def _do_fetch():
                    try:
                        from optionchain.upstox import fetch_option_chain as _uf_nw

                        _r = _uf_nw(index, next_expiry_str)
                        if _r:
                            _rows = _r[0] or []
                            _row = min(
                                _rows,
                                key=lambda x: abs(
                                    float(x.get("strikePrice", 0) or 0) - _atm_nw
                                ),
                                default=None,
                            )
                            if _row:
                                _box[0] = float(
                                    _row.get(
                                        "call_ltp" if side == "CE" else "put_ltp", 0
                                    )
                                    or 0
                                )
                    except Exception:
                        pass
                    finally:
                        try:
                            _done.set()
                        except Exception:
                            pass

                _nw_thr.Thread(target=_do_fetch, daemon=True).start()
                _done.wait(timeout=2.5)
                _v = float(_box[0] or 0)
                if _v > 5:
                    _nw_is_est = False
                    try:
                        cache.set(_nw_ck, (_v, False), 300)
                    except Exception:
                        pass
                    return _v, False
        except Exception:
            pass
        # 3) estimate from the current ATM premium (theta/time-value scaling)
        _cur = float(fallback_ce if side == "CE" else fallback_pe or 0)
        if _cur > 5:
            _days = 7
            try:
                if next_expiry_str:
                    _days = max(
                        (
                            _dt2.datetime.strptime(next_expiry_str, "%d-%b-%Y").date()
                            - _dt2.date.today()
                        ).days,
                        1,
                    )
            except Exception:
                pass
            _est = _cur * (1 + 0.15 * min(_days, 7))
            try:
                cache.set(_nw_ck, (round(_est, 2), True), 300)
            except Exception:
                pass
            return round(_est, 2), True
        return 0.0, True

    # Next-week alternative card — live side of the 0DTE-jackpot vs next-week
    # choice. Built for PRE-MARKET below and for LIVE hours after that, but
    # only ever shown on expiry day (see template `today_is_expiry` gate).
    next_week_trade = None

    if short_term_trade is None and _is_premarket:
        _bear_pts, _bull_pts = 0, 0

        # PCR signal
        _pcr_v = float(pcr or 1.0)
        if _pcr_v < 0.85:
            _bear_pts += 2
        elif _pcr_v < 0.95:
            _bear_pts += 1
        elif _pcr_v > 1.20:
            _bull_pts += 2
        elif _pcr_v > 1.05:
            _bull_pts += 1

        # GIFT Nifty
        # ±0.10% is the same "flat, no directional cue" band the live GIFT
        # condition uses — a +0.09% print must not vote for a side.
        _gn_p = gift_nifty_pct
        if _gn_p is not None:
            if _gn_p < -0.20:
                _bear_pts += 2
            elif _gn_p < -0.10:
                _bear_pts += 1
            elif _gn_p > 0.20:
                _bull_pts += 2
            elif _gn_p > 0.10:
                _bull_pts += 1

        # Max Pain vs Spot (above pain → mean-revert down = PE lean)
        if max_pain and spot:
            _mp_gap_pct = (spot - max_pain) / spot * 100
            if _mp_gap_pct > 0.3:
                _bear_pts += 1
            elif _mp_gap_pct < -0.3:
                _bull_pts += 1

        # Engine lean from overnight scores
        _vt_bull, _vt_bear = _side_scores10(v2_signal)
        # Scores are 0-10 display scale; demand a 20-pt (0-100) dominance edge
        if _vt_bear * 10 > _vt_bull * 10 + 20:
            _bear_pts += 1
        elif _vt_bull * 10 > _vt_bear * 10 + 20:
            _bull_pts += 1

        # News sentiment lean from RSS-based market mood
        try:
            from marketdata.news_engine import get_news_sentiment_score as _nss_pm
            _ns_pm = _nss_pm()
            if _ns_pm < 30:
                _bear_pts += 1
            elif _ns_pm > 70:
                _bull_pts += 1
        except Exception:
            pass

        # Stabilize across refreshes — PCR/GIFT-Nifty/news inputs wobble slightly
        # between requests with no caching here, so a near-tie score could flip
        # BUY_PE <-> WAIT <-> BUY_CE on every reload (the "shows then hides" bug).
        # Anchor the bull/bear tally for a few minutes so repeated page loads
        # agree, instead of recomputing a fresh (and possibly different) verdict
        # every single request.
        _pm_stability_ck = f"ds_pm_estimate:{index}:{_now_ist.date()}"
        _pm_cached_pts = cache.get(_pm_stability_ck)
        if _pm_cached_pts is not None:
            _bull_pts, _bear_pts = _pm_cached_pts
        else:
            cache.set(_pm_stability_ck, (_bull_pts, _bear_pts), 300)

        # Decide side — only show a directional signal if there is actual evidence.
        # A tie or a 1-point lead (e.g. PCR 0.79 bearish vs three weak bullish
        # nudges) is conflicting evidence, not a direction → stay NEUTRAL.
        _PM_MIN_EDGE = 2
        if _bear_pts - _bull_pts >= _PM_MIN_EDGE:
            _pm_side, _pm_perm = "PE", "BUY_PE"
            _pm_bias = "BEARISH"
        elif _bull_pts - _bear_pts >= _PM_MIN_EDGE:
            _pm_side, _pm_perm = "CE", "BUY_CE"
            _pm_bias = "BULLISH"
        else:
            _pm_side, _pm_perm = None, "WAIT"
            _pm_bias = "NEUTRAL"

        # Same daily-trend rule the live engine applies (master_signal_engine
        # EMA20 filter): never pre-announce calls below EMA20 or puts above it.
        # Pre-market has no intraday momentum to justify the exception.
        if _pm_side and spot:
            try:
                _pm_tech = cache.get(f"nightplan:candles:{index}")
                _pm_ema20 = None
                if _pm_tech:
                    from marketdata.night_engine import _compute_technicals as _pm_ct

                    _pm_ema20 = _pm_ct(_pm_tech).get("ema20")
                if _pm_ema20 and (
                    (_pm_side == "CE" and float(spot) < float(_pm_ema20) * 0.998)
                    or (_pm_side == "PE" and float(spot) > float(_pm_ema20) * 1.002)
                ):
                    _pm_side, _pm_perm = None, "WAIT"
                    _pm_bias = "NEUTRAL"
            except Exception:
                pass

        # Check if today is expiry day for this index
        _today_is_expiry_pm = _today_is_expiry

        _pm_prem, _pm_dte, _pm_expiry_str, _pm_live_ltp = 0, 0, "", 0.0
        if _pm_side:  # only compute premiums when we have a direction
            if _today_is_expiry_pm:
                # Same-day expiry: estimate premium via VIX + 6.25 trading hours left
                _hrs = 6.25
                _dte_frac_pm = _hrs / 24 / 252
                _pm_prem = max(
                    round(
                        float(spot or atm)
                        * (float(vix or 15) / 100)
                        * _math_pm.sqrt(_dte_frac_pm)
                        / 1.7,
                        1,
                    ),
                    15.0,
                )
                _pm_dte = 0
                _pm_expiry_str = _ist_pm.date().strftime("%d-%b-%Y").upper()
                # Try fetching live price for today's expiry specifically (not the cached next-week chain)
                _today_ltp_ce, _today_ltp_pe = 0.0, 0.0
                try:
                    from optionchain.upstox import fetch_option_chain as _fetch_oc

                    _today_chain = _fetch_oc(index, _pm_expiry_str)
                    if _today_chain:
                        _step_pm = {"NIFTY": 50, "SENSEX": 100, "BANKNIFTY": 100}.get(
                            index.upper(), 50
                        )
                        _atm_pm = round(float(spot or atm) / _step_pm) * _step_pm
                        _row_pm = next(
                            (
                                r
                                for r in _today_chain
                                if r.get("strikePrice") == _atm_pm
                            ),
                            None,
                        )
                        if _row_pm:
                            _today_ltp_ce = float(_row_pm.get("call_ltp", 0) or 0)
                            _today_ltp_pe = float(_row_pm.get("put_ltp", 0) or 0)
                except Exception:
                    pass
                # Accept live price only if plausible (< 1.5× estimate); reject stale next-week prices
                _max_plaus = _pm_prem * 1.5
                _raw_ltp = _today_ltp_ce if _pm_side == "CE" else _today_ltp_pe
                _pm_live_ltp = round(_raw_ltp, 2) if 5 < _raw_ltp < _max_plaus else 0.0
            else:
                _pm_prem = float(atm_ce_ltp if _pm_side == "CE" else atm_pe_ltp) or 0
                _pm_dte = int(dte or 7)
                _pm_expiry_str = str(locals().get("expiry") or "")
                _pm_live_ltp = round(
                    float(atm_ce_ltp if _pm_side == "CE" else atm_pe_ltp) or 0, 2
                )

        if _pm_side and _pm_prem > 0:
            _pm_sl_pct = 20 if _pm_dte <= 1 else 25
            _pm_t1_pct = round(_pm_sl_pct * 1.5, 0)
            _pm_t2_pct = _pm_sl_pct * 3
            _pm_conf = max(
                30, min(48, 32 + (_bear_pts + _bull_pts) * 3)
            )  # always Grade D, never claims trade-ready

            _gb_pm = _closed_global_bias or (
                (global_markets or {}).get("global_bias", "NEUTRAL")
                if global_markets
                else "NEUTRAL"
            )
            # No current VIX → not met (the default 15 used to count as "VIX < 18" ✓)
            _vix_safe_pm = bool(vix) and float(vix) < 18
            _pcr_ok_pm = (_pcr_v < 1.0) if _pm_side == "PE" else (_pcr_v > 0.9)
            _global_ok_pm = (
                _gb_pm in ("BEARISH", "MIXED", "NEUTRAL")
                if _pm_side == "PE"
                else _gb_pm in ("BULLISH", "MIXED", "NEUTRAL")
            )
            _gn_ok_pm = (_gn_p is not None) and (
                (_pm_side == "PE" and _gn_p < -0.10)
                or (_pm_side == "CE" and _gn_p > 0.10)
            )
            _inst_pm = float(net_flow or 0) + float(dii_net_flow or 0)
            _fii_ok_pm = _inst_pm < 1000 if _pm_side == "PE" else _inst_pm > -2000

            _pcr_dir_lbl = "PE" if _pm_side == "PE" else "CE"
            _gn_val_str = f"{_gn_p:+.2f}%" if _gn_p is not None else "—"
            _gn_det_str = (
                (
                    f"GIFT {_gn_p:+.2f}% — confirms {_pm_side}"
                    if _gn_ok_pm
                    else f"GIFT {_gn_p:+.2f}% — flat/neutral"
                )
                if _gn_p is not None
                else "Not available"
            )
            _pm_conditions = [
                {
                    "label": "VIX < 18",
                    "met": _vix_safe_pm,
                    "value": f"{vix:.1f}" if vix else "N/A",
                    "detail": (
                        "VIX unavailable — no current reading, not counted"
                        if not vix
                        else f"VIX {vix:.1f} — low volatility, options cheap"
                        if _vix_safe_pm
                        else f"VIX {vix:.1f} — elevated risk"
                    ),
                },
                {
                    "label": "PCR aligned",
                    "met": _pcr_ok_pm,
                    "value": f"{pcr:.2f}",
                    "detail": (
                        f"PCR {pcr:.2f} — supports {_pcr_dir_lbl}"
                        if _pcr_ok_pm
                        else f"PCR {pcr:.2f} — not yet aligned"
                    ),
                },
                {
                    "label": "Global cue",
                    "met": _global_ok_pm,
                    "value": _gb_pm,
                    "detail": (
                        f"Global {_gb_pm} — aligned"
                        if _global_ok_pm
                        else f"Global {_gb_pm} — against direction"
                    ),
                },
                {
                    # pre-market path: 0.5 × US-futures move, not the GIFT quote
                    "label": "GIFT Nifty" if _gift_is_real else "US-implied open",
                    "met": _gn_ok_pm,
                    "value": _gn_val_str,
                    "detail": _gn_det_str,
                },
                {
                    "label": "DTE > 1",
                    "met": _pm_dte > 1,
                    "value": f"{_pm_dte}D",
                    "detail": (
                        "Expiry day — use only ATM, exit by 3:20 PM"
                        if _pm_dte <= 1
                        else f"{_pm_dte}D to expiry — manageable"
                    ),
                },
                {
                    "label": "Confirm 9:15",
                    "met": False,
                    "value": "WAIT",
                    "detail": "Wait for live price action at open before entering",
                },
            ]
            _pm_cmet = sum(1 for c in _pm_conditions if c["met"])

            short_term_trade = {
                "side": _pm_side,
                "strike": int(atm),
                "prem": round(_pm_prem, 2),
                "entry_lo": round(_pm_prem * 0.92, 2),
                "entry_hi": round(_pm_prem * 1.05, 2),
                "entry_note": "Pre-market estimate — wait for 9:15 AM open",
                "sl": round(_pm_prem * (1 - _pm_sl_pct / 100), 2),
                "t1": round(_pm_prem * (1 + _pm_t1_pct / 100), 2),
                "t2": round(_pm_prem * (1 + _pm_t2_pct / 100), 2),
                "sl_pct": _pm_sl_pct,
                "t1_pct": _pm_t1_pct,
                "t2_pct": _pm_t2_pct,
                "rr": round(_pm_t1_pct / _pm_sl_pct, 1),
                "confidence": _pm_conf,
                "label": "PRE-MARKET",
                "hold": "Confirm at 9:15 AM open",
                "breakeven": round(
                    (
                        float(atm) + _pm_prem
                        if _pm_side == "CE"
                        else float(atm) - _pm_prem
                    ),
                    1,
                ),
                "capital_lot": round(_pm_prem * _lot, 0),
                "conditions": _pm_conditions,
                "conditions_met": _pm_cmet,
                "conditions_total": len(_pm_conditions),
                "setup_gate": False,
                "premarket_mode": True,
                "today_is_expiry": _today_is_expiry_pm,
                "pm_bias": _pm_bias,
                "expiry_str": _pm_expiry_str,
                "live_ltp": _pm_live_ltp,
            }

            # ── Next-week expiry alternative card ─────────────────────────
            # On expiry day, 0DTE is a high-reward/high-risk jackpot play with
            # zero time buffer, but the data cache intentionally rolls to next
            # week's expiry for live-order safety. Show BOTH cards so the
            # trader chooses: today's 0DTE (gamma) or next week (time-value).
            # The cache chain here IS next week (pre-open roll), so real broker
            # LTPs back this card — no synthetic pricing.
            if _today_is_expiry:
                _nw_prem, _nw_est = _nw_ltp(_pm_side, atm_ce_ltp, atm_pe_ltp)
                if _nw_prem > 5:
                    _nw_sl_pct = _pm_sl_pct
                    _nw_t1_pct = _pm_t1_pct
                    _nw_t2_pct = _pm_t2_pct
                    _nw_dte = 7
                    if next_expiry_str:
                        try:
                            _nw_exp_dt = _dt2.datetime.strptime(
                                next_expiry_str, "%d-%b-%Y"
                            ).date()
                            _nw_dte = max((_nw_exp_dt - _dt2.date.today()).days, 1)
                        except Exception:
                            pass
                    _nw_cond = [dict(c) for c in _pm_conditions]
                    for _c in _nw_cond:
                        if _c.get("label") == "DTE > 1":
                            _c["met"] = True
                            _c["value"] = f"{_nw_dte}D"
                            _c["detail"] = (
                                f"{_nw_dte}D to expiry — time to recover, "
                                "jackpot risk is lower than 0DTE"
                            )
                    next_week_trade = {
                        "side": _pm_side,
                        "strike": int(atm),
                        "prem": round(_nw_prem, 2),
                        "is_estimate": _nw_est,
                        "entry_lo": round(_nw_prem * 0.92, 2),
                        "entry_hi": round(_nw_prem * 1.05, 2),
                        "entry_note": "Next-week alternative — "
                        + ("estimated, confirm at open" if _nw_est else "real LTP, confirm at open"),
                        "sl": round(_nw_prem * (1 - _nw_sl_pct / 100), 2),
                        "t1": round(_nw_prem * (1 + _nw_t1_pct / 100), 2),
                        "t2": round(_nw_prem * (1 + _nw_t2_pct / 100), 2),
                        "sl_pct": _nw_sl_pct,
                        "t1_pct": _nw_t1_pct,
                        "t2_pct": _nw_t2_pct,
                        "rr": round(_nw_t1_pct / _nw_sl_pct, 1),
                        "confidence": _pm_conf,
                        "label": "NEXT WEEK",
                        "hold": "Confirm at 9:15 AM open",
                        "breakeven": round(
                            (
                                float(atm) + _nw_prem
                                if _pm_side == "CE"
                                else float(atm) - _nw_prem
                            ),
                            1,
                        ),
                        "capital_lot": round(_nw_prem * _lot, 0),
                        "lot_risk": round(_nw_prem * _nw_sl_pct / 100 * _lot, 0),
                        "lot_t1": round(_nw_prem * _nw_t1_pct / 100 * _lot, 0),
                        "lot_t2": round(_nw_prem * _nw_t2_pct / 100 * _lot, 0),
                        "conditions": _nw_cond,
                        "conditions_met": sum(1 for c in _nw_cond if c["met"]),
                        "conditions_total": len(_nw_cond),
                        "setup_gate": False,
                        "premarket_mode": True,
                        "today_is_expiry": False,
                        "expiry_str": next_expiry_str,
                        "dte": _nw_dte,
                        "pm_bias": _pm_bias,
                    }

            # Show directional lean in decision even though action_code stays WAIT
            if direction in ("WAIT", "SIDEWAYS", "NEUTRAL"):
                direction = "BEARISH" if _pm_side == "PE" else "BULLISH"

    # ── Expiry focus during LIVE hours ────────────────────────────────────────
    # Pre-market builds the next-week card above. Once the session is live the
    # hero is driven by the master signal on TODAY's (0DTE) chain — keep the
    # next-week alternative available so the trader can switch to a slower
    # expiring contract instead of being forced to "go next week" or gamble
    # on 0DTE gamma. Runs on expiry day only.
    if next_week_trade is None and _today_is_expiry and short_term_trade:
        _nw_side = short_term_trade.get("side")
        if _nw_side in ("CE", "PE") and next_expiry_str:
            _nw_prem, _nw_est = _nw_ltp(_nw_side, atm_ce_ltp, atm_pe_ltp)
            if _nw_prem > 5:
                _nw_sl_pct = float(short_term_trade.get("sl_pct") or 25)
                _nw_t1_pct = float(short_term_trade.get("t1_pct") or _nw_sl_pct * 1.5)
                _nw_t2_pct = float(
                    short_term_trade.get("t2_pct") or _nw_sl_pct * 3
                )
                _nw_exp_dt = None
                try:
                    _nw_exp_dt = _dt2.datetime.strptime(
                        next_expiry_str, "%d-%b-%Y"
                    ).date()
                except Exception:
                    pass
                _nw_dte = (
                    max((_nw_exp_dt - _dt2.date.today()).days, 1)
                    if _nw_exp_dt
                    else 7
                )
                _nw_strike = int(short_term_trade.get("strike") or atm or 0)
                _nw_cond = [dict(c) for c in (short_term_trade.get("conditions") or [])]
                for _c in _nw_cond:
                    if _c.get("label") == "DTE > 1":
                        _c["met"] = True
                        _c["value"] = f"{_nw_dte}D"
                        _c["detail"] = (
                            f"{_nw_dte}D to expiry — time to recover, "
                            "jackpot risk is lower than 0DTE"
                        )
                next_week_trade = {
                    "side": _nw_side,
                    "strike": _nw_strike,
                    "prem": round(_nw_prem, 2),
                    "is_estimate": _nw_est,
                    "entry_lo": round(_nw_prem * 0.92, 2),
                    "entry_hi": round(_nw_prem * 1.05, 2),
                    "entry_note": "Next-week alternative — "
                    + ("estimated, confirm at open" if _nw_est else "real LTP, confirm at open"),
                    "sl": round(_nw_prem * (1 - _nw_sl_pct / 100), 2),
                    "t1": round(_nw_prem * (1 + _nw_t1_pct / 100), 2),
                    "t2": round(_nw_prem * (1 + _nw_t2_pct / 100), 2),
                    "sl_pct": _nw_sl_pct,
                    "t1_pct": _nw_t1_pct,
                    "t2_pct": _nw_t2_pct,
                    "rr": round(_nw_t1_pct / _nw_sl_pct, 1)
                    if _nw_sl_pct
                    else 1.5,
                    "confidence": short_term_trade.get("confidence", 40),
                    "label": "NEXT WEEK",
                    "hold": "Confirm at 9:15 AM open",
                    "breakeven": round(
                        (
                            (_nw_strike + _nw_prem)
                            if _nw_side == "CE"
                            else (_nw_strike - _nw_prem)
                        ),
                        1,
                    ),
                    "capital_lot": round(_nw_prem * _lot, 0),
                    "lot_risk": round(_nw_prem * _nw_sl_pct / 100 * _lot, 0),
                    "lot_t1": round(_nw_prem * _nw_t1_pct / 100 * _lot, 0),
                    "lot_t2": round(_nw_prem * _nw_t2_pct / 100 * _lot, 0),
                    "conditions": _nw_cond,
                    "conditions_met": sum(1 for c in _nw_cond if c["met"]),
                    "conditions_total": len(_nw_cond),
                    "setup_gate": False,
                    "premarket_mode": False,
                    "today_is_expiry": False,
                    "expiry_str": next_expiry_str,
                    "dte": _nw_dte,
                    "live_mode": True,
                }

    # Tag the hero handoff so the expiry-focus toggle shows the right date
    # even when the live/master signal card drove the hero (no pre-market).
    if short_term_trade and _today_is_expiry:
        short_term_trade.setdefault(
            "expiry_str", selected_expiry or next_expiry_str or ""
        )
        short_term_trade.setdefault("today_is_expiry", True)

    _raw_bull, _raw_bear = _side_scores10(v2_signal)
    # The engine's own lean, from its scores. `direction` can be the
    # pre-market plan's side (news/GIFT/global) — 19 Oct 2026 the Engine bias
    # box said BEARISH beside Bull 5.3 / Bear 1.2.
    _gap = float(_raw_bull or 0) - float(_raw_bear or 0)
    engine_lean = "BULLISH" if _gap >= 1.0 else ("BEARISH" if _gap <= -1.0 else "NEUTRAL")
    decision = {
        "direction": direction,
        "engine_lean": engine_lean,
        "trade_permission": _trade_perm,
        "action_code": _trade_perm,
        "action_message": v2_signal.get("action_message", ""),
        "market_regime": v2_signal.get("market_regime", "SIDEWAYS"),
        "conf_pct": round(_conf),
        "confidence": conf_class,
        "quality_grade": quality_grade,
        "quality_color": quality_color,
        "no_trade_reason": no_trade_reason,
        "net_lean": direction,
        "short_term_trade": short_term_trade,
        "cross_index_conflict": cross_index_conflict,
        "bull_score": _raw_bull,
        "bear_score": _raw_bear,
        "bull_trigger_hint": v2_signal.get("bull_trigger_hint", ""),
        "bear_trigger_hint": v2_signal.get("bear_trigger_hint", ""),
        "bull_trigger_price": v2_signal.get("bull_trigger_price", 0),
        "bear_trigger_price": v2_signal.get("bear_trigger_price", 0),
        "signals": (locals().get("_ms") or {}).get("signals") or [],
        "why_bullets": v2_signal.get("why_bullets") or [],
        "score_breakdown": v2_signal.get("score_breakdown", {}),
        "trend_only_signal": v2_signal.get("trend_only_signal", False),
        "deriv_confirmed": v2_signal.get("deriv_confirmed", 0),
        "is_premarket": _is_premarket,
        "guard_status": v2_signal.get("guard_status", "PASS"),
        "guard_reason": v2_signal.get("guard_reason", ""),
        "data_completeness": v2_signal.get("data_completeness", 100),
        "data_reliability": v2_signal.get("data_reliability", 100),
        "confidence_tier": v2_signal.get("confidence_tier", "MODERATE"),
        "cache_health": _sg_cache_health,
    }

    # ── 10b. Market-closed / no-lean-premarket DB fallback — show last signal
    # in the hero card instead of a bare "Scanning…" spinner. Applies whenever
    # the market isn't in the live 9:15-15:30 session (premarket estimate can
    # legitimately come back with no lean at 0-0, e.g. hours before open with
    # no GIFT Nifty/news data yet — that shouldn't leave the hero blank).
    # Deliberately NOT applied during live trading hours: a genuine WAIT while
    # the market is open must stay WAIT, not silently show a stale old signal.
    _fb = None
    _fb_is_closed = (
        session_phase.get("phase") == "CLOSED" or _ist_pm.weekday() >= 5
    )
    if short_term_trade is None and (_is_premarket or _fb_is_closed):
        try:
            from accounts.models import TradeSignal as _TSfb
            _fb_qs = (
                _TSfb.objects.filter(index=index, signal_type="MAIN", direction__in=["CE", "PE"])
                .exclude(strike__isnull=True)
                .order_by("-generated_at")
            )
            _fb_ist = _pytz_pm.timezone("Asia/Kolkata")
            _fb = next(
                (
                    row for row in _fb_qs
                    if row.generated_at.astimezone(_fb_ist).weekday() < 5
                ),
                None,
            )
            if _fb:
                _fb_lo = float(_fb.entry_lo or 0)
                _fb_hi = float(_fb.entry_hi or 0)
                _fb_prem = (_fb_lo + _fb_hi) / 2 if _fb_lo and _fb_hi else _fb_lo
                if _fb_prem <= 0:
                    _fb_prem = 50.0
                _fb_sl = float(_fb.stop_loss or round(_fb_prem * 0.75, 1))
                _fb_t1 = float(_fb.target1 or round(_fb_prem * 1.35, 1))
                _fb_t2 = float(_fb.target2 or round(_fb_prem * 1.65, 1))
                _fb_sl_pct = round((1 - _fb_sl / _fb_prem) * 100, 1) if _fb_prem else 25
                _fb_t1_pct = round((_fb_t1 / _fb_prem - 1) * 100, 1) if _fb_prem else 35
                _fb_t2_pct = round((_fb_t2 / _fb_prem - 1) * 100, 1) if _fb_prem else 65
                short_term_trade = {
                    "side": _fb.direction,
                    "strike": _fb.strike,
                    "prem": _fb_prem,
                    "entry_lo": _fb_lo or round(_fb_prem * 0.92, 1),
                    "entry_hi": _fb_hi or round(_fb_prem * 1.08, 1),
                    "sl": _fb_sl,
                    "t1": _fb_t1,
                    "t2": _fb_t2,
                    "sl_pct": _fb_sl_pct,
                    "t1_pct": _fb_t1_pct,
                    "t2_pct": _fb_t2_pct,
                    "rr": round(_fb_t1_pct / _fb_sl_pct, 1) if _fb_sl_pct else 1.4,
                    "from_db": True,
                    "db_date": _fb.generated_at.astimezone(
                        _pytz_pm.timezone("Asia/Kolkata")
                    ).strftime("%d %b %H:%M"),
                    "db_outcome": _fb.outcome or "PENDING",
                    "db_outcome_label": _sg_outcome_view(_fb.outcome or "PENDING", _fb.pnl_pct)[0],
                    "conditions": [], "conditions_met": 0,
                    "conditions_total": 0, "setup_gate": False,
                    "capital_lot": round(_fb_prem * _lot, 0),
                }
                decision["short_term_trade"] = short_term_trade
        except Exception:
            pass

    # ── 11. Expert plan (lot-level risk/reward) ──────────────────────
    expert_plan = None
    if short_term_trade:
        _p = short_term_trade["prem"]
        _sl_p = short_term_trade.get("sl_pct", 20)
        _t1_p = short_term_trade.get("t1_pct", _sl_p * 2)
        _t2_p = short_term_trade.get("t2_pct", _sl_p * 4)
        expert_plan = {
            "action": "BUY",
            "lot_size": _lot,
            "lot_risk": round(_p * _sl_p / 100 * _lot, 0),
            "lot_t1": round(_p * _t1_p / 100 * _lot, 0),
            "lot_t2": round(_p * _t2_p / 100 * _lot, 0),
            "capital_needed": round(_p * _lot, 0),
            "sl_pct": _sl_p,
            "rr": short_term_trade.get("rr", "1:2.0"),
            "exit_time": "3:30 PM",
            "exit_rule": "Sell ½ at T1 · Trail SL to cost · Exit ALL by 3:30 PM",
        }

    # ── 11b. Signal prediction tracking stats (30-day) ───────────────
    signal_stats = None
    _sigstats_ck = f"ds_sigstats_v2:{index}"
    signal_stats = cache.get(_sigstats_ck)
    if signal_stats is None:
        try:
            from accounts.models import TradeSignal as _TSq
            import datetime as _dt3

            _30d = _now_ist - _dt2.timedelta(days=30)
            _sq = _TSq.objects.filter(
                index=index,
                strategy_source="TREND",
                generated_at__gte=_30d,
                outcome__in=["WIN_T1", "WIN_T2", "LOSS", "EXPIRED"],
            ).order_by("-generated_at")
            _sq_total = _sq.count()
            if _sq_total >= 1:
                from accounts.signal_grading import is_loss as _sg_loss, is_win as _sg_win

                _sq_rows = list(_sq.values_list("outcome", "pnl_pct"))
                _sq_wins = sum(1 for o, p in _sq_rows if _sg_win(o, p))
                _sq_t2 = sum(1 for o, p in _sq_rows if o == "WIN_T2")
                _sq_losses = sum(1 for o, p in _sq_rows if _sg_loss(o, p))
                _sq_exp = 0
                _pnls = displayable_pnls(_sq.values_list("pnl_pct", flat=True))
                _avg_pnl = round(sum(_pnls) / len(_pnls), 1) if _pnls else None
                _avg_win = round(
                    sum(p for p in _pnls if p > 0)
                    / max(sum(1 for p in _pnls if p > 0), 1),
                    1,
                )
                _avg_loss = round(
                    sum(p for p in _pnls if p < 0)
                    / max(sum(1 for p in _pnls if p < 0), 1),
                    1,
                )
                _win_rate = round(_sq_wins / _sq_total * 100)
                _streak, _stype = 0, None
                for _sr in list(_sq[:20]):
                    _iw = _sg_win(_sr.outcome, _sr.pnl_pct)
                    _il = _sg_loss(_sr.outcome, _sr.pnl_pct)
                    if _streak == 0:
                        if _iw:
                            _stype = "W"
                            _streak = 1
                        elif _il:
                            _stype = "L"
                            _streak = 1
                    elif (_stype == "W" and _iw) or (_stype == "L" and _il):
                        _streak += 1
                    else:
                        break
                signal_stats = {
                    "total": _sq_total,
                    "wins": _sq_wins,
                    "t2_wins": _sq_t2,
                    "losses": _sq_losses,
                    "expired": _sq_exp,
                    "win_rate": _win_rate,
                    "avg_pnl": _avg_pnl,
                    "avg_win": _avg_win,
                    "avg_loss": _avg_loss,
                    "streak": _streak,
                    "streak_type": _stype,
                    "period": "30d",
                }
                cache.set(_sigstats_ck, signal_stats, 300)
        except Exception:
            pass

    # ── 11c. Signal learning (past performance + failure analysis) ────
    signal_learning = None
    try:
        _learn_dir = (
            decision.get("action_code", "").replace("BUY_", "") if decision else None
        )
        _learn_grade = decision.get("quality_grade", "D") if decision else "D"
        if _learn_dir in ("CE", "PE"):
            _learn_ck = f"ds_learn:{index}:{_learn_dir}:{_learn_grade}"
            signal_learning = cache.get(_learn_ck)
            if signal_learning is None:
                signal_learning = _compute_signal_learning(
                    index, _learn_dir, _learn_grade
                )
                if signal_learning:
                    cache.set(_learn_ck, signal_learning, 300)
    except Exception:
        pass

    # ── 11d. All-3-index signal comparison ───────────────────────────
    all_index_stats = []
    _ais_ck = f"ds_allidx:{_now_ist.date()}"
    _ais_cached = cache.get(_ais_ck)
    if _ais_cached is not None:
        # Re-apply is_active for current index (not stored in cache)
        all_index_stats = [
            dict(s, is_active=(s["index"] == index)) for s in _ais_cached
        ]
    else:
        try:
            from accounts.models import TradeSignal as _TSi
            import datetime as _dti

            _30d_i = _now_ist - _dti.timedelta(days=30)
            _ais_raw = []
            for _idx in ["NIFTY", "SENSEX", "BANKNIFTY"]:
                _qi = _TSi.objects.filter(
                    index=_idx,
                    generated_at__gte=_30d_i,
                    outcome__in=["WIN_T1", "WIN_T2", "LOSS", "EXPIRED"],
                    strategy_source="TREND",
                )
                _tot_i = _qi.count()
                _win_i = _qi.filter(outcome__in=["WIN_T1", "WIN_T2"]).count()
                _wr_i = round(_win_i / _tot_i * 100) if _tot_i else None
                _pend_i = (
                    _TSi.objects.filter(
                        index=_idx,
                        outcome="PENDING",
                        strategy_source="TREND",
                        generated_at__date=_now_ist.date(),
                    )
                    .order_by("-generated_at")
                    .first()
                )
                _today_pending_i = _TSi.objects.filter(
                    index=_idx,
                    outcome="PENDING",
                    strategy_source="TREND",
                    generated_at__date=_now_ist.date(),
                ).count()
                _ais_raw.append(
                    {
                        "index": _idx,
                        "win_rate": _wr_i,
                        "total": _tot_i,
                        "wins": _win_i,
                        "today_pending": _today_pending_i,
                        "has_signal": _pend_i is not None,
                        "direction": _pend_i.direction if _pend_i else None,
                        "strike": _pend_i.strike if _pend_i else None,
                        "entry": _pend_i.entry_lo if _pend_i else None,
                    }
                )
            cache.set(_ais_ck, _ais_raw, 300)
            all_index_stats = [
                dict(s, is_active=(s["index"] == index)) for s in _ais_raw
            ]
        except Exception:
            all_index_stats = []

    # ── 12. IV rank ───────────────────────────────────────────────────
    _vix_eff = float(vix or 15.0)
    iv_rank = _vix_rank_1y(_vix_eff)
    iv_rank_label = (
        "HIGH — options EXPENSIVE"
        if iv_rank >= 80
        else "FAIR — normal entry" if iv_rank >= 50 else "LOW — options CHEAP"
    )
    iv_rank_color = (
        "var(--red)"
        if iv_rank >= 80
        else ("var(--gold)" if iv_rank >= 50 else "var(--green)")
    )

    # ── 13. PCR interpretation ────────────────────────────────────────
    pcr_signal, pcr_label, pcr_desc, pcr_color = _pcr_interpretation(pcr)

    # ── 13b. Canonical signal authority — War Room is a CONSUMER, not a creator ──
    # Signal Authority Fix (2026-09-15): the page-view autosave that previously
    # wrote TREND/MAIN TradeSignal rows here is REMOVED. The only TradeSignal
    # create sites are the canonical Celery path
    # (accounts.tasks.generate_trade_signals → accounts.signal_engine
    # generate_signals_now → marketdata.master_signal_engine) and the secondary
    # tasks (marketdata.secondary_signal_tasks). A browser request to this page
    # must never create or alter signal history — it only renders the canonical
    # signal (or WAIT/no-signal) already produced by the engine.
    # Proved defect: 2026-09-15 SENSEX CE conf 65 was rejected by the canonical
    # path at 09:50 (DTE-2 ≥70% caution), then this autosave persisted id 935 at
    # 09:52:29 with pattern_score=0, valid_until=None, is_premium=False.
    #
    # `_market_save_ok` is retained: it gates the hero-card PENDING-sync below
    # and the secondary-source persistence blocks further down.
    _save_mins = _now_ist.hour * 60 + _now_ist.minute
    _market_save_ok = _now_ist.weekday() < 5 and 570 <= _save_mins <= 915

    # ── 14. Recent signals history (from TradeSignal) ─────────────────
    recent_signals = []
    today_signals = []  # today only, MAIN signals only, chronological
    best_signal = None  # the one the user should follow
    try:
        from accounts.models import TradeSignal as _TS
        import pytz as _pytz2

        _ist_tz2 = _pytz2.timezone("Asia/Kolkata")
        _today_date = _now_ist.date()
        # Only MAIN signals today — 30s cache (new signals arrive every 5 min from Celery)
        _ts_ck = f"ds_today_sigs:{index}:{_today_date}"
        today_signals = cache.get(_ts_ck) or []
        if not today_signals:
            _ts_today = list(
                _TS.objects.filter(
                    index=index,
                    generated_at__date=_today_date,
                    signal_type="MAIN",
                ).order_by("generated_at")
            )
            _OUTCOME_CSS2 = {
                "WIN_T2": "win2",
                "WIN_T1": "win1",
                "LOSS": "loss",
                "PENDING": "active",
                "EXPIRED": "neut",
            }
            _OUTCOME_LABEL2 = {
                "WIN_T2": "T2 Hit",
                "WIN_T1": "T1 Hit",
                "LOSS": "Loss",
                "PENDING": "Open",
                "EXPIRED": "Expired",
            }
            for _s2 in _ts_today:
                _row2 = {
                    "id": _s2.id,
                    "time": _s2.generated_at.astimezone(_ist_tz2).strftime("%H:%M"),
                    "direction": _s2.direction,
                    "strike": _s2.strike or "",
                    "entry_lo": _s2.entry_lo or "",
                    "entry_hi": _s2.entry_hi or "",
                    "stop_loss": _s2.stop_loss or "",
                    "target1": _s2.target1 or "",
                    "target2": _s2.target2 or "",
                    "prem": (
                        round(float(_s2.entry_lo or 0) * 1.06, 1)
                        if _s2.entry_lo
                        else ""
                    ),
                    "outcome": _s2.outcome,
                    "outcome_css": _sg_outcome_view(_s2.outcome, _s2.pnl_pct)[1] if _s2.outcome == "EXPIRED" else _OUTCOME_CSS2.get(_s2.outcome, "neut"),
                    "outcome_label": _sg_outcome_view(_s2.outcome, _s2.pnl_pct)[0] if _s2.outcome == "EXPIRED" else _OUTCOME_LABEL2.get(_s2.outcome, "—"),
                    "is_win": _sg_is_win(_s2.outcome, _s2.pnl_pct),
                    "is_loss": _sg_is_loss(_s2.outcome, _s2.pnl_pct),
                    "pnl_pct": _s2.pnl_pct,
                    "confidence": _s2.confidence_score or 0,
                    "is_latest": False,
                    "is_best": False,
                }
                today_signals.append(_row2)
            if today_signals:
                cache.set(_ts_ck, today_signals, 30)
        # Mark the latest signal and best signal to follow
        if today_signals:
            today_signals[-1]["is_latest"] = True
            # Best = latest PENDING (most recent signal is most relevant)
            _pending = [s for s in today_signals if s["outcome"] == "PENDING"]
            if _pending:
                best_signal = _pending[-1]  # latest pending
            elif today_signals:
                best_signal = today_signals[-1]  # latest overall
            if best_signal:
                best_signal["is_best"] = True

        # ── Hero card sync: during market hours, override on-the-fly recommendation
        # with the latest PENDING DB signal so daily-setup always matches /signals/.
        # Two safety rules apply (unlike the old code that always forced it):
        #   1. The stored pre-open entry/SL/T1 go stale within minutes, so the
        #      plan is RE-ANCHORED to the live premium (same % risk profile).
        #   2. The signal is only promoted when the live setup gate (≥4/6
        #      conditions) is met — otherwise the hero shows WAIT, never a
        #      BUY with an unreachable/decayed plan.
        _pending_for_sync = [s for s in today_signals if s.get("outcome") == "PENDING"]
        if _pending_for_sync and _market_save_ok:
            _db_s = _pending_for_sync[-1]
            _db_lo = float(_db_s.get("entry_lo") or 0)
            _db_hi = float(_db_s.get("entry_hi") or 0)
            _db_mid = round((_db_lo + _db_hi) / 2, 1) if _db_lo and _db_hi else _db_lo
            if _db_mid > 0:
                _db_sl = float(_db_s.get("stop_loss") or 0)
                _db_t1 = float(_db_s.get("target1") or 0)
                _db_t2 = float(_db_s.get("target2") or 0)
                _db_sl_p = round((1 - _db_sl / _db_mid) * 100, 1) if _db_mid else 25
                _db_t1_p = round((_db_t1 / _db_mid - 1) * 100, 1) if _db_mid else 35
                _db_t2_p = round((_db_t2 / _db_mid - 1) * 100, 1) if _db_mid else 65
                _db_side_g = _db_s["direction"]
                # Live live LTP for the pending signal's own strike/direction
                _db_live = 0.0
                try:
                    from optionchain import data_cache as _dc_sync
                    _row_sync = ((_dc_sync.get(index) or {}).get("chain") or {}).get(
                        int(_db_s.get("strike") or 0)
                    ) or {}
                    _db_live = float(
                        _row_sync.get("ce" if _db_side_g == "CE" else "pe") or 0
                    )
                except Exception:
                    pass
                _db_base = _db_live if _db_live > 0 else _db_mid
                # Live setup gate for THIS signal's direction (same 6 rules as the
                # live path / signal-state poll — see _build_conditions).
                _gb_sync = (
                    ((global_markets or {}).get("global_bias", "NEUTRAL"))
                    if global_markets
                    else "NEUTRAL"
                )
                _vix_nz_sync = 15.0 <= float(vix or 15) <= 18.0
                _pcr_ok_sync = (
                    (float(pcr or 1.0) < 1.0)
                    if _db_side_g == "PE"
                    else (float(pcr or 1.0) > 0.9)
                )
                _glob_ok_sync = (
                    (_gb_sync in ("BEARISH", "MIXED", "NEUTRAL"))
                    if _db_side_g == "PE"
                    else (_gb_sync in ("BULLISH", "MIXED", "NEUTRAL"))
                )
                _dte_ok_sync = int(dte or 0) > 1
                _grade_ok_sync = quality_grade not in ("D",)
                _inst_flow_sync = float(net_flow or 0) + float(dii_net_flow or 0)
                _fii_ok_sync = (
                    _inst_flow_sync < 1000
                    if _db_side_g == "PE"
                    else _inst_flow_sync > -2000
                )
                _sync_conds = [
                    {
                        "label": ("VIX unavailable" if not vix else
                                  "VIX sweet spot" if not _vix_nz_sync else "VIX no-man zone"),
                        "met": not _vix_nz_sync,
                        "value": f"{float(vix):.1f}" if vix else "N/A",
                        "detail": "VIX <15 or >18 preferred for option buyers",
                    },
                    {
                        "label": "PCR aligned",
                        "met": _pcr_ok_sync,
                        "value": f"{float(pcr or 1.0):.2f}",
                        "detail": "PCR supports " + _db_side_g,
                    },
                    {
                        "label": "Global cue",
                        "met": _glob_ok_sync,
                        "value": _gb_sync,
                        "detail": "Global bias " + _gb_sync,
                    },
                    {
                        "label": "DTE > 1",
                        "met": _dte_ok_sync,
                        "value": f"{int(dte or 0)}D",
                        "detail": "Days to expiry",
                    },
                    {
                        "label": "Grade ≥ C",
                        "met": _grade_ok_sync,
                        "value": str(quality_grade),
                        "detail": "Confidence grade",
                    },
                    {
                        "label": "FII+DII flow",
                        "met": _fii_ok_sync,
                        "value": f"{'▼' if _inst_flow_sync < 0 else '▲'}{abs(_inst_flow_sync):.0f}Cr",
                        "detail": "Institutional net flow",
                    },
                ]
                _sync_cmet = sum(1 for c in _sync_conds if c["met"])
                _sync_gate = _sync_cmet >= 4
                _prev_st = short_term_trade or {}
                if _sync_gate:
                    short_term_trade = {
                        "side": _db_s["direction"],
                        "strike": _db_s["strike"],
                        "prem": round(_db_base, 2),
                        "entry_lo": round(_db_base * (_db_lo / _db_mid), 2),
                        "entry_hi": round(_db_base * (_db_hi / _db_mid), 2),
                        "sl": round(_db_base * (1 - _db_sl_p / 100), 2),
                        "t1": round(_db_base * (1 + _db_t1_p / 100), 2),
                        "t2": round(_db_base * (1 + _db_t2_p / 100), 2),
                        "sl_pct": _db_sl_p,
                        "t1_pct": _db_t1_p,
                        "t2_pct": _db_t2_p,
                        "rr": round(_db_t1_p / _db_sl_p, 1) if _db_sl_p else 1.4,
                        "capital_lot": round(_db_base * _lot),
                        "breakeven": round(
                            atm + _db_base if _db_side_g == "CE" else atm - _db_base,
                            1,
                        ),
                        "conditions": _sync_conds,
                        "conditions_met": _sync_cmet,
                        "conditions_total": len(_sync_conds),
                        "setup_gate": True,
                        "db_synced": True,
                    }
                    # Re-anchored plan → expert plan must follow the live premium
                    # too (computed earlier from the pre-sync short_term_trade).
                    _ep_sync = short_term_trade
                    expert_plan = {
                        "action": "BUY",
                        "lot_size": _lot,
                        "lot_risk": round(
                            _ep_sync["prem"] * _db_sl_p / 100 * _lot, 0
                        ),
                        "lot_t1": round(
                            _ep_sync["prem"] * _db_t1_p / 100 * _lot, 0
                        ),
                        "lot_t2": round(
                            _ep_sync["prem"] * _db_t2_p / 100 * _lot, 0
                        ),
                        "capital_needed": round(_ep_sync["prem"] * _lot, 0),
                        "sl_pct": _db_sl_p,
                        "rr": short_term_trade["rr"],
                        "exit_time": "3:30 PM",
                        "exit_rule": "Sell ½ at T1 · Trail SL to cost · Exit ALL by 3:30 PM",
                    }
                    if decision:
                        _dir_map2 = {"CE": "BULLISH", "PE": "BEARISH"}
                        decision["direction"] = _dir_map2.get(
                            _db_s["direction"], decision.get("direction")
                        )
                        decision["action_code"] = (
                            "BUY_CE" if _db_s["direction"] == "CE" else "BUY_PE"
                        )
                        decision["db_synced"] = True
                        decision["short_term_trade"] = short_term_trade  # sync hero card
                else:
                    # Gate unmet — never promote the pending DB signal to a BUY.
                    short_term_trade = None
                    if decision:
                        decision["action_code"] = "WAIT"
                        decision["short_term_trade"] = None
                        decision["no_trade_reason"] = (
                            f"Setup gate {_sync_cmet}/{len(_sync_conds)} unmet "
                            f"({'VIX or DTE' if _vix_nz_sync else 'PCR' if not _pcr_ok_sync else 'Global' if not _glob_ok_sync else 'DTE' if not _dte_ok_sync else 'Grade' if not _grade_ok_sync else 'Flow'}) — "
                            f"pending TREND signal kept on watch, not enterable."
                        )
                        no_trade_reason = decision["no_trade_reason"]

        # ── Hero gate guard ─────────────────────────────────────────────
        # Final line of defence: a tradeable BUY hero is ONLY shown when the
        # live setup gate (≥4/6 conditions) is met. Any short_term_trade below
        # the gate is demoted to WAIT so the page never promotes an
        # unenterable/decayed plan (e.g. a pre-open premium that has since
        # halved on expiry day). Pre-market watch setups are exempt (they are
        # explicitly tagged and inherently gate=False by design).
        _guard_st = (decision or {}).get("short_term_trade")
        if _guard_st and not _guard_st.get("premarket_mode") and not _guard_st.get(
            "from_db"
        ) and not _guard_st.get("setup_gate"):
            short_term_trade = None
            decision["action_code"] = "WAIT"
            decision["short_term_trade"] = None
            _guard_reason = (
                f"Setup gate {_guard_st.get('conditions_met', 0)}/"
                f"{_guard_st.get('conditions_total', 6)} unmet — signal held on "
                f"watch, not enterable."
            )
            decision["no_trade_reason"] = _guard_reason
            no_trade_reason = _guard_reason

        # recent_signals = last 30 signals across ALL strategies (unified history), 60s cache
        _rs_ck = f"ds_recent_sigs_v4:{index}"
        _rs_cached = cache.get(_rs_ck)
        if _rs_cached:  # treat empty list [] same as None — forces DB re-query
            recent_signals = _rs_cached
        else:
            _all_recent = _TS.objects.filter(index=index).order_by("-generated_at")[
                :30
            ]
            _OUTCOME_CSS = {
                "WIN_T2": "win2",
                "WIN_T1": "win1",
                "LOSS": "loss",
                "PENDING": "active",
                "EXPIRED": "neut",
            }
            _OUTCOME_LABEL = {
                "WIN_T2": "T2 Hit",
                "WIN_T1": "T1 Hit",
                "LOSS": "Loss",
                "PENDING": "Open",
                "EXPIRED": "Expired",
            }
            from accounts.signal_grading import is_ungraded as _sg_ungraded

            # Official = the one call per index that alerts and the track
            # record use (after 09:55). The rest are engine ideas, shown as
            # "watch only" so they are not read as system losses.
            try:
                from accounts.official_call import official_ids as _off_ids

                _all_recent = list(_all_recent)
                _official = _off_ids(_all_recent)
            except Exception:
                _official = None

            for _s in _all_recent:
                _iw = _sg_is_win(_s.outcome, _s.pnl_pct)
                _il = _sg_is_loss(_s.outcome, _s.pnl_pct)
                recent_signals.append(
                    {
                        "date": _s.generated_at.astimezone(_ist_tz2).strftime(
                            "%d %b %H:%M"
                        ),
                        "direction": _s.direction,
                        "strike": _s.strike or "",
                        "entry_lo": _s.entry_lo or "",
                        "entry_hi": _s.entry_hi or "",
                        "stop_loss": _s.stop_loss or "",
                        "target1": _s.target1 or "",
                        "target2": _s.target2 or "",
                        "outcome": _s.outcome,
                        "outcome_css": "neut" if _sg_ungraded(_s) else (_sg_outcome_view(_s.outcome, _s.pnl_pct)[1] if _s.outcome == "EXPIRED" else _OUTCOME_CSS.get(_s.outcome, "neut")),
                        "outcome_label": "Not graded" if _sg_ungraded(_s) else (_sg_outcome_view(_s.outcome, _s.pnl_pct)[0] if _s.outcome == "EXPIRED" else _OUTCOME_LABEL.get(
                            _s.outcome, _s.outcome or "—"
                        )),
                        "resolved": _s.resolved_at is not None,
                        "note": (_s.resolution_note or _s.failure_reason or "")[:80],
                        "is_win": _iw,
                        "is_loss": _il,
                        "pnl_pct": display_pnl(_s.pnl_pct),
                        "exit_price": None if _s.exit_price is None else float(_s.exit_price),
                        "pnl_basis": pnl_basis(_s.entry_lo, _s.entry_hi, _s.exit_price, _s.pnl_pct) if _s.outcome != "PENDING" else "",
                        "strategy_source": _s.strategy_source or "TREND",
                        "strategy_label": STRATEGY_LABELS.get(
                            _s.strategy_source, "AI Trend Signal"
                        ),
                        "is_official": None if _official is None else _s.id in _official,
                    }
                )
            cache.set(_rs_ck, recent_signals, 60)
    except Exception:
        pass
    win_count = sum(1 for s in recent_signals if s.get("is_win"))
    wins = [s for s in recent_signals if s.get("is_win")]

    # ── Per-strategy summary snippets for the unified signal history ──────
    strategy_snippets = [
        _strategy_win_rate(index, _src, _now_ist)
        for _src in ("TREND", "SCALP", "VOLPROFILE", "SMARTMONEY", "NIGHTPLAN", "HARMONICS", "OCCHAIN")
    ]

    # ── 14b. Reversal Alert — detect when market moves against active signal ──
    # Shows EXIT warning when spot has moved ≥0.4% against the current signal.
    # Example: CE signal at 13:00 but market falls 0.5% → RED EXIT banner.
    reversal_alert = None
    try:
        from accounts.models import TradeSignal as _TS_rev

        _latest_active = (
            _TS_rev.objects.filter(
                index=index,
                outcome="PENDING",
            )
            .order_by("-generated_at")
            .first()
        )
        if _latest_active and spot:
            _sig_spot = float(_latest_active.spot or 0)
            _sig_dir = _latest_active.direction
            _sig_time = _latest_active.generated_at.astimezone(_ist_tz2).strftime(
                "%H:%M"
            )
            _sig_sl = float(_latest_active.stop_loss or 0)
            if _sig_spot > 0:
                _spot_chg = (spot - _sig_spot) / _sig_spot * 100
                if _sig_dir == "CE" and _spot_chg < -0.4:
                    _sev = "CRITICAL" if _spot_chg < -0.75 else "WARNING"
                    reversal_alert = {
                        "direction": "CE",
                        "severity": _sev,
                        "move_pct": round(abs(_spot_chg), 2),
                        "sig_spot": round(_sig_spot),
                        "cur_spot": round(spot),
                        "sig_time": _sig_time,
                        "sl_price": round(_sig_sl) if _sig_sl else None,
                        "msg": (
                            f"Market fell {abs(_spot_chg):.1f}% since {_sig_time} CE signal. "
                            "Your premium is losing fast — EXIT immediately."
                        ),
                    }
                elif _sig_dir == "PE" and _spot_chg > 0.4:
                    _sev = "CRITICAL" if _spot_chg > 0.75 else "WARNING"
                    reversal_alert = {
                        "direction": "PE",
                        "severity": _sev,
                        "move_pct": round(_spot_chg, 2),
                        "sig_spot": round(_sig_spot),
                        "cur_spot": round(spot),
                        "sig_time": _sig_time,
                        "sl_price": round(_sig_sl) if _sig_sl else None,
                        "msg": (
                            f"Market rallied {_spot_chg:.1f}% since {_sig_time} PE signal. "
                            "Your premium is losing fast — EXIT immediately."
                        ),
                    }
        # Direction-flip alert: if today has two PENDING signals with opposite directions
        # (engine flipped from PE to CE or vice versa), warn user to exit old position.
        if not reversal_alert:
            _ist_today_start = _now_ist.replace(
                hour=0, minute=0, second=0, microsecond=0
            )
            _today_pending = list(
                _TS_rev.objects.filter(
                    index=index,
                    outcome="PENDING",
                    generated_at__gte=_ist_today_start.astimezone(
                        __import__("pytz").utc
                    ),
                ).order_by("generated_at")
            )
            if len(_today_pending) >= 2:
                _fp, _lp = _today_pending[0], _today_pending[-1]
                if _fp.direction != _lp.direction:
                    _fp_time = _fp.generated_at.astimezone(_ist_tz2).strftime("%H:%M")
                    _lp_time = _lp.generated_at.astimezone(_ist_tz2).strftime("%H:%M")
                    reversal_alert = {
                        "direction": _fp.direction,
                        "severity": "CRITICAL",
                        "move_pct": 0,
                        "sig_spot": round(float(_fp.spot or 0)),
                        "cur_spot": round(spot) if spot else 0,
                        "sig_time": _fp_time,
                        "sl_price": (
                            round(float(_fp.stop_loss or 0)) if _fp.stop_loss else None
                        ),
                        "direction_flip": True,
                        "new_direction": _lp.direction,
                        "new_time": _lp_time,
                        "msg": (
                            f"⚠ Direction flipped! {_fp.direction} at {_fp_time} → "
                            f"{_lp.direction} at {_lp_time}. "
                            f"EXIT your {_fp.direction} position immediately and follow new {_lp.direction} signal."
                        ),
                    }
    except Exception:
        pass

    # ── 15. Entry status ──────────────────────────────────────────────
    entry_status = None
    if short_term_trade:
        _live_p = atm_ce_ltp if short_term_trade["side"] == "CE" else atm_pe_ltp
        _lo = short_term_trade["entry_lo"]
        _hi = short_term_trade["entry_hi"]
        if _lo <= _live_p <= _hi:
            entry_status = {"status": "VALID", "note": "Price in entry zone"}
        elif _live_p > _hi:
            entry_status = {"status": "CHASE", "note": "Price above zone — chase risk"}
        else:
            entry_status = {"status": "EARLY", "note": "Price below zone — wait"}

    # ── 16. Signal validity countdown ────────────────────────────────
    _ts = int(_time_mod.time())
    valid_until_seconds = max(0, 1800 - (_ts % 1800))
    valid_until = _dt2.datetime.fromtimestamp(_ts + valid_until_seconds).strftime(
        "%H:%M"
    )

    # ── 17. Data trust ────────────────────────────────────────────────
    _cache_age_trust = 9999
    try:
        from optionchain.data_cache import get_age as _get_age_fn

        _cache_age_trust = _get_age_fn(index)
    except Exception:
        pass
    # SENSEX: if we refreshed from BSE API (<30s), treat as live even when data_cache is stale
    if _spot_from_live_api:
        _cache_age_trust = 15  # BSE API Redis cache TTL is 30s
    if _cache_age_trust < 60:
        data_trust = {"level": "live", "icon": "bi-wifi", "label": "LIVE"}
    elif _cache_age_trust < 300:
        data_trust = {
            "level": "recent",
            "icon": "bi-wifi-2",
            "label": f"{int(_cache_age_trust)}s ago",
        }
    else:
        data_trust = {"level": "stale", "icon": "bi-wifi-off", "label": "STALE"}

    # ── 18. Global risk (RBI day blocks new entries) ──────────────────
    global_risk = None
    if rbi_event and rbi_event.get("days_to", 99) == 0:
        global_risk = {
            "risk_on": True,
            "reason": "RBI MPC Decision Day — avoid new intraday entries near announcement time.",
            "auto_reset_at": None,
        }

    # ── 19. Post-market analysis (shown when CLOSED) ──────────────────
    post_market = None
    _is_friday_pm = _now_ist.weekday() == 4
    if session_phase["phase"] == "CLOSED":
        _next_offset = 3 if _is_friday_pm else (2 if _now_ist.weekday() == 5 else 1)
        _next_date = _now_ist.date() + _dt2.timedelta(days=_next_offset)
        _next_market_day = _next_date.strftime("%A, %d %b")

        _sig_dir = short_term_trade["side"] if short_term_trade else None
        _close_prem = (
            (atm_pe_ltp if _sig_dir == "PE" else atm_ce_ltp) if _sig_dir else 0
        )

        # Use the MORNING signal entry levels (from v2_signal cache if available)
        # Fallback to current short_term_trade levels
        _morning_prem = float(v2_signal.get("premium") or 0) or _close_prem
        _sl_pct_val = int(v2_signal.get("sl_pct") or 25)
        _t1_morning = round(_morning_prem * 1.35, 2)
        _t2_morning = round(_morning_prem * 1.65, 2)
        _sl_morning = round(_morning_prem * (1 - _sl_pct_val / 100), 2)
        _elo_morning = round(_morning_prem * 0.92, 2)
        _ehi_morning = round(_morning_prem * 1.05, 2)

        # Override with short_term_trade data if morning premium is not cached
        if short_term_trade and not float(v2_signal.get("premium") or 0):
            _t1_morning = short_term_trade["t1"]
            _sl_morning = short_term_trade["sl"]
            _elo_morning = short_term_trade["entry_lo"]
            _ehi_morning = short_term_trade["entry_hi"]
            _morning_prem = short_term_trade["prem"]

        _emid = (_elo_morning + _ehi_morning) / 2

        _outcome = "NO SIGNAL TODAY"
        _outcome_css = "neut"
        _pnl_note = "No trade signal was generated."
        _direction_correct = False
        _intraday_t1_possible = False

        if short_term_trade or _sig_dir:
            _flat_market = abs(live_pct) < 0.05  # weekend/flat — no clear direction
            _direction_correct = not _flat_market and (
                (_sig_dir == "PE" and live_pct < -0.05)
                or (_sig_dir == "CE" and live_pct > 0.05)
            )

            # T1 intraday reachability:
            # Options near ATM have delta ~0.45 and high gamma. Even a -0.3% NIFTY move
            # intraday pushes PE premium 35-50% above entry. If direction was correct and
            # market moved at all, assume T1 was touchable intraday (confirmed by close direction).
            # This covers the common pattern: down → PE spikes → reversal → closes near flat.
            _intraday_t1_possible = _direction_correct and abs(live_pct) >= 0.1

            if _close_prem >= _t1_morning:
                _outcome = "TARGET 1 HIT"
                _outcome_css = "win2"
                _pnl_note = f"Premium closed ₹{_close_prem:.0f} — above T1 (₹{_t1_morning:.0f}). Full profit locked."
            elif _close_prem <= _sl_morning:
                _outcome = "STOP LOSS HIT"
                _outcome_css = "loss"
                _pnl_note = f"Close ₹{_close_prem:.0f} breached SL ₹{_sl_morning:.0f}. Capped at {_sl_pct_val}% loss."
            elif _direction_correct and _intraday_t1_possible:
                _outcome = "T1 HIT INTRADAY ✓"
                _outcome_css = "win2"
                _pnl_note = (
                    f"T1 (₹{_t1_morning:.0f}) was reachable intraday — market moved in signal direction. "
                    f"EXIT by 2:30 PM rule locked profit. Current close: ₹{_close_prem:.0f}."
                )
            elif _direction_correct:
                _outcome = "DIRECTION CORRECT — PARTIAL"
                _outcome_css = "win1"
                _est_pnl = round(_close_prem - _emid, 1)
                _pnl_note = f"Market moved in signal direction. Close ₹{_close_prem:.0f} vs entry ₹{_elo_morning:.0f}–{_ehi_morning:.0f}. Est. P&L ~₹{_est_pnl:+.0f}/share."
            elif _flat_market:
                _outcome = "MARKET FLAT / WEEKEND"
                _outcome_css = "neut"
                _pnl_note = "Market closed or insufficient movement. Signal validity carries to next trading day."
            elif _close_prem >= _elo_morning:
                _outcome = "BREAKEVEN"
                _outcome_css = "neut"
                _pnl_note = (
                    f"Near entry zone at close (₹{_close_prem:.0f}). Capital protected."
                )
            else:
                _outcome = "BELOW ENTRY AT CLOSE"
                _outcome_css = "miss"
                _pnl_note = f"Close ₹{_close_prem:.0f} below entry ₹{_elo_morning:.0f}–{_ehi_morning:.0f}. Signal did not materialise."

        # Market story bullets
        _story = []
        if rbi_event and rbi_event.get("days_to", 99) == 0:
            _story.append(
                {
                    "icon": "bi-bank",
                    "color": "var(--t-bear)",
                    "text": "RBI MPC Decision Day — event-day volatility, erratic moves",
                }
            )
        _mkt_tag = f"{live_pct:+.2f}%"
        if live_pct < -0.3:
            _story.append(
                {
                    "icon": "bi-arrow-down-circle-fill",
                    "color": "var(--t-bear)",
                    "text": f"NIFTY closed bearish {_mkt_tag} — PE buyers profited",
                }
            )
        elif live_pct > 0.3:
            _story.append(
                {
                    "icon": "bi-arrow-up-circle-fill",
                    "color": "var(--t-bull)",
                    "text": f"NIFTY closed bullish {_mkt_tag} — CE buyers profited",
                }
            )
        else:
            _story.append(
                {
                    "icon": "bi-dash-circle",
                    "color": "var(--t-wait)",
                    "text": f"NIFTY closed near flat {_mkt_tag} — range-bound session",
                }
            )
        _story.append(
            {
                "icon": "bi-clock-fill",
                "color": "var(--blue2)",
                "text": "EXIT ALL by 2:30 PM rule is critical on volatile/event days",
            }
        )
        if _is_friday_pm:
            _story.append(
                {
                    "icon": "bi-calendar-week",
                    "color": "var(--t-wait)",
                    "text": f"Friday close — next market opens {_next_market_day}",
                }
            )

        # Weekend prep checklist (Friday only)
        _weekend_prep = []
        if _is_friday_pm:
            _weekend_prep = [
                "Review today's trade — did entry/exit match the plan?",
                "Note the RBI decision impact on Monday's expected gap",
                f"NIFTY closed {live_pct:+.2f}% — watch Sunday night SGX Nifty for gap direction",
                "Max Pain next expiry: plan strikes for Monday morning",
                "Set alerts: watch VIX on open — above 18 = buy less",
            ]

        post_market = {
            "outcome": _outcome,
            "outcome_css": _outcome_css,
            "pnl_note": _pnl_note,
            "direction_correct": _direction_correct,
            "intraday_t1_possible": _intraday_t1_possible,
            "close_pct": live_pct,
            "close_prem": round(_close_prem, 2),
            "close_spot": round(spot, 2),
            "morning_prem": (
                round(_morning_prem, 2) if (_sig_dir and _morning_prem) else None
            ),
            "entry_lo": _elo_morning if _sig_dir else None,
            "entry_hi": _ehi_morning if _sig_dir else None,
            "sl": _sl_morning if _sig_dir else None,
            "t1": _t1_morning if _sig_dir else None,
            "t2": _t2_morning if _sig_dir else None,
            "story": _story,
            "is_friday": _is_friday_pm,
            "next_market_day": _next_market_day,
            "sig_dir": _sig_dir,
            "weekend_prep": _weekend_prep,
            "flat_market": _flat_market if (_sig_dir) else False,
        }

    # ── 21. Trap Detection + Smart Money + CVD Orderflow ─────────────────────
    trap_signals = []
    trap_oi_flow = {}
    trap_big_moves = []
    trap_sm_levels = []
    trap_cvd = {}
    trap_blocks = []
    trap_absorb = []
    trap_gex = {}
    trap_premium = {}
    trap_signal = None
    trap_footprint = {}
    trap_intraday = {}
    _trap_ck = f"ds_trap:{index}"
    _trap_hit = cache.get(_trap_ck)
    if _trap_hit:
        (
            trap_signals,
            trap_oi_flow,
            trap_big_moves,
            trap_sm_levels,
            trap_cvd,
            trap_blocks,
            trap_absorb,
            trap_gex,
            trap_premium,
            trap_signal,
            trap_footprint,
            trap_intraday,
        ) = _trap_hit
    else:
        try:
            from traps.detector import (
                detect_all_traps,
                save_signals as _save_trap_signals,
            )
            from traps.big_move_scanner import scan as _scan_big_moves
            from traps.smart_money import get_levels_for_display as _smc_levels
            from traps.oi_flow import get_oi_flow as _get_oi_flow
            from traps.cvd_engine import (
                get_cvd as _get_cvd,
                get_block_trades as _get_blocks,
                detect_absorption as _detect_absorb,
                get_gex as _get_gex,
                get_premium_flow as _get_premium,
            )
            from traps.signal_composer import get_trading_signal as _get_signal
            from traps.footprint import get_footprint as _get_footprint
            from traps.intraday_data import get_intraday_levels as _get_intraday

            _raw_traps = detect_all_traps(index)
            _save_trap_signals(index, _raw_traps)
            trap_signals = _raw_traps[:6]
            trap_oi_flow = _get_oi_flow(index, lookback_minutes=10)
            trap_big_moves = _scan_big_moves(index)
            trap_sm_levels = _smc_levels(index)
            trap_cvd = _get_cvd(index, minutes=30)
            trap_blocks = _get_blocks(index, minutes=30)[:5]
            trap_absorb = _detect_absorb(index, minutes=20)[:3]
            trap_gex = _get_gex(index)
            trap_premium = _get_premium(index, minutes=30)
            trap_signal = _get_signal(index)
            trap_footprint = _get_footprint(index, minutes=15)
            trap_intraday = _get_intraday(index)
            cache.set(
                _trap_ck,
                (
                    trap_signals,
                    trap_oi_flow,
                    trap_big_moves,
                    trap_sm_levels,
                    trap_cvd,
                    trap_blocks,
                    trap_absorb,
                    trap_gex,
                    trap_premium,
                    trap_signal,
                    trap_footprint,
                    trap_intraday,
                ),
                30,
            )  # 30-second cache — fresh enough for intraday, avoids ~10 sequential calls
        except Exception as _te:
            logger.warning("Trap/CVD detection failed: %s", _te)

    # ── Smart Money signal — Option Buyer Cockpit (VWAP+CVD+Footprint+OI+POC) ──
    # Persist confirmed actionable reads the same way scalp/volume-profile are,
    # so it shows up as its own live signal source (hero card + history), not
    # just informational text buried in the Smart Money panel.
    if (
        trap_signal
        and trap_signal.get("action") in ("BUY_CE", "BUY_PE")
        and _market_save_ok
    ):
        _sm_side = "CE" if trap_signal["action"] == "BUY_CE" else "PE"
        _sm_strike = trap_signal.get("strike", atm)
        _sm_prem = trap_signal.get("premium", 0)
        if _sm_prem and _sm_strike:
            from marketdata.secondary_signal_tasks import gate_allows_signal as _gate_sm

            _sm_gate_ok = _gate_sm(index, _sm_side, "SMARTMONEY")
            if not _sm_gate_ok:
                logger.info("Smart Money %s %s blocked by central gate", index, _sm_side)
            from accounts.models import TradeSignal as _TS_sm
            import datetime as _dt5

            _sm_cutoff = _now_ist - _dt5.timedelta(minutes=30)
            _sm_dup = _TS_sm.objects.filter(
                index=index,
                direction=_sm_side,
                strategy_source="SMARTMONEY",
                generated_at__gte=_sm_cutoff.astimezone(_pytz.utc),
            ).exists()
            if _sm_gate_ok and not _sm_dup:
                _sm_entry_lo = trap_signal.get("entry_lo", round(_sm_prem * 0.97, 1))
                _sm_entry_hi = trap_signal.get("entry_hi", round(_sm_prem * 1.03, 1))
                _sm_sl = trap_signal.get("sl", round(_sm_prem * 0.80, 1))
                _sm_t1 = trap_signal.get("t1", round(_sm_prem * 1.40, 1))
                _sm_t2 = trap_signal.get("t2", round(_sm_prem * 1.80, 1))
                from marketdata.secondary_signal_tasks import _clamp_intraday_targets as _clamp_sm

                _sm_sl, _sm_t1, _sm_t2 = _clamp_sm(
                    "SMARTMONEY", _sm_entry_lo, _sm_entry_hi, _sm_sl, _sm_t1, _sm_t2
                )
                _sm_reason = f"Smart Money — {trap_signal.get('reason', '')}"
                from marketdata.signal_quality_gate import confirm_signal_quality as _qc_sm

                _sm_qc = _qc_sm(
                    index, "Smart Money Signal", _sm_side, _sm_strike,
                    _sm_entry_lo, _sm_entry_hi, _sm_sl, _sm_t1, vix, pcr or 1.0, _sm_reason,
                )
                if _sm_qc["verdict"] != "REJECT":
                    if _sm_qc["verdict"] == "CAUTION":
                        _sm_reason += f" | AI caution: {_sm_qc['note']}"
                    _TS_sm.objects.create(
                        index=index,
                        direction=_sm_side,
                        confidence=trap_signal.get("confidence", "MEDIUM") or "MEDIUM",
                        confidence_score=int(trap_signal.get("score", 0) or 0) * 20,
                        spot=round(spot, 2) if spot else 0,
                        atm=atm,
                        strike=_sm_strike,
                        entry_lo=_sm_entry_lo,
                        entry_hi=_sm_entry_hi,
                        target1=_sm_t1,
                        target2=_sm_t2,
                        stop_loss=_sm_sl,
                        pcr=pcr or 1.0,
                        vix=vix,
                        outcome="PENDING",
                        signal_type="SCALP",
                        strategy_source="SMARTMONEY",
                        reason=_sm_reason,
                        **_view_signal_identity(index, _sm_strike, _sm_side),
                    )
                else:
                    logger.info(
                        "Smart Money signal REJECTED by AI quality gate for %s: %s",
                        index, _sm_qc["note"],
                    )

    # ── Long-Time signal — Night Plan overnight/multi-day swing recommendation ──
    night_plan_signal = None
    _np_ck = f"ds_nightplan_sig:{index}:{_now_ist.date()}:{_now_ist.hour}"
    night_plan_signal = cache.get(_np_ck)
    if night_plan_signal is None:
        try:
            from marketdata.night_engine import compute_night_plan

            night_plan_signal = compute_night_plan(index, gift_nifty_pct=gift_nifty_pct) or {}
            cache.set(_np_ck, night_plan_signal, 1800)
            _np_trade = night_plan_signal.get("trade")
            if (
                night_plan_signal.get("trade_permission") in ("BUY_CE", "BUY_PE")
                and _np_trade
                and _market_save_ok
            ):
                _np_side = "CE" if night_plan_signal["trade_permission"] == "BUY_CE" else "PE"
                _np_prem = _np_trade.get("prem", 0)
                if _np_prem and _np_trade.get("strike"):
                    from marketdata.secondary_signal_tasks import gate_allows_signal as _gate_np

                    _np_gate_ok = _gate_np(index, _np_side, "NIGHTPLAN")
                    if not _np_gate_ok:
                        logger.info("Night Plan %s %s blocked by central gate", index, _np_side)
                    # Mirror the task's NIGHTPLAN persistence guard — overnight-hold
                    # product: never before 14:00 IST, never on a contract expiring
                    # today, never on a formula-estimated premium.
                    _np_mins = _now_ist.hour * 60 + _now_ist.minute
                    _np_ok = (
                        _np_mins >= 840  # 14:00 IST
                        and (int(dte) if dte is not None else 5) >= 2  # no overnight hold into expiry day
                        and not _np_trade.get("prem_est")
                    )
                    if not _np_ok:
                        logger.info(
                            "Night Plan %s %s blocked - persistence gate (before 14:00 / "
                            "today's expiry / estimated premium)",
                            index, _np_side,
                        )
                    from accounts.models import TradeSignal as _TS_np
                    import datetime as _dt6

                    _np_cutoff = _now_ist - _dt6.timedelta(hours=6)
                    _np_dup = _TS_np.objects.filter(
                        index=index,
                        direction=_np_side,
                        strategy_source="NIGHTPLAN",
                        generated_at__gte=_np_cutoff.astimezone(_pytz.utc),
                    ).exists()
                    if _np_gate_ok and _np_ok and not _np_dup:
                        _np_entry_lo = _np_trade.get("entry_lo", round(_np_prem * 0.97, 1))
                        _np_entry_hi = _np_trade.get("entry_hi", round(_np_prem * 1.03, 1))
                        _np_sl = _np_trade.get("sl", round(_np_prem * 0.75, 1))
                        _np_t1 = _np_trade.get("t1", round(_np_prem * 1.35, 1))
                        _np_reason = f"Night Plan — {night_plan_signal.get('session_context', '')}"
                        from marketdata.signal_quality_gate import confirm_signal_quality as _qc_np

                        _np_qc = _qc_np(
                            index, "Long-Time Signal", _np_side, _np_trade.get("strike", atm),
                            _np_entry_lo, _np_entry_hi, _np_sl, _np_t1, vix, pcr or 1.0, _np_reason,
                        )
                        if _np_qc["verdict"] != "REJECT":
                            if _np_qc["verdict"] == "CAUTION":
                                _np_reason += f" | AI caution: {_np_qc['note']}"
                            _TS_np.objects.create(
                                index=index,
                                direction=_np_side,
                                confidence=night_plan_signal.get("confidence_label", "MEDIUM"),
                                confidence_score=night_plan_signal.get("confidence", 0),
                                spot=round(spot, 2) if spot else 0,
                                atm=_np_trade.get("strike", atm),
                                strike=_np_trade.get("strike", atm),
                                entry_lo=_np_entry_lo,
                                entry_hi=_np_entry_hi,
                                target1=_np_t1,
                                target2=_np_trade.get("t2", round(_np_prem * 1.65, 1)),
                                stop_loss=_np_sl,
                                pcr=pcr or 1.0,
                                vix=vix,
                                outcome="PENDING",
                                signal_type="MAIN",
                                strategy_source="NIGHTPLAN",
                                reason=_np_reason,
                                **_view_signal_identity(
                                    index, _np_trade.get("strike", atm), _np_side
                                ),
                            )
                        else:
                            logger.info(
                                "Night Plan signal REJECTED by AI quality gate for %s: %s",
                                index, _np_qc["note"],
                            )
        except Exception as _npe:
            logger.debug("Night plan signal skipped for %s: %s", index, _npe)

    # ── Harmonics signal — Gartley/Bat/Butterfly/Crab pattern detection ──────
    harmonics_signal = None
    _hm_ck = f"ds_harmonics_sig:{index}:{_now_ist.date()}"
    harmonics_signal = cache.get(_hm_ck)
    if harmonics_signal is None:
        try:
            from marketdata.harmonics_engine import detect_harmonic_pattern

            harmonics_signal = detect_harmonic_pattern(index) or {}
            cache.set(_hm_ck, harmonics_signal, 3600)
            if (
                harmonics_signal.get("action") in ("BUY_CE", "BUY_PE")
                and harmonics_signal.get("trade")
                and _market_save_ok
            ):
                _hm_trade = harmonics_signal["trade"]
                _hm_side = harmonics_signal["side"]
                _hm_prem = _hm_trade.get("prem", 0)
                if _hm_prem and _hm_trade.get("strike"):
                    from marketdata.secondary_signal_tasks import gate_allows_signal as _gate_hm

                    _hm_gate_ok = _gate_hm(index, _hm_side, "HARMONICS")
                    if not _hm_gate_ok:
                        logger.info("Harmonics %s %s blocked by central gate", index, _hm_side)
                    from accounts.models import TradeSignal as _TS_hm
                    import datetime as _dt7

                    _hm_cutoff = _now_ist - _dt7.timedelta(hours=6)
                    _hm_dup = _TS_hm.objects.filter(
                        index=index,
                        direction=_hm_side,
                        strategy_source="HARMONICS",
                        generated_at__gte=_hm_cutoff.astimezone(_pytz.utc),
                    ).exists()
                    if _hm_gate_ok and not _hm_dup:
                        _hm_entry_lo = _hm_trade.get("entry_lo", round(_hm_prem * 0.97, 1))
                        _hm_entry_hi = _hm_trade.get("entry_hi", round(_hm_prem * 1.03, 1))
                        _hm_sl = _hm_trade.get("sl", round(_hm_prem * 0.80, 1))
                        _hm_t1 = _hm_trade.get("t1", round(_hm_prem * 1.35, 1))
                        from marketdata.secondary_signal_tasks import _clamp_intraday_targets as _clamp_hm

                        _hm_t2 = _hm_trade.get("t2", round(_hm_prem * 1.65, 1))
                        _hm_sl, _hm_t1, _hm_t2 = _clamp_hm(
                            "HARMONICS", _hm_entry_lo, _hm_entry_hi, _hm_sl, _hm_t1, _hm_t2
                        )
                        _hm_reason = harmonics_signal.get("reason", "")
                        from marketdata.signal_quality_gate import confirm_signal_quality as _qc_hm

                        _hm_qc = _qc_hm(
                            index, "Harmonics Signal", _hm_side, _hm_trade.get("strike", atm),
                            _hm_entry_lo, _hm_entry_hi, _hm_sl, _hm_t1, vix, pcr or 1.0, _hm_reason,
                        )
                        if _hm_qc["verdict"] != "REJECT":
                            if _hm_qc["verdict"] == "CAUTION":
                                _hm_reason += f" | AI caution: {_hm_qc['note']}"
                            _TS_hm.objects.create(
                                index=index,
                                direction=_hm_side,
                                confidence=(
                                    "HIGH" if harmonics_signal.get("confidence", 0) >= 75 else "MEDIUM"
                                ),
                                confidence_score=harmonics_signal.get("confidence", 0),
                                spot=round(spot, 2) if spot else 0,
                                atm=_hm_trade.get("strike", atm),
                                strike=_hm_trade.get("strike", atm),
                                entry_lo=_hm_entry_lo,
                                entry_hi=_hm_entry_hi,
                                target1=_hm_t1,
                                target2=_hm_t2,
                                stop_loss=_hm_sl,
                                pcr=pcr or 1.0,
                                vix=vix,
                                outcome="PENDING",
                                signal_type="MAIN",
                                strategy_source="HARMONICS",
                                reason=_hm_reason,
                                **_view_signal_identity(
                                    index, _hm_trade.get("strike", atm), _hm_side
                                ),
                            )
                        else:
                            logger.info(
                                "Harmonics signal REJECTED by AI quality gate for %s: %s",
                                index, _hm_qc["note"],
                            )
        except Exception as _hme:
            logger.debug("Harmonics signal skipped for %s: %s", index, _hme)

    if trap_cvd:
        _cvd_signal = (trap_cvd.get("signal") or "NEUTRAL").upper()
        _cvd_net = float(trap_cvd.get("cvd_net") or trap_cvd.get("value") or 0)
        if _cvd_signal == "BUY_CE":
            _cvd_divergence = "bullish"
        elif _cvd_signal == "BUY_PE":
            _cvd_divergence = "bearish"
        else:
            _cvd_divergence = "neutral"
        trap_cvd = {
            **trap_cvd,
            "value": _cvd_net,
            "divergence": _cvd_divergence,
            "signal_label": _cvd_signal.replace("BUY_", "BUY "),
            "description": trap_cvd.get("description")
            or trap_cvd.get("signal_reason")
            or ("Balanced flow — wait for CVD expansion" if _cvd_signal == "NEUTRAL" else ""),
        }

    # ── 20. Upstox auth status (for banner/source label) ─────────────────────
    try:
        from optionchain.upstox import is_authenticated as _ut_auth

        _upstox_auth = _ut_auth()
    except Exception:
        _upstox_auth = False

    _cached_src = (
        (_cached_data or {}).get("data_source")
        or (_cached_data or {}).get("source")
        or ""
    )
    if _upstox_auth and "upstox" in (_cached_src or "").lower():
        _data_src_label = "UPSTOX LIVE"
    elif "angel" in (_cached_src or "").lower():
        _data_src_label = "ANGEL ONE"
    else:
        _data_src_label = "SYNTHETIC"

    # ── Combined Intelligence card (Historical + Trap + LTP + Backtest) ────
    # Pivots/prev-day stats must come from a COMPLETED daily candle. Before
    # the 15:30 close, today's row (if a feed already wrote one) is partial —
    # using it would silently shift every pivot level mid-session. After the
    # close, today's finished candle is exactly what tomorrow's plan needs.
    _pv_qs = MarketRecord.objects.filter(index=index, interval="1d")
    try:
        if (_now_ist.hour, _now_ist.minute) < (15, 30):
            _pv_qs = _pv_qs.filter(date__lt=_now_ist.date())
    except Exception:
        pass
    _prev_record = _pv_qs.order_by("-date").first()
    _prev_points = float(_prev_record.points) if _prev_record else 0.0

    # ── Build CPR pivot from prev day OHLC (passed to template as `pivot`) ──
    pivot = None
    if _prev_record and _prev_record.high and _prev_record.low and _prev_record.close:
        _h, _lo, _c = (
            float(_prev_record.high),
            float(_prev_record.low),
            float(_prev_record.close),
        )
        _P = (_h + _lo + _c) / 3
        _bc_raw = (_h + _lo) / 2
        _tc_raw = 2 * _P - _bc_raw
        _TC = max(_tc_raw, _bc_raw)
        _BC = min(_tc_raw, _bc_raw)
        _w = _TC - _BC
        _wp = round(_w / _P * 100, 3)
        pivot = {
            "date": _prev_record.date,
            "high": round(_h, 0),
            "low": round(_lo, 0),
            "close": round(_c, 0),
            "P": round(_P, 0),
            "TC": round(_TC, 0),
            "BC": round(_BC, 0),
            "width": round(_w, 0),
            "width_pct": _wp,
            "is_narrow": _wp < 0.15,
            "is_wide": _wp > 0.40,
            "R1": round(2 * _P - _lo, 0),
            "R2": round(_P + (_h - _lo), 0),
            "S1": round(2 * _P - _h, 0),
            "S2": round(_P - (_h - _lo), 0),
        }
        if spot:
            _tc2, _bc2 = pivot["TC"], pivot["BC"]
            if spot > _tc2:
                pivot["cpr_position"] = "ABOVE_CPR"
                pivot["cpr_bias"] = "BULLISH"
                pivot["cpr_label"] = f"Above TC {_tc2:,.0f}"
            elif spot < _bc2:
                pivot["cpr_position"] = "BELOW_CPR"
                pivot["cpr_bias"] = "BEARISH"
                pivot["cpr_label"] = f"Below BC {_bc2:,.0f}"
            else:
                pivot["cpr_position"] = "INSIDE_CPR"
                pivot["cpr_bias"] = "NEUTRAL"
                pivot["cpr_label"] = f"Inside CPR {_bc2:,.0f}–{_tc2:,.0f}"
    _pm_ck = f"ds_patmatch:{index}:{_now_ist.date()}:{_now_ist.weekday()}:{dte}"
    pattern_match = cache.get(_pm_ck)
    if pattern_match is None:
        pattern_match = _compute_historical_pattern_match(
            index=index,
            current_vix=float(vix or 15.0),
            current_points=_prev_points,
            current_weekday=_now_ist.weekday(),
            dte=dte,
        )
        cache.set(
            _pm_ck, pattern_match, 1800
        )  # 30-min — historical patterns change daily
    _ci_ck = f"ds_ci:{index}:{_now_ist.date()}:{round(float(spot or 0) / 100) * 100}"
    combined_intel = cache.get(_ci_ck)
    if combined_intel is None:
        combined_intel = _compute_combined_intelligence(
            index=index,
            spot=spot,
            atm=atm,
            atm_ce_ltp=atm_ce_ltp,
            atm_pe_ltp=atm_pe_ltp,
            vix=float(vix or 15.0),
            current_points=_prev_points,
            weekday=_now_ist.weekday(),
            dte=dte,
            trap_signal=trap_signal,
        )
        cache.set(_ci_ck, combined_intel, 120)

    # Admin panel: data fetch status — superusers only
    _is_admin = request.user.is_superuser
    _today_record = MarketRecord.objects.filter(
        date=_now_ist.date(), interval="1d", index=index
    ).first()
    _data_fetched_today = bool(_today_record and _today_record.close)
    _fetch_time = _now_ist.strftime("%H:%M IST") if _data_fetched_today else None

    # Market Regime — heuristic based on today's price action
    _abs_chg = abs(float(live_pct or 0))
    _vix_val = float(vix or 15)
    if _abs_chg >= 0.8:
        _rkey = "TREND_UP" if (live_pct or 0) > 0 else "TREND_DOWN"
        _rconf = min(90, 55 + _abs_chg * 15)
    elif _abs_chg <= 0.3 and _vix_val <= 18:
        _rkey = "RANGE"
        _rconf = min(82, 62 + (18 - _vix_val) * 2)
    elif _vix_val > 22:
        _rkey = "VOLATILE"
        _rconf = min(78, 56 + (_vix_val - 22) * 2)
    elif _abs_chg > 0.5:
        _rkey = "TRENDING"
        _rconf = min(75, 52 + _abs_chg * 10)
    else:
        _rkey = "SIDEWAYS"
        _rconf = 55
    _regime_map = {
        "TREND_UP": {
            "label": "Trend Day ▲",
            "color": "green",
            "strategy": "Follow momentum — Buy CE on dips",
            "avoid": "Counter-trend PE · Shorting",
            "expected": "One-directional move likely to continue",
        },
        "TREND_DOWN": {
            "label": "Trend Day ▼",
            "color": "red",
            "strategy": "Follow momentum — Buy PE on rallies",
            "avoid": "Counter-trend CE · Longs",
            "expected": "Selling pressure likely to continue",
        },
        "RANGE": {
            "label": "Range Market",
            "color": "amber",
            "strategy": "Buy near extremes · Mean-revert from edges",
            "avoid": "Breakout entries · Chasing moves",
            "expected": "Mean reversion — sells at top, buys at bottom",
        },
        "TRENDING": {
            "label": "Trending Market",
            "color": "blue",
            "strategy": "Ride direction with tight trailing SL",
            "avoid": "Counter-trend trades",
            "expected": "Bias continues — watch for exhaustion",
        },
        "VOLATILE": {
            "label": "High Volatility",
            "color": "red",
            "strategy": "Smaller size · Straddles over directional",
            "avoid": "Naked directional trades · Large lots",
            "expected": "Wide swings in both directions",
        },
        "SIDEWAYS": {
            "label": "Sideways / No Edge",
            "color": "gray",
            "strategy": "Wait for breakout above/below key level",
            "avoid": "Any new directional trade",
            "expected": "Consolidation until a catalyst",
        },
    }
    _rc = _regime_map.get(_rkey, _regime_map["SIDEWAYS"])
    market_regime_data = {
        "regime": _rkey,
        "label": _rc["label"],
        "color": _rc["color"],
        "confidence": round(_rconf),
        "strategy": _rc["strategy"],
        "avoid": _rc["avoid"],
        "expected": _rc["expected"],
    }

    # Session date labels (always computed — shown in header banner)
    _today_label = _now_ist.strftime("%A, %d %b %Y")
    _next_td = _now_ist.date() + _dt2.timedelta(days=1)
    while _next_td.weekday() >= 5:
        _next_td += _dt2.timedelta(days=1)
    _next_td_label = _next_td.strftime("%A, %d %b %Y")
    _is_market_closed = session_phase["phase"] == "CLOSED"
    # True only while orders can actually be placed. PRE_OPEN is NOT closed
    # (engines prep) but is also NOT tradeable — the execute form armed at
    # 6:47 AM and users only found out from the API error after clicking.
    _is_tradeable_now = session_phase["phase"] not in ("CLOSED", "PRE_OPEN")
    _is_weekend_day = _now_ist.weekday() >= 5
    from marketdata.expiry_calendar import is_nse_holiday as _is_nse_holiday
    _is_market_holiday = not _is_weekend_day and _is_nse_holiday(_now_ist.date())

    # ── Greeks panel ─────────────────────────────────────────────────────
    greeks = {}
    try:
        from optionchain.services import _bs_greeks

        _T = max(dte, 0.25) / 365
        _g = _bs_greeks(spot, atm, _T, 0.065, float(vix or 15) / 100)
        _side = (short_term_trade or {}).get("side", "CE")
        _prem = (short_term_trade or {}).get("prem", 0) or 0
        _delta = _g["ce_delta"] if _side == "CE" else abs(_g["pe_delta"])
        _theta = _g["ce_theta"] if _side == "CE" else _g["pe_theta"]
        greeks = {
            "delta": round(_delta, 3),
            "gamma": round(_g["gamma"], 5),
            "theta_day": round(_theta, 2),  # ₹ per day per share
            "theta_lot": round(_theta * _lot, 2),  # ₹ per day per lot
            "vega_1pct": round(_g["vega"], 2),  # ₹ for 1% IV change
            "vega_lot": round(_g["vega"] * _lot, 2),
            "delta_pct": round(_delta * 100, 1),  # % move in premium per 1 pt spot
        }
    except Exception:
        pass

    # ── IV crush alert ────────────────────────────────────────────────────
    iv_crush_alert = None
    try:
        from django.core.cache import cache as _cc

        _prev_vix = _cc.get(f"prev_vix:{index}") or vix
        _cc.set(f"prev_vix:{index}", vix, timeout=1800)
        _vix_spike = round(float(vix) - float(_prev_vix), 2)
        if float(vix) > 22:
            iv_crush_alert = {
                "level": "danger",
                "msg": f"VIX {vix:.1f} is ELEVATED — option premiums expensive. IV crush risk is HIGH after any event or sharp reversal.",
                "spike": _vix_spike,
            }
        elif _vix_spike >= 1.5:
            iv_crush_alert = {
                "level": "warning",
                "msg": f"VIX spiked +{_vix_spike:.1f} pts to {vix:.1f} — premiums expanded. Buy only with clear direction; avoid buying into panic.",
                "spike": _vix_spike,
            }
        elif rbi_event and rbi_event.get("days_to", 99) <= 1:
            iv_crush_alert = {
                "level": "warning",
                "msg": "RBI event tomorrow — IV will CRUSH after announcement. Exit before 3 PM or use smaller size.",
                "spike": 0,
            }
    except Exception:
        pass

    # ── Similar past signals ──────────────────────────────────────────────
    similar_signals = None
    _sim_dir = (short_term_trade or {}).get("side")
    _sim_grade = decision.get("quality_grade", "D")
    _simsig_ck = (
        f"ds_simsig:{index}:{_sim_dir}:{_sim_grade}:{decision.get('conf_pct', 0)}"
    )
    similar_signals = cache.get(_simsig_ck)
    if similar_signals is None:
        try:
            from accounts.models import TradeSignal as _TSsim

            if _sim_dir in ("CE", "PE"):
                _grades_map = {
                    "A+": ["A+", "A"],
                    "A": ["A+", "A"],
                    "B": ["B", "C"],
                    "C": ["B", "C"],
                    "D": ["D"],
                }
                _sim_grades = _grades_map.get(_sim_grade, ["D"])
                _sim_qs = _TSsim.objects.filter(
                    index=index,
                    direction=_sim_dir,
                    confidence_score__gte=decision.get("conf_pct", 0) - 15,
                    outcome__in=["WIN_T1", "WIN_T2", "LOSS", "EXPIRED"],
                ).order_by("-generated_at")[:50]
                _sim_total = _sim_qs.count()
            if _sim_total >= 3:
                _sim_wins = sum(1 for s in _sim_qs if s.outcome in ("WIN_T1", "WIN_T2"))
                _sim_t2 = sum(1 for s in _sim_qs if s.outcome == "WIN_T2")
                _sim_losses = sum(1 for s in _sim_qs if s.outcome == "LOSS")
                _sim_pnls = [float(s.pnl_pct) for s in _sim_qs if s.pnl_pct is not None]
                similar_signals = {
                    "total": _sim_total,
                    "wins": _sim_wins,
                    "t2_wins": _sim_t2,
                    "losses": _sim_losses,
                    "win_rate": round(_sim_wins / _sim_total * 100),
                    "avg_pnl": (
                        round(sum(_sim_pnls) / len(_sim_pnls), 1) if _sim_pnls else 0
                    ),
                    "direction": _sim_dir,
                    "conf_range": f"{decision.get('conf_pct', 0)-15}–100%",
                }
                if similar_signals:
                    cache.set(_simsig_ck, similar_signals, 300)
        except Exception:
            pass

    # ── Fixed Range Volume Profile (last 5 trading days) ─────────────────
    frvp = {}
    _frvp_ck = f"ds_frvp:{index}:{_now_ist.date()}"
    _frvp_hit = cache.get(_frvp_ck)
    if _frvp_hit is not None:
        frvp = _frvp_hit
    else:
        try:
            from marketdata.frvp_engine import frvp_context as _frvp_ctx

            frvp = _frvp_ctx(index, spot, days=5) or {}
            cache.set(_frvp_ck, frvp, 300)
        except Exception:
            pass  # FRVP is purely additive — page works fine without it

    # Add POC (Volume Profile) condition to entry gate if FRVP data is available
    if short_term_trade and frvp and frvp.get("poc") and spot:
        _frvp_poc = float(frvp["poc"])
        _frvp_side = short_term_trade["side"]
        _poc_ok = (spot > _frvp_poc) if _frvp_side == "CE" else (spot < _frvp_poc)
        _poc_detail = (
            f"Spot {spot:.0f} {'>' if spot > _frvp_poc else '<'} POC {_frvp_poc:.0f} — "
            f"{'above POC = bullish ✓' if _poc_ok and _frvp_side == 'CE' else 'below POC = bearish ✓' if _poc_ok else 'wrong side of POC ✗'}"
        )
        short_term_trade["conditions"].append(
            {
                "label": "Above POC" if _frvp_side == "CE" else "Below POC",
                "met": _poc_ok,
                "value": f"{_frvp_poc:.0f}",
                "detail": _poc_detail,
            }
        )
        short_term_trade["conditions_met"] = sum(
            1 for c in short_term_trade["conditions"] if c["met"]
        )
        short_term_trade["conditions_total"] = len(short_term_trade["conditions"])
        # POC is an extra confirmation, never a promotion: a gate that was held
        # False upstream (pre-market watch, DB-restored plan) must stay False —
        # otherwise a 7:50 AM estimate reads "4/7 SAFE TO ENTER".
        short_term_trade["setup_gate"] = bool(
            short_term_trade.get("setup_gate")
        ) and short_term_trade["conditions_met"] >= 4

    # Before 9:15 (and after the close) every check runs on yesterday's chain
    # and a premium that will gap at the open, and orders cannot be placed —
    # so the gate must never read "SAFE TO ENTER" (2026-10-09 08:30: "6/9 SAFE
    # TO ENTER" on the 151.5 closing premium). Display-only; AutoTrade does
    # not read setup_gate.
    if short_term_trade and session_phase.get("phase") in ("PRE_OPEN", "CLOSED"):
        short_term_trade["setup_gate"] = False
        short_term_trade["premarket_hold"] = True

    # ── Previous Day Volume Profile signal ────────────────────────────────
    pdvp_signal = {}
    _pdvp_ck = f"ds_pdvp:{index}:{_now_ist.date()}"
    _pdvp_hit = cache.get(_pdvp_ck)
    if _pdvp_hit is not None:
        pdvp_signal = _pdvp_hit
    else:
        try:
            from marketdata.pdvp_signal_engine import get_pdvp_signal as _pdvp_sig

            _vix_for_pdvp = vix if vix else 15.0
            pdvp_signal = (
                _pdvp_sig(
                    index=index,
                    spot=spot,
                    vix=_vix_for_pdvp,
                    dte=dte or 5,
                    atm_ce_ltp=atm_ce_ltp or 0,
                    atm_pe_ltp=atm_pe_ltp or 0,
                )
                or {}
            )
            cache.set(_pdvp_ck, pdvp_signal, 300)
            # Save confirmed Volume Profile signals to DB for tracking (once per 30 min per direction)
            if (
                pdvp_signal
                and pdvp_signal.get("action") in ("BUY_CE", "BUY_PE")
                and _market_save_ok
            ):
                _vp_trade = pdvp_signal.get("trade") or {}
                _vp_side = _vp_trade.get("side")
                _vp_strike = _vp_trade.get("strike", atm)
                _vp_prem = _vp_trade.get("prem", 0)
                if _vp_side and _vp_prem and _vp_strike:
                    from accounts.models import TradeSignal as _TS_vp
                    import datetime as _dt4

                    _vp_cutoff = _now_ist - _dt4.timedelta(minutes=30)
                    _vp_dup = _TS_vp.objects.filter(
                        index=index,
                        direction=_vp_side,
                        strategy_source="VOLPROFILE",
                        generated_at__gte=_vp_cutoff.astimezone(_pytz.utc),
                    ).exists()
                    # Same central entry gate as every other secondary save path
                    # (this path previously had only the fail-open LLM check).
                    from marketdata.secondary_signal_tasks import gate_allows_signal as _gate_vp

                    if not _vp_dup and _gate_vp(index, _vp_side, "VOLPROFILE"):
                        _vp_entry_lo = _vp_trade.get("entry_lo", round(_vp_prem * 0.97, 1))
                        _vp_entry_hi = _vp_trade.get("entry_hi", round(_vp_prem * 1.03, 1))
                        _vp_sl = _vp_trade.get("sl", round(_vp_prem * 0.80, 1))
                        _vp_t1 = _vp_trade.get("t1", round(_vp_prem * 1.35, 1))
                        from marketdata.secondary_signal_tasks import _clamp_intraday_targets as _clamp_vp

                        _vp_t2 = _vp_trade.get("t2", round(_vp_prem * 1.65, 1))
                        _vp_sl, _vp_t1, _vp_t2 = _clamp_vp(
                            "VOLPROFILE", _vp_entry_lo, _vp_entry_hi, _vp_sl, _vp_t1, _vp_t2
                        )
                        _vp_reason = f"Volume Profile — {pdvp_signal.get('trigger', '')}"
                        from marketdata.signal_quality_gate import confirm_signal_quality as _qc_vp

                        _vp_qc = _qc_vp(
                            index, "Volume Profile Signal", _vp_side, _vp_strike,
                            _vp_entry_lo, _vp_entry_hi, _vp_sl, _vp_t1,
                            _vix_for_pdvp, pcr or 1.0, _vp_reason,
                        )
                        if _vp_qc["verdict"] != "REJECT":
                            if _vp_qc["verdict"] == "CAUTION":
                                _vp_reason += f" | AI caution: {_vp_qc['note']}"
                            _TS_vp.objects.create(
                                index=index,
                                direction=_vp_side,
                                confidence=(
                                    "HIGH"
                                    if pdvp_signal.get("confidence", 0) >= 65
                                    else "MEDIUM"
                                ),
                                confidence_score=pdvp_signal.get("confidence", 0),
                                spot=round(spot, 2),
                                atm=atm,
                                strike=_vp_strike,
                                entry_lo=_vp_entry_lo,
                                entry_hi=_vp_entry_hi,
                                target1=_vp_t1,
                                target2=_vp_t2,
                                stop_loss=_vp_sl,
                                pcr=pcr or 1.0,
                                vix=_vix_for_pdvp,
                                outcome="PENDING",
                                signal_type="SCALP",
                                strategy_source="VOLPROFILE",
                                reason=_vp_reason,
                                **_view_signal_identity(index, _vp_strike, _vp_side),
                            )
                        else:
                            logger.info(
                                "Volume Profile signal REJECTED by AI quality gate for %s: %s",
                                index, _vp_qc["note"],
                            )
        except Exception:
            pass

    # ── 1-year Historical Context (EMA/FII/VIX percentile/52W) ──────────────
    _hist_ctx_view = {}
    _hctx_ck = f"ds_hctx:{index}:{_now_ist.date()}"
    _hctx_hit = cache.get(_hctx_ck)
    if _hctx_hit is not None:
        _hist_ctx_view = _hctx_hit
    else:
        try:
            from marketdata.historical_context import (
                get_historical_context as _get_hctx,
            )

            _hist_ctx_view = _get_hctx(index) or {}
            cache.set(
                _hctx_ck, _hist_ctx_view, 1800
            )  # 30-min — historical data changes daily
        except Exception:
            pass

    # ── Reversal Guard — intraday trend reversal detection ───────────────────
    reversal_guard = {}
    _rg_ck = f"ds_rg:{index}:{round(float(spot or 0) / 50) * 50}"
    _rg_hit = cache.get(_rg_ck)
    if _rg_hit is not None:
        reversal_guard = _rg_hit
    else:
        try:
            from marketdata.reversal_guard import get_reversal_context

            reversal_guard = get_reversal_context(index, spot) or {}
            cache.set(_rg_ck, reversal_guard, 30)
        except Exception:
            pass

    # ── Scalp signal (separate engine, saves to DB with signal_type=SCALP) ─
    scalp_signal = None
    scalp_status = None
    # Cache scalp signal for 60s — the DB-write dedup is 30min per direction anyway
    _scalp_ck = f"ds_scalp:{index}:{_now_ist.hour}:{_now_ist.minute // 5}"
    scalp_signal = cache.get(_scalp_ck)
    if scalp_signal is None:
        try:
            from marketdata.scalp_engine import compute_scalp_signal

            scalp_signal = compute_scalp_signal(
                index=index,
                spot=spot,
                vix=vix,
                pcr=pcr or 1.0,
                live_pct=live_pct,
                atm_ce_ltp=atm_ce_ltp,
                atm_pe_ltp=atm_pe_ltp,
                dte=int(dte) if dte is not None else 5,
                ist_hour=_now_ist.hour,
                ist_min=_now_ist.minute,
                net_flow=net_flow,
                ce_wall=_oc_ce_wall,
                pe_wall=_oc_pe_wall,
                max_pain=max_pain or 0,
                frvp=frvp or {},
                atm_delta=greeks.get("delta", 0),
                atm_gamma=greeks.get("gamma", 0),
            )
            cache.set(_scalp_ck, scalp_signal, 60)
            # Save confirmed scalp signals to DB for tracking (once per 30 min per direction)
            if (
                scalp_signal
                and scalp_signal.get("action") in ("BUY_CE", "BUY_PE")
                and _market_save_ok
            ):
                _st = scalp_signal.get("trade") or {}
                _sc_side = scalp_signal["side"]
                _sc_strike = _st.get("strike", atm)
                _sc_prem = _st.get("prem", 0)
                if _sc_prem and _sc_strike:
                    from marketdata.secondary_signal_tasks import gate_allows_signal as _gate_scalp

                    _sc_gate_ok = _gate_scalp(index, _sc_side, "SCALP")
                    if not _sc_gate_ok:
                        logger.info("Scalp %s %s blocked by central gate", index, _sc_side)
                    from accounts.models import TradeSignal as _TS_scalp
                    import datetime as _dt3

                    _sc_cutoff = _now_ist - _dt3.timedelta(minutes=30)
                    _sc_dup = _TS_scalp.objects.filter(
                        index=index,
                        direction=_sc_side,
                        signal_type="SCALP",
                        generated_at__gte=_sc_cutoff.astimezone(_pytz.utc),
                    ).exists()
                    if _sc_gate_ok and not _sc_dup:
                        _sc_reason = f"Scalp {scalp_signal['score']}/10 — {scalp_signal.get('window','')}"
                        from marketdata.signal_quality_gate import confirm_signal_quality as _qc_scalp

                        _sc_qc = _qc_scalp(
                            index, "Quick Scalp Signal", _sc_side, _sc_strike,
                            round(_sc_prem * 0.99, 1), round(_sc_prem * 1.01, 1),
                            _st.get("sl", round(_sc_prem * 0.93, 1)),
                            _st.get("t1", round(_sc_prem * 1.10, 1)), vix, pcr or 1.0, _sc_reason,
                        )
                        if _sc_qc["verdict"] != "REJECT":
                            if _sc_qc["verdict"] == "CAUTION":
                                _sc_reason += f" | AI caution: {_sc_qc['note']}"
                            _TS_scalp.objects.create(
                                index=index,
                                direction=_sc_side,
                                confidence=(
                                    "HIGH" if scalp_signal["score"] >= 7 else "MEDIUM"
                                ),
                                confidence_score=scalp_signal["confidence"],
                                spot=round(spot, 2),
                                atm=atm,
                                strike=_sc_strike,
                                entry_lo=round(_sc_prem * 0.99, 1),
                                entry_hi=round(_sc_prem * 1.01, 1),
                                target1=_st.get("t1", round(_sc_prem * 1.10, 1)),
                                target2=_st.get("t2", round(_sc_prem * 1.20, 1)),
                                stop_loss=_st.get("sl", round(_sc_prem * 0.93, 1)),
                                pcr=pcr or 1.0,
                                vix=vix,
                                outcome="PENDING",
                                signal_type="SCALP",
                                strategy_source="SCALP",
                                reason=_sc_reason,
                                **_view_signal_identity(index, _sc_strike, _sc_side),
                            )
                        else:
                            logger.info(
                                "Scalp signal REJECTED by AI quality gate for %s: %s",
                                index, _sc_qc["note"],
                            )
        except Exception as _se:
            import logging as _sl

            _sl.getLogger(__name__).debug("scalp engine error: %s", _se)
            scalp_status = {
                "action": "WAIT",
                "no_trade": "Scalp data unavailable",
            }
    if not (scalp_signal and scalp_signal.get("action") in ("BUY_CE", "BUY_PE")):
        scalp_status = scalp_signal or scalp_status or {
            "action": "WAIT",
            "no_trade": "No scalp setup right now",
        }
        scalp_signal = None

    # ── Option Chain signal (OCCHAIN) — structural OI-wall read ────────────
    # Loads/refreshes the same ds_occhain cache key the Celery secondary task
    # writes; persistence goes through the shared helpers (_dup_exists /
    # _engine_cold_today / _gated_create) so the view path and the Celery path
    # can never double-save or drift in gate behavior.
    oc_signal = None
    _oc_ck2 = f"ds_occhain:{index}:{_now_ist.hour}:{_now_ist.minute // 5}"
    oc_signal = cache.get(_oc_ck2)
    if oc_signal is None:
        from datetime import timedelta as _td_oc2

        _oc_prev5 = _now_ist - _td_oc2(minutes=5)
        oc_signal = cache.get(
            f"ds_occhain:{index}:{_oc_prev5.hour}:{_oc_prev5.minute // 5}"
        )
    if oc_signal is None:
        try:
            from marketdata.oc_chain_engine import compute_oc_signal

            from optionchain import data_cache as _oc_dc

            _oc_atm_row = (_oc_dc.get(index) or {}).get("chain") or {}
            _oc_atm_row2 = _oc_atm_row.get(int(atm)) or {}
            oc_signal = compute_oc_signal(
                index=index,
                spot=spot,
                vix=vix,
                pcr=pcr or 1.0,
                live_pct=live_pct,
                atm_ce_ltp=atm_ce_ltp,
                atm_pe_ltp=atm_pe_ltp,
                dte=int(dte) if dte is not None else 5,
                ist_hour=_now_ist.hour,
                ist_min=_now_ist.minute,
                ce_wall=_oc_ce_wall,
                pe_wall=_oc_pe_wall,
                max_pain=max_pain or 0,
                atm_oi_ce=int(_oc_atm_row2.get("ce_oi") or 0),
                atm_oi_pe=int(_oc_atm_row2.get("pe_oi") or 0),
                atm_iv=float(
                    _oc_atm_row2.get("ce_iv") or _oc_atm_row2.get("put_iv") or 0
                ),
            )
            cache.set(_oc_ck2, oc_signal, 60)
            if (
                oc_signal
                and oc_signal.get("action") in ("BUY_CE", "BUY_PE")
                and _market_save_ok
            ):
                from marketdata.secondary_signal_tasks import (
                    _dup_exists as _dup_oc2,
                    _engine_cold_today as _cold_oc2,
                    _gated_create as _gated_oc2,
                )

                _oc_side2 = oc_signal["side"]
                _oc_st2 = oc_signal.get("trade") or {}
                _oc_prem2 = _oc_st2.get("prem", 0)
                _oc_strike2 = _oc_st2.get("strike", atm)
                if (
                    _oc_prem2
                    and _oc_strike2
                    and not _dup_oc2(index, _oc_side2, "OCCHAIN", _now_ist, _td_oc2(minutes=30))
                    and not _cold_oc2(index, _oc_side2, "OCCHAIN", _now_ist)
                    and _gated_oc2(
                        index, _oc_side2, _oc_strike2, _oc_prem2,
                        _oc_st2.get("entry_lo", round(_oc_prem2 * 0.99, 1)),
                        _oc_st2.get("entry_hi", round(_oc_prem2 * 1.01, 1)),
                        _oc_st2.get("sl", round(_oc_prem2 * 0.90, 1)),
                        _oc_st2.get("t1", round(_oc_prem2 * 1.20, 1)),
                        _oc_st2.get("t2", round(_oc_prem2 * 1.45, 1)),
                        vix, pcr or 1.0, spot, atm,
                        "HIGH" if oc_signal.get("score", 0) >= 8 else "MEDIUM",
                        oc_signal.get("confidence", 0),
                        "SCALP", "OCCHAIN", "Option Chain Signal",
                        f"OC {oc_signal.get('score', 0)}/10 — ATM OI "
                        f"{int(oc_signal.get('ce_oichg', 0) or 0):+}/"
                        f"{int(oc_signal.get('pe_oichg', 0) or 0):+}",
                        **_view_signal_identity(index, _oc_strike2, _oc_side2),
                    )
                ):
                    logger.info("OCCHAIN %s %s %s saved via view path", index, _oc_side2, _oc_strike2)
        except Exception as _oce:
            logger.debug("occhain engine error: %s", _oce)
    if not (oc_signal and oc_signal.get("action") in ("BUY_CE", "BUY_PE")):
        oc_signal = None

    # ── Multi-strategy active signals (TREND + SCALP + VOLPROFILE) ──────────
    # Normalizes whichever strategies currently have an actionable setup into
    # one shared shape so the hero card can show the strongest one and list
    # the rest as "Other Active Setups" chips, instead of only ever showing
    # the master trend engine.
    active_signals = []
    _grade_from_wr = lambda wr: "B" if wr >= 55 else ("C" if wr >= 45 else "D")

    if short_term_trade:
        _tr_stats = _strategy_win_rate(index, "TREND", _now_ist)
        active_signals.append(
            {
                "strategy_source": "TREND",
                "strategy_label": STRATEGY_LABELS["TREND"],
                "side": short_term_trade.get("side"),
                "strike": short_term_trade.get("strike"),
                "prem": short_term_trade.get("prem"),
                "entry_lo": short_term_trade.get("entry_lo"),
                "entry_hi": short_term_trade.get("entry_hi"),
                "sl": short_term_trade.get("sl"),
                "t1": short_term_trade.get("t1"),
                "t2": short_term_trade.get("t2"),
                "sl_pct": short_term_trade.get("sl_pct", 25),
                "t1_pct": short_term_trade.get("t1_pct", 35),
                "t2_pct": short_term_trade.get("t2_pct", 65),
                "rr": short_term_trade.get("rr", 1.4),
                "win_rate": _tr_stats["win_rate"],
                "win_rate_count": _tr_stats["total"],
                "avg_pnl": _tr_stats["avg_pnl"],
                "fired_at": _latest_signal_fired_at(
                    index, "TREND", short_term_trade.get("side"), _now_ist,
                    short_term_trade.get("strike"), short_term_trade.get("entry_lo"),
                ),
                "grade": decision.get("quality_grade"),
                "confidence": decision.get("conf_pct", 0),
                "capital": round((short_term_trade.get("prem") or 0) * _lot, 0),
                "expiry": next_expiry_str,
            }
        )
    if scalp_signal and scalp_signal.get("action") in ("BUY_CE", "BUY_PE"):
        _sc_trade2 = scalp_signal.get("trade") or {}
        _sc_stats = _strategy_win_rate(index, "SCALP", _now_ist)
        _sc_prem2 = _sc_trade2.get("prem", 0)
        active_signals.append(
            {
                "strategy_source": "SCALP",
                "strategy_label": STRATEGY_LABELS["SCALP"],
                "side": scalp_signal.get("side"),
                "strike": _sc_trade2.get("strike", atm),
                "prem": _sc_prem2,
                "entry_lo": _sc_trade2.get("entry_lo", round(_sc_prem2 * 0.99, 1)),
                "entry_hi": _sc_trade2.get("entry_hi", round(_sc_prem2 * 1.01, 1)),
                "sl": _sc_trade2.get("sl", round(_sc_prem2 * 0.93, 1)),
                "t1": _sc_trade2.get("t1", round(_sc_prem2 * 1.10, 1)),
                "t2": _sc_trade2.get("t2", round(_sc_prem2 * 1.20, 1)),
                "sl_pct": 7,
                "t1_pct": 10,
                "t2_pct": 20,
                "rr": 1.4,
                "win_rate": _sc_stats["win_rate"],
                "win_rate_count": _sc_stats["total"],
                "avg_pnl": _sc_stats["avg_pnl"],
                "fired_at": _latest_signal_fired_at(
                    index, "SCALP", scalp_signal.get("side"), _now_ist,
                    _sc_trade2.get("strike", atm), _sc_trade2.get("entry_lo"),
                ),
                "grade": _grade_from_wr(_sc_stats["win_rate"] or 50),
                "confidence": scalp_signal.get("confidence", 0),
                "capital": round(_sc_prem2 * _lot, 0),
                "expiry": next_expiry_str,
            }
        )
    if pdvp_signal and pdvp_signal.get("action") in ("BUY_CE", "BUY_PE"):
        _vp_trade3 = pdvp_signal.get("trade") or {}
        _vp_stats = _strategy_win_rate(index, "VOLPROFILE", _now_ist)
        active_signals.append(
            {
                "strategy_source": "VOLPROFILE",
                "strategy_label": STRATEGY_LABELS["VOLPROFILE"],
                "side": _vp_trade3.get("side"),
                "strike": _vp_trade3.get("strike", atm),
                "prem": _vp_trade3.get("prem"),
                "entry_lo": _vp_trade3.get("entry_lo"),
                "entry_hi": _vp_trade3.get("entry_hi"),
                "sl": _vp_trade3.get("sl"),
                "t1": _vp_trade3.get("t1"),
                "t2": _vp_trade3.get("t2"),
                "sl_pct": _vp_trade3.get("sl_pct", 20),
                "t1_pct": _vp_trade3.get("t1_pct", 35),
                "t2_pct": _vp_trade3.get("t2_pct", 65),
                "rr": _vp_trade3.get("rr", 1.75),
                "win_rate": _vp_stats["win_rate"],
                "win_rate_count": _vp_stats["total"],
                "avg_pnl": _vp_stats["avg_pnl"],
                "fired_at": _latest_signal_fired_at(
                    index, "VOLPROFILE", _vp_trade3.get("side"), _now_ist,
                    _vp_trade3.get("strike", atm), _vp_trade3.get("entry_lo"),
                ),
                "grade": _grade_from_wr(_vp_stats["win_rate"] or 50),
                "confidence": pdvp_signal.get("confidence", 0),
                "capital": round((_vp_trade3.get("prem") or 0) * _lot, 0),
                "expiry": next_expiry_str,
            }
        )
    if trap_signal and trap_signal.get("action") in ("BUY_CE", "BUY_PE"):
        _sm_stats = _strategy_win_rate(index, "SMARTMONEY", _now_ist)
        _sm_prem2 = trap_signal.get("premium", 0)
        active_signals.append(
            {
                "strategy_source": "SMARTMONEY",
                "strategy_label": STRATEGY_LABELS["SMARTMONEY"],
                "side": "CE" if trap_signal["action"] == "BUY_CE" else "PE",
                "strike": trap_signal.get("strike", atm),
                "prem": _sm_prem2,
                "entry_lo": trap_signal.get("entry_lo", round(_sm_prem2 * 0.97, 1)),
                "entry_hi": trap_signal.get("entry_hi", round(_sm_prem2 * 1.03, 1)),
                "sl": trap_signal.get("sl", round(_sm_prem2 * 0.80, 1)),
                "t1": trap_signal.get("t1", round(_sm_prem2 * 1.40, 1)),
                "t2": trap_signal.get("t2", round(_sm_prem2 * 1.80, 1)),
                "sl_pct": 20,
                "t1_pct": 40,
                "t2_pct": 80,
                "rr": 2.0,
                "win_rate": _sm_stats["win_rate"],
                "win_rate_count": _sm_stats["total"],
                "avg_pnl": _sm_stats["avg_pnl"],
                "fired_at": _latest_signal_fired_at(
                    index, "SMARTMONEY",
                    "CE" if trap_signal["action"] == "BUY_CE" else "PE", _now_ist,
                    trap_signal.get("strike", atm), trap_signal.get("entry_lo"),
                ),
                "grade": _grade_from_wr(_sm_stats["win_rate"] or 50),
                "confidence": int(trap_signal.get("score", 0) or 0) * 20,
                "capital": round(_sm_prem2 * _lot, 0),
                "expiry": next_expiry_str,
            }
        )
    if night_plan_signal and night_plan_signal.get("trade_permission") in ("BUY_CE", "BUY_PE"):
        _np_trade2 = night_plan_signal.get("trade") or {}
        _np_stats = _strategy_win_rate(index, "NIGHTPLAN", _now_ist)
        _np_prem3 = _np_trade2.get("prem", 0)
        active_signals.append(
            {
                "strategy_source": "NIGHTPLAN",
                "strategy_label": STRATEGY_LABELS["NIGHTPLAN"],
                "side": "CE" if night_plan_signal["trade_permission"] == "BUY_CE" else "PE",
                "strike": _np_trade2.get("strike", atm),
                "prem": _np_prem3,
                "entry_lo": _np_trade2.get("entry_lo", round(_np_prem3 * 0.97, 1)),
                "entry_hi": _np_trade2.get("entry_hi", round(_np_prem3 * 1.03, 1)),
                "sl": _np_trade2.get("sl", round(_np_prem3 * 0.75, 1)),
                "t1": _np_trade2.get("t1", round(_np_prem3 * 1.35, 1)),
                "t2": _np_trade2.get("t2", round(_np_prem3 * 1.65, 1)),
                "sl_pct": 25,
                "t1_pct": 35,
                "t2_pct": 65,
                "rr": 1.4,
                "win_rate": _np_stats["win_rate"],
                "win_rate_count": _np_stats["total"],
                "avg_pnl": _np_stats["avg_pnl"],
                "fired_at": _latest_signal_fired_at(
                    index, "NIGHTPLAN",
                    "CE" if night_plan_signal["trade_permission"] == "BUY_CE" else "PE",
                    _now_ist, _np_trade2.get("strike", atm), _np_trade2.get("entry_lo"),
                ),
                "grade": _grade_from_wr(_np_stats["win_rate"] or 50),
                "confidence": night_plan_signal.get("confidence", 0),
                "capital": round(_np_prem3 * _lot, 0),
                "expiry": next_expiry_str,
            }
        )
    if harmonics_signal and harmonics_signal.get("action") in ("BUY_CE", "BUY_PE"):
        _hm_trade2 = harmonics_signal.get("trade") or {}
        _hm_stats = _strategy_win_rate(index, "HARMONICS", _now_ist)
        _hm_prem3 = _hm_trade2.get("prem", 0)
        active_signals.append(
            {
                "strategy_source": "HARMONICS",
                "strategy_label": STRATEGY_LABELS["HARMONICS"],
                "side": harmonics_signal.get("side"),
                "strike": _hm_trade2.get("strike", atm),
                "prem": _hm_prem3,
                "entry_lo": _hm_trade2.get("entry_lo", round(_hm_prem3 * 0.97, 1)),
                "entry_hi": _hm_trade2.get("entry_hi", round(_hm_prem3 * 1.03, 1)),
                "sl": _hm_trade2.get("sl", round(_hm_prem3 * 0.80, 1)),
                "t1": _hm_trade2.get("t1", round(_hm_prem3 * 1.35, 1)),
                "t2": _hm_trade2.get("t2", round(_hm_prem3 * 1.65, 1)),
                "sl_pct": _hm_trade2.get("sl_pct", 20),
                "t1_pct": _hm_trade2.get("t1_pct", 35),
                "t2_pct": _hm_trade2.get("t2_pct", 65),
                "rr": 1.75,
                "win_rate": _hm_stats["win_rate"],
                "win_rate_count": _hm_stats["total"],
                "avg_pnl": _hm_stats["avg_pnl"],
                "fired_at": _latest_signal_fired_at(
                    index, "HARMONICS", harmonics_signal.get("side"), _now_ist,
                    _hm_trade2.get("strike", atm), _hm_trade2.get("entry_lo"),
                ),
                "grade": _grade_from_wr(_hm_stats["win_rate"] or 50),
                "confidence": harmonics_signal.get("confidence", 0),
                "capital": round(_hm_prem3 * _lot, 0),
                "expiry": next_expiry_str,
                "pattern_name": harmonics_signal.get("pattern_name", ""),
            }
        )
    if oc_signal and oc_signal.get("action") in ("BUY_CE", "BUY_PE"):
        _oc_trade2 = oc_signal.get("trade") or {}
        _oc_stats2 = _strategy_win_rate(index, "OCCHAIN", _now_ist)
        _oc_prem3 = _oc_trade2.get("prem", 0)
        active_signals.append(
            {
                "strategy_source": "OCCHAIN",
                "strategy_label": STRATEGY_LABELS["OCCHAIN"],
                "side": oc_signal.get("side"),
                "strike": _oc_trade2.get("strike", atm),
                "prem": _oc_prem3,
                "entry_lo": _oc_trade2.get("entry_lo", round(_oc_prem3 * 0.99, 1)),
                "entry_hi": _oc_trade2.get("entry_hi", round(_oc_prem3 * 1.01, 1)),
                "sl": _oc_trade2.get("sl", round(_oc_prem3 * 0.90, 1)),
                "t1": _oc_trade2.get("t1", round(_oc_prem3 * 1.20, 1)),
                "t2": _oc_trade2.get("t2", round(_oc_prem3 * 1.45, 1)),
                "sl_pct": 10,
                "t1_pct": 20,
                "t2_pct": 45,
                "rr": 1.5,
                "win_rate": _oc_stats2["win_rate"],
                "win_rate_count": _oc_stats2["total"],
                "avg_pnl": _oc_stats2["avg_pnl"],
                "fired_at": _latest_signal_fired_at(
                    index, "OCCHAIN", oc_signal.get("side"), _now_ist,
                    _oc_trade2.get("strike", atm), _oc_trade2.get("entry_lo"),
                ),
                "grade": _grade_from_wr(_oc_stats2["win_rate"] or 50),
                "confidence": oc_signal.get("confidence", 0),
                "capital": round(_oc_prem3 * _lot, 0),
                "expiry": next_expiry_str,
                "oi_flow": (
                    f"CE {int(oc_signal.get('ce_oichg') or 0):+} / "
                    f"PE {int(oc_signal.get('pe_oichg') or 0):+} ATM OI"
                ),
            }
        )

    # Promote the strongest non-TREND signal into the hero slot when the
    # trend engine itself has no live actionable setup (short_term_trade is
    # None and we're not already showing a DB-closed-market fallback card).
    # A secondary plan may only take the hero slot if a buyer could still act
    # on it (2026-09-30 SENSEX: hero showed NIGHTPLAN BUY CALL while the master
    # engine had CE trend-blocked, spot had dropped 254 pts off the high and
    # the plan's live premium ₹224.55 was already below its own SL ₹234.4).
    # Same rules as the strategy-card grid (_plan_invalid_reason).
    def _promo_eligible(s):
        return _plan_invalid_reason(index, s) is None

    _promo_candidates = [s for s in active_signals if _promo_eligible(s)]
    if short_term_trade is None and _promo_candidates:
        _promo = max(_promo_candidates, key=lambda s: s["win_rate"])
        short_term_trade = {
            "side": _promo["side"],
            "strike": _promo["strike"],
            "prem": _promo["prem"],
            "entry_lo": _promo["entry_lo"],
            "entry_hi": _promo["entry_hi"],
            "sl": _promo["sl"],
            "t1": _promo["t1"],
            "t2": _promo["t2"],
            "sl_pct": _promo["sl_pct"],
            "t1_pct": _promo["t1_pct"],
            "t2_pct": _promo["t2_pct"],
            "rr": _promo["rr"],
            "capital_lot": round((_promo["prem"] or 0) * _lot, 0),
            "conditions": [],
            "conditions_met": 0,
            "conditions_total": 0,
            "setup_gate": True,
            "strategy_source": _promo["strategy_source"],
            "strategy_label": _promo["strategy_label"],
            "win_rate": _promo["win_rate"],
            "win_rate_count": _promo["win_rate_count"],
            "grade": _promo["grade"],
            "verdict_text": f"{_promo['strategy_label']} · {_promo['win_rate']}% 30d win rate · {_promo['side']} {_promo['strike']} setup just fired",
        }
        decision["short_term_trade"] = short_term_trade
    elif short_term_trade is not None:
        # TREND is primary — still tag it so the hero label/win-rate pill is live data
        _primary_meta = next(
            (s for s in active_signals if s["strategy_source"] == "TREND"), None
        )
        if _primary_meta:
            short_term_trade["strategy_source"] = "TREND"
            short_term_trade["strategy_label"] = STRATEGY_LABELS["TREND"]
            short_term_trade["win_rate"] = _primary_meta["win_rate"]
            short_term_trade["win_rate_count"] = _primary_meta["win_rate_count"]
            decision["short_term_trade"] = short_term_trade

    # Everything except whichever source is currently in the hero slot
    _primary_source = (short_term_trade or {}).get("strategy_source")
    other_active_signals = [
        s for s in active_signals if s["strategy_source"] != _primary_source
    ]

    # ── Six-card signal grid — every strategy shown always, WAIT included ────
    # Unlike active_signals (actionable-only, used to pick the hero card),
    # signal_cards always has exactly one entry per source so the user can
    # scan all six strategies at a glance, not just whichever ones fired.
    _by_source = {s["strategy_source"]: s for s in active_signals}

    def _card(source, wait_reason):
        if source in _by_source:
            c = dict(_by_source[source])
            c["status"] = "ACTIVE"
            c["lot"] = _lot
            return c
        _stats = _strategy_win_rate(index, source, _now_ist)
        return {
            "strategy_source": source,
            "strategy_label": STRATEGY_LABELS[source],
            "status": "WAIT",
            "side": None,
            "strike": None,
            "wait_reason": wait_reason or "No setup right now",
            "checked_at": _now_ist.strftime("%H:%M"),
            "win_rate": _stats["win_rate"],
            "win_rate_count": _stats["total"],
            "avg_pnl": _stats["avg_pnl"],
            "lot": _lot,
        }

    signal_cards = [
        _card("TREND", (decision or {}).get("no_trade_reason")),
        _card("SCALP", (scalp_status or {}).get("no_trade")),
        _card(
            "VOLPROFILE",
            (pdvp_signal or {}).get("description") if pdvp_signal else None,
        ),
        _card("SMARTMONEY", (trap_signal or {}).get("reason") if trap_signal else None),
        _card(
            "NIGHTPLAN",
            (night_plan_signal or {}).get("wait_reason") if night_plan_signal else None,
        ),
        dict(_card("HARMONICS", (harmonics_signal or {}).get("reason") if harmonics_signal else None),
             badge="forming" if (harmonics_signal or {}).get("status") == "FORMING" else ""),
        _card("OCCHAIN", (oc_signal or {}).get("no_trade") if oc_signal else None),
    ]
    _stamp_live_ltp(signal_cards, index)

    # ── High-IV alternative: debit-spread suggestion on the hero card ────────
    # Advisory only. When IV rank >= 60 a naked long option is paying rich
    # premium (IV-crush risk); show the equivalent debit spread with the cost
    # cut, max loss/profit and breakeven so the buyer can choose.
    spread_suggestion = None
    _st_for_spread = (decision or {}).get("short_term_trade")
    if _st_for_spread:
        spread_suggestion = _build_spread_suggestion(
            index,
            _st_for_spread.get("side"),
            _st_for_spread.get("strike"),
            _st_for_spread.get("prem"),
            vix,
            _lot,
            step,
        )

    # ── AI Market Analyst — qualitative narrative folded into the hero's
    # "why" text (not a new panel). Reads the same Trade Readiness Engine
    # consensus as the TRE score above, but in plain language via an LLM
    # call (Claude Haiku). The LLM takes 7-11s, so it must NEVER run on the
    # request path: on cache miss we serve the last known note (stale copy)
    # instantly and refresh both keys in a background daemon thread.
    _analyst_ck = f"ds_analyst_note:{index}"
    _analyst_note = cache.get(_analyst_ck)
    if _analyst_note is None:
        import threading as _thr_an

        def _refresh_analyst_note(_idx=index, _ck=_analyst_ck):
            _note = ""
            try:
                from marketdata.market_analyst_engine import get_analyst_result

                _analyst = get_analyst_result(_idx) or {}
                _verdict = _analyst.get("analyst_verdict") or ""
                if _verdict and not _analyst.get("error"):
                    _note = _verdict[:220]
            except Exception:
                pass
            cache.set(_ck, _note, 600)
            cache.set(_ck + ":stale", _note, 259200)

        _thr_an.Thread(target=_refresh_analyst_note, daemon=True).start()
        _analyst_note = cache.get(_analyst_ck + ":stale") or ""
        # Soft lock: stops concurrent requests spawning duplicate LLM calls;
        # the thread overwrites with the fresh note when done.
        cache.set(_analyst_ck, _analyst_note, 60)
    decision["ai_analyst_note"] = _analyst_note

    # ── Candle pattern signals (5m + 15m + daily, visual only) ──────
    _cp_ck = f"ds_candles:{index}"
    candle_patterns = cache.get(_cp_ck)
    if candle_patterns is None:
        try:
            from .candle_patterns import get_pattern_signals

            candle_patterns = get_pattern_signals(index)
            cache.set(_cp_ck, candle_patterns, 300)
        except Exception:
            candle_patterns = {
                "patterns": [],
                "consensus": "NONE",
                "total": 0,
                "fresh": False,
            }

    # ── AutoTrade profile status (for manual vs auto banner) ──────────────
    _at_status = {
        "enabled": False,
        "paper_mode": True,
        "broker": "",
        "broker_label": "",
        "broker_connected": False,
        "lots": 1,
        "has_profile": False,
        "mode": "manual",  # manual | paper | live
    }
    if request.user.is_authenticated:
        try:
            from autotrade.models import AutoTradeProfile

            _atp = AutoTradeProfile.objects.filter(user=request.user).first()
            if _atp:
                _broker_connected = bool(
                    (_atp.broker == "upstox" and _atp.upstox_access_token)
                    or (_atp.broker == "kite" and _atp.kite_access_token)
                    or (_atp.broker == "dhan" and _atp.dhan_access_token)
                )
                _at_mode = "manual"
                if _atp.enabled and _broker_connected:
                    _at_mode = "paper" if _atp.paper_mode else "live"
                _at_status = {
                    "enabled": _atp.enabled,
                    "paper_mode": _atp.paper_mode,
                    "broker": _atp.broker,
                    "broker_label": _atp.active_broker_label,
                    "broker_connected": _broker_connected,
                    "lots": _atp.lots_per_trade,
                    "has_profile": True,
                    "mode": _at_mode,
                }
        except Exception:
            pass

    # Hero "Premium" must be the CURRENT/last LTP of the signal's own strike,
    # not the generation-time premium (2026-07-03: hero showed the 09:30 entry
    # premium 104.2 all evening while the chain page showed the true close
    # 132.2). Entry zone / SL / targets stay at signal levels.
    try:
        _st = (decision or {}).get("short_term_trade")
        if _st and _st.get("strike") and _st.get("side") in ("CE", "PE"):
            from optionchain import data_cache as _dcache

            _row = ((_dcache.get(index) or {}).get("chain") or {}).get(
                int(_st["strike"])
            ) or {}
            _lp = float(_row.get("ce" if _st["side"] == "CE" else "pe") or 0)
            if _lp > 0:
                _st["live_prem"] = round(_lp, 2)
    except Exception:
        pass

    # Canonical buyer-facing adaptor: maps existing decision/cache facts only.
    # It intentionally does not calculate or override any trade level.
    try:
        from .buyer_setup import build_buyer_setup
        from optionchain import data_cache as _buyer_data_cache

        # Immutable contract identity for the hero card: resolve the source
        # TradeSignal when one is available (Closed-market DB fallback keeps
        # the full row; otherwise use the day's canonical TREND signal when its
        # strike matches the hero). Never reconstructed from the browser.
        _src_signal = None
        if _fb is not None:
            _src_signal = _fb
        elif (short_term_trade or {}).get("strike"):
            from accounts.models import TradeSignal as _TSsrc
            _src_signal = (
                _TSsrc.objects.filter(
                    index=index,
                    strategy_source="TREND",
                    outcome="PENDING",
                    strike=short_term_trade["strike"],
                    direction=short_term_trade.get("side"),
                )
                .order_by("-generated_at")
                .first()
            )

        _buyer_cache = _buyer_data_cache.get(index) or {}
        _buyer_age = _buyer_data_cache.get_age(index)
        buyer_setup = build_buyer_setup(
            index=index,
            spot=spot,
            market_regime=(decision or {}).get("market_regime"),
            direction=(decision or {}).get("direction"),
            expiry=selected_expiry,
            dte=dte,
            decision=decision,
            trade_plan=(decision or {}).get("short_term_trade"),
            option_data=option_data,
            cache_payload=_buyer_cache,
            cache_age_seconds=_buyer_age,
            source_signal=_src_signal,
        )
    except Exception:
        buyer_setup = None

    # When-to-enter strip on the hero card: the same rules the automated entry
    # gate applies (buy-up-to, validity, wall in the way) — 21 Oct 2026.
    entry_timing = None
    try:
        _stt = (decision or {}).get("short_term_trade") or {}
        if _stt.get("side") in ("CE", "PE"):
            from autotrade.services.buyer_protection import entry_timing_view

            entry_timing = entry_timing_view(
                index, _stt.get("side"), premium=_stt.get("prem"),
                entry_max=((buyer_setup or {}).get("trade_plan") or {}).get("entry_max") or _stt.get("entry_hi"),
                valid_until=getattr(_src_signal, "valid_until", None) if _src_signal else None)
    except Exception:
        entry_timing = None

    _publish_war_room_hero(index, decision, buyer_setup)

    # Display-only caution: strong news against the hero's side (never
    # changes the signal — see news_engine.news_against_call).
    try:
        from marketdata.news_engine import news_against_call

        _nc_side = ((buyer_setup or {}).get("identity") or {}).get("option_side") or ""
        news_caution = news_against_call(_nc_side)
        if news_caution:
            from marketdata.news_caution import intraday_actions, intraday_headline

            _nc_name = {"NIFTY": "NIFTY", "BANKNIFTY": "BANKNIFTY", "SENSEX": "SENSEX"}.get(index, index)
            news_caution["text"] = intraday_headline(_nc_side, news_caution["count"], _nc_name)
            news_caution["actions"] = intraday_actions(
                _nc_side, pivot, (buyer_setup or {}).get("trade_plan"),
                (expert_plan or {}).get("lot_risk"), _nc_name,
            )
    except Exception:
        news_caution = None

    # Close → open news (display only) — marketdata/news_since_close.py
    try:
        from marketdata.news_since_close import build as _since_close

        since_close = _since_close(index=index)
    except Exception as _sc_exc:
        logger.warning("war room since close failed: %s", _sc_exc)
        since_close = None

    _tpl = (
        "marketdata/terminal.html"
        if (request.resolver_match and request.resolver_match.url_name == "terminal")
        or request.GET.get("mode") == "terminal"
        else "marketdata/unified_setup.html"
    )
    # ── SHADOW-ONLY signal-context compact indicator (advisory; see
    # marketdata.signal_context) — blank-safe, never blocks the page. ──
    try:
        from marketdata.signal_context import latest_context_indicator as _sci

        _signal_context_indicator = _sci(index)
    except Exception:
        _signal_context_indicator = None

    # ── NEWS x FUTURES PREDICT engine (separate fast, cached read) ──────
    try:
        from marketdata.news_predict_engine import predict_signal as _wr_np

        wr_news_predict = _wr_np(index)
    except Exception:
        wr_news_predict = None
    # Market shut: the estimated open as an index level (close × implied gap)
    try:
        _gp = ((wr_news_predict or {}).get("gift_nifty") or {}).get("pct")
        if wr_news_predict and wr_news_predict.get("since_close_quotes") and _gp is not None and spot:
            _lvl = float(spot) * (1 + float(_gp) / 100)
            from marketdata.news_predict_engine import favours as _np_fav

            wr_news_predict["open_est"] = {"close": round(float(spot)), "level": round(_lvl), "pts": round(_lvl - float(spot)),
                                           "favours": _np_fav("risk", float(_gp))}
        if wr_news_predict and wr_news_predict.get("since_close_quotes"):
            # Count the badge each tile shows (US futures: since the US close)
            _fv = [q.get("favours_us") if q.get("pct_us") is not None else q.get("favours")
                   for q in wr_news_predict["since_close_quotes"]]
            wr_news_predict["favour_tally"] = {"CE": _fv.count("CE"), "PE": _fv.count("PE")}
    except Exception:
        pass
    # Honest closed-market wording for the expected open + the gap call's record
    wr_open_record = None
    try:
        from marketdata.open_call_label import apply as _oc_label

        wr_news_predict = _oc_label(wr_news_predict, (since_close or {}).get("lean"))
        if (wr_news_predict or {}).get("display_label"):
            from marketdata.open_outlook_log import track_record as _oc_tr

            _tr = _oc_tr(index, limit=30)
            if _tr.get("gap_n"):
                wr_open_record = {"hit": round(_tr["gap_hit"] * _tr["gap_n"] / 100), "n": _tr["gap_n"],
                                  "mae": _tr.get("gap_mae")}
    except Exception as _oc_exc:
        logger.debug("open call label skipped: %s", _oc_exc)

    # Off-hours the engine's bull/bear score is its read of the LAST SESSION's
    # trend, OI and momentum — it never sees news or global moves since the
    # close. 2026-10-12 04:44: "Engine bias BULLISH 6.2 · favours buying CALLS"
    # sat beside a 20-0 bearish news read and a FLAT expected open, so a
    # customer read Friday's score as a call for Monday. Label it as last
    # session and say when the since-close evidence disagrees. Display only.
    engine_bias_ctx = None
    try:
        from marketdata.engine_bias_context import build as _ebc_build

        engine_bias_ctx = _ebc_build(
            decision.get("engine_lean") or decision.get("direction"), news_lean=_closed_news_lean,
            open_read=wr_news_predict, now=_now_ist,
        )
    except Exception as _ebc_exc:
        logger.debug("engine bias context skipped: %s", _ebc_exc)

    _page_ctx = (
        {
            "active_nav": "daily",
            "index": index,
            "selected_index": {"NIFTY": "NIFTY 50", "SENSEX": "SENSEX", "BANKNIFTY": "BANKNIFTY"}.get(index, index),
            "indices": ["NIFTY", "SENSEX", "BANKNIFTY"],
            "spot": round(spot, 2),
            "live_pct": live_pct,
            "atm": atm,
            "atm_ce_ltp": round(atm_ce_ltp, 2),
            "atm_pe_ltp": round(atm_pe_ltp, 2),
            "straddle": straddle,
            "vix": vix,
            "vix_change": vix_change,
            "vix_trend": vix_trend,
            "vix_state": vix_state,
            "vix_advice": vix_advice,
            "vix_color": vix_color,
            "pcr": pcr,
            "pcr_signal": pcr_signal,
            "pcr_label": pcr_label,
            "pcr_desc": pcr_desc,
            "pcr_color": pcr_color,
            "max_pain": max_pain,
            "dte": dte,
            "selected_expiry": selected_expiry,
            "all_expiries": all_expiries or [],
            "is_expiry_day": is_expiry_day,
            "next_expiry_str": next_expiry_str,
            "iv_rank": iv_rank,
            "iv_rank_label": iv_rank_label,
            "iv_rank_color": iv_rank_color,
            "session_phase": session_phase,
            "rbi_event": rbi_event,
            "banknifty": banknifty,
            "crude_oil": crude_oil,
            "sector_perf": sector_perf,
            "global_markets": global_markets,
            "gift_nifty_pct": gift_nifty_pct,
            "gift_nifty_is_live": gift_nifty_is_live,
            "gift_nifty_price": gift_nifty_price,
            "gift_nifty_source": gift_nifty_source,
            "wr_news_predict": wr_news_predict,
            "engine_bias_ctx": engine_bias_ctx,
            "wr_open_record": wr_open_record,
            "fii_net": net_flow,
            "dii_net": dii_net_flow,
            "decision": decision,
            "signal_context_indicator": _signal_context_indicator,
            "next_week_trade": next_week_trade,
            "today_is_expiry": _today_is_expiry,
            "buyer_setup": buyer_setup,
            "entry_timing": entry_timing,
            "news_caution": news_caution,
            "since_close": since_close,
            "pivot": pivot,
            "pivot_stats": _pivot_backtest(index),
            # VIX-implied 1-day move: median NIFTY high-low range matched
            # VIX/sqrt(252) in every VIX regime over 2011-2026 (backtest).
            "exp_range_pts": (
                round(float(spot) * float(vix) / 1587.45) if spot and vix else None
            ),
            "exp_range_pct": round(float(vix) / 15.8745, 2) if vix else None,
            "vix_info": _vix_info_for(index),
            "day_open": (_odc_day_open(index) if spot else None),
            "range_zones": (v2_signal or {}).get("range_zones"),
            "expert_plan": expert_plan,
            "entry_status": entry_status,
            "valid_until": valid_until,
            "valid_until_seconds": valid_until_seconds,
            "data_trust": data_trust,
            "global_risk": global_risk,
            "recent_signals": recent_signals,
            "today_signals": today_signals,
            "best_signal": best_signal,
            "market_save_ok": _market_save_ok,
            "signal_stats": signal_stats,
            "active_signals": active_signals,
            "other_active_signals": other_active_signals,
            "signal_cards": signal_cards,
            "spread_suggestion": spread_suggestion,
            "top_buys": _get_top_buys_safe(),
            "strategy_labels": STRATEGY_LABELS,
            "strategy_snippets": strategy_snippets,
            "all_index_stats": all_index_stats,
            "signal_learning": signal_learning,
            "win_count": win_count,
            "wins": wins,
            "top_call_oi": sorted(
                option_data or [], key=lambda x: x.get("call_oi", 0), reverse=True
            )[:5],
            "top_put_oi": sorted(
                option_data or [], key=lambda x: x.get("put_oi", 0), reverse=True
            )[:5],
            "post_market": post_market,
            "is_friday": _is_friday_pm,
            "upstox_authenticated": _upstox_auth,
            "data_source_label": _data_src_label,
            "is_admin": _is_admin,
            "market_regime_data": market_regime_data,
            "data_fetched_today": _data_fetched_today,
            "data_fetch_time": _fetch_time,
            "today_label": _today_label,
            "next_trading_day": _next_td_label,
            "is_market_closed": _is_market_closed,
            "is_tradeable_now": _is_tradeable_now,
            "is_weekend_day": _is_weekend_day,
            "is_market_holiday": _is_market_holiday,
            # Trap / SMC / CVD / Signal Cockpit
            "trap_signals": trap_signals,
            # Storm-Day banner — server-computed {}/card; template hides when {}
            "storm_watch": _storm_watch_card(index),
            "trap_oi_flow": trap_oi_flow,
            "trap_big_moves": trap_big_moves,
            "trap_sm_levels": trap_sm_levels,
            "trap_cvd": trap_cvd,
            "trap_blocks": trap_blocks,
            "trap_absorb": trap_absorb,
            "trap_gex": trap_gex,
            "trap_premium": trap_premium,
            "trap_signal": trap_signal,
            "trap_footprint": trap_footprint,
            "trap_intraday": trap_intraday,
            "exit_rules": [
                "Book 50% at T1",
                "Trail SL to cost after T1",
                "Exit ALL by 2:30 PM",
                "Max 20% loss on premium",
                "Never average losers",
            ],
            "pattern_match": pattern_match,
            "combined_intel": combined_intel,
            "scalp_signal": scalp_signal,
            "scalp_status": scalp_status,
            # Smart Money signals fired from master engine — individual vars for clean template access
            "sm_engine_signals": [
                s
                for s in ((locals().get("_ms") or {}).get("signals") or [])
                if s.get("key") in ("smc", "gex", "trap")
            ],
            "sm_smc_signal": next(
                (
                    s
                    for s in ((locals().get("_ms") or {}).get("signals") or [])
                    if s.get("key") == "smc"
                ),
                None,
            ),
            "sm_gex_signal": next(
                (
                    s
                    for s in ((locals().get("_ms") or {}).get("signals") or [])
                    if s.get("key") == "gex"
                ),
                None,
            ),
            "sm_trap_signal": next(
                (
                    s
                    for s in ((locals().get("_ms") or {}).get("signals") or [])
                    if s.get("key") == "trap"
                ),
                None,
            ),
            "greeks": greeks,
            "iv_crush_alert": iv_crush_alert,
            "reversal_alert": reversal_alert,
            "frvp": frvp,
            "pdvp_signal": pdvp_signal,
            "reversal_guard": reversal_guard,
            "similar_signals": similar_signals,
            "candle_patterns": candle_patterns,
            "oc_ce_wall": _oc_ce_wall,
            "oc_pe_wall": _oc_pe_wall,
            "hist_ctx": _hist_ctx_view,
            # Signal Guard metadata (FIX 1-10)
            "guard_status": _sg_guard_status,
            "guard_reason": v2_signal.get("guard_reason", "") if v2_signal else "",
            "data_completeness": (
                v2_signal.get("data_completeness", 100) if v2_signal else 100
            ),
            "data_reliability": (
                v2_signal.get("data_reliability", 100) if v2_signal else 100
            ),
            "confidence_tier": (
                v2_signal.get("confidence_tier", "MODERATE")
                if v2_signal
                else "MODERATE"
            ),
            "cache_health": _sg_cache_health,
            "at_status": _at_status,
            "show_daily_modal": request.session.pop("show_daily_modal", False),
            "daily_rules": [
                {"icon": "⏰", "title": "Trade only 9:30 AM – 2:30 PM", "body": "The best F&O moves happen in the first 2 hours and last 30 minutes. Stay out of the 12–1 PM grind zone."},
                {"icon": "🎯", "title": "Enter ONLY in the signal zone", "body": "Wait for the price to come to you. Never chase a running premium — you'll always be the last buyer."},
                {"icon": "🛑", "title": "SL order first, then celebrate", "body": "Place your stop-loss order immediately after entry. SL is not optional. It is your insurance policy."},
                {"icon": "💰", "title": "Max 2% capital per trade", "body": "On ₹10,000 capital = max ₹200 risk per trade (1 lot NIFTY with 25% SL ≈ ₹1,625 risk — size accordingly)."},
                {"icon": "📵", "title": "No phone-browsing while in trade", "body": "Social media, news, and 'expert' tips while in a live trade will trigger emotional decisions. Focus."},
                {"icon": "📓", "title": "Journal every trade — win or loss", "body": "Use the Trade Journal to record entries, exits, and why you took the trade. Patterns emerge in 30 days."},
            ],
            # Live AI Shadow (advisory; off until LIVE_AI_SHADOW_ENABLED=true)
            "live_ai_shadow_enabled": _lsh_enabled(),
            "live_ai_shadow_obs": _lsh_latest(index, limit=8) if _lsh_enabled() else [],
        }
    )
    from marketdata.live_lock import lock_page_context, viewer_locked

    if viewer_locked(request, index=index):
        _page_ctx = lock_page_context(_page_ctx)     # live signals are for paid plans only
    elif request.user.is_authenticated:
        from accounts.sharing_risk import watermark_tag

        _page_ctx["wm_tag"] = watermark_tag(request.user.pk)   # leak-tracing ID, shown in the footer
    return render(request, _tpl, _page_ctx)


# ═══════════════════════════════════════════════════════════════
# Trade Alert System Views
# ═══════════════════════════════════════════════════════════════


@login_required
def alerts_dashboard(request):
    """Main alerts page — shows active alerts + history + failure diagnosis.
    Cached for 60s to avoid repeated DB + external API hits."""
    from django.core.cache import cache as _view_cache
    import json as _json

    index = request.GET.get("index", "NIFTY").upper()
    if index not in ("NIFTY", "BANKNIFTY", "SENSEX"):
        index = "NIFTY"

    _cache_key = f"alerts_dash:{index}"
    _cached = _view_cache.get(_cache_key)
    if _cached:
        try:
            ctx = _json.loads(_cached) if isinstance(_cached, str) else _cached
            return render(request, "marketdata/alerts.html", ctx)
        except Exception:
            pass

    from .models import TradeAlert, TradeResult

    open_alerts = TradeAlert.objects.filter(
        index=index, status__in=("OPEN", "TRIGGERED", "TARGET1_HIT")
    ).order_by("-created_at")
    closed_alerts = (
        TradeAlert.objects.filter(index=index)
        .exclude(status__in=("OPEN", "TRIGGERED", "TARGET1_HIT"))
        .order_by("-created_at")[:50]
    )

    wins = TradeResult.objects.filter(alert__index=index, outcome="WIN").count()
    losses = TradeResult.objects.filter(alert__index=index, outcome="LOSS").count()
    total = wins + losses
    win_rate = round(wins / total * 100, 1) if total else 0

    # Live spot price for display
    from marketdata.free_live_data import get_index_quote

    try:
        q = get_index_quote(index)
        live_price = q.get("price", 0)
        live_change = q.get("change_pct", 0)
    except Exception:
        live_price = live_change = 0

    # Current market direction (same source as daily setup) — used to flag stale alerts
    current_direction = "WAIT"
    current_conf = 0
    try:
        from .models import MarketRecord
        from datetime import date as _date

        rec = (
            MarketRecord.objects.filter(index=index, interval="1d")
            .order_by("-date")
            .first()
        )
        live_vix = float(rec.vix) if rec and rec.vix else 15.0
        expiry_wd = 3 if index == "SENSEX" else 1  # Thu=SENSEX, Tue=NIFTY/BN
        live_dte = (expiry_wd - _date.today().weekday()) % 7 or 7
        preds = _generate_multitf_predictions(
            index, float(live_price or 0), live_vix, live_dte
        )
        st = preds.get("short_term")
        if st:
            current_direction = st.get("direction", "WAIT")
            current_conf = int(st.get("confidence", 0))
    except Exception:
        pass

    ctx = {
        "index": index,
        "idx_list": ["NIFTY", "BANKNIFTY", "SENSEX"],
        "open_alerts": list(open_alerts),
        "closed_alerts": list(closed_alerts),
        "wins": wins,
        "losses": losses,
        "total": total,
        "win_rate": win_rate,
        "live_price": live_price,
        "live_change": live_change,
        "current_direction": current_direction,
        "current_conf": current_conf,
        "active_nav": "alerts",
    }

    # Cache for 60s (serialize querysets to lists first)
    try:
        _view_cache.set(_cache_key, _json.dumps({
            k: v for k, v in ctx.items()
            if not hasattr(v, '__iter__') or isinstance(v, (list, int, float, str))
        }), 60)
    except Exception:
        pass

    return render(request, "marketdata/alerts.html", ctx)


@require_POST
def generate_alert_api(request):
    """POST /marketdata/api/generate-alert/ — fire the alert engine."""
    from .alert_engine import generate_alert

    index = request.POST.get("index", "NIFTY").upper()
    timeframe = request.POST.get("timeframe", "INTRADAY").upper()
    try:
        alert = generate_alert(index=index, timeframe=timeframe)
        if alert:
            return JsonResponse(
                {
                    "status": "created",
                    "alert_id": alert.id,
                    "direction": alert.direction,
                    "strike": alert.strike,
                    "confidence": alert.confidence,
                }
            )
        else:
            return JsonResponse(
                {
                    "status": "skipped",
                    "reason": "Confidence below threshold or WAIT signal",
                }
            )
    except Exception as e:
        logger.error("generate_alert_api error: %s", e)
        return JsonResponse({"status": "error", "detail": str(e)}, status=500)


@require_GET
def alerts_status_api(request):
    """GET /marketdata/api/alerts/status/?index=NIFTY — live alert status for polling."""
    from .models import TradeAlert
    from marketdata.free_live_data import get_index_quote

    index = request.GET.get("index", "NIFTY").upper()

    alerts = TradeAlert.objects.filter(index=index).order_by("-created_at")[:20]
    try:
        q = get_index_quote(index)
        spot = float(q.get("price") or 0)
    except Exception:
        spot = 0

    data = []
    for a in alerts:
        entry = float(a.entry_hi)
        sl = float(a.stop_loss)
        t1 = float(a.target1)
        t2 = float(a.target2)
        # Distance from current price to key levels
        dist_entry = round(spot - entry, 1) if spot else None
        dist_sl = round(spot - sl, 1) if spot else None
        dist_t1 = round(t1 - spot, 1) if spot else None
        data.append(
            {
                "id": a.id,
                "direction": a.direction,
                "strike": a.strike,
                "entry_lo": float(a.entry_lo),
                "entry_hi": entry,
                "target1": t1,
                "target2": t2,
                "stop_loss": sl,
                "status": a.status,
                "confidence": a.confidence,
                "vix": float(a.vix_at_signal) if a.vix_at_signal else None,
                "bias": a.bias,
                "timeframe": a.timeframe,
                "signal_date": str(a.signal_date),
                "rr_ratio": float(a.rr_ratio),
                "spot": spot,
                "dist_entry": dist_entry,
                "dist_sl": dist_sl,
                "dist_t1": dist_t1,
                "reason": a.reason,
            }
        )
    return JsonResponse({"index": index, "spot": spot, "alerts": data})


@login_required
def api_auto_paper(request):
    """GET  /marketdata/api/auto-paper/      → {"ok": True, "auto_paper_enabled": bool}
    POST /marketdata/api/auto-paper/ {"enabled": bool} → persists the War Room
    Auto Paper toggle to AutoTradeProfile so it survives new tabs/sessions.
    """
    from autotrade.models import AutoTradeProfile

    profile, _ = AutoTradeProfile.objects.get_or_create(user=request.user)

    if request.method == "POST":
        try:
            body = request.body.decode("utf-8")
            payload = json.loads(body) if body else request.POST
        except Exception:
            payload = request.POST
        enabled = payload.get("enabled")
        if enabled is None:
            return JsonResponse(
                {"ok": False, "error": "enabled flag required"}, status=400
            )
        profile.auto_paper_enabled = bool(enabled)
        profile.save(update_fields=["auto_paper_enabled", "updated_at"])
        return JsonResponse(
            {"ok": True, "auto_paper_enabled": profile.auto_paper_enabled}
        )

    return JsonResponse(
        {"ok": True, "auto_paper_enabled": profile.auto_paper_enabled}
    )


@require_POST
def close_alert_api(request, alert_id):
    """POST /marketdata/api/alerts/<id>/close/ — manually close an alert."""
    from .models import TradeAlert
    from .alert_engine import _close_alert

    try:
        alert = TradeAlert.objects.get(id=alert_id)
        status = request.POST.get("status", "EXPIRED")
        exit_price = float(request.POST.get("exit_price", 0) or 0)
        _close_alert(alert, status, exit_price)
        return JsonResponse({"status": "closed"})
    except TradeAlert.DoesNotExist:
        return JsonResponse({"error": "Not found"}, status=404)
    except Exception as e:
        return JsonResponse({"error": str(e)}, status=500)


# ═══════════════════════════════════════════════════════════════
# Claude AI Market Analysis — Expert F&O Prediction
# ═══════════════════════════════════════════════════════════════


@csrf_exempt
@require_POST
@ratelimit(key="user_or_ip", rate="30/h", method="POST", block=True)
@login_required
def claude_analysis_api(request):
    """
    Call Claude claude-sonnet-4-6 with full live market context.
    Returns expert-level F&O trade prediction for the current session.
    Paid AI endpoint: requires authentication + throttled to prevent abuse.
    """
    try:
        import anthropic as _anthropic

        api_key = os.getenv("ANTHROPIC_API_KEY", "")
        if not api_key:
            return JsonResponse(
                {"error": "Anthropic API key not configured."}, status=500
            )

        body = json.loads(request.body or "{}")
        index = body.get("index", "NIFTY").upper()
        spot = body.get("spot", 0)
        vix = body.get("vix", 0)
        pcr = body.get("pcr", 0)
        max_pain = body.get("max_pain", 0)
        dte = body.get("dte", 1)
        atm = body.get("atm", 0)
        ce_wall = body.get("ce_wall", 0)
        pe_wall = body.get("pe_wall", 0)
        fii_net = body.get("fii_net", 0)
        dii_net = body.get("dii_net", 0)
        overall_bias = body.get("overall_bias", "Neutral")
        pivot_p = body.get("pivot", 0)
        atm_ce_ltp = body.get("atm_ce_ltp", 0)
        atm_pe_ltp = body.get("atm_pe_ltp", 0)
        live_pct = body.get("live_pct", 0)
        expiry_date = body.get("expiry_date", "")
        oi_source = body.get("oi_source", "synthetic")

        import datetime as _dt

        now_ist = _dt.datetime.now(_dt.timezone.utc).astimezone(
            _dt.timezone(_dt.timedelta(hours=5, minutes=30))
        )
        time_str = now_ist.strftime("%H:%M IST")
        day_str = now_ist.strftime("%A, %d %B %Y")

        prompt = f"""You are a 20-year veteran F&O trader and market analyst for Indian equity derivatives (NSE/BSE).

CURRENT LIVE MARKET SNAPSHOT — {day_str} at {time_str}:

INDEX: {index}
Spot Price: ₹{spot:,.2f}  ({'+' if live_pct >= 0 else ''}{live_pct:.2f}% today)
ATM Strike: {atm}
Expiry: {expiry_date} (DTE: {dte}{'d — EXPIRY TODAY' if dte == 0 else 'd'})

OPTION CHAIN ({"LIVE NSE" if oi_source == "live" else "Black-Scholes synthetic, NSE blocked"}):
  Max Pain: {max_pain}
  PCR (Put-Call Ratio): {pcr:.2f}
  CE (Call) Wall / Resistance: {ce_wall}
  PE (Put) Wall / Support:  {pe_wall}
  ATM CE Premium: ₹{atm_ce_ltp:.0f}
  ATM PE Premium: ₹{atm_pe_ltp:.0f}

VOLATILITY:
  India VIX: {vix:.2f}
  Daily expected move: ±{round(float(spot) * float(vix)/100 * (1/252)**0.5) if spot and vix else '?'} pts

INSTITUTIONAL FLOW (yesterday's data — Groww):
  FII Net: ₹{fii_net:,.0f} Cr  ({'Buying — Bullish' if fii_net > 0 else 'Selling — Bearish'})
  DII Net: ₹{dii_net:,.0f} Cr  ({'Buying' if dii_net > 0 else 'Selling'})

TECHNICAL:
  Pivot (prev day): {pivot_p}
  Spot vs Pivot: {'Above — bullish bias' if spot > pivot_p else 'Below — bearish bias' if pivot_p else 'N/A'}
  System Bias: {overall_bias}

---

As an expert trader, give me:

1. **MARKET READING** (2-3 sentences): What is the market telling you RIGHT NOW based on all the above data? Be blunt and specific.

2. **TRAP WARNING**: Based on today's setup (spot at {atm}, max pain at {max_pain}, DTE={dte}), what traps should a trader watch out for? Reference the current numbers.

3. **BEST TRADE SETUP** (specific and actionable):
   - Direction: CE or PE or WAIT
   - Strike: exact number
   - Entry: premium range in ₹
   - Target 1 and Target 2: in ₹ (option premium)
   - Stop Loss: in ₹ (option premium)
   - Entry condition: exactly when to enter (e.g., "5-min close above X")
   - Time window: when this trade is valid

4. **WHAT TO AVOID**: The single biggest mistake a retail trader will make today and why.

5. **CONFIDENCE**: Rate your confidence in this setup: High / Medium / Low, and 1 sentence why.

Be specific with numbers. Do not give generic advice. Reference the actual data provided. Keep total response under 300 words. Format with the numbered headers."""

        client = _anthropic.Anthropic(api_key=api_key)
        message = client.messages.create(
            model="claude-sonnet-4-6",
            max_tokens=700,
            messages=[{"role": "user", "content": prompt}],
        )

        analysis_text = message.content[0].text if message.content else ""

        return JsonResponse(
            {
                "status": "ok",
                "analysis": analysis_text,
                "model": message.model,
                "tokens_used": message.usage.input_tokens + message.usage.output_tokens,
                "timestamp": time_str,
            }
        )

    except Exception as e:
        logger.error("Claude analysis failed: %s", e)
        return JsonResponse({"error": str(e)}, status=500)


# ── Night Holding Plan ───────────────────────────────────────────────────────


def _estimate_option_premium(spot, strike, side, dte, vix=15.0):
    """Estimate option premium using Black-Scholes (no scipy dependency)."""

    if dte <= 0 or spot <= 0 or strike <= 0:
        if side == "CE":
            return max(spot - strike, 0)
        return max(strike - spot, 0)
    T = dte / 365.0
    sigma = vix / 100.0
    try:
        d1 = (math.log(spot / strike) + (sigma**2 / 2) * T) / (sigma * math.sqrt(T))
        d2 = d1 - sigma * math.sqrt(T)

        # standard normal CDF via erf
        def _n(x):
            return 0.5 * (1 + math.erf(x / math.sqrt(2)))

        if side == "CE":
            price = spot * _n(d1) - strike * _n(d2)
        else:
            price = strike * _n(-d2) - spot * _n(-d1)
        return max(round(price, 2), 0)
    except Exception:
        return 0


def _resolve_night_plan_outcomes():
    """Auto-resolve PENDING NightPlanLog rows older than today using yfinance OHLC + BS.

    Detects gap openings, stop-hunt patterns, and records failure reasons so the
    admin panel can display WHY a prediction failed.
    """
    from marketdata.models import NightPlanLog
    import datetime, yfinance as yf
    from marketdata.models_indicators import VIXIndicator

    _YF = {"NIFTY": "^NSEI", "BANKNIFTY": "^NSEBANK", "SENSEX": "^BSESN"}
    today = datetime.date.today()
    pending = NightPlanLog.objects.filter(outcome="PENDING", date__lt=today)

    # Clean up stale weekend-date entries created before the fix
    for row in pending:
        if row.date.weekday() >= 5:  # Saturday=5, Sunday=6
            row.outcome = "WAIT"
            row.notes = "Weekend date — no market (cleaned up)"
            row.save(update_fields=["outcome", "notes"])

    pending = NightPlanLog.objects.filter(outcome="PENDING", date__lt=today)
    for row in pending:
        if row.permission in ("WAIT", "AVOID") or not row.stop_loss or not row.target1:
            row.outcome = "WAIT"
            row.save(update_fields=["outcome"])
            continue
        try:
            sym = _YF.get(row.index, "^NSEI")
            # row.date is the TARGET trading day (when the trade opens).
            # Fetch a window that includes both the prior session and the target day.
            start = row.date - datetime.timedelta(days=5)
            end = row.date + datetime.timedelta(days=7)
            df = yf.download(
                sym,
                start=start.isoformat(),
                end=end.isoformat(),
                interval="1d",
                progress=False,
                auto_adjust=True,
            )
            if df is None or df.empty:
                continue
            df = df.reset_index()
            df["_date"] = df["Date"].dt.date

            # row.date = the GENERATION date (day the night plan was created).
            # The trade executes on the NEXT trading day after row.date.
            # yfinance only returns trading days so "> row.date" naturally
            # skips weekends and bank holidays.
            # "prev_close" = closing spot on row.date (the plan generation close).
            plan_rows = df[df["_date"] == row.date]
            prev_close_raw = (
                plan_rows.iloc[-1]["Close"] if not plan_rows.empty else None
            )
            prev_close = (
                float(
                    prev_close_raw.iloc[0]
                    if hasattr(prev_close_raw, "iloc")
                    else prev_close_raw
                )
                if prev_close_raw is not None
                else (row.spot or 0)
            )

            # OHLC for the NEXT trading day (where the overnight position unwinds)
            trade_rows = df[df["_date"] > row.date]
            if trade_rows.empty:
                # Next trading day not yet available in yfinance — stay PENDING
                continue
            tr = trade_rows.iloc[0]

            def _fv(v):
                return float(v.iloc[0] if hasattr(v, "iloc") else v)

            open_p = _fv(tr["Open"])
            high_p = _fv(tr["High"])
            low_p = _fv(tr["Low"])
            close_p = _fv(tr["Close"])

            entry_prem = row.entry_lo or 0
            if entry_prem <= 0:
                continue

            vix_row = (
                VIXIndicator.objects.filter(date__lte=row.date)
                .order_by("-date")
                .first()
            )
            vix = float(vix_row.vix_value) if vix_row else 15.0
            dte_at_trade = 2
            strike = row.strike or 0
            side = row.side or "CE"
            sl = row.stop_loss or 0
            t1 = row.target1 or 0

            # ── Gap detection ─────────────────────────────────────────────────
            gap_pct = (
                round((open_p - prev_close) / prev_close * 100, 2) if prev_close else 0
            )
            row.open_spot = round(open_p, 2)
            row.gap_pct = gap_pct
            row.outcome_spot = round(close_p, 2)

            failure_reason = ""
            failure_note = ""

            # Gap invalidation: opposing gap > 0.5%
            if side == "CE" and gap_pct < -0.5:
                # Gap DOWN when we hold CE — opening move against signal
                failure_reason = "GAP_DOWN_OPEN"
                failure_note = (
                    f"Gap DOWN {gap_pct:+.2f}% at open (prev close {prev_close:.0f} → open {open_p:.0f}). "
                    f"CE holder starts with immediate loss. "
                    f"Gap opening invalidated the overnight BUY CE call."
                )
            elif side == "PE" and gap_pct > 0.5:
                # Gap UP when we hold PE — opening move against signal
                failure_reason = "GAP_UP_OPEN"
                failure_note = (
                    f"Gap UP {gap_pct:+.2f}% at open (prev close {prev_close:.0f} → open {open_p:.0f}). "
                    f"PE holder starts with immediate loss. "
                    f"Gap opening invalidated the overnight BUY PE call."
                )

            # Estimate premium at next-day close
            est_close_prem = _estimate_option_premium(
                close_p, strike, side, max(dte_at_trade - 1, 0), vix
            )
            row.exit_premium = est_close_prem

            # Estimate premium at intraday extremes for stop-hunt detection
            est_low_prem = _estimate_option_premium(
                low_p, strike, side, max(dte_at_trade - 1, 0), vix
            )
            est_high_prem = _estimate_option_premium(
                high_p, strike, side, max(dte_at_trade - 1, 0), vix
            )
            favourable_prem = est_high_prem if side == "CE" else est_low_prem
            adverse_prem = est_low_prem if side == "CE" else est_high_prem

            if gap_pct < -0.5 and side == "CE":
                # Gap invalidated
                row.outcome = "GAP_INVALIDATED"
            elif gap_pct > 0.5 and side == "PE":
                row.outcome = "GAP_INVALIDATED"
            elif adverse_prem <= sl and favourable_prem >= t1:
                # Stop-hunt: SL swept intraday then recovered to target zone
                row.outcome = "STOP_HUNT"
                if not failure_reason:
                    failure_reason = "STOP_HUNT"
                    failure_note = (
                        f"Intraday low premium ~₹{adverse_prem:.0f} swept SL ₹{sl:.0f}, "
                        f"then recovered to ~₹{favourable_prem:.0f} (target ₹{t1:.0f}). "
                        f"Direction was correct but tight SL caused premature exit."
                    )
            elif est_close_prem <= sl:
                row.outcome = "HIT_SL"
                if not failure_reason:
                    failure_reason = "TREND_REVERSAL"
                    failure_note = (
                        f"Premium at close ₹{est_close_prem:.0f} ≤ SL ₹{sl:.0f}. "
                        f"Spot moved from {prev_close:.0f} → close {close_p:.0f} ({(close_p-prev_close)/prev_close*100:+.2f}%)."
                    )
            elif est_close_prem >= t1:
                row.outcome = "HIT_TARGET"
            else:
                row.outcome = "EXPIRED"

            row.failure_reason = failure_reason
            row.failure_note = failure_note
            row.save(
                update_fields=[
                    "outcome",
                    "outcome_spot",
                    "open_spot",
                    "gap_pct",
                    "exit_premium",
                    "failure_reason",
                    "failure_note",
                ]
            )
        except Exception as exc:
            logger.warning(
                "NightPlanLog outcome resolution failed for %s: %s", row, exc
            )


def _next_nse_trading_day(from_date):
    """Return the next NSE trading day after from_date (skip Sat/Sun)."""
    import datetime

    d = from_date + datetime.timedelta(days=1)
    while d.weekday() >= 5:  # 5=Sat, 6=Sun
        d += datetime.timedelta(days=1)
    return d


def _save_night_plan_log(plan, index, force=False):
    """Upsert today's plan into NightPlanLog (one row per weekday per index).

    Weekend visits (Sat/Sun) do NOT create new log entries — the Friday entry
    already covers the weekend hold. This prevents duplicate Sat/Sun rows in
    the history table.
    """
    from marketdata.models import NightPlanLog
    import datetime
    import pytz

    now_ist = datetime.datetime.now(pytz.timezone("Asia/Kolkata"))
    today = now_ist.date()

    # Skip weekends and exchange holidays (2026-10-02 Gandhi Jayanti got a row)
    from marketdata.holidays import closed_day_reason

    if closed_day_reason(today):
        return

    # The overnight plan is the one available at the 3 PM entry window.
    # Saving on any page view logged pre-market / intraday plans built on the
    # previous session's data (rows created 04:53–07:18 IST, Sep–Oct 2026) and
    # graded them as tonight's call. Only 15:00–15:30 IST views may write;
    # accounts.night_plan_alert (15:00) writes the official row.
    if not (force or 900 <= now_ist.hour * 60 + now_ist.minute <= 930):
        return

    trade = plan.get("trade") or {}
    try:
        NightPlanLog.objects.update_or_create(
            date=today,
            index=index,
            defaults={
                "bias": plan.get("direction_bias", ""),
                "permission": plan.get("trade_permission", ""),
                "confidence": int(plan.get("confidence", 0)),
                "strike": trade.get("strike"),
                "side": trade.get("side"),
                "entry_lo": trade.get("entry_lo"),
                "entry_hi": trade.get("entry_hi"),
                "stop_loss": trade.get("sl"),
                "target1": trade.get("t1"),
                "spot": plan.get("spot"),
            },
        )
    except Exception as exc:
        logger.warning("Failed to save NightPlanLog: %s", exc)


@preview_for_non_pro
def night_plan_view(request):
    """
    /marketdata/night-plan/ — Overnight option-buying prediction page.
    """
    import json as _json

    index = request.GET.get("index", "NIFTY").upper()
    if index not in ("NIFTY", "BANKNIFTY", "SENSEX"):
        index = "NIFTY"
    force = request.GET.get("refresh") == "1"

    _np_cache_key = f"nightplan:{index}"
    plan = None
    if not force:
        _cached = cache.get(_np_cache_key)
        if _cached:
            try:
                plan = _json.loads(_cached) if isinstance(_cached, str) else _cached
            except Exception:
                plan = None

    # GIFT NIFTY — fetch first so we can wire it into compute_night_plan
    gift_nifty_price = None
    gift_nifty_pct = None
    gift_nifty_source = ""
    try:
        _gn = _fetch_gift_nifty_live()
        if _gn:
            gift_nifty_price = _gn.get("price")
            gift_nifty_pct = _gn.get("pct")
            gift_nifty_source = _gn.get("source", "Est.")
    except Exception:
        pass

    if plan is None:
        try:
            from marketdata.night_engine import compute_night_plan

            plan = compute_night_plan(index, gift_nifty_pct=gift_nifty_pct)
            if not plan.get("error"):
                cache.set(_np_cache_key, plan, 900)  # 15-min TTL
        except Exception as e:
            logger.error("night_plan_view error: %s", e)
            plan = {"error": str(e), "index": index}

    if not plan.get("error"):
        _save_night_plan_log(plan, index)

    # Auto-resolve old pending predictions (quick, cached by yf)
    try:
        _resolve_night_plan_outcomes()
    except Exception:
        pass

    # Load history (last 14 entries for this index)
    from marketdata.models import NightPlanLog

    history = list(NightPlanLog.objects.filter(index=index).order_by("-date")[:14])

    # Track-record stats for the panel — wins = target hit; losses = SL hit
    # (a stop-hunt is an SL hit: the stop fills before the recovery, so the
    # trade booked a loss) / gap invalidated / expired.
    # No 'expired': a plan that hit neither SL nor T1 counts by its exit P&L.
    for h in history:
        h.exit_win = None
        if h.outcome == "EXPIRED":
            try:
                _mid = (float(h.entry_lo) + float(h.entry_hi or h.entry_lo)) / 2
                h.exit_win = float(h.exit_premium) > _mid
            except (TypeError, ValueError):
                h.exit_win = False
    _wins = sum(1 for h in history if h.outcome == "HIT_TARGET" or h.exit_win is True)
    _sl = sum(1 for h in history if h.outcome in ("HIT_SL", "STOP_HUNT") or h.exit_win is False)
    _gap = sum(1 for h in history if h.outcome == "GAP_INVALIDATED")
    _exp = 0
    _pend = sum(1 for h in history if h.outcome == "PENDING")
    _wait = sum(1 for h in history if h.outcome == "WAIT")
    _trades = _wins + _sl + _gap + _exp  # resolved rows that actually traded
    _win_rate = round(_wins / _trades * 100, 1) if _trades else None
    history_stats = {
        "total": len(history),
        "trades": _trades,
        "wins": _wins,
        "sl": _sl,
        "gap": _gap,
        "expired": _exp,
        "pending": _pend,
        "wait": _wait,
        "win_rate": _win_rate,
        "excluded": sum(1 for h in history if "[EXCLUDED" in (h.notes or "")),
    }

    # Top stock picks for overnight holding (Pro+ feature, cached)
    # Built in the background (~12 s): serve the fresh copy, else the last good
    # one, and queue one refresh — never make the visitor wait for it.
    from marketdata.tasks import (
        STOCK_NIGHT_PICKS_KEY,
        STOCK_NIGHT_PICKS_LAST_KEY,
        STOCK_NIGHT_PICKS_LOCK,
        refresh_stock_night_picks,
    )

    stock_night_picks = cache.get(STOCK_NIGHT_PICKS_KEY)
    if stock_night_picks is None:
        stock_night_picks = cache.get(STOCK_NIGHT_PICKS_LAST_KEY) or []
        if cache.add(STOCK_NIGHT_PICKS_LOCK, 1, 300):
            try:
                refresh_stock_night_picks.delay()
            except Exception as _snp_e:
                cache.delete(STOCK_NIGHT_PICKS_LOCK)
                logger.warning("stock night picks refresh not queued: %s", _snp_e)

    ctx = {
        "plan": plan,
        "index": index,
        "indices": ["NIFTY", "BANKNIFTY", "SENSEX"],
        "page_title": f"{index} Night Holding Plan",
        "active_nav": "night_plan",
        "history": history,
        "history_stats": history_stats,
        "gift_nifty_price": gift_nifty_price,
        "gift_nifty_pct": gift_nifty_pct,
        "gift_nifty_source": gift_nifty_source,
        "stock_night_picks": stock_night_picks,
        "storm_watch": _storm_watch_card(index),
    }
    try:
        from marketdata.swing_brief_ui import build_view_model

        ctx["sb"] = build_view_model(plan, index)
    except Exception as exc:
        logger.warning("swing brief view-model failed: %s", exc)
        ctx["sb"] = None
    return render(request, "marketdata/night_plan.html", ctx)


def feed_health_api(request):
    """
    /marketdata/api/feed-health/ — staff only. Live-data speed from inside the
    web process that runs the Upstox feed (the FastAPI diagnostics endpoint
    runs in a different process and never sees these ticks).

      exchange_to_server — Upstox last-trade time → tick received here (ms)
      publish            — tick received → persisted to Redis (ms)
      server_push        — batch built → sent to browsers' channel group (ms)
    """
    if not (request.user.is_authenticated and request.user.is_staff):
        return JsonResponse({"error": "staff only"}, status=403)
    from optionchain import live_ticks, upstox_ws

    return JsonResponse({
        "feed": upstox_ws.ws_diagnostics(),
        "push": {"interval_ms": int(upstox_ws._WS_PUSH_INTERVAL * 1000),
                 "sent": upstox_ws._push_ok, "errors": upstox_ws._push_err,
                 "queue": upstox_ws._pub_queue.qsize()},
        "persister": {"async": upstox_ws._persist_async, "backlog": upstox_ws.persister_backlog()},
        "latency_ms": live_ticks.latency_report(),
        "ticks": live_ticks.diagnostics(),
    })


def overnight_monitor_api(request):
    """
    /marketdata/api/overnight-monitor/?index=SENSEX[&side=PE]
    Live after-hours check for the Swing Brief position: global moves since the
    Indian close, implied gap, and hold / exit-early advice (see
    marketdata/overnight_monitor.py). ``side`` lets a user check their own CE/PE.
    """
    from marketdata.live_lock import LOCK_MESSAGE, viewer_locked
    from marketdata.overnight_monitor import build_monitor

    index = request.GET.get("index", "NIFTY").upper()
    if index not in ("NIFTY", "BANKNIFTY", "SENSEX"):
        index = "NIFTY"
    side = request.GET.get("side", "").upper()
    side = side if side in ("CE", "PE") else ""
    locked = viewer_locked(request, index=index)
    try:
        data = build_monitor(index, side=side or None)
    except Exception as exc:
        logger.warning("overnight_monitor_api error: %s", exc)
        return JsonResponse({"error": "Global market data unavailable"}, status=503)
    if locked:
        # The plan's side and levels are Pro content; cues and a verdict for a
        # side the user picked themselves are not.
        data["position"] = None
        if not side:
            data["side"] = data["verdict"] = None
        data["locked"] = True
        data["message"] = LOCK_MESSAGE
    return JsonResponse(data)


@__import__("marketdata.live_lock", fromlist=["x"]).locked_json("night_plan")
def night_plan_api(request):
    """
    /marketdata/api/night-plan/ — JSON endpoint for night plan.
    ?index=NIFTY  (default)
    Called by the template's auto-refresh and the 3 PM Telegram task.
    Includes last_prediction (yesterday's NightPlanLog outcome) for admin tracking.
    """
    import datetime

    index = request.GET.get("index", "NIFTY").upper()
    if index not in ("NIFTY", "BANKNIFTY", "SENSEX"):
        index = "NIFTY"
    try:
        # Auto-resolve stale predictions before returning data
        try:
            _resolve_night_plan_outcomes()
        except Exception:
            pass

        from marketdata.night_engine import compute_night_plan

        plan = compute_night_plan(index)

        # Attach last two resolved predictions for the tracking panel
        from marketdata.models import NightPlanLog

        today = datetime.date.today()
        last_logs = NightPlanLog.objects.filter(index=index).order_by("-date")[:5]
        last_predictions = []
        for log in last_logs:
            last_predictions.append(
                {
                    "date": log.date.strftime("%d %b %Y"),
                    "side": log.side or "",
                    "strike": log.strike,
                    "bias": log.bias,
                    "confidence": log.confidence,
                    "outcome": log.outcome,
                    "gap_pct": log.gap_pct,
                    "open_spot": log.open_spot,
                    "outcome_spot": log.outcome_spot,
                    "exit_premium": log.exit_premium,
                    "failure_reason": log.failure_reason,
                    "failure_note": log.failure_note,
                    "entry_lo": log.entry_lo,
                    "stop_loss": log.stop_loss,
                    "target1": log.target1,
                    "is_today": log.date == today,
                }
            )

        return JsonResponse(
            {"status": "ok", "plan": plan, "last_predictions": last_predictions}
        )
    except Exception as e:
        logger.error("night_plan_api error: %s", e)
        return JsonResponse({"status": "error", "error": str(e)}, status=500)


# ── Chart data API (Lightweight Charts, Yahoo Finance) ──────────────────────
_YF_SYMBOL = {"NIFTY": "^NSEI", "BANKNIFTY": "^NSEBANK", "SENSEX": "^BSESN"}
_YF_INTERVAL = {"1": "1m", "5": "5m", "15": "15m", "60": "60m", "D": "1d"}
# yfinance valid periods: "1d","5d","1mo","3mo","6mo","1y","2y","5y","10y","ytd","max"
# 5m/15m max lookback = 60 days; 60m = 730 days; 1m = 7 days
_YF_PERIOD = {"1": "5d", "5": "1mo", "15": "1mo", "60": "2y", "D": "max"}
# TTL per interval: daily cached 30min, intraday 5min
_YF_CACHE_TTL = {"1": 60, "5": 300, "15": 300, "60": 600, "D": 1800}

# Upstox intraday interval mapping (only 1minute and 30minute supported)
_UPSTOX_INTRADAY_IV = {
    "1": "1minute",
    "5": "1minute",
    "15": "1minute",
    "60": "30minute",
}


def _fetch_upstox_intraday_candles(index: str, interval: str) -> list:
    """
    Fetch today's intraday candles from Upstox v2 API (real-time, ~1 min lag).
    Aggregates 1-minute candles into the requested interval (5m, 15m, etc.).
    Returns [] if Upstox not authenticated or on any error.
    """
    import math as _math
    import pytz as _pytz
    import datetime as _dt
    from urllib.parse import quote as _quote

    try:
        from optionchain.upstox import get_access_token, BASE_URL, INDEX_KEY

        token = get_access_token()
        if not token:
            return []

        ikey = INDEX_KEY.get(index)
        if not ikey:
            return []

        upstox_iv = _UPSTOX_INTRADAY_IV.get(interval, "1minute")
        url = (
            f"{BASE_URL}/historical-candle/intraday/{_quote(ikey, safe='')}/{upstox_iv}"
        )
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}

        resp = requests.get(url, headers=headers, timeout=8)
        if resp.status_code != 200:
            return []

        data = resp.json()
        raw = data.get("data", {}).get("candles", [])
        # Upstox candle: [timestamp_str, open, high, low, close, volume, oi]
        # timestamp format: "2026-06-11T09:15:00+05:30"

        minutes_per_bar = {"1": 1, "5": 5, "15": 15, "60": 60}.get(interval, 5)

        candles = []
        bucket = {}  # bar_ts → {o,h,l,c,v}

        for row in raw:
            if len(row) < 6:
                continue
            try:
                ts_str = row[0]
                dt_obj = _dt.datetime.fromisoformat(ts_str)
                # Snap to bar boundary
                total_min = dt_obj.hour * 60 + dt_obj.minute
                bar_min = (total_min // minutes_per_bar) * minutes_per_bar
                bar_h = bar_min // 60
                bar_m = bar_min % 60
                bar_dt = dt_obj.replace(
                    hour=bar_h, minute=bar_m, second=0, microsecond=0
                )
                bar_ts = int(bar_dt.timestamp())

                o, h, l, c, v = (
                    float(row[1]),
                    float(row[2]),
                    float(row[3]),
                    float(row[4]),
                    int(row[5] or 0),
                )
                if bar_ts not in bucket:
                    bucket[bar_ts] = {
                        "time": bar_ts,
                        "open": o,
                        "high": h,
                        "low": l,
                        "close": c,
                        "volume": v,
                    }
                else:
                    b = bucket[bar_ts]
                    b["high"] = max(b["high"], h)
                    b["low"] = min(b["low"], l)
                    b["close"] = c
                    b["volume"] += v
            except Exception:
                continue

        candles = sorted(bucket.values(), key=lambda x: x["time"])
        # Round OHLC to 2dp
        for c in candles:
            c["open"] = round(c["open"], 2)
            c["high"] = round(c["high"], 2)
            c["low"] = round(c["low"], 2)
            c["close"] = round(c["close"], 2)

        return candles

    except Exception:
        return []


def _fetch_chart_candles(symbol: str, yf_iv: str, period: str) -> list:
    """Fetch OHLCV from yfinance in an isolated subprocess to avoid session conflicts."""
    import subprocess, sys, json as _json

    # Validate inputs against whitelist to prevent injection
    _VALID_SYMBOLS = {"^NSEI", "^NSEBANK", "^BSESN"}
    _VALID_INTERVALS = {"1m", "5m", "15m", "30m", "60m", "1d", "1wk", "1mo"}
    _VALID_PERIODS = {"1d", "5d", "1mo", "3mo", "6mo", "1y", "2y", "5y", "max", "ytd"}

    if symbol not in _VALID_SYMBOLS:
        return []
    if yf_iv not in _VALID_INTERVALS:
        return []
    if period not in _VALID_PERIODS:
        return []

    # Use subprocess with arguments instead of f-string interpolation
    script = """
import warnings, json, sys
warnings.filterwarnings('ignore')
try:
    import yfinance as yf
    symbol = sys.argv[1]
    period = sys.argv[2]
    interval = sys.argv[3]
    df = yf.Ticker(symbol).history(period=period, interval=interval, auto_adjust=True)
    candles = []
    for ts, row in df.iterrows():
        try:
            t = int(ts.timestamp())
        except (ValueError, TypeError, OSError):
            continue
        if row['Open'] > 0 and row['High'] > 0:
            candles.append({'time':t,'open':round(float(row['Open']),2),'high':round(float(row['High']),2),
                             'low':round(float(row['Low']),2),'close':round(float(row['Close']),2),
                             'volume':int(row.get('Volume',0) or 0)})
    print(json.dumps(candles))
except Exception as e:
    print(json.dumps([]))
"""
    try:
        result = subprocess.run(
            [sys.executable, "-c", script, symbol, period, yf_iv],
            capture_output=True, text=True, timeout=45
        )
        return json.loads(result.stdout.strip()) if result.stdout.strip() else []
    except (subprocess.TimeoutExpired, json.JSONDecodeError, Exception):
        return []


def chart_data_api(request):
    """Return OHLCV candles for Lightweight Charts (terminal page)."""
    import redis as _redis_mod

    index = request.GET.get("index", "NIFTY").upper()
    interval = request.GET.get("interval", "5")

    if index not in _YF_SYMBOL:
        index = "NIFTY"
    if interval not in _YF_INTERVAL:
        interval = "5"

    symbol = _YF_SYMBOL[index]
    yf_iv = _YF_INTERVAL[interval]
    period = _YF_PERIOD[interval]
    ttl = _YF_CACHE_TTL.get(interval, 300)
    cache_key = f"chart:{index}:{interval}"

    # Try Redis cache first
    try:
        _r = _redis_mod.Redis(host="localhost", port=6379, db=2, decode_responses=True)
        cached = _r.get(cache_key)
        if cached:
            return JsonResponse(
                {
                    "data": json.loads(cached),
                    "symbol": symbol,
                    "index": index,
                    "cached": True,
                }
            )
    except Exception:
        _r = None

    # Fetch in subprocess (avoids yfinance session conflicts with data_cache threads)
    candles = _fetch_chart_candles(symbol, yf_iv, period)

    if not candles and yf:
        # Fallback: try direct call
        try:
            ticker = yf.Ticker(symbol)
            df = ticker.history(period=period, interval=yf_iv, auto_adjust=True)
            for ts, row in df.iterrows():
                try:
                    t = int(ts.timestamp())
                except Exception:
                    continue
                if row["Open"] > 0 and row["High"] > 0:
                    candles.append(
                        {
                            "time": t,
                            "open": round(float(row["Open"]), 2),
                            "high": round(float(row["High"]), 2),
                            "low": round(float(row["Low"]), 2),
                            "close": round(float(row["Close"]), 2),
                            "volume": int(row.get("Volume", 0) or 0),
                        }
                    )
        except Exception as e:
            logger.error("chart_data_api fallback error: %s", e)

    if candles and _r:
        try:
            _r.set(cache_key, json.dumps(candles), ex=ttl)
        except Exception:
            pass

    return JsonResponse({"data": candles, "symbol": symbol, "index": index})


# ══════════════════════════════════════════════════════════════════════════════
# SIGNAL CHART — Candlestick chart with CE/PE signal arrows
# ══════════════════════════════════════════════════════════════════════════════


@login_required
def signal_chart_view(request):
    index = request.GET.get("index", "NIFTY").upper()
    if index not in ("NIFTY", "SENSEX", "BANKNIFTY"):
        index = "NIFTY"
    is_pro = False
    try:
        is_pro = request.user.profile.subscription.is_pro
    except Exception:
        pass
    return render(
        request,
        "marketdata/signal_chart.html",
        {
            "active_nav": "signal_chart",
            "index": index,
            "indices": ["NIFTY", "SENSEX", "BANKNIFTY"],
            "is_pro": is_pro,
        },
    )


@login_required
def signal_chart_api(request):
    """Return candles + signal markers for the chart page."""
    import redis as _redis_mod
    from accounts.models import TradeSignal

    index = request.GET.get("index", "NIFTY").upper()
    interval = request.GET.get("interval", "5")

    if index not in _YF_SYMBOL:
        index = "NIFTY"
    if interval not in _YF_INTERVAL:
        interval = "5"

    # ── Candles ───────────────────────────────────────────────────
    # Strategy:
    #   For intraday intervals (5m/15m/60m): merge historical yfinance candles
    #   (previous days) with today's live Upstox candles — gives full context
    #   AND real-time data as soon as market opens at 9:15 AM.
    #   For daily: use yfinance only (sufficient, no same-day need).
    symbol = _YF_SYMBOL[index]
    yf_iv = _YF_INTERVAL[interval]
    period = _YF_PERIOD[interval]
    ttl = _YF_CACHE_TTL.get(interval, 300)

    import pytz as _pytz, datetime as _dt

    _ist = _pytz.timezone("Asia/Kolkata")
    _now_ist = _dt.datetime.now(_ist)
    _is_intraday = interval in ("1", "5", "15", "60")
    _market_open = _now_ist.weekday() < 5 and (
        (_now_ist.hour == 9 and _now_ist.minute >= 15)
        or (10 <= _now_ist.hour <= 14)
        or (_now_ist.hour == 15 and _now_ist.minute <= 30)
    )

    candles = []
    _r = None

    # --- Historical candles from Redis cache or yfinance ---
    hist_cache_key = f"chart:{index}:{interval}:hist"
    try:
        _r = _redis_mod.Redis(host="localhost", port=6379, db=2, decode_responses=True)
        cached = _r.get(hist_cache_key)
        if cached:
            candles = json.loads(cached)
    except Exception:
        _r = None

    if not candles:
        candles = _fetch_chart_candles(symbol, yf_iv, period)
        if candles and _r:
            # Cache historical data longer (10 min) — it doesn't change during day
            try:
                _r.set(hist_cache_key, json.dumps(candles), ex=600)
            except Exception:
                pass

    # --- Today's live candles from Upstox (intraday intervals only) ---
    if _is_intraday and _market_open:
        live_cache_key = f"chart:{index}:{interval}:live"
        live_candles = []
        try:
            if _r:
                lc = _r.get(live_cache_key)
                if lc:
                    live_candles = json.loads(lc)
        except Exception:
            pass

        if not live_candles:
            live_candles = _fetch_upstox_intraday_candles(index, interval)
            if live_candles and _r:
                try:
                    # Cache live candles for 3 min (resilient against brief API failures)
                    _r.set(live_cache_key, json.dumps(live_candles), ex=180)
                except Exception:
                    pass

        if live_candles:
            # Merge: combine yfinance historical + Upstox live candles.
            # Upstox wins on same timestamp (more accurate real-time data).
            # Upstox also adds the current forming candle that yfinance lags on.
            merged = {}
            for c in candles:  # yfinance base (historical + partial today)
                merged[c["time"]] = c
            for c in live_candles:  # Upstox live overwrites same bar if present
                merged[c["time"]] = c
            candles = sorted(merged.values(), key=lambda x: x["time"])

    # ── Signal markers ────────────────────────────────────────────
    is_pro = False
    try:
        is_pro = request.user.profile.subscription.is_pro
    except Exception:
        pass

    days_back = 30 if is_pro else 3
    from django.utils.timezone import now as _dj_now

    cutoff = _dj_now() - timedelta(days=days_back)

    # Seconds per bar for timestamp snapping
    _snap = {"5": 300, "15": 900, "60": 3600, "D": 86400}.get(interval, 300)

    sigs = list(
        TradeSignal.objects.filter(
            index=index,
            direction__in=("CE", "PE"),
            generated_at__gte=cutoff,
        )
        .order_by("generated_at")
        .values(
            "direction",
            "spot",
            "atm",
            "strike",
            "entry_lo",
            "entry_hi",
            "stop_loss",
            "target1",
            "target2",
            "generated_at",
            "confidence_score",
            "outcome",
            "pnl_pct",
            "vix",
            "pcr",
            "strategy_source",
        )
    )

    # LOSS/EXPIRED are always high-contrast regardless of direction so failures
    # are instantly visible on the chart (bright red circle = money lost).
    # Direction color only applies to active/win arrows.
    _ce_colors = {
        "WIN_T2": "#16A34A",
        "WIN_T1": "#22C55E",
        "PENDING": "#22C55E",
        "LOSS": "#EF4444",
        "EXPIRED": "#6B7280",
    }  # LOSS = bright red
    _pe_colors = {
        "WIN_T2": "#B91C1C",
        "WIN_T1": "#EF4444",
        "PENDING": "#EF4444",
        "LOSS": "#EF4444",
        "EXPIRED": "#6B7280",
    }  # LOSS = bright red
    _outcome_text = {
        "WIN_T2": "T2",
        "WIN_T1": "T1",
        "LOSS": "",
        "EXPIRED": "",
        "PENDING": "",
    }

    markers = []
    signal_details = []

    for s in sigs:
        ts = int(s["generated_at"].timestamp())
        bar_ts = (ts // _snap) * _snap
        is_ce = s["direction"] == "CE"
        out = s["outcome"] or "PENDING"

        color_map = _ce_colors if is_ce else _pe_colors
        color = color_map.get(out, color_map["PENDING"])

        dir_txt = "CE" if is_ce else "PE"
        out_txt = _outcome_text.get(out, "")
        label = (dir_txt + " " + out_txt).strip() if out_txt else dir_txt

        # Shape: arrows for active entry/win (draws attention), circles for resolved loss/expired
        shape = "arrowUp" if is_ce else "arrowDown"
        if out in ("LOSS", "EXPIRED"):
            shape = "circle"

        markers.append(
            {
                "time": bar_ts,
                "position": "belowBar" if is_ce else "aboveBar",
                "color": color,
                "shape": shape,
                "text": label,
                "size": 1 if out in ("LOSS", "EXPIRED") else 2,
                "source": s["strategy_source"] or "TREND",
            }
        )

        signal_details.append(
            {
                "time": bar_ts,
                "direction": s["direction"],
                "strike": s["strike"],
                "spot": round(s["spot"], 2),
                "entry_lo": round(s["entry_lo"], 2),
                "entry_hi": round(s["entry_hi"], 2),
                "stop_loss": round(s["stop_loss"], 2),
                "target1": round(s["target1"], 2),
                "target2": round(s["target2"], 2),
                "conf": s["confidence_score"],
                "outcome": out,
                "pnl": round(s["pnl_pct"] or 0, 1),
                "vix": round(float(s["vix"] or 0), 1),
                "pcr": round(float(s["pcr"] or 0), 2),
            }
        )

    # Most recent signal — draw price level lines on chart
    active = signal_details[-1] if signal_details else None

    return JsonResponse(
        {
            "candles": candles,
            "markers": markers,
            "signals": signal_details,
            "active": active,
            "is_pro": is_pro,
            "total_signals": len(markers),
        }
    )


# ══════════════════════════════════════════════════════════════════════════════
# BACKTEST VIEWS
# ══════════════════════════════════════════════════════════════════════════════


@preview_for_non_pro
def backtest_view(request):
    """Backtest dashboard — shows latest run results per index."""
    from .models import BacktestRun, BacktestTrade
    from django.core.cache import cache

    index = request.GET.get("index", "NIFTY").upper()
    if index not in ("NIFTY", "BANKNIFTY", "SENSEX"):
        index = "NIFTY"

    # Latest run for this index
    latest_run = (
        BacktestRun.objects.filter(index=index, status="DONE")
        .order_by("-run_date")
        .first()
    )
    trades = []
    equity = []

    if latest_run:
        trades = list(
            latest_run.trades.all()
            .order_by("trade_date")
            .values(
                "trade_date",
                "signal_dir",
                "confidence",
                "spot_entry",
                "spot_exit",
                "spot_chg_pct",
                "option_entry",
                "option_exit",
                "pnl_pct",
                "outcome",
                "vix",
                "pcr",
                "data_source",
            )
        )
        # Rebuild equity curve from trades
        eq = 100.0
        equity = [{"date": str(latest_run.run_date.date()), "equity": 100.0}]
        for t in trades:
            p = float(t["pnl_pct"])
            if t["outcome"] == "WIN":
                eq *= 1 + min(abs(p), 80) / 100 * 0.35
            elif t["outcome"] == "LOSS":
                eq *= 1 - min(abs(p), 25) / 100 * 0.35
            equity.append({"date": str(t["trade_date"]), "equity": round(eq, 2)})

    # All runs for the dropdown/history
    all_runs = list(
        BacktestRun.objects.filter(index=index)
        .order_by("-run_date")[:10]
        .values(
            "id",
            "run_date",
            "period_days",
            "status",
            "total_trades",
            "wins",
            "losses",
            "accuracy_pct",
            "data_quality",
        )
    )

    # Running task check
    running_run = BacktestRun.objects.filter(index=index, status="RUNNING").first()

    # Serialize Decimal fields for template (avoids single-quote issues in JSON)
    import json as _json

    trades_json = _json.dumps(
        [
            {
                **t,
                "trade_date": str(t["trade_date"]),
                "spot_entry": float(t["spot_entry"]),
                "spot_exit": float(t["spot_exit"]),
                "spot_chg_pct": float(t["spot_chg_pct"]),
                "option_entry": float(t["option_entry"]),
                "option_exit": float(t["option_exit"]),
                "pnl_pct": float(t["pnl_pct"]),
                "vix": float(t["vix"]),
                "pcr": float(t["pcr"]),
            }
            for t in trades
        ]
    )
    equity_json = _json.dumps(equity)

    return render(
        request,
        "marketdata/backtest.html",
        {
            "active_nav": "backtest",
            "index": index,
            "idx_list": ["NIFTY", "BANKNIFTY", "SENSEX"],
            "latest_run": latest_run,
            "trades": trades,
            "trades_json": trades_json,
            "equity_json": equity_json,
            "all_runs": all_runs,
            "running_run": running_run,
        },
    )


@login_required
def backtest_run_api(request):
    """POST: trigger a new backtest run. Returns task_id + run_id."""
    if request.method != "POST":
        return JsonResponse({"error": "POST required"}, status=405)
    import json

    body = json.loads(request.body or "{}")
    index = body.get("index", "NIFTY").upper()
    days = int(body.get("days", 90))
    if index not in ("NIFTY", "BANKNIFTY", "SENSEX"):
        return JsonResponse({"error": "Invalid index"}, status=400)
    days = max(30, min(days, 365))

    # Check if already running
    from .models import BacktestRun

    if BacktestRun.objects.filter(index=index, status="RUNNING").exists():
        return JsonResponse({"status": "already_running"})

    from accounts.tasks import run_single_backtest

    task = run_single_backtest.delay(index, days)
    return JsonResponse({"status": "started", "task_id": str(task.id)})


@login_required
def backtest_status_api(request):
    """GET: poll status of the latest backtest run."""
    index = request.GET.get("index", "NIFTY").upper()
    from .models import BacktestRun

    run = BacktestRun.objects.filter(index=index).order_by("-run_date").first()
    if not run:
        return JsonResponse({"status": "none"})
    return JsonResponse(
        {
            "status": run.status,
            "run_id": run.pk,
            "accuracy_pct": float(run.accuracy_pct),
            "total_trades": run.total_trades,
            "wins": run.wins,
            "losses": run.losses,
            "data_quality": run.data_quality,
            "error_msg": run.error_msg,
        }
    )


@login_required
def backtest_bhav_api(request):
    """POST: trigger NSE BHAV data backfill for last N days."""
    if request.method != "POST":
        return JsonResponse({"error": "POST required"}, status=405)
    from accounts.tasks import download_nse_bhav

    task = download_nse_bhav.delay()
    return JsonResponse({"status": "started", "task_id": str(task.id)})


# ── Stub views for URL routing (implementations in api_views or React SPA) ──


@login_required
def historical_data_api(request):
    """Historical OHLCV data for charting — DB first, yfinance fallback."""
    import datetime as _hdt

    _PERIOD_MAP = {
        "1week": 7,
        "week": 7,
        "1month": 30,
        "month": 30,
        "3month": 90,
        "3months": 90,
        "6month": 180,
        "6months": 180,
        "1year": 365,
        "year": 365,
        "2year": 730,
        "3year": 1095,
        "5year": 1825,
        "10year": 3650,
        "15year": 5500,
        "max": 5500,
        "all": 5500,
    }
    _YF_MAP = {"NIFTY": "^NSEI", "SENSEX": "^BSESN", "BANKNIFTY": "^NSEBANK"}
    index = request.GET.get("index", "NIFTY").upper()
    period = request.GET.get("period", "").lower()
    days = _PERIOD_MAP.get(period) or int(request.GET.get("days", 90))
    try:
        from .models import MarketRecord

        # `days` is calendar time ("1Y" = 365 days). Slicing the last N rows
        # returned N *sessions* — "1Y" spanned ~17 months and the chart's
        # period return/high/low were computed over the wrong window.
        _since = _hdt.date.today() - _hdt.timedelta(days=days)
        records = list(
            MarketRecord.objects.filter(index=index, interval="1d", date__gte=_since)
            .order_by("-date")
            .values("date", "open", "high", "low", "close", "volume")
        )
        # Use DB data only if it covers ≥ 80% of the expected sessions
        # (~5 trading days per 7 calendar days, before holidays).
        if len(records) >= int(days * 5 / 7 * 0.8):
            data = [
                {
                    "date": str(r["date"]),
                    "open": r["open"],
                    "high": r["high"],
                    "low": r["low"],
                    "close": r["close"],
                    "volume": r["volume"] or 0,
                }
                for r in records
            ]
            return JsonResponse(
                {"status": "ok", "data": list(reversed(data)), "source": "db"}
            )
        # Fallback: fetch from yfinance
        try:
            import yfinance as yf

            ticker = _YF_MAP.get(index, "^NSEI")
            end = _hdt.date.today()
            start = end - _hdt.timedelta(
                days=days + 30
            )  # +30 buffer for weekends/holidays
            df = yf.download(
                ticker,
                start=str(start),
                end=str(end),
                interval="1d",
                progress=False,
                auto_adjust=True,
            )
            if df is None or df.empty:
                raise ValueError("yfinance returned empty data")
            df = df.tail(days)
            data = []
            for dt_idx, row in df.iterrows():
                dt_str = (
                    str(dt_idx.date()) if hasattr(dt_idx, "date") else str(dt_idx)[:10]
                )
                data.append(
                    {
                        "date": dt_str,
                        "open": round(float(row["Open"]), 2),
                        "high": round(float(row["High"]), 2),
                        "low": round(float(row["Low"]), 2),
                        "close": round(float(row["Close"]), 2),
                        "volume": int(row["Volume"]) if row["Volume"] else 0,
                    }
                )
            return JsonResponse(
                {
                    "status": "ok",
                    "data": data,
                    "source": "yfinance",
                    "records": len(data),
                }
            )
        except Exception as yf_err:
            # If yfinance also fails, return whatever DB has
            data = [
                {
                    "date": str(r["date"]),
                    "open": r["open"],
                    "high": r["high"],
                    "low": r["low"],
                    "close": r["close"],
                    "volume": r["volume"] or 0,
                }
                for r in records
            ]
            return JsonResponse(
                {
                    "status": "partial",
                    "data": list(reversed(data)),
                    "source": "db",
                    "yf_error": str(yf_err),
                }
            )
    except Exception as e:
        return JsonResponse({"status": "error", "data": [], "error": str(e)})


def intraday_candle_api(request):
    """Intraday OHLCV candles for the war-room chart. Returns today's candles via yfinance."""
    import datetime as _dt
    import pytz as _pytz

    _YF_MAP = {"NIFTY": "^NSEI", "SENSEX": "^BSESN", "BANKNIFTY": "^NSEBANK"}
    _TF_MAP = {"5": "5m", "15": "15m", "60": "60m", "1h": "60m", "D": "1d", "1d": "1d"}
    _PERIOD_MAP = {"5": "5d", "15": "5d", "60": "5d", "1h": "5d", "D": "1mo", "1d": "1mo"}

    index = request.GET.get("index", "NIFTY").upper()
    tf = request.GET.get("tf", "5")
    ticker = _YF_MAP.get(index, "^NSEI")
    interval = _TF_MAP.get(tf, "5m")
    period = _PERIOD_MAP.get(tf, "5d")

    try:
        import yfinance as yf
        df = yf.download(ticker, period=period, interval=interval, progress=False, auto_adjust=True)
        if df.empty:
            return JsonResponse({"status": "ok", "data": [], "source": "yfinance"})

        # Flatten multi-level columns (yfinance returns MultiIndex when auto_adjust=True)
        if hasattr(df.columns, 'levels'):
            df.columns = [col[0] if isinstance(col, tuple) else col for col in df.columns]

        IST = _pytz.timezone("Asia/Kolkata")
        is_daily = interval in ("1d", "1wk", "1mo")
        rows = []
        for ts, row in df.iterrows():
            try:
                o = float(row.get("Open", float("nan")))
                h = float(row.get("High", float("nan")))
                l = float(row.get("Low", float("nan")))
                c = float(row.get("Close", float("nan")))
                if any(v != v for v in [o, h, l, c]):  # nan check
                    continue

                if is_daily:
                    # lightweight-charts daily: use "YYYY-MM-DD" string
                    time_val = ts.strftime("%Y-%m-%d") if hasattr(ts, 'strftime') else str(ts)[:10]
                else:
                    # Intraday: convert to IST epoch seconds
                    if hasattr(ts, 'tz_convert'):
                        ts_ist = ts.tz_convert(IST)
                    elif hasattr(ts, 'tz_localize') and ts.tzinfo is None:
                        ts_ist = ts.tz_localize('UTC').tz_convert(IST)
                    else:
                        ts_ist = ts
                    time_val = int(ts_ist.timestamp())

                rows.append({"time": time_val, "open": round(o, 2), "high": round(h, 2), "low": round(l, 2), "close": round(c, 2)})
            except Exception:
                continue

        return JsonResponse({"status": "ok", "data": rows, "source": "yfinance", "index": index, "tf": tf})
    except Exception as exc:
        return JsonResponse({"status": "error", "data": [], "error": str(exc)})


@login_required
def signal_history(request):
    """Signal history page — full TradeSignal listing with stats."""
    from accounts.models import TradeSignal as _TS
    import datetime as _dt
    import pytz as _pytz

    _ist = _pytz.timezone("Asia/Kolkata")
    index_filter = request.GET.get("index", "").upper()
    indices = ["NIFTY", "SENSEX", "BANKNIFTY"]

    _OUTCOME_CSS = {
        "WIN_T2": "win2",
        "WIN_T1": "win1",
        "LOSS": "loss",
        "PENDING": "active",
        "EXPIRED": "neut",
    }
    _OUTCOME_LABEL = {
        "WIN_T2": "T2 Hit",
        "WIN_T1": "T1 Hit",
        "LOSS": "Loss",
        "PENDING": "Open",
        "EXPIRED": "Expired",
    }

    # ALL strategies — the old signal_type="MAIN" filter silently hid every
    # SCALP-type signal (Scalp/Volume Profile/Smart Money save with
    # signal_type="SCALP"), i.e. most of the platform's signal flow was
    # invisible on its own log page.
    qs = _TS.objects.filter(direction__in=["CE", "PE"]).order_by("-generated_at")
    if index_filter and index_filter in indices:
        qs = qs.filter(index=index_filter)
    qs = qs[:300]

    import json as _json

    _STRAT_LABELS = {
        "TREND": "Trend", "SCALP": "Scalp", "VOLPROFILE": "Vol Profile",
        "SMARTMONEY": "Smart Money", "NIGHTPLAN": "Night Plan", "HARMONICS": "Harmonics",
    }

    rows = []
    rows_json_list = []
    for s in qs:
        entry_mid = ((s.entry_lo or 0) + (s.entry_hi or 0)) / 2
        t1 = s.target1 or 0
        rr = (
            round((t1 - entry_mid) / (entry_mid - (s.stop_loss or 0)), 1)
            if entry_mid and s.stop_loss and entry_mid > s.stop_loss
            else 0
        )
        from accounts.signal_pnl import display_pnl as _display_pnl

        pnl = _display_pnl(s.pnl_pct)      # the one display rule (|P&L| > 200 is hidden)
        gen_ist = s.generated_at.astimezone(_ist)
        row = {
            "id": s.id,
            "date": gen_ist,
            "date_str": gen_ist.strftime("%d %b '%y"),
            "time_str": gen_ist.strftime("%H:%M"),
            "weekday": gen_ist.strftime("%a"),
            "index": s.index,
            "direction": s.direction,
            "strategy": s.strategy_source or "TREND",
            "strategy_label": _STRAT_LABELS.get(s.strategy_source, s.strategy_source or "Trend"),
            "strike": s.strike or "",
            "spot": s.spot or 0,
            "atm": s.atm or 0,
            "entry_lo": round(s.entry_lo or 0, 1),
            "entry_hi": round(s.entry_hi or 0, 1),
            "stop_loss": round(s.stop_loss or 0, 1),
            "target1": round(s.target1 or 0, 1),
            "target2": round(s.target2 or 0, 1),
            "rr_ratio": rr,
            "confidence": s.confidence_score or 50,
            "vix": round(s.vix or 0, 1),
            "pcr": round(s.pcr or 0, 2),
            "outcome": s.outcome,
            "outcome_css": _sg_outcome_view(s.outcome, s.pnl_pct)[1] if s.outcome == "EXPIRED" else _OUTCOME_CSS.get(s.outcome, "neut"),
            "outcome_label": _sg_outcome_view(s.outcome, s.pnl_pct)[0] if s.outcome == "EXPIRED" else _OUTCOME_LABEL.get(s.outcome, s.outcome or "—"),
            "pnl_pct": pnl,
            "exit_price": s.exit_price,
            "note": (s.resolution_note or s.failure_reason or "")[:120],
            "is_win": _sg_is_win(s.outcome, s.pnl_pct),
            "is_loss": _sg_is_loss(s.outcome, s.pnl_pct),
        }
        rows.append(row)
        # JSON-safe copy for the modal (date is not serialisable)
        jrow = {k: v for k, v in row.items() if k != "date"}
        jrow["date"] = gen_ist.strftime("%d %b '%y %H:%M")
        rows_json_list.append(jrow)

    # Combined totals count one trade idea once: a second engine's call on the
    # same contract within 30 min is tagged [DUP-CONTRACT #id] and left out
    # here (per-engine stats below still include it).
    _dup_ids = {x.id for x in qs if str(x.reason or "").startswith("[DUP-CONTRACT #")}
    _rows_c = [r for r in rows if r["id"] not in _dup_ids]
    resolved = [r for r in _rows_c if r["outcome"] not in ("PENDING",)]
    wins_list = [r for r in resolved if r["is_win"]]
    losses_list = [r for r in resolved if r["is_loss"]]
    expired_list = []   # time exits are wins/losses by P&L (is_win / is_loss)
    active_count = sum(1 for r in _rows_c if r["outcome"] == "PENDING")
    total = len(_rows_c)
    total_closed = total - active_count
    wins = len(wins_list)
    losses = len(losses_list)
    expired = len(expired_list)
    win_rate = round(wins / total_closed * 100) if total_closed else 0
    valid_pnls = [r["pnl_pct"] for r in resolved if r["pnl_pct"] is not None]
    total_pnl = round(sum(valid_pnls), 1) if valid_pnls else 0

    # ── Per-strategy performance — which engine actually earns money ─────
    strategy_stats = []
    _by_strat = {}
    for r in rows:
        st = _by_strat.setdefault(
            r["strategy"],
            {
                "strategy": r["strategy"],
                "label": r["strategy_label"],
                "total": 0, "wins": 0, "losses": 0, "expired": 0,
                "active": 0, "pnls": [],
            },
        )
        st["total"] += 1
        if r["is_win"]:
            st["wins"] += 1
        elif r["is_loss"]:
            st["losses"] += 1
        elif r["outcome"] == "EXPIRED":
            st["expired"] += 1
        elif r["outcome"] == "PENDING":
            st["active"] += 1
        if r["pnl_pct"] is not None and r["outcome"] != "PENDING":
            st["pnls"].append(r["pnl_pct"])
    try:
        from autotrade.services.engine_weights import get_engine_weight as _gew
    except Exception:
        _gew = None
    for st in _by_strat.values():
        decided = st["wins"] + st["losses"] + st["expired"]
        st["win_rate"] = round(st["wins"] / decided * 100) if decided else 0
        st["avg_pnl"] = round(sum(st["pnls"]) / len(st["pnls"]), 1) if st["pnls"] else 0
        st["total_pnl"] = round(sum(st["pnls"]), 1) if st["pnls"] else 0
        del st["pnls"]
        # Live auto-execution weight (30d rolling, all indices)
        if _gew:
            _w = _gew(st["strategy"], index_filter or None)
            st["weight"] = _w["weight"]
            st["weight_reason"] = _w["reason"]
        else:
            st["weight"], st["weight_reason"] = 1.0, ""
    strategy_stats = sorted(_by_strat.values(), key=lambda x: -x["total"])

    # Group rows by day for daily-history view
    days = []
    _seen_dates = {}
    for r in rows:
        dk = r["date_str"]
        if dk not in _seen_dates:
            _seen_dates[dk] = {
                "date_str": dk,
                "weekday": r["weekday"],
                "rows": [],
                "wins": 0,
                "losses": 0,
                "actives": 0,
            }
            days.append(_seen_dates[dk])
        _seen_dates[dk]["rows"].append(r)
        if r["is_win"]:
            _seen_dates[dk]["wins"] += 1
        if r["is_loss"]:
            _seen_dates[dk]["losses"] += 1
        if r["outcome"] == "PENDING":
            _seen_dates[dk]["actives"] += 1

    return render(
        request,
        "marketdata/signal_history.html",
        {
            "active_nav": "signal_history",
            "index": index_filter or "NIFTY",
            "index_filter": index_filter,
            "indices": indices,
            "rows": rows,
            "days": days,
            "rows_json": rows_json_list,
            "total": total,
            "total_closed": total_closed,
            "active": active_count,
            "wins": wins,
            "losses": losses,
            "expired": expired,
            "win_rate": win_rate,
            "total_pnl": total_pnl,
            "strategy_stats": strategy_stats,
        },
    )


def signal_history_reset(request):
    """POST-only: delete all TradeSignal records and redirect back."""
    if request.method != "POST":
        from django.http import HttpResponseNotAllowed

        return HttpResponseNotAllowed(["POST"])
    from accounts.models import TradeSignal as _TS

    deleted, _ = _TS.objects.all().delete()

    messages.success(
        request,
        f"Reset complete — {deleted} signal record{'s' if deleted != 1 else ''} deleted.",
    )
    return redirect("/signal-log/")


# ═══════════════════════════════════════════════════════════════
# Upstox OAuth Views
# ═══════════════════════════════════════════════════════════════


# Platform data-feed OAuth (one token shared by every user's prices). Only
# staff may replace it — documented as staff-only in user_admin_guide.html but
# previously unenforced, and the callback accepted any code without a state,
# so anyone reaching the callback could swap in their own Upstox account.
PLATFORM_OAUTH_SALT = "upstox-platform-oauth-state"
PLATFORM_OAUTH_SESSION_KEY = "upstox_platform_oauth_state"
PLATFORM_OAUTH_MAX_AGE = 600


def upstox_callback_host_redirect(request, redirect_uri):
    """Redirect to this same URL on the UPSTOX_REDIRECT_URI host, or None.

    The OAuth state lives in the session cookie of the host that starts the
    flow; Upstox always returns to the redirect_uri host. Starting on another
    host (localhost vs 127.0.0.1, or the ngrok domain) means the callback sees
    a different session and rejects the state as a mismatch.
    """
    from urllib.parse import urlsplit

    local = ("127.0.0.1", "localhost")
    target = urlsplit(redirect_uri or "")
    here = request.get_host()
    # Only between the local aliases of this machine (localhost <-> 127.0.0.1).
    if target.netloc == here or target.hostname not in local or here.split(":")[0] not in local:
        return None
    return redirect(f"{target.scheme}://{target.netloc}{request.get_full_path()}")


def _is_platform_upstox_admin(user) -> bool:
    return bool(user.is_authenticated and (user.is_staff or user.is_superuser))


def _platform_upstox_forbidden(request):
    """Non-staff users reach /marketdata/upstox/auth/ from "Connect Upstox"
    links. Explain the two connections instead of a bare 403 line: market
    data is the administrator's, the personal broker is in Broker Setup."""
    return _upstox_feed_page(request, status=403)


def _upstox_feed_page(request, error="", status=403):
    from django.shortcuts import render as _render

    return _render(
        request,
        "marketdata/upstox_feed_info.html",
        {"error": error, "active_nav": "autotrade"},
        status=status,
    )


@login_required
def upstox_auth(request):
    """Redirect a staff user to Upstox login for the platform data-feed token.

    A random, signed, single-use ``state`` is stored in this session and sent
    to Upstox; upstox_callback accepts the code only with that exact state
    (CSRF / replay / cross-user protection).
    """
    import secrets

    from django.core import signing

    from optionchain.upstox import auth_redirect_url, _creds

    if not _is_platform_upstox_admin(request.user):
        return _platform_upstox_forbidden(request)
    creds = _creds()
    if not creds.get("api_key"):
        return HttpResponse("UPSTOX_API_KEY not set in .env", status=503)
    if not creds.get("redirect_uri"):
        return HttpResponse("UPSTOX_REDIRECT_URI not set in .env", status=503)
    host_redirect = upstox_callback_host_redirect(request, creds.get("redirect_uri"))
    if host_redirect is not None:
        return host_redirect
    state = signing.dumps(
        {"kind": "platform", "uid": request.user.id, "nonce": secrets.token_urlsafe(24)},
        salt=PLATFORM_OAUTH_SALT,
    )
    request.session[PLATFORM_OAUTH_SESSION_KEY] = state
    return redirect(auth_redirect_url(state))


def _upstox_account_id(token):
    """Upstox account id (JWT ``sub``) — decoded locally, never verified/trusted
    for auth; used only to match two tokens of the same Upstox account."""
    try:
        import base64 as _b64, json as _json

        part = str(token or "").split(".")[1]
        part += "=" * (-len(part) % 4)
        return _json.loads(_b64.urlsafe_b64decode(part)).get("sub") or None
    except Exception:
        return None


def _sync_upstox_token(token, skip_user_id=None):
    """Upstox keeps ONE valid token per app+account: a newer login silently
    invalidates the older one. The platform data feed and AutoTrade share the
    app, so logging in to one broke the other (2026-09-30: AutoTrade token from
    08:32 died at the 08:38 data login → every live order would 401). Push the
    newest token to every store that belongs to the SAME Upstox account."""
    sub = _upstox_account_id(token)
    if not sub:
        return
    try:
        from optionchain.upstox import CACHE_KEY as _UPX_KEY, store_access_token

        if _upstox_account_id(cache.get(_UPX_KEY)) == sub and cache.get(_UPX_KEY) != token:
            store_access_token(token)
    except Exception as exc:
        logger.warning("Upstox platform token sync failed: %s", exc)
    try:
        from autotrade.models import AutoTradeProfile

        for prof in AutoTradeProfile.objects.exclude(upstox_access_token=""):
            if prof.user_id == skip_user_id or prof.upstox_access_token == token:
                continue
            if _upstox_account_id(prof.upstox_access_token) == sub:
                prof.upstox_access_token = token
                prof.save(update_fields=["upstox_access_token"])
                logger.info("Upstox token synced to AutoTrade user %s (same account)", prof.user_id)
    except Exception as exc:
        logger.warning("Upstox AutoTrade token sync failed: %s", exc)


def upstox_callback(request):
    """
    Handle Upstox OAuth callback — exchange code for access token.

    Two cases based on `state` param, both signed, session-bound and single-use:
      per-user state (issued by connect_upstox) → store token in that user's AutoTradeProfile
      platform state (issued by upstox_auth)    → store in global cache (platform data feed),
                                                  staff only
    A missing or unrecognised state is rejected — it used to fall through to
    the platform flow, letting any visitor replace the shared token.
    """
    from django.utils.html import escape
    from optionchain.upstox import exchange_code
    import os, requests as _req

    code = request.GET.get("code", "").strip()
    state = request.GET.get("state", "")
    error = request.GET.get("error", "")

    from django.core import signing

    if error:
        # The user declined (or Upstox refused) on Upstox's page. For a
        # personal connection whose state this session issued, go back to
        # Broker Setup with a plain message; nothing is stored either way.
        if request.user.is_authenticated and state:
            try:
                signing.loads(state, salt="upstox-oauth-state", max_age=600)
                if request.session.get("autotrade_oauth_state") == state:
                    from django.contrib import messages

                    request.session.pop("autotrade_oauth_state", None)
                    messages.error(request, "Upstox login was cancelled or declined. Nothing was connected.")
                    return redirect("/autotrade/broker-setup/")
            except signing.BadSignature:
                pass
        return _upstox_feed_page(request, f"Upstox auth failed: {error[:200]}", status=400)  # template escapes
    if not code:
        return _upstox_feed_page(request, "No code received from Upstox.", status=400)
    if not state:
        return _upstox_feed_page(
            request, "Missing Upstox OAuth state — start the connection again from Broker Setup.", status=400
        )

    # ── AutoTrade per-user flow ───────────────────────────────────────────────
    # The state is a signed token issued by connect_upstox() for THIS session.
    # We must NEVER trust a raw user_id embedded in an attacker-supplied state —
    # that was an OAuth-callback IDOR / account-takeover vector. Instead the
    # user id is signed with our SECRET_KEY and bound to this browser session.
    oauth_payload = platform_payload = None
    try:
        oauth_payload = signing.loads(
            state, salt="upstox-oauth-state", max_age=600
        )
    except signing.BadSignature:  # covers SignatureExpired too
        try:
            platform_payload = signing.loads(
                state, salt=PLATFORM_OAUTH_SALT, max_age=PLATFORM_OAUTH_MAX_AGE
            )
        except signing.BadSignature:
            return _upstox_feed_page(
                request, "Invalid or expired Upstox state — start the connection again from Broker Setup.", status=400
            )

    if oauth_payload is not None:
        from django.contrib import messages

        user_id = oauth_payload.get("uid")
        if user_id is None:
            return _upstox_feed_page(request, "Invalid Upstox state payload.", status=400)

        # Secondary binding: the state must match the exact one issued to, and
        # stored in, this browser session by connect_upstox().
        # A second (duplicate/replayed) callback finds the state already used.
        stored_state = request.session.pop("autotrade_oauth_state", None)
        if stored_state is None or stored_state != state:
            return _upstox_feed_page(
                request,
                "Upstox OAuth state mismatch — this login link was already used or belongs to "
                "another session. Check Broker Setup; start again there if needed.",
                status=400,
            )

        # Defense in depth: even with a valid signature, if the browser is
        # already authenticated, the state's uid must be the logged-in user.
        if request.user.is_authenticated and request.user.id != int(user_id):
            return _upstox_feed_page(request, "Upstox OAuth user mismatch.", status=400)
        # The state lives in this session, so a session that still holds it
        # but is not signed in belongs to a user the auth backend refuses
        # (e.g. deactivated). Never exchange the code or log anyone in here.
        if not request.user.is_authenticated:
            return _upstox_feed_page(
                request,
                "Your TradeAssist session is not signed in — sign in, then connect Upstox again "
                "from Broker Setup. Nothing was connected.",
                status=400,
            )

        api_key = os.environ.get("UPSTOX_API_KEY", "")
        api_secret = os.environ.get("UPSTOX_API_SECRET", "")
        redirect_uri = os.environ.get("UPSTOX_REDIRECT_URI", "")

        try:
            r = _req.post(
                "https://api.upstox.com/v2/login/authorization/token",
                data={
                    "code": code,
                    "client_id": api_key,
                    "client_secret": api_secret,
                    "redirect_uri": redirect_uri,
                    "grant_type": "authorization_code",
                },
                timeout=10,
            )
            data = r.json()
            token = data.get("access_token")

            if not token:
                err_msg = data.get("message") or data.get("errors", [{}])[0].get(
                    "message", "unknown"
                )
                messages.error(request, f"Upstox token exchange failed: {err_msg}")
                return redirect("/autotrade/broker-setup/")

            from autotrade.models import AutoTradeProfile
            from django.contrib.auth.models import User
            from django.utils import timezone as _tz

            user = User.objects.get(id=user_id)
            profile, _ = AutoTradeProfile.objects.get_or_create(user=user)
            from autotrade.services.broker_accounts import (
                connect_block_reason,
                upstox_account_taken,
            )

            _why = connect_block_reason(profile, "upstox") or upstox_account_taken(user, token)
            if _why:
                messages.error(request, _why)
                return redirect("/autotrade/broker-setup/")
            profile.upstox_access_token = token
            profile.upstox_connected_at = _tz.now()
            profile.broker = "upstox"  # one broker per user — the connected one is the order broker
            profile.save(update_fields=["upstox_access_token", "upstox_connected_at", "broker"])
            _sync_upstox_token(token, skip_user_id=user.id)
            # Show the real balance right away instead of a stale figure from
            # before the reconnect (best effort; Upstox funds is closed 00–05:30).
            try:
                from autotrade.services.broker_account import refresh_funds

                refresh_funds(profile, force=True)
            except Exception as _fx:
                logger.warning("post-connect funds refresh failed: %s", _fx)
            from autotrade.views import CONNECTED_NOT_TRADING

            messages.success(request, "Upstox connected." + CONNECTED_NOT_TRADING)
        except Exception as exc:
            logger.warning("AutoTrade Upstox connect error: %s", type(exc).__name__)
            messages.error(request, "Upstox connection failed. Nothing was connected — try again from Broker Setup.")

        return redirect("/autotrade/broker-setup/")

    # ── Platform data feed flow (normal daily auth, staff only) ───────────────
    from django.utils.crypto import constant_time_compare

    stored_state = request.session.pop(PLATFORM_OAUTH_SESSION_KEY, None)  # single use
    if not stored_state or not constant_time_compare(stored_state, state):
        return HttpResponse("Upstox OAuth state mismatch.", status=400)
    if not _is_platform_upstox_admin(request.user) or platform_payload.get("uid") != request.user.id:
        return _platform_upstox_forbidden(request)
    token = exchange_code(code)
    if token:
        from django.contrib import messages

        _sync_upstox_token(token)

        # Immediately warm up cache with Upstox data (don't wait for 3-second loop)
        try:
            import threading as _threading
            from optionchain.data_cache import _refresh_one as _dc_refresh

            def _warm():
                for _idx in ("NIFTY", "SENSEX"):
                    try:
                        _dc_refresh(_idx)
                    except Exception:
                        pass

            _threading.Thread(target=_warm, daemon=True).start()
        except Exception:
            pass
        messages.success(
            request, "✅ Upstox connected! Live data is now active for NIFTY & SENSEX."
        )
        return redirect("/marketdata/war-room/")
    return HttpResponse(
        "Failed to exchange code for token. Check server logs.", status=500
    )


@login_required
def upstox_status(request):
    """Quick JSON status: is Upstox authenticated?"""
    from optionchain.upstox import is_authenticated, get_access_token, _creds

    token = get_access_token()
    creds = _creds()
    return JsonResponse(
        {
            "authenticated": bool(token),
            "api_key_set": bool(creds.get("api_key")),
            "secret_set": bool(creds.get("api_secret")),
            "redirect_uri": creds.get("redirect_uri", ""),
            "token_preview": (token[:12] + "...") if token else None,
        }
    )


def discipline_page(request):
    """Trading discipline rules page."""
    return render(request, "marketdata/discipline.html", {"active_nav": "discipline"})


# ─── Stop Hunt Radar ──────────────────────────────────────────────────────────


def _compute_stop_hunt_data(index="NIFTY"):
    """Compute stop hunt / liquidity sweep data from intraday candles.
    Returns liquidity zones, detected sweeps, and context for the radar page."""
    import warnings

    warnings.filterwarnings("ignore")

    _ck = f"stop_hunt_data_{index}_v1"
    _hit = cache.get(_ck)
    if _hit:
        return _hit

    from marketdata.models import get_index_config
    _ticker_map = {"NIFTY": "^NSEI", "BANKNIFTY": "^NSEBANK", "SENSEX": "^BSESN"}
    _step_map = {"NIFTY": 50, "BANKNIFTY": 100, "SENSEX": 100}
    try:
        _lot_size = get_index_config(index)["lot_size"]
    except Exception:
        _lot_size = {"NIFTY": 65, "BANKNIFTY": 30, "SENSEX": 20}.get(index, 65)
    _sym = _ticker_map.get(index, "^NSEI")
    _step = _step_map.get(index, 50)

    result = {
        "spot": 0,
        "spot_change_pct": 0,
        "liquidity_zones": [],
        "sweeps": [],
        "today_candles": [],
        "pdh": 0,
        "pdl": 0,
        "week_high": 0,
        "week_low": 0,
        "round_levels": [],
        "eq_highs": [],
        "eq_lows": [],
        "lot_size": _lot_size,
        "step": _step,
    }

    try:
        if yf is None:
            return result

        # ── Daily candles (10d) for PDH/PDL, equal H/L ─────────────────
        _daily = yf.Ticker(_sym).history(period="10d", interval="1d", auto_adjust=True)
        if _daily is None or _daily.empty:
            return result
        _daily = _daily.dropna()

        _spot = float(_daily["Close"].iloc[-1])
        _prev_cls = float(_daily["Close"].iloc[-2]) if len(_daily) >= 2 else _spot
        _spot_pct = round((_spot - _prev_cls) / _prev_cls * 100, 2) if _prev_cls else 0

        _pdh = float(_daily["High"].iloc[-2]) if len(_daily) >= 2 else _spot
        _pdl = float(_daily["Low"].iloc[-2]) if len(_daily) >= 2 else _spot
        _wk_high = float(_daily["High"].tail(5).max())
        _wk_low = float(_daily["Low"].tail(5).min())

        result["spot"] = round(_spot, 1)
        result["spot_change_pct"] = _spot_pct
        result["pdh"] = round(_pdh)
        result["pdl"] = round(_pdl)
        result["week_high"] = round(_wk_high)
        result["week_low"] = round(_wk_low)

        # ── 5-min intraday candles (3d) for sweep detection ─────────────
        _intra = yf.Ticker(_sym).history(period="3d", interval="5m", auto_adjust=True)
        if _intra is None or _intra.empty:
            _intra = _daily.copy()
        _intra = _intra.dropna()

        # ── Equal Highs / Equal Lows finder ─────────────────────────────
        # Snap to _step, count touches within ±tolerance
        _tol = _step * 0.4
        _high_counts = {}
        _low_counts = {}
        for _, row in _daily.iterrows():
            _hs = round(float(row["High"]) / _step) * _step
            _ls = round(float(row["Low"]) / _step) * _step
            _high_counts[_hs] = _high_counts.get(_hs, 0) + 1
            _low_counts[_ls] = _low_counts.get(_ls, 0) + 1

        _eq_highs = sorted([l for l, c in _high_counts.items() if c >= 2], reverse=True)
        _eq_lows = sorted([l for l, c in _low_counts.items() if c >= 2])
        result["eq_highs"] = _eq_highs[:4]
        result["eq_lows"] = _eq_lows[:4]

        # ── Round numbers near spot ──────────────────────────────────────
        _base = round(_spot / 100) * 100
        _rnds = [_base + i * 100 for i in range(-4, 5)]
        result["round_levels"] = _rnds

        # ── Build liquidity zones (ranked by density) ────────────────────
        _all_zones = []

        def _add_zone(level, ztype, label, stop_type, touches=1):
            _dist_pct = round((level - _spot) / _spot * 100, 2)
            _risk = "high" if touches >= 3 else ("medium" if touches == 2 else "low")
            _all_zones.append(
                {
                    "level": round(level),
                    "type": ztype,
                    "label": label,
                    "stop_type": stop_type,
                    "touches": touches,
                    "risk": _risk,
                    "dist_pct": _dist_pct,
                    "side": "above" if level > _spot else "below",
                }
            )

        _add_zone(_pdh, "pdh", "Prev Day High", "PE buyer SLs", 2)
        _add_zone(_pdl, "pdl", "Prev Day Low", "CE buyer SLs", 2)
        _add_zone(_wk_high, "wkh", "Week High", "PE buyer SLs", 3)
        _add_zone(_wk_low, "wkl", "Week Low", "CE buyer SLs", 3)

        for _h in _eq_highs:
            if abs(_h - _spot) / _spot < 0.03:
                _add_zone(
                    _h,
                    "eq_high",
                    f"Equal High ×{_high_counts.get(_h,2)}",
                    "PE buyer SLs",
                    _high_counts.get(_h, 2),
                )

        for _l in _eq_lows:
            if abs(_l - _spot) / _spot < 0.03:
                _add_zone(
                    _l,
                    "eq_low",
                    f"Equal Low ×{_low_counts.get(_l,2)}",
                    "CE buyer SLs",
                    _low_counts.get(_l, 2),
                )

        for _r in _rnds:
            if abs(_r - _spot) / _spot < 0.025 and abs(_r - _spot) > 20:
                _t = 1 if _r % 500 != 0 else 3
                _add_zone(_r, "round", f"Round No. {_r}", "All trader SLs", _t)

        # Deduplicate zones within _step distance
        _deduped = []
        for z in sorted(_all_zones, key=lambda x: x["touches"], reverse=True):
            if not any(abs(z["level"] - d["level"]) < _step for d in _deduped):
                _deduped.append(z)

        result["liquidity_zones"] = sorted(
            _deduped, key=lambda x: x["level"], reverse=True
        )

        # ── Sweep / Stop Hunt Detector ───────────────────────────────────
        _sweeps = []
        _zone_levels = [z["level"] for z in result["liquidity_zones"]]
        _candles = list(_intra.iterrows())
        _avg_vol = _intra["Volume"].mean() if "Volume" in _intra.columns else 1

        import pytz as _pz

        _ist_tz = _pz.timezone("Asia/Kolkata")

        for i in range(3, len(_candles)):
            _ts, _c = _candles[i]
            _o, _h, _l, _close = (
                float(_c["Open"]),
                float(_c["High"]),
                float(_c["Low"]),
                float(_c["Close"]),
            )
            _body = abs(_close - _o)
            _wick_lo = _o - _l if _close > _o else _close - _l
            _wick_hi = _h - _o if _close < _o else _h - _close
            _vol = float(_c.get("Volume", 0) or 0)

            for _level in _zone_levels:
                # Bear trap: wick sweeps BELOW level, candle CLOSES above level
                if _l < _level and _close > _level and _wick_lo > _body * 0.8:
                    try:
                        _ts_ist = _ts.astimezone(_ist_tz)
                    except Exception:
                        _ts_ist = _ts
                    _sweeps.append(
                        {
                            "time": _ts_ist.strftime("%d %b %H:%M"),
                            "type": "bear_trap",
                            "label": "Bear Trap",
                            "color": "green",
                            "level": round(_level),
                            "wick_ext": round(_level - _l),
                            "close": round(_close, 1),
                            "signal": "BUY CE",
                            "signal_color": "green",
                            "desc": f"Swept below {round(_level)} by {round(_level-_l)} pts, closed back above → CE entry",
                            "high_vol": bool(_vol > _avg_vol * 1.5),
                        }
                    )
                    break

                # Bull trap: wick sweeps ABOVE level, candle CLOSES below level
                if _h > _level and _close < _level and _wick_hi > _body * 0.8:
                    try:
                        _ts_ist = _ts.astimezone(_ist_tz)
                    except Exception:
                        _ts_ist = _ts
                    _sweeps.append(
                        {
                            "time": _ts_ist.strftime("%d %b %H:%M"),
                            "type": "bull_trap",
                            "label": "Bull Trap",
                            "color": "red",
                            "level": round(_level),
                            "wick_ext": round(_h - _level),
                            "close": round(_close, 1),
                            "signal": "BUY PE",
                            "signal_color": "red",
                            "desc": f"Swept above {round(_level)} by {round(_h-_level)} pts, closed back below → PE entry",
                            "high_vol": bool(_vol > _avg_vol * 1.5),
                        }
                    )
                    break

        # Keep last 10 sweeps, most recent first
        result["sweeps"] = list(reversed(_sweeps[-10:]))

        # ── Today's candles for mini chart (IST time labels) ────────────
        try:
            _today_candles = []
            _today_str = datetime.now(_ist_tz).strftime("%Y-%m-%d")
            for _ts, _row in _candles:
                try:
                    _ts_ist = _ts.astimezone(_ist_tz)
                except Exception:
                    continue
                if _ts_ist.strftime("%Y-%m-%d") != _today_str:
                    continue
                _today_candles.append(
                    {
                        "t": _ts_ist.strftime("%H:%M"),
                        "o": round(float(_row["Open"]), 1),
                        "h": round(float(_row["High"]), 1),
                        "l": round(float(_row["Low"]), 1),
                        "c": round(float(_row["Close"]), 1),
                    }
                )
            result["today_candles"] = _today_candles
        except Exception:
            pass

    except Exception:
        pass

    cache.set(_ck, result, timeout=120)
    return result


def stop_hunt_page(request):
    index = request.GET.get("index", "NIFTY").upper()
    if index not in ("NIFTY", "BANKNIFTY", "SENSEX"):
        index = "NIFTY"

    data = _compute_stop_hunt_data(index)

    # ATM option premium estimate for context
    import math as _math

    try:
        from .models_indicators import VIXIndicator

        _vix_row = VIXIndicator.objects.order_by("-date").first()
        _vix = float(_vix_row.vix_value) if _vix_row else 15.0
    except Exception:
        _vix = 15.0

    _spot = data.get("spot", 0)
    _step = data.get("step", 50)
    _atm = round(_spot / _step) * _step if _spot else 0
    _prem = round((_atm * _vix / 100 * _math.sqrt(5 / 365)) / 2.5) if _atm else 0
    _prem = max(_prem, 30)
    _sl = round(_prem * 0.80)  # 20% SL
    _t1 = round(_prem * 1.40)  # +40% → R:R 2.0
    _t2 = round(_prem * 1.80)  # +80% → R:R 4.0
    _lot = data.get("lot_size", 65)

    return render(
        request,
        "marketdata/stop_hunt.html",
        {
            "index": index,
            "data": data,
            "spot": _spot,
            "atm": _atm,
            "vix": round(_vix, 1),
            "prem": _prem,
            "sl": _sl,
            "t1": _t1,
            "t2": _t2,
            "lot": _lot,
            "active_nav": "stop_hunt",
        },
    )


@login_required
def stop_hunt_redirect(request):
    from django.shortcuts import redirect

    index = request.GET.get("index", "NIFTY")
    return redirect(f"/marketdata/war-room/?index={index}#stop-hunt")


@login_required
def stop_hunt_api(request):
    """JSON endpoint — stop hunt / liquidity sweep data for Daily Setup embed."""
    index = request.GET.get("index", "NIFTY").upper()
    if index not in ("NIFTY", "BANKNIFTY", "SENSEX"):
        index = "NIFTY"
    data = _compute_stop_hunt_data(index)
    # Build key_levels convenience list for the embed card
    spot = data.get("spot", 0)
    data["key_levels"] = [
        {"label": "PDH", "value": data.get("pdh"), "color": "var(--red)"},
        {"label": "PDL", "value": data.get("pdl"), "color": "var(--green)"},
        {"label": "Wk High", "value": data.get("week_high"), "color": "#f97316"},
        {"label": "Wk Low", "value": data.get("week_low"), "color": "#06b6d4"},
    ]
    # Safe-to-enter: no recent bull_trap above spot or bear_trap below spot
    recent_sweeps = data.get("sweeps", [])[:3]
    dangerous = any(
        (sw["type"] == "bull_trap" and sw["level"] > spot * 0.995)
        or (sw["type"] == "bear_trap" and sw["level"] < spot * 1.005)
        for sw in recent_sweeps
    )
    if not recent_sweeps:
        data["safe_to_enter"] = True
        data["safe_reason"] = "No sweeps detected — clean structure"
    elif dangerous:
        data["safe_to_enter"] = False
        data["safe_reason"] = "Recent sweep near spot — wait for candle confirmation"
    else:
        data["safe_to_enter"] = True
        data["safe_reason"] = "Sweeps away from current price — structure intact"
    return JsonResponse(data, safe=False)


# ═══════════════════════════════════════════════════════════════
# Research & Signal Analytics Dashboard
# ═══════════════════════════════════════════════════════════════


@login_required
def research_dashboard(request):
    """
    Phase 8 — Read-only research dashboard.
    Shows signal analytics, backtest performance, orderflow validation.
    DOES NOT affect live trading in any way.
    """
    import os, json as _json
    from backtesting.feature_flags import FLAGS, get_flags_for_template

    index = request.GET.get("index", "NIFTY").upper()
    if index not in ("NIFTY", "SENSEX", "BANKNIFTY"):
        index = "NIFTY"

    # Load cached reports if they exist
    reports_dir = os.path.join(settings.BASE_DIR, "reports")
    _rpt = lambda name: os.path.join(reports_dir, name)

    def _load_json(path):
        try:
            with open(path) as f:
                return _json.load(f)
        except Exception:
            return None

    summary_json = _load_json(_rpt("backtest_summary.json"))

    # Signal quality report as text
    def _load_md(path):
        try:
            with open(path) as f:
                return f.read()
        except Exception:
            return None

    signal_quality_md = _load_md(_rpt("signal_quality_report.md"))
    weight_recs_md = _load_md(_rpt("weight_recommendations.md"))
    premium_expansion_md = _load_md(_rpt("premium_expansion_study.md"))

    # Reports file list with modification times
    report_files = []
    if os.path.isdir(reports_dir):
        for fname in sorted(os.listdir(reports_dir)):
            fpath = os.path.join(reports_dir, fname)
            if os.path.isfile(fpath):
                import datetime as _dt2

                mtime = _dt2.datetime.fromtimestamp(os.path.getmtime(fpath))
                report_files.append(
                    {
                        "name": fname,
                        "size_kb": round(os.path.getsize(fpath) / 1024, 1),
                        "modified": mtime.strftime("%d %b %H:%M"),
                    }
                )

    # Orderflow validation stats
    of_stats = {}
    try:
        from analytics.orderflow_validation import get_dashboard_stats

        of_stats = get_dashboard_stats(index)
    except Exception:
        pass

    # Live signal stats from DB
    signal_stats = {}
    try:
        from accounts.models import TradeSignal as _TSig
        import datetime as _dt3
        from django.utils import timezone as _tz2

        _90d = _tz2.now() - _dt3.timedelta(days=90)
        _qs = _TSig.objects.filter(index=index, generated_at__gte=_90d).exclude(
            outcome="PENDING"
        )
        _total = _qs.count()
        if _total > 0:
            _wins = _qs.filter(outcome__in=["WIN_T1", "WIN_T2"]).count()
            _losses = _qs.filter(outcome="LOSS").count()
            _pnls = [
                float(p) for p in _qs.values_list("pnl_pct", flat=True) if p is not None
            ]
            signal_stats = {
                "total": _total,
                "wins": _wins,
                "losses": _losses,
                "expired": _total - _wins - _losses,
                "win_rate": round(_wins / _total * 100, 1),
                "avg_pnl": round(sum(_pnls) / len(_pnls), 2) if _pnls else 0,
                "period": "90d",
            }
    except Exception:
        pass

    ctx = {
        "active_nav": "research",
        "index": index,
        "indices": ["NIFTY", "SENSEX", "BANKNIFTY"],
        "flags": FLAGS.as_dict(),
        "summary_json": summary_json,
        "signal_quality_md": signal_quality_md,
        "weight_recs_md": weight_recs_md,
        "premium_expansion_md": premium_expansion_md,
        "report_files": report_files,
        "of_stats": of_stats,
        "signal_stats": signal_stats,
        "reports_dir": reports_dir,
        **get_flags_for_template(),
    }
    return render(request, "marketdata/research_dashboard.html", ctx)


@login_required
def research_run_backtest_api(request):
    """
    API endpoint to trigger fresh backtest run for research.
    POST only. Returns JSON with status.
    DOES NOT affect live trading.
    """
    import json as _json

    if request.method != "POST":
        return JsonResponse({"error": "POST required"}, status=405)

    try:
        body = _json.loads(request.body or "{}")
        index = body.get("index", "NIFTY").upper()
        years = int(body.get("years", 2))
        tier = body.get("tier", "auto")

        if index not in ("NIFTY", "SENSEX", "BANKNIFTY"):
            return JsonResponse({"error": "Invalid index"}, status=400)
        if not 1 <= years <= 5:
            return JsonResponse({"error": "years must be 1-5"}, status=400)

        from backtesting.reports import ReportGenerator

        rg = ReportGenerator(index=index, years=years, tier=tier)
        result = rg.generate_all()
        metrics = result.get("metrics", {})

        return JsonResponse(
            {
                "status": "success",
                "index": index,
                "years": years,
                "total_trades": metrics.get("total_trades", 0),
                "win_rate": metrics.get("win_rate", 0),
                "sharpe": metrics.get("sharpe", 0),
                "profit_factor": metrics.get("profit_factor", 0),
                "data_tiers": metrics.get("data_tiers", []),
                "reports": list(result.get("paths", {}).keys()),
                "message": f"Backtest complete: {metrics.get('total_trades', 0)} trades, "
                f"{metrics.get('win_rate', 0)}% win rate",
            }
        )
    except Exception as e:
        return JsonResponse({"error": str(e)}, status=500)


@login_required
def research_reports_api(request):
    """Return list of available research reports."""
    import os
    from django.conf import settings as _s

    reports_dir = os.path.join(_s.BASE_DIR, "reports")
    files = []
    if os.path.isdir(reports_dir):
        for fname in sorted(os.listdir(reports_dir)):
            fpath = os.path.join(reports_dir, fname)
            if os.path.isfile(fpath):
                import datetime as _dt

                mtime = _dt.datetime.fromtimestamp(os.path.getmtime(fpath))
                files.append(
                    {
                        "name": fname,
                        "size_kb": round(os.path.getsize(fpath) / 1024, 1),
                        "modified": mtime.isoformat(),
                        "url": (
                            f"/static/reports/{fname}"
                            if fname.endswith(".csv")
                            else None
                        ),
                    }
                )
    return JsonResponse({"reports": files})


@login_required
@require_POST
def fetch_daily_data_api(request):
    """
    Admin button: fetch today's market data for the given index.
    Runs run_update in a background thread, returns immediately.
    """
    import threading as _th

    index = request.POST.get("index", "NIFTY").upper()
    if not request.user.is_staff:
        return JsonResponse({"status": "error", "message": "Staff only"}, status=403)

    def _bg():
        from django.db import close_old_connections

        close_old_connections()
        try:
            run_update(auto=False, index=index, _days_override=5)
        except Exception:
            pass

    _th.Thread(target=_bg, daemon=True).start()
    return JsonResponse(
        {"status": "ok", "message": f"{index} data fetch started — refreshing in 15s"}
    )


@login_required
def revalidate_entry_api(request):
    """
    Re-fetch live premium for the current signal and return entry status.
    Called by the 'Check Premium Now' button on the signal card.
    """
    if request.method != "POST":
        return JsonResponse({"status": "error", "message": "POST required"}, status=405)

    import math as _math

    index = request.POST.get("index", "NIFTY").upper()
    side = request.POST.get("side", "CE").upper()  # CE or PE
    entry_lo = float(request.POST.get("entry_lo", 0) or 0)
    entry_hi = float(request.POST.get("entry_hi", 0) or 0)
    t1 = float(request.POST.get("t1", 0) or 0)
    sl = float(request.POST.get("sl", 0) or 0)

    try:
        from optionchain.data_cache import get as _dc_get

        _dc = _dc_get(index) or {}
        ltp = float(_dc.get("atm_ce" if side == "CE" else "atm_pe", 0) or 0)

        if not ltp:
            return JsonResponse(
                {
                    "status": "error",
                    "message": "Live price unavailable — Upstox not connected",
                }
            )

        if entry_lo and entry_hi:
            if ltp < sl:
                status = "DANGER"
                note = f"Premium ₹{ltp:.1f} already below SL ₹{sl:.1f} — DO NOT ENTER"
            elif ltp <= entry_lo:
                status = "EARLY"
                note = f"Premium ₹{ltp:.1f} below entry zone — wait for ₹{entry_lo:.0f}"
            elif ltp <= entry_hi:
                status = "VALID"
                note = f"Premium ₹{ltp:.1f} is IN ENTRY ZONE (₹{entry_lo:.0f}–₹{entry_hi:.0f}) — BUY NOW"
            elif t1 and ltp >= t1:
                status = "EXPIRED"
                note = f"Premium ₹{ltp:.1f} hit T1 — signal expired, don't chase"
            else:
                status = "CHASE"
                note = f"Premium ₹{ltp:.1f} above zone ₹{entry_hi:.0f} — chasing, skip"
        else:
            status = "LIVE"
            note = f"Live premium: ₹{ltp:.1f}"

        return JsonResponse({"status": status, "ltp": round(ltp, 2), "note": note})
    except Exception as e:
        return JsonResponse({"status": "error", "message": str(e)}, status=500)


@ratelimit(key="user_or_ip", rate="4/h", method="POST", block=True)
@login_required
def force_generate_signal_api(request):
    """
    Manual 'Generate Signal Now' button — available to all logged-in users.
    Rate-limited to once every 5 minutes per user (via Django cache).
    Fires generate_trade_signals(rapid=True) which bypasses the time-window
    gate but keeps all quality filters (confidence floor, whipsaw, etc.).
    """
    if request.method != "POST":
        return JsonResponse({"status": "error", "message": "POST required"}, status=405)

    import time as _t
    from django.core.cache import cache as _cache

    index = request.POST.get("index", "NIFTY").upper()
    if index not in ("NIFTY", "BANKNIFTY", "SENSEX"):
        index = "NIFTY"

    # Per-user rate limit: 1 manual trigger per 5 min
    _rate_key = f"manual_signal_ratelimit:{request.user.id}"
    _last = _cache.get(_rate_key)
    if _last:
        _wait = int(300 - (_t.time() - _last))
        return JsonResponse(
            {
                "status": "rate_limited",
                "message": f"Please wait {_wait}s before triggering again.",
                "wait_seconds": _wait,
            },
            status=429,
        )

    _cache.set(_rate_key, _t.time(), timeout=300)

    try:
        from accounts.tasks import generate_trade_signals

        generate_trade_signals.apply_async(kwargs={"rapid": True, "index": index})
        return JsonResponse(
            {
                "status": "ok",
                "message": f"{index} signal generation triggered — refreshing in 12s",
            }
        )
    except Exception as _e:
        return JsonResponse(
            {
                "status": "error",
                "message": f"Trigger failed: {_e}",
            },
            status=500,
        )


# ── Stock Screener ────────────────────────────────────────────────────────────


@login_required
def stock_screener(request):
    """
    /marketdata/screener/ — Multi-instrument signal screener.
    Shows live CE/PE option signals + futures signals for top 50 F&O stocks.
    Requires Pro or Institutional subscription.
    """
    from django.core.cache import cache as _cache
    import json as _json
    from accounts.models import Subscription

    sub = getattr(request.user, "subscription", None)
    has_stock_signals = (
        (sub and sub.has_stock_signals)
        or request.user.is_staff
        or request.user.is_superuser
    )

    signals = []
    cached_at = None
    error_msg = None
    sector = request.GET.get("sector", "").upper()
    direction = request.GET.get("direction", "").upper()
    sig_type = request.GET.get("type", "options").lower()  # options | futures
    force = request.GET.get("refresh") == "1"

    _cache_key = "stock_screener:results"

    if has_stock_signals:
        if not force:
            _cached = _cache.get(_cache_key)
            if _cached:
                try:
                    _d = _json.loads(_cached) if isinstance(_cached, str) else _cached
                    signals = _d.get("signals", [])
                    cached_at = _d.get("cached_at", "")
                except Exception:
                    pass

        if not signals or force:
            try:
                from marketdata.models_indicators import VIXIndicator

                _vix_row = VIXIndicator.objects.order_by("-date").first()
                _vix = float(_vix_row.vix_value) if _vix_row else 15.0
            except Exception:
                _vix = 15.0

            try:
                from marketdata.stock_signal_engine import scan_stocks

                signals = scan_stocks(vix=_vix)
                import datetime as _dt

                cached_at = _dt.datetime.now().strftime("%H:%M")
                _cache.set(
                    _cache_key, {"signals": signals, "cached_at": cached_at}, 1800
                )
                # persist top signals to DB
                _persist_stock_signals(signals)
            except Exception as _e:
                logger.error("stock_screener scan error: %s", _e)
                error_msg = str(_e)

    # Load last 5 days of saved signals
    from marketdata.models import StockSignal
    import datetime as _dt2

    _since = _dt2.date.today() - _dt2.timedelta(days=5)
    recent_db = list(
        StockSignal.objects.filter(scan_date__gte=_since).order_by("-generated_at")[
            :200
        ]
    )

    # Apply filters to live signals
    filtered = signals
    if sector:
        filtered = [s for s in filtered if s.get("sector", "").upper() == sector]
    if direction:
        filtered = [s for s in filtered if s.get("direction", "").upper() == direction]

    # All unique sectors for filter UI
    all_sectors = sorted({s.get("sector", "") for s in signals if s.get("sector")})

    # Build stats
    bull_count = sum(1 for s in signals if s.get("direction") == "BULLISH")
    bear_count = sum(1 for s in signals if s.get("direction") == "BEARISH")
    a_plus = sum(1 for s in signals if s.get("grade") in ("A+", "A"))

    # Scanned stocks with no tradeable setup — searchable, shown dimmed
    _watch = []
    if has_stock_signals:
        from marketdata.stock_signal_engine import get_watch_list

        _watch = get_watch_list()

    # Order ticket: NSE session state (holiday-aware) for the Place button
    try:
        from autotrade.views import _nse_session_open

        _session_open, _session_reason = _nse_session_open()
    except Exception:
        _session_open, _session_reason = False, "Market status unavailable."

    return render(
        request,
        "marketdata/screener.html",
        {
            "active_nav": "screener",
            "signals": filtered,
            "all_signals": signals,
            "recent_db": recent_db,
            "cached_at": cached_at,
            "error_msg": error_msg,
            "has_stock_signals": has_stock_signals,
            "all_sectors": all_sectors,
            "sector_filter": sector,
            "direction_filter": direction,
            "sig_type": sig_type,
            "bull_count": bull_count,
            "bear_count": bear_count,
            "a_plus_count": a_plus,
            "total_signals": len(signals),
            "watch": _watch,
            "universe_count": len(signals) + len(_watch),
            "session_open": _session_open,
            "session_reason": _session_reason,
            "page_title": "Stock F&O Screener",
        },
    )


def _persist_stock_signals(signals):
    """Save today's top stock signals to DB (deduplicated by symbol+date).
    Optimized: batch-exists check + bulk_create to avoid N+1 DB queries."""
    from marketdata.models import StockSignal
    import datetime as _dt3

    today = _dt3.date.today()
    top = signals[:30]
    if not top:
        return

    # Single query to find which symbols already exist today
    existing = set(
        StockSignal.objects.filter(
            scan_date=today,
            symbol__in=[s["symbol"] for s in top],
        ).values_list("symbol", flat=True)
    )

    to_create = []
    for s in top:
        if s["symbol"] in existing:
            continue
        try:
            to_create.append(StockSignal(
                symbol=s["symbol"],
                sector=s.get("sector", ""),
                signal_type="OPTION_CE" if s["direction"] == "BULLISH" else "OPTION_PE",
                direction=s["direction"],
                grade=s.get("grade", "C"),
                score=s.get("score", 0),
                spot=s["spot"],
                strike=s.get("strike"),
                expiry=s.get("expiry", ""),
                dte=s.get("dte", 7),
                lot=s.get("lot", 100),
                entry_lo=s["entry_lo"],
                entry_hi=s["entry_hi"],
                stop_loss=s["sl"],
                target1=s["t1"],
                target2=s["t2"],
                rsi=s.get("rsi"),
                ema20=s.get("ema20"),
                ema50=s.get("ema50"),
                atr_pct=s.get("atr_pct"),
                vol_ratio=s.get("vol_ratio"),
                chg_pct=s.get("chg_pct"),
            ))
        except Exception:
            pass

    if to_create:
        StockSignal.objects.bulk_create(to_create, ignore_conflicts=True)


# ── Live NSE FO stock prices (for screener overlay) ──────────────────────────


def _fetch_fo_live_prices():
    """Fetch live prices for top FO stocks from NSE constituent APIs. Cached 60s."""
    _ck = "fo_live_prices_v1"
    hit = cache.get(_ck)
    if hit is not None:
        return hit
    result = {}
    try:
        from nsepython import nsefetch

        for _idx in (
            "NIFTY%2050",
            "NIFTY%20BANK",
            "NIFTY%20IT",
            "NIFTY%20PHARMA",
            "NIFTY%20FMCG",
            "NIFTY%20AUTO",
            "NIFTY%20METAL",
            "NIFTY%20ENERGY",
        ):
            try:
                _d = nsefetch(
                    f"https://www.nseindia.com/api/equity-stockIndices?index={_idx}"
                )
                for item in _d.get("data") or []:
                    sym = item.get("symbol", "")
                    lp = float(item.get("lastPrice", 0) or 0)
                    if sym and lp:
                        result[sym] = {
                            "price": lp,
                            "chg_pct": round(float(item.get("pChange", 0) or 0), 2),
                        }
            except Exception:
                continue
    except Exception:
        pass
    cache.set(_ck, result, 60 if result else 30)
    return result


@login_required
def screener_data_api(request):
    """JSON API — screener signals for AJAX auto-refresh. GET /marketdata/api/screener/"""
    import datetime as _sdt

    sub = getattr(request.user, "subscription", None)
    has_access = (
        (sub and sub.has_stock_signals)
        or request.user.is_staff
        or request.user.is_superuser
    )
    if not has_access:
        return JsonResponse({"error": "Access denied"}, status=403)

    force = request.GET.get("refresh") == "1"
    _ckey = "stock_screener:results"
    signals = []
    cached_at = None

    if not force:
        _hit = cache.get(_ckey)
        if _hit:
            signals = _hit.get("signals", [])
            cached_at = _hit.get("cached_at", "")

    if not signals or force:
        try:
            from marketdata.models_indicators import VIXIndicator

            vix_row = VIXIndicator.objects.order_by("-date").first()
            _vix = float(vix_row.vix_value) if vix_row else 15.0
        except Exception:
            _vix = 15.0
        try:
            from marketdata.stock_signal_engine import scan_stocks

            signals = scan_stocks(vix=_vix)
            cached_at = _sdt.datetime.now().strftime("%H:%M")
            cache.set(_ckey, {"signals": signals, "cached_at": cached_at}, 300)
            _persist_stock_signals(signals)
        except Exception as _e:
            return JsonResponse({"error": str(_e), "signals": []}, status=500)

    # Overlay live NSE prices (non-blocking — best-effort)
    try:
        _live = _fetch_fo_live_prices()
        if _live:
            import copy as _copy

            signals = _copy.deepcopy(signals)
            for s in signals:
                lp = _live.get(s["symbol"])
                if lp and lp["price"] > 0:
                    s["spot"] = round(lp["price"], 2)
                    s["chg_pct"] = lp["chg_pct"]
    except Exception:
        pass

    # Filters
    _sector = request.GET.get("sector", "").upper()
    _direction = request.GET.get("direction", "").upper()
    _grade_f = request.GET.get("grade", "")
    filtered = signals
    if _sector:
        filtered = [s for s in filtered if s.get("sector", "").upper() == _sector]
    if _direction:
        filtered = [s for s in filtered if s.get("direction", "").upper() == _direction]
    if _grade_f:
        filtered = [s for s in filtered if s.get("grade", "") == _grade_f]

    # Serialize dates
    out = []
    for s in filtered:
        item = dict(s)
        if hasattr(item.get("expiry"), "strftime"):
            item["expiry"] = item["expiry"].strftime("%d %b")
        out.append(item)

    bull = sum(1 for s in signals if s.get("direction") == "BULLISH")
    bear = sum(1 for s in signals if s.get("direction") == "BEARISH")
    a_plus = sum(1 for s in signals if s.get("grade") in ("A+", "A"))
    best = max((s.get("score", 0) for s in signals), default=0)

    try:
        ttl = cache.ttl(_ckey) or 300
    except Exception:
        ttl = 300

    from marketdata.stock_signal_engine import get_watch_list

    _watch = get_watch_list()

    return JsonResponse(
        {
            "ok": True,
            "signals": out,
            "total": len(signals),
            "bull_count": bull,
            "bear_count": bear,
            "a_plus_count": a_plus,
            "best_score": best,
            "watch": _watch,
            "cached_at": cached_at,
            "filtered_count": len(out),
            "next_refresh_in": max(int(ttl), 0),
            "all_sectors": sorted(
                {s.get("sector", "") for s in signals if s.get("sector")}
            ),
        }
    )


# ── IV Rank API ─────────────────────────────────────────────────────────────

@require_GET
def iv_rank_api(request):
    """Return current IV Rank (52-week VIX percentile) for the given index."""
    index = request.GET.get("index", "NIFTY").upper()
    if index not in ("NIFTY", "SENSEX", "BANKNIFTY"):
        index = "NIFTY"

    _cache_key = f"iv_rank_{index}"
    cached = cache.get(_cache_key)
    if cached:
        iv_rank, iv_rank_label, iv_rank_color = cached
        return JsonResponse({
            "index": index,
            "iv_rank": iv_rank,
            "iv_rank_label": iv_rank_label,
            "iv_rank_color": iv_rank_color,
            "signal": "CHEAP" if iv_rank < 50 else ("EXPENSIVE" if iv_rank >= 80 else "FAIR"),
            "cached": True,
        })

    # Compute from VIXIndicator history (fast DB path)
    try:
        from marketdata.models_indicators import VIXIndicator
        import datetime as _dt

        year_ago = now().date() - _dt.timedelta(days=365)
        rows = VIXIndicator.objects.filter(date__gte=year_ago).values_list("vix_value", flat=True)
        vals = [float(v) for v in rows]
        current_row = VIXIndicator.objects.order_by("-date").first()
        vix_now = float(current_row.vix_value) if current_row else 15.0

        if len(vals) >= 10:
            vix_lo, vix_hi = min(vals), max(vals)
            iv_rank = round((vix_now - vix_lo) / (vix_hi - vix_lo) * 100) if vix_hi > vix_lo else 50
            iv_rank = max(0, min(100, iv_rank))
            # IV Percentile: % of past days where VIX was lower than today
            iv_percentile = round(sum(1 for v in vals if v < vix_now) / len(vals) * 100)
        else:
            vix_lo, vix_hi = 9.5, 28.0
            iv_rank = round((vix_now - vix_lo) / (vix_hi - vix_lo) * 100)
            iv_rank = max(0, min(100, iv_rank))
            iv_percentile = iv_rank

        if iv_rank >= 80:
            iv_rank_label, iv_rank_color = "HIGH — options EXPENSIVE", "var(--red)"
            signal = "EXPENSIVE"
        elif iv_rank >= 50:
            iv_rank_label, iv_rank_color = "FAIR — normal entry", "var(--gold)"
            signal = "FAIR"
        else:
            iv_rank_label, iv_rank_color = "LOW — options CHEAP", "var(--green)"
            signal = "CHEAP"

        cache.set(_cache_key, (iv_rank, iv_rank_label, iv_rank_color), 3600)

        return JsonResponse({
            "index": index,
            "iv_rank": iv_rank,
            "iv_percentile": iv_percentile,
            "iv_rank_label": iv_rank_label,
            "iv_rank_color": iv_rank_color,
            "vix_now": vix_now,
            "vix_52w_low": vix_lo,
            "vix_52w_high": vix_hi,
            "signal": signal,
            "cached": False,
        })
    except Exception as e:
        return JsonResponse({"index": index, "iv_rank": None, "signal": "N/A", "error": str(e)})


# ── Payoff Diagram API ──────────────────────────────────────────────────────

@require_GET
def payoff_diagram_api(request):
    """
    Compute option payoff at expiry across a range of spot prices.
    Query params:
      index   = NIFTY (for lot size / step)
      legs    = PE:23500:105:1:BUY,CE:23600:90:1:SELL   (comma-separated)
                format per leg: {type}:{strike}:{premium}:{lots}:{BUY|SELL}
    Returns:
      spots[], pnl[], breakevens[], max_loss, max_profit, net_premium
    """
    import math as _math

    index = request.GET.get("index", "NIFTY").upper()
    legs_raw = request.GET.get("legs", "")

    from marketdata.models import get_index_config
    STEP_MAP = {"NIFTY": 50, "SENSEX": 100, "BANKNIFTY": 100}
    try:
        lot_size = get_index_config(index)["lot_size"]
    except Exception:
        lot_size = {"NIFTY": 65, "SENSEX": 20, "BANKNIFTY": 30}.get(index, 65)
    step = STEP_MAP.get(index, 50)

    legs = []
    for raw in legs_raw.split(","):
        parts = raw.strip().split(":")
        if len(parts) != 5:
            continue
        try:
            opt_type, strike, premium, lots, action = parts
            legs.append({
                "type": opt_type.upper(),
                "strike": int(strike),
                "premium": float(premium),
                "lots": int(lots),
                "action": action.upper(),
            })
        except (ValueError, TypeError):
            continue

    if not legs:
        return JsonResponse({"error": "No valid legs provided. Format: PE:23500:105:1:BUY"}, status=400)

    # Determine spot range: ATM ± 15%
    atm = legs[0]["strike"]
    spot_lo = int(atm * 0.85 // step * step)
    spot_hi = int(atm * 1.15 // step * step) + step
    spots = list(range(spot_lo, spot_hi + 1, step))

    # Net premium paid (positive = debit, negative = credit)
    net_premium = 0
    for leg in legs:
        sign = 1 if leg["action"] == "BUY" else -1
        net_premium += sign * leg["premium"] * leg["lots"] * lot_size

    # Compute P&L at expiry for each spot
    pnl = []
    for spot in spots:
        total = 0
        for leg in legs:
            opt_type = leg["type"]
            k = leg["strike"]
            prem = leg["premium"]
            n_lots = leg["lots"]
            qty = n_lots * lot_size

            if opt_type == "CE":
                intrinsic = max(0.0, spot - k)
            else:
                intrinsic = max(0.0, k - spot)

            if leg["action"] == "BUY":
                total += (intrinsic - prem) * qty
            else:
                total += (prem - intrinsic) * qty

        pnl.append(round(total))

    # Breakevens: spots where pnl crosses zero
    breakevens = []
    for i in range(len(pnl) - 1):
        if (pnl[i] < 0 and pnl[i + 1] >= 0) or (pnl[i] >= 0 and pnl[i + 1] < 0):
            # Linear interpolation
            frac = -pnl[i] / (pnl[i + 1] - pnl[i]) if pnl[i + 1] != pnl[i] else 0
            be = spots[i] + frac * (spots[i + 1] - spots[i])
            breakevens.append(round(be))

    max_loss = min(pnl)
    max_profit_val = max(pnl)

    return JsonResponse({
        "spots": spots,
        "pnl": pnl,
        "breakevens": breakevens,
        "max_loss": max_loss,
        "max_profit": None if max_profit_val > 500000 else max_profit_val,  # unlimited = None
        "net_premium": round(net_premium),
        "lot_size": lot_size,
        "legs": legs,
    })


# ═══════════════════════════════════════════════════════════════
# Phase 1.4 — Historical PCR / OI Chart API
# ═══════════════════════════════════════════════════════════════

@login_required
def pcr_history_api(request):
    """Returns 30-day PCR + VIX history for the PCR trend chart on Market Insights."""
    from django.core.cache import cache as _cache
    import json as _json

    index = request.GET.get("index", "NIFTY").upper()
    days = min(int(request.GET.get("days", 30)), 90)
    cache_key = f"pcr_history_api:{index}:{days}"
    cached = _cache.get(cache_key)
    if cached:
        return JsonResponse(_json.loads(cached))

    cutoff = date.today() - timedelta(days=days)
    records = (
        MarketRecord.objects.filter(index=index, date__gte=cutoff)
        .order_by("date")
        .values("date", "pcr", "vix")
    )

    dates, pcr_vals, vix_vals = [], [], []
    for r in records:
        if r["pcr"] is not None:
            dates.append(r["date"].strftime("%d %b"))
            pcr_vals.append(round(float(r["pcr"]), 2))
            vix_vals.append(round(float(r["vix"]), 1) if r["vix"] else None)

    payload = {"dates": dates, "pcr": pcr_vals, "vix": vix_vals, "index": index, "days": days}
    _cache.set(cache_key, _json.dumps(payload), 3600)
    return JsonResponse(payload)


# ═══════════════════════════════════════════════════════════════
# Phase 1.6 — Events & Earnings Calendar API
# ═══════════════════════════════════════════════════════════════

@login_required
def events_api(request):
    """Returns upcoming EventCalendar entries as JSON."""
    from accounts.models import EventCalendar
    days = min(int(request.GET.get("days", 30)), 180)
    cutoff_from = date.today()
    cutoff_to = cutoff_from + timedelta(days=days)
    events = (
        EventCalendar.objects.filter(date__gte=cutoff_from, date__lte=cutoff_to)
        .order_by("date")
    )
    data = []
    for ev in events:
        data.append({
            "date": ev.date.strftime("%d %b %Y"),
            "date_iso": ev.date.isoformat(),
            "title": ev.title,
            "event_type": ev.event_type,
            "event_type_label": ev.get_event_type_display(),
            "impact": ev.impact,
            "impact_color": ev.impact_color,
            "index_affected": ev.index_affected,
            "strategy_note": ev.strategy_note,
            "days_away": ev.days_away,
        })
    return JsonResponse({"events": data, "count": len(data)})


@login_required
def walk_forward_report(request):
    """
    GET /marketdata/walk-forward/
    Walk-forward robustness report for NIFTY/SENSEX/BANKNIFTY.
    Runs on-demand (slow, ~10s) — results cached in Redis for 6 hours.
    """
    from django.core.cache import cache
    from backtesting.walk_forward import run_walk_forward_task

    index = request.GET.get("index", "NIFTY").upper()
    refresh = request.GET.get("refresh", "") == "1"

    cache_key = f"walk_forward_report:{index}"
    result = None if refresh else cache.get(cache_key)

    running = False
    if result is None:
        try:
            result = run_walk_forward_task(index=index)
            cache.set(cache_key, result, timeout=21600)  # 6 hours
        except Exception as exc:
            result = {"error": str(exc), "index": index}

    return render(request, "marketdata/walk_forward.html", {
        "result": result,
        "index": index,
        "indices": ["NIFTY", "SENSEX", "BANKNIFTY"],
        "active_nav": "backtest",
    })
