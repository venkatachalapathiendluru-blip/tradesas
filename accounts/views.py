import hmac
import hashlib
import json
import os
import logging
import requests

from django.conf import settings
from django.contrib.auth import login, logout
from django.contrib.auth.models import User
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import render, redirect
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt, ensure_csrf_cookie
from django.views.decorators.http import require_POST

from .models import UserProfile, Subscription, TradeSignal, APIToken

logger = logging.getLogger(__name__)


# ── Helpers ────────────────────────────────────────────────────────────────────

def _get_or_create_subscription(user):
    sub, _ = Subscription.objects.get_or_create(user=user)
    return sub


def _ensure_profile(user, google_id=None, avatar=None):
    profile, _ = UserProfile.objects.get_or_create(user=user)
    if google_id:
        profile.google_id = google_id
    if avatar:
        profile.avatar = avatar
    profile.save()
    return profile


# ── Public API (no auth required) ─────────────────────────────────────────────

def public_signals_preview(request):
    """Public API: last 6 real signals for landing page preview. No SL/Target exposed."""
    import pytz
    _ist = pytz.timezone("Asia/Kolkata")
    signals = TradeSignal.objects.filter(
        direction__in=["CE", "PE"]
    ).order_by("-generated_at")[:6]

    oc_map = {
        "WIN_T2": ("T2 Hit", "win"), "WIN_T1": ("T1 Hit", "win"),
        "LOSS": ("Loss", "loss"), "PENDING": ("Live", "live"),
        "EXPIRED": ("Expired", "neut"),
    }
    data = []
    for s in signals:
        lbl, css = oc_map.get(s.outcome, ("—", "neut"))
        data.append({
            "direction": s.direction,
            "index": s.index,
            "strike": s.strike,
            "confidence": s.confidence,
            "entry_lo": round(float(s.entry_lo), 0) if s.entry_lo else None,
            "entry_hi": round(float(s.entry_hi), 0) if s.entry_hi else None,
            "outcome_label": lbl,
            "outcome_css": css,
            "pnl_pct": round(float(s.pnl_pct), 1) if s.pnl_pct else None,
            "generated_at": s.generated_at.astimezone(_ist).strftime("%d %b %H:%M"),
        })
    return JsonResponse({"signals": data})


def public_market_snapshot(request):
    """Public API: index spot prices for landing page ticker."""
    try:
        from marketdata.models_indicators import VIXIndicator
        vix_row = VIXIndicator.objects.order_by("-date").first()
        vix = float(vix_row.vix_value) if vix_row else 15.0
    except Exception:
        vix = 15.0
    try:
        from optionchain.upstox import is_authenticated, fetch_market_quotes
        if is_authenticated():
            quotes = fetch_market_quotes(["NSE_INDEX|Nifty 50", "NSE_INDEX|Nifty Bank", "BSE_INDEX|SENSEX"])
            nifty = quotes.get("NSE_INDEX|Nifty 50", {})
            bnk = quotes.get("NSE_INDEX|Nifty Bank", {})
            snsx = quotes.get("BSE_INDEX|SENSEX", {})
            return JsonResponse({
                "ok": True,
                "nifty": {"price": nifty.get("ltp", 0), "chg": nifty.get("net_change", 0), "pct": nifty.get("change_percent", 0)},
                "banknifty": {"price": bnk.get("ltp", 0), "chg": bnk.get("net_change", 0), "pct": bnk.get("change_percent", 0)},
                "sensex": {"price": snsx.get("ltp", 0), "chg": snsx.get("net_change", 0), "pct": snsx.get("change_percent", 0)},
                "vix": vix,
            })
    except Exception:
        pass
    return JsonResponse({"ok": False, "vix": vix})


# ── Auth Views ─────────────────────────────────────────────────────────────────

@ensure_csrf_cookie
def login_page(request):
    if request.user.is_authenticated:
        return redirect("accounts:signals")

    # Dev username/password fallback
    error = ""
    if request.method == "POST":
        from django.contrib.auth import authenticate
        username = request.POST.get("username", "").strip()
        password = request.POST.get("password", "").strip()
        user = authenticate(request, username=username, password=password)
        if user:
            login(request, user)
            _get_or_create_subscription(user)
            _ensure_profile(user)
            return redirect(request.GET.get("next", "/signals/"))
        error = "Invalid username or password."

    return render(request, "accounts/login.html", {
        "GOOGLE_CLIENT_ID": settings.GOOGLE_CLIENT_ID,
        "error": error,
        "features": [
            "Live CE/PE trade calls",
            "OI heatmap & Max Pain",
            "Sniper entry levels",
            "Reversal signals with PRI score",
        ],
    })


def logout_view(request):
    logout(request)
    return redirect("accounts:login")


@ensure_csrf_cookie
def register_page(request):
    """User registration — creates account and logs in immediately."""
    if request.user.is_authenticated:
        return redirect("accounts:signals")

    error = ""
    success = ""
    if request.method == "POST":
        full_name = request.POST.get("full_name", "").strip()
        username = request.POST.get("username", "").strip()
        email = request.POST.get("email", "").strip()
        password = request.POST.get("password", "").strip()
        password2 = request.POST.get("password2", "").strip()

        if not username or not email or not password:
            error = "Username, email and password are required."
        elif password != password2:
            error = "Passwords do not match."
        elif len(password) < 6:
            error = "Password must be at least 6 characters."
        elif User.objects.filter(username=username).exists():
            error = "Username already taken. Please choose another."
        elif User.objects.filter(email=email).exists():
            error = "An account with this email already exists. Please sign in."
        else:
            user = User.objects.create_user(username=username, email=email, password=password)
            if full_name:
                parts = full_name.split(" ", 1)
                user.first_name = parts[0]
                user.last_name = parts[1] if len(parts) > 1 else ""
                user.save()
            _get_or_create_subscription(user)
            _ensure_profile(user)
            login(request, user)
            return redirect("/signals/")

    return JsonResponse({"ok": False, "error": error}, status=400) if request.headers.get("X-Requested-With") == "XMLHttpRequest" and error else \
        render(request, "accounts/login.html", {
            "GOOGLE_CLIENT_ID": settings.GOOGLE_CLIENT_ID,
            "error": error,
            "active_tab": "register",
        })


@csrf_exempt
@require_POST
def google_auth(request):
    """Verify Google Identity JWT and log in / register the user."""
    try:
        body = json.loads(request.body)
        credential = body.get("credential", "").strip()
    except Exception:
        return JsonResponse({"error": "Invalid request"}, status=400)

    if not credential:
        return JsonResponse({"error": "No credential provided"}, status=400)

    # Verify with Google tokeninfo
    try:
        resp = requests.post(
            "https://oauth2.googleapis.com/tokeninfo",
            data={"id_token": credential},
            timeout=8,
        )
        info = resp.json()
    except Exception as e:
        return JsonResponse({"error": f"Could not reach Google: {e}"}, status=502)

    if "error_description" in info or "error" in info:
        return JsonResponse({"error": "Google verification failed"}, status=401)

    email = info.get("email", "").strip()
    if not email:
        return JsonResponse({"error": "No email in Google token"}, status=401)
    if info.get("email_verified") != "true":
        return JsonResponse({"error": "Google email not verified"}, status=401)

    google_id = info.get("sub", "")
    name = info.get("name", email.split("@")[0])
    avatar = info.get("picture", "")
    first = info.get("given_name", name)
    last = info.get("family_name", "")

    # Get or create user
    user = None
    profile = UserProfile.objects.filter(google_id=google_id).first()
    if profile:
        user = profile.user
    else:
        user, created = User.objects.get_or_create(
            email=email,
            defaults={"username": email, "first_name": first, "last_name": last},
        )
        if not created:
            user.first_name = user.first_name or first
            user.last_name = user.last_name or last
            user.save()

    _ensure_profile(user, google_id=google_id, avatar=avatar)
    _get_or_create_subscription(user)

    login(request, user, backend="django.contrib.auth.backends.ModelBackend")
    return JsonResponse({"ok": True, "redirect": "/signals/"})


