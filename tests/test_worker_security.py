"""Authentication of the worker service, the token handling of its client, and the
fail-closed production settings."""
import http.client
import json
import os
import subprocess
import sys
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import override_settings

from comp_eval_platform.compute import remote_docker
from comp_eval_platform.core.management.commands import worker_service

ROOT = Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------- the worker service
@pytest.fixture
def worker():
    """A running worker service with the token "s3cret", and the mocked docker service."""
    handler = type("Handler", (worker_service._Handler,), {"token": "s3cret"})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    with mock.patch.object(worker_service, "service") as service:
        service.list_nodes.return_value = []
        yield server.server_address[1], service
    server.shutdown()
    server.server_close()


def call(port, method, path, token=None, scheme="Bearer", body=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    headers = {"Content-Type": "application/json"}
    if token is not None:
        headers["Authorization"] = f"{scheme} {token}"
    conn.request(method, path, body=json.dumps(body or {}) if method == "POST" else None, headers=headers)
    response = conn.getresponse()
    data = json.loads(response.read() or b"{}")
    conn.close()
    return response.status, data


def test_health_needs_no_token(worker):
    port, _ = worker
    assert call(port, "GET", "/health") == (200, {"ok": True})


@pytest.mark.parametrize("token,scheme", [(None, "Bearer"), ("wrong", "Bearer"), ("s3cret", "Basic"), ("", "Bearer")])
def test_requests_without_the_right_token_are_refused(worker, token, scheme):
    port, service = worker
    assert call(port, "GET", "/nodes?service_id=x", token, scheme)[0] == 401
    assert call(port, "POST", "/terminate", token, scheme, {"container_id": "abc"})[0] == 401
    assert call(port, "POST", "/provision", token, scheme, {"image": "alpine"})[0] == 401
    assert call(port, "POST", "/reap", token, scheme, {"service_id": "x"})[0] == 401
    service.terminate.assert_not_called()
    service.provision.assert_not_called()
    service.reap_untracked.assert_not_called()
    service.list_nodes.assert_not_called()


def test_requests_with_the_right_token_are_served(worker):
    port, service = worker
    assert call(port, "GET", "/nodes?service_id=x", "s3cret") == (200, {"nodes": []})
    assert call(port, "POST", "/terminate", "s3cret", body={"container_id": "abc"}) == (200, {"ok": True})
    service.terminate.assert_called_once_with("abc")
    assert call(port, "GET", "/unknown", "s3cret")[0] == 404


def test_a_refused_request_with_a_body_still_gets_its_401(worker):
    """The unread body must not turn the answer into a dropped connection (seen on Windows)."""
    port, service = worker
    body = {"image": "alpine", "authorized_key": "k" * 100_000}
    for _ in range(20):
        assert call(port, "POST", "/provision", "wrong", body=body)[0] == 401
    service.provision.assert_not_called()


def test_scheme_name_is_case_insensitive(worker):
    port, _ = worker
    assert call(port, "GET", "/nodes", "s3cret", scheme="bearer")[0] == 200


def test_without_a_configured_token_every_request_is_allowed():
    """Only reachable with --no-auth, see the command tests."""
    handler = worker_service._Handler.__new__(worker_service._Handler)
    handler.headers = {}
    assert handler.token == ""
    assert handler._authorized() is True


@override_settings(WORKER_TOKEN="")
def test_service_refuses_to_start_without_a_token():
    with pytest.raises(CommandError, match="WORKER_TOKEN is not set"):
        call_command("worker_service", port=0)


@override_settings(WORKER_TOKEN="s3cret")
def test_no_auth_flag_cannot_be_combined_with_a_token():
    with pytest.raises(CommandError, match="--no-auth"):
        call_command("worker_service", "--no-auth", port=0)


# ---------------------------------------------------------------- the client
@override_settings(WORKER_TOKEN="s3cret", REMOTE_DOCKER_WORKER_URL="worker.example", REMOTE_DOCKER_WORKER_PORT=9001)
def test_token_is_sent_to_the_platform_worker_only():
    assert remote_docker._auth_headers("http://worker.example:9001") == {"Authorization": "Bearer s3cret"}
    assert remote_docker._auth_headers("http://worker.example:9001/") == {"Authorization": "Bearer s3cret"}
    # A worker a user entered on their account page must not receive the platform's token.
    assert remote_docker._auth_headers("http://evil.example:9001") == {}
    assert remote_docker._auth_headers("http://worker.example:9002") == {}


@override_settings(WORKER_TOKEN="", REMOTE_DOCKER_WORKER_URL="worker.example", REMOTE_DOCKER_WORKER_PORT=9001)
def test_no_header_without_a_token():
    assert remote_docker._auth_headers("http://worker.example:9001") == {}


@override_settings(WORKER_TOKEN="s3cret", REMOTE_DOCKER_WORKER_URL="worker.example", REMOTE_DOCKER_WORKER_PORT=9001)
def test_request_carries_the_header():
    sent = []

    def fake_urlopen(request, timeout=None):
        sent.append(request)
        response = mock.MagicMock()
        response.__enter__.return_value.read.return_value = b"{}"
        return response

    with mock.patch.object(remote_docker, "urlopen", fake_urlopen):
        remote_docker._json_request("http://worker.example:9001", "/nodes")
        remote_docker._json_request("http://other.example:9001", "/nodes")
    assert sent[0].get_header("Authorization") == "Bearer s3cret"
    assert sent[1].get_header("Authorization") is None


# ---------------------------------------------------------------- the production settings
def load_settings(**env):
    """Import the base settings in a fresh interpreter with exactly this environment."""
    clean = {k: v for k, v in os.environ.items()
             if k not in {"SECRET_KEY", "DEBUG", "ALLOWED_HOSTS", "CSRF_TRUSTED_ORIGINS", "WORKER_TOKEN"}}
    clean.update(env)
    code = ("import json, comp_eval_platform.settings as s;"
            "print(json.dumps({'csrf': s.CSRF_TRUSTED_ORIGINS, 'hosts': s.ALLOWED_HOSTS}))")
    return subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=clean, capture_output=True, text=True)


def test_production_refuses_the_development_secret_key():
    result = load_settings(ALLOWED_HOSTS="site.example")
    assert result.returncode != 0
    assert "SECRET_KEY is not set" in result.stderr


def test_production_refuses_a_development_style_secret_key():
    result = load_settings(SECRET_KEY="dev-insecure", ALLOWED_HOSTS="site.example")
    assert result.returncode != 0


@pytest.mark.parametrize("hosts", [None, "*", "site.example,*"])
def test_production_refuses_open_allowed_hosts(hosts):
    env = {"SECRET_KEY": "x" * 50}
    if hosts:
        env["ALLOWED_HOSTS"] = hosts
    result = load_settings(**env)
    assert result.returncode != 0
    assert "ALLOWED_HOSTS" in result.stderr


def test_production_starts_with_real_values_and_no_tunnel_origins():
    result = load_settings(SECRET_KEY="x" * 50, ALLOWED_HOSTS="site.example")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"csrf": [], "hosts": ["site.example"]}


def test_production_csrf_origins_come_from_the_environment():
    result = load_settings(SECRET_KEY="x" * 50, ALLOWED_HOSTS="site.example",
                           CSRF_TRUSTED_ORIGINS="https://site.example")
    assert json.loads(result.stdout)["csrf"] == ["https://site.example"]


def test_debug_keeps_the_development_defaults():
    result = load_settings(DEBUG="True")
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    assert "https://*.trycloudflare.com" in data["csrf"]
    assert data["hosts"] == ["*"]
