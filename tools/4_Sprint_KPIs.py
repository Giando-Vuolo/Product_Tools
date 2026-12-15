import streamlit as st
import pandas as pd
import requests
import os
import re
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor
import numpy as np
from html.parser import HTMLParser
import altair as alt

from utils.kpi_helpers import (
    fetch_sprint_kpi_data,
    publish_kpis_to_confluence,
    fetch_confluence_kpi_history,
    sort_df_chronologically,
    format_sprint_label,
    QUALITY_KPIS, configured_quality_kpis, build_code_quality_chart,
    ITEM_KPIS, ITEMS_COMMITTED_KPI, ITEMS_ADDED_KPI, ITEMS_DELIVERED_KPI, build_items_chart,
    compute_sprint_metrics, metrics_to_table_row, without_jira_kpis, vanguard_totals, vanguard_detail_rows,
    historical_sonar_kpis, historical_sonar_snapshot, is_quality_kpi,
)

from utils.sonar_helpers import SONAR_KPIS, sonar_configured, fetch_sonar_component_name, format_kpi_value
from utils.sbom_helpers import (sbom_configured, sbom_kpis, sbom_kpi_name,
                                fetch_deduplicated_findings_by_stage, format_severity_breakdown)
from utils.vanguard_helpers import (vanguard_configured, fetch_platform_findings_summary, scope_accounts,
                                    vanguard_kpi_name, vanguard_kpis)

# KPI sources the user can switch on/off: (key, label, configured?). Jira is always used to find the sprint and its
# dates; its toggle only controls whether its KPIs are shown and published.
KPI_SOURCES = [
    ("jira", "Jira", lambda: True),
    ("sonar", "SonarQube", sonar_configured),
    ("sbom", "SBOM Inventory", sbom_configured),
    ("vanguard", "Vanguard", vanguard_configured),
]


def source_enabled(key):
    """Whether a KPI source is configured and switched on in the KPI Sources toggles."""
    configured = next(is_configured for k, _, is_configured in KPI_SOURCES if k == key)
    return bool(st.session_state.get(f"kpi_src_{key}", True)) and configured()


def selected_quality_kpis():
    """Quality KPI names of the enabled sources, in table order."""
    return ((list(SONAR_KPIS.values()) if source_enabled("sonar") else [])
            + (sbom_kpis() if source_enabled("sbom") else [])
            + (vanguard_kpis() if source_enabled("vanguard") else []))


def enabled_sources():
    return frozenset(key for key, _, _ in KPI_SOURCES if source_enabled(key))


def invalidate_current_kpis():
    st.session_state.pop("current_sprint_metrics", None)
    st.session_state.pop("current_sprint_kpi_df", None)


def fetch_sprint_kpi_dataset():
    st.session_state.kpi_loading = True
    st.session_state.kpi_error = ""
    
    server = st.session_state.get("jira_server", "")
    token = st.session_state.get("jira_token", "")
    auth_type = st.session_state.get("jira_auth_method", "")
    email = st.session_state.get("jira_email", "")
    sprint_query = st.session_state.get("kpi_sprint_query", "")
    selected_types = st.session_state.get("kpi_selected_types", [])
    
    # Snapshot sources do not depend on the Jira result.
    # Worker threads never touch st.session_state; results are read back on the script thread.
    executor = ThreadPoolExecutor(max_workers=4)
    vanguard_future = executor.submit(fetch_platform_findings_summary) if source_enabled("vanguard") else None
    sbom_future = executor.submit(fetch_deduplicated_findings_by_stage) if source_enabled("sbom") else None
    try:
        res = fetch_sprint_kpi_data(server, token, auth_type, email, sprint_query, selected_types)

        if res.get("error"):
            st.session_state.kpi_error = res["error"]
            st.session_state.kpi_loading = False
            return

        quality_kpis = {}
        st.session_state.kpi_sonar_component_name = None
        st.session_state.kpi_sonar_dates = {}
        if source_enabled("sonar"):
            try:
                snapshot = historical_sonar_snapshot(res.get("sprint_end"))
                quality_kpis.update({name: measurement["value"] for name, measurement in snapshot.items()})
                st.session_state.kpi_sonar_dates = {name: measurement.get("date") for name, measurement in snapshot.items()}
            except (ValueError, KeyError, TypeError, requests.RequestException) as e:
                st.session_state.kpi_error += f"\nWarning: SonarQube: {e}"
            try:
                st.session_state.kpi_sonar_component_name = fetch_sonar_component_name()
            except (ValueError, requests.RequestException) as e:
                st.session_state.kpi_error += f"\nWarning: SonarQube component name: {e}"
        st.session_state.kpi_quality_breakdowns = {}
        st.session_state.kpi_vanguard_fetched_at = None
        st.session_state.kpi_vanguard = None
        st.session_state.kpi_sbom = None
        if sbom_future:
            try:
                sbom = sbom_future.result()
                st.session_state.kpi_sbom = {"stages": sbom["stages"],
                                             "critical_findings": sbom.get("critical_findings"),
                                             "captured_at": datetime.now(timezone.utc)}
                for label, counts in sbom["stages"].items():
                    name = sbom_kpi_name(label)
                    quality_kpis[name] = sum(counts.values())
                    st.session_state.kpi_quality_breakdowns[name] = format_severity_breakdown(counts)
                if sbom["missing_stages"]:
                    st.session_state.kpi_error += f"\nWarning: SBOM Inventory stages not found: {', '.join(sbom['missing_stages'])}."
            except (ValueError, KeyError, TypeError, requests.RequestException) as e:
                st.session_state.kpi_error += f"\nWarning: SBOM Inventory: {e}"
        if vanguard_future:
            try:
                summary = vanguard_future.result()
                for label, stats in vanguard_totals(summary)["accounts"].items():
                    quality_kpis[vanguard_kpi_name(label)] = stats["total"]
                    st.session_state.kpi_quality_breakdowns[vanguard_kpi_name(label)] = "  \n".join(
                        f"{row.strip()}: {value}" for row, value in vanguard_detail_rows(stats))
                st.session_state.kpi_vanguard_fetched_at = datetime.now(timezone.utc)
                st.session_state.kpi_vanguard = {**vanguard_totals(summary),
                                                "captured_at": st.session_state.kpi_vanguard_fetched_at}
            except ValueError as e:
                st.session_state.kpi_error += f"\nWarning: {e}"
    finally:
        executor.shutdown(wait=False)

    st.session_state.kpi_quality = quality_kpis
    st.session_state.kpi_calculated_sources = enabled_sources()
    st.session_state.kpi_data = res.get("df", pd.DataFrame())
    st.session_state.kpi_gh_added_keys = res.get("gh_added_keys", [])
    st.session_state.kpi_scope_counts = res.get("scope_counts")
    st.session_state.kpi_scope_error = res.get("scope_error")
    st.session_state.kpi_releases_count = res.get("releases_count", 0)
    st.session_state.kpi_global_open_bugs = res.get("global_open_bugs", 0)
    st.session_state.kpi_global_critical_bugs = res.get("global_critical_bugs", 0)
    st.session_state.kpi_sprint_start = res.get("sprint_start")
    st.session_state.kpi_sprint_end = res.get("sprint_end")
    st.session_state.kpi_sprint_name = res.get("sprint_name")
    st.session_state.kpi_loading = False

