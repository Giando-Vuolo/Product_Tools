# 🎯 Product Owner Tools (PO Tools)

PO Tools is an intuitive, visual application designed specifically for **Product Owners, Product Managers, and Project Leaders** to visualize, manage, and analyze product backlogs and release roadmap datasets beautifully. 

You can connect directly to your corporate **Jira Server / Cloud** to automatically extract delivered capabilities and upcoming features, customize branding theme colors, edit ticket roadmaps interactively in a high-fidelity workspace workbook, and export stunning presentation-grade **Release Notes PDFs** and **Sprint Review slide decks**.

---

## 🚀 Key Features

* **🔌 Dual Jira Backlog Ingestion**: Securely connect to your company Jira server using secure tokens to fetch live sprint roadmaps (or drag-and-drop local CSV files).
* **🤖 AI Agent Hub (Ollama)**: Automatically translate informal notes into Jira tickets, compute sprint KPIs, and query Confluence/Jira knowledge bases using natural language. Powered by local LLMs via Ollama. *(Note: The AI Agent is currently hidden from the main sidebar for development, but is accessible via `http://localhost:8501/AI_Agent`).*
* **⚡ FastAPI Backend**: A standalone backend server providing internal API endpoints defined in `openapi_copilot.json`. It bridges the LLM with your live Jira and Confluence data. See the [agent API guide](AGENT_README.md) for authentication, workflows, approvals and deployment limitations.
* **🤝 Live Collaboration**: Automatically spins up a secure, free Cloudflare tunnel on startup, displaying a shareable public link in the sidebar so team members can view and edit the roadmap together in real time.
* **✍️ Commercial Workspace Workbook**: Refine technical Jira summaries into elegant commercial feature descriptions, schedule live product demos with presenters, and toggle report targets.
* **🎨 Visual Branding**: Customize document primary theme colors with premium corporate presets, upload corporate logos, and add custom welcome intros.
* **📈 Jira Quarterly Epic Progress**: Load and calculate progress stats for committed Epics (filtered by committed label + quarter label) directly inside Quarterly Review → Progress and the Sprint Review module. Quarterly Progress reports show circular completion indicators with percentages in the preview, PDF and PowerPoint exports. Item counts share one column in `To Do / In Progress / Closed` order (for example, `3 / 5 / 12`); CSV input keeps its separate count columns. Quarterly Review → Planning holds the CSV backlog workbook and Gantt.
* **💾 Export Presentation Slide Decks & PDFs**: Export compact, high-density, beautifully styled landscape slide presentation decks and portrait documents.
* **📊 Interactive Gantt Chart & Velocity Reports**: Track delivery speed, complete/rollover story points, and visualize hierarchical timelines at a glance.


---

### Slide templates (Quarterly Progress and Planning)

In **Quarterly Progress → Report**, use **Slide template** to choose a local PowerPoint template or **Built-in design**. The choice applies to the PowerPoint export, PDF and preview. Add `.pptx` files to `assets/templates/` (create the folder if needed), then refresh the page. This folder is Git-ignored; templates stay local. For best results, use a 16:9 template with a title-only content layout. The generator uses the template's slide size, master and layout, replacing its existing slides with the report. The initial selection follows `QUARTERLY_PPTX_TEMPLATE` when configured, otherwise the existing automatic template discovery.

Epic Keys and Initiative references (including grouped initiative headings) link to their Jira items in both exports and the PDF preview, using the configured Jira server URL. References without an issue key remain plain text.

Sprint Review's quarterly Epic progress table also uses circular completion indicators in its PDF and combined `To Do / In Progress / Closed` counts in the workbook and PDF. Other Sprint Review custom tables keep their existing rendering.

The same selector is available in **Quarterly Planning → Gantt & Export**. Planning applies it to the Plan PDF and delivery-roadmap PDF, preview and PowerPoint. These PDF reports retain their existing content on a readable panel fitted inside the template's logo/footer frame. Selecting **Built-in design** disables the local template.

