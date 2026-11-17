"""Proactive intelligence: scheduled monitors, recurring goals, smart
notifications.

Reuses the existing platform pieces instead of adding new machinery:
Celery Beat only wakes the dispatchers (see celery_app.py); outbound
fetches go through the SSRF-hardened ``fetch_public_page`` and the
Research Lab's ``run_search``; triggered monitors start workflows via
``WorkflowService.emit_event`` (so workflow approval gates still
apply); recurring goals start autonomous goal runs with plan approval
forced on; notifications go through ``NotificationService`` after the
user's preferences have been applied.
"""
import hashlib
import hmac
import json
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.concurrency import ensure_unmodified
from app.core.config import Settings, get_settings
from app.core.exceptions import (
    ConflictError,
    NotFoundError,
    QuotaExceededError,
    ValidationAppError,
)
from app.core.logging import get_logger
from app.database.session import new_worker_session_context
from app.domain.proactive.models import (
    GoalEvent,
    HeldNotification,
    Monitor,
    MonitorCheck,
    NotificationPreference,
    ProactiveGoal,
)
from app.proactive import logic
from app.repositories.proactive_repository import ProactiveRepository
from app.schemas.proactive import (
    GoalCreate,
    GoalUpdate,
    MonitorCreate,
    MonitorUpdate,
    PreferencesPayload,
)
from app.schemas.workflows import GoalRunRequest
from app.services import email_service
from app.services.audit_service import AuditService
from app.services.notification_service import NotificationService
from app.tools.base import ToolExecutionError

logger = get_logger(__name__)

MAX_MONITORS_PER_USER = 50
MAX_GOALS_PER_USER = 50
KEEP_CHECKS = 200
_BATCH = 20
EMAIL_CODE_TTL = timedelta(minutes=15)
EMAIL_CODE_RESEND_AFTER = timedelta(seconds=60)
EMAIL_CODE_MAX_ATTEMPTS = 5


def _now() -> datetime:
    return datetime.now(timezone.utc)


class SmartNotifier:
    """Applies the user's notification preferences, then delivers, holds or drops."""

    def __init__(self, session: AsyncSession):
        self._s, self._repo = session, ProactiveRepository(session)

    async def send(self, user_id: int, *, kind: str, severity: str, title: str, body: str = "",
                   resource_type: str | None = None, resource_id: int | None = None) -> str:
        now = _now()
        prefs = await self._repo.prefs(user_id)
        sent = await self._repo.sent_since(user_id, now - timedelta(hours=1)) if prefs else 0
        decision = logic.gate_notification(prefs, severity, kind, now, sent)
        if decision.action == "deliver":
            await self._deliver(user_id, kind, severity, title, body, resource_type, resource_id, prefs)
        elif decision.action == "hold":
            await self._repo.add(HeldNotification(
                user_id=user_id, kind=kind[:48], severity=severity, title=title[:200], body=body[:1000],
                resource_type=resource_type, resource_id=resource_id,
                release_at=now + timedelta(minutes=decision.hold_minutes),
            ))
        return decision.action

    async def _deliver(self, user_id, kind, severity, title, body, resource_type, resource_id, prefs=None) -> None:
        label = {"critical": "[Critical] ", "warning": "[Warning] "}.get(severity, "")
        note = await NotificationService(self._s).notify(
            user_id, kind=kind, title=f"{label}{title}", body=body,
            resource_type=resource_type, resource_id=resource_id,
        )
        if (
            prefs is not None and prefs.email_enabled and prefs.email_verified
            and logic.severity_rank(severity) >= logic.severity_rank(prefs.email_min_severity)
        ):
            # The stored (sanitized, truncated) notification text, not the raw input.
            email_service.schedule_after_commit(
                self._s, prefs.email_address, note.title, _email_body(note.body, note.id))

    async def release_due(self) -> int:
        released = 0
        for held in await self._repo.due_held(100):
            prefs = await self._repo.prefs(held.user_id)
            now = _now()
            sent = await self._repo.sent_since(held.user_id, now - timedelta(hours=1))
            d = logic.gate_notification(prefs, held.severity, held.kind, now, sent)
            if d.action == "hold":
                held.release_at = now + timedelta(minutes=d.hold_minutes)
                continue
            if d.action == "deliver":
                await self._deliver(held.user_id, held.kind, held.severity, held.title, held.body,
                                    held.resource_type, held.resource_id, prefs)
                released += 1
            await self._s.delete(held)
        return released


