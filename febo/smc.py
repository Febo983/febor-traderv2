"""Los conceptos SMC/ICT del método FEBO, como funciones puras sobre listas de velas.

Todo es determinista y se puede testear: swings, BOS/CHoCH (con chequeo de barrido y volumen para
detectar Fake BOS), FVG e Inverse FVG, Order Blocks, rango premium/discount, killzones y SMT.

Ojo: es una traducción mecánica de un método discrecional. Marca lo que un humano marcaría la mayoría
de las veces, no siempre.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

from .data import Candle

ART = timezone(timedelta(hours=-3))  # Argentina, UTC-3 todo el año

# Killzones ICT en hora argentina (minutos desde las 00:00)
KILLZONES = [
    ("Asia", 22 * 60, 24 * 60),
    ("Londres", 6 * 60, 8 * 60),
    ("NY Open", 12 * 60 + 30, 14 * 60),
    ("NY Close", 18 * 60, 19 * 60),
]


@dataclass(slots=True)
class Swing:
    i: int
    price: float
    kind: str  # "H" o "L"


@dataclass(slots=True)
class Break:
    i: int            # vela que cerró rompiendo
    dir: int          # +1 alcista, -1 bajista
    kind: str         # "BOS" o "CHoCH"
    level: float      # nivel del swing roto
    swing_i: int
    swept: bool       # hubo barrido de liquidez del lado opuesto antes de la ruptura
    sweep_extreme: float | None
    strong_volume: bool

    @property
    def suspicious(self) -> bool:
        """Posible Fake BOS: sin barrido previo y con vela de bajo volumen."""
        return not self.swept and not self.strong_volume


@dataclass(slots=True)
class Zone:
    kind: str         # "OB", "FVG", "iFVG"
    dir: int          # dirección en la que la zona empuja (+1 soporte, -1 resistencia)
    lo: float
    hi: float
    i: int            # índice desde el que la zona existe
    confluence: bool = False  # OB + FVG juntos

    @property
    def mid(self) -> float:
        return (self.lo + self.hi) / 2


@dataclass
class Structure:
    trend: int
    swings: list[Swing]
    breaks: list[Break] = field(default_factory=list)


# ---------------------------------------------------------------- swings y estructura
def swings(c: list[Candle], n: int = 2) -> list[Swing]:
    out = []
    for i in range(n, len(c) - n):
        left, right = c[i - n:i], c[i + 1:i + n + 1]
        if c[i].h > max(x.h for x in left) and c[i].h >= max(x.h for x in right):
            out.append(Swing(i, c[i].h, "H"))
        if c[i].l < min(x.l for x in left) and c[i].l <= min(x.l for x in right):
            out.append(Swing(i, c[i].l, "L"))
    return out


def _sweep(c: list[Candle], sw: list[Swing], i: int, d: int, n: int, k: int) -> tuple[bool, float | None]:
    """¿Entre i-k e i hubo una vela que barrió un swing del lado opuesto y cerró de vuelta adentro?

    Para una ruptura alcista (d=+1) busca un barrido de mínimos (sell-side); para una bajista, de máximos.
    Devuelve (hubo barrido, extremo del barrido o del tramo).
    """
    lo = max(0, i - k)
    if lo >= i:
        return False, None
    extreme = min(x.l for x in c[lo:i + 1]) if d > 0 else max(x.h for x in c[lo:i + 1])
    kind = "L" if d > 0 else "H"
    for j in range(lo, i):
        for s in sw:
            if s.kind != kind or s.i + n > j or s.i < j - 60:
                continue
            if d > 0 and c[j].l < s.price < c[j].c:
                return True, extreme
            if d < 0 and c[j].h > s.price > c[j].c:
                return True, extreme
    return False, extreme


def structure(c: list[Candle], n: int = 2, sweep_k: int = 16) -> Structure:
    sw = swings(c, n)
    by_confirm: dict[int, list[Swing]] = {}
    for s in sw:
        by_confirm.setdefault(s.i + n, []).append(s)
    trend, last_h, last_l, used_h, used_l = 0, None, None, True, True
    st = Structure(0, sw)
    for i in range(len(c)):
        for s in by_confirm.get(i, []):
            if s.kind == "H":
                last_h, used_h = s, False
            else:
                last_l, used_l = s, False
        d = 0
        if last_h and not used_h and c[i].c > last_h.price:
            d, lvl, si, used_h = 1, last_h.price, last_h.i, True
        elif last_l and not used_l and c[i].c < last_l.price:
            d, lvl, si, used_l = -1, last_l.price, last_l.i, True
        if d:
            kind = "CHoCH" if trend == -d else "BOS"
            swept, ext = _sweep(c, sw, i, d, n, sweep_k)
            vols = [x.v for x in c[max(0, i - 20):i]]
            strong = bool(vols) and c[i].v >= 1.2 * (sum(vols) / len(vols))
            st.breaks.append(Break(i, d, kind, lvl, si, swept, ext, strong))
            trend = d
    st.trend = trend
    return st


# ---------------------------------------------------------------- FVG, iFVG y OB
def fvgs(c: list[Candle], start: int = 1) -> list[Zone]:
    """FVG vigentes desde `start`. Un FVG roto por un cierre del otro lado pasa a ser Inverse FVG."""
    out = []
    for i in range(max(1, start), len(c) - 1):
        a, b = c[i - 1], c[i + 1]
        if b.l > a.h:
            z = Zone("FVG", 1, a.h, b.l, i + 1)
        elif b.h < a.l:
            z = Zone("FVG", -1, b.h, a.l, i + 1)
        else:
            continue
        alive = True
        for j in range(i + 2, len(c)):
            x = c[j]
            if z.dir > 0 and x.c < z.lo:      # roto hacia abajo: ahora es resistencia
                z = Zone("iFVG", -1, z.lo, z.hi, j)
            elif z.dir < 0 and x.c > z.hi:    # roto hacia arriba: ahora es soporte
                z = Zone("iFVG", 1, z.lo, z.hi, j)
            elif z.kind == "iFVG" and ((z.dir < 0 and x.c > z.hi) or (z.dir > 0 and x.c < z.lo)):
                alive = False                 # el iFVG también se rompió
                break
        if alive:
            out.append(z)
    return out


def order_block(c: list[Candle], brk: Break) -> Zone | None:
    """La última vela contraria antes del impulso que produjo la ruptura."""
    lo, hi = brk.swing_i, brk.i
    if hi <= lo:
        return None
    seg = range(lo, hi + 1)
    origin = min(seg, key=lambda j: c[j].l) if brk.dir > 0 else max(seg, key=lambda j: c[j].h)
    for j in range(origin, max(lo - 1, origin - 6), -1):
        if (brk.dir > 0 and c[j].bear) or (brk.dir < 0 and c[j].bull):
            return Zone("OB", brk.dir, c[j].l, c[j].h, j)
    return None


def zone_alive(c: list[Candle], z: Zone, after: int) -> bool:
    """Una zona muere si una vela cierra del otro lado."""
    for x in c[after + 1:]:
        if (z.dir > 0 and x.c < z.lo) or (z.dir < 0 and x.c > z.hi):
            return False
    return True


def zones(c: list[Candle], st: Structure, d: int, lookback: int) -> list[Zone]:
    """OB y FVG/iFVG vigentes en dirección `d`, de las últimas `lookback` velas. OB + FVG = una sola zona A+."""
    start = max(1, len(c) - lookback)
    gaps = [g for g in fvgs(c, start) if g.dir == d]
    out = []
    for brk in st.breaks:
        if brk.dir != d or brk.i < start:
            continue
        ob = order_block(c, brk)
        if not ob or not zone_alive(c, ob, brk.i):
            continue
        for g in gaps:
            if g.kind == "FVG" and ob.i < g.i <= brk.i + 1:
                ob = Zone("OB", d, min(ob.lo, g.lo), max(ob.hi, g.hi), ob.i, confluence=True)
                break
        out.append(ob)
    out += gaps
    return sorted(out, key=lambda z: z.i, reverse=True)


# ---------------------------------------------------------------- rango, tiempo, SMT
def dealing_range(c: list[Candle], n: int = 2) -> tuple[float, float] | None:
    """Rango HTF: último swing alto y último swing bajo confirmados."""
    sw = swings(c, n)
    hs = [s for s in sw if s.kind == "H"]
    ls = [s for s in sw if s.kind == "L"]
    if not hs or not ls:
        return None
    hi, lo = max(hs[-1].price, c[-1].h), min(ls[-1].price, c[-1].l)
    return (lo, hi) if hi > lo else None


def range_position(price: float, rng: tuple[float, float] | None) -> float | None:
    if not rng:
        return None
    lo, hi = rng
    return min(max((price - lo) / (hi - lo), 0.0), 1.0)


def killzone(at: datetime) -> str | None:
    t = at.astimezone(ART)
    m = t.hour * 60 + t.minute
    for name, a, b in KILLZONES:
        if a <= m < b:
            return name
    return None


def options_eve(at: datetime) -> bool:
    """Jueves anterior al primer viernes del mes (vencimiento de opciones)."""
    d: date = at.astimezone(ART).date()
    nxt = d + timedelta(days=1)
    return d.weekday() == 3 and nxt.day <= 7


def smt(asset: list[Candle], ref: list[Candle], window: int = 24, recent: int = 6) -> tuple[str | None, str]:
    """SMT entre el activo y su referencia (BTC) en las últimas `recent` velas contra las `window` previas.

    BTC hace nuevo máximo y el activo no -> SMT bajista en el activo. BTC hace nuevo mínimo y el activo no ->
    SMT alcista en el activo.
    """
    if len(asset) < window or len(ref) < window:
        return None, "sin datos"
    a, r = asset[-window:], ref[-window:]

    def ext(x):
        old, rec = x[:-recent], x[-recent:]
        return max(c.h for c in rec) > max(c.h for c in old), min(c.l for c in rec) < min(c.l for c in old)

    (ahh, all_), (rhh, rll) = ext(a), ext(r)
    if rhh and not ahh:
        return "bear", "BTC confirmó nuevo máximo, el activo NO"
    if rll and not all_:
        return "bull", "BTC hizo nuevo mínimo, el activo NO"
    return None, "sin divergencia"
