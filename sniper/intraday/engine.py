"""
sniper/intraday/engine.py

Orchestrates the Intraday Sniper pipeline:

    Market data → first 5-min candle → strike selection → levels
    → state machine → payload (no fabricated signal)

Data provenance rules (strategy Phase 6):
    * Only LIVE source data is used (source in {"upstox","angelone"}).
    * A synthetic chain → DATA_UNAVAILABLE, never a guessed signal.
    * Options that have no live LTP at the reference strikes → DATA_UNAVAILABLE.
    * The reference snapshot is captured ONCE (idempotent) after the 09:20
      candle close and persists in the (pluggable) state backend.
"""

from __future__ import annotations

import datetime
import logging
from typing import Dict, List, Optional

from .calculator import build_trade_plan, calculate_sniper_levels, select_strikes
from .candle import first_5m_candle, is_trading_day, now_ist
from .spec import (
    DOCUMENTED_UNDERLYING,
    FOCUS_CE_RULE_LABEL,
    FOCUS_CE_THRESHOLD_REF,
    FOCUS_PE_RULE_LABEL,
    FOCUS_PE_THRESHOLD_REF,
    FORMULA_VERSION,
    PROVISIONAL_TRIGGER_CONFIG,
    STRATEGY_NAME,
    unresolved_rules,
)
from .state_machine import DjangoCacheBackend, SniperStateMachine

logger = logging.getLogger(__name__)

PROVISIONAL = PROVISIONAL_TRIGGER_CONFIG  # owner defaults — see spec.py

# Market-data staleness bar (same source as the rest of the platform)
try:
    from django.conf import settings as _dj_settings

    _STALE_BAR = float(
        getattr(_dj_settings, "MARKET_DATA_STALE_TICK_SECONDS", 30) or 30
    )
except Exception:
    _STALE_BAR = 30.0

_LIVE_SOURCES = {"upstox", "angelone", "angel"}


def _ref_key(index: str, trade_date) -> str:
    return f"sniper:intraday:{index.upper()}:{trade_date.isoformat()}:ref"


class LiveProvider:
    """
    Default live data provider: Upstox 1-minute index candles plus the
    canonical option-chain cache (the source every other live page reads).
    """

    def intraday_candles(self, index: str) -> List[Dict]:
        from traps.intraday_data import fetch_intraday_candles

        return fetch_intraday_candles(index)

    def live_cache(self, index: str) -> Optional[Dict]:
        from optionchain.data_cache import get, get_age

        data = get(index)
        if not data:
            return None
        age = get_age(index)
        age = float(age) if age is not None else 999.0
        return dict(data, **{"_age_s": age})

    def index_config(self, index: str) -> Dict:
        try:
            from marketdata.models import get_index_config

            cfg = get_index_config(index)
            return {
                "strike_step": float(cfg.get("strike_step") or 50.0),
                "lot_size": int(cfg.get("lot_size") or 0),
            }
        except Exception:
            return {"strike_step": 50.0, "lot_size": 0}

    def market_session(self, trading_day) -> str:
        if not is_trading_day(trading_day):
            return "closed"
        try:
            from optionchain.data_cache import _market_status

            return _market_status()
        except Exception:
            return "closed"


def _chain_ltp(chain: Dict, strike: int, side: str) -> Optional[float]:
    row = (chain or {}).get(strike)
    if not row:
        return None
    try:
        val = float(row.get(side))
    except (TypeError, ValueError):
        return None
    return val if val and val > 0 else None


def _iso(dt) -> Optional[str]:
    return dt.isoformat() if dt else None