def _email_body(body: str, notification_id: int) -> str:
    base = get_settings().public_app_url.rstrip("/")
    link = f"\n\nOpen: {base}/notifications#{notification_id}" if base else ""
    return (f"{body}{link}\n\n--\nYou receive this because email notifications are enabled "
            "in your notification preferences.")


def _code_hash(user_id: int, code: str) -> str:
    key = get_settings().app_secret_key.encode()
    return hmac.new(key, f"email-verify:{user_id}:{code}".encode(), hashlib.sha256).hexdigest()


class ProactiveService:
    def __init__(self, session: AsyncSession, settings: Settings | None = None):
        self._s = session
        self._settings = settings or get_settings()
        self._repo = ProactiveRepository(session)

    # ------------------------------------------------------------ monitors
    async def create_monitor(self, owner_id: int, p: MonitorCreate) -> Monitor:
        if await self._repo.count_monitors(owner_id) >= MAX_MONITORS_PER_USER:
            raise QuotaExceededError(f"At most {MAX_MONITORS_PER_USER} monitors are allowed")
        if p.kind == "research" and not self._settings.research_search_provider:
            raise ValidationAppError("Web search is not configured on this platform")
        if p.goal_id is not None and await self._repo.goal(p.goal_id, owner_id) is None:
            raise NotFoundError("Goal not found")
        monitor = await self._repo.add(Monitor(
            owner_id=owner_id, goal_id=p.goal_id, name=p.name, kind=p.kind, target=p.target,
            config=p.config.model_dump(), interval_minutes=p.interval_minutes,
            trigger_event=p.trigger_event, next_run_at=_now(),  # baseline check on the next tick
        ))
        await AuditService(self._s).record("monitor.create", actor_user_id=owner_id,
                                           resource_type="monitor", resource_id=monitor.id,
                                           details={"kind": p.kind})
        return monitor

    async def get_monitor(self, monitor_id: int, owner_id: int) -> Monitor:
        m = await self._repo.monitor(monitor_id, owner_id)
        if m is None or m.status == "cancelled":
            raise NotFoundError("Monitor not found")
        return m

    async def update_monitor(self, monitor_id: int, owner_id: int, p: MonitorUpdate) -> Monitor:
        m = await self.get_monitor(monitor_id, owner_id)
        data = p.model_dump(exclude_unset=True)
        if "config" in data and p.config is not None:
            m.config = p.config.model_dump()
        if data.get("goal_id") is not None and await self._repo.goal(data["goal_id"], owner_id) is None:
            raise NotFoundError("Goal not found")
        for key in ("name", "interval_minutes", "trigger_event", "goal_id"):
            if key in data:
                setattr(m, key, data[key])
        await self._s.flush()
        return m

    async def set_monitor_status(self, monitor_id: int, owner_id: int, action: str) -> Monitor:
        m = await self.get_monitor(monitor_id, owner_id)
        if action == "pause":
            m.status, m.next_run_at = "paused", None
        elif action == "resume":
            if m.status == "paused":
                m.status, m.next_run_at, m.consecutive_failures = "active", _now(), 0
        elif action == "cancel":
            m.status, m.next_run_at = "cancelled", None
        await AuditService(self._s).record(f"monitor.{action}", actor_user_id=owner_id,
                                           resource_type="monitor", resource_id=m.id)
        await self._s.flush()
        return m

    async def check_now(self, monitor_id: int, owner_id: int) -> Monitor:
        m = await self.get_monitor(monitor_id, owner_id)
        if m.status != "active":
            raise ConflictError("Only active monitors can be checked; resume it first")
        m.next_run_at = _now()  # the next dispatcher tick runs it
        await self._s.flush()
        return m

    # -- one check (worker side)
    async def _observe(self, m: Monitor) -> tuple[str, dict]:
        """Returns (normalized observation, extra) or raises ToolExecutionError."""
        cfg = m.config or {}
        if m.kind == "research":
            from app.tools.web_search_tool import run_search
            hits = await run_search(self._settings, m.target, cfg.get("recency", "week"))
            return "\n".join(h.url for h in hits), {"hits": {h.url: h.title for h in hits}}
        from app.tools.http_fetch_tool import fetch_public_page, to_plain_text
        page = await fetch_public_page(m.target)
        body = page.body
        if m.kind == "api":
            try:
                data = json.loads(body)
            except ValueError as exc:
                raise ToolExecutionError("The endpoint did not return valid JSON.") from exc
            for part in filter(None, (cfg.get("json_path") or "").split(".")):
                if isinstance(data, dict) and part in data:
                    data = data[part]
                elif isinstance(data, list) and part.isdigit() and int(part) < len(data):
                    data = data[int(part)]
                else:
                    raise ToolExecutionError(f"json_path '{cfg['json_path']}' not found in response.")
            text = json.dumps(data, sort_keys=True, ensure_ascii=False)
        else:
            text = to_plain_text(body, page.content_type)
        return logic.normalize(text, cfg.get("ignore_patterns", [])), {}

    async def run_check(self, monitor_id: int) -> str:
        m = await self._repo.lock_monitor(monitor_id)
        if m is None:
            return "skipped"
        started = _now()
        cfg = m.config or {}
        error: str | None = None
        ev = logic.Evaluation()
        observed, extra = "", {}
        try:
            observed, extra = await self._observe(m)
        except ToolExecutionError as exc:
            error = str(exc)[:500]
        except Exception:  # never let one monitor poison the worker
            logger.exception("monitor_check_unexpected", extra={"monitor_id": m.id})
            error = "Unexpected error while checking."
        notifier = SmartNotifier(self._s)
        notified, summary, severity = False, "", "info"
        recovered = False
        if error is None:
            recovered = m.consecutive_failures >= cfg.get("failure_threshold", 3)
            m.consecutive_failures = 0
            if m.kind == "research":
                new_urls = [u for u in extra["hits"] if u not in (m.sources or {})]
                first = m.last_hash is None
                m.sources = {**(m.sources or {}), **{u: {"title": extra["hits"][u][:200], "first_seen": started.isoformat()}
                                                    for u in new_urls}}
                m.sources = dict(list(m.sources.items())[-200:])
                ev = logic.Evaluation(changed=bool(new_urls) and not first, triggered=bool(new_urls) and not first,
                                      severity="info", ratio=0.0,
                                      reasons=["baseline recorded"] if first else [f"{len(new_urls)} new source(s)"])
                if ev.triggered:
                    summary = "New sources: " + "; ".join(f"{extra['hits'][u][:80]} ({u})" for u in new_urls[:5])
            else:
                ev = logic.evaluate(m.last_snapshot, observed, cfg)
                if ev.triggered:
                    summary = "; ".join(ev.reasons) + ((" | " + logic.diff_excerpt(m.last_snapshot or "", observed)) if m.last_snapshot else "")
            severity = ev.severity
            digest = logic.content_hash(observed)
            if ev.changed:
                m.last_changed_at = started
            m.last_hash, m.last_snapshot = digest, observed
            if not summary:
                summary = "; ".join(ev.reasons)
        else:
            m.consecutive_failures += 1
            summary = error
            if m.consecutive_failures == cfg.get("failure_threshold", 3):
                severity = "critical"
                ev.triggered = True
                summary = f"{m.name} has failed {m.consecutive_failures} checks in a row: {error}"
        m.last_checked_at = started
        m.check_count += 1
        m.next_run_at = started + timedelta(minutes=m.interval_minutes)
        if ev.triggered:
            action = await notifier.send(
                m.owner_id, kind="monitor.alert" if severity != "info" else "monitor.change", severity=severity,
                title=f"{m.name}: {'monitor failing' if error else 'meaningful change detected'}",
                body=summary, resource_type="monitor", resource_id=m.id,
            )
            notified = action == "deliver"
            if error is None and m.trigger_event:
                await self._emit_event(m, summary)
        elif recovered:
            await notifier.send(m.owner_id, kind="monitor.recovered", severity="info",
                                title=f"{m.name}: recovered", body="Checks are succeeding again.",
                                resource_type="monitor", resource_id=m.id)
        await self._repo.add(MonitorCheck(
            monitor_id=m.id, owner_id=m.owner_id, ok=error is None, changed=ev.changed, triggered=ev.triggered,
            severity=severity, change_ratio=ev.ratio if error is None else None,
            content_hash=m.last_hash if error is None else None, summary=summary[:2000], error=error,
            notified=notified, duration_ms=int((_now() - started).total_seconds() * 1000),
        ))
        await self._repo.prune_checks(m.id, KEEP_CHECKS)
        return "failed" if error else ("triggered" if ev.triggered else "ok")

    async def _emit_event(self, m: Monitor, summary: str) -> None:
        from app.services.workflow_service import WorkflowService
        try:
            await WorkflowService(self._s, self._settings).emit_event(
                m.owner_id, m.trigger_event, f"Monitor '{m.name}' ({m.target}) triggered: {summary}"[:8000])
        except Exception:
            logger.exception("monitor_event_emit_failed", extra={"monitor_id": m.id})

    # --------------------------------------------------------------- goals
    async def create_goal(self, owner_id: int, p: GoalCreate) -> ProactiveGoal:
        if await self._repo.count_goals(owner_id) >= MAX_GOALS_PER_USER:
            raise QuotaExceededError(f"At most {MAX_GOALS_PER_USER} open goals are allowed")
        milestones = [m.model_dump() for m in p.milestones]
        goal = await self._repo.add(ProactiveGoal(
            owner_id=owner_id, title=p.title, description=p.description, run_prompt=p.run_prompt,
            importance=p.importance, deadline_at=p.deadline_at, interval_minutes=p.interval_minutes,
            milestones=milestones, progress=logic.milestone_progress(milestones) or 0,
            next_run_at=_now() + timedelta(minutes=p.interval_minutes) if p.interval_minutes else None,
        ))
        await self._event(goal, "created", "Goal created")
        return goal

    async def get_goal(self, goal_id: int, owner_id: int) -> ProactiveGoal:
        g = await self._repo.goal(goal_id, owner_id)
        if g is None or g.status == "cancelled":
            raise NotFoundError("Goal not found")
        return g

    async def update_goal(self, goal_id: int, owner_id: int, p: GoalUpdate) -> ProactiveGoal:
        g = await self.get_goal(goal_id, owner_id)
        await ensure_unmodified(self._s, g, p.expected_updated_at, "goal")
        data = p.model_dump(exclude_unset=True)
        data.pop("expected_updated_at", None)
        note = data.pop("note", None) or ""
        for key in ("title", "description", "run_prompt", "importance", "deadline_at"):
            if key in data:
                setattr(g, key, data[key])
        if "interval_minutes" in data:
            g.interval_minutes = data["interval_minutes"]
            g.next_run_at = _now() + timedelta(minutes=g.interval_minutes) if g.interval_minutes and g.status == "active" else None
        if g.interval_minutes and not g.run_prompt:
            raise ValidationAppError("A recurring goal needs a run_prompt")
        if "milestones" in data and p.milestones is not None:
            g.milestones = [m.model_dump() for m in p.milestones]
        derived = logic.milestone_progress(g.milestones)
        if derived is not None:
            g.progress = derived
        elif "progress" in data and data["progress"] is not None:
            g.progress = data["progress"]
        if "progress" in data or "milestones" in data or note:
            await self._event(g, "progress", note, progress=g.progress)
        if g.progress >= 100 and g.status == "active":
            g.status, g.next_run_at = "completed", None
            await self._event(g, "completed", "Goal reached 100%", progress=100)
        await self._s.flush()
        return g

    async def set_goal_status(self, goal_id: int, owner_id: int, action: str) -> ProactiveGoal:
        g = await self.get_goal(goal_id, owner_id)
        if action == "pause":
            g.status, g.next_run_at = "paused", None
        elif action == "resume":
            if g.status in ("paused", "completed"):
                g.status = "active"
                g.next_run_at = _now() + timedelta(minutes=g.interval_minutes) if g.interval_minutes else None
        elif action == "cancel":
            g.status, g.next_run_at = "cancelled", None
        await self._event(g, action, "")
        await AuditService(self._s).record(f"goal.{action}", actor_user_id=owner_id,
                                           resource_type="proactive_goal", resource_id=g.id)
        await self._s.flush()
        return g

    async def _event(self, g: ProactiveGoal, kind: str, note: str, *, progress: int | None = None, run_id: int | None = None):
        await self._repo.add(GoalEvent(goal_id=g.id, owner_id=g.owner_id, kind=kind, note=note[:1000],
                                       progress=progress, run_id=run_id))

    async def priorities(self, owner_id: int) -> list[dict]:
        now = _now()
        alerts = await self._repo.unread_alerts_by_goal(owner_id)
        out = []
        for g in await self._repo.goals(owner_id, only_open=True):
            if g.status != "active":
                continue
            stalled = (now - (g.last_run_at or g.updated_at)).total_seconds() / 86400
            score, reasons = logic.priority_score(
                importance=g.importance, deadline_at=g.deadline_at, progress=g.progress, now=now,
                unread_alerts=alerts.get(g.id, 0), stalled_days=stalled)
            out.append({"goal": g, "score": score, "reasons": reasons})
        return sorted(out, key=lambda i: i["score"], reverse=True)

    # --------------------------------------------------------- preferences
    async def get_prefs(self, user_id: int) -> NotificationPreference | PreferencesPayload:
        return await self._repo.prefs(user_id) or PreferencesPayload()

    async def put_prefs(self, user_id: int, p: PreferencesPayload) -> NotificationPreference:
        row = await self._repo.prefs(user_id)
        if row is None:
            row = await self._repo.add(NotificationPreference(user_id=user_id, **p.model_dump()))
        else:
            for k, v in p.model_dump().items():
                setattr(row, k, v)
        await self._s.flush()
        return row

    async def _prefs_row(self, user_id: int) -> NotificationPreference:
        row = await self._repo.prefs(user_id)
        if row is None:
            row = await self._repo.add(NotificationPreference(user_id=user_id, **PreferencesPayload().model_dump()))
            await self._s.flush()
        return row

    async def start_email_verification(self, user_id: int, address: str) -> NotificationPreference:
        """Stores the (unverified) address and mails a 6-digit code. Nothing
        else is ever sent to an address until it is verified."""
        if not email_service.email_enabled(self._settings):
            raise ConflictError("Email delivery is not configured on this deployment")
        row = await self._prefs_row(user_id)
        now = _now()
        if row.email_code_sent_at and now - row.email_code_sent_at < EMAIL_CODE_RESEND_AFTER:
            raise ConflictError("A code was sent recently; wait a minute before requesting another")
        code = f"{secrets.randbelow(1_000_000):06d}"
        row.email_address = address
        row.email_verified_at = None
        row.email_code_hash = _code_hash(user_id, code)
        row.email_code_expires_at = now + EMAIL_CODE_TTL
        row.email_code_sent_at = now
        row.email_code_attempts = 0
        await self._s.flush()
        email_service.schedule_after_commit(
            self._s, address, "Your verification code",
            f"Your notification email verification code is {code}.\n"
            f"It expires in {int(EMAIL_CODE_TTL.total_seconds() // 60)} minutes. "
            "If you did not request this, ignore this message.")
        await AuditService(self._s).record(
            "notification_email.verification_start", actor_user_id=user_id,
            resource_type="user", resource_id=user_id)
        return row

    async def verify_email(self, user_id: int, code: str) -> NotificationPreference:
        """On failure the attempt counter is flushed before raising; the caller
        must COMMIT on ValidationAppError so the attempt cap holds."""
        row = await self._repo.prefs(user_id)
        now = _now()
        if row is None or not row.email_code_hash or not row.email_code_expires_at:
            raise ValidationAppError("No verification is pending")
        if row.email_code_expires_at <= now or row.email_code_attempts >= EMAIL_CODE_MAX_ATTEMPTS:
            row.email_code_hash = None
            await self._s.flush()
            raise ValidationAppError("The code has expired; request a new one")
        row.email_code_attempts += 1
        if not hmac.compare_digest(row.email_code_hash, _code_hash(user_id, code)):
            await self._s.flush()
            raise ValidationAppError("Incorrect code")
        row.email_verified_at = now
        row.email_code_hash = None
        row.email_code_expires_at = None
        await self._s.flush()
        await AuditService(self._s).record(
            "notification_email.verified", actor_user_id=user_id,
            resource_type="user", resource_id=user_id)
        return row

    async def remove_email(self, user_id: int) -> NotificationPreference:
        row = await self._prefs_row(user_id)
        row.email_address = row.email_verified_at = row.email_code_hash = None
        row.email_code_expires_at = None
        row.email_enabled = False
        await self._s.flush()
        return row


