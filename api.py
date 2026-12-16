import truststore
truststore.inject_into_ssl()  # verify TLS with the OS trust store (corporate proxies such as Zscaler)
from fastapi import FastAPI, Depends, HTTPException, Security, status
from fastapi.security import APIKeyHeader
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from datetime import date, datetime, timezone
from dataclasses import asdict
import hmac
import logging
import os
import sqlite3
import uuid
from typing import Literal, Optional
from dotenv import load_dotenv
import re
from utils import agent_approvals, agent_workspaces
from utils.access import agent_approval_password_configured

def build_search_query(query: str, project_or_space_key: str, key_name: str = "project") -> str:
    """Helper to convert plain text into a valid JQL/CQL query with the correct project/space key."""
    if "=" not in query and "~" not in query:
        stop_words = {"topic", "topics", "info", "information", "about", "what", "is", "the", "a", "an", "and", "or", "for", "search", "find", "show", "me", "explain"}
        words = [w for w in re.split(r'\W+', query) if w and w.lower() not in stop_words]
        if words:
            query = " AND ".join([f'text ~ "{w}*"' for w in words])
        else:
            query = f'text ~ "{query}"'
    
    if project_or_space_key:
        if key_name in query.lower():
            query = re.sub(rf'\b{key_name}\s*=\s*("[^"]+"|[^ )]+)', f'{key_name} = "{project_or_space_key}"', query, flags=re.IGNORECASE)
        else:
            query = f'{key_name} = "{project_or_space_key}" AND ({query})'
            
    return query

from utils.ai_helpers import generate_issue_with_ollama
from utils.jira_helpers import create_jira_issue

load_dotenv(override=True)

logger = logging.getLogger("po_tools.api")


def _internal_error(err) -> HTTPException:
    """Log the real error server-side and return a generic 500 with a reference id."""
    ref = uuid.uuid4().hex[:8]
    if isinstance(err, BaseException):
        logger.error("API error ref=%s", ref, exc_info=err)
    else:
        logger.error("API error ref=%s: %s", ref, err)
    return HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail=f"Internal error (ref {ref}). Check the server logs for details.",
    )


app = FastAPI(
    title="PO Tools API",
    description=(
        "Local API for trusted agents. Authenticate with X-API-Key. External Jira and "
        "Confluence writes return 202 and require human approval in the application; "
        "202 does not mean the write succeeded. Not intended for public exposure. "
        "See AGENT_README.md for workflows, limitations and operational guidance."
    ),
    version="1.0.0",
    responses={
        401: {"description": "Missing or invalid API key."},
        403: {"description": "Missing API key (depending on FastAPI version)."},
        500: {"description": "Server configuration or internal error; consult server logs."},
    },
)

api_key_header = APIKeyHeader(name="X-API-Key", auto_error=True)

def get_api_key(api_key: str = Security(api_key_header)) -> str:
    expected_api_key = os.getenv("API_KEY")
    if not expected_api_key:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="API_KEY not configured on the server environment.",
        )
    if not hmac.compare_digest(api_key.encode("utf-8"), expected_api_key.encode("utf-8")):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid API Key",
        )
    return api_key


class AgentApiStatus(BaseModel):
    service: Literal["po-tools-agent-api"] = "po-tools-agent-api"
    authenticated: Literal[True] = True
    approval_password_configured: bool


@app.get("/api/v1/status", response_model=AgentApiStatus, tags=["Agent operations"])
def agent_api_status(api_key: str = Depends(get_api_key)):
    """Check API authentication and approval password configuration, without testing external services."""
    return AgentApiStatus(approval_password_configured=agent_approval_password_configured(
        os.getenv("AGENT_APPROVAL_PASSWORD", ""), os.getenv("API_KEY", ""),
        os.getenv("REMOTE_ACCESS_PASSWORD", "")))


class GenerateIssueRequest(BaseModel):
    model_name: str
    issue_type: str
    input_text: str

class GenerateIssueResponse(BaseModel):
    generated_description: str

@app.post("/api/v1/generate-issue", response_model=GenerateIssueResponse, tags=["AI Issue Creator"])
async def generate_issue(req: GenerateIssueRequest, api_key: str = Depends(get_api_key)):
    ollama_url = os.getenv("OLLAMA_URL", "http://localhost:11434")
    result = generate_issue_with_ollama(
        model_name=req.model_name,
        issue_type=req.issue_type,
        input_text=req.input_text,
        base_url=ollama_url
    )
    if result.startswith("Error") or result.startswith("Exception"):
        raise _internal_error(result)
    
    return GenerateIssueResponse(generated_description=result)

class CreateJiraIssueRequest(BaseModel):
    project_key: str
    issue_type: str
    summary: str
    description: str
    assignee: Optional[str] = ""
    labels: Optional[str] = ""
    parent: Optional[str] = ""
    story_points: Optional[str] = ""
    fix_version: Optional[str] = ""
    linked_issue: Optional[str] = ""
    sprint: Optional[str] = ""

class CreateJiraIssueResponse(BaseModel):
    issue_key: str
    issue_link: str

async def _create_jira_issue(req: CreateJiraIssueRequest):
    jira_server = os.getenv("JIRA_SERVER", "")
    jira_token = os.getenv("JIRA_API_TOKEN", "")
    jira_auth_method = os.getenv("JIRA_AUTH_METHOD", "Personal Access Token (Bearer PAT)")
    jira_email = os.getenv("JIRA_EMAIL", "")

    if not jira_server or not jira_token:
        raise HTTPException(status_code=400, detail="Jira Server or Token not configured on the server environment.")

    result = create_jira_issue(
        server=jira_server,
        token=jira_token,
        auth_type=jira_auth_method,
        email=jira_email,
        project_key=req.project_key,
        issue_type=req.issue_type,
        summary=req.summary,
        description=req.description,
        assignee=req.assignee,
        labels=req.labels,
        parent_key=req.parent,
        story_points=req.story_points,
        fix_version=req.fix_version,
        linked_issue=req.linked_issue,
        sprint=req.sprint
    )

    if result.startswith("Error") or result.startswith("Exception"):
        raise _internal_error(result)

    issue_link = f"{jira_server.rstrip('/')}/browse/{result}"
    return CreateJiraIssueResponse(issue_key=result, issue_link=issue_link)

from utils.kpi_helpers import fetch_sprint_kpi_data, publish_kpis_to_confluence, calculate_current_sprint_metrics
from utils.sonar_helpers import sonar_configured
from utils.sbom_helpers import sbom_configured
from utils.vanguard_helpers import vanguard_configured
from typing import List

class CalculateKPIsRequest(BaseModel):
    sprint_query: str
    selected_types: Optional[List[str]] = None


class SprintKpiSnapshotRequest(BaseModel):
    sprint_query: str = Field(min_length=1, description="Sprint name or number.")
    selected_types: Optional[List[str]] = Field(default=None, description="Jira issue types; omit to use configured defaults.")
    jira_enabled: bool = Field(default=True, description="Include Jira metrics; Jira is still used to identify the sprint.")
    quality_sources: Optional[List[Literal["sonar", "sbom", "vanguard"]]] = Field(
        default=None, description="Sources to query; omit to use configured sources, or pass [] for none.")


class SonarSnapshot(BaseModel):
    component_name: Optional[str] = None
    dates: dict[str, Optional[str]] = Field(default_factory=dict)


class SbomCriticalFinding(BaseModel):
    cve_id: str
    purl: str
    components: list[str]


class SbomSnapshot(BaseModel):
    stages: dict[str, dict[str, int]]
    critical_findings: Optional[dict[str, list[SbomCriticalFinding]]] = None
    captured_at: datetime


class VanguardAccountSnapshot(BaseModel):
    total: int
    severity: dict[str, int]
    overdue: int
    in_escalation: int


class VanguardFinding(BaseModel):
    id: str
    account: str
    title: str
    category: str
    resource: str
    region: str
    created: str
    resolve_until: str
    evaluation: str
    urgency: str
    remedy: str


class VanguardSnapshot(VanguardAccountSnapshot):
    accounts: dict[str, VanguardAccountSnapshot]
    musts: list[VanguardFinding]
    captured_at: datetime


