"""JUnit XML (for CI) and a JSON results file."""
from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from dataclasses import asdict
from pathlib import Path

from .runner import TestResult


def write_junit(results: list[TestResult], path: Path) -> Path:
    suite = ET.Element("testsuite", name="qac-nl", tests=str(len(results)),
                       failures=str(sum(r.status == "failed" for r in results)),
                       errors=str(sum(r.status == "error" for r in results)),
                       time=f"{sum(r.duration for r in results):.2f}")
    for tr in results:
        case = ET.SubElement(suite, "testcase", classname=tr.test.path.stem, name=tr.test.title,
                             time=f"{tr.duration:.2f}")
        bad = next((r for r in tr.results if r.status in ("failed", "error")), None)
        if bad:
            tag = "failure" if bad.status == "failed" else "error"
            el = ET.SubElement(case, tag, message=f"step {bad.step} / {bad.skill}: {bad.detail.splitlines()[0] if bad.detail else ''}")
            el.text = tr.test.steps[bad.step - 1] + "\n\n" + bad.detail + (f"\nscreenshot: {bad.screenshot}" if bad.screenshot else "")
        log = "\n".join(f"[{r.status:7}] step {r.step}: {r.skill} {json.dumps(r.args)} ({r.duration:.1f}s) {r.detail.splitlines()[0] if r.detail else ''}"
                        for r in tr.results)
        ET.SubElement(case, "system-out").text = log
    path.parent.mkdir(parents=True, exist_ok=True)
    ET.ElementTree(suite).write(path, encoding="utf-8", xml_declaration=True)
    return path


def write_json(results: list[TestResult], path: Path) -> Path:
    data = [{
        "test": str(tr.test.path), "title": tr.test.title, "status": tr.status, "duration": tr.duration,
        "model": tr.plan.model, "plan_warnings": tr.plan.warnings,
        "calls": [asdict(r) for r in tr.results],
    } for tr in results]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return path
