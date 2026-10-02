"""
MBIE MarketStateSerializer — deterministic state snapshot at time T.

READ-ONLY.  Never mutates source data.  Never makes network calls.
Reads from: existing Redis cache, existing DB, existing already-computed functions.
Never places orders, never modifies signals, never calls AI/LLM.
"""
from __future__ import annotations

import logging
import math
import traceback
from datetime import datetime, date
from typing import Optional, Any

import pytz
from django.utils import timezone

from mbie.schemas import (
    MarketState, Identity, Price, MarketStructure, VwapProfile,
    Options, Orderflow, Traps, Institutional, SignalContext,
    DataQuality, FieldMeta, Provenance,
    _present, _missing, _synthetic,
    FRESHNESS_FRESH, FRESHNESS_STALE, FRESHNESS_MISSING,
    FRESHNESS_SYNTHETIC, FRESHNESS_HISTORICAL,
)

logger = logging.getLogger("mbie.state")

IST = pytz.timezone("Asia/Kolkata")
SUPPORTED_INDICES = ("NIFTY", "SENSEX", "BANKNIFTY")


# ── Public API ──────────────────────────────────────────────────────────────

def snapshot(index: str, *, now: Optional[datetime] = None) -> MarketState:
    """
    Build a deterministic MarketState snapshot for `index`.

    Reads from existing caches/DB.  Never mutates source data.
    Never makes network calls.  All exceptions are caught and
    represented as missing provenance, never raised.

    `now` is an optional fixed instant (IST) used for the observation
    timestamp and freshness; defaults to the current time.
    """
    index = _normalize_index(index)
    if now is None:
        now = timezone.now().astimezone(IST)
    now = now.astimezone(IST)
    ts_str = now.isoformat()
    trade_date = now.date().isoformat()

    identity = _build_identity(index, ts_str, trade_date, now)
    price = _build_price(index, now)
    market_structure = _build_market_structure(index)
    vwap_profile = _build_vwap_profile(index)
    options = _build_options(index, now)
    orderflow = _build_orderflow(index)
    traps = _build_traps(index)
    institutional = _build_institutional(index)
    signal_context = _build_signal_context(index, now)
    data_quality = _assess_quality(
        identity, price, market_structure, vwap_profile,
        options, orderflow, traps, institutional, signal_context,
    )

    return MarketState(
        identity=identity,
        price=price,
        market_structure=market_structure,
        vwap_profile=vwap_profile,
        options=options,
        orderflow=orderflow,
        traps=traps,
        institutional=institutional,
        signal_context=signal_context,
        data_quality=data_quality,
    )


# ── Index helpers ───────────────────────────────────────────────────────────

def _normalize_index(index: str) -> str:
    idx = index.strip().upper()
    if idx not in SUPPORTED_INDICES:
        raise ValueError(f"Unsupported index: {index!r}. Must be one of {SUPPORTED_INDICES}")
    return idx


def _safe(fn, *args, **kwargs):
    """Call `fn(*args, **kwargs)`; return result or None on any exception."""
    try:
        return fn(*args, **kwargs)
    except Exception:
        logger.debug("_safe(%s) failed: %s", getattr(fn, "__name__", "?"), traceback.format_exc())
        return None


# ── A. Identity / Session ──────────────────────────────────────────────────

def _build_identity(index: str, ts_str: str, trade_date: str, now) -> Identity:
    phase = _safe(_session_phase, now)
    return Identity(
        index=index,
        timestamp=ts_str,
        trading_date=trade_date,
        session_phase=_present(
            phase.get("phase") if phase else None,
            source="marketdata.execution_engine.session_phase",
            observed_at=ts_str,
            freshness=FRESHNESS_FRESH if phase else FRESHNESS_MISSING,
        ) if phase else _missing("marketdata.execution_engine.session_phase"),
    )


def _session_phase(now: datetime) -> dict:
    from marketdata.execution_engine import session_phase
    return session_phase(now=now)


# ── B. Price ────────────────────────────────────────────────────────────────

