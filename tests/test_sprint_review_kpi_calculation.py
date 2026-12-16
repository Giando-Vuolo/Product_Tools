"""Sprint KPIs calculated from Sprint Review (Ingestion button) and shown in the Workbook step."""
from datetime import datetime
import json
from pathlib import Path

import pandas as pd
from pypdf import PdfReader
from streamlit.testing.v1 import AppTest

from utils import kpi_helpers as kh
from utils import pdf_helpers
from utils.sprint_review_helpers import build_sprint_review_pdf

PAGE = str(Path(__file__).resolve().parents[1] / "tools" / "2_Sprint_Review.py")


def _fake_result(**overrides):
    df = pd.DataFrame([
        {"Key": "P-1", "Story Points": 5.0, "Resolved": True, "Is Bug": False, "Cycle Time (Days)": 2.0},
        {"Key": "P-2", "Story Points": 3.0, "Resolved": False, "Is Bug": True, "Cycle Time (Days)": None},
        {"Key": "P-3", "Story Points": 2.0, "Resolved": True, "Is Bug": True, "Cycle Time (Days)": 4.0},
    ])
    res = {
        "df": df, "gh_added_keys": ["P-3"],
        "scope_counts": {kh.ITEMS_COMMITTED_KPI: 2, kh.ITEMS_ADDED_KPI: 1, kh.ITEMS_DELIVERED_KPI: 2},
        "sprint_start": datetime(2026, 10, 5), "sprint_end": datetime(2026, 10, 16),
        "sprint_name": "Sprint 42", "releases_count": 1, "global_open_bugs": 4, "global_critical_bugs": 1,
    }
    res.update(overrides)
    return res


def test_helper_computes_jira_metrics(monkeypatch):
    calls = {}

    def fake_fetch(server, token, auth_type, email, sprint_query, selected_types):
        calls.update(sprint=sprint_query, types=selected_types)
        return _fake_result()

    monkeypatch.setattr(kh, "fetch_sprint_kpi_data", fake_fetch)
    metrics, error, warnings = kh.calculate_current_sprint_metrics("s", "t", "a", "e", " 42 ", ["Bug"])

    assert error is None and warnings == []
    assert calls == {"sprint": "42", "types": ["Bug"]}
    assert metrics["sprint_name"] == "Sprint 42"
    assert metrics["dates"] == "2026-10-05 to 2026-10-16"
    assert metrics["total_sp"] == "8" and metrics["achieved_sp"] == "7"
    assert metrics["items"][kh.ITEMS_COMMITTED_KPI] == "2"
    assert metrics["open_bugs"] == "4" and metrics["crit_bugs"] == "1"
    assert metrics["quality"] == {}


def test_helper_reports_errors(monkeypatch):
    assert kh.calculate_current_sprint_metrics("s", "t", "a", "e", "  ", [])[1]
    monkeypatch.setattr(kh, "fetch_sprint_kpi_data", lambda *a: {"error": "401 Unauthorized"})
    assert kh.calculate_current_sprint_metrics("s", "t", "a", "e", "42", [])[:2] == (None, "401 Unauthorized")
    monkeypatch.setattr(kh, "fetch_sprint_kpi_data", lambda *a: _fake_result(df=pd.DataFrame()))
    metrics, error, _ = kh.calculate_current_sprint_metrics("s", "t", "a", "e", "42", [])
    assert metrics is None and "No issues" in error


def test_helper_blanks_jira_kpis_when_source_off(monkeypatch):
    monkeypatch.setattr(kh, "fetch_sprint_kpi_data", lambda *a: _fake_result())
    metrics, _, _ = kh.calculate_current_sprint_metrics("s", "t", "a", "e", "42", [], jira_enabled=False)
    assert metrics["total_sp"] == "" and metrics["dates"] == "2026-10-05 to 2026-10-16"
    assert metrics["sprint_name"] == "Sprint 42"


def test_ingestion_button_uses_the_overview_sprint_number(monkeypatch):
    queried = []

    def fake_fetch(server, token, auth_type, email, sprint_query, selected_types):
        queried.append(sprint_query)
        return _fake_result()

    monkeypatch.setattr(kh, "fetch_sprint_kpi_data", fake_fetch)
    at = AppTest.from_file(PAGE, default_timeout=60)
    at.run()
    # Single sprint number: no separate KPI sprint input while Overview is queried by sprint
    assert not [t for t in at.text_input if t.key == "sr_kpi_sprint_widget"]
    at.text_input(key="ov_sprint_num").set_value("42").run()
    at.button(key="btn_calc_sprint_kpis").click().run()

    assert not at.exception
    assert queried == ["42"]
    assert at.session_state["current_sprint_metrics"]["sprint_name"] == "Sprint 42"
    assert any("Sprint 42" in s.value for s in at.success)


