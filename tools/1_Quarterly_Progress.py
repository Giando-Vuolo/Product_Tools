import base64
import os
import re

import pandas as pd
import streamlit as st

from utils.df_helpers import blank_if_missing
from utils.jira_helpers import build_quarterly_epic_progress_table
from utils.quarterly_load import render_load_source, render_title_fields, jira_auth_args, show_jira_error, show_flash
from utils.quarterly_planner_helpers import (
    prepare_quarterly_progress_for_presentation, build_quarterly_progress_slide_pdf, build_quarterly_progress_pptx,
    normalize_progress_csv, PROGRESS_CSV_TEMPLATE,
    quarterly_team_labels, get_quarterly_team_label,
)
from utils.slide_templates import render_slide_template_selector
from utils.quarterly_theme import apply_quarterly_page_setup
from utils.stepper import render_stepper

apply_quarterly_page_setup()

if 'quarterly_progress_df' not in st.session_state:
    st.session_state.quarterly_progress_df = None
if 'quarterly_progress_config' not in st.session_state:
    st.session_state.quarterly_progress_config = {}

LAYOUT_ALL = "📋 All Epics in one table"
LAYOUT_BY_INITIATIVE = "🧭 Grouped by initiative (Parent Link)"

def team_labels():
    """The team labels chosen for this report (TEAM_LABELS from the environment until changed)."""
    config = st.session_state.quarterly_progress_config
    if "team_labels" not in config:
        config["team_labels"] = quarterly_team_labels()
    return config["team_labels"]


def labels_in(df):
    """Every label present in the loaded Epics, without duplicates (case-insensitive)."""
    if not isinstance(df, pd.DataFrame) or "Labels" not in df.columns:
        return []
    found = {}
    for labels in blank_if_missing(df["Labels"]):
        for label in re.split(r"[\s,]+", str(labels)):
            if label.strip():
                found.setdefault(label.strip().lower(), label.strip())
    return list(found.values())


def reset_progress_editor():
    st.session_state.quarterly_progress_editor_version = st.session_state.get(
        "quarterly_progress_editor_version", 0
    ) + 1


def sync_progress_editor(source_df, editor_key):
    """Commit editor changes before another widget (including the stepper) runs."""
    updated = source_df.copy()
    edits = st.session_state[editor_key]
    for position, changes in edits.get("edited_rows", {}).items():
        index = updated.index[int(position)]
        for column, value in changes.items():
            if column in updated.columns and column != "Team":
                updated.at[index, column] = value
    # Keep the editing order stable; report generation applies presentation sorting.
    updated["Team"] = updated["Labels"].apply(
        lambda labels: get_quarterly_team_label(labels, team_labels())
    )
    st.session_state.quarterly_progress_df = updated


def delete_selected_progress_rows():
    df = st.session_state.quarterly_progress_df
    st.session_state.quarterly_progress_df = df.loc[~df["Select"]].reset_index(drop=True)
    reset_progress_editor()
    st.session_state.progress_feedback = {"type": "success", "text": "Selected Epics deleted from the report."}


SLIDE_DEFAULTS = {
    "title": "Committed Epics Q3 - Status",
    "subtitle": "Detail overview of Epics Progress for Q3",
}

st.title("📈 Quarterly Progress")

# ---------------------------------------------------------
# Step Navigation (stepper)
# ---------------------------------------------------------
STEPS = ["📥 Load", "✍️ Updates", "📤 Report"]
render_stepper(STEPS, "active_tab_qprog", key="qprog_stepper")

