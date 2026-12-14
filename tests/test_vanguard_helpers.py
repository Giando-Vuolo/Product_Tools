import os
import unittest
from unittest.mock import Mock, patch


import requests

from utils.kpi_helpers import normalize_kpi_header, parse_confluence_html_table, sprint_kpi_summary_df, vanguard_totals
from utils.vanguard_helpers import (_must_detail, _short_resource, VANGUARD_KPI, fetch_platform_findings, fetch_platform_findings_summary,                                     format_platform_breakdown, scope_accounts, vanguard_configured)


PROJECT = "11111111-1111-4111-8111-111111111111"
CONFIG = {
    "VANGUARD_PROJECT_ID": PROJECT,
    "VANGUARD_CLIENT_ID": "test-client",
    "VANGUARD_CLIENT_SECRET": "test-secret",
}


def response(payload, status=200):
    return Mock(status_code=status, json=Mock(return_value=payload))


PROJECT_URL = f"https://api.your-company.com/projects/{PROJECT}"
ACCOUNTS = {"accounts": [{"id": "acc-pro", "name": "recall2-PROD"}, {"id": "acc-pre", "name": "recall2-PRELIVE"},
                         {"id": "acc-dev", "name": "recall2-DEV"}]}


def finding(identifier, account="acc-pro", **fields):
    return {"id": identifier, "state": "open", "reference": {"account_guid": account}, **fields}


