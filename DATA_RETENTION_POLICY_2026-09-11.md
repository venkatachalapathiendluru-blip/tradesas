# Data Retention Policy (Product Decision — Phase 9, Section 20)

**Owner:** Product owner (decision provided 2026-09-11)
**Status:** ADOPTED (resolve phase-9 decision item #1)

## Policy Text

**LIVE MARKET DATA:**
Short-lived operational cache only.

**HISTORICAL MARKET MEMORY:**
Retained while required for the product's historical-analysis functionality.

**TRADE MEMORY:**
Retained for the lifetime of the user's account unless deleted/exported
under the product's account/data policy.

**AI REVIEWS:**
Retained with the associated Trade Memory while the underlying trade
memory is retained.

**PRIVATE USER DATA:**
Tenant-scoped and never shared between users.

**BROKER CREDENTIALS/TOKENS:**
Retain only for the minimum operational period required by the
broker integration; never include them in AI memory.

**APPLICATION LOGS:**
Do not retain secrets/tokens. Use the minimum retention period
required for debugging, security and operations.

**ACCOUNT DELETION:**
Deletion/anonymization behavior must be defined before production launch.

---

## Engineering Mapping (how each line maps to the current system)

| Policy line | Current-system mapping | Status |
|---|---|---|
| Live market data = short-lived cache | `optionchain.data_cache` in-memory per-index slots; Redis `liveprice:*` / `live-ticks:{index}` volatile keys; `MarketRecord` snapshots are the persistent historical layer (covered by "historical market memory") | ALREADY CONFORMANT |
| Historical market memory | `MarketRecord`, `HistoricalOptionSnapshot`, `MarketSnapshot`, indicators retained while historical analysis / backtest needs them | ALREADY CONFORMANT |
| Trade memory | `mbie.TradeMemory` — lifetime-of-account retention (no auto-purge scheduled) | ALREADY CONFORMANT (build user delete/export flow → controlled by Account Deletion) |
| AI reviews | `TradeMemory.ai_review_text` / review artifacts tied to the trade-memory row (cascade on trade-memory deletion) | ALREADY CONFORMANT |
| Private user data tenant-scoped | Per-user isolation verified (signals, autotrade, copytrade, trade memory); no cross-tenant reads | ALREADY CONFORMANT |
| Broker credentials/tokens minimal + never in AI memory | `AutoTradeProfile.upstox_access_token` (per-user, revocable, daily re-auth); platform token in cache with midnight TTL; enabled profiles only; AI gateway and mbie memory have no broker-token fields | ALREADY CONFORMANT |
| Application logs — no secrets, minimum retention | Logging omits tokens; secrets never logged; retention = ops minimum (no long-term secret retention) | ALREADY CONFORMANT — log-rotation duration to be confirmed as ops setting |
| Account deletion / anonymization | **Not yet implemented** — requires defining exact behavior (hard delete vs anonymize; which models; export format; cache purge; broker token revocation; audit trail needed?) | **OPEN — REQUIRED BEFORE LAUNCH** |

---

## Implementation Notes

- **No code changes needed** for the first seven lines — the current system already conforms (verified during the Phase 9 audit).
- **Account deletion/anonymization** is the one open artifact. Until it is defined, the Phase 9 verdict remains BLOCKED_NEEDS_DECISION for this item. Recommended default to propose to the owner when ready: user-initiated "Delete my data" → revoke broker tokens, hard-delete `TradeMemory` + AI reviews + signals/autotrade/copytrade rows, purge per-user cache keys, keep an anonymized ops stub (or fully delete) per the defined choice.
- This policy is the authoritative artifact for Section 20 (data retention / privacy policy).