## 🛠️ Easiest Setup & Launch (Zero Dev Knowledge Required)

You do **not** need any coding skills or terminal experience to run PO Tools. Just follow these simple steps:

### 1️⃣ Step 1: Install Python (If you don't have it)
PO Tools requires Python to run. Installing it is quick and free:
* **Windows**: Download the installer from the [official website](https://www.python.org/downloads/). 
  > [!IMPORTANT]
  > When installing on Windows, **make sure to check the box that says "Add Python.exe to PATH"** at the bottom of the installer window!
* **macOS**: Python is usually pre-installed. If not, download and run the installer from the [official website](https://www.python.org/downloads/).

### 2️⃣ Step 2: Configure Your Connection Settings (`.env`)
Before launching, configure your corporate server details:
1. Open the project folder on your computer.
2. Find the file named `.env.example`.
3. Make a copy of that file and rename the copy to `.env` (just `.env` with a dot at the beginning).
4. Open the new `.env` file with any text editor (like **Notepad** on Windows or **TextEdit** on Mac).
5. Edit the values to insert your actual company URLs, JIRA API token, and custom report configurations, then **save and close the file**.
   * `COMMITTED_LABEL`: The Jira label used to identify committed epics (defaults to `RC2_committed`).
   * `QUARTER_LABEL`: The label identifying the current quarter (defaults to `RC2_FB_18`).
   * `QUARTER_STATUS_TABLE_TITLE`: The title of the Epic progress status table.
   * `JIRA_VERSION_LINK_BASE`: The base project URL for version links in Release Notes and Release Plan (prefills the "Jira version link" field; Release Plan extracts X.Y.Z from the Jira version name and lets you edit it).
   * **Release Notes:** Set `RELEASE_NOTES_DOCUMENT_TITLE` for the default cover and page-header title. It can also be changed in Release Notes Ingestion for the current document.
   * **Release Notes history:** Set `RELEASE_HISTORY_URL` to the full Confluence URL of the page containing your release-history table. Configure the five `RELEASE_HISTORY_*_COLUMN` values to match its headers: version, deployment date, SCS, service-change number and the column where the Release Note PDF link is written.
   * **Release Calendar:** Set the Confluence Team Calendar subscription link (calendar → ⋯ → Subscribe) in **Configuration → Release Calendar ICS URL**, next to the Confluence settings, or as `RELEASE_CALENDAR_ICS_URL` in `.env`. **Releases → Release Calendar** downloads it with `CONFLUENCE_API_TOKEN` and shows the next release, Prod deploys this quarter, upcoming constraints, one row per version with each release step (QS Freeze, Pre Deploy, Load Test, BAT, Prod Deploy…), the filtered event list and a timeline. The **Jira** tab links each calendar release to its Jira fixVersion (project `RELEASE_PLAN_JIRA_PROJECT`): linked automatically to the Jira version named with the **release name template** (Configuration → Release name template, `RELEASE_NAME_TEMPLATE`, default `DIGITAL:HUB {version}`), and compares the Prod Deploy date with the Jira release date. Manual links (another Jira version, or "not in Jira") are saved locally in `data/release_calendar_jira_links.json` with who linked and when. A release missing in Jira can be created there from the same panel (**Create … in Jira**: unreleased version named with the template, release date prefilled with the Prod Deploy date; needs the project's Manage versions permission, blocked in sandbox mode, logged in `data/release_calendar_audit.jsonl`). The **Release date & description in Jira** panel checks each linked Jira version against the release's Prod Deploy event (date and description), ticks the missing ones and updates the chosen Jira versions (live mode only, audited). The **Edit** tab writes to the Team Calendar through its REST API (`CONFLUENCE_API_TOKEN`, calendar from **Configuration → Release Calendar link** / `RELEASE_CALENDAR_ID`): add releases (by hand or from Jira versions not in the calendar, with their release date as Prod Deploy), change step dates and the Prod Deploy description, or delete a release by deleting its row. Before publishing it shows new/changed/unchanged releases and each event write; publishing re-reads those events and is blocked if they changed since loading, saves a JSON backup in `data/confluence_backups/`, writes only the changed events (deleting a release row deletes that release's step events, after an explicit confirmation), re-reads to verify and logs who changed what in `data/release_calendar_audit.jsonl`. New events are titled with `RELEASE_CALENDAR_EVENT_TITLE` (default `{type} - Release {version}`). `RELEASE_CALENDAR_WRITE_MODE=sandbox` (default) only allows the `RELEASE_CALENDAR_SANDBOX_VERSIONS` (default `999.0.0`); set it to `live` to edit real releases.
   * **Residual anomalies:** Set `RESIDUAL_ANOMALIES_JQL` to the Jira query that identifies known residual bugs. Use `{{PROJECT_KEY}}` to scope it to the project in the release link, `{{RELEASE_FIX_VERSION}}` to exclude that Jira Fix Version (or `{{RELEASE_VERSION}}` when it is only numeric). It can be overridden in Release Notes Ingestion for the current document, with a final safety check excluding bugs from the current release.
   * **Sprint KPIs Configs:** Set `JIRA_STORY_POINTS_FIELD`, `JIRA_SEVERITY_A_LABEL`, and `JIRA_STATUS_IN_PROGRESS` to match your Jira workflows. Set `DEFAULT_INCLUDED_SPRINT_KPIS` to the comma-separated KPI names to select and include by default in Sprint Review; only configured sources and their selected stages/accounts are available. An existing session keeps its selection.
   * **Confluence Publisher:** Configure `CONFLUENCE_SPACE`, `CONFLUENCE_PAGE` (for Sprint Reviews), and `CONFLUENCE_KPI_PAGE` (for KPIs) to automate wiki exports.
   * **KPI sources:** In Sprint KPIs, use **KPI Sources** to independently enable configured Jira, SonarQube, SBOM Inventory and Vanguard sources for display and publishing. Jira is still needed to identify the sprint and its dates. Recalculate after changing a source. Sprint Review uses the same source choices and allows selecting individual metrics for its PDF. In its Workbook, use **In PDF** to change the selection; checking a metric enables the KPI section. Select and delete KPI rows to remove them from the table and PDF selection; restore them there or reselect a KPI in Ingestion. The calculated source values remain unchanged.
   * **Sprint Review target releases:** The Branding step imports releases with a Prod Deploy date from tomorrow onward from the loaded Release Calendar or its configured ICS subscription. It fills Version, Target Date and Comments from the Prod Deploy description without replacing existing entries; use **Refresh releases from calendar** to look for new releases. Existing manual rows and non-empty fields are retained.
   * **Release Calendar API:** `GET /api/v1/release-calendar/events` reads the configured subscription without changing the app workspace; optional `start_date`, `end_date`, `event_type` and `text` filter events. `GET /api/v1/release-calendar/next-releases` returns the Sprint Review target-release rows and descriptions from tomorrow onward. The API fetches the configured subscription on each request; it does not use or alter the UI's cached calendar. Both require `X-API-Key`.
   * **SonarQube KPIs (optional):** Set `SONAR_SERVER`, `SONAR_TOKEN` (a user token with Browse permission) and `SONAR_COMPONENT` (a project, application or portfolio key) in Configuration or `.env`. Sprint KPIs shows the configured component's name and key alongside the metrics; selected metrics appear in a SonarQube card in the Sprint Review PDF, with the captured service name and each metric's analysis date. Older snapshots without this metadata show it as unavailable; recalculate KPIs to capture it. Code Smells, Security Issues and Coverage % use the latest analysis in the 90-day history window ending on the sprint end date; when no sprint end date or analysis is available, values are unavailable. Batch calculations use each sprint's end date.
   * **SBOM Inventory KPI (optional):** Set `SBOM_SERVER`, `SBOM_API_KEY`, `SBOM_API_SECRET`, `SBOM_NAMESPACE_ID` and `SBOM_APP_ID`. A separate Dependencies Findings KPI is shown for each stage (`SBOM_STAGES` defaults to PROD,PRELIVE), with severity counts. Selected stages appear as severity cards in the Sprint Review PDF, followed by critical findings with their CVE, package URL and available component references. The PDF shows up to four critical findings per stage in a two-column layout, or eight for a single stage, with a count of the remainder; older snapshots may require recalculation for details. Findings are deduplicated within each stage by CVE ID and canonical package URL (including package version, qualifiers and subpath), across services and pages. A finding present in two stages counts once in each; multiple package URLs count separately. Missing stage or package identity and incomplete queries are reported, not published as zero or partial totals. These are current snapshots, not historical sprint data. The old `Dependencies Findings` Confluence column remains unchanged and is not comparable to the deduplicated per-stage columns.
   * **Vanguard KPI (optional):** Set `VANGUARD_PROJECT_ID`, `VANGUARD_CLIENT_ID`, `VANGUARD_CLIENT_SECRET`, `VANGUARD_AUTH_URL` and `VANGUARD_API_URL` for your One.Cloud project. Create credentials in **Project > Access Management > API Credentials**. Vanguard reports current open findings separately for each configured account, with severity, deadlines and capture time; `VANGUARD_ACCOUNTS` controls the account labels. Failed or incomplete queries show N/A rather than a partial count. The Sprint Review PDF retains its account cards and Must finding details.
   * **Confluence and batch:** Jira and SonarQube metrics are published as before, but only PROD environment KPIs from SBOM and Vanguard are published and included in generated charts. Existing non-PROD history is retained. Batch calculations do not assign current SBOM or Vanguard snapshots to historical sprints; replacing an existing batch row preserves previously published quality values that were not recalculated.
   * **Release Plan:** Set `RELEASE_PLAN_PARENT_PAGE` (required, numeric Confluence page ID whose direct children are the Release Plan pages), `RELEASE_PLAN_TITLE_TEMPLATE` (default `Release Plan {version}`) and `RELEASE_FIXVERSION_LABEL` (the app searches for `fixVersion = "<label> <version>"`, default `DIGITAL:HUB`).
   * **Release Plan API:** `GET /api/v1/release-plan/{version}/post-actions` previews new and already-present post-actions using the same target-page guard and extraction rules as the UI. It reads Jira and Confluence but does not publish; incomplete paginated reads fail rather than returning a partial preview. The version must be numeric `X.Y.Z`; the target page and Jira query use that version, as in the Post Actions tab. Publishing post-actions through the API is not yet available.
   * **Release readiness API:** `GET /api/v1/release-plan/{version}/readiness` returns issue data, rule findings, critical changes and the UI's readiness summary without writing. Sandbox mappings select the Jira source version while the typed version selects the Confluence page. The default Not release relevant search covers only issues updated in the last 90 days; `include_not_relevant=false` skips it and marks the evaluation incomplete. An optional `freeze_date=YYYY-MM-DD` supplies a date only when the page has none. If no freeze date is available, `evaluation_complete` is false and the semaphore alone is not a complete assessment. Confluence and Jira read or pagination failures return an error rather than a partial result; unlike the UI, a missing or inaccessible page cannot be bypassed with a manual date.
   * **Remote access & API:** Set `REMOTE_ACCESS_PASSWORD` to allow collaborators through the tunnel (empty = remote access blocked). Set `API_KEY` to a long random secret for the local FastAPI service, and `LOCAL_API_URL` if it does not run on `http://localhost:8000`.
   * **Local API status:** The configuration connection check authenticates against `GET /api/v1/status` and reports when the approval password is not configured. This checks API authentication only; it does not verify external integrations or storage.
   * **Quarterly Planner API:** `POST /api/v1/quarterly-planner/ingest` reads Jira Epics matching `committed_label` and `quarter_label`, optionally scoped by `project`. It returns Jira target dates without the UI's sprint-calendar calculations and does not modify the UI workspace. Incomplete Jira pagination fails instead of returning partial data.
   * **Quarterly Progress API:** `POST /api/v1/quarterly-progress/ingest` reads matching Epics and their Epic Link children, applies the UI's completion and team-sorting rules, and resolves Parent Links. Optional `team_labels` overrides `TEAM_LABELS`; omitted uses the configured default. It returns new presentation rows without changing the UI workspace or preserving previous presentation updates. Incomplete or failed reads return an error. Create an independent revisioned draft under `/api/v1/quarterly-progress/workspaces`, edit its rows and settings, then generate PDF or PowerPoint reports from the saved draft; see the [agent API guide](AGENT_README.md#quarterly-progress-workflow).
   * **Agent KPI snapshot:** `POST /api/v1/kpis/snapshot` (with `X-API-Key`) returns the Sprint Review KPI snapshot, per-source metadata and sanitized warnings. Specify `sprint_query`, optionally `selected_types`, `jira_enabled`, and `quality_sources` (`sonar`, `sbom`, `vanguard`); omit sources to query configured integrations or pass `[]` for none. SBOM and Vanguard values are current snapshots, not historical sprint values. The existing `/api/v1/kpis/calculate` response remains unchanged.
   * **Sprint Review ingestion API:** `POST /api/v1/sprint-review/ingest` returns Jira workbook rows without saving them. Supply `query` and optionally `query_type` (`sprint` or `jql`), `section` (`overview` or `outlook`), `issue_types`, `include_all_types` and `include_raw_status`. The default issue types are User Story, Task, Improvement and Bug; an empty selection matches no rows. Sprint Outlook excludes resolved issues; raw JQL is passed through unchanged. Results are paginated up to 10,000 issues and fail rather than returning a known incomplete set. Pass the returned `items` as `overview_df` or `outlook_df` to the PDF API. This endpoint does not load or edit the UI workspace.
   * **Agent Sprint Review drafts:** Create a separate draft with `POST /api/v1/sprint-review/workspaces` (use `{}` for an empty draft). Retain its `id`; `GET /api/v1/sprint-review/workspaces/{id}` returns the document and revision. Put ingested rows in `overview_df` or `outlook_df`, edit rows, KPI selection and PDF settings, and replace the document via `PUT` on the same path with `{"revision": <current revision>, "document": {...}}`. A stale revision returns 409; reload and reconcile rather than overwriting another edit. `POST /api/v1/sprint-review/workspaces/{id}/generate-pdf` exports the stored draft, excluding rows whose `Sprint Review` flag is false. Delete with `DELETE /api/v1/sprint-review/workspaces/{id}?revision=<current revision>`. Drafts persist in ignored `data/agent_workspaces.sqlite3`, contain potentially sensitive content, and are limited to 10 MiB each. They do not update the UI workspace. Draft IDs separate data but are not per-agent authorization: anyone with the shared API key can access a known ID.
   * **Built-in agent documents:** Generated PDFs and PowerPoint files are kept in the current Streamlit session and appear under **Generated agent documents** for download. The agent can pass a PDF's `artifact:<id>` reference into a publish request; the complete document is submitted for human approval without putting its base64 data in the model's context. Each document is limited to 20 MiB in the session, and publication has the approval queue's separate 10 MiB request limit. Session artifacts are lost when the session ends; download them or regenerate them from a saved draft. The agent can query an approval's status, but never approves it automatically.
   * **Sprint Review PDF API:** `POST /api/v1/sprint-review/generate-pdf` accepts `overview_df` and `outlook_df` as arrays of records. Optional `include_sprint_kpis`, `sprint_kpi_selection`, `current_sprint_metrics` and `next_release_df` include the KPI summary and target releases; the metrics object can come from the snapshot response. SBOM and Vanguard `captured_at` values must be ISO 8601 timestamps when supplied. The endpoint returns the complete PDF as `pdf_base64`. PDF rendering does not require a Streamlit session.
   * **Agent write safety:** The API is intended for same-machine use. Set `AGENT_APPROVAL_PASSWORD` in `.env` to a separate, randomly generated secret of at least 32 characters (for example, generate one with `python -c "import secrets; print(secrets.token_urlsafe(32))"`). Approvals are disabled if it is missing, too short, or equal to `API_KEY` or `REMOTE_ACCESS_PASSWORD`. Jira creation and Confluence publishing requests return HTTP 202 with an approval ID; unlock **Configuration → Agent write approvals** with this password to review and approve or reject each request. Approval executes the exact request once; poll `GET /api/v1/approvals/{id}` with `X-API-Key` for its status and result. Requests expire after 30 minutes. Review the attached PDF before approving a document publication. A failed or interrupted execution may have reached the external service; check there before submitting another request. The approval queue contains request content in the ignored local `data/` directory, so protect local filesystem access. The existing remote classification relies on request headers, which can be spoofed; the separate password protects approvals but anyone with it could potentially approve remotely. This control assumes processes running as the same OS user are trusted; it is not an isolation boundary against them. Do not expose the API publicly.
   > [!NOTE]
   > The `.env` file is secure and ignored by Git so that your passwords and personal tokens are never saved publicly.


### 3️⃣ Step 3: Run the Application!

Choose the simple launch instructions below depending on your operating system:

#### 🪟 If you are on Windows
1. Locate the file named `run.bat` in the project folder.
2. **Double-click** on `run.bat` to launch the application!
3. A terminal window will open and automatically handle setting up the environment, installing dependencies, and launching the application.
4. Once loaded, it will automatically open your web browser to the application page at `http://localhost:8501`.

#### 🍏 If you are on macOS

You can run the app using the terminal, or create a convenient **one-click desktop app shortcut**:

##### 🌟 Option A: One-Click Desktop App (Recommended)
1. Open your **Terminal** app (press `Cmd + Space`, type "Terminal", and press Enter).
2. Drag and drop the [create_mac_shortcut.sh](file:///Users/fc0kewc/Desktop/PO_Tools/create_mac_shortcut.sh) file from your project folder directly into the Terminal window and press **Enter**.
3. This will create a native **`PO_Tools`** application on your Desktop with a custom analytics chart icon. 
4. From now on, you can simply **double-click** the icon on your Desktop to launch the app!

##### 💻 Option B: Run via Terminal
1. Open your **Terminal** app.
2. Drag and drop the [run.sh](file:///Users/fc0kewc/Desktop/PO_Tools/run.sh) file from your project folder directly into the Terminal window and press **Enter**.
3. *Tip for the very first launch:* If you get a permission error on your Mac, copy-paste this line into the Terminal first, press Enter, and then drag-and-drop the file again:
   ```bash
   chmod +x run.sh
   ```
4. Once loaded, it will automatically launch the app in your default web browser at `http://localhost:8501`.

---

## ⚙️ Manual/Advanced Installation

If you are a developer and prefer to configure the virtual environment and run the application manually from the CLI:

1. **Clone/Navigate** to your project directory.
2. **Create and Activate a Virtual Environment**:
   ```bash
   # Windows
   python -m venv .venv
   .venv\Scripts\activate

   # macOS/Linux
   python3 -m venv .venv
   source .venv/bin/activate
   ```
3. **Install Dependencies** (versions are pinned in `requirements.txt`):
   ```bash
   pip install --upgrade pip
   pip install -r requirements.txt
   ```
4. **Launch the FastAPI Server** (Required for the AI Agent; listens on localhost only):
   ```bash
   uvicorn api:app --host 127.0.0.1 --port 8000 &
   ```
5. **Launch Streamlit**:
   ```bash
   streamlit run app.py
   ```

---

## 🧪 Development & Testing

Install the development tooling (includes the runtime dependencies) and run the same checks as CI (`.github/workflows/ci.yml`):

```bash
pip install -r requirements-dev.txt

ruff check . --select E9,F63,F7,F821          # real errors only: syntax, undefined names
pip-audit -r requirements.txt                 # known CVEs in pinned dependencies
pytest --cov=utils --cov-branch --cov-report=term-missing
```

* Tests live in `tests/` and never touch real Jira, Confluence, Sonar, SBOM or Vanguard services: HTTP calls are mocked.
* `pytest.ini` turns pandas 4 deprecation warnings (`Pandas4Warning`) into errors, so incompatible pandas usage fails early. Prefer `utils.df_helpers.blank_if_missing(series)` over `series.fillna("")`, and avoid `inplace=True`.
* **Upgrading dependencies:** bump a version in `requirements.txt`, run the checks above, then commit.

### 📂 Project Structure

| Path | Contents |
|------|----------|
| `app.py` | Streamlit entry point: Home Hub, navigation, settings, remote-access gate and collaboration tunnel. |
| `api.py` | Local FastAPI service used by the AI Agent (`X-API-Key` protected). |
| `tools/` | One Streamlit page per tool (`1_Quarterly_Progress.py`, `1_Quarterly_Planner.py` … `7_Release_Plan.py`); `tools/release_plan/` holds the Release Plan sub-pages. |
| `utils/` | Business logic shared by the pages (Jira, Confluence, KPIs, PDF/PPTX export, release checks, persistence). Keep new logic here, free of Streamlit calls, so it can be unit-tested. |
| `tests/` | Unit tests and fixtures. |
| `data/` | Local workbook state saved by the app (CSV/JSON). |
| `assets/` | Logos, cover images, PowerPoint templates and the app icon. |

---

## 🤖 Customizing AI Issue Creator Templates (`ai_issue_structures.json`)

The **AI Issue Creator** uses template presets and default section configurations defined in `ai_issue_structures.json` in the project root. Unlike `.env` (which contains private tokens and credentials), this configuration file is version-controlled and safe to commit and share on GitHub.

Team members can customize templates without modifying any Python code:
* **`default_preset_by_type`**: Maps each Jira issue format (e.g., `User Story`, `Bug`, `Epic`, `Technical Task`) to its recommended preset.
* **`presets`**: Defines the Markdown headings and order generated by the AI for each template (e.g., `Standard Agile (BDD / Gherkin)`, `Commercial & Demo-Ready (PO Focus)`, `Deep Technical Spec`, `Bug & Root-Cause Report`).
* **`extra_sections`**: Additional selectable sections that team members can toggle on or off in the Streamlit UI (e.g., `UI / UX Design Notes`, `Dependencies & Risks`, `QA Test Cases`).

If `ai_issue_structures.json` is missing or contains a JSON syntax error, the application automatically logs a warning and falls back to safe built-in defaults without crashing.

---

## 📁 Local Data Format Requirements (`jira_mock.csv`)

If you don't connect to a live Jira server and want to use the offline sandbox, you can drag and drop any local CSV backlog. For full visualization capability, ensure your CSV contains the following standard headers:

* `Key`: The Jira ticket reference ID (e.g., `PROJ-123`).
* `Epic Name` (or `Summary`): The title of the epic/task.
* `Status`: Current state (e.g., `To Do`, `In Progress`, `Done`, `Blocked`).
* `Sprint` / `Quarter`: For timeline/velocity filtering.
* `Start Date` & `Due Date`: Required to plot timelines (`YYYY-MM-DD`).
* `Cluster`: The overarching group theme or initiative.
* `Milestone`: Set to `TRUE` to render a timeline milestone diamond.

---
*Built with ❤️ by the MyProject Team*
