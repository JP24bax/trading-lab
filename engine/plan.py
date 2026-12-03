"""Plan del día: un resumen honesto, ANTES de operar, de qué activos están disponibles, qué dice la evidencia
(walk-forward) y qué advertencias hay. No decide nada por sí solo: la persona aprueba o ajusta.

Reglas: sin datos suficientes no se recomienda nada; los datos sintéticos nunca producen una recomendación."""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timedelta, timezone

import analisis
import backtest as bt
import filtros as flt
import noticias

DATA_DIR = os.environ.get("TRADINGLAB_DATA_DIR", os.path.dirname(os.path.abspath(__file__)))
PLAN_FILE = os.path.join(DATA_DIR, "plan_dia.json")

NIVEL_ORDEN = {"bad": 0, "warn": 1, "good": 2}


def _evaluar_activo(b, asset, expiry, payout_min, cfg_f, history, margen_payout=0.02, con_evidencia=True):
    fila = {"asset": asset, "otc": asset.upper().endswith("-OTC")}
    ahora = datetime.now(timezone.utc)
    fila["mercado_abierto"] = flt.mercado_abierto(asset, ahora)
    try:
        ab = b.abierto(asset, expiry)
        fila["broker_abierto"] = ab
    except Exception:
        fila["broker_abierto"] = None
    try:
        pay, fuente = b.get_payout_detail(asset)
    except Exception as e:
        return {**fila, "nivel": "bad", "motivo": f"No se pudo leer el payout: {e}"}
    fila.update(payout=pay, payout_fuente=fuente, equilibrio=bt.breakeven(pay))
    if pay < payout_min:
        return {**fila, "nivel": "bad", "motivo": f"Payout {pay:.0%} < mínimo {payout_min:.0%}: el equilibrio sube a {bt.breakeven(pay):.1%}."}
    if not fila["mercado_abierto"] or fila["broker_abierto"] is False:
        return {**fila, "nivel": "bad", "motivo": "Cerrado ahora mismo."}
    if not con_evidencia:
        return {**fila, "nivel": "warn", "motivo": "Disponible (evidencia no evaluada)."}
    try:
        df = b.candles_history(asset, 60, history)
        if len(df) < 600:
            return {**fila, "nivel": "warn", "motivo": f"Histórico insuficiente ({len(df)} velas)."}
        sint = bool(getattr(b, "synthetic", False))
        a = bt.analisis_completo(df, expiry, max(0.5, pay - margen_payout), cfg_f, comparar=False, sintetico=sint)
    except Exception as e:
        return {**fila, "nivel": "warn", "motivo": f"No se pudo analizar: {e}"}
    texto, nivel = a["veredicto"]
    actual = a["actual"]
    fila.update(nivel=nivel, motivo=texto, estrategia=(actual[0] if actual else None),
                oos=bt._num({k: a["walk"]["oos"].get(k) for k in ("n", "winrate", "p", "ev")}),
                sintetico=sint)
    return fila


def radar(b, universo, expiry=1, payout_min=0.80, exigir_evidencia=True, cfg_f=None, history=5000, max_activos=3):
    """Radar multi-activo: de un universo de activos devuelve (elegidos, filas). Descarta cerrados y con payout bajo;
    si exigir_evidencia, deja solo los que tienen ventaja walk-forward demostrada fuera de muestra. Ordena por payout
    (a más payout, menor equilibrio) y limita a max_activos para no dispersar la muestra de la demo."""
    cfg = cfg_f if cfg_f is not None else flt.FILTROS_DEFECTO
    filas = [_evaluar_activo(b, x, expiry, payout_min, cfg, history, con_evidencia=exigir_evidencia) for x in universo]
    aptos = [f for f in filas if f.get("nivel") == ("good" if exigir_evidencia else "warn") and f.get("payout")]
    aptos.sort(key=lambda f: -f["payout"])
    return [f["asset"] for f in aptos[:max_activos]], filas


def construir_plan(b, assets, expiry=1, payout_min=0.80, cfg_f=None, history=5000, trades=None,
                   start_hour=0, end_hour=24, tz=flt.TZ_COLOMBIA):
    ahora = datetime.now(timezone.utc)
    hora = flt.hora_local(ahora, tz).hour
    sint = bool(getattr(b, "synthetic", False))
    filas = [_evaluar_activo(b, x, expiry, payout_min, cfg_f if cfg_f is not None else flt.FILTROS_DEFECTO, history)
             for x in assets]
    filas.sort(key=lambda f: -NIVEL_ORDEN.get(f.get("nivel"), 0))
    trades = trades or []
    demo = analisis.veredicto_demo(trades)
    alerta = analisis.alerta_diario(trades, demo.get("estrategia"))

    avisos = []
    if sint:
        avisos.append("Datos SINTÉTICOS: ninguna estrategia puede tener ventaja; el plan solo sirve para probar la interfaz.")
    if not flt.en_horario(hora, start_hour, end_hour):
        avisos.append(f"Ahora son las {hora:02d}h (hora local) y tu ventana de operación es {start_hour}h–{end_hour}h.")
    if any(x.upper().endswith("-OTC") for x in assets):
        avisos.append("Activos OTC: cotizan 24/7 pero el precio lo genera el bróker (no es el mercado real) y suele pagar menos. "
                      "Los resultados de OTC no se pueden extrapolar al mercado regular: mídelos por separado.")
    if alerta["nivel"] == "alerta":
        avisos.append(alerta["texto"])
    if demo.get("nivel") != "good":
        avisos.append("La puerta de demo aún no respalda dinero real: " + demo["texto"])
    if not sint:
        eventos, err = noticias.cargar_eventos()
        if eventos is None:
            avisos.append(f"No se pudo leer el calendario económico ({err}): revisa las noticias a mano.")
        else:
            for e in noticias.eventos_de_hoy(assets, eventos, tz):
                avisos.append(f"Noticia de impacto alto hoy {e['hora_local']} (hora local): {e['moneda']} {e['titulo']}. "
                              f"El bot no opera esos activos ±15 min.")
    recomendados = [f["asset"] for f in filas if f.get("nivel") == "good"]
    if not recomendados and not sint:
        avisos.append("Ningún activo tiene ventaja demostrada fuera de muestra hoy. Lo más sensato es no operar o seguir solo en demo.")
    return {
        "generado": ahora.isoformat(timespec="seconds"),
        "hora_local": hora, "sintetico": sint,
        "recomendados": recomendados,
        "activos": filas,
        "demo": demo, "alerta": alerta,
        "avisos": avisos,
    }


def guardar_plan(plan):
    try:
        tmp = PLAN_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(bt._num(plan), f, ensure_ascii=False)
        os.replace(tmp, PLAN_FILE)
    except OSError:
        pass


def ultimo_plan():
    try:
        with open(PLAN_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def segundos_hasta(hora_local_objetivo, minuto=0, tz=flt.TZ_COLOMBIA, ahora_utc=None):
    """Segundos hasta la próxima ocurrencia de hh:mm en la hora local indicada."""
    ahora_utc = ahora_utc or datetime.now(timezone.utc)
    loc = flt.hora_local(ahora_utc, tz)
    objetivo = loc.replace(hour=hora_local_objetivo, minute=minuto, second=0, microsecond=0)
    if objetivo <= loc:
        objetivo = objetivo + timedelta(days=1)
    return (objetivo - loc).total_seconds()
