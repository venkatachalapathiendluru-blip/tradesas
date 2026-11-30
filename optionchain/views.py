# optionchain/views.py
import math
import datetime
from django.shortcuts import render
from django.http import JsonResponse
from django.contrib.auth.decorators import login_required
from django.views.decorators.csrf import ensure_csrf_cookie
from accounts.decorators import pro_required, preview_for_non_pro
from .services import fetch_option_chain, STEP_MAP, _expiry_list



def _oc_vix_info(direct, cached):
    """VIX card fields (optionchain.vix): value text or 'N/A', status, source,
    time, and the card's existing bands (>22 elevated, <14 low) only for a
    current reading."""
    from optionchain import vix as _vixmod

    r = direct if direct is not None and direct.status() == _vixmod.AVAILABLE else _vixmod.best_reading(cached)
    f = _vixmod.display_fields(r)
    f["status_label"] = _vixmod.status_label(f)
    f["tone"] = _vixmod.tone(f["vix"], f["vix_status"], low_below=14, high_above=22)
    return f

def _normalize(val, min_val, max_val):
    if max_val == min_val:
        return 50.0
    return round(float(val - min_val) / float(max_val - min_val) * 100, 2)


def _percentile(sorted_list, p):
    if not sorted_list:
        return 0
    k = (len(sorted_list) - 1) * (p / 100.0)
    f, c = math.floor(k), math.ceil(k)
    if f == c:
        return sorted_list[int(k)]
    return sorted_list[int(f)] * (c - k) + sorted_list[int(c)] * (k - f)


def _cache_to_option_data(chain_map: dict, expiry: str) -> list:
    """Convert data_cache chain_map dict → option_data list for the view."""
    try:
        exp_date = datetime.datetime.strptime(expiry, "%d-%b-%Y").date()
        dte = max((exp_date - datetime.date.today()).days, 0)
    except Exception:
        dte = 0
    rows = []
    for k, v in chain_map.items():
        rows.append(
            {
                "strikePrice": float(k),
                "call_ltp": v.get("ce", 0),
                "call_oi": v.get("ce_oi", 0),
                "call_iv": v.get("ce_iv", 0),
                "put_ltp": v.get("pe", 0),
                "put_oi": v.get("pe_oi", 0),
                "put_iv": v.get("put_iv", 0),
                "call_volume": v.get("call_vol", 0),
                "put_volume": v.get("put_vol", 0),
                "call_bid": v.get("call_bid", 0),
                "call_ask": v.get("call_ask", 0),
                "put_bid": v.get("put_bid", 0),
                "put_ask": v.get("put_ask", 0),
                "straddle": v.get("straddle", 0),
                "ce_delta": v.get("ce_delta", 0),
                "pe_delta": v.get("pe_delta", 0),
                "gamma": v.get("gamma", 0),
                "ce_theta": v.get("ce_theta", 0),
                "pe_theta": v.get("pe_theta", 0),
                "vega": v.get("vega", 0),
                "dte": dte,
            }
        )
    return rows


_CALL_RESULT = {"WIN_T2": "T2 hit", "WIN_T1": "T1 hit", "LOSS": "Stopped out",
                "PENDING": "Open", "EXPIRED": "Closed at exit"}


def _today_call_status(index, now=None):
    """Today's official calls for ``index`` and why the card shows no trade.

    {"open_call": TradeSignal|None, "calls": [...], "headline": str, "detail": str}.
    Display only; never fails the page.
    """
    import pytz
    from django.utils import timezone

    ist = pytz.timezone("Asia/Kolkata")
    now = (now or timezone.now()).astimezone(ist)
    out = {"open_call": None, "calls": [], "headline": "", "detail": ""}
    try:
        from accounts.models import TradeSignal
        from accounts.official_call import official_ids

        sigs = list(TradeSignal.objects.filter(
            index=index, direction__in=["CE", "PE"], generated_at__date=now.date(),
            generated_at__lte=now))
        ids = official_ids(sigs)
        for s in sorted((s for s in sigs if s.id in ids), key=lambda r: r.generated_at):
            # outcome as of ``now`` (a later resolution is not known yet)
            outcome = s.outcome if s.resolved_at and s.resolved_at <= now else "PENDING"
            if outcome == "PENDING":
                out["open_call"] = s
            out["calls"].append({
                "time": s.generated_at.astimezone(ist).strftime("%H:%M"),
                "side": s.direction,
                "strike": s.strike,
                "result": _CALL_RESULT.get(outcome, outcome),
                "css": ("win" if outcome in ("WIN_T1", "WIN_T2") else
                        "loss" if outcome == "LOSS" else "open" if outcome == "PENDING" else "flat"),
                "pnl_pct": s.pnl_pct if outcome != "PENDING" else None,
            })
    except Exception:
        pass

    try:
        from marketdata.holidays import is_trading_day
        trading_day = is_trading_day(now.date())
    except Exception:
        trading_day = now.weekday() < 5
    hm = (now.hour, now.minute)
    last = out["calls"][-1] if out["calls"] else None
    if not trading_day:
        out["headline"], out["detail"] = "Market closed today", "Calls start on the next trading day after 09:55."
    elif hm < (9, 15):
        out["headline"], out["detail"] = "Pre-open", "Calls start after 09:55 — the first 40 minutes are too noisy to trade."
    elif hm < (9, 55):
        out["headline"], out["detail"] = "Opening window", "No calls before 09:55 — opening moves reverse too often (21 Oct: 1 win, 5 losses)."
    elif hm >= (15, 30):
        out["headline"] = "Market closed"
        out["detail"] = "Next calls tomorrow after 09:55." if out["calls"] else "No call was made today."
    elif last:
        out["headline"] = f"Last call: BUY {last['side']} {last['strike']} — {last['result']}"
        out["detail"] = "Don't chase the old call. Wait for the next one — engines check every 5 minutes."
    else:
        out["headline"], out["detail"] = "No call yet today", "Engines check every 5 minutes; a call appears here when one fires."
    return out


