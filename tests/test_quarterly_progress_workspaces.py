import base64
import io
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient
from pptx import Presentation
from pypdf import PdfReader

from test_api import api
from test_api_quarterly_progress import HEADERS, REQUEST, URL, jira_get
from utils import agent_workspaces, quarterly_jira
from utils.agent_api_client import build_tools, dispatch_tool


ROOT = "/api/v1/quarterly-progress/workspaces"
SPRINT_ROOT = "/api/v1/sprint-review/workspaces"


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("API_KEY", "test-key")
    monkeypatch.setenv("JIRA_SERVER", "https://jira.example")
    monkeypatch.setenv("JIRA_API_TOKEN", "test-token")
    monkeypatch.setenv("AGENT_WORKSPACE_DB", str(tmp_path / "workspaces.sqlite3"))
    monkeypatch.setattr("utils.persistence.DATA_DIR", str(tmp_path / "ui"))
    return TestClient(api.app)


def _create_with_ingested_rows(client):
    with patch.object(quarterly_jira.requests, "get", side_effect=jira_get):
        response = client.post(URL, headers=HEADERS, json=REQUEST)
    assert response.status_code == 200
    response = client.post(ROOT, headers=HEADERS, json={
        "items": response.json()["items"], "team_labels": ["Backend", "Frontend"],
        "template": "builtin", "title": "Quarterly draft",
    })
    assert response.status_code == 201, response.text
    return response.json()


def test_ingest_edit_persist_and_export_reports(client, tmp_path):
    workspace = _create_with_ingested_rows(client)
    path = f"{ROOT}/{workspace['id']}"
    document = workspace["document"]
    document["items"][0]["Presentation update"] = "Approved delivery update"
    document["items"][0]["Labels"] = "Frontend"
    document["items"][0]["Team"] = "wrong"
    document["items"] = document["items"][:1]
    saved = client.put(path, headers=HEADERS, json={"revision": 1, "document": document})
    assert saved.status_code == 200, saved.text
    assert saved.json()["revision"] == 2
    assert saved.json()["document"]["items"][0]["Team"] == "Frontend"
    assert client.get(path, headers=HEADERS).json() == saved.json()
    pdf_response = client.post(path + "/generate-pdf", headers=HEADERS)
    pptx_response = client.post(path + "/generate-pptx", headers=HEADERS)
    assert pdf_response.status_code == 200, pdf_response.text
    assert pptx_response.status_code == 200, pptx_response.text
    pdf = base64.b64decode(pdf_response.json()["pdf_base64"], validate=True)
    pptx = base64.b64decode(pptx_response.json()["pptx_base64"], validate=True)
    pdf_text = "\n".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(pdf)).pages)
    presentation = Presentation(io.BytesIO(pptx))
    pptx_text = "\n".join(
        shape.text if shape.has_text_frame else "\n".join(cell.text for row in shape.table.rows for cell in row.cells)
        for slide in presentation.slides for shape in slide.shapes if shape.has_text_frame or shape.has_table
    )
    for text in (pdf_text, pptx_text):
        assert "First Epic" in text and "Approved delivery update" in text and "Second Epic" not in text
    assert client.get(path, headers=HEADERS).json()["revision"] == 2
    assert not (tmp_path / "ui").exists()
    assert client.delete(path, headers=HEADERS, params={"revision": 2}).status_code == 204
    assert client.get(path, headers=HEADERS).status_code == 404


def test_separate_types_and_revision_conflicts(client):
    quarterly = client.post(ROOT, headers=HEADERS, json={}).json()
    sprint = client.post(SPRINT_ROOT, headers=HEADERS, json={}).json()
    assert client.get(f"{ROOT}/{sprint['id']}", headers=HEADERS).status_code == 404
    assert client.get(f"{SPRINT_ROOT}/{quarterly['id']}", headers=HEADERS).status_code == 404
    assert client.delete(f"{ROOT}/{sprint['id']}", headers=HEADERS, params={"revision": 1}).status_code == 404
    assert client.post(f"{ROOT}/{quarterly['id']}/generate-pdf", headers=HEADERS).status_code == 422
    def update(title):
        document = {**quarterly["document"], "title": title}
        return client.put(f"{ROOT}/{quarterly['id']}", headers=HEADERS,
                          json={"revision": 1, "document": document}).status_code
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(update, ["One", "Two"])) == [200, 409]
    assert client.delete(f"{ROOT}/{quarterly['id']}", headers=HEADERS, params={"revision": 1}).status_code == 409


