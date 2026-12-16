"""Developer API scope catalog and per-operation authorization.

Scoped API keys carry an explicit set of scopes. Scope enforcement is
default-deny: any operation that is not classified in :data:`ROUTES` is
refused for a scoped key, and operations that must only be driven from an
interactive browser session (key management, workspace switching, account
changes, team administration, installation licensing, and webhook signing
secrets) are refused for *every* API key, legacy or scoped.

Legacy role-based keys (``key_type == "role"``) keep the existing workspace
resource behaviour and are only subject to the interactive-only guard.
"""

from __future__ import annotations

from dataclasses import dataclass

# Classification sentinels returned by :func:`classify`.
INTERACTIVE_ONLY = "__interactive__"
ANY_KEY = "__any_key__"

#: Canonical operation scopes, in the order they appear in documentation.
SCOPES: dict[str, ScopeInfo] = {}


@dataclass(frozen=True)
class ScopeInfo:
    name: str
    description: str
    group: str


def _scope(name: str, description: str, group: str) -> None:
    SCOPES[name] = ScopeInfo(name=name, description=description, group=group)


_scope("agents:read", "List and read agents, their versions, and their releases.", "Agents")
_scope(
    "agents:write",
    "Create and edit agent drafts, duplicate agents, and record versions.",
    "Agents",
)
_scope("agents:publish", "Publish a frozen agent release.", "Agents")
_scope("workflow:read", "Read an agent's workflow graph.", "Workflow")
_scope("workflow:write", "Replace an agent's workflow graph.", "Workflow")
_scope("procedures:read", "List and read agent procedures.", "Configuration")
_scope("procedures:write", "Create, update, and delete agent procedures.", "Configuration")
_scope("guardrails:read", "List and read agent guardrails.", "Configuration")
_scope("guardrails:write", "Create, update, and delete agent guardrails.", "Configuration")
_scope("tools:read", "List and read tools and tool calls.", "Configuration")
_scope("tools:write", "Create, edit, attach, and delete tools.", "Configuration")
_scope("connections:read", "List provider connections and read agent bindings.", "Connections")
_scope(
    "connections:write",
    "Bind an existing provider connection to an agent. Does not reveal or change credentials.",
    "Connections",
)
_scope("tests:read", "List scripted tests, their statistics, and run history.", "Testing")
_scope("tests:write", "Create, edit, and delete scripted tests.", "Testing")
_scope("tests:run", "Execute scripted tests against a draft or published release.", "Testing")
_scope("knowledge:read", "Read documents, search, and inspect indexing jobs.", "Knowledge")
_scope("knowledge:write", "Submit and attach documents and build or activate indexes.", "Knowledge")
_scope("analytics:read", "Read workspace and agent analytics.", "Analytics")
_scope("campaigns:read", "Read campaigns, contacts, and dispatch progress.", "Campaigns")
_scope("campaigns:write", "Configure campaigns and manage contacts.", "Campaigns")
_scope("campaigns:dispatch", "Start, resume, dispatch, and pause campaigns.", "Campaigns")
_scope("webhooks:read", "List webhook subscriptions and delivery history.", "Webhooks")
_scope("webhooks:write", "Create, edit, delete, and test webhook subscriptions.", "Webhooks")


@dataclass(frozen=True)
class Preset:
    id: str
    name: str
    description: str
    scopes: tuple[str, ...]
    ttl_days: int | None = None


#: Named scope bundles offered in Settings. ``agent-builder`` is the default.
_AGENT_BUILDER_SCOPES = (
    "agents:read",
    "agents:write",
    "workflow:read",
    "workflow:write",
    "procedures:read",
    "procedures:write",
    "guardrails:read",
    "guardrails:write",
    "tools:read",
    "tools:write",
    "connections:read",
    "connections:write",
)

