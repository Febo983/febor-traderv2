"""Los formatos del método FEBO: tabla de setup, alerta por email, trade log y brief."""

from __future__ import annotations

import os
import shutil
import smtplib
import ssl
import subprocess
from email.message import EmailMessage

from .smc import ART


def _p(x: float | None) -> str:
    return "—" if x is None else f"${x:,.2f}"


def _pct(a: float, b: float) -> str:
    return f"{(b - a) / a * 100:+.2f}%"


def setup_box(su: dict, prob: str = "s/d") -> str:
    fund = "—" if su["funding"] is None else f"{su['funding'] * 100:+.4f}% ({su['funding_label']})"
    rows = [
        ("Entrada", f"{_p(su['entry'])} ({su['entry_src']})"),
        ("Stop Loss", f"{_p(su['sl'])} ({abs(su['sl'] - su['entry']) / su['entry'] * 100:.2f}%)"),
        ("TP1", f"{_p(su['tp1'])} (parcial 50%)"),
        ("TP2", f"{_p(su['tp2'])} (objetivo final)"),
        ("RR", f"{su['rr']}:1"),
        ("Grade", su["grade"]),
        ("Probabilidad", prob),
        ("Killzone", su["killzone"] if su["killzone"] != "Inactiva" else "Inactiva"),
        ("Funding", fund),
        ("SMT", su["smt"]),
        ("Invalidación", su["invalidation"]),
    ]
    title = f" SETUP FEBO — {su['symbol']} {su['direction']} {su['timeframe']} "
    w = max(49, len(title) + 2, max(len(v) for _, v in rows) + 18)
    out = ["┌" + "─" * w + "┐", "│" + title.ljust(w) + "│", "├" + "─" * 14 + "┬" + "─" * (w - 15) + "┤"]
    out += [f"│ {k:<12} │ {v:<{w - 17}} │" for k, v in rows]
    out.append("└" + "─" * 14 + "┴" + "─" * (w - 15) + "┘")
    extra = [f"Zona: {su['zone']} · Confirmación: {su['confirmation']} · Barrido: {'sí' if su['sweep'] else 'no'}",
             f"HTF: {su['htf']}"]
    if su["downgrades"]:
        extra.append("Downgrades: " + "; ".join(su["downgrades"]))
    if su["notes"]:
        extra.append("Notas: " + "; ".join(su["notes"]))
    if su["grade_n"] <= 1:
        extra.append("> ⚠️ Setup de baja confluencia — considerar skip o tamaño reducido.")
    return "\n".join(out + extra)


def alert_email(su: dict, now_local: str) -> tuple[str, str]:
    subj = f"🔔 FEBO SETUP {su['grade']} — {su['symbol']} {su['direction']} | RR {su['rr']}:1"
    fund = "—" if su["funding"] is None else f"{su['funding'] * 100:+.4f}%"
    body = "\n".join([
        "FEBO TRADING ALERT", "━" * 27,
        f"Activo:       {su['symbol']} Perp", f"Dirección:    {su['direction']}",
        f"Timeframe:    {su['timeframe']}", f"Grade:        {su['grade']}", "━" * 27, "NIVELES",
        f"Entrada:      {_p(su['entry'])}",
        f"Stop Loss:    {_p(su['sl'])}  ({_pct(su['entry'], su['sl'])})",
        f"TP1 (50%):    {_p(su['tp1'])}  ({_pct(su['entry'], su['tp1'])})",
        f"TP2 (100%):   {_p(su['tp2'])}  ({_pct(su['entry'], su['tp2'])})",
        f"RR:           {su['rr']}:1", "━" * 27, "CONFLUENCIAS",
        f"Killzone:     {su['killzone']}", f"Funding:      {fund}", f"SMT:          {su['smt']}",
        f"Sesgo HTF:    {su['htf']}", "━" * 27, "INVALIDACIÓN", su["invalidation"], "━" * 27,
        f"Febo Trading Bot — {now_local} (UTC-3)",
        "Cuenta de PAPEL: ninguna orden real fue enviada.",
    ])
    return subj, body


KEYCHAIN_SERVICE = "febo-smtp"


def _keychain_password(account: str) -> str | None:
    """Contraseña de aplicación guardada en el Llavero de macOS (servicio febo-smtp)."""
    if not account or not shutil.which("security"):
        return None
    r = subprocess.run(["security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-a", account, "-w"],
                       capture_output=True, text=True, timeout=10)
    return r.stdout.strip() or None if r.returncode == 0 else None


def smtp_credentials(to: str) -> tuple[str | None, str | None]:
    """Usuario y contraseña: variables FEBO_SMTP_USER / FEBO_SMTP_PASS, o el Llavero de la Mac.
    Si no hay usuario, se manda desde la misma cuenta que recibe (email_to)."""
    user = os.environ.get("FEBO_SMTP_USER") or to or None
    pw = os.environ.get("FEBO_SMTP_PASS") or _keychain_password(user or "")
    return user, pw