def render_confluence_kpi_charts(df_hist, include_current=True, max_sprints=5):
    if df_hist is None or df_hist.empty:
        st.info("No historical KPI data found on Confluence.")
        return

    df_plot = df_hist.copy()

    # Determine sprint column label for X axis
    sprint_col = None
    for pattern in ["sprint name", "sprint", "target dates"]:
        for c in df_plot.columns:
            if pattern in c.lower():
                sprint_col = c
                break
        if sprint_col:
            break
    if not sprint_col:
        sprint_col = df_plot.columns[0]

    # Dynamically append currently calculated sprint metrics if not already present in the history
    current_metrics = st.session_state.get("current_sprint_metrics") if include_current else None
    if current_metrics:
        sprint_name_val = current_metrics["sprint_name"]
        sprint_exists = False
        for col in df_plot.columns:
            if "sprint" in col.lower():
                if sprint_name_val in df_plot[col].astype(str).values:
                    sprint_exists = True
                    break
        
        if not sprint_exists:
            new_row = {}
            for col in df_plot.columns:
                col_lower = col.lower().strip()
                if is_quality_kpi(col.strip()):
                    new_row[col] = current_metrics.get("quality", {}).get(col.strip(), "")
                elif col.strip() in ITEM_KPIS:
                    new_row[col] = current_metrics.get("items", {}).get(col.strip(), "")
                elif "sprint name" in col_lower:
                    new_row[col] = sprint_name_val
                elif "sprint" in col_lower:
                    new_row[col] = sprint_name_val
                elif "dates" in col_lower or "target dates" in col_lower:
                    new_row[col] = current_metrics["dates"]
                elif "committed sp" in col_lower or "committed" in col_lower:
                    new_row[col] = current_metrics["total_sp"]
                elif "delivered sp" in col_lower or "delivered" in col_lower or "achieved" in col_lower:
                    new_row[col] = current_metrics["achieved_sp"]
                elif "delivery" in col_lower or "pct" in col_lower or "cumplimiento" in col_lower:
                    new_row[col] = current_metrics["sprint_pct"]
                elif "releases" in col_lower:
                    new_row[col] = current_metrics["releases"]
                elif "critical bugs" in col_lower or "crit" in col_lower:
                    new_row[col] = current_metrics["crit_bugs"]
                elif "resolved bugs" in col_lower:
                    new_row[col] = current_metrics.get("resolved_bugs", "")
                elif "open bugs" in col_lower or "bugs" in col_lower:
                    new_row[col] = current_metrics["open_bugs"]
                elif "cycle time" in col_lower:
                    new_row[col] = current_metrics["cycle_time"]
                else:
                    new_row[col] = ""
            df_plot = pd.concat([df_plot, pd.DataFrame([new_row])], ignore_index=True)

        # History tables published before the item columns existed: still show the current sprint's item counts
        for name in ITEM_KPIS:
            if name not in df_plot.columns:
                df_plot[name] = ""
                mask = df_plot[sprint_col].astype(str) == str(sprint_name_val)
                df_plot.loc[mask, name] = current_metrics.get("items", {}).get(name, "")

    def find_column(df_target, patterns):
        cols = list(df_target.columns)
        # Exact match first
        for p in patterns:
            p_lower = p.lower()
            for c in cols:
                if p_lower == c.lower().strip():
                    return c
        # Substring match fallback
        for p in patterns:
            p_lower = p.lower()
            for c in cols:
                if p_lower in c.lower():
                    return c
        return None

    def extract_numeric_col(df_target, patterns):
        matched_col = find_column(df_target, patterns)
        if matched_col:
            s = df_target[matched_col].astype(str)
            s_clean = s.str.replace("%", "", regex=False).str.replace(",", ".", regex=False).str.strip()
            num = pd.to_numeric(s_clean, errors="coerce")
            return num
        return pd.Series(dtype=float, index=df_target.index)

    # Sort chronologically ascending
    df_plot = sort_df_chronologically(df_plot, sprint_col)

    df_plot["Sprint Display"] = df_plot[sprint_col].apply(lambda x: format_sprint_label(x, 12))

    # Keep at most the last N sprints for the chart
    if max_sprints:
        df_plot = df_plot.tail(max_sprints)

    df_plot["Committed SP"] = extract_numeric_col(df_plot, ["committed sp (at start)", "committed sp", "committed"])
    df_plot["Delivered SP"] = extract_numeric_col(df_plot, ["delivered sp (total)", "delivered sp", "delivered", "achieved"])
    df_plot["Delivery %"] = extract_numeric_col(df_plot, ["delivery %", "delivery", "pct", "entrega", "cumplimiento"])
    
    # Fallback calculation if Delivery % is NaN or missing in table
    if "Committed SP" in df_plot.columns and "Delivered SP" in df_plot.columns:
        calc_pct = (df_plot["Delivered SP"] / df_plot["Committed SP"] * 100).round(1)
        df_plot["Delivery %"] = df_plot["Delivery %"].fillna(calc_pct)

    df_plot["Avg Cycle Time (Days)"] = extract_numeric_col(df_plot, ["avg cycle time (days)", "avg cycle time", "cycle time"])
    df_plot["Open Bugs (Sev A+B)"] = extract_numeric_col(df_plot, ["open bugs (sev a+b)", "open bugs"])
    df_plot["Critical Bugs (Sev A)"] = extract_numeric_col(df_plot, ["critical bugs (sev a)", "critical bugs"])

    # Render charts in a 2x2 grid layout (2 rows with 2 columns)
    r1_col1, r1_col2 = st.columns(2)
    with r1_col1:
        st.markdown("**Committed vs Delivered Story Points**")
        st.markdown("<small>Compares the total Story Points committed at the beginning of the sprint against the total Story Points actually delivered by the end of the sprint.<br/><b>Calculation:</b> Committed SP strictly excludes scope creep (tickets added mid-sprint). Delivered SP includes all resolved tickets on or before the sprint's End Date.</small>", unsafe_allow_html=True)
        df_sp = df_plot[["Sprint Display", "Committed SP", "Delivered SP"]].dropna(subset=["Committed SP", "Delivered SP"], how="all")
        if not df_sp.empty:
            df_sp_melted = df_sp.melt(id_vars=["Sprint Display"], value_vars=["Committed SP", "Delivered SP"], var_name="Metric", value_name="Story Points")
            bars_sp = alt.Chart(df_sp_melted).mark_bar().encode(
                x=alt.X("Sprint Display:N", title=None, axis=alt.Axis(labelAngle=0), sort=None),
                xOffset="Metric:N",
                y=alt.Y("Story Points:Q", title="Story Points"),
                color=alt.Color("Metric:N", legend=alt.Legend(orient="top", title=None), scale=alt.Scale(range=["#42a5f5", "#66bb6a"])),
                tooltip=["Sprint Display", "Metric", "Story Points"]
            )
            text_sp = bars_sp.mark_text(
                align='center',
                baseline='bottom',
                dy=-5
            ).encode(
                text=alt.Text("Story Points:Q", format=".0f")
            )
            chart_sp = (bars_sp + text_sp).properties(height=280)
            st.altair_chart(chart_sp, use_container_width=True)
        else:
            st.info("No Story Points data found in table.")

    with r1_col2:
        st.markdown("**Delivery SP % Trend**")
        st.markdown("<small>Measures the team's ability to complete their committed workload, indicating predictability and sprint success rate over time, based on Story Points.<br/><b>Calculation:</b> (Delivered SP / Committed SP) * 100. Can exceed 100% if scope creep tickets are completed.</small>", unsafe_allow_html=True)
        df_pct = df_plot[["Sprint Display", "Delivery %"]].dropna(subset=["Delivery %"])
        if not df_pct.empty:
            bars_pct = alt.Chart(df_pct).mark_bar(color="#ab47bc").encode(
                x=alt.X("Sprint Display:N", title=None, axis=alt.Axis(labelAngle=0), sort=None),
                y=alt.Y("Delivery %:Q", title="Delivery %"),
                tooltip=["Sprint Display", "Delivery %"]
            )
            text_pct = bars_pct.mark_text(
                align='center',
                baseline='bottom',
                dy=-5,
                color='#ab47bc'
            ).encode(
                text=alt.Text("Delivery %:Q", format=".1f")
            )
            chart_pct = (bars_pct + text_pct).properties(height=280)
            st.altair_chart(chart_pct, use_container_width=True)
        else:
            st.info("No Delivery % data found in table.")

    st.markdown("<br/>", unsafe_allow_html=True)

    r2_col1, r2_col2 = st.columns(2)
    with r2_col1:
        st.markdown("**Average Cycle Time (Days)**")
        st.markdown("<small>Tracks the average working time it takes for a team member to complete an issue once they start actively working on it.<br/><b>Calculation:</b> The mathematical mean of business days (excluding weekends) from the last 'In Progress' transition until 'Resolved', clamped to the sprint start date.</small>", unsafe_allow_html=True)
        df_ct = df_plot[["Sprint Display", "Avg Cycle Time (Days)"]].dropna(subset=["Avg Cycle Time (Days)"])
        if not df_ct.empty:
            bars_ct = alt.Chart(df_ct).mark_bar(color="#ffa726").encode(
                x=alt.X("Sprint Display:N", title=None, axis=alt.Axis(labelAngle=0), sort=None),
                y=alt.Y("Avg Cycle Time (Days):Q", title="Days"),
                tooltip=["Sprint Display", "Avg Cycle Time (Days)"]
            )
            text_ct = bars_ct.mark_text(
                align='center',
                baseline='bottom',
                dy=-5,
                color='#ffa726'
            ).encode(
                text=alt.Text("Avg Cycle Time (Days):Q", format=".1f")
            )
            chart_ct = (bars_ct + text_ct).properties(height=280)
            st.altair_chart(chart_ct, use_container_width=True)
        else:
            st.info("No Cycle Time data found in table.")

    with r2_col2:
        st.markdown("**Open & Critical Bugs Trend**")
        st.markdown("<small>Monitors the overall health and stability of the project by tracking unresolved high-priority bugs at the end of each sprint.<br/><b>Calculation:</b> Uses JQL to count all project bugs (Sev A+B) created before the sprint ended that remained unresolved, or were resolved after the sprint started.</small>", unsafe_allow_html=True)
        df_bugs = df_plot[["Sprint Display", "Open Bugs (Sev A+B)", "Critical Bugs (Sev A)"]].dropna(subset=["Open Bugs (Sev A+B)", "Critical Bugs (Sev A)"], how="all")
        if not df_bugs.empty:
            df_bugs_melted = df_bugs.melt(id_vars=["Sprint Display"], value_vars=["Open Bugs (Sev A+B)", "Critical Bugs (Sev A)"], var_name="Bug Type", value_name="Count")
            bars_bugs = alt.Chart(df_bugs_melted).mark_bar().encode(
                x=alt.X("Sprint Display:N", title=None, axis=alt.Axis(labelAngle=0), sort=None),
                xOffset="Bug Type:N",
                y=alt.Y("Count:Q", title="Bugs"),
                color=alt.Color("Bug Type:N", legend=alt.Legend(orient="top", title=None), scale=alt.Scale(range=["#29b6f6", "#b71c1c"])),
                tooltip=["Sprint Display", "Bug Type", "Count"]
            )
            text_bugs = bars_bugs.mark_text(
                align='center',
                baseline='bottom',
                dy=-5
            ).encode(
                text=alt.Text("Count:Q", format=".0f")
            )
            chart_bugs = (bars_bugs + text_bugs).properties(height=280)
            st.altair_chart(chart_bugs, use_container_width=True)
        else:
            st.info("No Bugs data found in table.")

    for name in ITEM_KPIS:
        if name in df_plot.columns:  # exact match: "Committed" must not pick up "Committed SP (at Start)"
            df_plot[name] = extract_numeric_col(df_plot, [name])
    st.markdown("<br/>", unsafe_allow_html=True)
    r3_col1, _ = st.columns(2)
    with r3_col1:
        st.markdown("**Items Committed vs Added vs Delivered**")
        st.markdown("<small>Compares the number of tickets committed at the beginning of the sprint, the tickets added during the sprint (scope creep) and the tickets finally delivered.<br/><b>Calculation:</b> Counts from Jira's sprint report for the selected issue types (no sub-tasks). Committed = issues in the sprint when it started (incl. issues removed later). Added = issues added after the sprint started. Delivered = issues completed in this sprint (incl. added ones).</small>", unsafe_allow_html=True)
        chart_items = build_items_chart(df_plot)
        if chart_items is not None:
            st.altair_chart(chart_items.properties(height=280), use_container_width=True)
        else:
            st.info("No Items data found in table.")

    for name in set(QUALITY_KPIS) | set(selected_quality_kpis()):
        if find_column(df_plot, [name]):
            df_plot[name] = extract_numeric_col(df_plot, [name])
    chart_quality = build_code_quality_chart(df_plot, selected_quality_kpis())
    if chart_quality is not None:
        st.markdown("<br/>", unsafe_allow_html=True)
        st.caption("Quality and Security KPI Trends")
        st.altair_chart(chart_quality)

