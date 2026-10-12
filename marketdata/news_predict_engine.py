"""
NEWS x FUTURES PREDICT ENGINE
=============================

A separate, news-first forward-looking signal engine for the war room.

WHY a separate engine:
  The primary signal engine (accounts.signal_engine) scores the tape
  (OI / PCR / RSI / EMA) every 5 minutes — it is heavy and backward-looking.
  This engine is the FAST, FORWARD read: it fuses (a) the last 6h of
  market-moving news (bull/bear edge from news_engine.compute_option_verdict)
  with (b) live US index futures (Dow / S&P / Nasdaq) and (c) the Gift Nifty
  overnight read to predict where NIFTY opens and which option side premium
  buyers should favour.

Decoupling:
  - Reads the news bundle from its existing Redis cache (no refetch).
  - Reuses views._fetch_global_markets / _fetch_gift_nifty_live (5-min/60-s
    caches) via lazy imports — no API duplication.
  - Own result cached under KEY_PREFIX:index for CACHE_TTL seconds.
  - Pure dicts in / dicts out — no DB writes, no schema, safe to call from
    any view or Celery tick.

Usage:
    from marketdata.news_predict_engine import predict_signal
    result = predict_signal("NIFTY")          # cached dict
    result = predict_signal("NIFTY", force=True)  # bypass cache
"""

import logging
import datetime
import json
from typing import Optional

from django.core.cache import cache

from .news_engine import (
    get_news_intelligence,
    compute_option_verdict,
    PREDICT_BULLISH_THRESHOLD,
    PREDICT_BEARISH_THRESHOLD,
)

# Owner decision: a NEWS-labelled signal needs at least this many relevant
# articles (a single headline is an anecdote, not news flow).
NEWS_MIN_RELEVANT_ARTICLES = 2

logger = logging.getLogger(__name__)

KEY_PREFIX = "nxf_pred:v1"
CACHE_TTL = 90  # seconds — predictive read, keep it fresh but cheap


# Confluence gates shown in the war-room card
GATES = [
    {
        "key": "futures",
        "label": "US futures aligned",
        "ok_val": "▲ / ▼ ≥ 0.15%",
    },
    {
        "key": "news",
        "label": "News edge aligned",
        "ok_val": "≥ 2 headline edge",
    },
    {
        "key": "gift",
        "label": "Gift Nifty aligned",
        "ok_val": "± 0.10% gap",
    },
    {
        "key": "score",
        "label": "News score strong",
        "ok_val": f"≥ {PREDICT_BULLISH_THRESHOLD} / ≤ {PREDICT_BEARISH_THRESHOLD}",
    },
    {
        "key": "friction",
        "label": "No opposing headline",
        "ok_val": "|top countersignal| < 2.5",
    },
]


def _ist_now():
    import pytz
    return datetime.datetime.now(pytz.timezone("Asia/Kolkata"))


def _clamp(v, lo, hi):
    return max(lo, min(hi, v))


def _market_open() -> bool:
    n = _ist_now()
    tot = n.hour * 60 + n.minute
    return n.weekday() < 5 and (9 * 60 + 15) <= tot <= (15 * 60 + 30)


def _futures_context():
    """Reuse the existing global-markets + Gift Nifty fetchers (cached)."""
    from marketdata.views import _fetch_global_markets, _fetch_gift_nifty_live
    return _fetch_global_markets() or {}, _fetch_gift_nifty_live()


_SINCE_CLOSE_NAMES = {"dow": "Dow fut", "sp500": "S&P 500 fut", "nasdaq": "Nasdaq fut"}
# Shown on the War Room opening card as price · points · % since the close
_SINCE_CLOSE_SHOW = ("Dow fut", "S&P 500 fut", "Nasdaq fut", "Nikkei 225", "Hang Seng",
                     "Crude oil", "Brent crude", "USD/INR")
# Which option side a move favours for Indian indices (display only).
# Equity cues move with NIFTY; oil and a weaker rupee hurt it. Below the
# threshold the move is noise.
_FAVOUR_RULES = {"risk": (0.10, +1), "oil": (0.50, -1), "fx": (0.10, -1)}


