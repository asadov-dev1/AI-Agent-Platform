import ast
import operator
from typing import Any

from app.tools.base import Tool, ToolExecutionError, ToolRiskLevel

# Resource bounds. The tool runs synchronously inside a worker thread, and
# Python big-int arithmetic holds the GIL: asyncio.wait_for() in ToolExecutor
# can NOT interrupt it, so "9**9**8" ran ~95 s against a 5 s timeout and
# froze every task thread in the process. The only real defense is to refuse
# work that is too big BEFORE doing it. The expression is LLM output and so
# attacker-influenced (prompt injection), never trusted.
#
# Invariant: every integer operand and result is below _MAX_RESULT_BITS
# (~3,900 decimal digits, safely under Python's 4,300-digit int->str limit).
# Every operation therefore costs at most microseconds-to-milliseconds, and
# the expression-length cap bounds how many operations can be chained.
_MAX_EXPRESSION_CHARS = 1_000
_MAX_RESULT_BITS = 13_000


def _checked(value: float) -> float:
    if isinstance(value, int) and abs(value).bit_length() > _MAX_RESULT_BITS:
        raise ToolExecutionError("Result too large")
    return value


def _bounded_pow(base: float, exponent: float) -> float:
    # bit_length(base) * exponent is an upper bound on the result's bit
    # length, computed WITHOUT performing the exponentiation.
    if isinstance(base, int) and isinstance(exponent, int) and exponent > 1:
        if abs(base).bit_length() * exponent > _MAX_RESULT_BITS:
            raise ToolExecutionError("Result too large")
    return operator.pow(base, exponent)


_ALLOWED_OPERATORS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Pow: _bounded_pow,
    ast.Mod: operator.mod,
    ast.USub: operator.neg,
    ast.UAdd: operator.pos,
}


def _safe_eval(node: ast.AST) -> float:
    """Evaluates a restricted arithmetic AST -- numbers and the
    operators above only. Never uses eval()/exec() on the raw string,
    which would allow arbitrary code execution from LLM-controlled
    input (a direct instance of the "never trust model-generated
    input" security requirement)."""
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return _checked(node.value)
    if isinstance(node, ast.BinOp) and type(node.op) in _ALLOWED_OPERATORS:
        return _checked(
            _ALLOWED_OPERATORS[type(node.op)](
                _safe_eval(node.left), _safe_eval(node.right)
            )
        )
    if isinstance(node, ast.UnaryOp) and type(node.op) in _ALLOWED_OPERATORS:
        return _checked(_ALLOWED_OPERATORS[type(node.op)](_safe_eval(node.operand)))
    raise ToolExecutionError(f"Unsupported expression element: {type(node).__name__}")


class CalculatorTool(Tool):
    id = "calculator"
    description = "Evaluates a basic arithmetic expression (+, -, *, /, %, **). Use for any numeric computation."
    risk_level = ToolRiskLevel.low
    input_schema = {
        "type": "object",
        "properties": {
            "expression": {
                "type": "string",
                "description": "An arithmetic expression, e.g. '12 * (3 + 4)'",
            }
        },
        "required": ["expression"],
    }

    async def execute(self, arguments: dict[str, Any]) -> str:
        expression = arguments.get("expression")
        if not isinstance(expression, str) or not expression.strip():
            raise ToolExecutionError("Missing or empty 'expression' argument")

        if len(expression) > _MAX_EXPRESSION_CHARS:
            raise ToolExecutionError(
                f"Expression too long (max {_MAX_EXPRESSION_CHARS} characters)"
            )

        try:
            tree = ast.parse(expression, mode="eval")
            return str(_safe_eval(tree.body))
        except ToolExecutionError:
            raise
        except (
            SyntaxError,
            ZeroDivisionError,
            TypeError,
            ValueError,
            OverflowError,
            RecursionError,
        ) as exc:
            raise ToolExecutionError(f"Could not evaluate expression: {exc}") from exc