class VanguardTest(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {**CONFIG, "VANGUARD_AUTH_URL": "", "VANGUARD_API_URL": ""})
        self.post = patch("utils.vanguard_helpers.requests.post", return_value=response({"access_token": "test-token"}))
        self.get = patch("utils.vanguard_helpers.requests.get")
        self.env.start()
        self.auth = self.post.start()
        self.read = self.get.start()
        self.addCleanup(patch.stopall)
        # The project query (account names) answers with ACCOUNTS; findings queries take self.pages in order
        self.project, self.pages = response(ACCOUNTS), []
        self.read.side_effect = lambda url, **kwargs: (
            self.project if url.rstrip("/").endswith(PROJECT) else self.pages.pop(0))

    def findings_calls(self):
        return [call for call in self.read.call_args_list if call.args[0].endswith("/findings")]

    def test_all_pages_unique_findings_and_read_only_endpoints(self):
        self.pages = [
            response({"findings": [finding("a"), finding("b")], "last_key": "page2"}),
            response({"findings": [finding("b"), finding("c")]}),
        ]
        self.assertEqual(fetch_platform_findings(), 3)
        self.auth.assert_called_once_with(
            "https://auth.api.your-company.com/oauth2/token",
            data={"grant_type": "client_credentials", "client_id": "test-client", "client_secret": "test-secret"},
            timeout=30, allow_redirects=False,
        )
        self.assertEqual(self.read.call_args_list[0].args, (PROJECT_URL,))
        calls = self.findings_calls()
        self.assertEqual(len(calls), 2)
        for call in calls:
            self.assertEqual(call.args, (f"{PROJECT_URL}/findings",))
            self.assertEqual(call.kwargs["params"]["state"], "open")
            self.assertEqual(call.kwargs["params"]["preview"], "false")
            self.assertEqual(call.kwargs["params"]["page_size"], 100)
            self.assertFalse(call.kwargs["allow_redirects"])
        self.assertNotIn("last_key", calls[0].kwargs["params"])
        self.assertEqual(calls[1].kwargs["params"]["last_key"], "page2")

    def test_endpoints_come_from_configuration(self):
        urls = {"VANGUARD_AUTH_URL": "https://auth.example.test/oauth2/token", "VANGUARD_API_URL": "https://api.example.test/"}
        self.pages = [response({"findings": []})]
        with patch.dict(os.environ, urls):
            fetch_platform_findings()
        self.assertEqual(self.auth.call_args.args, ("https://auth.example.test/oauth2/token",))
        self.assertEqual(self.read.call_args_list[0].args, (f"https://api.example.test/projects/{PROJECT}",))
        self.assertEqual(self.read.call_args.args, (f"https://api.example.test/projects/{PROJECT}/findings",))

    def test_empty_list_is_zero(self):
        self.pages = [response({"findings": []})]
        self.assertEqual(fetch_platform_findings(), 0)

    def test_incomplete_or_malformed_results_never_become_a_count(self):
        for second_page in (
            response({"findings": [], "last_key": "page2"}),
            response({"unexpected": []}),
            response({"findings": [{"state": "open"}]}),
            response({"findings": [{"id": "a", "state": "snoozed"}]}),
            response({"findings": [], "last_key": 123}),
            response({"error": "test-secret"}, 403),
        ):
            with self.subTest(second_page=second_page):
                self.pages = [response({"findings": [finding("a")], "last_key": "page2"}), second_page]
                with self.assertRaises(ValueError) as error:
                    fetch_platform_findings()
                self.assertNotIn("test-secret", str(error.exception))

    def test_authentication_errors_and_redirects_do_not_expose_secrets(self):
        for status in (401, 403, 302, 500):
            self.auth.return_value = response({"error": "test-secret"}, status)
            with self.assertRaisesRegex(ValueError, f"HTTP {status}") as error:
                fetch_platform_findings()
            self.assertNotIn("test-secret", str(error.exception))
        self.read.assert_not_called()

    def test_missing_token_invalid_json_and_network_errors(self):
        self.auth.return_value = response({})
        with self.assertRaisesRegex(ValueError, "no access token"):
            fetch_platform_findings()
        self.auth.return_value.json.side_effect = ValueError("test-secret")
        with self.assertRaisesRegex(ValueError, "invalid JSON") as error:
            fetch_platform_findings()
        self.assertNotIn("test-secret", str(error.exception))
        self.auth.side_effect = requests.Timeout("test-secret")
        with self.assertRaisesRegex(ValueError, "could not be reached") as error:
            fetch_platform_findings()
        self.assertNotIn("test-secret", str(error.exception))
        self.read.assert_not_called()

    def test_configuration_is_validated_before_sending_credentials(self):
        with patch.dict(os.environ, {"VANGUARD_PROJECT_ID": "https://untrusted.invalid"}):
            with self.assertRaisesRegex(ValueError, "project UUID"):
                fetch_platform_findings()
        with patch.dict(os.environ, {"VANGUARD_CLIENT_SECRET": " "}):
            self.assertFalse(vanguard_configured())
            with self.assertRaisesRegex(ValueError, "Configure"):
                fetch_platform_findings()
        self.auth.assert_not_called()
        self.read.assert_not_called()

    def test_default_scope_is_production_and_preproduction(self):
        with patch.dict(os.environ, {"VANGUARD_ACCOUNTS": ""}):
            self.assertEqual(scope_accounts(), ["PROD", "PRELIVE"])
            self.pages = [response({"findings": [finding("a"), finding("b", account="acc-pre"),
                                                 finding("c", account="acc-other")]})]
            summary = fetch_platform_findings_summary()
        self.assertEqual(summary["total"], 2)
        self.assertEqual(list(summary["accounts"]), ["PROD", "PRELIVE"])

    @patch.dict(os.environ, {"VANGUARD_ACCOUNTS": "PROD"})
    def test_scope_can_be_narrowed_to_production(self):
        self.pages = [response({"findings": [finding("a"), finding("b", account="acc-pre")]})]
        summary = fetch_platform_findings_summary()
        self.assertEqual((summary["total"], list(summary["accounts"])), (1, ["PROD"]))

    @patch.dict(os.environ, {"VANGUARD_ACCOUNTS": "PROD"})
    def test_musts_of_the_accounts_in_scope_are_listed_by_deadline(self):
        def must(fid, message, resolve_until, **kw):
            return finding(fid, classification={"severity": "must"}, message=message, resolve_until=resolve_until,
                           category="compliance", remedy="Fix it.", **kw)
        self.pages = [response({"findings": [
            must("late", "Late", "2026-12-24T00:00:00Z"), must("early", "Early", "2026-12-20T00:00:00Z"),
            finding("s", classification={"severity": "should"}),
            must("pre", "Preview account", "2026-12-01T00:00:00Z", account="acc-pre")]})]
        summary = fetch_platform_findings_summary()
        self.assertEqual([m["title"] for m in summary["musts"]], ["Early", "Late"])
        self.assertEqual(summary["musts"][0]["category"], "compliance")

    @patch.dict(os.environ, {"VANGUARD_ACCOUNTS": "PROD"})
    def test_severity_split_of_the_accounts_in_scope(self):
        self.pages = [response({"findings": [
            finding("a", classification={"severity": "must"}), finding("b", classification={"severity": "should"}),
            finding("c", classification={"severity": "should"}, evaluation="overdue"),
            finding("d", classification={"severity": "could"}, evaluation="in-escalation"),
            finding("e", account="acc-pre", classification={"severity": "must"})]})]
        totals = vanguard_totals(fetch_platform_findings_summary())
        self.assertEqual({k: v for k, v in totals.items() if k not in ("accounts", "musts")},
                         {"total": 4, "severity": {"must": 1, "should": 2, "could": 1}, "overdue": 1, "in_escalation": 1})
        self.assertEqual(totals["accounts"], {"PROD": {"total": 4, "severity": {"must": 1, "should": 2, "could": 1},
                                                       "overdue": 1, "in_escalation": 1}})

    @patch.dict(os.environ, {"VANGUARD_ACCOUNTS": "PROD,PRELIVE"})
    def test_only_pro_and_prelive_findings_counted_per_account(self):
        must = {"classification": {"severity": "must", "urgency": "critical"}}
        self.pages = [
            response({"findings": [finding("a", **must, evaluation="overdue"), finding("b", **must, evaluation="ok"),
                                   finding("c", classification={"severity": "should"}, evaluation="in-escalation")],
                      "last_key": "page2"}),
            response({"findings": [finding("d", account="acc-pre", **must, evaluation="in-escalation"),
                                   finding("e", account="acc-dev", **must, evaluation="overdue"),
                                   finding("f", account=None)]}),
        ]
        summary = fetch_platform_findings_summary()
        self.assertEqual(summary["total"], 4)
        self.assertEqual({k: {c: v for c, v in counts.items() if c != "severity"}
                          for k, counts in summary["accounts"].items()}, {
            "PROD": {"total": 3, "must": 2, "overdue": 1, "in-escalation": 1},
            "PRELIVE": {"total": 1, "must": 1, "overdue": 0, "in-escalation": 1},
        })
        self.assertEqual(format_platform_breakdown(summary),
                         "PROD: Must 2 · Overdue 1 · In escalation 1  \nPRELIVE: Must 1 · Overdue 0 · In escalation 1")

    def test_account_tag_and_configured_scope(self):
        self.pages = [response({"findings": [
            {"id": "a", "state": "open", "reference": {"tags": [{"key": "account_guid", "value": "acc-dev"}]}}]})]
        with patch.dict(os.environ, {"VANGUARD_ACCOUNTS": "dev"}):
            self.assertEqual(fetch_platform_findings_summary()["accounts"]["dev"]["total"], 1)

    @patch.dict(os.environ, {"VANGUARD_ACCOUNTS": "PROD,PRELIVE"})
    def test_label_must_be_a_whole_word_of_the_account_name(self):
        self.project = response({"accounts": [{"id": "acc-x", "name": "PROJECT-PRELIVE-2"}]})
        self.pages = [response({"findings": [finding("a", account="acc-x")]})]
        accounts = fetch_platform_findings_summary()["accounts"]
        self.assertEqual((accounts["PROD"]["total"], accounts["PRELIVE"]["total"]), (0, 1))

    def test_no_count_without_matching_accounts(self):
        for project in (response({"accounts": [{"id": "acc-dev", "name": "recall2-DEV"}]}), response({}, 403)):
            with self.subTest(project=project):
                self.project = project
                with self.assertRaisesRegex(ValueError, "No count was saved|HTTP 403"):
                    fetch_platform_findings()
                self.assertEqual(self.findings_calls(), [])

    def test_each_account_has_its_own_kpi_total_and_musts(self):
        from utils.kpi_helpers import vanguard_account_stats
        self.pages = [response({"findings": [
            finding("a", classification={"severity": "should"}),
            finding("b", account="acc-pre", classification={"severity": "must"}, message="Pre must", remedy="Fix"),
            finding("c", account="acc-pre", classification={"severity": "could"}, evaluation="overdue")]})]
        totals = vanguard_totals(fetch_platform_findings_summary())
        self.assertEqual(vanguard_account_stats(totals, "PROD")["total"], 1)
        pre = vanguard_account_stats(totals, "PRELIVE")
        self.assertEqual((pre["total"], pre["severity"], pre["overdue"]), (2, {"must": 1, "should": 0, "could": 1}, 1))
        self.assertEqual([(m["account"], m["title"]) for m in totals["musts"]], [("PRELIVE", "Pre must")])

    def test_kpi_names_follow_the_configured_accounts(self):
        from utils.vanguard_helpers import vanguard_kpi_label, vanguard_kpis
        with patch.dict(os.environ, {"VANGUARD_ACCOUNTS": "PROD,PRELIVE"}):
            self.assertEqual(vanguard_kpis(), ["Open findings, Vanguard PROD", "Open findings, Vanguard PRELIVE"])
        with patch.dict(os.environ, {"VANGUARD_ACCOUNTS": "QS"}):
            self.assertEqual(vanguard_kpis(), ["Open findings, Vanguard QS"])
        self.assertEqual(vanguard_kpi_label("Open findings, Vanguard PRELIVE"), "PRELIVE")
        self.assertIsNone(vanguard_kpi_label("Committed"))

    def test_summary_rows_of_each_account_use_its_own_numbers(self):
        metrics = {"quality": {"Open findings, Vanguard PROD": "63", "Open findings, Vanguard PRELIVE": "9"},
                   "vanguard": {"accounts": {
                       "PROD": {"total": 63, "severity": {"must": 0, "should": 62, "could": 1}, "overdue": 0, "in_escalation": 0},
                       "PRELIVE": {"total": 9, "severity": {"must": 2, "should": 5, "could": 2}, "overdue": 1, "in_escalation": 3}}}}
        df = sprint_kpi_summary_df(["Open findings, Vanguard PROD", "Open findings, Vanguard PRELIVE"], metrics)
        self.assertEqual(df["Value"].tolist(), ["63", "0 / 62 / 1", "0 / 0", "9", "2 / 5 / 2", "1 / 3"])

    def test_all_vanguard_columns_exist_for_the_history_even_if_not_reported_now(self):
        from utils.kpi_helpers import QUALITY_KPIS
        self.assertIn("Open findings, Vanguard PRELIVE", QUALITY_KPIS)


