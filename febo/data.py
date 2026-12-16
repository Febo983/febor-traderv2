"""Datos de mercado: velas y funding de Binance Futures (USDⓈ-M).

- En vivo: API pública fapi.binance.com (sin key).
- Histórico (backtest): archivos de data.binance.vision, cacheados en disco.

Solo se usa la librería estándar.
"""

from __future__ import annotations

import bisect
import csv
import io
import json
import urllib.request
import zipfile
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

TF_MS = {"15m": 900_000, "1h": 3_600_000, "4h": 14_400_000, "1d": 86_400_000}
FAPI = "https://fapi.binance.com/fapi/v1/"
VISION = "https://data.binance.vision/data/futures/um/"
UA = {"User-Agent": "febo-trader/0.1"}


@dataclass(frozen=True, slots=True)
class Candle:
    t: int      # apertura, ms UTC
    o: float
    h: float
    l: float  # noqa: E741
    c: float
    v: float

    @property
    def bull(self) -> bool:
        return self.c > self.o

    @property
    def bear(self) -> bool:
        return self.c < self.o


def resample(c15: list[Candle], tf: str) -> list[Candle]:
    """Agrupa velas de 15M en velas de `tf`, alineadas a UTC. Solo devuelve velas completas."""
    step = TF_MS[tf]
    need = step // TF_MS["15m"]
    out: list[Candle] = []
    i = 0
    while i < len(c15):
        start = c15[i].t - c15[i].t % step
        group = []
        while i < len(c15) and c15[i].t < start + step:
            group.append(c15[i])
            i += 1
        if len(group) == need:
            out.append(Candle(start, group[0].o, max(g.h for g in group), min(g.l for g in group),
                              group[-1].c, sum(g.v for g in group)))
    return out


def _get(url: str, timeout: float = 20.0) -> bytes:
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
        return r.read()


# ---------------------------------------------------------------- en vivo
class LiveMarket:
    """Velas cerradas y funding desde la API pública de Binance Futures."""

    LIMITS = {"15m": 400, "1h": 300, "4h": 200, "1d": 120}

    def __init__(self, symbol: str, smt_symbol: str):
        self.symbol, self.smt_symbol = symbol, smt_symbol
        self._cache: dict[tuple[str, str], list[Candle]] = {}
        self._funding: float | None = None
        self._now: datetime | None = None

    def refresh(self, now: datetime | None = None) -> None:
        self._now = now or datetime.now(timezone.utc)
        self._cache.clear()
        prem = json.loads(_get(FAPI + f"premiumIndex?symbol={self.symbol}"))
        fr = prem.get("lastFundingRate")
        self._funding = float(fr) if fr not in (None, "") else None

    def candles(self, tf: str, symbol: str | None = None) -> list[Candle]:
        sym = symbol or self.symbol
        key = (sym, tf)
        if key not in self._cache:
            rows = json.loads(_get(FAPI + f"klines?symbol={sym}&interval={tf}&limit={self.LIMITS[tf]}"))
            now_ms = int((self._now or datetime.now(timezone.utc)).timestamp() * 1000)
            out = [Candle(int(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5])) for r in rows]
            self._cache[key] = [c for c in out if c.t + TF_MS[tf] <= now_ms]  # solo velas cerradas
        return self._cache[key]

    def funding(self) -> float | None:
        return self._funding

    def funding_due(self, prev: datetime, now: datetime) -> float | None:
        """Tasa a cobrar/pagar si entre `prev` y `now` pasó un horario de funding (00, 08, 16 UTC)."""
        if any(h in (0, 8, 16) for h in _hours_crossed(prev, now)):
            return self._funding
        return None


def _hours_crossed(prev: datetime, now: datetime) -> list[int]:
    out, t = [], prev.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    while t <= now:
        out.append(t.hour)
        t += timedelta(hours=1)
    return out


# ---------------------------------------------------------------- histórico
def _months(start: date, end: date) -> list[tuple[int, int]]:
    out, y, m = [], start.year, start.month
    while (y, m) <= (end.year, end.month):
        out.append((y, m))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def _read_zip_csv(blob: bytes) -> list[list[str]]:
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        text = z.read(z.namelist()[0]).decode()
    rows = list(csv.reader(io.StringIO(text)))
    return [r for r in rows if r and r[0][:1].isdigit()]  # saltea el encabezado si lo hay