def _build_price(index: str, now) -> Price:
    dc = _safe(_dc_get, index)
    age_s = _safe(_dc_get_age, index)

    if dc is None:
        return Price()

    ts = dc.get("ts", "")
    from optionchain.quote_provenance import payload_age
    freshness = _freshness_from_age(payload_age(dc, age_s, now=now))

    ltp = dc.get("spot")
    chg = dc.get("change_pct")
    dhigh = dc.get("day_high")
    dlow = dc.get("day_low")

    atr = _safe(_compute_atr, index)
    atr_meta = _present(atr, source="marketdata.models_indicators.ATRIndicator",
                        freshness=FRESHNESS_HISTORICAL) if atr is not None else _missing("marketdata.models_indicators.ATRIndicator (empty)")

    return Price(
        ltp=_present(ltp, source="optionchain.data_cache", observed_at=ts, freshness=freshness) if ltp is not None else _missing("optionchain.data_cache"),
        change_pct=_present(chg, source="optionchain.data_cache", observed_at=ts, freshness=freshness) if chg is not None else _missing("optionchain.data_cache"),
        day_high=_present(dhigh, source="optionchain.data_cache", observed_at=ts, freshness=freshness) if dhigh is not None else _missing("optionchain.data_cache"),
        day_low=_present(dlow, source="optionchain.data_cache", observed_at=ts, freshness=freshness) if dlow is not None else _missing("optionchain.data_cache"),
        atr=atr_meta,
    )


def _dc_get(index):
    from optionchain.data_cache import get
    return get(index)


def _dc_get_age(index):
    from optionchain.data_cache import get_age
    return get_age(index)


def _dc_dte(expiry):
    """Canonical days-to-expiry for the cached expiry string (None when
    missing/garbage; expiry day => 0)."""
    from marketdata.expiry_calendar import dte_from_expiry
    return dte_from_expiry(expiry)


def _freshness_from_age(age_s) -> str:
    if age_s is None:
        return FRESHNESS_MISSING
    if age_s < 90:
        return FRESHNESS_FRESH
    if age_s < 300:
        return FRESHNESS_STALE
    return FRESHNESS_MISSING


def _compute_atr(index: str) -> Optional[float]:
    """Read latest ATRIndicator row. Returns atr_value or None."""
    from marketdata.models_indicators import ATRIndicator
    row = ATRIndicator.objects.filter(index=index).order_by("-date").first()
    if row and row.atr_value:
        return float(row.atr_value)
    return None


# ── C. Market Structure ─────────────────────────────────────────────────────

def _build_market_structure(index: str) -> MarketStructure:
    mse = _safe(_get_mse, index)
    if mse is None or mse.get("candle_count") == 0:
        return MarketStructure()

    ts = mse.get("index", index)
    return MarketStructure(
        structure_type=_present(mse.get("structure_type"), source="services.market_structure_engine.run_mse"),
        events=_present(mse.get("recent_events", []), source="services.market_structure_engine.run_mse"),
        bos=_present(mse.get("bos"), source="services.swing_detector.detect_bos"),
        choch=_present(mse.get("choch"), source="services.swing_detector.detect_choch"),
        bull_trap=_present(mse.get("bull_trap", False), source="services.swing_detector.detect_bull_trap"),
        bear_trap=_present(mse.get("bear_trap", False), source="services.swing_detector.detect_bear_trap"),
        liquidity_sweep=_present(mse.get("liquidity_sweep"), source="services.swing_detector.detect_liquidity_sweep"),
        displacement=_present(mse.get("displacement"), source="services.swing_detector.detect_displacement"),
        prev_day_high=_present(mse.get("prev_day_high"), source="services.market_structure_engine"),
        prev_day_low=_present(mse.get("prev_day_low"), source="services.market_structure_engine"),
        opening_range_high=_present(mse.get("opening_range_high"), source="services.market_structure_engine"),
        opening_range_low=_present(mse.get("opening_range_low"), source="services.market_structure_engine"),
        market_structure_score=_present(mse.get("market_structure_score"), source="services.market_structure_engine.run_mse"),
        institutional_bias_score=_present(mse.get("institutional_bias_score"), source="services.market_structure_engine.run_mse"),
        trade_readiness_score=_present(mse.get("trade_readiness_score"), source="services.market_structure_engine.run_mse"),
        narrative=_present(mse.get("narrative"), source="services.market_structure_engine.run_mse"),
    )


