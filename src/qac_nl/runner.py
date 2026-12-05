"""Execute a plan against qagui and collect results."""
from __future__ import annotations

import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path

from . import skills
from .driver import Session
from .planner import Plan
from .testcase import TestCase, substitute


@dataclass
class CallResult:
    step: int
    skill: str
    args: dict
    status: str  # passed | failed | error | skipped
    duration: float = 0.0
    detail: str = ""
    screenshot: str | None = None


@dataclass
class TestResult:
    test: TestCase
    plan: Plan
    results: list[CallResult] = field(default_factory=list)
    duration: float = 0.0

    @property
    def status(self) -> str:
        sts = {r.status for r in self.results}
        return "error" if "error" in sts else "failed" if "failed" in sts else "passed"


def run_plan(tc: TestCase, plan: Plan, session: Session, artifacts: Path,
             variables: dict[str, str] | None = None, on_result=None) -> TestResult:
    vars_ = {**tc.variables, **(variables or {})}
    out = TestResult(tc, plan)
    t0, stop = time.monotonic(), False
    for idx, call in enumerate(plan.calls, 1):
        if stop:
            r = CallResult(call.step, call.skill, call.args, "skipped")
        else:
            r = _run_call(idx, call, session, vars_, artifacts / tc.path.stem)
            stop = r.status != "passed"
        out.results.append(r)
        if on_result:
            on_result(tc, r)
    out.duration = time.monotonic() - t0
    return out


def _run_call(idx: int, call, session: Session, vars_: dict, artifact_dir: Path) -> CallResult:
    t = time.monotonic()
    try:
        args = substitute(call.args, vars_)
    except KeyError as e:
        return CallResult(call.step, call.skill, call.args, "error", 0.0, str(e))
    sk = skills.REGISTRY[call.skill]
    try:
        detail = sk.fn(session, **args)
        status, detail = "passed", "" if detail is None else str(detail)
    except skills.CheckFailed as e:
        status, detail = "failed", str(e)
    except Exception as e:
        status = "error"
        detail = f"{type(e).__name__}: {e}\n{traceback.format_exc(limit=3)}"
    r = CallResult(call.step, call.skill, args, status, time.monotonic() - t, detail)
    if status != "passed":
        shot = session.screenshot(artifact_dir / f"{idx:02d}_{call.skill}.png")
        r.screenshot = str(shot) if shot else None
    return r
