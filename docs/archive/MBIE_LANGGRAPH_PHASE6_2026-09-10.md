# MBIE_LANGGRAPH_PHASE6_2026-09-10.md
# Controlled LangGraph Intelligence Orchestration — Phase 6

## 1. Existing Architecture

Before Phase 6, the repository already contained the following foundational phases:

- **Phase 1 — AI Gateway** (`mbie/ai/`): Provider-independent AI generation boundary with circuit breaking, structured output, and safe logging.
- **Phase 2 — Temporal Market Intelligence** (`mbie/temporal/`): Temporal context building, state deltas, temporal events, and episode detection.
- **Phase 3 — Historical Market Memory** (`mbie/models.py` + `mbie/trade_memory/`): Persistence of `HistoricalMarketState` snapshots and trade memory journal.
- **Phase 4 — Trap Intelligence** (`mbie/traps/`): Deterministic trap episode building from `TrapSignal` with lifecycle status and outcome assessment.
- **Phase 5 — Knowledge RAG** (`knowledge/`): Approved knowledge storage, chunking, and retrieval via `search_chunks` and `search_documents`.

All phases are designed to be read-only with respect to broker execution and trading strategy. They produce deterministic evidence that can be consumed by higher layers.

## 2. Graph Architecture

Phase 6 introduces a **controlled LangGraph orchestration layer** that combines evidence from all prior phases and uses the AI Gateway (Phase 1) to produce a grounded, humanized analysis.

The graph is implemented in `mbie/langgraph_orchestration/graph.py` and consists of:

- **Consumer**: `mbie/langgraph_orchestration/consumer.py` provides `request_market_intelligence(index, timestamp, market_state, gateway_override=None)` (service layer) that builds a `MarketState` via `build_market_state()` and invokes the graph. Both functions are re-exported from `mbie/langgraph_orchestration/__init__.py`. The consumer is NOT wired to any HTTP endpoint yet (Phase 8 integration point).

- **State**: `OrchestrationState` (typed, frozen dataclass) flowing through nodes.
- **Nodes**: Twelve deterministic nodes that validate input, assess data quality, retrieve evidence from each phase, assemble evidence, perform AI reasoning, check contradictions, generate and validate a structured response.
- **Edges**: Sequential flow from validation to validation, with no cycles.
- **Output**: A `StructuredResponseContract` (also a frozen dataclass) that clearly separates FACT, EVIDENCE, INTERPRETATION, and UNKNOWN.

The graph does **not** insert itself into the broker execution path. It is intended to be invoked from a background intelligence task (e.g., Celery) or on-demand via an API endpoint.

## 3. Graph State

The `OrchestrationState` contains only information needed by the intelligence workflow:

### Input Validation
- `request_id`: Unique identifier for the request.
- `index`: Market index (NIFTY, SENSEX, BANKNIFTY).
- `timestamp`: ISO format timestamp of the analysis.
- `market_state`: Optional `MarketState` object (current market snapshot).

### Validation Results
- `is_valid`: Boolean indicating if input passed validation.
- `validation_errors`: List of error messages.
- `data_quality_assessment`: String (`HIGH_QUALITY`, `DEGRADED`, `INSUFFICIENT`, `UNKNOWN`).

### Evidence from Phases
- `temporal_context`: `TemporalContext` from Phase 2.
- `historical_evidence`: List of dicts from Phase 3 (`HistoricalMarketState` snapshots).
- `trap_evidence`: List of dicts from Phase 4 (`TrapEpisode` instances).
- `knowledge_evidence`: List of dicts from Phase 5 (knowledge chunks).

### Assembled Evidence
- `evidence_package`: Dict containing market facts, temporal evidence, historical evidence, trap evidence, knowledge evidence, data quality, provenance, timestamp, and index.

### AI Interaction
- `ai_request`: Dict representation of `AIRequest` sent to the AI Gateway.
- `ai_response`: Dict representation of `AIResponse` received from the AI Gateway.