def _get_mse(index):
    from marketdata.services.market_structure_engine import get_mse_result
    return get_mse_result(index)


# ── D. VWAP / Volume Profile ────────────────────────────────────────────────

def _build_vwap_profile(index: str) -> VwapProfile:
    levels = _safe(_get_intraday_levels, index)
    vpie = _safe(_get_vpie, index)

    if levels is None and vpie is None:
        return VwapProfile()

    # Prefer VPIE for POC/VAH/VAL (tick-based, more accurate).
    # Prefer intraday_data for VWAP (purpose-built).
    poc = (vpie or {}).get("poc") or (levels or {}).get("poc")
    vah = (vpie or {}).get("vah") or (levels or {}).get("vah")
    val = (vpie or {}).get("val") or (levels or {}).get("val")
    vwap = (levels or {}).get("vwap") or (vpie or {}).get("poc")
    profile_bias = (vpie or {}).get("profile_bias")

    def _lvl(val, src, fld):
        if val is not None:
            return _present(val, source=src)
        return _missing(src)

    return VwapProfile(
        vwap=_lvl(vwap, "traps.intraday_data.get_intraday_levels", "vwap"),
        poc=_lvl(poc, "services.volume_profile_engine" if vpie else "traps.intraday_data", "poc"),
        vah=_lvl(vah, "services.volume_profile_engine" if vpie else "traps.intraday_data", "vah"),
        val=_lvl(val, "services.volume_profile_engine" if vpie else "traps.intraday_data", "val"),
        profile_bias=_present(profile_bias, source="services.volume_profile_engine") if profile_bias else _missing("services.volume_profile_engine"),
        has_data=_present((levels or {}).get("has_data", False), source="traps.intraday_data"),
    )


def _get_intraday_levels(index):
    from traps.intraday_data import get_intraday_levels
    return get_intraday_levels(index)


def _get_vpie(index):
    from marketdata.services.volume_profile_engine import get_vpie_result
    return get_vpie_result(index)


# ── E. Options ──────────────────────────────────────────────────────────────

def _build_options(index: str, now) -> Options:
    dc = _safe(_dc_get, index)
    if dc is None:
        return Options()

    ts = dc.get("ts", "")
    # Mirror the price domain: options values come from the SAME data_cache as
    # price, so staleness must be threaded through `_dc_get_age` instead of
    # being hardcoded FRESH (MBIE report §12 limitation #1).
    age_s = _safe(_dc_get_age, index)
    from optionchain.quote_provenance import payload_age
    freshness = _freshness_from_age(payload_age(dc, age_s, now=now))

    return Options(
        pcr=_present(dc.get("pcr"), source="optionchain.data_cache", observed_at=ts, freshness=freshness),
        max_pain=_present(dc.get("max_pain"), source="optionchain.data_cache", observed_at=ts, freshness=freshness),
        ce_wall_strike=_present(dc.get("ce_wall"), source="optionchain.data_cache", observed_at=ts, freshness=freshness),
        pe_wall_strike=_present(dc.get("pe_wall"), source="optionchain.data_cache", observed_at=ts, freshness=freshness),
        total_call_oi=_present(dc.get("total_call_oi"), source="optionchain.data_cache", observed_at=ts, freshness=freshness),
        total_put_oi=_present(dc.get("total_put_oi"), source="optionchain.data_cache", observed_at=ts, freshness=freshness),
        atm_strike=_present(dc.get("atm"), source="optionchain.data_cache", observed_at=ts, freshness=freshness),
        atm_ce_ltp=_present(dc.get("atm_ce"), source="optionchain.data_cache", observed_at=ts, freshness=freshness),
        atm_pe_ltp=_present(dc.get("atm_pe"), source="optionchain.data_cache", observed_at=ts, freshness=freshness),
        atm_iv=_present(dc.get("atm_iv"), source="optionchain.data_cache", observed_at=ts, freshness=freshness),
        expiry=_present(dc.get("expiry"), source="optionchain.data_cache", observed_at=ts, freshness=freshness),
        dte=_build_dte(dc, ts, freshness),
        chain_source=_present(dc.get("source", "unknown"), source="optionchain.data_cache", observed_at=ts, freshness=freshness),
    )


