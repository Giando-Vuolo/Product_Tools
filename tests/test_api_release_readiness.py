"""Verify readiness API results against the rules used by the UI."""
import json
from dataclasses import asdict
from datetime import date
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient

from test_api import api
from test_release_plan_helpers import PARENT, load
from utils import confluence_helpers as confluence, jira_helpers as jira, release_checks as rc
from utils.agent_api_client import build_tools, dispatch_tool


HEADERS = {"X-API-Key": "test-key"}
URL = "/api/v1/release-plan/999.0.0/readiness"
FIXTURE = Path(__file__).parent / "fixtures" / "release_readiness" / "issues.json"


@pytest.fixture
def client(monkeypatch):
    for key, value in {
        "API_KEY": "test-key", "JIRA_SERVER": "https://jira.example", "JIRA_API_TOKEN": "token",
        "CONFLUENCE_SERVER": "https://conf.example", "CONFLUENCE_API_TOKEN": "token",
        "RELEASE_PLAN_PARENT_PAGE": PARENT, "RELEASE_PLAN_SANDBOX_MAP": "999.0.0:35.0.0",
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("RELEASE_PLAN_TITLE_TEMPLATE", raising=False)
    monkeypatch.delenv("RELEASE_FIXVERSION_LABEL", raising=False)
    return TestClient(api.app)


def _target():
    page = load("confluence_page_999_v22.json")
    return page, {"results": [{"id": page["id"], "title": page["title"], "url": ""}]}


def test_readiness_matches_shared_ui_rules_and_sandbox(client):
    page, children = _target()
    issues = json.loads(FIXTURE.read_text())["issues"]
    scope, excluded = issues[:3], issues[3:]
    with patch.object(confluence, "list_child_pages", return_value=children) as list_pages, \
            patch.object(confluence, "get_confluence_page", return_value=page), \
            patch.object(jira, "fetch_release_issues_with_comments",
                         side_effect=[{"issues": scope}, {"issues": excluded}]) as fetch, \
            patch.object(confluence, "update_confluence_page") as write:
        response = client.get(URL, headers=HEADERS)
    assert response.status_code == 200, response.text
    data = response.json()
    expected = rc.run_all([rc.issue_from_jira(issue) for issue in issues],
                          date(2026, 10, 23), date.today())
    assert data["summary"] == rc.summarize(expected)
    assert data["findings"] == [asdict(item) for values in expected.values()
                                for item in values if isinstance(item, rc.Finding)]
    assert data["critical_changes"] == [{**asdict(item), "reasons": list(item.reasons)}
                                        for item in expected["Critical changes"]]
    assert data["source_version"] == "35.0.0" and data["sandbox"]
    assert data["freeze_date"] == "2026-10-23" and data["freeze_source"] == "release_plan"
    assert data["evaluation_complete"] and data["warnings"] == []
    assert data["not_relevant_window_days"] == 90
    assert [issue["key"] for issue in data["scope_issues"]] == [issue["key"] for issue in scope]
    assert [issue["key"] for issue in data["not_relevant_issues"]] == [issue["key"] for issue in excluded]
    assert "35.0.0" in fetch.call_args_list[0].args[4]
    assert "updated >= -90d" in fetch.call_args_list[1].args[4]
    assert all(call.kwargs["require_complete"] for call in fetch.call_args_list)
    assert list_pages.call_args.kwargs["require_complete"]
    write.assert_not_called()


def test_missing_freeze_and_excluded_scope_are_explicit(client):
    page, children = _target()
    page["storage"] = "<p>No freeze date</p>"
    with patch.object(confluence, "list_child_pages", return_value=children), \
            patch.object(confluence, "get_confluence_page", return_value=page), \
            patch.object(jira, "fetch_release_issues_with_comments", return_value={"issues": []}) as fetch:
        response = client.get(URL, headers=HEADERS, params={"include_not_relevant": "false"})
    assert response.status_code == 200
    data = response.json()
    assert not data["evaluation_complete"] and len(data["warnings"]) == 2
    assert data["freeze_source"] == "unavailable" and data["summary"]["semaphore"] == "GREEN"
    assert fetch.call_count == 1


def test_builtin_agent_can_exclude_not_relevant(client):
    page, children = _target()
    spec = json.loads((Path(__file__).parent.parent / "openapi_copilot.json").read_text())
    _, dispatch = build_tools(spec)
    operation = next(name for name, value in dispatch.items()
                     if value["path"] == "/api/v1/release-plan/{version}/readiness")

    class Transport:
        @staticmethod
        def request(method, url, **kwargs):
            return client.request(method, urlsplit(url).path, headers=kwargs["headers"], params=kwargs["params"])

    with patch.object(confluence, "list_child_pages", return_value=children), \
            patch.object(confluence, "get_confluence_page", return_value=page), \
            patch.object(jira, "fetch_release_issues_with_comments", return_value={"issues": []}) as fetch:
        result = json.loads(dispatch_tool(operation, {"version": "999.0.0", "include_not_relevant": False},
                                          dispatch, "http://testserver", "test-key", {}, Transport))
    assert result["include_not_relevant"] is False and result["evaluation_complete"] is False
    assert fetch.call_count == 1


def test_not_relevant_duplicates_in_release_scope_are_removed(client):
    page, children = _target()
    issues = json.loads(FIXTURE.read_text())["issues"]
    with patch.object(confluence, "list_child_pages", return_value=children), \
            patch.object(confluence, "get_confluence_page", return_value=page), \
            patch.object(jira, "fetch_release_issues_with_comments",
                         side_effect=[{"issues": issues[:1]}, {"issues": issues[:2]}]):
        response = client.get(URL, headers=HEADERS)
    assert response.status_code == 200
    data = response.json()
    assert data["scope_issue_count"] == 1 and data["not_relevant_issue_count"] == 1
    assert data["not_relevant_issues"][0]["key"] == issues[1]["key"]


def test_manual_freeze_used_only_when_page_lacks_one(client):
    page, children = _target()
    with patch.object(confluence, "list_child_pages", return_value=children), \
            patch.object(confluence, "get_confluence_page", return_value=page), \
            patch.object(jira, "fetch_release_issues_with_comments", return_value={"issues": []}):
        response = client.get(URL, headers=HEADERS, params={"freeze_date": "2026-01-01"})
        page["storage"] = "<p>No freeze date</p>"
        manual = client.get(URL, headers=HEADERS, params={"freeze_date": "2026-01-01"})
    assert response.json()["freeze_date"] == "2026-10-23"
    assert manual.json()["freeze_date"] == "2026-01-01" and manual.json()["freeze_source"] == "manual"


@pytest.mark.parametrize("failure", ["calendar", "jira", "not_relevant"])
def test_upstream_errors_are_safe_and_never_return_partial_success(client, failure):
    page, children = _target()
    children = {"error": "private-upstream-detail"} if failure == "calendar" else children
    responses = [{"error": "private-upstream-detail"}] if failure == "jira" else [
        {"issues": []}, {"error": "private-upstream-detail"}]
    with patch.object(confluence, "list_child_pages", return_value=children), \
            patch.object(confluence, "get_confluence_page", return_value=page), \
            patch.object(jira, "fetch_release_issues_with_comments", side_effect=responses):
        response = client.get(URL, headers=HEADERS)
    assert response.status_code == 500
    assert "private-upstream-detail" not in response.text and "ref" in response.json()["detail"]


def test_invalid_and_missing_configuration(client, monkeypatch):
    assert client.get(URL).status_code in (401, 403)
    assert client.get("/api/v1/release-plan/invalid/readiness", headers=HEADERS).status_code == 422
    assert client.get(URL, headers=HEADERS, params={"freeze_date": "tomorrow"}).status_code == 422
    monkeypatch.delenv("RELEASE_PLAN_PARENT_PAGE")
    assert client.get(URL, headers=HEADERS).status_code == 400