def send_email(to: str, host: str, port: int, subject: str, body: str) -> str:
    user, pw = smtp_credentials(to)
    if not (to and user and pw):
        return "email no configurado (alerta guardada en .desk/alerts/)"
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = subject, user, to
    msg.set_content(body)
    with smtplib.SMTP_SSL(host, port, context=ssl.create_default_context(), timeout=20) as s:
        s.login(user, pw.replace(" ", ""))
        s.send_message(msg)
    return f"email enviado a {to}"


def trade_log(row: dict) -> str:
    return "\n".join([
        "📋 TRADE LOG",
        f"Activo:        {row['activo']}", f"Fecha:         {row['fecha']}", f"Dirección:     {row['direccion']}",
        f"Grade:         {row['grade']}", f"Entrada:       ${float(row['entrada']):,.2f}",
        f"SL:            ${float(row['sl']):,.2f}", f"TP:            ${float(row['tp2']):,.2f}",
        f"RR:            {row['rr']}:1", f"Resultado:     {float(row['resultado_pct']):+.2f}% (${float(row['pnl_usd']):+,.2f})",
        f"Cierre:        {row['cierre']}", f"Observaciones: {row['observaciones']}",
    ])


def stats(rows: list[dict]) -> dict:
    out: dict[str, dict] = {}
    for r in rows:
        g = out.setdefault(r["grade"], {"n": 0, "wins": 0, "pnl": 0.0})
        g["n"] += 1
        g["wins"] += float(r["pnl_usd"]) > 0
        g["pnl"] += float(r["pnl_usd"])
    return out


def probability(rows: list[dict], grade: str, min_n: int = 10) -> str:
    g = stats(rows).get(grade)
    if not g or g["n"] < min_n:
        return f"s/d (pocos trades {grade} en el journal)"
    return f"{g['wins'] / g['n'] * 100:.0f}% (histórico, {g['n']} trades {grade})"


def brief(ctx: dict, acct: dict, last: dict | None, macro, rows: list[dict], killed: str | None, now) -> str:
    loc = now.astimezone(ART)
    eq = acct["equity"]
    dd = (1 - eq / acct["peak"]) * 100 if acct["peak"] else 0
    fund = ctx.get("funding")
    lines = [
        f"BRIEF FEBO — {loc:%d/%m %H:%M} (UTC-3)",
        f"Macro: BTC.D {macro.btc_dominance} | DXY {macro.dxy} | Funding "
        + ("—" if fund is None else f"{fund * 100:+.4f}%"),
        f"Precio: ${ctx.get('price', 0):,.2f} · Sesgo HTF: 1D {ctx.get('d1')} · 4H {ctx.get('h4')}"
        + ("" if ctx.get("aligned") else " (no alineado)"),
        f"Último evento 4H: {ctx.get('h4_last')}",
    ]
    pos = ctx.get("range_pos")
    if pos is not None:
        lo, hi = ctx["range"]
        lines.append(f"Rango 4H: {lo:,.2f} – {hi:,.2f} · {'Premium' if pos >= .5 else 'Discount'} {pos * 100:.0f}%"
                     f" · EQ {(lo + hi) / 2:,.2f}")
    lines.append(f"SMT vs BTC: {ctx.get('smt_note')} · Killzone ahora: {ctx.get('killzone') or 'ninguna'}")
    if last:
        lines.append(f"Último setup: {last['direction']} {last['grade']} @ {last['entry']:,.2f} (RR {last['rr']}:1)")
    p, o = acct.get("position"), acct.get("order")
    if p:
        lines.append(f"Posición: {p['direction']} {p['open_qty']:.4f} @ {p['fill']:,.2f} · SL {p['sl']:,.2f}"
                     f" · TP1 {p['tp1']:,.2f}{' ✓' if p['tp1_done'] else ''} · TP2 {p['tp2']:,.2f}")
    elif o:
        lines.append(f"Orden pendiente: {o['direction']} @ {o['entry']:,.2f} ({o['grade']})")
    else:
        lines.append("Sin posición ni órdenes.")
    st = stats(rows)
    tot = sum(g["n"] for g in st.values())
    lines.append(f"Cuenta papel: ${eq:,.2f} ({(eq / acct['start'] - 1) * 100:+.2f}%) · DD {dd:.1f}% · {tot} trades")
    if st:
        lines.append("Por grade: " + " · ".join(f"{k} {v['n']}t {v['wins'] / v['n'] * 100:.0f}% ${v['pnl']:+,.0f}"
                                                for k, v in sorted(st.items())))
    if killed:
        lines.append(f"⛔ KILL SWITCH: {killed}. Para reanudar: febo resume")
    return "\n".join(lines)
