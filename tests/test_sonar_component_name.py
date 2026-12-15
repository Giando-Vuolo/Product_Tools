from unittest.mock import Mock

import pytest

from utils import sonar_helpers


def test_fetch_sonar_component_name(monkeypatch):
    monkeypatch.setenv("SONAR_SERVER", "https://sonar.test")
    monkeypatch.setenv("SONAR_TOKEN", "token")
    monkeypatch.setenv("SONAR_COMPONENT", "project-key")
    get = Mock(return_value=Mock(status_code=200, json=lambda: {"component": {"name": "Example Service"}}))
    monkeypatch.setattr(sonar_helpers.requests, "get", get)
    assert sonar_helpers.fetch_sonar_component_name() == "Example Service"
    assert get.call_args.args == ("https://sonar.test/api/components/show",)
    assert get.call_args.kwargs["params"] == {"component": "project-key"}
    assert get.call_args.kwargs["allow_redirects"] is False


@pytest.mark.parametrize("response", [
    Mock(status_code=403),
    Mock(status_code=200, json=lambda: {"component": {}}),
])
def test_fetch_sonar_component_name_reports_errors(monkeypatch, response):
    monkeypatch.setattr(sonar_helpers.requests, "get", Mock(return_value=response))
    with pytest.raises(ValueError):
        sonar_helpers.fetch_sonar_component_name()


def test_latest_measurements_retain_each_metric_analysis_date():
    payload = {"measures": [
        {"metric": "coverage", "history": [{"date": "2026-11-10T10:00:00+0100", "value": "90.3"},
                                            {"date": "2026-11-11T10:00:00+0100"}]},
        {"metric": "code_smells", "history": [{"date": "2026-11-12T10:00:00+0100", "value": "5"}]},
        {"metric": "vulnerabilities", "history": [{"value": "2"}]},
    ]}
    result = sonar_helpers.latest_measurements(payload)
    assert result["Coverage %"] == {"value": 90.3, "date": "2026-11-10T10:00:00+0100"}
    assert result["Code Smells"] == {"value": 5.0, "date": "2026-11-12T10:00:00+0100"}
    assert result["Security Issues"] == {"value": 2.0, "date": None}
    assert sonar_helpers.latest_values(payload) == {"Coverage %": 90.3, "Code Smells": 5.0, "Security Issues": 2.0}