def render_dashboard():
    df = st.session_state.kpi_data
    if df is None or df.empty:
        st.info("No data found for this sprint.")
        return
        
    if "Include" not in df.columns:
        df["Include"] = True

    sort_order_df = df[["Key", "Cycle Time (Days)"]].sort_values(by="Cycle Time (Days)", ascending=False, na_position="last").reset_index(drop=True)
    editor_state = st.session_state.get("kpi_editor", {})
    if "edited_rows" in editor_state:
        for idx_str, edits in editor_state["edited_rows"].items():
            if "Include" in edits:
                row_idx = int(idx_str)
                if row_idx < len(sort_order_df):
                    edited_key = sort_order_df.loc[row_idx, "Key"]
                    df.loc[df["Key"] == edited_key, "Include"] = edits["Include"]
    
    st.session_state.kpi_data = df
    df_calc = df[df["Include"] == True]

    st.markdown("### 📈 Sprint KPIs Overview")
    
    s_start = st.session_state.get("kpi_sprint_start")
    s_end = st.session_state.get("kpi_sprint_end")
    if s_start and s_end:
        st.caption(f"Sprint Target Dates: {s_start.strftime('%Y-%m-%d %H:%M')} to {s_end.strftime('%Y-%m-%d %H:%M')}")
    else:
        st.caption("⚠️ Could not detect Sprint dates. Releases metric will be 0.")
        
    gh_added_keys = st.session_state.get("kpi_gh_added_keys", [])

    # Scope: in the sprint when it started, or added later (from Jira's sprint report; unknown without it)
    if st.session_state.get("kpi_scope_counts"):
        df["Scope"] = df["Key"].apply(lambda k: "Additional scope" if k in gh_added_keys else "Sprint scope")
    else:
        df["Scope"] = "Unknown"
    df_calc = df[df["Include"] == True]

    # "Committed SP (at Start)": issues with Sprint scope (all included issues if the scope is unknown)
    total_sp = df_calc[df_calc["Scope"] != "Additional scope"]["Story Points"].sum()

    # "Delivered SP (Total)": issues resolved in this sprint (Sprint Resolved), Sprint or Additional scope
    achieved_sp = df_calc[df_calc["Resolved"] == True]["Story Points"].sum()
    
    if gh_added_keys:
        st.caption("✨ Committed SP accurately excludes scope creep tickets added mid-sprint.")
    
    sprint_pct = (achieved_sp / total_sp * 100) if total_sp > 0 else 0

    # Item counts come straight from Jira's sprint report so they match its sprint report and burndown chart.
    scope_counts = st.session_state.get("kpi_scope_counts")
    items_metrics = {name: str(scope_counts[name]) if scope_counts else "" for name in ITEM_KPIS}
    
    releases_count = st.session_state.get("kpi_releases_count", 0)
    
    bugs = df_calc[df_calc["Is Bug"] == True]
    resolved_bugs = len(bugs[bugs["Resolved"] == True])
    open_bugs_df = bugs[bugs["Resolved"] == False]
    
    sev_a_open = len(open_bugs_df[open_bugs_df["Is Sev A"] == True])
    sev_b_open = len(open_bugs_df[open_bugs_df["Is Sev B"] == True])
    
    # Overwrite with global counts from session state
    open_critical_bugs = st.session_state.get("kpi_global_critical_bugs", sev_a_open)
    open_bugs = st.session_state.get("kpi_global_open_bugs", sev_a_open + sev_b_open)
    
    if len(df_calc) > 0 and "Cycle Time (Days)" in df_calc.columns:
        avg_cycle_time = df_calc["Cycle Time (Days)"].mean()
        avg_cycle_time = round(avg_cycle_time, 2) if pd.notnull(avg_cycle_time) else 0
    else:
        avg_cycle_time = 0
        
    # Store calculated metrics in session state so charts can include the current un-published sprint
    date_str = f"{s_start.strftime('%Y-%m-%d')} to {s_end.strftime('%Y-%m-%d')}" if (s_start and s_end) else "Unknown"
    quality_kpis = st.session_state.get("kpi_quality") or {}
    jira_on = source_enabled("jira")
    quality_names = selected_quality_kpis()
    quality_values = {name: format_kpi_value(name, quality_kpis.get(name)) if name in quality_names else ""
                      for name in set(QUALITY_KPIS) | set(quality_names)}
    current_metrics = {
        "sprint_name": st.session_state.get("kpi_sprint_name") or st.session_state.get("kpi_sprint_query"),
        "dates": date_str,
        "total_sp": total_sp,
        "achieved_sp": achieved_sp,
        "sprint_pct": f"{sprint_pct:.1f}%",
        "releases": releases_count,
        "open_bugs": open_bugs,
        "crit_bugs": open_critical_bugs,
        "resolved_bugs": resolved_bugs,
        "cycle_time": avg_cycle_time,
        "items": items_metrics,
        "quality": quality_values,
        "sonar": {"component_name": st.session_state.get("kpi_sonar_component_name"),
                  "dates": st.session_state.get("kpi_sonar_dates", {})} if source_enabled("sonar") else None,
        "vanguard": st.session_state.get("kpi_vanguard"),
        "sbom": st.session_state.get("kpi_sbom") if source_enabled("sbom") else None,
    }
    st.session_state.current_sprint_metrics = current_metrics if jira_on else without_jira_kpis(current_metrics)

    if jira_on:
        render_jira_kpis(df, total_sp, achieved_sp, sprint_pct, releases_count, resolved_bugs, avg_cycle_time,
                         open_bugs, open_critical_bugs, scope_counts, items_metrics)
    else:
        st.info("Jira KPIs are switched off in **KPI Sources**: they are not shown and are left empty when publishing.")

    render_quality_kpis(quality_names, quality_kpis)
    st.divider()
    render_confluence_publisher(date_str, total_sp, achieved_sp, sprint_pct, releases_count, open_bugs,
                                open_critical_bugs, resolved_bugs, avg_cycle_time, items_metrics, quality_values,
                                jira_on, quality_names)


