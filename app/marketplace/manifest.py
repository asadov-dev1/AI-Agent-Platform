"""Marketplace manifests: per-kind content schemas, capability
declaration and risk classification.

Security model:

* Publishers DECLARE capabilities; the platform DERIVES the capabilities
  the content actually needs and rejects any mismatch, so a package can
  neither hide a capability nor claim one it does not use.
* Installers must explicitly accept exactly the declared set (consent).
* Marketplace content is data. Nothing here executes it: agent content
  becomes a prompt + tool allow-list, workflow content a validated step
  graph, integration content a connector description driven by the
  platform's own hardened HTTP client, and tool content is code that is
  only ever handed to the sandbox runtime -- never run in the API
  process.
"""
import hashlib
import json
import re
from ipaddress import ip_address
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app.core.exceptions import ValidationAppError
from app.schemas.workflows import WorkflowDefinition
from app.tools.registry import known_tool_ids

PLATFORM_VERSION = "1.0.0"
MAX_CONTENT_BYTES = 64 * 1024
MAX_TOOL_CODE_BYTES = 32 * 1024

_SEMVER = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")
_SLUG = re.compile(r"^[a-z0-9](?:[a-z0-9-]{1,62}[a-z0-9])$")
_CAPABILITY = re.compile(r"^[a-z_]+:[A-Za-z0-9_.:\-]{1,100}$")

HIGH_RISK_TOOLS = frozenset({"browser", "http_fetch", "memory_save"})


def parse_semver(value: str) -> tuple[int, int, int]:
    match = _SEMVER.match(value)
    if not match:
        raise ValidationAppError("Version must be MAJOR.MINOR.PATCH, e.g. 1.2.0")
    return tuple(int(part) for part in match.groups())  # type: ignore[return-value]


def is_valid_slug(value: str) -> bool:
    return bool(_SLUG.match(value))


def is_compatible(min_platform_version: str) -> bool:
    try:
        return parse_semver(min_platform_version) <= parse_semver(PLATFORM_VERSION)
    except ValidationAppError:
        return False


def content_hash(content: dict, capabilities: list[str]) -> str:
    blob = json.dumps({"content": content, "capabilities": capabilities}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode()).hexdigest()


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AgentContent(_Strict):
    system_prompt: str = Field(min_length=20, max_length=8000)
    allowed_tool_ids: list[str] = Field(default_factory=list, max_length=32)
    default_model: str | None = Field(default=None, max_length=128)


class ToolContent(_Strict):
    runtime: str = Field(pattern="^sandbox$")
    language: str = Field(pattern="^(python|node)$")
    description: str = Field(min_length=1, max_length=500)
    code: str = Field(min_length=1)
    input_schema: dict = Field(default_factory=dict)

    @field_validator("code")
    @classmethod
    def _code_size(cls, value: str) -> str:
        if len(value.encode()) > MAX_TOOL_CODE_BYTES:
            raise ValueError(f"code exceeds {MAX_TOOL_CODE_BYTES} bytes")
        return value


class WorkflowTemplateContent(_Strict):
    definition: dict


class OAuthSpec(_Strict):
    authorize_url: str = Field(max_length=500)
    token_url: str = Field(max_length=500)
    scopes: list[str] = Field(default_factory=list, max_length=20)


class IntegrationAuth(_Strict):
    type: str = Field(pattern="^(api_key|oauth2|none)$")
    header: str = Field(default="Authorization", pattern=r"^[A-Za-z0-9-]{1,40}$")
    prefix: str = Field(default="Bearer ", max_length=20)
    oauth: OAuthSpec | None = None


class HealthCheck(_Strict):
    path: str = Field(default="/", max_length=300, pattern=r"^/[^\s]*$")
    expected_status: list[int] = Field(default_factory=lambda: [200], min_length=1, max_length=10)


_RESERVED_HEADERS = {"authorization", "host", "content-type", "content-length", "cookie", "user-agent",
                     "transfer-encoding", "connection"}


class IntegrationContent(_Strict):
    base_url: str = Field(max_length=300)
    auth: IntegrationAuth
    health_check: HealthCheck = Field(default_factory=HealthCheck)
    # The request header the service deduplicates writes by (e.g.
    # "Idempotency-Key"). When declared, agent writes (POST/PUT/PATCH/DELETE)
    # carry a stable per-operation key in it, and an interrupted write is
    # re-sent with the same key instead of being held as uncertain.
    idempotency_header: str | None = Field(default=None, pattern=r"^[A-Za-z0-9-]{1,40}$")
    # A header the service RECORDS a request id from without promising to
    # deduplicate by it (e.g. "X-Request-Id"). Agent writes carry the
    # operation's stable key in it; it does not make re-sending safe.
    request_id_header: str | None = Field(default=None, pattern=r"^[A-Za-z0-9-]{1,40}$")
    # Provider-native operation lookup: a GET path (relative to base_url)
    # containing "{key}" that answers 2xx when the request with that key was
    # applied and 404 ONLY when the service never applied it. Used to
    # reconcile an interrupted write; needs idempotency_header or
    # request_id_header (the key must have been sent).
    operation_lookup_path: str | None = Field(default=None, max_length=200,
                                              pattern=r"^/[A-Za-z0-9._~/{}-]*$")


