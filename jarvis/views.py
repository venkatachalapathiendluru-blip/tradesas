"""JARVIS has no UI of its own: /marketdata/ai-chat/ is the one conversational
interface and JARVIS is the routing/safety/tool layer behind it."""
from django.contrib.auth.decorators import login_required
from django.http import HttpResponseRedirect, JsonResponse
from django.urls import reverse

CHAT_URL_NAME = "ai_chat"


@login_required
def chat(request):
    return HttpResponseRedirect(reverse(CHAT_URL_NAME))


@login_required
def ask_api(request):
    return JsonResponse({"ok": False, "moved_to": reverse("ai_chat_api"),
                         "answer": "JARVIS now answers inside the AI Trading Analyst chat."},
                        status=410)