PRESETS: dict[str, Preset] = {
    "agent-builder": Preset(
        id="agent-builder",
        name="Agent Builder",
        description=(
            "Build and iterate on agent drafts: draft edits, workflow read/replace, "
            "procedures, guardrails, tool attachments, and binding existing provider "
            "connections. Publishing and scripted test execution are opt-in and are "
            "not included."
        ),
        scopes=_AGENT_BUILDER_SCOPES,
        ttl_days=7,
    ),
    "agent-builder-release": Preset(
        id="agent-builder-release",
        name="Agent Builder + Release",
        description=(
            "The Agent Builder preset plus scripted test execution and publishing, "
            "for a coding agent that is authorized to ship a release."
        ),
        scopes=(
            *_AGENT_BUILDER_SCOPES,
            "tests:read",
            "tests:write",
            "tests:run",
            "agents:publish",
        ),
        ttl_days=7,
    ),
}

DEFAULT_PRESET = "agent-builder"
DEFAULT_TTL_DAYS = 7


def preset_for(scopes: list[str] | tuple[str, ...]) -> str:
    """Return the preset id whose scope set exactly matches ``scopes``, else ``custom``."""
    wanted = tuple(sorted(scopes))
    for preset in PRESETS.values():
        if tuple(sorted(preset.scopes)) == wanted:
            return preset.id
    return "custom"


def validate_scopes(scopes: list[str]) -> list[str]:
    """De-duplicate and validate a scope list against the catalog."""
    cleaned: list[str] = []
    unknown: list[str] = []
    for scope in scopes:
        scope = scope.strip()
        if scope not in SCOPES:
            unknown.append(scope)
            continue
        if scope not in cleaned:
            cleaned.append(scope)
    if unknown:
        raise ValueError(f"Unknown scopes: {', '.join(sorted(set(unknown)))}")
    return cleaned


# ---------------------------------------------------------------------------
# Route classification
# ---------------------------------------------------------------------------

