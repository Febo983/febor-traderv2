"""Configuración del desk: `desk.toml` (todo tiene valor por defecto, el archivo es opcional)."""

from __future__ import annotations

try:
    import tomllib  # Python 3.11+
except ModuleNotFoundError:  # Python 3.9/3.10 (el de la Mac): lector mínimo para desk.toml
    tomllib = None
from dataclasses import dataclass, field, fields, is_dataclass
from pathlib import Path


@dataclass
class Market:
    symbol: str = "ETHUSDT"          # par perpetuo USDⓈ-M de Binance
    smt_symbol: str = "BTCUSDT"      # activo correlacionado para SMT
    timezone: str = "America/Argentina/Buenos_Aires"


@dataclass
class Strategy:
    swing_len: int = 2               # velas a cada lado para confirmar un swing
    zone_lookback_1h: int = 120      # velas 1H donde se buscan OB / FVG
    trigger_lookback_15m: int = 24   # velas 15M desde que el precio tocó la zona hasta el CHoCH
    sweep_lookback_15m: int = 16     # velas 15M antes del CHoCH donde se busca el barrido
    entry_expiry_15m: int = 8        # velas 15M que vive la orden límite antes de cancelarse
    sl_buffer_pct: float = 0.05      # colchón del SL sobre el barrido / zona, en %
    min_rr: float = 2.0              # RR mínimo (contra TP2) para tomar el setup
    funding_hot: float = 0.0005      # +0.05%: longs sobrecargados (suma a cortos)
    funding_cold: float = -0.0001    # negativo: suma a largos
    stall_candles: int = 4           # velas 15M sin avanzar antes de avisar


@dataclass
class Risk:
    starting_equity: float = 10_000.0  # capital de papel en USDT
    risk_pct: float = 1.0               # % del capital arriesgado en un A+
    size_a_plus: float = 1.0            # multiplicador de tamaño por grade
    size_a: float = 0.75
    size_b: float = 0.0                 # 0 = no opera B (poné 0.5 para tamaño reducido)
    max_leverage: float = 10.0
    daily_loss_pct: float = 2.0         # frena las entradas nuevas por el resto del día
    max_drawdown_pct: float = 15.0      # activa el kill switch
    max_trades_per_day: int = 3
    taker_fee_pct: float = 0.05
    maker_fee_pct: float = 0.02
    options_expiry_guard: bool = True   # jueves previo al primer viernes del mes: solo A+


@dataclass
class Macro:
    # BTC.D y DXY no tienen fuente gratuita confiable: se cargan a mano ("up", "down" o "unknown").
    btc_dominance: str = "unknown"
    dxy: str = "unknown"


@dataclass
class Alerts:
    # Email opcional para setups A / A+. Usuario y contraseña van en variables de entorno
    # FEBO_SMTP_USER y FEBO_SMTP_PASS (para Gmail, una "contraseña de aplicación").
    email_to: str = ""
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 465


@dataclass
class Publish:
    # Sube un resumen a la rama `estado` del repo cada 15 min para el widget del celular.
    # Necesita que `git push` funcione sin pedir contraseña en esta compu.
    github: bool = False
    every_min: int = 15


@dataclass
class Schedule:
    briefs_local: list[str] = field(default_factory=lambda: ["05:45", "12:15"])  # antes de Londres y NY Open


@dataclass
class Settings:
    home: str = ".desk"
    market: Market = field(default_factory=Market)
    strategy: Strategy = field(default_factory=Strategy)
    risk: Risk = field(default_factory=Risk)
    macro: Macro = field(default_factory=Macro)
    alerts: Alerts = field(default_factory=Alerts)
    schedule: Schedule = field(default_factory=Schedule)
    publish: Publish = field(default_factory=Publish)


def _fill(obj, data: dict):
    names = {f.name: f for f in fields(obj)}
    for k, v in (data or {}).items():
        if k not in names:
            raise ValueError(f"desk.toml: clave desconocida '{k}' en [{type(obj).__name__.lower()}]")
        cur = getattr(obj, k)
        if is_dataclass(cur):
            _fill(cur, v)
        else:
            setattr(obj, k, type(cur)(v) if not isinstance(cur, list) else list(v))
    return obj


def _value(raw: str):
    raw = raw.strip()
    if raw.startswith("["):
        inner = raw[1:raw.rindex("]")].strip()
        return [_value(x) for x in _split(inner)] if inner else []
    if raw[:1] in "\"'":
        return raw[1:raw.index(raw[0], 1)]
    if raw in ("true", "false"):
        return raw == "true"
    try:
        return int(raw.replace("_", ""))
    except ValueError:
        return float(raw.replace("_", ""))


def _split(text: str) -> list[str]:
    out, cur, q = [], "", ""
    for ch in text:
        if q:
            cur += ch
            q = "" if ch == q else q
        elif ch in "\"'":
            cur += ch
            q = ch
        elif ch == ",":
            out.append(cur)
            cur = ""
        else:
            cur += ch
    if cur.strip():
        out.append(cur)
    return out


def _strip_comment(line: str) -> str:
    q = ""
    for i, ch in enumerate(line):
        if q:
            q = "" if ch == q else q
        elif ch in "\"'":
            q = ch
        elif ch == "#":
            return line[:i]
    return line


def _mini_toml(text: str) -> dict:
    """Lo justo de TOML para desk.toml: [secciones], textos, números, true/false y listas en una línea."""
    data: dict = {}
    cur = data
    for n, line in enumerate(text.splitlines(), 1):
        line = _strip_comment(line).strip()
        if not line:
            continue
        if line.startswith("["):
            cur = data
            for part in line.strip("[]").split("."):
                cur = cur.setdefault(part.strip(), {})
            continue
        if "=" not in line:
            raise ValueError(f"desk.toml línea {n}: no entiendo '{line}'")
        k, v = line.split("=", 1)
        cur[k.strip()] = _value(v)
    return data


def load(path: str | Path | None = "desk.toml") -> Settings:
    s = Settings()
    if path and Path(path).exists():
        text = Path(path).read_text(encoding="utf-8")
        _fill(s, tomllib.loads(text) if tomllib else _mini_toml(text))
    return s
