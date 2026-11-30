"""Super Admin toggle on /admin-panel/users/ (accounts.views.admin_user_action).

Covers the guard rails that matter for a role that can grant itself and revoke
every other admin: superuser-only access, promote sets is_staff too, demote keeps
staff, own-account lockout, and the last-superuser floor.
"""
import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse

User = get_user_model()

ACTION_URL = "/admin-panel/users/action/"


def _mk(username, *, superuser=False, staff=False, active=True):
    return User.objects.create_user(
        username=username,
        email=f"{username}@example.com",
        password="pw-for-tests-only",
        is_superuser=superuser,
        is_staff=staff,
        is_active=active,
    )


@pytest.fixture
def root():
    return _mk("root_admin", superuser=True, staff=True)


@pytest.fixture
def client_for():
    from django.test import Client

    def _make(user):
        c = Client()
        c.force_login(user)
        return c

    return _make


def _post(c, user_id, action, **extra):
    return c.post(ACTION_URL, {"user_id": user_id, "action": action, **extra})


# ── promote ────────────────────────────────────────────────────────────────


@pytest.mark.django_db
def test_promote_sets_superuser_and_staff(client_for, root):
    target = _mk("promote_me", staff=True)
    _post(client_for(root), target.pk, "toggle_superuser")
    target.refresh_from_db()
    assert target.is_superuser is True
    assert target.is_staff is True


@pytest.mark.django_db
def test_promote_plain_user_gets_admin_login_access(client_for, root):
    """is_superuser without is_staff cannot log into /admin/ — both must be set."""
    target = _mk("plain_user")
    _post(client_for(root), target.pk, "toggle_superuser")
    target.refresh_from_db()
    assert (target.is_superuser, target.is_staff) == (True, True)


# ── demote ─────────────────────────────────────────────────────────────────


@pytest.mark.django_db
def test_demote_keeps_staff_read_only(client_for, root):
    other = _mk("second_super", superuser=True, staff=True)
    target = _mk("demote_me", superuser=True, staff=True)
    _post(client_for(root), target.pk, "toggle_superuser")
    target.refresh_from_db()
    assert target.is_superuser is False
    assert target.is_staff is True
    other.refresh_from_db()
    assert other.is_superuser is True


@pytest.mark.django_db
def test_cannot_revoke_last_superuser(client_for, root):
    resp = _post(client_for(root), root.pk, "toggle_superuser")
    assert resp.status_code == 302
    root.refresh_from_db()
    assert root.is_superuser is True


@pytest.mark.django_db
def test_last_active_superuser_is_protected(client_for):
    """An inactive superuser cannot log in, so it is not a safety net.

    The actor here is a *deactivated* superuser: they clear the
    `_superuser_required` gate (which only reads is_superuser) but cannot
    actually sign in, so revoking the one active superuser they target would
    leave nobody able to administer.
    """
    actor = _mk("dormant_actor", superuser=True, staff=True, active=False)
    target = _mk("last_active_super", superuser=True, staff=True)
    _post(client_for(actor), target.pk, "toggle_superuser")
    target.refresh_from_db()
    assert target.is_superuser is True


@pytest.mark.django_db
def test_other_active_superuser_unblocks_the_revoke(client_for, root):
    """With a second active superuser present the revoke is allowed."""
    target = _mk("other_active_super", superuser=True, staff=True)
    _post(client_for(root), target.pk, "toggle_superuser")
    target.refresh_from_db()
    assert target.is_superuser is False


@pytest.mark.django_db
def test_inactive_superuser_can_still_be_revoked(client_for, root):
    """The floor is about active admins — revoking a parked one is harmless."""
    parked = _mk("parked_super", superuser=True, staff=True, active=False)
    _post(client_for(root), parked.pk, "toggle_superuser")
    parked.refresh_from_db()
    assert parked.is_superuser is False


# ── access control ─────────────────────────────────────────────────────────


@pytest.mark.django_db
def test_non_superuser_cannot_promote(client_for):
    staff = _mk("staff_only", staff=True)
    target = _mk("victim")
    _post(client_for(staff), target.pk, "toggle_superuser")
    target.refresh_from_db()
    assert target.is_superuser is False


@pytest.mark.django_db
def test_anonymous_is_redirected(client_for):
    from django.test import Client

    target = _mk("anon_target")
    _post(Client(), target.pk, "toggle_superuser")
    target.refresh_from_db()
    assert target.is_superuser is False


@pytest.mark.django_db
def test_self_demotion_is_blocked(client_for, root):
    _mk("backup_super", superuser=True, staff=True)
    resp = _post(client_for(root), root.pk, "toggle_superuser")
    assert resp.status_code == 302
    root.refresh_from_db()
    assert root.is_superuser is True


@pytest.mark.django_db
def test_get_is_not_allowed(client_for, root):
    target = _mk("get_target")
    resp = client_for(root).get(ACTION_URL, {"user_id": target.pk, "action": "toggle_superuser"})
    assert resp.status_code == 405
    target.refresh_from_db()
    assert target.is_superuser is False


# ── page surface ───────────────────────────────────────────────────────────


@pytest.mark.django_db
def test_users_page_exposes_super_toggle(client_for, root):
    _mk("listed_user", staff=True)
    resp = client_for(root).get(reverse("accounts:admin_users"))
    assert resp.status_code == 200
    body = resp.content.decode()
    assert 'value="toggle_superuser"' in body
    assert "Make Super Admin" in body
