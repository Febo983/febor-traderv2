"""El pizarrón compartido que leen y escriben todos los agentes.

Archivos JSON planos en una carpeta (`.desk/` por defecto), escritos de forma atómica, para poder abrir
cualquiera y ver qué decidió cada agente y por qué. El journal es un CSV que solo se agrega.

Adaptado de grok-bot-trader (MIT, ver LICENSE.grok-bot-trader).
"""

from __future__ import annotations

import csv
import json
import os
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

JOURNAL_FIELDS = [
    "id", "fecha", "activo", "direccion", "grade", "entrada", "sl", "tp1", "tp2", "rr",
    "resultado_pct", "pnl_usd", "cierre", "observaciones",
]
_lock = threading.RLock()


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime | None = None) -> str:
    return (dt or now_utc()).isoformat(timespec="seconds")


class Blackboard:
    def __init__(self, home: str | Path):
        self.home = Path(home)
        self.state_dir = self.home / "state"
        self.logs_dir = self.home / "logs"
        self.alerts_dir = self.home / "alerts"
        for d in (self.state_dir, self.logs_dir, self.alerts_dir):
            d.mkdir(parents=True, exist_ok=True)

    # ---------- documentos JSON ----------
    def path(self, name: str) -> Path:
        return self.state_dir / f"{name}.json"

    def read(self, name: str, default: Any = None) -> Any:
        p = self.path(name)
        with _lock:
            if not p.exists():
                return default
            try:
                return json.loads(p.read_text())
            except json.JSONDecodeError:
                return default

    def write(self, name: str, data: Any) -> Path:
        p = self.path(name)
        with _lock:
            fd, tmp = tempfile.mkstemp(dir=self.state_dir, prefix=f".{name}.", suffix=".tmp")
            with os.fdopen(fd, "w") as f:
                json.dump(data, f, indent=2, default=str, ensure_ascii=False)
            os.replace(tmp, p)
        return p

    # ---------- latidos y eventos ----------
    def heartbeat(self, agent: str, status: str, summary: str, at: datetime | None = None) -> None:
        with _lock:
            beats = self.read("heartbeats", {}) or {}
            beats[agent] = {"at": iso(at), "status": status, "summary": summary}
            self.write("heartbeats", beats)

    def event(self, agent: str, kind: str, message: str, at: datetime | None = None, **data: Any) -> None:
        line = json.dumps({"at": iso(at), "agent": agent, "kind": kind, "message": message, **data},
                          default=str, ensure_ascii=False)
        with _lock, open(self.logs_dir / "events.jsonl", "a") as f:
            f.write(line + "\n")

    def events(self, limit: int = 50) -> list[dict]:
        p = self.logs_dir / "events.jsonl"
        if not p.exists():
            return []
        lines = p.read_text().splitlines()[-limit:]
        return [json.loads(x) for x in lines if x.strip()]

    # ---------- journal ----------
    @property
    def journal_path(self) -> Path:
        return self.home / "journal.csv"

    def journal(self, row: dict) -> None:
        with _lock:
            new = not self.journal_path.exists()
            with open(self.journal_path, "a", newline="") as f:
                w = csv.DictWriter(f, fieldnames=JOURNAL_FIELDS, extrasaction="ignore")
                if new:
                    w.writeheader()
                w.writerow(row)

    def journal_rows(self) -> list[dict]:
        if not self.journal_path.exists():
            return []
        with open(self.journal_path, newline="") as f:
            return list(csv.DictReader(f))

    # ---------- kill switch ----------
    @property
    def kill_path(self) -> Path:
        return self.state_dir / "KILL"

    def killed(self) -> str | None:
        if not self.kill_path.exists():
            return None
        return self.kill_path.read_text().strip() or "kill switch activado"

    def kill(self, reason: str) -> None:
        self.kill_path.write_text(f"{iso()} {reason}")

    def resume(self) -> None:
        if self.kill_path.exists():
            self.kill_path.unlink()
