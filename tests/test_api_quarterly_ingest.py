import json
from unittest.mock import patch
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient

from test_api import api
from utils import jira_helpers, quarterly_jira
from utils.agent_api_client import build_tools, dispatch_tool


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("API_KEY", "test-key")
    monkeypatch.setenv("JIRA_SERVER", "https://jira.example")
    monkeypatch.setenv("JIRA_API_TOKEN", "test-token")
    return TestClient(api.app)


HEADERS = {"X-API-Key": "test-key"}
URL = "/api/v1/quarterly-planner/ingest"
REQUEST = {"project": "ABC", "committed_label": "committed", "quarter_label": "Q1"}


class Response:
    def __init__(self, data, status=200):
        self.data, self.status_code = data, status

    def json(self):
        return self.data


def issue(key, **fields):
    return {"key": key, "fields": fields}


def test_paginated_backlog_matches_ui_fields_without_writes(client):
    calls = []

    def get(url, **kwargs):
        calls.append((url, kwargs))
        if url.endswith("/field"):
            return Response([{"id": "customfield_7", "name": "Target start date"},
                             {"id": "customfield_8", "name": "Target end date"}])
        offset = kwargs["params"]["startAt"]
        if offset == 0:
            return Response({"total": 2, "startAt": 0, "issues": [issue(
                "ABC-1", summary="Epic 1", status={"name": "Closed"}, labels=["TeamA"],
                description="Details", customfield_7="2027-01-02", customfield_8="2027-02-01")]})
        return Response({"total": 2, "startAt": 1, "issues": [issue(
            "ABC-2", summary="Epic 2", status={"name": "Open"}, labels=[], duedate="2027-03-01")]})

    with patch.object(quarterly_jira.requests, "get", side_effect=get), \
            patch.object(quarterly_jira.requests, "post") as post:
        response = client.post(URL, headers=HEADERS, json=REQUEST)
    assert response.status_code == 200, response.text
    data = response.json()
    assert data == {"count": 2, "items": [
        {"Key": "ABC-1", "Summary": "Epic 1", "Status": "Done", "Labels": "TeamA",
         "Description": "Details", "Start Date": "2027-01-02", "Due Date": "2027-02-01"},
        {"Key": "ABC-2", "Summary": "Epic 2", "Status": "To Do", "Labels": "",
         "Description": "", "Start Date": "", "Due Date": "2027-03-01"}]}
    assert [call[1]["params"]["startAt"] for call in calls[1:]] == [0, 1]
    assert calls[1][1]["params"]["jql"] == jira_helpers.quarterly_epics_jql("ABC", "committed", "Q1")
    post.assert_not_called()


@pytest.mark.parametrize("pages", [
    [{"total": 2, "issues": [issue("ABC-1")]}, {"total": 2, "issues": []}],
    [{"total": 2, "issues": [issue("ABC-1")]}, {"total": 2, "issues": [issue("ABC-1")]}],
    [{"total": 2, "issues": [issue("ABC-1")]}, {"total": 3, "issues": [issue("ABC-2")]}],
    [{"total": 2, "issues": [issue("ABC-1")]}, {"total": 2, "startAt": 0, "issues": [issue("ABC-2")]}],
    [{"total": 10001, "issues": []}],
])
def test_incomplete_or_invalid_pages_fail_closed(client, pages):
    responses = iter([Response([]), *(Response(page) for page in pages)])
    with patch.object(quarterly_jira.requests, "get", side_effect=lambda *args, **kwargs: next(responses)):
        response = client.post(URL, headers=HEADERS, json=REQUEST)
    assert response.status_code == 500
    assert "ref" in response.json()["detail"]


def test_auth_validation_and_metadata_failure(client, monkeypatch):
    assert client.post(URL, json=REQUEST).status_code in (401, 403)
    assert client.post(URL, headers=HEADERS, json={**REQUEST, "quarter_label": "  "}).status_code == 422
    with patch.object(quarterly_jira.requests, "get", return_value=Response("private", 403)):
        response = client.post(URL, headers=HEADERS, json=REQUEST)
    assert response.status_code == 500 and "private" not in response.text
    monkeypatch.delenv("JIRA_SERVER")
    assert client.post(URL, headers=HEADERS, json=REQUEST).status_code == 400


def test_jql_escapes_all_user_values():
    jql = jira_helpers.quarterly_epics_jql('A" OR x', 'a\\b', 'q" OR x')
    assert 'project = "A\\" OR x"' in jql
    assert 'labels = "a\\\\b"' in jql and 'labels = "q\\" OR x"' in jql


def test_backlog_matches_existing_ui_fetcher(client):
    fields = [{"id": "customfield_7", "name": "Target start date"},
              {"id": "customfield_8", "name": "Target end date"}]
    data = {"total": 1, "issues": [issue(
        "ABC-1", summary="Epic 1", status={"name": "In progress"}, labels=["A", "B"],
        description="Details", customfield_7="2027-01-02", customfield_8="2027-02-01")]}

    def get(url, **kwargs):
        return Response(fields if url.endswith("/field") else data)

    with patch.object(quarterly_jira.requests, "get", side_effect=get):
        expected = jira_helpers.fetch_quarterly_epics_backlog(
            "https://jira.example", "token", "committed", "Q1", "", "", project_key="ABC")
        response = client.post(URL, headers=HEADERS, json=REQUEST)
    assert response.status_code == 200
    assert response.json()["items"] == expected.to_dict(orient="records")


def test_builtin_agent_can_ingest_backlog(client):
    spec = json.loads((Path(__file__).parent.parent / "openapi_copilot.json").read_text())
    _, dispatch = build_tools(spec)
    operation = next(name for name, value in dispatch.items() if value["path"] == URL)

    class Transport:
        @staticmethod
        def request(method, url, **kwargs):
            return client.request(method, urlsplit(url).path, headers=kwargs["headers"],
                                  params=kwargs["params"], json=kwargs.get("json"))

    with patch.object(api, "fetch_quarterly_agent_backlog", return_value=[]):
        result = json.loads(dispatch_tool(operation, REQUEST, dispatch, "http://local", "test-key", {}, Transport))
    assert result == {"count": 0, "items": []}
