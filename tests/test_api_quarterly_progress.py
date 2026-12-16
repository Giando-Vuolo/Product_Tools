import base64
import io
import json
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

import pandas as pd
import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader

from test_api import api
from test_api_quarterly_ingest import Response, issue
from utils import jira_helpers, quarterly_jira
from utils.agent_api_client import build_tools, dispatch_tool
from utils.quarterly_planner_helpers import prepare_quarterly_progress_for_presentation

URL = "/api/v1/quarterly-progress/ingest"
HEADERS = {"X-API-Key": "test-key"}
REQUEST = {"project": "ABC", "committed_label": "committed", "quarter_label": "Q1",
           "team_labels": ["Backend", "Frontend"]}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("API_KEY", "test-key")
    monkeypatch.setenv("JIRA_SERVER", "https://jira.example")
    monkeypatch.setenv("JIRA_API_TOKEN", "test-token")
    return TestClient(api.app)


EPICS = [
    issue("ABC-1", summary="First Epic", status={"name": "In progress"}, labels=["Backend"],
          customfield_999={"key": "INIT-1"}, fixVersions=[], assignee={"displayName": "Ann"}),
    issue("ABC-2", summary="Second Epic", status={"name": "Closed"}, labels=["Frontend"], fixVersions=[]),
]
CHILDREN = [
    issue("ABC-10", status={"name": "To Do"}, customfield_10014="ABC-1"),
    issue("ABC-11", status={"name": "In Progress"}, customfield_10014="ABC-1"),
    issue("ABC-12", status={"name": "Closed"}, customfield_10014="ABC-1"),
]


def jira_get(url, **kwargs):
    if url.endswith("/field"):
        return Response([{"id": "customfield_999", "name": "Parent Link"}])
    params = kwargs["params"]
    query = params["jql"]
    if query.startswith("project"):
        result = EPICS
    elif query.startswith('"Epic Link"'):
        result = CHILDREN
    elif query.startswith("key in"):
        result = [issue("INIT-1", summary="Initiative")]
    else:
        raise AssertionError(query)
    start = params.get("startAt", 0)
    page = result[start:start + 1] if "startAt" in params else result
    return Response({"total": len(result), "startAt": start, "issues": page})


def test_progress_matches_ui_calculation_and_preserves_workspace(client):
    raw = pd.DataFrame([
        {"Key": "ABC-1", "Summary": "First Epic", "Raw Status": "In progress", "Epic": "-",
         "Status": "In Progress", "Fix Version": "", "Assignee": "Ann", "Labels": "Backend"},
        {"Key": "ABC-2", "Summary": "Second Epic", "Raw Status": "Closed", "Epic": "-",
         "Status": "Done", "Fix Version": "", "Assignee": "Unassigned", "Labels": "Frontend"},
    ])
    with patch.object(jira_helpers, "fetch_jira_tickets_dataset", return_value=raw), \
            patch.object(jira_helpers, "fetch_epic_parent_links", return_value={"ABC-1": "INIT-1 - Initiative",
                                                                                "ABC-2": "-"}), \
            patch.object(quarterly_jira.requests, "get", side_effect=jira_get), \
            patch.object(quarterly_jira.requests, "post") as write:
        expected = jira_helpers.build_quarterly_epic_progress_table(
            "https://jira.example", "token", "committed", "Q1", "Quarterly Epic Progress",
            "Quarterly Progress", "", "", project_key="ABC", include_parent_link=True)
        expected = prepare_quarterly_progress_for_presentation(
            expected["df"].drop(columns=["Select"]), REQUEST["team_labels"]).to_dict(orient="records")
        response = client.post(URL, headers=HEADERS, json=REQUEST)
    assert response.status_code == 200, response.text
    assert response.json() == {"items": expected, "count": 2}
    assert response.json()["items"][0]["Completion"] == "50%"
    assert response.json()["items"][0]["Closed / Resolved"] == 1
    assert response.json()["items"][1]["Completion"] == "-"
    write.assert_not_called()


