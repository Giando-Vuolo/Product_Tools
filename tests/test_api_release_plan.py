"""Read-only Release Plan preview uses the same guards and rules as the UI."""
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from test_api import api
from test_release_plan_helpers import PARENT, load, response as upstream_response
from utils import confluence_helpers as confluence, jira_helpers as jira, release_plan_helpers as rp


URL = "/api/v1/release-plan/35.0.0/post-actions"
HEADERS = {"X-API-Key": "test-key"}


@pytest.fixture
def client(monkeypatch):
    for key, value in {
        "API_KEY": "test-key", "JIRA_SERVER": "https://jira.example", "JIRA_API_TOKEN": "test-jira",
        "CONFLUENCE_SERVER": "https://confluence.example", "CONFLUENCE_API_TOKEN": "test-conf",
        "RELEASE_PLAN_PARENT_PAGE": PARENT,
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("RELEASE_PLAN_TITLE_TEMPLATE", raising=False)
    monkeypatch.delenv("RELEASE_FIXVERSION_LABEL", raising=False)
    return TestClient(api.app)


def test_preview_matches_shared_rules_and_never_writes(client):
    page = load("confluence_page_35.json")
    issues = [{
        "key": "RECALLTWO-100", "fields": {
            "description": "POST-ACTION: Run the migration",
            "reporter": {"displayName": "Alice"},
            "comment": {"comments": [{"id": "1", "author": {"displayName": "Bob"},
                                       "body": "POST-ACTION: Notify team"}], "total": 1},
        },
    }]
    target = {"id": page["id"], "title": "Release Plan 35.0.0", "url": "https://confluence.example/page"}
    with patch.object(confluence, "list_child_pages", return_value={"results": [target]}) as children, \
            patch.object(confluence, "get_confluence_page", return_value=page), \
            patch.object(jira, "fetch_release_issues_with_comments", return_value={"issues": issues}) as fetch, \
            patch.object(confluence, "update_confluence_page") as update:
        response = client.get(URL, headers=HEADERS)
    assert response.status_code == 200, response.text
    expected = rp.build_preview(page, issues, "35.0.0", rp.DEFAULT_FIX_VERSION_LABEL,
                                "https://jira.example", PARENT)["plan"]
    body = response.json()
    assert body["issue_count"] == 1
    assert [action["text"] for action in body["new_actions"]] == [action.text for action in expected.new_actions]
    assert [action["text"] for action in body["already_present"]] == [action.text for action in expected.skipped]
    assert children.call_args.kwargs["require_complete"]
    assert fetch.call_args.kwargs["require_complete"]
    update.assert_not_called()


def test_guard_failure_prevents_jira_fetch_and_sanitizes_error(client):
    page = load("confluence_page_other_space.json")
    target = {"id": page["id"], "title": "Release Plan 35.0.0", "url": ""}
    with patch.object(confluence, "list_child_pages", return_value={"results": [target]}), \
            patch.object(confluence, "get_confluence_page", return_value=page), \
            patch.object(jira, "fetch_release_issues_with_comments") as fetch:
        response = client.get(URL, headers=HEADERS)
    assert response.status_code == 500 and "ref" in response.json()["detail"]
    fetch.assert_not_called()


@pytest.mark.parametrize("helper", ["children", "jira"])
def test_upstream_errors_are_not_exposed(client, helper):
    page = load("confluence_page_35.json")
    target = {"id": page["id"], "title": "Release Plan 35.0.0", "url": ""}
    children = {"error": "private-token"} if helper == "children" else {"results": [target]}
    with patch.object(confluence, "list_child_pages", return_value=children), \
            patch.object(confluence, "get_confluence_page", return_value=page), \
            patch.object(jira, "fetch_release_issues_with_comments", return_value={"error": "private-token"}):
        response = client.get(URL, headers=HEADERS)
    assert response.status_code == 500
    assert "private-token" not in response.text


def test_invalid_or_unconfigured_requests(client, monkeypatch):
    assert client.get(URL).status_code in (401, 403)
    assert client.get("/api/v1/release-plan/not-a-version/post-actions", headers=HEADERS).status_code == 422
    monkeypatch.delenv("RELEASE_PLAN_PARENT_PAGE")
    assert client.get(URL, headers=HEADERS).status_code == 400


def test_strict_jira_pagination_fails_on_short_or_duplicate_pages():
    cases = [
        [{"total": 2, "issues": [{"key": "P-1"}]}, {"total": 2, "issues": []}],
        [{"total": 2, "issues": [{"key": "P-1"}]}, {"total": 2, "issues": [{"key": "P-1"}]}],
        [{"issues": []}],
    ]
    for pages in cases:
        with patch.object(jira.requests, "get", side_effect=[upstream_response(page) for page in pages]):
            result = jira.fetch_release_issues_with_comments("https://jira.example", "token", "", "", "jql",
                                                              require_complete=True)
        assert "error" in result


def test_strict_comment_pagination_rejects_repeated_comments():
    issue = {"key": "P-1", "fields": {"comment": {"comments": [], "total": 2}}}
    pages = [
        {"total": 1, "issues": [issue]},
        {"total": 2, "comments": [{"id": "1", "body": "first"}]},
        {"total": 2, "comments": [{"id": "1", "body": "first"}]},
    ]
    with patch.object(jira.requests, "get", side_effect=[upstream_response(page) for page in pages]):
        result = jira.fetch_release_issues_with_comments("https://jira.example", "token", "", "", "jql",
                                                          require_complete=True)
    assert "duplicate" in result["error"]


def test_strict_confluence_pagination_rejects_limit_and_duplicates():
    page = {"results": [{"id": "1", "title": "Plan"}], "_links": {"next": "next"}}
    with patch.object(confluence.requests, "get", return_value=upstream_response(page)):
        limited = confluence.list_child_pages("https://c", "token", "", "", "10",
                                              max_pages=1, require_complete=True)
        duplicate = confluence.list_child_pages("https://c", "token", "", "", "10",
                                                max_pages=2, require_complete=True)
    assert "limit" in limited["error"]
    assert "duplicate" in duplicate["error"]
