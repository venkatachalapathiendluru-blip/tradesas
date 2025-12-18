# optionchain/views.py
from django.shortcuts import render
from django.http import JsonResponse
from .services import fetch_nifty50_option_chain
import math

# Helper functions (replace with your implementations if you already have them)
def normalize(value, vmin, vmax):
    if vmax == vmin:
        return 50
    return round((value - vmin) / (vmax - vmin) * 100, 2)
def normalize(val, min_val, max_val): return 0.0 if max_val-min_val==0 else float((val-min_val)/(max_val-min_val)*100.0)


def percentile(sorted_list, p):
    if not sorted_list: return 0
    k = (len(sorted_list)-1) * (p/100.0); f = math.floor(k); c = math.ceil(k)
    if f==c: return sorted_list[int(k)]
    return sorted_list[int(f)]*(c-k)+sorted_list[int(c)]*(k-f)

def option_chain(request):
    selected_expiry = request.GET.get("expiry")
    option_data, underlying, all_expiries = fetch_nifty50_option_chain(selected_expiry)
    if not option_data:
        return render(
            request,
            "optionchain/option_chain.html",
            {"options": [], "error": "Failed to fetch NSE data.", "expiries": all_expiries, "selected_expiry": selected_expiry}
        )

    # Collect lists for min/max
    call_oi_list = [r["call_oi"] for r in option_data]
    put_oi_list = [r["put_oi"] for r in option_data]
    call_iv_list = [r["call_iv"] for r in option_data]
    put_iv_list = [r["put_iv"] for r in option_data]

    max_call_oi, min_call_oi = max(call_oi_list), min(call_oi_list)
    max_put_oi, min_put_oi = max(put_oi_list), min(put_oi_list)
    max_call_iv, min_call_iv = max(call_iv_list), min(call_iv_list)
    max_put_iv, min_put_iv = max(put_iv_list), min(put_iv_list)

    for row in option_data:
        row["call_oi_pct"] = normalize(row["call_oi"], min_call_oi, max_call_oi)
        row["put_oi_pct"] = normalize(row["put_oi"], min_put_oi, max_put_oi)
        row["call_iv_pct"] = normalize(row["call_iv"], min_call_iv, max_call_iv)
        row["put_iv_pct"] = normalize(row["put_iv"], min_put_iv, max_put_iv)

    atm_strike = min(option_data, key=lambda x: abs(x["strikePrice"] - underlying))["strikePrice"]
    option_data = sorted(option_data, key=lambda x: abs(x["strikePrice"] - atm_strike))
    atm_index = next((i for i, r in enumerate(option_data) if r["strikePrice"] == atm_strike), 0)
    start, max_index = max(atm_index - 10, 0), min(atm_index + 11, len(option_data))
    visible_rows = option_data[start:max_index]

    call_iv_sorted = sorted([r["call_iv"] for r in visible_rows])
    put_iv_sorted = sorted([r["put_iv"] for r in visible_rows])
    iv_75_call = percentile(call_iv_sorted, 75)
    iv_75_put = percentile(put_iv_sorted, 75)

    for row in visible_rows:
        row["trap_type"] = None
        if row["call_oi"] > 1.5 * (row["put_oi"] + 1):
            row["trap_type"] = "resistance_trap"
        elif row["put_oi"] > 1.5 * (row["call_oi"] + 1):
            row["trap_type"] = "support_trap"
        elif row["call_iv_pct"] > 90 or row["put_iv_pct"] > 90:
            row["trap_type"] = "iv_spike"

        balanced = 0.8 <= (row["call_oi"] / (row["put_oi"] + 1)) <= 1.2
        iv_ok = (row["call_iv"] <= iv_75_call * 1.1) and (row["put_iv"] <= iv_75_put * 1.1)
        row["safe_trade"] = abs(row["strikePrice"] - atm_strike) <= 200 and balanced and iv_ok

        if row["call_iv"] >= iv_75_call * 1.1 or row["put_iv"] >= iv_75_put * 1.1:
            row["suggestion"] = "Avoid buying options — IV high. Selling possible (experienced only)."
        elif row["call_oi"] > 1.5 * (row["put_oi"] + 1):
            row["suggestion"] = "Call-heavy — consider PUT or avoid CALL."
        elif row["put_oi"] > 1.5 * (row["call_oi"] + 1):
            row["suggestion"] = "Put-heavy — consider CALL or avoid PUT."
        elif row["safe_trade"]:
            row["suggestion"] = "Safe-trade candidate (balanced OI & IV)."
        else:
            row["suggestion"] = "Neutral — observe"

    total_call_oi = sum(r["call_oi"] for r in visible_rows)
    total_put_oi = sum(r["put_oi"] for r in visible_rows)
    sentiment = "Bullish" if total_call_oi > total_put_oi else "Bearish" if total_put_oi > total_call_oi else "Neutral"

    summary = {
        "max_call_oi": max(r["call_oi"] for r in visible_rows),
        "max_put_oi": max(r["put_oi"] for r in visible_rows),
        "max_call_iv": max(r["call_iv"] for r in visible_rows),
        "max_put_iv": max(r["put_iv"] for r in visible_rows),
    }
    summary["diff_oi"] = summary["max_call_oi"] - summary["max_put_oi"]
    summary["diff_iv"] = summary["max_call_iv"] - summary["max_put_iv"]

    if request.headers.get("x-requested-with") == "XMLHttpRequest":
        return JsonResponse({"options": visible_rows, "atm_strike": atm_strike, "sentiment": sentiment, "summary": summary}, safe=False)

    return render(
        request,
        "optionchain/option_chain.html",
        {
            "options": visible_rows,
            "atm_strike": atm_strike,
            "sentiment": sentiment,
            "summary": summary,
            "underlying": underlying,
            "expiries": all_expiries,
            "selected_expiry": selected_expiry or (all_expiries[0] if all_expiries else None),
        }
    )
