"""Dashboard local: `python3 -m febo dash` y abrí http://localhost:8765

Lee lo que el desk guarda en `.desk/` (cuenta, setups, journal, eventos, curva de capital) y pide las
velas a Binance (cacheadas 60 s). No escribe nada ni opera: es solo para mirar.
"""

from __future__ import annotations

import json
import threading
import time
import webbrowser
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .config import Settings
from .data import LiveMarket
from .state import Blackboard

PAGE = Path(__file__).with_name("dashboard.html")


def make_handler(s: Settings, board: Blackboard, market):
    lock = threading.Lock()
    cache: dict[str, tuple[float, object]] = {}

    def candles(tf: str) -> dict:
        with lock:
            hit = cache.get(tf)
            if hit and time.time() - hit[0] < 60:
                return hit[1]
            try:
                if isinstance(market, LiveMarket):
                    market.refresh()
                rows = [[c.t, c.o, c.h, c.l, c.c] for c in market.candles(tf)][-160:]
                out = {"tf": tf, "candles": rows}
            except Exception as e:  # noqa: BLE001 - sin red el dash igual muestra el resto
                out = {"tf": tf, "candles": [], "error": f"No pude leer Binance: {e}"}
            cache[tf] = (time.time(), out)
            return out

    def state() -> dict:
        desk = board.read("desk", {}) or {}
        return {
            "symbol": s.market.symbol,
            "account": board.read("account"),
            "context": desk.get("context") or {},
            "last_setup": desk.get("last_setup"),
            "analysis": board.read("analysis"),
            "equity": board.read("equity", []) or [],
            "journal": board.journal_rows()[-50:],
            "events": board.events(40),
            "heartbeats": board.read("heartbeats") or {},
            "killed": board.killed(),
            "risk": asdict(s.risk),
            "macro": asdict(s.macro),
        }

    class Handler(BaseHTTPRequestHandler):
        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):  # noqa: N802
            u = urlparse(self.path)
            if u.path in ("/", "/index.html"):
                self._send(200, PAGE.read_bytes(), "text/html; charset=utf-8")
            elif u.path == "/api/state":
                self._send(200, json.dumps(state(), default=str, ensure_ascii=False).encode(), "application/json")
            elif u.path == "/api/candles":
                tf = parse_qs(u.query).get("tf", ["15m"])[0]
                if tf not in ("15m", "1h", "4h"):
                    tf = "15m"
                self._send(200, json.dumps(candles(tf)).encode(), "application/json")
            else:
                self._send(404, b"no encontrado", "text/plain")

        def log_message(self, *a):  # silencio en la terminal
            pass

    return Handler


def serve(s: Settings, market=None, port: int = 8765, open_browser: bool = True, board: Blackboard | None = None):
    board = board or Blackboard(s.home)
    market = market or LiveMarket(s.market.symbol, s.market.smt_symbol)
    srv = ThreadingHTTPServer(("127.0.0.1", port), make_handler(s, board, market))
    url = f"http://localhost:{port}"
    print(f"DASHBOARD FEBO en {url}  (Ctrl+C para cerrar)")
    if open_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return srv
