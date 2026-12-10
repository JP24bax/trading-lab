"""Bot de consola con cálculo de métricas avanzadas, persistencia de sesión y parada suave/inmediata."""
import json
import os
import sys
import threading
import time
from datetime import datetime, timezone
from types import SimpleNamespace

import numpy as np
import pandas as pd

import moneda
from ai_filter import ai_veto
import analisis
import noticias
import plan as plan_mod
import backtest as bt
import filtros as flt
from backtest import search
from broker import IQBroker, OrdenRechazada, SimBroker
from strategies import STRATEGIES

HERE = os.path.dirname(sys.executable if getattr(sys, "frozen", False) else os.path.abspath(__file__))
# En Railway/Render el disco se borra en cada despliegue: apunta TRADINGLAB_DATA_DIR a un volumen persistente
# para no perder el historial (hacen falta 100-200 operaciones para evaluar una estrategia).
DATA_DIR = os.getenv("TRADINGLAB_DATA_DIR") or HERE
STATE_FILE = os.path.join(DATA_DIR, "session_state.json")

# Tras rechazar una orden, ese activo se deja en pausa unos minutos; y si fallan varias órdenes SEGUIDAS
# (en cualquier activo) se detiene la sesión, porque algo más grave pasa.
ENFRIAMIENTO_RECHAZO_S = 300
MAX_FALLOS_SEGUIDOS = 5

STOP = threading.Event()

# ── Cola de aprobación manual (opt-in): la persona confirma cada operación antes de enviarla ──
APROBACION_S = 30                      # segundos para decidir; si no responde, la señal se descarta
_PENDIENTES: dict = {}
_PEND_LOCK = threading.Lock()


def responder_senal(senal_id, aprobar):
    """Resuelve una señal pendiente. Devuelve False si ya no existe (expiró o id inválido)."""
    with _PEND_LOCK:
        p = _PENDIENTES.get(senal_id)
    if not p:
        return False
    p["ok"] = bool(aprobar)
    p["evento"].set()
    return True


def _pedir_aprobacion(asset, sig, strat_name, segundos):
    """Publica la señal y espera la respuesta. True solo si la persona aprobó a tiempo."""
    import uuid
    sid = uuid.uuid4().hex[:8]
    p = {"evento": threading.Event(), "ok": None}
    with _PEND_LOCK:
        _PENDIENTES[sid] = p
    ON_EVENT("signal_pending", id=sid, asset=asset, direction=sig, strategy=strat_name, segundos=segundos)
    fin = time.time() + segundos
    try:
        while time.time() < fin and not STOP.is_set() and not p["evento"].wait(0.25):
            pass
    finally:
        with _PEND_LOCK:
            _PENDIENTES.pop(sid, None)
    resultado = "aprobada" if p["ok"] else ("rechazada" if p["ok"] is False else "expirada")
    ON_EVENT("signal_resolved", id=sid, resultado=resultado)
    return p["ok"] is True
STOP_SOFT = threading.Event()
ON_EVENT = lambda kind, **data: None


def save_session_state(config, trades):
    try:
        cfg = dict(vars(config)) if isinstance(config, SimpleNamespace) else dict(config)
        for secret in ("password", "email"):
            cfg.pop(secret, None)
        data = {
            "config": cfg,
            "trades": trades,
            "timestamp": time.time()
        }
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
    except Exception as e:
        print(f"Error guardando sesión: {e}")


def load_session_state():
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return None


def compute_metrics(trades_list):
    if not trades_list:
        return {
            "total": 0, "wins": 0, "winrate": 0.0, "pnl": 0.0,
            "ev": 0.0, "max_drawdown": 0.0, "best_streak": 0, "worst_streak": 0
        }

    df = pd.DataFrame(trades_list)
    total = len(df)
    wins = int(df["won"].sum())
    winrate = wins / total if total > 0 else 0.0
    pnl = float(df["profit"].sum())
    ev = pnl / total if total > 0 else 0.0

    cumulative = df["profit"].cumsum()
    peak = np.maximum.accumulate(cumulative)
    drawdowns = peak - cumulative
    max_drawdown = float(drawdowns.max()) if len(drawdowns) > 0 else 0.0

    best_streak = worst_streak = cur_win = cur_loss = 0
    for won in df["won"]:
        if won:
            cur_win += 1
            cur_loss = 0
            best_streak = max(best_streak, cur_win)
        else:
            cur_loss += 1
            cur_win = 0
            worst_streak = max(worst_streak, cur_loss)

    return {
        "total": total, "wins": wins, "winrate": winrate, "pnl": pnl,
        "ev": ev, "max_drawdown": max_drawdown,
        "best_streak": best_streak, "worst_streak": worst_streak,
    }


