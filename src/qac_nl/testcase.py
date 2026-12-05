"""Natural-language test case files.

Format (Markdown):

    # Add Dataflow to the toolchain

    - project: C:\\temp\\qac-tests\\sample_mixsource

    ## Steps
    1. Launch QAC and open ${project}
    2. Open the project properties and go to the Analysis tab
    3. Verify dataflow is in the active toolchain

Bullets before "## Steps" are variables, referenced as ${name} and
substituted at run time (so the cached plan doesn't depend on them).
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path

_STEP_RE = re.compile(r"^\s*(\d+)[.)]\s+(.+?)\s*$")
_VAR_RE = re.compile(r"^\s*[-*]\s+([A-Za-z_][\w]*)\s*:\s*(.+?)\s*$")
_REF_RE = re.compile(r"\$\{([A-Za-z_]\w*)\}")


@dataclass
class TestCase:
    path: Path
    title: str
    variables: dict[str, str]
    steps: list[str] = field(default_factory=list)

    @property
    def steps_text(self) -> str:
        return "\n".join(f"{i}. {s}" for i, s in enumerate(self.steps, 1))

    def fingerprint(self, extra: str = "") -> str:
        return hashlib.sha256((self.steps_text + "\n--\n" + extra).encode()).hexdigest()[:16]


def parse(path: str | Path) -> TestCase:
    path = Path(path)
    title, variables, steps, in_steps = path.stem, {}, [], False
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("# ") and title == path.stem:
            title = line[2:].strip()
        elif re.match(r"^##\s+steps\b", line, re.I):
            in_steps = True
        elif in_steps and (m := _STEP_RE.match(line)):
            steps.append(m.group(2))
        elif in_steps and steps and line.startswith((" ", "\t")) and line.strip():
            steps[-1] += " " + line.strip()  # wrapped continuation line
        elif not in_steps and (m := _VAR_RE.match(line)):
            variables[m.group(1)] = m.group(2)
    if not steps:
        raise ValueError(f"{path}: no numbered steps found under a '## Steps' heading")
    return TestCase(path, title, variables, steps)


def substitute(value, variables: dict[str, str]):
    if isinstance(value, str):
        def rep(m):
            if m.group(1) not in variables:
                raise KeyError(f"undefined variable ${{{m.group(1)}}}")
            return variables[m.group(1)]
        return _REF_RE.sub(rep, value)
    if isinstance(value, dict):
        return {k: substitute(v, variables) for k, v in value.items()}
    if isinstance(value, list):
        return [substitute(v, variables) for v in value]
    return value
