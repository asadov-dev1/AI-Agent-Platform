"""Phase 15: every metric the shipped dashboard and alert rules reference exists
in the real /metrics output, so dashboards/alerts cannot silently rot."""
import json
import re
import time
from pathlib import Path

import pytest
import yaml

from app.core.config import get_settings
from tests.platform_helpers import register_and_login

ROOT = Path(__file__).resolve().parents[2] / "deploy" / "monitoring"
NAME = re.compile(r"\baiagent_[a-z0-9_]+")
SUFFIXES = ("_bucket", "_sum", "_count", "_created")


def _referenced():
    names = set()
    for panel in json.loads((ROOT / "grafana-dashboard.json").read_text())["panels"]:
        for target in panel.get("targets", []):
            names |= set(NAME.findall(target["expr"]))
    for group in yaml.safe_load((ROOT / "prometheus-alerts.yml").read_text())["groups"]:
        for rule in group["rules"]:
            names |= set(NAME.findall(rule["expr"]))
    return names


def _exposed(text: str) -> set[str]:
    return set(re.findall(r"^# (?:HELP|TYPE) (aiagent_[a-z0-9_]+)", text, re.MULTILINE))


async def test_dashboard_and_alert_metrics_exist(client, monkeypatch, tmp_path):
    token = "scrape-token-0123456789abcdef"
    status = tmp_path / "backup_status.json"
    status.write_text(json.dumps({"completed_at_epoch": time.time(), "verified": True, "encrypted": True, "artifacts": 2}))
    settings = get_settings()
    monkeypatch.setattr(settings, "metrics_token", token)
    monkeypatch.setattr(settings, "backup_status_file", str(status))
    await register_and_login(client, "dash_user")
    body = (await client.get("/metrics", headers={"Authorization": f"Bearer {token}"})).text
    exposed = _exposed(body)
    # histogram/counter families are exposed under their base name; match either form
    def known(name: str) -> bool:
        base = name
        for suffix in SUFFIXES:
            if name.endswith(suffix):
                base = name[: -len(suffix)]
        return name in exposed or base in exposed or f"{base}_total" in exposed or base.removesuffix("_total") in exposed
    missing = sorted(n for n in _referenced() if not known(n))
    # Worker-process series live in worker /metrics (WORKER_METRICS_PORT), not the API scrape.
    worker_only = {"aiagent_celery_tasks_total", "aiagent_celery_task_duration_seconds"}
    assert [m for m in missing if m not in worker_only] == []


def test_dashboard_is_well_formed():
    dash = json.loads((ROOT / "grafana-dashboard.json").read_text())
    ids = [p["id"] for p in dash["panels"]]
    assert len(ids) == len(set(ids)) and len(ids) > 30
    titles = " ".join(p["title"] for p in dash["panels"]).lower()
    for area in ("request", "database", "redis", "queue", "sandbox", "browser", "webhook", "provider", "cost", "backup"):
        assert area in titles, area
