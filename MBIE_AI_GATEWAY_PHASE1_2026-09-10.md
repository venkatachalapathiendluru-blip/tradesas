# MBIE AI Gateway Phase 1 — Foundation Report — 2026-09-10

**Task 10 — AI Gateway Foundation**
**Verdict: SAFE_TO_PROCEED** — AI Gateway implemented; zero real API calls; zero trading impact

---

## §1 What Was Built

A provider-independent AI generation boundary in `mbie/ai/`:

```
Application
    ↓  AIRequest / AIResponse
AIGateway  (circuit breaker, timeout, logging, secret redaction)
    ↓  ProviderAdapter protocol
Provider Adapter  (NVIDIAProvider / RuleBasedProvider / LocalProvider stub)
    ↓  HTTP / env
NVIDIA NIM / Future Provider
```

The application **never** directly calls NVIDIA APIs, provider SDKs, or raw HTTP.
All calls flow through `AIGateway.generate()` which enforces:
- Bounded execution time
- Circuit breaker (conservative)
- Structured failure categorisation
- Safe logging (no secrets)
- Correlation ID propagation

---

## §2 Architecture

### Package layout
```
mbie/ai/
├── __init__.py      — public re-exports
├── contracts.py     — AIRequest, AIResponse, FailureCategory, HealthStatus, StructuredOutputSpec
├── gateway.py       — AIGateway, CircuitBreaker, GatewayError, classify_error, get_gateway factory
└── providers.py     — NVIDIAProvider, RuleBasedProvider, LocalProvider (stub)
```

### Key design decisions
1. **No new dependencies** — uses `requests` (already in requirements.txt) for NVIDIA HTTP calls; all other code is stdlib.
2. **Provider-agnostic contracts** — `AIRequest`/`AIResponse` are flat dataclasses, not SDK objects.
3. **Gateway never stores API keys** — keys live in provider adapters (read from env at construction time).
4. **Factory falls back to rules** — when the requested provider is unavailable (missing key, import error), the gateway falls back to `RuleBasedProvider` and logs a warning. The application continues normally.
5. **Circuit breaker is conservative** — opens after 5 consecutive failures (configurable), resets after 300s cooldown. Does not aggressively retry.
6. **No realtime tick connection** — Phase 1 creates only the reusable infrastructure. Not wired to Celery, WebSocket, Redis, or React.

---

## §3 Gateway Interface

### `AIGateway.generate(request: AIRequest) → AIResponse`
- On success: returns `AIResponse(success=True, text=..., ...)`
- On controlled failure: returns `AIResponse(success=False, error_category=...)`
- Raises `GatewayError` only when the gateway itself is misconfigured (circuit open)

### `AIGateway.health() → HealthStatus`
- Lightweight probe — does NOT call the provider
- Reports: `available`, `circuit_open`, `provider`, `model`

### `get_gateway(provider_name=None, default_timeout=30.0) → AIGateway`
- Factory: reads `AI_GATEWAY_PROVIDER` env var if `provider_name` is None
- Falls back to `RuleBasedProvider` on any provider init failure

---

## §4 Request Contract (`AIRequest`)

| Field | Type | Default | Semantics |
|---|---|---|---|
| `model` | `str \| None` | `None` | Model override (provider default if None) |
| `system_instruction` | `str` | `""` | System prompt |
| `user_input` | `str` | `""` | User/context prompt |
| `temperature` | `float \| None` | `None` | Provider temperature (provider default if None) |
| `max_tokens` | `int \| None` | `None` | Max output tokens (provider default if None) |
| `timeout` | `float \| None` | `None` | Per-request timeout (gateway default if None) |
| `request_id` | `str` | auto (uuid hex[:12]) | Correlation ID |
| `structured_output` | `StructuredOutputSpec \| None` | `None` | Structured output hints (Phase 1 stub) |

---

## §5 Response Contract (`AIResponse`)

