"""Validation and sensitivity classification of a batch of browser steps.

Pure (no I/O): takes the steps, the elements of the page the run will start
from (the session's last snapshot) and the policy, returns what to run, what
to store in history (typed secrets redacted) and which sensitive categories
need a human's approval. Anything unrecognised or unresolvable fails closed.
"""
from dataclasses import dataclass, field

from app.browser import policy

ACTIONS = ("navigate", "click", "fill", "select", "press", "scroll", "wait", "extract")
KEYS = ("Enter", "Tab", "Escape", "ArrowDown", "ArrowUp", "PageDown", "PageUp", "Space", "Backspace")
_REF_ACTIONS = ("click", "fill", "select")


class PlanError(ValueError):
    """The batch is invalid or forbidden; the message is safe to show."""


@dataclass
class Plan:
    steps: list[dict]
    redacted: list[dict]
    categories: list[str] = field(default_factory=list)

    @property
    def sensitive(self) -> bool:
        return bool(self.categories)

    @property
    def category(self) -> str | None:
        return self.categories[0] if self.categories else None


def plan_steps(
    steps: list[dict], elements: list[dict], *, agent: bool, has_page: bool,
    allowed=(), blocked=(), allow_http: bool = False, max_steps: int = 8,
) -> Plan:
    if not isinstance(steps, list) or not 1 <= len(steps) <= max_steps:
        raise PlanError(f"Provide between 1 and {max_steps} steps.")
    by_ref = {e.get("ref"): e for e in elements or []}
    out: list[dict] = []
    redacted: list[dict] = []
    categories: list[str] = []
    last_filled: dict | None = None
    navigated = False
    for index, raw in enumerate(steps):
        if not isinstance(raw, dict) or raw.get("action") not in ACTIONS:
            raise PlanError(f"Step {index + 1}: unknown action.")
        action = raw["action"]
        step: dict = {"action": action}
        if action == "navigate":
            if index != 0:
                raise PlanError("navigate must be the first step of a batch (refs change with the page).")
            try:
                step["url"] = policy.validate_url(raw.get("url", ""), allowed, blocked, allow_http=allow_http)
            except policy.BrowserPolicyError as exc:
                raise PlanError(f"Step 1: {exc}") from exc
            navigated = True
        else:
            if not has_page and not navigated:
                raise PlanError("No page is open in this session; the first step must be navigate.")
        if action in _REF_ACTIONS:
            if navigated:
                raise PlanError(f"Step {index + 1}: take a snapshot of the new page before using element refs.")
            ref = raw.get("ref")
            element = by_ref.get(ref) if isinstance(ref, str) else None
            if element is None:
                raise PlanError(f"Step {index + 1}: unknown element ref {str(ref)[:24]!r}; observe the page first.")
            step["ref"] = ref
            red = dict(step)
            if action == "click":
                if policy.blocked_link(element.get("href")):
                    raise PlanError("That link type (mailto/tel/javascript/...) is not allowed.")
                category = policy.classify_click(element)
                if category:
                    categories.append(category)
            elif action == "fill":
                text = raw.get("text")
                if not isinstance(text, str) or len(text) > 2000:
                    raise PlanError(f"Step {index + 1}: text is required (max 2000 characters).")
                credential = policy.is_credential_field(element)
                if credential and agent:
                    raise PlanError("Agents may not type into password, card or secret fields.")
                step["text"] = text
                red["text"] = "[redacted]" if credential else text[:200]
                if raw.get("submit"):
                    step["submit"] = red["submit"] = True
                    category = policy.classify_enter(element)
                    if category:
                        categories.append(category)
                last_filled = element
            else:  # select
                if not isinstance(raw.get("text"), str) or not raw["text"] or len(raw["text"]) > 200:
                    raise PlanError(f"Step {index + 1}: the option label is required.")
                step["text"] = red["text"] = raw["text"]
            out.append(step)
            redacted.append(red)
            continue
        if action == "press":
            if raw.get("key") not in KEYS:
                raise PlanError(f"Step {index + 1}: key must be one of {', '.join(KEYS)}.")
            step["key"] = raw["key"]
            if raw["key"] == "Enter":
                # Unknown focus => assume it submits; a just-filled field is checked precisely.
                category = policy.classify_enter(last_filled) if last_filled else "submission"
                if category:
                    categories.append(category)
        elif action == "scroll":
            step["direction"] = "up" if raw.get("direction") == "up" else "down"
        elif action == "wait":
            ms = raw.get("ms", 1000)
            step["ms"] = ms if isinstance(ms, int) and 0 <= ms <= 5000 else 1000
        elif action == "extract":
            if raw.get("ref"):
                element = by_ref.get(raw["ref"]) if isinstance(raw["ref"], str) else None
                if element is None:
                    raise PlanError(f"Step {index + 1}: unknown element ref.")
                step["ref"] = raw["ref"]
            elif isinstance(raw.get("selector"), str) and raw["selector"].strip():
                step["selector"] = raw["selector"].strip()[:200]
        out.append(step)
        redacted.append(dict(step))
    return Plan(out, redacted, list(dict.fromkeys(categories)))
