from typing import Any

from pydantic import BaseModel, StrictBool


class ToolEvidence(BaseModel):
    """One tool invocation made while producing a draft: what was
    called, with which arguments, and what the platform's own tool
    executor returned. This is execution evidence, not model output."""

    tool_id: str
    arguments: dict[str, Any] = {}
    output: str = ""
    succeeded: bool


class ReviewResult(BaseModel):
    # Strict: a verdict must be a real JSON boolean. Lax coercion would
    # turn strings such as "no" / "0" (or any other near-miss a model
    # emits) into a confident verdict.
    passed: StrictBool
    feedback: str = ""
    # Set by the reviewer when its only objection is that a tool's
    # output is itself wrong. The reviewer cannot overrule the
    # platform's tool results, so Reviewer discards such a rejection.
    disputes_tool_result: StrictBool = False
