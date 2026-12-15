"""SBOM Inventory findings per severity (utils/sbom_helpers)."""
import os
import unittest
from unittest import mock

from utils import sbom_helpers as sh

PAYLOAD = {"apps": [
    {"guid": "other", "cve_rating": {"critical": 9}},
    {"guid": "a1", "cve_rating": {"low": 82, "none": 0, "critical": 280, "medium": 812, "info": 0, "high": 886}},
]}
ENV = {"SBOM_SERVER": "https://sbom.test", "SBOM_API_KEY": "k", "SBOM_API_SECRET": "s",
       "SBOM_NAMESPACE_ID": "ns", "SBOM_APP_ID": "a1"}


class FindingsBySeverityTests(unittest.TestCase):
    def test_orders_from_most_to_least_severe(self):
        self.assertEqual(sh.findings_by_severity(PAYLOAD, "a1"),
                         {"critical": 280, "high": 886, "medium": 812, "low": 82, "info": 0, "none": 0})

    def test_missing_categories_are_zero_and_unknown_ones_kept_last(self):
        payload = {"apps": [{"guid": "a1", "cve_rating": {"high": 3, "unrated": 2}}]}
        by_severity = sh.findings_by_severity(payload, "a1")
        self.assertEqual(by_severity["critical"], 0)
        self.assertEqual(list(by_severity)[-1], "unrated")
        self.assertEqual(sum(by_severity.values()), sh.count_findings(payload, "a1"))

    def test_breakdown_skips_empty_categories(self):
        self.assertEqual(sh.format_severity_breakdown(sh.findings_by_severity(PAYLOAD, "a1")),
                         "Critical 280 · High 886 · Medium 812 · Low 82")

    def test_fetch_total_matches_sum_of_categories(self):
        resp = mock.Mock(status_code=200)
        resp.json.return_value = PAYLOAD
        with mock.patch.dict(os.environ, ENV), mock.patch.object(sh.requests, "get", return_value=resp):
            self.assertEqual(sh.fetch_dependency_findings_by_severity()["critical"], 280)
            self.assertEqual(sh.fetch_dependency_findings(), 2060)


def cves_response(data, next_cursor=None):
    resp = mock.Mock(status_code=200)
    resp.json.return_value = {"data": data, "next": next_cursor}
    return resp


def cve(severity, *stages):
    return {"cve_id": "CVE-1", "severity": severity, "component_ref": "backend", "stages": list(stages)}


class FindingsByStageTests(unittest.TestCase):
    def test_counts_per_stage_and_severity_across_pages(self):
        pages = [
            cves_response([cve("CRITICAL", "prod", "prelive"), cve("HIGH", "prod"), cve("LOW", "dev")], "page2"),
            cves_response([cve("HIGH", {"name": "recall2-PRELIVE", "status": "ACTIVE", "is_prod_stage": False})]),
        ]
        with mock.patch.dict(os.environ, ENV, clear=True), mock.patch.object(sh.requests, "get", side_effect=pages) as get:
            by_stage = sh.fetch_findings_by_stage()
        self.assertEqual(get.call_args_list[0].args, ("https://sbom.test/ns/ns/apps/a1/cves",))
        self.assertEqual(get.call_args_list[1].kwargs["params"], {"next": "page2"})
        self.assertEqual(by_stage["stages"], {
            "PROD": {"critical": 1, "high": 1, "medium": 0, "low": 0},
            "PRELIVE": {"critical": 1, "high": 1, "medium": 0, "low": 0},
        })
        self.assertEqual(sh.format_stage_breakdown(by_stage),
                         "PROD: Critical 1 · High 1 · Medium 0 · Low 0  \nPRELIVE: Critical 1 · High 1 · Medium 0 · Low 0")

    def test_missing_stage_lists_the_stages_found(self):
        with mock.patch.dict(os.environ, ENV, clear=True), \
                mock.patch.object(sh.requests, "get", return_value=cves_response([cve("HIGH", "production")])):
            text = sh.format_stage_breakdown(sh.fetch_findings_by_stage())
        self.assertIn("PROD: stage not found", text)
        self.assertTrue(text.endswith("Stages in SBOM: production"))

    def test_configured_stages_and_errors(self):
        with mock.patch.dict(os.environ, {**ENV, "SBOM_STAGES": "production"}, clear=True), \
                mock.patch.object(sh.requests, "get", return_value=cves_response([cve("MEDIUM", "production")])):
            self.assertEqual(sh.fetch_findings_by_stage()["stages"]["production"]["medium"], 1)
        with mock.patch.dict(os.environ, ENV, clear=True), mock.patch.object(sh.requests, "get", return_value=mock.Mock(status_code=403)):
            with self.assertRaisesRegex(Exception, "HTTP 403"):
                sh.fetch_findings_by_stage()