# ── Intraday Prediction Builder ───────────────────────────────────────────────

def _build_intraday_prediction(index, trade_data, iv_data):
    """
    Generates a time-based intraday prediction dict for the signals page.
    Combines OI data, signal engine output, and time-of-day windows.
    """
    import pytz
    from datetime import datetime as _dt

    ist = pytz.timezone("Asia/Kolkata")
    now = _dt.now(ist)
    mins = now.hour * 60 + now.minute

    summary = next((s for s in (trade_data.get("summaries") or []) if s["index"] == index), None)

    # If no signal was generated, build prediction from live option chain cache
    if not summary:
        try:
            from optionchain.data_cache import get as dc_get
            cached = dc_get(index)
            if not cached or not cached.get("spot"):
                return None
            spot_c = float(cached["spot"])
            sig_c  = cached.get("signal") or {}
            prem   = float(sig_c.get("premium") or 0)
            STEP   = {"NIFTY": 50, "SENSEX": 100}
            step   = STEP.get(index, 50)
            atm_c  = int(cached.get("atm") or round(spot_c / step) * step)
            direction = sig_c.get("direction", "WAIT")
            conf_label = sig_c.get("confidence_label", "LOW")
            conf_score = int(sig_c.get("confidence") or 20)

            # Use real premium if available, else rough fallback
            if prem <= 0:
                prem = round(spot_c * 0.004, 0)

            # HIGH confidence → buy at market, no dip hunting
            if conf_label == "HIGH":
                entry_lo = round(prem * 0.97, 0)
                entry_hi = round(prem * 1.03, 0)
            else:
                entry_lo = round(prem * 0.90, 0)
                entry_hi = round(prem * 1.00, 0)

            summary = {
                "index": index, "spot": round(spot_c, 1), "atm": atm_c,
                "pcr": round(float(cached.get("pcr") or 1.0), 2),
                "support":    int(cached.get("pe_wall") or atm_c - step * 3),
                "resistance": int(cached.get("ce_wall") or atm_c + step * 3),
                "max_pain":   int(cached.get("max_pain") or atm_c),
                "direction":  direction, "confidence": conf_label,
                "confidence_score": conf_score, "strike": atm_c,
                "entry_lo": entry_lo, "entry_hi": entry_hi,
                "target1": round(entry_hi * 1.5, 0),
                "target2": round(entry_hi * 2.0, 0),
                "stop_loss": round(entry_lo * 0.60, 0),
                "reason": "Live option chain data. Confirm trend at 10:00 AM.",
            }
        except Exception as e:
            logger.debug("Prediction fallback fetch failed for %s: %s", index, e)
            return None

    spot       = summary.get("spot", 0)
    direction  = summary.get("direction", "WAIT")
    strike     = summary.get("strike", 0)
    entry_lo   = summary.get("entry_lo", 0)
    entry_hi   = summary.get("entry_hi", 0)
    target1    = summary.get("target1", 0)
    target2    = summary.get("target2", 0)
    stop_loss  = summary.get("stop_loss", 0)
    pcr        = summary.get("pcr", 1.0)
    support    = summary.get("support", 0)
    resistance = summary.get("resistance", 0)
    max_pain   = summary.get("max_pain", 0)
    confidence = summary.get("confidence", "LOW")
    score      = summary.get("confidence_score", 0)
    reason     = summary.get("reason", "")

    # ── Time window context ──
    if mins < 555:
        curr_window, action = "PRE_MARKET",   "PREPARE"
        advice    = "Market opens 9:15 AM. Study overnight gaps and yesterday's OI levels. Set alerts."
        entry_win = "10:00 AM – 11:30 AM after trend confirms"
    elif mins < 570:
        curr_window, action = "OPENING_AUCTION", "AVOID"
        advice    = "Opening auction (9:15–9:30). Prices are artificial — algo robots set fake levels."
        entry_win = "10:00 AM – 11:30 AM"
    elif 570 <= mins < 600:
        curr_window, action = "OPENING_TRAP", "AVOID"
        advice    = "First 30 min after open dominated by gap fills and false moves. Do NOT trade yet."
        entry_win = "10:00 AM – 11:30 AM"
    elif 600 <= mins < 690:
        curr_window, action = "MORNING_TREND", "ENTER_NOW"
        advice    = "BEST entry window. Real volume, trend establishing. Risk/reward is optimal right now."
        entry_win = "Now – 11:30 AM"
    elif 690 <= mins < 810:
        curr_window, action = "MIDDAY_CHOP", "HOLD"
        advice    = "Volume drying up — typical midday lull. Hold with trailing SL. No new entries."
        entry_win = "Wait for 1:30 PM afternoon window"
    elif 810 <= mins < 885:
        curr_window, action = "AFTERNOON_PUSH", "SECOND_ENTRY"
        advice    = "Afternoon session. FII/DII rebalancing continues morning direction. Second entry window."
        entry_win = "Now – 2:45 PM (mandatory exit)"
    elif 885 <= mins < 930:
        curr_window, action = "CLOSING_TRAP", "EXIT_ALL"
        advice    = "DANGER ZONE. Market makers force random moves to expire options worthless. Exit ALL."
        entry_win = "No new entries. Exit only."
    else:
        curr_window, action = "CLOSED", "PLAN"
        advice    = "Market closed. Review today's signal outcomes and plan for tomorrow."
        entry_win = "Tomorrow 10:00 AM – 11:30 AM"

    # ── Trap analysis ──
    traps = []
    iv_rank = iv_data.get("iv_rank", 0) if iv_data else 0

    if pcr > 1.5:
        traps.append({
            "type": "BULL_TRAP", "color": "warn",
            "icon": "bi-exclamation-triangle-fill",
            "title": f"Bull Trap Risk — PCR {pcr:.2f}",
            "desc": "PCR > 1.5 = retail heavily bullish. Big players historically fade extreme PCR and trigger stop-hunts.",
            "action": "Reduce position size by 50%. Keep SL strict — don't move it."
        })
    elif pcr < 0.7:
        traps.append({
            "type": "BEAR_TRAP", "color": "warn",
            "icon": "bi-exclamation-triangle-fill",
            "title": f"Bear Trap Risk — PCR {pcr:.2f}",
            "desc": "PCR < 0.7 = retail is aggressively bearish. Smart money may squeeze shorts upward.",
            "action": "Avoid aggressive PE buying. Wait for 10-min candle confirmation before entry."
        })

    if spot and max_pain and abs(spot - max_pain) < 400:
        direction_to_pain = "DOWN" if spot > max_pain else "UP"
        traps.append({
            "type": "MAX_PAIN", "color": "info",
            "icon": "bi-bullseye",
            "title": f"Max Pain Pull — ₹{int(max_pain)}",
            "desc": f"Spot (₹{int(spot)}) is within 400 pts of Max Pain (₹{int(max_pain)}). MMs profit when price expires near here.",
            "action": f"Expect gradual pull {direction_to_pain} toward ₹{int(max_pain)} by expiry. Don't fight it."
        })

    if direction == "CE" and resistance and spot < resistance:
        traps.append({
            "type": "OI_WALL", "color": "bear",
            "icon": "bi-bricks",
            "title": f"Call OI Wall at ₹{int(resistance)}",
            "desc": f"Massive call writing creates ceiling at ₹{int(resistance)}. Spot will struggle to break through on first attempt.",
            "action": f"Book 50% CE profit when spot approaches ₹{int(resistance - 50)}. Don't be greedy."
        })
    elif direction == "PE" and support and spot > support:
        traps.append({
            "type": "OI_WALL", "color": "bear",
            "icon": "bi-bricks",
            "title": f"Put OI Wall at ₹{int(support)}",
            "desc": f"Massive put writing creates floor at ₹{int(support)}. PEs lose value rapidly near this support.",
            "action": f"Book 50% PE profit when spot approaches ₹{int(support + 50)}."
        })

    if iv_rank > 75:
        traps.append({
            "type": "IV_CRUSH", "color": "bear",
            "icon": "bi-cash-stack",
            "title": f"IV Crush Risk — Rank {iv_rank:.0f}%",
            "desc": "Option premiums are 2× more expensive than normal. Even correct direction loses if IV falls.",
            "action": "Use spreads instead of naked buying. Or target minimum 2× your entry price as target."
        })
    elif iv_rank < 25 and iv_rank > 0:
        traps.append({
            "type": "LOW_IV", "color": "bull",
            "icon": "bi-check-circle-fill",
            "title": f"IV Cheap — Great for Buyers (Rank {iv_rank:.0f}%)",
            "desc": "Premiums are in the lowest quartile of the year. Option buyers have a structural edge right now.",
            "action": "This is a good time to buy options. Normal sizing is appropriate."
        })

    # ── Psychology narrative ──
    narrative = []
    if direction == "CE":
        narrative.append(f"Institutions are positioned BULLISH on {index}.")
        if pcr > 1.2:
            narrative.append(f"PCR of {pcr:.2f} confirms strong put writing by smart money — they're hedging a rise.")
        narrative.append(f"Enter {strike}CE on any dip into the ₹{int(entry_lo)}–{int(entry_hi)} zone.")
        narrative.append(f"Book 50% at ₹{int(target1)} (morning target), trail remaining with SL at ₹{int(target2 * 0.85):.0f} for ₹{int(target2)} by afternoon.")
        narrative.append("MANDATORY EXIT: Close everything before 2:45 PM. No overnight holding.")
    elif direction == "PE":
        narrative.append(f"Institutional flow is BEARISH on {index}.")
        if pcr < 0.8:
            narrative.append(f"PCR of {pcr:.2f} shows aggressive call writing — bears are confident.")
        narrative.append(f"Enter {strike}PE on any bounce into the ₹{int(entry_lo)}–{int(entry_hi)} zone.")
        narrative.append(f"Book 50% at ₹{int(target1)}, trail rest with SL at ₹{int(target1 * 0.9):.0f} for ₹{int(target2)} target.")
        narrative.append("MANDATORY EXIT: Close all positions before 2:45 PM.")
    else:
        narrative.append(f"No clear directional edge on {index} right now — signals are mixed.")
        narrative.append("Do NOT trade without confirmation. Random entries on 50/50 signals destroy capital.")
        narrative.append("Wait for either RSI + EMA + PCR alignment before entering. Patience is a position.")

    # ── R:R ratio ──
    rr = 0.0
    if direction != "WAIT" and entry_hi > 0 and stop_loss > 0 and target2 > 0:
        risk   = entry_hi - stop_loss
        reward = target2 - entry_hi
        rr = round(reward / risk, 1) if risk > 0 else 0.0

    # ── Time roadmap ──
    time_plan = [
        {"time": "9:15–9:30",  "action": "WATCH",  "label": "Pre-open", "bg": "rgba(59,130,246,0.08)", "border": "var(--info)",
         "desc": "Check overnight gaps. Identify if index is gapping up/down. Note yesterday's max OI levels."},
        {"time": "9:30–10:00", "action": "AVOID",  "label": "Opening Trap", "bg": "rgba(244,63,94,0.08)", "border": "var(--bear)",
         "desc": "Algo robots dominate. Large retailers get trapped by false breakouts. WAIT and observe direction."},
        {"time": "10:00–11:30","action": "BEST",   "label": "Primary Entry ← BEST", "bg": "rgba(34,197,94,0.08)", "border": "var(--bull)",
         "desc": f"{'BUY ' + str(strike) + ('CE' if direction == 'CE' else 'PE' if direction == 'PE' else '') + ' at ₹' + str(int(entry_lo)) + '–' + str(int(entry_hi)) if direction != 'WAIT' else 'Enter if signal confirms with volume'}."},
        {"time": "11:30–1:30", "action": "HOLD",   "label": "Midday Hold", "bg": "rgba(234,179,8,0.06)", "border": "var(--warn)",
         "desc": "Volume dries up. Price chops sideways. Hold existing position with trailing SL. No new entries."},
        {"time": "1:30–2:45",  "action": "SECOND", "label": "Afternoon Push", "bg": "rgba(59,130,246,0.08)", "border": "var(--info)",
         "desc": f"Second entry window. Book ₹{int(target1)} if not done. Add to position if momentum continues toward ₹{int(target2)}."},
        {"time": "2:45–3:15",  "action": "EXIT",   "label": "MANDATORY EXIT ⚠️", "bg": "rgba(244,63,94,0.12)", "border": "var(--bear)",
         "desc": "Exit ALL positions. No exceptions. Closing trap is real — MM creates chaos to expire options worthless."},
    ]

    return {
        "direction": direction,
        "strike": strike,
        "spot": round(spot, 1),
        "entry_lo": round(entry_lo, 1),
        "entry_hi": round(entry_hi, 1),
        "target1": round(target1, 1),
        "target2": round(target2, 1),
        "stop_loss": round(stop_loss, 1),
        "confidence": confidence,
        "score": score,
        "pcr": round(pcr, 2),
        "support": int(support),
        "resistance": int(resistance),
        "max_pain": int(max_pain),
        "reason": reason,
        "curr_window": curr_window,
        "action": action,
        "advice": advice,
        "entry_win": entry_win,
        "rr": rr,
        "traps": traps,
        "narrative": narrative,
        "time_plan": time_plan,
    }


