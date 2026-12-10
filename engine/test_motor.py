"""Pruebas del motor. Ejecutar desde engine/:  python test_motor.py   (o: python -m pytest test_motor.py)

Cubren lo que más fácil se rompe en silencio: mirar al futuro (look-ahead), falsos positivos por comparaciones
múltiples, calendario/horarios, tamaño de las operaciones y la puerta de la cuenta demo."""
import math
import os
import sys
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import analisis
import backtest as bt
import filtros as flt


def serie(n, seed, phi=0.0, sigma=0.0004, t0=1_760_000_000):
    """Serie sintética de velas de 1 min. phi<0 mete reversión a la media (una ventaja real y pequeña)."""
    rng = np.random.default_rng(seed)
    e = rng.normal(0, sigma, n)
    r = np.zeros(n)
    for i in range(1, n):
        r[i] = phi * r[i - 1] + e[i]
    c = 1.10 * np.exp(np.cumsum(r))
    o = np.r_[1.10, c[:-1]]
    h = np.maximum(o, c) + abs(rng.normal(0, sigma / 4, n))
    l = np.minimum(o, c) - abs(rng.normal(0, sigma / 4, n))
    return pd.DataFrame(dict(open=o, high=h, low=l, close=c, t=(t0 // 60 * 60) + np.arange(n) * 60))


# ── Estadística ─────────────────────────────────────────────────────────────
def test_breakeven_y_p_value():
    assert abs(bt.breakeven(0.85) - 0.5405) < 1e-4
    assert abs(bt.p_value(0.0) - 0.5) < 1e-9
    assert abs(bt.p_value(1.645) - 0.05) < 1e-3


def test_holm():
    aj = bt.holm([0.01, 0.04, 0.03, 0.005])
    assert np.allclose(aj, [0.03, 0.06, 0.06, 0.02])          # ejemplo clásico de Holm
    assert all(0 <= x <= 1 for x in bt.holm([0.9, 0.99, 0.5]))


def test_empate_no_cuenta_como_perdida():
    df = pd.DataFrame({"close": [1.0, 1.0, 1.1, 1.0]})
    res, op = bt.resultados(df, np.array([1, 1, -1, 0]), expiry_candles=1)
    # vela0: CALL, sube 0 -> empate | vela1: CALL, sube -> gana | vela2: PUT, baja -> gana | vela3: sin futuro
    assert list(res[:3]) == [0, 1, 1] and list(op) == [True, True, True, False]
    st = bt.estadisticas(res, op, 0.85)
    assert st["ties"] == 1 and st["losses"] == 0 and abs(st["pnl"] - 1.7) < 1e-9


# ── Sin mirar al futuro ─────────────────────────────────────────────────────
def test_filtros_son_causales():
    df = serie(3000, 7)
    completo_t = flt.tendencia_desde_1m(df)
    completo_r = flt.atr_ratio(df).to_numpy()
    for k in (1200, 1777, 2500):
        parcial_t = flt.tendencia_desde_1m(df.iloc[:k])
        parcial_r = flt.atr_ratio(df.iloc[:k]).to_numpy()
        assert np.array_equal(completo_t[:k], parcial_t), "la tendencia de 15m usa datos futuros"
        assert np.allclose(completo_r[:k], parcial_r, equal_nan=True), "el ATR usa datos futuros"


def test_ventanas_walk_forward_sin_solape():
    for i, j, m in bt._ventanas(5000, 1500, 500):
        assert i < j < m and (m - j) == 500 and (j - i) == 1500
    tests = [(j, m) for _, j, m in bt._ventanas(5000, 1500, 500)]
    assert all(tests[k][1] <= tests[k + 1][0] for k in range(len(tests) - 1)), "las ventanas de prueba se solapan"


def test_ruido_no_da_ventaja_demostrada():
    """En ruido puro el veredicto no puede ser 'good' (con 12 series la probabilidad de un falso positivo es baja
    por diseño: el p-valor se ajusta por las 92 estrategias y se exige validación fuera de muestra)."""
    for seed in range(40, 52):
        a = bt.analisis_completo(serie(5000, seed), 1, 0.85, flt.FILTROS_DEFECTO, comparar=False)
        assert a["veredicto"][1] != "good", f"falso positivo con la semilla {seed}"
        if len(a["top"]):
            assert a["top"].iloc[0]["p_ajustado"] >= 0.05, f"Holm declaró significativa una serie aleatoria ({seed})"


def test_ventaja_plantada_se_detecta():
    """Con reversión a la media real, el walk-forward debe superar el equilibrio fuera de muestra."""
    wr = []
    for seed in range(500, 506):
        a = bt.analisis_completo(serie(5000, seed, phi=-0.2), 1, 0.85, None, comparar=False)
        wr.append(a["walk"]["oos"]["winrate"])
    assert np.mean(wr) > 0.55, f"no detecta una ventaja real (win rate OOS medio {np.mean(wr):.3f})"


def test_sintetico_siempre_advierte():
    res = {"n": 500, "winrate": 0.7, "ev": 0.2, "p": 0.0001, "z": 5}
    assert bt.verdict(res, 0.85, sintetico=True)[1] == "warn"


# ── Calendario y horarios ───────────────────────────────────────────────────
def _utc(y, mo, d, h, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=timezone.utc)


def test_mercado_abierto():
    assert flt.mercado_abierto("EURUSD", _utc(2026, 10, 28, 15))           # miércoles
    assert not flt.mercado_abierto("EURUSD", _utc(2026, 10, 31, 15))       # sábado
    assert not flt.mercado_abierto("EURUSD", _utc(2026, 10, 30, 22, 30))   # viernes tarde
    assert not flt.mercado_abierto("EURUSD", _utc(2026, 11, 1, 21, 59))    # domingo antes de abrir
    assert flt.mercado_abierto("EURUSD", _utc(2026, 11, 1, 22, 0))         # domingo apertura
    assert flt.mercado_abierto("EURUSD-OTC", _utc(2026, 10, 31, 15))       # OTC 24/7


def test_en_horario():
    assert flt.en_horario(3, 0, 24) and flt.en_horario(8, 8, 16) and not flt.en_horario(16, 8, 16)
    assert flt.en_horario(23, 22, 6) and flt.en_horario(5, 22, 6) and not flt.en_horario(12, 22, 6)


def test_hora_colombia():
    assert flt.hora_local(_utc(2026, 10, 31, 16), -5).hour == 11


# ── Importe ─────────────────────────────────────────────────────────────────
def test_importe_porcentaje_y_nunca_sube_tras_perder():
    from types import SimpleNamespace
    import bot
    a = SimpleNamespace(risk_pct=1.0)
    saldo, previo, ganada_ant = 1000.0, None, True
    for gana in (False, False, False, True, False, False):
        imp = bot._importe(a, saldo, 99.0)
        assert abs(imp - max(1.0, round(saldo * 0.01, 2))) < 1e-9
        if previo is not None and not ganada_ant:
            assert imp <= previo + 1e-9, "el importe subió tras una pérdida (martingala)"
        previo, ganada_ant = imp, gana
        saldo += imp * 0.85 if gana else -imp
    assert bot._importe(SimpleNamespace(risk_pct=0), 1000.0, 7.5) == 7.5      # 0 = importe fijo


# ── Puerta de la demo ───────────────────────────────────────────────────────
def _trades(n, wr, sim=False, estrategia="rsi14_30_70", payout=0.85):
    rng = np.random.default_rng(1)
    gana = np.zeros(n, dtype=bool)
    gana[:int(round(n * wr))] = True
    rng.shuffle(gana)
    return [{"won": bool(g), "sim": sim, "payout": payout, "strategy": estrategia, "asset": "EURUSD", "direction": 1}
            for g in gana]


def test_puerta_demo():
    v = analisis.veredicto_demo(_trades(500, 0.9, sim=True))
    assert v["contadas"] == 0 and v["nivel"] == "warn", "las operaciones simuladas no deben contar"
    v = analisis.veredicto_demo([{**t, "sim": None} for t in _trades(300, 0.9)])
    assert v["contadas"] == 0, "origen desconocido no debe contar"
    assert analisis.veredicto_demo(_trades(60, 0.8))["nivel"] == "warn"            # muestra insuficiente
    assert analisis.veredicto_demo(_trades(250, 0.50))["nivel"] == "bad"           # bajo el equilibrio
    assert analisis.veredicto_demo(_trades(250, 0.55))["nivel"] == "warn"          # supera equilibrio, p alto
    assert analisis.veredicto_demo(_trades(250, 0.66))["nivel"] == "good"          # ventaja clara
    assert analisis.veredicto_demo(_trades(120, 0.70))["nivel"] == "warn"          # prometedor pero <200


def test_grupos_pequenos_son_ruido():
    ts = _trades(150, 0.6)
    for i, t in enumerate(ts):
        t["contexto"] = {"hora_col": 9 if i < 120 else 10, "atr_ratio": 1.0, "tendencia_tf": 1}
    an = analisis.analizar_operaciones(ts)
    horas = {f["grupo"]: f for f in an["dimensiones"]["hora"]}
    assert horas["09h"]["suficiente"] and not horas["10h"]["suficiente"]
    assert horas["10h"]["lectura"].startswith("ruido")



# ── Robustez ante rechazos del bróker ───────────────────────────────────────
def _correr_bot(broker, max_trades=2, espera_max=40, parar_a_los=None, assets=None, radar=False, aprobar=False, cuenta="PRACTICE"):
    """Ejecuta cmd_run con un bróker de prueba y devuelve (logs, hilos_ok). No toca session_state.json real."""
    import tempfile
    import threading
    import time as _t
    from types import SimpleNamespace
    import bot
    from strategies import STRATEGIES

    logs = []
    viejo = (bot.ON_EVENT, bot.STATE_FILE, bot.broker_from_args, bot.ENFRIAMIENTO_RECHAZO_S, dict(STRATEGIES))
    bot.ON_EVENT = lambda kind, **d: logs.append(d.get("text", "")) if kind == "log" else None
    bot.STATE_FILE = os.path.join(tempfile.mkdtemp(), "estado.json")
    bot.broker_from_args = lambda a: broker
    bot.ENFRIAMIENTO_RECHAZO_S = 0
    STRATEGIES["_siempre_call"] = lambda df: pd.Series(1, index=df.index)
    a = SimpleNamespace(sim=True, assets=assets or ["EURUSD"], amount=5000, expiry=1, history=600, strategy="_siempre_call",
                        max_loss=10**9, max_streak=99, max_trades=max_trades, risk_pct=1.0,
                        filtro_volatilidad=False, filtro_tendencia=False, payout_minimo=(0.8 if radar else 0.5), ai="none",
                        radar=radar, radar_max=3, radar_evidencia=False,
                        aprobar_manual=aprobar, aprobacion_segundos=2, cuenta=cuenta)
    bot.STOP.clear()
    if parar_a_los:
        threading.Timer(parar_a_los, bot.STOP.set).start()
    hilo = threading.Thread(target=bot.cmd_run, args=(a,), daemon=True)
    try:
        hilo.start()
        hilo.join(espera_max)
        vivo = hilo.is_alive()
        bot.STOP.set()
        hilo.join(5)
    finally:
        bot.ON_EVENT, bot.STATE_FILE, bot.broker_from_args, bot.ENFRIAMIENTO_RECHAZO_S = viejo[:4]
        STRATEGIES.clear()
        STRATEGIES.update(viejo[4])
        bot.STOP.clear()
    return logs, not vivo


def test_un_rechazo_no_para_la_sesion():
    from broker import OrdenRechazada, SimBroker

    class Inestable(SimBroker):
        compras = 0

        def buy(self, *a, **k):
            Inestable.compras += 1
            if Inestable.compras <= 2:
                raise OrdenRechazada("Orden rechazada por el bróker. Motivo/ID: Cannot purchase an option (the asset is not available at the moment.)")
            return super().buy(*a, **k)

    logs, termino = _correr_bot(Inestable(), max_trades=2)
    assert termino, "la sesión no terminó sola"
    assert sum("rechazada" in l for l in logs) == 2, "debía registrar los 2 rechazos"
    assert sum("Orden enviada" in l for l in logs) >= 2, "tras los rechazos debía seguir operando"
    assert any("Límite de sesión" in l for l in logs), "debía llegar al límite de operaciones, no abortar por el rechazo"


def test_muchos_fallos_seguidos_detienen_la_sesion():
    from broker import OrdenRechazada, SimBroker

    class Roto(SimBroker):
        def buy(self, *a, **k):
            raise OrdenRechazada("rechazo permanente")

    logs, termino = _correr_bot(Roto(), max_trades=5)
    assert termino
    assert any("órdenes seguidas fallaron" in l for l in logs)


def test_activo_cerrado_no_envia_ordenes():
    from broker import SimBroker

    class Cerrado(SimBroker):
        intentos = 0

        def abierto(self, asset, minutes=1):
            return False

        def buy(self, *a, **k):
            Cerrado.intentos += 1
            return super().buy(*a, **k)

    logs, _ = _correr_bot(Cerrado(), max_trades=5, parar_a_los=4)
    assert Cerrado.intentos == 0, "se intentó comprar en un activo cerrado"
    assert sum("no está disponible" in l for l in logs) == 1, "el aviso debe salir una sola vez, no cada vela"


# ── Token de acceso ─────────────────────────────────────────────────────────
def test_token_de_acceso():
    from fastapi.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect
    import web_service as ws

    viejo = os.environ.get("TRADINGLAB_TOKEN")
    try:
        os.environ.pop("TRADINGLAB_TOKEN", None)
        with TestClient(ws.app) as c:
            assert c.get("/strategies").status_code == 200, "sin token configurado todo debe seguir abierto"
            assert c.get("/health").json()["auth"] is False

        os.environ["TRADINGLAB_TOKEN"] = "secreto-123"
        with TestClient(ws.app) as c:
            assert c.get("/strategies").status_code == 401
            assert c.get("/strategies", headers={"X-TradingLab-Token": "mal"}).status_code == 401
            assert c.get("/strategies", headers={"X-TradingLab-Token": "secreto-123"}).status_code == 200
            assert c.post("/session/stop", json={"modo": "now"}).status_code == 401
            assert c.get("/session/state").status_code == 401, "las operaciones no deben leerse sin token"
            h = c.get("/health")
            assert h.status_code == 200 and h.json()["auth"] is True        # /health queda abierto
            pre = c.options("/strategies", headers={"Origin": "http://localhost:3000",
                                                    "Access-Control-Request-Method": "GET",
                                                    "Access-Control-Request-Headers": "x-tradinglab-token"})
            assert pre.status_code == 200, "el preflight CORS no debe pedir token"
            r = c.get("/strategies", headers={"Origin": "http://localhost:3000"})
            assert r.headers.get("access-control-allow-origin") == "http://localhost:3000", "el 401 debe llevar cabeceras CORS"
            try:
                with c.websocket_connect("/ws?token=mal") as w:
                    w.receive_text()
                assert False, "el WebSocket aceptó un token incorrecto"
            except WebSocketDisconnect as e:
                assert e.code == 4401
            with c.websocket_connect("/ws?token=secreto-123") as w:
                assert '"kind": "init"' in w.receive_text()
    finally:
        if viejo is None:
            os.environ.pop("TRADINGLAB_TOKEN", None)
        else:
            os.environ["TRADINGLAB_TOKEN"] = viejo

def _ops(n, wins, estrategia="rsi14_30_70", sim=False):
    return [dict(sim=sim, strategy=estrategia, direction=1, won=i < wins, payout=0.85) for i in range(n)]


def test_alerta_diario_exige_muestra_y_significancia():
    # mala racha corta: NO alerta
    assert analisis.alerta_diario(_ops(40, 10), "rsi14_30_70")["nivel"] == "info"
    # 200 ops con 40 % (equilibrio 54 %): alerta
    assert analisis.alerta_diario(_ops(200, 80), "rsi14_30_70")["nivel"] == "alerta"
    # 200 ops con 52 %: por debajo del equilibrio pero compatible con el azar: NO alerta
    assert analisis.alerta_diario(_ops(200, 104), "rsi14_30_70")["nivel"] == "ok"
    # las simuladas no cuentan
    assert analisis.alerta_diario(_ops(200, 80, sim=True), "rsi14_30_70")["nivel"] == "info"


def test_plan_del_dia_sintetico_no_recomienda():
    import plan
    from broker import SimBroker
    p = plan.construir_plan(SimBroker(), ["EURUSD"], history=1500, trades=[])
    assert p["sintetico"] and p["recomendados"] == []
    assert any("SINTÉTICOS" in a for a in p["avisos"])
    assert p["activos"][0]["asset"] == "EURUSD"


def test_plan_activo_con_payout_bajo_se_descarta():
    import plan
    from broker import SimBroker
    b = SimBroker()
    b.get_payout_detail = lambda asset, minutes=1: (0.70, "real")
    f = plan._evaluar_activo(b, "EURUSD", 1, 0.80, None, 1500)
    assert f["nivel"] == "bad" and "Payout" in f["motivo"]


def test_segundos_hasta_hora_local():
    import plan
    ahora = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)      # 07:00 en Colombia
    assert plan.segundos_hasta(8, 30, ahora_utc=ahora) == 90 * 60
    assert plan.segundos_hasta(6, 0, ahora_utc=ahora) == 23 * 3600


def test_filtro_noticias():
    import noticias
    ahora = datetime(2026, 12, 4, 13, 30, tzinfo=timezone.utc)          # 08:30 Colombia
    crudo = [{"date": "2026-12-04T08:30:00-05:00", "country": "USD", "impact": "High", "title": "Non-Farm Payrolls"},
             {"date": "2026-12-04T08:35:00-05:00", "country": "JPY", "impact": "High", "title": "otro"},
             {"date": "2026-12-04T08:31:00-05:00", "country": "USD", "impact": "Low", "title": "menor"}]
    ev = noticias._parsear(crudo)
    assert noticias.monedas_de("EURUSD-OTC") == {"EUR", "USD"}
    assert noticias.evento_cercano("EURUSD", ev, 1, 15, 15, ahora_utc=ahora)["titulo"] == "Non-Farm Payrolls"
    assert noticias.evento_cercano("EURGBP", ev, 1, 15, 15, ahora_utc=ahora) is None        # moneda no afectada
    assert noticias.evento_cercano("EURUSD", ev, 1, 15, 15, ahora_utc=ahora + timedelta(minutes=40)) is None
    assert noticias.evento_cercano("EURUSD", ev, 1, 15, 15, ahora_utc=ahora + timedelta(minutes=14)) is not None
    assert len(noticias.eventos_de_hoy(["EURUSD"], ev, ahora_utc=ahora)) == 1                # solo impacto alto


def test_bot_no_opera_en_noticia_de_impacto_alto():
    import noticias
    from broker import SimBroker

    class Real(SimBroker):
        synthetic = False
        intentos = 0

        def buy(self, *a, **k):
            Real.intentos += 1
            return super().buy(*a, **k)

    ahora = datetime.now(timezone.utc)
    crudo = [{"date": (ahora + timedelta(minutes=5)).isoformat(), "country": "USD", "impact": "High", "title": "NFP"}]
    noticias.cargar_eventos(forzar=True, descargar=lambda: crudo)
    viejo_abierto = flt.mercado_abierto
    flt.mercado_abierto = lambda *a, **k: True          # que la prueba no dependa del día de la semana
    try:
        logs, _ = _correr_bot(Real(), max_trades=3, parar_a_los=4, assets=["EURUSD"])
    finally:
        flt.mercado_abierto = viejo_abierto
        noticias._cache.update(t=0.0, eventos=None, error=None)
    assert Real.intentos == 0, "operó cerca de una noticia de impacto alto"
    assert any("noticia de impacto alto" in l for l in logs)


def test_radar_filtra_por_payout_y_evidencia():
    import plan
    from broker import SimBroker
    b = SimBroker()
    pagos = {"AAA": 0.70, "BBB": 0.88, "CCC": 0.82}
    b.get_payout_detail = lambda asset, minutes=1: (pagos[asset], "real")
    # sin exigir evidencia: solo disponibilidad y payout >= mínimo, ordenados por payout
    el, filas = plan.radar(b, ["AAA", "CCC", "BBB"], 1, 0.80, exigir_evidencia=False, max_activos=5)
    assert el == ["BBB", "CCC"]
    el, _ = plan.radar(b, ["AAA", "CCC", "BBB"], 1, 0.80, exigir_evidencia=False, max_activos=1)
    assert el == ["BBB"]
    # exigiendo evidencia con datos sintéticos (ruido): ninguno pasa
    el, _ = plan.radar(b, ["BBB", "CCC"], 1, 0.80, exigir_evidencia=True, history=1500)
    assert el == []


def test_bot_con_radar_sin_activos_aptos_no_opera():
    from broker import SimBroker

    class Sin(SimBroker):
        intentos = 0

        def get_payout_detail(self, asset, minutes=1):
            return 0.60, "real"

        def buy(self, *a, **k):
            Sin.intentos += 1
            return super().buy(*a, **k)

    import bot
    logs, _ = _correr_bot(Sin(), max_trades=3, parar_a_los=4, radar=True)
    assert Sin.intentos == 0 and any("Radar: operando ningún activo" in l for l in logs)


def test_aprobacion_manual():
    import threading
    import bot
    eventos = []
    viejo = bot.ON_EVENT
    bot.ON_EVENT = lambda kind, **d: eventos.append((kind, d))
    bot.STOP.clear()
    try:
        def responder(ok):
            for _ in range(100):
                ids = [d["id"] for k, d in eventos if k == "signal_pending"]
                if ids:
                    bot.responder_senal(ids[-1], ok)
                    return
                import time as _t; _t.sleep(0.05)
        threading.Thread(target=responder, args=(True,)).start()
        assert bot._pedir_aprobacion("EURUSD", 1, "x", 5) is True
        eventos.clear()
        threading.Thread(target=responder, args=(False,)).start()
        assert bot._pedir_aprobacion("EURUSD", 1, "x", 5) is False
        eventos.clear()
        assert bot._pedir_aprobacion("EURUSD", 1, "x", 1) is False                # sin respuesta: se descarta
        assert eventos[-1][1]["resultado"] == "expirada"
        assert bot.responder_senal("inexistente", True) is False
    finally:
        bot.ON_EVENT = viejo


def test_bot_con_aprobacion_sin_respuesta_no_opera():
    from broker import SimBroker

    class B(SimBroker):
        intentos = 0

        def buy(self, *a, **k):
            B.intentos += 1
            return super().buy(*a, **k)

    import bot
    logs, _l = _correr_bot(B(), max_trades=3, parar_a_los=6, aprobar=True)
    assert B.intentos == 0 and any("no aprobada" in l for l in logs)


def test_otc_opera_con_noticia_y_en_fin_de_semana():
    import noticias
    from broker import SimBroker

    class RealOTC(SimBroker):
        synthetic = False
        intentos = 0

        def buy(self, *a, **k):
            RealOTC.intentos += 1
            return super().buy(*a, **k)

    ahora = datetime.now(timezone.utc)
    crudo = [{"date": (ahora + timedelta(minutes=5)).isoformat(), "country": "USD", "impact": "High", "title": "NFP"}]
    noticias.cargar_eventos(forzar=True, descargar=lambda: crudo)
    try:
        logs, _ = _correr_bot(RealOTC(), max_trades=1, parar_a_los=None, assets=["EURUSD-OTC"], espera_max=15)
    finally:
        noticias._cache.update(t=0.0, eventos=None, error=None)
    assert RealOTC.intentos >= 1, "OTC no debe bloquearse por noticias reales ni por calendario"
    assert not any("noticia de impacto alto" in l for l in logs)


def test_activo_desconocido_se_omite_y_conexion_se_recupera():
    from broker import SimBroker

    class B(SimBroker):
        def reconocido(self, asset):
            return asset != "FALSO-OTC"

    logs, _ = _correr_bot(B(), max_trades=1, parar_a_los=3, assets=["FALSO-OTC"])
    assert any("no reconocidos" in l for l in logs) and any("Ningún activo válido" in l for l in logs)

    from broker import IQBroker
    q = IQBroker.__new__(IQBroker)
    estado = {"conectado": False, "reintentos": 0}

    class Api:
        def check_connect(self):
            return estado["conectado"]

    q.api = Api()
    q.connect_with_retry = lambda max_retries=5, on_status=None: estado.update(conectado=True, reintentos=estado["reintentos"] + 1) or True
    assert q.asegurar_conexion() is True and estado["reintentos"] == 1
    assert q.asegurar_conexion() is True and estado["reintentos"] == 1      # ya conectado: no reconecta


def test_reglas_personalizadas():
    import tempfile
    from fastapi.testclient import TestClient
    import web_service as ws
    from strategies import STRATEGIES
    viejo_archivo, viejo_regs = ws._REGLAS_FILE, dict(ws._REGLAS)
    ws._REGLAS_FILE = os.path.join(tempfile.mkdtemp(), "reglas.json")
    c = TestClient(ws.app)
    try:
        assert c.post("/strategies/custom", json={"nombre": "rsi14_30_70", "indicador": "RSI", "condicion": "<", "valor": 20}).status_code == 409
        assert c.post("/strategies/custom", json={"nombre": "x", "indicador": "RSI", "condicion": "??", "valor": 20}).status_code == 422
        r = c.post("/strategies/custom", json={"nombre": "mi_prueba", "indicador": "RSI", "condicion": "<", "valor": 22})
        assert r.status_code == 200
        lista = {e["nombre"]: e for e in c.get("/strategies").json()["estrategias"]}
        assert lista["mi_prueba"]["personalizada"] and not lista["rsi14_30_70"]["personalizada"]
        # reinicio: se recupera desde el disco
        STRATEGIES.pop("mi_prueba"); ws._REGLAS.pop("mi_prueba")
        with open(ws._REGLAS_FILE, encoding="utf-8") as f:
            assert "mi_prueba" in f.read()
        ws._cargar_reglas()
        assert "mi_prueba" in STRATEGIES
    finally:
        STRATEGIES.pop("mi_prueba", None)
        ws._REGLAS.clear(); ws._REGLAS.update(viejo_regs); ws._REGLAS_FILE = viejo_archivo


def test_payout_usa_el_tipo_segun_expiracion():
    from broker import IQBroker
    q = IQBroker.__new__(IQBroker)

    class Api:
        def get_all_profit(self):
            return {"EURUSD": {"turbo": 0.87, "binary": 0.81}, "SOLO": 0.9}

    q.api = Api()
    assert q.get_payout_detail("EURUSD", 1)[0] == 0.87 and q.get_payout_detail("EURUSD", 5)[0] == 0.87
    assert q.get_payout_detail("EURUSD", 15)[0] == 0.81
    assert q.get_payout_detail("SOLO", 15)[0] == 0.9
    assert q.get_payout_detail("NOEXISTE", 1) == (0.80, "supuesto")


def test_cuenta_real_exige_confirmacion_y_proteccion():
    from fastapi.testclient import TestClient
    import web_service as ws
    c = TestClient(ws.app)
    viejo = {k: os.environ.pop(k, None) for k in ("TRADINGLAB_TOKEN", "TRADINGLAB_PERMITIR_REAL")}
    try:
        base = {"sim": False, "cuenta": "REAL", "email": "a@b.c", "password": "x", "assets": ["EURUSD"]}
        assert c.post("/session/start", json={**base, "sim": True, "confirmar_real": "OPERAR REAL"}).status_code == 400   # sim + real
        assert c.post("/session/start", json=base).status_code == 400                                                       # sin frase
        assert c.post("/session/start", json={**base, "confirmar_real": "si"}).status_code == 400                           # frase mal
        r = c.post("/session/start", json={**base, "confirmar_real": "OPERAR REAL"})                                        # sin token en el servidor
        assert r.status_code == 403 and "TRADINGLAB_TOKEN" in r.json()["detail"]
        assert c.post("/session/start", json={**base, "cuenta": "OTRA"}).status_code == 422
    finally:
        for k, v in viejo.items():
            if v is not None:
                os.environ[k] = v


def test_broker_verifica_la_cuenta_pedida():
    from broker import IQBroker, CuentaIncorrecta

    class Api:
        def __init__(self, modo): self.modo, self.cambios = modo, []
        def connect(self): return True, None
        def change_balance(self, m): self.cambios.append(m)
        def update_ACTIVES_OPCODE(self): pass
        def get_balance_mode(self): return self.modo

    estados = []
    q = IQBroker.__new__(IQBroker)
    q.account, q.on_status, q.api = "REAL", lambda s, m: estados.append((s, m)), Api("REAL")
    assert q.connect_with_retry(max_retries=1) is True and q.api.cambios == ["REAL"]
    assert "DINERO REAL" in estados[-1][1]
    q.api = Api("PRACTICE")                       # el bróker se quedó en demo aunque se pidió REAL
    try:
        q.connect_with_retry(max_retries=3)
        assert False, "debió abortar"
    except CuentaIncorrecta:
        pass
    assert estados[-1][0] == "DISCONNECTED"
    q.account, q.api = "PRACTICE", Api("REAL")    # y al revés
    try:
        q.connect_with_retry(max_retries=3); assert False
    except CuentaIncorrecta:
        pass


def test_bot_marca_la_cuenta_y_la_demo_no_cuenta_dinero_real():
    from broker import SimBroker

    class Real(SimBroker):
        synthetic = False
        def abierto(self, asset, minutes=1): return True

    viejo = flt.mercado_abierto
    flt.mercado_abierto = lambda *a, **k: True
    try:
        logs, _ = _correr_bot(Real(), max_trades=1, parar_a_los=None, assets=["EURUSD-OTC"], espera_max=15, cuenta="REAL")
    finally:
        flt.mercado_abierto = viejo
    assert any("CUENTA REAL" in l for l in logs)
    trades = [dict(sim=False, cuenta="REAL", strategy="x", won=True, profit=5, direction=1, payout=0.85) for _ in range(150)]
    v = analisis.veredicto_demo(trades)
    assert v["contadas"] == 0 and v["real"]["n"] == 150 and v["excluidas_sim"] == 0     # el dinero real no cuenta como evidencia demo
    assert analisis.alerta_diario(trades, "x")["n"] == 150                              # pero sí vigila el fallo de la estrategia
    demo = trades[:100] + [dict(t, cuenta="PRACTICE") for t in trades[:100]]
    assert analisis.veredicto_demo(demo)["contadas"] == 100


def test_registro_se_envia_al_conectar():
    from fastapi.testclient import TestClient
    import web_service as ws
    ws._REGISTRO.clear()
    ws._difundir("log", text="línea de prueba 1")
    ws._difundir("log", text="línea de prueba 2")
    ws._difundir("badge_status", state="X", text="no es log")
    with TestClient(ws.app).websocket_connect("/ws") as sock:
        init = sock.receive_json()
    assert [l["text"] for l in init["logs"]] == ["línea de prueba 1", "línea de prueba 2"]
    assert all(isinstance(l["t"], float) for l in init["logs"])
    ws._REGISTRO.clear()


def test_noticias_sin_calendario_no_bloquea():
    import noticias
    def falla():
        raise OSError("sin red")
    ev, err = noticias.cargar_eventos(forzar=True, descargar=falla)
    assert (ev is None or isinstance(ev, list)) and "sin red" in err
    assert noticias.evento_cercano("EURUSD", None) is None


if __name__ == "__main__":
    pruebas = [(k, v) for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    fallos = 0
    for nombre, fn in pruebas:
        try:
            fn()
            print(f"  OK   {nombre}")
        except Exception as e:                      # noqa: BLE001
            fallos += 1
            print(f"  FALLA {nombre}: {type(e).__name__}: {e}")
    print(f"\n{len(pruebas) - fallos}/{len(pruebas)} pruebas pasan")
    sys.exit(1 if fallos else 0)