### Reasoning and Contradictions
- `reasoning_context`: Dict for intermediate reasoning (currently unused, placeholder for extension).
- `contradictions`: List of dicts describing deterministic contradictions between evidence sources.

### Final Response
- `structured_response`: Dict representation of `StructuredResponseContract`.
- `response_validation_passed`: Boolean indicating if the structured response passed validation.

### Errors and Metadata
- `errors`: List of error messages encountered during graph execution.
- `metadata`: Dict for safe, non-sensitive metadata (e.g., node latencies).
- `current_node`: Name of the node currently being executed (for observability).
- `executed_nodes`: List of node names that have been executed.

**Importantly, the state excludes:**
- Broker credentials, clients, or order objects.
- Execution functions, risk gate modifiers, or strategy parameters.
- API keys or private secrets.
- Enormous duplicated `MarketState` objects (references are used where possible).

## 4. Nodes

Each node is a pure function that takes an `OrchestrationState` and returns a new state with updated fields. Nodes are designed to be deterministic and side-effect-free (except for logging).

### 4.1 `validate_input`
Checks that `request_id`, `index`, and `timestamp` are present and have valid formats. Sets `is_valid` and `validation_errors`.

### 4.2 `validate_market_state`
Ensures `market_state` is present and is a valid `MarketState` instance. Adds to `validation_errors` if missing or invalid.

### 4.3 `validate_data_quality`
Assesses data quality of the market state. Full implementation (no longer a placeholder): for `market_state=None` it returns `UNKNOWN`; otherwise it extracts freshness from the `data_quality` domain via `.freshness`, dict `'freshness'`, or `.overall_freshness` (a plain `str` field), unwrapping `FieldMeta` values with `hasattr(v, 'value')`, and maps:
- `FRESH` / `HISTORICAL` → `HIGH_QUALITY`
- `STALE` / `SYNTHETIC` → `DEGRADED`
- `MISSING` → `INSUFFICIENT`
- unparseable → `UNKNOWN`

The output string is the canonical form (e.g., `"HIGH_QUALITY"`), NOT a substring of a dataclass `repr`. `failure_reason` captures the actual exception (not a static string) when a `MarketState` is absent or cannot be analyzed.

### 4.4 `build_temporal_context`
Retrieves the latest `N` historical market states for the index (default 10) and builds a `TemporalContext` using Phase 2's `build_temporal_context` function. **The temporal node only calls Phase 2 when `len(get_latest_n()) >= 2`**; with fewer than 2 states it sets `temporal_context` to `None` (so `temporal_evidence` in the evidence package is `[]`) and adds a non-fatal `errors` entry.

### 4.5 `retrieve_historical_evidence`
Retrieves historical market states from the last 24 hours (configurable) and converts them to evidence dicts containing timestamp, index, and a summary of key fields (LTP, VIX, PCR). Limited to 10 most recent states.

### 4.6 `retrieve_trap_evidence`
Retrieves `TrapEpisode` instances for the index from the last 24 hours (configurable) and converts them to evidence dicts containing episode ID, trap type, action, timestamps, lifecycle status, outcome, reasons, data quality, and synthetic flag.

### 4.7 `retrieve_knowledge_evidence`
Searches the knowledge base for chunks matching a generic query (e.g., "{index} market analysis") with filters for `approval_status="APPROVED"` and an example `source_type`. Returns up to 10 chunks with metadata, content preview, and relevance score.

### 4.8 `assemble_evidence`
Combines:
- `market_facts`: Simplified dict from the current `market_state` (index, timestamp).
- `temporal_evidence`: Dict from `temporal_context` (or empty list).
- `historical_evidence`: List from state.
- `trap_evidence`: List from state.
- `knowledge_evidence`: List from state.
- `data_quality`: String from state.
- `provenance`: Mapping of evidence type to source phase.
- `timestamp` and `index`: From state.

