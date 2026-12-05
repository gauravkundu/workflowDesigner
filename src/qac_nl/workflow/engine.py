"""Run a workflow against the live desktop (pywinauto / UI Automation).

Checks are synchronised like Squish's waitFor: a "get" step re-reads the
control until the comparison passes or the step timeout runs out, so tests
don't need fixed sleeps.
"""
from __future__ import annotations

import json
import subprocess
import threading
import time
import traceback
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable

from ..testcase import substitute
from .model import (APP, COMMAND_SHELLS, FUNC, FUNC_PREFIX, NO_VALUE_OPS, OPS, QAC_PREFIX, Step, Workflow, compare, escape_text,
                    get_action, is_variable, keys_to_pywinauto, var_name)

POLL = 0.25
ITEM_TYPES = ("ListItem", "TreeItem", "TabItem", "DataItem", "MenuItem", "RadioButton", "Hyperlink")


class StepFailed(AssertionError):
    """The step ran but its comparison did not hold (a test failure, not an error)."""


@dataclass
class StepResult:
    index: int            # 1-based position in the workflow
    sentence: str
    status: str           # passed | failed | error | skipped
    actual: str = ""
    message: str = ""
    duration: float = 0.0
    screenshot: str | None = None
    log: list[str] = field(default_factory=list)  # Log steps, saved variables and (detailed log) step details


class FunctionStepError(Exception):
    """A step inside a called function raised an error (the message says which step)."""


class UnsetVariable(LookupError):
    def __str__(self):
        return (f"variable ${{{self.args[0]}}} has no value yet. Give it a starting value (⚙ Variables) "
                f"or set it in an earlier step (① ${{{self.args[0]}}}  ② Set value, or 'Save result as variable').")


@dataclass
class WorkflowResult:
    name: str
    path: str
    results: list[StepResult] = field(default_factory=list)
    duration: float = 0.0
    variables: dict = field(default_factory=dict)

    @property
    def status(self) -> str:
        sts = {r.status for r in self.results}
        return "error" if "error" in sts else "failed" if "failed" in sts else "passed"


