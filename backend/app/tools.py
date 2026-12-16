import json
import re
import time
from typing import Any
from urllib.parse import quote, urlparse

import httpx
from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError, ValidationError
from sqlmodel import Session

from app.core.config import get_settings
from app.evaluation_policy import evaluation_policy
from app.models import Tool, ToolCall, utcnow
from app.net import UrlPolicyError, ensure_allowed_url
from app.provider_network import PublicProviderTransport
from app.schemas import BUILTIN_TOOL_NAMES
from app.tool_secrets import sensitive_header, unseal

HTTP_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE"}
MAX_RESPONSE_CHARS = 20_000
_PATH_PARAM = re.compile(r"\{([a-z_][a-z0-9_]*)\}")


class ToolConfigError(ValueError):
    """The tool definition is not valid or cannot be executed."""


class ToolArgumentError(ValueError):
    """The supplied arguments do not satisfy the tool schema."""


class ToolUnavailableError(ToolConfigError):
    """The tool is recognised but this deployment cannot execute it."""


def validate_tool_config(tool: Tool) -> None:
    if tool.kind == "system":
        if tool.name not in BUILTIN_TOOL_NAMES:
            raise ToolConfigError(
                f"System tool '{tool.name}' must be one of: {', '.join(BUILTIN_TOOL_NAMES)}"
            )
        if tool.method != "-":
            raise ToolConfigError("System tools must use the '-' method")
        return

    if tool.kind != "webhook":
        raise ToolConfigError("Tool kind must be 'webhook' or 'system'")
    if tool.method not in HTTP_METHODS:
        raise ToolConfigError("Webhook tools require an HTTP method")

    parsed = urlparse(tool.endpoint)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ToolConfigError("Webhook endpoints must be absolute http(s) URLs")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ToolConfigError("Webhook endpoints cannot contain URL credentials, query or fragment")
    if parsed.scheme != "https" and not get_settings().allow_private_webhooks:
        raise ToolConfigError("Webhook endpoints require HTTPS outside local development")

    if tool.auth_type in {"bearer", "api_key"} and not tool.auth_secret:
        raise ToolConfigError(f"auth_type '{tool.auth_type}' requires auth_secret")
    if tool.auth_type == "basic" and not tool.auth_username:
        raise ToolConfigError("Basic authentication requires auth_username")

    for name, value in tool.headers.items():
        if not name or any(char in name for char in "\r\n:"):
            raise ToolConfigError(f"Invalid header name: {name!r}")
        if any(char in value for char in "\r\n"):
            raise ToolConfigError(f"Header '{name}' contains a newline")

    try:
        Draft202012Validator.check_schema(tool.parameters or {"type": "object"})
    except SchemaError as exc:
        raise ToolConfigError(f"Invalid parameter schema: {exc.message}") from exc


def validate_arguments(tool: Tool, arguments: dict[str, Any]) -> None:
    schema = tool.parameters or {"type": "object"}
    try:
        Draft202012Validator(schema).validate(arguments)
    except ValidationError as exc:
        location = ".".join(str(part) for part in exc.absolute_path) or "arguments"
        raise ToolArgumentError(
            f"Invalid arguments for '{tool.name}' at {location}: {exc.message}"
        ) from exc


def _ensure_allowed_url(url: str) -> None:
    settings = get_settings()
    try:
        ensure_allowed_url(
            url,
            allow_private=settings.allow_private_webhooks,
            label="Webhook URL",
        )
    except UrlPolicyError as exc:
        raise ToolConfigError(str(exc)) from exc


def _prepare_request(
    tool: Tool, arguments: dict[str, Any]
) -> tuple[str, str, dict[str, str], tuple[str, str] | None, dict | None, dict | None]:
    remaining = dict(arguments)

    def replace(match: re.Match[str]) -> str:
        key = match.group(1)
        if key not in remaining:
            raise ToolArgumentError(f"Missing path parameter '{key}'")
        return quote(str(remaining.pop(key)), safe="")

    url = _PATH_PARAM.sub(replace, tool.endpoint)

    headers = {
        name: unseal(value) if sensitive_header(name) else value
        for name, value in tool.headers.items()
    }
    secret = unseal(tool.auth_secret)
    auth: tuple[str, str] | None = None
    if tool.auth_type == "bearer":
        headers["Authorization"] = f"Bearer {secret}"
    elif tool.auth_type == "api_key":
        headers[tool.auth_header_name or "X-API-Key"] = secret
    elif tool.auth_type == "basic":
        auth = (tool.auth_username, secret)

    params = remaining if tool.method in {"GET", "DELETE"} else None
    json_body = remaining if tool.method in {"POST", "PUT", "PATCH"} else None
    return tool.method, url, headers, auth, params or None, json_body or None


