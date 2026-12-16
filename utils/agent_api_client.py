"""OpenAPI tools and session-scoped artifact handling for the built-in agent."""
import base64
import binascii
import copy
import hashlib
import json
import logging
import uuid
from urllib.parse import quote

import requests

logger = logging.getLogger(__name__)
ARTIFACT_FIELDS = {"pdf_base64": ("pdf", "application/pdf"), "pptx_base64": (
    "pptx", "application/vnd.openxmlformats-officedocument.presentationml.presentation")}
MAX_ARTIFACT_BYTES = 20 * 1024 * 1024


def check_api_connection(base_url, api_key, transport=requests):
    """Check the authenticated API, not just its publicly readable OpenAPI document."""
    if not api_key:
        return False, "API_KEY not configured"
    try:
        response = transport.get(f"{base_url.rstrip('/')}/api/v1/status",
                                 headers={"X-API-Key": api_key}, timeout=2)
    except requests.RequestException:
        return False, "Offline"
    if response.status_code != 200:
        return False, f"HTTP {response.status_code}"
    try:
        data = response.json()
    except ValueError:
        return False, "Invalid API response"
    if not isinstance(data, dict) or data.get("service") != "po-tools-agent-api" or data.get("authenticated") is not True:
        return False, "Invalid API response"
    if type(data.get("approval_password_configured")) is not bool:
        return False, "Invalid API response"
    if not data["approval_password_configured"]:
        return True, "Connected; write approvals not configured"
    return True, "Connected"


def _resolve_schema(schema, components, stack=()):
    if isinstance(schema, list):
        return [_resolve_schema(value, components, stack) for value in schema]
    if not isinstance(schema, dict):
        return schema
    if "$ref" in schema:
        ref = schema["$ref"]
        prefix = "#/components/schemas/"
        if not ref.startswith(prefix) or ref in stack:
            raise ValueError(f"Unsupported or recursive schema reference: {ref}")
        name = ref[len(prefix):]
        if name not in components:
            raise ValueError(f"Missing schema: {name}")
        return _resolve_schema({**components[name], **{k: v for k, v in schema.items() if k != "$ref"}},
                               components, (*stack, ref))
    return {key: _resolve_schema(value, components, stack) for key, value in schema.items()}


def build_tools(spec):
    schemas = spec.get("components", {}).get("schemas", {})
    tools, dispatch = [], {}
    for path, methods in spec.get("paths", {}).items():
        for method, operation in methods.items():
            if method not in ("get", "post", "put", "delete"):
                continue
            name = operation["operationId"]
            if name in dispatch:
                raise ValueError(f"Duplicate operation ID: {name}")
            content = operation.get("requestBody", {}).get("content", {}).get("application/json", {})
            body = _resolve_schema(content.get("schema", {"type": "object"}), schemas)
            properties = copy.deepcopy(body.get("properties", {}))
            required = list(body.get("required", []))
            parameters = []
            for parameter in (*spec["paths"][path].get("parameters", []), *operation.get("parameters", [])):
                if parameter.get("in") not in ("path", "query"):
                    continue
                key = parameter["name"]
                if key in properties:
                    raise ValueError(f"Parameter conflicts with request body: {key}")
                properties[key] = _resolve_schema(parameter.get("schema", {"type": "string"}), schemas)
                if parameter.get("required") and key not in required:
                    required.append(key)
                parameters.append((key, parameter["in"], parameter.get("required", False)))
            for field in ARTIFACT_FIELDS:
                if field in properties and method in ("post", "put"):
                    properties[field]["description"] = (
                        properties[field].get("description", "") +
                        " Use an artifact:<id> returned by a previous tool, or full base64 data.")
            tools.append({"type": "function", "function": {
                "name": name, "description": operation.get("description") or operation.get("summary", ""),
                "parameters": {"type": "object", "properties": properties, "required": required},
            }})
            dispatch[name] = {"path": path, "method": method, "parameters": parameters,
                              "has_body": bool(content)}
    return tools, dispatch


def dispatch_tool(name, arguments, dispatch, base_url, api_key, artifacts, transport=requests):
    if name not in dispatch:
        return f"Error: Tool {name} is not available."
    if not isinstance(arguments, dict):
        return "Error: Tool arguments must be an object."
    endpoint = dispatch[name]
    body = copy.deepcopy(arguments)
    path = endpoint["path"]
    query = {}
    for key, location, required in endpoint["parameters"]:
        if key not in body:
            if required:
                return f"Error: Missing required {location} parameter: {key}."
            continue
        value = body.pop(key)
        if not isinstance(value, (str, int)) or (isinstance(value, bool) and location != "query"):
            return f"Error: Invalid {location} parameter: {key}."
        if location == "path":
            path = path.replace("{" + key + "}", quote(str(value), safe=""))
        else:
            query[key] = str(value).lower() if isinstance(value, bool) else value
    if "{" in path or "}" in path:
        return "Error: Unresolved path parameter."
    for field in ARTIFACT_FIELDS:
        value = body.get(field)
        if isinstance(value, str) and value.startswith("artifact:"):
            artifact = artifacts.get(value)
            if not artifact or artifact["field"] != field:
                return f"Error: Unknown or incompatible artifact reference: {value}."
            body[field] = base64.b64encode(artifact["data"]).decode("ascii")
    kwargs = {"headers": {"X-API-Key": api_key}, "params": query, "timeout": 120}
    if endpoint["has_body"]:
        kwargs["json"] = body
    elif body:
        return "Error: Unexpected tool arguments."
    try:
        response = transport.request(endpoint["method"].upper(), base_url.rstrip("/") + path, **kwargs)
    except requests.RequestException:
        logger.exception("Agent API request failed")
        return "Error: API request failed. Check server logs."
    if not 200 <= response.status_code < 300:
        return f"API Error {response.status_code}: {response.text}"
    if response.status_code == 204:
        return json.dumps({"success": True, "status_code": 204})
    try:
        data = response.json()
    except ValueError:
        logger.error("API returned invalid JSON for %s", name)
        return "Error: API returned invalid JSON."
    if isinstance(data, dict):
        for field, (extension, mime) in ARTIFACT_FIELDS.items():
            if field not in data:
                continue
            try:
                raw = base64.b64decode(data[field], validate=True)
            except (ValueError, TypeError, binascii.Error):
                return f"Error: API returned invalid {field}."
            if len(raw) > MAX_ARTIFACT_BYTES:
                return f"Error: Generated artifact exceeds the {MAX_ARTIFACT_BYTES // (1024 * 1024)} MiB session limit."
            reference = "artifact:" + uuid.uuid4().hex
            artifacts[reference] = {"data": raw, "field": field, "mime": mime,
                                    "filename": f"po-tools-{reference[9:]}.{extension}"}
            data[field] = reference
            data["artifact_info"] = {"reference": reference, "bytes": len(raw),
                                     "sha256": hashlib.sha256(raw).hexdigest(),
                                     "note": "Available for download and reuse in this session."}
    if response.status_code == 202 and isinstance(data, dict):
        data["notice"] = "Pending human approval; no external write has been confirmed."
    return json.dumps(data, ensure_ascii=False)