def test_kpi_sprint_input_only_when_overview_uses_jql(monkeypatch):
    queried = []
    monkeypatch.setattr(kh, "fetch_sprint_kpi_data", lambda *a: queried.append(a[4]) or _fake_result())
    at = AppTest.from_file(PAGE, default_timeout=60)
    at.run()
    at.radio(key="ov_query_type").set_value("Overview JQL Query").run()
    at.text_input(key="sr_kpi_sprint_widget").set_value("77").run()
    at.button(key="btn_calc_sprint_kpis").click().run()

    assert not at.exception
    assert queried == ["77"]


def test_workbook_shows_calculated_kpis():
    at = AppTest.from_file(PAGE, default_timeout=60)
    at.session_state["current_sprint_metrics"] = {
        "sprint_name": "Sprint 42", "dates": "2026-10-05 to 2026-10-16", "total_sp": "8",
        "items": {kh.ITEMS_COMMITTED_KPI: "2"}, "quality": {},
    }
    at.session_state["active_tab"] = "✍️ Workbook"
    at.run()

    assert not at.exception
    table = next(df.value for df in at.dataframe if "In PDF" in df.value.columns).set_index("KPI")
    assert table.loc["Committed SP (at Start)", "Value"] == "8"
    assert table.loc["Committed", "Value"] == "2"


def _edit_kpi_selection(at, rows):
    states = at._tree.get_widget_states()
    widget = states.widgets.add()
    widget.id = next(df.proto.id for df in at.dataframe if "In PDF" in df.value.columns)
    widget.string_value = json.dumps({"edited_rows": rows, "added_rows": [], "deleted_rows": []})
    at._run(states)
    assert not at.exception


def test_workbook_pdf_checkboxes_sync_with_ingestion_and_preserve_values(monkeypatch, tmp_path):
    monkeypatch.setattr("utils.persistence.DATA_DIR", str(tmp_path))
    monkeypatch.setattr("dotenv.load_dotenv", lambda *args, **kwargs: False)
    at = AppTest.from_file(PAGE, default_timeout=60)
    at.session_state["current_sprint_metrics"] = {
        "items": {"Committed": "2", "Delivered": "3"}, "quality": {}}
    at.session_state["include_sprint_kpis"] = True
    at.session_state["sprint_kpi_selection"] = ["Committed"]
    at.session_state["active_tab"] = "✍️ Workbook"
    at.run()
    table = next(df.value for df in at.dataframe if "In PDF" in df.value.columns)
    committed = str(table.index[table["KPI"] == "Committed"][0])
    delivered = str(table.index[table["KPI"] == "Delivered"][0])
    _edit_kpi_selection(at, {committed: {"In PDF": False}, delivered: {"In PDF": True}})
    assert at.session_state["sprint_kpi_selection"] == ["Delivered"]
    assert at.session_state["current_sprint_metrics"]["items"]["Committed"] == "2"
    table = next(df.value for df in at.dataframe if "In PDF" in df.value.columns).set_index("KPI")
    assert not table.loc["Committed", "In PDF"] and table.loc["Delivered", "In PDF"]
    at.session_state["active_tab"] = "🔌 Ingestion"
    at.run()
    assert at.multiselect(key="sprint_kpi_selection_widget").value == ["Delivered"]
    at.session_state["active_tab"] = "✍️ Workbook"
    at.run()
    table = next(df.value for df in at.dataframe if "In PDF" in df.value.columns)
    delivered = str(table.index[table["KPI"] == "Delivered"][0])
    _edit_kpi_selection(at, {delivered: {"In PDF": False}})
    assert at.session_state["sprint_kpi_selection"] == []
    at.session_state["active_tab"] = "🔌 Ingestion"
    at.run()
    assert at.multiselect(key="sprint_kpi_selection_widget").value == []


