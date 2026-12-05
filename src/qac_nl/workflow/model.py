"""Workflow model: a list of Object -> Action -> Comparison steps, stored as JSON.

A step reads like a sentence a non-coder can check:

    MainWindow.Save_Button   ->  Is enabled   ->  is True
    Props.Toolchain_ComboBox ->  Select       ->  Whole Project Components
    Props.Active_List        ->  Get items    ->  contains  "dataflow"   (store as ${active})

Objects are Object Map symbolic names (captured with the Spy, Ctrl = capture).
Their real names are embedded in the workflow file so it is self-contained;
the shared objects.json is the fallback.
"""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

APP = "(Application)"
FUNC = "(Function)"        # ① for a step that calls a function (a saved sequence of steps)
FUNC_PREFIX = "Call: "     # ② for such a step, e.g. "Call: Open project"  # pseudo-object for steps that target no control

# ---------------------------------------------------------------------------
# Actions
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Action:
    name: str
    kind: str                 # "do" (acts), "get" (reads a value, optionally compares), "app" (no object),
    #                           "var" (works on a ${variable})
    value_role: str | None    # "input" (value is used by the action) | "expected" (compared) | None
    #                           | "command" (value is a command line; its result is compared with Step.expected)
    result: str | None = None  # get/command actions: "text" | "bool" | "number" | "list"
    hint: str = ""


OBJECT_ACTIONS: list[Action] = [
    Action("Click", "do", None, hint="Left-click the centre of the control."),
    Action("Double-click", "do", None),
    Action("Right-click", "do", None),
    Action("Hover", "do", None, hint="Move the mouse over the control (e.g. to show a tooltip)."),
    Action("Type text", "do", "input",
           hint="Clicks the control, then types. Special keys in braces: {ENTER} {TAB} {ESC} {F5}."),
    Action("Set text", "do", "input", hint="Replaces the whole text of an edit box (no typing)."),
    Action("Select", "do", "input",
           hint="Pick an entry in a drop-down, list, tab bar or tree by its text (exact, then prefix). "
                "Empty = select the object itself."),
    Action("Check", "do", None, hint="Tick a check box (no-op if already ticked)."),
    Action("Uncheck", "do", None, hint="Untick a check box (no-op if already unticked)."),
    Action("Wait for", "do", None, hint="Wait until the control is on screen (up to the step timeout)."),
    Action("Get text / value", "get", "expected", "text",
           hint="Edit/combo value, document text, or the label. Compare it, and/or store it in a variable."),
    Action("Get items", "get", "expected", "list",
           hint="Texts of the items of a list, combo, tree or tab bar. 'contains x' = an item equals or starts with x."),
    Action("Get item count", "get", "expected", "number"),
    Action("Is enabled", "get", "expected", "bool"),
    Action("Is visible", "get", "expected", "bool", hint="False also passes when the control does not exist."),
    Action("Exists", "get", "expected", "bool"),
    Action("Is checked", "get", "expected", "bool"),
    Action("Is selected", "get", "expected", "bool"),
]