def render_jira_kpis(df, total_sp, achieved_sp, sprint_pct, releases_count, resolved_bugs, avg_cycle_time,
                     open_bugs, open_critical_bugs, scope_counts, items_metrics):
    """Story points, bugs, cycle time, item counts and the issue details table."""
    col1, col2, col3, col4 = st.columns(4)
    with col1:
        st.metric("Committed SP (at Start)", f"{total_sp:g}", help="Sums the Story Points of the tickets with Scope = 'Sprint scope' (in the sprint when it started). Tickets added after the sprint started (Additional scope) are excluded.")
        st.metric("Delivered SP (Total)", f"{achieved_sp:g}", help="Sums the Story Points of the tickets resolved in this sprint (Sprint Resolved = this sprint), both Sprint scope and Additional scope. Tickets resolved in a later sprint are excluded.")
    with col2:
        st.metric("Delivery %", f"{sprint_pct:.1f}%", help="Calculated as (Delivered SP / Committed SP) * 100. It can exceed 100% if the team completes Additional scope tickets.")
        st.metric("Sprint Releases", str(releases_count))
    with col3:
        st.metric("Resolved Bugs", str(resolved_bugs))
        st.metric("Average Cycle Time", f"{avg_cycle_time:.1f} days" if pd.notna(avg_cycle_time) else "N/A", help="The mathematical mean of business days elapsed from the first time a ticket transitions to 'In Progress' until it reaches a 'Resolved' status.")
    with col4:
        st.metric("Project Open Bugs (Sev A + B)", str(open_bugs), help="Counts all tickets of type 'Bug' with labels Sev-A or Sev-B that were created before the sprint ended, and were either still unresolved or resolved after the sprint started.")
        st.metric("Project Critical Open Bugs (Sev A)", str(open_critical_bugs), help="Same calculation as Open Bugs, but strictly filtered for the Sev-A label.")

    st.caption("Sprint Scope (Items), from Jira's sprint report for the selected issue types (sub-tasks are never included)"
               + ("" if scope_counts else " · ⚠️ Click 🚀 Calculate KPIs to load these counts." if "kpi_scope_error" not in st.session_state
                  else f" · ⚠️ Jira's sprint report could not be read ({st.session_state.kpi_scope_error})."))
    ic1, ic2, ic3, ic4 = st.columns(4)
    ic1.metric(ITEMS_COMMITTED_KPI, items_metrics[ITEMS_COMMITTED_KPI] or "N/A", help="Issues in the sprint when it started, including those removed from the sprint later. Matches the starting issue count of Jira's burndown chart.")
    ic2.metric(ITEMS_ADDED_KPI, items_metrics[ITEMS_ADDED_KPI] or "N/A", help="Issues Jira's sprint report lists as added after the sprint started (scope creep), including those removed again.")
    ic3.metric(ITEMS_DELIVERED_KPI, items_metrics[ITEMS_DELIVERED_KPI] or "N/A", help="Issues Jira's sprint report lists as completed in this sprint, including those added during the sprint.")
    if scope_counts:
        total_items = scope_counts[ITEMS_COMMITTED_KPI] + scope_counts[ITEMS_ADDED_KPI]
        ic4.metric("Items Delivery %", f"{(scope_counts[ITEMS_DELIVERED_KPI] / total_items * 100) if total_items else 0:.1f}%", help="Delivered / (Committed + Added) * 100.")

    st.divider()
    
    st.markdown("#### 📋 Issue Details (Cycle Times)")
    
    server_clean = st.session_state.get("jira_server", "").rstrip("/")
    if "Jira URL" not in df.columns:
        df["Jira URL"] = df["Key"].apply(lambda k: f"{server_clean}/browse/{k}" if server_clean else k)
    for col in ("Labels", "Summary", "Sprint Resolved"):
        if col not in df.columns:
            df[col] = ""

    disp_df = df[["Include", "Jira URL", "Summary", "Scope", "Type", "Status", "Labels", "Story Points", "Resolved", "Sprint Resolved", "Last In Progress", "Resolved At", "Cycle Time (Days)"]].copy()
    disp_df["Last In Progress"] = disp_df["Last In Progress"].apply(lambda x: x.strftime('%Y-%m-%d %H:%M') if pd.notnull(x) else "-")
    disp_df["Resolved At"] = disp_df["Resolved At"].apply(lambda x: x.strftime('%Y-%m-%d %H:%M') if pd.notnull(x) else "-")
    disp_df = disp_df.rename(columns={
        "Jira URL": "Key",
        "Last In Progress": "Start Date",
        "Resolved At": "Resolved Date"
    })
    
    disp_df = disp_df.sort_values(by="Cycle Time (Days)", ascending=False, na_position="last").reset_index(drop=True)

    st.data_editor(
        disp_df,
        key="kpi_editor",
        use_container_width=True,
        disabled=["Key", "Summary", "Scope", "Sprint Resolved", "Type", "Status", "Labels", "Story Points", "Resolved", "Start Date", "Resolved Date", "Cycle Time (Days)"],
        column_config={
            "Include": st.column_config.CheckboxColumn("Include", default=True),
            "Key": st.column_config.LinkColumn(
                "Key",
                display_text=r".*/browse/(.*)"
            )
        }
    )