def test_checking_workbook_kpi_enables_pdf_section(monkeypatch, tmp_path):
    monkeypatch.setattr("utils.persistence.DATA_DIR", str(tmp_path))
    monkeypatch.setattr("dotenv.load_dotenv", lambda *args, **kwargs: False)
    at = AppTest.from_file(PAGE, default_timeout=60)
    at.session_state["current_sprint_metrics"] = {"items": {"Committed": "2"}, "quality": {}}
    at.session_state["include_sprint_kpis"] = False
    at.session_state["sprint_kpi_selection"] = []
    at.session_state["active_tab"] = "✍️ Workbook"
    at.run()
    table = next(df.value for df in at.dataframe if "In PDF" in df.value.columns)
    index = str(table.index[table["KPI"] == "Committed"][0])
    _edit_kpi_selection(at, {index: {"In PDF": True}})
    assert at.session_state["include_sprint_kpis"]
    assert at.session_state["sprint_kpi_selection"] == ["Committed"]
    at.session_state["active_tab"] = "🔌 Ingestion"
    at.run()
    assert at.checkbox(key="include_sprint_kpis_widget").value


def test_workbook_deletion_updates_pdf_selection_and_restores_rows(monkeypatch, tmp_path):
    monkeypatch.setattr("utils.persistence.DATA_DIR", str(tmp_path))
    monkeypatch.setattr("dotenv.load_dotenv", lambda *args, **kwargs: False)
    at = AppTest.from_file(PAGE, default_timeout=60)
    at.session_state["current_sprint_metrics"] = {
        "sprint_name": "Sprint 42", "total_sp": "8",
        "items": {"Committed": "2", "Delivered": "3"}, "quality": {}}
    at.session_state["include_sprint_kpis"] = True
    at.session_state["sprint_kpi_selection"] = ["Committed", "Delivered"]
    at.session_state["active_tab"] = "✍️ Workbook"
    at.run()
    table = next(df.value for df in at.dataframe if "In PDF" in df.value.columns)
    indices = [str(table.index[table["KPI"] == name][0]) for name in ("Committed", "Delivered")]
    _edit_kpi_selection(at, {index: {"Select": True} for index in indices})
    assert not at.button(key="btn_delete_sprint_kpis").disabled
    at.button(key="btn_delete_sprint_kpis").click().run()
    assert not at.exception
    table = next(df.value for df in at.dataframe if "In PDF" in df.value.columns)
    assert "Committed" not in table["KPI"].values and "Delivered" not in table["KPI"].values
    assert at.session_state["sprint_kpi_selection"] == []
    assert at.session_state["current_sprint_metrics"]["items"]["Committed"] == "2"
    at.session_state["active_tab"] = "🔌 Ingestion"
    at.run()
    assert at.session_state["sprint_kpi_selection"] == []
    assert at.multiselect(key="sprint_kpi_selection_widget").value == []
    at.session_state["active_tab"] = "✍️ Workbook"
    at.run()
    at.button(key="btn_restore_sprint_kpis").click().run()
    assert not at.exception
    table = next(df.value for df in at.dataframe if "In PDF" in df.value.columns)
    assert set(table.loc[table["In PDF"], "KPI"]) == {"Committed", "Delivered"}


def test_selecting_deleted_kpi_in_ingestion_restores_its_row(monkeypatch, tmp_path):
    monkeypatch.setattr("utils.persistence.DATA_DIR", str(tmp_path))
    monkeypatch.setattr("dotenv.load_dotenv", lambda *args, **kwargs: False)
    at = AppTest.from_file(PAGE, default_timeout=60)
    at.session_state["current_sprint_metrics"] = {"items": {"Committed": "2"}, "quality": {}}
    at.session_state["include_sprint_kpis"] = True
    at.session_state["sprint_kpi_selection"] = []
    at.session_state["sr_hidden_kpis"] = ["Committed"]
    at.session_state["sr_deleted_pdf_kpis"] = ["Committed"]
    at.run()
    at.multiselect(key="sprint_kpi_selection_widget").set_value(["Committed"]).run()
    assert not at.exception
    assert at.session_state["sr_hidden_kpis"] == []
    at.session_state["active_tab"] = "✍️ Workbook"
    at.run()
    table = next(df.value for df in at.dataframe if "In PDF" in df.value.columns)
    assert table.loc[table["KPI"] == "Committed", "In PDF"].iloc[0]


