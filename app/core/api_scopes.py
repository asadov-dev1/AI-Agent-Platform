"""API-key scopes and the public API surface.

An API key may call ONLY the endpoints listed in ``_SURFACE``; everything
else (authentication, administration, devices, key/webhook management,
sandbox, ...) is closed to keys and needs an interactive login. Within
the surface, a request needs ``<resource>:read`` (GET/HEAD) or
``<resource>:write`` (any other method). ``write`` does not imply
``read``: grant both when both are wanted.

Authorization stays layered: scopes narrow what a key may attempt, and
the ownership-scoped repositories behind every route still decide which
rows exist for the owner. A key can never exceed its owner.
"""
import re

RESOURCES: dict[str, str] = {
    "catalog": "List models and tools",
    "agents": "Agents, custom agents and the marketplace",
    "conversations": "Conversations, messages and live streams",
    "executions": "Task executions, their events and cancellation",
    "workflows": "Workflows and workflow runs",
    "goals": "Goals, monitors and priorities",
    "files": "Project files",
    "memory": "Long-term memory and the knowledge graph",
    "notifications": "Notifications",
    "usage": "Usage records and quota status",
    "extension": "Browser extension actions, status and task progress",
    "runtime": "Model calls for the terminal coding agent (aiagent code)",
}

SCOPES: tuple[str, ...] = tuple(
    f"{resource}:{mode}"
    for resource in RESOURCES
    for mode in ("read", "write")
    if not (resource in ("catalog", "usage") and mode == "write")
    and not (resource == "runtime" and mode == "read")
)

# (compiled path regex, resource). First match wins.
_SURFACE: tuple[tuple[re.Pattern, str], ...] = tuple(
    (re.compile(pattern), resource)
    for pattern, resource in (
        (r"^/api/v1/(models|tools)(/|$)", "catalog"),
        (r"^/api/v1/agents(/|$)", "agents"),
        (r"^/api/v1/marketplace(/|$)", "agents"),
        (r"^/api/v1/conversations(/|$)", "conversations"),
        (r"^/api/v1/executions(/|$)", "executions"),
        (r"^/api/v1/(workflows|workflow-runs)(/|$)", "workflows"),
        (r"^/api/v1/proactive/(goals|monitors|priorities)(/|$)", "goals"),
        (r"^/api/v1/files(/|$)", "files"),
        (r"^/api/v1/projects/\d+/files(/|$)", "files"),
        (r"^/api/v1/(memory|memories|knowledge)(/|$)", "memory"),
        (r"^/api/v1/notifications(/|$)", "notifications"),
        (r"^/api/v1/usage(/|$)", "usage"),
        # Only the extension's own working endpoints: pairing approval,
        # connection management and permissions need an interactive login.
        (r"^/api/v1/extension/(actions|tasks|status)(/|$)", "extension"),
        (r"^/api/v1/agent-runtime(/|$)", "runtime"),
        (r"^/api/v1/public(/|$)", "public"),
    )
)

_READ_METHODS = frozenset({"GET", "HEAD"})


def is_valid_scope(scope: str) -> bool:
    return scope in SCOPES


def required_scope(method: str, path: str) -> str | None:
    """The scope a request needs, or None if keys may not call this path.
    ``/api/v1/public/*`` (key introspection) needs no scope."""
    for pattern, resource in _SURFACE:
        if pattern.match(path):
            if resource == "public":
                return ""
            return f"{resource}:{'read' if method.upper() in _READ_METHODS else 'write'}"
    return None


def is_public_path(path: str) -> bool:
    return required_scope("GET", path) is not None