def compute_intraday_sniper(
    index: str = "NIFTY",
    *,
    now: Optional[datetime.datetime] = None,
    provider=None,
    backend=None,
    persist: bool = True,
    provisional: Optional[Dict] = None,
    injected_bars: Optional[List[Dict]] = None,
) -> Dict:
    """
    Full Intraday Sniper evaluation for one index/date.

    Deterministic given the same (candle bars, cache snapshot, time). Pass
    ``injected_bars`` + a fake provider to replay offline.
    """
    index = index.upper()
    provider = provider or LiveProvider()
    backend = backend or DjangoCacheBackend()
    as_of = now or now_ist()

    trading_day = as_of.date()
    session = provider.market_session(trading_day)

    # ── Reference candle ────────────────────────────────────────────────────
    bars = (
        provider.intraday_candles(index)
        if injected_bars is None
        else injected_bars
    )
    candle_result = first_5m_candle(bars, as_of=as_of, trading_day=trading_day)

    # ── Load previously captured reference snapshot (idempotent) ───────────
    ref_key = _ref_key(index, trading_day)
    ref_store: Optional[Dict] = None
    try:
        ref_store = backend.get(ref_key)
    except Exception:
        ref_store = None

    data_unavailable = None
    if not is_trading_day(trading_day):
        data_unavailable = "no trading session on this date (weekend or NSE holiday)"
    elif candle_result["status"] == "not_finalised":
        pass  # reference interval not closed yet — stay WAITING, not fatal
    elif candle_result["status"] not in ("ok", "duplicates_dropped"):
        reason = " | ".join(
            candle_result.get("warnings") or [candle_result.get("status") or ""]
        )
        data_unavailable = f"reference candle unavailable: {reason}"
    elif ref_store is None and not (
        candle_result.get("candle") and provider.live_cache(index)
    ):
        data_unavailable = "live option-chain cache empty at reference finalisation"

    levels = None
    reference_snapshot = None
    live_cached = (
        provider.live_cache(index)
        if data_unavailable is None or candle_result.get("candle")
        else None
    )

    if candle_result.get("candle") and not data_unavailable:
        candle = candle_result["candle"]
        spot_close = candle["close"]
        step = provider.index_config(index).get("strike_step", 50.0)
        strikes = select_strikes(spot_close, strike_step=step)
        ce_strike = strikes["ce_strike"]
        pe_strike = strikes["pe_strike"]

        if ref_store is not None:
            ce_premium = float(ref_store["ce_premium"])
            pe_premium = float(ref_store["pe_premium"])
            captured_at = ref_store.get("captured_at")
            capture_note = ref_store.get("capture_note")
        else:
            if live_cached is None:
                data_unavailable = "live option-chain cache empty"
            else:
                _age_s = live_cached.get("_age_s")
                _age_s = float(_age_s) if _age_s is not None else 999.0
                if _age_s > _STALE_BAR:
                    data_unavailable = (
                        "live quotes stale "
                        f"({_age_s:.0f}s > {_STALE_BAR:.0f}s bar)"
                    )
                else:
                    src = str(live_cached.get("source") or "").lower()
                    if src not in _LIVE_SOURCES:
                        data_unavailable = (
                            f"option-chain source '{src}' is not live (synthetic) — "
                            "refusing to fabricate a signal"
                        )
                    else:
                        chain = live_cached.get("chain") or {}
                        ce_premium = _chain_ltp(chain, ce_strike, "ce")
                        pe_premium = _chain_ltp(chain, pe_strike, "pe")
                        missing = []
                        if ce_premium is None:
                            missing.append(f"CE@{ce_strike}")
                        if pe_premium is None:
                            missing.append(f"PE@{pe_strike}")
                        if missing:
                            data_unavailable = (
                                f"no live LTP for {' ,'.join(missing)} at reference time"
                            )
                        else:
                            captured_at = live_cached.get("observed_at") or _iso(as_of)
                            capture_note = (
                                f"LTP captured at candle-finalisation "
                                f"from {live_cached.get('source')}"
                            )
                            if persist:
                                ref_store = {
                                    "ce_strike": ce_strike,
                                    "pe_strike": pe_strike,
                                    "ce_premium": ce_premium,
                                    "pe_premium": pe_premium,
                                    "spot_close": spot_close,
                                    "spot_source": "first_5m_candle_close",
                                    "source": live_cached.get("source"),
                                    "age_s": live_cached.get("_age_s"),
                                    "captured_at": captured_at,
                                    "capture_note": capture_note,
                                }
                                backend.set(ref_key, ref_store, ttl=24 * 60 * 60)

        if not data_unavailable:
            levels = calculate_sniper_levels(
                spot_close,
                ce_strike,
                pe_strike,
                ce_premium,
                pe_premium,
                strike_step=step,
            ).as_dict()
            reference_snapshot = {
                "ce_strike": ce_strike,
                "pe_strike": pe_strike,
                "ce_premium": ce_premium,
                "pe_premium": pe_premium,
                "spot_close": spot_close,
                "captured_at": captured_at if "captured_at" in locals() else None,
                "capture_note": capture_note if "capture_note" in locals() else None,
            }

    # ── Live view (current market state; never a substitute for reference) ──
    live: Dict = {}
    if live_cached:
        _age_s = live_cached.get("_age_s")
        _age_s = round(float(_age_s), 1) if _age_s is not None else 999.0
        live = {
            "spot": live_cached.get("spot"),
            "source": live_cached.get("source"),
            "age_s": _age_s,
            "expiry": live_cached.get("expiry"),
            "market_session": session,
        }
        if levels and live_cached.get("chain"):
            live["ce_ltp"] = _chain_ltp(
                live_cached["chain"], int(levels["ce_strike"]), "ce"
            )
            live["pe_ltp"] = _chain_ltp(
                live_cached["chain"], int(levels["pe_strike"]), "pe"
            )

    # ── Expiry info (Phase 16) ──────────────────────────────────────────────
    expiry_info = _expiry_info(live_cached.get("expiry") if live_cached else None,
                               trading_day, session)

    # ── Provisional focus flags — NEVER emitted as a resolved signal ───────
    focus = _provisional_focus(levels, reference_snapshot, live)
    trig_cfg = provisional or PROVISIONAL
    prov_enabled = bool(trig_cfg.get("enabled"))
    step_cfg = provider.index_config(index)
    cutoff = trig_cfg.get("no_new_signal_after") or PROVISIONAL.get("no_new_signal_after")
    past_cutoff = bool(cutoff) and as_of.strftime("%H:%M") >= cutoff

    # ── State machine ───────────────────────────────────────────────────────
    sm_inputs = {
        "data_unavailable": data_unavailable is not None,
        "data_unavailable_reason": data_unavailable,
        "candle_status": candle_result.get("status"),
        "candle": candle_result.get("candle"),
        "levels": levels,
        "reference_candle": candle_result.get("candle"),
        "iv_gates": (
            {"ce": levels["ce_iv_ok"], "pe": levels["pe_iv_ok"]} if levels else None
        ),
        "focus_ce": bool(focus.get("focus_ce")),
        "focus_pe": bool(focus.get("focus_pe")),
        "provisional_enabled": prov_enabled,
        "trigger_hit": bool(focus.get("trigger_hit")),
        "trigger_reason": focus.get("trigger_reason"),
        "trigger_ltp": focus.get("trigger_ltp"),
        "past_cutoff": past_cutoff,
    }
    sm = SniperStateMachine(index, trading_day, backend=backend)
    if persist:
        state = sm.advance(sm_inputs, now=as_of)
    else:
        state = sm.load()

    # ── Signal: provisional only when explicitly enabled AND flagged ────────
    signal = (
        state.get("signal")
        if state.get("signal_status") == "PROVISIONAL_UNRESOLVED_CONFIRM"
        else None
    )

    trade_plan = None
    if signal and state.get("entry_ltp") and (state.get("levels") or levels):
        try:
            trade_plan = build_trade_plan(
                signal,
                state.get("levels") or levels,
                float(state["entry_ltp"]),
                strike_step=float(step_cfg.get("strike_step") or 50.0),
                lot_size=int(step_cfg.get("lot_size") or 0),
            )
        except Exception as exc:
            logger.warning("Intraday sniper trade plan failed for %s: %s", index, exc)

    reference_candle = candle_result.get("candle")
    return {
        "strategy": STRATEGY_NAME,
        "index": index,
        "status": data_unavailable or _human_status(state.get("state")),
        "formula_version": levels["formula_version"] if levels else FORMULA_VERSION,
        "documented_underlying_only": index not in DOCUMENTED_UNDERLYING,
        "reference_candle": (
            {
                **reference_candle,
                "status": candle_result.get("status"),
                "warnings": candle_result.get("warnings") or [],
                "finalised": candle_result.get("status") in ("ok", "duplicates_dropped"),
            }
            if reference_candle
            else {
                "status": candle_result.get("status"),
                "warnings": candle_result.get("warnings") or [],
                "finalised": False,
            }
        ),
        "inputs": {
            "spot_close": levels["spot"] if levels else None,
            "ce_strike": levels["ce_strike"] if levels else None,
            "pe_strike": levels["pe_strike"] if levels else None,
            "ce_premium": levels["ce_premium"] if levels else None,
            "pe_premium": levels["pe_premium"] if levels else None,
            "premium_source": (
                reference_snapshot.get("capture_note") if reference_snapshot else None
            ),
            "spot_source": "first_5m_candle_close" if levels else None,
        },
        "calculations": (
            {
                "ce_intrinsic": levels["ce_intrinsic"],
                "pe_intrinsic": levels["pe_intrinsic"],
                "combined_premium": levels["combined_premium"],
                "average_premium": levels["average_premium"],
                "ce_base": levels["ce_base"],
                "pe_base": levels["pe_base"],
            }
            if levels
            else None
        ),
        "levels": (
            {
                "ce_levels": levels["ce_levels"],
                "pe_levels": levels["pe_levels"],
                "ce_base": levels["ce_base"],
                "pe_base": levels["pe_base"],
            }
            if levels
            else None
        ),
        "iv_check": (
            {
                "ce_threshold": 20,
                "pe_threshold": 100,
                "ce_value": levels["ce_intrinsic"],
                "pe_value": levels["pe_intrinsic"],
                "ce_ok": levels["ce_iv_ok"],
                "pe_ok": levels["pe_iv_ok"],
            }
            if levels
            else None
        ),
        "focus_rules": {
            "focus_ce": {
                "rule": FOCUS_CE_RULE_LABEL,
                "on_option": "PE",
                "threshold_ref": FOCUS_CE_THRESHOLD_REF,
                "threshold_value": levels["average_premium"] if levels else None,
            },
            "focus_pe": {
                "rule": FOCUS_PE_RULE_LABEL,
                "on_option": "CE",
                "threshold_ref": FOCUS_PE_THRESHOLD_REF,
                "threshold_value": levels["average_premium"] if levels else None,
            },
            "provisional_results": focus,
            "provisional_enabled": prov_enabled,
        },
        "state": state.get("state"),
        "signal": signal,
        "signal_status": state.get("signal_status")
        or ("DATA_UNAVAILABLE" if data_unavailable else "RULE_UNRESOLVED"),
        "trigger_reason": state.get("trigger_reason"),
        "triggered_at": state.get("triggered_at"),
        "trade_plan": trade_plan,
        "trigger_config": {k: v for k, v in trig_cfg.items()},
        "expiry_info": expiry_info,
        "live": live,
        "data_timestamp": _iso(as_of),
        "unresolved_rules": unresolved_rules(),
    }