# ── Signal Feed ────────────────────────────────────────────────────────────────

def _get_trade_now_panel():
    """Compute best trade right now across all indices for the side panel."""
    try:
        from accounts.signal_engine import _compute_signal, _get_sniper_bias, _get_option_chain_data
        from optionchain.services import fetch_option_chain

        candidates = []
        summaries = []

        for idx in ["NIFTY", "SENSEX"]:
            s = _compute_signal(idx)
            if not s:
                continue

            spot, atm, pcr, vix, *_ = _get_option_chain_data(idx)
            try:
                data, _, _, _, max_pain, step, _ = fetch_option_chain(index=idx)
                max_ce = max(data, key=lambda x: x["call_oi"])
                max_pe = max(data, key=lambda x: x["put_oi"])
                resistance = int(max_ce["strikePrice"])
                support    = int(max_pe["strikePrice"])
            except Exception:
                resistance = support = atm

            dist_to_res = resistance - spot
            dist_to_sup = spot - support
            momentum = "UP" if dist_to_sup < dist_to_res else "DOWN"

            summaries.append({
                "index": idx,
                "spot": round(spot, 1),
                "atm": atm,
                "vix": round(vix, 1),
                "pcr": round(pcr, 2),
                "support": support,
                "resistance": resistance,
                "max_pain": int(max_pain),
                "dist_to_res": round(dist_to_res, 0),
                "dist_to_sup": round(dist_to_sup, 0),
                "momentum": momentum,
                "direction": s["direction"],
                "confidence": s["confidence"],
                "confidence_score": s["confidence_score"],
                "strike": s["strike"],
                "entry_lo": s["entry_lo"],
                "entry_hi": s["entry_hi"],
                "target1": s["target1"],
                "target2": s["target2"],
                "stop_loss": s["stop_loss"],
                "reason": s["reason"],
                "sniper_bias": s["sniper_bias"],
            })

            if s["direction"] != "WAIT" and s["confidence_score"] > 0:
                candidates.append((s["confidence_score"], idx, s))

        best = None
        if candidates:
            candidates.sort(reverse=True)
            _, best_idx, best_s = candidates[0]
            best = {"index": best_idx, **best_s}

        return {"summaries": summaries, "best": best}
    except Exception as e:
        logger.warning("Trade now panel error: %s", e)
        return {"summaries": [], "best": None}


