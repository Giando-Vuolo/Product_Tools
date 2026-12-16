"""Release Calendar API reuses the UI's parser and Sprint Review release model."""
import base64
import io
from datetime import date, timedelta
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader

from test_api import api
from test_release_calendar import SAMPLE
from test_sprint_review_calendar_releases import calendar_for_today
from utils import release_calendar as rc


HEADERS = {"X-API-Key": "test-key"}
EVENTS = "/api/v1/release-calendar/events"
RELEASES = "/api/v1/release-calendar/next-releases"


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("API_KEY", "test-key")
    monkeypatch.setenv(rc.ENV_ICS_URL, "https://calendar.example/subscription")
    monkeypatch.setenv("CONFLUENCE_API_TOKEN", "test-token")
    monkeypatch.setenv("JIRA_AUTH_METHOD", "Personal Access Token (PAT)")
    monkeypatch.setenv("JIRA_EMAIL", "test@example.com")
    return TestClient(api.app)


def test_events_match_shared_parser_and_filter(client):
    with patch.object(rc, "fetch_ics", return_value=SAMPLE) as fetch:
        response = client.get(EVENTS, headers=HEADERS, params={
            "start_date": "2026-12-01", "end_date": "2026-12-31", "event_type": "Prod Deploy"})
    assert response.status_code == 200, response.text
    expected = rc.filter_events(rc.events_dataframe(rc.parse_ics(SAMPLE)),
                                date(2026, 12, 1), date(2026, 12, 31), ["Prod Deploy"])
    result = response.json()
    assert result["count"] == len(expected)
    assert [row["uid"] for row in result["events"]] == expected["UID"].tolist()
    assert result["name"] == "Sample Release Calendar" and result["timezone"] == "Europe/Madrid"
    assert any("Spring Boot" in row["description"] for row in result["events"])
    assert "calendar.example" not in response.text and "test-token" not in response.text
    fetch.assert_called_once_with("https://calendar.example/subscription", "test-token",
                                  "Personal Access Token (PAT)", "test@example.com")


def test_next_releases_match_sprint_review_and_dates(client):
    calendar = calendar_for_today()
    with patch.object(rc, "fetch_ics", return_value="calendar"), patch.object(rc, "parse_ics", return_value=calendar):
        response = client.get(RELEASES, headers=HEADERS)
    assert response.status_code == 200, response.text
    assert response.json() == {"releases": rc.target_next_releases(calendar).to_dict(orient="records"), "count": 2}
    assert response.json()["releases"][0]["Comments"] == "First & second\n<production>"


def test_future_deployment_is_not_hidden_by_earlier_event():
    today = date(2026, 12, 16)
    events = [
        rc.CalendarEvent("old", "Release 1.0", today - timedelta(days=1), today - timedelta(days=1),
                         "Prod Deploy", "Old deployment"),
        rc.CalendarEvent("new", "Release 1.0", today + timedelta(days=2), today + timedelta(days=2),
                         "Prod Deploy", "Upcoming deployment"),
    ]
    records = rc.target_next_releases(rc.Calendar("Test", "UTC", events), today).to_dict(orient="records")
    assert records == [{"Version": "1.0.0", "Target Date": "2026-12-18", "Comments": "Upcoming deployment"}]


def test_calendar_releases_can_be_used_in_agent_workspace_pdf(client, monkeypatch, tmp_path):
    monkeypatch.setenv("AGENT_WORKSPACE_DB", str(tmp_path / "workspace.sqlite3"))
    with patch.object(rc, "fetch_ics", return_value="calendar"), patch.object(rc, "parse_ics", return_value=calendar_for_today()):
        releases = client.get(RELEASES, headers=HEADERS).json()["releases"]
    created = client.post("/api/v1/sprint-review/workspaces", headers=HEADERS,
                          json={"next_release_df": releases})
    assert created.status_code == 201, created.text
    workspace_id = created.json()["id"]
    response = client.post(f"/api/v1/sprint-review/workspaces/{workspace_id}/generate-pdf", headers=HEADERS)
    assert response.status_code == 200, response.text
    pdf = base64.b64decode(response.json()["pdf_base64"], validate=True)
    text = "\n".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(pdf)).pages)
    assert "3.0.0" in text and "First & second" in text and "<production>" in text
    assert "4.0.0" in text and "Later release" in text


def test_empty_calendar_returns_empty_releases(client):
    with patch.object(rc, "fetch_ics", return_value="calendar"), patch.object(
            rc, "parse_ics", return_value=rc.Calendar("Empty", "UTC", [])):
        response = client.get(RELEASES, headers=HEADERS)
    assert response.status_code == 200, response.text
    assert response.json() == {"releases": [], "count": 0}


def test_auth_invalid_range_and_missing_config(client, monkeypatch):
    assert client.get(EVENTS).status_code in (401, 403)
    assert client.get(RELEASES).status_code in (401, 403)
    assert client.get(EVENTS, headers=HEADERS, params={"start_date": "2027-01-02", "end_date": "2027-01-01"}).status_code == 422
    monkeypatch.delenv(rc.ENV_ICS_URL)
    assert client.get(RELEASES, headers=HEADERS).status_code == 400


def test_calendar_failure_does_not_expose_details(client):
    with patch.object(rc, "fetch_ics", side_effect=rc.CalendarError("private-url-or-token")):
        response = client.get(EVENTS, headers=HEADERS)
    assert response.status_code == 500
    assert "private-url-or-token" not in response.text
    assert "ref" in response.json()["detail"]
