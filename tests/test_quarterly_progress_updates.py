"""Quarterly Progress edits and deletions must reach both report exports."""
import io
import json
from pathlib import Path

import pandas as pd
import pytest
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE
from pypdf import PdfReader
from streamlit.testing.v1 import AppTest

from utils import quarterly_planner_helpers as helpers


PAGE = str(Path(__file__).resolve().parents[1] / "tools" / "1_Quarterly_Progress.py")


@pytest.fixture
def app():
    at = AppTest.from_file(PAGE, default_timeout=60)
    at.session_state["active_tab_qprog"] = "✍️ Updates"
    at.session_state["quarterly_progress_config"] = {
        "team_labels": ["Backend", "Frontend"], "template_path": None,
    }
    at.session_state["quarterly_progress_df"] = helpers.prepare_quarterly_progress_for_presentation(
        helpers.normalize_progress_csv(pd.DataFrame([
            {"Key": "EPIC-1", "Summary": "First epic", "Completion": "20%", "Labels": "Backend"},
            {"Key": "EPIC-2", "Summary": "Second epic", "Completion": "40%", "Labels": "Backend"},
            {"Key": "EPIC-3", "Summary": "Third epic", "Completion": "60%", "Labels": "Frontend"},
        ])), ["Backend", "Frontend"],
    )
    at.run()
    assert not at.exception
    return at


def edit_rows(at, rows, button_key=None):
    # AppTest has no data-editor interaction API; send its normal frontend payload.
    if button_key:
        at.button(key=button_key).click()
    states = at._tree.get_widget_states()
    widget = states.widgets.add()
    widget.id = at.dataframe[0].proto.id
    widget.string_value = json.dumps({"edited_rows": rows, "added_rows": [], "deleted_rows": []})
    at._run(states)
    assert not at.exception


def capture_exports(monkeypatch):
    exports = {}
    for name, kind in [
        ("build_quarterly_progress_slide_pdf", "pdf"),
        ("build_quarterly_progress_pptx", "pptx"),
    ]:
        original = getattr(helpers, name)

        def capture(df, *args, _original=original, _kind=kind, **kwargs):
            exports[_kind] = {"df": df.copy(), "data": _original(df, *args, **kwargs)}
            return exports[_kind]["data"]

        monkeypatch.setattr(helpers, name, capture)
    return exports


def assert_export_text(exports, included, excluded=()):
    pdf_text = "\n".join(page.extract_text() for page in PdfReader(io.BytesIO(exports["pdf"]["data"])).pages)
    prs = Presentation(io.BytesIO(exports["pptx"]["data"]))
    pptx_text = "\n".join(
        cell.text for slide in prs.slides for shape in slide.shapes if shape.has_table
        for row in shape.table.rows for cell in row.cells
    )
    pptx_text += "\n" + "\n".join(
        shape.text for slide in prs.slides for shape in slide.shapes if shape.has_text_frame
    )
    pptx_text += "\n" + "\n".join(
        shape.text for slide in prs.slides for group in slide.shapes
        if group.shape_type == MSO_SHAPE_TYPE.GROUP
        for shape in group.shapes if shape.has_text_frame
    )
    for text in (pdf_text, pptx_text):
        for value in included:
            assert value in text
        for value in excluded:
            assert value not in text
    for export in exports.values():
        assert "Select" not in export["df"]
        assert "#" not in export["df"]


@pytest.mark.parametrize("layout", ["📋 All Epics in one table", "🧭 Grouped by initiative (Parent Link)"])
def test_edits_saved_when_switching_directly_to_report(app, monkeypatch, layout):
    app.session_state["quarterly_progress_config"]["layout"] = layout
    exports = capture_exports(monkeypatch)
    edit_rows(app, {0: {
        "Summary": "Updated epic", "Completion": "85%", "To Do": 2,
        "In progress": 3, "Closed / Resolved": 5, "Labels": "Frontend",
        "Parent Link": "INIT-8", "Status": "In Progress",
        "Presentation update": "Ready for review",
    }}, button_key="qprog_stepper_2")
    assert app.session_state["active_tab_qprog"] == "📤 Report"
    for export in exports.values():
        row = export["df"].set_index("Key").loc["EPIC-1"]
        assert row["Team"] == "Frontend"
        assert row["To Do"] == 2
        assert row["In progress"] == 3
        assert row["Closed / Resolved"] == 5
    assert_export_text(exports, ["Updated epic", "85%", "Ready for review", "INIT-8"], ["First epic"])
    app.button(key="qprog_stepper_1").click().run()
    assert not app.exception
    row = app.session_state["quarterly_progress_df"].set_index("Key").loc["EPIC-1"]
    assert row["Summary"] == "Updated epic"
    assert row["Team"] == "Frontend"


def test_deletion_resets_editor_positions_and_reaches_report(app, monkeypatch):
    exports = capture_exports(monkeypatch)
    assert app.button(key="qprog_delete_selected").disabled
    edit_rows(app, {0: {"Select": True, "Summary": "Deleted epic"}})
    assert not app.button(key="qprog_delete_selected").disabled
    app.button(key="qprog_delete_selected").click().run()
    assert not app.exception
    assert app.session_state["quarterly_progress_df"]["Key"].tolist() == ["EPIC-2", "EPIC-3"]
    edit_rows(app, {0: {"Summary": "Surviving edited epic"}}, button_key="qprog_stepper_2")
    assert_export_text(
        exports, ["Surviving edited epic", "Third epic"], ["Deleted epic", "First epic", "EPIC-1"],
    )


def test_consecutive_edits_keep_row_identity_until_report(app, monkeypatch):
    exports = capture_exports(monkeypatch)
    edit_rows(app, {0: {"Completion": "90%", "Labels": "Frontend"}})
    assert app.session_state["quarterly_progress_df"]["Key"].tolist() == ["EPIC-1", "EPIC-2", "EPIC-3"]
    edit_rows(app, {
        0: {"Completion": "90%", "Labels": "Frontend"},
        1: {"Key": "EPIC-22", "Summary": "Another edited epic"},
    }, button_key="qprog_stepper_2")
    for export in exports.values():
        rows = export["df"].set_index("Key")
        assert rows.loc["EPIC-1", "Completion"] == "90%"
        assert rows.loc["EPIC-22", "Summary"] == "Another edited epic"
        assert rows.loc["EPIC-3", "Summary"] == "Third epic"
    assert_export_text(exports, ["90%", "Another edited epic", "EPIC-22"], ["Second epic"])


def test_delete_all_rows_leaves_no_report(app):
    edit_rows(app, {0: {"Select": True}, 1: {"Select": True}, 2: {"Select": True}})
    app.button(key="qprog_delete_selected").click().run()
    assert not app.exception
    assert app.session_state["quarterly_progress_df"].empty
    app.button(key="qprog_stepper_2").click().run()
    assert not app.exception
    assert app.warning
    assert not app.get("download_button")