| Field | Type | Semantics |
|---|---|---|
| `text` | `str` | Generated text ("" on failure) |
| `provider` | `str` | Provider name ("nvidia", "rules", "local") |
| `model` | `str` | Exact model used |
| `request_id` | `str` | Correlation ID (mirrored from request) |
| `latency_ms` | `float` | Request latency in milliseconds |
| `success` | `bool` | True on success, False on controlled failure |
| `structured_output_valid` | `bool \| None` | JSON validation status (Phase 1: None) |
| `error_category` | `FailureCategory \| None` | Classification on failure |
| `error_detail` | `str` | Human-readable detail (no secrets) |

---

## §6 Failure Categories

```python
class FailureCategory(str, Enum):
    TIMEOUT = "timeout"
    AUTH = "auth"
    RATE_LIMIT = "rate_limit"
    PROVIDER_UNAVAILABLE = "provider_unavailable"
    INVALID_RESPONSE = "invalid_response"
    STRUCTURED_OUTPUT = "structured_output"
    CONFIG_ERROR = "config_error"
    UNKNOWN = "unknown"
```

`classify_error(exc)` maps raw exceptions → `(FailureCategory, safe_detail)`.
- `TimeoutError` → TIMEOUT
- `401` / `unauthorized` → AUTH
- `429` / `rate limit` → RATE_LIMIT
- `502` / `503` / `connection` → PROVIDER_UNAVAILABLE
- `json` / `parse` / `decode` / `expecting` → INVALID_RESPONSE
- Everything else → UNKNOWN

---

## §7 NVIDIA Provider

### Configuration (all via environment variables — never hardcoded)
| Variable | Default | Description |
|---|---|---|
| `AI_NVIDIA_API_KEY` | `""` (disabled) | NVIDIA NIM API key |
| `AI_NVIDIA_ENDPOINT` | `https://integrate.api.nvidia.com/v1/chat/completions` | OpenAI-compatible endpoint |
| `AI_NVIDIA_MODEL` | `meta/llama-3.1-8b-instruct` | Model name (configurable) |
| `AI_NVIDIA_TIMEOUT` | `30` | Per-request timeout (seconds) |

### API contract
Uses the NVIDIA NIM OpenAI-compatible chat/completions format:
```json
POST {endpoint}
Authorization: Bearer {api_key}
{
  "model": "meta/llama-3.1-8b-instruct",
  "messages": [
    {"role": "system", "content": "..."},
    {"role": "user", "content": "..."}
  ],
  "temperature": 0.7,
  "max_tokens": 512
}
```

Response parsing: `choices[0].message.content` (standard OpenAI format).

### Security
- API key read from `AI_NVIDIA_API_KEY` env var at construction time
- API key never logged (only `"nvidia"` provider name logged)
- API key never appears in `AIResponse` or exceptions
- Authorization header is redacted by `_redact()` before any log output

---

## §8 Local/Fallback Provider

### `RuleBasedProvider`
- Zero-dependency, always available
- Keyword-based analysis (bullish/bearish detection)
- Used as automatic fallback when AI is disabled or misconfigured

### `LocalProvider` (stub)
- Creates adapter boundary for future Ollama integration
- `health().available = False` by design
- `generate()` raises `NotImplementedError` — gateway catches and returns fallback
- Does NOT install Ollama or any large runtime

---

## §9 Structured Output

`StructuredOutputSpec` is a frozen dataclass:
```python
@dataclass(frozen=True)
class StructuredOutputSpec:
    response_format: str = "text"  # "text" | "json_object" | "json_schema"
    json_schema: dict[str, Any] | None = None
    strict: bool = False
```

Phase 1 scope: the spec is carried on `AIRequest.structured_output`. Validation is not yet implemented (Phase 1 stub). Future phases will add JSON schema validation for trading-specific AI schemas.

---

## §10 Circuit Breaker

```python
@dataclass
class CircuitBreaker:
    threshold: int = 5           # consecutive failures to open
    reset_seconds: float = 300.0 # cooldown before probe
```

