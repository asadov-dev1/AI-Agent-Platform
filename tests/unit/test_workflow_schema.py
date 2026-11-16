import pytest
from pydantic import ValidationError

from app.schemas.workflows import WorkflowDefinition
from app.workers.job_handlers.workflow_run import final_output, render_prompt


def step(id, deps=(), prompt="do it", agent="general_agent"):
    return {"id": id, "agent_id": agent, "prompt": prompt, "depends_on": list(deps)}


def test_valid_dag():
    d = WorkflowDefinition(
        steps=[step("a"), step("b", ["a"], "use {{steps.a.output}} and {{ input }}"), step("c", ["a", "b"])]
    )
    assert len(d.steps) == 3


@pytest.mark.parametrize(
    "steps",
    [
        [step("a"), step("a")],
        [step("a", ["zzz"])],
        [step("a", ["a"])],
        [step("a", ["b"]), step("b", ["a"])],
        [step("a"), step("b", ["a", "a"])],
        [step("A")],
        [step("1a")],
        [step("a-b")],
        [step("a"), step("b", [], "{{steps.a.output}}")],
        [step("a", [], "{{secret}}")],
        [step("a", [], "{{steps.a.input}}")],
        [],
    ],
)
def test_invalid_dags(steps):
    with pytest.raises(ValidationError):
        WorkflowDefinition(steps=steps)


def test_render_prompt_is_single_pass():
    out = render_prompt("X {{input}} Y {{steps.a.output}}", "in {{steps.a.output}}", {"a": "{{input}}"})
    assert out == "X in {{steps.a.output}} Y {{input}}"
    assert render_prompt("{{steps.zz.output}}|{{bogus}}", "", {}) == "|{{bogus}}"


def test_final_output_is_the_sink_steps():
    steps = [{"id": "a", "depends_on": []}, {"id": "b", "depends_on": ["a"], "name": "B"}]
    assert final_output(steps, {"a": "one", "b": "two"}) == "two"
    parallel = [{"id": "a", "depends_on": []}, {"id": "b", "depends_on": [], "name": "Bee"}]
    assert final_output(parallel, {"a": "one", "b": "two"}) == "## a\none\n\n## Bee\ntwo"
