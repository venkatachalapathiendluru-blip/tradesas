import hmac
import hashlib
import json
import os
import logging
import secrets
import urllib.parse
import requests

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login, logout
from django.contrib.auth.models import User
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import render, redirect
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.csrf import csrf_exempt, ensure_csrf_cookie
from django.views.decorators.http import require_POST, require_GET
from django_ratelimit.decorators import ratelimit

from .models import UserProfile, Subscription, TradeSignal, APIToken
from . import pin_security
from accounts.signal_grading import is_loss as _sg_is_loss, is_win as _sg_is_win, outcome_view as _sg_outcome_view

logger = logging.getLogger(__name__)


# ── Helpers ────────────────────────────────────────────────────────────────────

def _safe_redirect_url(request, default="/signals/"):
    """Validate redirect URL to prevent open redirect attacks."""
    from django.utils.http import url_has_allowed_host_and_scheme
    next_url = request.GET.get("next", default)
    if url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
        return next_url
    return default


def _get_or_create_subscription(user):
    sub, created = Subscription.objects.get_or_create(user=user)
    if created and not user.is_staff and not user.is_superuser:
        sub.start_trial(days=7)
    return sub


def _normalize_in_phone(raw):
    """Indian mobile → 10 digits ('+91 98765-43210' → '9876543210'); '' if invalid."""
    import re as _re

    digits = _re.sub(r"\D", "", raw or "")
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    return digits if _re.fullmatch(r"[6-9]\d{9}", digits) else ""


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
    signals = TradeSignal.objects.filter(direction__in=["CE", "PE"]).order_by(
        "-generated_at"
    )[:6]

    oc_map = {
        "WIN_T2": ("T2 Hit", "win"),
        "WIN_T1": ("T1 Hit", "win"),
        "LOSS": ("Loss", "loss"),
        "PENDING": ("Live", "live"),
        "EXPIRED": ("Expired", "neut"),
    }
    data = []
    for s in signals:
        lbl, css = (_sg_outcome_view(s.outcome, s.pnl_pct) if s.outcome == "EXPIRED"
                    else oc_map.get(s.outcome, ("—", "neut")))
        if s.outcome == "EXPIRED":
            css = "win" if css.startswith("win") else "loss"
        pnl = round(float(s.pnl_pct), 1) if s.pnl_pct is not None else None
        # Sanity guard: a resolution computed against bad data (e.g. the
        # pre-rescale stale-level signals) can claim ±100% — never show an
        # absurd figure on the public feed.
        if pnl is not None and abs(pnl) >= 95:
            pnl = None
        data.append(
            {
                "direction": s.direction,
                "index": s.index,
                "strike": s.strike,
                "confidence": s.confidence,
                "entry_lo": round(float(s.entry_lo), 0) if s.entry_lo else None,
                "entry_hi": round(float(s.entry_hi), 0) if s.entry_hi else None,
                "outcome_label": lbl,
                "outcome_css": css,
                "is_open": s.outcome == "PENDING",
                "pnl_pct": pnl,
                "generated_at": s.generated_at.astimezone(_ist).strftime("%d %b %H:%M"),
            }
        )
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
            quotes = fetch_market_quotes(
                ["NSE_INDEX|Nifty 50", "NSE_INDEX|Nifty Bank", "BSE_INDEX|SENSEX"]
            )
            nifty = quotes.get("NSE_INDEX|Nifty 50", {})
            bnk = quotes.get("NSE_INDEX|Nifty Bank", {})
            snsx = quotes.get("BSE_INDEX|SENSEX", {})
            return JsonResponse(
                {
                    "ok": True,
                    "nifty": {
                        "price": nifty.get("ltp", 0),
                        "chg": nifty.get("net_change", 0),
                        "pct": nifty.get("change_percent", 0),
                    },
                    "banknifty": {
                        "price": bnk.get("ltp", 0),
                        "chg": bnk.get("net_change", 0),
                        "pct": bnk.get("change_percent", 0),
                    },
                    "sensex": {
                        "price": snsx.get("ltp", 0),
                        "chg": snsx.get("net_change", 0),
                        "pct": snsx.get("change_percent", 0),
                    },
                    "vix": vix,
                }
            )
    except Exception:
        pass
    return JsonResponse({"ok": False, "vix": vix})


# ── Auth Views ─────────────────────────────────────────────────────────────────


@ratelimit(key="ip", rate="10/m", method="POST", block=True)
@ensure_csrf_cookie
def login_page(request):
    if request.user.is_authenticated:
        return redirect("accounts:signals")

    # POST-redirect-GET: failures redirect with an error code so a browser
    # reload is a clean GET (previously the error page WAS the POST response,
    # and reload re-submitted the form — the error looked permanent).
    _ERRORS = {"cred": "Invalid username or password."}
    error = _ERRORS.get(request.GET.get("err", ""), "")

    if request.method == "POST":
        from django.contrib.auth import authenticate

        username = request.POST.get("username", "").strip()
        password = request.POST.get("password", "").strip()
        # Empty fields are blocked client-side by the `required` attributes;
        # if an empty POST still arrives it simply fails auth below (no
        # separate "enter both fields" message to get stuck on).
        user = authenticate(request, username=username, password=password) if (username and password) else None
        if not user and "@" in username:
            # Email-based login: look up username by email
            try:
                db_user = User.objects.get(email=username)
                user = authenticate(
                    request, username=db_user.username, password=password
                )
            except User.DoesNotExist:
                pass
        if user:
            login(request, user)
            sub = _get_or_create_subscription(user)
            profile = _ensure_profile(user)
            from accounts.models import UserAuditLog
            UserAuditLog.log("LOGIN_OK", user=user, request=request)
            # Flag to show daily trading tips modal on landing page
            request.session['show_daily_modal'] = True
            # Route based on user state
            next_url = request.GET.get("next", "")
            if (
                next_url
                and "login" not in next_url
                and url_has_allowed_host_and_scheme(
                    next_url, allowed_hosts={request.get_host()}
                )
            ):
                return redirect(next_url)
            if not profile.risk_agreed_at:
                return redirect("/onboarding/")
            return redirect("/marketdata/war-room/")
        from accounts.models import UserAuditLog
        UserAuditLog.log("LOGIN_FAIL", request=request, success=False,
                         detail={"username_attempted": username[:50]})
        _next = request.GET.get("next", "")
        return redirect(f"/login/?err=cred{'&next=' + _next if _next else ''}#login-form")

    return render(
        request,
        "accounts/login.html",
        {
            "GOOGLE_CLIENT_ID": settings.GOOGLE_CLIENT_ID,
            "error": error,
            "track": _public_track_record(),
            "features": [
                "Live CE/PE trade calls",
                "OI heatmap & Max Pain",
                "Sniper entry levels",
                "Reversal signals with PRI score",
            ],
        },
    )


def logout_view(request):
    if request.user.is_authenticated:
        from accounts.models import UserAuditLog
        UserAuditLog.log("LOGOUT", user=request.user, request=request)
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
        raw_phone = request.POST.get("phone", "").strip()
        phone = _normalize_in_phone(raw_phone)

        if not username or not email or not password:
            error = "Username, email and password are required."
        elif raw_phone and not phone:
            error = "Enter a valid 10-digit Indian mobile number."
        elif password != password2:
            error = "Passwords do not match."
        elif len(password) < 6:
            error = "Password must be at least 6 characters."
        elif User.objects.filter(username=username).exists():
            error = "Username already taken. Please choose another."
        elif User.objects.filter(email=email).exists():
            error = "An account with this email already exists. Please sign in."
        else:
            user = User.objects.create_user(
                username=username, email=email, password=password
            )
            if full_name:
                parts = full_name.split(" ", 1)
                user.first_name = parts[0]
                user.last_name = parts[1] if len(parts) > 1 else ""
                user.save()
            _get_or_create_subscription(user)
            _profile = _ensure_profile(user)
            if phone:
                _profile.phone = phone
                _profile.save(update_fields=["phone"])
            login(request, user)
            from accounts.welcome_email import send_welcome_email, notify_admin_new_user

            send_welcome_email(user)
            notify_admin_new_user(user)
            # Award referral credit if signup used a referral code
            ref_code = request.POST.get("ref", "").strip().upper()
            if ref_code:
                _apply_referral_code(user, ref_code)
            return redirect("/signals/?welcome=1")

    return (
        JsonResponse({"ok": False, "error": error}, status=400)
        if request.headers.get("X-Requested-With") == "XMLHttpRequest" and error
        else render(
            request,
            "accounts/login.html",
            {
                "GOOGLE_CLIENT_ID": settings.GOOGLE_CLIENT_ID,
                "error": error,
                "track": _public_track_record(),
                "active_tab": "register",
            },
        )
    )


@ratelimit(key="ip", rate="20/m", method="POST", block=True)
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
    except Exception:
        logger.warning("google_auth: tokeninfo request failed", exc_info=True)
        return JsonResponse({"error": "Could not reach Google"}, status=502)

    if "error_description" in info or "error" in info:
        return JsonResponse({"error": "Google verification failed"}, status=401)
    # tokeninfo validates Google's signature, not the audience: a token minted
    # for ANY other site's client ID would otherwise log its holder in here.
    if not settings.GOOGLE_CLIENT_ID or info.get("aud") != settings.GOOGLE_CLIENT_ID:
        return JsonResponse({"error": "Google verification failed"}, status=401)

    email = info.get("email", "").strip()
    if not email:
        return JsonResponse({"error": "No email in Google token"}, status=401)
    if info.get("email_verified") != "true":
        return JsonResponse({"error": "Google email not verified"}, status=401)

    user, created, err = _google_account_for(info)
    if err:
        return JsonResponse({"error": _GOOGLE_LINK_MESSAGES[err]}, status=409)

    login(request, user, backend="django.contrib.auth.backends.ModelBackend")
    if created:
        from accounts.welcome_email import send_welcome_email, notify_admin_new_user

        send_welcome_email(user)
        notify_admin_new_user(user)
        return JsonResponse({"ok": True, "redirect": "/signals/?welcome=1"})
    return JsonResponse({"ok": True, "redirect": "/signals/"})


_GOOGLE_LINK_MESSAGES = {
    "link_required": "An account with this email already exists. Sign in with your password.",
    "account_conflict": "This email belongs to an account linked to a different Google login.",
    "no_subject": "Google verification failed",
}


def _google_account_for(info):
    """(user, created, error_code) for a verified Google identity.

    Never silently attaches a Google identity to an account someone else may
    control: an existing account with a usable password (registered without
    email verification) or one already linked to another Google ID is
    refused. Only accounts without a password (created by Google sign-in or
    by an admin) are linked by email.
    """
    google_id = (info.get("sub") or "").strip()
    if not google_id:
        return None, False, "no_subject"
    email = (info.get("email") or "").strip()
    name = info.get("name", email.split("@")[0])
    first = info.get("given_name", name)
    last = info.get("family_name", "")

    profile = UserProfile.objects.filter(google_id=google_id).select_related("user").first()
    created = False
    if profile:
        user = profile.user
    else:
        matches = list(User.objects.filter(email__iexact=email)[:2])
        if len(matches) > 1:
            return None, False, "account_conflict"
        if matches:
            user = matches[0]
            linked = UserProfile.objects.filter(user=user).values_list("google_id", flat=True).first()
            if linked and linked != google_id:
                return None, False, "account_conflict"
            if user.has_usable_password():
                return None, False, "link_required"
            user.first_name = user.first_name or first
            user.last_name = user.last_name or last
            user.save()
        else:
            user = User.objects.create_user(
                username=email, email=email, first_name=first, last_name=last
            )  # no password: Google is this account's only sign-in
            created = True

    _ensure_profile(user, google_id=google_id, avatar=info.get("picture", ""))
    _get_or_create_subscription(user)
    return user, created, None


def google_login_redirect(request):
    """Standard OAuth2 redirect — send user to Google's login page."""
    client_id = getattr(settings, "GOOGLE_CLIENT_ID", "")
    if not client_id:
        return redirect("/login/?google_error=not_configured")
    # State is SIGNED (HMAC + timestamp via SECRET_KEY), not just random.
    # The callback host is hardcoded to app.sivround.com, but users — mobile
    # especially — often start the flow on another host (sivround.com, ngrok,
    # in-app browsers that isolate cookies). The session cookie that used to
    # hold the state doesn't survive that hop, which made the callback fail
    # with state_mismatch. The signature makes the state self-validating, so
    # a lost session no longer kills the login; the session copy below is
    # kept as an extra binding check for browsers where the cookie survives.
    from django.core import signing

    state = signing.dumps(
        {"nonce": secrets.token_urlsafe(16)}, salt="google-oauth-state"
    )
    request.session["google_oauth_state"] = state
    redirect_uri = settings.GOOGLE_OAUTH_REDIRECT_URI
    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": "openid email profile",
        "state": state,
        "access_type": "online",
        # No "prompt": "select_account" — that forced Google's account-chooser
        # page on EVERY login. Without it Google signs returning single-account
        # users straight through and still shows the chooser when ambiguous.
    }
    return redirect(
        "https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode(params)
    )


