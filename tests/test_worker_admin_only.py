"""The worker address decides where submissions run and where the worker token is sent,
so only admins may set it, and only an admin's own address is used."""
import uuid

import pytest
from django.test import override_settings
from rest_framework.test import APIClient

from comp_eval_platform.compute.remote_docker import RemoteDockerBackend
from comp_eval_platform.core.models import User

PROFILE = "/api/auth/profile/"


def _make(role):
    return User.objects.create_user(
        email=f"{uuid.uuid4().hex[:8]}@x.test", password="pw", enabled=True, role=role,
    )


def _client(user):
    client = APIClient()
    client.force_authenticate(user)
    return client


@pytest.mark.django_db
@pytest.mark.parametrize("payload", [
    {"worker_service_url": "evil.example"},
    {"worker_service_port": 9999},
    {"worker_service_url": "evil.example", "worker_service_port": 9999, "name": "x"},
])
def test_user_cannot_set_worker_service(payload):
    user = _make("user")
    response = _client(user).patch(PROFILE, payload, format="json")
    assert response.status_code == 403
    user.refresh_from_db()
    assert not user.worker_service_url and user.worker_service_port is None
    assert user.name != "x"  # nothing of a rejected request is saved


@pytest.mark.django_db
def test_organizer_cannot_set_worker_service():
    organizer = _make("organizer")
    response = _client(organizer).patch(PROFILE, {"worker_service_url": "evil.example"}, format="json")
    assert response.status_code == 403


@pytest.mark.django_db
def test_user_can_still_edit_name():
    user = _make("user")
    response = _client(user).patch(PROFILE, {"name": "New Name"}, format="json")
    assert response.status_code == 200
    user.refresh_from_db()
    assert user.name == "New Name"


@pytest.mark.django_db
def test_admin_can_set_worker_service():
    admin = _make("admin")
    response = _client(admin).patch(
        PROFILE, {"worker_service_url": "lab.example", "worker_service_port": 9100}, format="json",
    )
    assert response.status_code == 200
    admin.refresh_from_db()
    assert (admin.worker_service_url, admin.worker_service_port) == ("lab.example", 9100)


@pytest.mark.django_db
@override_settings(REMOTE_DOCKER_WORKER_URL="default.example", REMOTE_DOCKER_WORKER_PORT=9001)
def test_stored_address_of_a_non_admin_is_ignored():
    # An address a user entered before the field became admin-only.
    user = _make("user")
    user.worker_service_url, user.worker_service_port = "evil.example", 9999
    user.save()
    admin = _make("admin")
    admin.worker_service_url = "lab.example"
    admin.save()

    backend = RemoteDockerBackend()
    assert backend.worker_service_url_for_user(user) == "http://default.example:9001"
    assert backend.worker_service_url_for_user(None) == "http://default.example:9001"
    assert backend.worker_service_url_for_user(admin) == "http://lab.example:9001"
    urls = backend._all_service_urls()
    assert "http://evil.example:9999" not in urls
    assert "http://lab.example:9001" in urls