#: Exact (METHOD, route path template) -> scope for operations a scoped key may
#: call. Templates are matched against ``request.scope["route"].path``, which
#: in this FastAPI build is the path within ``api_router`` (the app-level
#: ``/api/v1`` include prefix is applied lazily at dispatch, not to
#: ``route.path``). The generated developer OpenAPI re-adds the prefix.
ROUTES: dict[tuple[str, str], str] = {
    # Introspection every valid key may call.
    ("GET", "/auth/me"): ANY_KEY,
    # Agents.
    ("GET", "/agents"): "agents:read",
    ("POST", "/agents"): "agents:write",
    ("GET", "/agents/{agent_id}"): "agents:read",
    ("PATCH", "/agents/{agent_id}"): "agents:write",
    ("POST", "/agents/{agent_id}/duplicate"): "agents:write",
    ("GET", "/agents/{agent_id}/versions"): "agents:read",
    ("POST", "/agents/{agent_id}/versions"): "agents:write",
    ("POST", "/agents/{agent_id}/versions/{version_id}/restore"): "agents:write",
    ("GET", "/agents/{agent_id}/releases"): "agents:read",
    ("POST", "/agents/{agent_id}/publish"): "agents:publish",
    # Workflow.
    ("GET", "/agents/{agent_id}/workflow"): "workflow:read",
    ("PUT", "/agents/{agent_id}/workflow"): "workflow:write",
    # Procedures.
    ("GET", "/procedures"): "procedures:read",
    ("POST", "/procedures"): "procedures:write",
    ("PATCH", "/procedures/{procedure_id}"): "procedures:write",
    ("DELETE", "/procedures/{procedure_id}"): "procedures:write",
    # Guardrails.
    ("GET", "/guardrails"): "guardrails:read",
    ("POST", "/guardrails"): "guardrails:write",
    ("PATCH", "/guardrails/{guardrail_id}"): "guardrails:write",
    ("DELETE", "/guardrails/{guardrail_id}"): "guardrails:write",
    # Tools and tool calls.
    ("GET", "/tools"): "tools:read",
    ("POST", "/tools"): "tools:write",
    ("GET", "/tools/calls"): "tools:read",
    ("GET", "/tools/stats"): "tools:read",
    ("GET", "/tools/{tool_id}"): "tools:read",
    ("PATCH", "/tools/{tool_id}"): "tools:write",
    ("DELETE", "/tools/{tool_id}"): "tools:write",
    ("PUT", "/tools/{tool_id}/agents"): "tools:write",
    ("GET", "/tools/{tool_id}/calls"): "tools:read",
    # Provider connection bindings (reading and binding only; credentials are
    # deliberately not classified so scoped keys cannot reach them).
    ("GET", "/provider-connections"): "connections:read",
    ("GET", "/provider-connections/events"): "connections:read",
    ("GET", "/provider-connections/agents/{agent_id}"): "connections:read",
    ("PUT", "/provider-connections/agents/{agent_id}"): "connections:write",
    # Scripted tests.
    ("GET", "/tests"): "tests:read",
    ("POST", "/tests"): "tests:write",
    ("GET", "/tests/stats"): "tests:read",
    ("GET", "/tests/runs"): "tests:read",
    ("POST", "/tests/run"): "tests:run",
    ("GET", "/tests/{test_id}"): "tests:read",
    ("PATCH", "/tests/{test_id}"): "tests:write",
    ("DELETE", "/tests/{test_id}"): "tests:write",
    ("POST", "/tests/{test_id}/run"): "tests:run",
    ("GET", "/tests/{test_id}/runs"): "tests:read",
    # Knowledge ingestion and immutable indexes.
    ("GET", "/knowledge/documents"): "knowledge:read",
    ("GET", "/knowledge/documents/{document_id}"): "knowledge:read",
    ("GET", "/knowledge/documents/{document_id}/chunks"): "knowledge:read",
    ("GET", "/knowledge/jobs"): "knowledge:read",
    ("GET", "/knowledge/jobs/{job_id}"): "knowledge:read",
    ("GET", "/knowledge/stats"): "knowledge:read",
    ("GET", "/knowledge/indexes"): "knowledge:read",
    ("GET", "/knowledge/indexes/jobs/{job_id}"): "knowledge:read",
    ("POST", "/knowledge/search"): "knowledge:read",
    ("POST", "/knowledge/documents"): "knowledge:write",
    ("POST", "/knowledge/documents/upload"): "knowledge:write",
    ("PATCH", "/knowledge/documents/{document_id}"): "knowledge:write",
    ("POST", "/knowledge/documents/{document_id}/reindex"): "knowledge:write",
    ("POST", "/knowledge/jobs/{job_id}/retry"): "knowledge:write",
    ("POST", "/knowledge/indexes/build"): "knowledge:write",
    ("POST", "/knowledge/indexes/{version_id}/activate"): "knowledge:write",
    # Read-only analytics.
    ("GET", "/analytics/overview"): "analytics:read",
    ("GET", "/analytics/timeseries"): "analytics:read",
    ("GET", "/analytics/agents"): "analytics:read",
    ("GET", "/analytics/agents/{agent_id}"): "analytics:read",
    # Campaign compliance and carrier administration stay separate.
    ("GET", "/campaigns"): "campaigns:read",
    ("GET", "/campaigns/stats"): "campaigns:read",
    ("GET", "/campaigns/{campaign_id}"): "campaigns:read",
    ("GET", "/campaigns/{campaign_id}/contacts"): "campaigns:read",
    ("GET", "/campaigns/{campaign_id}/dispatch"): "campaigns:read",
    ("GET", "/campaigns/{campaign_id}/calls"): "campaigns:read",
    ("POST", "/campaigns"): "campaigns:write",
    ("PATCH", "/campaigns/{campaign_id}"): "campaigns:write",
    ("POST", "/campaigns/{campaign_id}/contacts"): "campaigns:write",
    ("POST", "/campaigns/{campaign_id}/contacts/import"): "campaigns:write",
    ("POST", "/campaigns/{campaign_id}/contacts/{contact_id}/consent"): "campaigns:write",
    ("POST", "/campaigns/{campaign_id}/duplicate"): "campaigns:write",
    ("POST", "/campaigns/{campaign_id}/pause"): "campaigns:dispatch",
    ("POST", "/campaigns/{campaign_id}/resume"): "campaigns:dispatch",
    ("POST", "/campaigns/{campaign_id}/run"): "campaigns:dispatch",
    ("POST", "/campaigns/{campaign_id}/dial"): "campaigns:dispatch",
    # Webhooks.
    ("GET", "/webhooks"): "webhooks:read",
    ("POST", "/webhooks"): "webhooks:write",
    ("GET", "/webhooks/events"): "webhooks:read",
    ("GET", "/webhooks/stats"): "webhooks:read",
    ("GET", "/webhooks/{endpoint_id}"): "webhooks:read",
    ("PATCH", "/webhooks/{endpoint_id}"): "webhooks:write",
    ("DELETE", "/webhooks/{endpoint_id}"): "webhooks:write",
    ("POST", "/webhooks/{endpoint_id}/test"): "webhooks:write",
    ("GET", "/webhooks/{endpoint_id}/deliveries"): "webhooks:read",
    ("POST", "/webhooks/{endpoint_id}/deliveries"): "webhooks:write",
    ("GET", "/webhooks/{endpoint_id}/deliveries/{delivery_id}"): "webhooks:read",
    ("GET", "/webhooks/{endpoint_id}/deliveries/{delivery_id}/attempts"): "webhooks:read",
    ("POST", "/webhooks/{endpoint_id}/deliveries/{delivery_id}/replay"): "webhooks:write",
}