class SprintKpiSnapshot(BaseModel):
    sprint_name: str
    dates: str
    total_sp: str
    achieved_sp: str
    sprint_pct: str
    releases: str
    open_bugs: str
    crit_bugs: str
    resolved_bugs: str
    cycle_time: str
    items: dict[str, str]
    quality: dict[str, str]
    sonar: Optional[SonarSnapshot] = None
    sbom: Optional[SbomSnapshot] = None
    vanguard: Optional[VanguardSnapshot] = None


class SprintKpiWarning(BaseModel):
    source: Literal["jira", "sonar", "sbom", "vanguard"]
    message: str


class SprintKpiSnapshotResponse(BaseModel):
    metrics: SprintKpiSnapshot
    requested_quality_sources: list[Literal["sonar", "sbom", "vanguard"]]
    warnings: list[SprintKpiWarning]


@app.post("/api/v1/kpis/snapshot", response_model=SprintKpiSnapshotResponse, tags=["Sprint KPIs"])
def calculate_kpi_snapshot(req: SprintKpiSnapshotRequest, api_key: str = Depends(get_api_key)):
    """Calculate the Sprint Review snapshot. SBOM and Vanguard are current, not historical."""
    sprint_query = req.sprint_query.strip()
    if not sprint_query:
        raise HTTPException(status_code=422, detail="Sprint name or number cannot be blank.")
    jira_server, jira_token = os.getenv("JIRA_SERVER", ""), os.getenv("JIRA_API_TOKEN", "")
    if not jira_server or not jira_token:
        raise HTTPException(status_code=400, detail="Jira Server or Token not configured.")
    configured = {"sonar": sonar_configured(), "sbom": sbom_configured(), "vanguard": vanguard_configured()}
    sources = list(dict.fromkeys(req.quality_sources if req.quality_sources is not None
                                 else [name for name, enabled in configured.items() if enabled]))
    missing = [name for name in sources if not configured[name]]
    if missing:
        raise HTTPException(status_code=400, detail=f"Quality sources not configured: {', '.join(missing)}.")
    selected_types = req.selected_types
    if selected_types is None:
        default_types = os.getenv("DEFAULT_INCLUDED_TYPES", "User Story, Task, Improvement, Bug")
        selected_types = [name.strip() for name in default_types.split(",") if name.strip()]
    try:
        metrics, error, warnings = calculate_current_sprint_metrics(
            jira_server, jira_token, os.getenv("JIRA_AUTH_METHOD", "Personal Access Token (PAT)"),
            os.getenv("JIRA_EMAIL", ""), sprint_query, selected_types,
            jira_enabled=req.jira_enabled, quality_sources=sources)
    except Exception as exc:
        raise _internal_error(exc) from exc
    if error:
        raise _internal_error(error)
    public_warnings = []
    for warning in warnings:
        source = next((name for prefix, name in (("SonarQube", "sonar"), ("SBOM Inventory", "sbom"),
                                                  ("Vanguard", "vanguard")) if warning.startswith(prefix)), "jira")
        logger.warning("KPI snapshot %s warning: %s", source, warning)
        public_warnings.append(SprintKpiWarning(source=source, message="Data incomplete; check server logs."))
    return SprintKpiSnapshotResponse(metrics=metrics, requested_quality_sources=sources, warnings=public_warnings)


@app.post("/api/v1/kpis/calculate", tags=["Sprint KPIs"])
async def calculate_kpis(req: CalculateKPIsRequest, api_key: str = Depends(get_api_key)):
    jira_server = os.getenv("JIRA_SERVER", "")
    jira_token = os.getenv("JIRA_API_TOKEN", "")
    jira_auth_method = os.getenv("JIRA_AUTH_METHOD", "Personal Access Token (Bearer PAT)")
    jira_email = os.getenv("JIRA_EMAIL", "")

    if not jira_server or not jira_token:
        raise HTTPException(status_code=400, detail="Jira Server or Token not configured.")

    selected_types = req.selected_types
    if selected_types is None:
        default_types_str = os.getenv("DEFAULT_INCLUDED_TYPES", "User Story, Task, Improvement, Bug")
        selected_types = [t.strip() for t in default_types_str.split(",") if t.strip()]

    res = fetch_sprint_kpi_data(
        server=jira_server,
        token=jira_token,
        auth_type=jira_auth_method,
        email=jira_email,
        sprint_query=req.sprint_query,
        selected_types=selected_types
    )
    
    if res.get("error"):
        raise _internal_error(res["error"])
        
    import numpy as np
    df_records = []
    df = res.get("df")
    if df is not None and not df.empty:
        df = df.replace({np.nan: None})
        df_records = df.to_dict(orient="records")
    
    return {
        "sprint_name": res.get("sprint_name"),
        "sprint_start": res.get("sprint_start"),
        "sprint_end": res.get("sprint_end"),
        "releases_count": res.get("releases_count"),
        "global_open_bugs": res.get("global_open_bugs"),
        "global_critical_bugs": res.get("global_critical_bugs"),
        "gh_added_keys": res.get("gh_added_keys"),
        "issues": df_records
    }

class PublishKPIsRequest(BaseModel):
    space_key: str
    page_title: str
    sprint_val: str
    sprint_name: str
    metrics: dict

async def _publish_kpis(req: PublishKPIsRequest):
    conf_server = os.getenv("CONFLUENCE_SERVER", "")
    conf_token = os.getenv("CONFLUENCE_API_TOKEN", "")
    jira_auth_method = os.getenv("JIRA_AUTH_METHOD", "Personal Access Token (Bearer PAT)")
    jira_email = os.getenv("JIRA_EMAIL", "")

    if not conf_server or not conf_token:
        raise HTTPException(status_code=400, detail="Confluence Server or Token not configured.")

    try:
        page_url = publish_kpis_to_confluence(
            server_url=conf_server,
            auth_type=jira_auth_method,
            token=conf_token,
            email=jira_email,
            space_key=req.space_key,
            page_title=req.page_title,
            sprint_val=req.sprint_val,
            sprint_name=req.sprint_name,
            metrics=req.metrics
        )
        return {"success": True, "page_url": page_url}
    except Exception as e:
        raise _internal_error(e) from e

from utils.release_helpers import prepare_release_notes_from_version_url, publish_release_note_to_history, build_prepared_release_notes_pdf
import base64

class PrepareReleaseNotesRequest(BaseModel):
    version_url: str
    
@app.post("/api/v1/release-notes/prepare", tags=["Release Notes"])
async def prepare_release_notes(req: PrepareReleaseNotesRequest, api_key: str = Depends(get_api_key)):
    jira_server = os.getenv("JIRA_SERVER", "")
    jira_token = os.getenv("JIRA_API_TOKEN", "")
    conf_server = os.getenv("CONFLUENCE_SERVER", "")
    conf_token = os.getenv("CONFLUENCE_API_TOKEN", "")
    jira_auth_method = os.getenv("JIRA_AUTH_METHOD", "Personal Access Token (Bearer PAT)")
    jira_email = os.getenv("JIRA_EMAIL", "")
    
    if not jira_server or not jira_token or not conf_server or not conf_token:
        raise HTTPException(status_code=400, detail="Jira or Confluence credentials missing in server config.")
        
    config = {
        "jira_server": jira_server,
        "jira_token": jira_token,
        "conf_server": conf_server,
        "conf_token": conf_token,
        "jira_auth_method": jira_auth_method,
        "jira_email": jira_email
    }
    
    try:
        prepared = prepare_release_notes_from_version_url(req.version_url, config)
        
        # Convert DataFrames to dicts so FastAPI can serialize them
        if 'resolved' in prepared and not prepared['resolved'].empty:
            prepared['resolved'] = prepared['resolved'].to_dict(orient="records")
        else:
            prepared['resolved'] = []
            
        if 'residual' in prepared and not prepared['residual'].empty:
            prepared['residual'] = prepared['residual'].to_dict(orient="records")
        else:
            prepared['residual'] = []
            
        return prepared
    except Exception as e:
        raise _internal_error(e) from e

class PublishReleaseNotesRequest(BaseModel):
    version: str
    pdf_base64: str
    filename: str

