"""QAC Object Spy: a Squish-style object picker for Windows desktop apps.

Pick:   click "Pick", hover any control (red outline follows the cursor),
        press Ctrl to capture it, Esc to cancel.
Then:   inspect properties and the window hierarchy, check the generated
        real name (Verify = resolves live and must match exactly one control),
        and add it to the Object Map under a symbolic name.
"""
from __future__ import annotations

import json
import tkinter as tk
from tkinter import messagebox, ttk

from . import core
from .objectmap import ObjectMap, suggest_name
from .picker import Overlay, Picker

PICK_DELAY_S = 3


class SpyApp:
    def __init__(self, objmap: ObjectMap):
        core.enable_dpi_awareness()
        core.ensure_uia()
        self.objmap = objmap
        self.root = tk.Tk()
        self.root.title("QAC Object Spy")
        self.root.geometry("1280x760")
        self.overlay = Overlay(self.root)
        self.picker = Picker(self.root, self.overlay, self._on_pick, self._on_hover, self._on_pick_cancel)
        self.current = None  # element shown in the Properties tab
        self.node_info: dict[str, object] = {}
        self.loaded: set[str] = set()
        self._build()

    # ---- layout ------------------------------------------------------------

    def _build(self):
        bar = ttk.Frame(self.root, padding=6)
        bar.pack(fill="x")
        self.pick_btn = ttk.Button(bar, text="Pick  (hover, Ctrl = capture, Esc = cancel)", command=self.pick)
        self.pick_btn.pack(side="left")
        ttk.Button(bar, text=f"Pick in {PICK_DELAY_S}s  (menus, drop-downs)",
                   command=lambda: self.pick(PICK_DELAY_S)).pack(side="left", padx=(6, 0))
        self.topmost = tk.BooleanVar(value=True)
        ttk.Checkbutton(bar, text="Keep on top", variable=self.topmost,
                        command=lambda: self.root.attributes("-topmost", self.topmost.get())).pack(side="left", padx=12)
        self.root.attributes("-topmost", True)
        self.status = tk.StringVar(value="Click Pick, hover over a control in any application, press Ctrl to capture. "
                                             "For menu items use 'Pick in 3s' (a key press closes menus).")
        ttk.Label(bar, textvariable=self.status, foreground="#444").pack(side="left", padx=8)

        panes = ttk.PanedWindow(self.root, orient="horizontal")
        panes.pack(fill="both", expand=True, padx=6, pady=(0, 6))

        left = ttk.Frame(panes)
        ttk.Label(left, text="Hierarchy (window of the captured object)").pack(anchor="w")
        self.tree = ttk.Treeview(left, show="tree", selectmode="browse")
        sb = ttk.Scrollbar(left, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.tree.pack(fill="both", expand=True)
        self.tree.bind("<<TreeviewOpen>>", self._on_open)
        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        panes.add(left, weight=2)

        nb = ttk.Notebook(panes)
        panes.add(nb, weight=3)
        nb.add(self._build_props(nb), text="Properties")
        nb.add(self._build_map(nb), text="Object Map")

    def _build_props(self, parent):
        f = ttk.Frame(parent, padding=6)
        self.props = ttk.Treeview(f, columns=("value",), height=14)
        self.props.heading("#0", text="Property")
        self.props.heading("value", text="Value")
        self.props.column("#0", width=150, stretch=False)
        self.props.pack(fill="x")

        ttk.Label(f, text="Real name (JSON; edit, then Verify)").pack(anchor="w", pady=(8, 0))
        self.rn_text = tk.Text(f, height=7, font=("Consolas", 9), wrap="word")
        self.rn_text.pack(fill="x")
        ttk.Label(f, text="pywinauto").pack(anchor="w", pady=(8, 0))
        self.code_text = tk.Text(f, height=3, font=("Consolas", 9), wrap="word")
        self.code_text.pack(fill="x")

        row = ttk.Frame(f)
        row.pack(fill="x", pady=8)
        ttk.Label(row, text="Symbolic name:").pack(side="left")
        self.sym = tk.StringVar()
        ttk.Entry(row, textvariable=self.sym, width=46).pack(side="left", padx=6)
        ttk.Button(row, text="Add to Object Map", command=self.add_to_map).pack(side="left")

        row2 = ttk.Frame(f)
        row2.pack(fill="x")
        ttk.Button(row2, text="Highlight", command=self.highlight_current).pack(side="left")
        ttk.Button(row2, text="Verify real name", command=self.verify_current).pack(side="left", padx=6)
        ttk.Button(row2, text="Copy pywinauto", command=lambda: self._copy(self.code_text.get("1.0", "end").strip())).pack(side="left")
        ttk.Button(row2, text="Copy real name", command=lambda: self._copy(self.rn_text.get("1.0", "end").strip())).pack(side="left", padx=6)
        return f

    def _build_map(self, parent):
        f = ttk.Frame(parent, padding=6)
        ttk.Label(f, text=f"File: {self.objmap.path}").pack(anchor="w")
        self.map_list = tk.Listbox(f, height=16, font=("Consolas", 9), exportselection=False)
        self.map_list.pack(fill="both", expand=True, pady=4)
        self.map_list.bind("<<ListboxSelect>>", self._on_map_select)
        self.map_detail = tk.Text(f, height=8, font=("Consolas", 9), wrap="word")
        self.map_detail.pack(fill="x")
        row = ttk.Frame(f)
        row.pack(fill="x", pady=6)
        ttk.Button(row, text="Highlight", command=self.map_highlight).pack(side="left")
        ttk.Button(row, text="Verify all", command=self.map_verify_all).pack(side="left", padx=6)
        ttk.Button(row, text="Delete", command=self.map_delete).pack(side="left")
        self._refresh_map()
        return f

    # ---- picking -----------------------------------------------------------

    def pick(self, delay: float | None = None):
        if self.picker.active:
            return self.picker.cancel()
        if delay:
            self.pick_btn.configure(text="Picking... (Esc = cancel)")
            self.status.set(f"Open the menu or list and hover over the item: captured in {delay:g} s, no key needed.")
        else:
            self.pick_btn.configure(text="Picking... (Ctrl = capture, Esc = cancel)")
        self.picker.start(delay)

    def _on_hover(self, el, x, y):
        self.status.set(f"Hovering: {core.describe(el)}   ({x}, {y})")

    def _on_pick_cancel(self):
        self.pick_btn.configure(text="Pick  (hover, Ctrl = capture, Esc = cancel)")
        self.status.set("Pick cancelled.")

    def _on_pick(self, el):
        self.pick_btn.configure(text="Pick  (hover, Ctrl = capture, Esc = cancel)")
        self.capture(el)

    def capture(self, el):
        self.status.set(f"Captured {core.describe(el)}; building hierarchy and real name...")
        self.root.update_idletasks()
        self._load_hierarchy(el)
        self.show_element(el)
        self.overlay.show(el.rectangle, ms=1500)

    # ---- hierarchy -----------------------------------------------------------

    def _label(self, info) -> str:
        try:
            name = (info.name or "").replace("\n", " ")[:50]
            aid = (info.automation_id or "").rsplit(".", 1)[-1][:40]
            s = f"{info.control_type}"
            if name:
                s += f'  "{name}"'
            if aid:
                s += f"  #{aid}"
            return s
        except Exception:
            return "<element gone>"

    def _insert(self, parent_iid: str, info) -> str:
        iid = self.tree.insert(parent_iid, "end", text=self._label(info))
        self.node_info[iid] = info
        try:
            if info.children():
                self.tree.insert(iid, "end", text="...")  # placeholder for lazy load
        except Exception:
            pass
        return iid

    def _ensure_children(self, iid: str):
        if iid in self.loaded:
            return
        self.loaded.add(iid)
        for c in self.tree.get_children(iid):
            if c not in self.node_info:
                self.tree.delete(c)
        try:
            for child in self.node_info[iid].children():
                self._insert(iid, child)
        except Exception as e:
            self.tree.insert(iid, "end", text=f"<error: {e}>")

    def _on_open(self, _evt):
        self._ensure_children(self.tree.focus())

    def _load_hierarchy(self, el):
        self.tree.delete(*self.tree.get_children(""))
        self.node_info.clear()
        self.loaded.clear()
        chain = core.ancestors(el)
        iid = self._insert("", chain[0])
        for anc in chain[1:]:
            self._ensure_children(iid)
            self.tree.item(iid, open=True)
            nxt = next((c for c in self.tree.get_children(iid) if core.same(self.node_info.get(c), anc)), None)
            if nxt is None:
                break
            iid = nxt
        self._suppress_select = True
        self.tree.selection_set(iid)
        self.tree.see(iid)

    def _on_select(self, _evt):
        if getattr(self, "_suppress_select", False):
            self._suppress_select = False
            return
        sel = self.tree.selection()
        if sel and sel[0] in self.node_info:
            info = self.node_info[sel[0]]
            self.show_element(info)
            try:
                self.overlay.show(info.rectangle, ms=1200)
            except Exception:
                pass

    # ---- properties / real name ------------------------------------------------

    def show_element(self, info):
        self.current = info
        self.props.delete(*self.props.get_children(""))
        props = core.properties(info)
        for k, v in props.items():
            self.props.insert("", "end", text=k, values=(str(v),))
        self._set_text(self.rn_text, "")
        self._set_text(self.code_text, "")
        try:
            rn = core.real_name(info)
        except Exception as e:
            self.status.set(f"No real name: {e}")
            self.sym.set("")
            return
        self._set_text(self.rn_text, json.dumps(rn, indent=2))
        self._set_text(self.code_text, core.pywinauto_code(rn))
        self.sym.set(suggest_name(rn, props))
        uniq = "found_index (position-based, less stable)" if "found_index" in rn else "unique"
        self.status.set(f"{core.describe(info)}: real name is {uniq}.")

    def _current_rn(self) -> dict | None:
        try:
            return json.loads(self.rn_text.get("1.0", "end"))
        except json.JSONDecodeError as e:
            messagebox.showerror("Real name", f"Not valid JSON: {e}")
            return None

    def highlight_current(self):
        if self.current is not None:
            self.overlay.show(self.current.rectangle, ms=1500)

    def verify_current(self):
        rn = self._current_rn()
        if rn is None:
            return
        try:
            el = core.resolve(rn)
        except core.ResolveError as e:
            self.status.set(f"Verify FAILED: {e}")
            return
        self.overlay.show(el.rectangle, ms=1500)
        match = "the captured object" if core.same(el, self.current) else "a DIFFERENT object"
        self.status.set(f"Verify OK: exactly one match, {core.describe(el)} ({match}).")

    def add_to_map(self):
        rn = self._current_rn()
        name = self.sym.get().strip()
        if rn is None or not name:
            return
        final = self.objmap.add(name, rn)
        self.objmap.save()
        self._refresh_map(select=final)
        self.status.set(f"Saved as {final} in {self.objmap.path.name}.")

    # ---- object map tab ------------------------------------------------------------

    def _refresh_map(self, select: str | None = None, marks: dict | None = None):
        self.map_list.delete(0, "end")
        for n in self.objmap.names():
            mark = (marks or {}).get(n, "")
            self.map_list.insert("end", f"{mark}{n}")
            if n == select:
                self.map_list.selection_set("end")

    def _selected_map_name(self) -> str | None:
        sel = self.map_list.curselection()
        if not sel:
            return None
        return self.map_list.get(sel[0]).lstrip("âœ“âœ— ").strip()

    def _on_map_select(self, _evt):
        n = self._selected_map_name()
        if n:
            self._set_text(self.map_detail, json.dumps(self.objmap.get(n), indent=2))

    def map_highlight(self):
        n = self._selected_map_name()
        if not n:
            return
        try:
            self.overlay.show(self.objmap.resolve(n).rectangle, ms=1500)
            self.status.set(f"{n}: found.")
        except core.ResolveError as e:
            self.status.set(f"{n}: {e}")

    def map_verify_all(self):
        marks, ok = {}, 0
        for n in self.objmap.names():
            try:
                self.objmap.resolve(n)
                marks[n], ok = "âœ“ ", ok + 1
            except Exception:
                marks[n] = "âœ— "
        self._refresh_map(marks=marks)
        self.status.set(f"Object Map: {ok}/{len(marks)} objects found on screen now.")

    def map_delete(self):
        n = self._selected_map_name()
        if n and messagebox.askyesno("Object Map", f"Delete {n}?"):
            self.objmap.remove(n)
            self.objmap.save()
            self._refresh_map()
            self._set_text(self.map_detail, "")

    # ---- misc --------------------------------------------------------------------------

    @staticmethod
    def _set_text(widget: tk.Text, value: str):
        widget.delete("1.0", "end")
        widget.insert("1.0", value)

    def _copy(self, text: str):
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.status.set("Copied to clipboard.")

    def run(self):
        self.root.mainloop()


def main(objmap_path=None):
    SpyApp(ObjectMap(objmap_path)).run()
