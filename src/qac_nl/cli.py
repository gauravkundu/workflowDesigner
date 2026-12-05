"""qac-nl: natural-language GUI tests for Perforce QAC, planned by a local LLM.

  qac-nl skills                      list the skills the planner can use
  qac-nl plan  TEST.md [--replan]    compile a test to a plan (cached in plans/)
  qac-nl run   TEST.md ... [--var k=v] [--replan] [--keep-open]
  qac-nl inspect [--props] [--depth N]   dump qagui's UI Automation tree (for writing skills)
  qac-nl spy                         Object Spy window: pick any control, see properties, save to Object Map
  qac-nl spy --at X Y | --cursor     identify one control from the command line (JSON)
  qac-nl objects list|verify|remove  manage the Object Map (objects.json)
  qac-nl designer [WORKFLOW]         Workflow Designer: Object -> Action -> Comparison steps, no code
  qac-nl workflow run WF... [--var k=v]   run designer workflows headless (CI), JUnit report
  qac-nl workflow export WF --python OUT  export a workflow as a pywinauto script
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from . import planner, report, skills
from .config import Config
from .driver import Session
from .llm import LLMError, OllamaClient
from .testcase import parse

ICON = {"passed": "PASS", "failed": "FAIL", "error": "ERR ", "skipped": "skip"}


def _client(cfg: Config, model: str | None):
    return OllamaClient(cfg.llm_host, model or cfg.llm_model, cfg.llm_temperature, cfg.llm_timeout)


def _print_plan(plan: planner.Plan, tc, cached: bool):
    print(f"\nPlan for '{tc.title}' ({'cached' if cached else 'new'}, model {plan.model}):")
    last = None
    for c in plan.calls:
        if c.step != last:
            print(f"  {c.step}. {tc.steps[c.step - 1]}")
            last = c.step
        print(f"       -> {c.skill}({', '.join(f'{k}={v!r}' for k, v in c.args.items())})")
    for w in plan.warnings:
        print(f"  ! {w}")


def cmd_skills(cfg, args):
    for sk in skills.REGISTRY.values():
        flag = "" if sk.verified else "  (unverified on 2026.4)"
        print(f"{sk.name:30} [{sk.kind}] {sk.description}{flag}")
        for n, p in sk.params.items():
            print(f"{'':32}{n}: {p.type}{' ' + str(p.enum) if p.enum else ''}{'' if p.required else ' (optional)'}")


def cmd_plan(cfg, args):
    client = _client(cfg, args.model)
    for t in args.tests:
        tc = parse(t)
        plan, cached = planner.load_or_make(tc, client, cfg.plans_dir, args.replan, cfg.llm_max_repairs)
        _print_plan(plan, tc, cached)
        print(f"  saved: {planner.plan_path(cfg.plans_dir, tc)}")


def cmd_run(cfg, args):
    client = _client(cfg, args.model)
    overrides = dict(v.split("=", 1) for v in args.var)
    run_dir = cfg.artifacts_dir / time.strftime("%Y%m%d-%H%M%S")
    session = Session(cfg.qagui, cfg.startup_timeout)
    results = []

    def show(tc, r):
        extra = f" -- {r.detail.splitlines()[0]}" if r.detail else ""
        print(f"    [{ICON[r.status]}] {r.skill}({', '.join(f'{k}={v!r}' for k, v in r.args.items())}){extra}")
        if r.screenshot:
            print(f"           screenshot: {r.screenshot}")

    from .runner import run_plan
    for t in args.tests:
        tc = parse(t)
        plan, cached = planner.load_or_make(tc, client, cfg.plans_dir, args.replan, cfg.llm_max_repairs)
        _print_plan(plan, tc, cached)
        print("\n  Running:")
        tr = run_plan(tc, plan, session, run_dir, overrides, on_result=show)
        results.append(tr)
        print(f"  => {tr.status.upper()} in {tr.duration:.1f}s")

    junit = report.write_junit(results, run_dir / "junit.xml")
    report.write_json(results, run_dir / "results.json")
    passed = sum(r.status == "passed" for r in results)
    print(f"\n{passed}/{len(results)} passed. Report: {junit}")
    if not args.keep_open:
        session.close(kill=True)  # only kills a qagui this run launched itself
    return 0 if passed == len(results) else 1


def cmd_inspect(cfg, args):
    s = Session(cfg.qagui, cfg.startup_timeout)
    s.connect(launch_if_missing=False)
    if args.props:
        s.props = s.main_win.child_window(title="Project Properties", control_type="Window")
    print(s.dump_tree(args.depth, "props" if args.props else "main"))


def cmd_spy(cfg, args):
    from .spy import core
    from .spy.objectmap import ObjectMap, suggest_name
    if args.at is None and not args.cursor:
        from .spy.app import main as spy_main
        spy_main(args.map)
        return 0
    core.enable_dpi_awareness()
    if args.cursor:
        print(f"Point at the control; capturing in {args.delay}s...", file=sys.stderr)
        time.sleep(args.delay)
        x, y = core.cursor_pos()
    else:
        x, y = args.at
    el = core.element_at(x, y)
    props = core.properties(el)
    out = {"point": [x, y], "properties": props}
    try:
        rn = core.real_name(el)
        out.update(real_name=rn, symbolic_name=suggest_name(rn, props), pywinauto=core.pywinauto_code(rn),
                   path=[core.describe(a) for a in core.ancestors(el)])
        if args.add:
            om = ObjectMap(args.map)
            out["saved_as"] = om.add(args.add if isinstance(args.add, str) else out["symbolic_name"], rn)
            om.save()
    except core.ResolveError as e:
        out["real_name_error"] = str(e)
    if args.highlight:
        core.wrapper(el).draw_outline(colour="red", thickness=3)
    print(json.dumps(out, indent=2, default=str))


def cmd_objects(cfg, args):
    from .spy import core
    from .spy.objectmap import ObjectMap
    om = ObjectMap(args.map)
    if args.action == "list":
        for n in om.names():
            print(f"{n:50} {json.dumps(om.get(n))}")
    elif args.action == "verify":
        bad = 0
        for n in (args.names or om.names()):
            try:
                el = om.resolve(n)
                print(f"[ OK ] {n:50} -> {core.describe(el)}")
            except (core.ResolveError, KeyError) as e:
                bad += 1
                print(f"[FAIL] {n:50} {e}")
        return 1 if bad else 0
    elif args.action == "remove":
        for n in args.names:
            om.remove(n)
        om.save()
    print(f"({len(om.names())} objects in {om.path})", file=sys.stderr)
    return 0


def cmd_designer(cfg, args):
    from .workflow.designer import main as designer_main
    designer_main(args.workflow, cfg)
    return 0


def cmd_workflow(cfg, args):
    from .workflow.engine import Engine, write_reports
    from .workflow.model import Workflow
    if args.action == "export":
        from .workflow.export import to_python
        if len(args.workflows) != 1 or not args.python:
            raise ValueError("export takes one workflow and --python OUT.py")
        wf = Workflow.load(args.workflows[0])
        Path(args.python).write_text(to_python(wf, Path(args.python).name), encoding="utf-8")
        print(f"wrote {args.python}")
        return 0
    if args.action == "check":
        from .spy.objectmap import ObjectMap
        known, bad = set(ObjectMap().names()), 0
        for f in args.workflows:
            probs = Workflow.load(f).problems(known)
            bad += bool(probs)
            print(f"{'OK  ' if not probs else 'FAIL'} {f}" + "".join(f"\n     {p}" for p in probs))
        return 1 if bad else 0

    overrides = dict(v.split("=", 1) for v in args.var)
    run_dir = cfg.artifacts_dir / time.strftime("%Y%m%d-%H%M%S")
    session = Session(cfg.qagui, cfg.startup_timeout)
    results = []

    def show(kind, i, r):
        if kind == "done":
            extra = f"  => {r.actual}" if r.actual else ""
            extra += f"  -- {r.message.splitlines()[0]}" if r.message else ""
            print(f"  [{ICON[r.status]}] {r.index:3}. {r.sentence}{extra}")
            if r.screenshot:
                print(f"         screenshot: {r.screenshot}")
        elif kind == "log":
            print(f"               | {r}")

    for f in args.workflows:
        wf = Workflow.load(f)
        print(f"\nWorkflow '{wf.name}' ({f}), {len(wf.steps)} steps:")
        res = Engine(wf, run_dir, overrides, on_event=show, session=session, debug=args.debug).run()
        print(f"  => {res.status.upper()} in {res.duration:.1f}s")
        results.append(res)
    junit = write_reports(results, run_dir)
    passed = sum(r.status == "passed" for r in results)
    print(f"\n{passed}/{len(results)} workflows passed. Report: {junit}")
    if not args.keep_open:
        session.close(kill=True)
    return 0 if passed == len(results) else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="qac-nl", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default="config.toml")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("skills")
    for name in ("plan", "run"):
        p = sub.add_parser(name)
        p.add_argument("tests", nargs="+")
        p.add_argument("--replan", action="store_true", help="ignore cached plans")
        p.add_argument("--model", help="override the Ollama model from config")
        if name == "run":
            p.add_argument("--var", action="append", default=[], help="override a test variable: name=value")
            p.add_argument("--keep-open", action="store_true", help="leave a qagui this run launched open")
    p = sub.add_parser("inspect")
    p.add_argument("--props", action="store_true", help="dump the open Project Properties dialog")
    p.add_argument("--depth", type=int, default=6)
    p = sub.add_parser("spy", help="Object Spy: GUI picker, or identify the control at a point/the cursor")
    p.add_argument("--at", type=int, nargs=2, metavar=("X", "Y"), help="identify the control at screen point X Y")
    p.add_argument("--cursor", action="store_true", help="identify the control under the mouse after --delay")
    p.add_argument("--delay", type=float, default=3.0)
    p.add_argument("--highlight", action="store_true", help="outline the control on screen")
    p.add_argument("--add", nargs="?", const=True, metavar="NAME", help="save to the Object Map (optional name)")
    p.add_argument("--map", help="Object Map file (default: objects.json in the project)")
    p = sub.add_parser("objects", help="Object Map: list | verify [names] | remove names")
    p.add_argument("action", choices=["list", "verify", "remove"])
    p.add_argument("names", nargs="*")
    p.add_argument("--map", help="Object Map file (default: objects.json in the project)")
    p = sub.add_parser("designer", help="Workflow Designer (no-code Object -> Action -> Comparison tests)")
    p.add_argument("workflow", nargs="?", help="workflow file to open")
    p = sub.add_parser("workflow", help="run | check | export designer workflows")
    p.add_argument("action", choices=["run", "check", "export"])
    p.add_argument("workflows", nargs="+")
    p.add_argument("--var", action="append", default=[], help="override a workflow variable: name=value")
    p.add_argument("--keep-open", action="store_true", help="leave a qagui this run launched open")
    p.add_argument("--debug", action="store_true", help="detailed log: values after ${...}, objects found, timings")
    p.add_argument("--python", help="export: output .py file")
    args = ap.parse_args(argv)
    cfg = Config.load(args.config)
    try:
        return {"skills": cmd_skills, "plan": cmd_plan, "run": cmd_run, "inspect": cmd_inspect,
                "spy": cmd_spy, "objects": cmd_objects, "designer": cmd_designer,
                "workflow": cmd_workflow}[args.cmd](cfg, args) or 0
    except (LLMError, planner.PlanningError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
