# TRADEASSIST PRO — P3.3 P1 NEWS API SECURITY FIX REPORT

**Date:** 2026-09-21  
**Repository:** `/home/venkat/trade/trading_assistant`  
**Target:** `marketdata/views.py` → `news_api()`  
**Status:** ✅ COMPLETE — ALL TESTS PASS

---

## 1. BEFORE STATE

**File:** `marketdata/views.py` line 3786

```python
def news_api(request):
    """JSON endpoint for news intelligence bundle."""
    try:
        from marketdata.news_engine import get_news_intelligence
        force = request.GET.get("refresh") == "1"
        bundle = get_news_intelligence(force=force)
        return JsonResponse({...})
    except Exception as e:
        return JsonResponse({"ok": False, "error": str(e)})
```

- **No authentication decorator** — endpoint publicly accessible at `/marketdata/api/news/`
- `@login_required` already imported at line 47: `from django.contrib.auth.decorators import login_required`
- 38 other views in the same file use `@login_required` — established project convention
- `update_news()` (line 3822) uses `@csrf_exempt @require_POST @login_required` for POST refresh

---

## 2. EXACT FILE CHANGED

**File:** `/home/venkat/trade/marketdata/views.py`  
**Change:** Added `@login_required` decorator to `news_api()` at line 3786

```diff
+@login_required
 def news_api(request):
     """JSON endpoint for news intelligence bundle."""
```

**Lines affected:** +1 (decorator only — no logic changes)

---

## 3. EXACT SECURITY CHANGE

- **Decorator added:** `@login_required` (Django built-in, from `django.contrib.auth.decorators`)
- **Protection scope:** All HTTP methods on `/marketdata/api/news/` including `?refresh=1` parameter
- **Behavior:** Unauthenticated requests → 302 redirect to `/login/?next=/marketdata/api/news/`
- **No new imports** — `@login_required` already imported at top of file
- **No CSRF changes** — GET endpoint; CSRF not applicable
- **No REST Framework changes** — plain Django view, consistent with 38 other `@login_required` views

---

## 4. AUTHENTICATION BEHAVIOR (VERIFIED)

| Scenario | HTTP Status | Response |
|----------|-------------|----------|
| Unauthenticated GET `/marketdata/api/news/` | **302** | Redirect to `/login/?next=/marketdata/api/news/` |
| Authenticated GET `/marketdata/api/news/` | **200** | JSON response (`ok: true` or `ok: false, error: ...`) |
| Unauthenticated GET `/marketdata/api/news/?refresh=1` | **302** | Redirect to `/login/?next=/marketdata/api/news/?refresh=1` |
| Authenticated GET `/marketdata/api/news/?refresh=1` | **200** | JSON response (forced refresh) |
| AJAX unauthenticated (X-Requested-With: XMLHttpRequest) | **302** | Redirect (Django default convention preserved) |

**Convention note:** Django's `@login_required` redirects to `LOGIN_URL` (`/login/`) for all requests by default. The 401-for-AJAX behavior requires `raise_exception=True` or specific middleware — not used elsewhere in this repo. **Preserved existing convention.**

---

## 5. TESTS EXECUTED

**Test file:** `tests/test_api_auth.py` — Added `TestNewsApiAuthentication` class (5 tests)

```bash
venv/bin/pytest tests/test_api_auth.py -v
```

### Results: 23 passed, 2 warnings (0 failures)

| Test | Result |
|------|--------|
| `test_unauthenticated_get_redirects` | ✅ PASSED |
| `test_authenticated_get_returns_json` | ✅ PASSED |
| `test_unauthenticated_refresh_redirects` | ✅ PASSED |
| `test_authenticated_refresh_gets_data` | ✅ PASSED |
| `test_ajax_unauthenticated_also_redirects` | ✅ PASSED |
| Existing `TestAPIKeyAuthentication` (6 tests) | ✅ PASSED |
| Existing `TestAPITokenModel` (6 tests) | ✅ PASSED |
| Existing `TestAPIKeyRateThrottle` (1 test) | ✅ PASSED |
| Existing `TestAPIKeyManagementViews` (3 tests) | ✅ PASSED |

### Regression tests (unrelated suites) — ALL PASSED

| Test Suite | Tests | Result |
|------------|-------|--------|
| `test_signal_authority_fixes.py` | 8 | ✅ PASSED |
| `test_trade_readiness.py` | 112 | ✅ PASSED |
| `test_cai_ui.py` | 11 | ✅ PASSED |
| `test_market_hours.py` | 8 | ✅ PASSED |

---

