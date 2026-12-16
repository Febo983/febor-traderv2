"""Publica un resumen del desk en la rama `estado` del repo, para el widget del celular.

Escribe un solo archivo, `estado.json` (unos pocos KB), en un commit sin historia que reemplaza al anterior
(push forzado a `refs/heads/estado`). No toca la rama `main` ni la carpeta de trabajo.
El widget lo lee de raw.githubusercontent.com. Ojo: si el repo es público, este estado también.
"""

from __future__ import annotations

import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from .state import Blackboard, iso

BRANCH = "estado"


def snapshot(board: Blackboard, symbol: str, source: str = "live") -> dict:
    desk = board.read("desk", {}) or {}
    acct = board.read("account") or {}
    ctx = desk.get("context") or {}
    curve = board.read("equity", []) or []
    step = max(1, len(curve) // 60)
    pts = curve[::step][-60:]
    if curve and (not pts or pts[-1] != curve[-1]):
        pts.append(curve[-1])
    rows = board.journal_rows()
    su = desk.get("last_setup")
    p, o = acct.get("position"), acct.get("order")
    eq = curve[-1][1] if curve else acct.get("equity")
    keep = ("id", "direction", "grade", "entry", "sl", "tp1", "tp2", "rr", "at", "zone", "confirmation",
            "killzone", "funding_label", "smt", "downgrades", "tradeable", "invalidation")
    return {
        "v": 1, "source": source, "symbol": symbol, "updated": iso(),
        "price": ctx.get("price"), "d1": ctx.get("d1"), "h4": ctx.get("h4"), "aligned": ctx.get("aligned"),
        "range": ctx.get("range"), "range_pos": ctx.get("range_pos"), "funding": ctx.get("funding"),
        "smt_note": ctx.get("smt_note"),
        "equity": round(eq, 2) if eq is not None else None, "start": acct.get("start"), "peak": acct.get("peak"),
        "curve": [[t, v] for t, v in pts],
        "trades": len(rows), "wins": sum(1 for r in rows if float(r["pnl_usd"]) > 0),
        "setup": {k: su[k] for k in keep if k in su} if su else None,
        "position": {k: p[k] for k in ("n", "direction", "fill", "sl", "tp1", "tp2", "open_qty", "tp1_done", "be",
                                       "grade")} if p else None,
        "order": {k: o[k] for k in ("n", "direction", "entry", "sl", "grade", "expires")} if o else None,
        "journal": [{"fecha": r["fecha"], "dir": r["direccion"], "grade": r["grade"], "res": float(r["resultado_pct"]),
                     "cierre": r["cierre"]} for r in rows[-8:]][::-1],
        "killed": board.killed(),
    }


def _git(repo: Path, *args: str, data: bytes | None = None) -> str:
    r = subprocess.run(["git", "-C", str(repo), *args], input=data, capture_output=True, timeout=120)
    if r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args[:2])}: {r.stderr.decode().strip()[:300]}")
    return r.stdout.decode().strip()


def publish(board: Blackboard, symbol: str, repo: str | Path = ".", remote: str = "origin",
            source: str = "live") -> str:
    """Sube estado.json a la rama `estado` con plomería de git (sin checkout). Devuelve la URL raw."""
    repo = Path(repo).resolve()
    body = json.dumps(snapshot(board, symbol, source), ensure_ascii=False, separators=(",", ":")).encode()
    blob = _git(repo, "hash-object", "-w", "--stdin", data=body)
    tree = _git(repo, "mktree", data=f"100644 blob {blob}\testado.json\n".encode())
    env_msg = f"estado {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC"
    commit = _git(repo, "-c", "user.name=FEBO Trader", "-c", "user.email=febo-trader@users.noreply.github.com",
                  "commit-tree", tree, "-m", env_msg)
    _git(repo, "push", "--force", "--quiet", remote, f"{commit}:refs/heads/{BRANCH}")
    url = _git(repo, "remote", "get-url", remote)
    slug = url.removesuffix(".git").split("github.com")[-1].lstrip("/:")
    return f"https://raw.githubusercontent.com/{slug}/{BRANCH}/estado.json"
