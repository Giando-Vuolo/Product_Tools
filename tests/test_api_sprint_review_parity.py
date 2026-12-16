"""Exercise Sprint Review scenarios through both the app and the agent API."""
import base64
import io
from unittest.mock import patch

import pandas as pd
import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader
from streamlit.testing.v1 import AppTest

from test_api import api
from test_sprint_review_calendar_releases import calendar_for_today
from test_sprint_review_kpi_calculation import PAGE, _fake_result
from utils import kpi_helpers as kh
from utils import release_calendar as rc
from utils import vanguard_helpers as vg
from utils.sprint_review_helpers import build_sprint_review_pdf


HEADERS = {"X-API-Key": "test-key"}
SOURCE_KEYS = {
    "sonar": ("SONAR_SERVER", "SONAR_TOKEN", "SONAR_COMPONENT"),
    "sbom": ("SBOM_SERVER", "SBOM_API_KEY", "SBOM_API_SECRET", "SBOM_NAMESPACE_ID", "SBOM_APP_ID"),
    "vanguard": ("VANGUARD_PROJECT_ID", "VANGUARD_CLIENT_ID", "VANGUARD_CLIENT_SECRET"),
}
SELECTED_KPIS = [
    "Committed", "Coverage %", "Code Smells", "Security Issues",
    "Dependencies Findings, SBOM PROD", "Dependencies Findings, SBOM PRELIVE",
    "Open findings, Vanguard PROD", "Open findings, Vanguard PRELIVE",
]


@pytest.fixture
def parity_env(monkeypatch, tmp_path):
    monkeypatch.setattr("dotenv.load_dotenv", lambda *args, **kwargs: False)
    monkeypatch.setattr("utils.persistence.DATA_DIR", str(tmp_path))
    for key in ("API_KEY", "JIRA_SERVER", "JIRA_API_TOKEN", "JIRA_EMAIL", "JIRA_AUTH_METHOD",
                "DEFAULT_INCLUDED_TYPES", *(key for keys in SOURCE_KEYS.values() for key in keys)):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("API_KEY", "test-key")
    monkeypatch.setenv("JIRA_SERVER", "https://jira.example")
    monkeypatch.setenv("JIRA_API_TOKEN", "test-token")
    for keys in SOURCE_KEYS.values():
        for key in keys:
            monkeypatch.setenv(key, "configured")
    monkeypatch.setattr(kh, "fetch_sprint_kpi_data", lambda *args: _fake_result())
    monkeypatch.setattr(kh, "historical_sonar_snapshot", lambda end: {
        "Coverage %": {"value": 91.2, "date": "2026-10-15T10:00:00+0000"},
        "Code Smells": {"value": 12, "date": "2026-10-15T10:00:00+0000"},
        "Security Issues": {"value": 3, "date": "2026-10-15T10:00:00+0000"},
    })
    monkeypatch.setattr(kh, "fetch_sonar_component_name", lambda: "Example Service")
    monkeypatch.setattr(kh, "fetch_deduplicated_findings_by_stage", lambda: {
        "stages": {"PROD": {"critical": 1, "high": 2}, "PRELIVE": {"critical": 0, "high": 1}},
        "critical_findings": {"PROD": [{"cve_id": "CVE-2026-1234", "purl": "pkg:pypi/example@1.0",
                                        "components": ["service-a"]}], "PRELIVE": []},
        "missing_stages": [],
    })
    monkeypatch.setattr(vg, "fetch_platform_findings_summary", lambda: {
        "total": 3,
        "accounts": {
            "PROD": {"total": 2, "severity": {"must": 1, "should": 1, "could": 0}},
            "PRELIVE": {"total": 1, "severity": {"must": 0, "should": 1, "could": 0}},
        },
        "musts": [{"id": "m1", "account": "PROD", "title": "Fix encryption",
                   "category": "compliance", "resource": "resource", "region": "eu-west-1",
                   "created": "2026-10-01", "resolve_until": "2026-12-24", "evaluation": "",
                   "urgency": "", "remedy": "Use encryption"}],
    })
    return TestClient(api.app)


def _snapshot(client, **options):
    return client.post("/api/v1/kpis/snapshot", json={"sprint_query": " 42 ", **options}, headers=HEADERS)


def _pdf_text(pdf_bytes):
    return "\n".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(pdf_bytes)).pages)


def _without_capture_times(metrics):
    data = api.SprintKpiSnapshot.model_validate(metrics).model_dump(mode="json")
    for name in ("sbom", "vanguard"):
        if data.get(name):
            data[name].pop("captured_at")
    return data


