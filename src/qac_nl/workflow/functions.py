"""Functions: named, reusable sequences of steps (like a Squish shared script).

A function is stored like a workflow, in functions/<name>.fn.json, with:
  - steps       the sequence (any steps, including calls to other functions),
  - parameters  variables the steps need from the caller, with default values,
  - objects     the real names of the controls it uses (so it works on its own).

A workflow calls one with a step:  ① (Function)  ② Call: <name>  ③ user=admin; project=${project}
Calls are linked: change the function once and every workflow that calls it uses the new steps.
"""
from __future__ import annotations

import copy
import re
from pathlib import Path

from .model import (APP, FUNC, FUNC_PREFIX, Step, Workflow, is_variable, var_name, var_object)

_REF = re.compile(r"\$\{([A-Za-z_]\w*)\}")
NAME_RE = re.compile(r"^[A-Za-z][\w \-]{0,59}$")
_cache: dict[Path, tuple[float, Workflow]] = {}


def functions_dir() -> Path:
    import os
    from ..spy.objectmap import PROJECT_ROOT
    return Path(os.environ.get("QAC_NL_FUNCTIONS", PROJECT_ROOT / "functions"))


def file_for(name: str) -> Path:
    slug = re.sub(r"[^A-Za-z0-9_-]+", "_", name.strip()).strip("_").lower() or "function"
    return functions_dir() / f"{slug}.fn.json"


def library() -> dict[str, Workflow]:
    """All functions in the library folder, by name (re-read when a file changes)."""
    out: dict[str, Workflow] = {}
    d = functions_dir()
    if not d.is_dir():
        return out
    for p in sorted(d.glob("*.fn.json")):
        try:
            mtime = p.stat().st_mtime
            hit = _cache.get(p)
            if hit is None or hit[0] != mtime:
                hit = (mtime, Workflow.load(p))
                _cache[p] = hit
            out[hit[1].name] = hit[1]
        except Exception:
            continue  # a broken file must not break the designer; `workflow check` reports it
    return out


def get(name: str) -> Workflow | None:
    return library().get(name)


def call_name(action: str) -> str:
    return action[len(FUNC_PREFIX):] if action.startswith(FUNC_PREFIX) else ""


def save(fn: Workflow, path: Path | None = None) -> Path:
    fn.kind = "function"
    p = fn.save(path or fn.path or file_for(fn.name))
    _cache.pop(p, None)
    return p


# ---------------------------------------------------------------------------
# Building a function from steps
# ---------------------------------------------------------------------------

def _refs(text: str) -> list[str]:
    return _REF.findall(text or "")


def needed_variables(steps: list[Step]) -> list[str]:
    """Variables the steps read before they set them: the function's parameters."""
    have, need = set(), []
    for s in steps:
        if not s.enabled:
            continue
        reads = _refs(s.value) + _refs(s.expected)
        if is_variable(s.object) and s.action != "Set value":
            reads.append(var_name(s.object))
        if s.object == FUNC:  # a nested call needs whatever its arguments mention
            reads += _refs(s.value)
        for r in reads:
            if r not in have and r not in need:
                need.append(r)
        if is_variable(s.object) and s.action == "Set value":
            have.add(var_name(s.object))
        if s.store_as:
            have.add(s.store_as)
    return need


def make_function(name: str, steps: list[Step], objects: dict[str, dict], params: dict[str, str],
                  description: str = "") -> Workflow:
    used = {s.object for s in steps}
    return Workflow(name=name, variables=dict(params), objects={k: v for k, v in objects.items() if k in used},
                    steps=copy.deepcopy(steps), description=description, kind="function")


# ---------------------------------------------------------------------------
# Calls
# ---------------------------------------------------------------------------

def parse_args(text: str) -> dict[str, str]:
    """'user=admin; project=${project}' -> {'user': 'admin', 'project': '${project}'}."""
    out: dict[str, str] = {}
    for part in (text or "").split(";"):
        if not part.strip():
            continue
        if "=" not in part:
            raise ValueError(f"expected name=value, got {part.strip()!r}")
        k, v = part.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def format_args(args: dict[str, str]) -> str:
    return "; ".join(f"{k}={v}" for k, v in args.items())


def call_problems(step: Step) -> list[str]:
    name = call_name(step.action)
    fn = get(name)
    if fn is None:
        return [f"function {name!r} not found in {functions_dir()}"]
    try:
        args = parse_args(step.value)
    except ValueError as e:
        return [f"parameters: {e}"]
    errs = [f"function {name!r} has no parameter {k!r} (it has: {', '.join(fn.variables) or 'none'})"
            for k in args if k not in fn.variables]
    return errs


def inline(steps: list[Step], depth: int = 0) -> tuple[list[Step], dict[str, dict]]:
    """Replace calls with the function's own steps (a Set value step per parameter first).
    Returns the steps and the real names of every object they use."""
    if depth > 10:
        raise RecursionError("functions call each other more than 10 levels deep")
    out, objects = [], {}
    for s in steps:
        if s.object != FUNC:
            out.append(s)
            continue
        fn = get(call_name(s.action))
        if fn is None:
            raise LookupError(f"function {call_name(s.action)!r} not found")
        args = {**fn.variables, **parse_args(s.value)}
        out += [Step(var_object(k), "Set value", value=v, note=f"parameter of {fn.name}") for k, v in args.items()]
        sub, sub_objects = inline(fn.steps, depth + 1)
        objects.update(fn.objects)
        objects.update(sub_objects)
        out += copy.deepcopy(sub)
    return out, objects


__all__ = ["APP", "FUNC", "FUNC_PREFIX", "library", "get", "save", "make_function", "needed_variables",
           "parse_args", "format_args", "call_problems", "inline", "functions_dir", "file_for", "call_name"]