def _build_dte(dc: dict, ts: str, freshness: str):
    """DTE (days-to-expiry) for the contract the cached expiry refers to,
    computed from the canonical expiry calendar. Missing expiry / unparseable
    value -> present-as-none provenance stays missing (never a fabricated DTE)."""
    expiry = dc.get("expiry")
    if not expiry:
        return _missing("optionchain.data_cache", "no expiry in cache")
    dte = _safe(_dc_dte, expiry)
    if dte is None:
        return _missing("marketdata.expiry_calendar.dte_from_expiry",
                        f"unparseable expiry: {expiry!r}")
    return _present(dte, source="marketdata.expiry_calendar.dte_from_expiry",
                    observed_at=ts, freshness=freshness)


# ── F. Orderflow ────────────────────────────────────────────────────────────

def _build_orderflow(index: str) -> Orderflow:
    cvd = _safe(_get_cvd, index)
    gex = _safe(_get_gex, index)
    blocks = _safe(_get_block_trades, index)
    absorptions = _safe(_get_absorption, index)
    pflow = _safe(_get_premium_flow, index)
    footprint = _safe(_get_footprint, index)

    if all(v is None for v in [cvd, gex, blocks, absorptions, pflow, footprint]):
        return Orderflow()

    def _opt(data, key, src):
        if data and data.get(key) is not None:
            return _present(data[key], source=src)
        return _missing(src)

    cvd_src = "traps.cvd_engine.get_cvd"
    gex_src = "traps.cvd_engine.get_gex"
    pf_src = "traps.cvd_engine.get_premium_flow"
    fp_src = "traps.footprint.get_footprint"

    return Orderflow(
        cvd=_present(cvd, source=cvd_src) if cvd and cvd.get("has_data") else _missing(cvd_src),
        cvd_net=_opt(cvd, "cvd_net", cvd_src),
        cvd_trend=_opt(cvd, "trend", cvd_src),
        buy_pct=_opt(cvd, "buy_pct", cvd_src),
        sell_pct=_opt(cvd, "sell_pct", cvd_src),
        block_trades=_present(blocks, source="traps.cvd_engine.get_block_trades") if blocks else _missing("traps.cvd_engine.get_block_trades"),
        absorptions=_present(absorptions, source="traps.cvd_engine.detect_absorption") if absorptions else _missing("traps.cvd_engine.detect_absorption"),
        gex_total=_opt(gex, "total_gex", gex_src),
        gex_flip_level=_opt(gex, "flip_level", gex_src),
        gex_positive=_opt(gex, "is_positive", gex_src),
        premium_flow=_present(pflow, source=pf_src) if pflow and pflow.get("has_data") else _missing(pf_src),
        footprint=_present(footprint, source=fp_src) if footprint and footprint.get("has_data") else _missing(fp_src),
    )


def _get_cvd(index):
    from traps.cvd_engine import get_cvd
    return get_cvd(index, minutes=30)

def _get_gex(index):
    from traps.cvd_engine import get_gex
    return get_gex(index)

def _get_block_trades(index):
    from traps.cvd_engine import get_block_trades
    return get_block_trades(index, minutes=30)

def _get_absorption(index):
    from traps.cvd_engine import detect_absorption
    return detect_absorption(index, minutes=20)

def _get_premium_flow(index):
    from traps.cvd_engine import get_premium_flow
    return get_premium_flow(index, minutes=30)

def _get_footprint(index):
    from traps.footprint import get_footprint
    return get_footprint(index, minutes=15)


# ── G. Traps ────────────────────────────────────────────────────────────────