def favours(group, pct):
    """'CE' / 'PE' / None — the side a move of ``pct`` % in ``group`` helps."""
    thr, sign = _FAVOUR_RULES.get(group, (None, 0))
    if thr is None or pct is None or abs(pct) < thr:
        return None
    return "CE" if pct * sign > 0 else "PE"


def _quote_group(name, kind):
    if name == "USD/INR":
        return "fx"
    return "oil" if "rude" in name else ("risk" if kind == "risk" else "info")


def _since_close_futures(index):
    """Global risk moves since the Indian close (overnight_monitor), or None.

    Off-hours only. The US futures "change_pct" is the full-day change, part of
    which happened while India was still trading and is already in the close —
    on 2026-10-11 it read GAP-UP +0.31% while the moves since 15:30 IST implied
    only +0.09%.
    """
    from marketdata.overnight_monitor import build_monitor

    last_key = f"{KEY_PREFIX}:sc_last:{index.upper()}"
    mon = build_monitor(index)
    risk = [c for c in mon.get("cues") or [] if c.get("kind") == "risk" and c.get("moved")]
    if not risk or mon.get("implied_gap_pct") is None:
        # A quote fetch can blip; fall back to the last good reading for the
        # same close rather than the full-day change (2026-10-11 10:56: the
        # card flipped FLAT +0.09% → GAP-UP +0.31% for one refresh).
        last = cache.get(last_key)
        return last if last and last.get("since") == mon.get("since") else None
    res = {
        "delta": round(sum(c["pct"] for c in risk) / len(risk), 2),
        "implied": mon["implied_gap_pct"],
        "by_name": {c["name"]: c["pct"] for c in mon.get("cues") or [] if c.get("moved")},
        "since": mon.get("since", ""),
        "quotes": [
            {"name": c["name"], "price": c.get("price"), "ref": c.get("ref"), "pct": c["pct"],
             "chg": round(c["price"] - c["ref"], 2) if c.get("price") is not None and c.get("ref") is not None else None,
             "kind": c.get("kind"), "group": _quote_group(c["name"], c.get("kind")), "pct_us": c.get("pct_us"),
             "chg_us": c.get("chg_us"),
             "favours_us": favours(_quote_group(c["name"], c.get("kind")), c["pct_us"]) if c.get("pct_us") is not None else None,
             "favours": favours(_quote_group(c["name"], c.get("kind")), c["pct"])}
            for n in _SINCE_CLOSE_SHOW for c in mon.get("cues") or []
            # Asian markets only once they have traded since India's close
            if c["name"] == n and (c.get("moved") or n not in ("Nikkei 225", "Hang Seng"))
        ],
    }
    # overnight_monitor already swaps in real GIFT Nifty (NSE IX / Upstox) when available
    res["implied_us"] = mon.get("implied_us_pct", res["implied"])
    if mon.get("gift"):
        res["gift"] = mon["gift"]
    cache.set(last_key, res, 3 * 24 * 3600)
    return res


def _top_headlines(articles):
    """Top 3 market-relevant bullish & bearish headlines by impact score."""
    bulls, bears = [], []
    for a in articles or []:
        if not a.get("is_market_relevant", True):
            continue
        row = {
            "title": a.get("title", "")[:110],
            "source": a.get("source", ""),
            "score": round(float(a.get("score") or a.get("impact") or 0), 1),
        }
        s = a.get("sentiment")
        if s == "BULLISH":
            bulls.append(row)
        elif s == "BEARISH":
            bears.append(row)
    bulls.sort(key=lambda r: r["score"], reverse=True)
    bears.sort(key=lambda r: r["score"], reverse=True)
    return bulls[:3], bears[:3]


def _pick_option(s: float, pmove: float, mkt_open: bool):
    """Map the combined 0–100 score to an option action."""
    if s >= PREDICT_BULLISH_THRESHOLD:
        return "BUY_CE", "Long Call (CE)"
    if s <= PREDICT_BEARISH_THRESHOLD:
        return "BUY_PE", "Long Put (PE)"
    if mkt_open and abs(pmove) >= 1.0:
        return "STRADDLE", "Straddle / Strangle"
    return "WAIT", "Stand Aside"