async def _publish_release_notes(req: PublishReleaseNotesRequest):
    conf_server = os.getenv("CONFLUENCE_SERVER", "")
    conf_token = os.getenv("CONFLUENCE_API_TOKEN", "")
    
    if not conf_server or not conf_token:
        raise HTTPException(status_code=400, detail="Confluence credentials missing.")
        
    config = {
        "conf_server": conf_server,
        "conf_token": conf_token
    }
    
    try:
        pdf_bytes = base64.b64decode(req.pdf_base64)
        prepared_stub = {"version": req.version}
        page_url = publish_release_note_to_history(prepared_stub, pdf_bytes, req.filename, config)
        return {"success": True, "page_url": page_url}
    except Exception as e:
        raise _internal_error(e) from e

from typing import Dict, Any

class GenerateReleaseNotesPdfRequest(BaseModel):
    prepared: Dict[str, Any]
    primary_color: Optional[str] = "#0EA5E9"
    project_name: Optional[str] = "MyProject"
    app_version: Optional[str] = "v1.3.0"
    release_purpose: Optional[str] = ""


class PdfResponse(BaseModel):
    success: Literal[True]
    pdf_base64: str = Field(description="Base64-encoded PDF bytes.")


class PptxResponse(BaseModel):
    success: Literal[True]
    pptx_base64: str = Field(description="Base64-encoded PowerPoint bytes.")


@app.post("/api/v1/release-notes/generate-pdf", response_model=PdfResponse, tags=["Release Notes"])
async def generate_release_notes_pdf(req: GenerateReleaseNotesPdfRequest, api_key: str = Depends(get_api_key)):
    config = {
        "primary_color": req.primary_color,
        "project_name": req.project_name,
        "app_version": req.app_version,
        "release_purpose": req.release_purpose or req.prepared.get("purpose_draft", "")
    }
    
    # We need to convert list of dicts back to pandas DataFrames
    import pandas as pd
    prepared = req.prepared.copy()
    if 'resolved' in prepared and isinstance(prepared['resolved'], list):
        prepared['resolved'] = pd.DataFrame(prepared['resolved'])
    if 'residual' in prepared and isinstance(prepared['residual'], list):
        prepared['residual'] = pd.DataFrame(prepared['residual'])
        
    try:
        pdf_buffer = build_prepared_release_notes_pdf(prepared, config)
        pdf_bytes = pdf_buffer.getvalue()
        pdf_base64 = base64.b64encode(pdf_bytes).decode('utf-8')
        return {"success": True, "pdf_base64": pdf_base64}
    except Exception as e:
        raise _internal_error(e) from e

from utils.sprint_review_helpers import build_sprint_review_pdf
from utils.sprint_review_jira import fetch_sprint_review_dataset, selected_issue_types
from utils.release_helpers import upload_pdf_to_confluence
from utils import release_calendar
from utils import confluence_helpers, jira_helpers, release_checks, release_plan_helpers


class ReadinessFinding(BaseModel):
    rule: str
    severity: Literal["ERROR", "WARN", "INFO"]
    issue_key: str
    reason: str
    assignee: Optional[str]
    summary: str


class ReadinessCriticalChange(BaseModel):
    issue_key: str
    summary: str
    assignee: Optional[str]
    reasons: list[str]


class ReadinessSummary(BaseModel):
    semaphore: Literal["RED", "AMBER", "GREEN"]
    counts: dict[str, int]
    per_owner: dict[str, dict[str, int]]


class ReadinessIssue(BaseModel):
    key: str
    summary: str
    issuetype: str
    status: str
    assignee: Optional[str]
    fix_versions: list[str]
    approval: Optional[str]
    doc_table_raw: str
    comment_count: int


class ReleaseReadinessResponse(BaseModel):
    version: str
    source_version: str
    sandbox: bool
    checked_at: datetime
    freeze_date: Optional[date]
    freeze_source: Literal["release_plan", "manual", "unavailable"]
    scope_issue_count: int
    not_relevant_issue_count: int
    include_not_relevant: bool
    not_relevant_window_days: int
    evaluation_complete: bool
    warnings: list[str]
    scope_issues: list[ReadinessIssue]
    not_relevant_issues: list[ReadinessIssue]
    summary: ReadinessSummary
    findings: list[ReadinessFinding]
    critical_changes: list[ReadinessCriticalChange]


@app.get("/api/v1/release-plan/{version}/readiness", response_model=ReleaseReadinessResponse,
         tags=["Release Plan"])
def get_release_readiness(version: str, include_not_relevant: bool = True,
                          freeze_date: Optional[date] = None, api_key: str = Depends(get_api_key)):
    """Evaluate the UI's readiness rules using read-only Jira and Confluence data.

    The not-release-relevant search covers only issues updated in the last 90 days.
    A missing freeze date or excluded search makes evaluation_complete false; the
    semaphore alone must not be interpreted as a complete readiness assessment.
    A manual freeze_date is used only when the release page has no freeze date.
    """
    try:
        version = release_plan_helpers.validate_version(version)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    missing = release_plan_helpers.missing_config(os.environ)
    if missing:
        raise HTTPException(status_code=400, detail=f"Missing configuration: {', '.join(missing)}.")
    try:
        cfg = release_plan_helpers.load_release_plan_config(os.environ)
        sandbox_config = release_plan_helpers.load_sandbox_config(os.environ)
        source_version, sandbox = release_plan_helpers.resolve_source_version(version, sandbox_config)
        auth = os.getenv("JIRA_AUTH_METHOD", "Jira Server Token (Bearer)")
        email = os.getenv("JIRA_EMAIL", "")
        conf = (os.environ["CONFLUENCE_SERVER"], os.environ["CONFLUENCE_API_TOKEN"], auth, email)
        children = confluence_helpers.list_child_pages(*conf, cfg.parent_id, require_complete=True)
        if children.get("error"):
            raise ValueError(children["error"])
        target = release_plan_helpers.select_target_page(
            children["results"], release_plan_helpers.build_target_title(cfg.title_template, version), cfg.parent_id)
        page = confluence_helpers.get_confluence_page(*conf, target["id"])
        if page.get("error"):
            raise ValueError(page["error"])
        plan_freeze = release_checks.extract_freeze_date(page.get("storage", ""))
        freeze = plan_freeze or freeze_date
        freeze_source = "release_plan" if plan_freeze else "manual" if freeze_date else "unavailable"
        jira_args = (os.environ["JIRA_SERVER"], os.environ["JIRA_API_TOKEN"], auth, email)

        def fetch(query):
            response = jira_helpers.fetch_release_issues_with_comments(
                *jira_args, query, fields=jira_helpers.RELEASE_READINESS_FIELDS, require_complete=True)
            if response.get("error"):
                raise ValueError(response["error"])
            return [release_checks.issue_from_jira(issue) for issue in response["issues"]]

        scope = fetch(release_plan_helpers.build_release_jql(source_version, cfg.label))
        not_relevant = []
        if include_not_relevant:
            query = (f'project = {release_plan_helpers.JIRA_PROJECT} AND issuetype in '
                     f'({", ".join(release_plan_helpers.ISSUE_TYPES)}) '
                     f'AND fixVersion = "{release_checks.NOT_RELEVANT_FIX_VERSION}" '
                     f'AND updated >= -{release_checks.NOT_RELEVANT_WINDOW_DAYS}d')
            seen = {issue.key for issue in scope}
            not_relevant = [issue for issue in fetch(query) if issue.key not in seen]
        results = release_checks.run_all(scope + not_relevant, freeze, date.today())
        findings = [asdict(item) for items in results.values()
                    for item in items if isinstance(item, release_checks.Finding)]
        critical = [asdict(item) for item in results["Critical changes"]]
        warnings = []
        if freeze is None:
            warnings.append("Freeze date unavailable; missing approvals cannot be assessed as post-freeze errors.")
        if not include_not_relevant:
            warnings.append("Not-release-relevant issues were excluded; scope checks are incomplete.")
        return ReleaseReadinessResponse(
            version=version, source_version=source_version, sandbox=sandbox, checked_at=datetime.now(timezone.utc),
            freeze_date=freeze, freeze_source=freeze_source, scope_issue_count=len(scope),
            not_relevant_issue_count=len(not_relevant), include_not_relevant=include_not_relevant,
            not_relevant_window_days=release_checks.NOT_RELEVANT_WINDOW_DAYS,
            evaluation_complete=not warnings, warnings=warnings,
            scope_issues=[asdict(issue) for issue in scope],
            not_relevant_issues=[asdict(issue) for issue in not_relevant],
            summary=release_checks.summarize(results),
            findings=findings, critical_changes=critical)
    except Exception as exc:
        raise _internal_error(exc) from exc