APP_ACTIONS: list[Action] = [
    Action("Launch application", "app", "input", hint="Program to start (full path to an .exe, or a command line). An .exe that is "
                                                       "already open is reused; otherwise the step waits for its window."),
    Action("Press keys", "app", "input", hint="Keys to the focused window, e.g. Ctrl+S, Alt+F4, Enter, Ctrl+Shift+N."),
    Action("Wait (seconds)", "app", "input", hint="Pause for a fixed time. Prefer 'Wait for' on an object."),
    Action("Log message", "app", "input",
           hint="Writes a message to the log (and the report), e.g. 'Project is ${project}'. Useful for debugging."),
    Action("Take screenshot", "app", None, hint="Saves the screen to the run's artifacts folder."),
    Action("Run command", "app", "command", "text",
           hint="A Windows command line, run with cmd.exe (e.g. dir C:\\temp, copy a b, qacli ...). Waits up to "
                "'Wait up to' seconds and fails if the exit code is not 0. Its output can be checked and stored."),
    Action("Run PowerShell", "app", "command", "text",
           hint="A PowerShell command or script line. Waits up to 'Wait up to' seconds and fails if it "
                "reports an error (exit code not 0). Its output can be checked and stored."),
    Action("Get exit code of command", "app", "command", "number",
           hint="Runs a cmd.exe command line and checks its exit code instead of its output (any exit code "
                "is accepted unless you add a comparison, e.g. = 0)."),
]
# ① can also be a variable, written ${name}: set it, check it, or log it.
VARIABLE_ACTIONS: list[Action] = [
    Action("Set value", "var", "input",
           hint="New value for the variable. Can use other variables, e.g. ${project}_copy."),
    Action("Check value", "var", "expected", "text", hint="Compare the variable's current value as text."),
    Action("Check number", "var", "expected", "number", hint="Compare the variable's current value as a number."),
    Action("Log value", "var", None, hint="Write the variable's current value to the log (debugging)."),
]
VAR_RE = re.compile(r"^\$\{([A-Za-z_]\w*)\}$")


def is_variable(obj: str) -> bool:
    """True for a ① that names a variable, e.g. "${status}"."""
    return bool(obj) and obj.startswith("${")


def var_name(obj: str) -> str:
    m = VAR_RE.match(obj or "")
    return m.group(1) if m else ""


def var_object(name: str) -> str:
    return "${" + name + "}"


def saves_result(action: str) -> bool:
    """Whether the action produces a value that 'Save result as variable' can keep."""
    a = get_action(action)
    if a is None:
        return False
    return a.kind == "get" or a.value_role == "command" or a.name.startswith(QAC_PREFIX) or a.name in (
        "Launch application", "Take screenshot", "Select")


COMMAND_SHELLS = {"Run command": "cmd", "Run PowerShell": "powershell", "Get exit code of command": "cmd"}

QAC_PREFIX = "QAC: "  # + skill name, e.g. "QAC: open_project" (high-level, verified QAC skills)


def qac_actions() -> list[Action]:
    """The verified QAC skills (launch, open project, ...) as Application actions."""
    try:
        from .. import skills
    except Exception:
        return []
    out = []
    for sk in skills.REGISTRY.values():
        if sk.name in ("click_object", "check_object_exists", "check_object_enabled"):
            continue
        args = ", ".join(sk.params)
        hint = sk.description + (f"  Value: {args}" + (" (name=value; ...)" if len(sk.params) > 1 else "")
                                  if sk.params else "  (no value)")
        out.append(Action(QAC_PREFIX + sk.name, "app", "input" if sk.params else None, hint=hint))
    return out


def function_actions() -> list[Action]:
    """One "Call: <name>" action per function in the library."""
    try:
        from . import functions
        lib = functions.library()
    except Exception:
        return []
    out = []
    for name, fn in lib.items():
        params = "; ".join(f"{k}={v}" for k, v in fn.variables.items())
        hint = (fn.description.rstrip(".") + ". " if fn.description else "") + f"{len(fn.steps)} steps. " + (
            f"Parameters (name=value; ...): {params}" if params else "No parameters.")
        out.append(Action(FUNC_PREFIX + name, "fn", "input" if fn.variables else None, hint=hint))
    return out


def actions_for(obj: str) -> list[Action]:
    if obj == FUNC:
        return function_actions()
    if obj == APP:
        return APP_ACTIONS + qac_actions()
    if is_variable(obj):
        return VARIABLE_ACTIONS
    return OBJECT_ACTIONS


def get_action(name: str) -> Action | None:
    for a in OBJECT_ACTIONS + APP_ACTIONS + VARIABLE_ACTIONS:
        if a.name == name:
            return a
    if name.startswith(QAC_PREFIX):
        return next((a for a in qac_actions() if a.name == name), None)
    if name.startswith(FUNC_PREFIX):
        return next((a for a in function_actions() if a.name == name), None)
    return None