**Behaviour:**
1. Open → after `threshold` consecutive failures
2. During open → `generate()` raises `GatewayError(PROVIDER_UNAVAILABLE)`
3. Probe → after `reset_seconds` cooldown, one request is allowed
4. Success → circuit closes, failure count resets
5. Manual → `reset()` for admin use

**Configuration:**
| Variable | Default |
|---|---|
| `AI_CB_THRESHOLD` | `5` |
| `AI_CB_RESET_SECONDS` | `300` |

---

## §11 Observability / Logging

### Safe to log (always included)
- Provider name (`"nvidia"`, `"rules"`, `"local"`)
- Model name
- Request ID
- Success/failure
- Latency in ms
- Error category (`FailureCategory.value`)

### NEVER logged
- API keys
- Authorization headers
- Full prompt content
- Provider raw exceptions (only category + safe detail)

### Log format (matches project convention)
```
INFO  mbie.ai:gateway.py AIGateway response — provider=nvidia model=meta/llama-3.1-8b-instruct success=True request_id=abc123 latency=450ms
WARNING mbie.ai:gateway.py AIGateway.generate() failed — provider=nvidia category=timeout request_id=def456 latency=30000ms
```

---

## §12 Security

| Check | Status |
|---|---|
| API key never in logs | ✅ Only provider name logged |
| API key never in exceptions | ✅ classify_error returns safe detail strings |
| Configuration doesn't leak secrets | ✅ Keys read from env only |
| Provider errors are sanitized | ✅ classify_error strips provider-specific detail |
| Request IDs are safe | ✅ UUID hex[:12] or caller-provided string |
| No user private data persisted | ✅ Gateway is stateless (no DB, no cache) |

---

## §13 Configuration Summary

| Variable | Default | Used By |
|---|---|---|
| `AI_GATEWAY_PROVIDER` | `"nvidia"` | get_gateway factory |
| `AI_NVIDIA_API_KEY` | `""` | NVIDIAProvider |
| `AI_NVIDIA_ENDPOINT` | `https://integrate.api.nvidia.com/v1/chat/completions` | NVIDIAProvider |
| `AI_NVIDIA_MODEL` | `meta/llama-3.1-8b-instruct` | NVIDIAProvider |
| `AI_NVIDIA_TIMEOUT` | `30` | NVIDIAProvider |
| `AI_CB_THRESHOLD` | `5` | CircuitBreaker |
| `AI_CB_RESET_SECONDS` | `300` | CircuitBreaker |
| `AI_LOCAL_ENDPOINT` | `http://localhost:11434/v1/chat/completions` | LocalProvider (future) |
| `AI_LOCAL_MODEL` | `llama3.1` | LocalProvider (future) |

When all AI env vars are absent/empty, the gateway falls back to `RuleBasedProvider` and the application continues normally.

---

## §14 Dependencies

| Dependency | Added? | Source |
|---|---|---|
| `requests` | No (already in requirements.txt) | NVIDIA HTTP calls |
| `anthropic` | No (already in requirements.txt) | Existing AI providers |
| `openai` | No (not installed) | Not needed for Phase 1 |
| `langchain` | No | Not installed |
| `langgraph` | No | Not installed |
| `chromadb` | No | Not installed |
| `ollama` | No | Not installed |

Phase 1 is lightweight — zero new dependencies.

---

## §15 Tests (51 new tests)

