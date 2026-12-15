from datetime import datetime
from pathlib import Path
from unittest.mock import Mock

import pandas as pd
from streamlit.testing.v1 import AppTest

from utils import kpi_helpers as kh
from utils import sbom_helpers as sbom
from utils import sonar_helpers as sonar
from utils import vanguard_helpers as vanguard


PAGE = str(Path(__file__).resolve().parents[1] / "tools" / "4_Sprint_KPIs.py")


def sprint_result():
    return {
        "df": pd.DataFrame([{
            "Key": "P-1", "Story Points": 3.0, "Resolved": True, "Is Bug": False,
            "Is Sev A": False, "Is Sev B": False, "Cycle Time (Days)": 2.0,
        }]),
        "sprint_start": datetime(2026, 11, 1), "sprint_end": datetime(2026, 11, 14),
        "sprint_name": "Sprint 1",
    }


SBOM_COUNTS = {"stages": {"PROD": {"critical": 1, "high": 2}},
               "critical_findings": {"PROD": [{"cve_id": "CVE-1", "purl": "pkg:pypi/foo@1", "components": []}]},
               "missing_stages": []}


def test_review_calculates_selected_sources_without_losing_vanguard(monkeypatch):
    dates = []
    monkeypatch.setattr(kh, "fetch_sprint_kpi_data", lambda *args: sprint_result())
    monkeypatch.setattr(kh, "fetch_sonar_kpi_snapshot",
                        lambda end: dates.append(end) or {"Coverage %": {"value": 91.25, "date": "2026-11-13"},
                                                          "Code Smells": {"value": 4, "date": "2026-11-12"}})
    monkeypatch.setattr(kh, "fetch_sonar_component_name", lambda: "Example Service")
    monkeypatch.setattr(kh, "fetch_deduplicated_findings_by_stage", lambda: SBOM_COUNTS)
    summary = {"total": 5, "accounts": {"PROD": {"total": 5, "severity": {"must": 2}}},
               "musts": [{"title": "Finding", "account": "PROD"}]}
    monkeypatch.setattr(vanguard, "fetch_platform_findings_summary", lambda: summary)

    metrics, error, warnings = kh.calculate_current_sprint_metrics(
        "s", "t", "a", "e", "1", [], quality_sources=["sonar", "sbom", "vanguard"])
    assert error is None and not warnings
    assert dates == [datetime(2026, 11, 14)]
    assert metrics["quality"] == {"Coverage %": "91.2%", "Code Smells": "4",
                                  "Dependencies Findings, SBOM PROD": "3", "Open findings, Vanguard PROD": "5"}
    assert metrics["vanguard"]["accounts"]["PROD"]["severity"]["must"] == 2
    assert metrics["vanguard"]["musts"] == summary["musts"]
    assert metrics["sbom"]["stages"]["PROD"] == {"critical": 1, "high": 2}
    assert metrics["sbom"]["critical_findings"] == SBOM_COUNTS["critical_findings"]
    assert metrics["sbom"]["captured_at"].tzinfo is not None
    assert metrics["sonar"] == {"component_name": "Example Service",
                                "dates": {"Coverage %": "2026-11-13", "Code Smells": "2026-11-12"}}


def test_quality_failures_are_independent_and_missing_sprint_end_does_not_use_today(monkeypatch):
    monkeypatch.setattr(kh, "fetch_sprint_kpi_data", lambda *args: {**sprint_result(), "sprint_end": None})
    monkeypatch.setattr(kh, "fetch_sonar_kpi_snapshot", Mock(side_effect=AssertionError("must not be called")))
    monkeypatch.setattr(kh, "fetch_sonar_component_name", lambda: "Example Service")
    monkeypatch.setattr(kh, "fetch_deduplicated_findings_by_stage", lambda: SBOM_COUNTS)
    metrics, error, warnings = kh.calculate_current_sprint_metrics(
        "s", "t", "a", "e", "1", [], quality_sources=["sonar", "sbom"])
    assert error is None
    assert metrics["quality"] == {"Dependencies Findings, SBOM PROD": "3"}
    assert len(warnings) == 1 and "Sprint end date" in warnings[0]