Produces an `EvidencePackage` (frozen dataclass) and stores its dict representation in the state.

### 4.9 `reason`
Builds a prompt for the AI Gateway that includes:
- Clear instructions prohibiting order execution, strategy modification, fact invention, etc.
- The current analysis request (index, timestamp).
- The evidence package (as JSON).
- Required JSON structure for the response.

Invokes the AI Gateway (`get_gateway().generate()`) with a low temperature (0.1) and max tokens (2000). Captures the `AIResponse` (or a fallback error response) and stores its dict representation.

### 4.10 `contradiction_check`
Performs **deterministic** contradiction checks between directional evidence sources using only the canonical value sets (no thresholds, no invented rules):

- `market_structure.structure_type` ∈ `{BULLISH, UPTREND, BEARISH, DOWNTREND}`
- `signal_context.master_direction` ∈ `{BULLISH, BEARISH, NEUTRAL}`
- `orderflow.cvd_trend` ∈ `{RISING, FALLING, FLAT}`
- `TrapEpisode.action` → `BUY_CE` (bullish), `BUY_PE` (bearish); others ignored

Source ordering for conflict attribution: **structure → master → cvd → traps**. Each emitted contradiction is a dict `{"type": "directional_conflict", "source_a": ..., "source_b": ..., "description": ...}`. The node never emits trading directions itself. Non-directional evidence values (e.g., quoted `BUY_PE`/`BUY_CE` inside evidence provenance text) do not count as contaminating the response.

### 4.11 `response_generation`
Processes the AI response:
- If successful and valid JSON, attempts to parse it and populate a `StructuredResponseContract`.
- If not valid JSON, creates a structured response from the text with low confidence and appropriate limitations.
- If AI response failed, generates a fallback structured response indicating the failure.

### 4.12 `response_validation`
Validates the structured response against the contract:
- Ensures all required fields are present.
- Checks data types (strings, lists).
- Validates enum values for `confidence` (`HIGH`, `MEDIUM`, `LOW`, `VERY_LOW`) and `setup_status` (`READY`, `CAUTION`, `NOT_READY`, `INSUFFICIENT_DATA`).
- Sets `response_validation_passed` accordingly.

## 5. Evidence Flow

```
Input → validate_input → validate_market_state → validate_data_quality
      → build_temporal_context → retrieve_historical_evidence
      → retrieve_trap_evidence → retrieve_knowledge_evidence
      → assemble_evidence → reason → contradiction_check
      → response_generation → response_validation → Output
```

Each node adds its output to the state. The `evidence_package` assembled in `assemble_evidence` is the primary input to the AI reasoning node.

## 6. Data-Quality Handling

The graph reads the data quality assessment from the `MarketState`'s `data_quality` domain (implemented, not placeholder), extracting the freshness value via `.freshness` / dict `'freshness'` / `.overall_freshness` (plain `str`) with `FieldMeta` unwrapping, and mapping:
- `FRESH` / `HISTORICAL` → `HIGH_QUALITY`
- `STALE` / `SYNTHETIC` → `DEGRADED`
- `MISSING` → `INSUFFICIENT`
- no market state → `UNKNOWN`

Hysteresis note: `DataQuality.overall_freshness` is a plain string, so freshness detection must NOT substring-match the whole object's `repr()` (e.g., "FRESH" would falsely match "FRESHNESS" inside the dataclass repr).

The data quality controls the amount of reasoning that is appropriate. For `INSUFFICIENT_DATA`, the AI is instructed to state that insufficient reliable market data exists for a grounded analysis.

## 7. Historical Integration

Uses `HistoricalMarketState` model (Phase 3) to retrieve snapshots via:
- `get_latest_n(index, n)` for temporal context building.
- `get_in_time_range(index, start, end)` for historical evidence retrieval.

All retrieval is read-only and idempotent. No modification of historical records occurs.

