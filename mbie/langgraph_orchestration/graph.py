"""
mbie.langgraph_orchestration.graph — LangGraph orchestration for Phase 6 Controlled LangGraph Intelligence Orchestration.

Defines the LangGraph state graph that combines deterministic market evidence, historical evidence,
trap evidence, and knowledge evidence to produce a validated humanized AI analysis.
"""

from __future__ import annotations

from typing import Literal, Optional, List, Dict, Any
from datetime import datetime
from dataclasses import replace

from langgraph.graph import StateGraph, END
from langgraph.graph.state import CompiledStateGraph

from .state import OrchestrationState, EvidencePackage, StructuredResponseContract
from .grounding import check_response_grounding
from mbie.schemas import MarketState
from mbie.temporal.models import TemporalContext
from mbie.temporal.context import build_temporal_context
from mbie.models import HistoricalMarketState
from mbie.traps.services import get_trap_episodes_for_index
from knowledge.retrieval import search_chunks
from mbie.ai.gateway import get_gateway
from mbie.ai.contracts import AIRequest, StructuredOutputSpec
import logging
import json

logger = logging.getLogger("mbie.langgraph_orchestration")


# ── Node Functions ─────────────────────────────────────────────────────────────────────────────

def validate_input(state: OrchestrationState) -> OrchestrationState:
    """Validate the input request.

    Checks that required fields are present and have valid values.
    """
    logger.info("Node: validate_input")
    errors = []

    # Check required fields
    if not state.request_id:
        errors.append("Missing request_id")
    if not state.index:
        errors.append("Missing index")
    if not state.timestamp:
        errors.append("Missing timestamp")

    # Validate index format (basic)
    valid_indices = ["NIFTY", "SENSEX", "BANKNIFTY"]
    if state.index and state.index.upper() not in valid_indices:
        errors.append(f"Invalid index: {state.index}. Must be one of {valid_indices}")

    # Validate timestamp format (basic ISO)
    try:
        datetime.fromisoformat(state.timestamp.replace('Z', '+00:00'))
    except ValueError:
        errors.append(f"Invalid timestamp format: {state.timestamp}. Expected ISO format.")

    is_valid = len(errors) == 0

    return replace(state,
        is_valid=is_valid,
        validation_errors=errors,
        current_node="validate_input",
        executed_nodes=state.executed_nodes + ["validate_input"]
    )


def validate_market_state(state: OrchestrationState) -> OrchestrationState:
    """Validate the market state.

    Checks that market_state is present and contains required data.
    """
    logger.info("Node: validate_market_state")
    errors = state.validation_errors.copy()

    if not state.is_valid:
        # Skip if input validation failed
        return replace(state,
            current_node="validate_market_state",
            executed_nodes=state.executed_nodes + ["validate_market_state"]
        )

    if state.market_state is None:
        errors.append("Missing market_state")
    else:
        # Basic validation: check that it's a MarketState instance
        if not isinstance(state.market_state, MarketState):
            errors.append("market_state is not a valid MarketState instance")
        else:
            # Check for required fields in MarketState (if any)
            # We assume MarketState has its own validation
            pass

    is_valid = len(errors) == 0

    return replace(state,
        is_valid=is_valid,
        validation_errors=errors,
        current_node="validate_market_state",
        executed_nodes=state.executed_nodes + ["validate_market_state"]
    )


