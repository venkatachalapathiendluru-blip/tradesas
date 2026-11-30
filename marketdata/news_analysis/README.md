# News analysis foundation (shadow mode)

This package is deliberately separate from `marketdata.news_engine` and every
trading/execution consumer. Nothing schedules it or calls it implicitly.

## Entry point

```python
from marketdata.news_analysis.service import new_news_analysis

result = new_news_analysis(article_mapping, persist=True)
```

Input is a mapping with a title and optional provider/source/url/content/summary,
published_at and ingestion metadata. `persist=True` stores provenance, an
explicitly `UNCLUSTERED` singleton event, one shadow analysis and one
unavailable index slot for each of NIFTY, SENSEX and BANKNIFTY. Exact same
provider + URL/content hashes return the existing analysis rather than creating
additional event impact. Title-only similarity is not used for deduplication.

The initial result intentionally has unknown article tone, importance, source
class, confidence, index direction/impact, option support and market reaction.
Only exact hashes and elapsed timestamp age are measured. Timestamp age does
not imply a freshness bucket. A valid externally supplied extraction may be
stored as `LLM` provenance after strict schema and exact-quote validation; its
self-reported confidence is retained only inside the raw extraction and is not
used as analysis confidence.

## Configuration and versions

Version identifiers live in `config.py`. `NewsAnalysisConfiguration` stores a
versioned JSON document. The foundation configuration is status `TBD`; mapping,
source-reliability values, decay, importance, clustering thresholds,
confidence calibration and option-support eligibility are `None`. Those
values must not be filled with implicit code defaults.

## Stored comparison

`build_shadow_comparison()` and `persist_shadow_comparison()` preserve legacy
and shadow values side by side. They compare article tone only when both sides
are known and direction-compatible. Numeric legacy impact and categorical
importance are shown separately because they are different dimensions.

## Rollout boundary

This is storage and extraction infrastructure only. Do not import this package
from `accounts.signal_engine`, `marketdata.master_signal_engine`,
`marketdata.execution_engine`, `marketdata.news_predict_engine`, Telegram,
autotrade, optionchain, or any broker/execution module. No BUY/SELL, strike,
premium, stop, target, confidence probability, historical performance or
market-reaction inference is produced here.
