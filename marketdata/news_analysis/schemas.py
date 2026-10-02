"""Strict validation for untrusted structured news extraction payloads."""

from decimal import Decimal, InvalidOperation

from .config import ARTICLE_TONES, EVENT_CATEGORIES, SECTORS, SUPPORTED_INDICES

SCHEMA_REQUIRED = {
    "event_type",
    "entities",
    "article_tone",
    "affected_sectors",
    "affected_indices",
    "severity",
    "novelty",
    "duration",
    "evidence",
}
SCHEMA_OPTIONAL = {"model_confidence"}
SEVERITIES = {"LOW", "MEDIUM", "HIGH", "CRITICAL", "UNKNOWN"}
NOVELTY = {"UNIQUE_ARTICLE", "POSSIBLE_SAME_EVENT", "UNKNOWN"}
DURATIONS = {"INTRADAY", "SHORT_TERM", "PERSISTENT", "UNKNOWN"}
EVIDENCE_TYPES = {"EVENT_FACT", "DIRECTIONAL_CLAIM", "ENTITY", "OTHER"}
SOURCE_FIELDS = {"TITLE", "SUMMARY", "CONTENT"}
MAX_ENTITY_LENGTH = 160
MAX_EVIDENCE_LENGTH = 1000


class ExtractionValidationError(ValueError):
    """Raised when structured extraction is malformed or not source-grounded."""


def _string_list(value, field, allowed=None):
    if not isinstance(value, list):
        raise ExtractionValidationError(f"{field} must be a list")
    if any(not isinstance(item, str) or len(item) > MAX_ENTITY_LENGTH for item in value):
        raise ExtractionValidationError(f"{field} contains an invalid or overlong string")
    if allowed is not None and any(item not in allowed for item in value):
        raise ExtractionValidationError(f"{field} contains an unsupported value")
    return value


def validate_extraction(payload, article):
    """Validate exact keys, enums, list shapes, numeric range and source quotes.

    This validates extraction structure only. It does not validate causal
    market impact or make any trading decision.
    """
    if not isinstance(payload, dict):
        raise ExtractionValidationError("payload must be an object")
    missing = SCHEMA_REQUIRED - set(payload)
    extra = set(payload) - SCHEMA_REQUIRED - SCHEMA_OPTIONAL
    if missing:
        raise ExtractionValidationError(f"missing fields: {', '.join(sorted(missing))}")
    if extra:
        raise ExtractionValidationError(f"unexpected fields: {', '.join(sorted(extra))}")

    if payload["event_type"] not in EVENT_CATEGORIES:
        raise ExtractionValidationError("event_type is not a supported enum")
    if payload["article_tone"] not in ARTICLE_TONES:
        raise ExtractionValidationError("article_tone is not a supported enum")
    if payload["severity"] not in SEVERITIES:
        raise ExtractionValidationError("severity is not a supported enum")
    if payload["novelty"] not in NOVELTY:
        raise ExtractionValidationError("novelty is not a supported enum")
    if payload["duration"] not in DURATIONS:
        raise ExtractionValidationError("duration is not a supported enum")

    entities = _string_list(payload["entities"], "entities")
    sectors = _string_list(payload["affected_sectors"], "affected_sectors", set(SECTORS))
    indices = _string_list(payload["affected_indices"], "affected_indices", set(SUPPORTED_INDICES))
    evidence = payload["evidence"]
    if not isinstance(evidence, list):
        raise ExtractionValidationError("evidence must be a list")

    source_fields = {
        "TITLE": str(article.get("title") or ""),
        "SUMMARY": str(article.get("summary") or ""),
        "CONTENT": str(article.get("content") or ""),
    }
    normalized_evidence = []
    for item in evidence:
        if not isinstance(item, dict) or set(item) != {"source_field", "evidence_type", "text"}:
            raise ExtractionValidationError("each evidence item must contain source_field, evidence_type and text")
        source_field = item["source_field"]
        evidence_type = item["evidence_type"]
        text = item["text"]
        if source_field not in SOURCE_FIELDS or evidence_type not in EVIDENCE_TYPES:
            raise ExtractionValidationError("evidence contains an unsupported enum")
        if not isinstance(text, str) or not text or len(text) > MAX_EVIDENCE_LENGTH:
            raise ExtractionValidationError("evidence text is empty or overlong")
        if text not in source_fields[source_field]:
            raise ExtractionValidationError("evidence is not an exact source-article excerpt")
        normalized_evidence.append(item)

    confidence = payload.get("model_confidence")
    if confidence is not None:
        if isinstance(confidence, bool):
            raise ExtractionValidationError("model_confidence must be numeric in [0, 1]")
        try:
            confidence = Decimal(str(confidence))
        except (InvalidOperation, TypeError, ValueError):
            raise ExtractionValidationError("model_confidence must be numeric in [0, 1]")
        if not confidence.is_finite() or confidence < 0 or confidence > 1:
            raise ExtractionValidationError("model_confidence must be numeric in [0, 1]")

    result = dict(payload)
    result["entities"] = entities
    result["affected_sectors"] = sectors
    result["affected_indices"] = indices
    result["evidence"] = normalized_evidence
    result["model_confidence"] = str(confidence) if confidence is not None else None
    return result
