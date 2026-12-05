"""Workflow Designer: build GUI tests without code, as  Object -> Action -> Comparison  rows.

  1. Object      click "Spy", hover over any control (red outline), press Ctrl to capture it.
  2. Action      pick what to do with it: Click, Type text, Select, Get text / value, Is enabled, ...
  3. Comparison  what the result must be: equals "Save", is True, contains "dataflow", > 3, ...

Run all / one step / from a step, watch each row turn green or red, and get a
JUnit report plus screenshots of failures. Workflows are JSON files (workflows/*.wf.json)
that also run headless:  qac-nl workflow run workflows\\x.wf.json
"""
from __future__ import annotations

import copy
import json
import queue
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

from ..spy import core
from ..spy.objectmap import PROJECT_ROOT, ObjectMap, suggest_name
from ..spy.picker import ClickRecorder, Overlay, Picker
from . import export
from .engine import Engine, WorkflowResult, write_reports
from . import functions
from .model import (APP, DEFAULT_ACTION, FUNC, FUNC_PREFIX, NO_VALUE_OPS, OP_BY_LABEL, OPS, OPS_FOR, VAR_RE, Step, Workflow,
                    actions_for, default_op, get_action, is_variable, saves_result, var_name, var_object)

NEW_VARIABLE = "＋ New variable…"

WORKFLOW_DIR = PROJECT_ROOT / "workflows"
FONT = ("Segoe UI", 10)
BIG = ("Segoe UI Semibold", 12)
STATUS_COLORS = {"running": "#fff3bf", "passed": "#d3f9d8", "failed": "#ffc9c9", "error": "#ffd8a8",
                 "skipped": "#e9ecef"}
STATUS_TEXT = {"running": "running…", "passed": "✔ passed", "failed": "✘ failed", "error": "⚠ error",
               "skipped": "– skipped"}
SPY_DELAY_S = 3  # timed spy: seconds to open a menu and point at an item
DOUBLE_CLICK_S = __import__("ctypes").windll.user32.GetDoubleClickTime() / 1000
ON_FAIL = {"stop": "Stop the run", "continue": "Continue with next step"}