def _direction(pmove: float, mkt_open: bool):
    if mkt_open:
        if pmove >= 0.25:
            return "UP", "TREND-UP BIAS"
        if pmove <= -0.25:
            return "DOWN", "TREND-DOWN BIAS"
        return "FLAT", "RANGE-BOUND"
    if pmove >= 0.25:
        return "GAP_UP", "GAP-UP EXPECTED"
    if pmove <= -0.25:
        return "GAP_DOWN", "GAP-DOWN EXPECTED"
    return "FLAT", "FLAT OPEN"


def predict_signal(index: str = "NIFTY", force: bool = False) -> dict:
    """Headline fusion: news edge + US futures + Gift Nifty -> predicted signal.

    Returns a dict ready for both the war-room template and the JSON API.
    Then later: never raises; returns a degraded payload on any failure.
    """
    # Market state in the key: an off-hours (since-close) read must never be
    # served once the session opens — the NEWS engine saves signals from it.
    key = f"{KEY_PREFIX}:{index.upper()}:{'live' if _market_open() else 'closed'}"
    if not force:
        hit = cache.get(key)
        if hit:
            return hit

    result = {
        "ok": False,
        "index": index.upper(),
        "reason": "unavailable",
        "updated": _ist_now().strftime("%d %b %H:%M IST"),
    }

    try:
        bundle = get_news_intelligence()
        articles = bundle.get("articles") or []
        sentiment = bundle.get("sentiment") or {}
        news_score = round(float(sentiment.get("score", 50)), 1)

        verdict = compute_option_verdict(articles, sentiment)
        edge = int(verdict.get("edge", 0))
        bull = int(verdict.get("bull", 0))
        bear = int(verdict.get("bear", 0))
        mkt_open = _market_open()

        gm, gn = _futures_context()
        futures_delta = float(gm.get("global_bias_pct") or 0.0)
        futures_bias = gm.get("global_bias") or "MIXED"
        futures = {
            k: (
                {
                    "price": float(gm.get(k, {}).get("price") or 0),
                    "change_pct": float(gm.get(k, {}).get("change_pct") or 0),
                    "trend": gm.get(k, {}).get("trend", "—"),
                }
                if gm.get(k)
                else None
            )
            for k in ("dow", "sp500", "nasdaq")
        }

        gift_pct = float(gn.get("pct") or 0.0) if gn else None
        gift_is_estimate = bool(gn and gn.get("is_estimate", True))
        gift_src = (gn or {}).get("source", "")

        # Market closed: measure the global move from the Indian close, not the
        # US full-day change. In session nothing changes (NEWS signals are only
        # saved 09:30–15:15, so this never feeds a trade).
        futures_basis = "day change"
        since_close_quotes = None
        gift_real = None
        implied_us = None
        if not mkt_open:
            try:
                sc = _since_close_futures(index.upper())
            except Exception as exc:
                logger.warning("news predict: since-close moves unavailable: %s", exc)
                sc = None
            if sc:
                futures_delta = sc["delta"]
                futures_bias = (
                    "BULLISH" if futures_delta > 0.15 else "BEARISH" if futures_delta < -0.15 else "MIXED"
                )
                for k, name in _SINCE_CLOSE_NAMES.items():
                    if futures.get(k) and name in sc["by_name"]:
                        pct = sc["by_name"][name]
                        futures[k]["change_pct"] = pct
                        futures[k]["trend"] = "▲" if pct > 0 else "▼" if pct < 0 else "—"
                if sc.get("gift"):
                    # Real GIFT Nifty move since India's close (marketdata/gift_nifty.py)
                    gift_pct, gift_is_estimate, gift_src = sc["implied"], False, sc["gift"].get("source") or "GIFT Nifty"
                elif gift_pct is None or gift_is_estimate:
                    gift_pct, gift_is_estimate, gift_src = sc["implied"], True, "Since-close est."
                futures_basis = f"since India close ({sc['since']})"
                since_close_quotes = list(sc.get("quotes") or []) or None
                gift_real = sc.get("gift")
                implied_us = sc.get("implied_us")
                # India's own crude benchmark (MCX, ₹/bbl) from Upstox, when logged in
                try:
                    from marketdata.mcx_quotes import crude_quote

                    mcx = crude_quote()
                except Exception:
                    mcx = None
                if mcx and since_close_quotes is not None:
                    at = next((i for i, q in enumerate(since_close_quotes) if q["group"] == "oil"), len(since_close_quotes))
                    since_close_quotes.insert(at, {
                        "name": "MCX crude", "price": mcx["price"], "ref": round(mcx["price"] - mcx["chg"], 1),
                        "chg": mcx["chg"], "pct": mcx["pct"], "kind": "warn", "group": "oil", "inr": True,
                        "favours": favours("oil", mcx["pct"]), "note": f"{mcx['symbol']} · last session",
                    })

        # Predicted NIFTY move: Gift Nifty is the market's own read of the
        # US-session carryover; fall back to the 0.5x futures proxy.
        pmove = (
            gift_pct
            if gift_pct is not None and gift_is_estimate
            else round(futures_delta * 0.5, 2)
        )
        # During live hours gift is the real NIFTY % change — still the best
        # near-term momentum read for the next swing.
        if gift_pct is not None and not gift_is_estimate:
            pmove = gift_pct
        pmove = round(_clamp(pmove, -2.5, 2.5), 2)

        # ── Combine into a 0–100 directional score ──────────────────────
        news_contrib = _clamp(edge * 1.5, -16.0, 16.0)
        futures_contrib = _clamp(futures_delta * 6.0, -18.0, 18.0)
        gift_contrib = (
            _clamp(gift_pct * 8.0, -10.0, 10.0) if gift_pct is not None else 0.0
        )
        s = round(_clamp(50.0 + news_contrib + futures_contrib + gift_contrib, 0.0, 100.0))

        option, option_label = _pick_option(s, pmove, mkt_open)
        direction, direction_label = _direction(pmove, mkt_open)

        # ── Confluence gates ────────────────────────────────────────────
        want_bull = option in ("BUY_CE",) or (option == "WAIT" and s > 50)
        # For STRADDLE treat gates as non-blocking (event-driven move either way)
        if option == "STRADDLE":
            want_bull = None

        gate_vals = {}
        if want_bull is None:
            gate_vals = {"futures": True, "news": abs(edge) >= 1, "gift": gift_pct is not None,
                         "score": True, "friction": True}
        else:
            gate_vals["futures"] = (
                (futures_delta > 0.15) if want_bull else (futures_delta < -0.15)
            )
            gate_vals["news"] = (edge >= 2) if want_bull else (edge <= -2)
            # Missing Gift Nifty data is UNKNOWN, never positive evidence.
            gate_vals["gift"] = (
                (gift_pct > 0.10) if want_bull else (gift_pct < -0.10)
            ) if gift_pct is not None else False
            gate_vals["score"] = (news_score >= 57) if want_bull else (news_score <= 43)

        # Friction: strongest headline against the predicted direction.
        #
        # Correctness fixes (threshold 2.5 itself is UNCHANGED):
        #  * _top_headlines() carries a per-headline impact "score" which is a
        #    0+ magnitude, not a signed value. The old max(key=score) therefore
        #    selected the WEAKEST opposing headline whenever the pool was
        #    non-empty (a row scoring 0.0 beat every real headline), so the
        #    friction gate almost never engaged.
        #  * For a BUY_PE call the old branch took `max(bulls, key=score)`.
        #    Even once the weakest-row bug is fixed, max() on a 0+ magnitude
        #    picks the LEAST bearish bull, so bearish friction could never
        #    block a BUY_PE. The opposition is now the max ABSOLUTE magnitude.
        bulls, bears = _top_headlines(articles)
        try:
            if want_bull is True:
                _opposing_pool = bears
            elif want_bull is False:
                _opposing_pool = bulls
            else:
                _opposing_pool = []
            opposing = max(
                (_opposing_pool or [{}]),
                key=lambda r: abs(float(r.get("score") or 0.0)),
            )
            opp_score = abs(float(opposing.get("score") or 0.0))
        except Exception:
            opp_score, opposing = 0.0, {}
        # STRADDLE (want_bull is None) deliberately has no directional
        # opposition, so the gate stays open — unchanged behaviour.
        # "No opposing headline" is only evidence when there ARE headlines to
        # oppose; with zero relevant articles it is unknown, not confirmation.
        n_relevant = sum(1 for a in articles if a.get("is_market_relevant", True))
        if want_bull is None:
            gate_vals["friction"] = opp_score < 2.5
        else:
            gate_vals["friction"] = n_relevant > 0 and opp_score < 2.5
        # Opposition actually observed (not merely "no evidence")
        _opposed = opp_score >= 2.5
        friction = opposing if _opposed else None

        # Opposing headline in play but not fatal — still nerves the thesis
        if _opposed and friction:
            friction = {
                "title": friction.get("title", ""),
                "score": round(opp_score, 1),
            }

        conf = 50
        conf += sum(1 for v in gate_vals.values() if v) * 8
        conf += _clamp(abs(edge) * 2, 0, 10)
        conf += _clamp(abs(futures_delta) * 6, 0, 8)
        if _opposed:
            conf -= 12
        if abs(pmove) < 0.2:
            conf -= 5
        conf = round(_clamp(conf, 25, 92))

        severity = "STRONG" if conf >= 80 else "MODERATE" if conf >= 60 else "WEAK"

        setups = {
            "BUY_CE": "Buy NIFTY ATM CALL on dips · SL = premium −30% · T1 = premium +35% · force-exit 2:30 PM IST",
            "BUY_PE": "Buy NIFTY ATM PUT on rallies · SL = premium −30% · T1 = premium +35% · force-exit 2:30 PM IST",
            "STRADDLE": "Event straddle — buy ATM CE + PE, exit on 2x premium or abort the losing leg",
            "WAIT": "No fresh premium trade · wait for news+futures to align before paying theta",
        }

        take = fmt_takeaway(
            direction, pmove, option,
            s=s, news_score=news_score, edge=edge, bull=bull, bear=bear,
            futures_delta=futures_delta, futures_bias=futures_bias,
            gift_pct=gift_pct, friction=friction, mkt_open=mkt_open,
        )

        result = {
            "ok": True,
            "index": index.upper(),
            "horizon": "INTRADAY" if mkt_open else "NEXT OPEN",
            "direction": direction,
            "direction_label": direction_label,
            "predicted_move": round(pmove, 2),
            "option": option,
            "option_label": option_label,
            "conf_pct": conf,
            "severity": severity,
            "score": s,
            "news_score": news_score,
            "news_bias": "Bullish" if news_score >= 57 else "Bearish" if news_score <= 43 else "Neutral",
            "news_edge": {
                "bull": bull,
                "bear": bear,
                "edge": edge,
                "window_h": int(verdict.get("window_h", 6)),
            },
            "futures_delta": round(futures_delta, 2),
            "futures_bias": futures_bias,
            "futures_basis": futures_basis,
            "futures": futures,
            "since_close_quotes": since_close_quotes,
            "gift_real": gift_real,
            "implied_us": implied_us,
            "gift_nifty": (
                {"pct": round(gift_pct, 2), "is_estimate": gift_is_estimate, "source": gift_src}
                if gift_pct is not None
                else None
            ),
            "gate_vals": {g["key"]: bool(v) for g, v in zip(GATES, gate_vals.values())},
            "gates": GATES,
            # A NEWS-labelled signal must rest on actual qualifying news:
            # relevant articles exist AND a news-derived gate is met.
            "news_articles": n_relevant,
            "news_evidence": bool(
                n_relevant >= NEWS_MIN_RELEVANT_ARTICLES
                and (gate_vals.get("news") or gate_vals.get("score"))
                and not _opposed
            ),
            # Explicit conflict state: a strong headline opposes the direction.
            "news_conflict": bool(_opposed),
            "confluence_met": sum(1 for v in gate_vals.values() if v),
            "confluence_total": len(gate_vals),
            "friction": friction,
            "top_bulls": bulls,
            "top_bears": bears,
            "setup": setups.get(option, setups["WAIT"]),
            "takeaway": take,
            "updated": _ist_now().strftime("%d %b %H:%M IST"),
        }
        cache.set(key, result, CACHE_TTL)
    except Exception as exc:  # degrades to an empty, explicit card
        result = {
            "ok": False,
            "index": index.upper(),
            "reason": str(exc)[:160],
            "updated": _ist_now().strftime("%d %b %H:%M IST"),
        }
    return result


