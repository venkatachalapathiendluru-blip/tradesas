# TRADEASSIST PRO — CAI HISTORICAL DATA READINESS & ACQUISITION AUDIT

**Date:** 2026-09-16 · **Mode:** READ-ONLY AUDIT · `REAL_BROKER_CALLS = 0`
**Phase:** Acquisition-readiness check only — **no CAI implementation, no
backfill, no migrations, no schema change, no Git staging/commit.**

Source of truth for this audit's starting point:
`TRADEASSIST_PRO_LATE_SESSION_ACCELERATION_CAI_COMPLETION_AUDIT_2026-09-16.md`
(final status `PLANNED_ONLY`; research `NOT_STARTED`; blocked on
`DATA_UNAVAILABLE` for the required 10–20-session 1-minute option corpus).
This audit focuses only on that data blocker.

---

## 1. Executive Summary

- **The repository does not contain enough genuine historical intraday
  options/futures data for CAI forensic research.**
- It DOES contain the plumbing to *capture it going forward* (live 1-minute
  option tape, already proven working on 2026-09-14/15) and the plumbing to
  *fetch some historical index spot data* (Angel SmartAPI `getCandleData` +
  yfinance, already integrated).
- **Main blocker:** no genuine historical *intraday* option tape in the
  database — only **1 full NIFTY session (expiry 09-15) + 1 full SENSEX session
  (non-expiry 09-15) + partial 09-14**, i.e. **2 sessions**, far below the
  10–20 the research plan requires. No futures price/vol/OI time-series at all.