def test_deleted_kpi_is_excluded_from_actual_pdf(monkeypatch, tmp_path):
    class State(dict):
        __getattr__ = dict.__getitem__

    monkeypatch.setattr("utils.persistence.DATA_DIR", str(tmp_path))
    monkeypatch.setattr("dotenv.load_dotenv", lambda *args, **kwargs: False)
    at = AppTest.from_file(PAGE, default_timeout=60)
    at.session_state["current_sprint_metrics"] = {
        "items": {"Committed": "2", "Delivered": "3"}, "quality": {}}
    at.session_state["include_sprint_kpis"] = True
    at.session_state["sprint_kpi_selection"] = ["Committed", "Delivered"]
    at.session_state["active_tab"] = "✍️ Workbook"
    at.run()
    table = next(df.value for df in at.dataframe if "In PDF" in df.value.columns)
    index = str(table.index[table["KPI"] == "Committed"][0])
    _edit_kpi_selection(at, {index: {"Select": True}})
    at.button(key="btn_delete_sprint_kpis").click().run()
    assert not at.exception

    monkeypatch.setattr(pdf_helpers.st, "session_state", State(primary_color="#1E3A8A", project_name="Test"))
    items = pd.DataFrame([{"Select": False, "Type": "Story", "Key": "P-1", "Summary": "Topic",
                           "Status": "Done", "Epic": "Epic", "Fix Version": "1.0", "Labels": ""}])
    config = {"include_sprint_kpis": True, "sprint_kpi_selection": at.session_state["sprint_kpi_selection"],
              "current_sprint_metrics": at.session_state["current_sprint_metrics"], "custom_tables": [],
              "next_release_df": None, "primary_color": "#1E3A8A", "project_name": "Test", "sprint_number": "1"}
    text = "\n".join(page.extract_text() or "" for page in PdfReader(build_sprint_review_pdf(items, items, config)).pages)
    assert "Delivered" in text
    assert "Committed" not in text


def test_workbook_pdf_checkbox_controls_generated_pdf(monkeypatch, tmp_path):
    class State(dict):
        __getattr__ = dict.__getitem__

    monkeypatch.setattr("utils.persistence.DATA_DIR", str(tmp_path))
    monkeypatch.setattr("dotenv.load_dotenv", lambda *args, **kwargs: False)
    at = AppTest.from_file(PAGE, default_timeout=60)
    at.session_state["current_sprint_metrics"] = {
        "items": {"Committed": "2", "Delivered": "3"}, "quality": {}}
    at.session_state["include_sprint_kpis"] = True
    at.session_state["sprint_kpi_selection"] = ["Committed", "Delivered"]
    at.session_state["active_tab"] = "✍️ Workbook"
    at.run()
    table = next(df.value for df in at.dataframe if "In PDF" in df.value.columns)
    committed = str(table.index[table["KPI"] == "Committed"][0])
    _edit_kpi_selection(at, {committed: {"In PDF": False}})
    config = {"include_sprint_kpis": at.session_state["include_sprint_kpis"],
              "sprint_kpi_selection": at.session_state["sprint_kpi_selection"],
              "current_sprint_metrics": at.session_state["current_sprint_metrics"], "custom_tables": [],
              "next_release_df": None, "primary_color": "#1E3A8A", "project_name": "Test", "sprint_number": "1"}
    monkeypatch.setattr(pdf_helpers.st, "session_state", State(primary_color="#1E3A8A", project_name="Test"))
    items = pd.DataFrame([{"Select": False, "Type": "Story", "Key": "P-1", "Summary": "Topic",
                           "Status": "Done", "Epic": "Epic", "Fix Version": "1.0", "Labels": ""}])
    text = "\n".join(page.extract_text() or "" for page in PdfReader(build_sprint_review_pdf(items, items, config)).pages)
    assert "Delivered" in text and "Committed" not in text


def test_workbook_kpis_are_a_tab():
    at = AppTest.from_file(PAGE, default_timeout=60)
    at.session_state["current_sprint_metrics"] = {"sprint_name": "Sprint 42", "total_sp": "8", "items": {}, "quality": {}}
    at.session_state["active_tab"] = "✍️ Workbook"
    at.run()
    assert not at.exception
    assert "📊 Sprint KPIs" in [t.label for t in at.tabs]


def test_workbook_kpi_tab_without_kpis_points_to_ingestion():
    at = AppTest.from_file(PAGE, default_timeout=60)
    # Same columns as a real Overview load (the Workbook groups and sorts by Epic, Fix Version, ...)
    at.session_state["overview_df"] = pd.DataFrame([{
        "Select": False, "Key": "P-1", "Summary": "s", "Epic": "E", "Status": "Done", "Fix Version": "v1",
        "Outlook": "", "Sprint Review": True, "Release Notes": True, "Assignee": "A", "Demo": False,
        "Type": "Task", "Labels": "",
    }])
    at.session_state["active_tab"] = "✍️ Workbook"
    at.run()
    assert not at.exception
    assert any("Calculate Sprint KPIs" in i.value for i in at.info)
