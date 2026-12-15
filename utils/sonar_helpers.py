import os
from datetime import datetime, timedelta

import requests

# Sonar metric key -> column name used in the dashboard, the Confluence table and the charts.
SONAR_KPIS = {
    "code_smells": "Code Smells",
    "vulnerabilities": "Security Issues",
    "coverage": "Coverage %",
}


def sonar_configured():
    return all(os.getenv(k) for k in ("SONAR_SERVER", "SONAR_TOKEN", "SONAR_COMPONENT"))


def fetch_sonar_component_name():
    """Return the display name for the configured SonarQube component."""
    server = os.getenv("SONAR_SERVER", "").rstrip("/")
    component = os.getenv("SONAR_COMPONENT", "")
    response = requests.get(f"{server}/api/components/show", params={"component": component},
                            headers={"Authorization": f"Bearer {os.getenv('SONAR_TOKEN', '')}"},
                            timeout=15, allow_redirects=False)
    if response.status_code != 200:
        raise ValueError(f"SonarQube component lookup failed (HTTP {response.status_code})")
    payload = response.json()
    component_data = payload.get("component") if isinstance(payload, dict) else None
    name = component_data.get("name") if isinstance(component_data, dict) else None
    if not isinstance(name, str) or not name.strip():
        raise ValueError("SonarQube component lookup returned no display name.")
    return name.strip()


def fetch_sonar_kpi_snapshot(as_of=None):
    """Return each metric's latest value and its actual analysis date."""
    server = os.getenv("SONAR_SERVER", "").rstrip("/")
    to_date = (as_of or datetime.now()).date()
    params = {
        "component": os.getenv("SONAR_COMPONENT", ""),
        "metrics": ",".join(SONAR_KPIS),
        # ponytail: 90-day window fits in one page (one point per analysis); widen it if the component goes 90 days without analysis
        "from": (to_date - timedelta(days=90)).isoformat(),
        "to": to_date.isoformat(),
        "ps": 1000,
    }
    headers = {"Authorization": f"Bearer {os.getenv('SONAR_TOKEN', '')}"}
    resp = requests.get(f"{server}/api/measures/search_history", headers=headers, params=params, timeout=15)
    if resp.status_code != 200:
        raise ValueError(f"SonarQube API Error {resp.status_code}")
    return latest_measurements(resp.json())


def fetch_sonar_kpis(as_of=None):
    """Return historical metric values for the configured component."""
    return {name: measurement["value"] for name, measurement in fetch_sonar_kpi_snapshot(as_of).items()}


def check_sonar_connection(server, token, component, timeout=8):
    """Returns (ok, message): validates server, token and component in one call."""
    if not (server and token and component):
        return False, "Server, token or component empty"
    try:
        resp = requests.get(f"{server.rstrip('/')}/api/components/show", params={"component": component},
                            headers={"Authorization": f"Bearer {token.strip()}"}, timeout=timeout)
    except requests.RequestException as e:
        return False, f"Connection Failed ({e})"
    if resp.status_code == 200:
        return True, f"Component `{resp.json().get('component', {}).get('name', component)}` found"
    if resp.status_code == 404:
        return False, f"Component `{component}` not found"
    return False, f"Auth Failed (HTTP {resp.status_code})"


def latest_values(payload):
    return {name: measurement["value"] for name, measurement in latest_measurements(payload).items()}


def latest_measurements(payload):
    values = {}
    for measure in payload.get("measures", []):
        points = [p for p in measure.get("history", []) if p.get("value") is not None]
        if points:
            point = points[-1]
            values[SONAR_KPIS[measure["metric"]]] = {"value": float(point["value"]), "date": point.get("date")}
    return values


def format_kpi_value(name, value):
    if value is None or value == "":
        return ""
    return f"{value:.1f}%" if name == SONAR_KPIS["coverage"] else str(int(value))


if __name__ == "__main__":
    sample = {"measures": [
        {"metric": "code_smells", "history": [{"date": "d1", "value": "3089"}, {"date": "d2", "value": "3029"}]},
        {"metric": "coverage", "history": [{"date": "d1", "value": "90.3"}, {"date": "d2"}]},
        {"metric": "vulnerabilities", "history": []},
    ]}
    values = latest_values(sample)
    assert values == {"Code Smells": 3029.0, "Coverage %": 90.3}, values
    assert format_kpi_value("Coverage %", 90.3) == "90.3%"
    assert format_kpi_value("Code Smells", 3029.0) == "3029"
    assert format_kpi_value("Security Issues", None) == ""
    print("sonar_helpers OK")