def test_review_name_lookup_failure_preserves_values_and_dates(monkeypatch):
    monkeypatch.setattr(kh, "fetch_sprint_kpi_data", lambda *args: sprint_result())
    monkeypatch.setattr(kh, "historical_sonar_snapshot",
                        lambda end: {"Coverage %": {"value": 91.2, "date": "2026-11-13"}})
    monkeypatch.setattr(kh, "fetch_sonar_component_name", Mock(side_effect=ValueError("HTTP 403")))
    metrics, error, warnings = kh.calculate_current_sprint_metrics(
        "s", "t", "a", "e", "1", [], quality_sources=["sonar"])
    assert error is None
    assert metrics["quality"]["Coverage %"] == "91.2%"
    assert metrics["sonar"]["dates"] == {"Coverage %": "2026-11-13"}
    assert "component_name" not in metrics["sonar"]
    assert warnings == ["SonarQube component name: HTTP 403"]


def test_failed_sources_do_not_hide_vanguard_or_fabricate_zeroes(monkeypatch):
    monkeypatch.setattr(kh, "fetch_sprint_kpi_data", lambda *args: sprint_result())
    monkeypatch.setattr(kh, "fetch_sonar_kpi_snapshot", Mock(side_effect=ValueError("HTTP 403")))
    monkeypatch.setattr(kh, "fetch_sonar_component_name", lambda: "Example Service")
    monkeypatch.setattr(kh, "fetch_deduplicated_findings_by_stage", Mock(side_effect=ValueError("HTTP 500")))
    monkeypatch.setattr(vanguard, "fetch_platform_findings_summary",
                        lambda: {"total": 0, "accounts": {"PROD": {"total": 0}}, "musts": []})
    metrics, error, warnings = kh.calculate_current_sprint_metrics(
        "s", "t", "a", "e", "1", [], quality_sources=["sonar", "sbom", "vanguard"])
    assert error is None
    assert metrics["quality"] == {"Open findings, Vanguard PROD": "0"}
    assert len(warnings) == 2 and "SonarQube" in warnings[0] and "SBOM Inventory" in warnings[1]
    assert metrics["vanguard"]["accounts"]["PROD"]["total"] == 0


def test_batch_replacement_preserves_existing_snapshot_columns(monkeypatch):
    headers = kh.BASE_KPI_HEADERS + [sbom.SBOM_KPI, sbom.sbom_kpi_name("PRELIVE"),
                                     "Security findings, platform", "Code Smells"]
    row = ["Sprint 1", "dates"] + [""] * 8 + ["31", "12", "8", "17"]
    html = "<table><tbody><tr>" + "".join(f"<th>{x}</th>" for x in headers) + "</tr><tr>"
    html += "".join(f"<td>{x}</td>" for x in row) + "</tr></tbody></table>"
    monkeypatch.setattr(kh, "find_confluence_page", lambda *args: {
        "id": "1", "version": {"number": 2}, "body": {"storage": {"value": html}}})
    put = Mock(return_value=Mock(status_code=200))
    monkeypatch.setattr(kh.requests, "put", put)
    kh.publish_kpis_to_confluence("https://confluence.test", "PAT", "token", "", "S", "Page",
                                  "1", "Sprint 1", {"quality": {"Code Smells": "11"}},
                                  replace_existing=True, preserve_existing_quality=True,
                                  quality_kpis=["Code Smells"], upload_charts=False)
    body = put.call_args.kwargs["json"]["body"]["storage"]["value"]
    result = kh.parse_confluence_html_table(body)
    assert len(result) == 1
    assert result.iloc[0][sbom.SBOM_KPI] == "31"
    assert result.iloc[0][sbom.sbom_kpi_name("PRELIVE")] == "12"
    assert result.iloc[0][vanguard.VANGUARD_KPI] == "8"
    assert result.iloc[0]["Code Smells"] == "11"