# Sensible first action for a freshly spied control.
DEFAULT_ACTION = {
    "Edit": "Type text", "Document": "Type text", "ComboBox": "Select", "CheckBox": "Check",
    "Text": "Get text / value", "List": "Get items", "Tree": "Get items", "Tab": "Select",
    "TabItem": "Select", "ListItem": "Select", "TreeItem": "Select", "Window": "Wait for",
}

# ---------------------------------------------------------------------------
# Comparisons
# ---------------------------------------------------------------------------

OPS: dict[str, str] = {
    "": "(no check, just read)",
    "equals": "equals", "not_equals": "does not equal",
    "contains": "contains", "not_contains": "does not contain",
    "starts_with": "starts with", "ends_with": "ends with",
    "regex": "matches pattern", "empty": "is empty", "not_empty": "is not empty",
    "eq": "=", "ne": "≠", "gt": ">", "ge": "≥", "lt": "<", "le": "≤",
    "true": "is True", "false": "is False",
}
OPS_FOR: dict[str, list[str]] = {
    "text": ["equals", "not_equals", "contains", "not_contains", "starts_with", "ends_with",
             "regex", "empty", "not_empty", ""],
    "list": ["contains", "not_contains", "equals", "empty", "not_empty", ""],
    "number": ["eq", "ne", "gt", "ge", "lt", "le", ""],
    "bool": ["true", "false"],
}
NO_VALUE_OPS = {"", "empty", "not_empty", "true", "false"}
OP_BY_LABEL = {v: k for k, v in OPS.items()}


def default_op(result: str | None, role: str = "expected") -> str:
    if role == "command":
        return ""  # commands: no output check until the user picks one
    return {"bool": "true", "text": "equals", "number": "eq", "list": "contains"}.get(result or "", "")


def compare(op: str, actual, expected: str = "", ignore_case: bool = False) -> bool:
    """True if actual satisfies the comparison. Raises ValueError for bad numbers/patterns."""
    if op == "":
        return True
    if op in ("true", "false"):
        return bool(actual) is (op == "true")
    if op in ("eq", "ne", "gt", "ge", "lt", "le"):
        a, e = float(actual), float(expected)
        return {"eq": a == e, "ne": a != e, "gt": a > e, "ge": a >= e, "lt": a < e, "le": a <= e}[op]

    fold = (lambda s: s.casefold()) if ignore_case else (lambda s: s)
    if isinstance(actual, (list, tuple)):
        items = [fold(str(i)) for i in actual]
        e = fold(expected)
        hit = any(i == e or i.startswith(e) for i in items)
        return {"contains": hit, "not_contains": not hit, "equals": ", ".join(items) == e,
                "empty": not items, "not_empty": bool(items)}[op]

    a, e = fold("" if actual is None else str(actual)), fold(expected)
    if op == "regex":
        return re.search(expected, str(actual or ""), re.I if ignore_case else 0) is not None
    return {"equals": a == e, "not_equals": a != e, "contains": e in a, "not_contains": e not in a,
            "starts_with": a.startswith(e), "ends_with": a.endswith(e),
            "empty": a.strip() == "", "not_empty": a.strip() != ""}[op]


# ---------------------------------------------------------------------------
# Keys: "Ctrl+Shift+S Enter" -> pywinauto syntax
# ---------------------------------------------------------------------------

_MODS = {"ctrl": "^", "control": "^", "shift": "+", "alt": "%"}
_NAMED = {"enter": "ENTER", "return": "ENTER", "tab": "TAB", "esc": "ESC", "escape": "ESC", "space": "SPACE",
          "backspace": "BACKSPACE", "delete": "DELETE", "del": "DELETE", "insert": "INSERT", "home": "HOME",
          "end": "END", "pageup": "PGUP", "pgup": "PGUP", "pagedown": "PGDN", "pgdn": "PGDN", "up": "UP",
          "down": "DOWN", "left": "LEFT", "right": "RIGHT", "win": "VK_LWIN", "windows": "VK_LWIN",
          **{f"f{i}": f"F{i}" for i in range(1, 13)}}
_SPECIAL = set("+^%~(){}[]")


