"""pywinauto (UI Automation) driver for qagui.

Ported from qac-gui-tutor/src/gui_driver.py, where each technique was
validated by hand against qagui 2025.3. The quirks below are real; do not
"simplify" them away:

  - Locate the main window by exact handle, never app.top_window(): qagui
    and its dialogs produce several fuzzy-title matches and top_window()
    returns whichever is topmost at that instant.
  - The "Select ... project" file dialog is a separate top-level window
    (app.window); Project Properties is a descendant of the main window
    (main_win.child_window). The wrong scope fails as a silent timeout.
  - Typing a directory into the file dialog needs Enter, then a freshly
    looked-up Select button, with retries; verify the dialog closed.
  - Qt's Project Properties tab strip ignores a synthetic click on the
    target tab. Click the current tab to focus the strip, then send
    Right/Left arrow keys.

Selectors target QAC 2026.4. Anything not yet re-validated on 2026.4 is
marked "UNVERIFIED-2026.4" below; confirm with `qac-nl inspect`.
"""
from __future__ import annotations

import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

AID = "PRQA::UI::GUI::System::Application"
ANALYSIS_VIEW = f"{AID}.PropertiesDialog.tabWidget.qt_tabwidget_stackedwidget.QWidget.AnalysisView"
MAIN_TITLE_RE = r"^(?!Select ).*Perforce QAC Source Code Analysis.*"
OPEN_DIALOG_TITLE = "Select Perforce QAC project file or directory"

# "Source Language Toolchain" drop-down on the Analysis tab, QAC 2026.4.
# (2025.3 had "Common C and C++ Components" instead of "Whole Project Components".)
TOOLCHAIN_VIEWS = ["C", "C++", "Rust", "Whole Project Components"]

PROPERTIES_TABS = [
    "Project", "Sync Settings", "Baseline", "Analysis",
    "Rule Configuration", "Compiler Selection", "Version Control",
]


class DriverError(RuntimeError):
    pass


def wait_until(predicate: Callable[[], Any], timeout: float, interval: float = 0.25, what: str = "condition"):
    """Poll predicate until it returns a truthy value; return that value."""
    deadline = time.monotonic() + timeout
    last_exc: Exception | None = None
    while time.monotonic() < deadline:
        try:
            result = predicate()
            if result:
                return result
        except Exception as e:  # pywinauto raises many element-not-found types
            last_exc = e
        time.sleep(interval)
    raise DriverError(f"Timed out after {timeout}s waiting for {what}" + (f": {last_exc}" if last_exc else ""))


@dataclass
class Session:
    """Live connection to one qagui instance, plus state skills share."""

    qagui_path: str
    startup_timeout: int = 60
    app: Any = None
    main_win: Any = None
    props: Any = None  # open Project Properties dialog, if any
    proc: subprocess.Popen | None = None
    extra: dict = field(default_factory=dict)

    # ---- connection -------------------------------------------------------

    def connect(self, launch_if_missing: bool = True) -> None:
        from pywinauto import Application
        from pywinauto.findwindows import find_elements

        def _find():
            els = find_elements(title_re=MAIN_TITLE_RE, backend="uia", top_level_only=True)
            return els[0].handle if els else None

        handle = None
        try:
            handle = wait_until(_find, timeout=2, what="running qagui")
        except DriverError:
            if not launch_if_missing:
                raise DriverError("qagui is not running")
            if not Path(self.qagui_path).exists():
                raise DriverError(f"qagui not found at {self.qagui_path}")
            self.proc = subprocess.Popen([self.qagui_path])
            handle = wait_until(_find, timeout=self.startup_timeout, interval=1, what="qagui main window")

        self.app = Application(backend="uia").connect(handle=handle)
        self.main_win = self.app.window(handle=handle)
        self.main_win.wait("ready", timeout=self.startup_timeout)

    def require(self):
        if self.main_win is None:
            raise DriverError("Not connected to qagui; the plan must start with launch_qagui")
        return self.main_win

    def require_props(self):
        if self.props is None or not self.props.exists():
            raise DriverError("Project Properties is not open; add open_project_properties first")
        return self.props

    def close(self, kill: bool = False) -> None:
        if kill and self.proc and self.proc.poll() is None:
            self.proc.kill()

    # ---- evidence ---------------------------------------------------------

    def screenshot(self, path: Path) -> Path | None:
        try:
            target = self.props if (self.props is not None and self.props.exists()) else self.main_win
            if target is None:
                return None
            path.parent.mkdir(parents=True, exist_ok=True)
            target.capture_as_image().save(path)
            return path
        except Exception:
            return None

    def dump_tree(self, max_depth: int = 6, target: str = "main") -> str:
        """Compact text dump of the UIA tree: the tool for authoring new skills."""
        root = self.require_props() if target == "props" else self.require()
        lines: list[str] = []

        def walk(el, depth):
            if depth > max_depth:
                return
            info = el.element_info
            name = (info.name or "").strip().replace("\n", " ")[:60]
            aid = info.automation_id or ""
            short_aid = aid.rsplit(".", 1)[-1] if aid else ""
            enabled = "" if info.enabled else " [disabled]"
            lines.append(f"{'  ' * depth}{info.control_type} name={name!r} id={short_aid!r}{enabled}")
            for child in el.children():
                walk(child, depth + 1)

        walk(root.wrapper_object(), 0)
        return "\n".join(lines)