def test_confluence_only_publishes_prod_and_keeps_existing_prelive_history(monkeypatch):
    headers = kh.BASE_KPI_HEADERS + [sbom.sbom_kpi_name("PRELIVE"), "Open findings, Vanguard PRELIVE"]
    row = ["Sprint 1", "dates"] + [""] * 8 + ["12", "8"]
    html = "<table><tbody><tr>" + "".join(f"<th>{x}</th>" for x in headers) + "</tr><tr>"
    html += "".join(f"<td>{x}</td>" for x in row) + "</tr></tbody></table>"
    monkeypatch.setattr(kh, "find_confluence_page", lambda *args: {
        "id": "1", "version": {"number": 2}, "body": {"storage": {"value": html}}})
    put = Mock(return_value=Mock(status_code=200))
    monkeypatch.setattr(kh.requests, "put", put)
    charts = Mock(return_value=[])
    monkeypatch.setattr(kh, "generate_and_save_kpi_charts", charts)
    quality = {"Dependencies Findings, SBOM PROD": "3", "Dependencies Findings, SBOM PRELIVE": "55",
               "Open findings, Vanguard PROD": "4", "Open findings, Vanguard PRELIVE": "99", "Coverage %": "90%"}
    kh.publish_kpis_to_confluence("https://confluence.test", "PAT", "token", "", "S", "Page",
                                  "2", "Sprint 2", {"quality": quality}, quality_kpis=list(quality))
    body = put.call_args.kwargs["json"]["body"]["storage"]["value"]
    result = kh.parse_confluence_html_table(body)
    assert result.iloc[0]["Dependencies Findings, SBOM PRELIVE"] == "12"
    assert result.iloc[0]["Open findings, Vanguard PRELIVE"] == "8"
    assert result.iloc[1]["Dependencies Findings, SBOM PRELIVE"] == ""
    assert result.iloc[1]["Open findings, Vanguard PRELIVE"] == ""
    assert result.iloc[1]["Dependencies Findings, SBOM PROD"] == "3"
    assert result.iloc[1]["Open findings, Vanguard PROD"] == "4"
    assert result.iloc[1]["Coverage %"] == "90%"
    assert "Dependencies Findings, SBOM PRELIVE" not in charts.call_args.args[0]
    assert "Open findings, Vanguard PRELIVE" not in charts.call_args.args[0]


def test_new_confluence_page_has_no_non_prod_columns(monkeypatch):
    monkeypatch.setattr(kh, "find_confluence_page", lambda *args: None)
    post = Mock(return_value=Mock(status_code=200, json=lambda: {"id": "1"}))
    monkeypatch.setattr(kh.requests, "post", post)
    quality = {"Dependencies Findings, SBOM PRELIVE": "1", "Open findings, Vanguard QS": "2",
               "Dependencies Findings, SBOM PROD": "3", "Coverage %": "90%"}
    kh.publish_kpis_to_confluence("https://confluence.test", "PAT", "token", "", "S", "Page",
                                  "1", "Sprint 1", {"quality": quality},
                                  quality_kpis=list(quality), upload_charts=False)
    body = post.call_args.kwargs["json"]["body"]["storage"]["value"]
    assert "Dependencies Findings, SBOM PRELIVE" not in body
    assert "Open findings, Vanguard QS" not in body
    assert "Dependencies Findings, SBOM PROD" in body and "Coverage %" in body


