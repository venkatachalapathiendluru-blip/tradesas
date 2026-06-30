from django.contrib.auth.decorators import login_required
from django.shortcuts import render, get_object_or_404, redirect
from django.http import JsonResponse
from django.views.decorators.http import require_POST


@login_required
def leaderboard(request):
    """Copy trading — browse public traders to follow."""
    from .models import TraderProfile, CopySubscription
    traders = TraderProfile.objects.filter(is_public=True).order_by("-follower_count", "-win_rate")
    my_subscriptions = CopySubscription.objects.filter(
        follower=request.user, status__in=("active", "paused")
    ).values_list("leader_id", flat=True)
    context = {
        "active_nav": "copy_trading",
        "page_title": "Copy Trading",
        "traders": traders,
        "my_subscriptions": set(my_subscriptions),
    }
    return render(request, "copytrade/leaderboard.html", context)


@login_required
def my_copies(request):
    """My active copy subscriptions."""
    from .models import CopySubscription
    subs = CopySubscription.objects.filter(follower=request.user).select_related("leader").order_by("-created_at")
    context = {
        "active_nav": "copy_trading",
        "page_title": "My Copy Trades",
        "subscriptions": subs,
    }
    return render(request, "copytrade/my_copies.html", context)


@login_required
@require_POST
def subscribe(request, leader_id):
    """Subscribe to copy a trader."""
    from .models import TraderProfile, CopySubscription
    from django.http import JsonResponse
    leader = get_object_or_404(TraderProfile, id=leader_id, is_public=True)
    sub, created = CopySubscription.objects.get_or_create(
        follower=request.user, leader=leader,
        defaults={"paper_mode": True, "risk_multiplier": 1.0}
    )
    if not created:
        sub.status = "active"
        sub.save()
    leader.follower_count = CopySubscription.objects.filter(leader=leader, status="active").count()
    leader.save()
    return JsonResponse({"ok": True, "created": created, "sub_id": sub.id})


@login_required
@require_POST
def unsubscribe(request, sub_id):
    from .models import CopySubscription
    sub = get_object_or_404(CopySubscription, id=sub_id, follower=request.user)
    sub.status = "cancelled"
    sub.save()
    sub.leader.follower_count = CopySubscription.objects.filter(leader=sub.leader, status="active").count()
    sub.leader.save()
    return JsonResponse({"ok": True})