class ReleasePlanAction(BaseModel):
    issue_key: str
    text: str
    author: str
    source: str


class ReleasePlanPreview(BaseModel):
    version: str
    page_id: str
    page_title: str
    page_url: str
    page_version: int
    issue_count: int
    new_actions: list[ReleasePlanAction]
    already_present: list[ReleasePlanAction]


@app.get("/api/v1/release-plan/{version}/post-actions", response_model=ReleasePlanPreview,
         tags=["Release Plan"])
def preview_release_plan_post_actions(version: str, api_key: str = Depends(get_api_key)):
    """Preview post-actions without changing Jira or Confluence."""
    try:
        version = release_plan_helpers.validate_version(version)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    missing = release_plan_helpers.missing_config(os.environ)
    if missing:
        raise HTTPException(status_code=400, detail=f"Missing configuration: {', '.join(missing)}.")
    try:
        cfg = release_plan_helpers.load_release_plan_config(os.environ)
        auth = os.getenv("JIRA_AUTH_METHOD", "Jira Server Token (Bearer)")
        email = os.getenv("JIRA_EMAIL", "")
        conf = (os.environ["CONFLUENCE_SERVER"], os.environ["CONFLUENCE_API_TOKEN"], auth, email)
        children = confluence_helpers.list_child_pages(*conf, cfg.parent_id, require_complete=True)
        if children.get("error"):
            raise ValueError(children["error"])
        target = release_plan_helpers.select_target_page(
            children["results"], release_plan_helpers.build_target_title(cfg.title_template, version), cfg.parent_id)
        page = confluence_helpers.get_confluence_page(*conf, target["id"])
        guard = release_plan_helpers.check_target_guard(page, version, cfg.label, parent_id=cfg.parent_id)
        if not guard.ok:
            raise ValueError("; ".join(guard.errors))
        issues = jira_helpers.fetch_release_issues_with_comments(
            os.environ["JIRA_SERVER"], os.environ["JIRA_API_TOKEN"], auth, email,
            release_plan_helpers.build_release_jql(version, cfg.label), require_complete=True)
        if issues.get("error"):
            raise ValueError(issues["error"])
        preview = release_plan_helpers.build_preview(
            page, issues["issues"], version, cfg.label, os.environ["JIRA_SERVER"], cfg.parent_id)
        if not preview["guard"].ok or preview["error"]:
            raise ValueError(preview["error"] or "; ".join(preview["guard"].errors))
        plan = preview["plan"]
        return ReleasePlanPreview(
            version=version, page_id=str(target["id"]), page_title=guard.title,
            page_url=target.get("url", ""), page_version=page["version"], issue_count=len(issues["issues"]),
            new_actions=[asdict(action) for action in plan.new_actions],
            already_present=[asdict(action) for action in plan.skipped])
    except Exception as exc:
        raise _internal_error(exc) from exc


class ReleaseCalendarEvent(BaseModel):
    start: date
    end: date
    type: str
    summary: str
    version: str
    description: str
    uid: str


class ReleaseCalendarEventsResponse(BaseModel):
    name: str
    timezone: str
    events: list[ReleaseCalendarEvent]
    count: int


class TargetRelease(BaseModel):
    version: str = Field(alias="Version")
    target_date: date = Field(alias="Target Date")
    comments: str = Field(alias="Comments")


class TargetReleasesResponse(BaseModel):
    releases: list[TargetRelease]
    count: int


def _read_release_calendar():
    url = os.getenv(release_calendar.ENV_ICS_URL, "").strip()
    if not url:
        raise HTTPException(status_code=400, detail="Release Calendar subscription URL is not configured.")
    try:
        text = release_calendar.fetch_ics(
            url, os.getenv("CONFLUENCE_API_TOKEN", ""), os.getenv("JIRA_AUTH_METHOD", ""),
            os.getenv("JIRA_EMAIL", ""))
        return release_calendar.parse_ics(text)
    except Exception as exc:
        raise _internal_error(exc) from exc


@app.get("/api/v1/release-calendar/events", response_model=ReleaseCalendarEventsResponse,
         tags=["Release Calendar"])
def get_release_calendar_events(start_date: Optional[date] = None, end_date: Optional[date] = None,
                                event_type: Optional[str] = None, text: Optional[str] = None,
                                api_key: str = Depends(get_api_key)):
    """Read configured calendar events overlapping an optional date range."""
    if start_date and end_date and start_date > end_date:
        raise HTTPException(status_code=422, detail="start_date must be on or before end_date.")
    calendar = _read_release_calendar()
    try:
        events = release_calendar.filter_events(
            release_calendar.events_dataframe(calendar), start_date, end_date,
            [event_type] if event_type is not None else None, text or "")
        rows = [ReleaseCalendarEvent(start=row["Start"].date(), end=row["End"].date(),
                                     type=row["Type"], summary=row["Summary"], version=row["Version"],
                                     description=row["Description"], uid=row["UID"])
                for row in events.to_dict(orient="records")]
        return ReleaseCalendarEventsResponse(name=calendar.name, timezone=calendar.timezone,
                                             events=rows, count=len(rows))
    except Exception as exc:
        raise _internal_error(exc) from exc


@app.get("/api/v1/release-calendar/next-releases", response_model=TargetReleasesResponse,
         tags=["Release Calendar"])
def get_target_next_releases(api_key: str = Depends(get_api_key)):
    """Return Sprint Review target releases from tomorrow, with deployment descriptions."""
    calendar = _read_release_calendar()
    try:
        records = release_calendar.target_next_releases(calendar).to_dict(orient="records")
        return TargetReleasesResponse(releases=records, count=len(records))
    except Exception as exc:
        raise _internal_error(exc) from exc


class SprintReviewIngestionRequest(BaseModel):
    query: str = Field(min_length=1, description="Sprint name/number or JQL query.")
    query_type: Literal["sprint", "jql"] = "sprint"
    section: Literal["overview", "outlook"] = "overview"
    issue_types: list[Literal["User Story", "Bug", "Task", "Technical Task", "Sub-task",
                              "Technical Sub-task", "Improvement"]] = Field(
        default_factory=lambda: ["User Story", "Task", "Improvement", "Bug"],
        description="Workbook issue types. An empty list selects none.")
    include_all_types: bool = False
    include_raw_status: bool = False


class SprintReviewIssue(BaseModel):
    key: str = Field(alias="Key")
    summary: str = Field(alias="Summary")
    epic: str = Field(alias="Epic")
    status: str = Field(alias="Status")
    fix_version: str = Field(alias="Fix Version")
    outlook: str = Field(alias="Outlook")
    sprint_review: bool = Field(alias="Sprint Review")
    release_notes: bool = Field(alias="Release Notes")
    assignee: str = Field(alias="Assignee")
    demo: bool = Field(alias="Demo")
    issue_type: str = Field(alias="Type")
    labels: str = Field(alias="Labels")
    raw_status: Optional[str] = Field(default=None, alias="Raw Status")


class SprintReviewIngestionResponse(BaseModel):
    section: Literal["overview", "outlook"]
    items: list[SprintReviewIssue]
    count: int


@app.post("/api/v1/sprint-review/ingest", response_model=SprintReviewIngestionResponse,
          response_model_exclude_none=True, tags=["Sprint Review"])