def validate_data_quality(state: OrchestrationState) -> OrchestrationState:
    """Assess data quality of the market state.

    Uses existing data quality assessment from MarketState or determines based on freshness.
    """
    logger.info("Node: validate_data_quality")
    errors = state.errors.copy()

    if not state.is_valid:
        return replace(state,
            current_node="validate_data_quality",
            executed_nodes=state.executed_nodes + ["validate_data_quality"]
        )

    # Determine data quality assessment
    # We assume MarketState has a data_quality domain with freshness information
    data_quality = "UNKNOWN"
    if state.market_state:
        try:
            # Access the data_quality domain from MarketState
            # Assuming MarketState has a data_quality attribute that contains freshness
            if hasattr(state.market_state, 'data_quality') and state.market_state.data_quality:
                data_quality_domain = state.market_state.data_quality
                # Extract freshness value - assuming it's accessible as .freshness or similar
                # Based on the task description, we're looking for values like "FRESH", "HISTORICAL", etc.
                freshness_value = None

                # Try different ways to access the freshness value
                if hasattr(data_quality_domain, 'freshness'):
                    freshness_value = data_quality_domain.freshness
                elif isinstance(data_quality_domain, dict) and 'freshness' in data_quality_domain:
                    freshness_value = data_quality_domain['freshness']
                elif hasattr(data_quality_domain, 'overall_freshness'):
                    freshness_value = data_quality_domain.overall_freshness
                elif hasattr(data_quality_domain, 'value'):
                    freshness_value = data_quality_domain.value

                if hasattr(freshness_value, 'value'):
                    freshness_value = freshness_value.value

                # Map the freshness value to the expected data quality assessment
                if freshness_value:
                    freshness_str = str(freshness_value).upper()
                    if freshness_value in ["FRESH", "FRESHNESS_FRESH"] or freshness_str == "FRESH":
                        data_quality = "HIGH_QUALITY"
                    elif freshness_value in ["HISTORICAL", "FRESHNESS_HISTORICAL"] or freshness_str == "HISTORICAL":
                        data_quality = "HIGH_QUALITY"
                    elif freshness_value in ["STALE", "FRESHNESS_STALE"] or freshness_str == "STALE":
                        data_quality = "DEGRADED"
                    elif freshness_value in ["SYNTHETIC", "FRESHNESS_SYNTHETIC"] or freshness_str == "SYNTHETIC":
                        data_quality = "DEGRADED"
                    elif freshness_value in ["MISSING", "FRESHNESS_MISSING"] or freshness_str == "MISSING":
                        data_quality = "INSUFFICIENT"
                    else:
                        # Default to DEGRADED for unknown values
                        data_quality = "DEGRADED"
                else:
                    # If we can't extract freshness, check if the data_quality domain itself indicates quality
                    # This is a fallback in case the domain directly gives us the quality assessment
                    quality_str = str(data_quality_domain).upper()
                    if "HIGH" in quality_str or "FRESH" in quality_str:
                        data_quality = "HIGH_QUALITY"
                    elif "DEGRADED" in quality_str or "STALE" in quality_str or "SYNTHETIC" in quality_str:
                        data_quality = "DEGRADED"
                    elif "INSUFFICIENT" in quality_str or "MISSING" in quality_str:
                        data_quality = "INSUFFICIENT"
                    else:
                        data_quality = "DEGRADED"  # Default fallback
            else:
                # No data_quality domain available
                data_quality = "DEGRADED"  # Assume degraded if no data quality info
        except Exception as e:
            logger.warning(f"Failed to extract data quality from MarketState: {e}")
            data_quality = "DEGRADED"  # Default to degraded on error

    return replace(state,
        data_quality_assessment=data_quality,
        errors=errors,
        current_node="validate_data_quality",
        executed_nodes=state.executed_nodes + ["validate_data_quality"]
    )


def build_temporal_context_node(state: OrchestrationState) -> OrchestrationState:
    """Build temporal context using Phase 2 Temporal Intelligence.

    Retrieves recent market states and builds temporal context.
    """
    logger.info("Node: build_temporal_context")
    errors = state.errors.copy()

    if not state.is_valid:
        return replace(state,
            current_node="build_temporal_context",
            executed_nodes=state.executed_nodes + ["build_temporal_context"]
        )

    temporal_context = None
    try:
        # We need to retrieve recent historical market states for the index
        # We'll get the latest N states (e.g., 10) to build temporal context
        limit = 10
        # Get historical states ending at the current timestamp
        # We need to get states before and including the current timestamp
        # For simplicity, we'll get the latest N states and assume they are recent
        historical_states_qs = HistoricalMarketState.get_latest_n(
            index=state.index,
            n=limit
        )
        historical_states = list(historical_states_qs)

        # If we have at least 2 states, we can build temporal context
        if len(historical_states) >= 2:
            # Convert HistoricalMarketState objects to MarketState objects
            market_states = [state.get_market_state() for state in historical_states]
            temporal_context = build_temporal_context(market_states)
        else:
            logger.warning(f"Insufficient historical states to build temporal context for {state.index}")
    except Exception as e:
        logger.error(f"Failed to build temporal context: {e}")
        errors.append(f"Temporal context building failed: {str(e)}")

    return replace(state,
        temporal_context=temporal_context,
        errors=errors,
        current_node="build_temporal_context",
        executed_nodes=state.executed_nodes + ["build_temporal_context"]
    )


def _expiry_str(expiry) -> Optional[str]:
    """Render an expiry for evidence, never the literal string ``"None"``.

    ``str(getattr(options, "expiry", "")) or None`` produced ``"None"`` whenever
    the attribute was present but null, because ``str(None)`` is the truthy
    string ``"None"``.  An evidence field reading the string "None" is worse than
    a null one: a consumer cannot tell it from a real expiry label.
    """
    if expiry is None:
        return None
    text = str(expiry).strip()
    if not text or text.lower() == "none":
        return None
    return text


