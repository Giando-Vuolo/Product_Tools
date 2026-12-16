import asyncio
import base64
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from streamlit.testing.v1 import AppTest

from utils import agent_approvals as approvals
from test_api import api


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENT_APPROVAL_DB", str(tmp_path / "approvals.sqlite3"))
    monkeypatch.setenv("API_KEY", "test-key")
    monkeypatch.setenv("AGENT_APPROVAL_PASSWORD", APPROVAL_PASSWORD)
    monkeypatch.delenv("REMOTE_ACCESS_PASSWORD", raising=False)
    monkeypatch.setenv("JIRA_SERVER", "https://jira.test")
    monkeypatch.setenv("JIRA_API_TOKEN", "token")
    monkeypatch.setenv("CONFLUENCE_SERVER", "https://confluence.test")
    monkeypatch.setenv("CONFLUENCE_API_TOKEN", "token")
    return TestClient(api.app)


HEADERS = {"X-API-Key": "test-key"}
ISSUE = {"project_key": "P", "issue_type": "Task", "summary": "Example", "description": "Review me"}
APPROVAL_PASSWORD = "unique-test-secret-" + "x" * 32


def test_agent_write_is_pending_until_host_claims_and_executes(client):
    with patch.object(api, "create_jira_issue", return_value="P-123") as create:
        response = client.post("/api/v1/create-jira-issue", headers=HEADERS, json=ISSUE)
        assert response.status_code == 202
        request_id = response.json()["id"]
        create.assert_not_called()
        assert client.get(f"/api/v1/approvals/{request_id}", headers=HEADERS).json()["status"] == "pending"
        pending = approvals.pending()
        assert pending[0]["payload"]["request"]["description"] == "Review me"
        action, payload = approvals.claim(request_id)
        assert approvals.claim(request_id) is None
        result = asyncio.run(api.execute_approved_action(action, payload))
        approvals.finish(request_id, result=result)
        create.assert_called_once()
    status = client.get(f"/api/v1/approvals/{request_id}", headers=HEADERS).json()
    assert status["status"] == "completed" and status["result"]["issue_key"] == "P-123"
    assert "payload" not in status and approvals.pending() == []


@pytest.mark.parametrize(("path", "payload", "action"), [
    ("/api/v1/kpis/publish", {"space_key": "S", "page_title": "Page", "sprint_val": "1",
                              "sprint_name": "Sprint 1", "metrics": {}}, "publish_kpis"),
    ("/api/v1/release-notes/publish", {"version": "1", "filename": "test.pdf",
                                      "pdf_base64": base64.b64encode(b"%PDF-1.4 test").decode()},
     "publish_release_notes"),
    ("/api/v1/sprint-review/publish", {"space_key": "S", "page_title": "Page", "filename": "test.pdf",
                                      "pdf_base64": base64.b64encode(b"%PDF-1.4 test").decode()},
     "publish_sprint_review"),
])
def test_all_publishing_requires_approval(client, path, payload, action):
    response = client.post(path, headers=HEADERS, json=payload)
    assert response.status_code == 202
    assert response.json()["action"] == action
    request_id = response.json()["id"]
    assert approvals.reject(request_id)
    assert not approvals.reject(request_id) and approvals.claim(request_id) is None
    assert client.get(f"/api/v1/approvals/{request_id}", headers=HEADERS).json()["status"] == "rejected"


@pytest.mark.parametrize(("path", "payload", "operation"), [
    ("/api/v1/kpis/publish", {"space_key": "S", "page_title": "Page", "sprint_val": "1",
                              "sprint_name": "Sprint 1", "metrics": {}}, "publish_kpis_to_confluence"),
    ("/api/v1/release-notes/publish", {"version": "1", "filename": "test.pdf",
                                      "pdf_base64": base64.b64encode(b"%PDF-1.4 test").decode()},
     "publish_release_note_to_history"),
    ("/api/v1/sprint-review/publish", {"space_key": "S", "page_title": "Page", "filename": "test.pdf",
                                      "pdf_base64": base64.b64encode(b"%PDF-1.4 test").decode()},
     "upload_pdf_to_confluence"),
])
def test_approved_publications_execute_once(client, path, payload, operation):
    with patch.object(api, operation, return_value="https://confluence.test/page") as publish:
        response = client.post(path, headers=HEADERS, json=payload)
        assert response.status_code == 202
        publish.assert_not_called()
        request_id = response.json()["id"]
        claimed = approvals.claim(request_id)
        result = asyncio.run(api.execute_approved_action(*claimed))
        approvals.finish(request_id, result=result)
        assert approvals.claim(request_id) is None
        publish.assert_called_once()
        assert approvals.get(request_id)["result"]["page_url"] == "https://confluence.test/page"


def test_target_change_prevents_execution(client, monkeypatch):
    response = client.post("/api/v1/create-jira-issue", headers=HEADERS, json=ISSUE)
    claimed = approvals.claim(response.json()["id"])
    monkeypatch.setenv("JIRA_SERVER", "https://other.test")
    with patch.object(api, "create_jira_issue") as create, pytest.raises(ValueError, match="Target server changed"):
        asyncio.run(api.execute_approved_action(*claimed))
    create.assert_not_called()