def ingest_sprint_review(req: SprintReviewIngestionRequest, api_key: str = Depends(get_api_key)):
    """Fetch complete Jira results as Sprint Review workbook rows without saving them."""
    query = req.query.strip()
    if not query:
        raise HTTPException(status_code=422, detail="Query cannot be blank.")
    server, token = os.getenv("JIRA_SERVER", ""), os.getenv("JIRA_API_TOKEN", "")
    if not server or not token:
        raise HTTPException(status_code=400, detail="Jira Server or Token not configured.")
    types = set(req.issue_types)
    flags = {
        "inc_all": req.include_all_types,
        "inc_story": "User Story" in types,
        "inc_bug": "Bug" in types,
        "inc_task": "Task" in types,
        "inc_tech": "Technical Task" in types,
        "inc_subtask": bool(types & {"Sub-task", "Technical Sub-task"}),
        "inc_improvement": "Improvement" in types,
    }
    try:
        df = fetch_sprint_review_dataset(
            server, token, query, is_sprint=req.query_type == "sprint",
            auth_type=os.getenv("JIRA_AUTH_METHOD", "Personal Access Token (PAT)"),
            email=os.getenv("JIRA_EMAIL", ""), only_unresolved=req.section == "outlook",
            include_raw_status=req.include_raw_status, issue_types=selected_issue_types(flags),
            include_all_types=req.include_all_types, require_complete=True)
        if not df.empty and not req.include_all_types:
            df = df[df["Type"].isin(types)]
        items = df.to_dict(orient="records")
        return SprintReviewIngestionResponse(section=req.section, items=items, count=len(items))
    except Exception as exc:
        raise _internal_error(exc) from exc


class GenerateSprintReviewPdfRequest(BaseModel):
    overview_df: list
    outlook_df: list
    primary_color: Optional[str] = "#3B82F6"
    project_name: Optional[str] = "PO Tools Enterprise"
    sprint_number: Optional[str] = "Sprint 14"
    sprint_welcome_message: Optional[str] = "Welcome to the Sprint Review session."
    sr_logo_temp_path: Optional[str] = None
    sr_cover_temp_path: Optional[str] = None
    extra_table_df: Optional[list] = None
    extra_table_title: Optional[str] = ""
    sprint_review_label_order: Optional[list] = ["Frontend_Team", "Backend_Team", "Architecture_Team"]
    custom_tables: Optional[list] = Field(default_factory=list)
    next_release_df: Optional[list[dict]] = None
    include_sprint_kpis: bool = False
    sprint_kpi_selection: list[str] = Field(default_factory=list)
    current_sprint_metrics: dict = Field(default_factory=dict)
    custom_bug_column: Optional[dict] = None

    @field_validator("current_sprint_metrics")
    @classmethod
    def parse_snapshot_capture_times(cls, metrics):
        metrics = metrics.copy()
        for source in ("sbom", "vanguard"):
            data = metrics.get(source)
            if data is None:
                continue
            if not isinstance(data, dict):
                raise ValueError(f"{source} must be an object.")
            metrics[source] = data = data.copy()
            captured = data.get("captured_at")
            if captured is None:
                continue
            if isinstance(captured, str):
                try:
                    captured = datetime.fromisoformat(captured)
                except ValueError as exc:
                    raise ValueError(f"{source}.captured_at must be an ISO 8601 timestamp.") from exc
            if not isinstance(captured, datetime):
                raise ValueError(f"{source}.captured_at must be an ISO 8601 timestamp.")
            data["captured_at"] = captured.astimezone(timezone.utc) if captured.tzinfo else captured
        return metrics

@app.post("/api/v1/sprint-review/generate-pdf", response_model=PdfResponse, tags=["Sprint Review"])
async def generate_sprint_review_pdf(req: GenerateSprintReviewPdfRequest, api_key: str = Depends(get_api_key)):
    config = req.model_dump()
    import pandas as pd
    
    overview_df = pd.DataFrame(req.overview_df) if req.overview_df else pd.DataFrame()
    outlook_df = pd.DataFrame(req.outlook_df) if req.outlook_df else pd.DataFrame()
    if req.extra_table_df:
        config["extra_table_df"] = pd.DataFrame(req.extra_table_df)
    if req.next_release_df is not None:
        config["next_release_df"] = pd.DataFrame(req.next_release_df)
    config["jira_server"] = os.getenv("JIRA_SERVER", "")
        
    config["custom_tables"] = config.get("custom_tables") or []
    if config["custom_tables"]:
        for ct in config["custom_tables"]:
            if "df" in ct and isinstance(ct["df"], list):
                ct["df"] = pd.DataFrame(ct["df"])
                
    try:
        pdf_buffer = build_sprint_review_pdf(overview_df, outlook_df, config)
        pdf_bytes = pdf_buffer.getvalue()
        pdf_base64 = base64.b64encode(pdf_bytes).decode('utf-8')
        return {"success": True, "pdf_base64": pdf_base64}
    except Exception as e:
        raise _internal_error(e) from e


class SprintReviewWorkspaceDocument(GenerateSprintReviewPdfRequest):
    """An agent-owned draft; replace the document to edit its tables and settings."""
    model_config = ConfigDict(extra="forbid")
    overview_df: list[dict] = Field(default_factory=list)
    outlook_df: list[dict] = Field(default_factory=list)

    @field_validator("overview_df", "outlook_df")
    @classmethod
    def validate_rows(cls, rows):
        required = {"Key", "Summary", "Epic", "Status", "Fix Version"}
        for row in rows:
            if required - row.keys():
                raise ValueError(f"Every row must include: {', '.join(sorted(required))}.")
            for key in required | {"Type", "Labels", "Assignee", "Outlook"}:
                if key in row and not isinstance(row[key], str):
                    raise ValueError(f"{key} must be a string.")
            for key in ("Sprint Review", "Release Notes", "Demo", "Select"):
                if key in row and not isinstance(row[key], bool):
                    raise ValueError(f"{key} must be a boolean.")
        return rows


class SprintReviewWorkspaceUpdate(BaseModel):
    revision: int = Field(ge=1)
    document: SprintReviewWorkspaceDocument


class SprintReviewWorkspaceResponse(BaseModel):
    id: str
    revision: int
    document: SprintReviewWorkspaceDocument


def _workspace_call(function, *args):
    try:
        result = function(*args)
    except agent_workspaces.WorkspaceTooLarge as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except agent_workspaces.WorkspaceConflict as exc:
        raise HTTPException(status_code=409, detail="Workspace revision changed; reload before editing.") from exc
    except (OSError, sqlite3.Error, ValueError, TypeError) as exc:
        raise _internal_error(exc) from exc
    if result is None or result is False:
        raise HTTPException(status_code=404, detail="Workspace not found.")
    return result


@app.post("/api/v1/sprint-review/workspaces", status_code=201, response_model=SprintReviewWorkspaceResponse,
          responses={413: {"description": "Workspace exceeds 10 MiB."}}, tags=["Sprint Review"])
def create_sprint_review_workspace(document: SprintReviewWorkspaceDocument, api_key: str = Depends(get_api_key)):
    """Create an independent draft; no UI workspace or external system is modified."""
    return _workspace_call(agent_workspaces.create, document.model_dump(mode="json"))


@app.get("/api/v1/sprint-review/workspaces/{workspace_id}", response_model=SprintReviewWorkspaceResponse,
         responses={404: {"description": "Workspace not found."}}, tags=["Sprint Review"])
def get_sprint_review_workspace(workspace_id: str, api_key: str = Depends(get_api_key)):
    return _workspace_call(agent_workspaces.get, workspace_id)


@app.put("/api/v1/sprint-review/workspaces/{workspace_id}", response_model=SprintReviewWorkspaceResponse,
         responses={404: {"description": "Workspace not found."},
                    409: {"description": "Revision conflict; reload the workspace."},
                    413: {"description": "Workspace exceeds 10 MiB."}}, tags=["Sprint Review"])
def update_sprint_review_workspace(workspace_id: str, update: SprintReviewWorkspaceUpdate,
                                   api_key: str = Depends(get_api_key)):
    """Replace a draft only if its revision still matches."""
    return _workspace_call(agent_workspaces.update, workspace_id, update.revision,
                           update.document.model_dump(mode="json"))


@app.delete("/api/v1/sprint-review/workspaces/{workspace_id}", status_code=204,
            responses={404: {"description": "Workspace not found."},
                       409: {"description": "Revision conflict; reload the workspace."}}, tags=["Sprint Review"])
def delete_sprint_review_workspace(workspace_id: str, revision: int, api_key: str = Depends(get_api_key)):
    _workspace_call(agent_workspaces.delete, workspace_id, revision)


@app.post("/api/v1/sprint-review/workspaces/{workspace_id}/generate-pdf", response_model=PdfResponse,
          responses={404: {"description": "Workspace not found."}}, tags=["Sprint Review"])
