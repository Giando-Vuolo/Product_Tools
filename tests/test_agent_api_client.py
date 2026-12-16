import base64
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient
from streamlit.testing.v1 import AppTest

from test_api import api
from utils import agent_approvals
from utils.agent_api_client import build_tools, dispatch_tool


@pytest.fixture
def spec_tools():
    spec = json.loads((Path(__file__).resolve().parents[1] / "openapi_copilot.json").read_text())
    return build_tools(spec)


def _name(dispatch, method, path):
    return next(name for name, operation in dispatch.items()
                if operation["method"] == method and operation["path"] == path)


def test_tool_schemas_preserve_arrays_and_path_parameters(spec_tools):
    tools, dispatch = spec_tools
    workspace = _name(dispatch, "put", "/api/v1/sprint-review/workspaces/{workspace_id}")
    params = next(tool["function"]["parameters"] for tool in tools if tool["function"]["name"] == workspace)
    assert "workspace_id" in params["required"]
    assert params["properties"]["document"]["properties"]["overview_df"]["items"]["type"] == "object"
    status = _name(dispatch, "get", "/api/v1/approvals/{request_id}")
    approval_params = next(tool["function"]["parameters"] for tool in tools if tool["function"]["name"] == status)
    assert "request_id" in approval_params["required"]
    delete = _name(dispatch, "delete", "/api/v1/sprint-review/workspaces/{workspace_id}")
    delete_params = next(tool["function"]["parameters"] for tool in tools if tool["function"]["name"] == delete)
    assert set(delete_params["required"]) == {"workspace_id", "revision"}


def test_complete_workspace_artifact_and_approval_flow(spec_tools, monkeypatch, tmp_path):
    monkeypatch.setenv("API_KEY", "test-key")
    monkeypatch.setenv("AGENT_APPROVAL_DB", str(tmp_path / "approvals.sqlite3"))
    monkeypatch.setenv("AGENT_WORKSPACE_DB", str(tmp_path / "workspaces.sqlite3"))
    monkeypatch.setenv("CONFLUENCE_SERVER", "https://confluence.example")
    monkeypatch.setenv("CONFLUENCE_API_TOKEN", "test-token")
    client = TestClient(api.app)

    class Transport:
        @staticmethod
        def request(method, url, **kwargs):
            return client.request(method, urlsplit(url).path, headers=kwargs["headers"],
                                  params=kwargs["params"], json=kwargs.get("json"))

    _, dispatch = spec_tools
    artifacts = {}

    def call(method, path, args):
        return json.loads(dispatch_tool(_name(dispatch, method, path), args, dispatch,
                                        "http://testserver", "test-key", artifacts, Transport))

    workspace_path = "/api/v1/sprint-review/workspaces/{workspace_id}"
    created = call("post", "/api/v1/sprint-review/workspaces", {"project_name": "Agent test"})
    assert created["revision"] == 1
    document = created["document"]
    document["overview_df"] = [{"Key": "P-1", "Summary": "Agent topic", "Epic": "Epic",
                                "Status": "Done", "Fix Version": "1.0", "Type": "Story"}]
    saved = call("put", workspace_path, {"workspace_id": created["id"], "revision": 1, "document": document})
    assert saved["revision"] == 2
    generated = call("post", workspace_path + "/generate-pdf", {"workspace_id": created["id"]})
    reference = generated["pdf_base64"]
    assert reference.startswith("artifact:") and artifacts[reference]["data"].startswith(b"%PDF-")
    with patch.object(api, "upload_pdf_to_confluence") as upload:
        pending = call("post", "/api/v1/sprint-review/publish", {
            "pdf_base64": reference, "filename": "review.pdf", "space_key": "SPACE", "page_title": "Review"})
        upload.assert_not_called()
    assert pending["status"] == "pending" and "approval" in pending["notice"]
    queued = agent_approvals.pending()[0]["payload"]["request"]["pdf_base64"]
    assert base64.b64decode(queued) == artifacts[reference]["data"]
    status = call("get", "/api/v1/approvals/{request_id}", {"request_id": pending["id"]})
    assert status["status"] == "pending"
    deleted = call("delete", workspace_path, {"workspace_id": created["id"], "revision": 2})
    assert deleted["status_code"] == 204


