# TradingLab Engine — motor Python desplegado (Railway / Render / VPS)

## Qué es esta carpeta
El motor Python (FastAPI). Viaja en el monorepo para que Railway lo despliegue con Root Directory = `engine`.

---

## Despliegue original
Envoltorio FastAPI alrededor del bot (`bot.py`, `backtest.py`, `filtros.py`, etc.) que lo expone por
HTTP/WebSocket para que la web de TradingLab (publicada en Vercel) lo use desde cualquier sitio.

## Despliegue en Railway (recomendado, gratis con límites)
1. Sube el repositorio a GitHub (esta carpeta `engine/` va dentro).
2. En [railway.app](https://railway.app) → New Project → Deploy from GitHub repo.
3. **Root Directory**: `engine` (subcarpeta del monorepo)
4. Railway detecta Python: si no, usa "Custom start command":
   `pip install -r requirements.txt && uvicorn web_service:app --host 0.0.0.0 --port $PORT`
   (`iqoptionapi` ya está en `requirements.txt`).
5. Variables de entorno (en Railway → Variables):
   - `CLIENT_URL`: `https://tu-web.vercel.app` (CORS, sin barra final)
   - `GROQ_API_KEY` o `GEMINI_API_KEY`: tu clave de IA (opcional, el filtro IA)
   - `IQ_EMAIL` / `IQ_PASSWORD`: opcional. Permiten que el Backtest descargue el histórico real de IQ Option
     sin enviar credenciales desde el navegador.
   - `TRADINGLAB_TOKEN`: **recomendado.** Una contraseña larga que inventes. Con ella definida, la API y el WebSocket
     rechazan a quien no la conozca (sin ella, cualquiera con la URL puede iniciar sesiones, leer tus operaciones y
     cambiar claves de IA). Pon el mismo valor en la web → Configuración → «Token de acceso del motor».
   - `TRADINGLAB_DATA_DIR`: carpeta de un **volumen persistente** (Railway → Volumes, p. ej. `/data`).
     Sin esto el historial de operaciones se borra en cada despliegue y nunca llegarás a las 100-200
     operaciones que hacen falta para evaluar una estrategia.
6. Genera un dominio público: Settings → Networking → Generate Domain.
7. En la web de TradingLab → pestaña **Configuración** → campo "URL del motor",
   pon la URL de Railway (p. ej. `https://tradinglab-engine.up.railway.app`) y guarda.

## Despliegue en Render (alternativa)
- New → Web Service → repo + root directory `engine`
- Build: `pip install -r requirements.txt`
- Start: `uvicorn web_service:app --host 0.0.0.0 --port $PORT`
- Mismas variables (`CLIENT_URL`, `TRADINGLAB_DATA_DIR` con un disco persistente).

## Despliegue en un VPS propio
```bash
cd engine
pip install -r requirements.txt
python test_motor.py        # opcional: comprueba que todo funciona
# (laboratorio de la web, desde la raíz del repo: node test-motor-binario.mjs)
uvicorn web_service:app --host 0.0.0.0 --port 8100
# detrás de nginx/caddy con HTTPS (obligatorio: la web de Vercel es https
# y los navegadores bloquean websocket inseguro desde https).
```

## Notas importantes
- **CORS**: `CLIENT_URL` debe ser la URL exacta de tu web en Vercel
  (p. ej. `https://tradinglab-tu-usuario.vercel.app`), sin barra final.
- **WebSocket**: el motor difunde eventos de trading por `/ws` (difusión a todos los clientes).
- **iqoptionapi**: fork no oficial, se instala desde GitHub (ya está en `requirements.txt`). No es la API oficial de IQ Option.
- **Sesión de IQ Option**: el login lo hace la web (pestaña Conexión) contra este motor;
  usa cuenta DEMO salvo que sepas lo que haces.

## Cómo se evalúa una estrategia (resumen)
1. **Backtest** (pestaña Backtest): usa datos de IQ Option, no sintéticos. Walk-forward + p-valor ajustado (Holm).
   Con datos sintéticos el veredicto siempre advierte que no vale nada.
2. **Demo**: una estrategia fija, 100-200 operaciones en cuenta DEMO. La tarjeta «Evidencia y condiciones» (pestaña
   Motor Bot) las compara con el punto de equilibrio. Las operaciones simuladas no cuentan.
3. Si no supera el equilibrio con claridad, no se pasa a dinero real. «Ninguna estrategia gana» es un resultado válido.

## Diario y Plan del día

- **Diario (alerta):** cada 10 operaciones reales el bot revisa si la estrategia en uso rinde por debajo del equilibrio con
  p < 0.01 y ≥100 operaciones (`analisis.alerta_diario`). Solo avisa en el registro; no detiene el bot. También en
  `GET /session/alerta` y en la tarjeta «Evidencia y condiciones».
- **Plan del día:** `POST /plan/hoy` (tarjeta en Motor Bot) y `GET /plan/ultimo`. Informa: activos abiertos, payout,
  walk-forward fuera de muestra y advertencias. Con datos sintéticos nunca recomienda nada.
- **Plan programado (opcional):** `TRADINGLAB_PLAN_HORA=8:30` (hora Colombia), `TRADINGLAB_PLAN_ACTIVOS=EURUSD,GBPUSD`,
  más `IQ_EMAIL`/`IQ_PASSWORD`. Requiere servidor siempre encendido (en Render gratis se duerme) y `TRADINGLAB_DATA_DIR`
  en un disco persistente para conservar `plan_dia.json`.

## Filtro de noticias

- Descarta señales ±15 min (más la expiración) de noticias de **impacto alto** que tocan las monedas del activo
  (EURUSD → EUR y USD). Calendario público semanal de Forex Factory (`nfs.faireconomy.media`), en caché 1 h.
- Solo con bróker real (en simulación no aplica). Si el calendario no se puede descargar, NO bloquea y avisa una vez en el
  registro; el servidor necesita salida a internet hacia ese host.
- No se puede medir en el backtest (no hay calendario histórico): se evalúa en vivo con «Evidencia y condiciones».
- API: `GET /noticias/hoy?assets=EURUSD,GBPUSD`. El Plan del día lista las noticias de hoy.

## Radar multi-activo

- Activación: casilla «Radar» en Configuración; el campo «Activos» pasa a ser el universo a vigilar.
- Cada 30 min el bot descarta activos cerrados o con payout bajo y se queda, como máximo, con los N de mayor payout
  (por defecto 3, para no dispersar la muestra de la demo).
- «Exigir ventaja demostrada» (activado por defecto, solo con bróker real): además pide walk-forward positivo fuera de
  muestra. Si ningún activo lo cumple, el bot no opera y lo dice en el registro («📡 Radar»): es el comportamiento honesto.
- Límite: con estrategia «auto» la elección sigue haciéndose sobre el primer activo del listado.

## Aprobación manual de señales

- Casilla «Aprobar cada operación a mano» (Configuración). Cada señal que pasa los filtros aparece en la tarjeta
  «Señal pendiente de aprobación» (Motor Bot) con cuenta regresiva; si no respondes a tiempo (10-50 s, 30 por defecto)
  se descarta. Nunca se opera por defecto sin respuesta.
- API: `POST /session/aprobar {id, aprobar}`; eventos WebSocket `signal_pending` y `signal_resolved`.
- La entrada se retrasa hasta los segundos que tardes en aprobar dentro de la vela; para mantener la medición honesta,
  usa la misma modalidad (manual o automática) durante toda la prueba de demo.

## OTC y sesiones de todo el día

- Activos OTC (`EURUSD-OTC`…): cotizan 24/7; el motor no los bloquea por fin de semana ni por noticias reales.
- Al conectar se llama a `update_ACTIVES_OPCODE()` y los activos que la librería no reconoce se omiten al inicio con aviso
  (evita el rechazo «asset not available» en bucle).
- Cada minuto se comprueba la conexión con IQ Option y se reconecta sola si se cayó.
- Límites que siguen vigentes: `max_trades`, `max_loss` y `max_streak` detienen la sesión (súbelos si quieres 24 h);
  Render gratis se duerme, usa un plan siempre encendido; IQ puede cerrar OTC por mantenimiento (el bot espera y avisa).
- OTC es el precio del bróker: la evidencia se mide aparte (dimensión «mercado») y no se extrapola al mercado regular.

## Cuenta REAL (dinero real)

- En Configuración elige «IQ Option REAL (dinero real)». Funciona igual que la demo (filtros, límites, radar, noticias,
  aprobación, OTC). Cada operación queda marcada con `cuenta: REAL`.
- Protecciones: (1) hay que escribir «OPERAR REAL» en un cuadro que muestra límites y la evidencia de tu demo; (2) el servidor solo
  lo permite con `TRADINGLAB_TOKEN` definido (o `TRADINGLAB_PERMITIR_REAL=1` bajo tu responsabilidad); (3) tras conectar se
  verifica con `get_balance_mode()` que IQ Option quedó en la cuenta pedida y, si no, no se opera; (4) la app nunca vuelve a
  abrirse en modo real: se elige a propósito cada vez.
- La evidencia de la puerta de demo NO cuenta las operaciones reales; estas se ven aparte («DINERO REAL») y la alerta del Diario
  también vigila la estrategia con dinero real.
- Recomendación: no pases a real sin 100-200 operaciones demo con una estrategia fija y veredicto favorable; empieza con el
  importe mínimo (riesgo ≤ 1 % del saldo) y límites de pérdida bajos. Las binarias no tienen stop-loss: cada operación puede
  perderse entera.
