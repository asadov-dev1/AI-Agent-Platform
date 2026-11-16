from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.proactive import logic
from app.schemas.proactive import GoalCreate, MonitorCreate

NOW = datetime(2026, 11, 16, 23, 30, tzinfo=timezone.utc)


def test_minor_change_ignored_and_major_triggers():
    old = "price is 100 " + "x" * 500
    assert not logic.evaluate(old, old + "!", {"min_change_ratio": 0.05}).triggered
    assert logic.evaluate(old, "completely different content " * 20, {"min_change_ratio": 0.05}).triggered
    assert logic.evaluate(None, old, {}).triggered is False  # baseline


def test_volatile_fragments_are_normalized_away():
    a = logic.normalize("Updated 10:01:22 hello", [r"\d\d:\d\d:\d\d"])
    b = logic.normalize("Updated 11:59:59 hello", [r"\d\d:\d\d:\d\d"])
    assert a == b


def test_keyword_and_threshold_triggers():
    ev = logic.evaluate("in stock", "sold out. In stock soon", {"keywords": ["sold out"], "min_change_ratio": 1})
    assert ev.triggered and ev.severity in ("warning", "critical")
    ev = logic.evaluate("price: 120", "price: 80", {"number_pattern": r"price: ([\d,.]+)", "number_below": 100, "min_change_ratio": 1})
    assert ev.triggered and ev.severity == "critical"


def _prefs(**kw):
    base = dict(in_app_enabled=True, min_severity="info", muted_kinds=[], timezone="UTC", quiet_enabled=True,
                quiet_start_minute=1320, quiet_end_minute=420, critical_bypass_quiet=True, max_per_hour=2)
    return SimpleNamespace(**{**base, **kw})


def test_quiet_hours_wrap_midnight_hold_and_critical_bypass():
    assert logic.in_quiet_hours(NOW, "UTC", 1320, 420)
    d = logic.gate_notification(_prefs(), "info", "monitor.change", NOW, 0)
    assert d.action == "hold" and d.hold_minutes == 450  # 23:30 -> 07:00
    assert logic.gate_notification(_prefs(), "critical", "monitor.alert", NOW, 0).action == "deliver"
    assert logic.gate_notification(_prefs(critical_bypass_quiet=False), "critical", "x", NOW, 0).action == "hold"


def test_gating_drop_and_cap():
    noon = NOW.replace(hour=12)
    assert logic.gate_notification(_prefs(), "info", "k", noon, 0).action == "deliver"
    assert logic.gate_notification(_prefs(min_severity="warning"), "info", "k", noon, 0).action == "drop"
    assert logic.gate_notification(_prefs(muted_kinds=["k"]), "critical", "k", noon, 0).action == "drop"
    assert logic.gate_notification(_prefs(), "info", "k", noon, 2).action == "hold"
    assert logic.gate_notification(None, "info", "k", noon, 99).action == "deliver"


def test_priority_orders_by_deadline_importance_context():
    soon, _ = logic.priority_score(importance=3, deadline_at=NOW + timedelta(hours=10), progress=10, now=NOW)
    far, _ = logic.priority_score(importance=3, deadline_at=NOW + timedelta(days=30), progress=10, now=NOW)
    important, _ = logic.priority_score(importance=5, deadline_at=None, progress=0, now=NOW)
    overdue, reasons = logic.priority_score(importance=2, deadline_at=NOW - timedelta(hours=1), progress=0, now=NOW)
    alerted, _ = logic.priority_score(importance=3, deadline_at=None, progress=0, now=NOW, unread_alerts=2)
    plain, _ = logic.priority_score(importance=3, deadline_at=None, progress=0, now=NOW)
    assert soon > far and overdue > far and alerted > plain and important > plain
    assert "overdue" in reasons


def test_schema_guards():
    with pytest.raises(ValidationError):
        MonitorCreate(name="x", kind="web", target="http://example.com")
    with pytest.raises(ValidationError):
        MonitorCreate(name="x", kind="api", target="https://e.com/a", interval_minutes=1)
    with pytest.raises(ValidationError):
        GoalCreate(title="Recurring", interval_minutes=60)
    with pytest.raises(ValidationError):
        MonitorCreate(name="x", kind="web", target="https://e.com", config={"ignore_patterns": ["("]})