class MustFindingDetailTest(unittest.TestCase):
    @staticmethod
    def must(resource, message="Secret is encrypted with an AWS managed KMS key", **extra):
        return {"id": "m1", "message": message, "category": "compliance", "remedy": "Use a customer managed key.",
                "created": "2026-12-14T12:20:16Z", "resolve_until": "2026-12-24T12:20:16Z", "evaluation": "ok",
                "classification": {"severity": "must", "urgency": "medium"},
                "reference": {"resource": resource, "region": "eu-west-1", "account_guid": "acc-guid"}, **extra}

    def test_resource_hides_account_ids_and_arn_prefixes(self):
        self.assertEqual(_short_resource(self.must("arn:aws:secretsmanager:eu-west-1:205294340844:secret:my-secret-x1")),
                         "my-secret-x1")
        self.assertEqual(_short_resource(self.must("/aws/rds/instance/prod-db/postgresql")), "prod-db/postgresql")
        self.assertEqual(_short_resource({}), "")

    def test_detail_keeps_what_the_pdf_needs_and_only_that(self):
        detail = _must_detail(self.must("/aws/rds/instance/prod-db/postgresql"), "PROD")
        self.assertEqual((detail["account"], detail["category"], detail["resource"], detail["region"]),
                         ("PROD", "compliance", "prod-db/postgresql", "eu-west-1"))
        self.assertEqual((detail["created"], detail["resolve_until"]), ("2026-12-14", "2026-12-24"))
        self.assertNotIn("account_guid", str(detail))