def test_missing_path_and_artifacts_fail_without_http(spec_tools):
    _, dispatch = spec_tools
    status = _name(dispatch, "get", "/api/v1/approvals/{request_id}")
    assert "Missing required path" in dispatch_tool(status, {}, dispatch, "http://local", "key", {})
    publish = _name(dispatch, "post", "/api/v1/sprint-review/publish")
    assert "Unknown or incompatible" in dispatch_tool(publish, {"pdf_base64": "artifact:missing"},
                                                       dispatch, "http://local", "key", {})


def test_invalid_or_oversized_artifact_is_not_saved(spec_tools, monkeypatch):
    _, dispatch = spec_tools
    generate = _name(dispatch, "post", "/api/v1/sprint-review/generate-pdf")
    artifacts = {}
    response = SimpleNamespace(status_code=200, json=lambda: {"pdf_base64": "not-base64!"})
    transport = SimpleNamespace(request=lambda *args, **kwargs: response)
    assert "invalid pdf_base64" in dispatch_tool(generate, {}, dispatch, "http://local", "key", artifacts, transport)
    monkeypatch.setattr("utils.agent_api_client.MAX_ARTIFACT_BYTES", 2)
    response.json = lambda: {"pdf_base64": base64.b64encode(b"large").decode()}
    assert "exceeds" in dispatch_tool(generate, {}, dispatch, "http://local", "key", artifacts, transport)
    assert artifacts == {}


def test_path_and_query_parameters_are_separate_from_body(spec_tools):
    _, dispatch = spec_tools
    delete = _name(dispatch, "delete", "/api/v1/sprint-review/workspaces/{workspace_id}")
    calls = []
    transport = SimpleNamespace(request=lambda *args, **kwargs:
                                calls.append((args, kwargs)) or SimpleNamespace(status_code=204))
    result = dispatch_tool(delete, {"workspace_id": "id/other", "revision": 3},
                           dispatch, "http://local", "key", {}, transport)
    assert json.loads(result)["success"]
    assert calls[0][0] == ("DELETE", "http://local/api/v1/sprint-review/workspaces/id%2Fother")
    assert calls[0][1]["params"] == {"revision": 3} and "json" not in calls[0][1]


def test_boolean_query_parameter_reaches_readiness_api(spec_tools):
    _, dispatch = spec_tools
    readiness = _name(dispatch, "get", "/api/v1/release-plan/{version}/readiness")
    calls = []
    transport = SimpleNamespace(request=lambda *args, **kwargs: calls.append((args, kwargs)) or
                                SimpleNamespace(status_code=200, json=lambda: {"evaluation_complete": False}))
    result = dispatch_tool(readiness, {"version": "1.2.3", "include_not_relevant": False},
                           dispatch, "http://local", "key", {}, transport)
    assert json.loads(result)["evaluation_complete"] is False
    assert calls[0][1]["params"] == {"include_not_relevant": "false"}
    assert "Invalid path" in dispatch_tool(readiness, {"version": True}, dispatch, "http://local", "key", {})


def test_agent_streamlit_chains_calls_and_offers_document(spec_tools, monkeypatch):
    _, dispatch = spec_tools
    generate = _name(dispatch, "post", "/api/v1/sprint-review/generate-pdf")
    response = SimpleNamespace(status_code=200, json=lambda: {
        "success": True, "pdf_base64": base64.b64encode(b"%PDF-1.4 example").decode()})
    tool_call = SimpleNamespace(function=SimpleNamespace(name=generate, arguments={"overview_df": [], "outlook_df": []}))
    chat_calls = [
        SimpleNamespace(message=SimpleNamespace(role="assistant", content="", tool_calls=[tool_call])),
        SimpleNamespace(message=SimpleNamespace(role="assistant", content="Document ready.", tool_calls=[])),
    ]
    monkeypatch.setattr("utils.ai_helpers.get_ollama_models", lambda url: ["test-model"])
    monkeypatch.setattr("requests.request", lambda *args, **kwargs: response)
    monkeypatch.setattr("ollama.chat", lambda **kwargs: chat_calls.pop(0))
    path = Path(__file__).resolve().parents[1] / "tools" / "6_AI_Agent.py"
    at = AppTest.from_file(str(path), default_timeout=30).run()
    at.chat_input[0].set_value("Generate a PDF").run()
    assert not at.exception
    assert any("Document ready." in element.value for element in at.markdown)
    assert len(at.session_state["agent_artifacts"]) == 1
    assert len(at.get("download_button")) == 1
    tool_message = next(message for message in at.session_state["agent_messages"]
                        if isinstance(message, dict) and message["role"] == "tool")
    assert json.loads(tool_message["content"])["pdf_base64"].startswith("artifact:")
