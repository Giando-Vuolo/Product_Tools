"""Agent ingestion uses the same Jira transformation as Sprint Review."""
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from test_api import api
from test_sprint_review_jira import _issue, _resp
from utils import sprint_review_jira as srj


HEADERS = {"X-API-Key": "test-key"}
URL = "/api/v1/sprint-review/ingest"


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("API_KEY", "test-key")
    monkeypatch.setenv("JIRA_SERVER", "https://jira.example")
    monkeypatch.setenv("JIRA_API_TOKEN", "test-token")
    return TestClient(api.app)


def test_sprint_ingestion_paginates_and_produces_workbook_rows(client):
    pages = [
        _resp(200, {"total": 3, "issues": [_issue("P-1"), _issue("P-2", type_name="Bug")]}),
        _resp(200, {"total": 3, "issues": [_issue("P-3", type_name="Task")]}),
    ]
    with patch.object(srj.requests, "get", side_effect=pages) as get:
        response = client.post(URL, headers=HEADERS, json={"query": "42", "section": "outlook",
                                                           "include_raw_status": True})
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["count"] == 3 and result["section"] == "outlook"
    assert [row["Key"] for row in result["items"]] == ["P-1", "P-2", "P-3"]
    assert result["items"][0] == srj.issue_to_row(_issue("P-1"), include_raw_status=True)
    assert "resolution is empty" in get.call_args_list[0].kwargs["params"]["jql"]
    assert get.call_args_list[1].kwargs["params"]["startAt"] == 2
    pdf = client.post("/api/v1/sprint-review/generate-pdf", headers=HEADERS,
                      json={"overview_df": result["items"], "outlook_df": []})
    assert pdf.status_code == 200, pdf.text


def test_ingestion_fetches_beyond_first_hundred_issues(client):
    first_page = [_issue(f"P-{i}") for i in range(1, 101)]
    with patch.object(srj.requests, "get", side_effect=[
        _resp(200, {"total": 101, "issues": first_page}),
        _resp(200, {"total": 101, "issues": [_issue("P-101")]}),
    ]) as get:
        response = client.post(URL, headers=HEADERS, json={"query": "42"})
    assert response.status_code == 200
    assert response.json()["count"] == 101
    assert response.json()["items"][-1]["Key"] == "P-101"
    assert get.call_args_list[1].kwargs["params"]["startAt"] == 100


def test_jql_and_type_filter_match_workbook(client):
    issues = [_issue("P-1"), _issue("P-2", type_name="Bug")]
    with patch.object(srj.requests, "get", return_value=_resp(200, {"total": 2, "issues": issues})) as get:
        response = client.post(URL, headers=HEADERS, json={"query": "project = P", "query_type": "jql",
                                                           "section": "outlook", "issue_types": ["Bug"]})
    assert response.status_code == 200
    assert [row["Key"] for row in response.json()["items"]] == ["P-2"]
    assert get.call_args.kwargs["params"]["jql"] == "project = P"
    assert "Raw Status" not in response.json()["items"][0]


def test_all_types_preserves_unrecognized_jira_types(client):
    with patch.object(srj.requests, "get", return_value=_resp(
            200, {"total": 1, "issues": [_issue("P-1", type_name="Epic")]})):
        response = client.post(URL, headers=HEADERS, json={"query": "42", "include_all_types": True})
    assert response.status_code == 200
    assert response.json()["items"][0]["Type"] == "Epic"


def test_empty_result_and_empty_selection(client):
    with patch.object(srj.requests, "get", return_value=_resp(200, {"total": 0, "issues": []})) as get:
        response = client.post(URL, headers=HEADERS, json={"query": "42", "issue_types": []})
    assert response.json() == {"section": "overview", "items": [], "count": 0}
    assert "issuetype in ('')" in get.call_args.kwargs["params"]["jql"]


@pytest.mark.parametrize("pages", [
    [{"issues": []}],
    [{"total": 1, "issues": []}],
    [{"total": 10001, "issues": []}],
    [{"total": 2, "issues": [_issue("P-1")]}, {"total": 3, "issues": [_issue("P-2")]}],
    [{"total": 2, "issues": [_issue("P-1")]}, {"total": 2, "issues": [_issue("P-1")]}],
])
def test_unverifiable_results_fail_closed(client, pages):
    with patch.object(srj.requests, "get", side_effect=[_resp(200, page) for page in pages]):
        response = client.post(URL, headers=HEADERS, json={"query": "42"})
    assert response.status_code == 500
    assert "ref" in response.json()["detail"]


def test_jira_errors_are_sanitized(client):
    with patch.object(srj.requests, "get", return_value=_resp(401, text="private-token")):
        response = client.post(URL, headers=HEADERS, json={"query": "42"})
    assert response.status_code == 500
    assert "private-token" not in response.text


def test_invalid_requests_and_unconfigured_jira(client, monkeypatch):
    assert client.post(URL, json={"query": "42"}).status_code in (401, 403)
    assert client.post(URL, headers=HEADERS, json={"query": " "}).status_code == 422
    assert client.post(URL, headers=HEADERS, json={"query": "42", "issue_types": ["invalid"]}).status_code == 422
    monkeypatch.delenv("JIRA_API_TOKEN")
    assert client.post(URL, headers=HEADERS, json={"query": "42"}).status_code == 400


def test_sprint_name_quotes_are_escaped():
    assert srj.build_sprint_jql("Team's Sprint", True, False, ["Bug"]) == (
        r"sprint = 'Team\'s Sprint' AND issuetype in ('Bug')")