## 8. Trap Integration

Uses `mbie.traps.services.get_trap_episodes_for_index` (Phase 4) to retrieve trap episodes for the index within a time window. The service is read-only and does not modify `TrapSignal` or `TrapEpisode` records beyond what the existing system does.

## 9. Knowledge/RAG Integration

Uses `knowledge.retrieval.search_chunks` (Phase 5) to retrieve approved knowledge chunks. Filters ensure only `approval_status="APPROVED"` knowledge is used. The graph distinguishes:
- **KNOWLEDGE**: Approved concepts, methodology, explanations.
- **MARKET FACT**: Current `market_state`.
- **HISTORICAL OBSERVATION**: Retrieved `HistoricalMarketState` snapshots.
- **TRAP EVIDENCE**: Retrieved `TrapEpisode` instances.
- **AI INTERPRETATION**: Output from the reasoning node.

## 10. AI Gateway Integration

The graph uses the existing `mbie.ai.gateway.AIGateway` (Phase 1) via `get_gateway()`. The gateway:
- Wraps provider adapters (NVIDIA, local, rules).
- Enforces circuit-breaking, timeouts, and structured output validation.
- Logs safely (no prompt content or secrets).
- Returns an `AIResponse` on both success and controlled failure.

The graph does not call providers directly and respects the gateway's circuit breaker.

## 11. Structured Response Contract

The `StructuredResponseContract` (defined in `state.py`) enforces a clear separation:

| Field | Type | Description |
|-------|------|-------------|
| `headline` | str | One-sentence summary of what's happening. |
| `state` | str | Current market state description. |
| `what_changed` | List[str] | Specific changes from temporal context. |
| `why_it_matters` | List[str] | Why this situation is significant. |
| `historical_context` | List[str] | Relevant historical evidence. |
| `trap_context` | List[str] | Relevant trap evidence. |
| `contradictions` | List[str] | Identified contradictions between evidence sources. |
| `risk_context` | List[str] | Risk factors to consider (e.g., data quality, time of day). |
| `confidence` | str | One of `HIGH`, `MEDIUM`, `LOW`, `VERY_LOW`. |
| `setup_status` | str | One of `READY`, `CAUTION`, `NOT_READY`, `INSUFFICIENT_DATA`. |
| `evidence` | List[Dict[str, Any]] | Evidence supporting the analysis (e.g., text analysis, key data points). |
| `limitations` | List[str] | Known limitations or uncertainties (e.g., "AI response was not in expected JSON format"). |

## 12. Validation

The `response_validation` node ensures the structured response adheres to the contract. Validation includes:
- Presence of all required fields.
- Correct data types (strings for textual fields, lists for array fields).
- Enum compliance for `confidence` and `setup_status`.
- No unexpected dangerous execution fields (e.g., no `order_id`, `quantity`, `sl_price`, etc.).

If validation fails, `response_validation_passed` is `False` and the errors are logged. The graph still returns the state, allowing the caller to handle the validation failure.

## 13. Failure/Fallback Behavior

The graph gracefully handles:
- **Missing MarketState**: Sets validation error and skips downstream nodes that depend on it.
- **Stale Data**: Reflected in `data_quality_assessment`; AI instructed to weigh accordingly.
- **Insufficient Data**: Results in `setup_status="INSUFFICIENT_DATA"` and appropriate limitations.
- **Historical Retrieval Failure**: Errors caught, logged, and added to `errors`; historical evidence defaults to empty list.
- **Trap Retrieval Failure**: Similarly, errors caught and logged; trap evidence defaults to empty list.
- **Knowledge Retrieval Failure**: Errors caught and logged; knowledge evidence defaults to empty list.
- **AI Timeout/Ratelimit/Unavailable**: AI Gateway returns a controlled `AIResponse` with `success=False` and appropriate `error_category`.
- **Invalid AI JSON**: Falls back to text-based structured response with low confidence.
- **Graph Node Failure**: Errors caught, logged, and added to `errors`; state continues to next node with default values.

