from types import SimpleNamespace

import pytest
import requests
from fastapi.testclient import TestClient

from test_api import api
from utils.agent_api_client import check_api_connection


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("API_KEY", "test-key")
    monkeypatch.delenv("REMOTE_ACCESS_PASSWORD", raising=False)
    monkeypatch.delenv("AGENT_APPROVAL_PASSWORD", raising=False)
    return TestClient(api.app)


def test_status_authenticates_and_reports_approval_configuration(client, monkeypatch):
    url = "/api/v1/status"
    assert client.get(url).status_code in (401, 403)
    assert client.get(url, headers={"X-API-Key": "wrong"}).status_code == 401
    headers = {"X-API-Key": "test-key"}
    assert client.get(url, headers=headers).json() == {
        "service": "po-tools-agent-api", "authenticated": True, "approval_password_configured": False}
    password = "x" * 32
    monkeypatch.setenv("AGENT_APPROVAL_PASSWORD", password)
    assert client.get(url, headers=headers).json()["approval_password_configured"] is True
    monkeypatch.setenv("REMOTE_ACCESS_PASSWORD", password)
    assert client.get(url, headers=headers).json()["approval_password_configured"] is False
    monkeypatch.setenv("API_KEY", password)
    assert client.get(url, headers={"X-API-Key": password}).json()["approval_password_configured"] is False


def test_connection_check_uses_real_authentication(client):
    class Transport:
        @staticmethod
        def get(url, headers, timeout):
            assert url == "http://local/api/v1/status" and timeout == 2
            return client.get("/api/v1/status", headers=headers)

    assert check_api_connection("http://local", "wrong", Transport) == (False, "HTTP 401")
    assert check_api_connection("http://local", "", Transport) == (False, "API_KEY not configured")
    assert check_api_connection("http://local/", "test-key", Transport) == (
        True, "Connected; write approvals not configured")


def test_connection_check_rejects_bad_response_and_network_errors():
    response = SimpleNamespace(status_code=200, json=lambda: {"service": "other", "authenticated": True})
    transport = SimpleNamespace(get=lambda *args, **kwargs: response)
    assert check_api_connection("http://local", "key", transport) == (False, "Invalid API response")
    response.json = lambda: (_ for _ in ()).throw(ValueError("invalid"))
    assert check_api_connection("http://local", "key", transport) == (False, "Invalid API response")

    def offline(*args, **kwargs):
        raise requests.ConnectionError("sensitive details")

    assert check_api_connection("http://local", "key", SimpleNamespace(get=offline)) == (False, "Offline")