# ------------------------------------------------------- worker entry points
async def dispatch_due_monitors() -> list[int]:
    """Advance due monitors' cursors (so a slow check can't be re-dispatched)
    and return their ids for fan-out to ``run_monitor_check``."""
    async with new_worker_session_context() as session:
        due = await ProactiveRepository(session).lock_due_monitors(_BATCH)
        ids = []
        for m in due:
            m.next_run_at = _now() + timedelta(minutes=m.interval_minutes)
            ids.append(m.id)
        await session.commit()
    return ids


async def run_monitor(monitor_id: int) -> str:
    async with new_worker_session_context() as session:
        result = await ProactiveService(session).run_check(monitor_id)
        await session.commit()
    return result


async def dispatch_due_goals() -> int:
    """Starts autonomous goal runs for due recurring goals, then records the
    outcome of finished runs. Plan approval is always required."""
    from app.services.workflow_service import WorkflowService
    started = 0
    async with new_worker_session_context() as session:
        repo, svc = ProactiveRepository(session), ProactiveService(session)
        notifier = SmartNotifier(session)
        for goal, status in await repo.goals_with_unsynced_runs(_BATCH):
            goal.last_run_synced = True
            note = f"Run #{goal.last_run_id} {status}"
            await svc._event(goal, "run_" + status, note, progress=goal.progress, run_id=goal.last_run_id)
            await notifier.send(
                goal.owner_id, kind="goal.run", severity="warning" if status == "failed" else "info",
                title=f"Goal '{goal.title}': {note}", resource_type="proactive_goal", resource_id=goal.id)
        for goal in await repo.lock_due_goals(_BATCH):
            goal.next_run_at = _now() + timedelta(minutes=goal.interval_minutes or 1440)
            if not goal.last_run_synced or await repo.live_run_exists(goal.last_run_id):
                await svc._event(goal, "run_skipped", "Previous run still in progress or awaiting approval")
                continue
            try:
                async with session.begin_nested():
                    run = await WorkflowService(session).start_goal_run(
                        goal.owner_id,
                        GoalRunRequest(goal=f"{goal.title}\n\n{goal.run_prompt}"[:4000], require_plan_approval=True),
                        config_extra={"proactive_goal_id": goal.id},
                    )
                goal.last_run_id, goal.last_run_at, goal.last_run_synced = run.id, _now(), False
                goal.run_count += 1
                await svc._event(goal, "run_started", f"Run #{run.id} queued (plan approval required)", run_id=run.id)
                started += 1
            except (ConflictError, QuotaExceededError, ValidationAppError) as exc:
                await svc._event(goal, "run_skipped", str(exc)[:300])
        await session.commit()
    return started


async def release_held_notifications() -> int:
    async with new_worker_session_context() as session:
        n = await SmartNotifier(session).release_due()
        await session.commit()
    return n