| Test Group | Count | What it proves |
|---|---|---|
| Successful call | 3 | Rules + mocked provider produce correct AIResponse |
| Timeout | 2 | TimeoutError → FailureCategory.TIMEOUT |
| Rate limit | 2 | 429 → FailureCategory.RATE_LIMIT, safe detail |
| Provider unavailable | 1 | ConnectionError → PROVIDER_UNAVAILABLE |
| Auth failure | 2 | 401 → AUTH, no key in error detail |
| Malformed response | 1 | ValueError → INVALID_RESPONSE |
| Structured output | 3 | Spec carried, frozen, rules ignores it |
| Circuit breaker | 6 | Open/close/reset/cooldown/gateway-reject/probe-after-cooldown |
| Disabled AI | 2 | Falls back to rules without key |
| Missing API key | 2 | NVIDIAProvider unavailable, factory fallback |
| Provider selection | 5 | Explicit/unknown/nvidia/local/env-var selection |
| Request ID propagation | 3 | Explicit/auto-generated/failure propagation |
| Latency capture | 3 | Success/failure/ms range |
| Secret redaction | 4 | Bearer/OpenAI key/gateway response/request ID |
| No execution dependency | 3 | No autotrade/execution/marketstate imports, no provider call on health() |
| classify_error edge cases | 6 | Timeout/auth/rate-limit/availability/parse/unknown |
| Contract shape | 3 | Request defaults, response fields, health status |

**Zero real NVIDIA API calls during tests.** All network calls mocked.

---

## §16 Regression

| Metric | Before Task 10 | After Task 10 | Delta |
|---|---|---|---|
| Total tests | 1010 | 1061 | +51 (AI gateway tests) |
| Failures | 6 | 6 | 0 (same pre-existing date-pinned) |
| `manage.py check` | OK | OK | No change |

Pre-existing failures (unchanged, NOT our fault):
- 2× `tests/test_execution_guard.py::TestPreTradeGate` — hardcoded 2026-09-08
- 4× `tests/test_phase2_schema.py` — date-sensitive

---

## §17 Files Added

| File | Lines | Description |
|---|---|---|
| `mbie/ai/__init__.py` | ~30 | Package marker + public re-exports |
| `mbie/ai/contracts.py` | ~80 | AIRequest, AIResponse, FailureCategory, HealthStatus, StructuredOutputSpec |
| `mbie/ai/gateway.py` | ~210 | AIGateway, CircuitBreaker, GatewayError, classify_error, get_gateway |
| `mbie/ai/providers.py` | ~180 | NVIDIAProvider, RuleBasedProvider, LocalProvider stub |
| `tests/test_ai_gateway.py` | ~500 | 51 tests covering all 15 required groups |
| `MBIE_AI_GATEWAY_PHASE1_2026-09-10.md` | — | This report |

---

## §18 Future Extension Points

1. **Add a new provider**: Implement `ProviderAdapter` protocol (`.name`, `.generate()`, `.health()`), register in `_build_adapter()`.
2. **Add structured output validation**: Implement JSON schema validation in `AIGateway.generate()` using `StructuredOutputSpec.json_schema`.
3. **Wire to Celery**: Call `gateway.generate()` from a Celery task for async AI processing.
4. **Wire to WebSocket**: Return `AIResponse.text` via Channels consumer for real-time AI insights.
5. **Add Ollama/local provider**: Install Ollama, implement `LocalProvider.generate()`.
6. **Add retry with backoff**: Extend `AIGateway` with configurable retry for transient failures (currently only circuit breaker).

---

## §19 Limitations

| # | Finding | Impact | Mitigation |
|---|---|---|---|
| 1 | `LocalProvider` is a stub | Cannot use local models yet | Documented; boundary created for future implementation |
| 2 | Structured output validation not implemented | JSON schema not enforced | Phase 2 scope; spec is carried for forward compatibility |
| 3 | No retry with backoff (only circuit breaker) | Transient errors may fail on first attempt | Conservative by design; callers can retry at application level |
| 4 | NVIDIA adapter uses `requests.post` (blocking) | Blocks calling thread during HTTP | Phase 1 acceptable; Phase 2+ can use async/await |

---

## §20 Explicit Non-Goals (Phase 1)

- ❌ AI is NOT connected to trading execution
- ❌ AI is NOT connected to every realtime tick
- ❌ RAG is NOT implemented
- ❌ LangGraph is NOT implemented
- ❌ Historical similarity is NOT implemented
- ❌ Embeddings are NOT implemented
- ❌ Vector databases are NOT installed
- ❌ Ollama / local LLM runtime is NOT installed
- ❌ No new Python dependencies were added