# ---------------------------------------------------------
# STEP 1: Load (CSV file or Jira project and labels)
# ---------------------------------------------------------
if st.session_state.active_tab_qprog == STEPS[0]:
    st.subheader("📥 Load committed Epics")
    st.write("Load the committed Epics of the quarter with their completion. You add the presentation updates in the next step.")
    show_flash("progress_load_feedback")

    loaded = st.session_state.get("quarterly_progress_df")
    request = render_load_source(
        "qprog",
        csv_help="One row per Epic. Needs Key and Summary; Parent Link, Completion, Status, Labels, the issue counts and Presentation update are optional.",
        template_bytes=PROGRESS_CSV_TEMPLATE.encode("utf-8"),
        template_name="quarterly_progress_template.csv",
        loaded_summary=(
            f"📊 **Currently loaded:** {len(loaded)} Epics from {st.session_state.quarterly_progress_config.get('source', 'Jira')}."
            if isinstance(loaded, pd.DataFrame) and not loaded.empty else None
        ),
    )

    progress_df = None
    if request and request["source"] == "csv":
        try:
            progress_df = normalize_progress_csv(pd.read_csv(request["file"]))
        except Exception as e:
            st.error(f"❌ The CSV file could not be read: {e}")
        else:
            if progress_df.empty:
                st.warning("The CSV file has no Epics.")
                progress_df = None
        source_label = "a CSV file"
    elif request and request["source"] == "jira":
        server, token, auth_type, email = jira_auth_args()
        st.session_state.pop("jira_query_error", None)
        with st.spinner("Downloading committed Epics and calculating progress..."):
            result = build_quarterly_epic_progress_table(
                server, token, request["committed_label"], request["quarter_label"],
                "Quarterly Epic Progress", "Quarterly Progress", auth_type, email,
                project_key=request["project"], include_parent_link=True,
            )
        if result is None:
            show_jira_error("committed Epics")
        elif result["df"].empty:
            st.warning("No committed Epics were found for those labels.")
        else:
            progress_df = result["df"].drop(columns=["Select"], errors="ignore")
        source_label = f"Jira ({request['project'] or 'all projects'})"

    if progress_df is not None:
        # Keep updates already written for the same Epics; a non-empty update in the CSV wins.
        previous = st.session_state.get("quarterly_progress_df")
        previous_updates = {}
        if isinstance(previous, pd.DataFrame) and not previous.empty and "Presentation update" in previous.columns:
            previous_updates = blank_if_missing(previous.set_index("Key")["Presentation update"]).to_dict()
        incoming = blank_if_missing(progress_df["Presentation update"]) if "Presentation update" in progress_df.columns else ""
        progress_df["Presentation update"] = incoming
        progress_df["Presentation update"] = progress_df["Presentation update"].where(
            progress_df["Presentation update"].astype(str).str.strip() != "",
            blank_if_missing(progress_df["Key"].map(previous_updates)),
        )
        st.session_state.quarterly_progress_df = prepare_quarterly_progress_for_presentation(progress_df, team_labels())
        reset_progress_editor()
        config = {**SLIDE_DEFAULTS, **st.session_state.quarterly_progress_config}
        config["source"] = source_label
        if request["source"] == "jira":
            config["quarter_label"] = request["quarter_label"]
        st.session_state.quarterly_progress_config = config
        st.session_state.progress_feedback = {"type": "success", "text": f"✅ Loaded {len(progress_df)} committed Epics from {source_label}. Add the presentation updates below."}
        st.session_state.active_tab_qprog = STEPS[1]
        st.rerun()


# ---------------------------------------------------------
# STEP 2: Presentation updates and roadmap selections
# ---------------------------------------------------------
elif st.session_state.active_tab_qprog == STEPS[1]:
    st.subheader("✍️ Presentation updates")
    show_flash("progress_feedback")

    progress_df = st.session_state.get("quarterly_progress_df")
    if isinstance(progress_df, pd.DataFrame) and not progress_df.empty:
        with st.expander("🏷️ Team labels", expanded=False):
            st.caption(
                "Choose the Jira labels that name a team, in priority order. The Team column shows the first of them "
                "found on each Epic (\"-\" when none), and Epics are grouped by team in this order in the report."
            )
            current_labels = team_labels()
            known = {label.lower() for label in current_labels}
            options = current_labels + sorted(
                (label for label in labels_in(progress_df) if label.lower() not in known), key=str.lower
            )
            chosen_labels = st.multiselect(
                "Team labels", options=options, default=current_labels, key="qprog_team_labels",
                accept_new_options=True, placeholder="Choose or type team labels in priority order...",
            )
            if chosen_labels != current_labels:
                st.session_state.quarterly_progress_config["team_labels"] = chosen_labels
                st.session_state.quarterly_progress_df = prepare_quarterly_progress_for_presentation(progress_df, chosen_labels)
                reset_progress_editor()
                st.rerun()
            if not chosen_labels:
                st.info("No team labels selected: the Team column will show \"-\" for every Epic.")
        st.caption("Edits are saved automatically and used in the report. Select Epics and click Delete to remove them from the report. These changes do not update Jira. Team is derived from Labels. The delivery roadmap is built in Quarterly Review → Planning.")
        progress_columns = [
            "Select", "Parent Link", "Key", "Summary", "Completion", "To Do", "In progress", "Closed / Resolved",
            "Status", "Labels", "Team", "Presentation update",
        ]
        if "Select" not in progress_df.columns:
            progress_df = progress_df.copy()
            progress_df["Select"] = False
            st.session_state.quarterly_progress_df = progress_df
        progress_view = progress_df.copy()
        progress_columns = [column for column in progress_columns if column in progress_view.columns]
        # Row number for on-screen reference only: it is not stored in
        # session state and does not reach the slides or exports.
        progress_view = progress_view[progress_columns].copy()
        progress_view.insert(0, "#", range(1, len(progress_view) + 1))
        editor_key = f"quarterly_progress_editor_{st.session_state.get('quarterly_progress_editor_version', 0)}"
        st.data_editor(
            progress_view,
            use_container_width=True,
            hide_index=True,
            disabled=["#", "Team"],
            column_config={
                "#": st.column_config.NumberColumn("#", width="small", format="%d"),
                "Select": st.column_config.CheckboxColumn("Select", default=False, width="small"),
                "Parent Link": st.column_config.TextColumn("Parent Link", width="medium"),
                "Key": st.column_config.TextColumn("Key", width="small"),
                "Summary": st.column_config.TextColumn("Epic", width="large"),
                "Completion": st.column_config.TextColumn("Completion", width="small"),
                "To Do": st.column_config.NumberColumn("To Do", width="small", min_value=0, step=1),
                "In progress": st.column_config.NumberColumn("In progress", width="small", min_value=0, step=1),
                "Closed / Resolved": st.column_config.NumberColumn("Closed / Resolved", width="small", min_value=0, step=1),
                "Status": st.column_config.TextColumn("Status", width="small"),
                "Labels": st.column_config.TextColumn("Labels", width="medium"),
                "Team": st.column_config.TextColumn("Team", width="medium"),
                "Presentation update": st.column_config.TextColumn("Update / context", width="large"),
            },
            key=editor_key,
            on_change=sync_progress_editor,
            args=(progress_df.copy(), editor_key),
        )
        st.button(
            "Delete", key="qprog_delete_selected", use_container_width=True,
            disabled=not progress_df["Select"].any(), on_click=delete_selected_progress_rows,
        )
    else:
        st.info("Load the committed Epics in step 1 to add the updates that will appear in the report.")