def load_login():
    if os.getenv("IQ_EMAIL") and os.getenv("IQ_PASSWORD"):
        return os.getenv("IQ_EMAIL"), os.getenv("IQ_PASSWORD")
    p = os.path.join(HERE, "login.txt")
    if os.path.exists(p):
        lines = [l.strip() for l in open(p, encoding="utf-8") if l.strip()]
        if len(lines) >= 2:
            return lines[0], lines[1]
    return os.getenv("IQ_EMAIL"), os.getenv("IQ_PASSWORD")


def load_tickers():
    p = os.path.join(HERE, "tickers.txt")
    if os.path.exists(p):
        return [l.strip().upper() for l in open(p) if l.strip() and not l.startswith("#")]
    return ["EURUSD"]


def make_broker(sim, on_status=None, email=None, password=None, cuenta="PRACTICE"):
    """Si se pasan email/password (los de la interfaz) se usan; si no, login.txt o variables de entorno."""
    if sim:
        b = SimBroker()
    else:
        if not (email and password):
            email, password = load_login()
        if not email or not password:
            raise RuntimeError("Falta el login: escribe correo y contraseña en la app o crea login.txt")
        b = IQBroker(email, password, cuenta)
    b.connect(on_status=on_status)
    return b


def broker_from_args(a):
    return make_broker(a.sim, on_status=lambda state, msg: ON_EVENT("conn_status", state=state, msg=msg),
                       email=getattr(a, "email", None), password=getattr(a, "password", None),
                       cuenta=getattr(a, "cuenta", "PRACTICE"))


def money_setup(b, a):
    cur = b.currency() or "USD"
    k = moneda.cop_per_unit(cur, getattr(a, "cop_rate", None))
    amount_acct = round(a.amount / k, 2)
    return k, cur, amount_acct


def cmd_backtest(a):
    b = broker_from_args(a)
    for asset in a.assets:
        if STOP.is_set(): return
        pay = b.get_payout(asset, a.expiry)
        df = b.candles_history(asset, 60, a.history)
        name, table, info = search(df, expiry_candles=a.expiry, payout=pay, cfg_filtros=cfg_filtros_de(a))
        ON_EVENT("table", asset=asset, rows=bt._num(table.round(3).to_dict("records")), name=name,
                 info=bt._num(info), payout=pay, candles=len(df))


def cmd_test_order(a):
    asset = a.assets[0]
    b = broker_from_args(a)
    k, cur, amount_acct = money_setup(b, a)
    bal0 = b.get_balance()
    ON_EVENT("balance", value=bal0 * k)
    try:
        order = b.buy(asset, amount_acct, 1, a.expiry)
    except Exception as e:
        ON_EVENT("log", text=f"✖ FALLÓ orden de prueba: {e}")
        return
    if not a.sim:
        time.sleep(a.expiry * 60 + 2)
    won, profit = b.result(order)
    bal1 = b.get_balance()
    ON_EVENT("balance", value=bal1 * k)


def cfg_filtros_de(a):
    """Config de filtros a partir de los argumentos de la sesión (todo opcional, con valores por defecto)."""
    return dict(
        volatilidad=bool(getattr(a, "filtro_volatilidad", True)),
        atr_min=float(getattr(a, "atr_min", flt.FILTROS_DEFECTO["atr_min"])),
        atr_max=float(getattr(a, "atr_max", flt.FILTROS_DEFECTO["atr_max"])),
        tendencia=bool(getattr(a, "filtro_tendencia", True)),
        horario=None,   # el horario se aplica en vivo con start_hour/end_hour (hora Colombia)
    )