# ---- primitives ------------------------------------------------------------

def open_project(s: Session, project_path: str) -> None:
    main = s.require()
    project_dir = Path(project_path).resolve()
    if not project_dir.exists():
        raise DriverError(f"Project path does not exist: {project_dir}")
    # QAC 2026.4: the dialog's filter is "prqaproject.xml" and Enter on a
    # directory only navigates into it (Select stays disabled). Typing the
    # prqaproject.xml path enables Select and Enter accepts the dialog.
    # (2025.3 accepted the directory itself.)
    if project_dir.is_dir() and (project_dir / "prqaproject.xml").exists():
        target = str(project_dir / "prqaproject.xml")
    else:
        target = str(project_dir)
        project_dir = project_dir.parent if project_dir.is_file() else project_dir

    main.child_window(title="Open Project...", control_type="Button").click_input()
    dlg = s.app.window(title=OPEN_DIALOG_TITLE, control_type="Window")
    dlg.wait("exists visible", timeout=15)

    edit = dlg.child_window(auto_id=f"{AID}.QFileDialog.fileNameEdit", control_type="Edit")
    edit.wait("ready", timeout=10)
    edit.set_edit_text(target)
    time.sleep(0.5)
    edit.type_keys("{ENTER}")

    for _ in range(4):
        try:
            wait_until(lambda: not dlg.exists(), timeout=3, what="open-project dialog to close")
            break
        except DriverError:
            pass
        try:
            dlg.child_window(title="Select", control_type="Button").click_input()
        except Exception:
            pass
    if dlg.exists():
        raise DriverError(f"Open-project dialog did not close after 4 attempts (path: {target})")

    # Loaded = title names the project and Project Properties becomes enabled.
    name = project_dir.name.lower()
    props_btn = main.child_window(title="Open Project Properties", control_type="Button")
    wait_until(lambda: name in main.window_text().lower() and props_btn.is_enabled(), timeout=60,
               what=f"project {project_dir.name!r} to finish loading")


def open_project_properties(s: Session):
    main = s.require()
    main.child_window(title="Open Project Properties", control_type="Button").click_input()
    props = main.child_window(title="Project Properties", control_type="Window")
    props.wait("exists visible", timeout=15)
    s.props = props
    return props


def current_properties_tab(s: Session) -> str | None:
    props = s.require_props()
    for title in PROPERTIES_TABS:
        try:
            tab = props.child_window(title=title, control_type="TabItem").wrapper_object()
            if tab.is_selected():
                return title
        except Exception:
            continue
    return None


def switch_properties_tab(s: Session, tab: str) -> None:
    if tab not in PROPERTIES_TABS:
        raise DriverError(f"Unknown tab {tab!r}; known tabs: {PROPERTIES_TABS}")
    props = s.require_props()
    current = current_properties_tab(s) or "Project"
    cur_item = props.child_window(title=current, control_type="TabItem")
    cur_item.click_input()
    time.sleep(0.3)
    delta = PROPERTIES_TABS.index(tab) - PROPERTIES_TABS.index(current)
    if delta:
        cur_item.type_keys(("{RIGHT}" if delta > 0 else "{LEFT}") * abs(delta))
    wait_until(lambda: current_properties_tab(s) == tab, timeout=5, what=f"tab {tab!r} to be selected")


