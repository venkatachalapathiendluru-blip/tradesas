"""Phase 0.5–0.9 static contract tests for the news page.

The live board refresh logic is plain browser JavaScript with no JS test runner
in this project, so these tests pin the contracts by asserting the source
contains the required mechanisms and NOT the known-bad ones. They are
intentionally structural rather than behavioural: they fail when a regression
removes a guard, not when a variable is renamed.

`test_news_page_js_is_syntactically_valid` runs a real parser (`node --check`)
when node is available, so a syntax error cannot ship.
"""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PAGE = ROOT / "marketdata/templates/marketdata/news_page.html"
TABLE = ROOT / "marketdata/templates/marketdata/_news_table.html"
TOAST = ROOT / "marketdata/templates/marketdata/_news_alert_toast.html"


@pytest.fixture(scope="module")
def page_js():
    src = PAGE.read_text()
    blocks = re.findall(r"<script>(.*?)</script>", src, re.S)
    assert blocks, "news_page.html must contain a <script> block"
    return max(blocks, key=len)


@pytest.fixture(scope="module")
def page_src():
    return PAGE.read_text()


# ── 0.5 freshness: deterministic, not a normalised-DOM heuristic ─────────────


def test_freshness_uses_server_timestamp_and_last_markup(page_js):
    assert "newest_ts" in page_js
    assert "lastHtml" in page_js
    assert "lastNewest" in page_js


def test_freshness_does_not_compare_normalised_dom(page_js):
    """The old heuristic compared normalised DOM against raw HTML, which made
    every poll look 'different' and rebuilt the table forever."""
    assert "normalizeHTML" not in page_js
    assert "isNormalized" not in page_js


def test_explicit_refresh_resets_the_last_markup_marker(page_js):
    assert re.search(
        r"if\s*\(\s*refresh\s*\)\s*astState\.lastHtml\s*=\s*null", page_js
    ), "an explicit refresh must clear lastHtml or a forced re-render is dropped"


# ── 0.6 user selection is never clobbered ───────────────────────────────────


def test_live_rerender_defers_while_text_is_selected(page_js):
    assert "getSelection" in page_js
    assert re.search(
        r"if\s*\(\s*!opts\.force\s*&&\s*sel\s*&&\s*sel\.rangeCount\s*&&\s*"
        r"!\s*sel\.isCollapsed[\s\S]{0,200}?\)\s*\{\s*return;",
        page_js,
    ), "a live re-render must be deferred while the user has a text selection"


def test_selection_guard_only_defers_for_the_table_region(page_js):
    """A selection elsewhere on the page must not block the news table."""
    assert "board.contains" in page_js


# ── 0.7 stable DOM identity ─────────────────────────────────────────────────


def test_table_rows_are_keyed_by_dom_key_not_loop_counter():
    src = TABLE.read_text()
    assert "a.dom_key" in src
    assert not re.search(r"forloop\.counter", src), (
        "forloop.counter is positional and changes on filter/page change, so a "
        "cached AI result could be shown against a different article"
    )


def test_dom_key_is_derived_from_url_or_title_not_position():
    from marketdata.views import _news_dom_keys

    keys = _news_dom_keys(
        [
            {"url": "https://example.test/x/1", "title": "A"},
            {"url": "https://example.test/x/1", "title": "B"},
        ]
    )
    assert keys[0]["dom_key"] == keys[1]["dom_key"]


def test_ai_cache_is_keyed_by_dom_key(page_js):
    assert re.search(r"biasCache\[(counter|key)\]", page_js)
    assert "biasCache[counter]" in page_js or "biasCache[key]" in page_js


def test_open_drawer_is_restored_across_a_live_rerender(page_js):
    assert "openKey" in page_js
    assert re.search(
        r"var wasOpen = astState\.openKey;[\s\S]{0,400}?if\s*\(wasOpen\)\s*"
        r"astBiasToggle\(wasOpen,\s*true\)",
        page_js,
    ), "after a live re-render the open AI drawer must be reopened from openKey"


# ── 0.8 pagination / filters / URL state ────────────────────────────────────


def test_pagination_is_pushed_to_the_url(page_js):
    assert "history.pushState" in page_js or "replaceState" in page_js
    assert re.search(r"function astGoPage", page_js)


def test_popstate_is_handled(page_js):
    assert "popstate" in page_js


def test_board_url_preserves_existing_filters(page_js):
    """Filters must survive a page change, so the URL is the source of truth."""
    assert "new URLSearchParams(window.location.search)" in page_js


