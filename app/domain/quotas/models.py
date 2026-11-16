from datetime import datetime
from decimal import Decimal

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, Integer, Numeric, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class UserQuota(Base):
    """Per-user overrides of the platform's default usage limits.

    A NULL column means "inherit the platform default" (QUOTA_DEFAULT_*
    settings). 0 means "unlimited" -- the same meaning 0 has in the
    settings, so one rule covers both places.
    """

    __tablename__ = "user_quotas"
    __table_args__ = (
        CheckConstraint(
            "monthly_token_limit IS NULL OR monthly_token_limit >= 0",
            name="ck_user_quotas_monthly_token_limit",
        ),
        CheckConstraint(
            "monthly_cost_limit_usd IS NULL OR monthly_cost_limit_usd >= 0",
            name="ck_user_quotas_monthly_cost_limit_usd",
        ),
        CheckConstraint(
            "daily_message_limit IS NULL OR daily_message_limit >= 0",
            name="ck_user_quotas_daily_message_limit",
        ),
    )

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    monthly_token_limit: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    monthly_cost_limit_usd: Mapped[Decimal | None] = mapped_column(
        Numeric(12, 6), nullable=True
    )
    daily_message_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    updated_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