class Engine:
    def __init__(self, wf: Workflow, artifacts: Path, variables: dict | None = None,
                 on_event: Callable[[str, int, object], None] | None = None,
                 stop: threading.Event | None = None, session=None, qagui: str | None = None,
                 objmap=None, debug: bool = False):
        self.wf = wf
        self.artifacts = Path(artifacts)
        self.vars: dict[str, str] = {**wf.variables, **(variables or {})}
        self.on_event = on_event or (lambda kind, idx, payload: None)
        self.stop = stop or threading.Event()
        self._session = session
        self._qagui = qagui
        self._objmap = objmap
        self.debug = debug          # detailed log: values after ${...}, objects found, timings
        self._cur: StepResult | None = None
        self._calls: list[str] = []            # function call stack (for messages and recursion)
        self._fn_objects: dict[str, dict] = {}  # real names of objects used by called functions

    # ---- running -------------------------------------------------------------------

    def run(self, indices: list[int] | None = None) -> WorkflowResult:
        """Run the given 0-based step indices (default: all) in order."""
        _com_init()
        indices = list(range(len(self.wf.steps))) if indices is None else indices
        out = WorkflowResult(self.wf.name, str(self.wf.path or ""))
        t0, halted = time.monotonic(), False
        for i in indices:
            step = self.wf.steps[i]
            if halted or self.stop.is_set() or not step.enabled:
                why = "disabled" if not step.enabled else "stopped by user" if self.stop.is_set() else "earlier step failed"
                r = StepResult(i + 1, step.sentence(), "skipped", message=why)
            else:
                self.on_event("start", i, None)
                r = self.run_step(i, step)
                halted = r.status != "passed" and step.on_fail == "stop"
            out.results.append(r)
            self.on_event("done", i, r)
        out.duration = time.monotonic() - t0
        out.variables = dict(self.vars)
        return out

    # ---- logging / variables -------------------------------------------------------

    def log(self, text: str):
        """A line for the run log: shown live in the designer / console and kept in the report."""
        if self._cur is not None:
            self._cur.log.append(text)
            self.on_event("log", self._cur.index - 1, text)
        else:
            self.on_event("log", -1, text)

    def detail(self, text: str):
        if self.debug:
            self.log("· " + text)

    def set_var(self, name: str, value: str):
        self.vars[name] = value
        self.log(f"${{{name}}} = {value!r}")
        self.on_event("var", self._cur.index - 1 if self._cur else -1, (name, value))

    def subst(self, text: str) -> str:
        """Replace ${name} references; unset variables give a clear error."""
        try:
            out = substitute(text, self.vars)
        except KeyError as e:
            name = str(e.args[0]).split("${")[-1].rstrip("}") if e.args else "?"
            raise UnsetVariable(name) from None
        if out != text:
            self.detail(f"{text!r} → {out!r}")
        return out

    def run_step(self, i: int, step: Step) -> StepResult:
        t = time.monotonic()
        r = StepResult(i + 1, step.sentence(), "passed")
        self._cur = r
        try:
            problems = step.problems()
            if problems:
                raise ValueError("; ".join(problems))
            value = self.subst(step.value)
            actual = self._execute(step, value)
            if actual is not None:
                r.actual = _fmt(actual)
            if step.store_as:
                self.set_var(step.store_as, r.actual)
        except StepFailed as e:
            r.status, r.message = "failed", str(e)
        except Exception as e:
            r.status = "error"
            r.message = str(e) if isinstance(e, UnsetVariable) else f"{type(e).__name__}: {e}"
            if not isinstance(e, (LookupError, ValueError, TimeoutError, FunctionStepError)):
                r.message += "\n" + traceback.format_exc(limit=2)
        r.duration = time.monotonic() - t
        self.detail(f"{r.status} in {r.duration:.2f}s")
        if r.status != "passed":
            r.screenshot = self.screenshot(f"{i + 1:02d}_{_slug(step.action)}_failed.png")
        self._cur = None
        return r

    # ---- step execution ---------------------------------------------------------------

    def _execute(self, step: Step, value: str):
        action = get_action(step.action)
        if step.object == APP:
            return self._app_action(step, value)
        if step.object == FUNC:
            return self._call(step, value)
        if is_variable(step.object):
            return self._var_action(step, value)
        if action.kind == "get":
            return self._check(step, action, value)

        w = self.find(step.object, step.timeout)
        name = step.action
        if name == "Click":
            w.click_input()
        elif name == "Double-click":
            w.double_click_input()
        elif name == "Right-click":
            w.right_click_input()
        elif name == "Hover":
            from pywinauto import mouse
            mouse.move(coords=_centre(w))
        elif name == "Type text":
            w.click_input()
            w.type_keys(escape_text(value), with_spaces=True, with_tabs=True, with_newlines=True, set_foreground=False)
        elif name == "Set text":
            _set_text(w, value)
        elif name == "Select":
            return _select(w, value, step.timeout)
        elif name in ("Check", "Uncheck"):
            _set_checked(w, name == "Check", step.timeout)
        elif name == "Wait for":
            pass  # find() already waited
        return None

    def _call(self, step: Step, value: str):
        """Run a function's steps. Its parameters are set for the call and restored afterwards;
        other variables its steps set (e.g. 'Save result as variable') stay set: that is how a
        function returns values."""
        from . import functions
        name = step.action[len(FUNC_PREFIX):]
        fn = functions.get(name)
        if fn is None:
            raise LookupError(f"function {name!r} not found in {functions.functions_dir()}")
        if len(self._calls) >= 10:
            raise RecursionError(f"functions call each other more than 10 levels deep: {' → '.join(self._calls)}")
        problems = functions.call_problems(step)
        if problems:
            raise ValueError("; ".join(problems))
        args = {**{k: self.subst(v) for k, v in fn.variables.items()}, **functions.parse_args(value)}
        missing = object()
        saved = {k: self.vars.get(k, missing) for k in args}
        self._fn_objects.update(fn.objects)
        self._calls.append(name)
        prefix = "  " * (len(self._calls) - 1) + f"ƒ {name}"
        self.log(f"{prefix}: start" + (f" ({functions.format_args(args)})" if args else ""))
        failures = []
        try:
            self.vars.update(args)
            for k, sub in enumerate(fn.steps, 1):
                if self.stop.is_set():
                    raise TimeoutError("stopped by user")
                if not sub.enabled:
                    continue
                t = time.monotonic()
                try:
                    probs = sub.problems()
                    if probs:
                        raise ValueError("; ".join(probs))
                    actual = self._execute(sub, self.subst(sub.value))
                    shown = _fmt(actual) if actual is not None else ""
                    if sub.store_as:
                        self.set_var(sub.store_as, shown)
                    self.log(f"{prefix} {k}. ✔ {sub.sentence()}" + (f"  => {shown}" if shown else "")
                             + (f"  ({time.monotonic() - t:.1f}s)" if self.debug else ""))
                except Exception as e:
                    kind = "failed" if isinstance(e, StepFailed) else "error"
                    msg = str(e) if isinstance(e, (StepFailed, UnsetVariable, FunctionStepError)) \
                        else f"{type(e).__name__}: {e}"
                    self.log(f"{prefix} {k}. ✘ {sub.sentence()}  -- {msg.splitlines()[0]}")
                    where = f"in function '{name}', step {k} ({sub.sentence()}): {msg}"
                    if sub.on_fail == "stop":
                        raise (StepFailed(where) if kind == "failed" else FunctionStepError(where)) from None
                    failures.append((kind, where))
        finally:
            self._calls.pop()
            for k, old in saved.items():  # parameters are local to the call
                if old is missing:
                    self.vars.pop(k, None)
                else:
                    self.vars[k] = old
        if failures:
            text = "; ".join(w for _, w in failures)
            raise FunctionStepError(text) if any(k == "error" for k, _ in failures) else StepFailed(text)
        self.log(f"{prefix}: done")
        return None

    def _var_action(self, step: Step, value: str):
        name = var_name(step.object)
        if step.action == "Set value":
            self.set_var(name, value)
            return value
        if name not in self.vars:
            raise UnsetVariable(name)
        current = self.vars[name]
        if step.action == "Log value":
            self.log(f"${{{name}}} = {current!r}")
            return current
        if not compare(step.op, current, value, step.ignore_case):
            want = OPS.get(step.op, step.op) + ("" if step.op in NO_VALUE_OPS else f" {value!r}")
            raise StepFailed(f"${{{name}}} is {current!r}, expected: {want}"
                             f"{' (ignoring case)' if step.ignore_case else ''}")
        return current

    def _check(self, step: Step, action, expected: str):
        """Read the property until the comparison holds or the timeout runs out."""
        deadline = time.monotonic() + max(step.timeout, 0)
        last, last_err = None, None
        while True:
            try:
                last, last_err = self._read(step.object, step.action), None
                if compare(step.op, last, expected, step.ignore_case):
                    return last
            except ValueError:
                raise  # bad number / pattern: retrying won't help
            except Exception as e:
                last_err = e
            if time.monotonic() >= deadline or self.stop.is_set():
                break
            time.sleep(POLL)
        if last_err is not None:
            raise LookupError(f"could not read {step.action.lower()} of {step.object}: {last_err}")
        want = OPS.get(step.op, step.op) + ("" if step.op in NO_VALUE_OPS else f" {expected!r}")
        raise StepFailed(f"{step.action} of {step.object} was {_fmt(last)!r}, expected: {want}"
                         f"{' (ignoring case)' if step.ignore_case else ''} (waited {step.timeout:g}s)")

    def _read(self, obj: str, action: str):
        from ..spy import core
        if action in ("Exists", "Is visible"):
            try:
                el = core.resolve(self.real_name(obj))
            except core.ResolveError:
                return False
            return True if action == "Exists" else bool(core.wrapper(el).is_visible())
        w = core.wrapper(core.resolve(self.real_name(obj)))
        if action == "Get text / value":
            return _text_of(w)
        if action == "Get items":
            return [_text_of(i) for i in _items(w)]
        if action == "Get item count":
            return len(_items(w))
        if action == "Is enabled":
            return bool(w.is_enabled())
        if action == "Is checked":
            return w.get_toggle_state() == 1
        if action == "Is selected":
            return bool(w.iface_selection_item.CurrentIsSelected)
        raise ValueError(f"cannot read {action!r}")

    def _app_action(self, step: Step, value: str):
        name = step.action
        if name == "Launch application":
            return self._launch(value, step.timeout)
        if name in COMMAND_SHELLS:
            return self._command(step, value)
        if name == "Press keys":
            from pywinauto import keyboard
            keyboard.send_keys(keys_to_pywinauto(value), with_spaces=True, pause=0.05)
            return None
        if name == "Wait (seconds)":
            end = time.monotonic() + float(value or 0)
            while time.monotonic() < end and not self.stop.is_set():
                time.sleep(0.1)
            return None
        if name == "Log message":
            self.log(value)
            return value
        if name == "Take screenshot":
            return self.screenshot(f"{step.note or 'screenshot'}_{time.strftime('%H%M%S')}.png")
        if name.startswith(QAC_PREFIX):
            return self._qac_skill(name[len(QAC_PREFIX):], value)
        raise ValueError(f"unknown application action {name!r}")

    def _command(self, step: Step, command: str):
        """Run a cmd.exe / PowerShell command line, then check its output or exit code."""
        a = get_action(step.action)
        rc, output = run_command(command, COMMAND_SHELLS[step.action], step.timeout, self.stop)
        expected = self.subst(step.expected)
        if a.result == "number":  # "Get exit code of command"
            actual, what = rc, "exit code"
        else:
            if rc != 0:
                raise StepFailed(f"command failed with exit code {rc}" + (f": {_tail(output)}" if output else ""))
            actual, what = output, "output"
        if not compare(step.op, actual, expected, step.ignore_case):
            want = OPS.get(step.op, step.op) + ("" if step.op in NO_VALUE_OPS else f" {expected!r}")
            raise StepFailed(f"{what} of the command was {_tail(str(actual))!r}, expected: {want}"
                             f"{' (ignoring case)' if step.ignore_case else ''}")
        return actual

    def _launch(self, value: str, timeout: float) -> str:
        """Start a program. A .exe that already has a window open is reused rather than started
        again (a second qagui means a second license and two identical windows); after starting
        it, wait until it shows a window."""
        from ..spy import core
        exe = Path(value.strip('"'))
        if not (exe.suffix.lower() == ".exe" and exe.exists()):
            proc = subprocess.Popen(value, shell=True)  # a command line: start it and move on
            return f"pid {proc.pid}"

        def app_windows():
            try:
                return [e for e in core._find(top_level_only=True)
                        if core.process_image(e.process_id).lower() == exe.name.lower()]
            except Exception:
                return []
        running = app_windows()
        if running:
            return f"already running (pid {running[0].process_id}): reused"
        proc = subprocess.Popen([str(exe)])
        deadline = time.monotonic() + max(timeout, 60)
        while not app_windows():
            if proc.poll() is not None and proc.returncode != 0:
                raise RuntimeError(f"{exe.name} exited with code {proc.returncode}")
            if time.monotonic() > deadline or self.stop.is_set():
                raise TimeoutError(f"{exe.name} started (pid {proc.pid}) but showed no window "
                                   f"within {max(timeout, 60):g}s")
            time.sleep(0.5)
        return f"started, pid {proc.pid}"

    def _qac_skill(self, skill_name: str, value: str):
        from .. import skills
        from ..driver import Session
        sk = skills.REGISTRY[skill_name]
        args = parse_skill_args(sk, value)
        problems = skills.validate_call(skill_name, args)
        if problems:
            raise ValueError("; ".join(problems))
        if self._session is None:
            from ..config import Config
            cfg = Config.load()
            self._session = Session(self._qagui or cfg.qagui, cfg.startup_timeout)
        if skill_name != "launch_qagui" and self._session.main_win is None:
            self._session.connect(launch_if_missing=False)  # attach to a qagui that is already open
        try:
            return sk.fn(self._session, **args)
        except skills.CheckFailed as e:
            raise StepFailed(str(e)) from e

    # ---- objects -------------------------------------------------------------------------

    def real_name(self, obj: str) -> dict:
        if obj in self.wf.objects:
            return self.wf.objects[obj]
        if obj in self._fn_objects:  # used inside a called function
            return self._fn_objects[obj]
        if self._objmap is None:
            from ..spy.objectmap import ObjectMap
            self._objmap = ObjectMap()
        try:
            return self._objmap.get(obj)
        except KeyError:
            raise LookupError(f"object {obj!r} is not in the workflow or the Object Map; spy it again") from None

    def find(self, obj: str, timeout: float):
        """Wrapper for obj, waiting up to timeout seconds for it to appear (exactly once)."""
        from ..spy import core
        rn = self.real_name(obj)
        deadline, last = time.monotonic() + max(timeout, 0), None
        while True:
            try:
                w = core.wrapper(core.resolve(rn))
                if self.debug:
                    r = w.rectangle()
                    self.detail(f"found {obj}: {core.describe(w.element_info)} at "
                                f"({r.left}, {r.top})-({r.right}, {r.bottom})")
                return w
            except core.ResolveError as e:
                last = e
            if time.monotonic() >= deadline or self.stop.is_set():
                raise LookupError(f"{obj} not found after {timeout:g}s: {last}")
            time.sleep(POLL)

    def screenshot(self, filename: str) -> str | None:
        try:
            from PIL import ImageGrab
            path = self.artifacts / _slug(self.wf.name) / filename
            path.parent.mkdir(parents=True, exist_ok=True)
            ImageGrab.grab(all_screens=True).save(path)
            return str(path)
        except Exception:
            return None


