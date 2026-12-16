# PO Tools agent API

This guide covers the built-in agent and external agents running on the same machine as PO Tools.
The API does **not** yet provide every UI capability.

## Deployment boundary

**Do not expose the API publicly or to untrusted users or agents.** The supported boundary is
loopback on a trusted host: all processes running as the same OS user are trusted. A shared
`API_KEY` authenticates callers but does not provide per-agent identity, authorization, or
workspace isolation. The API can read local files for PDF branding, access configured
integrations and queue external writes. Do not treat it as a sandbox.

The approval UI uses a separate password, but request-header-based remote classification can be
spoofed; anyone with that password could potentially approve remotely. Protect the Streamlit
interface and the host, and restrict access to secrets, logs and `data/`. The API alone is not
ready for a multi-user, network-accessible production deployment.

## Start and authenticate

1. Follow the [installation and configuration instructions](README.md). Configure Jira,
   Confluence and optional integrations for the operations you need. Set a long random `API_KEY`
   in `.env`; do not commit it or put it in prompts, source code, examples or logs.
2. To approve writes, set `AGENT_APPROVAL_PASSWORD` to a separate random secret of at least
   32 characters, different from `API_KEY` and `REMOTE_ACCESS_PASSWORD`. Without it the approval
   UI is disabled, although requests can still be queued.
3. From the project directory start `uvicorn api:app --host 127.0.0.1 --port 8000` and start
   `streamlit run app.py` separately. Binding to loopback is essential.
