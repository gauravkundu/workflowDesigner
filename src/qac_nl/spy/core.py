"""Identify UI Automation elements on the desktop and build Squish-like "real names".

A real name is a dict of properties that identifies one control:

    {"window": {"class_name": "PRQA::UI::GUI::Workplace::MainWindow", "control_type": "Window"},
     "auto_id": "PRQA::UI::...addComponentToToolchainButton", "control_type": "Button"}

"window" picks the top-level window; the remaining keys pick the control
among that window's visible descendants. Candidates are tried from most to
least stable and checked live for uniqueness:

    1. auto_id + control_type     (Qt objectName paths are usually stable)
    2. title + control_type       (visible label)
    3. auto_id/title + found_index (last resort: position among equal matches)
"""
from __future__ import annotations

import ctypes
import json
import re
from ctypes import wintypes
from typing import Any


def enable_dpi_awareness() -> None:
    """Use physical pixels everywhere, so cursor, UIA and Tk coordinates agree."""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # per-monitor aware
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


# ---- low-level helpers --------------------------------------------------------

def cursor_pos() -> tuple[int, int]:
    pt = wintypes.POINT()
    ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
    return pt.x, pt.y


def key_down(vk: int) -> bool:
    return bool(ctypes.windll.user32.GetAsyncKeyState(vk) & 0x8000)


VK_CONTROL, VK_ESCAPE = 0x11, 0x1B


def process_name(pid: int) -> str:
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    h = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(len(buf))
        if ctypes.windll.kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return buf.value.rsplit("\\", 1)[-1]
        return ""
    finally:
        ctypes.windll.kernel32.CloseHandle(h)


# ---- elements -------------------------------------------------------------------

def element_at(x: int, y: int):
    from pywinauto.uia_element_info import UIAElementInfo
    return UIAElementInfo.from_point(x, y)


def same(a, b) -> bool:
    try:
        return a is not None and b is not None and a.runtime_id == b.runtime_id
    except Exception:
        return False


def is_desktop(info) -> bool:
    try:
        return info.parent is None
    except Exception:
        return True


def top_window(info):
    """The top-level window (direct child of the desktop) containing info."""
    cur = info
    while True:
        parent = cur.parent
        if parent is None or is_desktop(parent):
            return cur
        cur = parent


def ancestors(info) -> list:
    """[top window, ..., info]"""
    chain = [info]
    cur = info
    while True:
        parent = cur.parent
        if parent is None or is_desktop(parent):
            break
        chain.append(parent)
        cur = parent
    return list(reversed(chain))


PATTERNS = ["Invoke", "Toggle", "Value", "ExpandCollapse", "Selection", "SelectionItem",
            "RangeValue", "Scroll", "Text", "Window", "Grid", "Table", "LegacyIAccessible"]


def supported_patterns(info) -> list[str]:
    from pywinauto.uia_defines import NoPatternInterfaceError, get_elem_interface
    out = []
    for p in PATTERNS:
        try:
            get_elem_interface(info.element, p)
            out.append(p)
        except (NoPatternInterfaceError, Exception):
            pass
    return out


def properties(info) -> dict[str, Any]:
    """Everything useful about one element, as display strings/values."""
    def safe(fn, default=""):
        try:
            v = fn()
            return default if v is None else v
        except Exception:
            return default

    r = safe(lambda: info.rectangle, None)
    props: dict[str, Any] = {
        "name": safe(lambda: info.name),
        "control_type": safe(lambda: info.control_type),
        "auto_id": safe(lambda: info.automation_id),
        "class_name": safe(lambda: info.class_name),
        "framework_id": safe(lambda: info.framework_id),
        "enabled": safe(lambda: info.enabled, None),
        "visible": safe(lambda: info.visible, None),
        "rectangle": f"({r.left}, {r.top}, {r.right}, {r.bottom})  {r.width()}x{r.height()}" if r else "",
        "handle": safe(lambda: info.handle, None),
        "process_id": safe(lambda: info.process_id, None),
    }
    props["process"] = process_name(props["process_id"]) if props["process_id"] else ""
    pats = supported_patterns(info)
    props["patterns"] = ", ".join(pats)

    # State that the patterns expose (what a test would check).
    from pywinauto.controls.uiawrapper import UIAWrapper
    w = safe(lambda: UIAWrapper(info), None)
    if w is not None:
        if "Toggle" in pats:
            props["toggle_state"] = safe(lambda: {0: "off", 1: "on", 2: "indeterminate"}.get(w.get_toggle_state()))
        if "Value" in pats:
            props["value"] = safe(lambda: w.iface_value.CurrentValue)
        if "SelectionItem" in pats:
            props["selected"] = safe(lambda: bool(w.iface_selection_item.CurrentIsSelected), None)
        if "ExpandCollapse" in pats:
            props["expand_state"] = safe(lambda: {0: "collapsed", 1: "expanded", 2: "partial", 3: "leaf"}.get(
                w.iface_expand_collapse.CurrentExpandCollapseState))
    return props


# ---- real names ------------------------------------------------------------------

def ensure_uia():
    """Create pywinauto's UI Automation client now, on the calling (main) thread.

    pywinauto keeps one client for the whole process, created on first use. If that first use
    is in a worker thread (a designer run), the client belongs to that thread's COM apartment;
    once the thread ends, every later lookup quietly finds no windows at all. Call this from
    the main thread at start-up so the client lives as long as the process.
    """
    from pywinauto.uia_defines import IUIA
    IUIA()


