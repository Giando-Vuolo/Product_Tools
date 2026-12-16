"""Strict, read-only Jira ingestion for agent Quarterly reports."""
import re

import pandas as pd
import requests

from utils.jira_helpers import (
    _extract_parent_link_value, aggregate_epic_completion, get_custom_field_ids, get_jira_auth_headers,
    map_epic_status_for_completion_table, map_jira_status, quarterly_epics_jql,
)
from utils.quarterly_planner_helpers import prepare_quarterly_progress_for_presentation


def _search(server, headers, auth, query, fields):
    url = f"{server.rstrip('/')}/rest/api/2/search"
    issues, seen, expected = [], set(), None
    while True:
        response = requests.get(url, headers=headers, auth=auth, timeout=15,
                                params={"jql": query, "startAt": len(issues), "maxResults": 100,
                                        "fields": ",".join(fields)})
        if response.status_code != 200:
            raise ValueError(f"Jira search failed (HTTP {response.status_code}).")
        data = response.json()
        if not isinstance(data, dict) or not isinstance(data.get("issues"), list):
            raise ValueError("Jira returned invalid search results.")
        page, total = data["issues"], data.get("total")
        if type(total) is not int or total < 0 or total > 10000:
            raise ValueError("Jira returned an invalid or excessive result count.")
        if "startAt" in data and (type(data["startAt"]) is not int or data["startAt"] != len(issues)):
            raise ValueError("Jira returned an unexpected page offset.")
        if expected is None:
            expected = total
        if total != expected or len(issues) + len(page) > total or (not page and len(issues) < total):
            raise ValueError("Jira returned incomplete or changing results.")
        for issue in page:
            key = issue.get("key") if isinstance(issue, dict) else None
            if not isinstance(key, str) or not key or key in seen or not isinstance(issue.get("fields"), dict):
                raise ValueError("Jira returned duplicate or invalid issues.")
            seen.add(key)
        issues.extend(page)
        if len(issues) == total:
            break
    return issues


def fetch_backlog(server, token, auth_type, email, project, committed_label, quarter_label):
    headers, auth = get_jira_auth_headers(token, auth_type, email)
    start_field, end_field = get_custom_field_ids(server, headers, auth, require_complete=True)
    fields = ["summary", "status", "labels", "description", "duedate",
              "customfield_12115", "customfield_12116", "customfield_10015", "customfield_10016"]
    fields += [field for field in (start_field, end_field) if field and field not in fields]
    query = quarterly_epics_jql(project, committed_label, quarter_label)
    issues = _search(server, headers, auth, query, fields)
    rows = []
    for issue in issues:
        fields = issue["fields"]
        rows.append({
            "Key": issue["key"],
            "Summary": fields.get("summary", "Untitled Task"),
            "Status": map_jira_status((fields.get("status") or {}).get("name", "To Do")),
            "Labels": " ".join(fields.get("labels") or []),
            "Description": fields.get("description") or "",
            "Start Date": (fields.get(start_field) if start_field else None)
            or fields.get("customfield_12115") or fields.get("customfield_10015") or "",
            "Due Date": (fields.get(end_field) if end_field else None)
            or fields.get("customfield_12116") or fields.get("customfield_10016") or fields.get("duedate") or "",
        })
    return rows


def _quoted(values):
    return ",".join('"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"' for value in values)


