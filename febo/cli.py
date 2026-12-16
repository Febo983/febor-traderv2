"""Línea de comandos: `python -m febo <comando>`.

  analyze     analiza ETH perp ahora y muestra el setup (no opera)
  tick        una vuelta del desk (analiza, gestiona, opera en papel)
  run         el desk 24/7: una vuelta por minuto y briefs en los horarios configurados
  brief       resumen del mercado y de la cuenta de papel
  journal     los trades cerrados en formato TRADE LOG
  dash        dashboard en el navegador (http://localhost:8983)
  backtest    reproduce el desk sobre datos reales (ej: --desde 2026-09-01 --hasta 2026-11-30)
  publish     sube el estado a la rama `estado` para el widget del celular
  test-email  manda un correo de prueba para ver si las alertas llegan
  kill        frena todas las entradas nuevas      resume   las vuelve a habilitar
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import date, datetime, timezone
from pathlib import Path

from . import config, report, smc
from .data import LiveMarket
from .desk import Desk
from .state import Blackboard


def _desk(args) -> Desk:
    s = config.load(args.config)
    return Desk(s, LiveMarket(s.market.symbol, s.market.smt_symbol))


def cmd_analyze(args) -> None:
    from .analyst import analyze

    s = config.load(args.config)
    m = LiveMarket(s.market.symbol, s.market.smt_symbol)
    try:
        m.refresh()
        res = analyze(m, s)
    except OSError as e:
        raise SystemExit(f"No pude leer Binance Futures (fapi.binance.com): {e}")
    if args.json:
        print(json.dumps(res, indent=2, ensure_ascii=False, default=str))
        return
    ctx = res.get("context", {})
    print(f"{s.market.symbol} ${ctx.get('price', 0):,.2f} · 1D {ctx.get('d1')} · 4H {ctx.get('h4')} · "
          f"killzone {ctx.get('killzone') or 'ninguna'} · SMT: {ctx.get('smt_note')}")
    if res.get("setup"):
        print(report.setup_box(res["setup"]))
    else:
        print(f"Sin setup: {res.get('reason')}" + (f" (zona más cercana: {res['zone']})" if res.get("zone") else ""))


def cmd_tick(args) -> None:
    d = _desk(args)
    d.step()


def cmd_run(args) -> None:
    d = _desk(args)
    d.board.event("supervisor", "start", "desk iniciado")
    print("DESK FEBO CORRIENDO (papel). Ctrl+C para frenar.")
    sent: set[str] = set()
    last_pub = 0.0
    while True:
        now = datetime.now(timezone.utc)
        try:
            d.step(now)
        except Exception as e:  # noqa: BLE001 - un error de red no frena el desk
            d.board.event("supervisor", "error", f"{type(e).__name__}: {e}", at=now)
            print(f"error: {e}", file=sys.stderr)
        loc = now.astimezone(smc.ART)
        for hhmm in d.s.schedule.briefs_local:
            slot = f"{loc:%Y-%m-%d} {hhmm}"
            if f"{loc:%H:%M}" >= hhmm and slot not in sent and loc.hour * 60 + loc.minute - (
                    int(hhmm[:2]) * 60 + int(hhmm[3:])) < 30:
                sent.add(slot)
                text = d.brief(now)
                (d.board.home / "brief.txt").write_text(text)
                print(text)
        if d.s.publish.github and time.time() - last_pub >= d.s.publish.every_min * 60:
            last_pub = time.time()
            try:
                from .publish import publish
                publish(d.board, d.s.market.symbol)
            except Exception as e:  # noqa: BLE001 - si falla el push, el desk sigue
                d.board.event("supervisor", "error", f"no pude publicar el estado: {e}", at=now)
                print(f"publicar estado: {e}", file=sys.stderr)
        time.sleep(60 - datetime.now().second + 2)


def cmd_brief(args) -> None:
    print(_desk(args).brief())


def cmd_journal(args) -> None:
    s = config.load(args.config)
    rows = Blackboard(s.home).journal_rows()
    if not rows:
        print("Journal vacío: todavía no hay trades cerrados.")
    for r in rows[-args.n:]:
        print(report.trade_log(r) + "\n")


def cmd_backtest(args) -> None:
    from .backtest import run

    s = config.load(args.config)
    a, b = date.fromisoformat(args.desde), date.fromisoformat(args.hasta)
    t0 = time.time()
    r = run(s, a, b, Path(args.cache), verbose=args.verbose, keep=args.guardar)
    print(f"\nBACKTEST FEBO — {s.market.symbol} perp — {r['period']} ({time.time() - t0:.0f}s)")
    print(f"Setups detectados: {r['setups']} {r['setups_by_grade']}")
    print(f"Trades: {r['trades']} · ganadores {r['wins']}"
          + (f" ({r['wins'] / r['trades'] * 100:.0f}%)" if r["trades"] else ""))
    for g, v in sorted(r["by_grade"].items()):
        print(f"  {g}: {v['n']} trades · {v['wins'] / v['n'] * 100:.0f}% ganadores · ${v['pnl']:+,.2f}")
    print(f"Capital: ${s.risk.starting_equity:,.0f} → ${r['equity']:,.2f} ({r['return_pct']:+.2f}%) · "
          f"drawdown máx {r['max_dd_pct']:.1f}%")
    print(f"Comprar y mantener ETH en el período: {r['buy_hold_pct']:+.2f}%")
    if args.verbose:
        for row in r["rows"]:
            print("\n" + report.trade_log(row))
    if args.guardar:
        print(f"Detalle guardado en {r['home']}")


def cmd_dash(args) -> None:
    from .dash import serve

    s = config.load(args.config)
    if args.home:
        s.home = args.home
    serve(s, port=args.port, open_browser=not args.no_browser)


def cmd_publish(args) -> None:
    from .publish import publish

    s = config.load(args.config)
    if args.home:
        s.home = args.home
    url = publish(Blackboard(s.home), s.market.symbol, source=args.source)
    print(f"Estado publicado: {url}")


def cmd_test_email(args) -> None:
    s = config.load(args.config)
    if not s.alerts.email_to:
        sys.exit("Falta tu correo en desk.toml: [alerts] email_to = \"...\"")
    try:
        res = report.send_email(s.alerts.email_to, s.alerts.smtp_host, s.alerts.smtp_port,
                                "FEBO · prueba de alertas",
                                "Si te llegó este correo, las alertas de setups A y A+ del bot FEBO ya funcionan.\n"
                                "Es paper trading: ninguna alerta mueve dinero real.")
    except Exception as e:  # noqa: BLE001
        sys.exit(f"No pude mandar el correo: {e}")
    print(res)


def cmd_kill(args) -> None:
    s = config.load(args.config)
    Blackboard(s.home).kill(args.motivo)
    print("KILL SWITCH ACTIVADO: no se abren posiciones nuevas.")


def cmd_resume(args) -> None:
    s = config.load(args.config)
    Blackboard(s.home).resume()
    print("Kill switch desactivado.")


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="febo", description="Desk de trading FEBO (SMC/ICT) para ETH perp, en papel.")
    p.add_argument("--config", default="desk.toml")
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("analyze")
    a.add_argument("--json", action="store_true")
    a.set_defaults(fn=cmd_analyze)
    sub.add_parser("tick").set_defaults(fn=cmd_tick)
    sub.add_parser("run").set_defaults(fn=cmd_run)
    sub.add_parser("brief").set_defaults(fn=cmd_brief)
    j = sub.add_parser("journal")
    j.add_argument("-n", type=int, default=10)
    j.set_defaults(fn=cmd_journal)
    b = sub.add_parser("backtest")
    b.add_argument("--desde", required=True)
    b.add_argument("--hasta", required=True)
    b.add_argument("--cache", default=".cache")
    b.add_argument("--guardar", help="carpeta donde dejar el journal y los eventos del backtest")
    b.add_argument("-v", "--verbose", action="store_true")
    b.set_defaults(fn=cmd_backtest)
    ds = sub.add_parser("dash")
    ds.add_argument("--port", type=int, default=8983)
    ds.add_argument("--home", help="carpeta del desk a mostrar (por defecto la de desk.toml)")
    ds.add_argument("--no-browser", action="store_true")
    ds.set_defaults(fn=cmd_dash)
    pb = sub.add_parser("publish")
    pb.add_argument("--home", help="carpeta del desk (por defecto la de desk.toml)")
    pb.add_argument("--source", default="live", help="'live' o una etiqueta como 'backtest'")
    pb.set_defaults(fn=cmd_publish)
    te = sub.add_parser("test-email")
    te.set_defaults(fn=cmd_test_email)
    k = sub.add_parser("kill")
    k.add_argument("motivo", nargs="?", default="manual")
    k.set_defaults(fn=cmd_kill)
    sub.add_parser("resume").set_defaults(fn=cmd_resume)
    args = p.parse_args(argv)
    args.fn(args)