# ---------------------------------------------------------------------------
# Control helpers
# ---------------------------------------------------------------------------

CREATE_NO_WINDOW = 0x08000000


def run_command(command: str, shell: str = "cmd", timeout: float = 0, stop: threading.Event | None = None):
    """Run a command line and wait for it; return (exit code, stdout + stderr stripped).

    timeout <= 0 waits without limit. On timeout or stop the whole process tree is killed.
    """
    if shell == "powershell":
        args = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", command]
    else:
        args = f'cmd.exe /d /s /c "{command}"'  # /s: strip the outer quotes, run the rest unchanged
    proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            creationflags=CREATE_NO_WINDOW)
    deadline = time.monotonic() + timeout if timeout and timeout > 0 else None
    out = b""
    while True:
        try:
            out, _ = proc.communicate(timeout=0.25)
            break
        except subprocess.TimeoutExpired:
            stopped = stop is not None and stop.is_set()
            if stopped or (deadline is not None and time.monotonic() > deadline):
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True,
                               creationflags=CREATE_NO_WINDOW)
                proc.communicate()
                raise TimeoutError("stopped by user" if stopped else
                                   f"command still running after {timeout:g}s (raise 'Wait up to'); it was stopped")
    return proc.returncode, _decode(out).strip()


def _decode(data: bytes) -> str:
    """Console programs write UTF-8 or the OEM code page; try UTF-8 first."""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("oem", errors="replace")


