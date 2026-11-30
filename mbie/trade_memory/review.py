"""
mbie.trade_memory.review — Trade review service for Phase 8 Trade Intelligence.

Creates structured trade reviews separating facts, evidence, and interpretation.
Ensures clear demarcation between deterministic broker-confirmed facts,
supporting evidence, and analytical interpretation (both rule-based and AI-generated).
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Dict, Any, List, Optional

from django.utils import timezone
from django.contrib.auth.models import User

from mbie.trade_memory.models import TradeMemory
from mbie.trade_memory.timeline import build_trade_timeline
from mbie.trade_memory.outcomes import classify_trade_outcome

logger = logging.getLogger("mbie.trade_memory.review")


def create_trade_review(trade_memory: TradeMemory) -> Dict[str, Any]:
    """
    Create a structured trade review separating facts, evidence, and interpretation.

    Args:
        trade_memory: TradeMemory instance

    Returns:
        Dictionary with clearly separated FACT, EVIDENCE, INTERPRETATION sections
    """
    # Get the trade timeline (deterministic facts)
    timeline = build_trade_timeline(trade_memory)

    # Get associated signal, trap, historical and market evidence
    signal_evidence = _get_signal_evidence(trade_memory)
    trap_evidence = _get_trap_evidence(trade_memory)
    market_context = _get_market_context_at_execution(trade_memory)
    historical_context = _get_historical_context(trade_memory)
    outcome = classify_trade_outcome(trade_memory)

    # Build the structured review
    review = {
        "trade_id": trade_memory.trade_id,
        "timestamp": timezone.now().isoformat(),
        "separation": {
            "fact": _extract_facts(trade_memory, timeline),
            "evidence": _extract_evidence(
                signal_evidence,
                trap_evidence,
                market_context,
                historical_context,
                outcome,
            ),
            "interpretation": _generate_interpretation(
                trade_memory, timeline, signal_evidence, trap_evidence,
                market_context, historical_context,
            ),
            "unknown": _identify_unknowns(trade_memory, timeline),
        },
        "metadata": {
            "review_version": "1.0",
            "data_quality": trade_memory.data_quality,
            "is_synthetic": trade_memory.is_synthetic,
            "provenance": trade_memory.provenance,
            "outcome": outcome["outcome"],
        }
    }

    return review


def _extract_facts(trade_memory: TradeMemory, timeline: Dict[str, Any]) -> Dict[str, Any]:
    """
    Extract purely deterministic facts from trade memory and timeline.
    These are provable execution details that cannot be disputed.

    Args:
        trade_memory: TradeMemory instance
        timeline: Trade timeline from build_trade_timeline

    Returns:
        Dictionary containing only deterministic facts
    """
    return {
        "trade_identification": {
            "trade_id": trade_memory.trade_id,
            "user_id": trade_memory.user.id,
            "index": trade_memory.index,
            "symbol": trade_memory.symbol,
            "trade_type": trade_memory.trade_type,
            "action": trade_memory.action
        },
        "execution_facts": {
            "requested": {
                "timestamp": trade_memory.timestamp_requested.isoformat(),
                "price": float(trade_memory.entry_price_requested),
                "quantity": trade_memory.entry_qty_requested,
                "order_type": trade_memory.order_type
            },
            "actual": {
                "timestamp": trade_memory.timestamp_executed.isoformat() if trade_memory.timestamp_executed else None,
                "price": float(trade_memory.entry_price_actual) if trade_memory.entry_price_actual else None,
                "quantity": trade_memory.entry_qty_actual,
                "is_partial_fill": trade_memory.is_partial_fill,
                "broker_order_id": trade_memory.broker_order_id,
                "broker_execution_id": trade_memory.broker_execution_id
            }
        },
        "timeline": timeline["events"],  # All timeline events are facts
        "financial_facts": {
            "entry_cost": float(trade_memory.entry_cost),
            "exit_value": float(trade_memory.exit_value) if trade_memory.exit_value else None,
            "gross_pnl": float(trade_memory.gross_pnl),
            "net_pnl": float(trade_memory.net_pnl),
            "pnl_pct": float(trade_memory.pnl_pct)
        },
        "associated_ids": {
            "signal_id": trade_memory.signal_id,
            "trap_episode_ids": trade_memory.trap_episode_ids
        }
    }


def _extract_evidence(
    signal_evidence: Dict[str, Any],
    trap_evidence: Dict[str, Any],
    market_context: Dict[str, Any],
    historical_context: Dict[str, Any] = None,
    outcome: Dict[str, Any] = None,
) -> Dict[str, Any]:
    """
    Extract evidence that supports or contextualizes the trade.
    Evidence is data that influenced or relates to the trade but isn't part of execution.

    Args:
        signal_evidence: Signal data associated with the trade
        trap_evidence: Trap data associated with the trade + auto-asserted bypass evidence
        market_context: Market conditions at time of execution
        historical_context: Historical market context at trade time
        outcome: Deterministic outcome classification (if available)

    Returns:
        Dictionary containing evidence data
    """
    evidence = {
        "signal_evidence": signal_evidence,
        "trap_evidence": trap_evidence,
        "market_context": market_context,
        "historical_context": historical_context or {},
        "data_quality_assessment": {
            "description": "Assessment of data quality used for associated signals and traps",
            "freshness_levels": ["FRESH", "STALE", "SYNTHETIC", "MISSING"]  # From existing patterns in mbie
        }
    }
    if outcome:
        evidence["outcome_classification"] = outcome
    return evidence


def _generate_interpretation(trade_memory: TradeMemory, timeline: Dict[str, Any], signal_evidence: Dict[str, Any], trap_evidence: Dict[str, Any], market_context: Dict[str, Any], historical_context: Dict[str, Any] = None) -> Dict[str, Any]:
    """
    Generate interpretation section - this is where AI would provide analysis.
    For deterministic review, we provide rule-based interpretation; AI interpretation comes separately.

    Args:
        trade_memory: TradeMemory instance
        timeline: Trade timeline
        signal_evidence: Signal evidence
        trap_evidence: Trap evidence
        market_context: Market context
        historical_context: Historical context

    Returns:
        Dictionary containing interpretation (rule-based + placeholder for AI)
    """
    interpretation = {
        "rule_based_assessment": _generate_rule_based_interpretation(trade_memory, timeline),
        "risk_assessment": _assess_trade_risk(trade_memory),
        "timing_analysis": _analyze_trade_timing(timeline),
        "execution_quality": _assess_execution_quality(trade_memory),
        "mfe_mae": {
            "max_favorable_excursion": _calculate_mfe(trade_memory),
            "max_adverse_excursion": _calculate_mae(trade_memory),
            "methodology": (
                "Underlying index spot series from HistoricalMarketState within the "
                "open window [entry fill, close], genuine (non-synthetic) observations "
                "only. NOT_AVAILABLE when fewer than two genuine observations exist."
            ),
        },
    }

    return interpretation


def _spot_series(trade_memory: TradeMemory) -> List[Dict[str, Any]]:
    """
    Build the genuine underlying spot series observed during the trade's open
    window [timestamp_executed, timestamp_closed].

    Only non-synthetic HistoricalMarketState rows are used. A synthetic row is
    never presented as a genuine observation.

    Returns:
        List of {"timestamp": dt, "spot": float} ordered ascending.
    """
    from mbie.models import HistoricalMarketState

    if not trade_memory.timestamp_executed or not trade_memory.timestamp_closed:
        return []
    if trade_memory.is_synthetic:
        # Synthetic trades have no genuine tape to measure excursions against.
        return []

    rows = HistoricalMarketState.get_in_time_range(
        trade_memory.index,
        trade_memory.timestamp_executed,
        trade_memory.timestamp_closed,
    )
    series = []
    for row in rows:
        state = row.get_market_state() if hasattr(row, "get_market_state") else None
        if state is None or getattr(state, "price", None) is None:
            continue
        ltp = state.price.ltp
        if ltp is None:
            continue
        if getattr(ltp, "is_synthetic", False) or (
            getattr(getattr(ltp, "provenance", None), "is_synthetic", False)
        ):
            continue
        value = getattr(ltp, "value", None)
        if value is None:
            continue
        series.append({"timestamp": row.timestamp, "spot": float(value)})
    return series


def _generate_rule_based_interpretation(trade_memory: TradeMemory, timeline: Dict[str, Any]) -> Dict[str, Any]:
    """
    Generate rule-based interpretation using existing project semantics.
    Does not use AI - purely deterministic rules based on established thresholds.

    Args:
        trade_memory: TradeMemory instance
        timeline: Trade timeline

    Returns:
        Dictionary containing rule-based interpretation
    """
    # Example: Assess whether entry was favorable based on slippage
    slippage = None
    slippage_pct = None
    if trade_memory.entry_price_requested and trade_memory.entry_price_actual:
        if trade_memory.action == "BUY":
            slippage = float(trade_memory.entry_price_actual) - float(trade_memory.entry_price_requested)
        else:  # SELL
            slippage = float(trade_memory.entry_price_requested) - float(trade_memory.entry_price_actual)

        if trade_memory.entry_price_requested != 0:
            slippage_pct = (slippage / float(trade_memory.entry_price_requested)) * 100

    # Assess exit timing
    exit_timing = "OPTIMAL" if trade_memory.net_pnl > 0 else "SUBOPTIMAL"

    # Assess risk-reward achieved
    risk_reward_achieved = _calculate_achieved_rr(trade_memory)

    # Assess strategy adherence
    strategy_adherence = "FULL" if not trade_memory.is_partial_fill else "PARTIAL"

    return {
        "entry_quality": "FAVORABLE" if slippage is None or slippage <= 0 else "UNFAVORABLE",
        "slippage": slippage,
        "slippage_pct": slippage_pct,
        "exit_timing": exit_timing,
        "risk_reward_achieved": risk_reward_achieved,
        "strategy_adherence": strategy_adherence,
    }


def _assess_trade_risk(trade_memory: TradeMemory) -> Dict[str, Any]:
    """
    Assess the risk profile of the trade based on execution facts.

    Args:
        trade_memory: TradeMemory instance

    Returns:
        Dictionary containing risk assessment
    """
    return {
        "risk_amount": float(trade_memory.entry_cost) if trade_memory.entry_cost else 0,
        "potential_reward": float(trade_memory.exit_value) if trade_memory.exit_value else 0,
        "risk_reward_planned": _calculate_planned_rr(trade_memory),
        "max_loss_possible": float(trade_memory.entry_cost) if trade_memory.entry_cost else 0,  # Assuming 100% loss possible
        "position_size_appropriateness": "APPROPRIATE"  # Would need account size to determine properly
    }


def _analyze_trade_timing(timeline: Dict[str, Any]) -> Dict[str, Any]:
    """
    Analyze the timing aspects of the trade execution.

    Args:
        timeline: Trade timeline from build_trade_timeline

    Returns:
        Dictionary containing timing analysis
    """
    events = timeline["events"]
    timing_analysis = {
        "total_events": len(events),
        "execution_speed": "NORMAL",  # Would need benchmark data
        "order_to_fill_delay_seconds": None,
        "trade_duration_seconds": None
    }

    # Calculate order to fill delay
    order_requested_event = next((e for e in events if e["event_type"] == "ORDER_REQUESTED"), None)
    order_executed_event = next((e for e in events if e["event_type"] == "ORDER_EXECUTED"), None)

    if order_requested_event and order_executed_event:
        delay = order_executed_event["timestamp"] - order_requested_event["timestamp"]
        timing_analysis["order_to_fill_delay_seconds"] = delay.total_seconds()

    # Calculate trade duration
    trade_closed_event = next((e for e in events if e["event_type"] == "TRADE_CLOSED"), None)
    if order_executed_event and trade_closed_event:
        duration = trade_closed_event["timestamp"] - order_executed_event["timestamp"]
        timing_analysis["trade_duration_seconds"] = duration.total_seconds()

    return timing_analysis


def _assess_execution_quality(trade_memory: TradeMemory) -> Dict[str, Any]:
    """
    Assess the quality of trade execution.

    Args:
        trade_memory: TradeMemory instance

    Returns:
        Dictionary containing execution quality assessment
    """
    return {
        "fill_quality": "FULL" if not trade_memory.is_partial_fill else "PARTIAL",
        "slippage_present": trade_memory.entry_price_actual != trade_memory.entry_price_requested if trade_memory.entry_price_actual and trade_memory.entry_price_requested else False,
        "order_type_appropriateness": "STANDARD",  # Would need strategy context
        "timing_appropriateness": "UNKNOWN"  # Would need market context analysis
    }


def _identify_unknowns(trade_memory: TradeMemory, timeline: Dict[str, Any]) -> List[str]:
    """
    Identify aspects of the trade that are unknown or uncertain.

    Args:
        trade_memory: TradeMemory instance
        timeline: Trade timeline

    Returns:
        List of unknown/uncertain aspects
    """
    unknowns = []

    # Check for missing critical data
    if not trade_memory.entry_price_actual:
        unknowns.append("Actual entry price unknown")

    if not trade_memory.exit_value:
        unknowns.append("Exit value unknown")

    if not trade_memory.timestamp_closed:
        unknowns.append("Trade close time unknown")

    # Check for incomplete timeline
    event_types = [e["event_type"] for e in timeline["events"]]
    if "ORDER_REQUESTED" not in event_types:
        unknowns.append("Order request event missing")
    if "ORDER_EXECUTED" not in event_types:
        unknowns.append("Order execution event missing")

    # Phase 8: broker-confirmed exit facts may be absent
    if trade_memory.timestamp_closed and not trade_memory.exit_fill_verified:
        unknowns.append(
            "Final exit not broker-confirmed (simulated or unverified) — exit price is not a broker fact"
        )
    if trade_memory.t1_exit_state and not trade_memory.t1_exit_verified:
        unknowns.append(
            "T1 partial exit not broker-confirmed (simulated or unverified) — T1 fill facts unavailable"
        )

    # Phase 8: MFE/MAE may be NOT_AVAILABLE due to missing genuine price series
    if _calculate_mfe(trade_memory) is None:
        unknowns.append(
            "MFE/MAE unavailable — fewer than two genuine spot observations in the open window"
        )

    # Phase 8: temporal evidence is session-only and not persisted for review
    unknowns.append(
        "Temporal-order evidence is not persisted for post-trade review — any in-session "
        "temporal context is not represented (UNKNOWN rather than fabricated)"
    )

    return unknowns


def _get_signal_evidence(trade_memory: TradeMemory) -> Dict[str, Any]:
    """
    Retrieve associated signal evidence if signal_id is available.

    Args:
        trade_memory: TradeMemory instance

    Returns:
        Dictionary containing signal evidence or empty dict if no signal
    """
    if not trade_memory.signal_id:
        return {}

    try:
        from accounts.models import TradeSignal
        signal = TradeSignal.objects.get(id=trade_memory.signal_id)
        return {
            "signal_id": str(signal.id),
            "index": signal.index,
            "direction": signal.direction,
            "confidence": signal.confidence,
            "confidence_score": signal.confidence_score,
            "spot": float(signal.spot) if signal.spot else None,
            "strike": signal.strike,
            "entry_lo": float(signal.entry_lo) if signal.entry_lo else None,
            "entry_hi": float(signal.entry_hi) if signal.entry_hi else None,
            "target1": float(signal.target1) if signal.target1 else None,
            "target2": float(signal.target2) if signal.target2 else None,
            "stop_loss": float(signal.stop_loss) if signal.stop_loss else None,
            "pcr": float(signal.pcr) if signal.pcr else None,
            "vix": float(signal.vix) if signal.vix else None,
            # TradeSignal has no ``trigger_reasons`` / ``missed_reasons``
            # columns -- reading them raised AttributeError, which the blanket
            # handler below turned into an "error" result for EVERY live trade
            # review.  The real columns are ``reason`` and ``failure_reason``.
            "reason": signal.reason,
            "failure_reason": signal.failure_reason,
            "outcome": signal.outcome
        }
    except TradeSignal.DoesNotExist:
        logger.warning(f"Signal {trade_memory.signal_id} not found for trade {trade_memory.trade_id}")
        return {"error": "Signal not found"}
    except Exception as e:
        logger.error(f"Error retrieving signal evidence for trade {trade_memory.trade_id}: {e}")
        return {"error": "Unable to retrieve signal evidence"}


def _get_trap_evidence(trade_memory: TradeMemory) -> Dict[str, Any]:
    """
    Retrieve associated trap evidence if trap_episode_ids are available,
    plus any temporally-overlapping trap episodes (association only, never
    causation).

    Args:
        trade_memory: TradeMemory instance

    Returns:
        Dictionary containing trap evidence or empty dict if no traps
    """
    linked_traps = []
    if trade_memory.trap_episode_ids:
        try:
            from mbie.traps.models import TrapEpisode
            traps = TrapEpisode.objects.filter(id__in=trade_memory.trap_episode_ids)
            linked_traps = [
                {
                    "episode_id": str(trap.episode_id),
                    "trap_type": trap.trap_type,
                    "action": trap.action,
                    "confidence": trap.confidence,
                    "lifecycle_status": trap.lifecycle_status,
                    "outcome": trap.outcome,
                    "trigger_reasons": trap.trigger_reasons,
                    "data_quality": trap.data_quality,
                    "is_synthetic": trap.is_synthetic
                }
                for trap in traps
            ]
        except Exception as e:
            logger.error(f"Error retrieving trap evidence for trade {trade_memory.trade_id}: {e}")
            return {"error": "Unable to retrieve trap evidence"}

    # Association-only: any traps with overlapping detection windows for the
    # same index. Never claims causation.
    auto_associated = []
    try:
        auto_associated = _suggest_associated_traps(trade_memory)
    except Exception as e:  # pragma: no cover - defensive
        logger.debug("Trap auto-association failed for %s: %s", trade_memory.trade_id, e)

    if not linked_traps and not auto_associated:
        return {
            "traps": [],
            "association": "NONE",
            "note": "No trap episodes linked or overlapping — no trap claim is made.",
        }

    return {
        "traps": linked_traps,
        "temporally_overlapping": auto_associated,
        "association": "TEMPORAL_WINDOW_OVERLAP",
        "causation": False,
        "note": "Trap episodes are associated by ID or temporal overlap only; "
                "this trade review makes NO causal claim about any trap signal.",
    }


def _get_market_context_at_execution(trade_memory: TradeMemory) -> Dict[str, Any]:
    """
    Retrieve market context at the time of trade execution from genuine
    HistoricalMarketState records.

    Only genuine (non-synthetic) market states are used; when the closest
    recorded state is synthetic, fields are reported as UNKNOWN rather than
    presenting synthetic values as real market conditions.

    Returns:
        Dictionary containing market context data
    """
    from mbie.models import HistoricalMarketState

    timestamp = trade_memory.timestamp_executed or trade_memory.timestamp_requested
    index_value = None
    index_genuine = False
    context_rows = 0
    if timestamp:
        rows = HistoricalMarketState.get_around_timestamp(
            trade_memory.index, timestamp, window_minutes=10
        )
        context_rows = len(rows)
        latest = HistoricalMarketState.get_latest_before(
            trade_memory.index, timestamp
        )
        if latest is not None:
            state = latest.get_market_state() if hasattr(latest, "get_market_state") else None
            if state is not None:
                ltp = getattr(getattr(state, "price", None), "ltp", None)
                if ltp is not None:
                    synthetic = bool(getattr(ltp, "is_synthetic", False))
                    provenance = getattr(ltp, "provenance", None)
                    synthetic = synthetic or bool(
                        provenance and getattr(provenance, "is_synthetic", False)
                    )
                    value = getattr(ltp, "value", None)
                    if value is not None and not synthetic:
                        index_value = float(value)
                        index_genuine = True

    return {
        "index": trade_memory.index,
        "symbol": trade_memory.symbol,
        "execution_time": timestamp.isoformat() if timestamp else None,
        "index_value_at_execution": index_value,
        "index_value_genuine": index_genuine,
        "volatility_regime": "UNKNOWN",  # No genuine VIX series persisted; never fabricated.
        "context_states_observed": context_rows,
        "market_hours": _is_market_hours(timestamp) if timestamp else None
    }


def _get_historical_context(trade_memory: TradeMemory) -> Dict[str, Any]:
    """
    Retrieve read-only historical context for the traded index around the trade
    window using only genuine HistoricalMarketState observations.

    Reports counts and observable extremes, and explicitly declines to
    fabricate statistics (e.g. win rates) that have no recorded basis.

    Args:
        trade_memory: TradeMemory instance

    Returns:
        Dictionary containing historical context (empty-safe; never fabricated)
    """
    from mbie.models import HistoricalMarketState

    if not trade_memory.timestamp_executed:
        return {"available": False, "summary": [], "fabricated": False,
                "note": "No execution timestamp — historical context unavailable"}

    # Recent states before the trade (window: up to 10 latest)
    recent = list(HistoricalMarketState.get_latest_n(trade_memory.index, n=20))
    spots = []
    for row in recent:
        state = row.get_market_state() if hasattr(row, "get_market_state") else None
        if state is None:
            continue
        ltp = getattr(getattr(state, "price", None), "ltp", None)
        if ltp is None:
            continue
        if bool(getattr(ltp, "is_synthetic", False)):
            continue
        value = getattr(ltp, "value", None)
        if value is not None:
            spots.append({"timestamp": row.timestamp, "spot": float(value)})

    if not spots:
        return {
            "available": False,
            "genuine_observations": 0,
            "summary": [],
            "fabricated": False,
            "note": "No genuine historical spot observations recorded for index",
        }

    values = [s["spot"] for s in spots]
    return {
        "available": True,
        "index": trade_memory.index,
        "genuine_observations": len(values),
        "summary": {
            "latest_spot": values[0],
            "min_spot": min(values),
            "max_spot": max(values),
            "span_points": round(max(values) - min(values), 2),
        },
        "fabricated": False,
        "note": "Observable ranges only. No win rates or statistical claims are made "
                "without a recorded basis.",
    }


def _suggest_associated_traps(
    trade_memory: TradeMemory, lookback_days: int = 7
) -> List[Dict[str, Any]]:
    """
    Find TrapEpisode records for the same index whose detection window overlaps
    the trade, purely as *association* — never causation.

    The overlap is the temporal proximity between trade execution and trap
    detection for the same index/symbol cluster. Returns read-only snippets of
    recorded episode facts. If nothing overlaps, returns [] (no fabricated
    associations).
    """
    from datetime import timedelta
    from django.utils import timezone as dj_tz
    from mbie.traps.models import TrapEpisode

    anchor = trade_memory.timestamp_executed or trade_memory.timestamp_requested
    if not anchor:
        return []

    start = anchor - timedelta(days=lookback_days)
    episodes = TrapEpisode.objects.filter(
        index=trade_memory.index,
        detection_timestamp__gte=start,
        detection_timestamp__lte=anchor + timedelta(days=1),
    ).order_by("-detection_timestamp")[:5]

    result = []
    for trap in episodes:
        result.append({
            "episode_id": trap.episode_id,
            "trap_type": trap.trap_type,
            "action": trap.action,
            "confidence": trap.confidence,
            "lifecycle_status": trap.lifecycle_status,
            "outcome": trap.outcome,
            "detection_timestamp": trap.detection_timestamp.isoformat()
            if trap.detection_timestamp else None,
            "data_quality": trap.data_quality,
            "is_synthetic": trap.is_synthetic,
            "association": "TEMPORAL_WINDOW_OVERLAP",
            "causation": False,
        })
    return result


def _is_market_hours(timestamp: datetime) -> bool:
    """
    Check if a timestamp falls within market hours.

    Args:
        timestamp: Datetime to check

    Returns:
        Boolean indicating if timestamp is within market hours
    """
    if not timestamp:
        return False

    # Convert to IST if needed
    if timezone.is_aware(timestamp):
        ist_time = timestamp.astimezone(timezone.get_default_timezone())
    else:
        ist_time = timezone.make_aware(timestamp, timezone.get_default_timezone())

    # Market hours: 9:15 AM to 3:30 PM IST, Monday to Friday
    if ist_time.weekday() >= 5:  # Weekend
        return False

    market_open = ist_time.replace(hour=9, minute=15, second=0, microsecond=0)
    market_close = ist_time.replace(hour=15, minute=30, second=0, microsecond=0)

    return market_open <= ist_time <= market_close


def _calculate_achieved_rr(trade_memory: TradeMemory) -> Optional[float]:
    """
    Calculate the achieved risk-reward ratio based on actual execution.

    Args:
        trade_memory: TradeMemory instance

    Returns:
        Achieved risk-reward ratio or None if insufficient data
    """
    if not trade_memory.entry_price_actual or not trade_memory.exit_value:
        return None

    if trade_memory.action == "BUY":
        profit_loss = float(trade_memory.exit_value) - float(trade_memory.entry_cost)
        risk_amount = float(trade_memory.entry_cost)  # Simplified - actual risk would be to SL
    else:  # SELL
        profit_loss = float(trade_memory.entry_cost) - float(trade_memory.exit_value)
        risk_amount = float(trade_memory.entry_cost)  # Simplified

    if risk_amount == 0:
        return None

    return abs(profit_loss / risk_amount)


def _calculate_planned_rr(trade_memory: TradeMemory) -> Optional[float]:
    """
    Calculate the planned risk-reward ratio based on requested levels.

    Args:
        trade_memory: TradeMemory instance

    Returns:
        Planned risk-reward ratio or None if insufficient data
    """
    if not trade_memory.entry_price_requested or not trade_memory.target1_price_requested:
        return None

    if trade_memory.action == "BUY":
        # For BUY: risk to SL, reward to target
        if not trade_memory.sl_price_requested:
            return None
        risk = float(trade_memory.entry_price_requested) - float(trade_memory.sl_price_requested)
        reward = float(trade_memory.target1_price_requested) - float(trade_memory.entry_price_requested)
    else:  # SELL
        # For SELL: risk to SL (above entry), reward to target (below entry)
        if not trade_memory.sl_price_requested:
            return None
        risk = float(trade_memory.sl_price_requested) - float(trade_memory.entry_price_requested)
        reward = float(trade_memory.entry_price_requested) - float(trade_memory.target1_price_requested)

    if risk == 0:
        return None

    return reward / risk


def _calculate_mfe(trade_memory: TradeMemory) -> Optional[float]:
    """
    Calculate Maximum Favorable Excursion (MFE) from the genuine underlying
    spot series observed during the trade's open window.

    For a CE (call) trade, favorable = spot moves up from the entry fill spot;
    for a PE (put) trade, favorable = spot moves down from the entry fill spot.

    Returns the excursion in index points relative to the entry-observation
    spot, or ``None`` (rendered as NOT_AVAILABLE by callers) when fewer than
    two genuine observations exist — MFE is never invented from synthetic or
    missing data.
    """
    series = _spot_series(trade_memory)
    if len(series) < 2:
        return None
    base = series[0]["spot"]
    if trade_memory.trade_type == "CE":
        return max(max((s["spot"] for s in series[1:]), default=base) - base, 0)
    elif trade_memory.trade_type == "PE":
        return max(base - min((s["spot"] for s in series[1:]), default=base), 0)
    return None


def _calculate_mae(trade_memory: TradeMemory) -> Optional[float]:
    """
    Calculate Maximum Adverse Excursion (MAE) from the genuine underlying
    spot series observed during the trade's open window.

    For a CE trade, adverse = spot moves down from the entry fill spot; for a
    PE trade, adverse = spot moves up.

    Returns the excursion in index points, or ``None`` (NOT_AVAILABLE) when
    fewer than two genuine observations exist.
    """
    series = _spot_series(trade_memory)
    if len(series) < 2:
        return None
    base = series[0]["spot"]
    if trade_memory.trade_type == "CE":
        return max(base - min((s["spot"] for s in series[1:]), default=base), 0)
    elif trade_memory.trade_type == "PE":
        return max(max((s["spot"] for s in series[1:]), default=base) - base, 0)
    return None