def _run_builtin(tool: Tool, arguments: dict[str, Any]) -> dict[str, Any]:
    if tool.name == "transfer_to_human":
        raise ToolUnavailableError(
            "transfer_to_human is unavailable: no human-transfer integration is configured."
        )
    if tool.name == "end_call":
        return {
            "action": "end_call",
            "reason": arguments.get("reason", "completed"),
        }
    if tool.name == "detect_voicemail":
        raise ToolUnavailableError(
            "detect_voicemail is unavailable: no voicemail-detection integration is configured."
        )
    raise ToolConfigError(f"Unknown system tool '{tool.name}'")


PREVIEW_END_REASON_MAX_CHARS = 200


def preview_end_call_parameters() -> dict[str, Any]:
    """Server-owned schema for a strictly local end operation."""
    return {
        "type": "object",
        "properties": {
            "reason": {"type": "string", "maxLength": PREVIEW_END_REASON_MAX_CHARS},
        },
        "additionalProperties": False,
    }


def run_preview_end_call(tool: Tool, arguments: dict[str, Any]) -> dict[str, Any]:
    """End the local Preview only, without tool counters, jobs or delivery."""
    if tool.kind != "system" or tool.name != "end_call" or tool.status == "disabled":
        raise ToolUnavailableError("External tools are disabled in Preview")
    # Do not validate a workspace-provided JSON schema in this mode.
    reason = arguments.get("reason", "completed")
    if arguments.keys() - {"reason"}:
        raise ToolArgumentError("Preview End accepts only an optional reason")
    if not isinstance(reason, str) or len(reason) > PREVIEW_END_REASON_MAX_CHARS:
        raise ToolArgumentError("Preview End reason must be text up to 200 characters")
    return _run_builtin(tool, {"reason": reason})


def _record_call(session: Session, tool: Tool, call: ToolCall, *, success: bool) -> ToolCall:
    if evaluation_policy.get() is not None:
        session.add(call)
        session.commit()
        session.refresh(call)
        return call
    # Execution may use a detached immutable definition; only update the live row's counters.
    tool = session.get(Tool, tool.id)
    if tool is None:
        raise ToolConfigError("Pinned tool no longer exists")
    tool.usage_count += 1
    if not success:
        tool.error_count += 1
    tool.last_called_at = utcnow()
    tool.status = "ready" if success else "error"
    session.add(tool)
    session.add(call)
    session.flush()
    from app.webhook_delivery import enqueue_lifecycle

    enqueue_lifecycle(
        session,
        "tool.succeeded" if success else "tool.failed",
        f"{call.id}:{call.created_at.isoformat()}",
        {
            "tool_id": tool.id,
            "tool_name": tool.name,
            "agent_id": call.agent_id,
            "conversation_id": call.conversation_id,
            "status_code": call.status_code,
            "attempts": call.attempts,
            **({} if success else {"error": "Tool call failed"}),
        },
    )
    session.commit()
    session.refresh(tool)
    session.refresh(call)
    return call