async def generate_sprint_review_workspace_pdf(workspace_id: str, api_key: str = Depends(get_api_key)):
    workspace = _workspace_call(agent_workspaces.get, workspace_id)
    document = SprintReviewWorkspaceDocument.model_validate(workspace["document"])
    request = document.model_dump()
    for section in ("overview_df", "outlook_df"):
        request[section] = [row for row in request[section] if row.get("Sprint Review", True)]
    return await generate_sprint_review_pdf(GenerateSprintReviewPdfRequest.model_validate(request), api_key)


class PublishSprintReviewRequest(BaseModel):
    pdf_base64: str
    filename: str
    space_key: str
    page_title: str

async def _publish_sprint_review(req: PublishSprintReviewRequest):
    conf_server = os.getenv("CONFLUENCE_SERVER", "")
    conf_token = os.getenv("CONFLUENCE_API_TOKEN", "")
    jira_auth_method = os.getenv("JIRA_AUTH_METHOD", "Personal Access Token (Bearer PAT)")
    jira_email = os.getenv("JIRA_EMAIL", "")
    
    if not conf_server or not conf_token:
        raise HTTPException(status_code=400, detail="Confluence credentials missing.")
        
    try:
        pdf_bytes = base64.b64decode(req.pdf_base64)
        page_url = upload_pdf_to_confluence(
            server_url=conf_server,
            auth_type=jira_auth_method,
            token=conf_token,
            email=jira_email,
            space_key=req.space_key,
            page_title=req.page_title,
            pdf_bytes=pdf_bytes,
            filename=req.filename
        )
        return {"success": True, "page_url": page_url}
    except Exception as e:
        raise _internal_error(e) from e

from utils.quarterly_planner_helpers import (
    build_delivery_roadmap_slide_pdf,
    build_quarterly_progress_slide_pdf,
    build_quarterly_progress_pptx,
    build_quarterly_plan_pdf,
    get_quarterly_team_label,
    prepare_quarterly_progress_for_presentation,
    quarterly_team_labels,
)
from utils.quarterly_jira import fetch_backlog as fetch_quarterly_agent_backlog, fetch_progress as fetch_quarterly_agent_progress
import pandas as pd


class QuarterlyBacklogRequest(BaseModel):
    project: str = Field(default="", description="Jira project key; empty searches all accessible projects.")
    committed_label: str = Field(min_length=1, description="Required committed Epic label.")
    quarter_label: str = Field(min_length=1, description="Required quarter label.")


class QuarterlyBacklogItem(BaseModel):
    key: str = Field(alias="Key")
    summary: str = Field(alias="Summary")
    status: str = Field(alias="Status")
    labels: str = Field(alias="Labels")
    description: str = Field(alias="Description")
    start_date: str = Field(alias="Start Date")
    due_date: str = Field(alias="Due Date")


class QuarterlyBacklogResponse(BaseModel):
    items: list[QuarterlyBacklogItem]
    count: int


class QuarterlyProgressRequest(BaseModel):
    project: str = Field(default="", description="Jira project key; empty searches all accessible projects.")
    committed_label: str = Field(min_length=1, description="Required committed Epic label.")
    quarter_label: str = Field(min_length=1, description="Required quarter label.")
    team_labels: Optional[list[str]] = Field(
        default=None, description="Team labels in priority order; omit to use configured TEAM_LABELS.")


class QuarterlyProgressItem(BaseModel):
    parent_link: str = Field(alias="Parent Link")
    key: str = Field(alias="Key")
    summary: str = Field(alias="Summary")
    completion: str = Field(alias="Completion")
    closed: int = Field(alias="Closed / Resolved")
    todo: int = Field(alias="To Do")
    in_progress: int = Field(alias="In progress")
    epic: str = Field(alias="Epic")
    status: str = Field(alias="Status")
    fix_version: str = Field(alias="Fix Version")
    assignee: str = Field(alias="Assignee")
    labels: str = Field(alias="Labels")
    presentation_update: str = Field(alias="Presentation update")
    include_in_delivery_roadmap: bool = Field(alias="Include in delivery roadmap")
    release_version: str = Field(alias="Release version")
    delivery_month: str = Field(alias="Delivery month")
    delivery_timing: str = Field(alias="Delivery timing")
    team: str = Field(alias="Team")


class QuarterlyProgressResponse(BaseModel):
    items: list[QuarterlyProgressItem]
    count: int


@app.post("/api/v1/quarterly-planner/ingest", response_model=QuarterlyBacklogResponse, tags=["Quarterly Planner"])
def ingest_quarterly_backlog(req: QuarterlyBacklogRequest, api_key: str = Depends(get_api_key)):
    """Fetch committed quarterly Epics from Jira without modifying the UI workspace.

    Both labels are required; project may be empty to search all accessible projects.
    Results are paginated up to 10,000 issues; incomplete reads fail. Dates are Jira
    values, not the planning dates calculated from the UI's sprint calendar.
    """
    committed, quarter = req.committed_label.strip(), req.quarter_label.strip()
    if not committed or not quarter:
        raise HTTPException(status_code=422, detail="Both labels must be non-empty.")
    server, token = os.getenv("JIRA_SERVER", ""), os.getenv("JIRA_API_TOKEN", "")
    if not server or not token:
        raise HTTPException(status_code=400, detail="Jira Server or Token not configured.")
    try:
        items = fetch_quarterly_agent_backlog(server, token, os.getenv("JIRA_AUTH_METHOD", ""),
                                             os.getenv("JIRA_EMAIL", ""), req.project.strip(), committed, quarter)
        return QuarterlyBacklogResponse(items=items, count=len(items))
    except Exception as exc:
        raise _internal_error(exc) from exc


@app.post("/api/v1/quarterly-progress/ingest", response_model=QuarterlyProgressResponse,
          tags=["Quarterly Progress"])
def ingest_quarterly_progress(req: QuarterlyProgressRequest, api_key: str = Depends(get_api_key)):
    """Read Quarterly Progress without modifying the UI workspace.

    Calculates completion and child status counts using the UI's Epic Link rules.
    Presentation updates and roadmap selections start empty. All Jira searches are
    strictly paginated; a failed child or Parent Link lookup fails the request.
    """
    committed, quarter = req.committed_label.strip(), req.quarter_label.strip()
    if not committed or not quarter:
        raise HTTPException(status_code=422, detail="Both labels must be non-empty.")
    server, token = os.getenv("JIRA_SERVER", ""), os.getenv("JIRA_API_TOKEN", "")
    if not server or not token:
        raise HTTPException(status_code=400, detail="Jira Server or Token not configured.")
    try:
        items = fetch_quarterly_agent_progress(server, token, os.getenv("JIRA_AUTH_METHOD", ""),
                                              os.getenv("JIRA_EMAIL", ""), req.project.strip(), committed, quarter,
                                              req.team_labels)
        return QuarterlyProgressResponse(items=items, count=len(items))
    except Exception as exc:
        raise _internal_error(exc) from exc


class QuarterlyProgressWorkspaceItem(QuarterlyProgressItem):
    model_config = ConfigDict(extra="forbid", strict=True)
    closed: int = Field(alias="Closed / Resolved", ge=0)
    todo: int = Field(alias="To Do", ge=0)
    in_progress: int = Field(alias="In progress", ge=0)


class QuarterlyProgressWorkspaceDocument(BaseModel):
    """A separate agent draft; Team is derived from Labels and team_labels."""
    model_config = ConfigDict(extra="forbid", strict=True)
    items: list[QuarterlyProgressWorkspaceItem] = Field(default_factory=list)
    team_labels: list[str] = Field(default_factory=quarterly_team_labels)
    title: str = "Committed Epics Q3 - Status"
    subtitle: str = "Detail overview of Epics Progress for Q3"
    primary_color: str = Field(default="#0B2756", pattern=r"^#[0-9a-fA-F]{6}$")
    by_initiative: bool = False
    template: Literal["auto", "builtin"] = "auto"

    @model_validator(mode="after")
    def validate_items(self):
        keys = [item.key.strip() for item in self.items]
        if any(not key for key in keys) or len(set(keys)) != len(keys):
            raise ValueError("Epic keys must be non-empty and unique.")
        for item in self.items:
            item.team = get_quarterly_team_label(item.labels, self.team_labels)
        return self


