"""The E2E LLM stub must speak what the platform's clients parse."""
import importlib.util
import json
import math
from pathlib import Path

from app.schemas.task_analysis import TaskAnalysisResult

_spec = importlib.util.spec_from_file_location(
    "e2e_llm_stub", Path(__file__).resolve().parents[2] / "scripts" / "e2e_llm_stub.py"
)
stub = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(stub)

_CALC = [{"type": "function", "function": {"name": "calculator"}}]


def test_task_analysis_reply_validates():
    out = stub.chat_reply({"messages": [{"role": "system", "content": "You are a task analysis engine."},
                                        {"role": "user", "content": "hi"}]})
    TaskAnalysisResult.model_validate(json.loads(out["choices"][0]["message"]["content"]))


def test_calculator_tool_call_then_answer():
    msgs = [{"role": "user", "content": "Use the calculator tool to compute 48271 * 3917 + 12."}]
    call = stub.chat_reply({"messages": msgs, "tools": _CALC})["choices"][0]["message"]["tool_calls"][0]
    assert call["function"]["name"] == "calculator"
    assert json.loads(call["function"]["arguments"]) == {"expression": "48271 * 3917 + 12"}
    msgs += [{"role": "assistant", "tool_calls": [call]}, {"role": "tool", "content": "189077519"}]
    assert stub.chat_reply({"messages": msgs, "tools": _CALC})["choices"][0]["message"]["content"] == "The result is 189077519."


def test_no_tool_call_without_the_tool_offered():
    out = stub.chat_reply({"messages": [{"role": "user", "content": "calculator 1+1"}]})
    assert out["choices"][0]["message"]["content"] == stub.REPLY


def test_embedding_is_deterministic_unit_vector():
    v = stub.embedding("x", 1536)
    assert v == stub.embedding("x", 1536) and len(v) == 1536
    assert math.isclose(sum(x * x for x in v), 1.0, rel_tol=1e-9)