def escape_text(text: str) -> str:
    """Literal text for pywinauto type_keys, keeping {KEY} tokens such as {ENTER} as keys."""
    out, i = [], 0
    for m in re.finditer(r"\{[A-Za-z_]+\d*(?: \d+)?\}", text):
        out.append("".join("{%s}" % c if c in _SPECIAL else c for c in text[i:m.start()]))
        out.append(m.group(0))
        i = m.end()
    out.append("".join("{%s}" % c if c in _SPECIAL else c for c in text[i:]))
    return "".join(out)


def keys_to_pywinauto(spec: str) -> str:
    """'Ctrl+S', 'Alt+F4 Enter', 'Ctrl+Shift+N' -> '^s', '%{F4}{ENTER}', '^+n'. Raw pywinauto passes through."""
    out = []
    for chord in spec.split():
        parts = chord.split("+") if len(chord) > 1 else [chord]
        mods, key = parts[:-1], parts[-1]
        if any(m.lower() not in _MODS for m in mods) or (not key and chord != "+"):
            return spec  # not our syntax: assume raw pywinauto keys
        prefix = "".join(_MODS[m.lower()] for m in mods)
        if key.lower() in _NAMED:
            k = "{%s}" % _NAMED[key.lower()]
        elif len(key) == 1:
            k = "{%s}" % key if key in _SPECIAL else key.lower() if mods else key
        else:
            return spec
        out.append(prefix + k)
    return "".join(out)


# ---------------------------------------------------------------------------
# Steps and workflows
# ---------------------------------------------------------------------------


@dataclass
class Step:
    object: str = ""
    action: str = ""
    op: str = ""
    value: str = ""
    ignore_case: bool = False
    store_as: str = ""
    timeout: float = 10.0
    on_fail: str = "stop"      # "stop" | "continue"
    enabled: bool = True
    note: str = ""
    expected: str = ""         # command actions: what the output / exit code is compared with

    def _check_text(self, result: str | None, expected: str) -> str:
        label = OPS.get(self.op, self.op)
        if self.op in NO_VALUE_OPS:
            return label if self.op else ""
        if result == "number":
            return f"{label} {expected}"
        return f'{label} "{expected}"' + (" (ignore case)" if self.ignore_case else "")

    def comparison_text(self) -> str:
        a = get_action(self.action)
        if a is None:
            return self.value
        if a.value_role == "input":
            return self.value
        if a.value_role == "expected":
            return self._check_text(a.result, self.value)
        if a.value_role == "command":
            check = self._check_text(a.result, self.expected)
            what = "exit code" if a.result == "number" else "output"
            return self.value + (f"  → {what} {check}" if check else "")
        return ""

    def sentence(self) -> str:
        if self.object == FUNC:
            return f"Call {self.action[len(FUNC_PREFIX):]}" + (f" ({self.value})" if self.value else "")
        obj = "" if self.object == APP else f" {self.object}"
        cmp_ = self.comparison_text()
        a = get_action(self.action)
        if a and a.kind == "var":
            s = {"Set value": f'Set {self.object} to "{self.value}"',
                 "Log value": f"Log {self.object}"}.get(self.action, f"Check {self.object} {cmp_}".rstrip())
            return s
        if a and a.kind == "get":
            s = f"Check {self.action.lower()} of{obj}" + (f" {cmp_}" if cmp_ else "")
        else:
            s = f"{self.action}{obj}" + (f": {cmp_}" if cmp_ else "")
        return s + (f"  → save as ${{{self.store_as}}}" if self.store_as else "")

    def problems(self, known_objects: set[str] | None = None) -> list[str]:
        errs = []
        if self.object == FUNC and self.action.startswith(FUNC_PREFIX):
            from . import functions
            return functions.call_problems(self)
        if not self.object:
            errs.append("no object (spy one, or choose (Application), (Function) or a variable)")
        elif is_variable(self.object) and not var_name(self.object):
            errs.append(f"{self.object} is not a valid variable name (letters, digits, _)")
        a = get_action(self.action)
        if a is None:
            errs.append(f"unknown action {self.action!r}" if self.action else "no action")
        elif self.object and a not in actions_for(self.object):
            errs.append(f"action {self.action!r} does not apply to {self.object}")
        elif a.value_role in ("expected", "command"):
            expected = self.expected if a.value_role == "command" else self.value
            if a.value_role == "command" and not self.value.strip():
                errs.append("no command to run")
            if self.op not in OPS_FOR.get(a.result or "", []):
                errs.append(f"comparison {self.op!r} does not fit {a.result} results")
            if self.op in ("eq", "ne", "gt", "ge", "lt", "le") and "${" not in expected:
                try:
                    float(expected)
                except ValueError:
                    errs.append(f"expected value {expected!r} is not a number")
            if self.op == "regex":
                try:
                    re.compile(expected)
                except re.error as e:
                    errs.append(f"bad pattern: {e}")
        if self.store_as and a is not None and not saves_result(self.action):
            errs.append(f"'{self.action}' has no result to save in ${{{self.store_as}}}")
        if (known_objects is not None and self.object and self.object not in (APP, FUNC)
                and not is_variable(self.object) and self.object not in known_objects):
            errs.append(f"object {self.object!r} is not in the workflow or Object Map")
        if self.store_as and not re.fullmatch(r"[A-Za-z_]\w*", self.store_as):
            errs.append(f"variable name {self.store_as!r} must be letters, digits, _")
        return errs