def _provisional_focus(
    levels: Optional[Dict], snapshot: Optional[Dict], live: Dict
) -> Dict:
    """
    Workbook focus rules on live LTPs (spec §4.6, v0.2.0 defaults):
        "IF PE ITM close below {average}"     -> Focus CE
        "IF CE ATM/ITM close below {average}" -> Focus PE
    Both below average means both premiums are decaying (no directional
    move) -> WAIT, never a tie-break pick.
    """
    if not levels or not snapshot:
        return {
            "focus_ce": False,
            "focus_pe": False,
            "trigger_hit": False,
            "trigger_reason": None,
            "note": "no levels yet — focus rules cannot be evaluated",
        }
    average = levels["average_premium"]
    ce_ltp = live.get("ce_ltp")
    pe_ltp = live.get("pe_ltp")
    focus_ce = pe_ltp is not None and pe_ltp < average
    focus_pe = ce_ltp is not None and ce_ltp < average
    trigger_hit = False
    trigger_reason = None
    trigger_ltp = None
    if focus_ce and focus_pe:
        focus_ce = focus_pe = False
        trigger_reason = (
            f"both below average {average} (CE {ce_ltp}, PE {pe_ltp}) — "
            "premium decay, no direction -> WAIT"
        )
    elif focus_ce:
        trigger_reason = f"PE ITM LTP {pe_ltp} < average {average}"
        trigger_hit = True
        trigger_ltp = ce_ltp
    elif focus_pe:
        trigger_reason = f"CE ATM/ITM LTP {ce_ltp} < average {average}"
        trigger_hit = True
        trigger_ltp = pe_ltp
    return {
        "focus_ce": focus_ce,
        "focus_pe": focus_pe,
        "trigger_hit": trigger_hit,
        "trigger_reason": trigger_reason,
        "trigger_ltp": trigger_ltp,
        "comparison": PROVISIONAL.get("comparison"),
        "object_note": "compared against live LTP (sheet says 'close below')",
    }


def _expiry_info(expiry_raw, trading_day, session) -> Dict:
    info = {
        "current_date": trading_day.isoformat(),
        "expiry_date": None,
        "dte": None,
        "market_session": session,
    }
    if expiry_raw:
        d = None
        try:
            dt = datetime.datetime.fromisoformat(str(expiry_raw))
            d = dt.date()
        except (TypeError, ValueError):
            try:
                d = datetime.datetime.strptime(str(expiry_raw), "%d-%b-%Y").date()
            except (TypeError, ValueError):
                d = None
        if d:
            info["expiry_date"] = d.isoformat()
            info["dte"] = max(0, (d - trading_day).days)
    return info


def _human_status(state) -> str:
    return state if state else "UNKNOWN"