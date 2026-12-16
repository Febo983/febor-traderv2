"""Broker de papel para futuros perpetuos: largos y cortos, comisiones maker/taker, funding cada 8 h
y la gestión dinámica post-entrada del método FEBO, vela a vela de 15M.

Reglas de gestión (sección 6 del método):
- Precio llega al 50% del recorrido hacia TP2 -> SL a breakeven.
- Toca TP1 -> cierra 50% y SL a la entrada.
- Más de N velas 15M sin avanzar -> aviso (no cierra solo).
- Cierre 15M del otro lado de la zona de entrada -> cierra aunque el SL no haya tocado.
- Si SL y TP caen en la misma vela, se asume que tocó primero el SL (criterio conservador).

No hay ninguna conexión a una cuenta real.
"""

from __future__ import annotations

from datetime import datetime, timezone

from .config import Settings
from .data import TF_MS, Candle
from .state import Blackboard


def _ts(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat(timespec="minutes")


class PaperFutures:
    def __init__(self, board: Blackboard, s: Settings):
        self.board, self.s = board, s
        self.acct = board.read("account") or {
            "equity": s.risk.starting_equity, "start": s.risk.starting_equity, "peak": s.risk.starting_equity,
            "order": None, "position": None, "trades": 0, "seq": 0,
        }

    def save(self) -> None:
        self.board.write("account", self.acct)

    # ------------------------------------------------------------ órdenes
    @property
    def busy(self) -> bool:
        return bool(self.acct["order"] or self.acct["position"])

    def place(self, setup: dict, qty: float, now_ms: int) -> dict:
        self.acct["seq"] += 1
        o = {k: setup[k] for k in ("id", "direction", "side", "entry", "sl", "tp1", "tp2", "rr", "grade",
                                   "entry_zone", "killzone", "funding_label", "smt", "zone", "confirmation")}
        o.update({"n": self.acct["seq"], "qty": qty, "placed": now_ms,
                  "expires": now_ms + self.s.strategy.entry_expiry_15m * TF_MS["15m"]})
        self.acct["order"] = o
        self.save()
        return o

    def cancel(self, why: str, at_ms: int) -> None:
        o = self.acct["order"]
        if o:
            self.board.event("trader", "cancel", f"Orden #{o['n']} cancelada: {why}", at=_dt(at_ms))
        self.acct["order"] = None

    # ------------------------------------------------------------ vela a vela
    def on_candle(self, c: Candle, funding_rate: float | None) -> list[str]:
        """Procesa una vela 15M cerrada. Devuelve mensajes para el journal / alertas."""
        msgs: list[str] = []
        end = c.t + TF_MS["15m"]
        o = self.acct["order"]
        if o:
            side = o["side"]
            touched = c.h >= o["entry"] if side < 0 else c.l <= o["entry"]
            ran = c.l <= o["tp1"] if side < 0 else c.h >= o["tp1"]
            if touched:
                gap = (c.o > o["entry"]) if side < 0 else (c.o < o["entry"])
                price = c.o if gap else o["entry"]
                fee = self._fee(price, o["qty"], maker=not gap)
                self.acct["equity"] -= fee
                p = {**o, "fill": price, "filled": end, "open_qty": o["qty"], "fees": fee, "pnl": -fee,
                     "tp1_done": False, "be": False, "best": price, "sl0": o["sl"], "since_best": 0, "stall_warned": False,
                     "equity_at_entry": self.acct["equity"] + fee}
                self.acct["position"], self.acct["order"] = p, None
                msgs.append(f"ENTRADA #{p['n']} {p['direction']} {o['qty']:.4f} @ {price:,.2f} ({p['grade']})")
                msgs += self._manage(c, end, same_candle=True)
            elif ran:
                self.cancel("el precio llegó al TP1 sin llenar la entrada", end)
            elif end >= o["expires"]:
                self.cancel("venció sin llenarse", end)
        elif self.acct["position"]:
            msgs += self._manage(c, end)
        if funding_rate is not None and self.acct["position"]:
            p = self.acct["position"]
            cost = p["side"] * p["open_qty"] * c.c * funding_rate  # largo paga funding positivo, corto cobra
            p["pnl"] -= cost
            self.acct["equity"] -= cost
        self.acct["peak"] = max(self.acct["peak"], self.acct["equity"])
        self.save()
        return msgs

    def _fee(self, price: float, qty: float, maker: bool) -> float:
        r = self.s.risk.maker_fee_pct if maker else self.s.risk.taker_fee_pct
        return price * qty * r / 100

    def _close(self, qty: float, price: float, maker: bool, why: str, end: int) -> str:
        p = self.acct["position"]
        gross = p["side"] * (price - p["fill"]) * qty
        fee = self._fee(price, qty, maker)
        p["pnl"] += gross - fee
        p["fees"] += fee
        p["open_qty"] -= qty
        self.acct["equity"] += gross - fee
        msg = f"{why} #{p['n']} {qty:.4f} @ {price:,.2f}"
        if p["open_qty"] <= 1e-12:
            self._journal(p, why, end)
            self.acct["position"] = None
            self.acct["trades"] += 1
        return msg

    def _manage(self, c: Candle, end: int, same_candle: bool = False) -> list[str]:
        p, msgs = self.acct["position"], []
        side = p["side"]
        hit_sl = c.h >= p["sl"] if side < 0 else c.l <= p["sl"]
        if hit_sl:
            why = "BE" if p["be"] or p["tp1_done"] else "SL"
            msgs.append(self._close(p["open_qty"], p["sl"], False, why, end))
            return msgs
        if same_candle:  # no sabemos si el TP vino antes o después del llenado: no lo contamos
            return msgs
        if not p["tp1_done"] and (c.l <= p["tp1"] if side < 0 else c.h >= p["tp1"]) and p["tp2"] != p["tp1"]:
            half = p["open_qty"] / 2
            msgs.append(self._close(half, p["tp1"], True, "TP1 parcial (50%)", end))
            p["tp1_done"], p["be"], p["sl"] = True, True, p["fill"]
            msgs.append(f"SL a entrada #{p['n']} ({p['fill']:,.2f})")
        if c.l <= p["tp2"] if side < 0 else c.h >= p["tp2"]:
            msgs.append(self._close(p["open_qty"], p["tp2"], True, "TP completo", end))
            return msgs
        half_way = p["fill"] + (p["tp2"] - p["fill"]) * 0.5
        if not p["be"] and (c.l <= half_way if side < 0 else c.h >= half_way):
            p["be"], p["sl"] = True, p["fill"]
            msgs.append(f"SL a breakeven #{p['n']} (50% del recorrido)")
        # invalidación: cierre 15M del otro lado de la zona de entrada (solo antes de asegurar)
        lo, hi = p["entry_zone"]
        if not p["be"] and ((side < 0 and c.c > hi) or (side > 0 and c.c < lo)):
            msgs.append(self._close(p["open_qty"], c.c, False, "Invalidación (cierre 15M fuera de la zona)", end))
            return msgs
        # estancamiento
        better = c.l < p["best"] if side < 0 else c.h > p["best"]
        if better:
            p["best"], p["since_best"] = (c.l if side < 0 else c.h), 0
        else:
            p["since_best"] += 1
            if p["since_best"] > self.s.strategy.stall_candles and not p["stall_warned"]:
                p["stall_warned"] = True
                msgs.append(f"AVISO #{p['n']}: {p['since_best']} velas 15M sin avanzar, la tesis puede estar "
                            "debilitándose. Evaluá reducir.")
        return msgs

    def _journal(self, p: dict, why: str, end: int) -> None:
        res = p["pnl"] / p["equity_at_entry"] * 100
        if why.startswith("TP completo"):
            cierre = "TP completo" + (" (con TP1 parcial)" if p["tp1_done"] else "")
        elif why == "BE":
            cierre = "TP1 parcial + BE" if p["tp1_done"] else "BE"
        else:
            cierre = why
        self.board.journal({
            "id": p["n"], "fecha": _ts(end), "activo": f"{self.s.market.symbol} Perp",
            "direccion": p["direction"], "grade": p["grade"], "entrada": round(p["fill"], 2),
            "sl": round(p["sl0"], 2), "tp1": p["tp1"], "tp2": p["tp2"],
            "rr": p["rr"], "resultado_pct": round(res, 2), "pnl_usd": round(p["pnl"], 2), "cierre": cierre,
            "observaciones": f"{p['zone']} · {p['confirmation']} · KZ {p['killzone']} · funding {p['funding_label']}"
                             f" · SMT {p['smt']}",
        })

    def mark(self, price: float) -> float:
        p = self.acct["position"]
        if not p:
            return self.acct["equity"]
        return self.acct["equity"] + p["side"] * (price - p["fill"]) * p["open_qty"]


def _dt(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000, timezone.utc)