@login_required
@ensure_csrf_cookie
def option_chain(request):
    selected_expiry = request.GET.get("expiry")
    index = request.GET.get("index", "NIFTY").upper()
    if index not in ("NIFTY", "SENSEX", "BANKNIFTY"):
        index = "NIFTY"

    # Validate expiry against the index's valid expiry list.
    # If the passed expiry doesn't belong to this index, reset it.
    # This prevents carrying NIFTY expiry to SENSEX (different schedules).
    valid_expiries = _expiry_list(index, count=8)
    if selected_expiry and selected_expiry not in valid_expiries:
        selected_expiry = None  # reset to default for this index

    from optionchain import data_cache as _dc
    from optionchain import upstox as _upstox

    _cached = _dc.get(index)
    _target_expiry = selected_expiry or (valid_expiries[0] if valid_expiries else None)
    all_expiries = _expiry_list(index, count=4)
    step = STEP_MAP.get(index, 50)
    option_data = []
    underlying = 0.0
    pcr = 0.0
    max_pain = 0
    vix = 0.0
    note = ""

    # ── 1. Try Upstox direct API (best data: real OI, Greeks, Volume) ──
    _upstox_used = False
    _direct_live_observed_at = None
    _vix_direct = None          # provenance of a VIX read straight from Upstox quotes
    if _upstox.is_authenticated() and _target_expiry:
        try:
            _result = _upstox.fetch_option_chain(index, _target_expiry)
            if _result:
                option_data, underlying, pcr, max_pain = _result
                selected_expiry = _target_expiry
                # Get VIX from Upstox quotes
                _quotes = _upstox.fetch_market_quotes(index)
                if _quotes:
                    vix = float(_quotes.get("vix") or 0)
                    if _quotes.get("vix"):
                        from optionchain import vix as _vixmod_q

                        _vix_direct = _vixmod_q.reading(_quotes.get("vix"), "upstox", _quotes.get("vix_observed_at"))
                    if not underlying:
                        underlying = float(_quotes.get("spot") or 0)
                import datetime as _dt, pytz as _pytz

                _direct_live_observed_at = _dt.datetime.now(_pytz.timezone("Asia/Kolkata")).isoformat()
                _ts = _dt.datetime.now(_pytz.timezone("Asia/Kolkata")).strftime("%H:%M")
                note = f"🟢 Live Upstox data — real OI · Greeks · Volume · {_ts} IST"
                _upstox_used = True
        except Exception as _e:
            import logging as _log

            _log.getLogger(__name__).debug("Upstox direct fetch failed: %s", _e)

    # ── 2. Background thread cache (Angel One / Upstox WS, refreshed every 3s) ──
    if (
        not _upstox_used
        and _cached
        and _cached.get("chain")
        and (not selected_expiry or selected_expiry == _cached.get("expiry"))
    ):
        _expiry = _cached["expiry"]
        option_data = _cache_to_option_data(_cached["chain"], _expiry)
        underlying = _cached.get("spot", 0) or underlying
        pcr = _cached.get("pcr", 0)
        max_pain = _cached.get("max_pain", 0)
        vix = float(_cached.get("vix") or 0)
        _src = _cached.get("source", "cache")
        _ts = _cached.get("ts", "")
        if _src == "upstox":
            note = f"🟢 Live data from Upstox (real OI + Greeks){' · ' + _ts + ' IST' if _ts else ''}"
        elif _src == "angelone":
            note = f"🟢 Live data from Angel One{' · ' + _ts + ' IST' if _ts else ''}"
        else:
            note = f"🟡 Cached data{' · last updated ' + _ts + ' IST' if _ts else ''}"
        selected_expiry = _expiry

    # ── 3. Synthetic chain (Black-Scholes fallback) ──
    if not option_data:
        from optionchain.services import _build_synthetic_chain

        option_data, _spot2, _ae, _pcr2, _mp2, _step2, note = _build_synthetic_chain(
            index, _target_expiry or (valid_expiries[0] if valid_expiries else "")
        )
        if _spot2:
            underlying = _spot2
        if _pcr2:
            pcr = _pcr2
        if _mp2:
            max_pain = _mp2
        all_expiries = _ae or all_expiries
        step = _step2 or step
        if not selected_expiry and valid_expiries:
            selected_expiry = valid_expiries[0]

    # VIX fallback from cache if not set
    if not vix and _cached:
        try:
            vix = float(_cached.get("vix") or 0)
        except Exception:
            vix = 0.0
    # PCR fallback: if synthetic chain returned 0, use cached PCR
    if not pcr and _cached and _cached.get("pcr"):
        pcr = float(_cached["pcr"])

    empty_summary = {
        "max_call_oi": 0,
        "max_put_oi": 0,
        "max_call_oi_strike": 0,
        "max_put_oi_strike": 0,
        "max_call_iv": 0,
        "max_put_iv": 0,
        "diff_oi": 0,
        "diff_iv": 0,
        "atm_straddle": 0,
    }

    if not option_data:
        return render(
            request,
            "optionchain/option_chain.html",
            {
                "active_nav": "chain",
                "options": [],
                "error": "Could not fetch live data. Markets may be closed or NSE API unavailable.",
                "expiries": all_expiries,
                "selected_expiry": selected_expiry,
                "index": index,
                "pcr": 0,
                "max_pain": 0,
                "underlying": 0,
                "vix": 0.0,
                "sentiment": "Unknown",
                "summary": empty_summary,
                "note": note,
            },
        )

    # ── Sort strikes in ascending order (correct option chain display) ────────
    option_data = sorted(option_data, key=lambda x: x["strikePrice"])

    # ── ATM strike (round to nearest step, with epsilon for float imprecision) ─
    atm_strike = round(underlying / step + 1e-9) * step if underlying else 0

    # ── Normalise OI / IV for bar widths ──────────────────────────────────────
    call_oi_list = [r["call_oi"] for r in option_data]
    put_oi_list = [r["put_oi"] for r in option_data]
    call_iv_list = [r["call_iv"] for r in option_data]
    put_iv_list = [r["put_iv"] for r in option_data]

    max_coi = max(call_oi_list) or 1
    max_poi = max(put_oi_list) or 1
    min_coi = min(call_oi_list)
    min_poi = min(put_oi_list)
    max_civ = max(call_iv_list)
    max_piv = max(put_iv_list)
    min_civ = min(call_iv_list)
    min_piv = min(put_iv_list)

    for row in option_data:
        row["call_oi_pct"] = _normalize(row["call_oi"], min_coi, max_coi)
        row["put_oi_pct"] = _normalize(row["put_oi"], min_poi, max_poi)
        row["call_iv_pct"] = _normalize(row["call_iv"], min_civ, max_civ)
        row["put_iv_pct"] = _normalize(row["put_iv"], min_piv, max_piv)
        # ITM classification
        row["ce_itm"] = row["strikePrice"] < underlying  # CE is ITM when K < spot
        row["pe_itm"] = row["strikePrice"] > underlying  # PE is ITM when K > spot
        # Break-even for buyers
        row["ce_breakeven"] = round(row["strikePrice"] + row["call_ltp"], 1)
        row["pe_breakeven"] = round(row["strikePrice"] - row["put_ltp"], 1)

    # ── IV percentiles for trap/spike detection ───────────────────────────────
    civ_sorted = sorted(r["call_iv"] for r in option_data)
    piv_sorted = sorted(r["put_iv"] for r in option_data)
    iv75_call = _percentile(civ_sorted, 75)
    iv75_put = _percentile(piv_sorted, 75)

    # OI of max CE and PE (for resistance/support labels)
    max_ce_row = max(option_data, key=lambda x: x["call_oi"])
    max_pe_row = max(option_data, key=lambda x: x["put_oi"])

    for row in option_data:
        K = row["strikePrice"]
        call_oi = row["call_oi"]
        put_oi = row["put_oi"]
        oi_ratio = call_oi / (put_oi + 1)

        # Trap / wall detection
        if call_oi > 1.5 * (put_oi + 1):
            row["trap_type"] = "resistance_trap"
        elif put_oi > 1.5 * (call_oi + 1):
            row["trap_type"] = "support_trap"
        elif row["call_iv_pct"] > 90 or row["put_iv_pct"] > 90:
            row["trap_type"] = "iv_spike"
        else:
            row["trap_type"] = None

        # Is this the max-OI wall strike?
        row["is_ce_wall"] = K == max_ce_row["strikePrice"]
        row["is_pe_wall"] = K == max_pe_row["strikePrice"]

        # Max pain marker
        row["is_max_pain"] = K == max_pain

        # Safe-trade zone: within 4 strikes of ATM, balanced OI, normal IV
        balanced = 0.8 <= oi_ratio <= 1.25
        iv_ok = (row["call_iv"] <= iv75_call * 1.1) and (
            row["put_iv"] <= iv75_put * 1.1
        )
        row["safe_trade"] = abs(K - atm_strike) <= (step * 4) and balanced and iv_ok

        # ── Actionable signal ─────────────────────────────────────────────────
        dist_steps = abs(K - atm_strike) / step
        if row["call_iv_pct"] > 90 or row["put_iv_pct"] > 90:
            row["suggestion"] = "IV spike — avoid buying; sellers' market."
        elif row["is_ce_wall"] and K > underlying:
            row["suggestion"] = "📛 Max CE wall — strong resistance. Short CE / Buy PE."
        elif row["is_pe_wall"] and K < underlying:
            row["suggestion"] = "🛡 Max PE wall — strong support. Short PE / Buy CE."
        elif call_oi > 2.0 * (put_oi + 1) and K > underlying:
            row["suggestion"] = (
                "Heavy call writing — resistance zone. Sell CE or buy PE."
            )
        elif put_oi > 2.0 * (call_oi + 1) and K < underlying:
            row["suggestion"] = "Heavy put writing — support zone. Sell PE or buy CE."
        elif call_oi > 1.5 * (put_oi + 1) and K > underlying:
            row["suggestion"] = "Call-heavy OI — mild resistance. Consider PE."
        elif put_oi > 1.5 * (call_oi + 1) and K < underlying:
            row["suggestion"] = "Put-heavy OI — mild support. Consider CE."
        elif K == atm_strike:
            row["suggestion"] = "ATM — highest gamma. Best for directional day trades."
        elif row["safe_trade"] and dist_steps <= 2:
            row["suggestion"] = "Balanced OI & IV — safe trade candidate."
        elif dist_steps > 6:
            row["suggestion"] = "Far OTM — speculative only; low probability."
        else:
            row["suggestion"] = "Neutral — wait for OI buildup signal."

    # ── Summary stats ─────────────────────────────────────────────────────────
    total_call = sum(r["call_oi"] for r in option_data)
    total_put = sum(r["put_oi"] for r in option_data)

    atm_row = next((r for r in option_data if r["strikePrice"] == atm_strike), None)
    atm_straddle = round(atm_row["call_ltp"] + atm_row["put_ltp"], 2) if atm_row else 0
    # Straddle break-evens
    straddle_upper = round(atm_strike + atm_straddle, 1) if atm_row else 0
    straddle_lower = round(atm_strike - atm_straddle, 1) if atm_row else 0

    if pcr >= 1.2:
        sentiment = "Bullish"
    elif 0 < pcr <= 0.8:
        sentiment = "Bearish"
    else:
        sentiment = "Neutral"

    summary = {
        "max_call_oi": max_ce_row["call_oi"],
        "max_call_oi_strike": int(max_ce_row["strikePrice"]),
        "max_put_oi": max_pe_row["put_oi"],
        "max_put_oi_strike": int(max_pe_row["strikePrice"]),
        "max_call_iv": max(r["call_iv"] for r in option_data),
        "max_put_iv": max(r["put_iv"] for r in option_data),
        "diff_oi": max_ce_row["call_oi"] - max_pe_row["put_oi"],
        "diff_iv": round(
            max(r["call_iv"] for r in option_data)
            - max(r["put_iv"] for r in option_data),
            2,
        ),
        "atm_straddle": atm_straddle,
        "straddle_upper": straddle_upper,
        "straddle_lower": straddle_lower,
        "total_call_oi": total_call,
        "total_put_oi": total_put,
    }

    # ═══════════════════════════════════════════════════════════════════════
    #  OPTION BUYER DECISION TERMINAL — Computations
    # ═══════════════════════════════════════════════════════════════════════

    # ── Score Components ─────────────────────────────────────────────────
    total_coi = summary["total_call_oi"]
    total_poi = summary["total_put_oi"]
    oi_ratio = total_coi / max(total_poi, 1)

    # PCR Score
    pcr_score = (
        min(100, pcr * 70)
        if pcr >= 1.0
        else min(100, (1 / max(pcr, 0.01)) * 70) if pcr > 0 else 30
    )

    # Max Pain Score
    mp_dist = abs(underlying - max_pain) / max(step, 1)
    max_pain_score = max(0, 100 - mp_dist * 15)

    # VIX Score
    vix_score = 100 if 12 <= vix <= 18 else max(0, 100 - abs(vix - 15) * 6)

    # Trend Score
    if oi_ratio < 0.6:
        trend_score = 85
    elif oi_ratio < 0.8:
        trend_score = 75
    elif oi_ratio < 1.0:
        trend_score = 60
    elif oi_ratio < 1.2:
        trend_score = 40
    else:
        trend_score = 25

    # Volume Score
    vol_score = min(100, total_coi / 100000 * 40 + total_poi / 100000 * 40)

    # Premium Score
    prem_pct = (summary["atm_straddle"] / underlying * 100) if underlying else 0
    premium_score = (
        80 if 1.5 <= prem_pct <= 3.5 else max(0, 100 - abs(prem_pct - 2.5) * 20)
    )

    # IV Score
    civs = [r["call_iv"] for r in option_data if r["call_iv"]]
    pivs = [r["put_iv"] for r in option_data if r["put_iv"]]
    avg_iv = (
        (sum(civs) / len(civs) + sum(pivs) / len(pivs)) / 2 if civs and pivs else 20
    )
    iv_score = 100 if 15 <= avg_iv <= 25 else max(0, 100 - abs(avg_iv - 20) * 4)

    # Composite Buyer Score
    buyer_score = (
        pcr_score * 0.15
        + max_pain_score * 0.10
        + vix_score * 0.15
        + trend_score * 0.20
        + vol_score * 0.10
        + premium_score * 0.15
        + iv_score * 0.15
    )

    # Grades describe option prices, not a direction (it used to say STRONG BUY)
    if buyer_score >= 75:
        buyer_grade = "FAVOURABLE"
    elif buyer_score >= 60:
        buyer_grade = "GOOD"
    elif buyer_score >= 45:
        buyer_grade = "NEUTRAL"
    elif buyer_score >= 30:
        buyer_grade = "CAUTION"
    else:
        buyer_grade = "AVOID"

    # ── Key Levels ─────────────────────────────────────────────────────────
    key_levels = {
        "support": int(max_pe_row["strikePrice"]),
        "resistance": int(max_ce_row["strikePrice"]),
        "max_pain": int(max_pain),
        "breakout": int(atm_strike + step * 2),
        "breakdown": int(atm_strike - step * 2),
    }

    # DTE is an instrument fact. Plan ownership remains with the master signal.
    try:
        from marketdata.models import get_index_config
        lot_size = get_index_config(index)["lot_size"]
    except Exception:
        lot_size = {"NIFTY": 65, "SENSEX": 20, "BANKNIFTY": 30}.get(index, 65)

    # The Option Chain must not manufacture a competing plan. Project the
    # current primary master TradeSignal through the canonical adaptor.
    # The open OFFICIAL call (same call alerts and the Signal Log carry). It
    # used to be TREND-only and PENDING-only: on 21 Oct NIFTY showed a trade
    # ~80 of 375 minutes and "No Clear Setup" through the whole PE fall.
    master_signal = None
    call_status = _today_call_status(index)
    if call_status["open_call"] is not None:
        master_signal = call_status["open_call"]

    # DTE
    try:
        _exp_str = selected_expiry or (all_expiries[0] if all_expiries else "")
        _exp_date = datetime.datetime.strptime(_exp_str, "%d-%b-%Y").date()
        dte_val = max((_exp_date - datetime.date.today()).days, 0)
    except Exception:
        dte_val = None

    # Time decay near expiry: the components above ignore it, so 12 Oct (1 DTE)
    # read "83/100 Excellent" under the page's own "high theta decay" banner.
    buyer_theta_note = ""
    if dte_val is not None and dte_val <= 2:
        _tf = {0: 0.6, 1: 0.8, 2: 0.9}[dte_val]
        buyer_score = buyer_score * _tf
        buyer_theta_note = (
            "Expiry today — time decay is fastest" if dte_val == 0
            else f"{dte_val} day{'s' if dte_val > 1 else ''} to expiry — time decay cuts this score"
        )
    primary_trade = None
    buyer_setup = None
    if master_signal:
        from marketdata.buyer_setup import build_buyer_setup

        _master_side = master_signal.direction
        _master_plan = {
            "side": _master_side,
            "strike": master_signal.strike,
            "entry_lo": master_signal.entry_lo,
            "entry_hi": master_signal.entry_hi,
            "sl": master_signal.stop_loss,
            "t1": master_signal.target1,
            "t2": master_signal.target2,
        }
        _quote_payload = _cached
        _quote_age = _dc.get_age(index) if _cached else None
        _direct = False
        if _upstox_used:
            _quote_payload = {"source": "upstox", "observed_at": _direct_live_observed_at}
            _quote_age = 0
            _direct = True
        buyer_setup = build_buyer_setup(
            index=index,
            spot=master_signal.spot,
            direction=_master_side,
            option_side=_master_side,
            strike=master_signal.strike,
            expiry=selected_expiry,
            dte=dte_val,
            decision={
                "action_code": f"BUY_{_master_side}",
                "conf_pct": master_signal.confidence_score,
                "direction": _master_side,
            },
            trade_plan=_master_plan,
            option_data=option_data,
            cache_payload=_quote_payload,
            cache_age_seconds=_quote_age,
            direct=_direct,
            source_signal=master_signal,
        )
        _plan = buyer_setup["trade_plan"]
        _market = buyer_setup["option_market_data"]
        primary_trade = {
            "direction": f"BUY {_master_side}",
            "strike": master_signal.strike,
            "type": _master_side,
            "ltp": _market["option_ltp"],
            "entry_lo": _plan["entry_min"],
            "entry_hi": _plan["entry_max"],
            "stop_loss": _plan["stop_loss"],
            "target1": _plan["target_1"],
            "target2": _plan["target_2"],
            "confidence": master_signal.confidence_score,
            "conf_dash": None,
            "rr_ratio": _plan["risk_reward"],
            "quality": master_signal.confidence,
            "time_window": None,
            "breakeven": None,
            "capital_per_lot": None,
            "max_loss_per_lot": None,
            "t1_profit_per_lot": None,
            "t2_profit_per_lot": None,
            "lot_size": lot_size,
        }

    # ── Top Strike Rankings ──────────────────────────────────────────────
    # Option writers defend strikes with the most open interest: the biggest
    # CALL OI at/above spot caps the upside (resistance), the biggest PUT OI
    # at/below spot floors the downside (support). The previous composite
    # score multiplied a 0–100 percentage by 20, so every strike capped at
    # 100 and the list came out in plain strike order.
    _win = step * 12
    _ce_rows = [r for r in option_data
                if r.get("call_oi") and atm_strike <= r["strikePrice"] <= atm_strike + _win]
    _pe_rows = [r for r in option_data
                if r.get("put_oi") and atm_strike - _win <= r["strikePrice"] <= atm_strike]
    _ce_max = max((r["call_oi"] for r in _ce_rows), default=0) or 1
    _pe_max = max((r["put_oi"] for r in _pe_rows), default=0) or 1
    top_ce = [
        {
            "strike": int(r["strikePrice"]),
            "score": round(r["call_oi"] / _ce_max * 100, 1),
            "ltp": r["call_ltp"],
            "oi": r["call_oi"],
            "iv": r["call_iv"],
            "dist": int(r["strikePrice"] - underlying) if underlying else None,
        }
        for r in _ce_rows
    ]
    top_pe = [
        {
            "strike": int(r["strikePrice"]),
            "score": round(r["put_oi"] / _pe_max * 100, 1),
            "ltp": r["put_ltp"],
            "oi": r["put_oi"],
            "iv": r["put_iv"],
            "dist": int(underlying - r["strikePrice"]) if underlying else None,
        }
        for r in _pe_rows
    ]
    top_ce.sort(key=lambda x: x["oi"], reverse=True)
    top_pe.sort(key=lambda x: x["oi"], reverse=True)
    # Add breakeven to top strike items (can't do subtraction in Django templates)
    for item in top_ce:
        item["ce_breakeven"] = round(item["strike"] + item["ltp"])
    for item in top_pe:
        item["pe_breakeven"] = round(item["strike"] - item["ltp"])

    # ── Buyer Warnings ────────────────────────────────────────────────────
    warnings = []
    if vix > 22:
        warnings.append(
            {
                "type": "iv_crush",
                "label": "IV Crush Risk",
                "detail": f"VIX at {vix:.1f} — elevated IV may contract rapidly",
                "severity": "high",
            }
        )
    if vix < 11:
        warnings.append(
            {
                "type": "low_iv",
                "label": "Low IV",
                "detail": "Options cheap but expected moves small",
                "severity": "info",
            }
        )
    if prem_pct > 4:
        warnings.append(
            {
                "type": "overpriced",
                "label": "Overpriced",
                "detail": f"Straddle at {prem_pct:.1f}% of spot — expensive entry",
                "severity": "medium",
            }
        )
    if summary["atm_straddle"] < 50:
        warnings.append(
            {
                "type": "thin",
                "label": "Thin Premiums",
                "detail": "Low premiums near expiry — gamma risk",
                "severity": "info",
            }
        )
    high_iv_count = sum(
        1 for r in option_data if (r["call_iv_pct"] > 85 or r["put_iv_pct"] > 85)
    )
    if high_iv_count > len(option_data) * 0.3:
        warnings.append(
            {
                "type": "iv_crush",
                "label": "Broad IV Spike",
                "detail": f"{high_iv_count}/{len(option_data)} strikes at elevated IV",
                "severity": "high",
            }
        )
    # ── AI Explanation ────────────────────────────────────────────────────
    parts = []
    # PCR is positioning, not a direction (backtest: 'PCR > 1 ⇒ up' right 52%)
    if sentiment == "Bullish":
        parts.append(
            f"PCR {pcr:.2f} — put writers dominate (positioning, not a direction call)."
        )
    elif sentiment == "Bearish":
        parts.append(
            f"PCR {pcr:.2f} — call writers dominate (positioning, not a direction call)."
        )
    else:
        parts.append(
            f"Market neutral — PCR at {pcr:.2f}, no strong directional edge yet."
        )

    if max_pe_row["put_oi"] > max_ce_row["call_oi"]:
        parts.append(
            f"Strong put writing at {int(max_pe_row['strikePrice'])} — support zone active."
        )
    else:
        parts.append(
            f"Strong call OI at {int(max_ce_row['strikePrice'])} — resistance in play."
        )

    if 12 <= vix <= 18:
        parts.append("VIX in sweet spot (12–18) — favorable for option buying.")
    elif vix > 22:
        parts.append(f"VIX elevated at {vix:.1f} — IV crush is a real risk today.")
    else:
        parts.append(f"VIX at {vix:.1f} — moderate volatility environment.")

    if primary_trade:
        parts.append(
            f"Best setup: {primary_trade['direction']} {primary_trade['strike']} — "
            f"entry ₹{primary_trade['entry_lo']}–{primary_trade['entry_hi']}, "
            f"SL ₹{primary_trade['stop_loss']}, T1 ₹{primary_trade['target1']}, T2 ₹{primary_trade['target2']}. "
            f"Confidence {primary_trade['confidence']}%, R:R 1:{primary_trade['rr_ratio']}."
        )
    explanation = " ".join(parts)

    # ── Score Components dict ────────────────────────────────────────────
    score_components = {
        "oi_score": round(pcr_score),
        "pcr_score": round(pcr_score),
        "max_pain_score": round(max_pain_score),
        "vix_score": round(vix_score),
        "trend_score": round(trend_score),
        "volume_score": round(vol_score),
        "premium_score": round(premium_score),
        "iv_score": round(iv_score),
    }

    # IV Skew (positive = calls more expensive = bearish fear)
    _civs = [r["call_iv"] for r in option_data if r["call_iv"]]
    _pivs = [r["put_iv"] for r in option_data if r["put_iv"]]
    avg_iv_call = round(sum(_civs) / len(_civs), 1) if _civs else 0
    avg_iv_put = round(sum(_pivs) / len(_pivs), 1) if _pivs else 0
    iv_skew = round(avg_iv_call - avg_iv_put, 1)
    if iv_skew > 1.5:
        iv_skew_label = "Calls pricier — bearish fear"
    elif iv_skew < -1.5:
        iv_skew_label = "Puts pricier — bullish fear"
    else:
        iv_skew_label = "IV balanced"

    # Market hours check
    try:
        import pytz as _pytz

        _now_ist = datetime.datetime.now(_pytz.timezone("Asia/Kolkata"))
        is_market_open = _now_ist.weekday() < 5 and (
            (_now_ist.hour == 9 and _now_ist.minute >= 15)
            or (10 <= _now_ist.hour <= 14)
            or (_now_ist.hour == 15 and _now_ist.minute <= 30)
        )
        ist_time_str = _now_ist.strftime("%H:%M")
    except Exception:
        is_market_open = False
        ist_time_str = ""

    # IV Rank — 52-week VIX percentile
    try:
        from django.core.cache import cache as _cache
        _iv_cached = _cache.get(f"iv_rank_{index}")
        if _iv_cached:
            iv_rank, iv_rank_label, iv_rank_color = _iv_cached
        else:
            from marketdata.models_indicators import VIXIndicator
            import datetime as _dt2
            _year_ago = datetime.date.today() - _dt2.timedelta(days=365)
            _vals = [float(v) for v in VIXIndicator.objects.filter(date__gte=_year_ago).values_list("vix_value", flat=True)]
            _vix_now = vix or 15.0
            if len(_vals) >= 10:
                _lo, _hi = min(_vals), max(_vals)
                iv_rank = round((_vix_now - _lo) / (_hi - _lo) * 100) if _hi > _lo else 50
                iv_rank = max(0, min(100, iv_rank))
            else:
                iv_rank = round((_vix_now - 9.5) / (28.0 - 9.5) * 100)
                iv_rank = max(0, min(100, iv_rank))
            iv_rank_label = "HIGH — Expensive" if iv_rank >= 80 else ("FAIR" if iv_rank >= 50 else "LOW — Cheap")
            iv_rank_color = "#ef4444" if iv_rank >= 80 else ("#f59e0b" if iv_rank >= 50 else "#22c55e")
            _cache.set(f"iv_rank_{index}", (iv_rank, iv_rank_label, iv_rank_color), 3600)
    except Exception:
        iv_rank, iv_rank_label, iv_rank_color = None, "N/A", "#6b7280"

    if request.headers.get("x-requested-with") == "XMLHttpRequest":
        return JsonResponse(
            {
                "options": option_data,
                "atm_strike": atm_strike,
                "sentiment": sentiment,
                "summary": summary,
                "pcr": pcr,
                "max_pain": max_pain,
                "underlying": underlying,
            },
            safe=False,
        )

    # ── Algo layer: today's live signals + the engine's entry-gate status ──
    # Surfaces on the chain page what the algo already knows: which strikes
    # its strategies picked today (rows get highlighted, and Execute uses the
    # signal's OWN levels instead of generic 25/35), and whether the buyer
    # protection gates would currently allow a fresh auto entry at all.
    algo_signals = []
    try:
        from accounts.models import TradeSignal as _TS_oc
        from django.utils import timezone as _tz_oc
        import pytz as _pytz_oc

        _ist_oc = _pytz_oc.timezone("Asia/Kolkata")
        _today_oc = _tz_oc.now().astimezone(_ist_oc).date()
        _strat_labels = {
            "TREND": "Trend", "SCALP": "Scalp", "VOLPROFILE": "Vol Profile",
            "SMARTMONEY": "Smart Money", "NIGHTPLAN": "Night Plan", "HARMONICS": "Harmonics",
            "OCCHAIN": "Option Chain", "NEWS": "News",
        }
        for s in (
            _TS_oc.objects.filter(
                index=index, direction__in=["CE", "PE"],
                generated_at__date=_today_oc, outcome="PENDING",
            ).order_by("-generated_at")[:6]
        ):
            _mid = (float(s.entry_lo or 0) + float(s.entry_hi or 0)) / 2 or float(s.entry_lo or 0)
            algo_signals.append({
                "strategy": _strat_labels.get(s.strategy_source, s.strategy_source),
                "direction": s.direction,
                "strike": int(s.strike),
                "entry_lo": float(s.entry_lo or 0),
                "entry_hi": float(s.entry_hi or 0),
                "sl": float(s.stop_loss or 0),
                "t1": float(s.target1 or 0),
                "sl_pct": round((1 - float(s.stop_loss or 0) / _mid) * 100) if _mid else 25,
                "t1_pct": round((float(s.target1 or 0) / _mid - 1) * 100) if _mid else 35,
                "fired_at": s.generated_at.astimezone(_ist_oc).strftime("%H:%M"),
            })
    except Exception:
        pass

    algo_gate = {"ok": True, "reason": "", "iv_rank": None}
    try:
        from autotrade.services.buyer_protection import get_iv_rank as _gir, iv_event_entry_gate as _ieg

        _g_ok, _g_reason = _ieg()
        algo_gate = {
            "ok": _g_ok,
            "reason": _g_reason,
            "iv_rank": _gir(vix) if vix else None,
        }
    except Exception:
        pass

    from marketdata.buyer_setup import option_provenance
    if _upstox_used:
        option_data_provenance = option_provenance(
            {"source": "upstox", "observed_at": _direct_live_observed_at},
            age_seconds=0,
            direct=True,
        )
    else:
        _cache_age = _dc.get_age(index) if _cached else None
        option_data_provenance = option_provenance(_cached, _cache_age)

    return render(
        request,
        "optionchain/option_chain.html",
        {
            "active_nav": "chain",
            "algo_signals": algo_signals,
            "algo_gate": algo_gate,
            "options": option_data,
            "atm_strike": atm_strike,
            "sentiment": sentiment,
            "summary": summary,
            "underlying": underlying,
            "expiries": all_expiries,
            "selected_expiry": selected_expiry
            or (all_expiries[0] if all_expiries else None),
            "index": index,
            "pcr": pcr,
            "max_pain": max_pain,
            "vix": vix,
            "vix_info": _oc_vix_info(_vix_direct, _cached),
            "note": note,
            "step": step,
            # Buyer Decision Terminal fields
            "buyer_score": round(buyer_score),
            "buyer_theta_note": buyer_theta_note,
            "buyer_grade": buyer_grade,
            "primary_trade": primary_trade,
            "call_status": call_status,
            "call_wall": top_ce[0] if top_ce else None,
            "put_wall": top_pe[0] if top_pe else None,
            "buyer_setup": buyer_setup,
            "key_levels": key_levels,
            "score_components": score_components,
            "top_ce": top_ce[:6],
            "top_pe": top_pe[:6],
            "warnings": warnings,
            "explanation": explanation,
            "dte": dte_val,
            "lot_size": lot_size,
            "iv_skew": iv_skew,
            "iv_skew_label": iv_skew_label,
            "avg_iv_call": avg_iv_call,
            "avg_iv_put": avg_iv_put,
            "iv_rank": iv_rank,
            "iv_rank_label": iv_rank_label,
            "iv_rank_color": iv_rank_color,
            "is_market_open": is_market_open,
            "ist_time_str": ist_time_str,
            "prem_pct": round(prem_pct, 1),
            "upstox_auth": _upstox.is_authenticated(),
            "upstox_used": _upstox_used,
            "option_data_provenance": option_data_provenance,
        },
    )


