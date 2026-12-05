"""The skill registry: the only actions the planner may choose from.

A skill is a verified, parameterised GUI operation (kind="action") or an
assertion about GUI state (kind="check"). Keeping the LLM's choices to this
closed set is what makes an 8B local model reliable here: it maps sentences
to skill calls instead of improvising clicks.

To add a skill: write a driver primitive, register a wrapper below with a
clear description (the planner only sees the description), then add a
unit test for planner validation.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from . import driver as d


class CheckFailed(AssertionError):
    pass


@dataclass
class Param:
    type: str  # "string" | "integer" | "boolean"
    description: str
    enum: list[str] | None = None
    required: bool = True


@dataclass
class Skill:
    name: str
    kind: str  # "action" | "check"
    description: str
    params: dict[str, Param]
    fn: Callable[..., Any]
    verified: bool = True  # False = selectors not yet validated against QAC 2026.4


REGISTRY: dict[str, Skill] = {}


def skill(name: str, kind: str, description: str, params: dict[str, Param] | None = None, verified: bool = True):
    def deco(fn):
        REGISTRY[name] = Skill(name, kind, description, params or {}, fn, verified)
        return fn
    return deco


_PY_TYPES = {"string": str, "integer": int, "boolean": bool}


def validate_call(name: str, args: dict) -> list[str]:
    """Return a list of problems with a planned call (empty = valid)."""
    if name not in REGISTRY:
        return [f"unknown skill {name!r}; choose one of {sorted(REGISTRY)}"]
    sk, errs = REGISTRY[name], []
    if not isinstance(args, dict):
        return [f"{name}: args must be an object"]
    for pname, p in sk.params.items():
        if pname not in args:
            if p.required:
                errs.append(f"{name}: missing required arg {pname!r}")
            continue
        v = args[pname]
        if not isinstance(v, _PY_TYPES[p.type]) or (p.type == "integer" and isinstance(v, bool)):
            errs.append(f"{name}: arg {pname!r} must be {p.type}, got {type(v).__name__}")
        elif p.enum and v not in p.enum:
            errs.append(f"{name}: arg {pname!r}={v!r} not in {p.enum}")
    for extra in set(args) - set(sk.params):
        errs.append(f"{name}: unexpected arg {extra!r}")
    return errs


def catalog_text() -> str:
    """Skill catalog as shown to the planner."""
    out = []
    for sk in REGISTRY.values():
        ps = ", ".join(
            f"{n}: {p.type}" + (f" one of {p.enum}" if p.enum else "") + ("" if p.required else " (optional)")
            + f" -- {p.description}"
            for n, p in sk.params.items()
        ) or "no args"
        out.append(f"- {sk.name} [{sk.kind}] {sk.description} Args: {ps}")
    return "\n".join(out)


# ============================================================================
# Actions
# ============================================================================

@skill("launch_qagui", "action",
       "Start the QAC GUI (or attach to one already running). Every test must begin with this.")
def _launch(s: d.Session):
    s.connect(launch_if_missing=True)
    return s.main_win.window_text()


@skill("open_project", "action",
       "Open a QAC project directory in the GUI.",
       {"path": Param("string", "Project directory path, exactly as written in the test (may be a ${var}).")})
def _open_project(s: d.Session, path: str):
    d.open_project(s, path)


@skill("open_project_properties", "action",
       "Open the Project Properties dialog of the currently open project.")
def _open_props(s: d.Session):
    d.open_project_properties(s)


@skill("switch_properties_tab", "action",
       "Switch to a tab in the open Project Properties dialog.",
       {"tab": Param("string", "Tab name.", enum=d.PROPERTIES_TABS)})
def _switch_tab(s: d.Session, tab: str):
    d.switch_properties_tab(s, tab)


@skill("select_toolchain_view", "action",
       "On the Analysis tab, choose which toolchain's components to show (the 'Source Language Toolchain' "
       "drop-down). C: qac, namecheck. C++: qacpp, namecheck. Rust: qarust. "
       "Whole Project Components: dataflow, mta, rcma.",
       {"view": Param("string", "Drop-down entry.", enum=d.TOOLCHAIN_VIEWS)})
def _select_view(s: d.Session, view: str):
    d.select_toolchain_view(s, view)


@skill("add_component", "action",
       "On the Analysis tab, move a component from Available Components into the active toolchain.",
       {"component": Param("string", "Component name or prefix, e.g. 'dataflow' or 'qac'.")})
def _add_component(s: d.Session, component: str):
    return f"added {d.add_component(s, component)}"


@skill("remove_component", "action",
       "On the Analysis tab, remove a component from the active toolchain.",
       {"component": Param("string", "Component name or prefix.")}, verified=False)
def _remove_component(s: d.Session, component: str):
    return f"removed {d.remove_component(s, component)}"


@skill("save_properties", "action", "Click Save in the Project Properties dialog to persist changes.")
def _save(s: d.Session):
    d.save_properties(s)


@skill("cancel_properties", "action", "Close Project Properties without saving.", verified=False)
def _cancel(s: d.Session):
    d.cancel_properties(s)


@skill("click_button", "action",
       "Generic fallback: click a button by its visible label. Use only when no specific skill fits.",
       {"label": Param("string", "Exact visible button text."),
        "scope": Param("string", "Where to look.", enum=["main", "props"], required=False)},
       verified=False)
def _click_button(s: d.Session, label: str, scope: str = "main"):
    d.find_control(s, label, "Button", scope).click_input()


# ============================================================================
# Checks
# ============================================================================

def _expect(cond: bool, msg: str):
    if not cond:
        raise CheckFailed(msg)


@skill("check_component_active", "check",
       "Verify a component IS in the active toolchain (Analysis tab must be showing).",
       {"component": Param("string", "Component name or prefix.")})
def _chk_active(s: d.Session, component: str):
    active = d.active_components(s)
    hit = d.resolve_component(active, component)
    _expect(hit is not None, f"{component!r} not in active toolchain {active}")
    return f"found {hit}"


@skill("check_component_not_active", "check",
       "Verify a component is NOT in the active toolchain (Analysis tab must be showing).",
       {"component": Param("string", "Component name or prefix.")})
def _chk_not_active(s: d.Session, component: str):
    active = d.active_components(s)
    hit = d.resolve_component(active, component)
    _expect(hit is None, f"{component!r} unexpectedly active as {hit!r}")


@skill("check_component_available", "check",
       "Verify a component is listed in Available Components (Analysis tab must be showing).",
       {"component": Param("string", "Component name or prefix.")})
def _chk_available(s: d.Session, component: str):
    avail = d.available_components(s)
    hit = d.resolve_component(avail, component)
    _expect(hit is not None, f"{component!r} not in available components {avail}")
    return f"found {hit}"


@skill("check_window_title_contains", "check",
       "Verify the QAC main window title contains some text (e.g. the open project's name).",
       {"text": Param("string", "Text expected in the title.")})
def _chk_title(s: d.Session, text: str):
    title = s.require().window_text()
    _expect(text.lower() in title.lower(), f"title {title!r} does not contain {text!r}")


@skill("check_control_exists", "check",
       "Verify a control with a given visible name exists and is visible.",
       {"name": Param("string", "Visible name/label of the control."),
        "control_type": Param("string", "UIA control type, e.g. Button, TabItem, Window, ListItem.", required=False),
        "scope": Param("string", "Where to look.", enum=["main", "props"], required=False)})
def _chk_exists(s: d.Session, name: str, control_type: str | None = None, scope: str = "main"):
    ctl = d.find_control(s, name, control_type, scope)
    _expect(ctl.exists(timeout=5) and ctl.is_visible(), f"control {name!r} ({control_type or 'any'}) not visible")


# ============================================================================
# Object Map skills: controls captured with the Object Spy (qac-nl spy).
# The planner sees the current symbolic names as the allowed values, so a
# control added to objects.json is usable in English tests immediately.
# ============================================================================

def _object_names() -> list[str]:
    try:
        from .spy.objectmap import ObjectMap
        return ObjectMap().names()
    except Exception:
        return []


_OBJ_NAMES = _object_names()
_OBJ_PARAM = Param("string", "Object Map name of the control.", enum=_OBJ_NAMES or None)


def _resolve_object(name: str, timeout: float = 10):
    from .spy import core
    from .spy.objectmap import ObjectMap
    om = ObjectMap()
    return d.wait_until(lambda: core.wrapper(om.resolve(name)), timeout=timeout,
                        what=f"object {name!r} to be on screen")


if _OBJ_NAMES:
    @skill("click_object", "action",
           "Click a control captured in the Object Map, by its symbolic name. Use for controls no specific skill covers.",
           {"name": _OBJ_PARAM})
    def _click_object(s: d.Session, name: str):
        _resolve_object(name).click_input()

    @skill("check_object_exists", "check",
           "Verify a control from the Object Map is shown on screen.",
           {"name": _OBJ_PARAM})
    def _chk_object(s: d.Session, name: str):
        try:
            w = _resolve_object(name, timeout=5)
        except d.DriverError as e:
            raise CheckFailed(str(e)) from e
        _expect(w.is_visible(), f"{name} exists but is not visible")

    @skill("check_object_enabled", "check",
           "Verify a control from the Object Map is shown and enabled (clickable).",
           {"name": _OBJ_PARAM})
    def _chk_object_enabled(s: d.Session, name: str):
        try:
            w = _resolve_object(name, timeout=5)
        except d.DriverError as e:
            raise CheckFailed(str(e)) from e
        _expect(w.is_enabled(), f"{name} is disabled")


@skill("check_properties_tab", "check",
       "Verify which Project Properties tab is currently selected.",
       {"tab": Param("string", "Expected tab.", enum=d.PROPERTIES_TABS)})
def _chk_tab(s: d.Session, tab: str):
    cur = d.current_properties_tab(s)
    _expect(cur == tab, f"selected tab is {cur!r}, expected {tab!r}")
