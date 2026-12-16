import base64
import io
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader

from test_api import api
from utils import agent_workspaces


ROOT = "/api/v1/sprint-review/workspaces"
HEADERS = {"X-API-Key": "test-key"}
ITEM = {"Key": "P-1", "Summary": "Included topic", "Epic": "Epic", "Status": "Done",
        "Fix Version": "1.0", "Type": "Story", "Labels": "", "Sprint Review": True}


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("API_KEY", "test-key")
    monkeypatch.setenv("AGENT_WORKSPACE_DB", str(tmp_path / "workspaces.sqlite3"))
    monkeypatch.setattr("utils.persistence.DATA_DIR", str(tmp_path / "ui"))
    return TestClient(api.app)


def test_create_edit_read_and_export_independent_workspaces(client, tmp_path):
    created = client.post(ROOT, headers=HEADERS, json={"overview_df": [ITEM]}).json()
    other = client.post(ROOT, headers=HEADERS, json={"project_name": "Other project"}).json()
    assert created["id"] != other["id"] and created["revision"] == 1
    workspace_url = f"{ROOT}/{created['id']}"
    document = created["document"]
    document["overview_df"].append({**ITEM, "Key": "P-2", "Summary": "Excluded topic", "Sprint Review": False})
    document["include_sprint_kpis"] = True
    document["sprint_kpi_selection"] = ["Committed"]
    document["current_sprint_metrics"] = {"items": {"Committed": "2"}}
    response = client.put(workspace_url, headers=HEADERS, json={"revision": 1, "document": document})
    assert response.status_code == 200 and response.json()["revision"] == 2
    assert client.get(workspace_url, headers=HEADERS).json() == response.json()
    assert client.get(f"{ROOT}/{other['id']}", headers=HEADERS).json()["document"]["overview_df"] == []
    assert not (tmp_path / "ui").exists()
    pdf_response = client.post(f"{workspace_url}/generate-pdf", headers=HEADERS)
    assert pdf_response.status_code == 200, pdf_response.text
    pdf = base64.b64decode(pdf_response.json()["pdf_base64"], validate=True)
    text = "\n".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(pdf)).pages)
    assert "Included topic" in text and "Excluded topic" not in text and "Committed" in text
    assert client.delete(workspace_url, params={"revision": 2}, headers=HEADERS).status_code == 204
    assert client.get(workspace_url, headers=HEADERS).status_code == 404
    assert client.get(f"{ROOT}/{other['id']}", headers=HEADERS).status_code == 200


def test_stale_revisions_cannot_update_or_delete(client):
    workspace = client.post(ROOT, headers=HEADERS, json={}).json()
    path = f"{ROOT}/{workspace['id']}"
    first = client.put(path, headers=HEADERS, json={"revision": 1, "document": {"project_name": "First"}})
    assert first.status_code == 200
    assert client.put(path, headers=HEADERS, json={"revision": 1, "document": {}}).status_code == 409
    assert client.delete(path, headers=HEADERS, params={"revision": 1}).status_code == 409
    assert client.get(path, headers=HEADERS).json()["document"]["project_name"] == "First"


def test_concurrent_updates_only_one_succeeds(client):
    workspace = client.post(ROOT, headers=HEADERS, json={}).json()
    def update(name):
        return client.put(f"{ROOT}/{workspace['id']}", headers=HEADERS,
                          json={"revision": 1, "document": {"project_name": name}}).status_code
    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = list(pool.map(update, ["One", "Two"]))
    assert sorted(statuses) == [200, 409]


def test_validation_missing_and_size_limits(client, monkeypatch):
    assert client.post(ROOT, json={}).status_code in (401, 403)
    assert client.post(ROOT, headers=HEADERS, json={"unknown": True}).status_code == 422
    assert client.post(ROOT, headers=HEADERS, json={"overview_df": [{"Key": "P-1"}]}).status_code == 422
    assert client.post(ROOT, headers=HEADERS, json={"overview_df": [{**ITEM, "Key": None}]}).status_code == 422
    assert client.post(ROOT, headers=HEADERS, json={"overview_df": [{**ITEM, "Sprint Review": "false"}]}).status_code == 422
    assert client.get(f"{ROOT}/missing", headers=HEADERS).status_code == 404
    assert client.put(f"{ROOT}/missing", headers=HEADERS, json={"revision": 1, "document": {}}).status_code == 404
    assert client.delete(f"{ROOT}/missing", headers=HEADERS, params={"revision": 1}).status_code == 404
    monkeypatch.setattr(agent_workspaces, "MAX_WORKSPACE_BYTES", 10)
    assert client.post(ROOT, headers=HEADERS, json={}).status_code == 413