- **Can the missing data be obtained?** Partially:
  - **Forward acquisition:** ✅ yes — the existing live capture stack
    (`traps.capture_orderflow`, `traps.oi_flow`) accumulates the exact 1-minute
    option tape (LTP bid/ask/spread/volume/OI/IV) needed, for **both NIFTY and
    SENSEX**, every trading day. It needs ~2–4 more weeks of running to reach
    10–20 sessions. `. Provenance `REAL_LIVE` preserved end-to-end.
  - **Historical backfill:** only partial. Daily NIFTY option close+OI is
    backfillable from the existing NSE BHAV downloader (47 dates already
    stored; SENSEX would require a **new** BSE F&O bhavcopy integration).
    Intraday option backfill is **not** possible via any already-integrated
    path; Upstox v2/v3 and Angel SmartAPI are the only plausible external
    routes (see §16 — both carry limits: Upstox ~last 1 month of 1-minute
    candles, OHLC-only, no OI/IV/bid-ask; Angel historical API serves **only
    live F&O contracts, not expired ones**, and options historical is not
    generally available).
- **Final status: `DATA_ACQUISITION_REQUIRED`.** The cheapest, safest, fully
  provenance-safe path is forward live capture; a purchase/backfill decision
  for historical intraday options is a **product decision that is explicitly
  NOT made here**.

## 2. Existing Repository Data (code-level inventory)

What the repository **actually stores** (measured; no inference from code that
"could" fetch):

| Store | Persisted? | Detail |
|---|---|---|
| Live intraday option tape (per-strike, ~1-min) | ✅ 09-14 + 09-15 only | `traps_orderflowbar`, `traps_oisnapshot` |
| Daily option close+OI+∆OI | ✅ 47 dates | `marketdata_historicaloptionsnapshot` (NIFTY + BANKNIFTY only) |
| Index spot bars (2m/5m/30m/1h/1d) | ✅ | `marketdata_marketrecord` |
| 1-minute index bars | ❌ never persisted (live-only TTL 120 s) | `traps/intraday_data.py` |
| Futures price/vol/OI series | ❌ | only `autotrade_futuresposition`(2) / `futuresauditlog`(4) order records |
| Greeks history | ❌ except live-only order-flow delta | Greek delta/gamma never stored |
| Live option chain snapshots | ⚠ stale (`marketdata_optionchain` 34 rows, 2025-12-01; abandoned) | intended 20-min snapshots unused (`marketdata_marketsnapshot` = 0 rows) |
| MBIE canonical state snapshots | ✅ 1,613 rows | `mbie_historicalmarketstate`, 20-min, 6 sessions |
| News feed | ✅ 14,682 rows | ET/LiveMint/NDTV/The Hindu, UTC timestamps |
| Signals / trades (derived) | ✅ | `accounts_tradesignal` (67), `autotrade_autotrade` (79) — derived, NOT raw market data for CAI |

## 3. Existing Database Data (measured counts)

| Table | Rows | Date range | Notes |
|---|---|---|---|
| `marketdata_marketrecord` | 54,719 | 2011-09-02 → 2026-09-15 | intervals 1d/1h/30m/5m/2m |
| `marketdata_historicaloptionsnapshot` | 131,403 | 2026-05-19 → 2026-09-11 | NIFTY 81,690 · BANKNIFTY 49,713 · **SENSEX 0** |
| `traps_orderflowbar` | 36,278 | 2026-09-14 / 2026-09-15 | NIFTY 15,844 (2 dates) · SENSEX 10,540 (1 date) · BANKNIFTY 9,894 |
| `traps_oisnapshot` | 25,820 | 2026-09-14 / 2026-09-15 | per-strike OI/vol/IV/bid/ask snapshots |
| `mbie_historicalmarketstate` | 1,613 | 2026-09-10 → 2026-09-15 | 20-min state JSON |
| `marketdata_vixindicator` | 3 | 2025-11-28 / 06-06 / 07-28 | minuscule |
| `marketdata_impliedvolatilitydata` | 1 | 2025-11-28 | minuscule |
| `marketdata_openinterestdata` | 3 | 2025-11-28 era | minuscule |
| `marketdata_marketsnapshot` | 0 | — | model unused |
| `marketdata_volatilityevent` | 0 | — | empty |
| `marketdata_marketnews` | 14,682 | 2025-09-25 → 2026-09-15 | genuine UTC timestamps |
| `marketdata_markettrap` | 379 | daily trap flags | not CAI events |
| `accounts_tradesignal` | 67 | 2026-09-09 → 09-15, NIFTY 24 / SENSEX 22 / BANKNIFTY 21 | derived signals |
| `autotrade_autotrade` | 79 | — | derived trades |
| `backtestrun` / `backtesttrade` | 9 / 626 | — | yfinance+BS backtest OUTPUT (synthetic) |
| `marketdata_marketstructure` | 1 | 2025-11-28 | stale |
| `marketdata_sniperlevel` | 115 | 2026-05-07 → 09-15 (63 dates) | derived |
| `traps_smartmoneylevel` | 128 | daily | derived |
| `traps_oisnapshot`-linked sources | — | — | see above |

## 4. NIFTY Data Availability

| Resolution | Stored | Range / Sessions | Volume | Genuine |
|---|---|---|---|---|
| 1d | ✅ 3,467 | 2011-09-02 → 2026-09-15 | ✅ present | ✅ yfinance |
| 1h | ✅ 5,037 | 2023-09-29 → (722 sessions) | ❌ NULL | ✅ |
| 30m | ✅ 636 | 2026-06-23 → (53) | ❌ NULL | ✅ |
| 5m | ✅ 3,828 | 2026-06-23 → (52) | ❌ NULL | ✅ |
| 2m | ✅ 5,269 | 2026-07-27 → (29) | ❌ NULL | ✅ |
| 1m | ❌ not persisted | — | — | ✅ if live |
| Option tape (1-min) | ⚠ 15,844 | 09-14 partial + **09-15 full (expiry)** | ✅ per-strike vol | ✅ Upstox WS |
| Daily option close+OI | ✅ 81,690 | 47 dates (2026-05-19 → 09-11) | ❌ (BHAV row lacks volume in stored model) | ✅ NSE BHAV |
| Futures series | ❌ | — | ❌ | — |

## 5. SENSEX Data Availability

| Resolution | Stored | Range / Sessions | Volume | Genuine |
|---|---|---|---|---|
| 1d | ✅ 3,470 | 2011-09-02 → 2026-09-11 | ✅ present | ✅ yfinance |
| 1h | ✅ 5,037 | 2023-09-29 → (721) | ❌ NULL | ✅ |
| 30m | ✅ 636 | 2026-06-23 → (53) | ❌ NULL | ✅ |
| 5m | ✅ 3,825 | 2026-06-23 → (51) | ❌ NULL | ✅ |
| 2m | ✅ 5,264 | 2026-07-27 → (28) | ❌ NULL | ✅ |
| 1m | ❌ not persisted | — | — | ✅ if live |
| Option tape (1-min) | ⚠ 10,540 | 09-14 partial (735 OIS rows) + **09-15 full (non-expiry)** | ✅ per-strike vol | ✅ Upstox WS |
| Daily option close+OI | ❌ **0 rows** | — (SENSEX trades on BSE; NSE F&O bhavcopy doesn't include it) | — | — |
| Futures series | ❌ | — | — | — |

## 6. Options Availability

Genuine historical **intraday** option data acquired/verified:

| Field | NIFTY | SENSEX | Class (see §4 taxonomy) |
|---|---|---|---|
| timestamp | 09-14 (partial) / 09-15 (full) | 09-14 (partial) / 09-15 (full) | AVAILABLE_WITH_LIMITATIONS (1–2 sessions, UTC-aware) |
| expiry | ✅ present indirectly (strike/chain day; no expiry col in OFB) | same | AVAILABLE_WITH_LIMITATIONS |
| strike | ✅ | ✅ | AVAILABLE |
| CE/PE | ✅ `side` | ✅ | AVAILABLE |
| LTP | ✅ OFB.ltp (66–100% rows) | ✅ OFB.ltp (99%) | AVAILABLE_WITH_LIMITATIONS (2 sessions) |
| bid | ✅ ~66% rows | ✅ ~99% | AVAILABLE_WITH_LIMITATIONS |
| ask | ✅ ~66% | ✅ ~99% | AVAILABLE_WITH_LIMITATIONS |
| volume | ✅ 100% | ✅ 100% | AVAILABLE (2 sessions) |
| OI | ✅ 100% | ✅ 100% | AVAILABLE (2 sessions) + daily BHAV NIFTY 47 |
| OI change | ⚠ derivable per-minute (OISnapshot) / daily (HOS chg_in_oi) | ⚠ derivable | AVAILABLE_WITH_LIMITATIONS |
| IV | ⚠ OFB 60%, OISnapshot 71% rows | ⚠ 78–89% | AVAILABLE_WITH_LIMITATIONS (live-chain IV, not historical) |
| delta (Greek) | ❌ **NOT RECORDED historically** | ❌ | NOT_AVAILABLE |
| gamma | ❌ **NOT RECORDED anywhere** | ❌ | NOT_AVAILABLE |

> ⚠ **Critical correction to prior counting:** `OrderFlowBar.delta` is the
> **order-flow** signed volume delta (`volume_delta × aggression` computed in
> `traps/cvd_engine.py:136-154`), **NOT the option Greek delta**. It must not
> be counted as Greek data. Historical Greek delta/gamma were never recorded
> and must be reported as NOT_AVAILABLE — no Black-Scholes reconstruction is
> performed.

## 7. Futures Availability

- NIFTY futures price/volume/OI historical time-series: **NOT_AVAILABLE** (only
  `autotrade_futuresposition` = user position records).
- SENSEX futures price/volume/OI: **NOT_AVAILABLE**.
- No futures data feed, downloader, or historical import exists in the repo.

## 8. OI Availability

- Daily: NIFTY + BANKNIFTY ✅ (47 dates, NSE BHAV, genuine). SENSEX ❌.
- Intraday per-strike: ✅ genuine for **2 sessions** (`traps_oisnapshot` call/put
  OI ~85–88% rows non-zero; `OrderFlowBar.oi` 100% non-zero).
- Long archival intraday OI history: ❌ (only 2 sessions + 3 stale rows in
  `marketdata_openinterestdata`).

## 9. IV Availability

- Historical dependably captured: **no**. Live-chain IV appears in OFB
  (2 sessions) and OISnapshot (2 sessions); `marketdata_impliedvolatilitydata`
  is a single row (2025-11-28). No historical IV series exists.

## 10. Greeks Availability

- Delta: the only stored "delta" is the order-flow scalar (see §6). Greek
  delta: **NOT_AVAILABLE historically**.
- Gamma: **NOT_AVAILABLE** (never stored anywhere).
- If Greeks can ever be part of CAI evidence, they would first have to be
  **recorded forward** (as live IV-based computed values labelled
  `ESTIMATED`, distinct from measured), never retro-fabricated via BS.

## 11. Bid/Ask Availability

- Historical bid/ask/spread: only `traps_orderflowbar` (2 sessions; NIFTY 66%
  rows non-zero, SENSEX 99%) and `traps_oisnapshot` call/put bid-ask (~85%).
- No longer archival depth/bid-ask history. **Liquidity/depth: NOT_AVAILABLE.**

## 12. Volume Availability

- Intraday index bar volume: ❌ NULL (only 1d rows carry volume).
- Option per-strike volume: ✅ genuine (OFB 100%, OISnapshot ~81–86%), 2 sessions.
- Daily option volume: stored BHAV model does **not** persist volume
  (`HistoricalOptionSnapshot` has close_price/open_int/chg_in_oi only).

## 13. Timestamp Integrity

| Check | Result |
|---|---|
| timezone-aware | ✅ `USE_TZ=True`, `TIME_ZONE=Asia/Kolkata`; OFB/OISnapshot/mbie store UTC-aware datetimes |
| exchange-local alignment | ⚠ timestamps are **received times** from Upstox WS; not exchange-tick timestamps |
| MarketRecord resolution | ⚠ stores `date` + `hour` (TimeField) — no full datetime; intraday granularity to the minute; T-10/T-5/T-3/T-1 **spot** reconstruction possible by `date+hour` arithmetic but without exact alignment |
| Options tape T−N reconstruction | ⚠ possible on OFB/OISnapshot (precise UTC datetimes) for the **2 stored sessions only** — alignment itself is fine there |
| Session identifiers | ✅ date + canonical expiry/DTE (`expiry_calendar`, `IndexConfig`, `market_utils`) |
| Across-epoch micro-correlation | ❌ NOT possible — different resolutions, separate receivers, no shared tick sequence |

**Verdict:** timestamp alignment for T−10/T−5/T−3/T−1 reconstruction is
**possible** for the 2 intraday sessions and for aggregated spot windows, but a
proper aligned historical corpus does **not** exist. Do **not** mark
`DATA_ALIGNMENT_BLOCKED` globally — alignment is blocked only by the **absence
of sufficient sessions**, not by timestamp format.

## 14. Provenance Integrity

The project already enforces the full provenance vocabulary
(`REAL_LIVE / FRESH_CACHE / STALE_CACHE / HISTORICAL / THEORETICAL / ESTIMATED /
SYNTHETIC / PLACEHOLDER / UNKNOWN`, see `optionchain/live_ticks.py`,
`autotrade/tasks.py`, `marketdata/buyer_setup.py`, `mbie`).

- Live tape rows (OFB/OISnapshot) are written from live Upstox chain data →
  **`REAL_LIVE`** at capture time.
- Daily BHAV options → **`HISTORICAL`** (NSE EOD).
- `marketdata_marketrecord` intraday/1d spot → **`HISTORICAL`** (yfinance).
- Backtest trades / strategic depths (e.g., `backtest_engine.py` ATM premium,
  `option_reversal` Greeks) → **`THEORETICAL`/`ESTIMATED`** and must **never**
  be used as CAI historical evidence.
- Future acquisition **can** preserve source+provenance:
  - forward tape: add `source=UPSTOX`, `provenance=REAL_LIVE` per row ✅ exists;
  - backfilled BHAV/BSE bhavcopy: `source=NSE/BSE`, `provenance=HISTORICAL` ✅;
  - any hypothetical historical intraday import: `provenance=UNKNOWN` until
    verified against a canonical clock/source.

**Rule reaffirmed:** synthetic/theoretical values are **never** accepted as
historical proof; missing fields remain `NULL / DATA_UNAVAILABLE`.

## 15. Current Session Counts (with required option+microstructure fields)

Measured sessions where the required full 1-minute option tape exists
(OFB + OISnapshot + at least LTP/bid/ask/volume/OI present):

| Bucket | NIFTY | SENSEX |
|---|---|---|
| **Expiry** sessions, full tape | **1** (2026-09-15) | **0** |
| **Non-expiry** sessions, full tape | 0 full + 1 **partial** (09-14, late-session ~11:50–12:25 IST), 0 full + 1 partial (09-14) | **1** (2026-09-15) + 1 partial (09-14) |
| Total full-tape trading days | **1** | **1** |

For contexts where only daily spot OHLC or daily NIFTY BHAV is enough (NOT the
case for CAI's required event study), the session counts are much larger
(spot 1d ≈ 1,000+ sessions each; BHAV options 47 dates NIFTY). Those alone do
**not** satisfy the CAI corpus requirement.

## 16. Data Sufficiency Matrix

Short form (full sheet in `TRADEASSIST_PRO_CAI_DATA_SUFFICIENCY_MATRIX_2026-09-16.md`):

| Dataset | NIFTY | SENSEX | Resolution | Sessions | Genuine? | CAI Ready? |
|---|---|---|---|---|---|---|
| Spot daily OHLCV | ✅ | ✅ | 1d | ~1,000+ | ✅ | ✅ |
| Spot 1h/30m/5m/2m | ✅ | ✅ | bars | 28–722 | ✅ (no intraday volume) | ⚠ |
| Spot 1m | ❌ not persisted | ❌ | — | — | — | ❌ |
| Daily option close+OI+∆OI | ✅ 47 d | ❌ 0 | 1d | 47 | ✅ | ⚠ |
| Intraday option tape | ⚠ 2 dates (1 full) | ⚠ 2 dates (1 full) | ~1-min | **2 total** | ✅ | ❌ |
| Futures price/vol/OI | ❌ | ❌ | — | 0 | — | ❌ |
| IV (intraday) | ⚠ 2 sessions | ⚠ 2 sessions | ~1-min | 2 | ✅ live | ❌ |
| Greeks (Δ/Γ) | ❌ | ❌ | — | 0 | — | ❌ |
| Bid/ask/spread | ⚠ 2 sessions | ⚠ 2 sessions | ~1-min | 2 | ✅ | ❌ |
| Depth/liquidity | ❌ | ❌ | — | 0 | — | ❌ |
| VWAP | ❌ persisted | ❌ | — | — | — | ❌ |
| News timestamps | ✅ | ✅ | — | long | ✅ | ✅ |
| Session/expiry/DTE | ✅ | ✅ | 1d | — | ✅ | ✅ |

**Aggregated:**

```
CURRENTLY_READY   Spot OHLC, NIFTY daily option (47d), news, expiry/DTE, provenance.
PARTIALLY_READY   Intraday option tape (2 sessions; full NIFTY expiry + full SENSEX non-expiry on 09-15).
MISSING           8–18 more full intraday option sessions (NIFTY + SENSEX), SENSEX daily options,
                  futures series, Greek Δ/Γ, depth, intraday index volume, 1m index bars.