def predictions_api(request):
    """JSON endpoint to query prediction snapshots."""
    index = request.GET.get("index", "").upper()
    limit = min(int(request.GET.get("limit", 20)), 200)
    signal_filter = request.GET.get("signal", "").upper()

    from .models import PredictionSnapshot

    qs = PredictionSnapshot.objects.all()
    if index:
        qs = qs.filter(index_name=index)
    if signal_filter:
        qs = qs.filter(signal=signal_filter)
    qs = qs.order_by("-timestamp")[:limit]

    data = []
    for p in qs:
        outcome = None
        if hasattr(p, "outcome") and p.outcome:
            o = p.outcome
            outcome = {
                "result": o.result,
                "accuracy_score": o.accuracy_score,
                "max_favorable": o.max_favorable_move,
                "max_adverse": o.max_adverse_move,
                "direction_accuracy": o.direction_accuracy,
                "entry_quality": o.entry_quality,
                "max_drawdown": o.max_drawdown,
                "rr_quality": o.rr_quality,
                "timing_quality": o.timing_quality,
                "premium_peak": o.premium_peak,
                "failure_reasons": o.failure_reasons,
            }
        data.append(
            {
                "id": p.id,
                "ts": p.timestamp.strftime("%H:%M:%S"),
                "index": p.index_name,
                "signal": p.signal,
                "bias": p.signal_bias,
                "confidence": p.confidence or 0,
                "conf_label": p.confidence_label,
                "strength": p.signal_strength,
                "version": p.signal_version,
                "spot": p.spot_price,
                "atm": p.atm_strike,
                "ce_ltp": p.ce_ltp,
                "pe_ltp": p.pe_ltp,
                "straddle": p.straddle,
                "vix": p.vix,
                "pcr": p.pcr,
                "max_pain": p.max_pain,
                "oi_call_wall": p.oi_call_wall,
                "oi_put_wall": p.oi_put_wall,
                "regime": p.market_regime,
                "market_regime": p.market_regime,
                "state": p.market_state,
                "trend_strength": p.trend_strength,
                "trade_permission": p.trade_permission,
                "action_code": (
                    "NO_TRADE_EXPIRY_RISK"
                    if p.market_regime in ("EXPIRY_TRAP", "EXPIRY_RISK")
                    else (p.trade_permission or "WAIT")
                ),
                "wait_reason": p.wait_reason,
                "closing_pattern": p.closing_pattern,
                "scenario_bullish": p.scenario_bullish,
                "scenario_bearish": p.scenario_bearish,
                "scenario_sideways": p.scenario_sideways,
                "regime_transitions": p.regime_transitions,
                "entry_low": p.entry_low,
                "entry_high": p.entry_high,
                "sl": p.sl,
                "t1": p.t1,
                "t2": p.t2,
                "reason": p.reason_json,
                "reason_text": p.reason_text,
                "outcome": outcome,
            }
        )

    return JsonResponse({"status": "ok", "count": len(data), "data": data})