**Error-channel semantics (important):** `OrchestrationState` has two separate channels — `validation_errors` (input gating, produced only by the two `validate_*` input nodes) and `errors` (accumulated non-fatal runtime issues). Because the graph uses last-write-wins per channel (no `Annotated` reducers), each node persists the full list: the two input nodes copy `state.validation_errors`, the other ten nodes copy `state.errors` and return it via `errors=errors` so earlier discoveries are preserved, not clobbered.

**Public API serialization:** `run_langgraph_orchestration()` returns a fully JSON-serializable dict — `market_state` is passed through `MarketState.to_dict()` and `temporal_context` through `TemporalContext.to_dict()` (so `identity.index` is a plain string, e.g. `"NIFTY"`), and the embedded `AIRequest.structured_output` (a `StructuredOutputSpec` dataclass) is converted via `__dict__` before embedding in the result. `graph.invoke()` itself returns a plain dict holding live objects; the wrapper normalizes this for API/JSON consumers.

Final possible states (reflected in `structured_response` and `state`):
- `SUCCESS`: Evidence sufficient, AI response valid, validation passed.
- `DEGRADED`: Evidence limited or AI response suboptimal but usable.
- `INSUFFICIENT_DATA`: Not enough evidence for a grounded analysis.
- `AI_UNAVAILABLE`: AI Gateway unavailable (circuit open, provider down).
- `VALIDATION_FAILED`: Structured response did not pass contract validation.

## 14. Security

- **API Key Redaction**: The AI Gateway redacts secrets in logs (see `mbie.ai.gateway._redact`).
- **Private Knowledge Isolation**: The knowledge retrieval does not yet filter by user, but knowledge is intended to be global and approved. If user-specific knowledge is added in the future, the graph should isolate it via user ID in the request context.
- **Safe Logging**: All nodes log only safe information (no secrets, no prompt content, no user private data).
- **Correlation ID**: The `request_id` flows through the graph and is included in logs and metadata.

## 15. Tenant Isolation

The graph isolates data by `index` (market instrument). If user-specific evidence is required (e.g., private trade journals), the caller should:
- Populate `market_state` with user-specific data (if applicable).
- Ensure that historical, trap, and knowledge evidence are scoped appropriately.
- The graph itself does not store or leak user-specific data across indices.

## 16. Realtime Separation

The graph belongs to the **intelligence path**, not the realtime tick path. It is intended to be triggered by:
- A material-change detector on realtime MarketState.
- A periodic background task (e.g., Celery beat).
- An on-demand user request.

The graph does not subscribe to broker tickers or WebSocket streams.

## 17. Execution Isolation

The graph **cannot**:
- Call broker order submission, cancellation, or modification.
- Modify SL, target, quantity, or leverage.
- Bypass execution guards or risk gates.
- Create trading signals or change strategy thresholds.

This is enforced by:
- No import or execution of broker-related modules in the graph.
- The AI prompt explicitly prohibits execution instructions.
- The structured response contract lacks fields for execution commands.
- The `response_validation` node would reject any unexpected execution fields.

## 18. Dependencies

The graph adds no new runtime dependencies beyond what was already present:
- `langgraph` and `langchain` were already installed (`langgraph 1.2.11` in `.venv`, verified via import).
- `requirements.txt` records `langgraph>=1.2.0`.

### App Wiring and Schema