def retrieve_historical_evidence(state: OrchestrationState) -> OrchestrationState:
    """Retrieve historical market evidence using Phase 3 Historical Market Memory.

    Retrieves comparable historical states and sequences.
    """
    logger.info("Node: retrieve_historical_evidence")
    errors = state.errors.copy()

    if not state.is_valid:
        return replace(state,
            current_node="retrieve_historical_evidence",
            executed_nodes=state.executed_nodes + ["retrieve_historical_evidence"]
        )

    historical_evidence = []
    try:
        # Retrieve historical market states around the current timestamp
        # We'll get states within a time window (e.g., last 30 days)
        # For simplicity, we'll get the latest 5 states before the current timestamp
        # We need to parse the timestamp to get a datetime object
        current_time = datetime.fromisoformat(state.timestamp.replace('Z', '+00:00'))

        # Get historical states in a time range (e.g., last 24 hours)
        from datetime import timedelta
        start_time = current_time - timedelta(hours=24)
        end_time = current_time

        historical_states_qs = HistoricalMarketState.get_in_time_range(
            index=state.index,
            start_timestamp=start_time,
            end_timestamp=end_time
        )
        historical_states = list(historical_states_qs.order_by('-timestamp'))  # latest first

        # Convert to evidence format
        for hist_state in historical_states[:10]:  # Limit to 10 most recent
            try:
                market_state = hist_state.get_market_state()
                # MarketState is a sectioned dataclass (identity / price /
                # options / orderflow / ...).  There is no top-level ``ltp`` or
                # ``vix`` attribute, so reading them off the root silently
                # produced an all-null summary.  Read the real nested sections.
                price = getattr(market_state, "price", None)
                options = getattr(market_state, "options", None)
                orderflow = getattr(market_state, "orderflow", None)
                identity = getattr(market_state, "identity", None)
                evidence_item = {
                    "timestamp": hist_state.timestamp.isoformat(),
                    "index": hist_state.index,
                    "market_state_summary": {
                        "index": getattr(identity, "index", None) or hist_state.index,
                        "session_phase": getattr(identity, "session_phase", None),
                        "ltp": getattr(price, "ltp", None),
                        "change_pct": getattr(price, "change_pct", None),
                        "day_high": getattr(price, "day_high", None),
                        "day_low": getattr(price, "day_low", None),
                        "pcr": getattr(options, "pcr", None),
                        "atm_strike": getattr(options, "atm_strike", None),
                        "atm_ce_ltp": getattr(options, "atm_ce_ltp", None),
                        "atm_pe_ltp": getattr(options, "atm_pe_ltp", None),
                        "expiry": _expiry_str(getattr(options, "expiry", None)),
                        "dte": getattr(options, "dte", None),
                        "cvd_net": getattr(orderflow, "cvd_net", None),
                    },
                    "provenance": "historical_market_memory",
                    "data_source": "HistoricalMarketState"
                }
                historical_evidence.append(evidence_item)
            except Exception as e:
                logger.warning(f"Failed to process historical state {hist_state.id}: {e}")
                continue

    except Exception as e:
        logger.error(f"Failed to retrieve historical evidence: {e}")
        errors.append(f"Historical evidence retrieval failed: {str(e)}")

    return replace(state,
        historical_evidence=historical_evidence,
        errors=errors,
        current_node="retrieve_historical_evidence",
        executed_nodes=state.executed_nodes + ["retrieve_historical_evidence"]
    )


def retrieve_trap_evidence(state: OrchestrationState) -> OrchestrationState:
    """Retrieve trap evidence using Phase 4 Trap Intelligence.

    Retrieves relevant trap episodes and their outcomes.
    """
    logger.info("Node: retrieve_trap_evidence")
    errors = state.errors.copy()

    if not state.is_valid:
        return replace(state,
            current_node="retrieve_trap_evidence",
            executed_nodes=state.executed_nodes + ["retrieve_trap_evidence"]
        )

    trap_evidence = []
    try:
        # Retrieve trap episodes for the index from the last 24 hours
        from datetime import timedelta
        current_time = datetime.fromisoformat(state.timestamp.replace('Z', '+00:00'))
        start_time = current_time - timedelta(hours=24)

        trap_episodes = get_trap_episodes_for_index(
            index=state.index,
            limit=50,
            start_time=start_time,
            end_time=current_time
        )

        # Convert to evidence format
        for episode in trap_episodes:
            evidence_item = {
                "episode_id": episode.episode_id,
                "trap_type": episode.trap_type,
                "action": episode.action,
                "detection_timestamp": episode.detection_timestamp.isoformat() if episode.detection_timestamp else None,
                "lifecycle_status": episode.lifecycle_status,
                "outcome": episode.outcome,
                "outcome_timestamp": episode.outcome_timestamp.isoformat() if episode.outcome_timestamp else None,
                "trigger_reasons": episode.trigger_reasons,
                "missed_reasons": episode.missed_reasons,
                "data_quality": episode.data_quality,
                "is_synthetic": episode.is_synthetic,
                "provenance": "trap_intelligence"
            }
            trap_evidence.append(evidence_item)

    except Exception as e:
        logger.error(f"Failed to retrieve trap evidence: {e}")
        errors.append(f"Trap evidence retrieval failed: {str(e)}")

    return replace(state,
        trap_evidence=trap_evidence,
        errors=errors,
        current_node="retrieve_trap_evidence",
        executed_nodes=state.executed_nodes + ["retrieve_trap_evidence"]
    )


