"""Análisis multi-timeframe FEBO: 1D/4H dan el sesgo, 1H la zona, 15M la confirmación y la entrada.

Devuelve un "setup" con niveles, grade (A+/A/B/C) y el detalle de cada confluencia y cada downgrade,
o el motivo por el que no hay setup.
"""

from __future__ import annotations

from datetime import datetime, timezone

from . import smc
from .config import Settings
from .data import TF_MS, Candle

GRADES = ["C", "B", "A", "A+"]


def _fmt(p: float) -> str:
    return f"{p:,.2f}" if p >= 100 else f"{p:.4f}"


def htf_bias(c1d: list[Candle], c4h: list[Candle], n: int) -> dict:
    d = smc.structure(c1d, n).trend
    h4 = smc.structure(c4h, n)
    names = {1: "Alcista", -1: "Bajista", 0: "Neutral"}
    if h4.trend and (d in (0, h4.trend)):
        bias, aligned = h4.trend, True
    elif h4.trend:
        bias, aligned = h4.trend, False      # 4H contra el diario: contratendencia
    else:
        bias, aligned = 0, False
    last = h4.breaks[-1] if h4.breaks else None
    return {"bias": bias, "aligned": aligned, "d1": names[d], "h4": names[h4.trend],
            "h4_last": f"{last.kind} {'alcista' if last.dir > 0 else 'bajista'} @ {_fmt(last.level)}" if last else "—"}


def analyze(m, s: Settings, now: datetime | None = None) -> dict:
    st = s.strategy
    n = st.swing_len
    c15, c1h, c4h, c1d = (m.candles(tf) for tf in ("15m", "1h", "4h", "1d"))
    if min(len(c15), len(c1h), len(c4h), len(c1d)) < 30:
        return {"setup": None, "reason": "faltan velas para analizar"}
    price = c15[-1].c
    at = now or datetime.fromtimestamp((c15[-1].t + TF_MS["15m"]) / 1000, timezone.utc)
    ctx = htf_bias(c1d, c4h, n)
    rng = smc.dealing_range(c4h, n)
    ctx_sw4h = smc.swings(c4h, n)
    pos = smc.range_position(price, rng)
    funding = m.funding()
    smt_dir, smt_note = smc.smt(c1h, m.candles("1h", m.smt_symbol))
    kz = smc.killzone(at)
    ctx.update({"price": price, "range": rng, "range_pos": pos, "funding": funding, "killzone": kz,
                "smt": smt_dir, "smt_note": smt_note, "at": at.isoformat(timespec="minutes")})
    d = ctx["bias"]
    if not d:
        return {"setup": None, "reason": "sin sesgo 4H claro", "context": ctx}

    st1h = smc.structure(c1h, n)
    # Para un corto (d=-1) sirven zonas de resistencia (dir -1) en premium; para un largo, soportes en discount.
    cand = [z for z in smc.zones(c1h, st1h, d, st.zone_lookback_1h)]
    if rng:
        eq = (rng[0] + rng[1]) / 2
        cand = [z for z in cand if (z.mid >= eq if d < 0 else z.mid <= eq)]
    if not cand:
        return {"setup": None, "reason": f"sin OB/FVG 1H vigente en {'premium' if d < 0 else 'discount'}",
                "context": ctx}

    st15 = smc.structure(c15, n, st.sweep_lookback_15m)
    t15 = [c.t for c in c15]
    last_i = len(c15) - 1
    for z in cand:
        z_start_ms = c1h[z.i].t + TF_MS["1h"]
        first = next((i for i, t in enumerate(t15) if t >= z_start_ms), None)
        if first is None:
            continue
        lo_i = max(first, last_i - st.trigger_lookback_15m)
        touch = next((i for i in range(lo_i, last_i + 1)
                      if (d < 0 and c15[i].h >= z.lo) or (d > 0 and c15[i].l <= z.hi)), None)
        if touch is None:
            continue
        brk = next((b for b in reversed(st15.breaks) if b.dir == d and b.i > touch), None)
        if brk is None:
            continue
        return _build(s, {**ctx, "_sw4h": ctx_sw4h}, z, brk, touch, c15, c1h, st15, funding, smt_dir)
    return {"setup": None, "reason": "precio sin tocar la zona o sin CHoCH/BOS 15M de confirmación", "context": ctx,
            "zone": _zone_txt(cand[0])}


def _zone_txt(z: smc.Zone) -> str:
    name = "OB+FVG" if z.confluence else z.kind
    return f"{name} 1H {_fmt(z.lo)}–{_fmt(z.hi)}"