def fetch_progress(server, token, auth_type, email, project, committed_label, quarter_label, team_labels=None):
    headers, auth = get_jira_auth_headers(token, auth_type, email)
    response = requests.get(f"{server.rstrip('/')}/rest/api/2/field", headers=headers, auth=auth, timeout=10)
    if response.status_code != 200:
        raise ValueError(f"Jira field lookup failed (HTTP {response.status_code}).")
    metadata = response.json()
    if not isinstance(metadata, list) or not all(isinstance(field, dict) for field in metadata):
        raise ValueError("Jira returned invalid field metadata.")
    parents = [field.get("id") for field in metadata if str(field.get("name", "")).strip().lower() == "parent link"]
    if len(parents) > 1 or any(not isinstance(field, str) or not re.fullmatch(r"customfield_\d+", field) for field in parents):
        raise ValueError("Jira returned ambiguous or invalid Parent Link field metadata.")
    parent_field = parents[0] if parents else None
    epic_fields = ["summary", "status", "labels", "parent", "fixVersions", "assignee",
                   "customfield_10014", "customfield_10000", "customfield_10008", "customfield_10009"]
    if parent_field and parent_field not in epic_fields:
        epic_fields.append(parent_field)
    epics = _search(server, headers, auth, quarterly_epics_jql(project, committed_label, quarter_label), epic_fields)
    if not epics:
        return []
    epic_keys = [issue["key"] for issue in epics]
    children, seen = [], set()
    for offset in range(0, len(epic_keys), 100):
        batch_keys = epic_keys[offset:offset + 100]
        batch = _search(server, headers, auth, f'"Epic Link" in ({_quoted(batch_keys)})',
                        ["status", "customfield_10014", "customfield_10000", "customfield_10008", "customfield_10009"])
        for issue in batch:
            if issue["key"] in seen:
                raise ValueError("Jira returned a child issue in multiple batches.")
            seen.add(issue["key"])
            fields = issue["fields"]
            if not isinstance(fields.get("status"), dict) or not fields["status"].get("name"):
                raise ValueError("A child issue is missing its Jira status.")
            values = [fields.get(name) for name in ("customfield_10014", "customfield_10000",
                                                     "customfield_10008", "customfield_10009")]
            first = next((value for value in values if value), None)
            key = first.get("key", str(first)) if isinstance(first, dict) else str(first) if first else None
            if key not in batch_keys:
                raise ValueError("A child issue could not be associated with the requested Epics.")
        children.extend(batch)
        if len(children) > 10000:
            raise ValueError("Jira child issue limit exceeded.")
    completion, counts = aggregate_epic_completion(epic_keys, children, "Epic Link")
    found = {}
    for issue in epics:
        fields = issue["fields"]
        parent = _extract_parent_link_value(fields.get(parent_field)) if parent_field else (None, None, None)
        if not parent[0] and not parent[2]:
            parent = _extract_parent_link_value(fields.get("parent"))
        found[issue["key"]] = parent
    missing_keys = sorted({key for key, summary, _ in found.values() if key and not summary})
    missing_ids = sorted({ident for key, _, ident in found.values() if ident and not key})
    lookup = {}
    for field, values in (("key", missing_keys), ("id", missing_ids)):
        for offset in range(0, len(values), 100):
            batch = values[offset:offset + 100]
            for issue in _search(server, headers, auth, f"{field} in ({_quoted(batch)})", ["summary"]):
                entry = (issue["key"], issue["fields"].get("summary"))
                lookup[issue["key"]] = entry
                if issue.get("id") is not None:
                    lookup[str(issue["id"])] = entry
    rows = []
    for issue in epics:
        fields, key = issue["fields"], issue["key"]
        parent_key, parent_summary, parent_id = found[key]
        if (parent_key and not parent_summary) or (parent_id and not parent_key):
            resolved = lookup.get(parent_key) or lookup.get(parent_id)
            if not resolved or not resolved[0] or not resolved[1]:
                raise ValueError("A Jira Parent Link could not be resolved.")
            parent_key, parent_summary = parent_key or resolved[0], parent_summary or resolved[1]
        parent_display = f"{parent_key} - {parent_summary}" if parent_key and parent_summary else parent_key or "-"
        fix_versions = fields.get("fixVersions") or []
        epic = "-"
        for field in ("customfield_10014", "customfield_10000", "customfield_10008", "customfield_10009"):
            value = fields.get(field)
            if value:
                epic = value.get("key", str(value)) if isinstance(value, dict) else str(value)
                break
        if epic == "-" and fields.get("parent"):
            parent = fields["parent"]
            jira_parent_key = parent.get("key", "")
            jira_parent_summary = (parent.get("fields") or {}).get("summary", "")
            epic = f"{jira_parent_key} - {jira_parent_summary}" if jira_parent_summary else jira_parent_key
        rows.append({
            "Parent Link": parent_display, "Key": key, "Summary": fields.get("summary", "Untitled Task"),
            "Completion": completion[key], **counts[key], "Epic": epic,
            "Status": map_epic_status_for_completion_table((fields.get("status") or {}).get("name", "To Do")),
            "Fix Version": fix_versions[0].get("name", "") if fix_versions else "",
            "Assignee": (fields.get("assignee") or {}).get("displayName", "Unassigned"),
            "Labels": " ".join(fields.get("labels") or []),
        })
    return prepare_quarterly_progress_for_presentation(pd.DataFrame(rows), team_labels).to_dict(orient="records")
