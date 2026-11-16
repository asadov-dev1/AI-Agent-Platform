"""Validates tool arguments against the tool's own JSON Schema before
the tool runs.

Arguments come from a model, i.e. they are untrusted input. The schema a
tool publishes is the same one the model was shown, so anything that
does not conform is rejected with a message the model can act on.

Supports the subset of JSON Schema the platform's tools use: object
properties, required, additionalProperties, and for values: type, enum,
minLength / maxLength, minimum / maximum.
"""
from typing import Any

_TYPES: dict[str, tuple[type, ...]] = {
    "string": (str,),
    "integer": (int,),
    "number": (int, float),
    "boolean": (bool,),
    "object": (dict,),
    "array": (list,),
}


def validate_arguments(schema: dict[str, Any], arguments: Any) -> str | None:
    """Returns None when valid, otherwise a short description of the
    first problem."""
    if not isinstance(arguments, dict):
        return "arguments must be a JSON object"
    properties: dict[str, dict] = schema.get("properties", {})
    for name in schema.get("required", []):
        if name not in arguments:
            return f"missing required argument '{name}'"
    if schema.get("additionalProperties") is False:
        unknown = sorted(set(arguments) - set(properties))
        if unknown:
            return f"unknown argument '{unknown[0]}'"
    for name, value in arguments.items():
        spec = properties.get(name)
        if spec is None:
            continue
        problem = _validate_value(name, spec, value)
        if problem is not None:
            return problem
    return None


def _validate_value(name: str, spec: dict[str, Any], value: Any) -> str | None:
    expected = spec.get("type")
    if expected in _TYPES:
        # bool is a subclass of int; it is only valid where declared.
        if isinstance(value, bool) and expected != "boolean":
            return f"argument '{name}' must be of type {expected}"
        if not isinstance(value, _TYPES[expected]):
            return f"argument '{name}' must be of type {expected}"
    if "enum" in spec and value not in spec["enum"]:
        return f"argument '{name}' must be one of {spec['enum']}"
    if isinstance(value, list):
        if "maxItems" in spec and len(value) > spec["maxItems"]:
            return f"argument '{name}' has more than {spec['maxItems']} items"
        if "minItems" in spec and len(value) < spec["minItems"]:
            return f"argument '{name}' needs at least {spec['minItems']} items"
    if isinstance(value, str):
        if "maxLength" in spec and len(value) > spec["maxLength"]:
            return f"argument '{name}' is longer than {spec['maxLength']} characters"
        if "minLength" in spec and len(value) < spec["minLength"]:
            return f"argument '{name}' is shorter than {spec['minLength']} characters"
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in spec and value < spec["minimum"]:
            return f"argument '{name}' must be >= {spec['minimum']}"
        if "maximum" in spec and value > spec["maximum"]:
            return f"argument '{name}' must be <= {spec['maximum']}"
    return None
