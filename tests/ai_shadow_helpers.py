"""Shadow-analysis helpers for the AI-vs-deterministic comparison (2026-09-10).

TEST-ONLY. NOT imported by production code. Do not move into marketdata/.

The helpers reproduce the EXACT aggregation arithmetic and downstream gates of
marketdata.master_signal_engine.compute_master_signal + accounts/signal_engine.py
so we can answer "does AI change the real trading decision?" without running the
full engine or making any provider or broker call.

POST-P0 (2026-09-10) the engine applies a HARD BOUNDARY: Claude + Gemini votes
are ADVISORY SHADOW ONLY and never enter aggregation. The authoritative outcome
is computed from the deterministic market-data field alone, so both paths below
are IDENTICAL BY CONSTRUCTION:

  NO AI   -> engine lines 2716-2767 (aggregation) on the base field
  WITH AI -> SAME aggregation (AI never influences net/bull/bear/conf/direction)

AI provider output is captured separately (see shadow_summary) purely for UI
display + audit, mirroring the engine's ai_shadow block (master_signal_engine
lines ~2776-2871).
"""

from marketdata import master_signal_engine as _mse

# Builders that need live/networked/DB data (CVD, GEX, orderflow, MTF,
# sensibull, US markets, macro news, SMC, traps, TRE, intraday velocity).
# They return None pre-market / without a populated cache, so the shadow field
# (identical for BOTH paths) is built from the pure deterministic builders only.
LIVE_DATA_BUILDERS = (
    "_build_orderflow_signal",
    "_build_mtf_signal",
    "_build_sensibull_signal",
    "_build_us_markets_signal",
    "_build_macro_news_signal",
    "_build_smc_signal",
    "_build_gex_signal",
    "_build_trap_detection_signal",
    "_build_tre_signal",
    "_build_intraday_velocity_signal",
)


def ai_vote(model, bias, confidence, reason="shadow test"):
    """Mimic _build_ai_signal/_build_gemini_signal quantization exactly.

    Engine lines 1441-1454 (Claude) / 1530-1543 (Gemini):
        NEUTRAL or confidence < 60  -> weight 0 (no directional impact)
        >= 75                       -> weight +/-10
        60 <= conf < 75             -> weight +/-6
    """
    if bias not in ("BULLISH", "BEARISH") or confidence < 60:
        bias, weight = "NEUTRAL", 0
    else:
        weight = 10 if confidence >= 75 else 6
    return _mse._sig(
        model, "pattern", bias, f"{bias[:4]} {confidence}%", f"{model}: {reason}", weight
    )


def consensus(ai, gemini):
    """OBSOLETE as of the P0 hard boundary (2026-09-10).

    This captured the pre-hardening dual-model split-NEUTRALISATION that was
    part of AI aggregation. The hardened engine records split votes RAW in
    ai_shadow (DISAGREE) and never uses them. Retained only so legacy tests can
    stand; shadow/PARITY users must call shadow_paths or shadow_summary instead.
    """
    if ai and gemini:
        c_bias, g_bias = ai["bias"], gemini["bias"]
        if c_bias != "NEUTRAL" and g_bias != "NEUTRAL" and c_bias != g_bias:
            ai = _mse._sig(
                "AI\u00b7Claude", "pattern", "NEUTRAL", ai["value"] + "\u26a1",
                "Claude says %s but Gemini says %s. AI split \u2014 no edge." % (c_bias, g_bias), 0,
            )
            gemini = _mse._sig(
                "AI\u00b7Gemini", "pattern", "NEUTRAL", gemini["value"] + "\u26a1",
                "Gemini says %s but Claude says %s. AI split \u2014 wait." % (g_bias, c_bias), 0,
            )
    return ai, gemini


def shadow_summary(ai, gemini):
    """Advisory-only shadow record (mirrors the engine's ai_shadow block,
    master_signal_engine ~2776-2871). NEVER feeds aggregation.

    agreement: AGREE | DISAGREE | ONE_PRESENT | NONE
    """
    present = [s for s in (ai, gemini) if s]
    if ai and gemini:
        agreement = "AGREE" if ai["bias"] == gemini["bias"] else "DISAGREE"
    elif ai or gemini:
        agreement = "ONE_PRESENT"
    else:
        agreement = "NONE"
    return {
        "advisory_only": True,
        "agreement": agreement,
        "signals": present,
        "available": len(present),
    }