def fmt_takeaway(direction, pmove, option, **kw) -> str:
    """One-line human readout for the war-room card."""
    fr = kw.get("friction")
    if kw.get("mkt_open"):
        head = f"Live read: NIFTY trending {direction} ({pmove:+.2f}%)."
    else:
        head = f"Expected open {direction.replace('_', ' ')} {pmove:+.2f}%."
    if option == "WAIT" and not fr:
        return (
            f"{head} News+futures don't align yet (score {kw['s']}) — "
            f"buyers stay flat until 9:15 confirms a leg."
        )
    if option == "STRADDLE":
        return (
            f"{head} Big move odds but no clean news edge — an event straddle "
            f"captures whichever leg fires."
        )
    side = "call" if option == "BUY_CE" else "put"
    want_bull = option == "BUY_CE"
    fut_d = kw.get("futures_delta", 0.0) or 0.0
    gift_p = kw.get("gift_pct")
    fut_strong = abs(fut_d) >= 0.15
    gift_strong = gift_p is not None and abs(gift_p) >= 0.10
    if fut_strong and ((fut_d > 0) == want_bull):
        align = (
            f"News edge {kw['bull']}:{kw['bear']} and US futures ({fut_d:+.2f}%) "
            f"both lean {side.upper()}."
        )
    elif gift_strong and ((gift_p > 0) == want_bull):
        align = (
            f"News edge {kw['bull']}:{kw['bear']} and Gift Nifty ({gift_p:+.2f}%) "
            f"both lean {side.upper()}."
        )
    else:
        align = (
            f"News edge {kw['bull']}:{kw['bear']} drives the call while "
            f"futures ({fut_d:+.2f}%) / Gift Nifty stay flat — tighter entry."
        )
    if fr:
        frt = (fr or {}).get("title", "")
        return (
            f"{head} Bias is {side.upper()} but a countersignal headline is live: "
            f"“{frt[:60]}” — trail tight below {pmove:+.2f}%."
        )
    return f"{head} {align} Score {kw['s']} favours {side.upper()} premium."


def predict_signal_json(request) -> dict:
    """Django view helper -> JSON-serializable payload for the war-room poll."""
    index = (request.GET.get("index") or "NIFTY").upper()
    payload = predict_signal(index, force=request.GET.get("force") == "1")
    try:   # honest closed-market wording (display only) — marketdata/open_call_label.py
        from marketdata.news_since_close import build as _nsc
        from marketdata.open_call_label import apply as _label

        payload = _label(payload, (_nsc(index=index) or {}).get("lean"))
    except Exception:
        pass
    return payload


def _json_dumps_safe(payload: dict) -> str:
    import datetime

    def _default(o):
        if isinstance(o, (datetime.datetime, datetime.date)):
            return o.isoformat()
        return str(o)

    return json.dumps(payload, default=_default)


# Re-export for the view layer
def predict_signal_api(request) -> str:
    from django.http import JsonResponse

    return JsonResponse(predict_signal_json(request))


# Backward-compat: keep the Optional import used by earlier drafts
__all__ = ["predict_signal", "predict_signal_json", "predict_signal_api", "GATES"]