## 6. EXISTING CALLERS INSPECTED

| Caller | Type | Impact | Mitigation |
|--------|------|--------|------------|
| `marketdata/templates/marketdata/base_trading.html:906` — `fetch('/marketdata/api/news/')` | Frontend JavaScript | Will receive 302 redirect when unauthenticated | **Expected** — user must log in to access news API; frontend should handle redirect or show login prompt |
| `marketdata.tasks.refresh_news_engine` (Celery, every 3 min) | Background task | **None** — calls `get_news_intelligence()` directly | N/A |
| `accounts.tasks.fetch_market_news` (Celery, market hours) | Background task | **None** — calls `get_news_intelligence()` directly | N/A |
| `accounts.telegram_service.py:843` (Telegram bot) | Bot command | **None** — calls `fetch_news()` (broken import, separate issue) | N/A |
| `marketdata.views.update_news` (POST endpoint) | Internal view | **None** — already has `@login_required` | N/A |
| `marketdata.views.fetch_and_save_news` | Internal view | **None** — not an HTTP endpoint | N/A |

**No external API consumers, webhooks, or third-party integrations call `/marketdata/api/news/`.**

---

## 7. COMPATIBILITY CONCERNS DISCOVERED

| Concern | Severity | Resolution |
|---------|----------|------------|
| Frontend JavaScript `fetch()` receives 302 instead of JSON when unauthenticated | **Expected** | Frontend must handle redirect (standard Django auth flow). No code change needed in this task. |
| `LOGIN_URL = "/login/"` in settings — redirect target exists | Verified | No issue |
| AJAX 401 behavior not implemented | **Documented** | Django default is redirect; preserved convention. If API-standard 401 needed, separate task required. |
| `refresh=1` parameter now also protected | **Intentional** | Manual refresh cannot be triggered anonymously — security improvement. |

---

## 8. FILES INTENTIONALLY NOT CHANGED

| File | Reason |
|------|--------|
| `marketdata/news_engine.py` | Core logic unchanged |
| `accounts/signal_engine.py` | Signal integration (`get_news_sentiment_score`) unchanged |
| `marketdata/execution_engine.py` | `detect_news_impact()` unchanged |
| `autotrade/models.py` | `AutoTradeProfile` unchanged |
| `trading_assistant/settings.py` | No auth config changes |
| `marketdata/urls.py` | URL routing unchanged |
| Any DRF/serializer/auth files | Not applicable — plain Django view |
| Any trading logic, broker code, AutoTrade, signal engine | **OUT OF SCOPE** — explicitly forbidden |

---

## 9. GIT DIFF SUMMARY

```bash
$ git diff --stat
marketdata/views.py     |  185 ++-   (1 line added: @login_required decorator)
tests/test_api_auth.py  |   48 ++    (5 new tests added)
```

```bash
$ git diff marketdata/views.py
+@login_required
 def news_api(request):
```

```bash
$ git diff tests/test_api_auth.py
+class TestNewsApiAuthentication:
+    def test_unauthenticated_get_redirects(self): ...
+    def test_authenticated_get_returns_json(self): ...
+    def test_unauthenticated_refresh_redirects(self): ...
+    def test_authenticated_refresh_gets_data(self): ...
+    def test_ajax_unauthenticated_also_redirects(self): ...
```

**No other files modified.** All existing WIP preserved.

---

## 10. FINAL STATUS

| Criterion | Status |
|-----------|--------|
| P1 authentication fix applied | ✅ **COMPLETE** |
| `@login_required` on `news_api()` | ✅ **COMPLETE** |
| Manual refresh (`?refresh=1`) protected | ✅ **COMPLETE** |
| Tests written for all 4 scenarios | ✅ **COMPLETE** |
| All new tests pass | ✅ **COMPLETE** |
| Existing test suite passes | ✅ **COMPLETE** |
| Trading regression tests pass | ✅ **COMPLETE** |
| No trading logic changed | ✅ **VERIFIED** |
| No signal/AutoTrade/broker changes | ✅ **VERIFIED** |
| No new models/migrations | ✅ **VERIFIED** |
| No commits made | ✅ **VERIFIED** |

---

## 11. EXPLICIT CONFIRMATION

> **NO NEWS PIPELINE, SIGNAL, AUTOTRADE, BROKER, OR TRADING LOGIC WAS CHANGED.**

This is a **security-only fix** — single decorator addition protecting the public news API endpoint per Django project convention, with comprehensive test coverage verifying the authentication behavior.

---

**Report generated:** 2026-09-21  
**Author:** P3.3 Security Fix Task