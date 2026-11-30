# TradeAssist Pro — Today’s Signal & Market Forensic Audit

**Session:** 2026-09-17, Asia/Kolkata (IST). **Final status: FOUND_MULTIPLE_DEFECTS.**

Read-only investigation performed after market close, beginning approximately 18:26 IST. Evidence extracted from the local SQLite database, existing logs, current repository source including existing WIP, and read-only Redis metadata. The report is the only repository file created by this audit. No application imports, HTTP page requests, strategy replays, broker requests, migrations, database repairs, record updates, service restarts, staging or commits were performed. **Audit REAL_BROKER_CALLS = 0.** Existing runtime broker activity in the historical logs is evidence, not a request made by this audit.

All displayed timestamps are IST unless expressly marked UTC. SQLite timestamps were interpreted as UTC (`USE_TZ=True`), confirmed by matching signal #3 at 04:00:05.668279 UTC to the 09:30:05.669 log. Date filter: `[2026-09-16 18:30:00, 2026-09-17 18:30:00)` UTC. Milliseconds/microseconds are retained when recorded; a log timestamp is not a broker timestamp.

## 1. Executive Summary

The pipeline cannot be certified healthy. Today has **33 TradeSignals: 1 TREND canonical, 32 supporting, 0 research, 0 unknown**. The canonical BANKNIFTY 56300 CE signal (#3, 09:30:05.668279) recorded LOSS −18.0%. There was **no canonical paper fill**: the paper task logged insufficient virtual balance and zero trades, while the other execution path logged an event blackout. All 25 AutoTrade records created today are paper records and carry supporting source references; this does not prove the absence of every possible broker call made by the running application.

Confirmed findings:

- Canonical outcome accounting missed a captured T1 crossing: minute tape for BANKNIFTY 56300 CE records ₹826.95 at 09:36:00.182629 versus T1 ₹790.10; the signal stayed open until LOSS at 13:40. Tape identity is incomplete (no expiry/key), so this is a demonstrated discrepancy in the system’s records, not an independently broker-certified fill or a rewritten WIN.
- A stale-feed interval did not stop outcome resolution: at 10:10 the same Celery worker rejected SENSEX generation with cache-age sentinel 999, then resolved supporting #9 WIN_T1 from ₹279.45. The resolver does not enforce quote age, source, expiry or key.
- Supporting records contaminate canonical **generation guards**. SENSEX TREND generation was explicitly skipped at 09:30:07.735 because supporting SMARTMONEY #2 was pending. This is distinct from headline performance population filtering, which is correctly TREND-only on the Signal Log.
- Automatic paper execution repeats resolved/expired signal IDs and fills outside their stored entry zones. Source #1 was reused four times, including three fills after expiration. The UI’s dedup is page-local and the endpoint does not validate that referenced signal’s outcome, age or entry range.
- Contract continuity is unprovable: TradeSignal has no expiry/key; all 25 paper trades have blank entry instrument tokens and no expiry. Buyer setup carries expiry but no exact key/segment/lot identity. Exit keys in cache-fallback telemetry are independently looked up rather than carried with the accepted quote.
- All 32,658 OISnapshot rows have zero CE and PE LTP; capture reads `ce_ltp/pe_ltp` while the cache supplies `ce/pe`. Minute OrderFlowBar data does contain prices.
- Repeated database locks, failed broker WebSocket startup (`No module named 'websocket'`), and 376 session WS-heartbeat circuit-breaker trips are logged. Feed gaps coincide with suppressed generation and skipped capture.

Full contract/broker timestamp/UI equality remains **BLOCKED_NEEDS_EVIDENCE**. Missing evidence is not a proven wrong contract. No strategy optimization or fix was performed.

## 2. Today’s Signal Population

Counts below use exact persisted `strategy_source`; MAIN/SCALP is a hold-duration field, not population authority. Expiry/key are absent on **every** TradeSignal. Section 5 gives contextual instrument candidates without presenting them as persisted signal identity.

|Population|Signals|CE|PE|NIFTY|SENSEX|BANKNIFTY|
|---|---|---|---|---|---|---|
|CANONICAL|1|1|0|0|0|1|
|SUPPORTING|32|27|5|15|7|10|
|RESEARCH|0|0|0|0|0|0|
|UNKNOWN|0|0|0|0|0|0|

### CANONICAL

|ID|Source/type|Index/side/strike|Generated IST|Confidence/score|Spot|Entry low–high|SL / T1 / T2|
|---|---|---|---|---|---|---|---|
|3|TREND/MAIN|BANKNIFTY CE 56300|09:30:05.668279|HIGH/65|56305.5|642.8–696.3|549.0 / 790.1 / 886.5|

### SUPPORTING

|ID|Source/type|Index/side/strike|Generated IST|Confidence/score|Spot|Entry low–high|SL / T1 / T2|
|---|---|---|---|---|---|---|---|
|1|SMARTMONEY/SCALP|NIFTY CE 23250|09:30:03.918276|MEDIUM/80|23249.1|134.6–142.9|111.0 / 194.2 / 249.8|
|2|SMARTMONEY/SCALP|SENSEX CE 74300|09:30:05.001200|MEDIUM/80|74348.83|218.7–232.2|180.4 / 315.6 / 405.8|
|4|SMARTMONEY/SCALP|BANKNIFTY CE 56300|09:30:06.396565|MEDIUM/80|56305.5|649.5–689.6|535.6 / 937.4 / 1205.2|
|5|SCALP/SCALP|NIFTY CE 23300|09:35:01.997047|MEDIUM/50|23284.75|127.0–129.6|121.9 / 134.7 / 138.6|
|6|SCALP/SCALP|BANKNIFTY CE 56500|09:40:01.985010|MEDIUM/60|56451.55|630.6–643.4|598.8 / 681.6 / 713.4|
|7|VOLPROFILE/SCALP|BANKNIFTY CE 56500|09:40:02.804788|HIGH/65|56451.55|617.9–656.1|509.6 / 860.0 / 1051.0|
|8|SCALP/SCALP|NIFTY PE 23250|09:46:25.329874|MEDIUM/50|23246.95|126.8–129.4|121.7 / 134.5 / 138.3|
|9|VOLPROFILE/SCALP|SENSEX CE 74400|09:50:02.026315|HIGH/65|74421.69|192.8–204.8|159.0 / 268.4 / 328.0|
|10|SMARTMONEY/SCALP|BANKNIFTY CE 56400|10:05:02.780890|MEDIUM/80|56437.75|657.7–698.3|542.4 / 949.2 / 1220.4|
|11|SCALP/SCALP|NIFTY CE 23300|10:06:21.358790|MEDIUM/50|23307.15|136.0–138.8|130.5 / 144.3 / 148.4|
|12|VOLPROFILE/SCALP|NIFTY CE 23300|10:12:02.442485|HIGH/65|23320.05|144.6–153.6|119.3 / 201.3 / 246.0|
|13|VOLPROFILE/SCALP|BANKNIFTY CE 56500|10:15:02.827851|HIGH/65|56479.7|625.7–664.5|516.1 / 870.9 / 1064.4|
|14|VOLPROFILE/SCALP|SENSEX CE 74500|10:25:01.728238|HIGH/65|74501.51|173.6–184.4|143.2 / 241.7 / 295.3|
|15|SMARTMONEY/SCALP|SENSEX CE 74500|10:25:02.144723|MEDIUM/80|74501.51|173.6–184.4|143.2 / 250.6 / 322.2|
|16|SMARTMONEY/SCALP|NIFTY CE 23300|10:35:01.310756|MEDIUM/80|23276.95|118.6–126.0|97.8 / 171.2 / 220.1|
|17|SCALP/SCALP|BANKNIFTY PE 56300|10:35:06.192498|MEDIUM/60|56304.4|471.5–481.1|447.7 / 509.6 / 533.5|
|18|SMARTMONEY/SCALP|BANKNIFTY CE 56300|10:40:01.684325|MEDIUM/80|56323.6|655.3–695.9|540.5 / 945.8 / 1216.1|
|19|SCALP/SCALP|NIFTY PE 23200|11:10:01.920880|HIGH/70|23218.55|116.6–119.0|110.7 / 126.0 / 131.9|
|20|SCALP/SCALP|BANKNIFTY PE 56100|11:10:03.435316|MEDIUM/60|56075.25|499.0–509.0|473.8 / 539.3 / 564.5|
|21|SCALP/SCALP|NIFTY CE 23250|11:30:01.435599|MEDIUM/60|23245.15|129.4–132.0|122.9 / 139.8 / 146.4|
|22|SMARTMONEY/SCALP|NIFTY CE 23250|11:40:00.982630|MEDIUM/80|23253.55|130.2–138.2|107.4 / 187.9 / 241.6|
|23|SMARTMONEY/SCALP|SENSEX CE 74400|11:45:01.135229|MEDIUM/80|74393.4|160.8–170.7|132.6 / 232.0 / 298.4|
|24|VOLPROFILE/SCALP|NIFTY CE 23300|12:00:01.734390|HIGH/65|23314.65|135.7–144.1|111.9 / 188.9 / 230.8|
|25|VOLPROFILE/SCALP|SENSEX CE 74500|12:00:05.341877|HIGH/65|74517.65|169.0–179.4|139.4 / 235.2 / 287.4|
|26|SCALP/SCALP|BANKNIFTY CE 56300|12:10:02.667730|MEDIUM/50|56345.9|687.8–701.6|660.0 / 729.4 / 750.3|
|27|SCALP/SCALP|NIFTY CE 23350|12:15:01.157081|MEDIUM/50|23343|129.0–131.6|123.8 / 136.8 / 140.7|
|28|VOLPROFILE/SCALP|SENSEX CE 74600|12:35:06.189812|HIGH/65|74610.55|162.3–172.3|133.8 / 225.9 / 276.0|
|29|SCALP/SCALP|NIFTY CE 23350|12:55:02.316411|MEDIUM/50|23342.6|123.6–126.0|118.6 / 131.0 / 134.8|
|30|SCALP/SCALP|BANKNIFTY PE 56200|13:15:04.600738|MEDIUM/50|56238.1|429.5–438.1|412.1 / 455.5 / 468.5|
|31|NIGHTPLAN/MAIN|NIFTY CE 23250|14:00:05.178908|MEDIUM/66|23266.45|131.7–139.9|101.9 / 183.3 / 224.1|
|32|SCALP/SCALP|NIFTY CE 23300|14:10:10.519982|MEDIUM/50|23280.8|111.3–113.5|106.8 / 118.0 / 121.4|
|33|VOLPROFILE/SCALP|NIFTY CE 23300|14:40:02.373253|HIGH/65|23306.25|122.4–130.0|101.0 / 170.4 / 208.2|

### RESEARCH

No rows.

### UNKNOWN

No rows.

Time distribution (hour of generation, IST):

|Hour|Canonical|Supporting|Research|Unknown|
|---|---|---|---|---|
|9|1|8|0|0|
|10|0|9|0|0|
|11|0|5|0|0|
|12|0|6|0|0|
|13|0|1|0|0|
|14|0|3|0|0|
|15|0|0|0|0|

### Recorded performance — populations kept separate

|Population|Total|Wins|Loss|Expired|Pending|WR %|Avg P&L %|Median %|Sum percentage points|
|---|---|---|---|---|---|---|---|---|---|
|CANONICAL TREND|1|0|1|0|0|0|-18|-18|-18|
|SUPPORTING combined|32|7|6|18|1|22.581|3.384|-1.7|104.9|
|SCALP|13|5|4|4|0|38.462|1.885|-1.2|24.5|
|SMARTMONEY|9|0|1|8|0|0|5.733|4.8|51.6|
|VOLPROFILE|9|2|1|6|0|22.222|3.2|-4|28.8|
|NIGHTPLAN|1|0|0|0|1|—|—|—|—|
|HARMONICS|0|0|0|0|0|—|—|—|—|

Win rate = (WIN_T1 + WIN_T2)/(WIN_T1 + WIN_T2 + LOSS + EXPIRED). PENDING excluded; EXPIRED is not converted to LOSS. P&L averages use non-null terminal rows. Sums are arithmetic percentage points, **not portfolio return or cash profit**. These are stored outcome statistics, not corrected tape results. Canonical executed P&L is N/A because there was no canonical fill.

## 3. Canonical TREND Analysis

There is exactly one canonical row: **TradeSignal #3, BANKNIFTY CE 56300**, HIGH/65, grade B in the save log, spot **56305.50**, PCR 0.87, VIX 13.2. Reason: “The setup favors CE buyers today…7 bullish signal(s) align…Enter on a dip to the entry zone.” The sub-signal input array and completed calculation object were not persisted with its ID; the count of seven cannot be independently decomposed from that row.

| Stage | Evidence and conclusion |
|---|---|
| Market snapshot | HistoricalMarketState #48 created 09:30:01.051268, persisted 09:30:01.281486. Price domain spot 56296.55 observed 09:29:39; options domain observed 09:30:01, ATM 56300, CE 669.55, PE 505.55, expiry 29-SEP-2026, DTE 12, source upstox, marked FRESH. Domains are not one atomic market instant. |
| Exact engine spot | 56305.50 stored on #3; OISnapshot #2185 at 09:30:01.524652 records this same spot. It differs +8.95 from state #48 price. No shared calculation/snapshot ID proves which snapshot object was consumed. |
| Direction/confidence | CE/HIGH/65 stored and `Signal saved` at celery.log:683. Master engine reads data_cache directly, computes a signal, selects ATM and uses dynamic target outputs; MarketState is an independent observer, not demonstrated to be its input. |
| Strike/expiry/premium | ATM 56300. ₹669.55 is corroborated by options snapshot and consistent with stored entry/targets and secondary #4. Exact engine premium is not independently persisted; ₹669.55 is the best-supported reconstruction, not a recovered engine object. Context expiry 29-SEP-2026, not a TradeSignal field. |
| Direct quote | Existing application log at 09:30:05.282: BANKNIFTY CE=671.8, PE=500.5. No strike, key, expiry or broker timestamp in that log. Direct helper selects ATM using the REST response’s spot, so same-contract equality cannot be assumed solely from the index. |
| Identity lookup | At 09:30:05.827 execution logs “No instrument key”. Instrument table refreshed at 09:30:10.469; row #805 timestamp 09:30:10.375939 maps NSE_FO\|69797 to BANKNIFTY 56300 CE, 2026-09-29, lot 30. This is post-generation candidate identity. |
| Plan | Entry 642.8–696.3; SL 549.0; T1 790.1; T2 886.5. Persistence at 09:30:05.668279, valid_until 09:52:05 (full value in evidence below). No buyer_setup response snapshot retained. |
| Paper execution | At 09:30:05.703 virtual balance 12348 < cost 20086; zero paper trades. All 25 actual AutoTrade rows today are NIFTY supporting references. |
| Other execution | Event blackout logged 09:30:10.478. WS trigger still armed at 09:30:10.483 for entry 642.80–662.08, which differs from stored upper entry 696.30. This is a logged execution-zone difference, not a fill. |
| Price path | OrderFlowBar #2601 at 09:30:00.474430 is 667.45. At 09:36:00.182629 the matching index/strike/side tape is 826.95 (>T1); at 11:06:00.126396 it is 548.75 (<SL). Full identity not stored in bars. |
| Resolution | 13:40:00.705921 LOSS, exit 549.0, P&L −18.0%; celery.log:9199 observed 548.0. Actual signal exit accounting substitutes planned SL. No canonical AutoTrade exit exists to reconcile. |

Nearest recorded structure is `RANGE`, but its narrative is **“Insufficient data for structure analysis.”** Treat that as unavailable/UNCERTAIN evidence, not proof of a real ranging regime. The observer’s cached signal_context says NEUTRAL with null confidence; its builder reads an independent cached signal and cannot be substituted for the canonical calculation. The audit cannot prove or disprove the CE decision’s full market-structure alignment from these partial inputs.

## 4. Supporting Engine Analysis

SCALP: 13; SMARTMONEY: 9; VOLPROFILE: 9; NIGHTPLAN: 1. HARMONICS: 0. Engines share optionchain data_cache and ATM/spot inputs but use different condition scoring and level formulas. Shared price is not independent quote confirmation, and differing targets do not establish independent market evidence.

No arbitrary time-proximity cutoff was introduced. The table groups the same index/strike/side for the whole day and lists exact consecutive generation gaps; expiry is contextual, not persisted. Treat these as **candidate same-contract clusters**, not proven exact-contract clusters.

|Index/strike/side|IDs/source @ IST|Consecutive gaps seconds|
|---|---|---|
|NIFTY 23250 CE|#1 SMARTMONEY 09:30:03.918276; #21 SCALP 11:30:01.435599; #22 SMARTMONEY 11:40:00.982630; #31 NIGHTPLAN 14:00:05.178908|7197.517; 599.547; 8404.196|
|BANKNIFTY 56300 CE|#3 TREND 09:30:05.668279; #4 SMARTMONEY 09:30:06.396565; #18 SMARTMONEY 10:40:01.684325; #26 SCALP 12:10:02.667730|0.728; 4195.288; 5400.983|
|NIFTY 23300 CE|#5 SCALP 09:35:01.997047; #11 SCALP 10:06:21.358790; #12 VOLPROFILE 10:12:02.442485; #16 SMARTMONEY 10:35:01.310756; #24 VOLPROFILE 12:00:01.734390; #32 SCALP 14:10:10.519982; #33 VOLPROFILE 14:40:02.373253|1879.362; 341.084; 1378.868; 5100.424; 7808.786; 1791.853|
|BANKNIFTY 56500 CE|#6 SCALP 09:40:01.985010; #7 VOLPROFILE 09:40:02.804788; #13 VOLPROFILE 10:15:02.827851|0.82; 2100.023|
|SENSEX 74400 CE|#9 VOLPROFILE 09:50:02.026315; #23 SMARTMONEY 11:45:01.135229|6899.109|
|SENSEX 74500 CE|#14 VOLPROFILE 10:25:01.728238; #15 SMARTMONEY 10:25:02.144723; #25 VOLPROFILE 12:00:05.341877|0.416; 5703.197|
|NIFTY 23350 CE|#27 SCALP 12:15:01.157081; #29 SCALP 12:55:02.316411|2401.159|

Strong overlaps: #6 SCALP and #7 VOLPROFILE share BANKNIFTY 56500 CE, spot 56451.55, logged premium 637.0, generated 0.819778 s apart. #14 VOLPROFILE and #15 SMARTMONEY share SENSEX 74500 CE, spot 74501.51, entry 173.6–184.4 and SL 143.2, generated 0.416485 s apart, but targets differ. #3 TREND and #4 SMARTMONEY are BANKNIFTY 56300 CE 0.728286 s apart. Supporting generation is not deduplicated across sources. Classification: H — SUPPORTING_SIGNAL_DUPLICATION (observable setup overlap, not proof that engine computations are identical).

Opposing signals overlap too: BANKNIFTY canonical CE #3 remained PENDING while supporting PE #17 (10:35), #20 (11:10) and #30 (13:15) were generated. Supporting CE #18 at 10:40 also overlapped PE #17. This is cross-engine disagreement, not evidence that precedence should be changed.

**Canonical contamination:** accounts/views.py:2445 and :2704 explicitly separate Signal Log performance populations; accounts/tasks.py:32/:45 restrict canonical copy/webhook fan-out to TREND. The secondary `_gated_create` writes its explicit source and does not dispatch the canonical executor. However, `_already_generated`, `_is_strike_ladder` and the atomic 90-minute duplicate query in accounts/signal_engine.py omit strategy_source. At celery.log:690 the only matching SENSEX pending row is supporting #2, and it suppresses canonical generation. Later BANKNIFTY pending-at-56500 guards also refer to supporting rows (canonical #3 is 56300). This proves generation interference, not promotion of supporting rows into today's stored TREND performance.

Residual query contamination exists in marketdata/views.py:11870–11900: all-index MAIN summaries include NIGHTPLAN #31 as a pending NIFTY signal. Today it cannot affect the resolved win-rate denominator while PENDING, but the query can include resolved NIGHTPLAN rows. copytrade.tasks.copy_trade_signal itself checks WAIT rather than source; its audited caller is filtered. Universal “cannot execute as TREND” guarantees are therefore not established solely by the caller. No such downstream supporting-as-TREND execution was found today.

## 5. Contract Identity Audit

Mandatory end-to-end identity proof **fails for lack of fields**. This is F — EXECUTION_TELEMETRY_DEFECT; do not label absent identity as a demonstrated INSTRUMENT_IDENTITY_MISMATCH.

- Signal: index/strike/side only; no expiry, exchange segment, instrument key or lot size.
- Buyer setup (`marketdata/buyer_setup.py:114`): index/spot/side/strike/expiry/DTE; no key/segment/lot in identity. Response not archived for today's signals.
- Paper entry: all 25 `instrument_token` values empty; no expiry field. All are NIFTY, lot 65. Price source/time at entry not persisted.
- Paper exit: 20 rows have FRESH_CACHE telemetry, 5 have no quote telemetry (including 2 open trades). Keys in the fallback are the current nearest-expiry lookup result, not a key attached to the accepted cache row (`autotrade/tasks.py:1940–2020`). Thus even a populated exit key cannot prove the cache quote’s exact expiry.
- OrderFlowBar/OISnapshot: no expiry or key. Identity comparison is limited to index/strike/side and contextual chain expiry.

Candidate mapping below uses the instrument table as extracted after market close, earliest listed expiry, not an immutable signal-time selection. Repository calendar for 2026-09-17: NIFTY **22-SEP-2026**, SENSEX **17-SEP-2026**, BANKNIFTY **29-SEP-2026**. All candidate rows below match those dates.

|Signal IDs|Index/strike/side|Candidate expiry|Exchange/segment|Candidate instrument key|Lot|Identity verdict|
|---|---|---|---|---|---|---|
|1,21,22,31|NIFTY 23250 CE|2026-09-22|NSE_FO|NSE_FO\|56983|65|UNPROVEN across stages|
|2|SENSEX 74300 CE|2026-09-17|BSE_FO|BSE_FO\|869699|20|UNPROVEN across stages|
|3,4,18,26|BANKNIFTY 56300 CE|2026-09-29|NSE_FO|NSE_FO\|69797|30|UNPROVEN across stages|
|5,11,12,16,24,32,33|NIFTY 23300 CE|2026-09-22|NSE_FO|NSE_FO\|56985|65|UNPROVEN across stages|
|6,7,13|BANKNIFTY 56500 CE|2026-09-29|NSE_FO|NSE_FO\|69801|30|UNPROVEN across stages|
|8|NIFTY 23250 PE|2026-09-22|NSE_FO|NSE_FO\|56984|65|UNPROVEN across stages|
|9,23|SENSEX 74400 CE|2026-09-17|BSE_FO|BSE_FO\|866580|20|UNPROVEN across stages|
|10|BANKNIFTY 56400 CE|2026-09-29|NSE_FO|NSE_FO\|69799|30|UNPROVEN across stages|
|14,15,25|SENSEX 74500 CE|2026-09-17|BSE_FO|BSE_FO\|875758|20|UNPROVEN across stages|
|17|BANKNIFTY 56300 PE|2026-09-29|NSE_FO|NSE_FO\|69798|30|UNPROVEN across stages|
|19|NIFTY 23200 PE|2026-09-22|NSE_FO|NSE_FO\|56981|65|UNPROVEN across stages|
|20|BANKNIFTY 56100 PE|2026-09-29|NSE_FO|NSE_FO\|69794|30|UNPROVEN across stages|
|27,29|NIFTY 23350 CE|2026-09-22|NSE_FO|NSE_FO\|56995|65|UNPROVEN across stages|
|28|SENSEX 74600 CE|2026-09-17|BSE_FO|BSE_FO\|867178|20|UNPROVEN across stages|
|30|BANKNIFTY 56200 PE|2026-09-29|NSE_FO|NSE_FO\|69796|30|UNPROVEN across stages|

## 6. Quote Authority Audit

No fresh broker query was made. “Direct” below means an **existing application log**, not a new REST call. Cache, MarketState, buyer_setup and paper fallback are often projections of the same underlying data, not independent quote sources.

| Signal | Contract status | Timestamp IST | Direct LTP | Cache LTP | Redis liveprice | Difference | Provenance |
|---|---|---|---|---|---|---|---|
| #3 | BANKNIFTY 56300 CE / 29-SEP contextual; exact REST identity absent | options observed 09:30:01; direct logged 09:30:05.282 | 671.8 (log rounded to 0.1) | 669.55 in HistoricalMarketState #48 | Historical tick unavailable | +2.25, +0.336% vs cache, **conditional on same contract** | Cache source upstox, marked FRESH; broker timestamp unknown |
| #3 | same partial identity | OrderFlowBar 09:30:00.474430 | — | 667.45, bid 666.8 / ask 669.2 | — | Direct minus sampled bar +4.35; different times/identity unproven | REAL_LIVE is capture label, not proof of a direct tick |
| #3 buyer_setup | No response snapshot | Unknown | — | — | — | Not measurable | Cannot reconstruct rendered quote exactly |
| #3 paper/exit | No canonical trade | N/A | — | — | — | N/A | No fill/exit |
| #3 signal resolution | identity only index/strike/side | 13:40:00.707 log | — | 548.0 accepted, recorded exit 549.0 | — | Accounting uplift +1.0 | Log calls it LIVE; resolver performs no freshness check |

Freshness semantics:

- `data_cache.get()` can return stale process-local data when Redis has nothing. `get_age()` uses refresh timestamps and returns 999 when absent; **999 is a sentinel, not an actual 999-second measured quote age**.
- Canonical generation rejects cache age >120 s; paper fallback accepts <=180 s; buyer_setup default is <=60 s; MarketState FRESH is <90 s. These are existing code thresholds, not new audit recommendations.
- HistoricalMarketState #161 at 10:08:00.492063 marks SENSEX price and option LTP FRESH while observed_at is 10:05:45 (135.492 s). #162 BANKNIFTY similarly marks FRESH at 10:08:00.801502 for observed_at 10:05:49 (131.802 s). Four inspected price/ATM-CE fields violate the observer’s own <90 s definition when measured from payload time. **FRESHNESS_SEMANTICS_DEFECT**: refreshed-wrapper age and payload observation age diverge. No near-time exact-contract direct REST comparison is retained to quantify broker-relative age.
- #9 SENSEX WIN_T1 at 10:10:00.106877 follows same-worker stale rejection at 10:10:00.062. HistoricalMarketState at 10:10 retains source upstox but observed_at 10:05:45 and MISSING freshness. Acceptance of unvalidated cache data for outcome accounting is confirmed; exact trigger quote receive/broker timestamp is not persisted.
- Read-only Redis inspection after close found no `liveprice:*` keys in db2, while optchain keys remained. Liveprice TTL is 120 s, so this is not historical absence proof. Session-long WS-heartbeat failures independently demonstrate the broken broker WS leg. No archived Redis tick stream was found in inspected tables/logs. FastAPI/browser WebSocket connections are not broker-tick evidence.

The historical 12.7% SENSEX discrepancy is not reasserted for today. At 09:30 logs contain supporting SENSEX premium 225.4 and later direct ATM CE 176.3, but REST strike/key/expiry are absent, so calling that a same-contract discrepancy would be unjustified.

## 7. Signal Timing Audit

Canonical #3: MarketState creation → signal persistence = **4.617011 s**, state persistence → signal persistence = **4.386793 s**. Options observed 09:30:01 → signal = approximately **4.668279 s** (observation only second precision); state price observed 09:29:39 → signal = approximately **26.668279 s**. Direct REST log → persistence = **0.386279 s**; these are log/processing latencies, not broker quote latency. Adjacent OrderFlowBar → signal = **5.193849 s**. Paper task finished zero fills 0.034721 s after persistence. No calculation-start or actual fill quote timestamp exists.

All automatic paper references are reconciled below. Entry validity is against the source TradeSignal’s stored zone, not a new threshold. “Signal terminal at fill” compares stored resolved_at to created_at. Underlying Δ is a **prior minute-state proxy** minus signal spot, not the exact execution spot. Quote age at fill is unknown for every row: no entry-quote telemetry was stored. Trade #1 has no signal ID and precedes signal #1; it cannot be joined by guesswork.

|Trade|Source reference|Created IST|Signal age s|Fill ₹|Inside entry|Terminal at fill|Fill − entry_hi ₹|Underlying Δ proxy|Proxy time|
|---|---|---|---|---|---|---|---|---|---|
|1|WAR_ROOM_TICKET:SMARTMONEY|09:25:40.058584|—|134.85|UNPROVEN|Unknown|—|—|09:25:00.057090|
|2|WAR_ROOM_AUTO:SMARTMONEY:1|09:33:25.394409|201.476|157.9|NO|No|15|32.75|09:33:00.060768|
|3|WAR_ROOM_AUTO:VOLPROFILE:12|10:12:25.774090|23.332|152.1|YES|No|-1.5|0|10:12:00.105958|
|4|WAR_ROOM_AUTO:SCALP:11|10:12:25.775509|364.417|152.1|NO|No|13.3|12.9|10:12:00.105958|
|5|WAR_ROOM_AUTO:SMARTMONEY:1|10:12:25.789878|2541.872|182.95|NO|EXPIRED|40.05|70.95|10:12:00.105958|
|6|WAR_ROOM_AUTO:SMARTMONEY:1|10:14:18.628248|2654.71|178.4|NO|EXPIRED|35.5|67.4|10:14:00.108890|
|7|WAR_ROOM_AUTO:SCALP:11|10:14:18.648353|477.29|147.75|NO|No|8.95|9.35|10:14:00.108890|
|8|WAR_ROOM_AUTO:VOLPROFILE:12|10:14:18.653973|136.211|147.75|YES|No|-5.85|-3.55|10:14:00.108890|
|9|WAR_ROOM_AUTO:SMARTMONEY:1|10:19:17.238391|2953.32|170.7|NO|EXPIRED|27.8|50.75|10:19:00.056664|
|10|WAR_ROOM_AUTO:VOLPROFILE:12|10:19:17.240271|434.798|140.95|NO|No|-12.65|-20.2|10:19:00.056664|
|11|WAR_ROOM_AUTO:SCALP:11|10:19:17.244855|775.886|140.95|NO|WIN_T1|2.15|-7.3|10:19:00.056664|
|12|WAR_ROOM_AUTO:SMARTMONEY:16|10:35:48.863292|47.553|119.6|YES|No|-6.4|0|10:35:00.071738|
|13|WAR_ROOM_AUTO:SCALP:19|11:10:48.821822|46.901|119.75|NO|No|0.75|0|11:10:00.488409|
|14|WAR_ROOM_AUTO:SCALP:21|11:30:48.681484|47.246|125.7|NO|No|-6.3|0|11:30:00.277384|
|15|WAR_ROOM_AUTO:SMARTMONEY:22|11:40:49.351328|48.369|136.45|YES|No|-1.75|0|11:40:00.117300|
|16|WAR_ROOM_AUTO:VOLPROFILE:24|12:00:48.561811|46.827|144.7|NO|No|0.6|0|12:00:00.241964|
|17|WAR_ROOM_AUTO:SCALP:27|12:15:48.608505|47.451|128.7|NO|No|-2.9|0|12:15:00.161353|
|18|WAR_ROOM_AUTO:SCALP:29|12:55:49.951790|47.635|125.7|YES|No|-0.3|0|12:55:00.126864|
|19|WAR_ROOM_AUTO:NIGHTPLAN:31|14:00:48.678144|43.499|137.3|YES|No|-2.6|0|14:00:00.091385|
|20|WAR_ROOM_AUTO:SCALP:32|14:11:00.438258|49.918|115|NO|No|1.5|3.35|14:11:00.085047|
|21|WAR_ROOM_AUTO:VOLPROFILE:33|14:40:48.525133|46.152|121.45|NO|No|-8.55|0|14:40:00.217584|
|22|WAR_ROOM_AUTO:NIGHTPLAN:31|15:23:52.969517|5027.791|145.55|NO|No|5.65|27.9|15:23:00.064490|
|23|WAR_ROOM_AUTO:VOLPROFILE:33|15:23:52.997788|2630.625|116.3|NO|EXPIRED|-13.7|-11.9|15:23:00.064490|
|24|WAR_ROOM_AUTO:SMARTMONEY:22|15:23:53.009050|13432.026|145.55|NO|EXPIRED|7.35|40.8|15:23:00.064490|
|25|WAR_ROOM_AUTO:SCALP:32|15:23:53.027411|4422.507|116.3|NO|WIN_T1|2.8|13.55|15:23:00.064490|

**18 of 24** source-ID-linked automatic paper fills were outside the stored entry zone; **7 of 24** occurred after the referenced signal was terminal. Measured outside-zone fills do not require an invented “materiality” threshold. Some fills are below the entry low, others above the high. The endpoint intentionally replaces the submitted price with current cache LTP and recalculates SL/target percentages, but never verifies source-row validity or its entry zone. This breaks source-plan continuity and explains why paper results cannot be used as the source signal’s P&L.

## 8. Market Structure Reconstruction

Only existing system data used. The following are **sampled cache spot extrema**, not exchange-certified OHLC. Each index has 376 minute MarketState observations from 09:15 through 15:30 inclusive; raw payload observation times can lag snapshot creation. Persisted MarketRecord candles only extend to approximately 09:29 for NIFTY/BANKNIFTY and do not cover SENSEX. Their “1d” records are partial-day snapshots, not completed session candles.

|Index|09:15 sampled spot|Sampled low|Sampled high|15:30 sampled spot|
|---|---|---|---|---|
|NIFTY|23195.25|23195.25 @ 09:15:00.199945|23360.35 @ 12:24:00.080140|23270.6|
|SENSEX|74182.62|74182.62 @ 09:15:00.402805|74673.44 @ 12:24:00.495140|74314.59|
|BANKNIFTY|56126.6|56055.3 @ 13:37:00.223808|56560.3 @ 09:36:00.716390|56055.75|

Opening observations: MarketRecord NIFTY open 23195.25; BANKNIFTY daily open 56126.60 (first 5-minute bar opens 56132.10). SENSEX opening auction print unavailable; 09:15 cache spot 74182.62 is only a proxy. MSE opening-range log at 09:30 records NIFTY H 23267.7 / L 23195.1 and BANKNIFTY H 56328.7 / L 56080.1; no equivalent SENSEX opening-range log was found. These are stored engine levels, not newly constructed strategy boundaries.

At #3 generation, BANKNIFTY spot 56305.50 is 23.20 below the logged opening-range high and 225.40 above its low. By 09:36 its minute-state spot reaches 56560.30 (+254.80 from signal), above the stored range high; it later falls to sampled 56055.30 at 13:37 (−250.20 from signal). This proves observable movement above and later below those recorded levels, not exact crossing order at tick resolution or institutional intent. NIFTY/SENSEX show sampled midday highs around 12:24 and lower values at the close. Local reversals/ranges below are the existing engine’s labels; insufficient-data fallback RANGE is explicitly distinguished.

Existing regime transitions are listed in the complete timeline. The audit does not derive new swing thresholds, breakout acceptance periods or trading classifications. MSE swing events carry bar indexes and often no candle timestamps, so they cannot all be dated to today. PredictionSnapshot labels are a separate engine output and are not substituted for canonical TREND inputs.

## 9. Entry Validation

Exact creation-time broker quotes are unavailable. For every signal, table below shows the nearest sampled OrderFlowBar at/before creation and the first sample after. These are **index/strike/side matches only**, with contextual expiry; capture time is not broker time. IN/OUT compares observed prices with the existing entry bounds. It is evidence around generation, not a fabricated exact-time ENTRY_VALID_AT_GENERATION verdict. Exact generation validity remains UNPROVEN except conditional corroboration for canonical #3 (₹669.55 cache and logged ₹671.8 both inside, if same contract).

|Signal|Prior bar ID/time/LTP/zone|Prior age s|First later bar ID/time/LTP/zone|Later delay s|Linked paper IDs|
|---|---|---|---|---|---|
|1|#2567 09:30:00.433842 / 138.75 / IN|3.484|#2669 09:31:00.055267 / 146.25 / OUT|56.137|2,5,6,9|
|2|#2635 09:30:00.512222 / 225.45 / IN|4.489|#2735 09:31:00.136949 / 244.0 / OUT|55.136|None|
|3|#2601 09:30:00.474430 / 667.45 / IN|5.194|#2703 09:31:00.098130 / 690.75 / IN|54.43|None|
|4|#2601 09:30:00.474430 / 667.45 / IN|5.922|#2703 09:31:00.098130 / 690.75 / OUT|53.702|None|
|5|#3077 09:35:00.054821 / 128.3 / IN|1.942|#3179 09:36:00.128185 / 134.25 / OUT|58.131|None|
|6|#3621 09:40:00.897296 / 636.95 / IN|1.088|#3725 09:41:00.120867 / 635.0 / IN|58.136|None|
|7|#3621 09:40:00.897296 / 636.95 / IN|1.907|#3725 09:41:00.120867 / 635.0 / IN|57.316|None|
|8|#4200 09:46:00.123914 / 129.25 / IN|25.206|#4302 09:47:00.077429 / 128.1 / IN|34.748|None|
|9|#4471 09:50:00.223332 / 198.75 / IN|1.803|#4573 09:51:00.240154 / 193.0 / IN|58.214|None|
|10|#5967 10:05:00.094613 / 678.0 / IN|2.686|#6067 10:06:00.165753 / 706.9 / OUT|57.385|None|
|11|#6035 10:06:00.128195 / 140.75 / OUT|21.231|#6137 10:07:00.084895 / 141.85 / OUT|38.726|4,7,11|
|12|#6307 10:12:00.211171 / 149.05 / IN|2.231|#6375 10:13:00.066371 / 151.9 / IN|57.624|3,8,10|
|13|#6613 10:15:00.344863 / 645.1 / IN|2.483|#6715 10:16:00.134193 / 645.1 / IN|57.306|None|
|14|#7667 10:25:00.322588 / 179.0 / IN|1.406|#7769 10:26:00.149426 / 175.7 / IN|58.421|None|
|15|#7667 10:25:00.322588 / 179.0 / IN|1.822|#7769 10:26:00.149426 / 175.7 / IN|58.005|None|
|16|#8619 10:35:00.078433 / 122.3 / IN|1.232|#8721 10:36:00.058502 / 126.3 / OUT|58.748|12|
|17|#8654 10:35:00.127313 / 476.3 / IN|6.065|#8756 10:36:00.095257 / 467.35 / OUT|53.903|None|
|18|#9163 10:40:00.118836 / 675.6 / IN|1.565|#9265 10:41:00.145838 / 677.8 / IN|58.462|None|
|19|#12190 11:10:00.685024 / 117.75 / IN|1.236|#12292 11:11:00.072413 / 123.3 / OUT|58.152|13|
|20|#12224 11:10:00.721250 / 504.0 / IN|2.714|#12326 11:11:00.105500 / 516.1 / OUT|56.67|None|
|21|#14229 11:30:00.142052 / 130.65 / IN|1.294|#14331 11:31:00.085234 / 125.7 / OUT|58.65|14|
|22|#15249 11:40:00.071583 / 133.7 / IN|0.911|#15351 11:41:00.074806 / 136.45 / IN|59.092|15,24|
|23|#15827 11:45:00.226187 / 165.75 / IN|0.909|#15929 11:46:00.197684 / 158.6 / OUT|59.062|None|
|24|#17289 12:00:00.115516 / 139.9 / IN|1.619|#17391 12:01:00.096807 / 144.7 / OUT|58.362|16|
|25|#17357 12:00:00.198351 / 174.25 / IN|5.144|#17459 12:01:00.150631 / 180.0 / OUT|54.809|None|
|26|#18343 12:10:00.704017 / 694.7 / IN|1.964|#18443 12:11:00.089277 / 708.85 / OUT|57.422|None|
|27|#18819 12:15:00.112037 / 130.35 / IN|1.045|#18921 12:16:00.072683 / 127.25 / OUT|58.916|17|
|28|#20927 12:35:00.210227 / 167.35 / IN|5.98|#21029 12:36:00.175455 / 176.3 / OUT|53.986|None|
|29|#22899 12:55:00.133902 / 124.75 / IN|2.183|#23001 12:56:00.088636 / 125.7 / IN|57.772|18|
|30|#24972 13:15:00.140454 / 430.75 / IN|4.46|#25076 13:16:00.111508 / 442.95 / OUT|55.511|None|
|31|#29529 14:00:00.069054 / 135.8 / IN|5.11|#29631 14:01:00.101950 / 134.6 / IN|54.923|19,22|
|32|#30549 14:10:00.081731 / 112.4 / IN|10.438|#30651 14:11:00.090281 / 115.0 / OUT|49.57|20,25|
|33|#33609 14:40:00.376826 / 126.25 / IN|1.996|#33711 14:41:00.111916 / 120.35 / OUT|57.739|21,23|

ENTRY_VALID_AT_EXECUTION: per-fill YES/NO in section 7. ENTRY_BECAME_STALE: supporting #1 was EXPIRED before paper #5/#6/#9; #11 was WIN_T1 before paper #11; additional late resolved-row executions appear in the table. A first-later OUT sample documents a price outside the zone at that sample; it does not prove a continuous interval outside or a broker fill. Canonical execution entry validity is N/A (no fill).

## 10. SL/T1/T2 Validation

Existing live resolver runs every five minutes and samples current cache LTP; it does not consume the captured minute history. It checks T2, then T1, then SL, using inclusive comparisons (`>=`, `<=`). LOSS is blocked while IST hour=9 and minute<55; log text incorrectly says “wait until 9:50”. Terminal outcomes are not upgraded later. No signal fill/entry-touch gate precedes its outcome check.

Table covers **every signal**, including pending #31, using bars strictly after generation and no later than recorded resolution (or session close). Values below are first observed threshold samples, not necessarily first true crossings. “None” means no qualifying captured sample, not proof the market never touched the level. Bar IDs allow exact SQL reproduction. All bars lack expiry/key; this qualification applies to every crossing below.

|Signal|Stored outcome|Samples|Sampled min–max|First SL <=|First T1 >=|First T2 >=|
|---|---|---|---|---|---|---|
|1|EXPIRED|18|131.7–166.65|None captured|None captured|None captured|
|2|EXPIRED|17|221.15–321.35|None captured|#3243 09:36:00.213383 ₹317.35|None captured|
|3|LOSS|244|539.1–826.95|#11819 11:06:00.126396 ₹548.75|#3207 09:36:00.182629 ₹826.95|None captured|
|4|EXPIRED|18|690.75–826.95|None captured|None captured|None captured|
|5|EXPIRED|18|106.3–136.95|#3691 09:41:00.077077 ₹120.5|#3383 09:38:00.124629 ₹136.95|None captured|
|6|EXPIRED|17|607.05–636.75|None captured|None captured|None captured|
|7|EXPIRED|17|607.05–636.75|None captured|None captured|None captured|
|8|LOSS|7|107.55–128.1|#4404 09:50:00.074362 ₹114.9|None captured|None captured|
|9|WIN_T1|18|193.0–279.45|None captured|#6101 10:06:00.196250 ₹279.45|None captured|
|10|EXPIRED|15|667.45–712.95|None captured|None captured|None captured|
|11|WIN_T1|4|141.85–151.9|None captured|#6307 10:12:00.211171 ₹149.05|#6307 10:12:00.211171 ₹149.05|
|12|EXPIRED|18|129.1–151.9|None captured|None captured|None captured|
|13|EXPIRED|20|550.15–645.1|None captured|None captured|None captured|
|14|LOSS|19|138.4–186.1|#9505 10:43:00.131318 ₹138.4|None captured|None captured|
|15|LOSS|19|138.4–186.1|#9505 10:43:00.131318 ₹138.4|None captured|None captured|
|16|EXPIRED|20|115.35–131.1|None captured|None captured|None captured|
|17|EXPIRED|19|455.55–513.1|None captured|#10490 10:53:00.127126 ₹513.1|None captured|
|18|EXPIRED|20|622.05–679.35|None captured|None captured|None captured|
|19|LOSS|10|102.2–123.3|#13004 11:18:00.072634 ₹105.5|None captured|None captured|
|20|LOSS|9|468.95–516.1|#13142 11:19:00.123779 ₹468.95|None captured|None captured|
|21|WIN_T2|14|125.7–144.5|None captured|#15657 11:44:00.089197 ₹144.5|None captured|
|22|EXPIRED|20|136.45–170.2|None captured|None captured|None captured|
|23|EXPIRED|19|156.2–236.35|None captured|#17457 12:01:00.150631 ₹236.35|None captured|
|24|EXPIRED|20|136.1–166.05|None captured|None captured|None captured|
|25|WIN_T1|20|160.35–251.6|None captured|#18579 12:12:00.166003 ₹251.6|None captured|
|26|EXPIRED|20|686.7–727.65|None captured|None captured|None captured|
|27|WIN_T1|10|127.25–139.9|None captured|#19635 12:23:00.077402 ₹139.85|None captured|
|28|EXPIRED|19|145.15–194.75|None captured|None captured|None captured|
|29|LOSS|9|121.7–127.25|None captured|None captured|None captured|
|30|WIN_T2|15|430.6–502.7|None captured|#26096 13:26:00.106028 ₹469.6|#26096 13:26:00.106028 ₹469.6|
|31|PENDING|90|133.75–156.5|None captured|None captured|None captured|
|32|WIN_T1|15|109.0–119.25|None captured|#31773 14:22:00.106841 ₹119.25|None captured|
|33|EXPIRED|20|112.35–121.95|None captured|None captured|None captured|

Key discrepancies: canonical #3 has T1 before SL in captured data, but stores LOSS; supporting EXPIRED #2, #5, #17 and #23 have captured T1 observations. #5 also crossed below SL during the opening-loss suppression window. #11 has captured T2 but stores WIN_T1. These are **G — OUTCOME_ACCOUNTING_DEFECT / sampled-path loss** relative to “hit”/“not reached” descriptions. They follow the implemented polling rules; no new strategy rule or correction is imposed. A captured price beyond a level proves more than equality-touch at that sample, but intervening path, executable bid and fill remain unknown.

## 11. Outcome/Exit Provenance

Every persisted outcome below includes exit, P&L, failure_reason, resolution time and note. Intraday winners use sampled cache LTP, losses substitute SL, and P&L uses `(entry_lo + entry_hi)/2` as planned entry. It is not measured execution P&L. Example #3: `(549−669.55)/669.55×100 = −18.0%` rounded; observed 548 would give approximately −18.154%. Difference is deliberate planned-stop accounting, not evidence that 549 traded as an exit.

|Signal|Outcome|Stored exit|Log observed LTP|Exit−observed|P&L %|Failure reason|Resolved IST|Resolution note|
|---|---|---|---|---|---|---|---|---|
|1|EXPIRED|145.3|—|—|4.8|empty|09:50:00.175215|Scalp auto-expired after 19min — T1 not reached in hold window. Exit ₹145 (+4.8%)|
|2|EXPIRED|253.9|—|—|12.6|empty|09:50:00.172407|Scalp auto-expired after 19min — T1 not reached in hold window. Exit ₹254 (+12.6%)|
|3|LOSS|549|548|1|-18|SL_HIT|13:40:00.705921|SL HIT LIVE at 13:40 IST: LTP ₹548 ≤ SL ₹549. P&L: -18.0%|
|4|EXPIRED|752.3|—|—|12.4|empty|09:50:00.164840|Scalp auto-expired after 19min — T1 not reached in hold window. Exit ₹752 (+12.4%)|
|5|EXPIRED|126.2|—|—|-1.7|empty|09:55:00.253382|Scalp auto-expired after 19min — T1 not reached in hold window. Exit ₹126 (-1.7%)|
|6|EXPIRED|612.9|—|—|-3.8|empty|10:00:00.110148|Scalp auto-expired after 19min — T1 not reached in hold window. Exit ₹613 (-3.8%)|
|7|EXPIRED|612.9|—|—|-3.8|empty|10:00:00.103370|Scalp auto-expired after 19min — T1 not reached in hold window. Exit ₹613 (-3.8%)|
|8|LOSS|121.7|107.55|14.15|-5|SL_HIT|09:55:00.119619|SL HIT LIVE at 09:55 IST: LTP ₹108 ≤ SL ₹122. P&L: -5.0%|
|9|WIN_T1|279.4|279.45|-0.05|40.6|empty|10:10:00.106877|T1 HIT LIVE at 10:10 IST: LTP ₹279 ≥ T1 ₹268. P&L: +40.6%|
|10|EXPIRED|657|—|—|-3.1|empty|10:25:00.168116|Scalp auto-expired after 19min — T1 not reached in hold window. Exit ₹657 (-3.1%)|
|11|WIN_T1|147|147|0|7|empty|10:15:00.107132|T1 HIT LIVE at 10:15 IST: LTP ₹147 ≥ T1 ₹144. P&L: +7.0%|
|12|EXPIRED|132.2|—|—|-11.4|empty|10:30:00.454458|Scalp auto-expired after 17min — T1 not reached in hold window. Exit ₹132 (-11.4%)|
|13|EXPIRED|550.1|—|—|-14.7|empty|10:35:00.200653|Scalp auto-expired after 19min — T1 not reached in hold window. Exit ₹550 (-14.7%)|
|14|LOSS|143.2|142.5|0.7|-20|SL_HIT|10:45:00.118907|SL HIT LIVE at 10:45 IST: LTP ₹142 ≤ SL ₹143. P&L: -20.0%|
|15|LOSS|143.2|142.5|0.7|-20|SL_HIT|10:45:00.113118|SL HIT LIVE at 10:45 IST: LTP ₹142 ≤ SL ₹143. P&L: -20.0%|
|16|EXPIRED|116.4|—|—|-4.8|empty|10:55:00.311572|Scalp auto-expired after 19min — T1 not reached in hold window. Exit ₹116 (-4.8%)|
|17|EXPIRED|507.8|—|—|6.6|empty|10:55:00.143083|Scalp auto-expired after 19min — T1 not reached in hold window. Exit ₹508 (+6.6%)|
|18|EXPIRED|622|—|—|-7.9|empty|11:00:00.252203|Scalp auto-expired after 19min — T1 not reached in hold window. Exit ₹622 (-7.9%)|
|19|LOSS|110.7|102.2|8.5|-6|SL_HIT|11:20:00.157628|SL HIT LIVE at 11:20 IST: LTP ₹102 ≤ SL ₹111. P&L: -6.0%|
|20|LOSS|473.8|470|3.8|-6|SL_HIT|11:20:00.152419|SL HIT LIVE at 11:20 IST: LTP ₹470 ≤ SL ₹474. P&L: -6.0%|
|21|WIN_T2|147.6|147.6|0|12.9|empty|11:45:00.087322|T2 HIT LIVE at 11:45 IST: LTP ₹148 ≥ T2 ₹146. P&L: +12.9%|
|22|EXPIRED|170.2|—|—|26.8|empty|12:00:00.245912|Scalp auto-expired after 19min — T1 not reached in hold window. Exit ₹170 (+26.8%)|
|23|EXPIRED|216.8|—|—|30.8|empty|12:05:00.102842|Scalp auto-expired after 19min — T1 not reached in hold window. Exit ₹217 (+30.8%)|
|24|EXPIRED|160.9|—|—|15|empty|12:20:00.184411|Scalp auto-expired after 19min — T1 not reached in hold window. Exit ₹161 (+15.0%)|
|25|WIN_T1|240.7|240.65|0.05|38.1|empty|12:20:00.179206|T1 HIT LIVE at 12:20 IST: LTP ₹241 ≥ T1 ₹235. P&L: +38.1%|
|26|EXPIRED|686.7|—|—|-1.2|empty|12:30:01.391056|Scalp auto-expired after 19min — T1 not reached in hold window. Exit ₹687 (-1.2%)|
|27|WIN_T1|137.9|137.9|0|5.8|empty|12:25:00.076540|T1 HIT LIVE at 12:25 IST: LTP ₹138 ≥ T1 ₹137. P&L: +5.8%|
|28|EXPIRED|160.6|—|—|-4|empty|12:55:00.103905|Scalp auto-expired after 19min — T1 not reached in hold window. Exit ₹161 (-4.0%)|
|29|LOSS|118.6|118.2|0.4|-5|SL_HIT|13:05:00.117668|SL HIT LIVE at 13:05 IST: LTP ₹118 ≤ SL ₹119. P&L: -5.0%|
|30|WIN_T2|502.7|502.7|0|15.9|empty|13:30:01.352836|T2 HIT LIVE at 13:30 IST: LTP ₹503 ≥ T2 ₹468. P&L: +15.9%|
|31|PENDING|—|—|—|—|empty|—|empty|
|32|WIN_T1|118|118|0|5|empty|14:25:00.161495|T1 HIT LIVE at 14:25 IST: LTP ₹118 ≥ T1 ₹118. P&L: +5.0%|
|33|EXPIRED|112.3|—|—|-11|empty|15:00:01.103779|Scalp auto-expired after 19min — T1 not reached in hold window. Exit ₹112 (-11.0%)|

Paper execution telemetry (separate accounting population). `received_at` is empty for all recorded cache exits; age measures cache refresh age, not broker trade age. All populated trigger quotes are FRESH_CACHE/upstox. A missing telemetry row is not classified as live. Closed-at timestamps are lifecycle timestamps, not broker execution times.

|Trade|Lot/quantity|SL/target|Status/reason|Closed IST|Exit|Trigger LTP|Trigger key|Age s|Gross P&L ₹|
|---|---|---|---|---|---|---|---|---|---|
|1|65/650|107.88/165.72|CLOSED/TARGET|10:06:00.238633|170|170|NSE_FO\|56983|17.58|22847.5|
|2|65/65|126.32/165.72|CLOSED/TARGET|10:06:00.167322|170|170|NSE_FO\|56983|17.485|786.5|
|3|65/65|121.68/205.34|CLOSED/SL|10:42:00.336769|121.15|121.15|NSE_FO\|56985|13.75|-2011.75|
|4|65/65|144.49/159.71|CLOSED/SL|10:18:00.217948|141.8|141.8|NSE_FO\|56985|20.659|-669.5|
|5|65/65|146.36/256.13|CLOSED/SL|10:43:00.241342|142.4|142.4|NSE_FO\|56983|7.079|-2635.75|
|6|65/65|142.72/249.76|CLOSED/SL|10:43:00.214195|142.4|142.4|NSE_FO\|56983|7.051|-2340|
|7|65/65|140.36/155.14|CLOSED/SL|10:20:00.381295|137.8|137.8|NSE_FO\|56985|8.201|-646.75|
|8|65/65|118.2/199.46|CLOSED/SL|10:43:00.183280|115.5|115.5|NSE_FO\|56985|7.022|-2096.25|
|9|65/65|136.56/238.98|CLOSED/SL|11:02:00.153523|134.35|134.35|NSE_FO\|56983|17.832|-2362.75|
|10|65/65|112.76/190.28|CLOSED/SL|11:01:00.144503|111.05|111.05|NSE_FO\|56985|2.073|-1943.5|
|11|65/65|133.9/148|CLOSED/SL|10:24:00.139978|131.5|131.5|NSE_FO\|56985|4.901|-614.25|
|12|65/65|95.68/167.44|CLOSED/SL|11:07:00.131184|93.4|93.4|NSE_FO\|56985|8.111|-1703|
|13|65/65|112.56/128.13|CLOSED/SL|11:15:00.147705|112.2|112.2|NSE_FO\|56981|21.892|-490.75|
|14|65/65|118.16/134.5|CLOSED/TARGET|11:33:00.068271|134.7|134.7|NSE_FO\|56983|1.852|585|
|15|65/65|109.16/191.03|CLOSED/TARGET|12:08:00.125469|192.1|192.1|NSE_FO\|56983|17.655|3617.25|
|16|65/65|115.76/195.34|CLOSED/TIMESTOP|13:05:00.854983|146.8|146.8|NSE_FO\|56985|3.782|136.5|
|17|65/65|122.26/135.13|CLOSED/TARGET|12:23:00.124624|139.85|139.85|NSE_FO\|56995|9.405|724.75|
|18|65/65|119.41/131.99|CLOSED/SL|13:05:00.142895|118.2|118.2|NSE_FO\|56995|3.667|-487.5|
|19|65/65|102.98/185.36|OPEN/|—|—|—|missing|—|0|
|20|65/65|109.25/120.75|CLOSED/SL|14:17:00.063075|109|109|NSE_FO\|56985|16.024|-390|
|21|65/65|97.16/163.96|CLOSED/TIMESTOP|15:26:01.132598|119.7|119.7|NSE_FO\|56985|6.544|-113.75|
|22|65/65|109.16/196.49|OPEN/|—|—|—|missing|—|0|
|23|65/65|93.04/157|CLOSED/EOD|15:28:00.146775|118.75|—|missing|—|159.25|
|24|65/65|116.44/203.77|CLOSED/EOD|15:28:00.121764|148.25|—|missing|—|175.5|
|25|65/65|110.48/122.12|CLOSED/EOD|15:28:00.094351|118.75|—|missing|—|159.25|

Recomputing signal P&L from the rounded stored exit produces 0.1-percentage-point differences for #1 (4.7 vs 4.8), #5 (−1.6 vs −1.7), #9 (40.5 vs 40.6), #12 (−11.3 vs −11.4), and #25 (38.2 vs 38.1). The code calculates P&L from the unrounded accepted LTP, then rounds exit_price separately to one decimal. Logs independently retain 279.45 for #9 and 240.65 for #25. This is a precision/representation limitation, not evidence of a separate arithmetic defect; full trigger precision is unavailable for the other three expired rows.

The paper rows’ SL/targets differ from source absolute levels because quick_execute rescales them from the fill using submitted percentages. Closed trade P&L is an execution-ledger quantity and may include partial booking; it must not replace TradeSignal percentage statistics. TradeMemory duplicates source trade identity but also has blank instrument_token; it does not recover missing entry contract identity.

## 12. Expired Signal Analysis

18 supporting signals are EXPIRED. Rule: after the live T2/T1/SL sampling pass, every still-PENDING SCALP row aged >=15 minutes expires; it does not use `valid_until`. Five-minute cadence means most today expire just under 20 minutes after creation, and #12 at about 18 minutes. The stored note truncates minutes while the log rounds them, explaining “19min” note versus “20min” log. The canonical signal’s 22-minute valid_until is **not** a terminal timeout in this task: #3 remains pending until 13:40.

All 18 expired rows have stored exit and P&L, so a price was available to the expiration helper; its freshness, broker time and full identity are not recorded or validated. EXPIRED can include positive or negative P&L. Exact continuous survival between SL/targets is unprovable. For #2/#5/#17/#23, captured T1 samples contradict the blanket note “T1 not reached in hold window”. #5 also has recorded opening-range SL-skip logs and a later recovery. This is not a reason to convert all EXPIRED rows to LOSS.

NIGHTPLAN #31 is MAIN and remains PENDING today. Existing EOD path treats NIGHTPLAN as a next-trading-day hold (`accounts/tasks.py:316` and `_overnight_close`), while the scalp timeout does not apply. No timeout defect inferred merely from this pending row.

## 13. Option Chain Consistency

No screenshot image was supplied with this request or identified as today's screenshot evidence; pixels and selected browser expiry cannot be audited. No live page was requested because GET handlers can compute/cache/persist data and initiate provider work.

Persisted MarketState options mostly carry NIFTY 22-SEP, SENSEX 17-SEP, BANKNIFTY 29-SEP. SENSEX rolls to 24-SEP in the late snapshot after the close; `data_cache.py:398` explicitly rolls expiring chains after close. An after-close chain cannot retrospectively prove a signal-time contract. Candidate instrument table mappings agree with the calendar for today's signal strikes.

Static defect risk: optionchain/views.py:438 selects a pending TREND row without a stored expiry, then builds buyer_setup using browser `selected_expiry` (:490). Therefore a user selecting a different expiry can combine a plan’s old premium levels with another expiry’s displayed quote. **K — UI_BACKEND_CONTRACT_DEFECT (code-path exposure); actual UI_BACKEND_CONTRACT_MISMATCH today remains unproven.** The old dte_val-before-assignment defect from the prior report is not reproduced by current source: it is assigned before buyer_setup here.

## 14. Liquidity/Stop Observation

Data available: minute OrderFlowBar (41,752 rows), approximately five-minute OI snapshots (32,658), minute MarketState (1,128), 6,036 PredictionSnapshots, and partial opening candles (26 MarketRecords). OI concentration/change and cumulative volume can be inspected. Orderflow delta/CVD is an **estimate from cumulative-volume differences and LTP-versus-bid/ask heuristics** (`traps/cvd_engine.py:120–179`), not exchange aggressor-tagged trade tape. OrderFlowBar “REAL_LIVE” means provider-sourced cache accepted by capture, not a broker tick timestamp.

For #3, snapshot #48 has CE OI wall 57500, PE OI wall 56000, max pain 57200; snapshot #2185 at strike 56300 records CE OI 227100 / PE OI 262410 and CE volume 240180 / PE volume 255870. Five minutes later #2582 CE OI 211440 (−15660), PE OI 272400 (+9990), CE volume 386670, PE volume 397920. OI LTP columns are broken and are excluded from premium analysis.

Classification: **PROBABLE_LIQUIDITY_ZONE** applies only as a cautious description of recorded OI concentrations/engine opening levels. Price later exceeds BANKNIFTY’s logged opening high and returns below it, but there is insufficient exact-contract/tick/candle chronology to certify a sweep, rejection or acceptance at a specific stop pool. Canonical contemporaneous MSE sweep is null, events empty, prior highs/lows absent: **INSUFFICIENT_DATA** for institutional stops or a canonical sweep claim. Existing MSE labels/events are retained in the timeline as engine observations, never converted into certainty that institutional stops were present. No SLI implemented.

## 15. Infrastructure Correlation

- WS broker feed repeatedly fails to import `websocket`; session circuit-breaker logs contain 376 “No index has a fresh WS heartbeat” events (09:15–15:30 inclusive). REST-fed cache/capture continues between stalls; browser WebSockets are not proof the broker WS feed works.
- Celery has 37 text matches for `database is locked`, including repeated traceback lines. These are not 37 independent incidents. Examples: 09:24 orchestrator; 09:30 NIFTY compute; 09:50 SENSEX orchestrator; repeated midday failures; 15:45 daily_pnl_snapshot failure. They demonstrate lost/failed calculations and reporting, not proof of which counterfactual signals would have passed.
- 09:48–09:49 and 10:08–10:12 have index-dependent capture gaps/stale warnings. At 10:10 generation fails closed for all indices, yet #9 outcome resolves. No causal claim that every missed signal is due to these outages.
- Daphne log begins a server startup at 10:25:43, corroborating a mid-session process start. Cause/operator unknown. The audit did not restart it. FastAPI log records successful startup, /health 200, and browser stream connections; timestamps are absent on many lines, so full session availability is not proven.
- No `database disk image is malformed` text found in today's inspected celery/django logs; reads used here succeeded. No integrity check or repair was run. Yesterday’s corruption is neither assumed to persist nor declared repaired.
- Redis uptime at approximately 18:40 was 45,513 s (~12.64 h), consistent with a morning start; no current `liveprice:*` keys. Historical Redis freshness remains unavailable.

The persisted capture ledger itself is inconsistent with actual minute coverage. Code uses `datetime.combine(..., tzinfo=IST)` with a pytz zone, which uses Kolkata’s historical +05:53 offset instead of +05:30. A standalone datetime/pytz check (no application import) reproduced `2026-09-17T09:15:00+05:53`. It also generates 376 inclusive minute labels but declares 375 expected minutes. Stored first-capture 09:05 and last-capture 15:07 match a shifted window; its late-session gaps are not evidence the producer actually stopped at 15:07.

|Index|Ledger observed|Ledger missing|Ledger %|Observed actual [09:15,15:30)|Actual missing minutes|Ledger gaps|
|---|---|---|---|---|---|---|
|NIFTY|357|18|95.2|369|09:48,09:49,10:08,10:09,10:10,10:11|[{"start": "09:48", "end": "09:49"}, {"start": "10:08", "end": "10:11"}, {"start": "15:08", "end": "15:30"}]|
|SENSEX|358|17|95.47|370|09:48,09:49,10:09,10:10,10:11|[{"start": "09:48", "end": "09:49"}, {"start": "10:09", "end": "10:11"}, {"start": "15:08", "end": "15:30"}]|
|BANKNIFTY|357|18|95.2|369|09:48,09:49,10:09,10:10,10:11,10:12|[{"start": "09:48", "end": "09:49"}, {"start": "10:09", "end": "10:12"}, {"start": "15:08", "end": "15:30"}]|

The right-hand recomputation uses the stated 375-minute window, not a new data freshness threshold. This is A — DATA_QUALITY_DEFECT in the coverage ledger. At 15:30 itself additional captures exist and are excluded from this half-open count consistently.

## 16. Complete Timeline

Chronological evidence timeline combines every generated signal, every recorded signal resolution, all paper creations/closures, changes in stored MSE classification/narrative, first captured level crossings before signal resolution, and distinct relevant infrastructure logs. Repeated identical WS heartbeat failures are summarized as the 09:15–15:30 interval rather than 376 duplicate lines. “MSE” denotes existing labels; “insufficient” is a fallback, not an inferred regime. Events below are observation times, not invented true crossing times.

|IST|Type|Event|
|---|---|---|
|09:15:00.000000|Session|09:15 opening boundary; first WS heartbeat failure 09:15:00.149. See opening spot table.|
|09:15:00.199945|MSE|NIFTY: REVERSAL; state #1; sampled spot 23195.25|
|09:15:00.402805|MSE|SENSEX: REVERSAL; state #2; sampled spot 74182.62|
|09:15:00.702969|MSE|BANKNIFTY: BULLISH; state #3; sampled spot 56126.6|
|09:17:00.065198|MSE|NIFTY: RANGE (insufficient-data fallback); state #7; sampled spot 23220.6|
|09:17:00.368765|MSE|SENSEX: RANGE (insufficient-data fallback); state #8; sampled spot 74288.66|
|09:17:00.670320|MSE|BANKNIFTY: RANGE (insufficient-data fallback); state #9; sampled spot 56224.25|
|09:20:00.111000|Log|celery.log:310: MSE OR captured NIFTY: H=23255.7 L=23195.1|
|09:20:00.113000|Log|celery.log:311: MSE OR captured BANKNIFTY: H=56271.4 L=56080.1|
|09:24:00.128000|Log|celery.log:445: Orchestrator [NIFTY] failed: database is locked|
|09:25:00.346000|Log|celery.log:479: MSE OR captured NIFTY: H=23267.7 L=23195.1|
|09:25:00.674000|Log|celery.log:499: MSE OR captured BANKNIFTY: H=56328.7 L=56080.1|
|09:25:40.058584|Paper entry|Trade #1 WAR_ROOM_TICKET:SMARTMONEY @ 134.85|
|09:30:00.308000|Log|celery.log:637: MSE OR captured NIFTY: H=23267.7 L=23195.1|
|09:30:00.557000|Log|celery.log:640: ❌ NIFTY compute failed: database is locked|
|09:30:00.597000|Log|celery.log:641: MSE OR captured BANKNIFTY: H=56328.7 L=56080.1|
|09:30:03.918276|Signal|#1 SUPPORTING SMARTMONEY NIFTY 23250 CE conf 80|
|09:30:05.001200|Signal|#2 SUPPORTING SMARTMONEY SENSEX 74300 CE conf 80|
|09:30:05.668279|Signal|#3 CANONICAL TREND BANKNIFTY 56300 CE conf 65|
|09:30:05.669000|Log|celery.log:683: Signal saved: BANKNIFTY CE [HIGH] score=65 VIX=13.2 grade=B|
|09:30:05.703000|Log|celery.log:684: paper_trade_signal: venkatachalapathi1111 insufficient vbal (12348 < 20086) skip|
|09:30:05.703000|Log|celery.log:685: paper_trade_signal: 0 paper trades created for BANKNIFTY 56300CE|
|09:30:05.827000|Log|celery.log:686: [FAST] No instrument key for BANKNIFTY 56300 CE|
|09:30:06.396565|Signal|#4 SUPPORTING SMARTMONEY BANKNIFTY 56300 CE conf 80|
|09:30:07.735000|Guard contamination|SENSEX canonical skipped on pending SMARTMONEY #2; celery.log:690|
|09:30:10.469000|Log|celery.log:692: Instrument cache refreshed via API: 2384 records|
|09:30:10.478000|Log|celery.log:693: [BUYER GUARD] BANKNIFTY 56300CE blocked for all users: event blackout: US Fed FOMC Decision — Sep 2026 today — no fresh auto entries on HIGH-impact event days|
|09:30:10.483000|Log|celery.log:695: [WS-TRIGGER] Armed: BANKNIFTY 56300CE entry=642.80-662.08|
|09:30:10.483000|Log|celery.log:696: [WS-TRIGGER] Armed for BANKNIFTY 56300CE zone 642.80-662.08|
|09:33:25.394409|Paper entry|Trade #2 WAR_ROOM_AUTO:SMARTMONEY:1 @ 157.9|
|09:35:01.997047|Signal|#5 SUPPORTING SCALP NIFTY 23300 CE conf 50|
|09:36:00.182629|Captured level|Signal #3 first sampled target1 condition: ₹826.95, OrderFlowBar #3207; partial identity|
|09:36:00.213383|Captured level|Signal #2 first sampled target1 condition: ₹317.35, OrderFlowBar #3243; partial identity|
|09:38:00.124629|Captured level|Signal #5 first sampled target1 condition: ₹136.95, OrderFlowBar #3383; partial identity|
|09:40:01.985010|Signal|#6 SUPPORTING SCALP BANKNIFTY 56500 CE conf 60|
|09:40:02.804788|Signal|#7 SUPPORTING VOLPROFILE BANKNIFTY 56500 CE conf 65|
|09:41:00.077077|Captured level|Signal #5 first sampled stop_loss condition: ₹120.5, OrderFlowBar #3691; partial identity|
|09:45:00.136000|Log|celery.log:1174: Opening-range SL skip: NIFTY CE LTP ₹110 ≤ SL ₹122 (wait until 9:50)|
|09:46:25.329874|Signal|#8 SUPPORTING SCALP NIFTY 23250 PE conf 50|
|09:48:00.077000|Log|celery.log:1277: No genuine LTP for NIFTY 23250 CE — trades marked stale (feed down/stale and no authentic REST quote)|
|09:48:00.085000|Log|celery.log:1278: No genuine LTP for NIFTY 23250 CE — trades marked stale (feed down/stale and no authentic REST quote)|
|09:48:00.098000|Log|celery.log:1279: Orderflow capture skipped for NIFTY — feed 999s old (> ceiling 180.0s)|
|09:48:00.100000|Log|celery.log:1281: Orderflow capture skipped for BANKNIFTY — feed 999s old (> ceiling 180.0s)|
|09:48:00.101000|Log|celery.log:1282: Orderflow capture skipped for SENSEX — feed 999s old (> ceiling 180.0s)|
|09:49:00.103000|Log|celery.log:1314: No genuine LTP for NIFTY 23250 CE — trades marked stale (feed down/stale and no authentic REST quote)|
|09:49:00.110000|Log|celery.log:1316: Orderflow capture skipped for NIFTY — feed 999s old (> ceiling 180.0s)|
|09:49:00.113000|Log|celery.log:1317: No genuine LTP for NIFTY 23250 CE — trades marked stale (feed down/stale and no authentic REST quote)|
|09:49:00.113000|Log|celery.log:1318: Orderflow capture skipped for BANKNIFTY — feed 999s old (> ceiling 180.0s)|
|09:49:00.114000|Log|celery.log:1319: Orderflow capture skipped for SENSEX — feed 999s old (> ceiling 180.0s)|
|09:50:00.074362|Captured level|Signal #8 first sampled stop_loss condition: ₹114.9, OrderFlowBar #4404; partial identity|
|09:50:00.144000|Log|celery.log:1352: Opening-range SL skip: NIFTY PE LTP ₹115 ≤ SL ₹122 (wait until 9:50)|
|09:50:00.150000|Log|celery.log:1353: Opening-range SL skip: NIFTY CE LTP ₹118 ≤ SL ₹122 (wait until 9:50)|
|09:50:00.164840|Outcome|#4 EXPIRED exit 752.3 P&L 12.4%|
|09:50:00.172407|Outcome|#2 EXPIRED exit 253.9 P&L 12.6%|
|09:50:00.175215|Outcome|#1 EXPIRED exit 145.3 P&L 4.8%|
|09:50:00.239000|Log|celery.log:1358: Orchestrator [SENSEX] failed: database is locked|
|09:50:00.643498|MSE|BANKNIFTY: RANGE; state #108; sampled spot 56434.2|
|09:50:02.026315|Signal|#9 SUPPORTING VOLPROFILE SENSEX 74400 CE conf 65|
|09:51:00.072730|MSE|NIFTY: RANGE; state #109; sampled spot 23263.25|
|09:55:00.119619|Outcome|#8 LOSS exit 121.7 P&L -5.0%|
|09:55:00.253382|Outcome|#5 EXPIRED exit 126.2 P&L -1.7%|
|10:00:00.103370|Outcome|#7 EXPIRED exit 612.9 P&L -3.8%|
|10:00:00.110148|Outcome|#6 EXPIRED exit 612.9 P&L -3.8%|
|10:05:02.780890|Signal|#10 SUPPORTING SMARTMONEY BANKNIFTY 56400 CE conf 80|
|10:06:00.167322|Paper close|Trade #2 TARGET @ 170|
|10:06:00.196250|Captured level|Signal #9 first sampled target1 condition: ₹279.45, OrderFlowBar #6101; partial identity|
|10:06:00.238633|Paper close|Trade #1 TARGET @ 170|
|10:06:00.534555|MSE|SENSEX: RANGE; state #155; sampled spot 74541.15|
|10:06:21.358790|Signal|#11 SUPPORTING SCALP NIFTY 23300 CE conf 50|
|10:08:00.097000|Log|celery.log:1980: Orderflow capture skipped for NIFTY — feed 999s old (> ceiling 180.0s)|
|10:09:00.063000|Log|celery.log:2012: Orderflow capture skipped for NIFTY — feed 999s old (> ceiling 180.0s)|
|10:09:00.064000|Log|celery.log:2013: Orderflow capture skipped for BANKNIFTY — feed 999s old (> ceiling 180.0s)|
|10:09:00.067000|Log|celery.log:2014: Orderflow capture skipped for SENSEX — feed 999s old (> ceiling 180.0s)|
|10:10:00.060000|Log|celery.log:2043: generate_trade_signal_for_index: NIFTY cache is 999s old (>2min) — refusing to generate signal on stale data|
|10:10:00.061000|Log|celery.log:2046: generate_trade_signal_for_index: BANKNIFTY cache is 999s old (>2min) — refusing to generate signal on stale data|
|10:10:00.062000|Log|celery.log:2050: generate_trade_signal_for_index: SENSEX cache is 999s old (>2min) — refusing to generate signal on stale data|
|10:10:00.065000|Log|celery.log:2053: Orderflow capture skipped for NIFTY — feed 999s old (> ceiling 180.0s)|
|10:10:00.066000|Log|celery.log:2054: Orderflow capture skipped for BANKNIFTY — feed 999s old (> ceiling 180.0s)|
|10:10:00.066000|Log|celery.log:2055: Orderflow capture skipped for SENSEX — feed 999s old (> ceiling 180.0s)|
|10:10:00.106877|Outcome|#9 WIN_T1 exit 279.4 P&L 40.6%|
|10:11:00.065000|Log|celery.log:2100: Orderflow capture skipped for NIFTY — feed 999s old (> ceiling 180.0s)|
|10:11:00.066000|Log|celery.log:2102: Orderflow capture skipped for BANKNIFTY — feed 999s old (> ceiling 180.0s)|
|10:11:00.067000|Log|celery.log:2103: Orderflow capture skipped for SENSEX — feed 999s old (> ceiling 180.0s)|
|10:12:00.211171|Captured level|Signal #11 first sampled target1 condition: ₹149.05, OrderFlowBar #6307; partial identity|
|10:12:00.211171|Captured level|Signal #11 first sampled target2 condition: ₹149.05, OrderFlowBar #6307; partial identity|
|10:12:00.250000|Log|celery.log:2133: Orderflow capture skipped for BANKNIFTY — feed 999s old (> ceiling 180.0s)|
|10:12:02.442485|Signal|#12 SUPPORTING VOLPROFILE NIFTY 23300 CE conf 65|
|10:12:25.774090|Paper entry|Trade #3 WAR_ROOM_AUTO:VOLPROFILE:12 @ 152.1|
|10:12:25.775509|Paper entry|Trade #4 WAR_ROOM_AUTO:SCALP:11 @ 152.1|
|10:12:25.789878|Paper entry|Trade #5 WAR_ROOM_AUTO:SMARTMONEY:1 @ 182.95|
|10:14:00.303000|Log|celery.log:2197: Orchestrator [NIFTY] failed: database is locked|
|10:14:18.628248|Paper entry|Trade #6 WAR_ROOM_AUTO:SMARTMONEY:1 @ 178.4|
|10:14:18.648353|Paper entry|Trade #7 WAR_ROOM_AUTO:SCALP:11 @ 147.75|
|10:14:18.653973|Paper entry|Trade #8 WAR_ROOM_AUTO:VOLPROFILE:12 @ 147.75|
|10:15:00.107132|Outcome|#11 WIN_T1 exit 147.0 P&L 7.0%|
|10:15:02.827851|Signal|#13 SUPPORTING VOLPROFILE BANKNIFTY 56500 CE conf 65|
|10:18:00.217948|Paper close|Trade #4 SL @ 141.8|
|10:19:17.238391|Paper entry|Trade #9 WAR_ROOM_AUTO:SMARTMONEY:1 @ 170.7|
|10:19:17.240271|Paper entry|Trade #10 WAR_ROOM_AUTO:VOLPROFILE:12 @ 140.95|
|10:19:17.244855|Paper entry|Trade #11 WAR_ROOM_AUTO:SCALP:11 @ 140.95|
|10:20:00.381295|Paper close|Trade #7 SL @ 137.8|
|10:24:00.139978|Paper close|Trade #11 SL @ 131.5|
|10:25:00.168116|Outcome|#10 EXPIRED exit 657.0 P&L -3.1%|
|10:25:01.728238|Signal|#14 SUPPORTING VOLPROFILE SENSEX 74500 CE conf 65|
|10:25:02.144723|Signal|#15 SUPPORTING SMARTMONEY SENSEX 74500 CE conf 80|
|10:25:43.440000|Infrastructure|Daphne starts listening; /tmp/daphne.log:16. Cause unknown.|
|10:27:00.356681|MSE|BANKNIFTY: BEARISH; state #219; sampled spot 56402.8|
|10:30:00.454458|Outcome|#12 EXPIRED exit 132.2 P&L -11.4%|
|10:35:00.200653|Outcome|#13 EXPIRED exit 550.1 P&L -14.7%|
|10:35:01.310756|Signal|#16 SUPPORTING SMARTMONEY NIFTY 23300 CE conf 80|
|10:35:06.192498|Signal|#17 SUPPORTING SCALP BANKNIFTY 56300 PE conf 60|
|10:35:48.863292|Paper entry|Trade #12 WAR_ROOM_AUTO:SMARTMONEY:16 @ 119.6|
|10:40:01.684325|Signal|#18 SUPPORTING SMARTMONEY BANKNIFTY 56300 CE conf 80|
|10:42:00.336769|Paper close|Trade #3 SL @ 121.15|
|10:43:00.131318|Captured level|Signal #14 first sampled stop_loss condition: ₹138.4, OrderFlowBar #9505; partial identity|
|10:43:00.131318|Captured level|Signal #15 first sampled stop_loss condition: ₹138.4, OrderFlowBar #9505; partial identity|
|10:43:00.183280|Paper close|Trade #8 SL @ 115.5|
|10:43:00.214195|Paper close|Trade #6 SL @ 142.4|
|10:43:00.241342|Paper close|Trade #5 SL @ 142.4|
|10:45:00.113118|Outcome|#15 LOSS exit 143.2 P&L -20.0%|
|10:45:00.118907|Outcome|#14 LOSS exit 143.2 P&L -20.0%|
|10:46:00.111000|Log|celery.log:3316: Orchestrator [NIFTY] failed: database is locked|
|10:52:00.164000|Log|celery.log:3515: Orchestrator [NIFTY] failed: database is locked|
|10:53:00.127126|Captured level|Signal #17 first sampled target1 condition: ₹513.1, OrderFlowBar #10490; partial identity|
|10:55:00.143083|Outcome|#17 EXPIRED exit 507.8 P&L 6.6%|
|10:55:00.311572|Outcome|#16 EXPIRED exit 116.4 P&L -4.8%|
|11:00:00.252203|Outcome|#18 EXPIRED exit 622.0 P&L -7.9%|
|11:00:00.952000|Log|celery.log:3811: ❌ SENSEX compute failed: database is locked|
|11:01:00.144503|Paper close|Trade #10 SL @ 111.05|
|11:01:00.729808|MSE|BANKNIFTY: RANGE; state #321; sampled spot 56215.15|
|11:02:00.153523|Paper close|Trade #9 SL @ 134.35|
|11:04:00.139000|Log|celery.log:3924: Orchestrator [NIFTY] failed: database is locked|
|11:04:00.227784|MSE|BANKNIFTY: BEARISH; state #330; sampled spot 56157.1|
|11:06:00.126396|Captured level|Signal #3 first sampled stop_loss condition: ₹548.75, OrderFlowBar #11819; partial identity|
|11:06:00.862177|MSE|BANKNIFTY: RANGE; state #336; sampled spot 56121.75|
|11:07:00.131184|Paper close|Trade #12 SL @ 93.4|
|11:08:00.099000|Log|celery.log:4060: Orchestrator [NIFTY] failed: database is locked|
|11:10:01.920880|Signal|#19 SUPPORTING SCALP NIFTY 23200 PE conf 70|
|11:10:03.435316|Signal|#20 SUPPORTING SCALP BANKNIFTY 56100 PE conf 60|
|11:10:48.821822|Paper entry|Trade #13 WAR_ROOM_AUTO:SCALP:19 @ 119.75|
|11:12:00.295000|Log|celery.log:4205: Orchestrator [SENSEX] failed: database is locked|
|11:14:00.143000|Log|celery.log:4265: Orchestrator [NIFTY] failed: database is locked|
|11:15:00.147705|Paper close|Trade #13 SL @ 112.2|
|11:18:00.072634|Captured level|Signal #19 first sampled stop_loss condition: ₹105.5, OrderFlowBar #13004; partial identity|
|11:19:00.123779|Captured level|Signal #20 first sampled stop_loss condition: ₹468.95, OrderFlowBar #13142; partial identity|
|11:20:00.152419|Outcome|#20 LOSS exit 473.8 P&L -6.0%|
|11:20:00.157628|Outcome|#19 LOSS exit 110.7 P&L -6.0%|
|11:20:00.287000|Log|celery.log:4461: Orchestrator [SENSEX] failed: database is locked|
|11:22:00.447202|MSE|SENSEX: BULLISH; state #383; sampled spot 74342.26|
|11:24:00.481953|MSE|SENSEX: RANGE; state #389; sampled spot 74321.24|
|11:26:00.119000|Log|celery.log:4662: Orchestrator [NIFTY] failed: database is locked|
|11:30:01.435599|Signal|#21 SUPPORTING SCALP NIFTY 23250 CE conf 60|
|11:30:48.681484|Paper entry|Trade #14 WAR_ROOM_AUTO:SCALP:21 @ 125.7|
|11:33:00.068271|Paper close|Trade #14 TARGET @ 134.7|
|11:40:00.982630|Signal|#22 SUPPORTING SMARTMONEY NIFTY 23250 CE conf 80|
|11:40:49.351328|Paper entry|Trade #15 WAR_ROOM_AUTO:SMARTMONEY:22 @ 136.45|
|11:44:00.089197|Captured level|Signal #21 first sampled target1 condition: ₹144.5, OrderFlowBar #15657; partial identity|
|11:44:00.131000|Log|celery.log:5253: Orchestrator [NIFTY] failed: database is locked|
|11:45:00.087322|Outcome|#21 WIN_T2 exit 147.6 P&L 12.9%|
|11:45:01.135229|Signal|#23 SUPPORTING SMARTMONEY SENSEX 74400 CE conf 80|
|11:46:00.583412|MSE|BANKNIFTY: REVERSAL; state #456; sampled spot 56187.25|
|11:47:00.209115|MSE|BANKNIFTY: RANGE; state #459; sampled spot 56172.45|
|11:48:00.693647|MSE|BANKNIFTY: REVERSAL; state #462; sampled spot 56165.7|
|12:00:00.140000|Log|celery.log:5782: Orchestrator [NIFTY] failed: database is locked|
|12:00:00.245912|Outcome|#22 EXPIRED exit 170.2 P&L 26.8%|
|12:00:01.734390|Signal|#24 SUPPORTING VOLPROFILE NIFTY 23300 CE conf 65|
|12:00:05.341877|Signal|#25 SUPPORTING VOLPROFILE SENSEX 74500 CE conf 65|
|12:00:48.561811|Paper entry|Trade #16 WAR_ROOM_AUTO:VOLPROFILE:24 @ 144.7|
|12:01:00.150631|Captured level|Signal #23 first sampled target1 condition: ₹236.35, OrderFlowBar #17457; partial identity|
|12:04:00.110000|Log|celery.log:5926: Orchestrator [NIFTY] failed: database is locked|
|12:05:00.102842|Outcome|#23 EXPIRED exit 216.8 P&L 30.8%|
|12:08:00.125469|Paper close|Trade #15 TARGET @ 192.1|
|12:08:00.135000|Log|celery.log:6068: Orchestrator [NIFTY] failed: database is locked|
|12:10:02.667730|Signal|#26 SUPPORTING SCALP BANKNIFTY 56300 CE conf 50|
|12:12:00.166003|Captured level|Signal #25 first sampled target1 condition: ₹251.6, OrderFlowBar #18579; partial identity|
|12:15:01.157081|Signal|#27 SUPPORTING SCALP NIFTY 23350 CE conf 50|
|12:15:48.608505|Paper entry|Trade #17 WAR_ROOM_AUTO:SCALP:27 @ 128.7|
|12:20:00.179206|Outcome|#25 WIN_T1 exit 240.7 P&L 38.1%|
|12:20:00.184411|Outcome|#24 EXPIRED exit 160.9 P&L 15.0%|
|12:23:00.077402|Captured level|Signal #27 first sampled target1 condition: ₹139.85, OrderFlowBar #19635; partial identity|
|12:23:00.124624|Paper close|Trade #17 TARGET @ 139.85|
|12:25:00.076540|Outcome|#27 WIN_T1 exit 137.9 P&L 5.8%|
|12:30:01.391056|Outcome|#26 EXPIRED exit 686.7 P&L -1.2%|
|12:34:00.125000|Log|celery.log:6961: Orchestrator [NIFTY] failed: database is locked|
|12:35:06.189812|Signal|#28 SUPPORTING VOLPROFILE SENSEX 74600 CE conf 65|
|12:36:00.782054|MSE|BANKNIFTY: RANGE; state #606; sampled spot 56356.85|
|12:50:00.149000|Log|celery.log:7512: Orchestrator [NIFTY] failed: database is locked|
|12:55:00.103905|Outcome|#28 EXPIRED exit 160.6 P&L -4.0%|
|12:55:02.316411|Signal|#29 SUPPORTING SCALP NIFTY 23350 CE conf 50|
|12:55:49.951790|Paper entry|Trade #18 WAR_ROOM_AUTO:SCALP:29 @ 125.7|
|12:56:01.096896|MSE|BANKNIFTY: REVERSAL; state #666; sampled spot 56284.8|
|13:05:00.117668|Outcome|#29 LOSS exit 118.6 P&L -5.0%|
|13:05:00.142895|Paper close|Trade #18 SL @ 118.2|
|13:05:00.854983|Paper close|Trade #16 TIMESTOP @ 146.8|
|13:10:00.125000|Log|celery.log:8194: Orchestrator [NIFTY] failed: database is locked|
|13:15:04.600738|Signal|#30 SUPPORTING SCALP BANKNIFTY 56200 PE conf 50|
|13:20:00.176000|Log|celery.log:8524: Orchestrator [NIFTY] failed: database is locked|
|13:26:00.106028|Captured level|Signal #30 first sampled target1 condition: ₹469.6, OrderFlowBar #26096; partial identity|
|13:26:00.106028|Captured level|Signal #30 first sampled target2 condition: ₹469.6, OrderFlowBar #26096; partial identity|
|13:30:01.352836|Outcome|#30 WIN_T2 exit 502.7 P&L 15.9%|
|13:32:00.099000|Log|celery.log:8923: Orchestrator [NIFTY] failed: database is locked|
|13:40:00.705921|Outcome|#3 LOSS exit 549.0 P&L -18.0%|
|13:50:00.970000|Log|celery.log:9523: Orchestrator [NIFTY] failed: database is locked|
|13:51:00.550352|MSE|SENSEX: BULLISH; state #830; sampled spot 74371.03|
|13:51:00.871527|MSE|BANKNIFTY: RANGE; state #831; sampled spot 56094.25|
|13:52:00.245863|MSE|SENSEX: RANGE; state #833; sampled spot 74373.31|
|13:52:00.305982|MSE|BANKNIFTY: REVERSAL; state #834; sampled spot 56103.4|
|13:53:00.169978|MSE|SENSEX: BULLISH; state #836; sampled spot 74376.37|
|13:53:00.356406|MSE|BANKNIFTY: RANGE; state #837; sampled spot 56115.45|
|13:54:00.200036|MSE|SENSEX: RANGE; state #839; sampled spot 74362.7|
|14:00:05.178908|Signal|#31 SUPPORTING NIGHTPLAN NIFTY 23250 CE conf 66|
|14:00:48.678144|Paper entry|Trade #19 WAR_ROOM_AUTO:NIGHTPLAN:31 @ 137.3|
|14:03:00.167766|MSE|SENSEX: RANGE (insufficient-data fallback); state #866; sampled spot 74362.27|
|14:03:00.354978|MSE|BANKNIFTY: RANGE (insufficient-data fallback); state #867; sampled spot 56097.1|
|14:04:02.448647|MSE|SENSEX: RANGE; state #869; sampled spot 74358.21|
|14:04:05.064324|MSE|BANKNIFTY: RANGE; state #870; sampled spot 56100.4|
|14:08:00.060483|MSE|NIFTY: RANGE (insufficient-data fallback); state #880; sampled spot 23279.1|
|14:09:00.106469|MSE|NIFTY: RANGE; state #883; sampled spot 23280.7|
|14:10:00.247000|Log|celery.log:10155: Orchestrator [NIFTY] failed: database is locked|
|14:10:10.519982|Signal|#32 SUPPORTING SCALP NIFTY 23300 CE conf 50|
|14:11:00.235662|MSE|BANKNIFTY: RANGE (insufficient-data fallback); state #891; sampled spot 56141.6|
|14:11:00.438258|Paper entry|Trade #20 WAR_ROOM_AUTO:SCALP:32 @ 115|
|14:12:01.780101|MSE|BANKNIFTY: RANGE; state #894; sampled spot 56137.0|
|14:14:00.129216|MSE|NIFTY: RANGE (insufficient-data fallback); state #898; sampled spot 23279.2|
|14:14:08.211738|MSE|SENSEX: RANGE (insufficient-data fallback); state #899; sampled spot 74405.78|
|14:14:16.290218|MSE|BANKNIFTY: RANGE (insufficient-data fallback); state #900; sampled spot 56134.6|
|14:15:00.080033|MSE|NIFTY: RANGE; state #901; sampled spot 23280.1|
|14:15:00.596601|MSE|SENSEX: RANGE; state #902; sampled spot 74407.78|
|14:15:03.409431|MSE|BANKNIFTY: RANGE; state #903; sampled spot 56126.25|
|14:17:00.027248|MSE|NIFTY: RANGE (insufficient-data fallback); state #907; sampled spot 23272.5|
|14:17:00.063075|Paper close|Trade #20 SL @ 109|
|14:17:00.114317|MSE|SENSEX: RANGE (insufficient-data fallback); state #908; sampled spot 74387.24|
|14:17:00.172018|MSE|BANKNIFTY: RANGE (insufficient-data fallback); state #909; sampled spot 56103.95|
|14:18:00.075924|MSE|NIFTY: RANGE; state #910; sampled spot 23272.65|
|14:18:00.699466|MSE|SENSEX: RANGE; state #911; sampled spot 74380.92|
|14:18:01.134738|MSE|BANKNIFTY: RANGE; state #912; sampled spot 56104.75|
|14:22:00.106841|Captured level|Signal #32 first sampled target1 condition: ₹119.25, OrderFlowBar #31773; partial identity|
|14:25:00.161495|Outcome|#32 WIN_T1 exit 118.0 P&L 5.0%|
|14:28:00.145000|Log|celery.log:10766: Orchestrator [NIFTY] failed: database is locked|
|14:30:00.088716|MSE|NIFTY: RANGE (insufficient-data fallback); state #946; sampled spot 23282.05|
|14:31:00.108635|MSE|NIFTY: RANGE; state #949; sampled spot 23280.15|
|14:34:00.133000|Log|celery.log:10966: Orchestrator [NIFTY] failed: database is locked|
|14:38:00.064574|MSE|NIFTY: BULLISH; state #970; sampled spot 23306.95|
|14:39:00.082047|MSE|NIFTY: RANGE; state #973; sampled spot 23300.5|
|14:40:00.217584|MSE|NIFTY: BULLISH; state #976; sampled spot 23306.25|
|14:40:02.373253|Signal|#33 SUPPORTING VOLPROFILE NIFTY 23300 CE conf 65|
|14:40:48.525133|Paper entry|Trade #21 WAR_ROOM_AUTO:VOLPROFILE:33 @ 121.45|
|14:41:00.100364|MSE|NIFTY: RANGE; state #979; sampled spot 23295.95|
|14:42:00.083011|MSE|NIFTY: BULLISH; state #982; sampled spot 23297.65|
|14:43:00.077130|MSE|NIFTY: RANGE; state #985; sampled spot 23291.1|
|14:44:00.123000|Log|celery.log:11298: Orchestrator [NIFTY] failed: database is locked|
|14:51:00.165716|MSE|SENSEX: REVERSAL; state #1010; sampled spot 74460.5|
|14:51:00.221802|MSE|BANKNIFTY: REVERSAL; state #1011; sampled spot 56104.35|
|14:52:00.108000|Log|celery.log:11569: Orchestrator [NIFTY] failed: database is locked|
|14:53:00.628753|MSE|SENSEX: BULLISH; state #1016; sampled spot 74457.72|
|14:54:00.192000|Log|celery.log:11632: Orchestrator [SENSEX] failed: database is locked|
|14:56:00.687989|MSE|SENSEX: RANGE; state #1025; sampled spot 74427.57|
|15:00:01.103779|Outcome|#33 EXPIRED exit 112.3 P&L -11.0%|
|15:01:00.094993|MSE|NIFTY: REVERSAL; state #1039; sampled spot 23286.8|
|15:02:00.089307|MSE|NIFTY: RANGE; state #1042; sampled spot 23290.05|
|15:03:00.080239|MSE|NIFTY: REVERSAL; state #1045; sampled spot 23289.05|
|15:04:00.635234|MSE|SENSEX: BULLISH; state #1049; sampled spot 74397.71|
|15:06:00.276523|MSE|SENSEX: RANGE; state #1055; sampled spot 74391.55|
|15:10:00.225000|Log|celery.log:12159: Orchestrator [NIFTY] failed: database is locked|
|15:16:00.073340|MSE|NIFTY: RANGE; state #1084; sampled spot 23294.35|
|15:16:00.584875|MSE|SENSEX: REVERSAL; state #1085; sampled spot 74414.23|
|15:16:01.067210|MSE|BANKNIFTY: RANGE; state #1086; sampled spot 56137.45|
|15:18:00.079395|MSE|NIFTY: REVERSAL; state #1090; sampled spot 23294.35|
|15:18:00.295000|Log|celery.log:12434: Orchestrator [SENSEX] failed: database is locked|
|15:19:00.082985|MSE|NIFTY: RANGE; state #1093; sampled spot 23294.35|
|15:20:00.137000|Log|celery.log:12493: Orchestrator [NIFTY] failed: database is locked|
|15:23:52.969517|Paper entry|Trade #22 WAR_ROOM_AUTO:NIGHTPLAN:31 @ 145.55|
|15:23:52.997788|Paper entry|Trade #23 WAR_ROOM_AUTO:VOLPROFILE:33 @ 116.3|
|15:23:53.009050|Paper entry|Trade #24 WAR_ROOM_AUTO:SMARTMONEY:22 @ 145.55|
|15:23:53.027411|Paper entry|Trade #25 WAR_ROOM_AUTO:SCALP:32 @ 116.3|
|15:26:01.132598|Paper close|Trade #21 TIMESTOP @ 119.7|
|15:26:01.208599|MSE|BANKNIFTY: REVERSAL; state #1116; sampled spot 56137.45|
|15:28:00.094351|Paper close|Trade #25 EOD @ 118.75|
|15:28:00.121764|Paper close|Trade #24 EOD @ 148.25|
|15:28:00.146775|Paper close|Trade #23 EOD @ 118.75|
|15:30:00.000000|Session|15:30 close boundary; see sampled spot table. Broker close auction prices not available.|
|15:30:00.203000|Log|celery.log:12832: Orchestrator [SENSEX] failed: database is locked|
|15:45:00.100000|Log|celery.log:12927: Celery task failed: autotrade.daily_pnl_snapshot [26665b70-1f94-44a6-919c-52718654dc7b] — OperationalError: database is locked|
|15:45:00.100000|Log|celery.log:12928: Task autotrade.daily_pnl_snapshot[26665b70-1f94-44a6-919c-52718654dc7b] raised unexpected: OperationalError('database is locked')|

## 17. Root-Cause Matrix

| ID | Class | Finding | Evidence level / scope |
|---|---|---|---|
| F1 | G OUTCOME_ACCOUNTING_DEFECT | Five-minute current-quote resolver misses captured T1/T2 history; canonical #3 LOSS despite earlier sampled T1; EXPIRED #2/#5/#17/#23 with sampled T1 | Confirmed system-record discrepancy; full contract proof incomplete |
| F2 | G OUTCOME_ACCOUNTING_DEFECT | LOSS exit/P&L uses planned SL, not observed trigger LTP | Confirmed #3 and supporting loss rows; intentional implementation semantics, misleading if called actual execution |
| F3 | B QUOTE_FRESHNESS_DEFECT | Resolver accepts cache during stale generation rejection (#9) | Same worker/log sequence; exact broker timestamp absent |
| F4 | B QUOTE_FRESHNESS_DEFECT | FRESH payload labels exceed observer’s own 90 s limit | State #161/#162, 131.802–135.492 s; FRESHNESS_SEMANTICS_DEFECT |
| F5 | F EXECUTION_TELEMETRY_DEFECT | Signal/paper entry/buyer_setup do not preserve full identity, timestamps or entry provenance | Schema + all 25 paper rows; mismatch itself unproven |
| F6 | D SIGNAL_TIMING_DEFECT | Resolved/expired source rows reused and outside-entry paper fills | Tables in §§7/9; endpoint and UI source |
| F7 | H SUPPORTING_SIGNAL_DUPLICATION | Near-simultaneous setup overlap plus repeated source-ID paper entries | #6/#7, #14/#15, #3/#4; #1 repeated fills. Does not prove same computation |
| F8 | I CANONICAL_POPULATION_CONTAMINATION | Supporting rows participate in canonical dedup/cooldown/ladder queries | Actual SENSEX #2 suppression and source predicates; not headline P&L mixing |
| F9 | I CANONICAL_POPULATION_CONTAMINATION | MAIN-only all-index summaries include supporting NIGHTPLAN | Query exposure, actual pending #31 qualifies; no resolved impact today |
| F10 | A DATA_QUALITY_DEFECT | OISnapshot premiums zero due to wrong cache keys | 32,658 rows and oi_flow.py:87–88 |
| F11 | A DATA_QUALITY_DEFECT | Coverage ledger shifted session window / inconsistent denominator | Stored ledger vs actual capture timestamps; session_coverage.py |
| F12 | J INFRASTRUCTURE_DEFECT | Missing websocket dependency, no WS heartbeat, feed stalls, DB locks | Direct logs; exact missing counterfactual signals unknown |
| F13 | A DATA_QUALITY_DEFECT | MarketState mixes payload times, defaults unavailable structure to RANGE, partial daily candles | State #48, MSE default, MarketRecords; not proof of a wrong trading decision |
| F14 | K UI_BACKEND_CONTRACT_DEFECT | UI-selected expiry can be combined with expiry-less canonical plan | Static route exposed; actual screenshot mismatch BLOCKED_NEEDS_EVIDENCE |
| — | C INSTRUMENT_IDENTITY_DEFECT | No proven mismatched exact contract recovered | INSTRUMENT_IDENTITY_MISMATCH not asserted merely from missing identity |
| — | E SIGNAL_LOGIC_DEFECT | No demonstrated defect in scoring formula/threshold/strike rule | Full calculation evidence insufficient; no strategy changes proposed |
| — | L NO_DEFECT_OBSERVED | Signal Log canonical performance filtering; calendar-consistent contextual expiries; paper task refuses unaffordable canonical fill | Limited positive findings, not whole-pipeline certification |

## 18. Recommended Fixes — Future Work Only

1. Preserve the immutable full contract identity and quote timestamps/provenance at signal, buyer_setup, entry and exit; link the exact calculation/snapshot and trade to the signal ID. Reconcile existing evidence before proposing a schema change.
2. Investigate why the resolver ignores captured price-path evidence and bypasses freshness checks. Agree on outcome accounting semantics before changing behavior; keep planned-stop return distinct from observed quote and actual-fill return.
3. Review canonical guard population predicates and residual MAIN summaries against the existing TREND population contract. Preserve signal precedence unless separately authorized.
4. Investigate repeated source-ID paper execution and absent source validity/entry-zone validation. Use existing entry/timeout rules; do not invent thresholds or silently change execution in this audit.
5. Correct provenance/coverage collection defects in a separately approved implementation: OI cache-field names, timezone construction, missing timestamps and wrapper-versus-payload freshness.
6. Investigate environment dependency failure and lock contention using a separate operational plan. No SQLite repair, service restart, dependency installation or migration is authorized/performed by this report.
7. Capture read-only UI evidence showing selected expiry alongside the immutable signal identity before declaring a UI contract mismatch.

These are investigation/remediation targets, not code changes or strategy optimization. No SL/T1/T2, confidence, strike, expiry, freshness threshold or precedence change was made.

## 19. Evidence

Database access used Python standard-library sqlite3 with URI `mode=ro`, `PRAGMA query_only=ON`, SELECT queries only; the signal/trade extraction used one read transaction. No Django setup was invoked, avoiding startup feed threads and write-on-read views. Other table reads were taken sequentially after close, not represented as one global atomic snapshot. Existing logs were read without truncation or modification. No integrity check, checkpoint, vacuum, migration or repair was run.

Evidence locations and reproducible keys:

- `accounts_tradesignal`: IDs 1–33, all dated 2026-09-17 IST; complete field tables above.
- `autotrade_autotrade`: IDs 1–25; all paper_trade=1, all entry instrument_token empty. Entry-source provenance and expiry absent.
- `mbie_historicalmarketstate`: 1,128 rows, 376/index. #48 is the nearest canonical snapshot; #161/#162 show freshness semantics mismatch. The serializer is an observer, not a canonical calculation trace.
- `traps_orderflowbar`: 41,752 rows; precise bar IDs in §§9–10. No expiry/key/broker timestamp; timestamp is capture time.
- `traps_oisnapshot`: 32,658 rows; all paired LTP fields zero. #2185/#2582 document canonical spot/OI context.
- `prediction_snapshots`: 6,036 rows; independent prediction engine, not conflated with TradeSignal. `marketdata_marketsnapshot`: zero today. `marketdata_signallifecycleevent`: zero today. `marketdata_smartmoneysnapshot`: zero today. `marketdata_tradeeventlog`: one NIFTY confidence event.
- `marketdata_marketrecord`: 26 rows for today; incomplete early-session candles, not full-day structure authority. `marketdata_indexconfig`: zero rows at extraction; defaults/cached instrument lots are not historical DB config proof.
- `autotrade_upstoxinstrumentcache`: 2,384 mappings, including #805; refreshed after canonical generation. `traps_capturesession`: three ledger rows, with verified window/count discrepancy.
- `mbie_tradememory`: 23 rows today, does not repair blank entry contract identity.
- `logs/celery.log`: timestamped calculation, direct-REST summary, guard, feed and outcome evidence. Key lines 637–696, 1174, 1352–1356, 2043–2062, 9199; exact events cited in timeline.
- `logs/django.log`: broker WS dependency failure and duplicate application logging; do not double-count same events across files. `/tmp/daphne.log`: current process start 10:25:43. `logs/fastapi.log`: startup, health and browser streams, limited timestamp attribution.
- `logs/signal_audit.log`: decision/guard observations, not a complete persisted-signal trace. No screenshot artifact or archived exact broker tick stream available in inspected evidence.

Primary query shape:

```sql
SELECT * FROM accounts_tradesignal
WHERE generated_at >= '2026-09-16 18:30:00'
  AND generated_at <  '2026-09-17 18:30:00'
ORDER BY generated_at;
```

Report validation checked all 20 required sections, 33 signals, 25 paper rows, population totals, source-ID joins, stored-P&L arithmetic/rounding, and source-file fingerprints. Application tests were not run because this audit made no application changes and must not start write-capable application code. Git status at completion contains the same 11 pre-existing modified files and two pre-existing untracked files, plus this report.

Every contract/tick assertion was checked against the schema’s limitations. No after-close quote is substituted for a historical broker quote. A source string such as upstox/REAL_LIVE is not sufficient freshness proof.

Canonical raw persisted fields (UTC timestamps, no reconstructed fields):

```json
{
  "id": 3,
  "index": "BANKNIFTY",
  "direction": "CE",
  "confidence": "HIGH",
  "confidence_score": 65,
  "spot": 56305.5,
  "atm": 56300,
  "strike": 56300,
  "entry_lo": 642.8,
  "entry_hi": 696.3,
  "target1": 790.1,
  "target2": 886.5,
  "stop_loss": 549.0,
  "sniper_bias": "",
  "sniper_score": 0.0,
  "reversal_bias": "",
  "reversal_score": 0.0,
  "pattern_type": "Tradable Setup",
  "pattern_score": 65.0,
  "pcr": 0.87,
  "vix": 13.2,
  "reason": "The setup favors CE buyers today. VIX 13.2 is low — premiums are cheap and IV crush risk is minimal for buyers. 7 bullish signal(s) align. Enter on a dip to the entry zone, not by chasing the current price.",
  "is_premium": 1,
  "is_sent_telegram": 0,
  "generated_at": "2026-09-17 04:00:05.668279",
  "valid_until": "2026-09-17 04:22:05.667693",
  "exit_price": 549.0,
  "outcome": "LOSS",
  "pnl_pct": -18.0,
  "trap_type": "",
  "failure_reason": "SL_HIT",
  "event_risk": "",
  "resolution_note": "SL HIT LIVE at 13:40 IST: LTP ₹548 ≤ SL ₹549. P&L: -18.0%",
  "resolved_at": "2026-09-17 08:10:00.705921",
  "signal_type": "MAIN",
  "strategy_source": "TREND"
}
```

Source fingerprints at report generation (SHA-256; source inspected includes existing WIP, not assumed identical to every running process’s loaded code):

|Source file|SHA-256|
|---|---|
|accounts/models.py|0d74584ff1cd8b676779b410c43edc2cce58e8e8f7b7cfcff2cd5bf042922e2a|
|accounts/signal_engine.py|0fad458ad9e2220c4e2e5a7e5258de8ca6bf51e42cc5fbfa8c4d79277f72f93b|
|accounts/tasks.py|465891dab6c0b31abb6b18e84987a79a365cb7a7cf22ca9ccac98574419571ec|
|accounts/views.py|f7ca90c2a043a658c7d88b68143b0ad6321a866120a419c912250d484a9c5c9e|
|autotrade/models.py|bbd12fac7f7570485fac82d51234b3bb6d77985ea4715f73296173fea3a1b30e|
|autotrade/api_views.py|432ad3c7a6d09c264fe930f60e3539523ce540ce6b4b4672193a009a285f2554|
|autotrade/tasks.py|cd951b5a961393a0df25e0126dce75ddb719a13e03293bc2e8dca78482ff7802|
|autotrade/services/instrument_lookup.py|d8ab5ef58d74918cedc769daa9c519ec748f5afbcfe70ffcd2de2dcc5c5c52fc|
|marketdata/master_signal_engine.py|ff821efb34bfb04200de12511027ca5c1bb2a5fb7b7d3d5055fcae0768d2b003|
|marketdata/secondary_signal_tasks.py|5a5dac384ba016e30ec47793d132261d9b8eeb75110ccda806b3185115554489|
|marketdata/buyer_setup.py|3c182e7022504e86ac81320cb4ecc98ebce5c9cdf334f81ff416d032368125fc|
|marketdata/expiry_calendar.py|15066436015a7009b2635745351443ff7933e10616fe5d39130dd3f4914027d0|
|marketdata/views.py|d9a235f00e3e90986df60f0689c239fc9ee82995ff037afff97fa0f3bba7a819|
|marketdata/templates/marketdata/unified_setup.html|6c88bcd81bb529ef78494caee684c66de97369077a51620f43aae70891f10b22|
|optionchain/data_cache.py|5d85a1c53f1fbfa64743796edc5d724d614947319d2397b51dc81866ef8dd759|
|optionchain/live_ticks.py|d7efea262f301c9df6a67d99ddbb07fed679ac1bda200c3661c24988c5d42f5f|
|optionchain/views.py|74368a6ec4b55c394d8d41701590108f75dc78ab6805a4e6b4db6567eb5cc7c3|
|mbie/state.py|f3fb43f1fe420e87b0745a7b84a76d0bd5d9f15ec5ef81f36f0bd5232e020f89|
|traps/cvd_engine.py|27968140602fdc7b85102e022e29f520b11e1d1e8718fdc55a5b73c0eadbf2ac|
|traps/oi_flow.py|7fb12db16cb1324926852492668c7fabd011a3694182057a9dcd522085c8ba9c|
|traps/session_coverage.py|6a53da8100361a2437ccd0915843a3d77e0fe387baa67550a1d0e8c68a246075|

## 20. Final Status

**FOUND_MULTIPLE_DEFECTS**

The system’s own records demonstrate accounting, freshness, telemetry, timing, supporting-population interference, collection and infrastructure defects. Canonical #3 had a plausible near-generation cached premium and calendar-consistent expiry context, but its complete calculation/contract/quote chain cannot be proved. Its recorded LOSS ignores an earlier captured T1 observation. There was no canonical paper fill to validate.

**BLOCKED_NEEDS_EVIDENCE** applies specifically to exact signal-to-buyer_setup-to-execution-to-exit contract equality, archived direct/Redis quote timestamps, same-contract premium comparisons, complete market microstructure, screenshots and exact fill-time quote ages. No proven wrong instrument or new strategy diagnosis is invented to fill those gaps.

**No fixes performed. No broker calls made by this audit. No DB writes or repairs. No service restarts. Existing WIP preserved.**
