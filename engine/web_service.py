"""
TradingLab Engine · Servicio del motor de trading (Fase 1 de la migración)
==========================================================================
Envuelve los módulos del bot de escritorio (bot.py, broker.py, backtest.py,
strategies.py, ai_filter.py) como API HTTP + WebSocket.

Los eventos del motor (bot.ON_EVENT) se difunden a todos los clientes
conectados por WebSocket: log, balance, trade, badge_status, conn_status,
ai_veto… exactamente los mismos que consumía la GUI de Tkinter.

Ejecutar:  uvicorn web_service:app --port 8100   (desde bot-desktop/)
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
from collections import deque
import hmac
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any, Dict, List, Literal, Optional, Set

import numpy as np
from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

import bot
import backtest
import analisis
import plan as plan_mod
import noticias
import filtros as flt
from ai_filter import LABELS, PROVIDERS, ai_ping, get_key, save_key
from strategies import STRATEGIES, custom_rule_strategy, get_strategy_description

@asynccontextmanager
async def _ciclo_vida(_app: FastAPI):
    global loop_principal
    loop_principal = asyncio.get_running_loop()
    _iniciar_plan_programado()
    yield


FRASE_REAL = "OPERAR REAL"

app = FastAPI(title="TradingLab Engine", version="1.1.0", lifespan=_ciclo_vida)

# ── Token de acceso (opcional) ──────────────────────────────────────────────
# Si defines TRADINGLAB_TOKEN en el servidor, TODA la API (menos /health y el preflight CORS) exige la cabecera
# X-TradingLab-Token con ese valor, y el WebSocket el parámetro ?token=. Sin la variable todo queda abierto,
# como antes. Se lee en cada petición para poder probarlo y rotarlo sin tocar el código.
def _token() -> str:
    return os.getenv("TRADINGLAB_TOKEN", "").strip()


def _token_valido(dado: str) -> bool:
    return hmac.compare_digest((dado or "").encode(), _token().encode())


# Se registra ANTES que CORS: CORS queda como capa externa y así hasta los 401 llevan sus cabeceras.
@app.middleware("http")
async def _exigir_token(request, call_next):
    if _token() and request.method != "OPTIONS" and request.url.path != "/health":
        if not _token_valido(request.headers.get("x-tradinglab-token", "")):
            return JSONResponse({"detail": "No autorizado: falta el token de acceso del motor o es incorrecto."},
                                status_code=401)
    return await call_next(request)


# La web corre en localhost:3000 (dev) y en Vercel (prod). CLIENT_URL permite
# anadir el dominio real de produccion sin tocar el codigo (var. de entorno).
_origins = ["http://localhost:3000", "http://127.0.0.1:3000", "https://trading-lab-chi.vercel.app"]
if os.getenv("CLIENT_URL"):
    _origins.append(os.getenv("CLIENT_URL").rstrip("/"))
app.add_middleware(
    CORSMiddleware,
    allow_origins=_origins,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ── Difusión de eventos ─────────────────────────────────────────────────────
clientes: Set[WebSocket] = set()
loop_principal: Optional[asyncio.AbstractEventLoop] = None


# Últimas líneas del registro: así, al abrir o recargar la página, el registro no empieza vacío.
_REGISTRO: "deque[dict]" = deque(maxlen=300)


def _difundir(kind: str, data: Dict[str, Any] | None = None, **extra: Any) -> None:
    """Puente entre el hilo del motor y el loop de asyncio (thread-safe).

    Acepta dict (JSON ya listo) o kwargs sueltos: el motor llama
    ON_EVENT("conn_status", state=..., msg=...) con keywords.
    """
    datos = {**(data or {}), **extra}
    if kind == "log" and datos.get("text"):
        _REGISTRO.append({"t": time.time(), "text": datos["text"]})
    if loop_principal is None:
        return
    mensaje = json.dumps({"kind": kind, **datos}, ensure_ascii=False)
    if clientes:
        asyncio.run_coroutine_threadsafe(_difundir_async(mensaje), loop_principal)


async def _difundir_async(mensaje: str) -> None:
    muertos: List[WebSocket] = []
    for ws in list(clientes):
        try:
            await ws.send_text(mensaje)
        except Exception:
            muertos.append(ws)
    for ws in muertos:
        clientes.discard(ws)


# El motor llama a bot.ON_EVENT desde su hilo: lo redirigimos al bus.
bot.ON_EVENT = _difundir


# ── Estado de sesión en el servidor ────────────────────────────────────────
class EstadoSesion:
    def __init__(self) -> None:
        self.hilo: Optional[threading.Thread] = None
        self.config: Optional[SimpleNamespace] = None
        self.activo = False

    def arrancar(self, config: SimpleNamespace) -> bool:
        if self.activo:
            return False
        bot.STOP.clear()
        bot.STOP_SOFT.clear()
        self.config = config

        def trabajo():
            self.activo = True
            try:
                bot.cmd_run(config)
            except Exception as e:
                _difundir("log", {"text": f"✖ No se pudo iniciar el bot: {e}"})
                _difundir("badge_status", state="STOPPED", text="Detenido")
            finally:
                self.activo = False
                _difundir("session_done", {})

        self.hilo = threading.Thread(target=trabajo, daemon=True)
        self.hilo.start()
        return True

    def parar(self, suave: bool) -> None:
        (bot.STOP_SOFT if suave else bot.STOP).set()


sesion = EstadoSesion()


# ── Modelos de petición ─────────────────────────────────────────────────────
class ConfigSesion(BaseModel):
    """Espejo web de los campos que la GUI de Tkinter enviaba a bot.cmd_run."""
    sim: bool = True
    assets: List[str] = Field(default=["EURUSD"])
    amount: float = Field(default=5000, gt=0)          # COP por operación
    expiry: int = Field(default=1, ge=1, le=15)        # minutos
    history: int = Field(default=15000, ge=200)
    strategy: str = "auto"                             # "auto" o clave de STRATEGIES
    ai: str = "none"                                   # none | groq | gemini
    max_loss: float = 50000                            # COP
    max_streak: int = 4
    max_trades: int = 30
    start_hour: int = Field(default=0, ge=0, le=24)
    end_hour: int = Field(default=24, ge=0, le=24)
    risk_streak_trigger: int = 2
    risk_reduction_pct: float = Field(default=50, ge=0, le=90)
    # Riesgo por operación como % del saldo (0 = usar el importe fijo). Tope 5 %: más es ruina asegurada.
    risk_pct: float = Field(default=0, ge=0, le=5)
    # Filtros de contexto (ver filtros.py)
    filtro_volatilidad: bool = True
    atr_min: float = Field(default=0.6, ge=0.1, le=1.5)
    atr_max: float = Field(default=2.0, ge=1.0, le=5.0)
    filtro_tendencia: bool = True
    payout_minimo: float = Field(default=0.80, ge=0.5, le=0.95)
    tz_offset: int = Field(default=-5, ge=-12, le=14)   # zona horaria de start_hour/end_hour (Colombia = -5)
    aprobar_manual: bool = False                        # confirmar cada operación a mano antes de enviarla
    aprobacion_segundos: int = Field(default=30, ge=10, le=50)
    radar: bool = False                                 # elegir solo los activos aptos del listado, cada 30 min
    radar_max: int = Field(default=3, ge=1, le=10)
    radar_evidencia: bool = True                        # exigir ventaja walk-forward demostrada (si no, solo disponibilidad)
    filtro_noticias: bool = True                        # no operar cerca de noticias de impacto alto (solo bróker real)
    noticias_minutos: int = Field(default=15, ge=0, le=60)
    rotar_estrategia: bool = False                      # rotar tras perder = sesgo del jugador; solo opt-in
    # Cuenta de IQ Option: PRACTICE (demo) o REAL (dinero real). REAL exige confirmación explícita (ver /session/start).
    cuenta: Literal["PRACTICE", "REAL"] = "PRACTICE"
    confirmar_real: Optional[str] = None
    cop_rate: Optional[float] = None
    email: Optional[str] = None
    password: Optional[str] = None


class PeticionStop(BaseModel):
    modo: str = "now"   # "now" | "soft"


class PeticionBacktest(BaseModel):
    asset: str = "EURUSD"
    sim: bool = True
    history: int = Field(default=5000, ge=600)
    expiry: int = Field(default=1, ge=1, le=15)
    filtro_volatilidad: bool = True
    filtro_tendencia: bool = True
    margen_payout: float = Field(default=0.02, ge=0, le=0.2)   # se resta al payout actual (conservador)
    comparar: bool = True                                      # comparar también sin filtros
    email: Optional[str] = None
    password: Optional[str] = None


class ReglaPersonalizada(BaseModel):
    nombre: str = Field(min_length=1, max_length=40)
    indicador: str   # RSI | EMA_Fast | Precio
    condicion: Literal["<", ">", "cruce"]
    valor: float = Field(allow_inf_nan=False)


class PeticionAIPing(BaseModel):
    proveedor: str   # groq | gemini
    clave: Optional[str] = None


# ── Helpers ─────────────────────────────────────────────────────────────────
def _broker(sim: bool, email: Optional[str], password: Optional[str]):
    """Crea y conecta un broker. Reutiliza bot.make_broker (login.txt/entorno)."""
    return bot.make_broker(sim, on_status=lambda state, msg: _difundir("conn_status", state=state, msg=msg),
                           email=email, password=password)


# ── Endpoints HTTP ──────────────────────────────────────────────────────────
@app.get("/health")
def health() -> dict:
    return {
        "status": "ok",
        "sesion_activa": sesion.activo,
        "estrategias": len(STRATEGIES),
        "auth": bool(_token()),
        "server_time": time.time(),
    }


# Reglas del editor visual: se guardan en disco para que sobrevivan a un reinicio del servidor.
_REGLAS_FILE = os.path.join(bot.DATA_DIR, "reglas_personalizadas.json")
_REGLAS: Dict[str, dict] = {}


def _cargar_reglas() -> None:
    try:
        with open(_REGLAS_FILE, encoding="utf-8") as f:
            for nombre, r in json.load(f).items():
                if nombre not in STRATEGIES or nombre in _REGLAS:
                    STRATEGIES[nombre] = custom_rule_strategy(r["indicador"], r["condicion"], float(r["valor"]))
                    _REGLAS[nombre] = r
    except (OSError, ValueError, KeyError, TypeError):
        pass


def _guardar_reglas() -> None:
    try:
        tmp = _REGLAS_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(_REGLAS, f, ensure_ascii=False)
        os.replace(tmp, _REGLAS_FILE)
    except OSError:
        pass


_cargar_reglas()


@app.get("/strategies")
def listar_estrategias() -> dict:
    """Catálogo para el selector de la web (nombre + descripción legible)."""
    return {
        "total": len(STRATEGIES),
        "estrategias": [
            {"nombre": n, "descripcion": get_strategy_description(n), "personalizada": n in _REGLAS}
            for n in sorted(STRATEGIES)
        ],
    }


@app.post("/session/start")
def iniciar_sesion(cfg: ConfigSesion) -> dict:
    """Arranca el bucle del bot con la config de la web (equivalente a do_start)."""
    if cfg.cuenta == "REAL":
        if cfg.sim:
            raise HTTPException(status_code=400, detail="La simulación no puede usar la cuenta real")
        if (cfg.confirmar_real or "").strip().upper() != FRASE_REAL:
            raise HTTPException(status_code=400, detail=f"Para operar con dinero real escribe exactamente «{FRASE_REAL}»")
        if not (_token() or os.environ.get("TRADINGLAB_PERMITIR_REAL") == "1"):
            raise HTTPException(status_code=403, detail=(
                "Por seguridad, el dinero real solo se permite con el motor protegido: define TRADINGLAB_TOKEN en el servidor "
                "(o TRADINGLAB_PERMITIR_REAL=1 si aceptas que la API quede abierta)."))
    if not sesion.arrancar(SimpleNamespace(**cfg.model_dump(exclude={"confirmar_real"}))):
        raise HTTPException(status_code=409, detail="Ya hay una sesión en marcha")
    return {"status": "STARTED"}


@app.post("/session/stop")
def parar_sesion(p: PeticionStop) -> dict:
    """Dos modos de parada: now (inmediata) y soft (al cerrar operaciones abiertas)."""
    if p.modo not in ("now", "soft"):
        raise HTTPException(status_code=400, detail="modo debe ser 'now' o 'soft'")
    if not sesion.activo:
        return {"status": "IDLE"}
    sesion.parar(suave=(p.modo == "soft"))
    return {"status": "STOPPING", "modo": p.modo}


@app.get("/session/state")
def estado_sesion() -> dict:
    """Estado persistido (trades acumulados) para recuperar tras recargar la página."""
    guardado = bot.load_session_state() or {}
    trades = guardado.get("trades", [])
    return {
        "activo": sesion.activo,
        "trades": trades,
        "metricas": bot.compute_metrics(trades),
    }


def _aviso_datos(b, fuente_payout: str) -> dict:
    sint = bool(getattr(b, "synthetic", False))
    return {
        "sintetico": sint,
        "fuente": "sintetico" if sint else "iqoption",
        "payout_fuente": fuente_payout,
        "aviso": ("DATOS SINTÉTICOS: serie aleatoria generada por el motor. Ninguna estrategia puede tener ventaja "
                  "aquí; úsalo solo para probar la interfaz. Para estudiar de verdad elige IQ Option (histórico real).")
                 if sint else
                 ("Histórico real de IQ Option. El payout histórico no está disponible: se usa el actual menos un "
                  "margen conservador." + (" ⚠ No se pudo leer el payout real: se asumió 80 %." if fuente_payout == "supuesto" else "")),
    }


def _resumen(st: dict) -> dict:
    return {k: st[k] for k in ("n", "wins", "winrate", "pnl", "z", "p", "ev", "profit_factor", "max_loss_streak", "ties") if k in st}


@app.post("/backtest/search")
def backtest_busqueda(p: PeticionBacktest) -> dict:
    """Walk-forward sobre las 90+ estrategias: elige en una ventana, opera la siguiente (fuera de muestra).
    El veredicto juzga ese PROCEDIMIENTO. El ranking incluye p-valores ajustados por comparaciones múltiples."""
    try:
        b = _broker(p.sim, p.email, p.password)
        pay_broker, fuente = b.get_payout_detail(p.asset, p.expiry)
        df = b.candles_history(p.asset, 60, p.history)
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Error de conexión con el bróker: {e}")

    pay = max(0.5, pay_broker - p.margen_payout)
    cfg = {**flt.FILTROS_DEFECTO, "volatilidad": p.filtro_volatilidad, "tendencia": p.filtro_tendencia}
    usa_filtros = p.filtro_volatilidad or p.filtro_tendencia
    datos = _aviso_datos(b, fuente)
    a = backtest.analisis_completo(df, p.expiry, pay, cfg if usa_filtros else None,
                                   comparar=p.comparar, sintetico=datos["sintetico"])
    wf = a["walk"]
    texto, nivel = a["veredicto"]
    actual = a["actual"]
    top = a["top"]
    sin = a["walk_sin_filtros"]
    return backtest._num({
        "elegida": actual[0] if actual else None,
        "descripcion": get_strategy_description(actual[0]) if actual else "",
        "elegida_reciente": ({"winrate": actual[1], "z": actual[2], "n": actual[3]} if actual else None),
        "candidates": a["candidatas"],
        "tested": a["senales"],
        "payout": pay,
        "payout_broker": pay_broker,
        "velas": len(df),
        "datos": datos,
        "filtros": cfg if usa_filtros else None,
        "test": _resumen(wf["oos"]),
        "equity_curve": wf["oos"].get("equity_curve", []),
        "veredicto": {"texto": texto, "nivel": nivel},
        "walk": {k: wf[k] for k in ("ventanas_total", "ventanas_operadas", "ventanas_positivas", "train", "test",
                                    "folds", "frecuencia_elegidas")},
        "sin_filtros": (_resumen(sin["oos"]) if sin else None),
        "top10": top.round(4).to_dict("records") if hasattr(top, "to_dict") else [],
    })


@app.post("/backtest/single")
def backtest_simple(nombre: str, asset: str = "EURUSD", sim: bool = True, history: int = 5000, expiry: int = 1,
                    margen_payout: float = 0.02, filtro_volatilidad: bool = True, filtro_tendencia: bool = True) -> dict:
    """Prueba UNA estrategia sobre todo el histórico, dividido en ventanas para ver si es consistente. Como el usuario
    la eligió entre 90+, el p-valor se ajusta (Bonferroni) por ese número de estrategias."""
    if nombre not in STRATEGIES:
        raise HTTPException(status_code=404, detail=f"Estrategia '{nombre}' no existe")
    try:
        b = _broker(sim, None, None)
        pay_broker, fuente = b.get_payout_detail(asset, expiry)
        df = b.candles_history(asset, 60, max(history, 600))
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Error de conexión con el bróker: {e}")

    pay = max(0.5, pay_broker - margen_payout)
    datos = _aviso_datos(b, fuente)
    senales = backtest.calcular_senales(df, [nombre])
    if nombre not in senales:
        raise HTTPException(status_code=422, detail=f"No se pudo calcular '{nombre}' con estos datos")
    sig = senales[nombre]
    cfg = {**flt.FILTROS_DEFECTO, "volatilidad": filtro_volatilidad, "tendencia": filtro_tendencia}
    if filtro_volatilidad or filtro_tendencia:
        sig = np.where(flt.mascara_permitida(flt.precalcular(df, cfg), sig, cfg), sig, 0)
    res, op = backtest.resultados(df, sig, expiry)
    st = backtest.estadisticas(res, op, pay)

    _, test = backtest.ventanas_por_defecto(len(df))
    pos = tot = 0
    for ini in range(0, len(df) - test + 1, test):
        if op[ini:ini + test].sum() >= 5:
            tot += 1
            pos += int(backtest.estadisticas(res[ini:ini + test], op[ini:ini + test], pay, 2)["ev"] > 0)
    p_adj = min(1.0, st["p"] * len(STRATEGIES))
    texto, nivel = backtest.verdict(st, pay, p_adj=p_adj, folds=(pos, tot), sintetico=datos["sintetico"])
    return backtest._num({
        "estrategia": nombre,
        "descripcion": get_strategy_description(nombre),
        "payout": pay,
        "datos": datos,
        "res": _resumen(st),
        "p_ajustado": p_adj,
        "ventanas": {"positivas": pos, "total": tot},
        "equity_curve": st.get("equity_curve", []),
        "veredicto": {"texto": texto, "nivel": nivel},
    })


@app.get("/session/analisis")
def analisis_operaciones() -> dict:
    """Agrupa las operaciones guardadas por hora, activo, estrategia, volatilidad y tendencia (punto: medir, no adivinar).
    Los grupos con menos de 100 operaciones se marcan como ruido."""
    trades = (bot.load_session_state() or {}).get("trades", [])
    return backtest._num(analisis.analizar_operaciones(trades))


class RespuestaSenal(BaseModel):
    id: str
    aprobar: bool


@app.post("/session/aprobar")
def aprobar_senal(r: RespuestaSenal) -> dict:
    """Aprueba o rechaza una señal pendiente (modo de aprobación manual)."""
    if not bot.responder_senal(r.id, r.aprobar):
        raise HTTPException(status_code=404, detail="La señal ya expiró o no existe")
    return {"ok": True}


@app.get("/session/alerta")
def alerta_diario() -> dict:
    """Diario: alerta si la estrategia más usada rinde significativamente por debajo del equilibrio."""
    trades = (bot.load_session_state() or {}).get("trades", [])
    demo = analisis.veredicto_demo(trades)
    return backtest._num(analisis.alerta_diario(trades, demo.get("estrategia")))


@app.get("/session/demo")
def veredicto_demo() -> dict:
    """Puerta de la cuenta demo: ¿hay evidencia suficiente (100-200 operaciones, una estrategia, vs equilibrio)?"""
    trades = (bot.load_session_state() or {}).get("trades", [])
    return backtest._num(analisis.veredicto_demo(trades))


class PeticionPlan(BaseModel):
    assets: List[str] = Field(default=["EURUSD"], max_length=12)
    sim: bool = True
    expiry: int = Field(default=1, ge=1, le=15)
    history: int = Field(default=5000, ge=600, le=20000)
    payout_minimo: float = Field(default=0.80, ge=0.5, le=0.95)
    start_hour: int = Field(default=0, ge=0, le=24)
    end_hour: int = Field(default=24, ge=0, le=24)
    filtro_volatilidad: bool = True
    filtro_tendencia: bool = True
    email: Optional[str] = None
    password: Optional[str] = None


def _generar_plan(p: PeticionPlan) -> dict:
    b = _broker(p.sim, p.email, p.password)
    cfg = {**flt.FILTROS_DEFECTO, "volatilidad": p.filtro_volatilidad, "tendencia": p.filtro_tendencia}
    trades = (bot.load_session_state() or {}).get("trades", [])
    plan = plan_mod.construir_plan(b, p.assets, p.expiry, p.payout_minimo, cfg, p.history, trades,
                                   p.start_hour, p.end_hour)
    plan_mod.guardar_plan(plan)
    return backtest._num(plan)


@app.post("/plan/hoy")
def plan_hoy(p: PeticionPlan) -> dict:
    """Plan del día: estado de cada activo + evidencia walk-forward + advertencias. Tarda (analiza cada activo)."""
    try:
        return _generar_plan(p)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"No se pudo generar el plan: {e}")


@app.get("/noticias/hoy")
def noticias_hoy(assets: str = "EURUSD") -> dict:
    """Noticias de impacto alto de hoy (hora Colombia) que tocan los activos indicados (separados por coma)."""
    eventos, err = noticias.cargar_eventos()
    lista = [x.strip() for x in assets.split(",") if x.strip()]
    return {"disponible": eventos is not None, "error": err, "eventos": noticias.eventos_de_hoy(lista, eventos)}


@app.get("/plan/ultimo")
def plan_ultimo() -> dict:
    return {"plan": plan_mod.ultimo_plan()}


def _iniciar_plan_programado() -> None:
    """Opcional: TRADINGLAB_PLAN_HORA="8:30" (hora Colombia) y TRADINGLAB_PLAN_ACTIVOS="EURUSD,GBPUSD".
    Usa IQ_EMAIL/IQ_PASSWORD; sin ellos no se programa (no se generan planes con datos sintéticos a escondidas).
    Requiere servidor siempre encendido (en el plan gratuito de Render el servicio se duerme)."""
    hora = os.environ.get("TRADINGLAB_PLAN_HORA", "").strip()
    if not hora or not os.environ.get("IQ_EMAIL"):
        return
    try:
        hh, mm = (int(x) for x in hora.split(":"))
    except ValueError:
        return
    activos = [x.strip() for x in os.environ.get("TRADINGLAB_PLAN_ACTIVOS", "EURUSD").split(",") if x.strip()]

    def bucle():
        while True:
            time.sleep(plan_mod.segundos_hasta(hh, mm))
            try:
                _generar_plan(PeticionPlan(assets=activos, sim=False))
            except Exception:
                pass
            time.sleep(60)

    threading.Thread(target=bucle, daemon=True, name="plan-diario").start()


@app.post("/strategies/custom")
def guardar_regla(r: ReglaPersonalizada) -> dict:
    """Editor visual de reglas: registra una estrategia dinámica en el motor vivo."""
    if not r.nombre or any(c in r.nombre for c in " ,;()"):
        raise HTTPException(status_code=400, detail="Nombre inválido")
    if r.indicador not in ("RSI", "EMA_Fast", "Precio"):
        raise HTTPException(status_code=400, detail="Indicador no soportado")
    if r.nombre in STRATEGIES and r.nombre not in _REGLAS:
        raise HTTPException(status_code=409, detail=f"«{r.nombre}» es una estrategia incorporada: elige otro nombre")
    STRATEGIES[r.nombre] = custom_rule_strategy(r.indicador, r.condicion, r.valor)
    _REGLAS[r.nombre] = {"indicador": r.indicador, "condicion": r.condicion, "valor": r.valor}
    _guardar_reglas()
    return {"status": "OK", "nombre": r.nombre,
            "descripcion": f"Regla dinámica [{r.indicador} {r.condicion} {r.valor}]"}


@app.post("/ai/ping")
def ai_probar(p: PeticionAIPing) -> dict:
    """Prueba la clave del proveedor de IA (Groq/Gemini)."""
    if p.proveedor not in PROVIDERS:
        raise HTTPException(status_code=400, detail="Elige groq o gemini")
    if p.clave:
        save_key(p.proveedor, p.clave)
    elif not get_key(p.proveedor):
        return {"ok": False, "msg": f"Falta la clave API de {LABELS[p.proveedor]}"}
    ok, msg = ai_ping(p.proveedor)
    return {"ok": ok, "msg": msg}


@app.get("/ai/labels")
def ai_etiquetas() -> dict:
    return {"labels": LABELS}


# ── WebSocket ───────────────────────────────────────────────────────────────
@app.websocket("/ws")
async def ws_socket(ws: WebSocket):
    await ws.accept()
    if _token() and not _token_valido(ws.query_params.get("token", "")):
        await ws.close(code=4401)          # el navegador no puede mandar cabeceras en un WebSocket: va por la URL
        return
    clientes.add(ws)
    try:
        # Estado inicial: el cliente recién conectado recibe la sesión persistida.
        guardado = bot.load_session_state() or {}
        trades = guardado.get("trades", [])
        await ws.send_text(json.dumps({
            "kind": "init", "activo": sesion.activo, "trades": trades,
            "metricas": bot.compute_metrics(trades),
            "logs": list(_REGISTRO),
        }, ensure_ascii=False))
        # Mantiene la conexión viva (pings del cliente).
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        clientes.discard(ws)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8100)