def _ranking_estrategias(b, a):
    """Estrategias a usar. Con 'auto' se elige con walk-forward sobre histórico y se avisa si NO hay evidencia."""
    if a.strategy != "auto":
        return [a.strategy]
    try:
        asset0 = a.assets[0]
        pay, fuente = b.get_payout_detail(asset0, a.expiry)
        df_h = b.candles_history(asset0, 60, a.history)
        pick, top, info = search(df_h, expiry_candles=a.expiry, payout=pay, cfg_filtros=cfg_filtros_de(a))
        texto, nivel = info.get("veredicto", ("", "warn"))
        if getattr(b, "synthetic", False):
            ON_EVENT("log", text="⚠ Modo simulación: el histórico es aleatorio, la elección automática no tiene valor real.")
        else:
            icono = {"good": "✔", "warn": "⚠", "bad": "✖"}.get(nivel, "•")
            ON_EVENT("log", text=f"{icono} Validación del método automático (walk-forward, payout {pay:.0%} {fuente}): {texto}")
        ranking = [pick] + [s for s in top["strategy"].tolist() if s != pick and s in STRATEGIES] if len(top) else [pick]
        ranking = [r for r in ranking if r in STRATEGIES]
        if ranking:
            ON_EVENT("log", text=f"📊 Estrategia elegida (auto): {ranking[0]}. Candidatas: {', '.join(ranking[:5])}")
            return ranking
    except Exception as e:
        ON_EVENT("log", text=f"⚠ No se pudo calcular la elección automática ({e}); se usa rsi14_30_70")
    return ["rsi14_30_70"]


def _importe(a, balance_cuenta, amount_fijo):
    """Importe de la operación, en la moneda de la cuenta. Con risk_pct>0 es ese % del saldo ACTUAL (si el saldo baja,
    el importe baja; nunca se aumenta tras perder). Con risk_pct=0 se usa el importe fijo configurado."""
    pct = float(getattr(a, "risk_pct", 0) or 0)
    if pct > 0:
        return max(1.0, round(balance_cuenta * pct / 100, 2))   # 1 = importe mínimo habitual del bróker
    return amount_fijo


