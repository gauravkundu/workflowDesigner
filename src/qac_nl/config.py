from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Config:
    qagui: str
    startup_timeout: int
    llm_host: str
    llm_model: str
    llm_temperature: float
    llm_max_repairs: int
    llm_timeout: int
    artifacts_dir: Path
    plans_dir: Path

    @classmethod
    def load(cls, path: str | Path = "config.toml") -> "Config":
        path = Path(path)
        data = tomllib.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        base = path.parent.resolve()
        qac, llm, run = data.get("qac", {}), data.get("llm", {}), data.get("run", {})
        return cls(
            qagui=qac.get("qagui", r"C:\Perforce\QAC-2026.4\common\bin\qagui.exe"),
            startup_timeout=int(qac.get("startup_timeout", 60)),
            llm_host=llm.get("host", "http://127.0.0.1:11434"),
            llm_model=llm.get("model", "qwen3:8b"),
            llm_temperature=float(llm.get("temperature", 0.0)),
            llm_max_repairs=int(llm.get("max_repairs", 2)),
            llm_timeout=int(llm.get("timeout", 300)),
            artifacts_dir=base / run.get("artifacts_dir", "artifacts"),
            plans_dir=base / run.get("plans_dir", "plans"),
        )
