"""``reset_user_passwords`` invalidates every password and session and writes one-time
links, and ``/api/auth/password-reset/confirm/`` lets a user choose a new password with one."""
import csv
import os
import stat
import uuid

import pytest
from django.contrib.auth import authenticate
from django.contrib.sessions.models import Session
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import override_settings
from rest_framework.test import APIClient

from comp_eval_platform.core.models import User
from comp_eval_platform.core.password_links import make_link

CONFIRM = "/api/auth/password-reset/confirm/"
BASE = "https://site.example.org"


def _user(password="old-password-1", **kwargs):
    return User.objects.create_user(
        email=f"{uuid.uuid4().hex[:8]}@x.test", password=password, enabled=True, **kwargs,
    )


def _parts(link):
    assert link.startswith(f"{BASE}/reset-password/")
    uid, token = link.removeprefix(f"{BASE}/reset-password/").split("/")
    return {"uid": uid, "token": token}


def _run(tmp_path, *extra):
    links = tmp_path / "links.csv"
    call_command("reset_user_passwords", "--yes", "--base-url", BASE, "--links-file", str(links), *extra)
    with open(links, newline="") as f:
        return links, {row["email"]: row["link"] for row in csv.DictReader(f)}


@pytest.mark.django_db
def test_without_yes_nothing_changes(tmp_path, capsys):
    user = _user()
    call_command("reset_user_passwords")
    assert "Nothing changed" in capsys.readouterr().out
    user.refresh_from_db()
    assert user.has_usable_password()
    assert authenticate(username=user.email, password="old-password-1") is not None


@pytest.mark.django_db
def test_old_passwords_stop_working_and_sessions_are_deleted(tmp_path):
    user = _user()
    client = APIClient()
    assert client.post("/api/auth/login/", {"email": user.email, "password": "old-password-1"}).status_code == 200
    assert Session.objects.count() == 1
    assert client.get("/api/auth/me/").json()["email"] == user.email

    _run(tmp_path)

    assert Session.objects.count() == 0
    assert client.get("/api/auth/me/").data is None  # no longer signed in
    user.refresh_from_db()
    assert not user.has_usable_password()
    assert authenticate(username=user.email, password="old-password-1") is None


@pytest.mark.django_db
def test_links_file_has_one_private_link_per_user(tmp_path):
    first, second = _user(), _user(role="admin")
    links, rows = _run(tmp_path)
    assert set(rows) == {first.email, second.email}
    assert rows[first.email] != rows[second.email]
    if os.name == "posix":
        assert stat.S_IMODE(os.stat(links).st_mode) == 0o600


@pytest.mark.django_db
def test_link_sets_a_new_password_once(tmp_path):
    user = _user()
    _, rows = _run(tmp_path)
    parts = _parts(rows[user.email])
    client = APIClient()

    response = client.post(CONFIRM, {**parts, "password": "a-new-password"}, format="json")
    assert response.status_code == 204
    assert client.post("/api/auth/login/", {"email": user.email, "password": "a-new-password"}).status_code == 200

    # The same link does not work a second time.
    again = client.post(CONFIRM, {**parts, "password": "another-password"}, format="json")
    assert again.status_code == 400
    assert authenticate(username=user.email, password="a-new-password") is not None


@pytest.mark.django_db
def test_link_made_before_the_reset_is_dead(tmp_path):
    user = _user()
    old = _parts(make_link(user, BASE))
    _run(tmp_path)
    response = APIClient().post(CONFIRM, {**old, "password": "a-new-password"}, format="json")
    assert response.status_code == 400
    user.refresh_from_db()
    assert not user.has_usable_password()


@pytest.mark.django_db
def test_short_password_is_refused_and_the_link_stays_valid(tmp_path):
    user = _user()
    _, rows = _run(tmp_path)
    parts = _parts(rows[user.email])
    client = APIClient()
    assert client.post(CONFIRM, {**parts, "password": "short"}, format="json").status_code == 400
    assert client.post(CONFIRM, {**parts, "password": 12345678}, format="json").status_code == 400
    assert client.post(CONFIRM, {**parts, "password": "long-enough-1"}, format="json").status_code == 204


@pytest.mark.django_db
@pytest.mark.parametrize("tamper", ["token", "uid", "missing", "not-text", "unknown-user"])
def test_bad_links_are_all_refused_the_same_way(tmp_path, tamper):
    user = _user()
    _, rows = _run(tmp_path)
    parts = _parts(rows[user.email])
    if tamper == "token":
        parts["token"] = parts["token"][:-1] + ("a" if parts["token"][-1] != "a" else "b")
    elif tamper == "uid":
        parts["uid"] = "!!"
    elif tamper == "missing":
        parts = {}
    elif tamper == "not-text":
        parts = {"uid": 1, "token": ["x"]}
    else:
        other = User(pk=uuid.uuid4(), email="ghost@x.test")  # never saved
        parts = _parts(make_link(other, BASE))
    response = APIClient().post(CONFIRM, {**parts, "password": "a-new-password"}, format="json")
    assert response.status_code == 400
    assert response.json() == {"detail": "this link is invalid or has expired"}
    user.refresh_from_db()
    assert not user.has_usable_password()


@pytest.mark.django_db
def test_expired_link_is_refused(tmp_path):
    user = _user()
    _, rows = _run(tmp_path)
    parts = _parts(rows[user.email])
    with override_settings(PASSWORD_RESET_TIMEOUT=-1):
        response = APIClient().post(CONFIRM, {**parts, "password": "a-new-password"}, format="json")
    assert response.status_code == 400


@pytest.mark.django_db
def test_existing_links_file_is_not_overwritten(tmp_path):
    user = _user()
    links = tmp_path / "links.csv"
    links.write_text("keep me")
    with pytest.raises(CommandError):
        call_command("reset_user_passwords", "--yes", "--base-url", BASE, "--links-file", str(links))
    assert links.read_text() == "keep me"
    user.refresh_from_db()
    assert user.has_usable_password()


@pytest.mark.django_db
def test_base_url_and_links_file_go_together(tmp_path):
    with pytest.raises(CommandError):
        call_command("reset_user_passwords", "--yes", "--base-url", BASE)
    with pytest.raises(CommandError):
        call_command("reset_user_passwords", "--yes", "--links-file", str(tmp_path / "x.csv"))