def _aggregate(signals, weekday_ist):
    """Exact port of the engine aggregation (deterministic-only). AI votes are
    ADVISORY SHADOW and are structurally excluded from `signals` (P0 hard
    boundary, master_signal_engine ~2776), so callers must pass the base
    deterministic field alone."""
    bull = sum(1 for s in signals if s["bias"] == "BULLISH")
    bear = sum(1 for s in signals if s["bias"] == "BEARISH")
    net = sum(s["score"] for s in signals)

    dir_abs = [abs(s["score"]) for s in signals if s["bias"] != "NEUTRAL" and s["score"] != 0]
    dmax = sum(dir_abs) or 1
    raw = abs(net) / dmax * 100 if dir_abs else 0
    active = len([s for s in signals if s["bias"] != "NEUTRAL" and s["score"] != 0])
    if active < 2:
        raw = min(raw, 45)
    elif active < 3:
        raw = min(raw, 65)
    conf = min(100, round(raw))
    if weekday_ist == 2:  # Wednesday penalty
        conf = max(0, conf - 12)
    if net > 5:
        direction = "BULLISH"
    elif net < -6:
        direction = "BEARISH"
    else:
        direction = "NEUTRAL"
    return {
        "net_score": net,
        "bull_score": bull,
        "bear_score": bear,
        "conf_pct": conf,
        "direction": direction,
        "active_signals": active,
        "directional_sum": dmax,
    }


def build_deterministic_field(cls):
    """Deterministic, offline-safe subset of the engine's signal field.

    Invokes the real _build_*_signal() pure functions with fixed inputs. The
    live-data builders (CVD/GEX/orderflow/MTF/...) are excluded from BOTH paths
    (they are None pre-market / on empty cache), so the only difference between
    the shadow paths is AI presence.
    """
    field = []
    push = lambda s: field.append(s) if s else None

    _fall = (cls["day_high"] - cls["spot"]) / cls["day_high"] * 100 if cls.get("day_high") and cls["day_high"] > cls["spot"] else 0.0
    _rally = (cls["spot"] - cls["day_low"]) / cls["day_low"] * 100 if cls.get("day_low") and cls["spot"] > cls["day_low"] else 0.0
    p = _mse._build_pcr_signal(cls["pcr"])
    if (cls["live_pct"] <= -1.0 or _fall >= 0.4) and p and p["bias"] == "BULLISH":
        p = _mse._sig("PCR", "pcr", "NEUTRAL", p["value"], "PCR bullish overridden \u2014 OI lags price.", 0)
    elif (cls["live_pct"] >= 1.0 or _rally >= 0.4) and p and p["bias"] == "BEARISH":
        p = _mse._sig("PCR", "pcr", "NEUTRAL", p["value"], "PCR bearish overridden \u2014 OI lags price.", 0)
    push(p)
    push(_mse._build_vix_signal(cls["vix"]))
    push(_mse._build_iv_rank_signal(cls["vix"]))
    push(_mse._build_oi_signal(cls.get("top_call_oi"), cls.get("top_put_oi"), cls["spot"]))
    push(_mse._build_oi_change_signal(cls.get("top_call_oi"), cls.get("top_put_oi"), cls.get("option_data") or []))
    push(_mse._build_maxpain_signal(float(cls.get("max_pain") or 0), cls["spot"]))
    push(_mse._build_pivot_signal(cls.get("pivot"), cls["spot"]))
    push(_mse._build_cpr_signal(cls.get("pivot"), cls["spot"]))
    push(_mse._build_fii_signal(cls.get("net_flow")))
    push(_mse._build_momentum_signal(cls["live_pct"]))
    push(_mse._build_banknifty_signal(cls.get("banknifty_change_pct")))
    push(_mse._build_global_cue_signal(cls.get("gift_nifty_change_pct")))
    push(_mse._build_backtest_signal(cls.get("backtest_winrate")))
    push(_mse._build_vp_signal(cls.get("vp_data"), cls["spot"], cls["step"]))
    push(_mse._build_hist_signal(cls.get("hist_ctx"), cls["spot"]))
    return field


def shadow_paths(base_field, weekday_ist, ai=None, gemini=None):
    """HARDENED PATH A == PATH B by construction.

    Post-P0 (2026-09-10) the engine's authoritative aggregation consumes ONLY
    the deterministic field. AI votes (ai/gemini) never enter it, so both paths
    yield the idempotent same outcome. The AI vote arguments are kept so callers
    can label the advisory shadow; use shadow_summary() for the advisory record.
    """
    no_ai = _aggregate(base_field, weekday_ist)
    return no_ai, no_ai