# ---------------------------------------------------------
# STEP 3: Report (PDF / PowerPoint)
# ---------------------------------------------------------
elif st.session_state.active_tab_qprog == STEPS[2]:
    progress_df = st.session_state.get("quarterly_progress_df")
    if isinstance(progress_df, pd.DataFrame) and not progress_df.empty:
        st.subheader("📤 Progress report")
        st.write("A presentation-ready report of the committed Epics with their completion and your update/context column.")
        config = {**SLIDE_DEFAULTS, **st.session_state.quarterly_progress_config}
        render_title_fields("🏷️ Report title and subtitle", "Report title", "Report subtitle", config, "qprog")
        render_slide_template_selector(config, "qprog_slide_template_selector")
        st.session_state.quarterly_progress_config = config
        layouts = [LAYOUT_ALL, LAYOUT_BY_INITIATIVE]
        config["layout"] = st.radio(
            "Report layout", layouts, horizontal=True, key="qprog_layout",
            index=layouts.index(config.get("layout", LAYOUT_ALL)) if config.get("layout") in layouts else 0,
            help="Grouped by initiative: the subtitle is \"Progress grouped by initiative\" (instead of the report "
                 "subtitle above) and each Parent Link gets its own table under the heading \"Initiative: <Parent Link>\". "
                 "Several initiatives share a slide when they fit.",
        )
        st.session_state.quarterly_progress_config = config
        by_initiative = config["layout"] == LAYOUT_BY_INITIATIVE
        progress_title = config["title"].strip() or "Quarterly Epic Progress"
        progress_subtitle = config["subtitle"].strip()
        report_df = prepare_quarterly_progress_for_presentation(
            progress_df.drop(columns=["Select"], errors="ignore"), team_labels()
        )
        primary = st.session_state.get("primary_color", "#0B2756")
        jira_server = st.session_state.get("jira_server", os.getenv("JIRA_SERVER", ""))
        if not jira_server.strip():
            st.info("Configure the Jira server URL to enable Epic and Initiative links in the report.")
        try:
            progress_pdf = build_quarterly_progress_slide_pdf(
                report_df, progress_title, primary, progress_subtitle,
                by_initiative=by_initiative, template_path=config["template_path"],
                jira_server=jira_server, team_labels=team_labels(),
            )
            progress_pptx = build_quarterly_progress_pptx(
                report_df, None, progress_title, progress_subtitle, "", "", primary,
                by_initiative=by_initiative, template_path=config["template_path"],
                jira_server=jira_server, team_labels=team_labels(),
            )
        except Exception as error:
            st.error(f"The report could not be generated with the selected slide template: {error}")
            st.stop()
        col_pdf, col_pptx = st.columns(2)
        with col_pdf:
            st.download_button(
                label="⬇️ Download Progress Report (PDF)", data=progress_pdf,
                file_name="quarterly_epic_progress.pdf", mime="application/pdf", use_container_width=True,
            )
        with col_pptx:
            st.download_button(
                label="⬇️ Download Progress Report (PowerPoint)",
                data=progress_pptx,
                file_name="quarterly_epic_progress.pptx",
                mime="application/vnd.openxmlformats-officedocument.presentationml.presentation",
                use_container_width=True,
            )
        st.markdown("#### 👁️ Report preview")
        progress_preview = base64.b64encode(progress_pdf).decode("utf-8")
        st.markdown(
            f'<iframe src="data:application/pdf;base64,{progress_preview}" width="100%" height="520" '
            'type="application/pdf" style="border: 1px solid #3E3E4A; border-radius: 12px; background: #ffffff;"></iframe>',
            unsafe_allow_html=True,
        )
    else:
        st.warning("⚠️ Load the committed Epics in step 1 first.")
