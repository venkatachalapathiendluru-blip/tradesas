"""News AI Intelligence — plain-language explanation of stored news articles.

INFORMATIONAL ONLY.  This package explains what a news article says and what it
might mean for markets.  It is **not** a signal engine, it never produces a
TradeSignal, and it never touches order placement, AutoTrade, SmartAlert or
copy trading.  Modules here must not import any broker, execution or signal
module — a test enforces that boundary.

Pipeline:  stored article -> background Celery task -> NVIDIA (via the shared
``mbie.ai`` gateway) -> ``NewsAIBriefing`` row -> existing News page.

``marketdata.news_ai.service`` is imported lazily (it touches the ORM) so that
``config`` / ``prompts`` / ``schemas`` stay import-cheap for tests and tools.
"""

from marketdata.news_ai import config, prompts, schemas  # noqa: F401

__all__ = ["config", "prompts", "schemas"]