def test_backend_rejects_unknown_sort_modes():
    import ast

    from marketdata import views

    # Read the function from the file as it is NOW.  inspect.getsource pairs the
    # imported code object's line numbers with the current file, so an edit to
    # views.py after import returns an unrelated line.
    path = Path(views.__file__)
    text = path.read_text()
    node = next(n for n in ast.walk(ast.parse(text))
                if isinstance(n, ast.FunctionDef) and n.name == "news_board_ajax")
    src = ast.get_source_segment(text, node)
    assert 'if sort_mode not in ("impact", "latest")' in src


# ── 0.9 request sequencing / abort / visibility ─────────────────────────────


def test_superseded_requests_are_aborted(page_js):
    assert "AbortController" in page_js
    assert re.search(r"\.abort\(\)", page_js)


def test_responses_are_applied_only_if_still_the_newest(page_js):
    assert re.search(r"seq", page_js)
    assert re.search(r"mySeq\s*!==\s*astState\.seq|astState\.seq\s*!==\s*mySeq", page_js), (
        "a slow page-2 response must not overwrite a fast page-3 one"
    )


def test_polling_pauses_while_the_tab_is_hidden(page_js):
    assert "visibilitychange" in page_js
    assert re.search(r"document\.hidden", page_js)


# ── AI input correctness ────────────────────────────────────────────────────


def test_article_ai_sends_the_summary_not_the_source(page_js):
    m = re.search(r"astOpenArticle\s*=\s*function[^)]*\)", page_js)
    assert m, "astOpenArticle must exist"
    sig = m.group(0)
    assert "summary" in sig
    assert "source" in sig


def test_ai_body_is_fetched_from_the_real_summary(page_js):
    start = page_js.index("astOpenArticle")
    body = page_js[start:start + 2200]
    assert "JSON.stringify({headline: title, summary: articleText})" in body


# ── Phase 3 honesty labels ──────────────────────────────────────────────────


def test_primary_score_is_labelled_as_the_primary_score(page_src):
    assert "PRIMARY NEWS SCORE" in page_src


def test_ai_panel_is_labelled_advisory():
    assert "advisory only" in TABLE.read_text()
    assert "AI Article Analysis" in TABLE.read_text()


def test_provenance_line_renders_unknown_when_unavailable(page_js):
    assert "astProvenanceText" in page_js
    assert "'method: ' + (p.method || 'UNKNOWN')" in page_js
    assert "'provider: ' + p.provider" in page_js
    assert "'provider: UNKNOWN'" in page_js


def test_both_alert_paths_are_scope_labelled():
    page = PAGE.read_text()
    toast = TOAST.read_text()
    assert "page view only, not the site-wide alert" in page
    assert "Site-Wide Alert" in toast
    assert "High-Impact Story" in page


# ── counts use separate denominators ────────────────────────────────────────


def test_three_counts_are_rendered_separately(page_js):
    assert re.search(r"astRenderCounts\(\s*d\.sentiment\s*,\s*d\.market_total\s*,\s*d\.high_impact_total\s*\)", page_js)


def test_subtitle_reports_market_relevant_and_high_impact_separately(page_js):
    assert "d.market_total" in page_js
    assert "d.high_impact_total" in page_js


# ── the JavaScript must actually parse ──────────────────────────────────────


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_news_page_js_is_syntactically_valid(page_js, tmp_path):
    clean = re.sub(r"\{%.*?%\}", "null", page_js, flags=re.S)
    clean = re.sub(r"\{\{.*?\}\}", "null", clean, flags=re.S)
    path = tmp_path / "news_page.js"
    path.write_text(clean)
    proc = subprocess.run(
        ["node", "--check", str(path)], capture_output=True, text=True
    )
    assert proc.returncode == 0, proc.stderr


# ── no raw dict leakage in the News templates ───────────────────────────────


@pytest.mark.parametrize(
    "path", [PAGE, TABLE, TOAST], ids=lambda p: p.name
)
def test_templates_never_render_a_bare_context_object(path):
    """`{{ some_dict }}` prints a raw Python repr into the page."""
    src = path.read_text()
    bare = set(re.findall(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}", src))
    allowed = {
        "csrf_token", "cat", "cnt", "item", "keyword", "last_updated",
        "category_filter", "sentiment_filter", "news_state", "total_articles",
        "market_relevant_count", "high_impact_count", "positive_count",
        "negative_count", "neutral_count",
    }
    assert bare <= allowed, f"raw object(s) rendered: {sorted(bare - allowed)}"