class QuarterlyProgressWorkspaceUpdate(BaseModel):
    revision: int = Field(ge=1)
    document: QuarterlyProgressWorkspaceDocument


class QuarterlyProgressWorkspaceResponse(BaseModel):
    id: str
    revision: int
    document: QuarterlyProgressWorkspaceDocument


QUARTERLY_WORKSPACE_KIND = "quarterly_progress"


@app.post("/api/v1/quarterly-progress/workspaces", status_code=201,
          response_model=QuarterlyProgressWorkspaceResponse,
          responses={413: {"description": "Workspace exceeds 10 MiB."}}, tags=["Quarterly Progress"])
def create_quarterly_progress_workspace(document: QuarterlyProgressWorkspaceDocument,
                                        api_key: str = Depends(get_api_key)):
    """Create an independent draft; does not modify Jira or the UI."""
    return _workspace_call(agent_workspaces.create, document.model_dump(mode="json", by_alias=True),
                           QUARTERLY_WORKSPACE_KIND)


@app.get("/api/v1/quarterly-progress/workspaces/{workspace_id}", response_model=QuarterlyProgressWorkspaceResponse,
         responses={404: {"description": "Workspace not found."}}, tags=["Quarterly Progress"])
def get_quarterly_progress_workspace(workspace_id: str, api_key: str = Depends(get_api_key)):
    return _workspace_call(agent_workspaces.get, workspace_id, QUARTERLY_WORKSPACE_KIND)


@app.put("/api/v1/quarterly-progress/workspaces/{workspace_id}", response_model=QuarterlyProgressWorkspaceResponse,
         responses={404: {"description": "Workspace not found."}, 409: {"description": "Revision conflict."},
                    413: {"description": "Workspace exceeds 10 MiB."}}, tags=["Quarterly Progress"])
def update_quarterly_progress_workspace(workspace_id: str, update: QuarterlyProgressWorkspaceUpdate,
                                        api_key: str = Depends(get_api_key)):
    """Replace the document only if its revision matches."""
    return _workspace_call(agent_workspaces.update, workspace_id, update.revision,
                           update.document.model_dump(mode="json", by_alias=True), QUARTERLY_WORKSPACE_KIND)


@app.delete("/api/v1/quarterly-progress/workspaces/{workspace_id}", status_code=204,
            responses={404: {"description": "Workspace not found."}, 409: {"description": "Revision conflict."}},
            tags=["Quarterly Progress"])
def delete_quarterly_progress_workspace(workspace_id: str, revision: int, api_key: str = Depends(get_api_key)):
    _workspace_call(agent_workspaces.delete, workspace_id, revision, QUARTERLY_WORKSPACE_KIND)


def _quarterly_report(workspace_id, file_type):
    workspace = _workspace_call(agent_workspaces.get, workspace_id, QUARTERLY_WORKSPACE_KIND)
    document = QuarterlyProgressWorkspaceDocument.model_validate(workspace["document"])
    if not document.items:
        raise HTTPException(status_code=422, detail="Add at least one Epic before generating a report.")
    try:
        rows = [item.model_dump(by_alias=True) for item in document.items]
        report = prepare_quarterly_progress_for_presentation(pd.DataFrame(rows), document.team_labels)
        title = document.title.strip() or "Quarterly Epic Progress"
        template = "auto" if document.template == "auto" else None
        kwargs = {"by_initiative": document.by_initiative, "template_path": template,
                  "jira_server": os.getenv("JIRA_SERVER", ""), "team_labels": document.team_labels}
        if file_type == "pdf":
            data = build_quarterly_progress_slide_pdf(report, title, document.primary_color,
                                                       document.subtitle.strip(), **kwargs)
            return {"success": True, "pdf_base64": base64.b64encode(data).decode("ascii")}
        data = build_quarterly_progress_pptx(report, None, title, document.subtitle.strip(), "", "",
                                             document.primary_color, **kwargs)
        return {"success": True, "pptx_base64": base64.b64encode(data).decode("ascii")}
    except Exception as exc:
        raise _internal_error(exc) from exc


@app.post("/api/v1/quarterly-progress/workspaces/{workspace_id}/generate-pdf", response_model=PdfResponse,
          responses={404: {"description": "Workspace not found."}}, tags=["Quarterly Progress"])
def generate_quarterly_workspace_pdf(workspace_id: str, api_key: str = Depends(get_api_key)):
    """Generate the PDF from the saved revision without changing the draft."""
    return _quarterly_report(workspace_id, "pdf")


@app.post("/api/v1/quarterly-progress/workspaces/{workspace_id}/generate-pptx", response_model=PptxResponse,
          responses={404: {"description": "Workspace not found."}}, tags=["Quarterly Progress"])
def generate_quarterly_workspace_pptx(workspace_id: str, api_key: str = Depends(get_api_key)):
    """Generate an editable PowerPoint report from the saved revision."""
    return _quarterly_report(workspace_id, "pptx")


class GenerateRoadmapPdfRequest(BaseModel):
    roadmap_df: list
    title: str
    primary_color: Optional[str] = "#3B82F6"

@app.post("/api/v1/quarterly-planner/generate-roadmap-pdf", response_model=PdfResponse, tags=["Quarterly Planner"])
async def generate_roadmap_pdf(req: GenerateRoadmapPdfRequest, api_key: str = Depends(get_api_key)):
    try:
        df = pd.DataFrame(req.roadmap_df) if req.roadmap_df else pd.DataFrame()
        pdf_bytes = build_delivery_roadmap_slide_pdf(df, req.title, req.primary_color)
        pdf_base64 = base64.b64encode(pdf_bytes).decode('utf-8')
        return {"success": True, "pdf_base64": pdf_base64}
    except Exception as e:
        raise _internal_error(e) from e

class GenerateProgressPdfRequest(BaseModel):
    progress_df: list
    title: str
    primary_color: Optional[str] = "#3B82F6"

@app.post("/api/v1/quarterly-planner/generate-progress-pdf", response_model=PdfResponse, tags=["Quarterly Planner"])
async def generate_progress_pdf(req: GenerateProgressPdfRequest, api_key: str = Depends(get_api_key)):
    try:
        df = pd.DataFrame(req.progress_df) if req.progress_df else pd.DataFrame()
        pdf_bytes = build_quarterly_progress_slide_pdf(df, req.title, req.primary_color)
        pdf_base64 = base64.b64encode(pdf_bytes).decode('utf-8')
        return {"success": True, "pdf_base64": pdf_base64}
    except Exception as e:
        raise _internal_error(e) from e

class GenerateProgressPptxRequest(BaseModel):
    progress_df: list
    roadmap_df: list
    progress_title: str
    progress_subtitle: str
    roadmap_title: str
    roadmap_subtitle: str
    primary_color: Optional[str] = "#3B82F6"

@app.post("/api/v1/quarterly-planner/generate-progress-pptx", response_model=PptxResponse, tags=["Quarterly Planner"])
async def generate_progress_pptx(req: GenerateProgressPptxRequest, api_key: str = Depends(get_api_key)):
    try:
        prog_df = pd.DataFrame(req.progress_df) if req.progress_df else pd.DataFrame()
        road_df = pd.DataFrame(req.roadmap_df) if req.roadmap_df else pd.DataFrame()
        pptx_bytes = build_quarterly_progress_pptx(prog_df, road_df, req.progress_title, req.progress_subtitle, req.roadmap_title, req.roadmap_subtitle, req.primary_color)
        pptx_base64 = base64.b64encode(pptx_bytes).decode('utf-8')
        return {"success": True, "pptx_base64": pptx_base64}
    except Exception as e:
        raise _internal_error(e) from e

class GeneratePlanPdfRequest(BaseModel):
    plan_df: list
    primary_color: Optional[str] = "#3B82F6"

@app.post("/api/v1/quarterly-planner/generate-plan-pdf", response_model=PdfResponse, tags=["Quarterly Planner"])
async def generate_plan_pdf(req: GeneratePlanPdfRequest, api_key: str = Depends(get_api_key)):
    try:
        df = pd.DataFrame(req.plan_df) if req.plan_df else pd.DataFrame()
        pdf_bytes = build_quarterly_plan_pdf(df, req.primary_color)
        pdf_base64 = base64.b64encode(pdf_bytes).decode('utf-8')
        return {"success": True, "pdf_base64": pdf_base64}
    except Exception as e:
        raise _internal_error(e) from e

