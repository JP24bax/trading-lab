"""Filtro de noticias: no abrir operaciones de 1-15 min justo antes/después de datos económicos de impacto alto
(NFP, tasas de interés, IPC...), cuando el precio salta y las señales técnicas dejan de significar nada.

Fuente: calendario semanal público de Forex Factory (JSON de faireconomy). Si no se puede descargar, el filtro NO
bloquea nada y el bot lo avisa una vez (mejor operar sin filtro avisado que parar sin saber por qué).
Límite honesto: no hay calendario histórico, así que el backtest NO puede medir este filtro; solo se mide en vivo."""
from __future__ import annotations

import json
import re
import time
import urllib.request
from datetime import datetime, timedelta, timezone

URL_CALENDARIO = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
CACHE_S = 3600
IMPACTOS_DEFECTO = ("High",)

_cache = {"t": 0.0, "eventos": None, "error": None}


def _parsear(crudo) -> list[dict]:
    eventos = []
    for e in crudo or []:
        try:
            cuando = datetime.fromisoformat(str(e["date"])).astimezone(timezone.utc)
        except (KeyError, ValueError):
            continue
        eventos.append({"utc": cuando, "moneda": str(e.get("country", "")).upper(),
                        "impacto": str(e.get("impact", "")), "titulo": str(e.get("title", ""))})
    return eventos


def cargar_eventos(forzar=False, descargar=None):
    """Devuelve (eventos|None, error|None). `descargar` permite inyectar la fuente en pruebas."""
    if not forzar and _cache["t"] and time.time() - _cache["t"] < CACHE_S:
        return _cache["eventos"], _cache["error"]
    try:
        if descargar is not None:
            crudo = descargar()
        else:
            req = urllib.request.Request(URL_CALENDARIO, headers={"User-Agent": "trading-lab"})
            with urllib.request.urlopen(req, timeout=8) as r:
                crudo = json.loads(r.read().decode("utf-8"))
        _cache.update(t=time.time(), eventos=_parsear(crudo), error=None)
    except Exception as e:                                      # noqa: BLE001
        # Reintento en 5 min, sin martillar la fuente
        _cache.update(t=time.time() - CACHE_S + 300, eventos=_cache["eventos"], error=str(e))
    return _cache["eventos"], _cache["error"]


def monedas_de(asset: str) -> set[str]:
    """EURUSD -> {EUR, USD}; EURUSD-OTC -> igual; activos no-forex (BTCUSD) -> {USD} + la base."""
    s = re.sub(r"[^A-Z]", "", str(asset).upper().replace("OTC", ""))
    return {s[i:i + 3] for i in range(0, len(s) - 2, 3)} if len(s) >= 6 else set()


def evento_cercano(asset, eventos, expiry_min=1, antes_min=15, despues_min=15,
                   impactos=IMPACTOS_DEFECTO, ahora_utc=None):
    """Evento relevante para el activo que cae dentro de [ahora - despues, ahora + expiración + antes]. O None."""
    if not eventos:
        return None
    ahora_utc = ahora_utc or datetime.now(timezone.utc)
    ini = ahora_utc - timedelta(minutes=despues_min)
    fin = ahora_utc + timedelta(minutes=expiry_min + antes_min)
    mon = monedas_de(asset)
    for e in sorted(eventos, key=lambda x: x["utc"]):
        if e["impacto"] in impactos and e["moneda"] in mon and ini <= e["utc"] <= fin:
            return e
    return None


def eventos_de_hoy(assets, eventos, tz=-5, impactos=IMPACTOS_DEFECTO, ahora_utc=None):
    """Para el Plan del día: eventos de impacto alto de hoy (hora local) que tocan los activos elegidos."""
    ahora_utc = ahora_utc or datetime.now(timezone.utc)
    hoy = (ahora_utc + timedelta(hours=tz)).date()
    mon = set().union(*(monedas_de(a) for a in assets)) if assets else set()
    salida = []
    for e in sorted(eventos or [], key=lambda x: x["utc"]):
        if e["impacto"] in impactos and e["moneda"] in mon and (e["utc"] + timedelta(hours=tz)).date() == hoy:
            salida.append({"hora_local": (e["utc"] + timedelta(hours=tz)).strftime("%H:%M"),
                           "moneda": e["moneda"], "titulo": e["titulo"]})
    return salida


def motivo(e, ahora_utc=None, tz=-5) -> str:
    h = (e["utc"] + timedelta(hours=tz)).strftime("%H:%M")
    return f"noticia de impacto alto {e['moneda']} «{e['titulo']}» a las {h} (hora local)"