def test_concurrent_claim_and_expiration_are_single_use(client, monkeypatch):
    request_id = client.post("/api/v1/create-jira-issue", headers=HEADERS, json=ISSUE).json()["id"]
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(approvals.claim, [request_id, request_id]))
    assert sum(result is not None for result in results) == 1
    other = client.post("/api/v1/create-jira-issue", headers=HEADERS, json=ISSUE).json()["id"]
    expired_time = time.time() + approvals.TTL_SECONDS + 1
    monkeypatch.setattr(approvals.time, "time", lambda: expired_time)
    assert approvals.claim(other) is None
    assert approvals.get(other)["status"] == "expired"


def test_authentication_and_invalid_pdf(client):
    assert client.post("/api/v1/create-jira-issue", json=ISSUE).status_code in (401, 403)
    assert client.get("/api/v1/approvals/unknown", headers=HEADERS).status_code == 404
    assert client.get("/api/v1/approvals/unknown").status_code in (401, 403)
    bad = {"space_key": "S", "page_title": "Page", "filename": "x.pdf", "pdf_base64": "bad!"}
    assert client.post("/api/v1/sprint-review/publish", headers=HEADERS, json=bad).status_code == 422
    assert approvals.pending() == []


def _host_approval_app():
    from utils.agent_approval_ui import render_agent_approvals
    render_agent_approvals(False)


def _remote_approval_app():
    from utils.agent_approval_ui import render_agent_approvals
    render_agent_approvals(True)


def _unlocked_host_app():
    at = AppTest.from_function(_host_approval_app, default_timeout=30).run()
    at.text_input[0].set_value(APPROVAL_PASSWORD)
    at.button[0].click().run()
    assert not at.exception
    return at


def test_host_ui_reviews_and_executes_request(client):
    response = client.post("/api/v1/create-jira-issue", headers=HEADERS, json=ISSUE)
    request_id = response.json()["id"]
    at = _unlocked_host_app()
    assert not at.exception
    assert any("Review me" in element.value for element in at.json)
    with patch.object(api, "create_jira_issue", return_value="P-123") as create:
        at.button(key=f"approve_{request_id}").click().run()
        assert not at.exception
        create.assert_called_once()
    assert approvals.get(request_id)["status"] == "completed"
    assert any("Request completed." in item.value for item in at.success)


def test_remote_ui_cannot_view_or_approve_requests(client):
    response = client.post("/api/v1/create-jira-issue", headers=HEADERS, json=ISSUE)
    request_id = response.json()["id"]
    at = AppTest.from_function(_remote_approval_app, default_timeout=30).run()
    assert not at.exception
    assert not at.button and not at.json
    assert approvals.get(request_id)["status"] == "pending"


def test_host_ui_rejects_without_executing(client):
    request_id = client.post("/api/v1/create-jira-issue", headers=HEADERS, json=ISSUE).json()["id"]
    at = _unlocked_host_app()
    with patch.object(api, "create_jira_issue") as create:
        at.button(key=f"reject_{request_id}").click().run()
        assert not at.exception
        create.assert_not_called()
    assert approvals.get(request_id)["status"] == "rejected"


def test_host_ui_reports_execution_failure(client):
    request_id = client.post("/api/v1/create-jira-issue", headers=HEADERS, json=ISSUE).json()["id"]
    at = _unlocked_host_app()
    with patch.object(api, "create_jira_issue", side_effect=RuntimeError("private detail")):
        at.button(key=f"approve_{request_id}").click().run()
    assert not at.exception
    assert approvals.get(request_id)["status"] == "failed"
    assert any("external operation may have completed" in item.value for item in at.error)
    assert all("private detail" not in item.value for item in at.error)


@pytest.mark.parametrize("password", ["", "too-short", APPROVAL_PASSWORD])
def test_approval_ui_disabled_for_missing_weak_or_reused_password(client, monkeypatch, password):
    request_id = client.post("/api/v1/create-jira-issue", headers=HEADERS, json=ISSUE).json()["id"]
    monkeypatch.setenv("AGENT_APPROVAL_PASSWORD", password)
    if password == APPROVAL_PASSWORD:
        monkeypatch.setenv("REMOTE_ACCESS_PASSWORD", password)
    at = AppTest.from_function(_host_approval_app, default_timeout=30).run()
    assert not at.exception
    assert at.warning and not at.button and not at.json
    assert approvals.get(request_id)["status"] == "pending"


def test_approval_ui_requires_password_and_locks_after_rotation(client, monkeypatch):
    request_id = client.post("/api/v1/create-jira-issue", headers=HEADERS, json=ISSUE).json()["id"]
    at = AppTest.from_function(_host_approval_app, default_timeout=30).run()
    assert not at.json
    at.text_input[0].set_value("wrong")
    at.button[0].click().run()
    assert at.error and not at.json
    assert approvals.get(request_id)["status"] == "pending"
    at.text_input[0].set_value(APPROVAL_PASSWORD)
    at.button[0].click().run()
    assert at.json
    monkeypatch.setenv("AGENT_APPROVAL_PASSWORD", "rotated-secret-" + "y" * 32)
    at.run()
    assert not at.json and at.text_input
    assert approvals.get(request_id)["status"] == "pending"
