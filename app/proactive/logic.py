"""Pure decision logic for proactive intelligence (no I/O, fully unit-testable):
change detection, trigger evaluation, notification gating and task priority."""
import hashlib
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from difflib import SequenceMatcher
from zoneinfo import ZoneInfo

SEVERITIES = ("info", "warning", "critical")
_SEV_RANK = {s: i for i, s in enumerate(SEVERITIES)}
_MAX_SNAPSHOT = 20_000


def severity_rank(severity: str) -> int:
    return _SEV_RANK.get(severity, 0)


def normalize(text: str, ignore_patterns: list[str]) -> str:
    """Strips volatile fragments (timestamps, counters) so they never count as change."""
    for pattern in ignore_patterns:
        try:
            text = re.sub(pattern, "", text)
        except re.error:
            continue
    return re.sub(r"\s+", " ", text).strip()[:_MAX_SNAPSHOT]


def content_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def change_ratio(old: str, new: str) -> float:
    if old == new:
        return 0.0
    if not old or not new:
        return 1.0
    # quick_ratio is an upper bound that is cheap on 20k chars.
    return round(1.0 - SequenceMatcher(None, old, new, autojunk=True).quick_ratio(), 4)


def diff_excerpt(old: str, new: str, limit: int = 300) -> str:
    sm = SequenceMatcher(None, old, new, autojunk=True)
    parts = []
    for tag, _i1, _i2, j1, j2 in sm.get_opcodes():
        if tag in ("insert", "replace"):
            parts.append("+" + new[j1:j2][:120])
        if sum(map(len, parts)) > limit:
            break
    return " ".join(parts)[:limit]


@dataclass
class Evaluation:
    changed: bool = False
    triggered: bool = False
    severity: str = "info"
    ratio: float = 0.0
    reasons: list[str] = field(default_factory=list)


def evaluate(old: str | None, new: str, config: dict) -> Evaluation:
    """Decides whether a new observation is a *meaningful* change.

    config keys: min_change_ratio, keywords (appear), absent_keywords
    (disappear), number_below / number_above (+ number_pattern) for
    threshold triggers.
    """
    ev = Evaluation()
    if old is None:  # baseline observation
        ev.reasons.append("baseline recorded")
        return ev
    ev.ratio = change_ratio(old, new)
    ev.changed = old != new
    min_ratio = float(config.get("min_change_ratio", 0.01))
    if ev.changed and ev.ratio >= min_ratio:
        ev.triggered = True
        ev.reasons.append(f"content changed ({ev.ratio:.1%})")
        ev.severity = "warning" if ev.ratio >= 0.25 else "info"
    low_new, low_old = new.lower(), old.lower()
    for kw in config.get("keywords", []):
        k = kw.lower()
        if k in low_new and k not in low_old:
            ev.triggered, ev.severity = True, "critical" if config.get("keyword_severity") == "critical" else max(ev.severity, "warning", key=severity_rank)
            ev.reasons.append(f"keyword appeared: {kw}")
    for kw in config.get("absent_keywords", []):
        k = kw.lower()
        if k in low_old and k not in low_new:
            ev.triggered, ev.severity = True, max(ev.severity, "warning", key=severity_rank)
            ev.reasons.append(f"keyword disappeared: {kw}")
    pattern = config.get("number_pattern")
    if pattern and (config.get("number_below") is not None or config.get("number_above") is not None):
        try:
            m = re.search(pattern, new)
            value = float(m.group(1).replace(",", "")) if m else None
        except (re.error, ValueError, IndexError):
            value = None
        if value is not None:
            below, above = config.get("number_below"), config.get("number_above")
            if below is not None and value < below:
                ev.triggered, ev.severity = True, "critical"
                ev.reasons.append(f"value {value:g} fell below {below:g}")
            if above is not None and value > above:
                ev.triggered, ev.severity = True, "critical"
                ev.reasons.append(f"value {value:g} rose above {above:g}")
    if not ev.triggered and ev.changed:
        ev.reasons.append(f"minor change ignored ({ev.ratio:.1%} < {min_ratio:.1%})")
    return ev


def in_quiet_hours(now: datetime, tz: str, start_minute: int, end_minute: int) -> bool:
    try:
        local = now.astimezone(ZoneInfo(tz))
    except Exception:  # unknown zone -> UTC
        local = now.astimezone(timezone.utc)
    minute = local.hour * 60 + local.minute
    if start_minute == end_minute:
        return False
    if start_minute < end_minute:
        return start_minute <= minute < end_minute
    return minute >= start_minute or minute < end_minute  # wraps midnight


def minutes_until_quiet_end(now: datetime, tz: str, end_minute: int) -> int:
    try:
        local = now.astimezone(ZoneInfo(tz))
    except Exception:
        local = now.astimezone(timezone.utc)
    return ((end_minute - (local.hour * 60 + local.minute)) % 1440) or 1440


@dataclass
class Decision:
    action: str  # deliver | hold | drop
    reason: str = ""
    hold_minutes: int = 0


def gate_notification(prefs, severity: str, kind: str, now: datetime, sent_last_hour: int) -> Decision:
    """prefs: any object with NotificationPreference's attributes (or None = defaults)."""
    if prefs is None:
        return Decision("deliver")
    if not prefs.in_app_enabled:
        return Decision("drop", "in-app delivery disabled")
    if kind in (prefs.muted_kinds or []):
        return Decision("drop", f"kind muted: {kind}")
    if severity_rank(severity) < severity_rank(prefs.min_severity):
        return Decision("drop", "below minimum severity")
    critical_bypass = severity == "critical" and prefs.critical_bypass_quiet
    if (
        prefs.quiet_enabled
        and not critical_bypass
        and in_quiet_hours(now, prefs.timezone, prefs.quiet_start_minute, prefs.quiet_end_minute)
    ):
        return Decision("hold", "quiet hours", minutes_until_quiet_end(now, prefs.timezone, prefs.quiet_end_minute))
    if sent_last_hour >= prefs.max_per_hour and not critical_bypass:
        return Decision("hold", "hourly delivery cap", 60)
    return Decision("deliver")


def priority_score(
    *, importance: int, deadline_at: datetime | None, progress: int, now: datetime,
    unread_alerts: int = 0, stalled_days: float = 0.0,
) -> tuple[float, list[str]]:
    """0-100 score from deadline pressure, importance, remaining work and context
    (alerts raised by linked monitors, staleness)."""
    reasons: list[str] = []
    score = importance * 8.0  # 8..40
    if importance >= 4:
        reasons.append("high importance")
    if deadline_at is not None:
        hours = (deadline_at - now).total_seconds() / 3600
        if hours <= 0:
            score += 40
            reasons.append("overdue")
        elif hours <= 24:
            score += 35
            reasons.append("due within 24h")
        elif hours <= 72:
            score += 25
            reasons.append("due within 3 days")
        elif hours <= 168:
            score += 15
            reasons.append("due within a week")
        else:
            score += 5
        # Little progress with a near deadline is riskier.
        if hours <= 72 and progress < 50:
            score += 10
            reasons.append("behind for its deadline")
    if unread_alerts:
        score += min(10, 4 * unread_alerts)
        reasons.append(f"{unread_alerts} unread alert(s) from linked monitors")
    if stalled_days >= 7:
        score += 5
        reasons.append("no activity for a week")
    score *= 1.0 - 0.3 * (progress / 100)  # nearly done work yields slightly
    return round(min(score, 100.0), 1), reasons


def milestone_progress(milestones: list[dict]) -> int | None:
    if not milestones:
        return None
    return round(100 * sum(1 for m in milestones if m.get("done")) / len(milestones))
