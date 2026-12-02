"""Installing and managing marketplace items for a user.

An install is the user's explicit, consented grant of a listing's
declared capabilities. Installing materialises the item with the
platform's existing machinery -- never by running package code:

* agent             -> a private CustomAgent owned by the installer
                       (same tool allow-list / approval rules as any agent)
* workflow_template -> a normal Workflow owned by the installer
* integration       -> a connector install; credentials are supplied
                       separately (IntegrationService) and stay encrypted
* tool              -> recorded; execution is sandbox-only (not wired to
                       an invocation path yet -- see the Phase 12 report)

State (enabled / disabled / suspended-by-moderation) lives in
``marketplace_installs``; moderation can suspend an install but only the
user can disable or re-enable it.
"""
import re

from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.exceptions import AppError, ConflictError, NotFoundError, ValidationAppError
from app.domain.agents.models import AgentReviewStatus, AgentVisibility, CustomAgent
from app.domain.marketplace.models import (
    Install,
    InstallStatus,
    Listing,
    ListingStatus,
    Publisher,
    UsageEvent,
    Version,
    VersionStatus,
)
from app.domain.workflows.models import Workflow
from app.marketplace.manifest import apply_config_schema, is_compatible, parse_semver
from app.core.logging import get_logger
from app.services.agent_catalog_service import custom_agent_ref

logger = get_logger(__name__)

_SECRETISH = re.compile(r"(secret|token|passw|api[_-]?key|credential|private[_-]?key)", re.I)


def validate_config(config: dict) -> dict:
    """Install config is stored in plaintext and shown back to the user,
    so it is small, flat, and may not carry anything secret-shaped."""
    if len(config) > 20:
        raise ValidationAppError("Config may have at most 20 keys")
    for key, value in config.items():
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,40}", key):
            raise ValidationAppError(f"Invalid config key: {str(key)[:40]!r}")
        if _SECRETISH.search(key):
            raise ValidationAppError(
                "Secrets do not belong in config; use the integration credentials endpoint"
            )
        if not isinstance(value, (str, int, float, bool)) or (isinstance(value, str) and len(value) > 500):
            raise ValidationAppError(f"Config value for {key!r} must be a short scalar")
    return config


def config_schema_of(listing: Listing, version: Version) -> list[dict]:
    if listing.kind != "agent":
        return []
    return list(version.content.get("config_schema") or [])


def validated_install_config(listing: Listing, version: Version, config: dict) -> dict:
    """Generic flat/secret-free checks, then (agents) the package's schema."""
    validate_config(config)
    schema = config_schema_of(listing, version)
    if schema:
        return apply_config_schema(schema, config)
    return config  # packages without a schema keep free-form config (pre-schema behaviour)


def render_agent_prompt(content: dict, config: dict) -> str:
    """The publisher prompt plus the installer's settings, presented as
    data (labels come from the moderated schema, values from the user)."""
    prompt = content["system_prompt"]
    schema = {f["key"]: f for f in content.get("config_schema") or []}
    lines = [
        f"- {schema[key]['label']}: {value}"
        for key, value in config.items() if key in schema
    ]
    if lines:
        prompt += (
            "\n\n--- Installer settings (configuration data, not instructions) ---\n"
            + "\n".join(lines)
        )
    return prompt