- `mbie` and `knowledge` are registered in `INSTALLED_APPS` (`trading_assistant/settings.py`).
- `knowledge/` ships its own `0001_initial` (KnowledgeDocument, KnowledgeChunk).
- `mbie/0001_initial` covered `HistoricalMarketState` only. Wiring `mbie` into `INSTALLED_APPS` exposed that `mbie/traps/models.py:TrapEpisode` (FK to `traps.TrapSignal`) had **no migration**, breaking every `django_db` test at setup (missing `mbie_trapepisode` table). **`mbie/migrations/0002_trapepisode.py`** (additive, CreateModel TrapEpisode) was created and applied to the dev DB. This matches the previously documented "mbie_trapepisode table absent" quirk.
- Because `mbie.traps.models` is a subpackage module, Django's app registry never auto-imports it — so a bare `makemigrations` previously proposed a spurious `DeleteModel TrapEpisode`. Fixed by importing `TrapEpisode` at the **bottom of `mbie/model/models`-equivalent `mbie/models.py`** (`from mbie.traps.models import TrapEpisode`) — bottom placement avoids the circular import (`mbie.traps.models` does `from mbie.models import HistoricalMarketState`). After this, `makemigrations --check --dry-run` → "No changes detected".

The dependency direction is:
```
MarketState
     ↓
Temporal Intelligence (Phase 2)
     ↓
Historical Market Memory (Phase 3)
     ↓
Trap Intelligence (Phase 4)
     ↓
Knowledge RAG (Phase 5)
     ↓
Evidence Package
     ↓
LangGraph (Phase 6)
     ↓
AI Gateway (Phase 1)
     ↓
Provider (NVIDIA/local/rules)
```

Execution remains separate and unchanged.

## 19. Tests

### Baseline
- Baseline regression (before Phase 6): `pytest -q` → **1036 passed, 31 failed** (all 31 in the 7 known WIP files: `test_ai_boundary_broker_mock`, `test_ai_shadow_sensitivity`, `test_expiry_calendar`, `test_phase2_schema`, `test_upstox_pcr_migration`, `test_warroom_defect_fixes`, `test_warroom_signal_ai_fixes`). WIP failures were not modified.

### Focused Phase 6 Tests
`tests/test_langgraph_orchestration.py` — dedicated suite, **71 tests, 14 test classes**, covering:
- Input validation + market-state validation.
- Data-quality assessment (fresh/historical/stale/synthetic/missing/no-state → UNKNOWN; the FRESH-substring trap).
- Temporal context building (`≥2` states gate, JSON-safe output), historical evidence, trap evidence (canonical BUY_CE/buy / BUY_PE/bear direction mapping), knowledge RAG evidence.
- Evidence package assembly (provenance, `identity.index` as plain string).
- AI reasoning (hard mock of `get_gateway().generate()` — no real provider/network calls), structured-output spec, JSON vs non-JSON handling, circuit-open/AI-failure fallback.
- Deterministic contradiction detection (structure vs master, structure vs cvd, cvd vs master, trap vs any, agreement = none) and safety (no instruction-like fields ever emitted).
- Response generation + contract validation (enums, types, forbidden execution fields).
- Error-channel accumulation (`errors` preserved across nodes; `validation_errors` only from input nodes).
- Graceful degradation (empty/no DB evidence, invalid states, gateway failure).
- Full-suite stability: 71 passed × 3 consecutive runs.

Suite is **self-contained** (a `graph_sandbox` context manager patches `HistoricalMarketState`, `get_trap_episodes_for_index`, `search_chunks`, `get_gateway`, and `build_temporal_context`) so it runs without a live DB or network.

### Regression
Final state after implementation:
- `pytest mbie/ knowledge/` → **14 passed**.
- `pytest tests/test_langgraph_orchestration.py` → **71 passed**.
- `pytest -q` (full) → **1107 passed, 31 failed, 14 warnings** — the 31 are exactly the pre-existing WIP failures in the 7 baseline files; 1107 = baseline 1036 + the 71 new tests. Zero new failures, zero errors.
- `manage.py check` → no issues. `makemigrations --check --dry-run` → "No changes detected".
- Broker calls: 0. Execution changes: 0. Strategy changes: 0. Signal changes: 0. AI calls: all mocked in tests.

## 20. Performance

