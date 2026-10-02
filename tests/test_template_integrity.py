"""Static integrity guards for the Django template layer.

These cover three failure classes that no existing test caught:

1. Templates that fail to COMPILE — most often because a filter or tag does not
   exist. Django's stock filters have no `split` (that is Jinja), and a bogus
   filter only raises at parse time, i.e. when that specific view is hit. Real
   example: marketdata/vpie_card.html used both `|split` and `|dictkey`, so
   /marketdata/vpie/card/ returned a 500 TemplateSyntaxError.

2. `<style>`/`<script>` nested inside an UNTERMINATED start tag. Browsers
   recover by inventing attribute names and dumping the block as visible text,
   so the CSS silently never applies and the DOM is mangled from that point.
   Real example: marketdata/templates/marketdata/night_plan.html had

       <div id="np-root"
       <style>.np-chip{...}</style>
        style="flex-direction:column;">

   which is why /marketdata/swing-brief/ rendered unstyled.

3. Nothing about actual URLs here — see tests/test_url_smoke.py for that.
"""
import pathlib
import re

import pytest
from django.template import TemplateSyntaxError
from django.template.loader import get_template

ROOT = pathlib.Path(__file__).resolve().parent.parent
SKIP_DIRS = {"node_modules", "staticfiles", ".git", "venv", "frontend", "dist"}
# 1.3MB scraped third-party artifact, not a first-party template.
SKIP_FILES = {"groww_option_chain.html"}


def _first_party_templates():
    for path in sorted(ROOT.rglob("*.html")):
        rel = path.relative_to(ROOT)
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        if rel.name in SKIP_FILES:
            continue
        yield path


def _django_name(path):
    """Map a file on disk to the dotted name get_template() expects."""
    parts = path.relative_to(ROOT).parts
    try:
        i = parts.index("templates")
    except ValueError:
        return None
    return "/".join(parts[i + 1:])


def _blank_django_tags(src):
    """Replace {% %}, {# #}, {{ }} with spaces, preserving offsets/line numbers.

    Multi-line Django tags otherwise make it impossible to tell whether a `<`
    starts a tag or is just text, and comparing by index keeps error line
    numbers pointing at the real file.
    """
    src = re.sub(r"\{%.*?%\}", " ", src, flags=re.DOTALL)
    src = re.sub(r"\{#.*?#\}", " ", src, flags=re.DOTALL)
    src = re.sub(r"\{\{.*?\}\}", " ", src, flags=re.DOTALL)
    return src


def test_no_template_is_nested_inside_an_unterminated_start_tag():
    offenders = []
    for path in _first_party_templates():
        src = path.read_text(encoding="utf-8", errors="ignore")
        flat = _blank_django_tags(src)
        for match in re.finditer(r"<(style|script)\b", flat):
            start = match.start()
            opener = flat.rfind("<", 0, start)
            if opener == -1:
                continue  # nothing open before this block — normal
            if ">" in flat[opener:start]:
                continue  # enclosing start tag was properly closed
            line = src[:start].count("\n") + 1
            offenders.append(f"{path.relative_to(ROOT)}:{line} <{match.group(1)}>")
    assert not offenders, (
        "These <style>/<script> blocks sit inside an unclosed start tag, so the "
        f"browser dumps them as text instead of applying them: {offenders}"
    )


TEMPLATES = [p for p in _first_party_templates() if _django_name(p)]


def test_all_templates_compile():
    failures = []
    for path in TEMPLATES:
        try:
            get_template(_django_name(path))
        except TemplateSyntaxError as exc:
            first = str(exc).strip().splitlines()
            failures.append(f"{path.relative_to(ROOT)}: {first[0] if first else exc}")
        except Exception as exc:  # noqa: BLE001 - report anything loader-side
            failures.append(f"{path.relative_to(ROOT)}: {type(exc).__name__}: {exc}")
    assert not failures, "Templates that fail to compile:\n  " + "\n  ".join(failures)


def test_template_inventory_is_not_silently_empty():
    """If the glob logic breaks, tests 1 and 2 would vacuously pass."""
    assert len(TEMPLATES) > 100, f"only found {len(TEMPLATES)} templates — glob broke?"


@pytest.mark.parametrize(
    "url_path",
    [
        # The two pages that actually regressed in production.
        "/marketdata/swing-brief/",
        "/marketdata/vpie/card/",
    ],
)
def test_regression_pages_render(url_path, client, django_user_model):
    """Smoke-render the exact URLs that regressed, as a logged-in superuser."""
    user = django_user_model.objects.create_user(
        username="template_integrity_admin",
        email="template_integrity@example.com",
        password="pw-for-tests-only",
        is_staff=True,
        is_superuser=True,
    )
    client.force_login(user)
    response = client.get(url_path)
    assert response.status_code == 200, f"{url_path} -> {response.status_code}"
    body = response.content.decode()

    if url_path == "/marketdata/swing-brief/":
        # The storm-chip CSS must be a real <style> sibling of the div. When it
        # was nested inside the start tag the browser emitted the rules as
        # visible text and .np-chip/.np-storm never applied.
        assert '<div id="np-root" style=' in body, (
            "np-root start tag is malformed — a <style> block is nested inside it"
        )
        assert "<style>\n.np-chip{" in body, "np-chip CSS block was not emitted"
    else:
        # The old template's session-tab loop used `|split`, a Jinja filter that
        # does not exist in Django, so this view 500'd at parse time. The tab
        # markup itself is behind the has_data branch (no tick data in tests), so
        # assert the card shell renders — the parse failure is what
        # test_all_templates_compile guards.
        assert 'class="vpie-card' in body