def _cached(cache: Path, name: str, url: str) -> bytes | None:
    p = cache / name
    if p.exists():
        return p.read_bytes() or None
    try:
        blob = _get(url, timeout=60)
    except Exception:  # noqa: BLE001 - archivo que todavía no existe
        return None
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(blob)
    return blob


def load_history_15m(symbol: str, start: date, end: date, cache: Path) -> list[Candle]:
    """Velas 15M entre `start` y `end` (inclusive). Usa archivos mensuales y, si el mes no está, diarios."""
    out: dict[int, Candle] = {}
    for y, m in _months(start, end):
        name = f"{symbol}-15m-{y}-{m:02d}.zip"
        blob = _cached(cache, name, f"{VISION}monthly/klines/{symbol}/15m/{name}")
        days: list[bytes | None] = []
        if blob is None:  # mes en curso: diarios
            d = date(y, m, 1)
            while d.month == m and d <= end:
                dn = f"{symbol}-15m-{d.isoformat()}.zip"
                days.append(_cached(cache, dn, f"{VISION}daily/klines/{symbol}/15m/{dn}"))
                d += timedelta(days=1)
        for b in [blob] if blob is not None else days:
            if b is None:
                continue
            for r in _read_zip_csv(b):
                c = Candle(int(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5]))
                out[c.t] = c
    lo = int(datetime(start.year, start.month, start.day, tzinfo=timezone.utc).timestamp() * 1000)
    hi = int(datetime(end.year, end.month, end.day, tzinfo=timezone.utc).timestamp() * 1000) + TF_MS["1d"]
    return [out[t] for t in sorted(out) if lo <= t < hi]


def load_funding(symbol: str, start: date, end: date, cache: Path) -> list[tuple[int, float]]:
    out: list[tuple[int, float]] = []
    for y, m in _months(start, end):
        name = f"{symbol}-fundingRate-{y}-{m:02d}.zip"
        blob = _cached(cache, name, f"{VISION}monthly/fundingRate/{symbol}/{name}")
        if blob:
            out += [(int(r[0]), float(r[2])) for r in _read_zip_csv(blob)]
    return sorted(out)


class HistoricalMarket:
    """La misma interfaz que LiveMarket, pero sobre datos históricos y con el reloj controlado por el backtest."""

    def __init__(self, symbol: str, smt_symbol: str, c15: list[Candle], smt15: list[Candle],
                 funding: list[tuple[int, float]]):
        self.symbol, self.smt_symbol = symbol, smt_symbol
        self.series = {(symbol, "15m"): c15, (smt_symbol, "15m"): smt15}
        for sym, base in ((symbol, c15), (smt_symbol, smt15)):
            for tf in ("1h", "4h", "1d"):
                self.series[(sym, tf)] = resample(base, tf)
        self.ends = {k: [c.t + TF_MS[k[1]] for c in v] for k, v in self.series.items()}
        self.fund = funding
        self.fund_t = [t for t, _ in funding]
        self.now_ms = 0

    def refresh(self, now: datetime) -> None:
        self.now_ms = int(now.timestamp() * 1000)

    def candles(self, tf: str, symbol: str | None = None) -> list[Candle]:
        key = (symbol or self.symbol, tf)
        n = bisect.bisect_right(self.ends[key], self.now_ms)
        lim = LiveMarket.LIMITS[tf]
        return self.series[key][max(0, n - lim):n]

    def funding(self) -> float | None:
        i = bisect.bisect_right(self.fund_t, self.now_ms) - 1
        return self.fund[i][1] if i >= 0 else None

    def funding_due(self, prev: datetime, now: datetime) -> float | None:
        a, b = int(prev.timestamp() * 1000), int(now.timestamp() * 1000)
        i = bisect.bisect_right(self.fund_t, a)
        return self.fund[i][1] if i < len(self.fund_t) and self.fund_t[i] <= b else None
