"""No template may load Tailwind from cdn.tailwindcss.com.

The Tailwind Play CDN host no longer resolves, so any template that still
references it renders completely unstyled. Three templates hit this
(/autotrade/broker-setup/, /option-reversals/listing/, and the orphaned
option_reversal/reversal_list.html) and now use locally compiled CSS instead:

  marketdata/static/marketdata/css/pages.css      <- tailwind.pages.config.js
  option_reversal/static/option_reversal/css/reversal.css
                                                   <- tailwind.reversal.config.js

This test is the tripwire: it greps template source, so it also catches a CDN
tag reintroduced inside a conditional or a template no view renders yet.
"""
import pathlib
import re

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
# Skip build output and vendored assets — only first-party templates matter.
SKIP_DIRS = {"node_modules", "staticfiles", ".git", "venv", "frontend", "dist"}


def _templates():
    for path in ROOT.rglob("*.html"):
        if any(part in SKIP_DIRS for part in path.relative_to(ROOT).parts):
            continue
        yield path


def _strip_comments(text):
    """Drop HTML (`<!-- -->`) and Django (`{# #}`) comments before scanning.

    Needed because the fixed templates carry a comment explaining *why* the CDN
    is gone — searching raw text would match that explanation and silently
    disable the check for the whole file.
    """
    text = re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL)
    text = re.sub(r"{#.*?#}", "", text, flags=re.DOTALL)
    # Django `{# #}` is single-line only; multi-line notes use {% comment %}.
    text = re.sub(r"{%\s*comment\s*%}.*?{%\s*endcomment\s*%}", "", text, flags=re.DOTALL)
    return text


def test_no_template_loads_dead_tailwind_cdn():
    offenders = []
    for path in _templates():
        body = _strip_comments(path.read_text(encoding="utf-8", errors="ignore"))
        if "cdn.tailwindcss.com" in body:
            offenders.append(str(path.relative_to(ROOT)))
    assert not offenders, (
        "These templates load the retired Tailwind Play CDN and will render "
        f"unstyled: {offenders}"
    )


@pytest.mark.parametrize(
    "css_path",
    [
        "marketdata/static/marketdata/css/pages.css",
        "option_reversal/static/option_reversal/css/reversal.css",
    ],
)
def test_local_tailwind_bundles_exist_and_are_nontrivial(css_path):
    target = ROOT / css_path
    assert target.exists(), f"{css_path} missing — rebuild the Tailwind bundle"
    assert target.stat().st_size > 5000, f"{css_path} looks empty/stale"