def google_login_callback(request):
    """Handle Google OAuth2 callback — exchange code, get user info, log in."""
    error = request.GET.get("error")
    if error:
        # Fixed codes only — never reflect provider text into the login page.
        return redirect(
            "/login/?google_error=" + ("cancelled" if error == "access_denied" else "provider_error")
        )

    code = request.GET.get("code", "")
    state = request.GET.get("state", "")
    stored_state = request.session.pop("google_oauth_state", None)

    # Primary check: the state must carry a valid, fresh signature we issued
    # (10-minute window). This works even when the session cookie was lost
    # between redirect and callback — the mobile state_mismatch case.
    from django.core import signing

    try:
        signing.loads(state, salt="google-oauth-state", max_age=600)
    except signing.BadSignature:  # covers SignatureExpired too
        return redirect("/login/?google_error=state_mismatch")

    # Secondary check: when the session DID survive, the state must also be
    # the exact one stored for this browser session (stricter CSRF binding).
    if stored_state is not None and state != stored_state:
        return redirect("/login/?google_error=state_mismatch")
    if not code:
        return redirect("/login/?google_error=no_code")

    redirect_uri = settings.GOOGLE_OAUTH_REDIRECT_URI
    try:
        token_resp = requests.post(
            "https://oauth2.googleapis.com/token",
            data={
                "code": code,
                "client_id": settings.GOOGLE_CLIENT_ID,
                "client_secret": settings.GOOGLE_CLIENT_SECRET,
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
            },
            timeout=10,
        )
        token_data = token_resp.json()
    except Exception as e:
        return redirect("/login/?google_error=token_exchange_failed")

    if "error" in token_data:
        return redirect("/login/?google_error=token_error")

    id_token = token_data.get("id_token", "")
    if not id_token:
        return redirect("/login/?google_error=no_id_token")

    # Decode the id_token locally instead of a second Google round trip
    # (tokeninfo). Per OIDC spec, signature verification may be skipped when
    # the token was received directly from Google's token endpoint over TLS —
    # we still validate the security-relevant claims (issuer, audience, expiry).
    try:
        import base64 as _b64
        import time as _time

        _payload_b64 = id_token.split(".")[1]
        _payload_b64 += "=" * (-len(_payload_b64) % 4)
        info = json.loads(_b64.urlsafe_b64decode(_payload_b64))
        if info.get("iss") not in ("accounts.google.com", "https://accounts.google.com"):
            return redirect("/login/?google_error=verification_failed")
        if info.get("aud") != settings.GOOGLE_CLIENT_ID:
            return redirect("/login/?google_error=verification_failed")
        if int(info.get("exp", 0)) < _time.time():
            return redirect("/login/?google_error=verification_failed")
    except Exception:
        return redirect("/login/?google_error=verification_failed")

    email = (info.get("email") or "").strip()
    # Decoded JWT gives a real boolean; tokeninfo used to give the string "true"
    if not email or info.get("email_verified") not in (True, "true"):
        return redirect("/login/?google_error=email_not_verified")

    user, created, err = _google_account_for(info)
    if err:
        return redirect(f"/login/?google_error={err}")
    login(request, user, backend="django.contrib.auth.backends.ModelBackend")
    request.session['show_daily_modal'] = True
    if created:
        from accounts.welcome_email import send_welcome_email, notify_admin_new_user

        send_welcome_email(user)
        notify_admin_new_user(user)
        return redirect("/onboarding/?welcome=1")
    profile = UserProfile.objects.filter(user=user).first()
    if not profile or not profile.risk_agreed_at:
        return redirect("/onboarding/")
    # Direct to war-room — /marketdata/daily-setup/ is just a 301 to it
    return redirect("/marketdata/war-room/")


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

    summary = next(
        (s for s in (trade_data.get("summaries") or []) if s["index"] == index), None
    )

    # If no signal was generated, build prediction from live option chain cache
    if not summary:
        try:
            from optionchain.data_cache import get as dc_get

            cached = dc_get(index)
            if not cached or not cached.get("spot"):
                return None
            spot_c = float(cached["spot"])
            sig_c = cached.get("signal") or {}
            prem = float(sig_c.get("premium") or 0)
            STEP = {"NIFTY": 50, "SENSEX": 100}
            step = STEP.get(index, 50)
            atm_c = int(cached.get("atm") or round(spot_c / step) * step)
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
                "index": index,
                "spot": round(spot_c, 1),
                "atm": atm_c,
                "pcr": round(float(cached.get("pcr") or 1.0), 2),
                "support": int(cached.get("pe_wall") or atm_c - step * 3),
                "resistance": int(cached.get("ce_wall") or atm_c + step * 3),
                "max_pain": int(cached.get("max_pain") or atm_c),
                "direction": direction,
                "confidence": conf_label,
                "confidence_score": conf_score,
                "strike": atm_c,
                "entry_lo": entry_lo,
                "entry_hi": entry_hi,
                "target1": round(entry_hi * 1.5, 0),
                "target2": round(entry_hi * 2.0, 0),
                "stop_loss": round(entry_lo * 0.60, 0),
                "reason": "Live option chain data. Confirm trend at 10:00 AM.",
            }
        except Exception as e:
            logger.debug("Prediction fallback fetch failed for %s: %s", index, e)
            return None

    spot = summary.get("spot", 0)
    direction = summary.get("direction", "WAIT")
    strike = summary.get("strike", 0)
    entry_lo = summary.get("entry_lo", 0)
    entry_hi = summary.get("entry_hi", 0)
    target1 = summary.get("target1", 0)
    target2 = summary.get("target2", 0)
    stop_loss = summary.get("stop_loss", 0)
    pcr = summary.get("pcr", 1.0)
    support = summary.get("support", 0)
    resistance = summary.get("resistance", 0)
    max_pain = summary.get("max_pain", 0)
    confidence = summary.get("confidence", "LOW")
    score = summary.get("confidence_score", 0)
    reason = summary.get("reason", "")

    # ── Time window context ──
    if mins < 555:
        curr_window, action = "PRE_MARKET", "PREPARE"
        advice = "Market opens 9:15 AM. Study overnight gaps and yesterday's OI levels. Set alerts."
        entry_win = "10:00 AM – 11:30 AM after trend confirms"
    elif mins < 570:
        curr_window, action = "OPENING_AUCTION", "AVOID"
        advice = "Opening auction (9:15–9:30). Prices are artificial — algo robots set fake levels."
        entry_win = "10:00 AM – 11:30 AM"
    elif 570 <= mins < 600:
        curr_window, action = "OPENING_TRAP", "AVOID"
        advice = "First 30 min after open dominated by gap fills and false moves. Do NOT trade yet."
        entry_win = "10:00 AM – 11:30 AM"
    elif 600 <= mins < 690:
        curr_window, action = "MORNING_TREND", "ENTER_NOW"
        advice = "BEST entry window. Real volume, trend establishing. Risk/reward is optimal right now."
        entry_win = "Now – 11:30 AM"
    elif 690 <= mins < 810:
        curr_window, action = "MIDDAY_CHOP", "HOLD"
        advice = "Volume drying up — typical midday lull. Hold with trailing SL. No new entries."
        entry_win = "Wait for 1:30 PM afternoon window"
    elif 810 <= mins < 885:
        curr_window, action = "AFTERNOON_PUSH", "SECOND_ENTRY"
        advice = "Afternoon session. FII/DII rebalancing continues morning direction. Second entry window."
        entry_win = "Now – 2:45 PM (mandatory exit)"
    elif 885 <= mins < 930:
        curr_window, action = "CLOSING_TRAP", "EXIT_ALL"
        advice = "DANGER ZONE. Market makers force random moves to expire options worthless. Exit ALL."
        entry_win = "No new entries. Exit only."
    else:
        curr_window, action = "CLOSED", "PLAN"
        advice = "Market closed. Review today's signal outcomes and plan for tomorrow."
        entry_win = "Tomorrow 10:00 AM – 11:30 AM"

    # ── Trap analysis ──
    traps = []
    iv_rank = iv_data.get("iv_rank", 0) if iv_data else 0

    if pcr > 1.5:
        traps.append(
            {
                "type": "BULL_TRAP",
                "color": "warn",
                "icon": "bi-exclamation-triangle-fill",
                "title": f"Bull Trap Risk — PCR {pcr:.2f}",
                "desc": "PCR > 1.5 = retail heavily bullish. Big players historically fade extreme PCR and trigger stop-hunts.",
                "action": "Reduce position size by 50%. Keep SL strict — don't move it.",
            }
        )
    elif pcr < 0.7:
        traps.append(
            {
                "type": "BEAR_TRAP",
                "color": "warn",
                "icon": "bi-exclamation-triangle-fill",
                "title": f"Bear Trap Risk — PCR {pcr:.2f}",
                "desc": "PCR < 0.7 = retail is aggressively bearish. Smart money may squeeze shorts upward.",
                "action": "Avoid aggressive PE buying. Wait for 10-min candle confirmation before entry.",
            }
        )

    if spot and max_pain and abs(spot - max_pain) < 400:
        direction_to_pain = "DOWN" if spot > max_pain else "UP"
        traps.append(
            {
                "type": "MAX_PAIN",
                "color": "info",
                "icon": "bi-bullseye",
                "title": f"Max Pain Pull — ₹{int(max_pain)}",
                "desc": f"Spot (₹{int(spot)}) is within 400 pts of Max Pain (₹{int(max_pain)}). MMs profit when price expires near here.",
                "action": f"Expect gradual pull {direction_to_pain} toward ₹{int(max_pain)} by expiry. Don't fight it.",
            }
        )

    if direction == "CE" and resistance and spot < resistance:
        traps.append(
            {
                "type": "OI_WALL",
                "color": "bear",
                "icon": "bi-bricks",
                "title": f"Call OI Wall at ₹{int(resistance)}",
                "desc": f"Massive call writing creates ceiling at ₹{int(resistance)}. Spot will struggle to break through on first attempt.",
                "action": f"Book 50% CE profit when spot approaches ₹{int(resistance - 50)}. Don't be greedy.",
            }
        )
    elif direction == "PE" and support and spot > support:
        traps.append(
            {
                "type": "OI_WALL",
                "color": "bear",
                "icon": "bi-bricks",
                "title": f"Put OI Wall at ₹{int(support)}",
                "desc": f"Massive put writing creates floor at ₹{int(support)}. PEs lose value rapidly near this support.",
                "action": f"Book 50% PE profit when spot approaches ₹{int(support + 50)}.",
            }
        )

    if iv_rank > 75:
        traps.append(
            {
                "type": "IV_CRUSH",
                "color": "bear",
                "icon": "bi-cash-stack",
                "title": f"IV Crush Risk — Rank {iv_rank:.0f}%",
                "desc": "Option premiums are 2× more expensive than normal. Even correct direction loses if IV falls.",
                "action": "Use spreads instead of naked buying. Or target minimum 2× your entry price as target.",
            }
        )
    elif iv_rank < 25 and iv_rank > 0:
        traps.append(
            {
                "type": "LOW_IV",
                "color": "bull",
                "icon": "bi-check-circle-fill",
                "title": f"IV Cheap — Great for Buyers (Rank {iv_rank:.0f}%)",
                "desc": "Premiums are in the lowest quartile of the year. Option buyers have a structural edge right now.",
                "action": "This is a good time to buy options. Normal sizing is appropriate.",
            }
        )

    # ── Psychology narrative ──
    narrative = []
    if direction == "CE":
        narrative.append(f"Institutions are positioned BULLISH on {index}.")
        if pcr > 1.2:
            narrative.append(
                f"PCR of {pcr:.2f} confirms strong put writing by smart money — they're hedging a rise."
            )
        narrative.append(
            f"Enter {strike}CE on any dip into the ₹{int(entry_lo)}–{int(entry_hi)} zone."
        )
        narrative.append(
            f"Book 50% at ₹{int(target1)} (morning target), trail remaining with SL at ₹{int(target2 * 0.85):.0f} for ₹{int(target2)} by afternoon."
        )
        narrative.append(
            "MANDATORY EXIT: Close everything before 2:45 PM. No overnight holding."
        )
    elif direction == "PE":
        narrative.append(f"Institutional flow is BEARISH on {index}.")
        if pcr < 0.8:
            narrative.append(
                f"PCR of {pcr:.2f} shows aggressive call writing — bears are confident."
            )
        narrative.append(
            f"Enter {strike}PE on any bounce into the ₹{int(entry_lo)}–{int(entry_hi)} zone."
        )
        narrative.append(
            f"Book 50% at ₹{int(target1)}, trail rest with SL at ₹{int(target1 * 0.9):.0f} for ₹{int(target2)} target."
        )
        narrative.append("MANDATORY EXIT: Close all positions before 2:45 PM.")
    else:
        narrative.append(
            f"No clear directional edge on {index} right now — signals are mixed."
        )
        narrative.append(
            "Do NOT trade without confirmation. Random entries on 50/50 signals destroy capital."
        )
        narrative.append(
            "Wait for either RSI + EMA + PCR alignment before entering. Patience is a position."
        )

    # ── R:R ratio ──
    rr = 0.0
    if direction != "WAIT" and entry_hi > 0 and stop_loss > 0 and target2 > 0:
        risk = entry_hi - stop_loss
        reward = target2 - entry_hi
        rr = round(reward / risk, 1) if risk > 0 else 0.0

    # ── Time roadmap ──
    time_plan = [
        {
            "time": "9:15–9:30",
            "action": "WATCH",
            "label": "Pre-open",
            "bg": "rgba(59,130,246,0.08)",
            "border": "var(--info)",
            "desc": "Check overnight gaps. Identify if index is gapping up/down. Note yesterday's max OI levels.",
        },
        {
            "time": "9:30–10:00",
            "action": "AVOID",
            "label": "Opening Trap",
            "bg": "rgba(244,63,94,0.08)",
            "border": "var(--bear)",
            "desc": "Algo robots dominate. Large retailers get trapped by false breakouts. WAIT and observe direction.",
        },
        {
            "time": "10:00–11:30",
            "action": "BEST",
            "label": "Primary Entry ← BEST",
            "bg": "rgba(34,197,94,0.08)",
            "border": "var(--bull)",
            "desc": f"{'BUY ' + str(strike) + ('CE' if direction == 'CE' else 'PE' if direction == 'PE' else '') + ' at ₹' + str(int(entry_lo)) + '–' + str(int(entry_hi)) if direction != 'WAIT' else 'Enter if signal confirms with volume'}.",
        },
        {
            "time": "11:30–1:30",
            "action": "HOLD",
            "label": "Midday Hold",
            "bg": "rgba(234,179,8,0.06)",
            "border": "var(--warn)",
            "desc": "Volume dries up. Price chops sideways. Hold existing position with trailing SL. No new entries.",
        },
        {
            "time": "1:30–2:45",
            "action": "SECOND",
            "label": "Afternoon Push",
            "bg": "rgba(59,130,246,0.08)",
            "border": "var(--info)",
            "desc": f"Second entry window. Book ₹{int(target1)} if not done. Add to position if momentum continues toward ₹{int(target2)}.",
        },
        {
            "time": "2:45–3:15",
            "action": "EXIT",
            "label": "MANDATORY EXIT ⚠️",
            "bg": "rgba(244,63,94,0.12)",
            "border": "var(--bear)",
            "desc": "Exit ALL positions. No exceptions. Closing trap is real — MM creates chaos to expire options worthless.",
        },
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
    """
    Compute best trade right now across all indices for the side panel.
    Reads the most-recent TradeSignal from DB (generated by Celery every 5 min)
    and enriches with live option chain data. No longer imports the deprecated
    accounts/signal_engine.py.
    """
    try:
        from optionchain.services import fetch_option_chain_cached

        candidates = []
        summaries = []

        for idx in ["NIFTY", "SENSEX"]:
            # Use most-recent Celery-generated signal (avoids double-computing)
            sig = (
                TradeSignal.objects.filter(index=idx, outcome="PENDING")
                .order_by("-generated_at")
                .first()
            )
            if not sig:
                continue

            spot = float(sig.spot or 0)
            atm  = int(sig.atm or spot)
            vix  = float(sig.vix or 0)
            pcr  = float(sig.pcr or 1.0)

            try:
                data, _, _, _, max_pain, step, _ = fetch_option_chain_cached(index=idx)
                valid_ce = [x for x in data if x.get("call_oi", 0) > 0]
                valid_pe = [x for x in data if x.get("put_oi", 0) > 0]
                max_ce = max(valid_ce, key=lambda x: x["call_oi"]) if valid_ce else {}
                max_pe = max(valid_pe, key=lambda x: x["put_oi"]) if valid_pe else {}
                resistance = int(max_ce.get("strike") or max_ce.get("strikePrice") or atm)
                support    = int(max_pe.get("strike") or max_pe.get("strikePrice") or atm)
            except Exception:
                resistance = support = atm
                max_pain = atm

            dist_to_res = resistance - spot
            dist_to_sup = spot - support
            momentum = "UP" if dist_to_sup < dist_to_res else "DOWN"

            s = {
                "direction": sig.direction,
                "confidence": sig.confidence,
                "confidence_score": float(sig.confidence_score or 0),
                "strike": sig.strike,
                "entry_lo": float(sig.entry_lo or 0),
                "entry_hi": float(sig.entry_hi or 0),
                "target1": float(sig.target1 or 0),
                "target2": float(sig.target2 or 0),
                "stop_loss": float(sig.stop_loss or 0),
                "reason": getattr(sig, "resolution_note", "") or "",
                "sniper_bias": "",
            }

            summaries.append({
                "index": idx,
                "spot": round(spot, 1),
                "atm": atm,
                "vix": round(vix, 1),
                "pcr": round(pcr, 2),
                "support": support,
                "resistance": resistance,
                "max_pain": int(max_pain or atm),
                "dist_to_res": round(dist_to_res, 0),
                "dist_to_sup": round(dist_to_sup, 0),
                "momentum": momentum,
                **s,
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
        today = timezone.localdate()
        signals = TradeSignal.objects.filter(index=index, generated_at__date=today)
        total = signals.count()
        _rows = list(signals.values_list("outcome", "pnl_pct"))
        wins = sum(1 for o, p in _rows if _sg_is_win(o, p))
        losses = sum(1 for o, p in _rows if _sg_is_loss(o, p))
        expired = 0   # time exits count as wins/losses by their P&L
        pending = signals.filter(outcome="PENDING").count()
        resolved_to_date = wins + losses + expired
        win_rate = (
            round(wins / resolved_to_date * 100) if resolved_to_date > 0 else None
        )
        best = (
            signals.filter(outcome__in=["WIN_T1", "WIN_T2"])
            .order_by("-pnl_pct")
            .first()
        )
        return {
            "total": total,
            "wins": wins,
            "losses": losses,
            "expired": expired,
            "pending": pending,
            "win_rate": win_rate,
            "best_pnl": round(best.pnl_pct, 1) if best and best.pnl_pct else None,
        }
    except Exception:
        return {
            "total": 0,
            "wins": 0,
            "losses": 0,
            "expired": 0,
            "pending": 0,
            "win_rate": None,
            "best_pnl": None,
        }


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

        df_vix = yf.download(
            "^INDIAVIX",
            period="1y",
            interval="1d",
            progress=False,
            auto_adjust=True,
            timeout=10,
        )
        df_spot = yf.download(
            ticker,
            period="5d",
            interval="1d",
            progress=False,
            auto_adjust=True,
            timeout=10,
        )

        if df_vix is None or df_vix.empty or df_spot is None or df_spot.empty:
            return _iv_defaults()

        import pandas as pd

        vix_series = df_vix["Close"].dropna()
        current_vix = float(vix_series.iloc[-1])
        vix_52wk_low = float(vix_series.min())
        vix_52wk_hi = float(vix_series.max())

        iv_rank = 0
        if vix_52wk_hi > vix_52wk_low:
            iv_rank = round(
                (current_vix - vix_52wk_low) / (vix_52wk_hi - vix_52wk_low) * 100, 1
            )

        iv_pctile = round(
            float((vix_series < current_vix).sum()) / len(vix_series) * 100, 1
        )

        # Expected move by next expiry (1σ)
        spot = float(df_spot["Close"].iloc[-1])
        from optionchain.services import _next_expiry
        import datetime, math

        dte = max(1, (_next_expiry(index) - datetime.date.today()).days)
        T = dte / 365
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
            "current_vix": round(current_vix, 1),
            "iv_rank": iv_rank,
            "iv_pctile": iv_pctile,
            "vix_52wk_low": round(vix_52wk_low, 1),
            "vix_52wk_hi": round(vix_52wk_hi, 1),
            "iv_zone": iv_zone,
            "iv_advice": iv_advice,
            "exp_move": int(exp_move),
            "exp_move_up": int(spot + exp_move),
            "exp_move_dn": int(spot - exp_move),
            "spot": int(spot),
            "dte": dte,
        }
    except Exception as e:
        logger.debug(f"IV Rank fetch failed: {e}")
        return _iv_defaults()


def _iv_defaults():
    return {
        "current_vix": 0,
        "iv_rank": 0,
        "iv_pctile": 0,
        "vix_52wk_low": 0,
        "vix_52wk_hi": 0,
        "iv_zone": "UNKNOWN",
        "iv_advice": "IV data unavailable",
        "exp_move": 0,
        "exp_move_up": 0,
        "exp_move_dn": 0,
        "spot": 0,
        "dte": 0,
    }


# ── Main Dashboard ────────────────────────────────────────────────────────────


def _dash_signal_record(idx, days=30):
    """{wins, losses, win_rate, avg_pnl_pct, trades[]} from graded TREND
    signals — the same rows the Signal Log counts as canonical."""
    import datetime as _d

    import pytz
    from django.core.cache import cache as _c
    from django.utils import timezone as _tz

    key = f"dash_sigrec:{idx}:{days}"
    hit = _c.get(key)
    if hit is not None:
        return hit
    ist = pytz.timezone("Asia/Kolkata")
    qs = (TradeSignal.objects.filter(index=idx, strategy_source="TREND",
                                     generated_at__gte=_tz.now() - _d.timedelta(days=days),
                                     outcome__in=["WIN_T1", "WIN_T2", "LOSS", "EXPIRED"],
                                     pnl_pct__isnull=False)
          .exclude(reason__startswith="[DUP-CONTRACT #").order_by("-generated_at"))
    trades, wins, losses, pnls = [], 0, 0, []
    for s in qs[:60]:
        pnl = round(float(s.pnl_pct), 1)
        win, loss = _sg_is_win(s.outcome, pnl), _sg_is_loss(s.outcome, pnl)
        wins += win
        losses += loss
        pnls.append(pnl)
        label, _css = _sg_outcome_view(s.outcome, pnl)
        trades.append({
            "date": s.generated_at.astimezone(ist).strftime("%Y-%m-%d %H:%M"),
            "direction": s.direction,
            "entry": round(float(s.entry_hi or s.entry_lo or 0), 1),
            "exit": round(float(s.exit_price), 1) if s.exit_price else "—",
            "pnl_pct": pnl,
            "result": s.outcome if s.outcome != "EXPIRED" else ("EXIT_WIN" if win else "EXIT_LOSS"),
            "label": label,
        })
    n = wins + losses
    out = {
        "wins": wins, "losses": losses,
        "win_rate": round(wins / n * 100, 1) if n else 0,
        "avg_pnl_pct": round(sum(pnls) / len(pnls), 1) if pnls else 0,
        "trades": trades,
        "source": "graded signals",
    }
    _c.set(key, out, 300)
    return out


@login_required
def main_dashboard(request):
    """All-in-one dashboard: live prices, signals, backtest, LTP, prediction."""
    from .signal_engine import _compute_signal, _get_option_chain_data
    from optionchain.services import _fetch_live_spot_and_vix, fetch_option_chain_cached

    active_index = request.GET.get("index", "NIFTY")
    indices = ["NIFTY", "SENSEX"]  # focused on main indices
    sub = _get_or_create_subscription(request.user)

    market = {}
    best_trade = None
    best_score = 0

    for idx in indices:
        spot, vix = _fetch_live_spot_and_vix(idx)
        # Real graded record of this index's main (Trend) signals, last 30
        # days — replaces the accounts.backtest replay, which booked every
        # trade at a fixed −50% / +50% / +100% (live plans use ~−12% / +18%)
        # and showed buyers "Avg +36%" beside a real record near +2%.
        bt = _dash_signal_record(idx)

        from django.core.cache import cache as _dcache

        # Use master signal engine (same as daily-setup page) to avoid direction
        # mismatch. Read the war-room's cached result (ds_mse:{idx}) instead of
        # re-running the engine inline — the engine makes yfinance calls that can
        # block 10s+, and sharing the cache keeps both pages showing one signal.
        _msig = _dcache.get(f"ds_mse:{idx}")
        if _msig is None:
            _msig = _dcache.get(f"ds_mse_stale:{idx}")
            if _msig is not None:
                # Serve stale instantly; refresh both keys in background
                # (same TTLs the war-room uses).
                import threading as _thr_mse

                def _refresh_mse(_idx=idx):
                    try:
                        from marketdata.master_signal_engine import (
                            generate_trade_signal_for_index,
                        )

                        _r = generate_trade_signal_for_index(_idx)
                    except Exception:
                        _r = None
                    if _r and float(_r.get("conf_pct", 0) or 0) > 0:
                        _dcache.set(f"ds_mse:{_idx}", _r, 90)
                        _dcache.set(f"ds_mse_stale:{_idx}", _r, 259200)

                _dcache.set(f"ds_mse:{idx}", _msig, 20)  # soft lock vs stampede
                _thr_mse.Thread(target=_refresh_mse, daemon=True).start()
            else:
                # True cold start — run inline once and seed the shared cache
                try:
                    from marketdata.master_signal_engine import (
                        generate_trade_signal_for_index,
                    )

                    _msig = generate_trade_signal_for_index(idx)
                    if _msig and float(_msig.get("conf_pct", 0) or 0) > 0:
                        _dcache.set(f"ds_mse:{idx}", _msig, 90)
                        _dcache.set(f"ds_mse_stale:{idx}", _msig, 259200)
                except Exception:
                    _msig = None

        if _msig and _msig.get("trade_side") not in (None, "WAIT"):
            sig = {
                "direction": _msig["trade_side"],
                "confidence": _msig.get("confidence", "LOW"),
                "confidence_score": int(
                    _msig.get("confidence_score") or _msig.get("conf_pct", 0)
                ),
                "strike": _msig.get("strike", round(spot / 50) * 50),
                "entry_lo": round(float(_msig.get("entry_lo") or 0), 1),
                "entry_hi": round(float(_msig.get("entry_hi") or 0), 1),
                "stop_loss": round(float(_msig.get("stop_loss") or 0), 1),
                "target1": round(float(_msig.get("target1") or 0), 1),
                "target2": round(float(_msig.get("target2") or 0), 1),
                "reason": _msig.get("reason") or _msig.get("verdict", ""),
            }
        else:
            sig = None

        try:
            data, _, expiries, pcr, max_pain, step, _ = fetch_option_chain_cached(index=idx)
            atm = round(spot / step) * step
            has_oi = any(r["call_oi"] > 0 or r["put_oi"] > 0 for r in data)
            if has_oi:
                max_ce = max(data, key=lambda x: x["call_oi"])
                max_pe = max(data, key=lambda x: x["put_oi"])
            else:
                max_ce = next(
                    (r for r in data if r["strikePrice"] == atm + step),
                    data[0] if data else {"strikePrice": atm + step},
                )
                max_pe = next(
                    (r for r in data if r["strikePrice"] == atm - step),
                    data[0] if data else {"strikePrice": atm - step},
                )
            resistance = int(max_ce["strikePrice"])
            support = int(max_pe["strikePrice"])
            near = sorted(data, key=lambda x: abs(x["strikePrice"] - atm))[:7]
            near = sorted(near, key=lambda x: x["strikePrice"])
            chain_rows = [
                {
                    "strike": int(r["strikePrice"]),
                    "call_ltp": round(r["call_ltp"], 1),
                    "call_oi_k": int(r["call_oi"] // 1000),
                    "call_iv": round(r["call_iv"], 1),
                    "put_ltp": round(r["put_ltp"], 1),
                    "put_oi_k": int(r["put_oi"] // 1000),
                    "put_iv": round(r["put_iv"], 1),
                    "is_atm": int(r["strikePrice"]) == atm,
                    "is_max_ce": int(r["strikePrice"]) == int(max_ce["strikePrice"]),
                    "is_max_pe": int(r["strikePrice"]) == int(max_pe["strikePrice"]),
                }
                for r in near
            ]
            from datetime import date as _date

            expiry = expiries[0] if expiries else "N/A"
            today_str = _date.today().strftime("%d-%b-%Y").upper()
            if expiry == today_str:
                expiry = "TODAY"
        except Exception:
            step = 50
            atm = round(spot / step) * step
            pcr = 1.0
            max_pain = atm
            resistance = atm + step
            support = atm - step
            chain_rows = []
            expiry = "N/A"

        # Live LTP — real chain first, BS fallback
        ltp = 0.0
        if sig:
            sig_strike = sig.get("strike", 0)
            for row in chain_rows:
                if row["strike"] == sig_strike:
                    ltp = (
                        row["put_ltp"] if sig["direction"] == "PE" else row["call_ltp"]
                    )
                    break
            if not ltp and _msig:
                ltp = round(
                    float(
                        _msig.get("atm_pe_ltp")
                        if sig["direction"] == "PE"
                        else _msig.get("atm_ce_ltp") or 0
                    ),
                    1,
                )

        # Accuracy-adjusted confidence
        wr = bt.get("win_rate", 50)
        sig_score = sig.get("confidence_score", 0) if sig else 0
        adj_score = round(sig_score * 0.4 + wr * 0.6, 1)
        adj_conf = (
            "HIGH" if adj_score >= 62 else ("MEDIUM" if adj_score >= 45 else "LOW")
        )

        market[idx] = {
            "spot": round(spot, 1),
            "vix": round(vix, 2),
            "atm": atm,
            "pcr": pcr,
            "max_pain": int(max_pain),
            "resistance": resistance,
            "support": support,
            "chain": chain_rows,
            "expiry": expiry,
            "signal": sig
            or {
                "direction": "WAIT",
                "confidence": "LOW",
                "confidence_score": 0,
                "strike": atm,
                "entry_lo": 0,
                "entry_hi": 0,
                "stop_loss": 0,
                "target1": 0,
                "target2": 0,
                "reason": "",
            },
            "bt": bt,
            "ltp": ltp,
            "adj_score": adj_score,
            "adj_conf": adj_conf,
        }

        if sig and sig["direction"] != "WAIT" and sig_score > best_score:
            best_score = sig_score
            best_trade = {"index": idx, "ltp": ltp, **sig}

    quick_links = [
        {
            "icon": "🎯",
            "label": "Sniper Levels",
            "url": f"/sniper/dashboard/?index={active_index}",
        },
        {
            "icon": "📊",
            "label": "Option Chain OI",
            "url": f"/option-chain/?index={active_index}",
        },
        {
            "icon": "🕯️",
            "label": "Pattern Scanner",
            "url": f"/marketdata/candle-scanner/?index={active_index}",
        },
        {
            "icon": "📈",
            "label": "Backtest Detail",
            "url": f"/backtest/?index={active_index}",
        },
        {"icon": "⚙️", "label": "Profile & Alerts", "url": "/profile/"},
    ]

    return render(
        request,
        "accounts/dashboard.html",
        {
            "market": market,
            "best_trade": best_trade,
            "active_index": active_index,
            "indices": indices,
            "sub": sub,
            "vix": market[active_index]["vix"],
            "quick_links": quick_links,
        },
    )


# ── Live LTP API ──────────────────────────────────────────────────────────────


def live_ltp_api(request):
    """Return live spot + computed option LTP for given index/strike/direction."""
    import math

    index = request.GET.get("index", "NIFTY")
    strike = float(request.GET.get("strike", 0))
    direction = request.GET.get("direction", "CE")
    dte = int(request.GET.get("dte", 3))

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
        mins_left = (
            max(5, int((close - now).total_seconds() / 60)) if now < close else 5
        )
        is_expiry = dte <= 1
        T = (mins_left / (365 * 24 * 60)) if is_expiry else max(dte, 0.5) / 365

        if not strike:
            step = {"NIFTY": 50, "SENSEX": 100}.get(index, 50)
            atm = round(spot / step) * step
            strike = atm + step if direction == "CE" else atm - step

        # Real premium first: the option-chain quote for this exact strike.
        # This endpoint used to return ONLY a Black-Scholes price (with the
        # caller's dte, hard-coded 5 on the dashboard) labelled "live" —
        # 2026-10-12 it showed 22500 CE ₹172.4 while the chain traded ₹137.
        real, meta = None, {}
        if direction in ("CE", "PE"):
            try:
                from autotrade.tasks import _quote_from_paper_cache

                real, meta = _quote_from_paper_cache(index, int(strike), direction)
            except Exception:
                real = None
        if real:
            ltp, iv, source = float(real), None, "chain"
        else:
            # Estimate with the real days to expiry, not the caller's guess
            try:
                from marketdata.expiry_calendar import next_expiry

                days = (next_expiry(index) - _dt.now().date()).days
                is_expiry = days <= 0
                T = (mins_left / (365 * 24 * 60)) if is_expiry else max(days, 0.5) / 365
            except Exception:
                pass
            ce_ltp, pe_ltp, iv = _bs_price(spot, strike, T, 0.065, sigma)
            ltp, source = (ce_ltp if direction == "CE" else pe_ltp), "estimate"

        return JsonResponse(
            {
                "ok": True,
                "index": index,
                "spot": round(spot, 2),
                "strike": strike,
                "direction": direction,
                "ltp": round(ltp, 2),
                "source": source,
                "age_s": round(float(meta.get("age_s") or 0)) if source == "chain" else None,
                "iv": round(iv, 2) if iv is not None else None,
                "vix": round(vix, 2),
                "is_expiry": is_expiry,
                "mins_left": mins_left if is_expiry else None,
            }
        )
    except Exception as e:
        return JsonResponse({"ok": False, "error": str(e)}, status=500)


# ── Groww Real Chain API ───────────────────────────────────────────────────────


def groww_chain_api(request):
    """Return real SENSEX option LTPs using Groww IV + Black-Scholes."""
    from .groww_data import get_sensex_expiry_chain
    from optionchain.services import _fetch_live_spot_and_vix
    from datetime import date

    index = request.GET.get("index", "SENSEX")
    exp_str = request.GET.get("expiry", date.today().strftime("%Y-%m-%d"))
    try:
        expiry = date.fromisoformat(exp_str)
    except Exception:
        expiry = date.today()

    spot, vix = _fetch_live_spot_and_vix(index)
    step = 100 if index == "SENSEX" else 50
    atm = round(spot / step) * step

    rows = get_sensex_expiry_chain(spot, atm, expiry)
    return JsonResponse({"ok": True, "spot": round(spot, 1), "atm": atm, "rows": rows})


# ── Backtest API + View ────────────────────────────────────────────────────────


def backtest_api(request):
    """Return backtest results as JSON."""
    index = request.GET.get("index", "NIFTY")
    days = int(request.GET.get("days", 30))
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
    days = int(request.GET.get("days", 30))

    bt = run_backtest(index=index, days=days)
    live = _compute_signal(index)
    spot, vix = _fetch_live_spot_and_vix(index)

    # Compute backtested accuracy-adjusted confidence for live signal
    if live and not bt.get("error"):
        base_score = live.get("confidence_score", 0)
        wr = bt.get("win_rate", 50)
        # Blend signal score with historical win rate
        adjusted = round((base_score * 0.4 + wr * 0.6), 1)
        if adjusted >= 62:
            adj_conf = "HIGH"
        elif adjusted >= 45:
            adj_conf = "MEDIUM"
        else:
            adj_conf = "LOW"
        live["adjusted_score"] = adjusted
        live["adjusted_confidence"] = adj_conf
        live["win_rate"] = wr

    return render(
        request,
        "accounts/backtest.html",
        {
            "bt": bt,
            "live": live,
            "index": index,
            "indices": ["NIFTY", "SENSEX"],
            "days": days,
            "spot": round(spot, 1),
            "vix": round(vix, 2),
            "active_nav": "backtest",
        },
    )


# ── Subscription / Pricing ─────────────────────────────────────────────────────


def pricing(request):
    from .models import PricingPlan
    sub = (
        _get_or_create_subscription(request.user)
        if request.user.is_authenticated
        else None
    )
    plans = list(PricingPlan.objects.filter(is_active=True).order_by("sort_order"))
    included_features = [
        "All 3 indices — NIFTY / BNF / SENSEX",
        "Unlimited CE/PE signals · A+ to D grades",
        "Option Chain (live OI + IV + Greeks)",
        "Sniper entry levels · Reversal signals",
        "Risk Gauge · Safety Score",
        "Live AutoTrade (Upstox / Kite / Dhan)",
        "20 Algo slots (live broker execution)",
        "Multi-leg builder",
        "Swing Brief · Night Plan",
        "50 NSE stock screener signals",
        "Instant Telegram + morning email digest",
        "Events Calendar · 90-day backtest",
        "Trade Journal · PCR Chart · IV Rank",
        "Strategy builder (no-code)",
        "Algo Vault (46 pre-built strategies)",
    ]
    return render(
        request,
        "accounts/pricing.html",
        {
            "sub": sub,
            "plans": plans,
            "included_features": included_features,
            "RAZORPAY_KEY_ID": settings.RAZORPAY_KEY_ID,
            "active_nav": "pricing",
        },
    )


def user_guide(request):
    sub = (
        _get_or_create_subscription(request.user)
        if request.user.is_authenticated
        else None
    )
    return render(
        request,
        "accounts/guide.html",
        {
            "sub": sub,
            "active_nav": "guide",
        },
    )


# ── Razorpay: create subscription / order ─────────────────────────────────────

PLAN_PRICES = {   # amounts in paise (INR × 100)
    "monthly":  299900,    # ₹2,999  Monthly subscription
    "yearly":  2799900,    # ₹27,999  Yearly subscription
    "lifetime": 4499900,   # ₹44,999  Lifetime (one-time order)
    # legacy plans — keep so existing subscribers don't break
    "starter": 99900, "starter_year": 949900,
    "pro": 299900, "pro_year": 2799900,
    "institutional": 2499900, "inst_year": 23999900,
}
PLAN_NAMES = {
    "monthly":  "TradeAssist Monthly",
    "yearly":   "TradeAssist Yearly",
    "lifetime": "TradeAssist Lifetime",
    "starter": "TradeAssist Legacy Starter", "starter_year": "TradeAssist Legacy Starter Yearly",
    "pro": "TradeAssist Legacy Pro", "pro_year": "TradeAssist Legacy Pro Yearly",
    "institutional": "TradeAssist Legacy Institutional", "inst_year": "TradeAssist Legacy Institutional Yearly",
}
PLAN_DAYS = {
    "monthly": 35, "yearly": 370, "lifetime": 36500,
    "starter": 35, "starter_year": 370,
    "pro": 35, "pro_year": 370,
    "institutional": 35, "inst_year": 370,
}


def _plan_amount(plan):
    """Paise to charge for ``plan``: the price set in Admin → Site settings for
    monthly / yearly / lifetime, else PLAN_PRICES (legacy plans). The pricing
    pages read the same settings, so the amount charged is the amount shown."""
    try:
        from accounts.models import get_site_settings

        return get_site_settings().plan_price_paise(plan) or PLAN_PRICES[plan]
    except Exception:
        return PLAN_PRICES[plan]


def _razorpay_plan_id(client, plan, amount):
    """Razorpay plan for (plan, amount). A Razorpay plan has a fixed amount, so a
    price changed in Admin gets a new plan; ids are kept in SiteSettings so a
    cache flush or restart never reuses a plan created at an old price. The
    RAZORPAY_PLAN_<PLAN>_ID env value is used only at the default price."""
    from accounts.models import SiteSettings

    env_id = os.environ.get(f"RAZORPAY_PLAN_{plan.upper()}_ID", "").strip()
    if env_id and amount == PLAN_PRICES.get(plan):
        return env_id
    key = f"{plan}:{amount}"
    row, _ = SiteSettings.objects.get_or_create(pk=1)
    if row.razorpay_plan_ids.get(key):
        return row.razorpay_plan_ids[key]
    rzp_plan = client.plan.create(
        {
            "period": "yearly" if plan in ("yearly", "pro_year", "inst_year", "starter_year") else "monthly",
            "interval": 1,
            "item": {
                "name": PLAN_NAMES[plan],
                "amount": amount,
                "currency": "INR",
                "description": f"TradeAssist {PLAN_NAMES[plan]}",
            },
        }
    )
    row.razorpay_plan_ids[key] = rzp_plan["id"]
    row.save(update_fields=["razorpay_plan_ids", "updated_at"])
    logger.info(f"Created Razorpay plan {plan} @ {amount} paise: {rzp_plan['id']}")
    return rzp_plan["id"]


def _get_razorpay_client():
    import razorpay

    return razorpay.Client(
        auth=(settings.RAZORPAY_KEY_ID, settings.RAZORPAY_KEY_SECRET)
    )


@login_required
@require_POST
def razorpay_subscribe(request):
    """
    lifetime → Razorpay Order (one-time) — no recurring
    monthly/yearly → Razorpay Subscription (recurring, auto-creates plan if needed)
    """
    if not settings.RAZORPAY_KEY_ID or not settings.RAZORPAY_KEY_SECRET:
        return JsonResponse(
            {"error": "Payment gateway not configured. Contact support."}, status=503
        )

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

    # ── Coupon discount ───────────────────────────────────────────────────
    # Fail explicitly, never silently: a missing/expired coupon or one that
    # does not apply to the chosen plan must be surfaced to the user with a
    # real error instead of being quietly dropped (dropping it charges full
    # price right after the UI validated a discount → silent price mismatch).
    # Recurring plans (monthly/yearly) bill the PLAN price via Razorpay
    # subscriptions, which this flow cannot discount — so coupons are
    # honoured only on the one-time Lifetime order. Ineligible combos are
    # rejected here, not passed through.
    coupon_obj = None
    coupon_code = body.get("coupon_code", "").strip().upper()
    if coupon_code:
        from accounts.models import Coupon
        try:
            coupon_obj = Coupon.objects.get(code=coupon_code)
        except Coupon.DoesNotExist:
            return JsonResponse(
                {"error": f"Coupon '{coupon_code}' is invalid or expired."}, status=400
            )
        if not coupon_obj.is_valid or not coupon_obj.applies_to_plan(plan):
            return JsonResponse(
                {"error": f"Coupon '{coupon_code}' is not valid for the {plan} plan."},
                status=400,
            )
        if plan != "lifetime":
            return JsonResponse(
                {"error": "Coupons apply only to the Lifetime plan — recurring "
                          "subscriptions are billed at full price. Choose Lifetime "
                          "or checkout without a coupon."},
                status=400,
            )

    user = request.user
    sub = _get_or_create_subscription(user)

    try:
        # ── One-time orders: Lifetime & others
        if plan == "lifetime":
            import time as _time

            descs = {
                "lifetime": "Lifetime Access — pay once, use forever",
            }
            base_amount = _plan_amount(plan)
            if coupon_obj:
                discount = coupon_obj.compute_discount_paise(base_amount)
                final_amount = max(base_amount - discount, 100)  # min ₹1
                coupon_obj.record_use()
                from accounts.models import UserAuditLog
                UserAuditLog.log("PAYMENT_OK", user=user,
                                 detail={"coupon": coupon_code, "discount_paise": discount, "plan": plan})
            else:
                final_amount = base_amount
            order = client.order.create(
                {
                    "amount": final_amount,
                    "currency": "INR",
                    "receipt": f"{plan}_{user.id}_{int(_time.time())}",
                    "notes": {"user_id": str(user.id), "email": user.email, "plan": plan},
                }
            )
            return JsonResponse(
                {
                    "ok": True,
                    "mode": "order",
                    "order_id": order["id"],
                    "key_id": settings.RAZORPAY_KEY_ID,
                    "plan": plan,
                    "amount": final_amount,
                    "name": "TradeAssist",
                    "description": descs[plan],
                    "prefill_email": user.email,
                    "prefill_name": user.get_full_name() or user.username,
                }
            )

        # ── Monthly / Yearly = Razorpay Subscription ─────────────────
        # Cancel any existing active subscription first
        if sub.razorpay_subscription_id:
            try:
                client.subscription.cancel(
                    sub.razorpay_subscription_id, {"cancel_at_cycle_end": 0}
                )
            except Exception:
                pass

        amount = _plan_amount(plan)
        rzp_plan_id = _razorpay_plan_id(client, plan, amount)

        subscription = client.subscription.create(
            {
                "plan_id": rzp_plan_id,
                "total_count": 120,
                "quantity": 1,
                "customer_notify": 1,
                "notes": {"user_id": str(user.id), "email": user.email, "plan": plan},
            }
        )
        return JsonResponse(
            {
                "ok": True,
                "mode": "subscription",
                "subscription_id": subscription["id"],
                "key_id": settings.RAZORPAY_KEY_ID,
                "plan": plan,
                "amount": amount,
                "name": "TradeAssist Pro",
                "description": PLAN_NAMES[plan],
                "prefill_email": user.email,
                "prefill_name": user.get_full_name() or user.username,
            }
        )

    except Exception as e:
        logger.error(f"Razorpay subscribe error [{plan}]: {e}")
        return JsonResponse({"error": str(e)}, status=500)


# ── Razorpay: verify payment ───────────────────────────────────────────────────


@login_required
@require_POST
def razorpay_verify(request):
    """Handles Order verification (lifetime) and Subscription verification (monthly/yearly)."""
    body = json.loads(request.body)
    plan = body.get("plan", "monthly")
    payment_id = body.get("razorpay_payment_id", "")
    signature = body.get("razorpay_signature", "")

    if not payment_id or not signature:
        return JsonResponse({"error": "Missing payment details"}, status=400)

    key_secret = settings.RAZORPAY_KEY_SECRET.encode()

    if plan == "lifetime":
        # Order verification: HMAC(order_id|payment_id)
        order_id = body.get("razorpay_order_id", "")
        if not order_id:
            return JsonResponse({"error": "Missing order ID"}, status=400)
        msg = f"{order_id}|{payment_id}".encode()
        expected = hmac.new(key_secret, msg, hashlib.sha256).hexdigest()
        ref_id = order_id
    else:
        # Subscription verification: HMAC(payment_id|subscription_id)
        sub_id = body.get("razorpay_subscription_id", "")
        if not sub_id:
            return JsonResponse({"error": "Missing subscription ID"}, status=400)
        msg = f"{payment_id}|{sub_id}".encode()
        expected = hmac.new(key_secret, msg, hashlib.sha256).hexdigest()
        ref_id = sub_id

    if not hmac.compare_digest(expected, signature):
        logger.warning(
            f"Razorpay signature mismatch for user {request.user.id} plan {plan}"
        )
        return JsonResponse(
            {"error": "Payment signature mismatch — contact support"}, status=400
        )

    sub = _get_or_create_subscription(request.user)
    sub.razorpay_subscription_id = ref_id
    sub.razorpay_plan_id = plan
    sub.activate(plan, days=PLAN_DAYS[plan])

    plan_label = {
        "monthly": "Pro Monthly",
        "yearly": "Pro Yearly",
    }
    return JsonResponse(
        {
            "ok": True,
            "message": f"{plan_label.get(plan, 'Pro')} activated! Unlimited signals unlocked.",
            "plan": plan,
        }
    )


# ── Razorpay: webhook ──────────────────────────────────────────────────────────


@csrf_exempt
def razorpay_webhook(request):
    webhook_secret = getattr(settings, "RAZORPAY_WEBHOOK_SECRET", "")
    raw_body = request.body
    signature = request.headers.get("X-Razorpay-Signature", "")

    # Fail closed (24 Oct 2026): an unsigned request — or any request while no
    # webhook secret is configured — used to skip verification entirely, so
    # anyone could POST "subscription.activated" and grant a paid plan.
    if not webhook_secret:
        return JsonResponse({"error": "Webhook not configured"}, status=503)
    if not signature:
        return JsonResponse({"error": "Missing signature"}, status=400)
    mac = hmac.new(webhook_secret.encode(), raw_body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(mac, signature):
        return JsonResponse({"error": "Invalid signature"}, status=400)

    try:
        payload = json.loads(raw_body)
        event = payload.get("event", "")
        entity = payload.get("payload", {})
    except Exception:
        return JsonResponse({"error": "Bad payload"}, status=400)

    from accounts.models import UserAuditLog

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
                UserAuditLog.log("PAYMENT_OK", user=user, detail={"event": event, "plan": plan, "sub_id": sub_id})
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
                UserAuditLog.log("SUB_EXPIRED", user=user, detail={"event": event})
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
                UserAuditLog.log("SUB_CANCELLED", user=user, detail={"event": event})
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
        # The Telegram chat id is NOT user-editable any more: it is set only by the
        # one-time deep link (telegram_link) so nobody can point alerts at a group
        # or at someone else's chat.
        profile.phone = request.POST.get("phone", "").strip()
        profile.save(update_fields=["phone"])
        return redirect("accounts:profile")
    return render(
        request,
        "accounts/profile.html",
        {
            "sub": sub,
            "profile": profile,
            "api_token": token_obj,
            "active_nav": "profile",
        },
    )


@login_required
@require_POST
def telegram_link(request):
    """Start linking Telegram: issue a one-time token and send the user to the bot."""
    from accounts import telegram_access as acc

    url = acc.deep_link(acc.create_link_token(request.user))
    if not url:
        messages.error(request, "Telegram is not configured on this server yet.")
        return redirect("accounts:profile")
    return redirect(url)


@login_required
@require_POST
def telegram_unlink(request):
    from accounts import telegram_access as acc

    messages.success(request, "Telegram disconnected." if acc.unlink_user(request.user) else "Telegram was not connected.")
    return redirect("accounts:profile")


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

    sub = _get_or_create_subscription(request.user)

    # ── Date range ──
    today = timezone.localdate()
    cutoff = today - timedelta(days=30)

    resolved = TradeSignal.objects.filter(
        generated_at__date__gte=cutoff,
        outcome__in=["WIN_T1", "WIN_T2", "LOSS", "EXPIRED"],
    )

    total = resolved.count()
    _rows = list(resolved.values_list("outcome", "pnl_pct"))
    wins = sum(1 for o, p in _rows if _sg_is_win(o, p))
    losses = sum(1 for o, p in _rows if _sg_is_loss(o, p))
    expired = 0   # time exits count as wins/losses by their P&L
    win_rate = round(wins / total * 100, 1) if total else 0

    avg_win_pnl = (
        resolved.filter(outcome__in=["WIN_T1", "WIN_T2"]).aggregate(v=Avg("pnl_pct"))[
            "v"
        ]
        or 0
    )
    avg_loss_pnl = resolved.filter(outcome="LOSS").aggregate(v=Avg("pnl_pct"))["v"] or 0

    # ── Trap breakdown (for LOSS signals) ──
    trap_counts = (
        resolved.filter(outcome="LOSS")
        .values("trap_type")
        .annotate(n=Count("trap_type"))
        .order_by("-n")
    )
    trap_labels = {
        "STOP_HUNT": "Stop Hunt",
        "BULL_TRAP": "Bull Trap",
        "BEAR_TRAP": "Bear Trap",
        "NEWS_IMPACT": "News Impact",
        "OI_WALL": "OI Wall",
        "IV_CRUSH": "IV Crush",
        "MAX_PAIN": "Max Pain",
        "TECHNICAL": "Technical",
        "": "Unanalysed",
    }
    trap_data = [
        {
            "code": t["trap_type"],
            "label": trap_labels.get(t["trap_type"], t["trap_type"]),
            "count": t["n"],
        }
        for t in trap_counts
    ]

    # ── 7-day daily win rate ──
    daily_stats = []
    for i in range(6, -1, -1):
        d = today - timedelta(days=i)
        day_sigs = resolved.filter(generated_at__date=d)
        dw = day_sigs.filter(outcome__in=["WIN_T1", "WIN_T2"]).count()
        dt = day_sigs.count()
        daily_stats.append(
            {
                "date": d.strftime("%-d %b"),
                "wins": dw,
                "total": dt,
                "win_rate": round(dw / dt * 100) if dt else 0,
            }
        )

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
        iw = idx_sigs.filter(outcome__in=["WIN_T1", "WIN_T2"]).count()
        index_stats.append(
            {
                "index": idx,
                "total": it,
                "wins": iw,
                "win_rate": round(iw / it * 100, 1) if it else 0,
            }
        )

    # ── Event risk signals breakdown ──
    event_signals_count = resolved.filter(event_risk__gt="").count()

    # ── Upcoming events ──
    upcoming = get_upcoming_events(days=14)

    return render(
        request,
        "accounts/performance.html",
        {
            "sub": sub,
            "active_nav": "performance",
            "today": today,
            "total": total,
            "wins": wins,
            "losses": losses,
            "expired": expired,
            "win_rate": win_rate,
            "avg_win_pnl": round(avg_win_pnl, 1),
            "avg_loss_pnl": round(avg_loss_pnl, 1),
            "trap_data": trap_data,
            "trap_data_json": json.dumps(trap_data),
            "daily_stats": daily_stats,
            "daily_stats_json": json.dumps(daily_stats),
            "recent_losses": recent_losses,
            "index_stats": index_stats,
            "event_signals_count": event_signals_count,
            "upcoming_events": upcoming,
        },
    )


# ── Signal count API (for notification bell) ─────────────────────────────────


@login_required
def signal_count_api(request):
    """Returns count of HIGH-confidence signals generated today (for notification bell)."""
    today = timezone.localdate()
    count = TradeSignal.objects.filter(
        generated_at__date=today,
        confidence="HIGH",
    ).count()
    latest = (
        TradeSignal.objects.filter(
            generated_at__date=today,
            confidence="HIGH",
        )
        .order_by("-generated_at")
        .first()
    )
    return JsonResponse(
        {
            "count": count,
            "latest_at": latest.generated_at.strftime("%H:%M") if latest else None,
            "latest_idx": latest.index if latest else None,
            "latest_dir": latest.direction if latest else None,
        }
    )


# ── Risk Disclaimer Agreement ─────────────────────────────────────────────────


@login_required
def risk_agree_api(request):
    """Records risk disclaimer agreement. Supports both JSON API and form POST+redirect."""
    if request.method not in ("POST", "GET"):
        return JsonResponse({"ok": False, "error": "Method not allowed"}, status=405)
    try:
        profile, _ = UserProfile.objects.get_or_create(user=request.user)
        profile.risk_agreed_at = timezone.now()
        profile.save(update_fields=["risk_agreed_at"])
        from accounts.models import UserAuditLog
        UserAuditLog.log("RISK_AGREED", user=request.user, request=request)
    except Exception as e:
        return JsonResponse({"ok": False, "error": str(e)}, status=400)

    # Form submission — redirect to next URL
    next_url = request.POST.get("next") or request.GET.get("next") or ""
    if next_url and url_has_allowed_host_and_scheme(
        next_url, allowed_hosts={request.get_host()}
    ):
        return redirect(next_url)
    # API call — return JSON
    return JsonResponse({"ok": True})


@login_required
def start_trial_api(request):
    """
    Activates 7-day free trial.
    Runs all abuse-prevention layers before granting trial.
    Accepts device_fp (JS fingerprint hash) and phone_hash from POST body.
    """
    if request.method != "POST":
        return JsonResponse({"ok": False}, status=405)

    from accounts.trial_guard import run_all_checks, record_trial, TrialDenied

    device_fp = request.POST.get("device_fp", "")
    phone_hash = request.POST.get("phone_hash", "")

    sub = _get_or_create_subscription(request.user)
    if sub.is_active:
        # Already on trial or paid — just redirect
        next_url = request.POST.get("next", "/onboarding/?step=3")
        if url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
            return redirect(next_url)
        return JsonResponse({"ok": True})

    try:
        run_all_checks(request.user, request, device_fp=device_fp, phone_hash=phone_hash)
    except TrialDenied as e:
        # Render the onboarding page with an error instead of crashing
        return render(request, "accounts/onboarding.html", {
            "trial_denied": True,
            "trial_denied_reason": e.reason,
            "trial_denied_layer": e.layer,
        })

    sub.start_trial(days=7)
    record_trial(request.user, request, device_fp=device_fp, phone_hash=phone_hash)

    next_url = request.POST.get("next", "/onboarding/?step=3")
    if url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
        return redirect(next_url)
    return JsonResponse({"ok": True, "trial_ends": sub.active_until.isoformat() if sub.active_until else None})


@login_required
def send_otp_api(request):
    """POST {phone} → sends a 6-digit OTP via SMS. Rate-limited per session."""
    if request.method != "POST":
        return JsonResponse({"ok": False}, status=405)

    from accounts.trial_guard import send_phone_otp

    from accounts.sms_service import sms_configured

    phone = request.POST.get("phone", "").strip()
    if not phone:
        return JsonResponse({"ok": False, "error": "Phone number required"}, status=400)
    # Validate before the rate limit so a typo doesn't cost a 60 s lockout.
    if not _normalize_in_phone(phone):
        return JsonResponse({"ok": False, "error": "Enter a valid 10-digit Indian mobile number."}, status=400)
    if not sms_configured():
        logger.error("send_otp_api: SMS provider not configured (FAST2SMS_API_KEY missing)")
        return JsonResponse(
            {"ok": False, "error": "SMS verification is temporarily unavailable. Please try again later."},
            status=503,
        )

    # Rate-limit: one OTP request per 60 seconds per session
    rk = f"otp_rate:{request.user.pk}"
    from django.core.cache import cache
    if cache.get(rk):
        return JsonResponse({"ok": False, "error": "Please wait 60 seconds before requesting another OTP"}, status=429)
    cache.set(rk, 1, timeout=60)

    sent = send_phone_otp(phone)
    if not sent:
        # Provider detail (status code/message, masked number) is logged in sms_service.
        return JsonResponse({"ok": False, "error": "Could not send OTP right now. Please try again in a minute."}, status=502)
    return JsonResponse({"ok": True, "message": "OTP sent to your mobile number"})


@login_required
def verify_otp_api(request):
    """
    POST {phone, otp} → verifies OTP.
    On success: marks phone as verified, returns phone_hash for trial activation.
    """
    if request.method != "POST":
        return JsonResponse({"ok": False}, status=405)

    from accounts.trial_guard import verify_phone_otp, phone_to_hash

    phone = request.POST.get("phone", "").strip()
    otp = request.POST.get("otp", "").strip()

    if not phone or not otp:
        return JsonResponse({"ok": False, "error": "Phone and OTP required"}, status=400)

    if not verify_phone_otp(phone, otp):
        return JsonResponse({"ok": False, "error": "Invalid or expired OTP. Try again."}, status=400)

    # Mark phone as verified on the profile
    profile, _ = UserProfile.objects.get_or_create(user=request.user)
    profile.phone = phone
    profile.phone_verified = True
    profile.save(update_fields=["phone", "phone_verified"])

    ph = phone_to_hash(phone)
    return JsonResponse({"ok": True, "phone_hash": ph})


@login_required
def set_index_preference(request):
    """Saves the user's preferred trading index to their session."""
    if request.method != "POST":
        return redirect("/marketdata/war-room/")
    idx = request.POST.get("index", "NIFTY").upper()
    if idx not in ("NIFTY", "SENSEX", "BANKNIFTY"):
        idx = "NIFTY"
    request.session["preferred_index"] = idx
    next_url = request.POST.get("next", "/marketdata/war-room/")
    if url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
        return redirect(next_url)
    return redirect("/marketdata/war-room/")


@login_required
def onboarding(request):
    """
    New-user onboarding: Welcome → Risk disclaimer → Index preference → platform.
    After risk agreement the user is redirected back here with ?step=3.
    Skips if already completed (risk_agreed_at set).
    """
    # If user already agreed to risk — send them straight to the platform
    try:
        if request.user.profile.risk_agreed_at and request.GET.get("step") != "3":
            return redirect("/marketdata/war-room/")
    except Exception:
        pass

    # Ensure subscription/trial exists
    sub = _get_or_create_subscription(request.user)

    return render(request, "accounts/onboarding.html", {
        "sub": sub,
        "trial_days": sub.trial_days_remaining if sub.is_on_trial else 7,
    })


# ── Strategy Builder ──────────────────────────────────────────────────────────


@login_required
def strategy_builder(request):
    """Option strategy builder with payoff diagram."""
    sub = _get_or_create_subscription(request.user)
    return render(
        request,
        "accounts/strategy_builder.html",
        {
            "sub": sub,
            "active_nav": "strategy_builder",
        },
    )


# ── Token Login ───────────────────────────────────────────────────────────────


# ── Password reset ───────────────────────────────────────────────────────────
# There was no way to recover a forgotten password at all: no reset view, no
# reset template, nothing in the login card. A user who forgot their password
# had to ask support for a manual fix.

_RESET_VALIDITY_HOURS = 24


@ensure_csrf_cookie
def forgot_password(request):
    """Email a time-limited reset link.

    Always reports success, whether or not the address exists. A different
    response for "no such user" turns this form into a way to harvest the
    customer list.
    """
    if request.method != "POST":
        return render(request, "accounts/password_reset.html", {"stage": "request"})

    # Checked here rather than via the @ratelimit decorator: block=True answers
    # a blocked browser POST with a bare 403 page, and "try again in a minute"
    # is all the user is told. The PIN endpoint returns JSON 429; this one keeps
    # the user on the form.
    from django_ratelimit.core import is_ratelimited
    limited = is_ratelimited(
        request, group="forgot-password", key="ip", rate="5/m", method="POST",
        increment=True,
    )
    if limited:
        return render(
            request,
            "accounts/password_reset.html",
            {"stage": "request", "error": "Too many reset requests. Please wait a minute and try again."},
            status=429,
        )

    email = (request.POST.get("email") or "").strip().lower()
    if email:
        user = User.objects.filter(email__iexact=email, is_active=True).first()
        if user:
            _send_password_reset_email(user, request)
    return render(
        request,
        "accounts/password_reset.html",
        {"stage": "sent", "sent": True, "email": email},
    )


@ensure_csrf_cookie
def reset_password(request, uidb64, token):
    """Set a new password from a reset link. Invalid links never render a form."""
    from django.contrib.auth.tokens import default_token_generator
    from django.utils.encoding import force_str
    from django.utils.http import urlsafe_base64_decode

    try:
        uid = force_str(urlsafe_base64_decode(uidb64))
        user = User.objects.get(pk=uid)
    except (TypeError, ValueError, OverflowError, User.DoesNotExist):
        user = None

    # default_token_generator also encodes the last password hash, so using a
    # link after a password change invalidates it.
    if user is None or not default_token_generator.check_token(user, token):
        return render(
            request,
            "accounts/password_reset.html",
            {"stage": "invalid"},
        )

    if request.method != "POST":
        return render(
            request,
            "accounts/password_reset.html",
            {"stage": "set", "uidb64": uidb64, "token": token},
        )

    pwd = request.POST.get("password") or ""
    pwd2 = request.POST.get("password2") or ""
    error = ""
    if len(pwd) < 8:
        error = "Password must be at least 8 characters."
    elif pwd != pwd2:
        error = "The two passwords do not match."
    if error:
        return render(
            request,
            "accounts/password_reset.html",
            {"stage": "set", "uidb64": uidb64, "token": token, "error": error},
        )

    user.set_password(pwd)
    user.save(update_fields=["password"])
    # A reset means the old session may be compromised — end it, and end every
    # other session too, then let them sign in with the new password.
    _destroy_user_sessions(user)
    login(request, user, backend="django.contrib.auth.backends.ModelBackend")
    from accounts.models import UserAuditLog
    UserAuditLog.log("PASSWORD_CHANGED", user=user, request=request)
    return render(request, "accounts/password_reset.html", {"stage": "done"})


def _send_password_reset_email(user, request):
    from django.contrib.auth.tokens import default_token_generator
    from django.core.mail import send_mail
    from django.utils.encoding import force_bytes
    from django.utils.http import urlsafe_base64_encode

    uid = urlsafe_base64_encode(force_bytes(user.pk))
    tk = default_token_generator.make_token(user)
    link = request.build_absolute_uri(f"/reset-password/{uid}/{tk}/")
    from django.conf import settings
    from datetime import timedelta

    from django.utils import timezone

    mins = _RESET_VALIDITY_HOURS * 60
    try:
        send_mail(
            subject="Reset your TradeAssist Pro password",
            message=(
                f"Hi {user.first_name or user.username},\n\n"
                f"Use the link below to choose a new password. "
                f"It expires in {_RESET_VALIDITY_HOURS} hours ({mins} minutes) "
                f"and can only be used once.\n\n"
                f"{link}\n\n"
                f"If you did not ask for this, you can ignore this email — "
                f"your password has not changed."
            ),
            from_email=getattr(settings, "DEFAULT_FROM_EMAIL", "noreply@tradeassist.app"),
            recipient_list=[user.email],
            fail_silently=True,
        )
    except Exception as exc:  # never 500 the form on a mail outage
        logger.warning("[RESET] could not send reset email to %s: %s", user.pk, exc)


def _pin_lock_message(seconds: int) -> str:
    """Human lockout copy. Minutes when it is long enough to matter."""
    minutes = max(1, round(seconds / 60))
    if minutes >= 2:
        return (
            f"Too many failed PIN attempts. Try again in {minutes} minutes, "
            "or sign in with your password."
        )
    return f"Too many failed PIN attempts. Try again in {max(1, round(seconds))}s."


@require_POST
def pin_login(request):
    """Quick login with email + PIN — returns session cookie.

    Rate limited per IP and locked per account (see accounts/pin_security) —
    this endpoint hands out a full session from a 4-8 character secret, so it
    needs the same protection as the password form, which it previously lacked.
    """
    # Checked here rather than via @ratelimit(block=True): block=True answers a
    # JSON endpoint with a 403 HTML error page, which the sign-in card cannot
    # read — it fell through to "Network error. Please try again." and the user
    # never learned they were being throttled.
    from django_ratelimit.core import is_ratelimited
    if is_ratelimited(
        request, group="pin-login", key="ip", rate="10/m", method="POST",
        increment=True,
    ):
        return JsonResponse(
            {
                "error": "Too many PIN attempts from this network. Try again in a minute, or sign in with your password.",
                "retry_after": 60,
            },
            status=429,
        )

    try:
        body = json.loads(request.body)
        email = body.get("email", "").strip().lower()
        pin   = body.get("pin", "").strip()
    except Exception:
        email = request.POST.get("email", "").strip().lower()
        pin   = request.POST.get("pin", "").strip()

    if not email or not pin:
        return JsonResponse({"error": "Email and PIN required"}, status=400)

    if len(pin) < 4 or len(pin) > 8:
        return JsonResponse({"error": "PIN must be 4–8 characters"}, status=400)

    try:
        user = User.objects.filter(email__iexact=email).order_by("id").first()
        if not user:
            # Accept the username as an identifier too (many users type a short
            # handle on the PIN form instead of their full email address).
            user = User.objects.filter(username__iexact=email).order_by("id").first()
        if not user:
            raise User.DoesNotExist
        profile = user.profile
    except (User.DoesNotExist, UserProfile.DoesNotExist):
        # Deliberately identical to the bad-PIN response below: telling the
        # caller "no such account" would turn this into an account enumerator.
        return JsonResponse({"error": "Invalid credentials"}, status=401)

    locked = pin_security.lock_remaining(user.pk)
    if locked:
        return JsonResponse(
            {"error": _pin_lock_message(locked), "retry_after": locked},
            status=429,
        )

    cool = pin_security.cooldown_remaining(user.pk)
    if cool:
        return JsonResponse(
            {"error": f"Too many attempts. Wait {cool}s and try again.",
             "retry_after": cool},
            status=429,
        )

    if not profile.login_pin_enabled or not profile.check_login_pin(pin):
        count =         pin_security.register_failure(user.pk)
        from accounts.models import UserAuditLog
        UserAuditLog.log(
            "LOGIN_FAIL", user=user, request=request,
            detail={"method": "pin", "failures": count}, success=False,
        )
        if count >= pin_security.PIN_MAX_FAILURES:
            return JsonResponse(
                {"error": _pin_lock_message(pin_security.PIN_LOCK_SECONDS),
                 "retry_after": pin_security.PIN_LOCK_SECONDS},
                status=429,
            )
        return JsonResponse({"error": "Invalid credentials"}, status=401)

    pin_security.register_success(user.pk)
    _get_or_create_subscription(user)
    login(request, user, backend="django.contrib.auth.backends.ModelBackend")
    from accounts.models import UserAuditLog
    UserAuditLog.log(
        "LOGIN_OK", user=user, request=request, detail={"method": "pin"}
    )
    redirect_url = _safe_redirect_url(request)
    return JsonResponse({"ok": True, "redirect": redirect_url})


@login_required
@require_POST
def update_login_pin(request):
    """Set, change, or disable the login PIN from Profile → Settings."""
    try:
        body = json.loads(request.body)
    except Exception:
        body = request.POST

    action = body.get("action", "set")  # set | disable
    profile, _ = UserProfile.objects.get_or_create(user=request.user)

    if action == "disable":
        profile.clear_login_pin()
        profile.save(update_fields=["login_pin_hash", "login_pin_enabled"])
        return JsonResponse({"ok": True, "message": "PIN login disabled"})

    new_pin = body.get("pin", "").strip()
    current_pin = body.get("current_pin", "").strip()

    if len(new_pin) < 4 or len(new_pin) > 8:
        return JsonResponse({"error": "PIN must be 4–8 characters"}, status=400)

    if profile.login_pin_enabled and not profile.check_login_pin(current_pin):
        return JsonResponse({"error": "Current PIN is incorrect"}, status=403)

    profile.set_login_pin(new_pin)
    profile.save(update_fields=["login_pin_hash", "login_pin_enabled"])
    return JsonResponse({"ok": True, "message": "PIN updated successfully"})


@ratelimit(key="ip", rate="30/m", method="POST", block=True)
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

    redirect_url = _safe_redirect_url(request)
    return JsonResponse({"ok": True, "redirect": redirect_url})


@login_required
@require_POST
def regenerate_token(request):
    """Regenerate API token for logged-in user."""
    token_obj, _ = APIToken.objects.get_or_create(user=request.user)
    token_obj.regenerate()
    return JsonResponse({"ok": True, "token": token_obj.key})


# ── Signal History / Listing Page ─────────────────────────────────────────────


def _is_nse_trading_date(d):
    """Display-only trading-day classifier.

    True only for Mon–Fri dates that are NOT NSE holidays. Reuses the canonical
    signal-generation calendar (signal_engine._india_holidays), so this page can
    never disagree with when real signals are produced. Genuine TradeSignals only
    ever exist on trading sessions, so any row outside the trading calendar is a
    demo/seed/non-trading-day artifact. Used purely for UI separation — it never
    mutates data, formulas, or the calendar modules it reads from.
    """
    if d is None or d.weekday() >= 5:
        return False
    try:
        from accounts.signal_engine import _india_holidays

        return d not in _india_holidays()
    except Exception:
        return True


_SIGNAL_STRATEGY_LABELS = {
    "TREND": "Trend",
    "SCALP": "Scalp",
    "VOLPROFILE": "Vol Profile",
    "SMARTMONEY": "Smart Money",
    "NIGHTPLAN": "Night Plan",
    "HARMONICS": "Harmonics",
    "OCCHAIN": "Option Chain",
    "NEWS": "News",
}

# Alias used by the signals_page per-engine table (same canonical label set).
_STRAT_LABELS = _SIGNAL_STRATEGY_LABELS

_RESEARCH_STRATEGIES = {"HARMONICS"}
_SUPPORTING_STRATEGIES = {
    "SCALP", "VOLPROFILE", "SMARTMONEY", "NIGHTPLAN", "OCCHAIN", "NEWS",
}


def _classify_signal_population(strategy_source):
    """Classify persisted sources without promoting missing values to TREND."""
    source = (strategy_source or "").strip().upper()
    if source == "TREND":
        return source, "CANONICAL_TRADING", "Canonical"
    if source in _SUPPORTING_STRATEGIES:
        return source, "SUPPORTING_SIGNAL", "Supporting"
    if source in _RESEARCH_STRATEGIES:
        return source, "RESEARCH_SIGNAL", "Research"
    return source or "UNKNOWN", "UNKNOWN_SIGNAL", "Unknown"


@login_required
def signals_page(request):
    """
    Signal listing page: shows today's TradeSignal objects with generated time,
    direction, outcome badge, and resolution note (why success / why failed).
    When a new signal fires in the opposite direction, the old one is auto-resolved
    by signal_engine._auto_resolve_previous() — see that function for logic.
    """
    _req_index = request.GET.get("index", "NIFTY").upper()
    show_all = _req_index == "ALL"
    index = (
        _req_index
        if _req_index in ("NIFTY", "SENSEX", "BANKNIFTY")
        else ("ALL" if show_all else "NIFTY")
    )

    sub = _get_or_create_subscription(request.user)
    today = timezone.localdate()
    import datetime, pytz as _pytz

    _ist = _pytz.timezone("Asia/Kolkata")

    # Today's signals — main swing only. Retained for the today_stats count
    # context; the unified page renders the full table for everything below.
    signals = TradeSignal.objects.filter(
        index=index,
        generated_at__date=today,
        signal_type="MAIN",
    ).order_by("-generated_at")

    # ── Unified history — ALL engines (MAIN + SCALP); 30-day window default.
    # Windowing, filtering, sorting and pagination are all evaluated server-side
    # so the backend remains the single source of truth for every figure shown.
    _window_raw = request.GET.get("window", "").strip().upper()
    _window = _window_raw if _window_raw in ("7", "15", "30", "60", "90", "ALL") else "30"
    _cutoff = None
    if _window != "ALL":
        _cutoff = timezone.now() - datetime.timedelta(days=int(_window))

    _hist_qs = TradeSignal.objects.filter(direction__in=["CE", "PE"])
    if not show_all:
        _hist_qs = _hist_qs.filter(index=index)
    if _cutoff:
        _hist_qs = _hist_qs.filter(generated_at__gte=_cutoff)

    # Server-side filters.
    _engine_f = request.GET.get("engine", "").strip().upper()
    if _engine_f in ("TREND", "SCALP", "VOLPROFILE", "SMARTMONEY", "NIGHTPLAN", "HARMONICS", "OCCHAIN", "NEWS"):
        _hist_qs = _hist_qs.filter(strategy_source=_engine_f)
    _side_f = request.GET.get("side", "").strip().upper()
    if _side_f in ("CE", "PE"):
        _hist_qs = _hist_qs.filter(direction=_side_f)
    _result_f = request.GET.get("result", "").strip().lower()
    from django.db.models import Q as _Q

    # A time exit (EXPIRED) is a win or a loss by its P&L — no separate bucket
    if _result_f == "win":
        _hist_qs = _hist_qs.filter(_Q(outcome__in=["WIN_T1", "WIN_T2"]) | _Q(outcome="EXPIRED", pnl_pct__gt=0))
    elif _result_f == "loss":
        _hist_qs = _hist_qs.filter(_Q(outcome="LOSS") | _Q(outcome="EXPIRED", pnl_pct__lte=0)
                                   | _Q(outcome="EXPIRED", pnl_pct__isnull=True))
    elif _result_f == "active":
        _hist_qs = _hist_qs.filter(outcome="PENDING")
    _q_f = request.GET.get("q", "").strip()
    if _q_f:
        from django.db.models import Q as _Q

        _hist_qs = _hist_qs.filter(
            _Q(strike__icontains=_q_f)
            | _Q(direction__icontains=_q_f)
            | _Q(strategy_source__icontains=_q_f)
            | _Q(resolution_note__icontains=_q_f)
        )

    # Server-side sort — numeric columns default ascending; time/conf/pnl desc.
    _SORT_MAP = {
        "time": "generated_at",
        "strike": "strike",
        "conf": "confidence_score",
        "pnl": "pnl_pct",
        "entry": "entry_lo",
    }
    _sort = request.GET.get("sort", "time")
    if _sort not in _SORT_MAP:
        _sort = "time"
    _NATURAL_DESC = {"time", "conf", "pnl"}
    _sdir_default = "desc" if _sort in _NATURAL_DESC else "asc"
    _sdir = (
        "asc"
        if request.GET.get("sdir", _sdir_default).strip().lower() == "asc"
        else "desc"
    )
    if _sort == "pnl":
        from django.db.models import F as _F

        _hist_qs = _hist_qs.order_by(
            _F("pnl_pct").desc(nulls_last=True)
            if _sdir == "desc"
            else _F("pnl_pct").asc(nulls_last=True)
        )
    else:
        _hist_qs = _hist_qs.order_by(("-" if _sdir == "desc" else "") + _SORT_MAP[_sort])

    _MAX_ROWS = 1000
    historical = list(_hist_qs[:_MAX_ROWS])

    # Official calls (accounts.official_call): the one open call per index from
    # a callable engine — what a subscriber is told to trade. Default view;
    # "all" shows every engine's signal for research. Judged on the full
    # index-days of the shown rows, so page filters cannot change the verdict.
    _calls = "all" if request.GET.get("calls", "").strip().lower() == "all" else "official"
    _official = set()
    _consensus = {}
    try:
        from .official_call import official_ids as _official_ids

        _days = {h.generated_at.astimezone(_ist).date() for h in historical}
        if _days:
            _ctx_qs = TradeSignal.objects.filter(
                direction__in=["CE", "PE"],
                generated_at__date__gte=min(_days), generated_at__date__lte=max(_days),
            )
            if not show_all:
                _ctx_qs = _ctx_qs.filter(index=index)
            _ctx_list = list(_ctx_qs)
            _official = _official_ids(_ctx_list)
            from .official_call import consensus_map as _consensus_map

            _consensus = _consensus_map(_ctx_list)
    except Exception:
        logger.warning("signal log: official-call lookup failed", exc_info=True)
        _calls = "all"

    _OUT_CSS = {
        "WIN_T2": "win2",
        "WIN_T1": "win1",
        "LOSS": "loss",
        "EXPIRED": "neut",
        "PENDING": "active",
    }
    _OUT_LBL = {
        "WIN_T2": "T2 Hit",
        "WIN_T1": "T1 Hit",
        "LOSS": "Loss",
        "EXPIRED": "Expired",
        "PENDING": "Open",
    }
    from .signal_grading import is_ungraded as _sg_ungraded

    def _summarise_rows(pop_rows):
        pop_rows = list(pop_rows)
        pop_resolved = [r for r in pop_rows if r["outcome"] != "PENDING"]
        pop_wins = sum(1 for r in pop_resolved if r["is_win"])
        pop_losses = sum(1 for r in pop_resolved if r["is_loss"])
        pop_expired = 0   # time exits are already in wins/losses (is_win / is_loss)
        pop_pnls = [
            r["pnl_pct"] for r in pop_resolved if r["pnl_pct"] is not None
        ]
        pop_decided = pop_wins + pop_losses + pop_expired
        pop_points = [r["points"] for r in pop_resolved if r.get("points") is not None]
        return {
            "total": len(pop_rows),
            # Premium points captured across closed calls (per unit; × lot = ₹)
            "points_total": round(sum(pop_points), 1) if pop_points else 0,
            "points_avg": round(sum(pop_points) / len(pop_points), 1) if pop_points else 0,
            "points_won": round(sum(p for p in pop_points if p > 0), 1),
            "points_lost": round(sum(p for p in pop_points if p < 0), 1),
            # Split by side — CE (calls) vs PE (puts) — same closed rows
            "points_ce": round(sum(r["points"] for r in pop_resolved
                                   if r.get("points") is not None and r["direction"] == "CE"), 1),
            "points_pe": round(sum(r["points"] for r in pop_resolved
                                   if r.get("points") is not None and r["direction"] == "PE"), 1),
            "total_closed": pop_decided,
            "wins": pop_wins,
            "losses": pop_losses,
            "expired": pop_expired,
            "active": len(pop_rows) - len(pop_resolved),
            "win_rate": round(pop_wins / pop_decided * 100) if pop_decided else 0,
            "win_rate_float": round(pop_wins / pop_decided * 100, 1) if pop_decided else 0,
            "total_pnl": round(sum(pop_pnls), 1) if pop_pnls else 0,
            "avg_pnl": round(sum(pop_pnls) / len(pop_pnls), 1) if pop_pnls else 0,
            "has_pnl": bool(pop_pnls),
        }

    def _backing_fields(c):
        """Engine consensus chip for the row (accounts.official_call)."""
        if c is None:
            return {"backing": "", "backing_css": ""}
        from .official_call import consensus_text

        css = "conflict" if c["conflict"] else ("backed" if c["agree"] else "alone")
        return {"backing": consensus_text(c), "backing_css": css, "backing_n": len(c["agree"])}

    def _make_row(h):
        entry_mid = ((h.entry_lo or 0) + (h.entry_hi or 0)) / 2
        t1 = h.target1 or 0
        rr = (
            round((t1 - entry_mid) / (entry_mid - (h.stop_loss or 0)), 1)
            if entry_mid and h.stop_loss and entry_mid > h.stop_loss
            else 0
        )
        from accounts.signal_pnl import display_pnl as _display_pnl
        from accounts.signal_pnl import signal_points as _sig_pts

        pnl = _display_pnl(h.pnl_pct)      # the one display rule (|P&L| > 200 is hidden)
        # Points captured ("entered 100, exited 155 → +55 pts"): same entry as
        # the P&L %, and hidden exactly when the % is hidden.
        _pts = _sig_pts(h.entry_lo, h.entry_hi, h.exit_price) if pnl is not None else None
        gen_ist = h.generated_at.astimezone(_ist)
        strategy, population_class, population_label = _classify_signal_population(
            h.strategy_source
        )
        return {
            "id": h.id,
            "index": h.index,
            "date": gen_ist,
            "date_str": gen_ist.strftime("%d %b '%y"),
            "date_long": "%s %s" % (
                gen_ist.strftime("%a").upper(),
                gen_ist.strftime("%d %b '%y"),
            ),
            "gen_date": gen_ist.strftime("%Y-%m-%d"),
            "gen_iso": gen_ist.strftime("%Y-%m-%d %H:%M"),
            # TREND signals are generated only during the live session. Keep
            # pre/post-session rows visible for audit, but out of performance
            # figures (date-only filtering admitted synthetic/off-hours rows).
            "is_trading_day": (
                _is_nse_trading_date(gen_ist.date())
                and (
                    strategy != "TREND"
                    or (gen_ist.hour, gen_ist.minute) >= (9, 30)
                    and (gen_ist.hour, gen_ist.minute) <= (15, 25)
                )
            ),
            "time_str": gen_ist.strftime("%H:%M"),
            "weekday": gen_ist.strftime("%a"),
            "resolved_at_str": (
                h.resolved_at.astimezone(_ist).strftime("%d %b '%y %H:%M")
                if h.resolved_at
                else None
            ),
            "exit_price": h.exit_price,
            "direction": h.direction,
            "strategy": strategy,
            "strategy_label": _SIGNAL_STRATEGY_LABELS.get(
                strategy, "Unknown source"
            ),
            "population_class": population_class,
            "population_label": population_label,
            "strike": h.strike or "",
            "spot": h.spot or 0,
            "atm": h.atm or 0,
            "entry_lo": round(h.entry_lo or 0, 1),
            "entry_hi": round(h.entry_hi or 0, 1),
            "stop_loss": round(h.stop_loss or 0, 1),
            "target1": round(h.target1 or 0, 1),
            "target2": round(h.target2 or 0, 1),
            "rr_ratio": rr,
            "confidence": h.confidence_score or 50,
            "win_chance": _win_chance(strategy, h.generated_at, h.vix),
            "vix": round(h.vix or 0, 1),
            "pcr": round(h.pcr or 0, 2),
            "outcome": h.outcome,
            "outcome_css": "neut" if _sg_ungraded(h) else (_sg_outcome_view(h.outcome, h.pnl_pct)[1] if h.outcome == "EXPIRED" else _OUT_CSS.get(h.outcome, "neut")),
            "outcome_label": "Not graded" if _sg_ungraded(h) else (_sg_outcome_view(h.outcome, h.pnl_pct)[0] if h.outcome == "EXPIRED" else _OUT_LBL.get(h.outcome, h.outcome or "—")),
            "pnl_pct": pnl,
            "points": _pts,
            **_backing_fields(_consensus.get(h.id)),
            "t1_pts": _sig_pts(h.entry_lo, h.entry_hi, h.target1),
            "t2_pts": _sig_pts(h.entry_lo, h.entry_hi, h.target2),
            "sl_pts": _sig_pts(h.entry_lo, h.entry_hi, h.stop_loss),
            "exit_price": h.exit_price,
            "note": (h.resolution_note or h.failure_reason or "")[:120],
            "is_win": _sg_is_win(h.outcome, h.pnl_pct),
            "is_loss": _sg_is_loss(h.outcome, h.pnl_pct),
            "is_official": h.id in _official,
        }

    # Engine score ≠ win chance: show each engine's calibrated record next to it
    # (accounts.confidence_calibration) so a "91" isn't read as a 91% win chance.
    try:
        from accounts.confidence_calibration import calibrate as _calib, table as _calib_tbl

        _ctbl = _calib_tbl()
    except Exception:
        _ctbl = None

    def _win_chance(strategy, at, vix):
        if not _ctbl or strategy in ("", "UNKNOWN"):
            return None
        try:
            return round(_calib(strategy, at, vix, tbl=_ctbl)["p"] * 100)
        except Exception:
            return None

    all_rows = [_make_row(h) for h in historical]

    # ── Trading-day vs non-trading-day (demo/seed) separation (2026-09-12) ──
    # Real production signals only exist on Mon–Fri non-holiday sessions, so any
    # row outside the trading calendar (weekend / NSE holiday) is a demo, seed or
    # otherwise non-genuine artifact. Such rows are rendered verbatim in their own
    # subdued section and are excluded from EVERY trading-day performance figure —
    # the genuine win-rate / Σ P&L never sees them. No data is mutated.
    trading_rows_all = [r for r in all_rows if r["is_trading_day"]]
    demo_rows = [r for r in all_rows if not r["is_trading_day"]]
    # Everything on the page follows the calls view except the engine tab,
    # which always reports every engine (research).
    trading_rows = [r for r in trading_rows_all if _calls == "all" or r["is_official"]]

    # ── Server-side pagination. Stats cover the whole window; the table page
    # carries a continuous S.No so the sequence never falsely resets at 1.
    _limit_raw = request.GET.get("limit", "").strip()
    _limit = int(_limit_raw) if _limit_raw.isdigit() and int(_limit_raw) > 0 else 50
    _limit = min(_limit, _MAX_ROWS)
    try:
        _page = max(int(request.GET.get("page", "1") or "1"), 1)
    except (TypeError, ValueError):
        _page = 1
    _total_records = len(trading_rows)
    _pages = max(1, -(-_total_records // _limit))
    _page = min(_page, _pages)
    _offset = (_page - 1) * _limit
    rows = trading_rows[_offset:_offset + _limit]
    for _i, _r in enumerate(rows):
        _r["sno"] = _offset + _i + 1

    # JSON-safe copy for the analysis modal (date → string)
    rows_json_list = []
    for r in rows:
        jrow = {k: v for k, v in r.items() if k != "date"}
        jrow["date"] = r["date"].strftime("%d %b '%y %H:%M")
        rows_json_list.append(jrow)

    # Stats
    today_stats = _today_signal_stats(index)

    # ── Performance stats ────────────────────────────────────────────────
    # The table remains an all-signal audit log, but canonical trading
    # performance must not silently include supporting/research engines.
    canonical_rows = [
        r for r in trading_rows if r["population_class"] == "CANONICAL_TRADING"
    ]
    if _calls == "official":
        canonical_rows = list(trading_rows)   # top-line = the official calls shown
    supporting_rows = [
        r for r in trading_rows if r["population_class"] == "SUPPORTING_SIGNAL"
    ]
    research_rows = [
        r for r in trading_rows if r["population_class"] == "RESEARCH_SIGNAL"
    ]
    canonical_stats = _summarise_rows(canonical_rows)
    supporting_stats = _summarise_rows(supporting_rows)
    research_stats = _summarise_rows(research_rows)
    all_signal_stats = _summarise_rows(trading_rows)

    # Top-line stats are canonical TREND trading performance. Supporting and
    # research rows are reported separately below and in the engine tab.
    active_count = canonical_stats["active"]
    wins = canonical_stats["wins"]
    losses = canonical_stats["losses"]
    expired = canonical_stats["expired"]
    total_closed = canonical_stats["total_closed"]
    win_rate = canonical_stats["win_rate"]
    total_pnl = canonical_stats["total_pnl"]
    _hist_stats = {
        "total": canonical_stats["total_closed"],
        "wins": canonical_stats["wins"],
        "losses": canonical_stats["losses"],
        "expired": canonical_stats["expired"],
        "win_rate": canonical_stats["win_rate_float"],
        "avg_pnl": canonical_stats["avg_pnl"],
    }

    # ── Per-engine performance — which engine actually earns money ──
    # Scaffold the FULL canonical engine list so every existing engine is
    # represented even when it has zero signals in the selected window.
    # Count columns use 0 when the contract uses zero; stats that are undefined
    # for a zero/undecided engine (win rate, avg P&L) render as "—" in the UI.
    # All figures derive only from stored signal fields; nothing is invented.
    _canon_order = {k: i for i, k in enumerate(_SIGNAL_STRATEGY_LABELS)}

    def _zero_eng(_key, _lbl):
        return {
            "strategy": _key, "label": _lbl,
            "total": 0, "wins": 0, "losses": 0, "expired": 0, "active": 0,
            "decided": 0, "win_rate": 0, "avg_pnl": 0, "total_pnl": 0,
            "has_pnl": False, "weight": 1.0, "weight_reason": "",
        }

    _by_strat = {
        _k: _zero_eng(_k, _lbl) for _k, _lbl in _SIGNAL_STRATEGY_LABELS.items()
    }
    for r in trading_rows_all:
        st = _by_strat.setdefault(
            r["strategy"], _zero_eng(r["strategy"], r["strategy_label"])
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
            st.setdefault("pnls", []).append(r["pnl_pct"])
    try:
        from autotrade.services.engine_weights import get_engine_weight as _gew
    except Exception:
        _gew = None
    for st in _by_strat.values():
        st["decided"] = st["wins"] + st["losses"] + st["expired"]
        st["win_rate"] = round(st["wins"] / st["decided"] * 100) if st["decided"] else 0
        _pnls = st.pop("pnls", [])
        st["has_pnl"] = bool(_pnls)
        st["avg_pnl"] = round(sum(_pnls) / len(_pnls), 1) if _pnls else 0
        st["total_pnl"] = round(sum(_pnls), 1) if _pnls else 0
        if _gew:
            _w = _gew(st["strategy"], index)
            st["weight"] = _w["weight"]
            st["weight_reason"] = _w["reason"]
        else:
            st["weight"], st["weight_reason"] = 1.0, ""
    strategy_stats = sorted(
        _by_strat.values(),
        key=lambda x: (-x["total"], _canon_order.get(x["strategy"], 99)),
    )

    # ── Group by day for the daily-history view ──
    _lot_cache = {}

    def _day_lot(ix):
        if ix not in _lot_cache:
            try:
                from marketdata.models import get_index_config

                _lot_cache[ix] = int(get_index_config(ix)["lot_size"])
            except Exception:
                _lot_cache[ix] = {"NIFTY": 65, "SENSEX": 20, "BANKNIFTY": 30}.get(ix, 0)
        return _lot_cache[ix]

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
                "expired": 0,
                "actives": 0,
                "capital": 0.0,
                "pnl_rs": 0.0,
                "closed_capital": 0.0,
                "has_pnl": False,
            }
            days.append(_seen_dates[dk])
        _seen_dates[dk]["rows"].append(r)
        # Day money (1 lot per signal): capital = entry-zone midpoint × lot;
        # P&L ₹ = points captured × lot, closed rows only.
        _lot = _day_lot(r["index"])
        _cap = (r["entry_lo"] + r["entry_hi"]) / 2 * _lot
        _seen_dates[dk]["capital"] += _cap
        if r["outcome"] != "PENDING" and r["points"] is not None:
            _seen_dates[dk]["pnl_rs"] += r["points"] * _lot
            _seen_dates[dk]["closed_capital"] += _cap
            _seen_dates[dk]["has_pnl"] = True
        if r["is_win"]:
            _seen_dates[dk]["wins"] += 1
        if r["is_loss"]:
            _seen_dates[dk]["losses"] += 1
        # (time exits are counted in wins/losses above)
        if r["outcome"] == "PENDING":
            _seen_dates[dk]["actives"] += 1

    for _d in days:
        _d["capital"] = round(_d["capital"])
        _d["pnl_rs"] = round(_d["pnl_rs"])
        _d["pnl_abs"] = abs(_d["pnl_rs"])
        _d["pnl_ret"] = (
            round(_d["pnl_rs"] / _d["closed_capital"] * 100, 1) if _d["closed_capital"] else None
        )

    # ── DAILY PERFORMANCE — full trading-day population, newest day first ──
    # Contract (2026-09-12): a day aggregates ONLY trading-day signals; DAY P&L is
    # the arithmetic sum of stored per-signal pnl_pct over that day's RESOLVED
    # rows (missing pnl skipped, never zeroed → all-missing day shows "—"); day
    # Win rate = wins ÷ (wins + losses + expired), same formula as the top bar.
    daily_sorted = sorted(
        (r for r in trading_rows),
        key=lambda r: r["gen_iso"],
        reverse=True,
    )
    daily_perf = []
    _dpd = {}
    for r in daily_sorted:
        dk = r["gen_date"]
        if dk not in _dpd:
            _dpd[dk] = {
                "date": dk,
                "date_str": r["date_str"],
                "date_long": r["date_long"],
                "weekday": r["weekday"],
                "rows": [],
                "signals": 0,
                "wins": 0,
                "losses": 0,
                "expired": 0,
                "open": 0,
                "win_rate": 0,
                "day_pnl": None,
                "pnls": [],
            }
            daily_perf.append(_dpd[dk])
        d = _dpd[dk]
        d["rows"].append(r)
        d["signals"] += 1
        if r["outcome"] == "PENDING":
            d["open"] += 1
        elif r["is_win"]:
            d["wins"] += 1
        elif r["is_loss"]:
            d["losses"] += 1
        elif r["outcome"] == "EXPIRED":
            d["expired"] += 1
        if r["outcome"] != "PENDING" and r["pnl_pct"] is not None:
            d["pnls"].append(r["pnl_pct"])
    for d in daily_perf:
        _decided = d["wins"] + d["losses"] + d["expired"]
        d["win_rate"] = round(d["wins"] / _decided * 100) if _decided else 0
        if d["pnls"]:
            d["day_pnl"] = round(sum(d["pnls"]), 1)
        del d["pnls"]

    # Mini day-P&L bars — presentation-only, computed server-side from the same
    # authoritative day_pnl sums (no JS recalculation). Width is normalized to
    # the largest |day_pnl| in the set; a missing day simply renders no bar.
    _dp_max_abs = max(
        (abs(d["day_pnl"]) for d in daily_perf if d["day_pnl"] is not None),
        default=0,
    )
    for d in daily_perf:
        if d["day_pnl"] is not None and _dp_max_abs:
            d["bar_pct"] = round(abs(d["day_pnl"]) / _dp_max_abs * 100)
        else:
            d["bar_pct"] = 0

    # Unified UI flags (additive — defaults match old behavior)
    filtered = bool(_q_f or _engine_f or _side_f or _result_f or _window != "30")
    view_sel = request.GET.get("view", "signals")
    if view_sel not in ("signals", "daily", "engines"):
        view_sel = "signals"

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
        _ms_next = "Monday 9:15 AM"
        _sess_pct = 0
    elif _hour < 9 or (_hour == 9 and _min < 15):
        _ms_status = "PRE_MARKET"
        _ms_reason = "Pre-market session"
        _ms_next = "9:15 AM today"
        _sess_pct = 0
    elif _hour > 15 or (_hour == 15 and _min > 30):
        _ms_status = "POST_MARKET"
        _ms_reason = "Market closed for the day"
        _ms_next = "Tomorrow 9:15 AM"
        _sess_pct = 100
    else:
        _ms_status = "OPEN"
        _ms_reason = "Market is open — signals generate every 20 min"
        _ms_next = "3:30 PM"
        _open_mins = (_hour - 9) * 60 + _min - 15
        _sess_pct = min(100, round(_open_mins / 375 * 100))

    market_status = {
        "status": _ms_status,
        "reason": _ms_reason,
        "next_open": _ms_next,
        "session_pct": _sess_pct,
    }

    # IV data (best-effort) — only meaningful per index, not for ALL
    iv_data = None
    if not show_all:
        try:
            iv_data = _get_iv_rank(index)
        except Exception:
            pass

    is_pro = sub.is_pro

    # Non-pro users see the paywall page — no free signal access
    if not is_pro:
        from django.contrib import messages as _msg

        _msg.warning(request, "This page requires an active Pro subscription.")
        return redirect("/pricing/")

    visible_signals = list(signals)
    locked_signals = []

    # ── Per-index breakdown for ALL-mode — every index isolated, never blended ──
    all_index_stats = []
    if show_all:
        for _ix in ("NIFTY", "SENSEX", "BANKNIFTY"):
            _sub = [r for r in trading_rows if r["index"] == _ix]
            _canon_sub = [
                r for r in _sub
                if _calls == "official" or r["population_class"] == "CANONICAL_TRADING"
            ]
            _support_sub = [
                r for r in _sub if r["population_class"] != "CANONICAL_TRADING"
            ]
            _s = _summarise_rows(_canon_sub)
            all_index_stats.append(
                {
                    "index": _ix,
                    "total": _s["total"],
                    "wins": _s["wins"],
                    "losses": _s["losses"],
                    "expired": _s["expired"],
                    "active": _s["active"],
                    "win_rate": _s["win_rate"],
                    "total_pnl": _s["total_pnl"],
                    "points_total": _s["points_total"],
                    "points_ce": _s["points_ce"],
                    "points_pe": _s["points_pe"],
                    "supporting_total": len(_support_sub),
                }
            )

    return render(
        request,
        "accounts/signals.html",
        {
            "active_nav": "signals_hist",
            # Official-call track record + credibility block (accounts.track_record)
            "track": _public_track_record(),
            "index": index,
            "indices": ["NIFTY", "SENSEX", "BANKNIFTY"],
            "signals": visible_signals,
            "locked_signals": locked_signals,
            "is_pro": is_pro,
            "today_stats": today_stats,
            "market_status": market_status,
            "iv_data": iv_data,
            "sub": sub,
            "prediction": None,
            "history_rows": rows,
            "hist_stats": _hist_stats,
            "canonical_stats": canonical_stats,
            "supporting_stats": supporting_stats,
            "research_stats": research_stats,
            "all_signal_stats": all_signal_stats,
            "rows": rows,
            "rows_json": rows_json_list,
            "days": days,
            "strategy_stats": strategy_stats,
            "total": canonical_stats["total"],
            "total_closed": total_closed,
            "active": active_count,
            "wins": wins,
            "losses": losses,
            "expired": expired,
            "win_rate": win_rate,
            "total_pnl": total_pnl,
            "audit_total_records": _total_records,
            # Unified UI controls (all additive — defaults match old behavior)
            "show_all": show_all,
            "all_index_stats": all_index_stats,
            "grouped": _sort == "time" and _sdir == "desc",
            "sort": _sort,
            "sdir": _sdir,
            "window": _window,
            "f_q": _q_f,
            "f_engine": _engine_f,
            "calls": _calls,
            "official_total": sum(1 for r in trading_rows_all if r["is_official"]),
            "all_total": len(trading_rows_all),
            "not_called_total": sum(1 for r in trading_rows_all if not r["is_official"]),
            "f_side": _side_f,
            "f_result": _result_f,
            # Daily-performance / trading-day refinement (2026-09-12)
            "daily_perf": daily_perf,
            "demo_rows": demo_rows,
            "demo_count": len(demo_rows),
            "filtered": filtered,
            "no_trading_rows": not trading_rows,
            "view_sel": view_sel,
            "page": _page,
            "limit": _limit,
            "pages": _pages,
            "page_range": list(
                range(max(1, _page - 2), min(_pages, _page + 2) + 1)
            ),
            "offset": _offset,
            "total_records": _total_records,
            "has_prev": _page > 1,
            "has_next": _page < _pages,
        },
    )


# ============================================================
# ADMIN PANEL — Users / P&L / Revenue
# ============================================================
from functools import wraps
from django.db.models import Sum, Count, Avg, Q


def _admin_required(view_func):
    @wraps(view_func)
    def _inner(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect(f"/login/?next={request.path}")
        if not (request.user.is_staff or request.user.is_superuser):
            return redirect("/dashboard/")
        return view_func(request, *args, **kwargs)

    return _inner


def _superuser_required(view_func):
    """Stricter gate than _admin_required — superuser only.

    Used for the mutating admin actions (activate/deactivate, staff toggle,
    subscription changes, delete) on /admin-panel/users/.
    """
    @wraps(view_func)
    def _inner(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect(f"/login/?next={request.path}")
        if not request.user.is_superuser:
            messages.error(request, "Super admin access required for this action.")
            return redirect("/dashboard/")
        return view_func(request, *args, **kwargs)

    return _inner


# Admin display prices in ₹ (do NOT shadow PLAN_PRICES above — that is the
# paise billing table used by razorpay_subscribe / coupon_validate).
# Mirror the ACTIVE plans in accounts.models.Subscription (daily/monthly/
# yearly/lifetime). Legacy plans are no longer marketed — they appear in the
# subscriber table via ADMIN_LEGACY_PRICES only.
ADMIN_PLAN_PRICES = {
    "free": 0,
    "daily": 299,
    "monthly": 2999,
    "yearly": 27999,
    "lifetime": 44999,
}
ADMIN_PLAN_PERIOD = {
    "free": "—",
    "daily": "/day",
    "monthly": "/mo",
    "yearly": "/yr",
    "lifetime": "one-time",
    # legacy periods (subscriber-table display only)
    "starter": "/mo", "starter_year": "/yr",
    "pro": "/mo", "pro_year": "/yr",
    "institutional": "/mo", "inst_year": "/yr",
}
# Legacy display prices in ₹ (aligned with PLAN_PRICES paise values)
ADMIN_LEGACY_PRICES = {
    "starter": 999, "starter_year": 9499,
    "pro": 2999, "pro_year": 27999,
    "institutional": 24999, "inst_year": 239999,
}


def _subscription_map():
    """Return {user_id: sub_obj} for all users."""
    from accounts.models import Subscription

    return {s.user_id: s for s in Subscription.objects.all()}


@_admin_required
def admin_users(request):
    from accounts.models import Subscription
    from autotrade.models import AutoTrade, AutoTradeProfile
    from django.contrib.auth.models import User
    import pytz

    ist = pytz.timezone("Asia/Kolkata")

    plan_filter = request.GET.get("plan", "")
    status_filter = request.GET.get("status", "")
    q = request.GET.get("q", "").strip()

    sub_map = _subscription_map()
    atp_map = {a.user_id: a for a in AutoTradeProfile.objects.all()}
    phone_map, verified_ids = {}, set()
    for _uid, _ph, _ver in UserProfile.objects.exclude(phone__isnull=True).exclude(
        phone=""
    ).values_list("user_id", "phone", "phone_verified"):
        phone_map[_uid] = _ph
        if _ver:
            verified_ids.add(_uid)

    qs = User.objects.all().order_by("-date_joined")
    if q:
        qs = qs.filter(
            Q(email__icontains=q) | Q(username__icontains=q) | Q(profile__phone__icontains=q)
        )
    if plan_filter:
        ids = [uid for uid, s in sub_map.items() if s.plan == plan_filter]
        qs = qs.filter(id__in=ids)
    if status_filter:
        ids = [uid for uid, s in sub_map.items() if s.status == status_filter]
        qs = qs.filter(id__in=ids)

    rows = []
    for u in qs:
        sub = sub_map.get(u.id)
        atp = atp_map.get(u.id)
        trades_qs = AutoTrade.objects.filter(user=u)
        pnl = float(trades_qs.aggregate(s=Sum("pnl"))["s"] or 0)
        last_login_ist = (
            u.last_login.astimezone(ist).strftime("%-d %b %H:%M")
            if u.last_login
            else "Never"
        )
        joined_ist = u.date_joined.astimezone(ist).strftime("%-d %b %Y")
        active_until = None
        if sub and sub.active_until:
            active_until = sub.active_until.astimezone(ist).strftime("%-d %b %Y")
        rows.append(
            {
                "id": u.id,
                "email": u.email or u.username,
                "username": u.username,
                "phone": phone_map.get(u.id, ""),
                "phone_verified": u.id in verified_ids,
                "joined": joined_ist,
                "last_login": last_login_ist,
                "plan": sub.plan if sub else "free",
                "status": sub.status if sub else "—",
                "active_until": active_until or "—",
                "signals_today": sub.signals_used_today if sub else 0,
                "is_staff": u.is_staff,
                "is_superuser": u.is_superuser,
                "is_active": u.is_active,
                "broker_mode": (
                    ("LIVE" if atp and not atp.paper_mode else "Paper") if atp else "—"
                ),
                "autotrade": atp.enabled if atp else False,
                "trade_count": trades_qs.count(),
                "pnl": pnl,
            }
        )

    # KPIs
    all_subs = list(sub_map.values())
    total_users = User.objects.count()
    pro_users = sum(
        1
        for s in all_subs
        if s.plan in ("monthly", "yearly", "pro") and s.status == "active"
    )
    trial_users = sum(1 for s in all_subs if s.status == "trial")
    free_users = total_users - pro_users - trial_users

    return render(
        request,
        "accounts/admin_users.html",
        {
            "active_nav": "admin_users",
            "rows": rows,
            "total_users": total_users,
            "pro_users": pro_users,
            "trial_users": trial_users,
            "free_users": max(free_users, 0),
            "plan_filter": plan_filter,
            "status_filter": status_filter,
            "q": q,
            "is_super": request.user.is_superuser,
            "sub": None,
        },
    )


# Valid values for the "action" field posted from the Actions column
# (button labels live in admin_users.html — this is the server-side whitelist)
ADMIN_USER_ACTIONS = frozenset(
    {
        "toggle_active",
        "toggle_staff",
        "toggle_superuser",
        "grant_pro",
        "cancel_sub",
        "delete",
    }
)


def _destroy_user_sessions(user):
    """Force-logout a user on every session backend (db, cache, cached_db)."""
    from importlib import import_module

    from django.contrib.sessions.models import Session

    try:
        engine = import_module(settings.SESSION_ENGINE)
        for row in Session.objects.filter(user_id=user.pk).only("session_key"):
            engine.SessionStore(row.session_key).delete()
    except Exception:
        # Never let session cleanup block the admin action
        pass


@_superuser_required
@require_POST
def admin_user_action(request):
    """Row-level user management from /admin-panel/users/ (superuser only)."""
    action = request.POST.get("action", "")
    back = request.POST.get("next") or "/admin-panel/users/"
    if not url_has_allowed_host_and_scheme(back, allowed_hosts={request.get_host()}):
        back = "/admin-panel/users/"

    if action not in ADMIN_USER_ACTIONS:
        messages.error(request, "Unknown action.")
        return redirect(back)

    try:
        target = User.objects.get(pk=int(request.POST.get("user_id")))
    except (User.DoesNotExist, TypeError, ValueError):
        messages.error(request, "User not found.")
        return redirect(back)

    label = target.email or target.username
    is_self = target.pk == request.user.pk

    # ── self-protection: never let a super admin lock themselves out ──
    if is_self and action in (
        "toggle_active",
        "toggle_staff",
        "toggle_superuser",
        "delete",
    ):
        messages.error(request, "You cannot apply that action to your own account.")
        return redirect(back)

    if action == "toggle_active":
        target.is_active = not target.is_active
        target.save(update_fields=["is_active"])
        if target.is_active:
            messages.success(request, f"{label} activated.")
        else:
            # Kick any live sessions — Django's auth backend only blocks new
            # logins for inactive users, existing sessions survive otherwise.
            _destroy_user_sessions(target)
            messages.success(request, f"{label} deactivated and logged out.")

    elif action == "toggle_staff":
        if target.is_superuser:
            messages.error(request, "Revoke Super Admin first, then change Staff.")
            return redirect(back)
        target.is_staff = not target.is_staff
        target.save(update_fields=["is_staff"])
        state = "granted" if target.is_staff else "revoked"
        messages.success(request, f"Staff {state} for {label}.")

    elif action == "toggle_superuser":
        if target.is_superuser:
            # Never leave the platform with zero super admins.
            others = User.objects.filter(
                is_superuser=True, is_active=True
            ).exclude(pk=target.pk)
            if not others.exists():
                messages.error(
                    request,
                    f"{label} is the last active Super Admin — promote another "
                    f"Super Admin before revoking this one.",
                )
                return redirect(back)
            # Demotion steps down one level only — is_staff is left untouched so
            # the account keeps read-only admin-panel access.
            target.is_superuser = False
            target.save(update_fields=["is_superuser"])
            messages.success(request, f"Super Admin revoked for {label} (now Staff).")
        else:
            # is_staff gates Django admin login — a superuser without it cannot
            # actually use the admin, so always set both when promoting.
            target.is_superuser = True
            target.is_staff = True
            target.save(update_fields=["is_superuser", "is_staff"])
            messages.success(request, f"{label} is now a Super Admin.")

    elif action == "grant_pro":
        sub, _ = Subscription.objects.get_or_create(
            user=target, defaults={"plan": Subscription.PLAN_FREE}
        )
        plan = request.POST.get("plan") or Subscription.PLAN_MONTHLY
        try:
            days = int(request.POST.get("days") or 30)
        except (TypeError, ValueError):
            days = 30
        days = max(1, min(days, 3650))
        if plan not in dict(Subscription.PLAN_CHOICES):
            plan = Subscription.PLAN_MONTHLY
        sub.activate(plan, days=days)
        sub.algo_slots = Subscription.ALGO_SLOTS_BY_PLAN.get(plan, 0)
        sub.save(update_fields=["algo_slots", "updated_at"])
        messages.success(request, f"{label} → {sub.plan} active for {days} days.")

    elif action == "cancel_sub":
        sub, created = Subscription.objects.get_or_create(
            user=target, defaults={"plan": Subscription.PLAN_FREE}
        )
        if created:
            messages.info(request, f"{label} has no subscription to cancel.")
        else:
            sub.plan = Subscription.PLAN_FREE
            sub.status = Subscription.STATUS_CANCELLED
            sub.active_until = None
            sub.algo_slots = 0
            sub.save(
                update_fields=["plan", "status", "active_until", "algo_slots", "updated_at"]
            )
            messages.success(request, f"Subscription cancelled for {label}.")

    elif action == "delete":
        username = target.username
        target.delete()
        messages.success(request, f"User {username} and all related data deleted.")

    return redirect(back)


@_admin_required
def admin_revenue(request):
    from accounts.models import Subscription
    from django.contrib.auth.models import User
    import pytz, datetime

    ist = pytz.timezone("Asia/Kolkata")
    now = timezone.now().astimezone(ist)

    all_subs = list(Subscription.objects.select_related("user").all())

    # Revenue by plan
    plan_stats = {}
    for plan, price in ADMIN_PLAN_PRICES.items():
        active = [s for s in all_subs if s.plan == plan and s.status == "active"]
        plan_stats[plan] = {
            "count": len(active),
            "price": price,
            "period": ADMIN_PLAN_PERIOD[plan],
            "revenue": len(active) * price,
        }

    # MRR: monthly + yearly/12 (recurring). Lifetime/day-pass are one-time
    # income; legacy plans are no longer marketed so drop them from MRR.
    mrr = (
        plan_stats["monthly"]["count"] * ADMIN_PLAN_PRICES["monthly"]
        + plan_stats["yearly"]["count"] * (ADMIN_PLAN_PRICES["yearly"] / 12)
    )
    arr = mrr * 12

    # Churn: status = expired or cancelled
    churned = [
        s
        for s in all_subs
        if s.status in ("expired", "cancelled") and s.plan not in ("free",)
    ]
    active_total = sum(1 for s in all_subs if s.status == "active" and s.plan != "free")
    trial_total = sum(1 for s in all_subs if s.status == "trial")
    new_this_month = sum(
        1
        for s in all_subs
        if s.created_at
        and s.created_at.astimezone(ist).month == now.month
        and s.created_at.astimezone(ist).year == now.year
    )

    # Subscriber list for table
    sub_rows = []
    for s in sorted(
        all_subs,
        key=lambda x: x.created_at
        or timezone.datetime(2020, 1, 1, tzinfo=timezone.utc),
        reverse=True,
    ):
        if s.plan == "free" and s.status not in ("active", "trial"):
            continue
        sub_rows.append(
            {
                "email": s.user.email or s.user.username,
                "plan": s.plan,
                "status": s.status,
                "price": ADMIN_PLAN_PRICES.get(
                    s.plan, ADMIN_LEGACY_PRICES.get(s.plan, 0)
                ),
                "period": ADMIN_PLAN_PERIOD.get(s.plan, ""),
                "active_until": (
                    s.active_until.astimezone(ist).strftime("%-d %b %Y")
                    if s.active_until
                    else "Lifetime/Manual"
                ),
                "joined": (
                    s.created_at.astimezone(ist).strftime("%-d %b %Y")
                    if s.created_at
                    else "—"
                ),
                "rzp": s.razorpay_subscription_id or "—",
            }
        )

    return render(
        request,
        "accounts/admin_revenue.html",
        {
            "active_nav": "admin_revenue",
            "mrr": round(mrr, 0),
            "arr": round(arr, 0),
            "active_total": active_total,
            "trial_total": trial_total,
            "churned_total": len(churned),
            "new_this_month": new_this_month,
            "plan_stats": plan_stats,
            "sub_rows": sub_rows,
            "sub": None,
        },
    )


@_admin_required
def admin_sharing(request):
    """Accounts most likely shared between several people (see accounts/sharing_risk)."""
    from accounts.sharing_risk import sharing_report, user_for_tag

    try:
        days = int(request.GET.get("days", 7))
    except (TypeError, ValueError):
        days = 7
    days = days if days in (3, 7, 14, 30) else 7
    rows = sharing_report(days=days)
    tag = (request.GET.get("tag") or "").strip().upper()
    found = None
    if tag:
        u = user_for_tag(tag)
        found = {"tag": tag, "user": u}
    return render(request, "accounts/admin_sharing.html", {
        "rows": rows, "days": days, "suspicious": [r for r in rows if r["suspicious"]], "lookup": found, "active_nav": "admin",
    })


@_admin_required
def admin_pnl(request):
    """Platform P&L for admins: signal quality per engine and index, and real
    money (LIVE) kept apart from simulated (PAPER) P&L per user.

    Definitions match the rest of the product: win rate = wins / (wins +
    losses) — EXPIRED and still-open signals are not decided and WAIT rows are
    not trades; a trade is won/lost by the sign of its P&L whatever exited it
    (TARGET, TRAIL_SL, EOD, TIMESTOP …), and every number follows the chosen
    period."""
    from collections import defaultdict
    import datetime

    import pytz

    from accounts.models import TradeSignal
    from autotrade.models import AutoTrade, AutoTradeProfile
    from autotrade.services.broker_accounts import connected_brokers, label as broker_label
    from autotrade.services.engine_weights import get_engine_weight
    from autotrade.signal_tracking import OUTCOME_CSS, OUTCOME_LABEL, source_label
    from django.contrib.auth.models import User

    ist = pytz.timezone("Asia/Kolkata")
    try:
        days = int(request.GET.get("days", 30))
    except ValueError:
        days = 30
    days = days if days in (7, 30, 90) else 30
    cutoff = timezone.now() - datetime.timedelta(days=days)

    WIN = ("WIN_T1", "WIN_T2")

    def _signal_block(rows):
        wins = sum(1 for r in rows if _sg_is_win(r["outcome"], r["pnl_pct"]))
        losses = sum(1 for r in rows if _sg_is_loss(r["outcome"], r["pnl_pct"]))
        expired = 0   # time exits count as wins/losses by their P&L
        pending = sum(1 for r in rows if r["outcome"] == "PENDING")
        resolved = [r["pnl_pct"] for r in rows if r["pnl_pct"] is not None]
        decided = wins + losses
        return {
            "fired": len(rows), "wins": wins, "losses": losses, "expired": expired,
            "pending": pending,
            "t2": sum(1 for r in rows if r["outcome"] == "WIN_T2"),
            # An EXPIRED signal touched neither stop nor target; it closed at
            # whatever the premium was. Split by sign so flat expiries are not
            # silently read as losses (or wins).
            "expired_up": sum(1 for r in rows if r["outcome"] == "EXPIRED" and (r["pnl_pct"] or 0) > 0),
            "expired_down": sum(1 for r in rows if r["outcome"] == "EXPIRED" and (r["pnl_pct"] or 0) < 0),
            "win_rate": round(wins / decided * 100, 1) if decided else None,
            "win_rate_all": round(wins / (decided + expired) * 100, 1) if (decided + expired) else None,
            "avg_pnl": round(sum(resolved) / len(resolved), 1) if resolved else None,
        }

    sig_rows = list(
        TradeSignal.objects.filter(generated_at__gte=cutoff, direction__in=["CE", "PE"])
        .values("id", "generated_at", "index", "direction", "strike", "entry_lo", "entry_hi",
                "target1", "stop_loss", "outcome", "pnl_pct", "confidence", "strategy_source")
    )
    signals = _signal_block(sig_rows)

    by_engine = defaultdict(list)
    by_index = defaultdict(list)
    for r in sig_rows:
        by_engine[(r["strategy_source"] or "TREND").upper()].append(r)
        by_index[r["index"]].append(r)
    engine_stats = []
    for src, rows in by_engine.items():
        w = get_engine_weight(src)
        engine_stats.append({
            "source": src, "label": source_label(src), **_signal_block(rows),
            "weight": w.get("weight", 1.0), "blocked": float(w.get("weight", 1.0)) <= 0,
        })
    engine_stats.sort(key=lambda e: -e["fired"])
    index_stats = [{"index": idx, **_signal_block(by_index.get(idx, []))}
                   for idx in ("NIFTY", "SENSEX", "BANKNIFTY")]

    recent_signals = []
    for r in sorted(sig_rows, key=lambda x: x["generated_at"], reverse=True)[:50]:
        recent_signals.append({
            "date": r["generated_at"].astimezone(ist).strftime("%d %b %H:%M"),
            "index": r["index"], "direction": r["direction"], "strike": r["strike"],
            "engine": source_label(r["strategy_source"]),
            "entry": f"{r['entry_lo']:.1f}–{r['entry_hi']:.1f}" if r["entry_lo"] and r["entry_hi"] else "—",
            "target1": r["target1"], "stop_loss": r["stop_loss"],
            "confidence": r["confidence"] or "—",
            "outcome_css": _sg_outcome_view(r["outcome"], r["pnl_pct"])[1] if r["outcome"] == "EXPIRED" else OUTCOME_CSS.get(r["outcome"], "neut"),
            "outcome_label": _sg_outcome_view(r["outcome"], r["pnl_pct"])[0] if r["outcome"] == "EXPIRED" else OUTCOME_LABEL.get(r["outcome"], r["outcome"] or "—"),
            "pnl_pct": round(r["pnl_pct"], 1) if r["pnl_pct"] is not None else None,
        })

    # ── Per user: LIVE (real money) and PAPER kept apart, period-filtered ──
    sub_map = _subscription_map()
    trades_by_user = defaultdict(list)
    for t in AutoTrade.objects.filter(status="CLOSED", closed_at__gte=cutoff).only(
        "user_id", "paper_trade", "pnl", "net_pnl", "brokerage", "taxes", "entry_price", "quantity"
    ):
        trades_by_user[t.user_id].append(t)
    open_by_user = defaultdict(int)
    for uid in AutoTrade.objects.filter(status="OPEN").values_list("user_id", flat=True):
        open_by_user[uid] += 1

    def _money(trades):
        pnl = sum(float(t.pnl or 0) for t in trades)
        invested = sum(float(t.entry_price or 0) * (t.quantity or 0) for t in trades)
        return {
            "trades": len(trades),
            "wins": sum(1 for t in trades if float(t.pnl or 0) > 0),
            "losses": sum(1 for t in trades if float(t.pnl or 0) < 0),
            "invested": round(invested, 2),
            "received": round(invested + pnl, 2),
            "pnl": round(pnl, 2),
            "net": round(sum(t.net_pnl_value() for t in trades), 2),
            "charges": round(pnl - sum(t.net_pnl_value() for t in trades), 2),
        }

    user_pnl = []
    for prof in AutoTradeProfile.objects.select_related("user").filter(user__is_active=True):
        u = prof.user
        trades = trades_by_user.get(u.id, [])
        live = _money([t for t in trades if not t.paper_trade])
        paper = _money([t for t in trades if t.paper_trade])
        conn = connected_brokers(prof)
        sub = sub_map.get(u.id)
        user_pnl.append({
            "email": u.email or u.username,
            "username": u.username,
            "plan": "admin" if (u.is_superuser or u.is_staff) and not sub else (sub.plan if sub else "free"),
            "mode": "LIVE" if not prof.paper_mode else "Paper",
            "broker": broker_label(conn[0]) if conn else "—",
            "enabled": prof.enabled,
            "open": open_by_user.get(u.id, 0),
            "live": live,
            "paper": paper,
        })
    user_pnl.sort(key=lambda r: (-abs(r["live"]["pnl"]), -r["paper"]["trades"]))

    totals = {
        "live": _money([t for ts in trades_by_user.values() for t in ts if not t.paper_trade]),
        "paper": _money([t for ts in trades_by_user.values() for t in ts if t.paper_trade]),
        "live_users": sum(1 for r in user_pnl if r["mode"] == "LIVE"),
        "users": len(user_pnl),
    }

    return render(
        request,
        "accounts/admin_pnl.html",
        {
            "active_nav": "admin_pnl",
            "days": days,
            "signals": signals,
            "engine_stats": engine_stats,
            "index_stats": index_stats,
            "recent_signals": recent_signals,
            "user_pnl": user_pnl,
            "totals": totals,
            "sub": None,
        },
    )


# ── Trade Journal ─────────────────────────────────────────────────────────────

@login_required
def journal_list(request):
    """Trade Journal — list all entries + quick-add form."""
    from .models import TradeJournalEntry, TradeSignal

    user = request.user
    entries = TradeJournalEntry.objects.filter(user=user).select_related("signal")[:50]

    # Recent resolved signals without a journal entry (suggest tagging)
    tagged_signal_ids = set(e.signal_id for e in entries if e.signal_id)
    recent_untagged = (
        TradeSignal.objects.exclude(outcome="PENDING")
        .exclude(id__in=tagged_signal_ids)
        .order_by("-generated_at")[:5]
    )

    return render(request, "accounts/journal.html", {
        "entries": entries,
        "untagged": recent_untagged,
        "mood_choices": TradeJournalEntry.MOOD_CHOICES,
        "tag_choices": TradeJournalEntry.TAG_CHOICES,
        "active_nav": "journal",
    })


@login_required
def journal_create(request):
    """Create or update a journal entry for a signal."""
    from .models import TradeJournalEntry, TradeSignal
    import json

    if request.method != "POST":
        from django.http import HttpResponseNotAllowed
        return HttpResponseNotAllowed(["POST"])

    user = request.user
    signal_id = request.POST.get("signal_id")
    signal = None
    if signal_id:
        try:
            signal = TradeSignal.objects.get(id=signal_id, user=user)
        except TradeSignal.DoesNotExist:
            pass

    # Get or create entry for this signal (prevent duplicates)
    if signal:
        entry, _ = TradeJournalEntry.objects.get_or_create(user=user, signal=signal)
    else:
        entry = TradeJournalEntry(user=user)

    entry.entry_reason = request.POST.get("entry_reason", "").strip()
    entry.exit_reason = request.POST.get("exit_reason", "").strip()
    entry.lessons = request.POST.get("lessons", "").strip()
    entry.mood = request.POST.get("mood", "")
    entry.tags = request.POST.getlist("tags")
    rating_raw = request.POST.get("rating", "")
    entry.rating = int(rating_raw) if rating_raw.isdigit() and 1 <= int(rating_raw) <= 5 else None
    entry.save()

    if request.headers.get("x-requested-with") == "XMLHttpRequest":
        from django.http import JsonResponse
        return JsonResponse({"ok": True, "id": entry.id})

    from django.contrib import messages
    messages.success(request, "Journal entry saved.")
    return redirect("accounts:journal")


@login_required
def journal_delete(request, entry_id):
    """Delete a journal entry."""
    from .models import TradeJournalEntry
    from django.http import JsonResponse

    try:
        entry = TradeJournalEntry.objects.get(id=entry_id, user=request.user)
        entry.delete()
        return JsonResponse({"ok": True})
    except TradeJournalEntry.DoesNotExist:
        return JsonResponse({"ok": False, "error": "Not found"}, status=404)


@login_required
def events_calendar(request):
    """Events & Earnings Calendar — upcoming high-impact market events."""
    from .models import MarketEvent
    import datetime

    today = timezone.now().date()
    # Month offset from the current month; a malformed value used to 500 and a
    # huge one looped once per month — fall back to 0 and clamp to ±24.
    try:
        month_offset = max(-24, min(24, int(request.GET.get("month", 0))))
    except (TypeError, ValueError):
        month_offset = 0
    view_date = today.replace(day=1)
    if month_offset > 0:
        for _ in range(month_offset):
            view_date = (view_date.replace(day=28) + datetime.timedelta(days=4)).replace(day=1)
    elif month_offset < 0:
        for _ in range(abs(month_offset)):
            view_date = (view_date - datetime.timedelta(days=1)).replace(day=1)

    month_end = (view_date.replace(day=28) + datetime.timedelta(days=4)).replace(day=1) - datetime.timedelta(days=1)
    events = MarketEvent.objects.filter(date__range=[view_date, month_end]).order_by("date")

    upcoming_7d = MarketEvent.objects.filter(date__range=[today, today + datetime.timedelta(days=7)]).order_by("date")

    events_by_date = {}
    for e in events:
        key = e.date.strftime("%Y-%m-%d")
        if key not in events_by_date:
            events_by_date[key] = []
        events_by_date[key].append(e)

    # Build calendar weeks for template
    import calendar as _cal
    cal = _cal.Calendar(firstweekday=0)
    weeks = cal.monthdayscalendar(view_date.year, view_date.month)

    # ── Algo layer ────────────────────────────────────────────────────────
    # What the AUTO engine does on each event day (buyer_protection.event_gate_status):
    #   HIGH   → automated entries (and War Room live orders) blocked all day
    #   MEDIUM → not blocked. No live confidence penalty: the event penalty in
    #            accounts/signal_engine._compute_signal is not on the live path
    #            (master_signal_engine) — 2026-10-14 audit; the page said otherwise.
    #   LOW    → no algo impact
    def _algo_action(ev):
        if ev.severity == "HIGH":
            return "AUTO BLOCKED", "blocked", "Auto engine takes no fresh entries this day"
        if ev.severity == "MEDIUM":
            return "CAUTION", "penalty", "Not blocked — the engine applies no event penalty; expect volatility"
        return "NO IMPACT", "normal", "No algo behaviour change"

    # Materialize first: annotating a queryset's instances is lost when the
    # template iterates it again (fresh query → fresh instances).
    events = list(events)
    upcoming_7d = list(upcoming_7d)
    for ev in events + upcoming_7d:
        ev.algo_label, ev.algo_css, ev.algo_tip = _algo_action(ev)

    next_blackout = (
        MarketEvent.objects.filter(date__gte=today, severity="HIGH")
        .order_by("date")
        .first()
    )
    today_blocked = MarketEvent.objects.filter(date=today, severity="HIGH").exists()
    today_penalty = (
        not today_blocked
        and MarketEvent.objects.filter(date=today, severity="MEDIUM").exists()
    )

    # Weekly 0DTE days in the viewed month (NIFTY Tue, SENSEX Thu) — holiday-
    # adjusted: an expiry on an exchange holiday moves to the previous trading
    # day (20 Oct 2026 Dussehra → NIFTY expires Mon 19 Oct). Holidays are shown.
    _days_in_month = _cal.monthrange(view_date.year, view_date.month)[1]
    zdte_tuesdays = set()
    zdte_thursdays = set()
    market_holidays = {}
    try:
        from marketdata.expiry_calendar import next_expiry as _next_exp
        from marketdata.holidays import holiday_name as _hol_name
    except Exception:
        _next_exp = _hol_name = None
    for d in range(1, _days_in_month + 1):
        dd = datetime.date(view_date.year, view_date.month, d)
        wd = dd.weekday()
        if _next_exp is None:
            if wd == 1:
                zdte_tuesdays.add(d)
            elif wd == 3:
                zdte_thursdays.add(d)
            continue
        if wd >= 5:
            continue
        try:
            _hn = _hol_name(dd)
            if _hn:
                market_holidays[d] = _hn
                continue
            if _next_exp("NIFTY", today=dd) == dd:
                zdte_tuesdays.add(d)
            if _next_exp("SENSEX", today=dd) == dd:
                zdte_thursdays.add(d)
        except Exception:
            pass

    context = {
        "active_nav": "events_calendar",
        "page_title": "Events Calendar",
        "view_date": view_date,
        "month_offset": month_offset,
        "events_by_date": events_by_date,
        "weeks": weeks,
        "upcoming_7d": upcoming_7d,
        "today": today,
        "events": events,
        "next_blackout": next_blackout,
        "today_blocked": today_blocked,
        "today_penalty": today_penalty,
        "zdte_tuesdays": zdte_tuesdays,
        "zdte_thursdays": zdte_thursdays,
        "market_holidays": market_holidays,
    }
    return render(request, "accounts/events_calendar.html", context)


def api_events(request):
    """Public JSON endpoint for upcoming events (used by daily setup widget)."""
    from .models import MarketEvent
    from django.http import JsonResponse
    import datetime

    days = min(int(request.GET.get("days", 14)), 60)
    today = timezone.now().date()
    events = MarketEvent.objects.filter(date__range=[today, today + datetime.timedelta(days=days)]).order_by("date")
    data = [
        {
            "date": e.date.strftime("%Y-%m-%d"),
            "date_display": e.date.strftime("%d %b"),
            "title": e.title,
            "event_type": e.event_type,
            "severity": e.severity,
            "expected_bias": e.expected_bias,
            "days_away": (e.date - today).days,
        }
        for e in events
    ]
    return JsonResponse({"events": data, "count": len(data)})


# ── Referral System ────────────────────────────────────────────────────────────

def _apply_referral_code(new_user, code: str):
    """
    Called at registration when a referral code is present.
    Awards ₹50 credit to the referrer and records the signup.
    """
    from accounts.models import ReferralCode, ReferralSignup
    try:
        ref = ReferralCode.objects.select_related("user").get(code=code)
        if ref.user == new_user:
            return  # can't refer yourself
        ReferralSignup.objects.get_or_create(
            referred=new_user,
            defaults={"referrer": ref.user, "code_used": code, "credit_awarded": 50},
        )
        ref.credit_balance += 50
        ref.save(update_fields=["credit_balance"])
    except ReferralCode.DoesNotExist:
        pass  # invalid code — silently ignore
    except Exception:
        pass


@login_required
def referral_dashboard(request):
    """GET /referral/ — show user's referral code + credits + invited list."""
    from accounts.models import ReferralCode, ReferralSignup
    ref, _ = ReferralCode.objects.get_or_create(user=request.user)
    signups = ReferralSignup.objects.filter(referrer=request.user).select_related("referred").order_by("-created_at")[:20]
    base_url = request.build_absolute_uri("/register/") + f"?ref={ref.code}"
    return JsonResponse({
        "code": ref.code,
        "credit_balance": ref.credit_balance,
        "share_link": base_url,
        "total_referrals": signups.count(),
        "referrals": [
            {
                "username": s.referred.username,
                "joined": s.created_at.strftime("%Y-%m-%d"),
                "credit_awarded": s.credit_awarded,
            }
            for s in signups
        ],
    })


@require_GET
def referral_code_validate(request, code):
    """GET /referral/validate/<code>/ — public endpoint to check if a code is valid."""
    from accounts.models import ReferralCode
    try:
        ref = ReferralCode.objects.select_related("user").get(code=code.upper())
        return JsonResponse({
            "valid": True,
            "referrer": ref.user.first_name or ref.user.username,
        })
    except ReferralCode.DoesNotExist:
        return JsonResponse({"valid": False}, status=404)


@require_GET
def coupon_validate(request):
    """
    GET /accounts/coupon/validate/?code=PROMO50&plan=monthly

    Returns discount info so the frontend can show the discounted price
    before creating the Razorpay order. Does NOT consume the coupon — that
    happens inside razorpay_subscribe when the order is created.
    """
    from accounts.models import Coupon

    code = request.GET.get("code", "").strip().upper()
    plan = request.GET.get("plan", "monthly")

    if not code:
        return JsonResponse({"valid": False, "error": "No code provided"}, status=400)

    try:
        coupon = Coupon.objects.get(code=code)
    except Coupon.DoesNotExist:
        return JsonResponse({"valid": False, "error": "Invalid promo code"}, status=404)

    if not coupon.is_valid:
        return JsonResponse({"valid": False, "error": "Code is expired or used up"}, status=400)

    if not coupon.applies_to_plan(plan):
        return JsonResponse({"valid": False, "error": f"Code not valid for {plan} plan"}, status=400)

    # Recurring plans can't be discounted (Razorpay subscription bills the
    # full PLAN price — see razorpay_subscribe). Kept in lockstep with the
    # subscribe view so validate() and subscribe() never disagree.
    if plan != "lifetime":
        return JsonResponse(
            {"valid": False, "error": "Coupons apply only to the Lifetime plan."},
            status=400,
        )

    original_paise = PLAN_PRICES.get(plan, 0)
    discount_paise = coupon.compute_discount_paise(original_paise)
    final_paise = original_paise - discount_paise

    return JsonResponse({
        "valid": True,
        "code": coupon.code,
        "discount_type": coupon.discount_type,
        "discount_value": str(coupon.discount_value),
        "original_price": original_paise // 100,
        "discount_amount": discount_paise // 100,
        "final_price": final_paise // 100,
        "savings_pct": round(discount_paise / original_paise * 100, 1) if original_paise else 0,
    })


# ── Outbound Webhooks ─────────────────────────────────────────────────────────

@login_required
def webhooks_page(request):
    """GET /webhooks/ — list all outbound webhooks for the current user."""
    from accounts.models import OutboundWebhook
    hooks = OutboundWebhook.objects.filter(user=request.user)
    return render(request, "accounts/webhooks.html", {
        "hooks": hooks,
        "active_nav": "profile",
        "supported_events": OutboundWebhook.SUPPORTED_EVENTS,
    })


@login_required
def webhook_save(request):
    """POST /webhooks/save/ — create or update a webhook."""
    if request.method != "POST":
        from django.http import HttpResponseNotAllowed
        return HttpResponseNotAllowed(["POST"])

    from accounts.models import OutboundWebhook
    from accounts.telegram_access import is_entitled
    from django.contrib import messages

    if not is_entitled(request.user):
        messages.error(request, "Webhooks are part of the paid plans. Upgrade to stream signals to your own systems.")
        return redirect("accounts:webhooks")

    wh_id  = request.POST.get("webhook_id")
    name   = request.POST.get("name", "").strip()[:80]
    url    = request.POST.get("url", "").strip()[:500]
    secret = request.POST.get("secret", "").strip()[:64]
    events = ",".join(
        e.strip() for e in request.POST.getlist("events")
        if e.strip() in OutboundWebhook.SUPPORTED_EVENTS
    ) or "signal.new"
    is_active = request.POST.get("is_active") == "on"

    if not name or not url or not url.startswith("https://"):
        messages.error(request, "Webhook URL must start with https://")
        return redirect("accounts:webhooks")

    if wh_id:
        OutboundWebhook.objects.filter(pk=wh_id, user=request.user).update(
            name=name, url=url, secret=secret, events=events, is_active=is_active,
        )
        messages.success(request, f"Webhook '{name}' updated.")
    else:
        OutboundWebhook.objects.create(
            user=request.user, name=name, url=url, secret=secret,
            events=events, is_active=is_active,
        )
        messages.success(request, f"Webhook '{name}' created.")

    return redirect("accounts:webhooks")


@login_required
def webhook_delete(request, wh_id: int):
    """POST /webhooks/<id>/delete/ — soft-delete (mark inactive) a webhook."""
    from accounts.models import OutboundWebhook
    from django.contrib import messages
    OutboundWebhook.objects.filter(pk=wh_id, user=request.user).delete()
    messages.success(request, "Webhook deleted.")
    return redirect("accounts:webhooks")


@login_required
def webhook_test(request, wh_id: int):
    """POST /webhooks/<id>/test/ — fire a test ping to the webhook URL."""
    from accounts.models import OutboundWebhook
    from accounts.tasks import deliver_webhook
    from django.http import JsonResponse

    try:
        wh = OutboundWebhook.objects.get(pk=wh_id, user=request.user)
    except OutboundWebhook.DoesNotExist:
        return JsonResponse({"ok": False, "error": "Not found"}, status=404)

    result = deliver_webhook(
        wh.pk, "test.ping", {"message": "StrykeX webhook test ping"}
    )
    return JsonResponse({"ok": result.get("ok", False), "status": result.get("status")})


def _public_track_record():
    """Official-call results since TRACKING_START for the landing page."""
    from accounts.track_record import public_track_record

    return public_track_record()