def execute_tool(
    session: Session,
    tool: Tool,
    arguments: dict[str, Any],
    *,
    agent_id: str | None = None,
    conversation_id: str | None = None,
) -> ToolCall:
    validate_tool_config(tool)
    if tool.status == "disabled":
        raise ToolConfigError(f"Tool '{tool.name}' is disabled")
    validate_arguments(tool, arguments)

    policy = evaluation_policy.get()
    if policy is not None and (
        tool.kind != "system" or tool.name != "end_call" or tool.name in policy.fixtures
    ):
        fixture = policy.fixtures.get(tool.name)
        result = (
            fixture["result"]
            if fixture is not None
            else {"error": "No evaluation tool fixture configured"}
        )
        success = fixture is not None and fixture["status"] == "success"
        error = (
            (fixture["error"] or "Evaluation tool fixture reported an error")
            if fixture
            else "No evaluation tool fixture configured"
        )
        call = ToolCall(
            tool_id=tool.id,
            tool_name=tool.name,
            agent_id=agent_id,
            conversation_id=conversation_id,
            status="success" if success else "error",
            attempts=0,
            latency_ms=0,
            request_method="EVAL",
            request_url="",
            arguments=arguments,
            response_json=result,
            response_body=json.dumps(result),
            error="" if success else error,
        )
        return _record_call(session, tool, call, success=success)

    if tool.kind == "system":
        started = time.perf_counter()
        try:
            output = _run_builtin(tool, arguments)
        except ToolUnavailableError as exc:
            call = ToolCall(
                tool_id=tool.id,
                tool_name=tool.name,
                agent_id=agent_id,
                conversation_id=conversation_id,
                status="error",
                status_code=None,
                attempts=1,
                latency_ms=round((time.perf_counter() - started) * 1000, 2),
                request_method="-",
                request_url=tool.endpoint,
                arguments=arguments,
                response_body="",
                response_json=None,
                error=str(exc),
            )
            return _record_call(session, tool, call, success=False)
        call = ToolCall(
            tool_id=tool.id,
            tool_name=tool.name,
            agent_id=agent_id,
            conversation_id=conversation_id,
            status="success",
            status_code=None,
            attempts=1,
            latency_ms=round((time.perf_counter() - started) * 1000, 2),
            request_method="-",
            request_url=tool.endpoint,
            arguments=arguments,
            response_body=json.dumps(output),
            response_json=output,
        )
        return _record_call(session, tool, call, success=True)

    method, url, headers, auth, params, json_body = _prepare_request(tool, arguments)
    _ensure_allowed_url(url)

    started = time.perf_counter()
    response: httpx.Response | None = None
    status_code: int | None = None
    response_text = ""
    error = ""
    attempts = 0

    for attempt in range(tool.max_retries + 1):
        attempts += 1
        response = None
        status_code = None
        try:
            with httpx.Client(
                timeout=tool.timeout_seconds,
                follow_redirects=False,
                trust_env=False,
                transport=(
                    None if get_settings().allow_private_webhooks else PublicProviderTransport()
                ),
            ) as client:
                response = client.request(
                    method,
                    url,
                    headers=headers,
                    params=params,
                    json=json_body,
                    auth=auth,
                )
            status_code = response.status_code
            response_text = response.text[:MAX_RESPONSE_CHARS]
            if status_code >= 500 and attempt < tool.max_retries:
                time.sleep(0.2 * (2**attempt))
                continue
            break
        except httpx.HTTPError as exc:
            error = f"{type(exc).__name__}: {exc}"
            if attempt < tool.max_retries:
                time.sleep(0.2 * (2**attempt))
                continue
            break

    latency_ms = round((time.perf_counter() - started) * 1000, 2)
    # Some webhook services echo authorization headers. Never persist or export known keys.
    secrets = [value for name, value in headers.items() if sensitive_header(name) and value]
    if tool.auth_secret:
        secrets.append(unseal(tool.auth_secret))
    for secret in secrets:
        response_text = response_text.replace(secret, "[redacted]")
        error = error.replace(secret, "[redacted]")
    response_json: Any | None = None
    if response is not None:
        try:
            response_json = json.loads(response_text)
        except ValueError:
            response_json = None

    success = response is not None and status_code is not None and 200 <= status_code < 300
    if not success and not error:
        error = f"HTTP {status_code}" if status_code else "Request failed"

    call = ToolCall(
        tool_id=tool.id,
        tool_name=tool.name,
        agent_id=agent_id,
        conversation_id=conversation_id,
        status="success" if success else "error",
        status_code=status_code,
        attempts=attempts,
        latency_ms=latency_ms,
        request_method=method,
        request_url=url,
        arguments=arguments,
        response_body=response_text,
        response_json=response_json,
        error=error,
    )
    return _record_call(session, tool, call, success=success)
