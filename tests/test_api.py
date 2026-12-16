"""Tests for api.py: API-key authentication and error sanitisation (no network)."""
import importlib
import json
import os
import sys
import unittest
from unittest.mock import patch
from datetime import datetime
from pathlib import Path

from fastapi.testclient import TestClient
import pandas as pd

# api.py calls load_dotenv(override=True) at import time: never load the real .env in tests.
with patch("dotenv.load_dotenv"):
    sys.modules.pop("api", None)
    api = importlib.import_module("api")

PAYLOAD = {"model_name": "m", "issue_type": "Story", "input_text": "idea"}
URL = "/api/v1/generate-issue"


class ApiAuthTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(api.app)

    def test_missing_header_is_rejected(self):
        with patch.dict(os.environ, {"API_KEY": "k"}, clear=False):
            resp = self.client.post(URL, json=PAYLOAD)
        self.assertIn(resp.status_code, (401, 403))

    def test_wrong_key_is_401(self):
        with patch.dict(os.environ, {"API_KEY": "k"}, clear=False):
            resp = self.client.post(URL, json=PAYLOAD, headers={"X-API-Key": "nope"})
        self.assertEqual(resp.status_code, 401)

    def test_unconfigured_server_key_fails_closed(self):
        env = {k: v for k, v in os.environ.items() if k != "API_KEY"}
        with patch.dict(os.environ, env, clear=True):
            resp = self.client.post(URL, json=PAYLOAD, headers={"X-API-Key": ""})
        self.assertNotEqual(resp.status_code, 200)

    def test_valid_key_reaches_endpoint(self):
        with patch.dict(os.environ, {"API_KEY": "k"}, clear=False), \
                patch.object(api, "generate_issue_with_ollama", return_value="Generated text"):
            resp = self.client.post(URL, json=PAYLOAD, headers={"X-API-Key": "k"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"generated_description": "Generated text"})


class ApiErrorSanitisationTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(api.app)

    def test_internal_error_details_are_not_leaked(self):
        secret_detail = "Exception: token=SUPERSECRET at /Users/someone/.env line 3"
        with patch.dict(os.environ, {"API_KEY": "k"}, clear=False), \
                patch.object(api, "generate_issue_with_ollama", return_value=secret_detail), \
                self.assertLogs("po_tools.api", level="ERROR") as logs:
            resp = self.client.post(URL, json=PAYLOAD, headers={"X-API-Key": "k"})
        self.assertEqual(resp.status_code, 500)
        self.assertNotIn("SUPERSECRET", resp.text)
        self.assertIn("ref", resp.json()["detail"])
        self.assertTrue(any("SUPERSECRET" in line for line in logs.output))  # kept server-side


class SprintKpiSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(api.app)
        self.env = {"API_KEY": "k", "JIRA_SERVER": "https://jira.test", "JIRA_API_TOKEN": "token",
                    "SONAR_SERVER": "https://sonar.test", "SONAR_TOKEN": "token", "SONAR_COMPONENT": "component",
                    "SBOM_SERVER": "https://sbom.test", "SBOM_API_KEY": "key", "SBOM_API_SECRET": "secret",
                    "SBOM_NAMESPACE_ID": "ns", "SBOM_APP_ID": "app",
                    "VANGUARD_PROJECT_ID": "project", "VANGUARD_CLIENT_ID": "client",
                    "VANGUARD_CLIENT_SECRET": "secret"}

    def test_snapshot_uses_real_calculation_and_returns_quality_sources(self):
        from utils import kpi_helpers as kh, vanguard_helpers as vg
        result = {"df": pd.DataFrame([{"Key": "P-1", "Story Points": 3.0, "Resolved": True, "Is Bug": False,
                                        "Cycle Time (Days)": 2.0}]),
                  "sprint_start": datetime(2026, 12, 1), "sprint_end": datetime(2026, 12, 14),
                  "sprint_name": "Sprint 1"}
        sbom = {"stages": {"PROD": {"critical": 1}},
                "critical_findings": {"PROD": [{"cve_id": "CVE-1", "purl": "pkg:pypi/example@1",
                                                   "components": ["service"]}]}, "missing_stages": []}
        vanguard = {"total": 0, "accounts": {"PROD": {"total": 0, "severity": {}}}, "musts": []}
        with patch.dict(os.environ, self.env, clear=True), \
                patch.object(kh, "fetch_sprint_kpi_data", return_value=result) as jira, \
                patch.object(kh, "historical_sonar_snapshot", return_value={
                    "Coverage %": {"value": 90.0, "date": "2026-12-13T10:00:00+0100"}}), \
                patch.object(kh, "fetch_sonar_component_name", return_value="Example Service"), \
                patch.object(kh, "fetch_deduplicated_findings_by_stage", return_value=sbom), \
                patch.object(vg, "fetch_platform_findings_summary", return_value=vanguard):
            response = self.client.post("/api/v1/kpis/snapshot",
                                        json={"sprint_query": " 1 "}, headers={"X-API-Key": "k"})
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["requested_quality_sources"], ["sonar", "sbom", "vanguard"])
        self.assertEqual(data["metrics"]["quality"], {"Coverage %": "90.0%",
                         "Dependencies Findings, SBOM PROD": "1", "Open findings, Vanguard PROD": "0"})
        self.assertEqual(data["metrics"]["sonar"]["dates"]["Coverage %"], "2026-12-13T10:00:00+0100")
        self.assertEqual(data["metrics"]["sbom"]["critical_findings"]["PROD"][0]["cve_id"], "CVE-1")
        self.assertIsNotNone(datetime.fromisoformat(data["metrics"]["sbom"]["captured_at"]).tzinfo)
        self.assertEqual(data["warnings"], [])
        self.assertEqual(jira.call_args.args[4], "1")

    def test_explicit_no_sources_and_jira_disabled(self):
        metrics = {"sprint_name": "Sprint", "dates": "Unknown", "total_sp": "", "achieved_sp": "",
                   "sprint_pct": "", "releases": "", "open_bugs": "", "crit_bugs": "", "resolved_bugs": "",
                   "cycle_time": "", "items": {}, "quality": {}}
        with patch.dict(os.environ, self.env, clear=True), \
                patch.object(api, "calculate_current_sprint_metrics", return_value=(metrics, None, [])) as calculate:
            response = self.client.post("/api/v1/kpis/snapshot", json={
                "sprint_query": "1", "selected_types": ["Bug"], "jira_enabled": False, "quality_sources": []},
                headers={"X-API-Key": "k"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["requested_quality_sources"], [])
        self.assertFalse(calculate.call_args.kwargs["jira_enabled"])
        self.assertEqual(calculate.call_args.kwargs["quality_sources"], [])

    def test_invalid_missing_sources_and_auth_are_rejected(self):
        with patch.dict(os.environ, {"API_KEY": "k", "JIRA_SERVER": "https://jira.test", "JIRA_API_TOKEN": "t"},
                        clear=True), patch.object(api, "calculate_current_sprint_metrics") as calculate:
            url = "/api/v1/kpis/snapshot"
            self.assertIn(self.client.post(url, json={"sprint_query": "1"}).status_code, (401, 403))
            self.assertEqual(self.client.post(url, json={"sprint_query": " "}, headers={"X-API-Key": "k"}).status_code, 422)
            self.assertEqual(self.client.post(url, json={"sprint_query": "1", "quality_sources": ["unknown"]},
                                              headers={"X-API-Key": "k"}).status_code, 422)
            self.assertEqual(self.client.post(url, json={"sprint_query": "1", "quality_sources": ["sbom"]},
                                              headers={"X-API-Key": "k"}).status_code, 400)
            calculate.assert_not_called()

    def test_source_failures_are_safe_and_preserve_successful_metrics(self):
        from utils import kpi_helpers as kh
        result = {"df": pd.DataFrame([{"Key": "P-1", "Story Points": 3.0, "Resolved": True, "Is Bug": False,
                                        "Cycle Time (Days)": 2.0}]), "sprint_name": "Sprint"}
        with patch.dict(os.environ, self.env, clear=True), \
                patch.object(kh, "fetch_sprint_kpi_data", return_value=result), \
                patch.object(kh, "historical_sonar_snapshot", side_effect=ValueError("private secret")), \
                patch.object(kh, "fetch_sonar_component_name", return_value="Service"), \
                self.assertLogs("po_tools.api", level="WARNING"):
            response = self.client.post("/api/v1/kpis/snapshot", json={
                "sprint_query": "1", "quality_sources": ["sonar"]}, headers={"X-API-Key": "k"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["metrics"]["total_sp"], "3")
        self.assertEqual(response.json()["warnings"][0]["source"], "sonar")
        self.assertNotIn("private secret", response.text)

    def test_static_agent_contract_exposes_authenticated_snapshot(self):
        spec_path = Path(__file__).resolve().parents[1] / "openapi_copilot.json"
        spec = json.loads(spec_path.read_text(encoding="utf-8"))
        operation = spec["paths"]["/api/v1/kpis/snapshot"]["post"]
        runtime = api.app.openapi()["paths"]["/api/v1/kpis/snapshot"]["post"]
        self.assertEqual(operation["operationId"], runtime["operationId"])
        self.assertEqual(operation["security"], runtime["security"])
        self.assertEqual(operation["requestBody"]["content"]["application/json"]["schema"]["$ref"],
                         "#/components/schemas/SprintKpiSnapshotRequest")
        request = spec["components"]["schemas"]["SprintKpiSnapshotRequest"]
        self.assertEqual(set(request["properties"]), {"sprint_query", "selected_types", "jira_enabled",
                                                       "quality_sources"})
        self.assertIn("SprintKpiSnapshotResponse", spec["components"]["schemas"])


if __name__ == "__main__":
    unittest.main()