def retrieve_knowledge_evidence(state: OrchestrationState) -> OrchestrationState:
    """Retrieve knowledge evidence using Phase 5 Knowledge RAG.

    Retrieves relevant approved knowledge documents and chunks.
    """
    logger.info("Node: retrieve_knowledge_evidence")
    errors = state.errors.copy()

    if not state.is_valid:
        return replace(state,
            current_node="retrieve_knowledge_evidence",
            executed_nodes=state.executed_nodes + ["retrieve_knowledge_evidence"]
        )

    knowledge_evidence = []
    try:
        # We'll search for knowledge related to the current market state
        # For simplicity, we'll use a generic query based on index and timestamp
        # In reality, we'd want to extract key concepts from the market state
        query = f"{state.index} market analysis"

        # Search for chunks
        chunks = search_chunks(
            query=query,
            filters={
                "approval_status": "APPROVED",  # Only approved knowledge
                "source_type": "FINANCIAL_RESEARCH"  # Example filter
            },
            limit=10
        )

        # Convert to evidence format
        for chunk in chunks:
            evidence_item = {
                "chunk_id": chunk['chunk_id'],
                "document_id": chunk['document_id'],
                "document_title": chunk['document_title'],
                "document_source": chunk['document_source'],
                "document_source_type": chunk['document_source_type'],
                "document_version": chunk['document_version'],
                "section": chunk['section'],
                "content": chunk['content'][:500],  # Preview
                "highlighted_content": chunk['highlighted_content'],
                "metadata": chunk['metadata'],
                "relevance": chunk['relevance'],
                "provenance": "knowledge_rag"
            }
            knowledge_evidence.append(evidence_item)

    except Exception as e:
        logger.error(f"Failed to retrieve knowledge evidence: {e}")
        errors.append(f"Knowledge evidence retrieval failed: {str(e)}")

    return replace(state,
        knowledge_evidence=knowledge_evidence,
        errors=errors,
        current_node="retrieve_knowledge_evidence",
        executed_nodes=state.executed_nodes + ["retrieve_knowledge_evidence"]
    )


def assemble_evidence(state: OrchestrationState) -> OrchestrationState:
    """Assemble evidence package from all phases.

    Combines market facts, temporal evidence, historical evidence, trap evidence, and knowledge evidence.
    """
    logger.info("Node: assemble_evidence")
    errors = state.errors.copy()

    if not state.is_valid:
        return replace(state,
            current_node="assemble_evidence",
            executed_nodes=state.executed_nodes + ["assemble_evidence"]
        )

    evidence_package = None
    try:
        # Extract market facts from the current market state
        market_facts = {}
        if state.market_state:
            # Use the MarketState's to_dict() method to get a complete dictionary representation
            market_facts = state.market_state.to_dict()

        # Provenance information
        provenance = {
            "market_facts": "current_market_state",
            "temporal_evidence": "temporal_intelligence_phase2",
            "historical_evidence": "historical_market_memory_phase3",
            "trap_evidence": "trap_intelligence_phase4",
            "knowledge_evidence": "knowledge_rag_phase5"
        }

        evidence_package = EvidencePackage(
            market_facts=market_facts,
            temporal_evidence=state.temporal_context.to_dict() if state.temporal_context else [],
            historical_evidence=state.historical_evidence,
            trap_evidence=state.trap_evidence,
            knowledge_evidence=state.knowledge_evidence,
            data_quality=state.data_quality_assessment or "UNKNOWN",
            provenance=provenance,
            timestamp=state.timestamp,
            index=state.index
        )

    except Exception as e:
        logger.error(f"Failed to assemble evidence package: {e}")
        errors.append(f"Evidence assembly failed: {str(e)}")

    return replace(state,
        evidence_package=evidence_package.to_dict() if evidence_package else None,
        errors=errors,
        current_node="assemble_evidence",
        executed_nodes=state.executed_nodes + ["assemble_evidence"]
    )