def render_quality_kpis(quality_names, quality_kpis):
    """Quality and security KPIs of the enabled sources."""
    if quality_names:
        st.divider()
        sources = []
        if source_enabled("vanguard"):
            captured_at = st.session_state.get("kpi_vanguard_fetched_at")
            if captured_at:
                sources.append(f"open findings of environment {' + '.join(scope_accounts())}, excluding previews, "
                               f"captured {captured_at:%Y-%m-%d %H:%M UTC}")
            else:
                sources.append("current findings not available; calculate KPIs to retry")
        if sources:
            st.caption("Vanguard findings: " + " · ".join(sources))
        if source_enabled("sonar"):
            name = st.session_state.get("kpi_sonar_component_name")
            component_key = os.getenv("SONAR_COMPONENT", "")
            component = f"{name} ({component_key})" if name else f"component key: {component_key} (name unavailable)"
            st.caption(f"SonarQube service: {component}. Latest available analysis on or before the sprint end date.")
        if source_enabled("sbom"):
            st.caption("SBOM Inventory: unique CVE and package version per environment; current snapshot, not historical sprint data.")
        for start in range(0, len(quality_names), 4):
            for col, name in zip(st.columns(4), quality_names[start:start + 4]):
                col.metric(name, format_kpi_value(name, quality_kpis.get(name)) or "N/A")
                breakdown = (st.session_state.get("kpi_quality_breakdowns") or {}).get(name)
                if breakdown:
                    col.caption(breakdown)


