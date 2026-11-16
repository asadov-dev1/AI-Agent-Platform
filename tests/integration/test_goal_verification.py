"""Phase 16: evidence-based completion gate, bounded remediation and
explicit failure reporting for goal runs."""
import json

from app.clients.llm.base import LLMUsage
from app.workers.jobs import run_job
from tests.integration.test_goal_runs import Fake, _get, _start, scripted
from tests.platform_helpers import register_and_login


def req(met=True, evidence="result-2", etype="output", gap=""):
    return {"requirements": [
        {"requirement": "Summarises the topic", "met": met, "evidence_type": etype,
         "evidence": evidence, "gap": gap},
    ]}


class VerifyFake(Fake):
    def __init__(self, verifications, **kw):
        super().__init__(**kw)
        self.verifications = list(verifications)
        self.verifier_calls = 0

    async def complete(self, client, messages, **kwargs):
        if "independent verifier" in messages[-1]["content"]:
            self.verifier_calls += 1
            item = self.verifications.pop(0)
            return (item if isinstance(item, str) else json.dumps(item)), LLMUsage(5, 5, 10)
        return await super().complete(client, messages, **kwargs)


async def _go(client, session, headers, fake, **body):
    run, job_id = await _start(client, session, headers, **body)
    with scripted(fake):
        await run_job(job_id)
    return await _get(client, headers, run["id"])


def verification(done):
    return [d for d in done["decisions"] if d["kind"] == "verification"]


async def test_verified_output_completes_with_the_evidence_on_record(
    independent_session_client, independent_session
):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "ver_pass")
    fake = VerifyFake([req()])
    done = await _go(client, session, headers, fake)
    assert done["status"] == "completed"
    (entry,) = verification(done)
    assert entry["outcome"] == "passed" and entry["requirements"][0]["met"] is True
    assert entry["requirements"][0]["evidence"] == "result-2"


async def test_fabricated_evidence_is_rejected_then_remediated_once(
    independent_session_client, independent_session
):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "ver_fix")
    fake = VerifyFake([
        req(evidence="a passage that is nowhere in the work product"),
        req(evidence="result-3"),  # the remediated answer
    ])
    done = await _go(client, session, headers, fake)
    outcomes = [v["outcome"] for v in verification(done)]
    assert outcomes == ["unmet", "passed"]
    assert "does not appear in the output" in verification(done)[0]["requirements"][0]["gap"]
    assert "An independent verifier found these requirements unmet" in fake.step_prompts[-1]
    assert done["status"] == "completed" and done["output"] == "result-3"


async def test_unresolved_requirements_fail_the_run_explicitly(
    independent_session_client, independent_session
):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "ver_fail")
    fake = VerifyFake([req(met=False, gap="no sources cited"), req(met=False, gap="still no sources")])
    done = await _go(client, session, headers, fake)
    assert done["status"] == "failed"
    assert done["error"].startswith("Verification failed: 1 of 1 requirement(s) not met")
    assert "still no sources" in done["error"]
    assert [v["outcome"] for v in verification(done)] == ["unmet", "failed"]
    assert fake.verifier_calls == 2  # bounded: one remediation round only
    assert done["output"]  # the unverified draft stays readable
    assert not any(d["kind"] == "memory_saved" for d in done["decisions"])


async def test_tool_evidence_must_be_a_recorded_tool_call(
    independent_session_client, independent_session
):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "ver_tool")
    fake = VerifyFake([req(etype="tool", evidence="send_email"), req(met=False, gap="x")])
    done = await _go(client, session, headers, fake)
    first = verification(done)[0]
    assert first["outcome"] == "unmet"
    assert "not recorded as called successfully" in first["requirements"][0]["gap"]


async def test_malformed_verdict_is_skipped_not_passed(independent_session_client, independent_session):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "ver_skip")
    done = await _go(client, session, headers, VerifyFake(["not json"]))
    assert done["status"] == "completed"
    assert verification(done)[0]["outcome"] == "skipped"


async def test_verification_can_be_disabled_per_run(independent_session_client, independent_session):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "ver_off")
    fake = VerifyFake([])
    done = await _go(client, session, headers, fake, verify_output=False)
    assert done["status"] == "completed" and fake.verifier_calls == 0 and not verification(done)
