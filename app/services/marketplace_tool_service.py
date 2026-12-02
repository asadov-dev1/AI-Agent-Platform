"""Invocation of installed marketplace ``tool`` packages.

Package code is never executed in the API or worker process. A run is an
ordinary sandbox run (offline container, read-only source mount, non-root,
AppArmor/seccomp-confined, platform timeouts and output caps) created in a
project the CALLER can access; the tool reads its JSON input from the file
named by ``TOOL_INPUT_FILE`` (also argv[1]) and writes its result to
stdout. Results are read through the existing sandbox endpoints.
"""
import json

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.exceptions import ConflictError, NotFoundError, ValidationAppError
from app.core.sandbox_runtime import SANDBOX_SRC_MOUNT
from app.domain.marketplace.models import Install, InstallStatus, Listing, Version
from app.domain.sandbox.models import Sandbox, SandboxStatus
from app.repositories.outbox_repository import OutboxRepository
from app.repositories.sandbox_repository import SandboxEventRepository, SandboxRepository
from app.repositories.workspace_repository import ProjectRepository
from app.services.marketplace_install_service import MarketplaceInstallService

MAX_INPUT_BYTES = 64 * 1024
MAX_CONCURRENT_PER_USER = 3
TOOL_TIMEOUT_SECONDS = 30
_OUTPUT_CAP = 256 * 1024
_JSON_TYPES = {"string": str, "boolean": bool, "object": dict, "array": list}


def validate_input(schema: dict, data: object) -> dict:
    """Checks the input against the package's declared ``input_schema``
    (object with ``required`` and per-property ``type``). Deliberately a
    small, dependency-free subset: unknown keywords are ignored."""
    if not isinstance(data, dict):
        raise ValidationAppError("Tool input must be a JSON object")
    if len(json.dumps(data).encode()) > MAX_INPUT_BYTES:
        raise ValidationAppError(f"Tool input exceeds {MAX_INPUT_BYTES} bytes")
    for key in schema.get("required", []) if isinstance(schema.get("required"), list) else []:
        if key not in data:
            raise ValidationAppError(f"Missing required input: {str(key)[:60]}")
    properties = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
    for key, spec in properties.items():
        if key not in data or not isinstance(spec, dict):
            continue
        expected, value = spec.get("type"), data[key]
        if expected == "integer":
            ok = isinstance(value, int) and not isinstance(value, bool)
        elif expected == "number":
            ok = isinstance(value, (int, float)) and not isinstance(value, bool)
        elif expected in _JSON_TYPES:
            ok = isinstance(value, _JSON_TYPES[expected]) and not (expected != "boolean" and isinstance(value, bool))
        else:
            ok = True
        if not ok:
            raise ValidationAppError(f"Input {key!r} must be of type {expected}")
    return data


def _command(language: str, entry: str, input_name: str) -> tuple[str, str]:
    base = SANDBOX_SRC_MOUNT
    if language == "python":
        code = (
            "import runpy, sys\n"
            "sys.dont_write_bytecode = True\n"
            f"sys.argv = [{entry!r}, {base + '/' + input_name!r}]\n"
            f"runpy.run_path({base + '/' + entry!r}, run_name='__main__')\n"
        )
        return "python", code
    code = (
        f"process.argv[1] = {base + '/' + input_name!r};\n"
        f"require({base + '/' + entry!r});\n"
    )
    return "node", code


class MarketplaceToolService:
    def __init__(self, session: AsyncSession, settings: Settings | None = None):
        self._session = session
        self._settings = settings or get_settings()

    async def invoke(self, install_id: int, user_id: int, project_id: int, data: object) -> Sandbox:
        installs = MarketplaceInstallService(self._session, self._settings)
        install: Install = await installs.get_owned(install_id, user_id, for_update=True)
        listing = (await self._session.execute(select(Listing).where(Listing.id == install.listing_id))).scalar_one()
        if listing.kind != "tool":
            raise NotFoundError("Install not found")
        if install.status != InstallStatus.enabled.value:
            raise ConflictError("This tool is not enabled")
        from app.services.marketplace_entitlement_service import MarketplaceEntitlementService

        await MarketplaceEntitlementService(self._session, self._settings).require_access(user_id, listing)
        if "sandbox:execute" not in install.granted_capabilities:
            raise ConflictError("Sandbox execution has not been granted to this install")
        version = (await self._session.execute(select(Version).where(Version.id == install.version_id))).scalar_one()
        content = version.content
        validate_input(content.get("input_schema") or {}, data)
        if await ProjectRepository(self._session).get_accessible(project_id, user_id) is None:
            raise NotFoundError("Project not found")
        from app.services.organization_policy_service import OrganizationPolicyService

        await OrganizationPolicyService(self._session).ensure_integration_allowed(
            user_id, project_id, f"marketplace:{listing.slug}"
        )
        running = (await self._session.execute(
            select(func.count()).select_from(Sandbox).where(
                Sandbox.user_id == user_id,
                Sandbox.status.in_([SandboxStatus.queued.value, SandboxStatus.starting.value, SandboxStatus.running.value]),
            )
        )).scalar_one()
        if running >= MAX_CONCURRENT_PER_USER:
            raise ConflictError("Too many sandbox runs are already active; wait for one to finish")

        language = content["language"]
        entry = "tool.py" if language == "python" else "tool.js"
        runtime, command = _command(language, entry, "input.json")
        sandbox = await SandboxRepository(self._session).create(
            project_id=project_id, user_id=user_id, runtime=runtime, command=command,
            files={entry: content["code"], "input.json": json.dumps(data)},
            environment={"TOOL_INPUT_FILE": f"{SANDBOX_SRC_MOUNT}/input.json"},
            timeout_seconds=TOOL_TIMEOUT_SECONDS, max_output_bytes=_OUTPUT_CAP,
        )
        await SandboxEventRepository(self._session).add(
            sandbox_id=sandbox.id, sequence=1, event_type="sandbox_queued",
            payload={"sandbox_id": sandbox.id, "project_id": project_id, "runtime": runtime},
        )
        await OutboxRepository(self._session).add(
            task_type="sandbox", sandbox_id=sandbox.id, payload={"sandbox_id": sandbox.id},
        )
        await installs.record_usage(listing, version.id, user_id, "tool_run")
        await self._session.flush()
        return sandbox
