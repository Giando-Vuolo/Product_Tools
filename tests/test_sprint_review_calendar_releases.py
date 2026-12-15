from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pandas as pd
from pypdf import PdfReader
from streamlit.testing.v1 import AppTest

from utils import pdf_helpers, release_calendar as rc
from utils.sprint_review_helpers import build_sprint_review_pdf


PAGE = str(Path(__file__).resolve().parents[1] / "tools" / "2_Sprint_Review.py")


def calendar_for_today():
    today = date.today()
    events = [
        rc.CalendarEvent("past", "Release 1.0.0", today - timedelta(days=1), today - timedelta(days=1), "Prod Deploy"),
        rc.CalendarEvent("today", "Release 2.0.0", today, today, "Prod Deploy"),
        rc.CalendarEvent("tomorrow", "Release 3.0.0", today + timedelta(days=1), today + timedelta(days=1),
                         "Prod Deploy", "First & second\n<production>"),
        rc.CalendarEvent("later", "Release 4.0.0", today + timedelta(days=5), today + timedelta(days=5),
                         "Prod Deploy", "Later release"),
        rc.CalendarEvent("no-prod", "Release 5.0.0", today + timedelta(days=2), today + timedelta(days=2),
                         "BAT", "Not a release description"),
    ]
    return rc.Calendar("Release Calendar", "UTC", events)


def test_target_releases_start_tomorrow_and_use_prod_descriptions():
    result = rc.target_next_releases(calendar_for_today())
    assert result["Version"].tolist() == ["3.0.0", "4.0.0"]
    assert result.iloc[0]["Target Date"] == (date.today() + timedelta(days=1)).isoformat()
    assert result.iloc[0]["Comments"] == "First & second\n<production>"


def test_merge_keeps_existing_fields_and_adds_missing_values():
    incoming = rc.target_next_releases(calendar_for_today())
    existing = pd.DataFrame([
        {"Version": "v3.0.0", "Target Date": "manual date", "Comments": "manual description"},
        {"Version": "4.0.0", "Target Date": "", "Comments": None},
        {"Version": "manual", "Target Date": "", "Comments": "keep"},
    ])
    result = rc.merge_target_next_releases(existing, incoming)
    assert result.iloc[0]["Target Date"] == "manual date"
    assert result.iloc[0]["Comments"] == "manual description"
    assert result.iloc[1]["Target Date"] == (date.today() + timedelta(days=5)).isoformat()
    assert result.iloc[1]["Comments"] == "Later release"
    assert result.iloc[2]["Comments"] == "keep"
    assert len(result) == 3


def test_branding_imports_calendar_and_persists(tmp_path, monkeypatch):
    monkeypatch.setattr("utils.persistence.DATA_DIR", str(tmp_path))
    with patch("dotenv.load_dotenv", lambda *args, **kwargs: False):
        at = AppTest.from_file(PAGE, default_timeout=60)
        at.session_state["active_tab"] = "🎨 Branding"
        at.session_state["release_calendar_data"] = {"calendar": calendar_for_today(), "loaded_at": datetime.now()}
        at.run()
        assert not at.exception
        assert at.session_state["next_release_df"]["Version"].tolist() == ["3.0.0", "4.0.0"]
        saved = pd.read_csv(tmp_path / "sprint_review_next_release.csv")
        assert saved.iloc[0]["Comments"] == "First & second\n<production>"
        at.run()
        assert len(at.session_state["next_release_df"]) == 2


def test_branding_fetches_calendar_when_not_loaded(tmp_path, monkeypatch):
    monkeypatch.setattr("utils.persistence.DATA_DIR", str(tmp_path))
    monkeypatch.setenv(rc.ENV_ICS_URL, "https://calendar.test/calendar.ics")
    download = lambda *args: "test calendar"
    monkeypatch.setattr(rc, "fetch_ics", download)
    monkeypatch.setattr(rc, "parse_ics", lambda text: calendar_for_today())
    with patch("dotenv.load_dotenv", lambda *args, **kwargs: False):
        at = AppTest.from_file(PAGE, default_timeout=60)
        at.session_state["active_tab"] = "🎨 Branding"
        at.run()
        assert not at.exception
        assert at.session_state["next_release_df"]["Version"].tolist() == ["3.0.0", "4.0.0"]
        assert (tmp_path / "sprint_review_next_release.csv").exists()


def test_failed_calendar_fetch_keeps_existing_releases(tmp_path, monkeypatch):
    monkeypatch.setattr("utils.persistence.DATA_DIR", str(tmp_path))
    monkeypatch.setenv(rc.ENV_ICS_URL, "https://calendar.test/calendar.ics")
    def failed(*args):
        raise rc.CalendarError("Calendar unavailable")
    monkeypatch.setattr(rc, "fetch_ics", failed)
    with patch("dotenv.load_dotenv", lambda *args, **kwargs: False):
        at = AppTest.from_file(PAGE, default_timeout=60)
        at.session_state["active_tab"] = "🎨 Branding"
        at.session_state["next_release_df"] = pd.DataFrame([{
            "Version": "manual", "Target Date": "2027-01-01", "Comments": "Keep me"}])
        at.run()
        assert not at.exception
        assert at.session_state["next_release_df"].iloc[0]["Comments"] == "Keep me"
        assert any("Calendar unavailable" in warning.value for warning in at.warning)


def test_calendar_description_survives_pdf_export(monkeypatch):
    class State(dict):
        __getattr__ = dict.__getitem__
    monkeypatch.setattr(pdf_helpers.st, "session_state", State(primary_color="#1E3A8A", project_name="Test"))
    items = pd.DataFrame([{"Select": False, "Type": "Story", "Key": "P-1", "Summary": "Topic",
                           "Status": "Done", "Epic": "Epic", "Fix Version": "1.0", "Labels": ""}])
    config = {"next_release_df": rc.target_next_releases(calendar_for_today()), "custom_tables": [],
              "primary_color": "#1E3A8A", "project_name": "Test", "sprint_number": "1"}
    pdf = build_sprint_review_pdf(items, items, config)
    text = "\n".join(page.extract_text() or "" for page in PdfReader(pdf).pages)
    assert "First & second" in text
    assert "<production>" in text