def cmd_run(a):
    b = broker_from_args(a)
    k, cur, amount_acct = money_setup(b, a)
    es_sim = bool(getattr(b, "synthetic", False))
    cuenta = "REAL" if (not es_sim and getattr(a, "cuenta", "PRACTICE") == "REAL") else "PRACTICE"

    # Activos que la librería no conoce se rechazarían una y otra vez: se descartan al inicio con aviso claro.
    desconocidos = [x for x in a.assets if b.reconocido(x) is False]
    if desconocidos:
        ON_EVENT("log", text=f"⚠ Activos no reconocidos por la librería (se omiten): {', '.join(desconocidos)}. "
                             f"Revisa el nombre exacto (ej. EURUSD-OTC).")
        a.assets = [x for x in a.assets if x not in desconocidos]
        if not a.assets:
            ON_EVENT("log", text="✖ Ningún activo válido; no se inicia el bot.")
            ON_EVENT("badge_status", state="STOPPED", text="Detenido")
            return

    start_bal = b.get_balance()
    prev = load_session_state()
    trades_list = list(prev.get("trades", [])) if prev else []   # historial acumulado entre sesiones
    trades = wins = loss_streak = 0                                # contadores de ESTA sesión
    last_t = {}
    bloqueos = {}                                                  # conteo de señales descartadas por cada filtro

    cfg_f = cfg_filtros_de(a)
    payout_min = float(getattr(a, "payout_minimo", 0.80))
    tz = int(getattr(a, "tz_offset", flt.TZ_COLOMBIA))
    rotar = bool(getattr(a, "rotar_estrategia", False)) and a.strategy == "auto"
    cache_payout = {}                                              # asset -> (instante, payout)
    en_pausa = {}                                                  # asset -> instante hasta el que no se opera
    fallos_seguidos = 0
    avisado_cerrado = {}                                           # asset -> último estado informado
    usar_noticias = bool(getattr(a, "filtro_noticias", True)) and not es_sim
    noticias_min = int(getattr(a, "noticias_minutos", 15))
    avisado_noticias = False
    ultima_alerta = None
    ultimo_chequeo_conexion = time.time()
    usar_radar = bool(getattr(a, "radar", False))
    radar_cada_s = 1800
    prox_radar = 0.0
    activos_vivos = list(a.assets)

    ranking = _ranking_estrategias(b, a)
    idx_estrategia = 0

    def payout_vigente(asset):
        t0, val = cache_payout.get(asset, (0.0, None))
        if val is None or time.time() - t0 > 60:
            val = b.get_payout(asset, a.expiry)
            cache_payout[asset] = (time.time(), val)
        return val

    def bloquear(motivo_corto, asset, detalle):
        bloqueos[motivo_corto] = bloqueos.get(motivo_corto, 0) + 1
        ON_EVENT("log", text=f"🚫 {asset}: señal descartada, {detalle}")

    ON_EVENT("balance", value=start_bal * k)
    ON_EVENT("log", text=f"✔ Conexión exitosa. Saldo disponible: {moneda.fmt(start_bal * k)}")
    if cuenta == "REAL":
        ON_EVENT("log", text=f"💰 CUENTA REAL: cada operación usa DINERO REAL. Límites de la sesión: pérdida máx. {moneda.fmt(a.max_loss)}, "
                             f"racha máx. {a.max_streak}, operaciones máx. {a.max_trades}.")
    if es_sim:
        ON_EVENT("log", text="⚠ SIMULACIÓN: cada operación se resuelve al azar (50 %). Estos resultados NO miden ninguna estrategia.")

    try:
        while not STOP.is_set():
            if STOP_SOFT.is_set():
                ON_EVENT("log", text="⚠ Parada suave: Finalizando tras operaciones activas.")
                break

            ahora_utc = datetime.now(timezone.utc)
            hora_col = flt.hora_local(ahora_utc, tz).hour
            start_h = getattr(a, "start_hour", 0)
            end_h = getattr(a, "end_hour", 24)
            if not flt.en_horario(hora_col, start_h, end_h):
                ON_EVENT("badge_status", state="PAUSED_LIMIT", text="Fuera de Horario")
                time.sleep(5)
                continue

            if not es_sim and time.time() - ultimo_chequeo_conexion > 60:
                ultimo_chequeo_conexion = time.time()
                if not b.asegurar_conexion():
                    ON_EVENT("conn_status", state="DISCONNECTED", msg="Sin conexión con el bróker")
                    ON_EVENT("log", text="⚠ Sin conexión con el bróker; se reintenta en 1 min.")
                    time.sleep(10)
                    continue

            if usar_radar and time.time() >= prox_radar:
                prox_radar = time.time() + radar_cada_s
                exigir = bool(getattr(a, "radar_evidencia", True)) and not es_sim
                try:
                    elegidos, filas = plan_mod.radar(b, a.assets, a.expiry, payout_min, exigir, cfg_f, a.history,
                                                     int(getattr(a, "radar_max", 3)))
                    activos_vivos = elegidos
                    resumen = "; ".join(f"{f['asset']}: {f.get('motivo', '')[:70]}" for f in filas if f["asset"] not in elegidos)
                    ON_EVENT("log", text=f"📡 Radar: operando {', '.join(elegidos) if elegidos else 'ningún activo'} "
                                         f"de {len(a.assets)} revisados"
                                         + (" (exige ventaja demostrada fuera de muestra)." if exigir else ".")
                                         + (f" Descartados → {resumen}" if resumen else ""))
                except Exception as e:
                    ON_EVENT("log", text=f"⚠ El radar falló ({e}); se conservan los activos anteriores.")
            if not activos_vivos:
                ON_EVENT("badge_status", state="PAUSED_LIMIT", text="Radar: sin activos aptos")
                time.sleep(5)
                continue

            for asset in activos_vivos:
                if STOP.is_set(): break

                if not es_sim and not flt.mercado_abierto(asset, ahora_utc):
                    ON_EVENT("badge_status", state="PAUSED_LIMIT", text="Mercado cerrado")
                    continue

                try:
                    df = b.candles(asset, 60, 200)
                except Exception as e:
                    ON_EVENT("log", text=f"⚠ Error leyendo velas de {asset}: {e}")
                    continue

                if "t" in df:
                    t = int(df["t"].iloc[-1])
                    if last_t.get(asset) == t: continue
                    last_t[asset] = t

                strat_name = ranking[idx_estrategia]
                sig = int(STRATEGIES[strat_name](df).iloc[-1])

                ON_EVENT("log", text=f"🔍 Escaneando {asset} con estrategia {strat_name}... (Señal: {sig})")

                if sig == 0: continue

                # ── ¿Se puede operar ahora este activo? ─────────────────────
                if time.time() < en_pausa.get(asset, 0):
                    bloquear("activo en pausa", asset, "activo en pausa tras un rechazo del bróker")
                    continue
                abierto = b.abierto(asset, a.expiry)
                if abierto is False:
                    if avisado_cerrado.get(asset) is not False:
                        ON_EVENT("log", text=f"⏸ {asset} no está disponible en el bróker para {a.expiry} min ahora; se esperan señales cuando reabra.")
                    avisado_cerrado[asset] = False
                    bloqueos["activo cerrado"] = bloqueos.get("activo cerrado", 0) + 1
                    continue
                avisado_cerrado[asset] = True

                # ── Noticias de impacto alto ────────────────────────────────
                if usar_noticias and not asset.upper().endswith("-OTC"):    # OTC: precio del bróker, no reacciona a noticias reales
                    eventos, err_cal = noticias.cargar_eventos()
                    if eventos is None and not avisado_noticias:
                        ON_EVENT("log", text=f"⚠ Filtro de noticias sin calendario ({err_cal}); se opera sin él hasta que haya datos.")
                        avisado_noticias = True
                    ev = noticias.evento_cercano(asset, eventos, a.expiry, noticias_min, noticias_min, ahora_utc=ahora_utc)
                    if ev:
                        bloquear("noticia", asset, noticias.motivo(ev, tz=tz))
                        continue

                # ── Filtros de contexto ─────────────────────────────────────
                try:
                    payout_now = payout_vigente(asset)
                except Exception:
                    payout_now = 0.80
                if payout_now < payout_min:
                    bloquear("payout", asset, f"payout {payout_now:.0%} < mínimo {payout_min:.0%} "
                                              f"(equilibrio {bt.breakeven(payout_now):.1%})")
                    continue

                df_tf = None
                if cfg_f["tendencia"]:
                    try:
                        df_tf = b.candles(asset, flt.TF_SUPERIOR_SEG, 120)
                    except Exception:
                        df_tf = None            # sin datos de 15 min el filtro no bloquea (se registra tendencia 0)
                permitido, motivo, ctx = flt.evaluar_en_vivo(df, sig, cfg_f, df_tf)
                if not permitido:
                    bloquear(motivo.split(" (")[0], asset, motivo)
                    continue

                provider = getattr(a, "ai", "none")
                ok, why = ai_veto(df, sig, asset, provider, strat_name) if provider != "none" else (True, "sin IA")
                # La IA cuenta como usada solo si realmente respondió (no si falló o no hay clave)
                ai_used = provider if (provider != "none" and not why.startswith(("IA no disponible", "IA desactivada"))) else "none"
                if not ok:
                    ON_EVENT("log", text=f"🛡 Filtro IA vetó la operación en {asset}: {why}")
                    ON_EVENT("ai_veto", asset=asset, direction=sig, reason=why)
                    continue

                # ── Aprobación manual (opt-in) ──────────────────────────────
                if getattr(a, "aprobar_manual", False):
                    if not _pedir_aprobacion(asset, sig, strat_name, int(getattr(a, "aprobacion_segundos", APROBACION_S))):
                        ON_EVENT("log", text=f"✋ Señal en {asset} no aprobada (rechazada o sin respuesta a tiempo); se omite.")
                        continue

                # ── Importe: % del saldo, y SOLO se reduce tras rachas en contra (nunca martingala) ──
                current_amount = _importe(a, b.get_balance(), amount_acct)
                if loss_streak >= getattr(a, "risk_streak_trigger", 2):
                    reduction_pct = getattr(a, "risk_reduction_pct", 50)
                    current_amount = max(1.0, round(current_amount * (1 - reduction_pct / 100), 2))
                    ON_EVENT("log", text=f"📉 Riesgo reducido por racha en contra: {current_amount} {cur}")

                ON_EVENT("badge_status", state="TRADE_IN_PROGRESS", text="Operación en Curso")
                try:
                    order = b.buy(asset, current_amount, sig, a.expiry)
                    fallos_seguidos = 0
                    ON_EVENT("log", text=f"🚀 Orden enviada en {asset} ({'CALL' if sig==1 else 'PUT'}) por {current_amount} {cur}. Esperando cierre...")
                except Exception as e:
                    fallos_seguidos += 1
                    rechazo = isinstance(e, OrdenRechazada)
                    ON_EVENT("badge_status", state="WAITING", text="Analizando Mercado")
                    if fallos_seguidos >= MAX_FALLOS_SEGUIDOS:
                        ON_EVENT("log", text=f"🚨 {fallos_seguidos} órdenes seguidas fallaron (última: {e}). Se detiene la sesión; revisa el bróker.")
                        ON_EVENT("conn_status", state="DISCONNECTED", msg="Órdenes rechazadas")
                        return
                    if rechazo:
                        en_pausa[asset] = time.time() + ENFRIAMIENTO_RECHAZO_S
                        ON_EVENT("log", text=f"⚠ Orden rechazada en {asset} ({e}). Se omite esta señal y {asset} queda en pausa "
                                             f"{ENFRIAMIENTO_RECHAZO_S // 60} min. Fallos seguidos: {fallos_seguidos}/{MAX_FALLOS_SEGUIDOS}.")
                    else:
                        ON_EVENT("log", text=f"⚠ No se pudo enviar la orden en {asset} ({e}). Se omite la señal. "
                                             f"Fallos seguidos: {fallos_seguidos}/{MAX_FALLOS_SEGUIDOS}.")
                    continue

                if not a.sim: time.sleep(a.expiry * 60 + 2)

                try:
                    won, profit = b.result(order)
                except Exception as e:
                    ON_EVENT("log", text=f"🚨 ALERTA CRÍTICA: Estado incierto ({e})")
                    return

                trades += 1
                wins += bool(won)
                loss_streak = 0 if won else loss_streak + 1
                bal = b.get_balance()
                pnl = (bal - start_bal) * k

                trade_data = {
                    "asset": asset, "strategy": strat_name, "direction": sig,
                    "won": bool(won), "profit": profit * k, "trades": trades, "ai": ai_used,
                    "wins": wins, "pnl": pnl, "balance": bal * k,
                    "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "indicators": {"price": float(df["close"].iloc[-1]), "reason": why},
                    "snapshot": df.tail(15).to_dict(orient="records"),
                    # Contexto para analizar después en qué condiciones se gana o se pierde:
                    "sim": es_sim, "cuenta": cuenta, "payout": float(payout_now), "expiry": int(a.expiry),
                    "contexto": {**ctx, "hora_col": hora_col, "dia_semana": ahora_utc.weekday(),
                                 "importe": current_amount},
                }

                trades_list.append(trade_data)
                save_session_state(a, trades_list)
                ON_EVENT("trade", **trade_data)
                ON_EVENT("badge_status", state="WAITING", text="Analizando Mercado")

                # Diario: alerta estadística (solo avisa; la decisión de parar es de la persona)
                if not es_sim and len(trades_list) % 10 == 0:
                    al = analisis.alerta_diario(trades_list, strat_name)
                    if al["nivel"] == "alerta" or (al["nivel"] != ultima_alerta):
                        ON_EVENT("log", text=al["texto"])
                    ultima_alerta = al["nivel"]

                # Rotación (opt-in): cambiar de estrategia tras perder es el sesgo del jugador, por eso está
                # desactivada por defecto. Se evalúa una vez por operación, tras cada pérdida par seguida.
                if rotar and len(ranking) > 1 and loss_streak >= 2 and loss_streak % 2 == 0:
                    idx_estrategia = (idx_estrategia + 1) % len(ranking)
                    ON_EVENT("log", text=f"🔄 Cambio de estrategia a {ranking[idx_estrategia]}")

                if pnl <= -a.max_loss or loss_streak >= a.max_streak or trades >= a.max_trades:
                    ON_EVENT("log", text="🛑 Límite de sesión o pérdidas alcanzado."
                                         + (f" Señales descartadas por filtros: {bloqueos}" if bloqueos else ""))
                    ON_EVENT("badge_status", state="PAUSED_LIMIT", text="Pausado por Límite")
                    return

            time.sleep(1)

    except Exception as e:
        ON_EVENT("log", text=f"✖ Error en ejecución: {e}")