def test_snapshot_matches_sprint_review_ingestion(parity_env):
    with patch("dotenv.load_dotenv", lambda *args, **kwargs: False):
        app = AppTest.from_file(PAGE, default_timeout=60).run()
        app.text_input(key="ov_sprint_num").set_value("42").run()
        app.button(key="btn_calc_sprint_kpis").click().run()
    assert not app.exception
    response = _snapshot(parity_env)
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["warnings"] == []
    assert _without_capture_times(data["metrics"]) == _without_capture_times(
        app.session_state["current_sprint_metrics"])
    assert data["metrics"]["total_sp"] == "8"
    assert data["metrics"]["achieved_sp"] == "7"
    assert data["metrics"]["quality"] == {
        "Coverage %": "91.2%", "Code Smells": "12", "Security Issues": "3",
        "Dependencies Findings, SBOM PROD": "3", "Dependencies Findings, SBOM PRELIVE": "1",
        "Open findings, Vanguard PROD": "2", "Open findings, Vanguard PRELIVE": "1",
    }


@pytest.mark.parametrize("jira_enabled", [True, False])
@pytest.mark.parametrize("sources", [[], ["sonar"], ["sbom"], ["vanguard"], ["sonar", "sbom", "vanguard"]])
def test_snapshot_matches_shared_calculation_for_source_selection(parity_env, jira_enabled, sources):
    metrics, error, warnings = kh.calculate_current_sprint_metrics(
        "https://jira.example", "test-token", "Personal Access Token (PAT)", "", "42", ["Bug"],
        jira_enabled=jira_enabled, quality_sources=sources)
    assert error is None and not warnings
    response = _snapshot(parity_env, selected_types=["Bug"], jira_enabled=jira_enabled, quality_sources=sources)
    assert response.status_code == 200, response.text
    assert response.json()["requested_quality_sources"] == sources
    assert _without_capture_times(response.json()["metrics"]) == _without_capture_times(metrics)
    assert response.json()["metrics"]["dates"] == "2026-10-05 to 2026-10-16"
    assert response.json()["metrics"]["total_sp"] == ("8" if jira_enabled else "")


@pytest.mark.parametrize(("source", "module", "function"), [
    ("sonar", kh, "historical_sonar_snapshot"),
    ("sbom", kh, "fetch_deduplicated_findings_by_stage"),
    ("vanguard", vg, "fetch_platform_findings_summary"),
])
def test_source_failure_is_sanitized_and_preserves_other_sources(parity_env, monkeypatch, source, module, function):
    def fail(*args):
        raise ValueError("private source detail")

    monkeypatch.setattr(module, function, fail)
    response = _snapshot(parity_env, quality_sources=["sonar", "sbom", "vanguard"])
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["metrics"]["total_sp"] == "8"
    assert data["warnings"] == [{"source": source, "message": "Data incomplete; check server logs."}]
    assert "private source detail" not in response.text
    assert data["metrics"][source] is None or source == "sonar"
    assert all(data["metrics"][other] for other in SOURCE_KEYS if other != source)


@pytest.mark.parametrize("source", ["sonar", "sbom", "vanguard"])
def test_explicit_unconfigured_source_is_rejected(parity_env, monkeypatch, source):
    monkeypatch.delenv(SOURCE_KEYS[source][0])
    response = _snapshot(parity_env, quality_sources=[source])
    assert response.status_code == 400
    assert source in response.json()["detail"]


def test_missing_sbom_stage_is_unavailable_not_zero(parity_env, monkeypatch):
    monkeypatch.setattr(kh, "fetch_deduplicated_findings_by_stage", lambda: {
        "stages": {"PROD": {"critical": 1}},
        "critical_findings": {"PROD": [{"cve_id": "CVE-1", "purl": "pkg:pypi/example@1",
                                         "components": []}]},
        "missing_stages": ["PRELIVE"],
    })
    response = _snapshot(parity_env, quality_sources=["sbom"])
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["warnings"] == [{"source": "sbom", "message": "Data incomplete; check server logs."}]
    assert "Dependencies Findings, SBOM PRELIVE" not in data["metrics"]["quality"]
    pdf_response = parity_env.post("/api/v1/sprint-review/generate-pdf", headers=HEADERS, json={
        "overview_df": [], "outlook_df": [], "include_sprint_kpis": True,
        "sprint_kpi_selection": ["Dependencies Findings, SBOM PRELIVE"],
        "current_sprint_metrics": data["metrics"],
    })
    assert pdf_response.status_code == 200, pdf_response.text
    text = _pdf_text(base64.b64decode(pdf_response.json()["pdf_base64"], validate=True))
    assert "PRELIVE · Critical findings (N/A)" in text
    assert "No critical findings." not in text


def test_sonar_queries_sprint_end_not_today(parity_env, monkeypatch):
    calls = []
    monkeypatch.setattr(kh, "historical_sonar_snapshot", lambda date: calls.append(date) or {})
    response = _snapshot(parity_env, quality_sources=["sonar"])
    assert response.status_code == 200, response.text
    assert calls == [_fake_result()["sprint_end"]]


