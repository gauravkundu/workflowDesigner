"""Offline unit tests: no GUI and no LLM needed (the LLM is faked)."""
import json
from pathlib import Path

import pytest

from qac_nl import planner, skills
from qac_nl.driver import resolve_component
from qac_nl.testcase import parse, substitute

SAMPLE = Path(__file__).parent.parent / "nl_tests" / "add_dataflow.md"

GOOD = {"calls": [
    {"step": 1, "skill": "launch_qagui", "args": {}},
    {"step": 1, "skill": "open_project", "args": {"path": "${project}"}},
    {"step": 2, "skill": "open_project_properties", "args": {}},
    {"step": 2, "skill": "switch_properties_tab", "args": {"tab": "Analysis"}},
    {"step": 3, "skill": "select_toolchain_view", "args": {"view": "Whole Project Components"}},
    {"step": 4, "skill": "check_component_available", "args": {"component": "dataflow"}},
    {"step": 4, "skill": "check_component_not_active", "args": {"component": "dataflow"}},
    {"step": 5, "skill": "add_component", "args": {"component": "dataflow"}},
    {"step": 6, "skill": "check_component_active", "args": {"component": "dataflow"}},
    {"step": 7, "skill": "save_properties", "args": {}},
]}


class FakeClient:
    model = "fake"

    def __init__(self, *responses):
        self.responses, self.seen = list(responses), []

    def chat_json(self, messages, schema):
        self.seen.append(messages)
        return self.responses.pop(0)


def test_parse_sample():
    tc = parse(SAMPLE)
    assert tc.title == "Add Dataflow to the analysis toolchain"
    assert tc.variables == {"project": r"C:\temp\qac-nl\sample_mixsource"}
    assert len(tc.steps) == 7


def test_valid_plan_passes():
    calls, errors, _ = planner.validate(GOOD, 7)
    assert errors == [] and len(calls) == 10


@pytest.mark.parametrize("mutate,expect", [
    (lambda p: p["calls"].pop(0), "first call must be launch_qagui"),
    (lambda p: p["calls"].append({"step": 7, "skill": "fly_to_moon", "args": {}}), "unknown skill"),
    (lambda p: p["calls"][3]["args"].update(tab="Analyse"), "not in"),
    (lambda p: p["calls"][1]["args"].clear(), "missing required arg"),
    (lambda p: p["calls"].pop(), "not covered"),
])
def test_invalid_plans_rejected(mutate, expect):
    bad = json.loads(json.dumps(GOOD))
    mutate(bad)
    _, errors, _ = planner.validate(bad, 7)
    assert any(expect in e for e in errors), errors


def test_repair_loop_feeds_errors_back():
    bad = json.loads(json.dumps(GOOD))
    bad["calls"].pop()
    client = FakeClient(bad, GOOD)
    plan = planner.make_plan(parse(SAMPLE), client, max_repairs=1)
    assert len(plan.calls) == 10
    assert "not covered" in client.seen[1][-1]["content"]


def test_nested_model_output_is_flattened():
    nested = {"steps": []}
    for c in GOOD["calls"]:
        while len(nested["steps"]) < c["step"]:
            nested["steps"].append({"step_text": "", "calls": []})
        nested["steps"][c["step"] - 1]["calls"].append({"skill": c["skill"], "args": c["args"]})
    plan = planner.make_plan(parse(SAMPLE), FakeClient(nested), max_repairs=0)
    assert [(c.step, c.skill) for c in plan.calls] == [(c["step"], c["skill"]) for c in GOOD["calls"]]


def test_plan_cache_roundtrip(tmp_path):
    tc = parse(SAMPLE)
    plan, cached = planner.load_or_make(tc, FakeClient(GOOD), tmp_path)
    assert not cached
    plan2, cached2 = planner.load_or_make(tc, FakeClient(), tmp_path)  # no responses: must not call LLM
    assert cached2 and plan2.calls == plan.calls


def test_substitute_and_resolve():
    assert substitute({"path": "${p}\\x"}, {"p": "C:"}) == {"path": "C:\\x"}
    with pytest.raises(KeyError):
        substitute("${nope}", {})
    names = ["qac 10.1.0", "dataflow 2.2.0", "qacpp 7.0.0"]
    assert resolve_component(names, "dataflow") == "dataflow 2.2.0"
    assert resolve_component(names, "QACPP") == "qacpp 7.0.0"
    assert resolve_component(names, "qac") == "qac 10.1.0"
    assert resolve_component(names, "misra") is None


def test_every_skill_has_description():
    for sk in skills.REGISTRY.values():
        assert sk.description and sk.kind in ("action", "check")