@pytest.mark.parametrize("failure", ["field", "epic", "child", "parent", "missing-status", "missing-link"])
def test_progress_fails_closed_and_sanitizes_errors(client, failure):
    def broken(url, **kwargs):
        if failure == "field" and url.endswith("/field"):
            return Response("private-detail", 500)
        if not url.endswith("/field"):
            query = kwargs["params"]["jql"]
            if ((failure == "epic" and query.startswith("project"))
                    or (failure == "child" and query.startswith('"Epic Link"'))
                    or (failure == "parent" and query.startswith("key in"))):
                return Response("private-detail", 500)
            if failure == "missing-status" and query.startswith('"Epic Link"'):
                return Response({"total": 1, "issues": [issue("ABC-20", customfield_10014="ABC-1")]})
            if failure == "missing-link" and query.startswith('"Epic Link"'):
                return Response({"total": 1, "issues": [issue("ABC-20", status={"name": "Open"})]})
        return jira_get(url, **kwargs)

    with patch.object(quarterly_jira.requests, "get", side_effect=broken):
        response = client.post(URL, headers=HEADERS, json=REQUEST)
    assert response.status_code == 500 and "private-detail" not in response.text


def test_empty_and_invalid_requests(client, monkeypatch):
    assert client.post(URL, json=REQUEST).status_code in (401, 403)
    assert client.post(URL, headers=HEADERS, json={**REQUEST, "quarter_label": " "}).status_code == 422
    with patch.object(quarterly_jira.requests, "get", side_effect=[
        Response([]), Response({"total": 0, "issues": []})
    ]):
        assert client.post(URL, headers=HEADERS, json=REQUEST).json() == {"items": [], "count": 0}
    monkeypatch.delenv("JIRA_SERVER")
    assert client.post(URL, headers=HEADERS, json=REQUEST).status_code == 400


@pytest.mark.parametrize("query_prefix", ["project", '"Epic Link"', "key in"])
def test_incomplete_pagination_in_any_search_fails(client, query_prefix):
    def incomplete(url, **kwargs):
        if not url.endswith("/field") and kwargs["params"]["jql"].startswith(query_prefix):
            return Response({"total": 2, "issues": []})
        return jira_get(url, **kwargs)

    with patch.object(quarterly_jira.requests, "get", side_effect=incomplete):
        assert client.post(URL, headers=HEADERS, json=REQUEST).status_code == 500


def test_ingested_rows_can_generate_progress_pdf(client):
    with patch.object(quarterly_jira.requests, "get", side_effect=jira_get):
        result = client.post(URL, headers=HEADERS, json=REQUEST)
    assert result.status_code == 200
    response = client.post("/api/v1/quarterly-planner/generate-progress-pdf", headers=HEADERS,
                           json={"progress_df": result.json()["items"], "title": "Quarterly progress"})
    assert response.status_code == 200, response.text
    pdf = base64.b64decode(response.json()["pdf_base64"], validate=True)
    text = "\n".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(pdf)).pages)
    assert "First Epic" in text and "50%" in text


def test_agent_tool_schema_and_dispatch(client):
    spec = json.loads((Path(__file__).parent.parent / "openapi_copilot.json").read_text())
    tools, dispatch = build_tools(spec)
    operation = next(name for name, value in dispatch.items() if value["path"] == URL)
    params = next(tool["function"]["parameters"] for tool in tools if tool["function"]["name"] == operation)
    assert set(params["required"]) == {"committed_label", "quarter_label"}
    assert params["properties"]["team_labels"]["items"]["type"] == "string"

    class Transport:
        @staticmethod
        def request(method, url, **kwargs):
            return client.request(method, urlsplit(url).path, headers=kwargs["headers"],
                                  params=kwargs["params"], json=kwargs.get("json"))

    with patch.object(quarterly_jira.requests, "get", side_effect=jira_get):
        result = json.loads(dispatch_tool(operation, REQUEST, dispatch, "http://local", "test-key", {}, Transport))
    assert result["count"] == 2 and result["items"][0]["Completion"] == "50%"