def _build(s: Settings, ctx: dict, z: smc.Zone, brk: smc.Break, touch: int, c15, c1h, st15, funding, smt_dir) -> dict:
    st, d, n = s.strategy, ctx["bias"], s.strategy.swing_len
    sw4h = ctx.pop("_sw4h", [])
    at_ms = c15[brk.i].t + TF_MS["15m"]

    # Entrada: CE (50%) del FVG 15M que dejó el desplazamiento; si no hay, el OB 15M; si no, el cierre.
    gaps = [g for g in smc.fvgs(c15, max(1, touch)) if g.kind == "FVG" and g.dir == d and touch <= g.i <= brk.i + 1]
    ob15 = smc.order_block(c15, brk)
    if gaps:
        ez = gaps[-1]
        entry, entry_src = ez.mid, "CE del FVG 15M"
    elif ob15:
        ez = ob15
        entry, entry_src = ob15.mid, "OB 15M"
    else:
        ez = smc.Zone("close", d, c15[brk.i].c, c15[brk.i].c, brk.i)
        entry, entry_src = c15[brk.i].c, "cierre de la vela de ruptura"

    # Stop: detrás del extremo del barrido (o del tramo entre el toque y la ruptura), con colchón.
    seg = c15[touch:brk.i + 1]
    extreme = max(c.h for c in seg) if d < 0 else min(c.l for c in seg)
    if brk.sweep_extreme is not None:
        extreme = max(extreme, brk.sweep_extreme) if d < 0 else min(extreme, brk.sweep_extreme)
    buf = 1 + st.sl_buffer_pct / 100 * (1 if d < 0 else -1)
    sl = extreme * buf

    # Objetivos: liquidez opuesta. TP1 = el swing 15M/1H más cercano; TP2 = el siguiente swing 1H o el extremo del rango.
    # TP1 = la primera liquidez a 1R o más; TP2 = la primera que da el RR mínimo (swings 15M/1H/4H y extremo del rango).
    risk = abs(entry - sl)
    if risk <= 0:
        return {"setup": None, "reason": "stop inválido", "context": ctx}
    kind = "L" if d < 0 else "H"
    levels = [x.price for x in st15.swings[-40:] if x.kind == kind]
    levels += [x.price for x in smc.swings(c1h, n) if x.kind == kind]
    levels += [x.price for x in sw4h if x.kind == kind]
    rng = ctx["range"]
    if rng:
        levels.append(rng[0] if d < 0 else rng[1])
    dist = sorted({round(d * (p - entry), 8): p for p in levels if d * (p - entry) > 0}.items())
    if not dist:
        return {"setup": None, "reason": "sin liquidez opuesta para el TP", "context": ctx}
    tp1 = next((p for x, p in dist if x >= risk), dist[-1][1])
    tp2 = next((p for x, p in dist if x >= st.min_rr * risk), dist[-1][1])
    if d * (tp2 - tp1) < 0:
        tp1 = tp2
    rr = abs(tp2 - entry) / risk
    # Invalidación: el borde de la zona 1H si queda entre la entrada y el SL; si no, el de la zona de entrada 15M.
    edge_1h, edge_15 = (z.hi, ez.hi) if d < 0 else (z.lo, ez.lo)
    if d * (entry - edge_1h) > 0 and d * (edge_1h - sl) > 0:
        inv, inv_src = edge_1h, _zone_txt(z)
    else:
        inv, inv_src = edge_15, entry_src

    # ---- grade
    is_ob = z.kind == "OB"
    sweep = brk.swept
    fund_fav = funding is not None and (funding >= st.funding_hot if d < 0 else funding <= st.funding_cold)
    fund_against = funding is not None and (funding <= st.funding_cold if d < 0 else funding >= st.funding_hot)
    smt_fav = smt_dir == ("bear" if d < 0 else "bull")
    smt_against = smt_dir == ("bull" if d < 0 else "bear")
    if sweep and z.confluence and ctx["aligned"]:
        g = 3
    elif ctx["aligned"]:
        g = 2
    else:
        g = 1
    notes, downs = [], []
    if g == 3 and not fund_fav:
        g = 2
        notes.append("A+ requiere funding favorable: queda en A")
    kz = smc.killzone(datetime.fromtimestamp(at_ms / 1000, timezone.utc))
    if not kz:
        downs.append("sin killzone activa")
    elif kz == "Asia":
        downs.append("sesión Asia (liquidez baja)")
    if brk.suspicious:
        downs.append("⚠️ posible Fake BOS (sin barrido y bajo volumen)")
    if fund_against:
        downs.append("funding en contra")
    if smt_against:
        downs.append("SMT en contra")
    g = max(0, g - len(downs))
    if rr < st.min_rr:
        notes.append(f"RR {rr:.1f} menor al mínimo {st.min_rr:.1f}")
    macro = s.macro
    if (macro.dxy == "up" and d > 0) or (macro.dxy == "down" and d < 0):
        notes.append("DXY en contra del trade (dato cargado a mano)")

    return {
        "setup": {
            "id": f"{'L' if d > 0 else 'S'}-{at_ms}",
            "symbol": s.market.symbol,
            "direction": "Long" if d > 0 else "Short",
            "side": d,
            "timeframe": "15M",
            "at": datetime.fromtimestamp(at_ms / 1000, timezone.utc).isoformat(timespec="minutes"),
            "entry": round(entry, 4), "entry_src": entry_src,
            "entry_zone": [round(min(ez.lo, inv), 4), round(max(ez.hi, inv), 4)],
            "sl": round(sl, 4), "tp1": round(tp1, 4), "tp2": round(tp2, 4),
            "rr": round(rr, 2), "rr_tp1": round(abs(tp1 - entry) / risk, 2),
            "grade": GRADES[g], "grade_n": g,
            "age_15m": len(c15) - 1 - brk.i,   # velas 15M desde la confirmación (0 = recién cerrada)
            "tradeable": rr >= st.min_rr,
            "zone": _zone_txt(z),
            "confirmation": f"{brk.kind} 15M @ {_fmt(brk.level)}",
            "sweep": sweep, "ob_fvg": z.confluence, "is_ob": is_ob,
            "killzone": kz or "Inactiva",
            "funding": funding, "funding_label": "favorable" if fund_fav else ("en contra" if fund_against else "neutral"),
            "smt": "Confirmado" if smt_fav else ("Divergencia en contra" if smt_against else "N/A"),
            "smt_note": ctx["smt_note"],
            "htf": f"1D {ctx['d1']} · 4H {ctx['h4']}" + ("" if ctx["aligned"] else " (contratendencia)"),
            "downgrades": downs, "notes": notes,
            "invalidation": f"Cierre 15M {'por encima' if d < 0 else 'por debajo'} de {_fmt(inv)} ({inv_src})",
        },
        "context": ctx,
    }