def reason(state: OrchestrationState) -> OrchestrationState:
    """Reasoning node using Phase 1 AI Gateway.

    Uses the AI Gateway to generate a reasoned analysis based on the evidence package.
    """
    logger.info("Node: reason")
    errors = state.errors.copy()

    if not state.is_valid:
        return replace(state,
            current_node="reason",
            executed_nodes=state.executed_nodes + ["reason"]
        )

    ai_request = None
    ai_response = None
    try:
        # Get the AI gateway
        gateway = get_gateway()

        # Build the prompt for the AI
        # We'll include the evidence package and instructions to remain grounded
        prompt_parts = [
            "You are a controlled AI analyst for a trading platform. Your task is to analyze the provided evidence and produce a grounded, humanized analysis.",
            "You MUST NOT:",
            "- place orders, cancel orders, modify orders, modify SL, modify targets, modify quantity, modify leverage",
            "- bypass risk gates, override execution guards, create trading signals, change strategy thresholds",
            "- invent market facts, invent historical statistics, invent trap outcomes, fabricate evidence",
            "- treat synthetic data as genuine, turn AI-generated statements into ground truth",
            "",
            "Current Analysis Request:",
            f"- Index: {state.index}",
            f"- Timestamp: {state.timestamp}",
            "",
            "Evidence Package:",
        ]

        # Add evidence package details
        if state.evidence_package:
            evidence_json = json.dumps(state.evidence_package, indent=2)
            prompt_parts.append(evidence_json)
        else:
            prompt_parts.append("No evidence available.")

        prompt_parts.extend([
            "",
            "Instructions:",
            "1. Clearly separate FACT, EVIDENCE, INTERPRETATION, and UNKNOWN in your analysis.",
            "2. Base your analysis ONLY on the provided evidence.",
            "3. If evidence is insufficient, state so clearly.",
            "4. Do not make any trading recommendations or execution instructions.",
            "5. Provide a structured response in JSON format matching the required schema.",
            "",
            "Required JSON structure:",
            json.dumps({
                "headline": "string - one-sentence summary of what's happening",
                "state": "string - current market state description",
                "what_changed": ["list of strings - specific changes from temporal context"],
                "why_it_matters": ["list of strings - why this situation is significant"],
                "historical_context": ["list of strings - relevant historical evidence"],
                "trap_context": ["list of strings - relevant trap evidence"],
                "contradictions": ["list of strings - identified contradictions"],
                "risk_context": ["list of strings - risk factors to consider"],
                "confidence": "string - HIGH, MEDIUM, LOW, VERY_LOW",
                "setup_status": "string - READY, CAUTION, NOT_READY, INSUFFICIENT_DATA",
                "evidence": ["list of objects - evidence supporting the analysis"],
                "limitations": ["list of strings - known limitations or uncertainties"]
            }, indent=2)
        ])

        user_input = "\n".join(prompt_parts)

        # Create AI request
        ai_request = AIRequest(
            user_input=user_input,
            system_instruction="You are a controlled financial analyst. Provide grounded analysis based only on provided evidence.",
            temperature=0.1,  # Low temperature for deterministic output
            max_tokens=2000,
            structured_output=StructuredOutputSpec(
                response_format="json_object",
                # We could add a schema here, but for now we'll rely on text output and validate later
                json_schema=None,
                strict=False
            )
        )

        # Generate response
        ai_response = gateway.generate(ai_request)

    except Exception as e:
        logger.error(f"Failed to generate AI response: {e}")
        errors.append(f"AI reasoning failed: {str(e)}")
        # Create a fallback response
        from mbie.ai.contracts import AIResponse, FailureCategory
        ai_response = AIResponse(
            text="",
            provider="fallback",
            model="",
            request_id=ai_request.request_id if ai_request else "unknown",
            latency_ms=0,
            success=False,
            error_category=FailureCategory.UNKNOWN,
            error_detail=str(e)
        )

    return replace(state,
        ai_request=ai_request.__dict__ if ai_request else None,
        ai_response=ai_response.__dict__ if ai_response else None,
        errors=errors,
        current_node="reason",
        executed_nodes=state.executed_nodes + ["reason"]
    )


# ── Directional conflict detection ──────────────────────────────────────────

_BULLISH_STRUCTURE = {"BULLISH", "UPTREND"}
_BEARISH_STRUCTURE = {"BEARISH", "DOWNTREND"}
_BULLISH_MASTER = {"BULLISH"}
_BEARISH_MASTER = {"BEARISH"}
_CVD_BULLISH = {"RISING"}
_CVD_BEARISH = {"FALLING"}
_TRAP_ACTION_BULLISH = {"BUY_CE"}
_TRAP_ACTION_BEARISH = {"BUY_PE"}


def _direction(value, bullish, bearish):
    """Map an explicit directional value to 'BULLISH'/'BEARISH', else None."""
    if value is None:
        return None
    v = str(value).upper()
    if v in bullish:
        return "BULLISH"
    if v in bearish:
        return "BEARISH"
    return None


def _ms_field_value(market_state, domain, field):
    """Extract the raw .value of a FieldMeta inside a MarketState domain."""
    if market_state is None:
        return None
    dom = getattr(market_state, domain, None)
    if dom is None:
        return None
    fm = getattr(dom, field, None)
    if fm is None:
        return None
    return fm.value


def _trap_evidence_directions(trap_evidence):
    """Yield (field, value, direction) for trap-actions with an explicit stance."""
    for idx, ep in enumerate(trap_evidence or []):
        if not isinstance(ep, dict):
            continue
        action = ep.get("action")
        direction = _direction(action, _TRAP_ACTION_BULLISH, _TRAP_ACTION_BEARISH)
        if direction:
            yield (
                f"trap_evidence[{idx}].action",
                action,
                direction,
            )


