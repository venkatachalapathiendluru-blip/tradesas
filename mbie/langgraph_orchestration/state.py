"""
mbie.langgraph_orchestration.state — Typed state for LangGraph orchestration.

Defines the state structure that flows through the LangGraph nodes.
Contains only information needed by the intelligence workflow.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional, List, Dict, Any
from datetime import datetime

from mbie.schemas import MarketState
from mbie.temporal.models import TemporalContext
from mbie.ai.contracts import AIRequest, AIResponse


@dataclass(frozen=True)
class OrchestrationState:
    """
    State that flows through the LangGraph orchestration nodes.

    Contains only information needed by the intelligence workflow.
    No broker credentials, order objects, or execution functions.
    """

    # Input validation
    request_id: str
    index: str
    timestamp: str  # ISO format
    market_state: Optional[MarketState] = None

    # Validation results
    is_valid: bool = False
    validation_errors: List[str] = field(default_factory=list)
    data_quality_assessment: Optional[str] = None  # HIGH_QUALITY, DEGRADED, INSUFFICIENT

    # Temporal context (from Phase 2)
    temporal_context: Optional[TemporalContext] = None

    # Evidence from each phase
    historical_evidence: List[Dict[str, Any]] = field(default_factory=list)
    trap_evidence: List[Dict[str, Any]] = field(default_factory=list)
    knowledge_evidence: List[Dict[str, Any]] = field(default_factory=list)

    # Assembled evidence package
    evidence_package: Optional[Dict[str, Any]] = None

    # Reasoning context
    reasoning_context: Optional[Dict[str, Any]] = None

    # AI interaction
    ai_request: Optional[AIRequest] = None
    ai_response: Optional[AIResponse] = None

    # Contradiction checking
    contradictions: List[Dict[str, Any]] = field(default_factory=list)

    # Final response
    structured_response: Optional[Dict[str, Any]] = None
    response_validation_passed: bool = False

    # Errors and metadata
    errors: List[str] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)

    # Node execution tracking
    current_node: str = ""
    executed_nodes: List[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        """Convert to dictionary for serialization."""
        return {
            "request_id": self.request_id,
            "index": self.index,
            "timestamp": self.timestamp,
            "market_state": self.market_state.to_dict() if self.market_state else None,
            "is_valid": self.is_valid,
            "validation_errors": self.validation_errors,
            "data_quality_assessment": self.data_quality_assessment,
            "temporal_context": self.temporal_context.to_dict() if self.temporal_context else None,
            "historical_evidence": self.historical_evidence,
            "trap_evidence": self.trap_evidence,
            "knowledge_evidence": self.knowledge_evidence,
            "evidence_package": self.evidence_package,
            "reasoning_context": self.reasoning_context,
            "ai_request": self.ai_request.__dict__ if self.ai_request else None,
            "ai_response": self.ai_response.__dict__ if self.ai_response else None,
            "contradictions": self.contradictions,
            "structured_response": self.structured_response,
            "response_validation_passed": self.response_validation_passed,
            "errors": self.errors,
            "metadata": self.metadata,
            "current_node": self.current_node,
            "executed_nodes": self.executed_nodes
        }


@dataclass(frozen=True)
class EvidencePackage:
    """
    Unified evidence package assembled from all phases.

    This is the main input to the AI reasoning node.
    """

    market_facts: Dict[str, Any]  # Current market state facts
    temporal_evidence: List[Dict[str, Any]]  # From temporal analysis
    historical_evidence: List[Dict[str, Any]]  # From historical memory
    trap_evidence: List[Dict[str, Any]]  # From trap intelligence
    knowledge_evidence: List[Dict[str, Any]]  # From knowledge RAG
    data_quality: str  # HIGH_QUALITY, DEGRADED, INSUFFICIENT
    provenance: Dict[str, str]  # Source of each evidence type
    timestamp: str  # When evidence was assembled
    index: str  # Which index this evidence is for

    def to_dict(self) -> dict:
        """Convert to dictionary for serialization."""
        from mbie.schemas import _serialize

        return _serialize({
            "market_facts": self.market_facts,
            "temporal_evidence": self.temporal_evidence,
            "historical_evidence": self.historical_evidence,
            "trap_evidence": self.trap_evidence,
            "knowledge_evidence": self.knowledge_evidence,
            "data_quality": self.data_quality,
            "provenance": self.provenance,
            "timestamp": self.timestamp,
            "index": self.index
        })


@dataclass(frozen=True)
class StructuredResponseContract:
    """
    Strict structured response contract for humanized AI analysis.

    Clearly distinguishes FACT, EVIDENCE, INTERPRETATION, UNKNOWN.
    """

    headline: str  # One-sentence summary of what's happening
    state: str  # Current market state description
    what_changed: List[str]  # Specific changes from temporal context
    why_it_matters: List[str]  # Why this situation is significant
    historical_context: List[str]  # Relevant historical evidence
    trap_context: List[str]  # Relevant trap evidence
    contradictions: List[str]  # Identified contradictions
    risk_context: List[str]  # Risk factors to consider
    confidence: str  # HIGH, MEDIUM, LOW, VERY_LOW
    setup_status: str  # READY, CAUTION, NOT_READY, INSUFFICIENT_DATA
    evidence: List[Dict[str, Any]]  # Evidence supporting the analysis
    limitations: List[str]  # Known limitations or uncertainties

    def to_dict(self) -> dict:
        """Convert to dictionary for serialization."""
        return {
            "headline": self.headline,
            "state": self.state,
            "what_changed": self.what_changed,
            "why_it_matters": self.why_it_matters,
            "historical_context": self.historical_context,
            "trap_context": self.trap_context,
            "contradictions": self.contradictions,
            "risk_context": self.risk_context,
            "confidence": self.confidence,
            "setup_status": self.setup_status,
            "evidence": self.evidence,
            "limitations": self.limitations
        }