def _find(**crit) -> list:
    from pywinauto.findwindows import find_elements
    return find_elements(backend="uia", **crit)


# Window classes generated per process/build (they change between runs, so never key on them).
VOLATILE_CLASS = re.compile(r"^(WindowsForms10\.|HwndWrapper\[|Afx:|ATL:|WTL_)")


def window_criteria(top) -> dict:
    """Criteria picking the top-level window: a stable class_name, else automation id, else title."""
    crit: dict = {"control_type": top.control_type or "Window"}
    cls, title, aid = top.class_name or "", top.name or "", top.automation_id or ""
    options = []
    if cls and not VOLATILE_CLASS.search(cls):
        options.append({"class_name": cls})
    if aid:
        options.append({"auto_id": aid})
    for extra in options:
        if len(_find(top_level_only=True, **crit, **extra)) == 1:
            return {**crit, **extra}
    if options:
        crit.update(options[0])
    if title:
        crit["title"] = title
    return crit


def _matches(top, crit: dict) -> list:
    return _find(parent=top, top_level_only=False, **crit)


def real_name(info) -> dict:
    """Most stable unique real name for info (checked against the live GUI)."""
    top = top_window(info)
    win = window_criteria(top)
    if same(info, top):
        return {"window": win}
    ct = info.control_type
    aid, title = info.automation_id or "", info.name or ""
    candidates = []
    if aid:
        candidates.append({"auto_id": aid, "control_type": ct})
    if title:
        candidates.append({"title": title, "control_type": ct})
    if aid and title:
        candidates.append({"auto_id": aid, "title": title, "control_type": ct})
    for c in candidates:
        if len(_matches(top, c)) == 1:
            return {"window": win, **c}
    base = candidates[0] if candidates else {"control_type": ct}
    hits = _matches(top, base)
    idx = next((i for i, h in enumerate(hits) if same(h, info)), None)
    if idx is None:
        raise ResolveError("element is not visible (e.g. on a hidden tab); show it, then pick it again")
    return {"window": win, **base, "found_index": idx}


class ResolveError(LookupError):
    pass


def process_image(pid: int) -> str:
    """Executable file name of a process ('' if it cannot be read)."""
    k32 = ctypes.windll.kernel32
    h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        buf, size = ctypes.create_unicode_buffer(1024), ctypes.c_ulong(1024)
        ok = k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size))
        return buf.value.rsplit("\\", 1)[-1] if ok else ""
    finally:
        k32.CloseHandle(h)


def _top_windows_text() -> str:
    try:
        return ", ".join(f"{e.class_name or '?'} {e.name!r}"[:80] for e in _find(top_level_only=True)
                         if e.class_name not in ("Shell_TrayWnd", "Progman"))
    except Exception:
        return "?"


def find_window(win: dict, allow_ambiguous: bool = False):
    """Top-level window for real-name window criteria.

    Titles change (a project name, "- modified", a second instance), so when the window also has a
    stable class name or automation id the title is only a preference: an exact match wins, otherwise
    the window with the stable property is used. Several matching windows are an error (unless
    allow_ambiguous, which takes the frontmost), because the test could drive the wrong instance.
    """
    tops = _find(top_level_only=True, **win)
    stable = {k: v for k, v in win.items() if k != "title"}
    if not tops and "title" in win and len(stable) > 1:  # more than just control_type
        tops = _find(top_level_only=True, **stable)
    if len(tops) == 1 or (tops and allow_ambiguous):
        return tops[0]
    if len(tops) > 1:
        raise ResolveError(f"{len(tops)} windows match {win}: is the application open more than once? "
                           "Close the extra copies.")
    raise ResolveError(f"window not found: {win}. Windows on screen: {_top_windows_text()}")


def resolve(rn: dict, allow_ambiguous: bool = False):
    """Find the element a real name points at; raises ResolveError if missing or ambiguous."""
    win = dict(rn.get("window") or {})
    top = find_window(win, allow_ambiguous)
    crit = {k: v for k, v in rn.items() if k not in ("window", "found_index")}
    if not crit:
        return top
    hits = _matches(top, crit)
    if "found_index" in rn:
        i = rn["found_index"]
        if i >= len(hits):
            raise ResolveError(f"found_index {i} but only {len(hits)} match {crit}")
        return hits[i]
    if not hits:
        raise ResolveError(f"no visible element matches {crit} in window {win}")
    if len(hits) > 1 and not allow_ambiguous:
        raise ResolveError(f"{len(hits)} elements match {crit}; add properties or found_index")
    return hits[0]


def wrapper(info):
    from pywinauto.controls.uiawrapper import UIAWrapper
    return UIAWrapper(info)


def pywinauto_code(rn: dict) -> str:
    """Equivalent pywinauto lookup, for pasting into driver code."""
    def kw(d):
        return ", ".join(f"{k}={json.dumps(v)}" for k, v in d.items())
    code = f'Desktop(backend="uia").window({kw(rn.get("window", {}))})'
    rest = {k: v for k, v in rn.items() if k != "window"}
    if rest:
        code += f".child_window({kw(rest)})"
    return code


def describe(info) -> str:
    try:
        return f"{info.control_type} {info.name!r}"
    except Exception:
        return "<element>"