@pytest.mark.parametrize("failure", [{"error": "private Jira error"}, {"df": pd.DataFrame()}])
def test_unavailable_sprint_never_returns_success(parity_env, monkeypatch, failure):
    monkeypatch.setattr(kh, "fetch_sprint_kpi_data", lambda *args: failure)
    response = _snapshot(parity_env, quality_sources=[])
    assert response.status_code == 500
    assert "private Jira error" not in response.text
    assert "ref" in response.json()["detail"]


def test_snapshot_and_calendar_flow_to_equivalent_pdf(parity_env):
    snapshot = _snapshot(parity_env)
    assert snapshot.status_code == 200, snapshot.text
    metrics = snapshot.json()["metrics"]
    releases = rc.target_next_releases(calendar_for_today()).to_dict(orient="records")
    item = {"Type": "Story", "Key": "P-1", "Summary": "Topic", "Status": "Done",
            "Epic": "Epic", "Fix Version": "1.0", "Labels": ""}
    payload = {
        "overview_df": [item], "outlook_df": [item], "project_name": "Test",
        "sprint_number": "Sprint 42", "primary_color": "#1E3A8A",
        "include_sprint_kpis": True, "sprint_kpi_selection": SELECTED_KPIS,
        "current_sprint_metrics": metrics, "next_release_df": releases,
    }
    response = parity_env.post("/api/v1/sprint-review/generate-pdf", json=payload, headers=HEADERS)
    assert response.status_code == 200, response.text
    api_text = _pdf_text(base64.b64decode(response.json()["pdf_base64"], validate=True))
    config = api.GenerateSprintReviewPdfRequest.model_validate(payload).model_dump()
    config["next_release_df"] = pd.DataFrame(releases)
    config["jira_server"] = "https://jira.example"
    app_text = _pdf_text(build_sprint_review_pdf(pd.DataFrame([item]), pd.DataFrame([item]), config).getvalue())
    assert api_text == app_text
    for expected in ("Committed", "91.2%", "Code Smells", "Security Issues", "SBOM · PROD",
                     "SBOM · PRELIVE", "CVE-2026-1234", "Vanguard · PROD", "Vanguard · PRELIVE",
                     "Fix encryption", "3.0.0", "4.0.0", "First & second", "<production>"):
        assert expected in api_text


@pytest.mark.parametrize(("enabled", "selected", "included", "excluded"), [
    (True, ["Coverage %"], ["Coverage %", "91.2%"], ["Code Smells", "SBOM · PROD", "Vanguard · PROD"]),
    (True, ["Dependencies Findings, SBOM PRELIVE"], ["SBOM · PRELIVE", "Critical 0"],
     ["SBOM · PROD", "CVE-2026-1234", "Vanguard · PROD"]),
    (False, SELECTED_KPIS, [], ["Sprint KPI Summary:", "SonarQube", "SBOM · PROD", "Vanguard · PROD"]),
])
def test_pdf_respects_kpi_selection(parity_env, enabled, selected, included, excluded):
    snapshot = _snapshot(parity_env)
    assert snapshot.status_code == 200, snapshot.text
    response = parity_env.post("/api/v1/sprint-review/generate-pdf", headers=HEADERS, json={
        "overview_df": [], "outlook_df": [], "include_sprint_kpis": enabled,
        "sprint_kpi_selection": selected, "current_sprint_metrics": snapshot.json()["metrics"],
    })
    assert response.status_code == 200, response.text
    text = _pdf_text(base64.b64decode(response.json()["pdf_base64"], validate=True))
    assert all(value in text for value in included)
    assert all(value not in text for value in excluded)


@pytest.mark.parametrize("source", ["sbom", "vanguard"])
def test_pdf_rejects_invalid_snapshot_capture_time(parity_env, source):
    payload = {"overview_df": [], "outlook_df": [], "current_sprint_metrics": {
        source: {"captured_at": "not-a-timestamp"}}}
    response = parity_env.post("/api/v1/sprint-review/generate-pdf", json=payload, headers=HEADERS)
    assert response.status_code == 422
    assert "ISO 8601 timestamp" in response.text


@pytest.mark.parametrize("source", ["sbom", "vanguard"])
def test_pdf_normalizes_capture_timestamp_to_utc(source):
    metrics = {source: {"captured_at": "2026-10-15T12:30:00+02:00", "stages": {}}}
    request = api.GenerateSprintReviewPdfRequest(
        overview_df=[], outlook_df=[], current_sprint_metrics=metrics)
    assert request.current_sprint_metrics[source]["captured_at"].isoformat() == "2026-10-15T10:30:00+00:00"
    assert metrics[source]["captured_at"] == "2026-10-15T12:30:00+02:00"
