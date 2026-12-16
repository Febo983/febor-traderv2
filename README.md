# FEBO Trader — desk de papel SMC/ICT para ETH/USDT perp

Adaptación de [grok-bot-trader](https://github.com/roan-maverick/grok-bot-trader) (MIT) al método **FEBO**:
en vez de buscar estrategias cuantitativas en acciones y cripto spot, el desk analiza **ETH/USDT perpetuo de
Binance** con SMC/ICT y opera **solo en papel** (largos y cortos, con apalancamiento simulado).

> ⚠️ No hay ninguna conexión a una cuenta real ni manejo de API keys de exchange. Es una herramienta para
> validar y alertar, no para ejecutar con plata.

## Qué hace cada agente

| Agente | Cuándo | Qué hace (método FEBO) |
|---|---|---|
| **Analista** | cada vela 15M | Top-down 1D → 4H (sesgo) → 1H (OB / FVG / Inverse FVG en premium o discount) → 15M (CHoCH/BOS de confirmación, barrido de liquidez). Calcula entrada (CE del FVG 15M o OB 15M), SL detrás del barrido, TP1 y TP2 en liquidez opuesta. |
| **Grade** | con cada setup | A+ / A / B / C con la tabla del método y los downgrades automáticos: sin killzone, Asia, Fake BOS, funding en contra, SMT en contra. OB + FVG en confluencia cuenta como una sola señal A+. |
| **Risk Officer** | antes de cada orden | Tamaño por grade (A+ completo, A 75%, B no opera), 1% de riesgo, tope de apalancamiento, freno al −2% diario, kill switch al −15%, máx. 3 trades por día, víspera de vencimiento de opciones solo A+. |
| **Execution Trader** | cada vela 15M | Orden límite que vence en 2 h. Gestión: SL a BE al 50% del recorrido, TP1 cierra 50% y SL a entrada, invalidación por cierre 15M fuera de la zona, aviso tras 4 velas sin avanzar. Comisiones maker/taker y funding cada 8 h. |
| **Chief** | alertas y briefs | Tabla "SETUP FEBO", email para A/A+, TRADE LOG de cada cierre, briefs a las 05:45 y 12:15 (hora argentina). |

Killzones (UTC-3): Asia 22–00, Londres 06–08, NY Open 12:30–14, NY Close 18–19.
SMT: compara ETH con BTC en 1H (BTC hace máximo y ETH no → SMT bajista en ETH).

## Instalación

Necesita **Python 3.9 o más nuevo** (anda con el `python3` que trae la Mac). No usa librerías externas.

```bash
git clone <este repo> febo-trader && cd febo-trader
cp desk.example.toml desk.toml
python3 -m unittest discover tests
```

## Uso

```bash
python3 -m febo analyze          # mira ETH perp ahora y muestra el setup (no opera)
python3 -m febo run              # el desk 24/7 en papel (una vuelta por minuto)
python3 -m febo dash             # dashboard en el navegador
python3 -m febo brief            # resumen de mercado y de la cuenta de papel
python3 -m febo journal          # trades cerrados en formato TRADE LOG
python3 -m febo kill             # frena las entradas nuevas      python3 -m febo resume  para volver
python3 -m febo backtest --desde 2026-06-01 --hasta 2026-11-30   # datos reales de data.binance.vision
```

Para dejarlo corriendo en segundo plano: `bash scripts/start.sh` y `bash scripts/stop.sh`.
Todo lo que decide queda en `.desk/` (estado, eventos, alertas y `journal.csv`).

### Dashboard

```bash
python3 -m febo dash             # abre http://localhost:8983 en el navegador
```

Muestra el precio con velas 15M / 1H / 4H, las líneas de entrada, SL, TP1 y TP2, las zonas premium y discount con
el EQ, el último setup con el checklist de confluencias, el contexto HTF, la killzone activa, la curva de capital,
los resultados por grade, el journal y la actividad del desk. Se actualiza solo cada 20 segundos. Dejalo
abierto en otra pestaña mientras `febo run` (o `scripts/start.sh`) corre.

![Dashboard FEBO](docs/dashboard.png)

Para ver un backtest en el dashboard: `python3 -m febo backtest --desde 2026-09-01 --hasta 2026-11-30 --guardar bt`
y después `python3 -m febo dash --home bt`.

### Alertas por email (opcional)

Cuando aparece un setup A o A+ operable, el bot manda un correo con la tabla SETUP FEBO. Se manda desde tu
propia cuenta de Gmail hacia ella misma, con una **contraseña de aplicación** (no la contraseña de siempre):

1. Creala en https://myaccount.google.com/apppasswords (pide tener la verificación en dos pasos activada).
2. En la Mac, guardala en el Llavero. El comando la pide sin mostrarla en pantalla:
   ```bash
   security add-generic-password -s febo-smtp -a tu-cuenta@gmail.com -w
   ```
3. En `desk.toml`, poné tu correo en `[alerts] email_to = "tu-cuenta@gmail.com"`.
4. Probá con `python3 -m febo test-email` y reiniciá el bot (`./scripts/stop.sh` y `./scripts/start.sh`).

Fuera de la Mac, o si preferís, también sirven las variables `FEBO_SMTP_USER` y `FEBO_SMTP_PASS`.
Sin eso, cada alerta igual queda guardada como texto en `.desk/alerts/`.

### Macro

BTC.D y DXY no tienen una fuente gratuita confiable, así que se cargan a mano en `[macro]` de `desk.toml`.
El funding sí se baja solo de Binance.

## Resultados del backtest (datos reales, 01/06/2026 – 30/11/2026)

| | |
|---|---|
| Setups detectados | 455 (A+ 0 · A 40 · B 237 · C 178) |
| Trades tomados | 14, todos grado A |
| Ganadores | 5 (36%) |
| Resultado | −2,11% |
| Drawdown máximo | 4,6% |
| ETH comprar y mantener | −17,02% |

Cómo leerlo: el período fue muy bajista y el desk casi no operó. Arriesgó 0,75% por trade y perdió poco.
Todavía **no tiene ventaja demostrada**. Nunca apareció un A+ porque el funding de ETH casi nunca llega a +0,05%.
Catorce trades son muy pocos para sacar conclusiones.

## Límites que conviene saber

- Es una traducción **mecánica** de un método discrecional: marca swings, OB y FVG con reglas fijas.
  Un ojo humano a veces vería otra cosa.
- En el backtest, si el SL y el TP caen en la misma vela de 15M, cuenta el SL (criterio conservador).
- La API de Binance Futures bloquea algunas regiones (por ejemplo EE.UU.). Desde Argentina funciona.

## Licencia

MIT. Partes del código (el pizarrón `state.py` y la idea de agentes en cadena) vienen de grok-bot-trader:
ver `LICENSE.grok-bot-trader`.
