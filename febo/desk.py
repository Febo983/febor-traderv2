"""El desk: los agentes del método FEBO trabajando en cadena sobre cada vela de 15M cerrada.

Analista   -> busca el setup (1D/4H sesgo, 1H zona, 15M confirmación) y le pone grade.
Risk       -> decide si se puede operar y con qué tamaño (grade, pérdida diaria, drawdown, vencimientos).
Trader     -> coloca la orden de papel y gestiona la posición (BE, TP1 parcial, invalidación).
Chief      -> alertas A/A+, journal y briefs.

El mismo código corre en vivo (datos de Binance) y en el backtest (reloj simulado).
"""

from __future__ import annotations

from datetime import datetime, timezone

from . import report, smc
from .analyst import analyze
from .broker import PaperFutures
from .config import Settings
from .data import TF_MS
from .state import Blackboard, iso


class Desk:
    def __init__(self, s: Settings, market, board: Blackboard | None = None, quiet: bool = False,
                 send_alerts: bool = True):
        self.s, self.m = s, market
        self.board = board or Blackboard(s.home)
        self.broker = PaperFutures(self.board, s)
        self.quiet, self.send_alerts = quiet, send_alerts
        self.mem = self.board.read("desk", {}) or {"last_t": None, "seen": [], "day": None, "day_start": None,
                                                   "day_trades": 0, "last_setup": None, "context": {}}
        self._curve: list = self.board.read("equity", []) or []

    def say(self, msg: str) -> None:
        if not self.quiet:
            print(msg)

    # ------------------------------------------------------------ ciclo principal
    def step(self, now: datetime | None = None) -> dict:
        now = now or datetime.now(timezone.utc)
        self.m.refresh(now)
        c15 = self.m.candles("15m")
        if not c15:
            return {"status": "sin datos"}
        last_t = self.mem["last_t"]
        new = [c for c in c15 if last_t is None or c.t > last_t]
        if last_t is None:
            new = new[-1:]  # primer arranque: no reprocesar el pasado
        prev = datetime.fromtimestamp((last_t + TF_MS["15m"]) / 1000, timezone.utc) if last_t else now
        for c in new:
            end = datetime.fromtimestamp((c.t + TF_MS["15m"]) / 1000, timezone.utc)
            for msg in self.broker.on_candle(c, self.m.funding_due(prev, end)):
                self._log("trader", msg, end)
            prev = end
            self.mem["last_t"] = c.t
            self._curve.append([c.t + TF_MS["15m"], round(self.broker.mark(c.c), 2)])
        if new:
            self.board.write("equity", self._curve[-3000:])
        out = self._analyze_and_trade(now)
        self.board.write("desk", self.mem)
        return out

    def _log(self, agent: str, msg: str, at: datetime) -> None:
        self.board.event(agent, "info", msg, at=at)
        if msg.startswith(("TP", "SL", "BE", "Invalidación")):
            rows = self.board.journal_rows()
            if rows:
                self.say(report.trade_log(rows[-1]))
        self.say(f"[{at.astimezone(smc.ART):%d/%m %H:%M}] {msg}")

    def _analyze_and_trade(self, now: datetime) -> dict:
        res = analyze(self.m, self.s)
        ctx = res.get("context", {})
        self.mem["context"] = ctx
        self.board.write("analysis", res)
        self.board.heartbeat("analista", "ok", res.get("reason") or res["setup"]["id"], at=now)
        su = res.get("setup")
        if not su or su["id"] in self.mem["seen"] or su["age_15m"] > 2:
            return res
        self.mem["seen"] = (self.mem["seen"] + [su["id"]])[-200:]
        self.mem["last_setup"] = su
        rows = self.board.journal_rows()
        box = report.setup_box(su, report.probability(rows, su["grade"]))
        self.board.event("analista", "setup", f"{su['direction']} {su['grade']} RR {su['rr']}", at=now, setup=su)
        self.say(box)
        if su["grade_n"] >= 2 and su["tradeable"]:
            self._alert(su, now)
        ok, why, qty = self.risk_check(su, now)
        self.board.event("risk", "ok" if ok else "veto", why, at=now)
        if ok:
            o = self.broker.place(su, qty, int(now.timestamp() * 1000))
            self.mem["day_trades"] += 1
            self.say(f"ORDEN #{o['n']}: {su['direction']} límite {qty:.4f} @ {su['entry']:,.2f} · {why}")
        else:
            self.say(f"Sin orden: {why}")
        return res

    # ------------------------------------------------------------ risk officer
    def risk_check(self, su: dict, now: datetime) -> tuple[bool, str, float]:
        r, acct = self.s.risk, self.broker.acct
        day = now.astimezone(smc.ART).date().isoformat()
        if self.mem["day"] != day:
            self.mem.update(day=day, day_start=acct["equity"], day_trades=0)
        if self.board.killed():
            return False, f"kill switch: {self.board.killed()}", 0
        dd = (1 - acct["equity"] / acct["peak"]) * 100
        if dd >= r.max_drawdown_pct:
            self.board.kill(f"drawdown {dd:.1f}% >= {r.max_drawdown_pct}%")
            return False, "drawdown máximo: kill switch activado", 0
        if acct["equity"] <= self.mem["day_start"] * (1 - r.daily_loss_pct / 100):
            return False, f"pérdida diaria >= {r.daily_loss_pct}%: sin entradas hasta mañana", 0
        if self.broker.busy:
            return False, "ya hay una posición u orden abierta", 0
        if self.mem["day_trades"] >= r.max_trades_per_day:
            return False, f"máximo {r.max_trades_per_day} trades por día", 0
        if not su["tradeable"]:
            return False, f"RR {su['rr']} por debajo del mínimo", 0
        mult = {"A+": r.size_a_plus, "A": r.size_a, "B": r.size_b}.get(su["grade"], 0.0)
        if mult <= 0:
            return False, f"grade {su['grade']}: no se opera", 0
        if r.options_expiry_guard and smc.options_eve(now) and su["grade"] != "A+":
            return False, "víspera de vencimiento de opciones: solo A+", 0
        risk_usd = acct["equity"] * r.risk_pct / 100 * mult
        qty = risk_usd / abs(su["entry"] - su["sl"])
        cap = acct["equity"] * r.max_leverage / su["entry"]
        lev_note = ""
        if qty > cap:
            qty, lev_note = cap, f" (recortado a {r.max_leverage:.0f}x)"
        return True, f"riesgo ${risk_usd:,.0f} ({r.risk_pct * mult:.2f}%){lev_note}", qty

    # ------------------------------------------------------------ chief
    def _alert(self, su: dict, now: datetime) -> None:
        subj, body = report.alert_email(su, f"{now.astimezone(smc.ART):%d/%m/%Y %H:%M}")
        name = f"{now:%Y%m%d-%H%M}-{su['id']}.txt"
        (self.board.alerts_dir / name).write_text(subj + "\n\n" + body)
        if self.send_alerts:
            try:
                res = report.send_email(self.s.alerts.email_to, self.s.alerts.smtp_host, self.s.alerts.smtp_port,
                                        subj, body)
            except Exception as e:  # noqa: BLE001 - un email fallido no frena el desk
                res = f"falló el email: {e}"
            self.board.event("chief", "alert", res, at=now)

    def brief(self, now: datetime | None = None) -> str:
        now = now or datetime.now(timezone.utc)
        return report.brief(self.mem.get("context") or {}, self.broker.acct, self.mem.get("last_setup"),
                            self.s.macro, self.board.journal_rows(), self.board.killed(), now)

    def status(self) -> dict:
        return {"at": iso(), "account": self.broker.acct, "context": self.mem.get("context"),
                "heartbeats": self.board.read("heartbeats"), "killed": self.board.killed()}
