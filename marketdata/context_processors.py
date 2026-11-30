"""Global context processor — injects market session into every template."""

from .market_utils import get_market_session


def market_session(request):
    """Adds `market_session` dict to every template context."""
    try:
        ms = dict(get_market_session())
        if not ms.get("is_live"):
            # Which close the page's prices come from (off-hours labels)
            try:
                import datetime as _d

                import pytz

                from marketdata.engine_bias_context import last_session

                now = _d.datetime.now(pytz.timezone("Asia/Kolkata"))
                sess = last_session(now)
                ms["data_asof"] = "today's close" if sess == now.date() else f"{sess:%a %d %b} close"
            except Exception:
                ms["data_asof"] = "last close"
        return {"market_session": ms}
    except Exception:
        return {
            "market_session": {
                "status": "CLOSED",
                "label": "Market Closed",
                "emoji": "🔴",
                "color": "--red",
                "reason": "",
                "is_live": False,
                "session_pct": 0,
            }
        }


def upstox_status(request):
    """Injects upstox_authenticated + data_source_label into every template."""
    try:
        from optionchain.upstox import is_authenticated

        auth = is_authenticated()
        if auth:
            from optionchain.data_cache import get as _dc_get

            _src = (_dc_get("NIFTY") or {}).get("source", "upstox")
            label = (
                "UPSTOX LIVE"
                if _src == "upstox"
                else "ANGEL ONE" if _src == "angelone" else "SYNTHETIC"
            )
        else:
            label = "SYNTHETIC"
        return {
            "upstox_authenticated": auth,
            "data_source_label": label,
        }
    except Exception:
        return {"upstox_authenticated": False, "data_source_label": "UNKNOWN"}


def header_global(request):
    """Injects hdr_global (US market snapshot) for the header GLOBAL MARKETS chip.

    Reads the shared `global_markets_v4` cache written by
    marketdata.views._fetch_global_markets() (5-min TTL, refreshed on the
    war-room page load + Celery tick), so this never hits the network here.
    """
    try:
        from django.core.cache import cache
        gm = cache.get("global_markets_v4") or {}
        since = _global_since_india_close(cache)
        if since:
            gm = dict(gm, **since)
        if gm.get("dow") or gm.get("sp500") or gm.get("nasdaq") or since:
            return {"hdr_global": gm}
        return {"hdr_global": {}}
    except Exception:
        return {"hdr_global": {}}


# Average global risk move since India's close that makes the header say
# bullish / bearish: 0.4 % ≈ an implied NIFTY gap of 0.2 % (GAP_BETA 0.5) —
# the News page's own gap-cue threshold (news_since_close.GAP_CUE_PCT).
GLOBAL_SINCE_CLOSE_PCT = 0.4


def _global_since_india_close(cache, now=None):
    """Outside market hours: what global markets did since India's close.

    16 Oct 06:50: the chip said "mixed −0.09%" (US futures vs their own
    settle) while S&P/Nasdaq/Dow futures were +0.55/+0.70/+0.87% and the
    Nikkei +1.74% since India's close — the News page read +0.48% implied
    open. Reads the overnight monitor's cached moves only; never fetches.
    """
    from marketdata.overnight_monitor import CUES, IST, last_india_close

    import datetime as _dt

    now = now or _dt.datetime.now(IST)
    try:
        from marketdata.holidays import is_trading_day

        in_session = is_trading_day(now.date()) and _dt.time(9, 15) <= now.time() <= _dt.time(15, 30)
    except Exception:
        in_session = False
    if in_session:
        return None
    close_ts = last_india_close(now)
    moves = cache.get(f"overnight_moves:v4:{close_ts:%Y%m%d}") or {}
    risk = [(name, moves[t]["pct"]) for name, t, kind in CUES
            if kind == "risk" and moves.get(t, {}).get("moved")]
    if not risk:
        return None
    avg = round(sum(p for _, p in risk) / len(risk), 2)
    bias = "BULLISH" if avg >= GLOBAL_SINCE_CLOSE_PCT else "BEARISH" if avg <= -GLOBAL_SINCE_CLOSE_PCT else "MIXED"
    parts = [f"{name} {p:+.2f}%" for name, p in risk]
    crude = moves.get("CL=F", {})
    if crude.get("moved") and crude.get("pct") is not None:
        parts.append(f"crude {crude['pct']:+.2f}%")
    return {"global_bias": bias, "global_bias_pct": avg, "since_close": True,
            "since_label": close_ts.strftime("%a %d %b %H:%M"), "since_text": " · ".join(parts)}