@login_required
def oi_patterns_api(request):
    """
    GET /option_chain/api/oi-patterns/?index=NIFTY

    Returns the 4-quadrant OI pattern classification for the current chain.
    """
    from optionchain.services import classify_oi_patterns, summarize_oi_patterns

    index = request.GET.get("index", "NIFTY").upper()
    try:
        chain, spot, expiries, pcr, max_pain, step, note = fetch_option_chain(index)
        classified = classify_oi_patterns(chain)
        summary = summarize_oi_patterns(classified)
        return JsonResponse({
            "status": "ok",
            "index": index,
            "spot": spot,
            "pattern_summary": summary,
            "strikes": [
                {
                    "strike": r.get("strike"),
                    "ce_pattern": r.get("ce_pattern"),
                    "ce_pattern_css": r.get("ce_pattern_css"),
                    "pe_pattern": r.get("pe_pattern"),
                    "pe_pattern_css": r.get("pe_pattern_css"),
                    "ce_oi": r.get("ce_oi"),
                    "pe_oi": r.get("pe_oi"),
                    "ce_chg_oi": r.get("ce_chg_oi"),
                    "pe_chg_oi": r.get("pe_chg_oi"),
                }
                for r in classified
            ],
        })
    except Exception as exc:
        return JsonResponse({"status": "error", "error": str(exc)}, status=500)
