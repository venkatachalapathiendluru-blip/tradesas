"""Guard: every hard-coded lot-size map must agree with IndexConfig defaults.

~30 modules still carry their own {"NIFTY": 65, ...} dict (legacy). They all
match today; when NSE changes a lot size this test lists every copy to update
(or, better, switch to marketdata.models.get_index_config)."""
import pathlib
import re

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
SKIP = ("venv", "tests", "migrations", "node_modules", "staticfiles", "frontend")
PAIR = re.compile(r'"(NIFTY|BANKNIFTY|SENSEX)"\s*:\s*(\d+)')
LOTLINE = re.compile(r"lot", re.I)


@pytest.mark.django_db
def test_hardcoded_lot_maps_match_index_config():
    from marketdata.models import get_index_config

    want = {i: int(get_index_config(i)["lot_size"]) for i in ("NIFTY", "BANKNIFTY", "SENSEX")}
    bad = []
    for path in ROOT.rglob("*.py"):
        if any(part in SKIP for part in path.relative_to(ROOT).parts):
            continue
        for n, line in enumerate(path.read_text(errors="ignore").splitlines(), 1):
            if not LOTLINE.search(line):
                continue
            pairs = PAIR.findall(line)
            if len(pairs) < 3:      # only full {NIFTY, BANKNIFTY, SENSEX} lot maps
                continue
            for idx, val in pairs:
                if int(val) != want[idx]:
                    bad.append(f"{path.relative_to(ROOT)}:{n} {idx}={val} (IndexConfig {want[idx]})")
    assert not bad, "lot sizes out of sync:\n" + "\n".join(bad)