def _today_signal_stats(index):
    """Quick win/loss summary for today's resolved signals."""
    try:
        today   = timezone.localdate()
        signals = TradeSignal.objects.filter(index=index, generated_at__date=today)
        total   = signals.count()
        wins    = signals.filter(outcome__in=["WIN_T1", "WIN_T2"]).count()
        losses  = signals.filter(outcome="LOSS").count()
        pending = signals.filter(outcome="PENDING").count()
        win_rate = round(wins / (wins + losses) * 100) if (wins + losses) > 0 else None
        best = signals.filter(outcome__in=["WIN_T1","WIN_T2"]).order_by("-pnl_pct").first()
        return {
            "total": total, "wins": wins, "losses": losses,
            "pending": pending, "win_rate": win_rate,
            "best_pnl": round(best.pnl_pct, 1) if best and best.pnl_pct else None,
        }
    except Exception:
        return {"total": 0, "wins": 0, "losses": 0, "pending": 0, "win_rate": None, "best_pnl": None}


def _get_iv_rank(index):
    """
    Compute IV Rank and IV Percentile for the index using 1-year India VIX history.
    Also computes expected 1σ move in points by next expiry.

    IV Rank  = (current VIX - 52wk low) / (52wk high - 52wk low) × 100
    IV Pctile = % of past-year days where VIX < current VIX
    Expected Move = Spot × (VIX/100) × √(DTE/365)  [1σ, ~68% confidence]
    """
    try:
        import yfinance as yf, warnings
        warnings.filterwarnings("ignore")

        # Use India VIX for all indices (it's the NSE volatility index)
        ticker = {"NIFTY": "^NSEI", "SENSEX": "^BSESN"}.get(index, "^NSEI")

        df_vix = yf.download("^INDIAVIX", period="1y", interval="1d",
                             progress=False, auto_adjust=True, timeout=10)
        df_spot = yf.download(ticker, period="5d", interval="1d",
                              progress=False, auto_adjust=True, timeout=10)

        if df_vix is None or df_vix.empty or df_spot is None or df_spot.empty:
            return _iv_defaults()

        import pandas as pd
        vix_series   = df_vix["Close"].dropna()
        current_vix  = float(vix_series.iloc[-1])
        vix_52wk_low = float(vix_series.min())
        vix_52wk_hi  = float(vix_series.max())

        iv_rank = 0
        if vix_52wk_hi > vix_52wk_low:
            iv_rank = round((current_vix - vix_52wk_low) / (vix_52wk_hi - vix_52wk_low) * 100, 1)

        iv_pctile = round(float((vix_series < current_vix).sum()) / len(vix_series) * 100, 1)

        # Expected move by next expiry (1σ)
        spot = float(df_spot["Close"].iloc[-1])
        from optionchain.services import _next_expiry
        import datetime, math
        dte  = max(1, (_next_expiry(index) - datetime.date.today()).days)
        T    = dte / 365
        exp_move = round(spot * (current_vix / 100) * math.sqrt(T), 0)

        # Interpretation
        if iv_rank <= 25:
            iv_zone = "LOW"
            iv_advice = "IV is cheap — good time to BUY options"
        elif iv_rank <= 50:
            iv_zone = "NORMAL"
            iv_advice = "IV is moderate — standard risk/reward"
        elif iv_rank <= 75:
            iv_zone = "HIGH"
            iv_advice = "IV elevated — premium buyers beware; tighten SL"
        else:
            iv_zone = "EXTREME"
            iv_advice = "IV extremely high — premiums very expensive; avoid buying"

        return {
            "current_vix":   round(current_vix, 1),
            "iv_rank":       iv_rank,
            "iv_pctile":     iv_pctile,
            "vix_52wk_low":  round(vix_52wk_low, 1),
            "vix_52wk_hi":   round(vix_52wk_hi, 1),
            "iv_zone":       iv_zone,
            "iv_advice":     iv_advice,
            "exp_move":      int(exp_move),
            "exp_move_up":   int(spot + exp_move),
            "exp_move_dn":   int(spot - exp_move),
            "spot":          int(spot),
            "dte":           dte,
        }
    except Exception as e:
        logger.debug(f"IV Rank fetch failed: {e}")
        return _iv_defaults()


def _iv_defaults():
    return {"current_vix": 0, "iv_rank": 0, "iv_pctile": 0,
            "vix_52wk_low": 0, "vix_52wk_hi": 0, "iv_zone": "UNKNOWN",
            "iv_advice": "IV data unavailable", "exp_move": 0,
            "exp_move_up": 0, "exp_move_dn": 0, "spot": 0, "dte": 0}


# ── Main Dashboard ────────────────────────────────────────────────────────────