def _tail(text: str, limit: int = 300) -> str:
    text = text.strip()
    return text if len(text) <= limit else "..." + text[-limit:]


def _com_init():
    """Worker threads need COM initialised before using UI Automation."""
    try:
        import comtypes
        comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
    except Exception:
        pass


def _centre(w):
    r = w.rectangle()
    return ((r.left + r.right) // 2, (r.top + r.bottom) // 2)


def _text_of(w) -> str:
    """Value pattern (edits, combos) -> Text pattern (documents) -> label."""
    try:
        v = w.iface_value.CurrentValue
        if v is not None:
            return str(v)
    except Exception:
        pass
    try:
        return str(w.iface_text.DocumentRange.GetText(-1))
    except Exception:
        pass
    return w.window_text()


def _items(w) -> list:
    ct = w.element_info.control_type
    if ct in ITEM_TYPES:
        return [w]
    for t in ITEM_TYPES:
        found = w.descendants(control_type=t)
        if found:
            return found
    return w.children()


def _match_item(items: list, text: str):
    """Exact, then case-insensitive exact, then prefix, then substring."""
    names = [(i, (i.window_text() or "")) for i in items]
    t = text.casefold()
    for pick in (lambda n: n == text, lambda n: n.casefold() == t,
                 lambda n: n.casefold().startswith(t), lambda n: t in n.casefold()):
        for i, n in names:
            if pick(n):
                return i
    return None


def _select(w, value: str, timeout: float):
    ct = w.element_info.control_type
    if not value:
        try:
            w.select()
        except Exception:
            w.click_input()
        return w.window_text()
    if ct == "ComboBox":
        try:
            w.expand()
        except Exception:
            w.click_input()
        time.sleep(0.4)
    deadline, item = time.monotonic() + max(timeout, 1), None
    while item is None:
        item = _match_item(_items(w), value)
        if item is None and ct == "ComboBox":
            # Some popups are not children of the combo: search its window.
            from ..spy import core
            top = core.wrapper(core.top_window(w.element_info))
            item = _match_item(top.descendants(control_type="ListItem"), value)
        if item is None and time.monotonic() >= deadline:
            avail = [i.window_text() for i in _items(w)][:30]
            raise LookupError(f"no item {value!r} in {w.window_text() or ct}; items: {avail}")
        if item is None:
            time.sleep(POLL)
    if ct in ("ComboBox",) or item.element_info.control_type in ("TabItem", "ListItem", "MenuItem"):
        item.click_input()
    else:
        try:
            item.select()
        except Exception:
            item.click_input()
    return item.window_text()


def _set_text(w, value: str):
    try:
        w.set_edit_text(value)
        return
    except Exception:
        pass
    w.iface_value.SetValue(value)


def _set_checked(w, want: bool, timeout: float):
    def state():
        return w.get_toggle_state() == 1
    if state() == want:
        return
    try:
        w.toggle()
    except Exception:
        w.click_input()
    deadline = time.monotonic() + min(timeout, 5)
    while state() != want:
        if time.monotonic() >= deadline:
            raise StepFailed(f"check box is still {'ticked' if state() else 'unticked'}")
        time.sleep(POLL)


def parse_skill_args(sk, value: str) -> dict:
    """'C:\\proj' for one-parameter skills, else 'name=value; name2=value2'. Converts types."""
    value = (value or "").strip()
    if not sk.params:
        return {}
    if len(sk.params) == 1 and not _looks_like_kv(value, sk.params):
        raw = {next(iter(sk.params)): value} if value else {}
    else:
        raw = {}
        for part in filter(None, (p.strip() for p in value.split(";"))):
            if "=" not in part:
                raise ValueError(f"expected name=value, got {part!r}; parameters: {list(sk.params)}")
            k, v = part.split("=", 1)
            raw[k.strip()] = v.strip()
    out = {}
    for k, v in raw.items():
        p = sk.params.get(k)
        if p is not None and p.type == "integer":
            v = int(v)
        elif p is not None and p.type == "boolean":
            v = v.lower() in ("1", "true", "yes", "on")
        out[k] = v
    return out


def _looks_like_kv(value: str, params) -> bool:
    return any(value.startswith(f"{p}=") or value.startswith(f"{p} =") for p in params)


def _fmt(v) -> str:
    if isinstance(v, (list, tuple)):
        return ", ".join(map(str, v))
    return str(v)


def _slug(s: str) -> str:
    import re
    return re.sub(r"[^A-Za-z0-9]+", "_", s).strip("_") or "step"


# ---------------------------------------------------------------------------
# Reports
# ---------------------------------------------------------------------------

def _log_text(wr: WorkflowResult) -> str:
    """Steps with their results, messages and log lines, as plain text."""
    lines = []
    for r in wr.results:
        lines.append(f"[{r.status:7}] {r.index:3}. {r.sentence}" + (f"  => {r.actual}" if r.actual else ""))
        lines += [f"              {m}" for m in (r.message.splitlines() if r.message else [])]
        lines += [f"              | {m}" for m in r.log]
        if r.screenshot:
            lines.append(f"              screenshot: {r.screenshot}")
    return "\n".join(lines)


def write_reports(results: list[WorkflowResult], run_dir: Path) -> Path:
    run_dir.mkdir(parents=True, exist_ok=True)
    suite = ET.Element("testsuite", name="qac-nl-workflows", tests=str(len(results)),
                       failures=str(sum(r.status == "failed" for r in results)),
                       errors=str(sum(r.status == "error" for r in results)),
                       time=f"{sum(r.duration for r in results):.2f}")
    for wr in results:
        case = ET.SubElement(suite, "testcase", classname="workflow", name=wr.name, time=f"{wr.duration:.2f}")
        bad = next((r for r in wr.results if r.status in ("failed", "error")), None)
        if bad:
            el = ET.SubElement(case, "failure" if bad.status == "failed" else "error",
                               message=f"step {bad.index}: {bad.message.splitlines()[0] if bad.message else ''}")
            el.text = f"{bad.sentence}\n\n{bad.message}" + (f"\nscreenshot: {bad.screenshot}" if bad.screenshot else "")
        ET.SubElement(case, "system-out").text = _log_text(wr)
    junit = run_dir / "junit.xml"
    ET.ElementTree(suite).write(junit, encoding="utf-8", xml_declaration=True)
    (run_dir / "run.log").write_text("\n\n".join(
        f"Workflow '{wr.name}' ({wr.path or 'unsaved'}): {wr.status.upper()} in {wr.duration:.1f}s\n" + _log_text(wr)
        + "\nVariables at the end:\n" + "\n".join(f"  ${{{k}}} = {v!r}" for k, v in wr.variables.items())
        for wr in results) + "\n", encoding="utf-8")
    (run_dir / "results.json").write_text(json.dumps(
        [{**{k: v for k, v in asdict(wr).items() if k != "results"}, "status": wr.status,
          "steps": [asdict(r) for r in wr.results]} for wr in results], indent=2), encoding="utf-8")
    return junit
