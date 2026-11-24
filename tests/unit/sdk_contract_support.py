"""Shared helpers for the SDK-versus-OpenAPI contract tests.

The SDK models are handwritten (ergonomic wrappers, tolerant readers), so they
are never regenerated. These helpers describe the *server* contract so tests can
compare each SDK against it: schema resolution, a canonical type form, a small
validator for the OpenAPI subset the API uses, a payload generator, and an
emitter of TypeScript types for compile-time comparison.

Convention (FastAPI): a response property that has a default is still always
serialised, so for *response* models "required" and "has a default" both mean
"present in every response". Nullability is the only thing a reader has to
tolerate. Request models keep their real required/optional distinction.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from app.api.routes.developer import build_public_openapi
from app.main import app

ROOT = Path(__file__).resolve().parents[2]
PY_SDK = ROOT / "sdks" / "python"
TS_SDK = ROOT / "sdks" / "typescript"

FULL = app.openapi()
PUBLIC = build_public_openapi(FULL)
SCHEMAS: dict[str, dict] = PUBLIC["components"]["schemas"]


# --------------------------------------------------------------------------- schema access
def ref_name(schema: dict) -> str | None:
    return schema["$ref"].rsplit("/", 1)[-1] if "$ref" in schema else None


def deref(schema: dict) -> dict:
    while "$ref" in schema:
        schema = SCHEMAS[ref_name(schema)]
    return schema


def split_nullable(schema: dict) -> tuple[dict, bool]:
    """(schema without the null branch, is_nullable)."""
    if "anyOf" in schema:
        non_null = [s for s in schema["anyOf"] if s.get("type") != "null"]
        nullable = len(non_null) != len(schema["anyOf"])
        if len(non_null) == 1:
            return non_null[0], nullable
        return {"anyOf": non_null}, nullable
    return schema, schema.get("type") == "null"


def canon(schema: dict) -> tuple[Any, bool]:
    """Canonical (kind, nullable): 'int' 'float' 'str' 'bool' 'dict' 'any' ('list', item)."""
    schema, nullable = split_nullable(schema)
    schema = deref(schema)
    schema, nullable2 = split_nullable(schema)
    nullable = nullable or nullable2
    kind = schema.get("type")
    if "anyOf" in schema or not schema:
        return "any", nullable
    if kind == "integer":
        return "int", nullable
    if kind == "number":
        return "float", nullable
    if kind == "string":
        return "str", nullable
    if kind == "boolean":
        return "bool", nullable
    if kind == "object":
        return "dict", nullable
    if kind == "array":
        item = schema.get("items")
        return ("list", canon(item)[0] if item else "any"), nullable
    raise AssertionError(f"unsupported schema {schema}")


def model_props(name: str) -> tuple[dict[str, dict], set[str]]:
    s = SCHEMAS[name]
    return s.get("properties", {}), set(s.get("required", []))


def operation(method: str, template: str) -> dict:
    for path, item in PUBLIC["paths"].items():
        if norm(path) == norm(template) and method.lower() in item:
            return item[method.lower()]
    raise KeyError((method, template))


def norm(path: str) -> str:
    return re.sub(r"\$?\{[^}]*\}", "{}", path.split("?")[0])


def match_operation(method: str, concrete_path: str) -> tuple[str, dict] | None:
    """The OpenAPI (template, operation) a concrete request path belongs to."""
    for path, item in PUBLIC["paths"].items():
        pattern = "^" + re.sub(r"\\\{[^}]*\\\}", "[^/]+", re.escape(path)) + "$"
        if re.match(pattern, concrete_path) and method.lower() in item:
            return path, item[method.lower()]
    return None


def request_body_schema(op: dict, content_type: str = "application/json") -> dict | None:
    body = op.get("requestBody", {}).get("content", {}).get(content_type)
    return body["schema"] if body else None


def query_params(op: dict) -> dict[str, dict]:
    return {p["name"]: p for p in op.get("parameters", []) if p["in"] == "query"}


# --------------------------------------------------------------------------- validation
class Invalid(AssertionError):
    pass


def validate(value: Any, schema: dict, where: str = "$") -> None:
    """Validates ``value`` against the OpenAPI subset this API emits."""
    schema, nullable = split_nullable(schema)
    if value is None:
        if nullable:
            return
        raise Invalid(f"{where}: null is not allowed")
    schema = deref(schema)
    if "anyOf" in schema:
        errors = []
        for branch in schema["anyOf"]:
            try:
                validate(value, branch, where)
                return
            except Invalid as exc:
                errors.append(str(exc))
        raise Invalid(f"{where}: matches no anyOf branch ({errors})")
    if "enum" in schema and value not in schema["enum"]:
        raise Invalid(f"{where}: {value!r} not in {schema['enum']}")
    kind = schema.get("type")
    if kind == "integer":
        if isinstance(value, bool) or not isinstance(value, int):
            raise Invalid(f"{where}: {value!r} is not an integer")
    elif kind == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise Invalid(f"{where}: {value!r} is not a number")
    elif kind == "string":
        if not isinstance(value, str):
            raise Invalid(f"{where}: {value!r} is not a string")
        if len(value) < schema.get("minLength", 0) or len(value) > schema.get("maxLength", 10**9):
            raise Invalid(f"{where}: length {len(value)} outside {schema.get('minLength')}..{schema.get('maxLength')}")
        if "pattern" in schema and not re.search(schema["pattern"], value):
            raise Invalid(f"{where}: {value!r} does not match {schema['pattern']}")
    elif kind == "boolean":
        if not isinstance(value, bool):
            raise Invalid(f"{where}: {value!r} is not a boolean")
    elif kind == "array":
        if not isinstance(value, list):
            raise Invalid(f"{where}: {value!r} is not an array")
        if len(value) < schema.get("minItems", 0) or len(value) > schema.get("maxItems", 10**9):
            raise Invalid(f"{where}: {len(value)} items outside {schema.get('minItems')}..{schema.get('maxItems')}")
        for i, item in enumerate(value):
            validate(item, schema.get("items", {}), f"{where}[{i}]")
    elif kind == "object" or "properties" in schema:
        if not isinstance(value, dict):
            raise Invalid(f"{where}: {value!r} is not an object")
        props = schema.get("properties", {})
        if props:
            extra = sorted(set(value) - set(props))
            if extra:
                raise Invalid(f"{where}: unknown properties {extra}")
        missing = sorted(set(schema.get("required", [])) - set(value))
        if missing:
            raise Invalid(f"{where}: missing required properties {missing}")
        for k, v in value.items():
            if k in props:
                validate(v, props[k], f"{where}.{k}")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            raise Invalid(f"{where}: {value} < minimum {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            raise Invalid(f"{where}: {value} > maximum {schema['maximum']}")


def sample(schema: dict, *, full: bool = True) -> Any:
    """A valid value for ``schema``. ``full`` fills optional properties too (non-null)."""
    schema, nullable = split_nullable(schema)
    schema = deref(schema)
    if "anyOf" in schema:
        return sample(schema["anyOf"][0], full=full)
    if "enum" in schema:
        return schema["enum"][0]
    kind = schema.get("type")
    if kind == "integer":
        return max(1, int(schema.get("minimum", 1)))
    if kind == "number":
        return float(max(1, schema.get("minimum", 1)))
    if kind == "boolean":
        return True
    if kind == "string":
        if schema.get("format") == "date-time":
            return "2026-01-02T03:04:05Z"
        return "x" * max(1, schema.get("minLength", 1))
    if kind == "array":
        return [sample(schema["items"], full=full)] if schema.get("items") else [{"k": "v"}]
    if kind == "object" or "properties" in schema:
        props = schema.get("properties", {})
        if not props:
            return {"k": "v"}
        keys = props if full else schema.get("required", [])
        return {k: sample(props[k], full=full) for k in keys}
    return "any"


# --------------------------------------------------------------------------- TypeScript emission
def ts_object(name: str, *, request: bool, enum_overrides: dict[str, list[str]] | None = None,
              type_overrides: dict[str, str] | None = None) -> str:
    """A TypeScript object literal type for component schema ``name``.

    Responses: every property is present (see module docstring). Requests:
    only the schema's required properties are non-optional.
    """
    return _ts_props(SCHEMAS[name], request=request, enum_overrides=enum_overrides or {},
                     type_overrides=type_overrides or {})


def _ts_props(schema: dict, *, request: bool, enum_overrides: dict[str, list[str]],
              type_overrides: dict[str, str] | None = None) -> str:
    required = set(schema.get("required", []))
    parts = []
    for key, prop in schema.get("properties", {}).items():
        opt = "?" if request and key not in required else ""
        if type_overrides and key in type_overrides:
            parts.append(f"{key}{opt}: {type_overrides[key]};")
            continue
        parts.append(f"{key}{opt}: {ts_type(prop, request=request, enum_override=enum_overrides.get(key))};")
    return "{ " + " ".join(parts) + " }"


def ts_type(schema: dict, *, request: bool = False, enum_override: list[str] | None = None) -> str:
    schema, nullable = split_nullable(schema)
    schema = deref(schema)
    if enum_override is not None:
        base = " | ".join(f'"{v}"' for v in enum_override)
    elif "anyOf" in schema or not schema:
        base = "unknown"
    elif schema.get("type") in ("integer", "number"):
        base = "number"
    elif schema.get("type") == "string":
        base = "string"
    elif schema.get("type") == "boolean":
        base = "boolean"
    elif schema.get("type") == "array":
        item = schema.get("items")
        base = f"({ts_type(item, request=request)})[]" if item else "unknown[]"
    elif schema.get("properties"):
        base = _ts_props(schema, request=request, enum_overrides={})
    elif schema.get("type") == "object":
        base = "Record<string, unknown>"
    else:
        raise AssertionError(f"unsupported schema {schema}")
    return f"({base}) | null" if nullable else base
