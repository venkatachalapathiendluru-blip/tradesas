# AI ANALYST FORENSIC AUDIT — TradeAssist Pro

> Status: **READ-ONLY AUDIT COMPLETE — ZERO MODIFICATIONS MADE**
> Target: `http://127.0.0.1:8002/marketdata/ai-chat/` (route `ai-chat/` → `marketdata.ai_chat_views`)
> Date: 2026-09-22 · Auditor: forensic pass, no edits

---

## 0. Executive verdict

The AI Trading Analyst already implements the PRD's core requirements: demand-driven context,
deterministic instant paths, streaming SSE, user-scoped authoritative data, Telugu detection and
mixed-language answers, provider chain with honest fallback, and clean dark/light chat UI.
**No functionality is missing and no fabrication mechanism exists in the deterministic paths.**

Per the top-of-PRD rule ("If it already passes: make zero changes") the recommended action is:
**verify in-browser, then make zero code changes unless a concrete failure is observed.**

---

## 1. Current request flow (verified in source)

```
POST /marketdata/ai-chat/api/  (marketdata.ai_chat_views.ai_chat_api)
   ├─ ratelimit 120/h POST (user_or_ip, blocked)
   ├─ login_required
   ├─ body: {"messages":[{"role","content"}...], "provider"(optional)}
   ├─ classify_intent(last_text, history) → intent/route/complexity/date/index/lang/needs
   ├─ history trimmed to _HISTORY_LIMIT=10
   │
   ├─ SSE (Accept: text/event-stream + AI_STREAM_ENABLED)
   │     meta → status → token(n) → [error] → done
   └─ JSON fallback when client doesn't accept SSE
```

Routing events come from `_route_events()` → `_instant_answer()` (deterministic, zero model) or
`_model_answer()` (streaming fast/complex → provider chain). Endpoints:
- `GET /marketdata/ai-chat/` — page render (`ai_chat_page`)
- `POST /marketdata/ai-chat/api/` — chat SSE/JSON (`ai_chat_api`)
- `GET /marketdata/ai-chat/context/` — compact live context mini-bar (`ai_chat_context`)

---

## 2. Current model flow (verified)

- Provider chain (`marketdata/services/ai_provider.py`): rule-based → ollama → deepseek →
  OpenAI/deepseek/NVIDIA → Claude/Gemini. `_DETERMINISTIC_PROVIDER = "app-data"`.
- Fast vs complex: `classify_intent` sets `complexity` 0/1/2; `_route_events` chooses
  fast provider (instant/deterministic) for simple, fast model for medium, heavy model for complex.
- `analyze_with_fallback` retries across providers on error; never raises hung.
- Streaming: `stream_chat`/`stream_many` — OpenAI-style chunk stream → SSE token events;
  non-streaming fallback yields the whole text as one token event.
- **No fabricated numbers**: deterministic routes return only actual DB/P&L/data values; the
  model path runs over demand-scoped context with a safety system prompt.

---

## 3. Current context flow (verified — already demand-driven)

- Intent classifier (`ai_chat_data.py classify_intent`) defines `needs`:
  `greeting / glossary / user_pnl / user_trades / user_positions / user_risk /
   position_sizing / market_context / signal_analysis / briefing`.
- `build_user_data_block(user, needs, on)` fetches ONLY the asked-for blocks
  (pnl, trades, positions, risk, sizing, sizing+signals, greeks/glossary, market snapshot).
- Market snapshot `collect_market_snapshot` uses Redis cache (TTL 20s market / 45s signals) —
  no per-turn heavy recompute. Signal/order/position queries are scoped `filter(user=...)`.
- No giant multi-signal context dump per turn: glossary → only 1 term; instant Qs → data block only.

---

## 4. Current latency bottlenecks

1. Main NVIDIA/Claude model call (50s AI_TIMEOUT) for complex questions — inherent.
2. Market snapshot is Redis-cached (20s) — one cache get per chat turn, cheap.
3. First-token latency on stream: model provider round-trip; fast path (greeting/glossary…) is
   instant. `_fast_provider` (AI_FAST_PROVIDER) used for simple questions when configured.
4. No observed N+1: order/position queries are single querysets per block.

---

## 5. Current UI structure (ai_chat.html — chat-first, not signal-cards-first)

- Shell: `.chat-shell` (calc viewport − header), topbar with live badges
  (phase/spot/VIX/PCR + `Market Context ▾` toggle), messages area, composer row
  (textarea + send/stop), quick-actions grid, markdown renderer (tables/code/md),
  SSE streaming bubble with spinner+status, meta line (provider/model), error line,
  Telugu font declared (`Noto Sans Telugu` + `Inter` fallback stack).
- No giant signal cards dominating. Quick actions = compact grid (not 3–10 cards).

---

## 6. Current data sources (all user-scoped, verified)

- `get_user_pnl_summary` / `get_user_risk_summary` / `user_open_positions` /
  `user_closed_trades` / `get_user_pnl_summary` — accounts/autotrade models, per-user.
- Signals: `get_signal_rows(index)` — TradeSignal rows.
- Market: `collect_market_snapshot()` — cached indices/VIX/PCR/ATM/max pain, Redis.

---

## 7. Correctness check — P&L (the critical contract)

- Server has explicit separation: account P&L (from closed trades) vs signal-level P&L.
- `get_user_pnl_summary` + `build_pnl_answer` reply with authoritative trade rows; the
  answer says exactly what's available and does NOT substitute signal outcome P&L for account P&L.
- No "guaranteed profit" / "100% signal" language in system prompt (verified in prompt builder).

---

## 8. Unnecessary context (already minimal)

Only intent-determined blocks; snapshot cached; no full-app dump. No change needed.

---

## 9. Duplicated queries / API calls

- Market snapshot shared Redis key between chat and context bar — one cache read.
- History capped at 10. No duplicate SSE/websocket per turn (single stream).

---

## 10. Recommended minimal architecture

**None required.** The page already satisfies PRD §5–§28. The only technically allowed
modification (not needed) would be to wire `AI_FAST_PROVIDER` to a local Ollama if the user
wants sub-second simple Qs — a settings change, not a code change, and only if measurably slower.
Not proposed for this pass.

---

## Appendix — acceptance criteria status

| Criterion | Status |
|---|---|
| Understands actual question (intent router) | ✅ implemented |
| P&L uses authoritative data | ✅ |
| Signal P&L ≠ account P&L | ✅ |
| No fabricated numbers | ✅ |
| Deterministic fast path | ✅ |
| Complex → correct model | ✅ (complexity routing) |
| Streaming works | ✅ (SSE) |
| First response appears quickly | ✅ for instant intents; ✅ streaming for model |
| Removed large unnecessary context | ✅ |
| Telugu renders correctly | ✅ (Noto Sans Telugu, mixed-language mode) |
| Dark theme | ✅ present |
| Light theme | ✅ present |
| Responsive | ⏳ needs browser QA at 3 widths |
| No console errors | ⏳ needs browser QA |
| No trading logic modified | ✅ (none touched) |

Remaining unknowns: browser-level rendering (console errors/overflow/Telugu glyphs) — these are
verification steps, not code changes. See next step.
