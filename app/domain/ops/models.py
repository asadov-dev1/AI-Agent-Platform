"""Operations tables: alert rule overrides, alert events, audit seals.

Durable truth for operations lives here (PostgreSQL), never in Redis. Rule
*definitions* (what is measured) live in code (app/services/alert_rules.py);
the table stores only the operator's overrides of thresholds/enablement.
"""
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger, Boolean, CheckConstraint, DateTime, ForeignKey, Index, Integer, Numeric, String, func, text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base

ALERT_SEVERITIES = ("info", "warn", "page")


class OpsAlertRule(Base):
    __tablename__ = "ops_alert_rules"
    __table_args__ = (
        CheckConstraint("severity IN ('info','warn','page')", name="ck_ops_alert_rules_severity"),
        CheckConstraint("threshold >= 0", name="ck_ops_alert_rules_threshold"),
    )

    rule_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    threshold: Mapped[Decimal | None] = mapped_column(Numeric(18, 6), nullable=True)
    severity: Mapped[str | None] = mapped_column(String(8), nullable=True)
    cooldown_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    updated_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class OpsAlertEvent(Base):
    """One incident per (rule, subject): firing until the condition clears."""

    __tablename__ = "ops_alert_events"
    __table_args__ = (
        CheckConstraint("severity IN ('info','warn','page')", name="ck_ops_alert_events_severity"),
        CheckConstraint("status IN ('firing','resolved')", name="ck_ops_alert_events_status"),
        # At most one open incident per fingerprint: repeated evaluations
        # update it instead of piling up duplicate alerts.
        Index("uq_ops_alert_events_open", "fingerprint", unique=True, postgresql_where=text("status = 'firing'")),
        Index("ix_ops_alert_events_status_id", "status", "id"),
        Index("ix_ops_alert_events_rule_key_id", "rule_key", "id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    rule_key: Mapped[str] = mapped_column(String(64), nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(160), nullable=False)
    severity: Mapped[str] = mapped_column(String(8), nullable=False)
    status: Mapped[str] = mapped_column(String(10), nullable=False, server_default="firing")
    value: Mapped[Decimal | None] = mapped_column(Numeric(24, 6), nullable=True)
    threshold: Mapped[Decimal | None] = mapped_column(Numeric(18, 6), nullable=True)
    summary: Mapped[str] = mapped_column(String(300), nullable=False)
    details: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    first_fired_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    notify_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    acknowledged_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AuditSeal(Base):
    """Tamper-evidence checkpoint over a contiguous range of audit_logs.

    ``chain_hash`` = SHA-256 over (previous seal's chain_hash, range digest of
    every row's canonical form); ``mac`` = HMAC (key derived from
    APP_SECRET_KEY) over the seal itself. Editing, deleting or inserting a
    sealed audit row, or rewriting/removing a seal, breaks verification.
    """

    __tablename__ = "audit_seals"
    __table_args__ = (Index("uq_audit_seals_last_audit_id", "last_audit_id", unique=True),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    first_audit_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    last_audit_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    row_count: Mapped[int] = mapped_column(Integer, nullable=False)
    chain_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    mac: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
