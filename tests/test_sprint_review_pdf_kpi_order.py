"""The optional Sprint KPI block must be rendered in the PDF right before the Outlook section."""
import pandas as pd
import pytest
from pypdf import PdfReader

from utils import pdf_helpers
from utils.sprint_review_helpers import build_sprint_review_pdf


class _FakeSessionState(dict):
    """Minimal stand-in for st.session_state (supports both attribute and key access)."""

    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc


@pytest.fixture(autouse=True)
def _session_state(monkeypatch):
    # pdf_helpers' page decorators read branding values straight from st.session_state.
    fake = _FakeSessionState(primary_color="#1E3A8A", project_name="Test")
    monkeypatch.setattr(pdf_helpers.st, "session_state", fake, raising=False)
    yield fake

METRICS = {
    "items": {"Committed": 12, "Added": 2, "Delivered": 10},
    "total_sp": 40, "achieved_sp": 34, "sprint_pct": "85%", "releases": 1,
    "open_bugs": 3, "crit_bugs": 1, "resolved_bugs": 5, "cycle_time": 4.2,
    "quality": {},
}


def _items(prefix, status):
    return pd.DataFrame([{
        "Select": False, "Type": "Story", "Key": f"{prefix}-1", "Summary": f"{prefix} topic",
        "Status": status, "Epic": "Epic A", "Fix Version": "1.0.0", "Labels": "Frontend_Team",
    }])


def _pdf_text(config):
    pdf = build_sprint_review_pdf(_items("OV", "Done"), _items("OT", "To Do"), config)
    reader = PdfReader(pdf)
    return "\n".join(page.extract_text() or "" for page in reader.pages)


def _config(include):
    return {
        "include_sprint_kpis": include,
        "sprint_kpi_selection": ["Committed", "Delivered"],
        "current_sprint_metrics": METRICS,
        "custom_tables": [],
        "next_release_df": None,
        "primary_color": "#1E3A8A",
        "project_name": "Test",
        "sprint_number": "1",
    }


def test_kpi_summary_is_rendered_between_overview_and_outlook():
    text = _pdf_text(_config(True))
    overview = text.index("Overview:")
    kpis = text.index("Sprint KPI Summary:")
    outlook = text.index("Outlook:")
    assert overview < kpis < outlook


def test_kpi_summary_is_omitted_when_disabled():
    text = _pdf_text(_config(False))
    assert "Sprint KPI Summary" not in text
    assert "Outlook:" in text



VANGUARD = {
    "total": 65, "severity": {"must": 2, "should": 62, "could": 1}, "overdue": 0, "in_escalation": 0,
    "accounts": {"PROD": {"total": 65, "severity": {"must": 2, "should": 62, "could": 1}, "overdue": 0, "in_escalation": 0}},
}


def _vanguard_config(selection):
    config = _config(True)
    config["sprint_kpi_selection"] = selection
    config["current_sprint_metrics"] = {**METRICS, "quality": {"Open findings, Vanguard PROD": "65"}, "vanguard": VANGUARD}
    return config


def test_vanguard_is_drawn_as_account_card_after_the_kpi_table():
    text = _pdf_text(_vanguard_config(["Committed", "Open findings, Vanguard PROD"]))
    assert text.index("Sprint KPI Summary:") < text.index("Vanguard findings:") < text.index("Outlook:")
    assert "Vanguard · PROD" in text and "Open findings" in text
    assert "Must 2" in text and "Should 62" in text and "Could 1" in text
    # The card replaces the table rows: the KPI name and its indented breakdown are no longer repeated there
    assert "Must / Should / Could" not in text


def test_vanguard_card_only_when_the_kpi_is_selected():
    text = _pdf_text(_vanguard_config(["Committed"]))
    assert "Vanguard findings:" not in text


def test_selecting_only_vanguard_still_renders_the_section():
    text = _pdf_text(_vanguard_config(["Open findings, Vanguard PROD"]))
    assert "Sprint KPI Summary:" in text and "Vanguard · PROD" in text


def test_metrics_without_per_account_data_still_draw_one_card():
    config = _vanguard_config(["Open findings, Vanguard PROD"])
    config["current_sprint_metrics"]["vanguard"] = {k: v for k, v in VANGUARD.items() if k != "accounts"}
    text = _pdf_text(config)
    assert "Vanguard findings:" in text and "Vanguard · PROD" in text and "Must 2" in text