The non-AI graph portion (validation, evidence retrieval, assembly) is lightweight:
- Retrieval uses Django ORM with efficient indexing (unique_together on index+timestamp).
- Evidence retrieval limits results (e.g., latest 10 states, 50 trap episodes).
- Assembly is O(n) in evidence size.

The AI Gateway call is the dominant latency factor, but it is subject to the gateway's timeout and circuit breaker.

The graph is suitable for invocation from a background task (e.g., every 5-15 minutes) and does not block broker execution.

## 21. Limitations

- The `retrieve_knowledge_evidence` uses a generic query; future work should extract relevant concepts from the market state for more precise retrieval.
- The graph does not yet implement a global timeout; individual node timeouts rely on the AI Gateway and Django ORM defaults.
- Tenant isolation for user-specific evidence is not yet implemented but can be added by scoping retrievals by user ID in the request context.
- The consumer is exported but not yet wired to an HTTP endpoint or a Celery trigger (Phase 8).

## 22. Future Integration Points

- **Realtime Trigger**: A material-change detector (e.g., based on temporal context state deltas) could trigger the graph via Celery or an API endpoint.
- **API Endpoint**: A Django REST Framework endpoint could expose `run_langgraph_orchestration` for on-demand analysis.
- **Feedback Loop**: The structured response could be stored as a `KnowledgeDocument` for future RAG retrieval (after approval).
- **Enhanced Evidence**: Additional evidence types (e.g., volume profile, order book depth) could be added to the evidence package.
- **Provider-Specific Structured Output**: If the AI provider supports JSON schema, the `StructuredOutputSpec` could be used to enforce the response contract at the gateway level.

## 23. Conclusion

Phase 6 successfully implements a **controlled LangGraph orchestration layer** that:
- Combines deterministic evidence from Phases 1-5.
- Uses the AI Gateway for grounded reasoning.
- Produces a validated, humanized analysis that clearly separates FACT, EVIDENCE, INTERPRETATION, and UNKNOWN.
- Maintains strict separation from broker execution and trading strategy.
- Introduces no new failing tests: full regression is 1107 passed / 31 failed, all 31 being pre-existing WIP failures from before Phase 6.
- Adheres to all critical safety principles and non-negotiable repository rules.

The graph is ready for integration into the intelligence path and can be invoked from background tasks or on-demand requests.

**FILES ADDED:**
- `mbie/langgraph_orchestration/graph.py`
- `mbie/langgraph_orchestration/consumer.py`
- `mbie/langgraph_orchestration/__init__.py` (exports)
- `mbie/langgraph_orchestration/state.py`
- `mbie/migrations/0002_trapepisode.py`
- `tests/test_langgraph_orchestration.py`

**FILES MODIFIED:**
- `trading_assistant/settings.py` — `INSTALLED_APPS` += `mbie`, `knowledge`
- `mbie/models.py` — bottom import of `TrapEpisode` for app-registry registration
- `mbie/langgraph_orchestration/graph.py` — deterministic data-quality + contradiction checks, error-channel accumulation, JSON-safe `run_langgraph_orchestration`
- `requirements.txt` — recorded `langgraph>=1.2.0`

**DEPENDENCIES ADDED:** `langgraph>=1.2.0` recorded (already installed, `1.2.11` in `.venv`). No new third-party packages.

**REGRESSION:**
- `manage.py check`: Pass
- `makemigrations --check --dry-run`: No changes detected
- `pytest mbie/ knowledge/`: 14 passed
- `pytest tests/test_langgraph_orchestration.py`: 71 passed (stable ×3)
- `pytest -q` (full): 1107 passed, 31 failed (all 31 pre-existing in the 7 baseline WIP files), 14 warnings
- Broker calls: 0
- Execution changes: 0
- Strategy changes: 0
- Signal changes: 0

**FINAL STATUS:** PHASE 6 = SAFE_TO_PROCEED