@login_required
def main_dashboard(request):
    """All-in-one dashboard: live prices, signals, backtest, LTP, prediction."""
    from .signal_engine import _compute_signal, _get_option_chain_data
    from .backtest import run_backtest
    from optionchain.services import _fetch_live_spot_and_vix, fetch_option_chain

    active_index = request.GET.get("index", "NIFTY")
    indices = ["NIFTY", "SENSEX"]   # focused on main indices
    sub = _get_or_create_subscription(request.user)

    market = {}
    best_trade = None
    best_score = 0

    for idx in indices:
        spot, vix = _fetch_live_spot_and_vix(idx)
        sig  = _compute_signal(idx)
        bt   = run_backtest(index=idx, days=30)

        try:
            data, _, expiries, pcr, max_pain, step, _ = fetch_option_chain(index=idx)
            atm = round(spot / step) * step
            max_ce = max(data, key=lambda x: x["call_oi"])
            max_pe = max(data, key=lambda x: x["put_oi"])
            resistance = int(max_ce["strikePrice"])
            support    = int(max_pe["strikePrice"])
            # Build chain rows (ATM ± 3 strikes)
            near = sorted(data, key=lambda x: abs(x["strikePrice"] - atm))[:7]
            near = sorted(near, key=lambda x: x["strikePrice"])
            chain_rows = [{
                "strike":    int(r["strikePrice"]),
                "call_ltp":  round(r["call_ltp"], 1),
                "call_oi_k": int(r["call_oi"] // 1000),
                "call_iv":   round(r["call_iv"], 1),
                "put_ltp":   round(r["put_ltp"], 1),
                "put_oi_k":  int(r["put_oi"] // 1000),
                "put_iv":    round(r["put_iv"], 1),
                "is_atm":    int(r["strikePrice"]) == atm,
                "is_max_ce": int(r["strikePrice"]) == int(max_ce["strikePrice"]),
                "is_max_pe": int(r["strikePrice"]) == int(max_pe["strikePrice"]),
            } for r in near]
            from datetime import date as _date
            expiry = expiries[0] if expiries else "N/A"
            # Mark if expiry is today
            today_str = _date.today().strftime("%d-%b-%Y").upper()
            if expiry == today_str:
                expiry = "TODAY"
        except Exception:
            step = 50; atm = round(spot / step) * step
            pcr = 1.0; max_pain = atm; resistance = atm + step; support = atm - step
            chain_rows = []; expiry = "N/A"

        # Live LTP for signal strike
        ltp = 0.0
        if sig and sig["direction"] != "WAIT":
            try:
                from optionchain.services import _bs_price
                import math
                sigma = vix / 100
                T = max(5, 1) / 365
                ce_l, pe_l, _ = _bs_price(spot, sig["strike"], T, 0.065, sigma)
                ltp = round(ce_l if sig["direction"] == "CE" else pe_l, 1)
            except Exception:
                pass

        # Accuracy-adjusted confidence
        wr = bt.get("win_rate", 50)
        sig_score = sig.get("confidence_score", 0) if sig else 0
        adj_score = round(sig_score * 0.4 + wr * 0.6, 1)
        adj_conf  = "HIGH" if adj_score >= 62 else ("MEDIUM" if adj_score >= 45 else "LOW")

        market[idx] = {
            "spot": round(spot, 1), "vix": round(vix, 2), "atm": atm,
            "pcr": pcr, "max_pain": int(max_pain),
            "resistance": resistance, "support": support,
            "chain": chain_rows, "expiry": expiry,
            "signal": sig or {"direction": "WAIT", "confidence": "LOW", "confidence_score": 0,
                               "strike": atm, "entry_lo": 0, "entry_hi": 0, "stop_loss": 0,
                               "target1": 0, "target2": 0, "reason": ""},
            "bt": bt, "ltp": ltp,
            "adj_score": adj_score, "adj_conf": adj_conf,
            "change_dir": "up",
        }

        if sig and sig["direction"] != "WAIT" and sig_score > best_score:
            best_score = sig_score
            best_trade = {"index": idx, "ltp": ltp, **sig}

    quick_links = [
        {"icon": "🎯", "label": "Sniper Levels",    "url": f"/sniper/dashboard/?index={active_index}"},
        {"icon": "📊", "label": "Option Chain OI",  "url": f"/option_chain/?index={active_index}"},
        {"icon": "🔄", "label": "Reversal Signals", "url": f"/option-reversals/?index={active_index}"},
        {"icon": "🕯️", "label": "Pattern Scanner",  "url": f"/marketdata/patterns/?index={active_index}"},
        {"icon": "📈", "label": "Backtest Detail",  "url": f"/backtest/?index={active_index}"},
        {"icon": "⚙️", "label": "Profile & Alerts",  "url": "/profile/"},
    ]

    return render(request, "accounts/dashboard.html", {
        "market":       market,
        "best_trade":   best_trade,
        "active_index": active_index,
        "indices":      indices,
        "sub":          sub,
        "vix":          market[active_index]["vix"],
        "quick_links":  quick_links,
    })


# ── Live LTP API ──────────────────────────────────────────────────────────────

def live_ltp_api(request):
    """Return live spot + computed option LTP for given index/strike/direction."""
    import math
    index     = request.GET.get("index", "NIFTY")
    strike    = float(request.GET.get("strike", 0))
    direction = request.GET.get("direction", "CE")
    dte       = int(request.GET.get("dte", 3))

    try:
        from optionchain.services import _fetch_live_spot_and_vix, _bs_price
        from datetime import datetime as _dt
        spot, vix = _fetch_live_spot_and_vix(index)
        # SENSEX has its own IV (~26%) independent of India VIX (NIFTY-based ~17%)
        SENSEX_IV_OVERRIDE = 0.26
        sigma = SENSEX_IV_OVERRIDE if index == "SENSEX" else vix / 100

        # On expiry day use minutes remaining to 3:30 PM
        now = _dt.now()
        close = now.replace(hour=15, minute=30, second=0, microsecond=0)
        mins_left = max(5, int((close - now).total_seconds() / 60)) if now < close else 5
        is_expiry = (dte <= 1)
        T = (mins_left / (365 * 24 * 60)) if is_expiry else max(dte, 0.5) / 365

        if not strike:
            step = {"NIFTY": 50, "SENSEX": 100}.get(index, 50)
            atm  = round(spot / step) * step
            strike = atm + step if direction == "CE" else atm - step

        ce_ltp, pe_ltp, iv = _bs_price(spot, strike, T, 0.065, sigma)
        ltp = ce_ltp if direction == "CE" else pe_ltp

        return JsonResponse({
            "ok":        True,
            "index":     index,
            "spot":      round(spot, 2),
            "strike":    strike,
            "direction": direction,
            "ltp":       round(ltp, 2),
            "iv":        round(iv, 2),
            "vix":       round(vix, 2),
            "is_expiry": is_expiry,
            "mins_left": mins_left if is_expiry else None,
        })
    except Exception as e:
        return JsonResponse({"ok": False, "error": str(e)}, status=500)


# ── Groww Real Chain API ───────────────────────────────────────────────────────

def groww_chain_api(request):
    """Return real SENSEX option LTPs using Groww IV + Black-Scholes."""
    from .groww_data import get_sensex_expiry_chain
    from optionchain.services import _fetch_live_spot_and_vix
    from datetime import date

    index  = request.GET.get("index", "SENSEX")
    exp_str = request.GET.get("expiry", date.today().strftime("%Y-%m-%d"))
    try:
        expiry = date.fromisoformat(exp_str)
    except Exception:
        expiry = date.today()

    spot, vix = _fetch_live_spot_and_vix(index)
    step = 100 if index == "SENSEX" else 50
    atm  = round(spot / step) * step

    rows = get_sensex_expiry_chain(spot, atm, expiry)
    return JsonResponse({"ok": True, "spot": round(spot, 1), "atm": atm, "rows": rows})


# ── Backtest API + View ────────────────────────────────────────────────────────

def backtest_api(request):
    """Return backtest results as JSON."""
    index = request.GET.get("index", "NIFTY")
    days  = int(request.GET.get("days", 30))
    from .backtest import run_backtest
    result = run_backtest(index=index, days=min(days, 90))
    return JsonResponse(result)


@login_required
def backtest_view(request):
    """Backtest dashboard — shows win rate, trade history, and live prediction."""
    from .backtest import run_backtest
    from .signal_engine import _compute_signal
    from optionchain.services import _fetch_live_spot_and_vix

    index = request.GET.get("index", "NIFTY")
    days  = int(request.GET.get("days", 30))

    bt    = run_backtest(index=index, days=days)
    live  = _compute_signal(index)
    spot, vix = _fetch_live_spot_and_vix(index)

    # Compute backtested accuracy-adjusted confidence for live signal
    if live and not bt.get("error"):
        base_score = live.get("confidence_score", 0)
        wr         = bt.get("win_rate", 50)
        # Blend signal score with historical win rate
        adjusted   = round((base_score * 0.4 + wr * 0.6), 1)
        if adjusted >= 62:
            adj_conf = "HIGH"
        elif adjusted >= 45:
            adj_conf = "MEDIUM"
        else:
            adj_conf = "LOW"
        live["adjusted_score"]      = adjusted
        live["adjusted_confidence"] = adj_conf
        live["win_rate"]            = wr

    return render(request, "accounts/backtest.html", {
        "bt":      bt,
        "live":    live,
        "index":   index,
        "indices": ["NIFTY", "SENSEX"],
        "days":    days,
        "spot":    round(spot, 1),
        "vix":     round(vix, 2),
        "active_nav": "backtest",
    })


# ── Subscription / Pricing ─────────────────────────────────────────────────────

@login_required
def pricing(request):
    sub = _get_or_create_subscription(request.user)
    return render(request, "accounts/pricing.html", {
        "sub": sub,
        "RAZORPAY_KEY_ID": settings.RAZORPAY_KEY_ID,
        "active_nav": "pricing",
        "faqs": [
            {"q": "How are signals generated?", "a": "We combine Sniper OI/IV levels, Reversal PRI scoring, and Option chain PCR into a single CE/PE call every 20 minutes during market hours."},
            {"q": "Can I cancel anytime?", "a": "Yes. Cancel through your profile page. Your access continues until the end of the billing period."},
            {"q": "Are these SEBI registered tips?", "a": "No. These are algorithmic signals for educational and informational purposes only. Trade at your own risk."},
            {"q": "Which broker can I use?", "a": "Any broker — Zerodha, Angel, Groww, Upstox. These signals show strike and entry range only."},
        ],
    })


@login_required
def user_guide(request):
    sub = _get_or_create_subscription(request.user)
    return render(request, "accounts/guide.html", {
        "sub": sub,
        "active_nav": "guide",
    })


# ── Razorpay: create subscription / order ─────────────────────────────────────

PLAN_PRICES = {"daily": 14900, "monthly": 99900, "yearly": 799900}   # paise
PLAN_NAMES  = {
    "daily":   "TradeAssist Day Pass",
    "monthly": "TradeAssist Pro Monthly",
    "yearly":  "TradeAssist Pro Yearly",
}
PLAN_DAYS   = {"daily": 1, "monthly": 35, "yearly": 370}


def _get_razorpay_client():
    import razorpay
    return razorpay.Client(auth=(settings.RAZORPAY_KEY_ID, settings.RAZORPAY_KEY_SECRET))


@login_required
@require_POST
def razorpay_subscribe(request):
    """
    daily  → Razorpay Order (one-time ₹149) — no recurring
    monthly/yearly → Razorpay Subscription (recurring, auto-creates plan if needed)
    """
    if not settings.RAZORPAY_KEY_ID or not settings.RAZORPAY_KEY_SECRET:
        return JsonResponse({"error": "Payment gateway not configured. Contact support."}, status=503)

    try:
        client = _get_razorpay_client()
    except Exception as e:
        return JsonResponse({"error": f"Payment gateway error: {e}"}, status=503)

    try:
        body = json.loads(request.body)
    except Exception:
        return JsonResponse({"error": "Invalid request"}, status=400)

    plan = body.get("plan", "monthly")
    if plan not in PLAN_PRICES:
        return JsonResponse({"error": "Invalid plan selected"}, status=400)

    user = request.user
    sub  = _get_or_create_subscription(user)

    try:
        # ── Daily = one-time Razorpay Order ──────────────────────────
        if plan == "daily":
            import time as _time
            order = client.order.create({
                "amount": PLAN_PRICES["daily"],
                "currency": "INR",
                "receipt": f"day_{user.id}_{int(_time.time())}",
                "notes": {"user_id": str(user.id), "email": user.email, "plan": "daily"},
            })
            return JsonResponse({
                "ok": True,
                "mode": "order",
                "order_id": order["id"],
                "key_id": settings.RAZORPAY_KEY_ID,
                "plan": "daily",
                "amount": PLAN_PRICES["daily"],
                "name": "TradeAssist Pro",
                "description": "Day Pass — Full Pro access for 1 day",
                "prefill_email": user.email,
                "prefill_name": user.get_full_name() or user.username,
            })

        # ── Monthly / Yearly = Razorpay Subscription ─────────────────
        # Cancel any existing active subscription first
        if sub.razorpay_subscription_id:
            try:
                client.subscription.cancel(sub.razorpay_subscription_id, {"cancel_at_cycle_end": 0})
            except Exception:
                pass

        env_key    = f"RAZORPAY_PLAN_{plan.upper()}_ID"
        rzp_plan_id = os.environ.get(env_key, "").strip()

        if not rzp_plan_id:
            rzp_plan = client.plan.create({
                "period":   "yearly" if plan == "yearly" else "monthly",
                "interval": 1,
                "item": {
                    "name":        PLAN_NAMES[plan],
                    "amount":      PLAN_PRICES[plan],
                    "currency":    "INR",
                    "description": f"TradeAssist {PLAN_NAMES[plan]}",
                },
            })
            rzp_plan_id = rzp_plan["id"]
            os.environ[env_key] = rzp_plan_id
            logger.info(f"Created Razorpay plan {plan}: {rzp_plan_id}")

        subscription = client.subscription.create({
            "plan_id": rzp_plan_id,
            "total_count": 120,
            "quantity": 1,
            "customer_notify": 1,
            "notes": {"user_id": str(user.id), "email": user.email, "plan": plan},
        })
        return JsonResponse({
            "ok": True,
            "mode": "subscription",
            "subscription_id": subscription["id"],
            "key_id": settings.RAZORPAY_KEY_ID,
            "plan": plan,
            "amount": PLAN_PRICES[plan],
            "name": "TradeAssist Pro",
            "description": PLAN_NAMES[plan],
            "prefill_email": user.email,
            "prefill_name": user.get_full_name() or user.username,
        })

    except Exception as e:
        logger.error(f"Razorpay subscribe error [{plan}]: {e}")
        return JsonResponse({"error": str(e)}, status=500)


# ── Razorpay: verify payment ───────────────────────────────────────────────────

@login_required
@require_POST
def razorpay_verify(request):
    """Handles both Order verification (daily) and Subscription verification (monthly/yearly)."""
    body       = json.loads(request.body)
    plan       = body.get("plan", "monthly")
    payment_id = body.get("razorpay_payment_id", "")
    signature  = body.get("razorpay_signature", "")

    if not payment_id or not signature:
        return JsonResponse({"error": "Missing payment details"}, status=400)

    key_secret = settings.RAZORPAY_KEY_SECRET.encode()

    if plan == "daily":
        # Order verification: HMAC(order_id|payment_id)
        order_id = body.get("razorpay_order_id", "")
        if not order_id:
            return JsonResponse({"error": "Missing order ID"}, status=400)
        msg      = f"{order_id}|{payment_id}".encode()
        expected = hmac.new(key_secret, msg, hashlib.sha256).hexdigest()
        ref_id   = order_id
    else:
        # Subscription verification: HMAC(payment_id|subscription_id)
        sub_id = body.get("razorpay_subscription_id", "")
        if not sub_id:
            return JsonResponse({"error": "Missing subscription ID"}, status=400)
        msg      = f"{payment_id}|{sub_id}".encode()
        expected = hmac.new(key_secret, msg, hashlib.sha256).hexdigest()
        ref_id   = sub_id

    if not hmac.compare_digest(expected, signature):
        logger.warning(f"Razorpay signature mismatch for user {request.user.id} plan {plan}")
        return JsonResponse({"error": "Payment signature mismatch — contact support"}, status=400)

    sub = _get_or_create_subscription(request.user)
    sub.razorpay_subscription_id = ref_id
    sub.razorpay_plan_id = plan
    sub.activate(plan, days=PLAN_DAYS[plan])

    plan_label = {"daily": "Day Pass (1 day)", "monthly": "Pro Monthly", "yearly": "Pro Yearly"}
    return JsonResponse({
        "ok": True,
        "message": f"{plan_label.get(plan, 'Pro')} activated! Unlimited signals unlocked.",
        "plan": plan,
    })


# ── Razorpay: webhook ──────────────────────────────────────────────────────────

@csrf_exempt
def razorpay_webhook(request):
    webhook_secret = getattr(settings, "RAZORPAY_WEBHOOK_SECRET", "")
    raw_body = request.body
    signature = request.headers.get("X-Razorpay-Signature", "")

    if webhook_secret and signature:
        mac = hmac.new(webhook_secret.encode(), raw_body, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(mac, signature):
            return JsonResponse({"error": "Invalid signature"}, status=400)

    try:
        payload = json.loads(raw_body)
        event = payload.get("event", "")
        entity = payload.get("payload", {})
    except Exception:
        return JsonResponse({"error": "Bad payload"}, status=400)

    if event in ("subscription.activated", "subscription.charged"):
        sub_entity = entity.get("subscription", {}).get("entity", {})
        notes = sub_entity.get("notes", {})
        user_id = notes.get("user_id")
        plan = notes.get("plan", "monthly")
        sub_id = sub_entity.get("id", "")
        if user_id:
            try:
                user = User.objects.get(id=user_id)
                sub = _get_or_create_subscription(user)
                days = 370 if plan == "yearly" else 35
                sub.razorpay_subscription_id = sub_id
                sub.activate(plan, days=days)
            except User.DoesNotExist:
                pass

    elif event == "subscription.halted":
        sub_entity = entity.get("subscription", {}).get("entity", {})
        notes = sub_entity.get("notes", {})
        user_id = notes.get("user_id")
        if user_id:
            try:
                user = User.objects.get(id=user_id)
                sub = _get_or_create_subscription(user)
                sub.status = Subscription.STATUS_EXPIRED
                sub.save()
            except User.DoesNotExist:
                pass

    elif event == "subscription.cancelled":
        sub_entity = entity.get("subscription", {}).get("entity", {})
        notes = sub_entity.get("notes", {})
        user_id = notes.get("user_id")
        if user_id:
            try:
                user = User.objects.get(id=user_id)
                sub = _get_or_create_subscription(user)
                sub.status = Subscription.STATUS_CANCELLED
                sub.razorpay_subscription_id = ""
                sub.save()
            except User.DoesNotExist:
                pass

    return JsonResponse({"ok": True})


# ── User profile ───────────────────────────────────────────────────────────────

@login_required
def profile(request):
    sub = _get_or_create_subscription(request.user)
    profile = _ensure_profile(request.user)
    token_obj, _ = APIToken.objects.get_or_create(user=request.user)

    if request.method == "POST":
        action = request.POST.get("action")
        if action == "regenerate_token":
            token_obj.regenerate()
            return redirect("accounts:profile")
        phone = request.POST.get("phone", "").strip()
        telegram = request.POST.get("telegram_chat_id", "").strip()
        profile.phone = phone
        profile.telegram_chat_id = telegram
        profile.save()
        return redirect("accounts:profile")
    return render(request, "accounts/profile.html", {
        "sub": sub,
        "profile": profile,
        "api_token": token_obj,
        "active_nav": "profile",
    })


# ── Performance Analytics ──────────────────────────────────────────────────────

@login_required
def performance_analytics(request):
    """
    Signal performance dashboard: win/loss stats, trap breakdown,
    failure reasons, upcoming market events, 7-day trend.
    """
    from .models import MarketEvent
    from .market_events import get_upcoming_events
    from datetime import timedelta
    from django.db.models import Count, Avg

    sub = _get_or_create_subscription(request.user)

    # ── Date range ──
    today  = timezone.localdate()
    cutoff = today - timedelta(days=30)

    resolved = TradeSignal.objects.filter(
        generated_at__date__gte=cutoff,
        outcome__in=["WIN_T1", "WIN_T2", "LOSS", "EXPIRED"],
    )

    total    = resolved.count()
    wins     = resolved.filter(outcome__in=["WIN_T1", "WIN_T2"]).count()
    losses   = resolved.filter(outcome="LOSS").count()
    expired  = resolved.filter(outcome="EXPIRED").count()
    win_rate = round(wins / total * 100, 1) if total else 0

    avg_win_pnl  = resolved.filter(outcome__in=["WIN_T1","WIN_T2"]).aggregate(v=Avg("pnl_pct"))["v"] or 0
    avg_loss_pnl = resolved.filter(outcome="LOSS").aggregate(v=Avg("pnl_pct"))["v"] or 0

    # ── Trap breakdown (for LOSS signals) ──
    trap_counts = (
        resolved.filter(outcome="LOSS")
        .values("trap_type")
        .annotate(n=Count("trap_type"))
        .order_by("-n")
    )
    trap_labels = {
        "STOP_HUNT":  "Stop Hunt",
        "BULL_TRAP":  "Bull Trap",
        "BEAR_TRAP":  "Bear Trap",
        "NEWS_IMPACT":"News Impact",
        "OI_WALL":    "OI Wall",
        "IV_CRUSH":   "IV Crush",
        "MAX_PAIN":   "Max Pain",
        "TECHNICAL":  "Technical",
        "":           "Unanalysed",
    }
    trap_data = [
        {"code": t["trap_type"], "label": trap_labels.get(t["trap_type"], t["trap_type"]), "count": t["n"]}
        for t in trap_counts
    ]

    # ── 7-day daily win rate ──
    daily_stats = []
    for i in range(6, -1, -1):
        d   = today - timedelta(days=i)
        day_sigs = resolved.filter(generated_at__date=d)
        dw  = day_sigs.filter(outcome__in=["WIN_T1","WIN_T2"]).count()
        dt  = day_sigs.count()
        daily_stats.append({
            "date":     d.strftime("%-d %b"),
            "wins":     dw,
            "total":    dt,
            "win_rate": round(dw / dt * 100) if dt else 0,
        })

    # ── Recent LOSS signals with failure reasons ──
    recent_losses = (
        resolved.filter(outcome="LOSS", failure_reason__gt="")
        .select_related()
        .order_by("-generated_at")[:15]
    )

    # ── By-index breakdown ──
    index_stats = []
    for idx in ["NIFTY", "SENSEX"]:
        idx_sigs = resolved.filter(index=idx)
        it = idx_sigs.count()
        iw = idx_sigs.filter(outcome__in=["WIN_T1","WIN_T2"]).count()
        index_stats.append({
            "index":    idx,
            "total":    it,
            "wins":     iw,
            "win_rate": round(iw / it * 100, 1) if it else 0,
        })

    # ── Event risk signals breakdown ──
    event_signals_count = resolved.filter(event_risk__gt="").count()

    # ── Upcoming events ──
    upcoming = get_upcoming_events(days=14)

    return render(request, "accounts/performance.html", {
        "sub":                sub,
        "active_nav":         "performance",
        "today":              today,
        "total":              total,
        "wins":               wins,
        "losses":             losses,
        "expired":            expired,
        "win_rate":           win_rate,
        "avg_win_pnl":        round(avg_win_pnl, 1),
        "avg_loss_pnl":       round(avg_loss_pnl, 1),
        "trap_data":          trap_data,
        "trap_data_json":     json.dumps(trap_data),
        "daily_stats":        daily_stats,
        "daily_stats_json":   json.dumps(daily_stats),
        "recent_losses":      recent_losses,
        "index_stats":        index_stats,
        "event_signals_count": event_signals_count,
        "upcoming_events":    upcoming,
    })


# ── Signal count API (for notification bell) ─────────────────────────────────

@login_required
def signal_count_api(request):
    """Returns count of HIGH-confidence signals generated today (for notification bell)."""
    today   = timezone.localdate()
    count   = TradeSignal.objects.filter(
        generated_at__date=today,
        confidence="HIGH",
    ).count()
    latest  = TradeSignal.objects.filter(
        generated_at__date=today,
        confidence="HIGH",
    ).order_by("-generated_at").first()
    return JsonResponse({
        "count":      count,
        "latest_at":  latest.generated_at.strftime("%H:%M") if latest else None,
        "latest_idx": latest.index if latest else None,
        "latest_dir": latest.direction if latest else None,
    })


# ── Strategy Builder ──────────────────────────────────────────────────────────

@login_required
def strategy_builder(request):
    """Option strategy builder with payoff diagram."""
    sub = _get_or_create_subscription(request.user)
    return render(request, "accounts/strategy_builder.html", {
        "sub":        sub,
        "active_nav": "strategy_builder",
    })


# ── Token Login ───────────────────────────────────────────────────────────────

@csrf_exempt
@require_POST
def token_login(request):
    """Login with API token — returns session cookie (for browser) or JSON (for API)."""
    try:
        body = json.loads(request.body)
        key = body.get("token", "").strip()
    except Exception:
        key = request.POST.get("token", "").strip()

    if not key:
        return JsonResponse({"error": "Token required"}, status=400)

    try:
        token_obj = APIToken.objects.select_related("user").get(key=key, is_active=True)
    except APIToken.DoesNotExist:
        return JsonResponse({"error": "Invalid or inactive token"}, status=401)

    user = token_obj.user
    token_obj.last_used = timezone.now()
    token_obj.save(update_fields=["last_used"])

    _get_or_create_subscription(user)
    login(request, user, backend="django.contrib.auth.backends.ModelBackend")

    redirect_url = request.GET.get("next", "/signals/")
    return JsonResponse({"ok": True, "redirect": redirect_url})


@login_required
@require_POST
def regenerate_token(request):
    """Regenerate API token for logged-in user."""
    token_obj, _ = APIToken.objects.get_or_create(user=request.user)
    token_obj.regenerate()
    return JsonResponse({"ok": True, "token": token_obj.key})


@require_POST
def token_login_form(request):
    """Form-based token login (non-AJAX fallback)."""
    key = request.POST.get("token", "").strip()
    if not key:
        return render(request, "accounts/login.html", {
            "GOOGLE_CLIENT_ID": settings.GOOGLE_CLIENT_ID,
            "error": "Please enter your API token.",
            "active_tab": "token",
        })
    try:
        token_obj = APIToken.objects.select_related("user").get(key=key, is_active=True)
    except APIToken.DoesNotExist:
        return render(request, "accounts/login.html", {
            "GOOGLE_CLIENT_ID": settings.GOOGLE_CLIENT_ID,
            "error": "Invalid or inactive API token.",
            "active_tab": "token",
        })
    token_obj.last_used = timezone.now()
    token_obj.save(update_fields=["last_used"])
    _get_or_create_subscription(token_obj.user)
    login(request, token_obj.user, backend="django.contrib.auth.backends.ModelBackend")
    return redirect(request.GET.get("next", "/signals/"))


# ── Signal History / Listing Page ─────────────────────────────────────────────

@login_required
def signals_page(request):
    """
    Signal listing page: shows today's TradeSignal objects with generated time,
    direction, outcome badge, and resolution note (why success / why failed).
    When a new signal fires in the opposite direction, the old one is auto-resolved
    by signal_engine._auto_resolve_previous() — see that function for logic.
    """
    index = request.GET.get("index", "NIFTY").upper()
    if index not in ("NIFTY", "SENSEX", "BANKNIFTY"):
        index = "NIFTY"

    sub = _get_or_create_subscription(request.user)
    today = timezone.localdate()

    # Today's signals (newest first for cards, reversed for timeline)
    signals = TradeSignal.objects.filter(
        index=index,
        generated_at__date=today,
    ).order_by("-generated_at")

    # Stats
    today_stats = _today_signal_stats(index)

    # Market status for banner
    import pytz
    from datetime import datetime as _dt
    _ist = pytz.timezone("Asia/Kolkata")
    _now = timezone.now().astimezone(_ist)
    _hour, _min = _now.hour, _now.minute
    _wday = _now.weekday()
    if _wday >= 5:
        _ms_status = "WEEKEND"
        _ms_reason = "Markets closed on weekends"
        _ms_next   = "Monday 9:15 AM"
        _sess_pct  = 0
    elif _hour < 9 or (_hour == 9 and _min < 15):
        _ms_status = "PRE_MARKET"
        _ms_reason = "Pre-market session"
        _ms_next   = "9:15 AM today"
        _sess_pct  = 0
    elif _hour > 15 or (_hour == 15 and _min > 30):
        _ms_status = "POST_MARKET"
        _ms_reason = "Market closed for the day"
        _ms_next   = "Tomorrow 9:15 AM"
        _sess_pct  = 100
    else:
        _ms_status = "OPEN"
        _ms_reason = "Market is open — signals generate every 20 min"
        _ms_next   = "3:30 PM"
        _open_mins = (_hour - 9) * 60 + _min - 15
        _sess_pct  = min(100, round(_open_mins / 375 * 100))

    market_status = {
        "status":      _ms_status,
        "reason":      _ms_reason,
        "next_open":   _ms_next,
        "session_pct": _sess_pct,
    }

    # IV data (best-effort)
    iv_data = None
    try:
        iv_data = _get_iv_rank(index)
    except Exception:
        pass

    # Free signal limit
    free_left = None
    if not sub.is_pro:
        profile, _ = UserProfile.objects.get_or_create(user=request.user)
        free_left = max(0, UserProfile.FREE_DAILY_LIMIT - profile.signals_used_today)

    return render(request, "accounts/signals.html", {
        "active_nav":    "signals_hist",
        "index":         index,
        "indices":       ["NIFTY", "SENSEX", "BANKNIFTY"],
        "signals":       signals,
        "today_stats":   today_stats,
        "market_status": market_status,
        "iv_data":       iv_data,
        "free_left":     free_left,
        "sub":           sub,
        "prediction":    None,
    })