def _build_traps(index: str) -> Traps:
    # Active trap signals from DB (recent, not expired)
    active = _safe(_get_active_traps, index)
    big_moves = _safe(_big_move_scan, index)
    sml = _safe(_get_smart_money_levels, index)

    return Traps(
        active_traps=_present(active, source="traps.models.TrapSignal") if active else _missing("traps.models.TrapSignal"),
        big_move_setups=_present(big_moves, source="traps.big_move_scanner.scan") if big_moves else _missing("traps.big_move_scanner.scan"),
        smart_money_levels=_present(sml, source="traps.smart_money.get_levels_for_display") if sml else _missing("traps.smart_money.get_levels_for_display"),
    )


def _get_active_traps(index):
    from traps.models import TrapSignal
    now = timezone.now()
    rows = list(
        TrapSignal.objects.filter(
            index=index, status="ACTIVE", expires_at__gt=now,
        ).order_by("-created_at")[:10].values(
            "trap_type", "action", "confidence", "spot", "strike",
            "entry_lo", "entry_hi", "target1", "target2", "stop_loss",
            "created_at",
        )
    )
    # Serialize datetimes
    for r in rows:
        r["created_at"] = r["created_at"].isoformat() if r.get("created_at") else None
    return rows if rows else None


def _big_move_scan(index):
    from traps.big_move_scanner import scan
    results = scan(index)
    return results if results else None


def _get_smart_money_levels(index):
    from traps.smart_money import get_levels_for_display
    levels = get_levels_for_display(index)
    return levels if levels else None


# ── H. Institutional ────────────────────────────────────────────────────────

def _build_institutional(index: str) -> Institutional:
    fii = _safe(_get_fii_flow, index)
    score = _safe(_get_institutional_score, index)

    return Institutional(
        fii_flow=_present(fii.get("fii_net"), source="marketdata.models.FiiDiiRecord",
                          freshness=FRESHNESS_HISTORICAL) if fii and fii.get("fii_net") is not None else _missing("marketdata.models.FiiDiiRecord"),
        dii_flow=_present(fii.get("dii_net"), source="marketdata.models.FiiDiiRecord",
                          freshness=FRESHNESS_HISTORICAL) if fii and fii.get("dii_net") is not None else _missing("marketdata.models.FiiDiiRecord"),
        institutional_score=_present(score, source="services.institutional_scoring") if score is not None else _missing("services.institutional_scoring"),
    )


def _get_fii_flow(index):
    from marketdata.models import FiiDiiRecord
    row = FiiDiiRecord.objects.order_by("-date").first()
    if row is None:
        return None
    return {
        "fii_net": row.fii_net if hasattr(row, "fii_net") else None,
        "dii_net": row.dii_net if hasattr(row, "dii_net") else None,
    }


def _get_institutional_score(index):
    # Read from cached master_signal_engine output if available.
    # This avoids recomputing. The score is already in the cached signal.
    dc = _safe(_dc_get, index)
    if dc is None:
        return None
    signal = dc.get("signal_unified") or dc.get("signal") or {}
    score = signal.get("institutional_score")
    return score


# ── I. Existing Signal Context ──────────────────────────────────────────────

def _build_signal_context(index: str, now) -> SignalContext:
    sig = _safe(_get_cached_signal, index)
    guard = _safe(_get_cache_health, index)
    safety = _safe(_get_safety_score, index)
    stability = _safe(_get_stability, sig)

    if sig is None:
        return SignalContext()

    sub_signals = sig.get("signals", [])

    return SignalContext(
        master_direction=_present(sig.get("direction"), source="marketdata.master_signal_engine"),
        confidence_pct=_present(sig.get("conf_pct"), source="marketdata.master_signal_engine"),
        quality_grade=_present(sig.get("quality_grade"), source="marketdata.master_signal_engine._quality_grade"),
        trade_side=_present(sig.get("trade_side"), source="marketdata.master_signal_engine"),
        no_trade_reason=_present(sig.get("no_trade_reason"), source="marketdata.master_signal_engine"),
        bull_score=_present(sig.get("net_score"), source="marketdata.master_signal_engine"),
        guard_status=_present(guard.get("overall"), source="marketdata.signal_guard.check_cache_health") if guard else _missing("marketdata.signal_guard.check_cache_health"),
        stability_index=_present(stability, source="marketdata.master_signal_engine.market_stability_index") if stability else _missing("marketdata.master_signal_engine.market_stability_index"),
        safety_score=_present(safety, source="marketdata.models.OptionBuyerSafetyScore") if safety else _missing("marketdata.models.OptionBuyerSafetyScore"),
        sub_signals=_present(sub_signals, source="marketdata.master_signal_engine.compute_master_signal") if sub_signals else _missing("marketdata.master_signal_engine"),
    )