@dataclass
class Workflow:
    name: str = "New workflow"
    variables: dict[str, str] = field(default_factory=dict)
    objects: dict[str, dict] = field(default_factory=dict)   # symbolic name -> real name (embedded copy)
    steps: list[Step] = field(default_factory=list)
    path: Path | None = None
    description: str = ""
    kind: str = "workflow"     # "workflow" | "function" (then variables are its parameters, with defaults)

    def to_json(self) -> str:
        used = {s.object for s in self.steps}
        data = {"format": f"qac-nl-{self.kind}/1", "name": self.name,
                **({"description": self.description} if self.description else {}),
                ("parameters" if self.kind == "function" else "variables"): self.variables,
                "objects": {k: v for k, v in sorted(self.objects.items()) if k in used},
                "steps": [asdict(s) for s in self.steps]}
        return json.dumps(data, indent=2, ensure_ascii=False)

    def save(self, path: str | Path | None = None) -> Path:
        self.path = Path(path) if path else self.path
        if self.path is None:
            raise ValueError("no file name")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(self.to_json(), encoding="utf-8")
        return self.path

    @classmethod
    def load(cls, path: str | Path) -> "Workflow":
        path = Path(path)
        data = json.loads(path.read_text(encoding="utf-8"))
        known = set(Step.__dataclass_fields__)
        steps = [_migrate(Step(**{k: v for k, v in s.items() if k in known})) for s in data.get("steps", [])]
        kind = "function" if str(data.get("format", "")).startswith("qac-nl-function") else "workflow"
        return cls(data.get("name", path.stem), dict(data.get("parameters" if kind == "function" else "variables", {})),
                   dict(data.get("objects", {})), steps, path, data.get("description", ""), kind)

    def variable_names(self) -> list[str]:
        """Starting variables, then every variable a step sets or saves, in order of appearance."""
        names = list(self.variables)
        for s in self.steps:
            for n in (var_name(s.object), s.store_as):
                if n and n not in names:
                    names.append(n)
        return names

    def problems(self, known_objects: set[str] | None = None) -> list[str]:
        known = (known_objects or set()) | set(self.objects)
        return [f"step {i}: {p}" for i, s in enumerate(self.steps, 1) if s.enabled for p in s.problems(known)]


def _migrate(step: Step) -> Step:
    """Older files: (Application) "Set variable" with the name in store_as -> ${name} "Set value"."""
    if step.object == APP and step.action == "Set variable":
        step.object, step.action, step.store_as = var_object(step.store_as or "name"), "Set value", ""
    return step