def validate_public_https_url(url: str, what: str) -> str:
    """Static shape check only (https, default port, no credentials, no IP
    literal). Resolution to a public address is re-checked at call time."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError as exc:
        raise ValidationAppError(f"{what} is not a valid URL") from exc
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
        raise ValidationAppError(f"{what} must be a plain https URL")
    if port not in (None, 443):
        raise ValidationAppError(f"{what} must use the default https port")
    try:
        ip_address(parts.hostname)
    except ValueError:
        pass
    else:
        raise ValidationAppError(f"{what} must use a hostname, not an IP address")
    if parts.hostname == "localhost" or "." not in parts.hostname:
        raise ValidationAppError(f"{what} must be a public hostname")
    return parts.hostname


def _parse(model: type[BaseModel], content: dict):
    try:
        return model.model_validate(content)
    except ValidationError as exc:
        first = exc.errors()[0]
        loc = ".".join(str(p) for p in first["loc"])
        raise ValidationAppError(f"Invalid content ({loc}): {first['msg']}") from exc


def validate_package(kind: str, content: dict, declared: list[str], min_platform_version: str) -> dict:
    """Validates a version's content against its kind and returns
    ``{"content", "capabilities", "risk_level"}`` (normalised). Raises
    ValidationAppError for anything invalid or any capability mismatch."""
    parse_semver(min_platform_version)
    if len(json.dumps(content).encode()) > MAX_CONTENT_BYTES:
        raise ValidationAppError(f"Content exceeds {MAX_CONTENT_BYTES} bytes")
    for capability in declared:
        if not _CAPABILITY.match(capability):
            raise ValidationAppError(f"Malformed capability: {capability[:60]!r}")

    if kind == "agent":
        body = _parse(AgentContent, content)
        unknown = sorted(set(body.allowed_tool_ids) - known_tool_ids())
        if unknown:
            raise ValidationAppError(f"Unknown tool id: {unknown[0]}")
        normalized = {**body.model_dump(), "allowed_tool_ids": sorted(set(body.allowed_tool_ids))}
        if body.default_model is not None:
            from app.agents.model_router import ModelRouter
            from app.core.config import get_settings

            if not ModelRouter(get_settings()).is_allowed_model(body.default_model):
                raise ValidationAppError(f"Model not permitted: {body.default_model}")
        derived = {f"tool:{t}" for t in normalized["allowed_tool_ids"]}
        high = any(t in HIGH_RISK_TOOLS or t.startswith("code_") and t not in _READONLY_CODE
                   for t in normalized["allowed_tool_ids"])
    elif kind == "tool":
        normalized = _parse(ToolContent, content).model_dump()
        derived, high = {"sandbox:execute"}, True
    elif kind == "workflow_template":
        body = _parse(WorkflowTemplateContent, content)
        try:
            definition = WorkflowDefinition.model_validate(body.definition)
        except ValidationError as exc:
            raise ValidationAppError(f"Invalid workflow definition: {exc.errors()[0]['msg']}") from exc
        from app.agents.registry import is_known_agent_id

        for step in definition.steps:
            if not is_known_agent_id(step.agent_id):
                raise ValidationAppError(
                    f"Step '{step.id}': templates may only use built-in agents, not {step.agent_id}"
                )
        normalized = {"definition": definition.model_dump()}
        derived = {f"agent:{step.agent_id}" for step in definition.steps}
        high = any(step.agent_id in ("coder_agent",) for step in definition.steps)
    elif kind == "integration":
        body = _parse(IntegrationContent, content)
        host = validate_public_https_url(body.base_url, "base_url")
        if body.idempotency_header is not None and (
            body.idempotency_header.lower() in _RESERVED_HEADERS
            or body.idempotency_header.lower() == body.auth.header.lower()
        ):
            raise ValidationAppError("idempotency_header must not be a reserved or authentication header")
        if body.request_id_header is not None and (
            body.request_id_header.lower() in _RESERVED_HEADERS
            or body.request_id_header.lower() == body.auth.header.lower()
        ):
            raise ValidationAppError("request_id_header must not be a reserved or authentication header")
        if body.operation_lookup_path is not None:
            lookup = body.operation_lookup_path
            if lookup.count("{key}") != 1 or lookup.replace("{key}", "").count("{") or "//" in lookup \
                    or ".." in lookup.split("/"):
                raise ValidationAppError("operation_lookup_path must be a plain path containing {key} exactly once")
            if body.idempotency_header is None and body.request_id_header is None:
                raise ValidationAppError("operation_lookup_path needs idempotency_header or request_id_header")
        if body.auth.type == "oauth2":
            if body.auth.oauth is None:
                raise ValidationAppError("oauth2 auth requires an oauth block")
            auth_host = validate_public_https_url(body.auth.oauth.authorize_url, "authorize_url")
            token_host = validate_public_https_url(body.auth.oauth.token_url, "token_url")
        elif body.auth.oauth is not None:
            raise ValidationAppError("oauth block is only valid for oauth2 auth")
        normalized = body.model_dump()
        for optional in ("idempotency_header", "request_id_header", "operation_lookup_path"):
            if normalized.get(optional) is None:
                # Absent stays absent: existing packages normalise exactly as before.
                normalized.pop(optional, None)
        derived = {f"network:{host}"}
        if body.auth.type != "none":
            derived.add("secret:credentials")
        if body.auth.type == "oauth2":
            derived |= {f"network:{auth_host}", f"network:{token_host}"}
            derived |= {f"oauth:{s}" for s in body.auth.oauth.scopes}
        high = body.auth.type != "none"
    else:
        raise ValidationAppError(f"Unknown listing kind: {kind}")

    if set(declared) != derived or len(declared) != len(set(declared)):
        missing = sorted(derived - set(declared))
        extra = sorted(set(declared) - derived)
        raise ValidationAppError(
            "Declared capabilities do not match the package"
            + (f"; undeclared: {missing}" if missing else "")
            + (f"; not used: {extra}" if extra else "")
        )
    return {
        "content": normalized,
        "capabilities": sorted(derived),
        "risk_level": "high" if high else "low",
    }


_READONLY_CODE = frozenset({
    "code_search", "code_trace", "code_dependencies", "code_list_dir",
    "code_read_file", "code_grep", "code_git_status",
})
