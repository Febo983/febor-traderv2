"""Backtest: reproduce el desk vela a vela de 15M sobre datos reales de Binance Futures.

El analista solo ve las velas cerradas hasta cada momento, así que cada trade es fuera de muestra
respecto de la vela en que se decide. Usa los mismos archivos de código que el modo en vivo.
"""

from __future__ import annotations

import shutil
import tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from . import report
from .config import Settings
from .data import TF_MS, HistoricalMarket, load_funding, load_history_15m
from .desk import Desk
from .state import Blackboard


def run(s: Settings, start: date, end: date, cache: Path, verbose: bool = False, keep: str | None = None) -> dict:
    warm = start - timedelta(days=130)  # el diario necesita historia
    sym, ref = s.market.symbol, s.market.smt_symbol
    c15 = load_history_15m(sym, warm, end, cache)
    r15 = load_history_15m(ref, warm, end, cache)
    fund = load_funding(sym, warm, end, cache)
    if not c15:
        raise SystemExit("No se pudieron bajar velas de data.binance.vision")
    m = HistoricalMarket(sym, ref, c15, r15, fund)
    home = Path(keep) if keep else Path(tempfile.mkdtemp(prefix="febo-bt-"))
    if keep and home.exists():
        shutil.rmtree(home)
    board = Blackboard(home)
    desk = Desk(s, m, board, quiet=not verbose, send_alerts=False)
    t0 = int(datetime(start.year, start.month, start.day, tzinfo=timezone.utc).timestamp() * 1000)
    curve, setups = [], []
    for c in c15:
        if c.t < t0:
            continue
        now = datetime.fromtimestamp((c.t + TF_MS["15m"]) / 1000, timezone.utc)
        res = desk.step(now)
        su = res.get("setup")
        if su and (not setups or setups[-1]["id"] != su["id"]) and su["age_15m"] == 0:
            setups.append(su)
        if c.t % TF_MS["4h"] == 0:
            curve.append((now.isoformat(timespec="minutes"), desk.broker.mark(c.c)))
    rows = board.journal_rows()
    acct = desk.broker.acct
    peak, mdd = s.risk.starting_equity, 0.0
    for _, e in curve:
        peak = max(peak, e)
        mdd = max(mdd, 1 - e / peak)
    first, last = next(c for c in c15 if c.t >= t0), c15[-1]
    out = {
        "period": f"{start} → {end}",
        "setups": len(setups),
        "setups_by_grade": {g: sum(1 for x in setups if x["grade"] == g) for g in ("A+", "A", "B", "C")},
        "trades": len(rows),
        "by_grade": report.stats(rows),
        "equity": acct["equity"],
        "return_pct": (acct["equity"] / s.risk.starting_equity - 1) * 100,
        "max_dd_pct": mdd * 100,
        "buy_hold_pct": (last.c / first.o - 1) * 100,
        "wins": sum(1 for r in rows if float(r["pnl_usd"]) > 0),
        "home": str(home),
        "rows": rows,
    }
    if not keep:
        shutil.rmtree(home, ignore_errors=True)
    return out