def _directional_evidence_sources(state: OrchestrationState) -> List[Dict[str, Any]]:
    """Collect deterministic directional evidence present in the state."""
    sources: List[Dict[str, Any]] = []

    structure_value = _ms_field_value(state.market_state, "market_structure", "structure_type")
    structure_dir = _direction(structure_value, _BULLISH_STRUCTURE, _BEARISH_STRUCTURE)
    if structure_dir:
        sources.append({
            "field": "market_structure.structure_type",
            "value": structure_value,
            "direction": structure_dir,
        })

    master_value = _ms_field_value(state.market_state, "signal_context", "master_direction")
    master_dir = _direction(master_value, _BULLISH_MASTER, _BEARISH_MASTER)
    if master_dir:
        sources.append({
            "field": "signal_context.master_direction",
            "value": master_value,
            "direction": master_dir,
        })

    cvd_value = _ms_field_value(state.market_state, "orderflow", "cvd_trend")
    cvd_dir = _direction(cvd_value, _CVD_BULLISH, _CVD_BEARISH)
    if cvd_dir:
        sources.append({
            "field": "orderflow.cvd_trend",
            "value": cvd_value,
            "direction": cvd_dir,
        })

    for field, value, direction in _trap_evidence_directions(state.trap_evidence):
        sources.append({
            "field": field,
            "value": value,
            "direction": direction,
        })

    return sources


def contradiction_check(state: OrchestrationState) -> OrchestrationState:
    """Check for contradictions in the evidence.

    Identifies conflicts between different evidence sources (deterministic only).
    """
    logger.info("Node: contradiction_check")
    errors = state.errors.copy()

    if not state.is_valid:
        return replace(state,
            current_node="contradiction_check",
            executed_nodes=state.executed_nodes + ["contradiction_check"]
        )

    contradictions = []
    try:
        # Deterministic directional conflict detection. Only explicitly
        # directional values carried by the evidence are compared. No
        # thresholds, no trading interpretation, no BUY/SELL/HOLD output.
        sources = _directional_evidence_sources(state)

        for i in range(len(sources)):
            for j in range(i + 1, len(sources)):
                a = sources[i]
                b = sources[j]
                if a["direction"] != b["direction"]:
                    contradictions.append({
                        "type": "directional_conflict",
                        "source_a": {
                            "field": a["field"],
                            "value": a["value"],
                        },
                        "source_b": {
                            "field": b["field"],
                            "value": b["value"],
                        },
                        "description": (
                            f"{a['field']}={a['value']} conflicts with "
                            f"{b['field']}={b['value']}"
                        ),
                    })

    except Exception as e:
        logger.error(f"Failed to perform contradiction check: {e}")
        errors.append(f"Contradiction check failed: {str(e)}")

    return replace(state,
        contradictions=state.contradictions + contradictions,
        errors=errors,
        current_node="contradiction_check",
        executed_nodes=state.executed_nodes + ["contradiction_check"]
    )


def response_generation(state: OrchestrationState) -> OrchestrationState:
    """Generate the final structured response from the AI output.

    Processes the AI response and formats it according to the structured response contract.
    """
    logger.info("Node: response_generation")
    errors = state.errors.copy()

    if not state.is_valid:
        return replace(state,
            current_node="response_generation",
            executed_nodes=state.executed_nodes + ["response_generation"]
        )

    structured_response = None
    try:
        # If AI response was successful and has text, we need to parse it as JSON
        if state.ai_response and state.ai_response.get('success', False):
            ai_text = state.ai_response.get('text', '').strip()

            # Try to parse as JSON
            try:
                response_data = json.loads(ai_text)

                # Validate that it has the required fields (we'll do more validation in the next node)
                # For now, we'll create the StructuredResponseContract
                structured_response = StructuredResponseContract(
                    headline=response_data.get('headline', 'Analysis completed'),
                    state=response_data.get('state', 'Unknown'),
                    what_changed=response_data.get('what_changed', []),
                    why_it_matters=response_data.get('why_it_matters', []),
                    historical_context=response_data.get('historical_context', []),
                    trap_context=response_data.get('trap_context', []),
                    contradictions=response_data.get('contradictions', []),
                    risk_context=response_data.get('risk_context', []),
                    confidence=response_data.get('confidence', 'MEDIUM'),
                    setup_status=response_data.get('setup_status', 'CAUTION'),
                    evidence=response_data.get('evidence', []),
                    limitations=response_data.get('limitations', [])
                )
            except json.JSONDecodeError:
                # If not JSON, we'll create a structured response from the text
                logger.warning("AI response was not valid JSON, creating structured response from text")
                structured_response = StructuredResponseContract(
                    headline="AI Analysis Completed",
                    state="See details",
                    what_changed=["AI generated textual analysis"],
                    why_it_matters=["Provides market context"],
                    historical_context=[],
                    trap_context=[],
                    contradictions=[],
                    risk_context=[],
                    confidence="LOW",
                    setup_status="CAUTION",
                    evidence=[{
                        "type": "text_analysis",
                        "content": ai_text[:1000]  # Limit size
                    }],
                    limitations=["AI response was not in expected JSON format"]
                )
        else:
            # AI response failed or was not successful
            logger.warning("AI response was not successful, generating fallback structured response")
            error_detail = state.ai_response.get('error_detail', 'Unknown error') if state.ai_response else 'No AI response'
            structured_response = StructuredResponseContract(
                headline="Analysis Failed",
                state="Unable to complete analysis due to AI error",
                what_changed=[],
                why_it_matters=[],
                historical_context=[],
                trap_context=[],
                contradictions=[],
                risk_context=[],
                confidence="VERY_LOW",
                setup_status="INSUFFICIENT_DATA",
                evidence=[],
                limitations=[f"AI reasoning failed: {error_detail}"]
            )

    except Exception as e:
        logger.error(f"Failed to generate structured response: {e}")
        errors.append(f"Response generation failed: {str(e)}")
        # Fallback response
        structured_response = StructuredResponseContract(
            headline="Analysis Error",
            state="Internal error during response generation",
            what_changed=[],
            why_it_matters=[],
            historical_context=[],
            trap_context=[],
            contradictions=[],
            risk_context=[],
            confidence="VERY_LOW",
            setup_status="INSUFFICIENT_DATA",
            evidence=[],
            limitations=[f"Response generation failed: {str(e)}"]
        )

    return replace(state,
        structured_response=structured_response.to_dict() if structured_response else None,
        errors=errors,
        current_node="response_generation",
        executed_nodes=state.executed_nodes + ["response_generation"]
    )