def test_sprint_page_independent_toggles_and_vanguard_rendering(monkeypatch):
    for key in ("SONAR_SERVER", "SONAR_TOKEN", "SONAR_COMPONENT", "SBOM_SERVER", "SBOM_API_KEY",
                "SBOM_API_SECRET", "SBOM_NAMESPACE_ID", "SBOM_APP_ID", "VANGUARD_PROJECT_ID",
                "VANGUARD_CLIENT_ID", "VANGUARD_CLIENT_SECRET"):
        monkeypatch.setenv(key, "configured")
    monkeypatch.setenv("VANGUARD_ACCOUNTS", "PROD,PRELIVE")
    monkeypatch.setenv("SBOM_STAGES", "PROD,PRELIVE")
    monkeypatch.setattr(kh, "fetch_sprint_kpi_data", lambda *args: sprint_result())
    monkeypatch.setattr(kh, "historical_sonar_snapshot", lambda end: {
        "Coverage %": {"value": 90.0, "date": "2026-11-14"},
        "Code Smells": {"value": 4, "date": "2026-11-13"}})
    monkeypatch.setattr(kh, "historical_sonar_kpis", lambda end: {"Coverage %": 90.0, "Code Smells": 4})
    monkeypatch.setattr(sonar, "fetch_sonar_component_name", lambda: "Example Service")
    sbom_fetch = Mock(return_value={"stages": {"PROD": {"high": 2}, "PRELIVE": {"critical": 1}},
                                    "critical_findings": {"PROD": [], "PRELIVE": [
                                        {"cve_id": "CVE-1", "purl": "pkg:pypi/foo@1", "components": []}]},
                                    "missing_stages": []})
    monkeypatch.setattr(sbom, "fetch_deduplicated_findings_by_stage", sbom_fetch)
    vanguard_fetch = Mock(return_value={
        "total": 3, "accounts": {
            "PROD": {"total": 1, "severity": {"must": 1}},
            "PRELIVE": {"total": 2, "severity": {"should": 2}},
        }, "musts": []})
    monkeypatch.setattr(vanguard, "fetch_platform_findings_summary", vanguard_fetch)
    at = AppTest.from_file(PAGE, default_timeout=60)
    at.session_state["jira_server"] = "https://jira.test"
    at.session_state["jira_token"] = "token"
    at.session_state["kpi_src_jira"] = False
    at.session_state["conf_server"] = ""
    at.session_state["conf_token"] = ""
    at.run()
    assert not at.exception
    at.button[0].click().run()
    assert not at.exception
    metrics = {m.label: m.value for m in at.metric}
    assert metrics["Coverage %"] == "90.0%"
    assert any("Example Service (configured)" in caption.value for caption in at.caption)
    assert metrics["Dependencies Findings, SBOM PROD"] == "2"
    assert metrics["Dependencies Findings, SBOM PRELIVE"] == "1"
    assert metrics["Open findings, Vanguard PROD"] == "1"
    assert metrics["Open findings, Vanguard PRELIVE"] == "2"
    assert at.session_state["current_sprint_metrics"]["vanguard"]["accounts"]["PROD"]["total"] == 1
    assert at.session_state["current_sprint_metrics"]["sbom"]["stages"]["PRELIVE"] == {"critical": 1}
    assert at.session_state["current_sprint_metrics"]["sbom"]["critical_findings"]["PRELIVE"][0]["cve_id"] == "CVE-1"
    assert at.session_state["current_sprint_metrics"]["sonar"]["component_name"] == "Example Service"
    assert at.session_state["current_sprint_metrics"]["sonar"]["dates"]["Coverage %"] == "2026-11-14"
    at.text_area(key="batch_kpi_sprints").set_value("Sprint 1").run()
    at.button(key="batch_kpi_calc").click().run()
    assert not at.exception
    assert at.session_state["batch_kpi_rows"][0]["metrics"]["quality"] == {
        "Coverage %": "90.0%", "Code Smells": "4"}
    assert sbom_fetch.call_count == vanguard_fetch.call_count == 1
    at.toggle(key="kpi_src_sbom").set_value(False).run()
    assert not at.exception
    assert any("Calculate KPIs again" in item.value for item in at.info)
    assert "current_sprint_metrics" not in at.session_state
    at.button[0].click().run()
    assert not at.exception
    metrics = {m.label: m.value for m in at.metric}
    assert "Dependencies Findings, SBOM PROD" not in metrics
    assert metrics["Open findings, Vanguard PRELIVE"] == "2"
    assert sbom_fetch.call_count == 1


def test_sonar_name_lookup_failure_preserves_kpis_and_shows_key(monkeypatch):
    for key in ("SONAR_SERVER", "SONAR_TOKEN", "SONAR_COMPONENT"):
        monkeypatch.setenv(key, "configured")
    monkeypatch.setattr(kh, "fetch_sprint_kpi_data", lambda *args: sprint_result())
    monkeypatch.setattr(kh, "historical_sonar_snapshot",
                        lambda end: {"Coverage %": {"value": 90.0, "date": "2026-11-14"}})
    monkeypatch.setattr(sonar, "fetch_sonar_component_name", Mock(side_effect=ValueError("HTTP 403")))
    at = AppTest.from_file(PAGE, default_timeout=60)
    at.session_state["jira_server"] = "https://jira.test"
    at.session_state["jira_token"] = "token"
    at.session_state["kpi_src_jira"] = False
    at.session_state["kpi_src_sbom"] = False
    at.session_state["kpi_src_vanguard"] = False
    at.session_state["conf_server"] = ""
    at.session_state["conf_token"] = ""
    at.run()
    at.button[0].click().run()
    assert not at.exception
    assert any("SonarQube component name: HTTP 403" in error.value for error in at.error)
    assert any("component key: configured (name unavailable)" in caption.value for caption in at.caption)
    assert {m.label: m.value for m in at.metric}["Coverage %"] == "90.0%"


def test_missing_stage_warns_without_publishing_zero(monkeypatch):
    monkeypatch.setattr(kh, "fetch_sprint_kpi_data", lambda *args: sprint_result())
    monkeypatch.setattr(kh, "fetch_deduplicated_findings_by_stage",
                        lambda: {"stages": {"PROD": {"high": 2}}, "missing_stages": ["PRELIVE"]})
    metrics, error, warnings = kh.calculate_current_sprint_metrics(
        "s", "t", "a", "e", "1", [], quality_sources=["sbom"])
    assert error is None
    assert metrics["quality"] == {"Dependencies Findings, SBOM PROD": "2"}
    assert any("PRELIVE" in warning for warning in warnings)
