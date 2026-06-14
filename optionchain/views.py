# optionchain/views.py
import math
import datetime
from django.shortcuts import render
from django.http import JsonResponse
from django.contrib.auth.decorators import login_required
from .services import fetch_option_chain, STEP_MAP, _expiry_list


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
        rows.append({
            "strikePrice": float(k),
            "call_ltp":    v.get("ce", 0),
            "call_oi":     v.get("ce_oi", 0),
            "call_iv":     v.get("ce_iv", 0),
            "put_ltp":     v.get("pe", 0),
            "put_oi":      v.get("pe_oi", 0),
            "put_iv":      v.get("put_iv", 0),
            "call_volume": 0,
            "put_volume":  0,
            "straddle":    v.get("straddle", 0),
            "ce_delta":    v.get("ce_delta", 0),
            "pe_delta":    v.get("pe_delta", 0),
            "gamma":       0,
            "ce_theta":    v.get("ce_theta", 0),
            "pe_theta":    0,
            "vega":        v.get("vega", 0),
            "dte":         dte,
        })
    return rows


@login_required
def option_chain(request):
    selected_expiry = request.GET.get("expiry")
    index = request.GET.get("index", "NIFTY").upper()
    if index not in ("NIFTY", "SENSEX"):
        index = "NIFTY"

    # Validate expiry against the index's valid expiry list.
    # If the passed expiry doesn't belong to this index, reset it.
    # This prevents carrying NIFTY expiry to SENSEX (different schedules).
    valid_expiries = _expiry_list(index, count=8)
    if selected_expiry and selected_expiry not in valid_expiries:
        selected_expiry = None   # reset to default for this index

    # ── Use background-thread cache (Angel One live, refreshed every 3s) ──
    from optionchain import data_cache as _dc
    _cached = _dc.get(index)
    _used_cache = False

    if (_cached
            and _cached.get("chain")
            and (not selected_expiry or selected_expiry == _cached.get("expiry"))):
        _expiry = _cached["expiry"]
        option_data = _cache_to_option_data(_cached["chain"], _expiry)
        underlying  = _cached.get("spot", 0)
        all_expiries = _expiry_list(index, count=4)
        pcr          = _cached.get("pcr", 0)
        max_pain     = _cached.get("max_pain", 0)
        step         = STEP_MAP.get(index, 50)
        note         = _cached.get("source", "🟢 Live data (cached)")
        selected_expiry = _expiry
        _used_cache  = True
    else:
        # Non-default expiry selected or cache cold:
        from optionchain.services import _build_synthetic_chain
        option_data, underlying, all_expiries, pcr, max_pain, step, note = \
            _build_synthetic_chain(index, selected_expiry or valid_expiries[0])

    # Live VIX + PCR fallback from in-memory cache
    try:
        vix = float(_cached["vix"]) if _cached else 0.0
    except Exception:
        vix = 0.0
    # PCR fallback: if synthetic chain returned 0, use cached PCR
    if not pcr and _cached and _cached.get("pcr"):
        pcr = float(_cached["pcr"])

    empty_summary = {
        "max_call_oi": 0, "max_put_oi": 0,
        "max_call_oi_strike": 0, "max_put_oi_strike": 0,
        "max_call_iv": 0, "max_put_iv": 0,
        "diff_oi": 0, "diff_iv": 0,
        "atm_straddle": 0,
    }

    if not option_data:
        return render(request, "optionchain/option_chain.html", {
            "active_nav": "chain",
            "options": [],
            "error": "Could not fetch live data. Markets may be closed or NSE API unavailable.",
            "expiries": all_expiries,
            "selected_expiry": selected_expiry,
            "index": index,
            "pcr": 0, "max_pain": 0, "underlying": 0, "vix": 0.0,
            "sentiment": "Unknown",
            "summary": empty_summary,
            "note": note,
        })

    # ── Sort strikes in ascending order (correct option chain display) ────────
    option_data = sorted(option_data, key=lambda x: x["strikePrice"])

    # ── ATM strike (round to nearest step, with epsilon for float imprecision) ─
    atm_strike = round(underlying / step + 1e-9) * step if underlying else 0

    # ── Normalise OI / IV for bar widths ──────────────────────────────────────
    call_oi_list = [r["call_oi"] for r in option_data]
    put_oi_list  = [r["put_oi"]  for r in option_data]
    call_iv_list = [r["call_iv"] for r in option_data]
    put_iv_list  = [r["put_iv"]  for r in option_data]

    max_coi = max(call_oi_list) or 1
    max_poi = max(put_oi_list)  or 1
    min_coi = min(call_oi_list)
    min_poi = min(put_oi_list)
    max_civ = max(call_iv_list)
    max_piv = max(put_iv_list)
    min_civ = min(call_iv_list)
    min_piv = min(put_iv_list)

    for row in option_data:
        row["call_oi_pct"] = _normalize(row["call_oi"], min_coi, max_coi)
        row["put_oi_pct"]  = _normalize(row["put_oi"],  min_poi, max_poi)
        row["call_iv_pct"] = _normalize(row["call_iv"], min_civ, max_civ)
        row["put_iv_pct"]  = _normalize(row["put_iv"],  min_piv, max_piv)
        # ITM classification
        row["ce_itm"] = row["strikePrice"] < underlying   # CE is ITM when K < spot
        row["pe_itm"] = row["strikePrice"] > underlying   # PE is ITM when K > spot
        # Break-even for buyers
        row["ce_breakeven"] = round(row["strikePrice"] + row["call_ltp"], 1)
        row["pe_breakeven"] = round(row["strikePrice"] - row["put_ltp"], 1)

    # ── IV percentiles for trap/spike detection ───────────────────────────────
    civ_sorted = sorted(r["call_iv"] for r in option_data)
    piv_sorted = sorted(r["put_iv"] for r in option_data)
    iv75_call = _percentile(civ_sorted, 75)
    iv75_put  = _percentile(piv_sorted, 75)

    # OI of max CE and PE (for resistance/support labels)
    max_ce_row = max(option_data, key=lambda x: x["call_oi"])
    max_pe_row = max(option_data, key=lambda x: x["put_oi"])

    for row in option_data:
        K         = row["strikePrice"]
        call_oi   = row["call_oi"]
        put_oi    = row["put_oi"]
        oi_ratio  = call_oi / (put_oi + 1)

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
        row["is_ce_wall"] = (K == max_ce_row["strikePrice"])
        row["is_pe_wall"] = (K == max_pe_row["strikePrice"])

        # Max pain marker
        row["is_max_pain"] = (K == max_pain)

        # Safe-trade zone: within 4 strikes of ATM, balanced OI, normal IV
        balanced = 0.8 <= oi_ratio <= 1.25
        iv_ok    = (row["call_iv"] <= iv75_call * 1.1) and (row["put_iv"] <= iv75_put * 1.1)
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
            row["suggestion"] = "Heavy call writing — resistance zone. Sell CE or buy PE."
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
    total_put  = sum(r["put_oi"]  for r in option_data)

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
        "max_call_oi":        max_ce_row["call_oi"],
        "max_call_oi_strike": int(max_ce_row["strikePrice"]),
        "max_put_oi":         max_pe_row["put_oi"],
        "max_put_oi_strike":  int(max_pe_row["strikePrice"]),
        "max_call_iv":        max(r["call_iv"] for r in option_data),
        "max_put_iv":         max(r["put_iv"]  for r in option_data),
        "diff_oi":            max_ce_row["call_oi"] - max_pe_row["put_oi"],
        "diff_iv":            round(max(r["call_iv"] for r in option_data) - max(r["put_iv"] for r in option_data), 2),
        "atm_straddle":       atm_straddle,
        "straddle_upper":     straddle_upper,
        "straddle_lower":     straddle_lower,
        "total_call_oi":      total_call,
        "total_put_oi":       total_put,
    }

    # ═══════════════════════════════════════════════════════════════════════
    #  OPTION BUYER DECISION TERMINAL — Computations
    # ═══════════════════════════════════════════════════════════════════════

    # ── Score Components ─────────────────────────────────────────────────
    total_coi = summary["total_call_oi"]
    total_poi = summary["total_put_oi"]
    oi_ratio = total_coi / max(total_poi, 1)

    # PCR Score
    pcr_score = min(100, pcr * 70) if pcr >= 1.0 else min(100, (1 / max(pcr, 0.01)) * 70) if pcr > 0 else 30

    # Max Pain Score
    mp_dist = abs(underlying - max_pain) / max(step, 1)
    max_pain_score = max(0, 100 - mp_dist * 15)

    # VIX Score
    vix_score = 100 if 12 <= vix <= 18 else max(0, 100 - abs(vix - 15) * 6)

    # Trend Score
    if oi_ratio < 0.6: trend_score = 85
    elif oi_ratio < 0.8: trend_score = 75
    elif oi_ratio < 1.0: trend_score = 60
    elif oi_ratio < 1.2: trend_score = 40
    else: trend_score = 25

    # Volume Score
    vol_score = min(100, total_coi / 100000 * 40 + total_poi / 100000 * 40)

    # Premium Score
    prem_pct = (summary["atm_straddle"] / underlying * 100) if underlying else 0
    premium_score = 80 if 1.5 <= prem_pct <= 3.5 else max(0, 100 - abs(prem_pct - 2.5) * 20)

    # IV Score
    civs = [r["call_iv"] for r in option_data if r["call_iv"]]
    pivs = [r["put_iv"] for r in option_data if r["put_iv"]]
    avg_iv = (sum(civs) / len(civs) + sum(pivs) / len(pivs)) / 2 if civs and pivs else 20
    iv_score = 100 if 15 <= avg_iv <= 25 else max(0, 100 - abs(avg_iv - 20) * 4)

    # Composite Buyer Score
    buyer_score = (
        pcr_score * 0.15 + max_pain_score * 0.10 + vix_score * 0.15 +
        trend_score * 0.20 + vol_score * 0.10 + premium_score * 0.15 + iv_score * 0.15
    )

    if buyer_score >= 75: buyer_grade = "STRONG BUY"
    elif buyer_score >= 60: buyer_grade = "BUY"
    elif buyer_score >= 45: buyer_grade = "NEUTRAL"
    elif buyer_score >= 30: buyer_grade = "CAUTION"
    else: buyer_grade = "AVOID"

    # ── Key Levels ─────────────────────────────────────────────────────────
    key_levels = {
        "support": int(max_pe_row["strikePrice"]),
        "resistance": int(max_ce_row["strikePrice"]),
        "max_pain": int(max_pain),
        "breakout": int(atm_strike + step * 2),
        "breakdown": int(atm_strike - step * 2),
    }

    # ── Direction & Primary Trade Recommendation ──────────────────────────
    if sentiment == "Bullish":
        direction, opt_type = "BUY CE", "CE"
    elif sentiment == "Bearish":
        direction, opt_type = "BUY PE", "PE"
    else:
        if total_poi > total_coi * 1.3:
            direction, opt_type = "BUY CE", "CE"
        elif total_coi > total_poi * 1.3:
            direction, opt_type = "BUY PE", "PE"
        else:
            direction, opt_type = "WAIT", None

    best_strike_row = None
    best_strike_score = 0
    if opt_type == "CE":
        for r in option_data:
            if atm_strike - step * 4 <= r["strikePrice"] <= atm_strike + step * 2:
                s = (r["call_oi"] / max(max_coi, 1)) * 35 + r["call_oi_pct"] * 25 + max(0, 100 - r["call_iv_pct"]) * 0.25 * 25 + (1 - abs(r["strikePrice"] - atm_strike) / (step * 6)) * 15
                s = min(100, s)
                if s > best_strike_score:
                    best_strike_score = s
                    best_strike_row = r
    elif opt_type == "PE":
        for r in option_data:
            if atm_strike - step * 2 <= r["strikePrice"] <= atm_strike + step * 4:
                s = (r["put_oi"] / max(max_poi, 1)) * 35 + r["put_oi_pct"] * 25 + max(0, 100 - r["put_iv_pct"]) * 0.25 * 25 + (1 - abs(r["strikePrice"] - atm_strike) / (step * 6)) * 15
                s = min(100, s)
                if s > best_strike_score:
                    best_strike_score = s
                    best_strike_row = r

    primary_trade = None
    if best_strike_row and opt_type:
        ltp = best_strike_row["call_ltp"] if opt_type == "CE" else best_strike_row["put_ltp"]
        if ltp > 0:
            sl = round(ltp * 0.80, 1)   # 20% SL → R:R 2.0
            t1 = round(ltp * 1.40, 1)   # +40%
            t2 = round(ltp * 1.80, 1)   # +80%
            rr = round((t1 - ltp) / (ltp - sl), 1) if (ltp - sl) > 0 else 0
            conf = min(100, round(buyer_score * 0.70 + best_strike_score * 0.30))
            qual = "A+" if conf >= 80 else "A" if conf >= 70 else "B+" if conf >= 60 else "B" if conf >= 50 else "C"
            primary_trade = {
                "direction": direction,
                "strike": int(best_strike_row["strikePrice"]),
                "type": opt_type,
                "entry_lo": round(ltp * 0.95, 1),
                "entry_hi": round(ltp * 1.05, 1),
                "stop_loss": sl,
                "target1": t1,
                "target2": t2,
                "confidence": conf,
                "conf_dash": round(188.5 * (1 - conf / 100), 1),
                "rr_ratio": rr,
                "quality": qual,
                "time_window": "Before 11:30" if conf >= 60 else "Monitor & wait",
            }

    # ── Top Strike Rankings ──────────────────────────────────────────────
    top_ce, top_pe = [], []
    for r in option_data:
        if atm_strike - step * 5 <= r["strikePrice"] <= atm_strike + step * 5:
            ce_s = min(100, r["call_oi_pct"] * 20 + (r["call_oi"] / max(max_coi, 1)) * 30 + max(0, 100 - r["call_iv_pct"]) * 0.15 * 20 + r["ce_delta"] * 40 if r["ce_delta"] >= 0 else 0)
            pe_s = min(100, r["put_oi_pct"] * 20 + (r["put_oi"] / max(max_poi, 1)) * 30 + max(0, 100 - r["put_iv_pct"]) * 0.15 * 20 + abs(r["pe_delta"]) * 40)
            top_ce.append({"strike": int(r["strikePrice"]), "score": round(ce_s, 1), "ltp": r["call_ltp"], "oi": r["call_oi"], "iv": r["call_iv"]})
            top_pe.append({"strike": int(r["strikePrice"]), "score": round(pe_s, 1), "ltp": r["put_ltp"], "oi": r["put_oi"], "iv": r["put_iv"]})
    top_ce.sort(key=lambda x: x["score"], reverse=True)
    top_pe.sort(key=lambda x: x["score"], reverse=True)
    # Add breakeven to top strike items (can't do subtraction in Django templates)
    for item in top_ce:
        item["ce_breakeven"] = round(item["strike"] + item["ltp"])
    for item in top_pe:
        item["pe_breakeven"] = round(item["strike"] - item["ltp"])

    # ── Buyer Warnings ────────────────────────────────────────────────────
    warnings = []
    if vix > 22:
        warnings.append({"type": "iv_crush", "label": "IV Crush Risk", "detail": f"VIX at {vix:.1f} — elevated IV may contract rapidly", "severity": "high"})
    if vix < 11:
        warnings.append({"type": "low_iv", "label": "Low IV", "detail": "Options cheap but expected moves small", "severity": "info"})
    if prem_pct > 4:
        warnings.append({"type": "overpriced", "label": "Overpriced", "detail": f"Straddle at {prem_pct:.1f}% of spot — expensive entry", "severity": "medium"})
    if summary["atm_straddle"] < 50:
        warnings.append({"type": "thin", "label": "Thin Premiums", "detail": "Low premiums near expiry — gamma risk", "severity": "info"})
    high_iv_count = sum(1 for r in option_data if (r["call_iv_pct"] > 85 or r["put_iv_pct"] > 85))
    if high_iv_count > len(option_data) * 0.3:
        warnings.append({"type": "iv_crush", "label": "Broad IV Spike", "detail": f"{high_iv_count}/{len(option_data)} strikes at elevated IV", "severity": "high"})
    if not best_strike_row or best_strike_score < 40:
        warnings.append({"type": "avoid", "label": "Avoid Entry", "detail": "No high-quality setup found across strikes", "severity": "high"})

    # ── AI Explanation ────────────────────────────────────────────────────
    parts = []
    if sentiment == "Bullish":
        parts.append(f"Market showing bullish bias with PCR at {pcr:.2f} (put writing dominance).")
    elif sentiment == "Bearish":
        parts.append(f"Market showing bearish bias with PCR at {pcr:.2f} (call writing dominance).")
    else:
        parts.append(f"Market neutral — PCR at {pcr:.2f}, no strong directional edge yet.")

    if max_pe_row["put_oi"] > max_ce_row["call_oi"]:
        parts.append(f"Strong put writing at {int(max_pe_row['strikePrice'])} — support zone active.")
    else:
        parts.append(f"Strong call OI at {int(max_ce_row['strikePrice'])} — resistance in play.")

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

    # DTE and lot size
    _LOT_SIZE_MAP = {"NIFTY": 65, "SENSEX": 10, "BANKNIFTY": 15}
    lot_size = _LOT_SIZE_MAP.get(index, 65)
    try:
        _exp_str = selected_expiry or (all_expiries[0] if all_expiries else "")
        _exp_date = datetime.datetime.strptime(_exp_str, "%d-%b-%Y").date()
        dte_val = max((_exp_date - datetime.date.today()).days, 0)
    except Exception:
        dte_val = None

    if request.headers.get("x-requested-with") == "XMLHttpRequest":
        return JsonResponse({
            "options": option_data,
            "atm_strike": atm_strike,
            "sentiment": sentiment,
            "summary": summary,
            "pcr": pcr,
            "max_pain": max_pain,
            "underlying": underlying,
        }, safe=False)

    return render(request, "optionchain/option_chain.html", {
        "active_nav": "chain",
        "options": option_data,
        "atm_strike": atm_strike,
        "sentiment": sentiment,
        "summary": summary,
        "underlying": underlying,
        "expiries": all_expiries,
        "selected_expiry": selected_expiry or (all_expiries[0] if all_expiries else None),
        "index": index,
        "pcr": pcr,
        "max_pain": max_pain,
        "vix": vix,
        "note": note,
        "step": step,
        # Buyer Decision Terminal fields
        "buyer_score": round(buyer_score),
        "buyer_grade": buyer_grade,
        "primary_trade": primary_trade,
        "key_levels": key_levels,
        "score_components": score_components,
        "top_ce": top_ce[:6],
        "top_pe": top_pe[:6],
        "warnings": warnings,
        "explanation": explanation,
        "dte": dte_val,
        "lot_size": lot_size,
    })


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
        data.append({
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
                if p.market_regime in ("EXPIRY_TRAP", "EXPIRY_RISK") else
                (p.trade_permission or "WAIT")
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
        })

    return JsonResponse({"status": "ok", "count": len(data), "data": data})