def response_validation(state: OrchestrationState, strict_grounding: bool = False) -> OrchestrationState:
    """Validate the structured response against the contract.

    Ensures the response contains required fields and correct data types, then
    checks every number the model wrote against the evidence package it was
    actually given (``mbie.langgraph_orchestration.grounding``).  Type and enum
    checks alone cannot tell a faithful "VIX 12.45" from an invented "win rate
    87%"; the grounding pass can.

    Grounding is **surfaced, not fatal**, by default: the report is written to
    ``state.metadata["grounding"]`` (so it reaches ``to_dict()`` and the API
    response) and the numbers are listed, but a response is not rejected over
    them.  Pass ``strict_grounding=True`` to make an ungrounded number an
    error.  This is a judgement call about how a consumer should treat prose,
    not a gap in detection: detection itself is unconditional.
    """
    logger.info("Node: response_validation")
    errors = state.errors.copy()

    if not state.is_valid:
        return replace(state,
            current_node="response_validation",
            executed_nodes=state.executed_nodes + ["response_validation"]
        )

    validation_passed = False
    try:
        if state.structured_response:
            # Check required fields
            required_fields = [
                "headline", "state", "what_changed", "why_it_matters",
                "historical_context", "trap_context", "contradictions",
                "risk_context", "confidence", "setup_status", "evidence", "limitations"
            ]

            missing_fields = []
            for field in required_fields:
                if field not in state.structured_response:
                    missing_fields.append(field)

            if missing_fields:
                errors.append(f"Missing required fields in structured response: {missing_fields}")
            else:
                # Check data types
                if not isinstance(state.structured_response['headline'], str):
                    errors.append("headline must be a string")
                if not isinstance(state.structured_response['state'], str):
                    errors.append("state must be a string")
                if not isinstance(state.structured_response['what_changed'], list):
                    errors.append("what_changed must be a list")
                if not isinstance(state.structured_response['why_it_matters'], list):
                    errors.append("why_it_matters must be a list")
                if not isinstance(state.structured_response['historical_context'], list):
                    errors.append("historical_context must be a list")
                if not isinstance(state.structured_response['trap_context'], list):
                    errors.append("trap_context must be a list")
                if not isinstance(state.structured_response['contradictions'], list):
                    errors.append("contradictions must be a list")
                if not isinstance(state.structured_response['risk_context'], list):
                    errors.append("risk_context must be a list")
                if not isinstance(state.structured_response['confidence'], str):
                    errors.append("confidence must be a string")
                else:
                    # Validate confidence value
                    valid_confidence = ["HIGH", "MEDIUM", "LOW", "VERY_LOW"]
                    if state.structured_response['confidence'] not in valid_confidence:
                        errors.append(f"confidence must be one of {valid_confidence}")
                if not isinstance(state.structured_response['setup_status'], str):
                    errors.append("setup_status must be a string")
                else:
                    # Validate setup_status value
                    valid_setup_status = ["READY", "CAUTION", "NOT_READY", "INSUFFICIENT_DATA"]
                    if state.structured_response['setup_status'] not in valid_setup_status:
                        errors.append(f"setup_status must be one of {valid_setup_status}")
                if not isinstance(state.structured_response['evidence'], list):
                    errors.append("evidence must be a list")
                if not isinstance(state.structured_response['limitations'], list):
                    errors.append("limitations must be a list")

                # Numerical grounding: every number the model wrote must trace
                # to a number in the evidence package it was given.
                grounding = check_response_grounding(
                    state.structured_response,
                    state.evidence_package,
                    strict=strict_grounding,
                )
                metadata = dict(state.metadata)
                metadata["grounding"] = grounding
                if not grounding.get("grounded_ok"):
                    message = (
                        f"{len(grounding.get('ungrounded') or [])} numeric claim(s) "
                        f"in the response do not trace to the evidence package: "
                        f"{[u.get('claimed') for u in grounding.get('ungrounded') or []]}"
                    )
                    logger.warning("response_validation: %s", message)
                    if strict_grounding:
                        errors.append(message)
                    else:
                        metadata.setdefault("warnings", []).append(message)
                state = replace(state, metadata=metadata)

                # If no errors, validation passed
                if len(errors) == 0:
                    validation_passed = True
        else:
            errors.append("No structured response to validate")

    except Exception as e:
        logger.error(f"Failed to validate response: {e}")
        errors.append(f"Response validation failed: {str(e)}")

    return replace(state,
        response_validation_passed=validation_passed,
        errors=errors,
        current_node="response_validation",
        executed_nodes=state.executed_nodes + ["response_validation"]
    )


