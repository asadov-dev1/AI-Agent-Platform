"""Phase 16: model routing inside goal runs (several permitted models)."""
from app.core.config import get_settings
from app.workers.jobs import run_job
from tests.integration.test_goal_runs import Fake, _get, _start, scripted
from tests.platform_helpers import register_and_login


async def test_steps_are_routed_by_task_type_and_recorded(
    independent_session_client, independent_session, monkeypatch
):
    s = get_settings()
    monkeypatch.setattr(s, "model_for_low_complexity", "cheap/m")
    monkeypatch.setattr(s, "model_for_medium_complexity", "mid/m")
    monkeypatch.setattr(s, "model_for_high_complexity", "strong/m")
    monkeypatch.setattr(s, "allowed_models_extra", "")
    monkeypatch.setattr(s, "model_fallbacks", "")
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "route_user")
    run, job_id = await _start(client, session, headers, verify_output=False)
    seen: list[str | None] = []

    class Spy(Fake):
        async def respond(self, agent, history, registry, model=None, on_tool_call=None):
            seen.append(model)
            return await super().respond(agent, history, registry, model, on_tool_call)

    with scripted(Spy()):
        await run_job(job_id)
    done = await _get(client, headers, run["id"])
    assert done["status"] == "completed"
    routing = [d for d in done["decisions"] if d["kind"] == "routing"]
    assert {d["step"] for d in routing} == {"research", "write"}
    # the reviewed research step is "high" complexity -> the strong tier model
    assert next(d for d in routing if d["step"] == "research")["model"] == "strong/m"
    assert next(d for d in routing if d["step"] == "write")["model"] in {"mid/m", "strong/m", "cheap/m"}
    assert {r["model"] for r in done["step_results"]} <= {"cheap/m", "mid/m", "strong/m"}
    assert all(m in {"cheap/m", "mid/m", "strong/m"} for m in seen if m)