def test_without_any_vanguard_data_nothing_is_drawn():
    config = _vanguard_config(["Open findings, Vanguard PROD"])
    config["current_sprint_metrics"]["vanguard"] = {}
    assert "Vanguard findings:" not in _pdf_text(config)


MUST = {"id": "m1", "account": "PROD", "title": "Secret is encrypted with an AWS managed KMS key", "category": "compliance",
        "resource": "recall2-grafana-slack-webhook-url", "region": "eu-west-1", "created": "2026-12-14",
        "resolve_until": "2026-12-24", "remedy": "Use AWS KMS encryption with a customer managed key."}


def test_each_must_is_listed_under_the_card_with_its_explanation():
    config = _vanguard_config(["Open findings, Vanguard PROD"])
    config["current_sprint_metrics"]["vanguard"] = {**VANGUARD, "musts": [MUST, {**MUST, "id": "m2", "title": "Second must"}]}
    text = _pdf_text(config)
    assert text.index("Vanguard · PROD") < text.index("Must findings (2)") < text.index("Outlook:")
    assert "Secret is encrypted with an AWS managed KMS key" in text and "Second must" in text
    assert "How to fix: Use AWS KMS encryption" in text
    assert "resolve until 2026-12-24" in text and "recall2-grafana-slack-webhook-url" in text


def test_must_list_is_capped_and_says_how_many_are_missing():
    config = _vanguard_config(["Open findings, Vanguard PROD"])
    config["current_sprint_metrics"]["vanguard"] = {**VANGUARD, "musts": [{**MUST, "id": str(i), "title": f"Must {i}"} for i in range(11)]}
    text = _pdf_text(config)
    assert "Must findings (11)" in text and "Must 7" in text and "Must 8" not in text
    assert "+ 3 more must findings in Vanguard." in text


def test_no_musts_means_no_must_section():
    config = _vanguard_config(["Open findings, Vanguard PROD"])
    config["current_sprint_metrics"]["vanguard"] = {**VANGUARD, "musts": []}
    assert "Must findings" not in _pdf_text(config)


PRE_MUST = {**MUST, "id": "p1", "account": "PRELIVE", "title": "Pre-production must", "resource": "pre-db",
            "remedy": "Fix it in pre-production."}
PRE = {"total": 9, "severity": {"must": 1, "should": 5, "could": 3}, "overdue": 1, "in_escalation": 2}


def _two_accounts_config(selection):
    config = _vanguard_config(selection)
    config["current_sprint_metrics"]["vanguard"] = {
        **VANGUARD, "accounts": {**VANGUARD["accounts"], "PRELIVE": PRE}, "musts": [PRE_MUST, MUST]}
    return config


def test_preproduction_section_follows_production_with_its_own_card_and_musts():
    text = _pdf_text(_two_accounts_config(["Open findings, Vanguard PROD", "Open findings, Vanguard PRELIVE"]))
    order = [text.index(marker) for marker in
             ("Vanguard · PROD", "Secret is encrypted", "Vanguard · PRELIVE", "Pre-production must", "Outlook:")]
    assert order == sorted(order)
    assert "Must findings (1)" in text and text.count("Must findings (1)") == 2
    assert "Fix it in pre-production." in text


def test_only_the_selected_accounts_are_drawn():
    text = _pdf_text(_two_accounts_config(["Open findings, Vanguard PRELIVE"]))
    assert "Vanguard · PRELIVE" in text and "Vanguard · PROD" not in text
    assert "Pre-production must" in text and "Secret is encrypted" not in text


def test_a_card_is_never_separated_from_its_first_must_by_a_page_break():
    from reportlab.platypus import KeepTogether
    from utils.pdf_helpers import build_vanguard_sections_pdf_block
    config = _two_accounts_config([])
    flowables = build_vanguard_sections_pdf_block(config["current_sprint_metrics"]["vanguard"], ["PROD", "PRELIVE"])
    groups = [f for f in flowables if isinstance(f, KeepTogether)]
    assert len(groups) == 2
    for group in groups:  # card (drawing), spacer, "Must findings" heading, first entry
        assert len(group._content) == 4
    led = build_vanguard_sections_pdf_block(config["current_sprint_metrics"]["vanguard"], ["PROD"], lead=["TITLE"])
    assert led[0]._content[0] == "TITLE" and len(led[0]._content) == 5
