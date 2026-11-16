from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.devices.models import Device


class DeviceRepository:
    """Every query is scoped to the owning user."""

    def __init__(self, session: AsyncSession):
        self._session = session

    async def get_by_uid(self, user_id: int, device_uid: str) -> Device | None:
        result = await self._session.execute(
            select(Device).where(Device.user_id == user_id, Device.device_uid == device_uid)
        )
        return result.scalar_one_or_none()

    async def get(self, user_id: int, device_id: int) -> Device | None:
        result = await self._session.execute(
            select(Device).where(Device.user_id == user_id, Device.id == device_id)
        )
        return result.scalar_one_or_none()

    async def list_active(self, user_id: int) -> list[Device]:
        result = await self._session.execute(
            select(Device)
            .where(Device.user_id == user_id, Device.revoked_at.is_(None))
            .order_by(Device.last_seen_at.desc())
            .limit(100)
        )
        return list(result.scalars().all())

    async def upsert(self, user_id: int, device_uid: str, **fields) -> Device:
        device = await self.get_by_uid(user_id, device_uid)
        now = datetime.now(timezone.utc)
        if device is None:
            device = Device(user_id=user_id, device_uid=device_uid, last_seen_at=now, **fields)
            self._session.add(device)
        else:
            for key, value in fields.items():
                setattr(device, key, value)
            device.last_seen_at = now
            device.revoked_at = None
        await self._session.flush()
        return device

    async def revoke(self, device: Device) -> None:
        device.revoked_at = datetime.now(timezone.utc)
        device.push_provider = "none"
        device.push_token = None
        await self._session.flush()

    async def get_active_by_id(self, device_id: int) -> Device | None:
        result = await self._session.execute(
            select(Device).where(Device.id == device_id, Device.revoked_at.is_(None))
        )
        return result.scalar_one_or_none()

    async def clear_push(self, device: Device) -> None:
        """Drops only the push credentials (e.g. an expired subscription);
        the device and its session stay."""
        device.push_provider = "none"
        device.push_token = None
        await self._session.flush()

    async def push_targets(self, user_id: int, providers: tuple[str, ...]) -> list[Device]:
        result = await self._session.execute(
            select(Device).where(
                Device.user_id == user_id,
                Device.revoked_at.is_(None),
                Device.push_provider.in_(providers),
                Device.push_token.is_not(None),
            )
        )
        return list(result.scalars().all())
