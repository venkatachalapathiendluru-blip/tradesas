"""
mbie.temporal — Temporal Market Intelligence Layer for TradeAssist Pro
Phase 2 Implementation: Read-only temporal context and change detection

This module provides temporal intelligence capabilities without interfering
with real-time trading execution. It builds on existing MarketState snapshots
to provide:
- State change detection (T-1 to T)
- Temporal event sequencing
- Episode tracking
- Trap temporal context
- Historical context preparation

All components are read-only and independent from broker execution paths.
"""