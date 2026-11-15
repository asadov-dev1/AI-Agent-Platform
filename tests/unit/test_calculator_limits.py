"""The calculator evaluates LLM-chosen (hence attacker-influenced) input in a
worker thread. These tests pin that no expression can burn unbounded CPU or
memory. Everything goes through the real ToolExecutor, because that is the
path production takes -- and the one whose timeout cannot interrupt
synchronous CPU-bound code."""
import time

import pytest

from app.tools.calculator_tool import CalculatorTool
from app.tools.executor import ToolExecutor
from app.tools.registry import ToolRegistry

pytestmark = pytest.mark.asyncio

# A rejected expression must fail fast. The executor's own timeout is 5 s and
# cannot help here, so anything near it means the work was actually done.
FAST = 0.5


async def _run(expression: str):
    started = time.monotonic()
    result = await ToolExecutor(ToolRegistry()).execute("calculator", {"expression": expression})
    return result, time.monotonic() - started


@pytest.mark.parametrize(
    "expression",
    [
        "9**9**8",  # ~95 s of GIL-holding big-int work before the fix
        "9**9**9**9",  # effectively never finishes
        "10**100000",
        "2**13001",
        "7**7**7",
        "(10**3000)*(10**3000)",  # each operand is fine; the product is not
        "((10**3000)**3)**3",  # nested pow: the base is already large
        "1**10**1000000",
    ],
)
async def test_oversized_integer_work_is_refused_quickly(expression):
    result, elapsed = await _run(expression)

    assert result.success is False
    assert "too large" in result.output.lower()
    assert elapsed < FAST, f"took {elapsed:.2f}s -- the expensive work was performed"


async def test_a_very_long_expression_is_refused_before_parsing():
    expression = "+".join(["99999999999"] * 200)  # > 1,000 characters

    result, elapsed = await _run(expression)

    assert result.success is False
    assert "too long" in result.output.lower()
    assert elapsed < FAST


async def test_float_overflow_is_a_controlled_tool_error_not_an_unexpected_crash():
    result, _ = await _run("10.0**100000")

    assert result.success is False
    assert "unexpectedly" not in result.output  # a handled ToolExecutionError, not a leaked bug


async def test_pathological_nesting_is_a_controlled_tool_error():
    result, _ = await _run("(" * 500 + "1" + ")" * 500)

    assert result.success is False
    assert "unexpectedly" not in result.output


@pytest.mark.parametrize(
    "expression, expected",
    [
        ("12 * (3 + 4)", "84"),
        ("2**10", "1024"),
        ("10 % 3", "1"),
        ("7 / 2", "3.5"),
        ("-(2 + 3) ** 2", "-25"),
        ("2**-2", "0.25"),
        ("2**4000", str(2**4000)),  # large but legitimate: still computed exactly
        ("10**3000", str(10**3000)),
    ],
)
async def test_legitimate_arithmetic_is_unaffected(expression, expected):
    result, _ = await _run(expression)

    assert result.success is True
    assert result.output == expected


async def test_the_tool_itself_enforces_the_bounds_not_just_the_executor():
    """Defense in depth: a direct caller bypassing ToolExecutor gets the same
    protection (the bound lives in the tool, not in a wrapper)."""
    from app.tools.base import ToolExecutionError

    with pytest.raises(ToolExecutionError, match="too large"):
        await CalculatorTool().execute({"expression": "9**9**8"})