class RenamedKpiTest(unittest.TestCase):
    def test_new_name_states_source_and_environment(self):
        self.assertEqual(VANGUARD_KPI, "Open findings, Vanguard PROD")

    def test_legacy_header_maps_to_the_current_name(self):
        self.assertEqual(normalize_kpi_header(" Security findings, platform "), VANGUARD_KPI)
        self.assertEqual(normalize_kpi_header("Delivery %"), "Delivery %")

    def test_confluence_history_published_with_the_legacy_name_keeps_its_column(self):
        html = ("<table><tbody><tr><th>Sprint</th><th>Security findings, platform</th></tr>"
                "<tr><td>Sprint 150</td><td>70</td></tr></tbody></table>")
        df = parse_confluence_html_table(html)
        self.assertEqual(list(df.columns), ["Sprint", VANGUARD_KPI])
        self.assertEqual(df[VANGUARD_KPI].iloc[0], "70")


class VanguardSummaryRowsTest(unittest.TestCase):
    def test_pdf_summary_explains_the_total(self):
        metrics = {"quality": {VANGUARD_KPI: "65"}, "vanguard": {
            "total": 65, "severity": {"must": 2, "should": 62, "could": 1}, "overdue": 0, "in_escalation": 0}}
        df = sprint_kpi_summary_df([VANGUARD_KPI], metrics)
        self.assertEqual(list(df["Value"]), ["65", "2 / 62 / 1", "0 / 0"])

    def test_no_detail_rows_without_a_vanguard_value(self):
        df = sprint_kpi_summary_df([VANGUARD_KPI], {"quality": {}})
        self.assertEqual(len(df), 1)


if __name__ == "__main__":
    unittest.main()