class Designer:
    def __init__(self, path: str | Path | None = None, cfg=None):
        core.enable_dpi_awareness()
        core.ensure_uia()  # before any run thread touches UI Automation (see ensure_uia)
        self.cfg = cfg
        self.objmap = ObjectMap()
        self.wf = Workflow.load(path) if path else Workflow()
        self.dirty = False
        self.loading = False
        self.run_thread: threading.Thread | None = None
        self.stop_event = threading.Event()
        self.events: queue.Queue = queue.Queue()
        self.session = None
        self.last_click = (None, 0.0)  # (step, time) for double-click detection while recording
        self.back_path: Path | None = None  # workflow to return to after editing a function
        self.row_state: dict[int, tuple[str, str]] = {}  # step index -> (status, result text)
        self.live_vars: dict[str, str] = dict(self.wf.variables)  # values after the last run (Variables tab)
        self.var_source: dict[str, str] = {k: "start" for k in self.wf.variables}  # variable -> "start" / "step 3"

        self.root = tk.Tk()
        self.root.geometry("1440x900")
        self.root.minsize(1100, 700)
        self.root.option_add("*Font", FONT)
        self._style()
        self.overlay = Overlay(self.root)
        self.picker = Picker(self.root, self.overlay, self._on_spied, self._on_hover, self._on_spy_cancel)
        self.recorder = ClickRecorder(self.root, self.overlay, self._on_recorded_click, self._on_record_stop)
        self._build()
        self._refresh_all()
        self.root.protocol("WM_DELETE_WINDOW", self.quit)
        self.root.after(100, self._drain)

    # ======================================================================
    # Layout
    # ======================================================================

    def _style(self):
        st = ttk.Style(self.root)
        try:
            st.theme_use("vista")
        except tk.TclError:
            pass
        st.configure("Treeview", rowheight=26, font=FONT)
        st.configure("Treeview.Heading", font=("Segoe UI Semibold", 10))
        st.configure("Card.TLabelframe.Label", font=BIG, foreground="#1c4f8a")
        st.configure("Hint.TLabel", foreground="#666")
        st.configure("Big.TButton", font=("Segoe UI Semibold", 10))
        # Tk 8.6 on Windows can hide Treeview tag colours; strip the default map entries.
        for opt in ("foreground", "background"):
            st.map("Treeview", **{opt: [m for m in st.map("Treeview", query_opt=opt) if m[:2] != ("!disabled", "!selected")]})

    def _build(self):
        self._build_menu()
        self._build_toolbar()

        head = ttk.Frame(self.root, padding=(10, 2))
        head.pack(fill="x")
        self.name_lbl = ttk.Label(head, text="Workflow name:")
        self.name_lbl.pack(side="left")
        self.name_var = tk.StringVar()
        e = ttk.Entry(head, textvariable=self.name_var, width=50)
        e.pack(side="left", padx=6)
        self.name_var.trace_add("write", self._on_name)
        self.file_lbl = ttk.Label(head, style="Hint.TLabel")
        self.file_lbl.pack(side="left", padx=10)
        self.back_btn = ttk.Button(head, text="◀ Back to workflow", command=self.go_back)

        paned = ttk.PanedWindow(self.root, orient="vertical")
        paned.pack(fill="both", expand=True, padx=10, pady=4)
        paned.add(self._build_steps(paned), weight=3)
        paned.add(self._build_editor(paned), weight=0)
        paned.add(self._build_log(paned), weight=1)

        self.status = tk.StringVar(value="Add a step, then click Spy and press Ctrl over the control you want.")
        ttk.Label(self.root, textvariable=self.status, relief="sunken", anchor="w", padding=(8, 3)).pack(fill="x")

        for seq, fn in (("<Control-s>", lambda e: self.save()), ("<Control-o>", lambda e: self.open()),
                        ("<Control-n>", lambda e: self.new()), ("<F5>", lambda e: self.run("all")),
                        ("<F6>", lambda e: self.run("step")), ("<F7>", lambda e: self.run("from")),
                        ("<F8>", lambda e: self.spy()), ("<Shift-F8>", lambda e: self.spy_timed()), ("<F9>", lambda e: self.toggle_record())):
            self.root.bind(seq, fn)

    def _build_menu(self):
        m = tk.Menu(self.root)
        f = tk.Menu(m, tearoff=0)
        f.add_command(label="New            Ctrl+N", command=self.new)
        f.add_command(label="Open…          Ctrl+O", command=self.open)
        f.add_command(label="Save           Ctrl+S", command=self.save)
        f.add_command(label="Save as…", command=lambda: self.save(as_new=True))
        f.add_separator()
        f.add_command(label="Export as Python (pywinauto) script…", command=self.export_python)
        f.add_separator()
        f.add_command(label="Exit", command=self.quit)
        m.add_cascade(label="File", menu=f)
        r = tk.Menu(m, tearoff=0)
        r.add_command(label="Run all steps          F5", command=lambda: self.run("all"))
        r.add_command(label="Run selected step   F6", command=lambda: self.run("step"))
        r.add_command(label="Run from selected   F7", command=lambda: self.run("from"))
        r.add_command(label="Stop", command=self.stop)
        r.add_separator()
        r.add_command(label="Check all objects are on screen", command=self.check_objects)
        r.add_command(label="Open last report folder", command=self.open_report)
        m.add_cascade(label="Run", menu=r)
        fm = tk.Menu(m, tearoff=0)
        fm.add_command(label="Save selected steps as function…", command=self.save_as_function)
        fm.add_command(label="Function library (insert call / copy, edit, delete)…", command=self.function_library)
        fm.add_command(label="Replace selected call with a copy of its steps", command=self.unpack_call)
        fm.add_command(label="Open the selected call's function for editing", command=self.open_called_function)
        fm.add_separator()
        fm.add_command(label="Open functions folder", command=self.open_functions_folder)
        m.add_cascade(label="Functions", menu=fm)
        h = tk.Menu(m, tearoff=0)
        h.add_command(label="How to use", command=self.show_help)
        m.add_cascade(label="Help", menu=h)
        self.root.config(menu=m)

    def _build_toolbar(self):
        bar = ttk.Frame(self.root, padding=(10, 8, 10, 4))
        bar.pack(fill="x")

        def btn(text, cmd, style="TButton"):
            b = ttk.Button(bar, text=text, command=cmd, style=style)
            b.pack(side="left", padx=2)
            return b

        btn("📄 New", self.new)
        btn("📂 Open", self.open)
        btn("💾 Save", self.save)
        ttk.Separator(bar, orient="vertical").pack(side="left", fill="y", padx=8)
        btn("＋ Spy new step", self.spy_new_step, "Big.TButton")
        self.rec_btn = btn("⏺ Record clicks", self.toggle_record)
        btn("⚙ Variables", self.edit_variables)
        btn("ƒ Functions", self.function_library)
        ttk.Separator(bar, orient="vertical").pack(side="left", fill="y", padx=8)
        self.run_btn = btn("▶ Run all", lambda: self.run("all"), "Big.TButton")
        btn("▶ Run step", lambda: self.run("step"))
        btn("▶ Run from step", lambda: self.run("from"))
        self.stop_btn = btn("■ Stop", self.stop)
        self.stop_btn.state(["disabled"])
        ttk.Separator(bar, orient="vertical").pack(side="left", fill="y", padx=8)
        btn("✓ Check objects", self.check_objects)
        self.hide_on_spy = tk.BooleanVar(value=True)
        ttk.Checkbutton(bar, text="Minimise while spying/running",
                        variable=self.hide_on_spy).pack(side="right")

    def _build_steps(self, parent):
        f = ttk.Frame(parent)
        cols = {"n": ("#", 40), "on": ("On", 40), "object": ("① Object", 300), "action": ("② Action", 170),
                "cmp": ("③ Comparison / Value", 300), "store": ("Saves to", 100), "status": ("Status", 100),
                "result": ("Actual result / message", 360)}
        self.tree = ttk.Treeview(f, columns=list(cols), show="headings", selectmode="extended")
        for k, (title, w) in cols.items():
            self.tree.heading(k, text=title, anchor="w")
            self.tree.column(k, width=w, anchor="w", stretch=k in ("result", "cmp", "object"))
        for st, color in STATUS_COLORS.items():
            self.tree.tag_configure(st, background=color)
        self.tree.tag_configure("disabled", foreground="#9a9a9a")
        self.tree.tag_configure("invalid", foreground="#c92a2a")
        sb = ttk.Scrollbar(f, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.tree.pack(fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", lambda e: self._load_editor())
        self.tree.bind("<Delete>", lambda e: self.delete_step())
        self.tree.bind("<Button-3>", self._context_menu)
        self.tree.bind("<Double-1>", lambda e: self.run("step"))

        row = ttk.Frame(f, padding=(0, 4))
        row.pack(fill="x")
        for text, cmd in (("＋ Add step", self.add_step), ("⧉ Duplicate", self.duplicate_step),
                          ("✕ Delete", self.delete_step), ("▲ Up", lambda: self.move_step(-1)),
                          ("▼ Down", lambda: self.move_step(1)), ("ƒ Save as function…", self.save_as_function)):
            ttk.Button(row, text=text, command=cmd).pack(side="left", padx=2)
        ttk.Label(row, text="Tip: double-click a row to run it; Shift/Ctrl+click selects several (e.g. for a function).",
                  style="Hint.TLabel").pack(side="left", padx=12)
        return f

    def _build_editor(self, parent):
        self.editor = ttk.LabelFrame(parent, text="Selected step", padding=8)
        cards = ttk.Frame(self.editor)
        cards.pack(fill="x")

        # ---- ① Object
        c1 = ttk.LabelFrame(cards, text="①  Object", style="Card.TLabelframe", padding=8)
        c1.grid(row=0, column=0, sticky="nsew")
        self.obj_var = tk.StringVar()
        self.obj_cb = ttk.Combobox(c1, textvariable=self.obj_var, state="readonly", width=36)
        self.obj_cb.grid(row=0, column=0, columnspan=4, sticky="ew")
        self.spy_btn = ttk.Button(c1, text="🎯 Spy (Ctrl)", style="Big.TButton", command=self.spy)
        self.spy_btn.grid(row=1, column=0, sticky="w", pady=6)
        self.spy_timed_btn = ttk.Button(c1, text=f"⏱ Spy in {SPY_DELAY_S:g}s", command=self.spy_timed)
        self.spy_timed_btn.grid(row=1, column=1, columnspan=3, sticky="w", padx=3)
        row = ttk.Frame(c1)
        row.grid(row=2, column=0, columnspan=4, sticky="w")
        ttk.Button(row, text="Highlight", width=9, command=self.highlight).pack(side="left")
        ttk.Button(row, text="Rename", width=8, command=self.rename_object).pack(side="left", padx=3)
        ttk.Button(row, text="Details", width=8, command=self.show_real_name).pack(side="left")
        ttk.Label(c1, text=f"Menu item / drop-down entry: ⏱ (Shift+F8), open the menu, hover, wait {SPY_DELAY_S:g} s.",
                  style="Hint.TLabel", wraplength=340, justify="left").grid(row=3, column=0, columnspan=4,
                                                                            sticky="w", pady=(4, 0))
        self.obj_info = ttk.Label(c1, style="Hint.TLabel", wraplength=340, justify="left")
        self.obj_info.grid(row=4, column=0, columnspan=4, sticky="w")

        ttk.Label(cards, text="➜", font=("Segoe UI", 22), foreground="#1c4f8a").grid(row=0, column=1, padx=8)

        # ---- ② Action
        c2 = ttk.LabelFrame(cards, text="②  Action", style="Card.TLabelframe", padding=8)
        c2.grid(row=0, column=2, sticky="nsew")
        self.act_var = tk.StringVar()
        self.act_cb = ttk.Combobox(c2, textvariable=self.act_var, state="readonly", width=24, height=30)
        self.act_cb.grid(row=0, column=0, sticky="ew")
        self.act_hint = ttk.Label(c2, style="Hint.TLabel", wraplength=230, justify="left")
        self.act_hint.grid(row=1, column=0, sticky="w", pady=(6, 0))

        ttk.Label(cards, text="➜", font=("Segoe UI", 22), foreground="#1c4f8a").grid(row=0, column=3, padx=8)

        # ---- ③ Comparison / value
        self.c3 = ttk.LabelFrame(cards, text="③  Comparison", style="Card.TLabelframe", padding=8)
        self.c3.grid(row=0, column=4, sticky="nsew")
        self.op_var = tk.StringVar()
        self.op_cb = ttk.Combobox(self.c3, textvariable=self.op_var, state="readonly", width=18)
        self.op_cb.grid(row=0, column=0, sticky="w")
        self.val_var = tk.StringVar()
        self.val_entry = ttk.Entry(self.c3, textvariable=self.val_var, width=26)
        self.val_entry.grid(row=0, column=1, sticky="ew", padx=(6, 0))
        # command actions only: what the command's output / exit code is compared with
        self.exp_var = tk.StringVar()
        self.exp_entry = ttk.Entry(self.c3, textvariable=self.exp_var, width=26)
        self.ic_var = tk.BooleanVar()
        self.ic_chk = ttk.Checkbutton(self.c3, text="ignore upper/lower case", variable=self.ic_var)
        self.ic_chk.grid(row=2, column=0, columnspan=2, sticky="w", pady=(6, 0))
        self.val_hint = ttk.Label(self.c3, style="Hint.TLabel", wraplength=340, justify="left")
        self.val_hint.grid(row=3, column=0, columnspan=2, sticky="w")
        for i, w in ((0, 3), (2, 2), (4, 3)):
            cards.columnconfigure(i, weight=w, uniform="cards" if i != 2 else "")
        self.c3.columnconfigure(1, weight=1)

        # ---- options
        opts = ttk.Frame(self.editor, padding=(0, 8, 0, 0))
        opts.pack(fill="x")
        self.store_var, self.timeout_var = tk.StringVar(), tk.StringVar()
        self.onfail_var, self.enabled_var, self.note_var = tk.StringVar(), tk.BooleanVar(), tk.StringVar()
        self.store_lbl = ttk.Label(opts, text="Save result as variable  $")
        self.store_lbl.pack(side="left")
        self.store_entry = ttk.Entry(opts, textvariable=self.store_var, width=14)
        self.store_entry.pack(side="left", padx=(2, 14))
        ttk.Label(opts, text="Wait up to (s)").pack(side="left")
        ttk.Spinbox(opts, textvariable=self.timeout_var, from_=0, to=600, increment=1, width=6).pack(side="left", padx=(4, 14))
        ttk.Label(opts, text="If it fails").pack(side="left")
        ttk.Combobox(opts, textvariable=self.onfail_var, values=list(ON_FAIL.values()), state="readonly",
                     width=22).pack(side="left", padx=(4, 14))
        ttk.Checkbutton(opts, text="Step enabled", variable=self.enabled_var).pack(side="left", padx=(0, 14))
        ttk.Label(opts, text="Note").pack(side="left")
        ttk.Entry(opts, textvariable=self.note_var).pack(side="left", fill="x", expand=True, padx=4)

        self.obj_var.trace_add("write", lambda *a: self._edited("object"))
        self.act_var.trace_add("write", lambda *a: self._edited("action"))
        for v in (self.op_var, self.val_var, self.exp_var, self.ic_var, self.store_var, self.timeout_var,
                  self.onfail_var, self.enabled_var, self.note_var):
            v.trace_add("write", lambda *a: self._edited("other"))
        return self.editor

    def _build_log(self, parent):
        nb = ttk.Notebook(parent)

        # Log tab: what ran, results, Log steps, saved variables; "Detailed log" adds the details
        f = ttk.Frame(nb)
        bar = ttk.Frame(f, padding=(0, 2))
        bar.pack(fill="x")
        self.debug_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(bar, text="Detailed log (values after ${…}, objects found, timings)",
                        variable=self.debug_var).pack(side="left")
        for text, cmd in (("Save log…", self.save_log), ("Copy", self.copy_log), ("Clear", self.clear_log)):
            ttk.Button(bar, text=text, command=cmd).pack(side="right", padx=2)
        ttk.Label(bar, text="Add a step  ⚙ (Application) → Log message  to print anything while it runs.",
                  style="Hint.TLabel").pack(side="right", padx=12)
        box = ttk.Frame(f)
        box.pack(fill="both", expand=True)
        self.log_text = tk.Text(box, height=7, font=("Consolas", 9), state="disabled", wrap="none", background="#fbfbfb")
        sb = ttk.Scrollbar(box, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.log_text.pack(fill="both", expand=True)
        for tag, color in (("passed", "#2b8a3e"), ("failed", "#c92a2a"), ("error", "#d9480f"), ("info", "#1c4f8a"),
                           ("print", "#5f3dc4"), ("detail", "#868e96")):
            self.log_text.tag_configure(tag, foreground=color)
        nb.add(f, text="  Log  ")

        # Variables tab: every variable, its current value and which step set it
        v = ttk.Frame(nb)
        vbar = ttk.Frame(v, padding=(0, 2))
        vbar.pack(fill="x")
        ttk.Button(vbar, text="Reset to starting values", command=self.reset_vars).pack(side="right", padx=2)
        ttk.Button(vbar, text="⚙ Starting values…", command=self.edit_variables).pack(side="right", padx=2)
        ttk.Label(vbar, style="Hint.TLabel", text=(
            "Set in a step: ① ${name} → Set value.  Keep a step's result: 'Save result as variable'.  "
            "Run step / from step reuse these.  Double-click one to check it.")
                  ).pack(side="left")
        self.var_tree = ttk.Treeview(v, columns=("name", "value", "source"), show="headings", height=6)
        for k, title, w in (("name", "Variable", 180), ("value", "Current value", 600), ("source", "Set by", 140)):
            self.var_tree.heading(k, text=title, anchor="w")
            self.var_tree.column(k, width=w, anchor="w", stretch=k == "value")
        self.var_tree.pack(fill="both", expand=True)
        self.var_tree.bind("<Double-1>", self._var_double_click)
        nb.add(v, text="  Variables  ")
        self.log_nb = nb
        return nb

    # ======================================================================
    # Steps list
    # ======================================================================

    def _known_objects(self) -> set[str]:
        return set(self.wf.objects) | set(self.objmap.names())

    def _refresh_all(self, select: int | None = None):
        self.loading = True
        self.name_var.set(self.wf.name)
        self.loading = False
        self.file_lbl.configure(text=str(self.wf.path) if self.wf.path else "(not saved yet)")
        self.obj_cb["values"] = ([APP, FUNC] + [var_object(n) for n in self.wf.variable_names()] + [NEW_VARIABLE]
                                 + sorted(self._known_objects()))
        self._refresh_vars()
        self.tree.delete(*self.tree.get_children())
        for i in range(len(self.wf.steps)):
            self.tree.insert("", "end", iid=str(i))
            self._refresh_row(i)
        if self.wf.steps:
            sel = min(select if select is not None else 0, len(self.wf.steps) - 1)
            self.tree.selection_set(str(sel))
            self.tree.see(str(sel))
        self._load_editor()
        self._title()

    def _refresh_row(self, i: int):
        s = self.wf.steps[i]
        status, result = self.row_state.get(i, ("", ""))
        tags = [status] if status else []
        if not s.enabled:
            tags.append("disabled")
        elif s.problems(self._known_objects()):
            tags.append("invalid")
            result = result or "⚠ " + "; ".join(s.problems(self._known_objects()))
        obj = ("⚙ Application" if s.object == APP else "ƒ Function" if s.object == FUNC
               else f"𝑥 {s.object}" if is_variable(s.object) else s.object)
        self.tree.item(str(i), values=(i + 1, "✓" if s.enabled else "–", obj, s.action, s.comparison_text(),
                                       f"${{{s.store_as}}}" if s.store_as else "", STATUS_TEXT.get(status, ""),
                                       result.replace("\n", " ")),
                       tags=tags)

    def _selected(self) -> int | None:
        sel = self.tree.selection()
        return int(sel[0]) if sel else None

    def _selected_all(self) -> list[int]:
        return sorted(int(x) for x in self.tree.selection())

    def add_step(self, step: Step | None = None, after: int | None = None) -> int:
        i = self._selected() if after is None else after
        pos = len(self.wf.steps) if i is None else i + 1
        if step is None:
            prev = self.wf.steps[i] if i is not None else None
            step = Step(object=prev.object if prev else "", timeout=prev.timeout if prev else 10.0)
        self.wf.steps.insert(pos, step)
        self.row_state = {(k + 1 if k >= pos else k): v for k, v in self.row_state.items()}
        self._mark_dirty()
        self._refresh_all(select=pos)
        return pos

    def duplicate_step(self):
        i = self._selected()
        if i is not None:
            self.add_step(copy.deepcopy(self.wf.steps[i]), after=i)

    def delete_step(self):
        i = self._selected()
        if i is None or self._running():
            return
        del self.wf.steps[i]
        self.row_state = {(k - 1 if k > i else k): v for k, v in self.row_state.items() if k != i}
        self._mark_dirty()
        self._refresh_all(select=max(0, i - 1) if self.wf.steps else None)

    def move_step(self, delta: int):
        i = self._selected()
        if i is None or not 0 <= i + delta < len(self.wf.steps) or self._running():
            return
        j = i + delta
        st = self.wf.steps
        st[i], st[j] = st[j], st[i]
        self.row_state[i], self.row_state[j] = self.row_state.get(j, ("", "")), self.row_state.get(i, ("", ""))
        self._mark_dirty()
        self._refresh_all(select=j)

    def _context_menu(self, event):
        iid = self.tree.identify_row(event.y)
        if not iid:
            return
        if iid not in self.tree.selection():
            self.tree.selection_set(iid)
        i = int(iid)
        m = tk.Menu(self.root, tearoff=0)
        m.add_command(label="Run this step", command=lambda: self.run("step"))
        m.add_command(label="Run from here", command=lambda: self.run("from"))
        m.add_separator()
        m.add_command(label="Insert step below", command=self.add_step)
        m.add_command(label="Duplicate", command=self.duplicate_step)
        m.add_command(label="Disable" if self.wf.steps[i].enabled else "Enable",
                      command=lambda: self.enabled_var.set(not self.wf.steps[i].enabled))
        m.add_command(label="Delete", command=self.delete_step)
        m.add_separator()
        m.add_command(label="Save selected steps as function…", command=self.save_as_function)
        if self.wf.steps[i].object == FUNC:
            m.add_command(label="Open this function for editing", command=self.open_called_function)
            m.add_command(label="Replace call with a copy of its steps", command=self.unpack_call)
        m.tk_popup(event.x_root, event.y_root)

    # ======================================================================
    # Step editor (the three fields)
    # ======================================================================

    def _load_editor(self):
        i = self._selected()
        self.loading = True
        try:
            if i is None:
                self.editor.configure(text="Selected step: none (click ＋ Add step or ＋ Spy new step)")
                for v in (self.obj_var, self.act_var, self.op_var, self.val_var, self.exp_var, self.store_var,
                          self.note_var):
                    v.set("")
                self._update_fields(None)
                return
            s = self.wf.steps[i]
            self.editor.configure(text=f"Step {i + 1} of {len(self.wf.steps)}:  {s.sentence()}")
            self.obj_var.set(s.object)
            self.act_cb["values"] = [a.name for a in actions_for(s.object)] if s.object else []
            self.act_var.set(s.action)
            self.op_var.set(OPS.get(s.op, ""))
            self.val_var.set(s.value)
            self.exp_var.set(s.expected)
            self.ic_var.set(s.ignore_case)
            self.store_var.set(s.store_as)
            self.timeout_var.set(f"{s.timeout:g}")
            self.onfail_var.set(ON_FAIL.get(s.on_fail, ON_FAIL["stop"]))
            self.enabled_var.set(s.enabled)
            self.note_var.set(s.note)
            self._update_fields(s)
        finally:
            self.loading = False

    def _update_fields(self, s: Step | None):
        """Show the right choices in fields ② and ③ for the step's object and action."""
        a = get_action(s.action) if s else None
        can_save = bool(s) and saves_result(s.action)
        for w in (self.store_entry,):
            w.state(["!disabled"] if can_save or (s and s.store_as) else ["disabled"])
        self.store_lbl.configure(foreground="" if can_save else "#9a9a9a")
        self.act_hint.configure(text=a.hint if a else "Choose what to do with the object.")
        self.obj_info.configure(text=self._object_info(s.object) if s else "")
        self.exp_entry.grid_remove()
        if a is not None and a.value_role == "command":
            exit_code = a.result == "number"
            self.c3.configure(text="③  Command  →  check " + ("exit code" if exit_code else "output"))
            self.val_entry.grid(row=0, column=0, columnspan=2, sticky="ew", padx=0)
            self.val_entry.state(["!disabled"])
            self.op_cb.grid(row=1, column=0, sticky="w", pady=(6, 0))
            self.op_cb["values"] = [OPS[o] for o in OPS_FOR.get(a.result or "", [])]
            no_val = s.op in NO_VALUE_OPS
            self.exp_entry.grid(row=1, column=1, sticky="ew", padx=(6, 0), pady=(6, 0))
            self.exp_entry.state(["disabled"] if no_val else ["!disabled"])
            if not exit_code and not no_val:
                self.ic_chk.grid()
            else:
                self.ic_chk.grid_remove()
            self.val_hint.configure(text="Top: the command; ${name} inserts a variable. Bottom: optional check of "
                                         "its " + ("exit code (e.g. = 0)." if exit_code else
                                                   "output (e.g. contains \"OK\"). 'Save result as variable' keeps the "
                                                   "output for later steps."))
            return
        self.op_cb.grid(row=0, column=0, sticky="w", pady=0)
        if a is None or a.value_role is None:
            self.c3.configure(text="③  (nothing needed)")
            self.op_cb.grid_remove()
            self.val_entry.grid_remove()
            self.ic_chk.grid_remove()
            self.val_hint.configure(text="This action needs no value.")
        elif a.value_role == "input":
            self.c3.configure(text="③  Value")
            self.op_cb.grid_remove()
            self.ic_chk.grid_remove()
            self.val_entry.grid(row=0, column=0, columnspan=2, sticky="ew", padx=0)
            self.val_entry.state(["!disabled"])
            self.val_hint.configure(text=(a.hint + "  " if a.kind in ("app", "var") else "") +
                                    "Use ${name} to insert a variable.")
        else:
            self.c3.configure(text="③  Comparison  (expected result)")
            self.op_cb.grid()
            self.val_entry.grid(row=0, column=1, columnspan=1, sticky="ew", padx=(6, 0))
            ops = OPS_FOR.get(a.result or "", [])
            self.op_cb["values"] = [OPS[o] for o in ops]
            no_val = s.op in NO_VALUE_OPS
            self.val_entry.state(["disabled"] if no_val else ["!disabled"])
            if a.result in ("text", "list") and not no_val:
                self.ic_chk.grid()
            else:
                self.ic_chk.grid_remove()
            self.val_hint.configure(text={
                "bool": "Pick 'is True' or 'is False'. The check waits until it holds (up to 'Wait up to').",
                "number": "A number; ${name} works too.",
                "list": "'contains x' passes if any item equals or starts with x.",
                "text": "Text to compare with; ${name} inserts a variable. '(no check)' just reads/stores it.",
            }.get(a.result or "", ""))

    def _object_info(self, name: str) -> str:
        if not name:
            return "Click Spy, hover over a control in any application, press Ctrl."
        if name == APP:
            return "No control: programs, commands, log messages, keys, waits, QAC skills."
        if name == FUNC:
            n = len(functions.library())
            return f"Calls a saved sequence of steps ({n} in the library). Right-click: open / unpack."
        if is_variable(name):
            n = var_name(name)
            start = self.wf.variables.get(n)
            now = self.live_vars.get(n)
            return (f"Variable. Starting value: {start!r}" if start is not None else "Variable (no starting value)") + (
                f";  last run: {now!r}" if now is not None else "") + ".  Set it, check it, or log it."
        rn = self.wf.objects.get(name)
        if rn is None:
            try:
                rn = self.objmap.get(name)
            except KeyError:
                return "⚠ Unknown object: spy it again."
        parts = [f"{k}={v!r}" for k, v in rn.items() if k != "window"]
        return "Found by " + ", ".join(parts)[:160] + (
            "   (position-based: less stable)" if "found_index" in rn else "")

    def _edited(self, what: str):
        if self.loading:
            return
        i = self._selected()
        if i is None:
            return
        s = self.wf.steps[i]
        if what == "object":
            if self.obj_var.get() == NEW_VARIABLE:
                name = self._ask_variable_name()
                self._set_quiet(self.obj_var, var_object(name) if name else s.object)
                if not name:
                    return
                self.obj_cb["values"] = tuple(dict.fromkeys(
                    [APP, var_object(name), *[x for x in self.obj_cb["values"] if x != APP]]))
            s.object = self.obj_var.get()
            names = [a.name for a in actions_for(s.object)]
            self.act_cb["values"] = names
            if s.action not in names:
                s.action = self._default_action(s.object)
                self._set_quiet(self.act_var, s.action)
            self._apply_action_defaults(s)
        elif what == "action":
            s.action = self.act_var.get()
            self._apply_action_defaults(s)
        else:
            s.op = OP_BY_LABEL.get(self.op_var.get(), s.op)
            s.value = self.val_var.get()
            s.expected = self.exp_var.get()
            s.ignore_case = self.ic_var.get()
            s.store_as = self.store_var.get().strip()
            try:
                s.timeout = max(0.0, float(self.timeout_var.get()))
            except ValueError:
                pass
            s.on_fail = "continue" if self.onfail_var.get() == ON_FAIL["continue"] else "stop"
            s.enabled = self.enabled_var.get()
            s.note = self.note_var.get()
        self.row_state.pop(i, None)
        self._mark_dirty()
        self._refresh_row(i)
        self._update_fields(s)
        self.editor.configure(text=f"Step {i + 1} of {len(self.wf.steps)}:  {s.sentence()}")

    def _apply_action_defaults(self, s: Step):
        if s.object == FUNC and s.action.startswith(FUNC_PREFIX):
            fn = functions.get(s.action[len(FUNC_PREFIX):])
            if fn is not None and (not s.value or set(functions.parse_args(s.value)) - set(fn.variables)):
                s.value = functions.format_args(fn.variables)
                self._set_quiet(self.val_var, s.value)
        a = get_action(s.action)
        if a and a.value_role in ("expected", "command") and s.op not in OPS_FOR.get(a.result or "", []):
            s.op = default_op(a.result, a.value_role)
            self._set_quiet(self.op_var, OPS[s.op])

    def _set_quiet(self, var: tk.Variable, value):
        was, self.loading = self.loading, True
        var.set(value)
        self.loading = was

    def _default_action(self, obj: str) -> str:
        if obj == APP:
            return "Press keys"
        if obj == FUNC:
            names = list(functions.library())
            return FUNC_PREFIX + names[0] if names else ""
        if is_variable(obj):
            return "Check value" if var_name(obj) in self.wf.variable_names() else "Set value"
        rn = self.wf.objects.get(obj) or (self.objmap.objects.get(obj) or {})
        return DEFAULT_ACTION.get(rn.get("control_type", ""), "Click")

    # ======================================================================
    # Spy / record
    # ======================================================================

    def spy_new_step(self):
        self.add_step(Step())
        self.spy()

    def spy(self, delay: float | None = None):
        if self._running() or self.picker.active:
            return
        if self._selected() is None:
            self.add_step(Step())
        if delay:
            self.status.set(f"Spying: open the menu or list and hover over the item; it is captured in {delay:g} s "
                            "(no key needed). Esc cancels.")
        else:
            self.status.set("Spying: hover over a control (red outline), press Ctrl to capture, Esc to cancel.")
        self.spy_btn.configure(text="… hover + press Ctrl")
        if self.hide_on_spy.get():
            self.root.iconify()
        self.picker.start(delay)

    def spy_timed(self):
        """Capture without a key press, for popup menus and drop-down lists (a key closes them)."""
        self.spy(delay=SPY_DELAY_S)

    def _on_hover(self, el, x, y):
        self.status.set(f"Hovering: {core.describe(el)}  at ({x}, {y})  —  Ctrl = capture, Esc = cancel")

    def _on_spy_cancel(self):
        self._restore()
        self.spy_btn.configure(text="🎯 Spy (Ctrl)")
        self.status.set("Spy cancelled.")

    def _on_spied(self, el):
        # Work out the real name while the control is still on screen: bringing the designer
        # back takes the focus, which closes a popup menu (and its items with it).
        identified = self._identify(el)
        self._restore()
        self.spy_btn.configure(text="🎯 Spy (Ctrl)")
        name, ctype = self._capture(el, identified)
        i = self._selected()
        if name is None or i is None:
            return
        s = self.wf.steps[i]
        s.object = name
        if s.action not in [a.name for a in actions_for(name)] or not s.action:
            s.action = DEFAULT_ACTION.get(ctype, "Click")
        a = get_action(s.action)
        if a and a.value_role == "expected" and s.op not in OPS_FOR.get(a.result or "", []):
            s.op = default_op(a.result)
        self.row_state.pop(i, None)
        self._mark_dirty()
        self._refresh_all(select=i)
        self.act_cb.focus_set()

    @staticmethod
    def _identify(el):
        """(control type, real name), or the exception if the element cannot be named."""
        try:
            return el.control_type, core.real_name(el)
        except Exception as e:
            return e

    def _capture(self, el, identified=None) -> tuple[str | None, str]:
        """Add a spied element to the Object Map and this workflow; return (symbolic name, control type)."""
        identified = identified if identified is not None else self._identify(el)
        if isinstance(identified, Exception):
            self.log(f"Cannot identify {core.describe(el)}: {identified}", "error")
            messagebox.showwarning("Spy", f"Could not build a unique name for {core.describe(el)}:\n{identified}")
            return None, ""
        ctype, rn = identified
        name = self.objmap.add(suggest_name(rn, {"name": getattr(el, "name", "")}), rn)
        self.objmap.save()
        self.wf.objects[name] = rn
        self.log(f"Captured {core.describe(el)}  →  {name}", "info")
        self.status.set(f"Captured {name}. Now choose the action (②) and the expected result (③).")
        return name, ctype

    def _restore(self):
        if self.root.state() == "iconic":
            self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def toggle_record(self):
        if self.recorder.active:
            return self.recorder.stop()
        if self._running():
            return
        self.rec_btn.configure(text="⏹ Stop recording (Esc)")
        self.status.set("Recording: every click on another application becomes a step. Esc or Stop recording ends it.")
        self.log("Recording clicks… (Esc to stop)", "info")
        self.last_click = (None, 0.0)
        if self.hide_on_spy.get():
            self.root.iconify()
        self.recorder.start()

    def _on_recorded_click(self, el, button: str, t: float):
        last_i, last_done = self.last_click
        # A second left click within the double-click time of the previous one finishing
        # (identifying the first click takes a moment) on the same control = double-click.
        if (button == "left" and last_i is not None and last_i < len(self.wf.steps)
                and self.wf.steps[last_i].action == "Click" and t - last_done < DOUBLE_CLICK_S
                and core.same(el, getattr(self, "_last_el", None))):
            self.wf.steps[last_i].action = "Double-click"
            self._refresh_row(last_i)
            self.last_click = (None, 0.0)
            return
        name, _ = self._capture(el)
        if name is None:
            return
        i = self.add_step(Step(object=name, action="Click" if button == "left" else "Right-click"))
        self._last_el = el
        self.last_click = (i, time.monotonic())

    def _on_record_stop(self):
        self.rec_btn.configure(text="⏺ Record clicks")
        self.status.set("Recording stopped. Add Type text / checks for the recorded steps as needed.")
        self.log("Recording stopped.", "info")
        self._restore()

    # ======================================================================
    # Objects
    # ======================================================================

    def _rn(self, name: str) -> dict | None:
        return self.wf.objects.get(name) or self.objmap.objects.get(name)

    def highlight(self):
        name = self.obj_var.get()
        rn = self._rn(name) if name and name != APP else None
        if rn is None:
            return
        try:
            el = core.resolve(rn)
            self.overlay.show(el.rectangle, ms=1800)
            self.status.set(f"{name}: found ({core.describe(el)}).")
        except core.ResolveError as e:
            self.status.set(f"{name}: NOT found now: {e}")

    def show_real_name(self):
        name = self.obj_var.get()
        rn = self._rn(name) if name and name != APP else None
        if rn is not None:
            self.log(f"{name} = {json.dumps(rn)}\n    pywinauto: {core.pywinauto_code(rn)}", "info")

    def rename_object(self):
        old = self.obj_var.get()
        if not old or old == APP or self._rn(old) is None:
            return
        new = simpledialog.askstring("Rename object", "New name for the object:", initialvalue=old, parent=self.root)
        if not new or new == old:
            return
        new = new.strip()
        if new in self._known_objects():
            messagebox.showerror("Rename", f"{new} already exists.")
            return
        rn = self._rn(old)
        self.wf.objects.pop(old, None)
        self.wf.objects[new] = rn
        if old in self.objmap.objects:
            self.objmap.rename(old, new)
            self.objmap.save()
        for s in self.wf.steps:
            if s.object == old:
                s.object = new
        self._mark_dirty()
        self._refresh_all(select=self._selected())

    def check_objects(self):
        names = sorted({s.object for s in self.wf.steps if s.object and s.object != APP})
        if not names:
            return self.log("No objects in this workflow yet.", "info")
        ok = 0
        for n in names:
            rn = self._rn(n)
            try:
                if rn is None:
                    raise core.ResolveError("not in the Object Map")
                el = core.resolve(rn)
                ok += 1
                self.log(f"  ✓ {n}  →  {core.describe(el)}", "passed")
            except core.ResolveError as e:
                self.log(f"  ✗ {n}  ({e})", "failed")
        self.log(f"Objects on screen now: {ok}/{len(names)}. (Objects in dialogs that are not open yet show ✗.)", "info")

    # ======================================================================
    # Running
    # ======================================================================

    def _running(self) -> bool:
        return self.run_thread is not None and self.run_thread.is_alive()

    def run(self, mode: str):
        if self._running() or self.recorder.active or not self.wf.steps:
            return
        i = self._selected()
        if mode in ("step", "from") and i is None:
            return messagebox.showinfo("Run", "Select a step first.")
        indices = {"all": list(range(len(self.wf.steps))), "step": [i],
                   "from": list(range(i or 0, len(self.wf.steps)))}[mode]
        problems = [f"step {k + 1}: {p}" for k in indices if self.wf.steps[k].enabled
                    for p in self.wf.steps[k].problems(self._known_objects())]
        if problems and not messagebox.askyesno(
                "Run", "Some steps are incomplete:\n\n" + "\n".join(problems[:12]) + "\n\nRun anyway?"):
            return
        for k in indices:
            self.row_state.pop(k, None)
            self._refresh_row(k)
        wf = copy.deepcopy(self.wf)
        for s in wf.steps:  # make sure every used object travels with the run
            if s.object not in wf.objects and s.object in self.objmap.objects:
                wf.objects[s.object] = self.objmap.objects[s.object]
        artifacts = (self.cfg.artifacts_dir if self.cfg else PROJECT_ROOT / "artifacts") / time.strftime("%Y%m%d-%H%M%S")
        if self.session is None and self.cfg is not None:
            from ..driver import Session
            self.session = Session(self.cfg.qagui, self.cfg.startup_timeout)
        self.stop_event.clear()
        if mode == "all":
            self.reset_vars()
        carry = {} if mode == "all" else dict(self.live_vars)  # Run step / from: continue with current values
        engine = Engine(wf, artifacts, carry, on_event=lambda kind, idx, p: self.events.put((kind, idx, p)),
                        stop=self.stop_event, session=self.session, objmap=self.objmap, debug=self.debug_var.get())
        self.last_artifacts = artifacts
        self.log(f"=== Run {mode}: {len(indices)} step(s) of '{wf.name}' ===", "info")
        self.run_btn.state(["disabled"])
        self.stop_btn.state(["!disabled"])
        self.status.set("Running… keep hands off the mouse and keyboard. Stop button or ■ to abort.")
        if self.hide_on_spy.get():
            self.root.iconify()

        def work():
            try:
                res = engine.run(indices)
                write_reports([res], artifacts)
                self.events.put(("finished", -1, res))
            except Exception as e:
                self.events.put(("crashed", -1, e))
        self.run_thread = threading.Thread(target=work, daemon=True)
        self.run_thread.start()

    def stop(self):
        if self._running():
            self.stop_event.set()
            self.log("Stopping after the current step…", "info")

    def _drain(self):
        try:
            while True:
                kind, i, payload = self.events.get_nowait()
                if kind == "start":
                    self.row_state[i] = ("running", "")
                    self._refresh_row(i)
                    self.tree.see(str(i))
                elif kind == "done":
                    r = payload
                    text = r.actual if r.status == "passed" else (r.message.splitlines()[0] if r.message else r.actual)
                    self.row_state[i] = (r.status, text)
                    if i < len(self.wf.steps):
                        self._refresh_row(i)
                    if r.status != "skipped" or r.message == "stopped by user":
                        line = f"[{r.status.upper():7}] {r.index:3}. {r.sentence}"
                        if r.actual:
                            line += f"   => {r.actual}"
                        if r.message:
                            line += f"\n            {r.message.strip()}"
                        if r.screenshot:
                            line += f"\n            screenshot: {r.screenshot}"
                        self.log(line, r.status if r.status in ("passed", "failed", "error") else None)
                elif kind == "log":
                    detail = payload.startswith("· ")
                    self.log(f"            | {payload}", "detail" if detail else "print")
                elif kind == "var":
                    name, value = payload
                    self.live_vars[name] = value
                    self.var_source[name] = f"step {i + 1}" if i >= 0 else "run"
                    self._refresh_vars(highlight=name)
                elif kind in ("finished", "crashed"):
                    self._run_finished(payload)
        except queue.Empty:
            pass
        self.root.after(100, self._drain)

    def _run_finished(self, payload):
        self.run_btn.state(["!disabled"])
        self.stop_btn.state(["disabled"])
        self._restore()
        if isinstance(payload, WorkflowResult):
            self.live_vars.update(payload.variables)
            self._refresh_vars()
            counts = {st: sum(r.status == st for r in payload.results) for st in ("passed", "failed", "error", "skipped")}
            summary = (f"{payload.status.upper()} in {payload.duration:.1f}s: " +
                       ", ".join(f"{n} {st}" for st, n in counts.items() if n) + f".  Report: {self.last_artifacts}")
            self.log(summary, payload.status if payload.status != "passed" else "passed")
            self.status.set(summary)
        else:
            self.log(f"Run crashed: {payload}", "error")
            self.status.set(f"Run crashed: {payload}")

    def open_report(self):
        import os
        target = getattr(self, "last_artifacts", None)
        if target and Path(target).exists():
            os.startfile(target)

    # ======================================================================
    # Files
    # ======================================================================

    def _on_name(self, *_):
        if not self.loading:
            self.wf.name = self.name_var.get()
            self._mark_dirty()

    def _mark_dirty(self):
        self.dirty = True
        self._title()

    def _title(self):
        name = self.wf.path.name if self.wf.path else "untitled"
        what = "Function" if self.wf.kind == "function" else "Workflow"
        self.root.title(f"{'*' if self.dirty else ''}{name} — QAC {what} Designer")
        if hasattr(self, "name_lbl"):
            self.name_lbl.configure(text=f"{what} name:")
        if hasattr(self, "back_btn"):
            if self.back_path and self.wf.kind == "function":
                self.back_btn.configure(text=f"◀ Back to {Path(self.back_path).name}")
                self.back_btn.pack(side="right", before=self.file_lbl)
            else:
                self.back_btn.pack_forget()

    def _confirm_discard(self) -> bool:
        if not self.dirty:
            return True
        ans = messagebox.askyesnocancel("Unsaved changes", "Save changes to this workflow first?")
        if ans is None:
            return False
        return self.save() if ans else True

    def new(self):
        if self._running() or not self._confirm_discard():
            return
        self.wf, self.dirty, self.row_state = Workflow(), False, {}
        self.back_path = None
        self.reset_vars()
        self._refresh_all()

    def open(self):
        if self._running() or not self._confirm_discard():
            return
        WORKFLOW_DIR.mkdir(exist_ok=True)
        p = filedialog.askopenfilename(parent=self.root, initialdir=WORKFLOW_DIR, title="Open workflow",
                                       filetypes=[("Workflows and functions", "*.wf.json *.fn.json"),
                                                  ("JSON", "*.json"), ("All", "*.*")])
        if p:
            self.back_path = None
            self.load(p)

    def load(self, path):
        try:
            self.wf = Workflow.load(path)
        except Exception as e:
            return messagebox.showerror("Open", f"Cannot open {path}:\n{e}")
        self.dirty, self.row_state = False, {}
        self.reset_vars()
        self._refresh_all()
        self.log(f"Opened {path}", "info")

    def save(self, as_new: bool = False) -> bool:
        if self.wf.kind == "function" and self.wf.path is None and not as_new:
            self.wf.path = functions.file_for(self.wf.name)
        if as_new or self.wf.path is None:
            WORKFLOW_DIR.mkdir(exist_ok=True)
            safe = "".join(c if c.isalnum() else "_" for c in self.wf.name).strip("_").lower() or "workflow"
            p = filedialog.asksaveasfilename(parent=self.root, initialdir=WORKFLOW_DIR, initialfile=f"{safe}.wf.json",
                                             defaultextension=".wf.json", title="Save workflow",
                                             filetypes=[("Workflows", "*.wf.json")])
            if not p:
                return False
            self.wf.path = Path(p)
        for s in self.wf.steps:
            if s.object not in self.wf.objects and s.object in self.objmap.objects:
                self.wf.objects[s.object] = self.objmap.objects[s.object]
        self.wf.save()
        self.dirty = False
        self._refresh_all(select=self._selected())
        self.status.set(f"Saved {self.wf.path}")
        return True

    def export_python(self):
        p = filedialog.asksaveasfilename(parent=self.root, initialdir=WORKFLOW_DIR, defaultextension=".py",
                                         initialfile=(self.wf.path.name.split(".")[0] if self.wf.path else "workflow") + ".py",
                                         title="Export as Python", filetypes=[("Python", "*.py")])
        if not p:
            return
        for s in self.wf.steps:
            if s.object not in self.wf.objects and s.object in self.objmap.objects:
                self.wf.objects[s.object] = self.objmap.objects[s.object]
        Path(p).write_text(export.to_python(self.wf, Path(p).name), encoding="utf-8")
        self.log(f"Exported {p}", "info")

    def edit_variables(self):
        dlg = tk.Toplevel(self.root)
        dlg.title("Parameters of this function (default values)" if self.wf.kind == "function"
                  else "Starting values of variables")
        dlg.transient(self.root)
        dlg.grab_set()
        ttk.Label(dlg, padding=8, justify="left", text=(
            "Values the variables have when the workflow starts. One per line:  name = value\n"
            "Use them in any value as ${name}. Steps can change them: ① ${name} → Set value, or a step's\n"
            "'Save result as variable'. Headless runs can override them:  --var name=value")).pack(anchor="w")
        txt = tk.Text(dlg, width=70, height=12, font=("Consolas", 10))
        txt.pack(fill="both", expand=True, padx=8)
        txt.insert("1.0", "\n".join(f"{k} = {v}" for k, v in self.wf.variables.items()))

        def ok():
            out = {}
            for n, line in enumerate(txt.get("1.0", "end").splitlines(), 1):
                if not line.strip() or line.strip().startswith("#"):
                    continue
                if "=" not in line:
                    return messagebox.showerror("Variables", f"Line {n}: expected name = value", parent=dlg)
                k, v = (x.strip() for x in line.split("=", 1))
                if not VAR_RE.match(var_object(k)):
                    return messagebox.showerror("Variables", f"Line {n}: {k!r} is not a valid name "
                                                "(letters, digits, _; not starting with a digit)", parent=dlg)
                out[k] = v
            self.wf.variables = out
            self.reset_vars()
            self._mark_dirty()
            self._refresh_all(select=self._selected())
            dlg.destroy()
        row = ttk.Frame(dlg, padding=8)
        row.pack(fill="x")
        ttk.Button(row, text="OK", command=ok).pack(side="right")
        ttk.Button(row, text="Cancel", command=dlg.destroy).pack(side="right", padx=6)

    # ======================================================================
    # Misc
    # ======================================================================

    # ---- functions --------------------------------------------------------------

    def save_as_function(self):
        idx = self._selected_all()
        if not idx:
            return messagebox.showinfo("Save as function", "Select the steps first (Shift/Ctrl+click for several).")
        steps = [self.wf.steps[i] for i in idx]
        params = functions.needed_variables(steps)
        dlg = tk.Toplevel(self.root)
        dlg.title("Save steps as a function")
        dlg.transient(self.root)
        dlg.grab_set()
        frm = ttk.Frame(dlg, padding=10)
        frm.pack(fill="both", expand=True)
        ttk.Label(frm, text=f"{len(steps)} step(s): " + "  |  ".join(s.sentence() for s in steps)[:300],
                  wraplength=640, style="Hint.TLabel").grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 8))
        name_var, desc_var, replace_var = tk.StringVar(), tk.StringVar(), tk.BooleanVar(value=True)
        ttk.Label(frm, text="Name").grid(row=1, column=0, sticky="w")
        name_e = ttk.Entry(frm, textvariable=name_var, width=50)
        name_e.grid(row=1, column=1, sticky="ew", pady=2)
        ttk.Label(frm, text="Description").grid(row=2, column=0, sticky="w")
        ttk.Entry(frm, textvariable=desc_var, width=50).grid(row=2, column=1, sticky="ew", pady=2)
        ttk.Label(frm, text="Parameters\n(name = default)").grid(row=3, column=0, sticky="nw", pady=(6, 0))
        ptxt = tk.Text(frm, width=50, height=5, font=("Consolas", 10))
        ptxt.grid(row=3, column=1, sticky="ew", pady=(6, 0))
        ptxt.insert("1.0", "\n".join(f"{p} = {self.live_vars.get(p, self.wf.variables.get(p, ''))}" for p in params))
        ttk.Label(frm, style="Hint.TLabel", wraplength=520, justify="left", text=(
            "Parameters are the variables these steps use without setting them (found automatically). The caller "
            "passes values as  name=value; …  and the defaults fill in the rest. Variables the steps save stay "
            "set after the call, so a function can return values.")).grid(row=4, column=1, sticky="w")
        ttk.Checkbutton(frm, text="Replace the selected steps with a call to the function", variable=replace_var
                        ).grid(row=5, column=1, sticky="w", pady=6)
        name_e.focus_set()

        def ok():
            name = name_var.get().strip()
            if not functions.NAME_RE.match(name):
                return messagebox.showerror("Function", "Name: letters, digits, spaces, _ or -, starting with a "
                                            "letter (e.g. Open project).", parent=dlg)
            pdict = {}
            for n, line in enumerate(ptxt.get("1.0", "end").splitlines(), 1):
                if line.strip():
                    k, _, v = line.partition("=")
                    if not VAR_RE.match(var_object(k.strip())):
                        return messagebox.showerror("Function", f"Parameter line {n}: {k.strip()!r} is not a "
                                                    "valid name.", parent=dlg)
                    pdict[k.strip()] = v.strip()
            existing = functions.get(name)
            if existing is not None and not messagebox.askyesno(
                    "Function", f"A function named {name!r} exists ({existing.path}). Replace it?", parent=dlg):
                return
            objects = {s.object: self._rn(s.object) for s in steps if self._rn(s.object)}
            fn = functions.make_function(name, steps, objects, pdict, desc_var.get().strip())
            path = functions.save(fn, existing.path if existing else None)
            dlg.destroy()
            self.log(f"Saved function '{name}' ({len(steps)} steps) to {path}", "info")
            if replace_var.get():
                call = Step(FUNC, FUNC_PREFIX + name, value=functions.format_args({p: f"${{{p}}}" for p in pdict}))
                for i in reversed(idx):
                    del self.wf.steps[i]
                self.wf.steps.insert(idx[0], call)
                self.row_state = {}
                self._mark_dirty()
                self._refresh_all(select=idx[0])
            else:
                self._refresh_all(select=self._selected())
            self.status.set(f"Function '{name}' saved. Use it in any workflow: ① (Function)  ② Call: {name}.")

        row = ttk.Frame(frm)
        row.grid(row=6, column=0, columnspan=2, sticky="e")
        ttk.Button(row, text="Save function", command=ok).pack(side="right")
        ttk.Button(row, text="Cancel", command=dlg.destroy).pack(side="right", padx=6)
        dlg.bind("<Return>", lambda e: ok() if e.widget is not ptxt else None)

    def function_library(self):
        lib = functions.library()
        dlg = tk.Toplevel(self.root)
        dlg.title(f"Function library — {functions.functions_dir()}")
        dlg.transient(self.root)
        dlg.geometry("1050x500")
        panes = ttk.PanedWindow(dlg, orient="horizontal")
        panes.pack(fill="both", expand=True, padx=8, pady=8)
        lst = tk.Listbox(panes, exportselection=False, font=FONT)
        panes.add(lst, weight=1)
        detail = tk.Text(panes, wrap="word", font=("Consolas", 9), state="disabled")
        panes.add(detail, weight=3)
        names = sorted(lib)
        for n in names:
            lst.insert("end", n)

        def current():
            sel = lst.curselection()
            return lib[names[sel[0]]] if sel else None

        def show(_e=None):
            fn = current()
            detail.configure(state="normal")
            detail.delete("1.0", "end")
            if fn is not None:
                detail.insert("end", f"{fn.name}\n{fn.description}\n\nFile: {fn.path}\n\nParameters:\n" +
                              ("".join(f"  {k} = {v!r}\n" for k, v in fn.variables.items()) or "  (none)\n") +
                              "\nSteps:\n" + "".join(f"  {i}. {s.sentence()}\n" for i, s in enumerate(fn.steps, 1)))
            detail.configure(state="disabled")
        lst.bind("<<ListboxSelect>>", show)
        if names:
            lst.selection_set(0)
            show()
        else:
            detail.configure(state="normal")
            detail.insert("end", "No functions yet.\n\nSelect some steps in a workflow (Shift/Ctrl+click) and click "
                                 "'ƒ Save as function…'.")
            detail.configure(state="disabled")

        def insert_call():
            fn = current()
            if fn is not None:
                dlg.destroy()
                self.add_step(Step(FUNC, FUNC_PREFIX + fn.name, value=functions.format_args(fn.variables)))

        def insert_copy():
            fn = current()
            if fn is None:
                return
            dlg.destroy()
            self._insert_copy(fn, {}, self._selected())

        def edit():
            fn = current()
            if fn is not None:
                dlg.destroy()
                self.open_function(fn)

        def delete():
            fn = current()
            if fn is not None and messagebox.askyesno(
                    "Delete function", f"Delete {fn.name!r} ({fn.path})?\nWorkflows that call it will stop working.",
                    parent=dlg):
                Path(fn.path).unlink()
                dlg.destroy()
                self._refresh_all(select=self._selected())
                self.function_library()

        row = ttk.Frame(dlg, padding=(8, 0, 8, 8))
        row.pack(fill="x", side="bottom", before=panes)  # keep the buttons visible
        for text, cmd in (("Insert call", insert_call), ("Insert a copy of its steps", insert_copy),
                          ("Open for editing", edit), ("Delete", delete),
                          ("Open folder", self.open_functions_folder)):
            ttk.Button(row, text=text, command=cmd).pack(side="left", padx=2)
        ttk.Button(row, text="Close", command=dlg.destroy).pack(side="right")
        ttk.Label(row, style="Hint.TLabel", text="A call stays linked to the function; a copy does not.").pack(
            side="left", padx=10)
        lst.bind("<Double-1>", lambda e: insert_call())

    def _insert_copy(self, fn, args: dict, after: int | None, replace: int | None = None):
        """Insert the function's steps (parameters first, as Set value steps) and its objects."""
        call = Step(FUNC, FUNC_PREFIX + fn.name, value=functions.format_args(args))
        try:
            steps, objects = functions.inline([call])
        except Exception as e:
            return messagebox.showerror("Functions", str(e))
        for k, v in objects.items():
            self.wf.objects.setdefault(k, v)
        pos = replace if replace is not None else (len(self.wf.steps) if after is None else after + 1)
        if replace is not None:
            del self.wf.steps[replace]
        self.wf.steps[pos:pos] = steps
        self.row_state = {}
        self._mark_dirty()
        self._refresh_all(select=pos)
        self.log(f"Inserted a copy of the {len(steps)} steps of '{fn.name}'.", "info")

    def unpack_call(self):
        i = self._selected()
        if i is None or self.wf.steps[i].object != FUNC:
            return messagebox.showinfo("Functions", "Select a step that calls a function.")
        s = self.wf.steps[i]
        fn = functions.get(s.action[len(FUNC_PREFIX):])
        if fn is None:
            return messagebox.showerror("Functions", f"Function {s.action[len(FUNC_PREFIX):]!r} not found.")
        self._insert_copy(fn, functions.parse_args(s.value), None, replace=i)

    def open_called_function(self):
        i = self._selected()
        if i is not None and self.wf.steps[i].object == FUNC:
            fn = functions.get(self.wf.steps[i].action[len(FUNC_PREFIX):])
            if fn is None:
                return messagebox.showerror("Functions", "That function is not in the library.")
            self.open_function(fn)

    def open_function(self, fn):
        if self._running() or not self._confirm_discard():
            return
        back = self.wf.path if self.wf.kind == "workflow" else self.back_path
        self.load(fn.path)
        self.back_path = back
        self._title()
        self.status.set(f"Editing function '{fn.name}'. ⚙ Variables = its parameters. Save, then '◀ Back'.")

    def go_back(self):
        if self.back_path and not self._running() and self._confirm_discard():
            path, self.back_path = self.back_path, None
            self.load(path)

    def open_functions_folder(self):
        import os
        d = functions.functions_dir()
        d.mkdir(parents=True, exist_ok=True)
        os.startfile(d)

    # ---- variables tab ----------------------------------------------------------

    def _ask_variable_name(self) -> str | None:
        while True:
            name = simpledialog.askstring("New variable", "Name of the variable (letters, digits, _), e.g. status:",
                                          parent=self.root)
            if name is None:
                return None
            name = name.strip().strip("${}")
            if VAR_RE.match(var_object(name)):
                return name
            messagebox.showerror("New variable", f"{name!r} is not a valid name.", parent=self.root)

    def reset_vars(self):
        self.live_vars = dict(self.wf.variables)
        self.var_source = {k: "start" for k in self.wf.variables}
        self._refresh_vars()

    def _refresh_vars(self, highlight: str | None = None):
        if not hasattr(self, "var_tree"):
            return
        self.var_tree.delete(*self.var_tree.get_children())
        names = list(dict.fromkeys(self.wf.variable_names() + list(self.live_vars)))
        for n in names:
            value = self.live_vars.get(n)
            self.var_tree.insert("", "end", iid=n, values=(
                f"${{{n}}}", "(not set yet)" if value is None else value, self.var_source.get(n, "")))
        if highlight and self.var_tree.exists(highlight):
            self.var_tree.selection_set(highlight)
            self.var_tree.see(highlight)

    def _var_double_click(self, _evt):
        """Double-click a variable: add a step that checks it, below the selected step."""
        sel = self.var_tree.selection()
        if sel:
            self.add_step(Step(object=var_object(sel[0]), action="Check value", op="equals",
                               value=self.live_vars.get(sel[0], "")))

    # ---- log ----------------------------------------------------------------------

    def clear_log(self):
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

    def copy_log(self):
        self.root.clipboard_clear()
        self.root.clipboard_append(self.log_text.get("1.0", "end"))
        self.status.set("Log copied to the clipboard.")

    def save_log(self):
        p = filedialog.asksaveasfilename(parent=self.root, defaultextension=".log", initialfile="designer.log",
                                         initialdir=getattr(self, "last_artifacts", None) or WORKFLOW_DIR,
                                         title="Save log", filetypes=[("Log", "*.log"), ("Text", "*.txt")])
        if p:
            Path(p).write_text(self.log_text.get("1.0", "end"), encoding="utf-8")
            self.status.set(f"Log saved to {p}")

    def log(self, text: str, tag: str | None = None):
        self.log_text.configure(state="normal")
        self.log_text.insert("end", time.strftime("%H:%M:%S  ") + text + "\n", (tag,) if tag else ())
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def show_help(self):
        messagebox.showinfo("How to use", __doc__)

    def quit(self):
        if self._running():
            if not messagebox.askyesno("Quit", "A run is in progress. Stop it and quit?"):
                return
            self.stop_event.set()
        if self._confirm_discard():
            self.picker.cancel()
            self.recorder.stop()
            self.root.destroy()

    def mainloop(self):
        self.root.mainloop()


def main(path=None, cfg=None):
    Designer(path, cfg).mainloop()
