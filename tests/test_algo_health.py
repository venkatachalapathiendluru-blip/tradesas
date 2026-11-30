"""Algo health screen (autotrade/algo_health.py)."""
import pytest

pytestmark = pytest.mark.django_db


def test_staff_sees_health_page(client, django_user_model):
    admin = django_user_model.objects.create_superuser("ah_admin", "a@x.test", "x")
    client.force_login(admin)
    r = client.get("/autotrade/health/")
    assert r.status_code == 200 and b"Algo Health" in r.content and b"Engines" in r.content


def test_non_staff_redirected(client, django_user_model):
    u = django_user_model.objects.create_user("ah_user", password="x")
    client.force_login(u)
    assert client.get("/autotrade/health/").status_code == 302