#: Path prefixes that require an interactive browser session for every API key.
INTERACTIVE_PREFIXES: tuple[str, ...] = (
    "/auth/api-keys",
    "/auth/workspace",
    "/auth/workspaces",
    "/auth/password",
    "/auth/members",
    "/auth/invitations",
    "/installation",
    "/license",
    "/provider-connections/verify-and-connect",
    "/webhooks/signing-secret",
)


def is_interactive_only(path: str) -> bool:
    for prefix in INTERACTIVE_PREFIXES:
        if path == prefix or path.startswith(prefix + "/"):
            return True
    return False


def classify(method: str, path: str) -> str | None:
    """Return the scope for an operation, or ``INTERACTIVE_ONLY``/``None``.

    ``None`` means the operation is unclassified and therefore denied for
    scoped keys by default.
    """
    if is_interactive_only(path):
        return INTERACTIVE_ONLY
    return ROUTES.get((method.upper(), path))


#: Operations advertised in the generated developer OpenAPI document. Kept in
#: sync with :data:`ROUTES`; internal worker, carrier-callback, WebSocket, and
#: public/embed routes are intentionally omitted.
def documented_routes() -> dict[tuple[str, str], str]:
    return {key: scope for key, scope in ROUTES.items() if scope != ANY_KEY}


def required_scopes() -> list[str]:
    """Every scope that is currently enforced, sorted for stable output."""
    return sorted({scope for scope in ROUTES.values() if scope not in {ANY_KEY, INTERACTIVE_ONLY}})


__all__ = [
    "ANY_KEY",
    "DEFAULT_PRESET",
    "DEFAULT_TTL_DAYS",
    "INTERACTIVE_ONLY",
    "PRESETS",
    "ROUTES",
    "SCOPES",
    "INTERACTIVE_PREFIXES",
    "Preset",
    "ScopeInfo",
    "classify",
    "documented_routes",
    "is_interactive_only",
    "preset_for",
    "required_scopes",
    "validate_scopes",
]
