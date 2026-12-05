"""Turn a natural-language test case into a validated, cacheable plan of skill calls."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path

from . import skills
from .testcase import TestCase

SYSTEM_PROMPT = """You convert natural-language GUI test steps for the Perforce QAC desktop application (qagui) into a JSON plan of skill calls.

Available skills (the ONLY ones you may use):
{catalog}

Rules:
- Output {{"steps": [...]}} with exactly one entry per test step, in order. Each entry is {{"step_text": <the test step, copied>, "calls": [{{"skill": <skill name>, "args": {{...}}}}, ...]}}.
- The first call of the first step must be launch_qagui.
- Every step needs one or more calls. A step can need several calls; e.g. "go to the Analysis tab of the project properties" needs open_project_properties then switch_properties_tab.
- Steps saying verify/check/confirm/ensure/should map to check_* skills.
- Include prerequisite actions the GUI needs even if the test omits them (e.g. open Project Properties before switching tabs; switch to the Analysis tab before touching toolchain components).
- Copy paths and ${{variables}} exactly as written. Do not invent paths.
- Use only the args listed for each skill. Use exact enum values.
- Prefer specific skills; use click_button only when nothing else fits."""

def plan_schema(n_steps: int) -> dict:
    """Output shape: exactly one entry per test step, so the model can't mis-number steps."""
    return {
        "type": "object",
        "properties": {
            "steps": {
                "type": "array",
                "minItems": n_steps,
                "maxItems": n_steps,
                "items": {
                    "type": "object",
                    "properties": {
                        "step_text": {"type": "string"},
                        "calls": {
                            "type": "array",
                            "minItems": 1,
                            "items": {
                                "type": "object",
                                "properties": {
                                    "skill": {"type": "string", "enum": sorted(skills.REGISTRY)},
                                    "args": {"type": "object"},
                                },
                                "required": ["skill", "args"],
                            },
                        },
                    },
                    "required": ["step_text", "calls"],
                },
            }
        },
        "required": ["steps"],
    }


def flatten(raw: dict) -> dict:
    """Convert the model's per-step output into the flat {"calls": [{step, skill, args}]} form."""
    if not isinstance(raw, dict) or not isinstance(raw.get("steps"), list):
        return raw
    calls = []
    for i, st in enumerate(raw["steps"], 1):
        for c in (st.get("calls") or []) if isinstance(st, dict) else []:
            if isinstance(c, dict):
                calls.append({"step": i, "skill": c.get("skill"), "args": c.get("args") or {}})
    return {"calls": calls}


@dataclass
class Call:
    step: int
    skill: str
    args: dict


@dataclass
class Plan:
    test_title: str
    fingerprint: str
    model: str
    calls: list[Call]
    warnings: list[str]

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2)

    @classmethod
    def from_json(cls, text: str) -> "Plan":
        data = json.loads(text)
        data["calls"] = [Call(**c) for c in data["calls"]]
        return cls(**data)


class PlanningError(RuntimeError):
    pass


def validate(raw: dict, n_steps: int) -> tuple[list[Call], list[str], list[str]]:
    """Return (calls, errors, warnings). Errors trigger a repair round; warnings are kept with the plan."""
    errors, warnings, calls = [], [], []
    items = raw.get("calls") if isinstance(raw, dict) else None
    if not isinstance(items, list) or not items:
        return [], ["plan must have a non-empty 'calls' list"], []
    for i, c in enumerate(items):
        if not isinstance(c, dict):
            errors.append(f"call #{i + 1} is not an object")
            continue
        name, args, step = c.get("skill"), c.get("args") or {}, c.get("step")
        errors += [f"call #{i + 1}: {e}" for e in skills.validate_call(name, args)]
        if not isinstance(step, int) or not 1 <= step <= n_steps:
            errors.append(f"call #{i + 1}: step must be an integer 1..{n_steps}, got {step!r}")
            step = 0
        calls.append(Call(step, name, args))
    if calls and calls[0].skill != "launch_qagui":
        errors.append("the first call must be launch_qagui")
    covered = {c.step for c in calls}
    missing = [s for s in range(1, n_steps + 1) if s not in covered]
    if missing:
        errors.append(f"test steps {missing} are not covered by any call")
    steps_seen = [c.step for c in calls]
    if steps_seen != sorted(steps_seen):
        errors.append("calls must be in test-step order")
    for c in calls:
        sk = skills.REGISTRY.get(c.skill)
        if sk and not sk.verified:
            warnings.append(f"step {c.step}: {c.skill} uses selectors not yet verified on QAC 2026.4")
    return calls, errors, warnings


def make_plan(tc: TestCase, client, max_repairs: int = 2) -> Plan:
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT.format(catalog=skills.catalog_text())},
        {"role": "user", "content": f"Test: {tc.title}\nVariables available: "
                                    f"{', '.join('${' + k + '}' for k in tc.variables) or 'none'}\n\n"
                                    f"Steps:\n{tc.steps_text}"},
    ]
    last_errors: list[str] = []
    for _attempt in range(max_repairs + 1):
        raw = client.chat_json(messages, plan_schema(len(tc.steps)))
        if isinstance(raw, dict) and isinstance(raw.get("steps"), list) and len(raw["steps"]) != len(tc.steps):
            calls, errors, warnings = [], [f"'steps' must have exactly {len(tc.steps)} entries, "
                                           f"one per test step; got {len(raw['steps'])}"], []
        else:
            calls, errors, warnings = validate(flatten(raw), len(tc.steps))
        if not errors:
            return Plan(tc.title, fingerprint(tc, client.model), client.model, calls, warnings)
        last_errors = errors
        messages += [
            {"role": "assistant", "content": json.dumps(raw)},
            {"role": "user", "content": "That plan is invalid:\n- " + "\n- ".join(errors)
                                        + "\nReturn the corrected full plan."},
        ]
    raise PlanningError("Could not produce a valid plan:\n- " + "\n- ".join(last_errors))


def fingerprint(tc: TestCase, model: str) -> str:
    return tc.fingerprint(extra=model + "\n" + skills.catalog_text())


def plan_path(plans_dir: Path, tc: TestCase) -> Path:
    return plans_dir / f"{tc.path.stem}.plan.json"


def load_or_make(tc: TestCase, client, plans_dir: Path, replan: bool = False,
                 max_repairs: int = 2) -> tuple[Plan, bool]:
    """Return (plan, from_cache). A cached plan is reused only if the test text, model and skill catalog are unchanged."""
    p = plan_path(plans_dir, tc)
    if p.exists() and not replan:
        cached = Plan.from_json(p.read_text(encoding="utf-8"))
        if cached.fingerprint == fingerprint(tc, client.model):
            return cached, True
    plan = make_plan(tc, client, max_repairs)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(plan.to_json(), encoding="utf-8")
    return plan, False