from utils.jira_helpers import search_jira_issues
from utils.confluence_helpers import search_confluence_pages

class SearchJiraRequest(BaseModel):
    jql: Optional[str] = None
    query: Optional[str] = None

@app.post("/api/v1/search/jira", tags=["Search"], operation_id="search_jira_api_v1_search_jira_post")
async def search_jira_api(req: SearchJiraRequest, api_key: str = Depends(get_api_key)):
    jira_server = os.getenv("JIRA_SERVER", "")
    jira_token = os.getenv("JIRA_API_TOKEN", "")
    jira_auth_method = os.getenv("JIRA_AUTH_METHOD", "Personal Access Token (Bearer PAT)")
    jira_email = os.getenv("JIRA_EMAIL", "")
    project_key = os.getenv("AI_ISSUE_PROJECT_KEY") or os.getenv("JIRA_PROJECT_KEY") or os.getenv("PROJECT_NAME")

    if not jira_server or not jira_token:
        raise HTTPException(status_code=400, detail="Jira Server or Token not configured.")

    jql = req.jql or req.query
    if not jql:
        raise HTTPException(status_code=400, detail="Missing jql or query parameter")
        
    jql = build_search_query(req.jql or req.query, project_key, "project")

    res = search_jira_issues(jira_server, jira_token, jira_auth_method, jira_email, jql)
    if "error" in res and "400" in res["error"]:
        # JQL error (e.g. invalid status), try a pure text fallback
        fallback = build_search_query(req.jql or req.query, project_key, "project")
        res_fallback = search_jira_issues(jira_server, jira_token, jira_auth_method, jira_email, fallback)
        if "error" not in res_fallback:
            res = res_fallback

    if "error" in res:
        raise _internal_error(res["error"])
    return res

class SearchConfluenceRequest(BaseModel):
    cql: Optional[str] = None
    query: Optional[str] = None

@app.post("/api/v1/search/confluence", tags=["Search"], operation_id="search_confluence_api_v1_search_confluence_post")
async def search_confluence_api(req: SearchConfluenceRequest, api_key: str = Depends(get_api_key)):
    conf_server = os.getenv("CONFLUENCE_SERVER", "")
    conf_token = os.getenv("CONFLUENCE_API_TOKEN", "")
    auth_method = os.getenv("JIRA_AUTH_METHOD", "Personal Access Token (Bearer PAT)")
    email = os.getenv("JIRA_EMAIL", "")
    space_key = os.getenv("CONFLUENCE_SPACE", "")

    if not conf_server or not conf_token:
        raise HTTPException(status_code=400, detail="Confluence Server or Token not configured.")

    cql = req.cql or req.query
    if not cql:
        raise HTTPException(status_code=400, detail="Missing cql or query parameter")
        
    cql = build_search_query(req.cql or req.query, space_key, "space")

    res = search_confluence_pages(conf_server, conf_token, auth_method, email, cql)
    if "error" in res:
        raise _internal_error(res["error"])
    return res


class ApprovalResponse(BaseModel):
    id: str
    action: str
    status: Literal["pending", "executing", "completed", "failed", "rejected", "expired"]
    created_at: float
    expires_at: float
    result: Optional[dict] = None
    error: Optional[str] = None


def _request_approval(action, req, target_key, token_key):
    target = os.getenv(target_key, "").strip()
    if not target or not os.getenv(token_key, ""):
        raise HTTPException(status_code=400, detail=f"{target_key} or its credentials are not configured.")
    payload = req.model_dump()
    if "pdf_base64" in payload:
        if len(payload["pdf_base64"].encode("utf-8")) > agent_approvals.MAX_PAYLOAD_BYTES:
            raise HTTPException(status_code=413, detail="Approval request exceeds the 10 MiB limit.")
        try:
            data = base64.b64decode(payload["pdf_base64"], validate=True)
        except (ValueError, TypeError) as exc:
            raise HTTPException(status_code=422, detail="Invalid base64 PDF.") from exc
        if not data.startswith(b"%PDF-"):
            raise HTTPException(status_code=422, detail="The uploaded document is not a PDF.")
    try:
        return agent_approvals.submit(action, {"target": target, "request": payload})
    except ValueError as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except (OSError, sqlite3.Error) as exc:
        raise _internal_error(exc) from exc


APPROVAL_RESPONSES = {
    400: {"description": "Target server or credentials are not configured."},
    413: {"description": "Approval request exceeds 10 MiB."},
}


@app.post("/api/v1/create-jira-issue", response_model=ApprovalResponse, status_code=202,
          response_description="Queued for human approval; no external write has been confirmed.",
          responses=APPROVAL_RESPONSES, tags=["AI Issue Creator"])
def create_jira_issue_endpoint(req: CreateJiraIssueRequest, api_key: str = Depends(get_api_key)):
    """Queue issue creation for host approval; poll /api/v1/approvals/{id}."""
    return _request_approval("create_jira_issue", req, "JIRA_SERVER", "JIRA_API_TOKEN")


@app.post("/api/v1/kpis/publish", response_model=ApprovalResponse, status_code=202,
          response_description="Queued for human approval; no external write has been confirmed.",
          responses=APPROVAL_RESPONSES, tags=["Sprint KPIs"])
def publish_kpis(req: PublishKPIsRequest, api_key: str = Depends(get_api_key)):
    """Queue Confluence publication for host approval."""
    return _request_approval("publish_kpis", req, "CONFLUENCE_SERVER", "CONFLUENCE_API_TOKEN")


@app.post("/api/v1/release-notes/publish", response_model=ApprovalResponse, status_code=202,
          response_description="Queued for human approval; no external write has been confirmed.",
          responses=APPROVAL_RESPONSES, tags=["Release Notes"])
def publish_release_notes(req: PublishReleaseNotesRequest, api_key: str = Depends(get_api_key)):
    """Queue release note publication for host approval."""
    return _request_approval("publish_release_notes", req, "CONFLUENCE_SERVER", "CONFLUENCE_API_TOKEN")


@app.post("/api/v1/sprint-review/publish", response_model=ApprovalResponse, status_code=202,
          response_description="Queued for human approval; no external write has been confirmed.",
          responses=APPROVAL_RESPONSES, tags=["Sprint Review"])
def publish_sprint_review(req: PublishSprintReviewRequest, api_key: str = Depends(get_api_key)):
    """Queue Sprint Review publication for host approval."""
    return _request_approval("publish_sprint_review", req, "CONFLUENCE_SERVER", "CONFLUENCE_API_TOKEN")


@app.get("/api/v1/approvals/{request_id}", response_model=ApprovalResponse,
         responses={404: {"description": "Approval request not found."}}, tags=["Agent approvals"])
def approval_status(request_id: str, api_key: str = Depends(get_api_key)):
    """Check a request without exposing its contents."""
    try:
        approval = agent_approvals.get(request_id)
    except (OSError, sqlite3.Error) as exc:
        raise _internal_error(exc) from exc
    if approval is None:
        raise HTTPException(status_code=404, detail="Approval request not found.")
    return approval


async def execute_approved_action(action, payload):
    """Execute a claimed request from the host UI, never directly from an API route."""
    operations = {
        "create_jira_issue": ("JIRA_SERVER", CreateJiraIssueRequest, _create_jira_issue),
        "publish_kpis": ("CONFLUENCE_SERVER", PublishKPIsRequest, _publish_kpis),
        "publish_release_notes": ("CONFLUENCE_SERVER", PublishReleaseNotesRequest, _publish_release_notes),
        "publish_sprint_review": ("CONFLUENCE_SERVER", PublishSprintReviewRequest, _publish_sprint_review),
    }
    if action not in operations:
        raise ValueError("Unknown approval action.")
    target_key, model, execute = operations[action]
    if os.getenv(target_key, "").strip() != payload["target"]:
        raise ValueError("Target server changed after the request was submitted.")
    response = await execute(model.model_validate(payload["request"]))
    return response.model_dump() if isinstance(response, BaseModel) else response