def _get_cached_signal(index):
    """Read the already-computed signal from data_cache (no recomputation)."""
    dc = _safe(_dc_get, index)
    if dc is None:
        return None
    # Prefer signal_unified, fall back to signal
    return dc.get("signal_unified") or dc.get("signal") or None


def _get_cache_health(index):
    from marketdata.signal_guard import check_cache_health
    return check_cache_health(index)


def _get_safety_score(index):
    from marketdata.models import OptionBuyerSafetyScore
    row = (
        OptionBuyerSafetyScore.objects
        .filter(index=index)
        .order_by("-timestamp")
        .first()
    )
    if row is None:
        return None
    return {
        "overall_score": row.overall_score,
        "verdict": row.verdict,
        "risk_level": row.risk_level,
    }


def _get_stability(sig):
    if sig is None:
        return None
    vix = sig.get("vix")
    pcr = sig.get("pcr")
    live_pct = sig.get("live_pct", 0)
    dte = sig.get("dte", 7)
    if vix is None or pcr is None:
        return None
    from marketdata.master_signal_engine import market_stability_index
    return market_stability_index(vix, pcr, live_pct, dte)


# ── J. Data Quality Assessment ──────────────────────────────────────────────

def _assess_quality(identity, price, mkt_struct, vwap_prof,
                    options, orderflow, traps, institutional,
                    signal_ctx) -> DataQuality:
    """Summarize freshness of each domain into a single quality map."""
    domains = {}

    def _domain_freshness(fields):
        """Given a list of FieldMeta, return the worst freshness."""
        freshesses = [f.provenance.freshness for f in fields if f.provenance]
        if not freshesses:
            return FRESHNESS_MISSING
        if FRESHNESS_FRESH in freshesses:
            return FRESHNESS_FRESH
        if FRESHNESS_STALE in freshesses:
            return FRESHNESS_STALE
        if FRESHNESS_SYNTHETIC in freshesses:
            return FRESHNESS_SYNTHETIC
        if FRESHNESS_HISTORICAL in freshesses:
            return FRESHNESS_HISTORICAL
        return FRESHNESS_MISSING

    def _collect_fields(obj):
        """Collect all FieldMeta instances from a dataclass."""
        fields = []
        for attr_name in obj.__dataclass_fields__:
            val = getattr(obj, attr_name)
            if isinstance(val, FieldMeta):
                fields.append(val)
        return fields

    for name, obj in [
        ("price", price),
        ("market_structure", mkt_struct),
        ("vwap_profile", vwap_prof),
        ("options", options),
        ("orderflow", orderflow),
        ("traps", traps),
        ("institutional", institutional),
        ("signal_context", signal_ctx),
    ]:
        fields = _collect_fields(obj)
        domains[name] = _domain_freshness(fields)

    # Overall = worst across all domains
    all_f = list(domains.values())
    if FRESHNESS_MISSING in all_f:
        overall = FRESHNESS_MISSING
    elif FRESHNESS_STALE in all_f:
        overall = FRESHNESS_STALE
    elif FRESHNESS_FRESH in all_f:
        overall = FRESHNESS_FRESH
    elif FRESHNESS_SYNTHETIC in all_f:
        overall = FRESHNESS_SYNTHETIC
    else:
        overall = FRESHNESS_MISSING

    return DataQuality(overall_freshness=overall, domains=domains)