def render_confluence_publisher(date_str, total_sp, achieved_sp, sprint_pct, releases_count, open_bugs,
                                open_critical_bugs, resolved_bugs, avg_cycle_time, items_metrics, quality_values,
                                jira_on, quality_names):
    """Append the current sprint's KPIs (enabled sources only) to the Confluence KPI page, and show its history."""
    st.markdown("### 🔌 Confluence Publisher")
    st.markdown("Append this sprint's KPIs to a Confluence page. If the page doesn't exist, it will be created.")
    st.caption("Only PROD environment KPIs from SBOM and Vanguard are published; Jira and SonarQube are unchanged.")
    
    # Load defaults from env
    default_conf_server = os.getenv("CONFLUENCE_SERVER", "")
    default_conf_token = os.getenv("CONFLUENCE_API_TOKEN", "")
    default_conf_space = os.getenv("CONFLUENCE_SPACE", "DS")
    default_conf_page = os.getenv("CONFLUENCE_KPI_PAGE", "70_Project KPIs")
    
    conf_server = st.session_state.get("conf_server", default_conf_server)
    conf_token = st.session_state.get("conf_token", default_conf_token)
    
    if not conf_server or not conf_token:
        st.warning("⚠️ **Confluence Connection**: Not configured. Please set CONFLUENCE_SERVER and CONFLUENCE_API_TOKEN in your `.env` file or on the Configuration page.")
    else:
        col_s, col_p = st.columns(2)
        with col_s:
            space_key = st.text_input("Space Key", value=default_conf_space, key="kpi_conf_space")
        with col_p:
            page_title = st.text_input("Page Title", value=default_conf_page, key="kpi_conf_page")
            
        col_btn1, col_btn2 = st.columns([2, 1])
        with col_btn1:
            append_clicked = st.button("🚀 Append KPIs to Confluence", use_container_width=True)
        with col_btn2:
            fetch_clicked = st.button("🔄 Fetch Confluence History", use_container_width=True)

        auth_type = st.session_state.get("jira_auth_method", "Personal Access Token (Bearer PAT)")
        email = st.session_state.get("jira_email", "")

        if append_clicked:
            with st.spinner("Publishing to Confluence..."):
                try:
                    metrics = {
                        "dates": date_str,
                        "total_sp": f"{total_sp:g}",
                        "achieved_sp": f"{achieved_sp:g}",
                        "sprint_pct": f"{sprint_pct:.1f}%",
                        "releases": str(releases_count),
                        "open_bugs": str(open_bugs),
                        "crit_bugs": str(open_critical_bugs),
                        "resolved_bugs": str(resolved_bugs),
                        "cycle_time": f"{avg_cycle_time:.1f}" if pd.notna(avg_cycle_time) else "N/A",
                        "items": items_metrics,
                        "quality": quality_values,
                    }
                    if not jira_on:
                        metrics = without_jira_kpis(metrics)
                    sprint_query_val = st.session_state.get("kpi_sprint_query", "Current Sprint")
                    sprint_name_val = st.session_state.get("kpi_sprint_name", sprint_query_val)

                    page_url = publish_kpis_to_confluence(
                        server_url=conf_server,
                        auth_type=auth_type,
                        token=conf_token,
                        email=email,
                        space_key=space_key,
                        page_title=page_title,
                        sprint_val=sprint_query_val,
                        sprint_name=sprint_name_val,
                        metrics=metrics,
                        quality_kpis=quality_names,
                    )
                    st.success("🎉 **KPIs successfully appended to Confluence!**")
                    st.markdown(f"[👉 Click here to view Confluence Page]({page_url})")

                    # Automatically fetch updated history for charts
                    df_hist = fetch_confluence_kpi_history(conf_server, auth_type, conf_token, email, space_key, page_title)
                    if df_hist is not None:
                        st.session_state["conf_kpi_history"] = df_hist
                except Exception as ex:
                    st.error(f"Failed to publish to Confluence: {str(ex)}")

        if fetch_clicked:
            with st.spinner("Fetching KPI history from Confluence..."):
                df_hist = fetch_confluence_kpi_history(conf_server, auth_type, conf_token, email, space_key, page_title)
                if df_hist is not None and not df_hist.empty:
                    st.session_state["conf_kpi_history"] = df_hist
                    st.success(f"Fetched {len(df_hist)} sprint entries from Confluence!")
                else:
                    st.error("Could not fetch KPI history table from Confluence page.")

        # Render evolution charts if history exists
        df_hist = st.session_state.get("conf_kpi_history")
        if df_hist is not None and not df_hist.empty:
            st.divider()
            st.markdown("#### 📊 Historical KPI Evolution (from Confluence Page)")
            render_confluence_kpi_charts(df_hist)