def header_ticker(request):
    """Injects hdr_nifty / hdr_sensex dicts for instant header chip rendering."""
    try:
        from optionchain.data_cache import get as _dc_get

        out = {}
        for idx in ("NIFTY", "BANKNIFTY", "SENSEX"):
            data = _dc_get(idx) or {}
            if idx == "NIFTY":
                # Value only for a current reading; otherwise status + "N/A".
                from optionchain import vix as _vixmod

                _vf = _vixmod.display_fields(_vixmod.from_payload(data))
                if _vf["vix_status"] == _vixmod.AVAILABLE:
                    out["hdr_vix"] = round(float(_vf["vix"]), 2)
                out["hdr_vix_status"] = _vf["vix_status"]
                out["hdr_vix_label"] = _vixmod.status_label(_vf)
                # Last close for the after-hours header ("14.03 · close"); the
                # header shows it only outside the session, labelled as the close.
                if _vf["vix_status"] == _vixmod.STALE and _vf.get("vix_last"):
                    out["hdr_vix_close"] = round(float(_vf["vix_last"]), 2)
                    out["hdr_vix_close_at"] = _vf.get("vix_observed_ist") or ""
            spot = data.get("spot") or data.get("ltp")
            prev = data.get("prev_close") or data.get("close")
            if spot:
                pct = round((spot - prev) / prev * 100, 2) if prev else 0
                out[f"hdr_{idx.lower()}"] = {
                    "spot": round(spot, 2),
                    "pct": pct,
                    "chg": round(spot - prev, 2) if prev else 0,
                    "prev_close": round(prev, 2) if prev else None,
                }
        return out
    except Exception:
        return {}


_LOCKED_NAV = [
    "Trade Terminal",
    "Option Chain",
    "Signal Log",
    "Swing Brief",
    "Risk Gauge",
    "Stock Scanner",
    "Sniper Levels",
    "Index Pulse",
    "P&L Book",
    "AutoTrade",
    "Algo Vault",
    "News Flow",
    "Market Intel",
    "Candle Scanner",
    "Reversal Signals",
    "Strategy Lab",
    "Price Alerts",
    "Broker Setup",
    "Subscription",
]


def demo_user(request):
    """Injects is_demo flag — demo account sees only Daily Setup."""
    is_demo = request.user.is_authenticated and request.user.username == "demo"
    from django.conf import settings

    return {
        "is_demo": is_demo,
        "locked_nav_items": _LOCKED_NAV if is_demo else [],
        # Option-buyer focus: hides futures / fund-manager menu entries.
        "buyer_focus": getattr(settings, "BUYER_FOCUS", True),
    }


# Header chip counts only market-moving stories. Impact < 30 is noise, recaps,
# opinion, stock-pick lists (news-review rubric) — 18 Oct those were 44 of 112
# counted stories and swamped the ▲/▼ tally. The News page feed still lists them.
HEADER_NEWS_MIN_IMPACT = 30