```

## 17. Exact Missing Fields

1. Historical intraday option tape for ≥ 10–20 sessions **per index** (currently 1 full per index).
2. SENSEX **daily** option close/OI history (0 rows).
3. Futures price/volume/OI time-series (both indices) — **absent entirely**.
4. Historical intraday option **volume/OI change** beyond 2 sessions.
5. Historical **IV** series (only 2 sessions).
6. Greek **delta** (never recorded). Greek **gamma** (never recorded).
7. Bid/ask/spread archive beyond 2 sessions.
8. Order-book **depth / liquidity** — no columns anywhere.
9. Intraday index **volume** on bars (1h/30m/5m/2m).
10. Persisted **1-minute** index bars.
11. VWAP persistence.

## 18. Existing Provider Capabilities (measured in repo; WEB-VERIFIED labelled)

| Provider | Already integrated | What it ACTUALLY provides here | Historical depth (repo-verified) |
|---|---|---|---|
| Upstox v2/V3 REST + WS | ✅ (primary) | Live spot, live option chain (LTP/OI/vol/IV/bid/ask), WS tape; option chain transient only | Intraday bare OHLC*; no OI/IV/bid-ask history; **no historical import code in repo** |
| Angel One SmartAPI | ✅ (secondary) | `getCandleData` → **index** OHLCV historical (ONE_MINUTE…ONE_DAY, NIFTY NSE 99926000, SENSEX BSE 99919000) via `fetch_angelone_historical_data` (used by night_engine); live option chain fetch | **Index spot only** in this repo (1m–1d). Free. |
| yfinance | ✅ | Index spot OHLCV 2m/5m/30m/1h/1d (intraday volume discarded on persist) | Long daily + recent intraday; **no options/futures/OI/IV** |
| NSE BHAV (`download_nse_bhav`) | ✅ | Daily F&O bhavcopy → close_price, OI, ∆OI per strike (NIFTY + BANKNIFTY) | 47 dates stored; daily only; **no SENSEX** |
| traps live capture (Upstox) | ✅ | 1-min per-strike tape OFB + OISnapshot (LTP/bid/ask/spread/vol/OI/IV) | 2 sessions so far; forward-only |
| MBIE snapshot task | ✅ | 20-min canonical state JSON | 6 sessions |
| News ingest | ✅ | ET/LiveMint/NDTV/The Hindu | 2025-09-25 → now, UTC |

*WEB-VERIFIED (not repo-verified, capability claim only): Upstox v2 Historical
Candle API: `1minute` = last **1 month** to endDate; `30minute` = last 1 year;
`day` = last 1 year; works on instrument keys incl. `NSE_FO|…`/`BSE_FO|…`
(derivatives), OHLC only, **no volume/OI/IV/bid-ask/Greeks** in the response.
Upstox v3 Historical Candle: minutes 1–300 from Jan 2022, ~1-month window for
1–15-minute intervals.

## 19. Potential Future Acquisition Sources

| Source | Data available | Historical depth | N/S | Options | Futures | OI/IV/Δ/Γ/bidask | Credentials | Extra payment apparent? |
|---|---|---|---|---|---|---|---|---|
| Existing live capture (Upstox WS tape) | full per-strike 1-min tape | **forward only** (no backfill) | N+S see | ✅ | ❌ | OI ✅ IV ✅ bid/ask ✅ Δ/Γ ❌ | already configured | no |
| NSE BHAV (existing downloader) | daily option close+OI+∆OI | **backfillable** from its persisted history | N ✅ S ❌ | ✅ (N) | ❌ (BNK only) | OI ✅ others ❌ | n/a | no |
| BSE F&O bhavcopy (**new downloader**) | daily BSE option close+OI | backfillable | SENSEX options | ✅ (new work) | ❌ | OI ✅ | no (new feeder) | no public fee known |
| Angel SmartAPI `getCandleData` | index 1m–1d OHLCV | yes (free) | N/S ✅ | ❌ | ❌ | ❌ | already configured | no; **historical API limited to live F&O contracts, not expired** (WEB-VERIFIED) |
| Upstox v2/v3 historical candles | intraday option OHLC (≈ last 1 month) | ~1 month, OHLC-only | N/S ✅ | ⚠ (token expiry caveat) | ⚠ | ❌ | already configured | no |
| yfinance | index OHLCV only | long | N/S ✅ | ❌ | ❌ | ❌ | n/a | no |

Prices for purchases/paid subscriptions: **not assessed** here — explicitly out
of scope (§16 of the assignment).

## 20. Storage Gaps

Existing tables that **can** represent the required CAI fields without schema
change:

| Required data | Existing storage | Fit |
|---|---|---|
| Intraday option tape (LTP/bid/ask/spread/vol/OI/IV, strike, side, timestamp) | `traps_orderflowbar` (+ `traps_oisnapshot` for per-strike OI/vol/IV/pcr) | ✅ adequate |
| Daily option close/OI/∆OI | `marketdata_historicaloptionsnapshot` | ✅ adequate (NIFTY/BANKNIFTY only; add SENSEX rows once a BSE feed exists) |
| Index spot bars | `marketdata_marketrecord` | ✅ adequate |
| Futures price/vol/OI series | no suitable table (futures tables are order/position only) | **STORAGE_GAP** |
| Greek delta/gamma series | none (no field in any market-data table) | **STORAGE_GAP** |
| Depth/liquidity | none | **STORAGE_GAP** |

**Do not fix the gaps — this audit only reports them.** New tables would
require an explicit new-model approval (outside this read-only phase).

## 21. Access / Cost Limitations

- Forward live capture: no cost, no new credentials, already running.
- Angel `getCandleData` historical: free (WEB-VERIFIED) but **only live F&O
  contracts — expired contracts' tokens are unavailable** (WEB-VERIFIED), so a
  historical intraday-options backfill via Angel is effectively impossible.
- Upstox historical candles: exists (≈ last 1 month for 1-minute; OHLC only, no
  OI/IV/bid-ask/Greeks, no expired-contract guarantee) — usable only for a
  shallow, OHLC-only NIFTY/SENSEX option backfill, **insufficient alone for CAI**.
- NSE/BSE bhavcopy EOD: free, feasible for daily options OI/PCR context.
- No paid subscription assessed; **no purchase/product decision made**.

## 22. Recommended Next Research Prerequisite

1. **Let the existing live tape accumulate.** Keep `capture_orderflow` and
   `oi_flow` running (they already cover NIFTY + SENSEX). Target **≥ 10–20 full
   NIFTY sessions and ≥ 10–20 full SENSEX sessions** (≥ 1 expiry + non-expiry
   mix per index). At ~1 session/day this is ≈ **2–4 weeks forward acquisition**.
   This is the only `REAL_LIVE`-provenance, zero-cost, fully safe path, and it
   matches the research spec's own minimum-window requirement.
2. **Decide (owner) whether the ~1-month OHLC-only intraday backfill via
   Upstox historical candles is worth adding** for the recent window — it is
   NOT sufficient alone (missing OI/IV/bid-ask/Greeks) but could extend the
   corpus's spot-option LTP context. This is a product decision — **not made
   here**.
3. **Decide (owner) whether SENSEX EOD option data via a BSE F&O bhavcopy
   downloader is worth a future phase** (NSE bhavcopy lacks SENSEX).
4. Any new acquisition must tag `source` + `provenance` per row
   (`HISTORICAL` for EOD/backfill, `REAL_LIVE` for tape, `UNKNOWN` until
   verified) and must **never** fill Greeks/IV/OI from Black-Scholes or models.
5. Only after (1) — and only if/when explicitly requested — may Phase C–G CAI
   research begin.

## 23. Explicit Non-Goals

- ❌ No CAI detector, states, thresholds, CE/PE/DTE/SL rules, signal logic,
  execution, AI-authority, React UI, or FastAPI production API changes.
- ❌ No backfill starts, no migrations, no schema changes, no model additions.
- ❌ No Greek/IV/OI/volume reconstruction via Black-Scholes, interpolation,
  assumptions, or synthesis.
- ❌ No purchase, no account creation, no credential entry, no external paid
  commitment.
- ❌ No broker calls (`REAL_BROKER_CALLS = 0`), no execution, no order placement.
- ❌ No Git staging/commit; no destructive Git commands.
- ❌ CAI remains `PLANNED_ONLY`; Phases C–J remain future work.

---

## Final Status

```
DATA_ACQUISITION_REQUIRED
```

- Data is obtainable — primarily **going forward** via the already-integrated
  live 1-minute tape (NIFTY + SENSEX) and, secondarily, via EOD bhavcopy
  (NIFTY already; SENSEX needs a new feeder) — but the repository's current
  genuine historical intraday option corpus (**1 full NIFTY + 1 full SENSEX
  session**) is far below the 10–20 required, and futures/Greeks/depth data
  are wholly absent. CAI research must **not** start on current data. The
  acquisition path is forward capture ≥ 10–20 sessions; any paid/historical
  backfill is a separate owner decision (`BLOCKED_NEEDS_DECISION` for the
  specific acquisition product choice, deliberately not resolved here).