# optionchain/views.py
import math
from django.shortcuts import render
from django.http import JsonResponse
from django.contrib.auth.decorators import login_required
from .services import fetch_option_chain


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


@login_required
def option_chain(request):
    selected_expiry = request.GET.get("expiry")
    index = request.GET.get("index", "NIFTY").upper()
    if index not in ("NIFTY", "BANKNIFTY", "SENSEX"):
        index = "NIFTY"

    option_data, underlying, all_expiries, pcr, max_pain, step, note = fetch_option_chain(
        index=index, expiry=selected_expiry
    )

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
            "pcr": 0, "max_pain": 0, "underlying": 0,
            "sentiment": "Unknown",
            "summary": empty_summary,
            "note": note,
        })

    # ── Sort strikes in ascending order (correct option chain display) ────────
    option_data = sorted(option_data, key=lambda x: x["strikePrice"])

    # ── ATM strike ────────────────────────────────────────────────────────────
    atm_strike = min(option_data, key=lambda x: abs(x["strikePrice"] - underlying))["strikePrice"]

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
        "note": note,
        "step": step,
    })