def test_validation_and_size_limit(client, monkeypatch):
    assert client.post(ROOT, json={}).status_code in (401, 403)
    workspace = _create_with_ingested_rows(client)
    doc = workspace["document"]
    path = f"{ROOT}/{workspace['id']}"
    assert client.put(path, headers=HEADERS, json={"revision": 1, "document": {**doc, "unknown": 1}}).status_code == 422
    row = doc["items"][0]
    for changes in ({"To Do": -1}, {"To Do": "1"}, {"Include in delivery roadmap": "false"}):
        bad = {**doc, "items": [{**row, **changes}]}
        assert client.put(path, headers=HEADERS, json={"revision": 1, "document": bad}).status_code == 422
    assert client.put(path, headers=HEADERS, json={"revision": 1,
                      "document": {**doc, "items": [row, row]}}).status_code == 422
    assert client.post(ROOT, headers=HEADERS, json={"primary_color": "bad"}).status_code == 422
    monkeypatch.setattr(agent_workspaces, "MAX_WORKSPACE_BYTES", 10)
    assert client.post(ROOT, headers=HEADERS, json={}).status_code == 413


def test_grouped_reports_use_saved_layout_and_derived_team(client):
    workspace = _create_with_ingested_rows(client)
    document = {**workspace["document"], "by_initiative": True, "subtitle": "Report context"}
    document["items"][0]["Labels"] = "Frontend"
    saved = client.put(f"{ROOT}/{workspace['id']}", headers=HEADERS,
                       json={"revision": 1, "document": document})
    assert saved.status_code == 200
    with patch.object(api, "build_quarterly_progress_slide_pdf", return_value=b"%PDF-test") as pdf, \
            patch.object(api, "build_quarterly_progress_pptx", return_value=b"pptx") as pptx:
        assert client.post(f"{ROOT}/{workspace['id']}/generate-pdf", headers=HEADERS).status_code == 200
        assert client.post(f"{ROOT}/{workspace['id']}/generate-pptx", headers=HEADERS).status_code == 200
    for call in (pdf.call_args, pptx.call_args):
        assert call.kwargs["by_initiative"] is True and call.kwargs["template_path"] is None
        assert call.kwargs["team_labels"] == ["Backend", "Frontend"]
        row = call.args[0].set_index("Key").loc["ABC-1"]
        assert row["Team"] == "Frontend"
    assert pdf.call_args.args[3] == "Report context"
    assert pptx.call_args.args[3] == "Report context"


def test_agent_tools_chain_workspace_report(client):
    spec = json.loads((Path(__file__).parent.parent / "openapi_copilot.json").read_text())
    tools, dispatch = build_tools(spec)
    def name(method, path):
        return next(key for key, op in dispatch.items() if op["method"] == method and op["path"] == path)

    class Transport:
        @staticmethod
        def request(method, url, **kwargs):
            return client.request(method, urlsplit(url).path, headers=kwargs["headers"],
                                  params=kwargs["params"], json=kwargs.get("json"))

    artifacts = {}
    def call(method, path, args):
        return json.loads(dispatch_tool(name(method, path), args, dispatch, "http://local", "test-key",
                                        artifacts, Transport))
    operation = name("post", ROOT)
    params = next(tool["function"]["parameters"] for tool in tools if tool["function"]["name"] == operation)
    assert params["properties"]["items"]["items"]["properties"]["Summary"]["type"] == "string"
    workspace = call("post", ROOT, {"template": "builtin"})
    assert workspace["revision"] == 1
    with patch.object(quarterly_jira.requests, "get", side_effect=jira_get):
        items = call("post", URL, REQUEST)["items"]
    document = {**workspace["document"], "items": items}
    path = ROOT + "/{workspace_id}"
    saved = call("put", path, {"workspace_id": workspace["id"], "revision": 1, "document": document})
    assert saved["revision"] == 2
    exported = call("post", path + "/generate-pptx", {"workspace_id": workspace["id"]})
    assert exported["pptx_base64"] in artifacts
