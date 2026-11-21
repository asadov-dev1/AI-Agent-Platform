"""Monitoring blind spots closed 2026-11-21: unconfigured backup monitoring in
production, and an orphan reaper that fails every pass or never runs."""
import json
from types import SimpleNamespace

import redis

from app.core.config import get_settings
from app.services.alert_rules import CATALOG, backup_stale, sandbox_reaper_stale
from app.workers.sandbox_reaper import REAPER_STATUS_KEY, ReaperReport, record_reaper_pass

PROD, DEV = SimpleNamespace(environment="production"), SimpleNamespace(environment="development")
WORKERS = {"by_queue": {"sandbox": 1}}


def test_unconfigured_backup_monitoring_alerts_only_in_production():
    snap = {"backup": {"configured": False}}
    assert [f.subject for f in backup_stale(snap, 93600, PROD)] == ["unconfigured"]
    assert backup_stale(snap, 93600, DEV) == []


def test_reaper_rule_states():
    r = lambda **kw: {"workers": WORKERS, "sandbox_reaper": kw}
    assert sandbox_reaper_stale(r(reported=True, last_ok_age_seconds=60, consecutive_error_passes=0), 900, PROD) == []
    assert [f.subject for f in sandbox_reaper_stale(
        r(reported=True, last_ok_age_seconds=1200, consecutive_error_passes=20), 900, PROD)] == ["failing"]
    assert [f.subject for f in sandbox_reaper_stale(
        r(reported=True, last_ok_age_seconds=None, consecutive_error_passes=3), 900, PROD)] == ["failing"]
    assert [f.subject for f in sandbox_reaper_stale(r(reported=False), 900, PROD)] == ["unreported"]
    # no sandbox worker -> workers_missing covers it; no duplicate alert
    assert sandbox_reaper_stale({"workers": {"by_queue": {}}, "sandbox_reaper": {"reported": False}}, 900, PROD) == []
    assert "sandbox_reaper_stale" in CATALOG


def test_record_reaper_pass_tracks_last_ok_and_consecutive_failures():
    url = get_settings().redis_url
    client = redis.Redis.from_url(url)
    client.delete(REAPER_STATUS_KEY)
    try:
        record_reaper_pass(ReaperReport(), url, now=1000.0)
        record_reaper_pass(ReaperReport(errors=1), url, now=1060.0)
        record_reaper_pass(ReaperReport(errors=1), url, now=1120.0)
        s = json.loads(client.get(REAPER_STATUS_KEY))
        assert s["last_ok_at"] == 1000.0 and s["last_run_at"] == 1120.0 and s["consecutive_error_passes"] == 2
        assert 0 < client.ttl(REAPER_STATUS_KEY) <= 24 * 3600
        record_reaper_pass(ReaperReport(containers_removed=1), url, now=1180.0)
        s = json.loads(client.get(REAPER_STATUS_KEY))
        assert s["last_ok_at"] == 1180.0 and s["consecutive_error_passes"] == 0
    finally:
        client.delete(REAPER_STATUS_KEY); client.close()


def test_reaper_rule_ignores_snapshots_without_the_section():
    assert sandbox_reaper_stale({"workers": WORKERS}, 900, PROD) == []