def news_counts(request):
    """Injects news_counts {bull, bear, neutral, total} for the header NEWS chip.

    Reads the shared cached news bundle (written by news_engine with a TTL), so
    this never re-fetches RSS feeds on ordinary page loads.
    """
    total = None
    try:
        from marketdata.news_engine import get_news_intelligence

        b = get_news_intelligence()
        s = b.get("sentiment") or {}
        # Same numbers as the News page: Claude's reads applied (news_verdict).
        # Cached per bundle refresh + verdict submit, so a page load stays cheap.
        try:
            from django.core.cache import cache

            from marketdata.news_verdict import generation, overlay

            ck = f"news_counts:claude:v5:{b.get('last_updated')}:{generation()}"
            hit = cache.get(ck)
            if hit is None:
                from marketdata.news_engine import _compute_sentiment

                # Same feed as the News page: live + stored stories still in effect
                from marketdata.news_effect import display_feed

                merged, active = display_feed(b.get("articles") or [])
                moving = [a for a in active if a.get("is_market_relevant", True)
                          and (a.get("impact") or 0) >= HEADER_NEWS_MIN_IMPACT]
                hit = dict(_compute_sentiment(moving), header_total=len(moving)) if merged else {}
                cache.set(ck, hit, 300)
            s = hit or s
            total = (hit or {}).get("header_total")
        except Exception:
            pass
        return {
            "news_counts": {
                "bull": int(s.get("bull_count") or 0),
                "bear": int(s.get("bear_count") or 0),
                "neutral": int(s.get("neutral_count") or 0),
                "total": int(total if total is not None else (b.get("total_count") or s.get("total") or 0)),
            }
        }
    except Exception:
        return {"news_counts": {"bull": 0, "bear": 0, "neutral": 0, "total": 0}}


def risk_agreement(request):
    """Injects risk_agreed bool and daily_modal_data so base_trading.html can show modals."""
    if not request.user.is_authenticated:
        return {"risk_agreed": True, "show_daily_modal": False}
    try:
        risk_agreed = bool(request.user.profile.risk_agreed_at)
    except Exception:
        risk_agreed = True

    # Daily trading modal DISABLED (2026-07-10): it preached MANUAL-trading
    # discipline ("don't scan charts yourself", "trade 9:30-11:30 only") on
    # what is now an algo-first platform, and it blocked whatever page the
    # user landed on first each day. Template block still exists behind
    # show_daily_modal if a rewritten algo-focused briefing is ever wanted.
    show_daily_modal = False

    daily_rules = [
        {"icon": "🎯", "title": "One trade per signal", "body": "Wait for the War Room signal. Don't scan charts yourself and override it. One planned trade beats three impulsive ones."},
        {"icon": "⏰", "title": "Trade 9:30–11:30 AM only", "body": "The best F&O setups happen in the first 2 hours. Avoid the choppy 12–2 PM window. Evening trades after 2:30 PM decay fast."},
        {"icon": "🛑", "title": "Respect your SL — always", "body": "SL is pre-decided, not emotional. Enter with a stop-loss ORDER already placed. Never 'hope' a trade recovers."},
        {"icon": "🏆", "title": "Book T1 when it hits", "body": "When price hits Target 1, sell at least 50%. Let the rest ride with trailing SL. Don't wait for T2 with full position."},
        {"icon": "📵", "title": "No trading on result/event days", "body": "During quarterly results or budget days, IV spikes unpredictably. Avoid naked option buying. Sit out or use spreads."},
        {"icon": "📓", "title": "Journal every trade", "body": "Open Trade Journal after every trade. Record entry/exit reason and emotion. Patterns in losses reveal edge improvements."},
    ]
    return {"risk_agreed": risk_agreed, "show_daily_modal": show_daily_modal, "daily_rules": daily_rules}


def live_ai_shadow(request):
    """Injects live_ai_shadow_enabled into every template (nav/panel gating).

    Read-only state of the feature flag — never triggers analysis itself.
    """
    try:
        from marketdata.live_ai_shadow import is_enabled

        return {"live_ai_shadow_enabled": is_enabled()}
    except Exception:
        return {"live_ai_shadow_enabled": False}