# ── Graph Definition ─────────────────────────────────────────────────────────────────────────────

def create_langgraph_orchestration_graph() -> CompiledStateGraph:
    """Create and compile the LangGraph orchestration graph.

    Returns:
        CompiledStateGraph: The compiled graph ready for execution.
    """
    # Define the graph
    workflow = StateGraph(OrchestrationState)

    # Add nodes
    workflow.add_node("validate_input", validate_input)
    workflow.add_node("validate_market_state", validate_market_state)
    workflow.add_node("validate_data_quality", validate_data_quality)
    workflow.add_node("build_temporal_context", build_temporal_context_node)
    workflow.add_node("retrieve_historical_evidence", retrieve_historical_evidence)
    workflow.add_node("retrieve_trap_evidence", retrieve_trap_evidence)
    workflow.add_node("retrieve_knowledge_evidence", retrieve_knowledge_evidence)
    workflow.add_node("assemble_evidence", assemble_evidence)
    workflow.add_node("reason", reason)
    workflow.add_node("contradiction_check", contradiction_check)
    workflow.add_node("response_generation", response_generation)
    workflow.add_node("response_validation", response_validation)

    # Define the flow
    workflow.set_entry_point("validate_input")

    workflow.add_edge("validate_input", "validate_market_state")
    workflow.add_edge("validate_market_state", "validate_data_quality")
    workflow.add_edge("validate_data_quality", "build_temporal_context")
    workflow.add_edge("build_temporal_context", "retrieve_historical_evidence")
    workflow.add_edge("retrieve_historical_evidence", "retrieve_trap_evidence")
    workflow.add_edge("retrieve_trap_evidence", "retrieve_knowledge_evidence")
    workflow.add_edge("retrieve_knowledge_evidence", "assemble_evidence")
    workflow.add_edge("assemble_evidence", "reason")
    workflow.add_edge("reason", "contradiction_check")
    workflow.add_edge("contradiction_check", "response_generation")
    workflow.add_edge("response_generation", "response_validation")
    workflow.add_edge("response_validation", END)

    # Compile the graph
    app = workflow.compile()

    return app


# ── Public Interface ─────────────────────────────────────────────────────────────────────────────

def run_langgraph_orchestration(
    request_id: str,
    index: str,
    timestamp: str,
    market_state: Optional[MarketState] = None
) -> Dict[str, Any]:
    """Run the LangGraph orchestration for a given request.

    Args:
        request_id: Unique identifier for the request
        index: Market index (NIFTY, SENSEX, BANKNIFTY)
        timestamp: ISO format timestamp of the analysis
        market_state: Optional MarketState object (if not provided, will be fetched elsewhere)

    Returns:
        Dictionary containing the final state or error information.
    """
    # Initialize the state
    initial_state = OrchestrationState(
        request_id=request_id,
        index=index.upper(),
        timestamp=timestamp,
        market_state=market_state,
        is_valid=False,  # Will be set by validation nodes
        validation_errors=[],
        data_quality_assessment=None,
        temporal_context=None,
        historical_evidence=[],
        trap_evidence=[],
        knowledge_evidence=[],
        evidence_package=None,
        reasoning_context=None,
        ai_request=None,
        ai_response=None,
        contradictions=[],
        structured_response=None,
        response_validation_passed=False,
        errors=[],
        metadata={},
        current_node="",
        executed_nodes=[]
    )

    # Create and run the graph
    graph = create_langgraph_orchestration_graph()
    final_state = graph.invoke(initial_state)

    # Return the final state as a fully JSON-serializable dictionary. When
    # invoked with a dataclass schema, langgraph returns a plain dict whose
    # object-typed channels (market_state, temporal_context) still hold the
    # live objects — serialize them the same way OrchestrationState.to_dict()
    # would, so callers and consumers always get JSON-safe output.
    if isinstance(final_state, OrchestrationState):
        return final_state.to_dict()

    result = dict(final_state)
    ms = result.get("market_state")
    if isinstance(ms, MarketState):
        result["market_state"] = ms.to_dict()
    tc = result.get("temporal_context")
    if isinstance(tc, TemporalContext):
        result["temporal_context"] = tc.to_dict()
    ar = result.get("ai_request")
    if isinstance(ar, dict) and ar.get("structured_output") is not None:
        ar = dict(ar)
        so = ar["structured_output"]
        ar["structured_output"] = so.__dict__ if hasattr(so, "__dict__") else so
        result["ai_request"] = ar
    return result


# Export the graph creation function for testing or direct use
__all__ = ["create_langgraph_orchestration_graph", "run_langgraph_orchestration"]