"""
CAI Phase-1 hardening guard — architecture-level import safety.

The CAI layer may READ canonical evidence (TradeSignal, TradeMemory rows,
market snapshots) and reason over it.  It must never gain a path that can
execute or write trades.

This guard is a light static scan of every module under ``cai/``: it fails if
any module ever imports the broker-execution / write-layer packages.

It is NOT a runtime import firewall — the explicit allowed-import seams are
enforced by review.  This test exists to prevent accidental future expansion
of the CAI surface.
"""
import pathlib
import re

import pytest

_TESTS_DIR = pathlib.Path(__file__).resolve().parent
_CAI_DIR = _TESTS_DIR.parent / "cai"

# Execution / write-layer of the trading system.  Any of these inside cai/
# would give the "AI improvement" layer a path to place/cancel orders, run the
# execution engine, or write to the TradeMemory ledger.
_FORBIDDEN_MODULE_PREFIXES = (
    "autotrade",                  # whole execution engine (services/tasks/models)
    "optionchain.upstox",         # token-bearing Upstox broker adapter
    "mbie.trade_memory.services", # TradeMemory WRITE path (create_*)
)

# Symbol-level belt-and-braces: even via aliasing/star-imports, these must
# never resolve inside cai/.
_FORBIDDEN_ORDER_SYMBOLS = (
    "execute_auto_trade",
    "place_order",
    "place_sl_order",
    "cancel_order",
    "cancel_all",
    "eod_close_all",
    "create_trade_memory_from_execution",
)


def test_cai_must_not_import_broker_execution_or_write_modules():
    violations = []

    for py_file in sorted(_CAI_DIR.glob("*.py")):
        if py_file.name.startswith("_"):
            continue
        src = py_file.read_text(encoding="utf-8")

        for lineno, raw in enumerate(src.splitlines(), start=1):
            stripped = raw.lstrip()
            if stripped.startswith(("import ", "from ")):
                targets = _module_targets(stripped)
                for module in targets:
                    for prefix in _FORBIDDEN_MODULE_PREFIXES:
                        if module == prefix or module.startswith(prefix + "."):
                            violations.append(
                                f"{py_file.name}:{lineno}: imports wanted-prefix {module!r} ({prefix})"
                            )

        for lineno, raw in enumerate(src.splitlines(), start=1):
            for sym in _FORBIDDEN_ORDER_SYMBOLS:
                if re.search(rf"\b{sym}\b", raw):
                    violations.append(
                        f"{py_file.name}:{lineno}: references order/write symbol {sym!r}"
                    )

    assert not violations, (
        "cai/ must never import broker execution or trade-write modules:\n"
        + "\n".join(violations)
    )


def _module_targets(stripped_line: str) -> list[str]:
    """First-level dotted module(s) named by an import/from statement."""
    if stripped_line.startswith("from "):
        head = stripped_line[5:].strip()
        module = head.split()[0].rstrip(",")
        return [module] if module else []
    # import a, b.c  /  import a as x
    head = stripped_line[len("import "):].strip()
    return [part.split()[0].rstrip(".") for part in head.split(",") if part.strip()]