if "kpi_data" not in st.session_state:
    st.session_state.kpi_data = None
if "kpi_loading" not in st.session_state:
    st.session_state.kpi_loading = False

st.header("📊 Sprint KPIs")
st.markdown("Extract and calculate key performance indicators for a specific Jira Sprint.")

# Ensure we have credentials
if not st.session_state.get("jira_server") or not st.session_state.get("jira_token"):
    st.warning("⚠️ Please configure your Jira credentials on the Configuration page first.")
    st.stop()

st.markdown("**KPI Sources**",
            help="Choose which KPIs are calculated, shown and published. Jira is always used to find the sprint and its "
                 "dates; switching it off only hides its KPIs. Sources that are not configured stay off.")
for col, (src_key, src_label, is_configured) in zip(st.columns(len(KPI_SOURCES)), KPI_SOURCES):
    configured = is_configured()
    col.toggle(src_label, value=configured, key=f"kpi_src_{src_key}", disabled=not configured,
               on_change=invalidate_current_kpis,
               help=None if configured else f"{src_label} is not configured. Set it up on the Configuration page.")
if not source_enabled("jira") and not selected_quality_kpis():
    st.warning("All KPI sources are off: switch on at least one.")

col_s, col_b = st.columns([3, 1])
with col_s:
    default_sprint_num = os.getenv("OVERVIEW_SPRINT_NUM", "")
    sprint_val = st.text_input("Enter Sprint Name or ID:", value=default_sprint_num, placeholder="e.g. ReCall2 -DIGI:HUB Sprint 14X", key="kpi_sprint_query")

st.markdown("**Filter Ingested Issue Types**", help="Select which issue types should be loaded into the workspace.")
col_cb1, col_cb2, col_cb3, col_cb4, col_cb5, col_cb6, col_cb7 = st.columns(7)
with col_cb1:
    inc_all = st.checkbox("All / Everything", value=False, key="kpi_inc_all")
with col_cb2:
    inc_story = st.checkbox("User Story", value=True, key="kpi_inc_story", disabled=inc_all)
with col_cb3:
    inc_task = st.checkbox("Task", value=True, key="kpi_inc_task", disabled=inc_all)
with col_cb4:
    inc_improvement = st.checkbox("Improvement", value=True, key="kpi_inc_improvement", disabled=inc_all)
with col_cb5:
    inc_bug = st.checkbox("Bug", value=True, key="kpi_inc_bug", disabled=inc_all)
with col_cb6:
    inc_tech = st.checkbox("Technical Task", value=False, key="kpi_inc_tech", disabled=inc_all)
with col_cb7:
    inc_subtask = st.checkbox("Sub-task", value=False, key="kpi_inc_subtask", disabled=inc_all)

st.markdown("<br/>", unsafe_allow_html=True)
if st.button("🚀 Calculate KPIs", use_container_width=True):
    selected_types = []
    if not inc_all:
        if inc_story: selected_types += ["User Story", "Story"]  # Jira names this type "Story" on some instances
        if inc_task: selected_types.append("Task")
        if inc_improvement: selected_types.append("Improvement")
        if inc_bug: selected_types.append("Bug")
        if inc_tech: selected_types.append("Technical Task")
        if inc_subtask: selected_types.append("Sub-task")
    st.session_state.kpi_selected_types = selected_types
    fetch_sprint_kpi_dataset()

if st.session_state.kpi_loading:
    st.spinner("Fetching data from Jira...")
    
if st.session_state.get("kpi_error"):
    st.error(st.session_state.kpi_error)

if st.session_state.kpi_data is not None and st.session_state.get("kpi_calculated_sources") != enabled_sources():
    st.info("KPI sources changed. Calculate KPIs again before displaying or publishing results.")
elif st.session_state.kpi_data is not None:
    render_dashboard()


def parse_sprint_list(text):
    return [s.strip() for s in re.split(r"[,\n;]+", text or "") if s.strip()]


def run_batch_kpis(sprints, selected_types):
    server = st.session_state.get("jira_server", "")
    token = st.session_state.get("jira_token", "")
    auth_type = st.session_state.get("jira_auth_method", "")
    email = st.session_state.get("jira_email", "")
    rows, errors = [], []
    progress = st.progress(0.0, text="Calculating sprints...")
    for i, sprint in enumerate(sprints):
        progress.progress(i / len(sprints), text=f"Calculating {sprint} ({i + 1}/{len(sprints)})...")
        res = fetch_sprint_kpi_data(server, token, auth_type, email, sprint, selected_types)
        if res.get("error"):
            errors.append(f"{sprint}: {res['error'][:300]}")
            continue
        if res.get("df") is None or res["df"].empty:
            errors.append(f"{sprint}: no issues found.")
            continue
        metrics = compute_sprint_metrics(res)
        if not source_enabled("jira"):
            metrics = without_jira_kpis(metrics)
        if source_enabled("sonar"):
            try:
                metrics["quality"].update({name: format_kpi_value(name, value)
                                           for name, value in historical_sonar_kpis(res.get("sprint_end")).items()})
            except (ValueError, KeyError, TypeError, requests.RequestException) as e:
                errors.append(f"{sprint}: SonarQube: {e}")
        # Current SBOM and Vanguard snapshots are not historical sprint values.
        rows.append({"sprint_val": sprint, "sprint_name": res.get("sprint_name") or sprint, "metrics": metrics})
    progress.empty()
    st.session_state.batch_kpi_rows = rows
    st.session_state.batch_kpi_errors = errors
    st.session_state.batch_kpi_sources = enabled_sources()


def build_batch_preview_df(rows, df_hist=None):
    df_batch = pd.DataFrame([metrics_to_table_row(r["sprint_name"], r["metrics"]) for r in rows])
    if df_hist is None or df_hist.empty or df_batch.empty:
        return df_batch
    # Use the history's sprint column name, and let the new values replace any existing row for the same sprint
    hist_sprint_col = next((c for c in df_hist.columns if "sprint name" in c.lower()), None) \
        or next((c for c in df_hist.columns if "sprint" in c.lower()), df_hist.columns[0])
    df_batch = df_batch.rename(columns={"Sprint": hist_sprint_col})
    batch_names = set(df_batch[hist_sprint_col].astype(str)) | {str(r["sprint_val"]) for r in rows}
    df_old = df_hist[~df_hist[hist_sprint_col].astype(str).str.strip().isin(batch_names)]
    return pd.concat([df_old, df_batch], ignore_index=True)