class DeduplicatedFindingsTests(unittest.TestCase):
    @staticmethod
    def finding(cve_id, purls, severity="HIGH", stages=("prod", "prelive"), component="service-a"):
        return {"cve_id": cve_id, "purl": purls, "severity": severity, "stages": list(stages),
                "component_ref": component}

    def fetch(self, pages, stages="PROD,PRELIVE"):
        with mock.patch.dict(os.environ, {**ENV, "SBOM_STAGES": stages}, clear=True), \
                mock.patch.object(sh.requests, "get", side_effect=pages):
            return sh.fetch_deduplicated_findings_by_stage()

    def test_deduplicates_across_services_pages_and_stages(self):
        package = "pkg:maven/example/library@1.0"
        first = self.finding("CVE-1", [package])
        duplicate = self.finding("cve-1", [package], stages=("prod", "prod", "prelive"), component="service-b")
        version = self.finding("CVE-1", ["pkg:maven/example/library@2.0"], stages=("prod",))
        other_cve = self.finding("CVE-2", [package], severity="CRITICAL", stages=("prelive",))
        multi = self.finding("CVE-3", ["pkg:maven/example/first@1.0", "pkg:maven/example/second@1.0"],
                             severity="LOW", stages=("prod",))
        result = self.fetch([cves_response([first, version], "page2"), cves_response([duplicate, other_cve, multi])])
        assert result["missing_stages"] == []
        assert result["stages"]["PROD"]["high"] == 2
        assert result["stages"]["PROD"]["low"] == 2
        assert result["stages"]["PRELIVE"]["high"] == 1
        assert result["stages"]["PRELIVE"]["critical"] == 1
        assert result["critical_findings"]["PRELIVE"] == [
            {"cve_id": "CVE-2", "purl": package, "components": ["service-a"]}]
        assert result["critical_findings"]["PROD"] == []

    def test_critical_details_deduplicate_and_collect_components_per_stage(self):
        package = "pkg:maven/example/library@1.0"
        first = self.finding("CVE-1", [package], severity="CRITICAL", component="service-a")
        duplicate = self.finding("cve-1", [package], severity="CRITICAL", stages=("prod",), component="service-b")
        result = self.fetch([cves_response([first], "page2"), cves_response([duplicate])])
        assert result["critical_findings"]["PROD"] == [
            {"cve_id": "CVE-1", "purl": package, "components": ["service-a", "service-b"]}]
        assert result["critical_findings"]["PRELIVE"] == [
            {"cve_id": "CVE-1", "purl": package, "components": ["service-a"]}]

    def test_absent_stage_is_not_reported_as_zero(self):
        result = self.fetch([cves_response([self.finding("CVE-1", ["pkg:pypi/example@1"], stages=("prod",))])])
        assert result["missing_stages"] == ["PRELIVE"]
        assert "PRELIVE" not in result["stages"]

    def test_missing_identity_invalid_response_and_conflicts_fail_without_partial_counts(self):
        good = self.finding("CVE-1", ["pkg:pypi/example@1"])
        cases = [
            {**good, "purl": []},
            {**good, "purl": ["pkg:pypi/example"]},
            {**good, "cve_id": ""},
            {**good, "stages": [{}]},
            {**good, "stages": []},
            {**good, "severity": ""},
        ]
        for bad in cases:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.fetch([cves_response([good, bad])])
        with self.assertRaisesRegex(ValueError, "conflicting severities"):
            self.fetch([cves_response([good, {**good, "severity": "LOW"}])])
        with self.assertRaisesRegex(ValueError, "pagination"):
            self.fetch([cves_response([good], "same"), cves_response([good], "same")])
        with self.assertRaisesRegex(ValueError, "invalid CVE list"):
            self.fetch([mock.Mock(status_code=200, json=lambda: {})])


if __name__ == "__main__":
    unittest.main()