4. Open [Swagger UI](http://127.0.0.1:8000/docs), choose **Authorize**, and enter the API key.
   The live schema is at `http://127.0.0.1:8000/openapi.json` (OpenAPI 3.1);
   [`openapi_copilot.json`](openapi_copilot.json) is the OpenAPI 3.0 contract consumed by
   the built-in agent. `/docs` and `/openapi.json` are not themselves API-key protected,
   so do not expose the server. All `/api/v1` operations require `X-API-Key`.

For an external agent, send the header on each request. The following examples assume `API_KEY`
is already in the client's environment and the same value is configured on the server:

```bash
curl --fail-with-body --silent --show-error \
  -H "X-API-Key: $API_KEY" \
  http://127.0.0.1:8000/api/v1/release-calendar/next-releases
```

```bash
curl --fail-with-body --silent --show-error \
  -H "X-API-Key: $API_KEY" -H "Content-Type: application/json" \
  -d '{"query":"Sprint 42","section":"overview"}' \
  http://127.0.0.1:8000/api/v1/sprint-review/ingest
```

Use synthetic sprint names or values appropriate to your Jira instance. Avoid exposing shell
history, process arguments, terminal output or requests containing credentials or sensitive data.
Consult Swagger for the complete request and response schemas.

## Available capabilities

| Area | Operations and limitations |
| --- | --- |
| Search | `POST /api/v1/search/jira` and `/api/v1/search/confluence` accept text or JQL/CQL. Searches apply configured project/space scoping and return up to 30 results; they are not complete paginated exports. |
| AI issue creator | `POST /api/v1/generate-issue` uses the configured Ollama service. `POST /api/v1/create-jira-issue` queues creation for approval. |
| Sprint KPIs | `POST /api/v1/kpis/snapshot` returns typed metrics and warnings; `/api/v1/kpis/calculate` provides the older response. `/api/v1/kpis/publish` queues publication. SBOM and Vanguard snapshots are current, not historical. |
| Sprint Review | `POST /api/v1/sprint-review/ingest` returns Jira workbook rows. Create, read, replace and delete isolated drafts under `/api/v1/sprint-review/workspaces`; generate a PDF from a draft or use `/api/v1/sprint-review/generate-pdf`. `/api/v1/sprint-review/publish` queues publication. |
| Release Notes | `POST /api/v1/release-notes/prepare`, `/generate-pdf` and `/publish`; the last operation queues publication. |
| Release Calendar | `GET /api/v1/release-calendar/events` and `/next-releases` fetch the configured calendar; they do not use the UI cache. |
| Release Plan | `GET /api/v1/release-plan/{version}/readiness` evaluates the shared rules. `/post-actions` is a read-only preview; API publication is not available. |
| Quarterly Planner | `POST /api/v1/quarterly-planner/ingest` reads committed Jira Epics by project and two required labels. It returns raw Jira target dates, not the UI's calculated planning dates, and does not change the UI workspace. `/generate-roadmap-pdf`, `/generate-progress-pdf`, `/generate-progress-pptx` and `/generate-plan-pdf` generate documents from supplied rows. Editing workflows are not yet equivalent to the UI. |
| Quarterly Progress | `POST /api/v1/quarterly-progress/ingest` reads committed Epics and their Epic Link children, computes completion and counts using the UI rules, resolves Parent Links and prepares presentation rows. Optional `team_labels` overrides `TEAM_LABELS`. It does not load or edit the UI workspace; presentation updates and roadmap selections start empty. Jira read failures, unresolvable links and incomplete pagination fail the request. Separate draft and report operations are described below. |
| Approvals | `GET /api/v1/approvals/{request_id}` reads status and result without returning the queued payload. |
| API status | `GET /api/v1/status` verifies the API key and reports whether the approval password is configured. It does not check integration connectivity, storage or write execution. |

In the table, abbreviated paths following a full prefix use that same prefix. Generated documents
are returned as JSON `pdf_base64` or `pptx_base64`; external clients decode the base64. Only the
built-in agent converts these fields into session-local `artifact:<id>` references. Those
references are not accepted directly by the HTTP API.

## Sprint Review workflow

1. Call `/api/v1/sprint-review/ingest` for `overview` and, if needed, `outlook`. Sprint queries
   use names or numbers; `query_type: "jql"` accepts a JQL query. The API rejects known incomplete
   paginated results rather than returning them as complete.
2. Create a draft with `POST /api/v1/sprint-review/workspaces` and `{}`. Save its `id` and
   `revision`. Put the returned rows in `document.overview_df` or `document.outlook_df`, adjust
   settings and optionally use metrics from `/api/v1/kpis/snapshot`.
3. Replace the draft with `PUT /api/v1/sprint-review/workspaces/{id}` and
   `{"revision": <current revision>, "document": <complete document>}`. On 409, reload and
   reconcile; do not overwrite another edit. Deletion also requires the current `revision` query
   parameter. Each draft is limited to 10 MiB.
4. Generate with `POST /api/v1/sprint-review/workspaces/{id}/generate-pdf`. Rows with
   `Sprint Review: false` are excluded. Review the decoded document before requesting publication.
   Drafts are separate from the UI workbook and persist in `data/agent_workspaces.sqlite3`
   by default; anyone with the shared key and ID can access them.

The built-in agent keeps generated artifacts only for the current Streamlit session, with a
20 MiB per-artifact limit; download them before the session ends. Publication requests have a
separate 10 MiB total payload limit, including base64 overhead.

## Quarterly Progress workflow

1. Call `/api/v1/quarterly-progress/ingest` with `committed_label`, `quarter_label` and optional
   `project` and `team_labels`. Review its `items`; an empty result has no Epics to report.
2. Create a separate draft using `POST /api/v1/quarterly-progress/workspaces` with `items` from
   ingestion. Set `team_labels` to the same selection when overriding the default; otherwise it
   is captured from `TEAM_LABELS` when the draft is created. Keep the returned `id` and `revision`.
3. Read with `GET /api/v1/quarterly-progress/workspaces/{id}`, edit the complete document and
   replace it via `PUT` with `{"revision": <current revision>, "document": <document>}`.
   Edit or remove rows for the report; changes do not update Jira. Team is derived from each
   row's Labels and the document's team labels. A 409 means the revision is stale; reload and
   reconcile. Delete the draft with `DELETE` on the same path and `revision` query parameter.
4. Generate the saved report with `POST` to the draft's `/generate-pdf` or `/generate-pptx`.
   Set `title`, `subtitle`, `primary_color`, `by_initiative`, and `template` (`auto` or
   `builtin`) in the document. These exports contain the progress report, not a roadmap slide.
   Exporting an empty draft returns 422.

Quarterly drafts persist in the same local `data/agent_workspaces.sqlite3` database as Sprint
Review drafts but are separate by type and do not modify the UI workspace. Each is limited to
10 MiB. The shared API key and a known ID grant access; this is not per-agent authorization.

## Approvals and error handling

`POST /api/v1/create-jira-issue`, `/api/v1/kpis/publish`,
`/api/v1/release-notes/publish` and `/api/v1/sprint-review/publish` return **202** with an
approval ID. This is a queued request, **not** a successful external write. A human must unlock
**Configuration → Agent write approvals**, inspect the request and any attached PDF, and approve
or reject it. Poll `GET /api/v1/approvals/{id}` with the API key.

Statuses are `pending`, `executing`, `completed`, `failed`, `rejected` and `expired`. Pending
requests expire after 30 minutes. If a request fails or remains `executing` after an interruption,
the external write may already have happened: inspect Jira or Confluence before resubmitting.
Do not automatically retry ambiguous writes. The queue lives in `data/agent_approvals.sqlite3`
by default and contains pending request content; configure backups and access accordingly.

Missing or invalid credentials yield 401/403; invalid inputs normally yield 422, missing
configuration 400, oversized payloads 413, and stale workspace revisions 409. An internal
failure returns a generic 500, sometimes with a reference ID for protected server logs.
Warnings and partial/incomplete flags must not be interpreted as successful complete results.

For readiness, the typed version selects the Confluence page; sandbox mapping can select a
different Jira source version. The default Not release relevant query covers issues updated in
the last 90 days. `include_not_relevant=false` or a missing freeze date sets
`evaluation_complete=false`; do not rely on the semaphore alone. `freeze_date=YYYY-MM-DD` is
used only when the page has no date. A missing or inaccessible page and incomplete upstream
reads fail rather than returning a partial assessment.

## Before any broader production rollout

This repository does not establish a production-ready public agent service. Define the intended
trust boundary and complete a security review and threat model; add authenticated transport,
individual identities and authorization, trusted-proxy controls, request/resource limits and
auditing before exposing the service. Establish secret rotation, protected storage and backups,
retention, monitoring, recovery for interrupted approvals, and an incident response process.
Validate integration behavior against the intended Jira and Confluence environments and define
deployment and rollback procedures. Remaining UI workflows and some older response schemas still
need parity work; the OpenAPI contract alone does not establish production readiness.