st.divider()
st.markdown("### 🗂️ Batch KPIs (multiple sprints)")
st.markdown("Calculate the KPIs of several sprints at once, review the table and charts, and only then decide whether to publish them to Confluence. "
            "Uses the issue type filters and KPI sources above. All issues are included (no manual exclusions).")

batch_text = st.text_area("Sprints (names or IDs, separated by commas or new lines)", key="batch_kpi_sprints",
                          placeholder="e.g.\n140\n141\nSprint 15")
if st.button("🧮 Calculate Batch KPIs", use_container_width=True, key="batch_kpi_calc"):
    sprints = parse_sprint_list(batch_text)
    if not sprints:
        st.warning("Please enter at least one sprint.")
    else:
        batch_types = []
        if not inc_all:
            for enabled, names in [(inc_story, ["User Story", "Story"]), (inc_task, ["Task"]), (inc_improvement, ["Improvement"]),
                                   (inc_bug, ["Bug"]), (inc_tech, ["Technical Task"]), (inc_subtask, ["Sub-task"])]:
                if enabled:
                    batch_types += names
        run_batch_kpis(sprints, batch_types)

for err in st.session_state.get("batch_kpi_errors", []):
    st.warning(err)

batch_rows = st.session_state.get("batch_kpi_rows") or []
if batch_rows and st.session_state.get("batch_kpi_sources") != enabled_sources():
    st.info("KPI sources changed. Calculate Batch KPIs again before displaying or publishing results.")
    batch_rows = []
if batch_rows:
    st.markdown("#### 📋 Calculated KPIs (preview, not published yet)")
    df_batch_table = pd.DataFrame([metrics_to_table_row(r["sprint_name"], r["metrics"]) for r in batch_rows])
    df_batch_table = sort_df_chronologically(df_batch_table, "Sprint")
    st.dataframe(df_batch_table, use_container_width=True, hide_index=True)

    default_conf_server = os.getenv("CONFLUENCE_SERVER", "")
    default_conf_token = os.getenv("CONFLUENCE_API_TOKEN", "")
    conf_server = st.session_state.get("conf_server", default_conf_server)
    conf_token = st.session_state.get("conf_token", default_conf_token)
    auth_type = st.session_state.get("jira_auth_method", "Personal Access Token (Bearer PAT)")
    email = st.session_state.get("jira_email", "")

    col_bs, col_bp = st.columns(2)
    with col_bs:
        batch_space = st.text_input("Space Key", value=os.getenv("CONFLUENCE_SPACE", "DS"), key="batch_conf_space")
    with col_bp:
        batch_page = st.text_input("Page Title", value=os.getenv("CONFLUENCE_KPI_PAGE", "70_Project KPIs"), key="batch_conf_page")

    can_use_confluence = bool(conf_server and conf_token)
    combine = st.checkbox("Combine with existing Confluence history in the charts", value=False, key="batch_combine_hist",
                          disabled=not can_use_confluence)
    df_hist_batch = None
    if combine and can_use_confluence:
        cache_key = (batch_space, batch_page)
        if st.session_state.get("batch_hist_key") != cache_key:
            with st.spinner("Fetching KPI history from Confluence..."):
                st.session_state.batch_hist = fetch_confluence_kpi_history(conf_server, auth_type, conf_token, email, batch_space, batch_page)
                st.session_state.batch_hist_key = cache_key
        df_hist_batch = st.session_state.get("batch_hist")
        if df_hist_batch is None:
            st.caption("⚠️ Could not read history from Confluence; showing only the calculated sprints.")

    df_preview = build_batch_preview_df(batch_rows, df_hist_batch)
    max_sprints = st.slider("Sprints shown in charts", min_value=1, max_value=max(len(df_preview), 1),
                            value=min(len(df_preview), max(5, len(batch_rows))), key="batch_max_sprints") if len(df_preview) > 1 else 1
    st.markdown("#### 📊 Chart Preview")
    render_confluence_kpi_charts(df_preview, include_current=False, max_sprints=max_sprints)

    st.markdown("#### 🚀 Publish")
    st.caption("Only PROD environment KPIs from SBOM and Vanguard are published; existing history is retained.")
    if not can_use_confluence:
        st.warning("⚠️ **Confluence Connection**: Not configured. Please set CONFLUENCE_SERVER and CONFLUENCE_API_TOKEN.")
    else:
        names = [r["sprint_name"] for r in batch_rows]
        to_publish = st.multiselect("Sprints to publish", options=names, default=names, key="batch_to_publish")
        st.caption("Sprints already present in the Confluence table will be replaced with the new values (moved to the end of the table).")
        if st.button("🚀 Publish selected sprints to Confluence", use_container_width=True, key="batch_publish", disabled=not to_publish):
            selected = [r for r in batch_rows if r["sprint_name"] in to_publish]
            selected.sort(key=lambda r: df_batch_table["Sprint"].tolist().index(r["sprint_name"]))
            page_url = None
            with st.spinner("Publishing to Confluence..."):
                try:
                    for i, r in enumerate(selected):
                        page_url = publish_kpis_to_confluence(
                            server_url=conf_server, auth_type=auth_type, token=conf_token, email=email,
                            space_key=batch_space, page_title=batch_page,
                            sprint_val=r["sprint_val"], sprint_name=r["sprint_name"], metrics=r["metrics"],
                            replace_existing=True,
                            preserve_existing_quality=True,
                            upload_charts=(i == len(selected) - 1),  # charts only once, after the last row
                            quality_kpis=selected_quality_kpis(),
                        )
                    st.success(f"🎉 **{len(selected)} sprint(s) published to Confluence!**")
                    st.markdown(f"[👉 Click here to view Confluence Page]({page_url})")
                    st.session_state.pop("batch_hist_key", None)
                except Exception as ex:
                    st.error(f"Failed to publish to Confluence: {ex}")