def apply_engine_gates(outcome, field, dte, cls):
    """Mirror engine no-trade + derivatives-confirmation gates (2920-2998).

    Returns (direction, conf, veto_reason) AFTER the gates, exactly as the
    engine would surface. Returns even when vetoed so callers can compare.
    """
    direction, conf = outcome["direction"], outcome["conf_pct"]
    vix_f, pcr_f, live_pct = cls["vix"], cls["pcr"], cls["live_pct"]

    veto = None
    if vix_f > 26:
        veto = f"VIX {vix_f:.1f} dangerously high"
    elif direction == "NEUTRAL":
        veto = "No clear directional signal (mixed)"

    _deriv_confirming = sum(
        1
        for s in field
        if s.get("key") in _mse._DERIVATIVES_KEYS
        and s["bias"] not in ("NEUTRAL",) and s["score"] != 0
        and ((direction == "BULLISH" and s["bias"] == "BULLISH")
             or (direction == "BEARISH" and s["bias"] == "BEARISH"))
    )
    if _deriv_confirming < 2:
        conf = min(conf, 65)

    if not veto and dte == 0 and conf < 68:
        veto = f"Expiry day with only {conf}% confidence"
    elif not veto and direction not in ("NEUTRAL",):
        step = cls["step"]
        _ce, _pe = cls.get("atm_ce_ltp") or 0.0, cls.get("atm_pe_ltp") or 0.0
        if _ce > 0 and _pe > 0 and _ce / _pe > 1.6 and direction == "BEARISH" and conf < 65:
            veto = "PE entry risky \u2014 IV skew prices upside"
        elif _ce > 0 and _pe > 0 and (1 / (_ce / _pe)) > 1.6 and direction == "BULLISH" and conf < 65:
            veto = "CE entry risky \u2014 IV skew prices downside"
    return direction, conf, veto


def confidence_label(conf):
    return "HIGH" if conf >= 65 else ("MEDIUM" if conf >= 40 else "LOW")


def decision(outcome, field, dte, cls, on_expiry=False, entry_lo=0.0):
    """Full autotrade-eligibility mirror (engine gates + accounts 1433-1515)."""
    direction, conf, veto = apply_engine_gates(outcome, field, dte, cls)
    if direction == "NEUTRAL":
        return {"trade_side": "", "confidence_label": "-", "eligible": False,
                "reason": veto or "NEUTRAL \u2014 engine no-trade", "direction": "NEUTRAL", "confidence": conf}
    trade_side = "CE" if direction == "BULLISH" else "PE"
    label = confidence_label(conf)
    reason = []
    if veto:
        reason.append(veto)
    if 2 <= dte <= 3 and conf < 70:
        reason.append(f"dte {dte} conf<70 (got {conf})")
    if entry_lo > 0 and entry_lo < 30:
        reason.append(f"premium <30 (got {entry_lo:.0f})")
    if conf < 62:
        reason.append(f"conf<62 floor (got {conf})")
    eligible = not reason
    return {"trade_side": trade_side, "confidence_label": label, "eligible": eligible,
            "reason": "; ".join(reason) or None, "direction": direction,
            "confidence": conf}


def levels_for(direction, cls, conf_pct):
    """ASSET levels via the real _dynamic_targets. AI never picks strikes; the
    conf_pct argument is the ONLY path by which AI can scale target width."""
    st, _lt = _mse._dynamic_targets(
        direction, cls["spot"], cls["atm"], cls["step"], cls["vix"], cls["dte"],
        cls["live_pct"], cls["index"], cls["atm_ce_ltp"], cls["atm_pe_ltp"],
        conf_pct=conf_pct,
    )
    return st


def quality_grade(conf, vix, dte):
    g, _label, _color = _mse._quality_grade(conf, vix, dte)
    return g


def pinned_datetime_module(fixed=None):
    """``datetime`` stand-in whose ``datetime.now`` is fixed (Tue 2026-09-29 11:00 IST)."""
    import datetime as _real
    import types

    import pytz

    fixed = fixed or pytz.timezone("Asia/Kolkata").localize(_real.datetime(2026, 9, 29, 11, 0))

    class _PinnedDateTime(_real.datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed.astimezone(tz) if tz else fixed.replace(tzinfo=None)

    shim = types.ModuleType("datetime")
    shim.__dict__.update(_real.__dict__)
    shim.datetime = _PinnedDateTime
    return shim
