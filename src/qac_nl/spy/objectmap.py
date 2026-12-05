"""Object Map: symbolic names -> real names, stored as JSON (like Squish's names.py / objects.map)."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[3]


def default_path() -> Path:
    return Path(os.environ.get("QAC_NL_OBJECT_MAP", PROJECT_ROOT / "objects.json"))


def _slug(text: str, limit: int = 40) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "_", text).strip("_")
    return s[:limit].rstrip("_")


def suggest_name(rn: dict, props: dict | None = None) -> str:
    """Squish-style symbolic name: <window>.<object>_<Type>, e.g. MainWindow.Open_Project_Button."""
    win = rn.get("window", {})
    wpart = (_slug((win.get("class_name") or "").rsplit("::", 1)[-1]) or _slug(win.get("auto_id", ""))
             or _slug(win.get("title", "")) or "Window")
    if set(rn) == {"window"}:
        return wpart
    # First label that slugs to something readable: a symbol-only caption like ">" falls through to the id.
    labels = [rn.get("title"), (props or {}).get("name"), (rn.get("auto_id") or "").rsplit(".", 1)[-1]]
    label = next((_slug(l) for l in labels if l and _slug(l)), "object")
    name = f"{wpart}.{label}_{rn.get('control_type', 'Control')}"
    if "found_index" in rn:
        name += f"_{rn['found_index']}"
    return name


class ObjectMap:
    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else default_path()
        self.objects: dict[str, dict] = {}
        if self.path.exists():
            self.objects = json.loads(self.path.read_text(encoding="utf-8") or "{}")

    def names(self) -> list[str]:
        return sorted(self.objects)

    def get(self, name: str) -> dict:
        if name not in self.objects:
            raise KeyError(f"no object named {name!r} in {self.path}")
        return self.objects[name]

    def add(self, name: str, rn: dict, overwrite: bool = False) -> str:
        """Add rn under name; if the name is taken by a different real name, suffix _2, _3, ..."""
        for existing, value in self.objects.items():
            if value == rn and not overwrite:
                return existing  # already mapped
        final, n = name, 2
        while final in self.objects and not overwrite and self.objects[final] != rn:
            final, n = f"{name}_{n}", n + 1
        self.objects[final] = rn
        return final

    def remove(self, name: str) -> None:
        self.objects.pop(name, None)

    def rename(self, old: str, new: str) -> None:
        if new in self.objects:
            raise KeyError(f"{new!r} already exists")
        self.objects[new] = self.objects.pop(old)

    def save(self) -> Path:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(dict(sorted(self.objects.items())), indent=2), encoding="utf-8")
        return self.path

    def resolve(self, name: str):
        from .core import resolve
        return resolve(self.get(name))
