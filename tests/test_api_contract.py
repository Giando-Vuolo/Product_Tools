"""Contract and authentication checks for every registered agent API operation."""
import base64
import io
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader

from test_api import api


OPERATIONS = [
    (route.path, method)
    for route in api.app.routes
    if route.path.startswith("/api/v1/")
    for method in sorted(route.methods)
]

REQUIRED_BODY_OPERATIONS = [
    (path, method.upper())
    for path, methods in api.app.openapi()["paths"].items()
    for method, operation in methods.items()
    if "requestBody" in operation
    and api.app.openapi()["components"]["schemas"][
        operation["requestBody"]["content"]["application/json"]["schema"]["$ref"].split("/")[-1]
    ].get("required")
]


@pytest.fixture
def api_client(monkeypatch, tmp_path):
    monkeypatch.setenv("API_KEY", "isolated-test-key")
    monkeypatch.setenv("AGENT_APPROVAL_DB", str(tmp_path / "approvals.sqlite3"))
    return TestClient(api.app)


@pytest.mark.parametrize(("path", "method"), OPERATIONS)
def test_all_operations_require_api_key(api_client, path, method):
    url = path.replace("{request_id}", "test-request")
    assert api_client.request(method, url, json={}).status_code in (401, 403)
    assert api_client.request(method, url, json={}, headers={"X-API-Key": "wrong"}).status_code == 401


@pytest.mark.parametrize(("path", "method"), REQUIRED_BODY_OPERATIONS)
def test_required_request_fields_are_validated(api_client, path, method):
    response = api_client.request(method, path, json={}, headers={"X-API-Key": "isolated-test-key"})
    assert response.status_code == 422
    assert response.json()["detail"]


def test_static_agent_contract_matches_registered_operations():
    spec = json.loads((Path(__file__).resolve().parents[1] / "openapi_copilot.json").read_text())
    runtime = api.app.openapi()
    assert set(spec["paths"]) == set(runtime["paths"])
    assert spec["components"]["securitySchemes"]["APIKeyHeader"] == runtime["components"]["securitySchemes"]["APIKeyHeader"]
    for path, methods in runtime["paths"].items():
        assert set(spec["paths"][path]) == set(methods), path
        for method, operation in methods.items():
            static = spec["paths"][path][method]
            assert static["operationId"] == operation["operationId"], path
            assert static["security"] == operation["security"] == [{"APIKeyHeader": []}], path
            assert set(static["responses"]) == set(operation["responses"]), path
    for model in ("GenerateSprintReviewPdfRequest", "SprintKpiSnapshotRequest", "PdfResponse", "PptxResponse",
                  "ReleaseReadinessResponse"):
        assert (set(spec["components"]["schemas"][model]["properties"])
                == set(runtime["components"]["schemas"][model]["properties"]))
    for path in ("/api/v1/sprint-review/generate-pdf",
                 "/api/v1/sprint-review/workspaces/{workspace_id}/generate-pdf",
                 "/api/v1/quarterly-planner/generate-progress-pptx"):
        assert (spec["paths"][path]["post"]["responses"]["200"]
                == runtime["paths"][path]["post"]["responses"]["200"])


def test_sprint_review_pdf_renders_headlessly_with_kpis_and_releases(api_client, monkeypatch):
    from utils import pdf_helpers

    class NoSession:
        def __getattr__(self, name):
            raise AssertionError(f"PDF accessed Streamlit session: {name}")

        def get(self, *args):
            raise AssertionError("PDF accessed Streamlit session")

    monkeypatch.setattr(pdf_helpers.st, "session_state", NoSession())
    monkeypatch.setenv("JIRA_SERVER", "https://jira.example")
    item = {"Type": "Story", "Key": "P-1", "Summary": "Reviewed topic", "Status": "Done",
            "Epic": "Epic", "Fix Version": "1.2", "Labels": "Blue", "Demo": True, "Assignee": "Presenter"}
    request = {
        "overview_df": [item],
        "outlook_df": [],
        "project_name": "Test Project",
        "sprint_number": "Sprint 42",
        "sprint_review_label_order": ["Blue"],
        "include_sprint_kpis": True,
        "sprint_kpi_selection": ["Coverage %"],
        "current_sprint_metrics": {"quality": {"Coverage %": "91.2%"}},
        "next_release_df": [{"Version": "1.2", "Target Date": "2027-01-01", "Comments": "Release description"}],
        "custom_tables": [{"title": "Custom information", "position": "After Demo Table",
                           "df": [{"Key": "P-2", "Labels": "Blue"}]}],
    }
    response = api_client.post("/api/v1/sprint-review/generate-pdf", json=request,
                               headers={"X-API-Key": "isolated-test-key"})
    assert response.status_code == 200, response.text
    pdf = base64.b64decode(response.json()["pdf_base64"], validate=True)
    text = "\n".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(pdf)).pages)
    for expected in ("Sprint 42", "Reviewed topic", "Presenter", "Blue", "Custom information",
                     "Sprint KPI Summary:", "91.2%", "Target Releases", "Release description"):
        assert expected in text