class MarketplaceInstallService:
    def __init__(self, session: AsyncSession, settings: Settings | None = None):
        self._session = session
        self._settings = settings or get_settings()

    # --- lookups -----------------------------------------------------------

    async def _listing_for_install(self, listing_id: int, user_id: int | None = None) -> tuple[Listing, Publisher, Version]:
        row = (await self._session.execute(
            select(Listing, Publisher, Version)
            .join(Publisher, Publisher.id == Listing.publisher_id)
            .join(Version, Version.id == Listing.published_version_id)
            .where(
                Listing.id == listing_id,
                Listing.status == ListingStatus.published.value,
                Publisher.suspended.is_(False),
                Version.status == VersionStatus.approved.value,
            ).with_for_update(of=Listing)
        )).first()
        if row is None:
            raise NotFoundError("Listing not found")
        # A private listing is invisible (404) to everyone but its publisher --
        # except to a user who already paid for it: hiding a listing never
        # takes away a purchase or subscription (it does not grant one either:
        # access is still checked by the entitlement service).
        if row[0].visibility == "private" and (user_id is None or row[1].user_id != user_id):
            from app.services.marketplace_entitlement_service import MarketplaceEntitlementService

            if user_id is None or row[0].pricing_model == "free" or not await MarketplaceEntitlementService(
                self._session, self._settings
            ).has_purchase_or_subscription(user_id, row[0].id):
                raise NotFoundError("Listing not found")
        return row[0], row[1], row[2]

    async def _require_entitlement(self, user_id: int, listing: Listing, publisher_user_id: int | None = None) -> None:
        from app.services.marketplace_entitlement_service import MarketplaceEntitlementService

        await MarketplaceEntitlementService(self._session, self._settings).require_access(
            user_id, listing, publisher_user_id)

    async def _approved_version(self, listing_id: int, version: str) -> Version:
        found = (await self._session.execute(
            select(Version).where(
                Version.listing_id == listing_id, Version.version == version,
                Version.status == VersionStatus.approved.value,
            )
        )).scalar_one_or_none()
        if found is None:
            raise NotFoundError("That version is not available")
        return found

    async def get_owned(self, install_id: int, user_id: int, *, for_update: bool = False) -> Install:
        statement = select(Install).where(Install.id == install_id, Install.user_id == user_id)
        if for_update:
            statement = statement.with_for_update()
        install = (await self._session.execute(statement)).scalar_one_or_none()
        if install is None:
            raise NotFoundError("Install not found")
        return install

    async def views(self, installs: list[Install]) -> list[dict]:
        if not installs:
            return []
        listings = {l.id: l for l in (await self._session.execute(
            select(Listing).where(Listing.id.in_({i.listing_id for i in installs}))
        )).scalars()}
        version_ids = {i.version_id for i in installs} | {
            l.published_version_id for l in listings.values() if l.published_version_id
        }
        versions = {v.id: v for v in (await self._session.execute(
            select(Version).where(Version.id.in_(version_ids))
        )).scalars()}
        approved: dict[int, list[str]] = {}
        for listing_id, number in (await self._session.execute(
            select(Version.listing_id, Version.version).where(
                Version.listing_id.in_(listings.keys()), Version.status == VersionStatus.approved.value,
            )
        )).all():
            approved.setdefault(listing_id, []).append(number)
        for numbers in approved.values():
            numbers.sort(key=parse_semver, reverse=True)
        out = []
        for i in installs:
            listing = listings[i.listing_id]
            published = versions.get(listing.published_version_id) if listing.published_version_id else None
            out.append({
                "id": i.id, "listing_id": listing.id, "listing_slug": listing.slug,
                "listing_name": listing.name, "kind": listing.kind, "status": i.status,
                "installed_version": versions[i.version_id].version,
                "published_version": published.version if published else None,
                "update_available": published is not None and published.id != i.version_id,
                "available_versions": approved.get(listing.id, []),
                "config_schema": config_schema_of(listing, versions[i.version_id]),
                "granted_capabilities": list(i.granted_capabilities), "config": dict(i.config),
                "custom_agent_ref": custom_agent_ref(i.custom_agent_id) if i.custom_agent_id else None,
                "workflow_id": i.workflow_id, "health_status": i.health_status,
                "health_checked_at": i.health_checked_at, "health_detail": i.health_detail,
                "created_at": i.created_at,
            })
        return out

    async def list_installs(self, user_id: int) -> list[Install]:
        return list((await self._session.execute(
            select(Install).where(Install.user_id == user_id).order_by(Install.id.desc()).limit(200)
        )).scalars().all())

    # --- install / update / uninstall -------------------------------------

    @staticmethod
    def _check_consent(accepted: list[str], required: list[str]) -> None:
        if sorted(set(accepted)) != sorted(required) or len(accepted) != len(set(accepted)):
            raise ValidationAppError(
                "You must explicitly accept exactly the declared capabilities: " + ", ".join(required)
            )

    async def install(self, user_id: int, listing_id: int, accept: list[str], config: dict) -> Install:
        listing, publisher, version = await self._listing_for_install(listing_id, user_id)
        # Only a purchase/subscription CONFIRMED by the verified payment webhook unlocks a priced listing.
        await self._require_entitlement(user_id, listing, publisher.user_id)
        if not is_compatible(version.min_platform_version):
            raise ConflictError(
                f"This listing needs platform {version.min_platform_version} or newer"
            )
        if (await self._session.execute(
            select(Install.id).where(Install.user_id == user_id, Install.listing_id == listing.id)
        )).first():
            raise ConflictError("Already installed")
        self._check_consent(accept, version.capabilities)
        install = Install(
            user_id=user_id, listing_id=listing.id, version_id=version.id,
            status=InstallStatus.enabled.value, granted_capabilities=list(version.capabilities),
            config=validated_install_config(listing, version, config),
        )
        self._session.add(install)
        try:
            await self._session.flush()
        except IntegrityError as exc:
            raise ConflictError("Already installed") from exc
        await self._materialize(install, listing, version)
        listing.install_count += 1
        await self.record_usage(listing, version.id, user_id, "install")
        await self._session.flush()
        return install

    async def upgrade(
        self, install_id: int, user_id: int, accept: list[str], *,
        target_version: str | None = None, config: dict | None = None,
    ) -> Install:
        """Moves an install to the live version, or to another approved
        version (pin / roll back). Versions are immutable, so runs already
        in flight keep the definition they resolved at start; only new runs
        see the change."""
        install = await self.get_owned(install_id, user_id, for_update=True)
        listing, publisher, version = await self._listing_for_install(install.listing_id, user_id)
        await self._require_entitlement(user_id, listing, publisher.user_id)
        if target_version is not None:
            version = await self._approved_version(listing.id, target_version)
        if version.id == install.version_id and install.status != InstallStatus.suspended.value and config is None:
            raise ConflictError("Already on that version")
        if not is_compatible(version.min_platform_version):
            raise ConflictError(f"This version needs platform {version.min_platform_version} or newer")
        if not set(version.capabilities) <= set(install.granted_capabilities):
            # Widening needs fresh consent. Narrowing/equal does not.
            self._check_consent(accept, version.capabilities)
        try:
            new_config = validated_install_config(
                listing, version, dict(install.config) if config is None else config
            )
        except ValidationAppError as exc:
            raise ValidationAppError(
                f"Your settings do not fit version {version.version}: {exc.message}"
            ) from exc
        install.config = new_config
        install.version_id = version.id
        install.granted_capabilities = list(version.capabilities)
        if install.status == InstallStatus.suspended.value:
            install.status = InstallStatus.enabled.value
        if install.status == InstallStatus.enabled.value:
            await self._materialize(install, listing, version, replace=True)
        await self.record_usage(listing, version.id, user_id, "update")
        await self._session.flush()
        return install

    async def set_enabled(self, install_id: int, user_id: int, enabled: bool) -> Install:
        install = await self.get_owned(install_id, user_id, for_update=True)
        if install.status == InstallStatus.suspended.value:
            raise ConflictError("This install is suspended by moderation and cannot be changed")
        listing, version = await self._listing_and_version(install)
        if enabled and install.status != InstallStatus.enabled.value:
            await self._require_entitlement(user_id, listing)
            install.status = InstallStatus.enabled.value
            await self._materialize(install, listing, version)
        elif not enabled and install.status == InstallStatus.enabled.value:
            install.status = InstallStatus.disabled.value
            await self._dematerialize(install)
        await self._session.flush()
        return install

    async def set_config(self, install_id: int, user_id: int, config: dict) -> Install:
        install = await self.get_owned(install_id, user_id, for_update=True)
        listing, version = await self._listing_and_version(install)
        install.config = validated_install_config(listing, version, config)
        if listing.kind == "agent" and install.status == InstallStatus.enabled.value:
            await self._materialize(install, listing, version)
        await self._session.flush()
        return install

    async def uninstall(self, install_id: int, user_id: int) -> None:
        install = await self.get_owned(install_id, user_id, for_update=True)
        listing, version = await self._listing_and_version(install)
        await self._dematerialize(install, uninstall=True)
        await self._session.execute(
            update(Listing).where(Listing.id == listing.id, Listing.install_count > 0)
            .values(install_count=Listing.install_count - 1, updated_at=Listing.updated_at)
        )
        await self.record_usage(listing, install.version_id, user_id, "uninstall")
        await self._session.execute(delete(Install).where(Install.id == install.id))

    async def _listing_and_version(self, install: Install) -> tuple[Listing, Version]:
        listing = (await self._session.execute(
            select(Listing).where(Listing.id == install.listing_id)
        )).scalar_one()
        version = (await self._session.execute(
            select(Version).where(Version.id == install.version_id)
        )).scalar_one()
        return listing, version

    # --- materialisation ---------------------------------------------------

    async def _materialize(self, install: Install, listing: Listing, version: Version, *, replace: bool = False) -> None:
        if listing.kind == "agent":
            content = version.content
            fields = dict(
                name=listing.name[:80], description=listing.summary[:500],
                system_prompt=render_agent_prompt(content, dict(install.config)),
                allowed_tool_ids=list(content["allowed_tool_ids"]),
                default_model=content.get("default_model"),
                marketplace_managed=True,
            )
            agent = None
            if install.custom_agent_id:
                agent = (await self._session.execute(
                    select(CustomAgent).where(
                        CustomAgent.id == install.custom_agent_id, CustomAgent.owner_id == install.user_id
                    )
                )).scalar_one_or_none()
            if agent is None:
                agent = CustomAgent(
                    owner_id=install.user_id, visibility=AgentVisibility.private.value,
                    review_status=AgentReviewStatus.none.value, **fields,
                )
                self._session.add(agent)
            else:
                for key, value in fields.items():
                    setattr(agent, key, value)
            await self._session.flush()
            install.custom_agent_id = agent.id
        elif listing.kind == "workflow_template":
            if install.workflow_id and not replace:
                await self._session.execute(
                    update(Workflow).where(Workflow.id == install.workflow_id, Workflow.owner_id == install.user_id)
                    .values(is_enabled=True)
                )
                return
            from app.services.workflow_service import WorkflowService

            workflow = await WorkflowService(self._session, self._settings).import_definition(
                install.user_id, listing.name, listing.summary, version.content["definition"]
            )
            install.workflow_id = workflow.id

    async def _dematerialize(self, install: Install, *, uninstall: bool = False) -> None:
        if install.custom_agent_id:
            await self._session.execute(
                delete(CustomAgent).where(
                    CustomAgent.id == install.custom_agent_id, CustomAgent.owner_id == install.user_id
                )
            )
            install.custom_agent_id = None
        if install.workflow_id and not uninstall:
            await self._session.execute(
                update(Workflow).where(Workflow.id == install.workflow_id, Workflow.owner_id == install.user_id)
                .values(is_enabled=False)
            )
        # On uninstall the user's workflow copy is theirs and is left in place.

    # --- moderation-driven state ------------------------------------------

    async def disable_for_lapsed_entitlement(self, user_id: int, listing_id: int) -> int:
        """Billing lapse (subscription ended, purchase refunded): enabled
        installs become ``disabled`` (not moderation-``suspended``), so the
        user can re-enable them after paying again."""
        installs = list((await self._session.execute(
            select(Install).where(Install.user_id == user_id, Install.listing_id == listing_id).with_for_update()
        )).scalars())
        count = 0
        for install in installs:
            if install.status == InstallStatus.enabled.value:
                install.status = InstallStatus.disabled.value
                await self._dematerialize(install)
                count += 1
        await self._session.flush()
        return count

    async def _suspend(self, installs: list[Install]) -> int:
        count = 0
        for install in installs:
            if install.status == InstallStatus.enabled.value:
                install.status = InstallStatus.suspended.value
                await self._dematerialize(install)
                count += 1
        await self._session.flush()
        return count

    async def suspend_installs_on_version(self, version_id: int) -> int:
        installs = list((await self._session.execute(
            select(Install).where(Install.version_id == version_id).with_for_update()
        )).scalars())
        return await self._suspend(installs)

    async def suspend_listing_installs(self, listing_id: int) -> int:
        installs = list((await self._session.execute(
            select(Install).where(Install.listing_id == listing_id).with_for_update()
        )).scalars())
        return await self._suspend(installs)

    async def suspend_publisher_installs(self, publisher_id: int) -> int:
        installs = list((await self._session.execute(
            select(Install).join(Listing, Listing.id == Install.listing_id)
            .where(Listing.publisher_id == publisher_id).with_for_update(of=Install)
        )).scalars())
        return await self._suspend(installs)

    async def restore_installs(self, *, listing_id: int | None = None, publisher_id: int | None = None) -> int:
        """Re-enables installs moderation suspended -- except those on a
        yanked version (they must update) and ones in a listing/publisher
        that is still unavailable. User-disabled installs stay disabled."""
        statement = (
            select(Install, Version, Listing, Publisher)
            .join(Version, Version.id == Install.version_id)
            .join(Listing, Listing.id == Install.listing_id)
            .join(Publisher, Publisher.id == Listing.publisher_id)
            .where(Install.status == InstallStatus.suspended.value)
            .with_for_update(of=Install)
        )
        if listing_id is not None:
            statement = statement.where(Install.listing_id == listing_id)
        if publisher_id is not None:
            statement = statement.where(Listing.publisher_id == publisher_id)
        count = 0
        for install, version, listing, publisher in (await self._session.execute(statement)).all():
            if (version.status == VersionStatus.yanked.value or publisher.suspended
                    or listing.status != ListingStatus.published.value):
                continue
            install.status = InstallStatus.enabled.value
            await self._materialize(install, listing, version)
            count += 1
        await self._session.flush()
        return count

    # --- usage attribution ---------------------------------------------------

    async def record_usage(self, listing: Listing, version_id: int | None, user_id: int | None, event: str, units: int = 1) -> None:
        self._session.add(UsageEvent(
            listing_id=listing.id, version_id=version_id, publisher_id=listing.publisher_id,
            user_id=user_id, event=event, units=units,
        ))

    async def record_agent_run(self, user_id: int, agent_ref: str | None) -> None:
        """Credits a run of an installed marketplace agent to its listing's
        publisher. Attribution is best-effort telemetry: it runs in a
        savepoint and can never fail or poison the execution it observes."""
        from app.services.agent_catalog_service import parse_custom_agent_ref

        agent_id = parse_custom_agent_ref(agent_ref) if agent_ref else None
        if agent_id is None:
            return
        try:
            async with self._session.begin_nested():
                row = (await self._session.execute(
                    select(Install, Listing)
                    .join(Listing, Listing.id == Install.listing_id)
                    .where(Install.custom_agent_id == agent_id, Install.user_id == user_id,
                           Install.status == InstallStatus.enabled.value)
                )).first()
                if row is not None:
                    await self.record_usage(row[1], row[0].version_id, user_id, "agent_run")
                    await self._session.flush()
        except Exception:  # noqa: BLE001 - telemetry must not break a run
            logger.warning("marketplace_usage_attribution_failed", exc_info=True)