def select_toolchain_view(s: Session, view: str) -> None:
    props = s.require_props()
    combo = props.child_window(auto_id=f"{ANALYSIS_VIEW}.sourceLanguageToolchainComboBox", control_type="ComboBox")
    combo.expand()
    time.sleep(0.5)
    combo.child_window(title=view, control_type="ListItem").click_input()
    time.sleep(1)


def _list_items(s: Session, auto_id_suffix: str) -> list[str]:
    props = s.require_props()
    lst = props.child_window(auto_id=f"{ANALYSIS_VIEW}.{auto_id_suffix}", control_type="List")
    return [i.window_text() for i in lst.children(control_type="ListItem")]


def available_components(s: Session) -> list[str]:
    return _list_items(s, "availableComponentsListWidget")


def active_components(s: Session) -> list[str]:
    return _list_items(s, "toolchainsValidator.selectedComponentsListWidget")


def resolve_component(names: list[str], wanted: str) -> str | None:
    """Match 'dataflow' to 'dataflow 2.2.0': exact, then prefix, then substring (case-insensitive)."""
    w = wanted.strip().lower()
    for pick in (lambda n: n.lower() == w, lambda n: n.lower().startswith(w), lambda n: w in n.lower()):
        hits = [n for n in names if pick(n)]
        if hits:
            return hits[0]
    return None


def add_component(s: Session, component: str) -> str:
    props = s.require_props()
    avail = available_components(s)
    name = resolve_component(avail, component)
    if name is None:
        raise DriverError(f"Component {component!r} not in Available Components: {avail}")
    lst = props.child_window(auto_id=f"{ANALYSIS_VIEW}.availableComponentsListWidget", control_type="List")
    lst.child_window(title=name, control_type="ListItem").click_input()
    time.sleep(0.3)
    props.child_window(auto_id=f"{ANALYSIS_VIEW}.addComponentToToolchainButton", control_type="Button").click_input()
    wait_until(lambda: name in active_components(s), timeout=5, what=f"{name!r} to appear in Active Components")
    return name


def remove_component(s: Session, component: str) -> str:
    # UNVERIFIED-2026.4: auto_id of the '<' button is inferred from the '>' button's naming.
    props = s.require_props()
    active = active_components(s)
    name = resolve_component(active, component)
    if name is None:
        raise DriverError(f"Component {component!r} not in Active Components: {active}")
    lst = props.child_window(
        auto_id=f"{ANALYSIS_VIEW}.toolchainsValidator.selectedComponentsListWidget", control_type="List")
    lst.child_window(title=name, control_type="ListItem").click_input()
    time.sleep(0.3)
    props.child_window(auto_id=f"{ANALYSIS_VIEW}.removeComponentFromToolchainButton", control_type="Button").click_input()
    wait_until(lambda: name not in active_components(s), timeout=5, what=f"{name!r} to leave Active Components")
    return name


def save_properties(s: Session) -> None:
    props = s.require_props()
    props.child_window(title="Save", control_type="Button").click_input()
    try:
        wait_until(lambda: not props.exists(), timeout=10, what="Project Properties to close after Save")
    except DriverError:
        pass  # some builds keep the dialog open after Save; that's fine
    if not props.exists():
        s.props = None


def cancel_properties(s: Session) -> None:
    # QAC 2026.4's Project Properties has "Save" and "Close" (no Cancel).
    # UNVERIFIED-2026.4: behaviour when there are unsaved changes (may prompt).
    props = s.require_props()
    props.child_window(title="Close", control_type="Button").click_input()
    wait_until(lambda: not props.exists(), timeout=10, what="Project Properties to close")
    s.props = None


def find_control(s: Session, name: str, control_type: str | None = None, scope: str = "main"):
    root = s.require_props() if scope == "props" else s.require()
    kwargs = {"title": name}
    if control_type:
        kwargs["control_type"] = control_type
    return root.child_window(**kwargs)
