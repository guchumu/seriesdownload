"""Novedades: qué se ha estrenado y qué llega, por plataforma.

Fuente: el calendario público de TVmaze (`/schedule/web`), que trae los
episodios web de cada día con su canal/plataforma. No requiere claves ni
cookies. Se cachea en memoria para no castigar la API.
"""

from __future__ import annotations

import datetime as dt
import threading
import time
from dataclasses import dataclass

import httpx

API = "https://api.tvmaze.com/schedule/web"
CACHE_TTL = 1800  # 30 min

# Nombre en TVmaze -> clave de plataforma del panel
PLATAFORMAS: dict[str, str] = {
    "netflix": "netflix",
    "prime video": "primedrm",
    "amazon prime video": "primedrm",
    "amazon": "primedrm",
    "disney+": "disneydrm",
    "disney plus": "disneydrm",
    "max": "maxdrm",
    "hbo max": "maxdrm",
    "hbo": "maxdrm",
    "apple tv+": "appletv",
    "apple tv plus": "appletv",
    "filmin": "filmin",
    "movistar plus+": "movistar",
    "skyshowtime": "skyshowtime",
}


@dataclass
class Novedad:
    fecha: str
    serie: str
    capitulo: str
    temporada: int
    numero: int
    plataforma: str      # clave del panel
    canal: str           # nombre tal cual de TVmaze
    poster: str
    tvmaze_id: int
    estreno: bool = False


_cache: dict[str, tuple[float, list[Novedad]]] = {}
_lock = threading.Lock()


def _plataforma(show: dict) -> tuple[str, str]:
    red = (show.get("network") or {}).get("name") or ""
    web = (show.get("webChannel") or {}).get("name") or ""
    for nombre in (web, red):
        clave = PLATAFORMAS.get(nombre.strip().lower())
        if clave:
            return clave, nombre
    return "", web or red


def _dia(fecha: dt.date, timeout: float = 20.0) -> list[Novedad]:
    try:
        with httpx.Client(timeout=timeout) as client:
            resp = client.get(API, params={"date": fecha.isoformat()})
    except httpx.HTTPError:
        return []
    if resp.status_code >= 400:
        return []
    try:
        datos = resp.json()
    except ValueError:
        return []

    salida: list[Novedad] = []
    for ep in datos:
        show = (ep.get("_embedded") or {}).get("show") or {}
        clave, canal = _plataforma(show)
        if not clave:
            continue
        poster = ((show.get("image") or {}).get("medium")
                  or (ep.get("image") or {}).get("medium") or "")
        temporada = ep.get("season") or 0
        numero = ep.get("number") or 0
        titulo = f"T{int(temporada):02d}E{int(numero):02d}"
        if ep.get("name"):
            titulo += f" · {ep['name']}"
        salida.append(Novedad(
            fecha=ep.get("airdate") or fecha.isoformat(),
            serie=show.get("name") or "?",
            capitulo=titulo,
            temporada=int(temporada),
            numero=int(numero),
            plataforma=clave,
            canal=canal,
            poster=poster,
            tvmaze_id=int(show.get("id") or 0),
        ))
    return salida


def novedades(desde: int = -3, hasta: int = 3) -> list[Novedad]:
    """Estrenos entre hoy+desde y hoy+hasta (días). Cacheado."""
    hoy = dt.date.today()
    clave = f"{desde}:{hasta}:{hoy.isoformat()}"
    with _lock:
        guardado = _cache.get(clave)
        if guardado and time.time() - guardado[0] < CACHE_TTL:
            return guardado[1]

    items: list[Novedad] = []
    for delta in range(desde, hasta + 1):
        items.extend(_dia(hoy + dt.timedelta(days=delta)))

    vistos: set[tuple[str, int, int]] = set()
    unicos: list[Novedad] = []
    for item in items:
        marca = (item.serie.lower(), item.temporada, item.numero)
        if marca in vistos:
            continue
        vistos.add(marca)
        item.estreno = item.fecha > hoy.isoformat()
        unicos.append(item)

    # Agrupar los capítulos del mismo día y serie (una temporada entera de golpe
    # son 8 tarjetas iguales; mejor una con el rango).
    grupos: dict[tuple[str, str, str], list[Novedad]] = {}
    for item in unicos:
        grupos.setdefault((item.fecha, item.serie.lower(), item.plataforma), []).append(item)

    agrupados: list[Novedad] = []
    for _clave, lista in grupos.items():
        lista.sort(key=lambda n: (n.temporada, n.numero))
        base = lista[0]
        if len(lista) > 1:
            numeros = sorted({(n.temporada, n.numero) for n in lista})
            if len({t for t, _n in numeros}) == 1:
                temporada = numeros[0][0]
                rango = f"T{temporada:02d}E{numeros[0][1]:02d}"
                if numeros[-1][1] != numeros[0][1]:
                    rango += f"–E{numeros[-1][1]:02d}"
                base.capitulo = f"{rango} · {len(lista)} capítulos"
            else:
                base.capitulo = f"{len(lista)} capítulos"
        agrupados.append(base)

    unicos = agrupados
    unicos.sort(key=lambda n: (n.fecha, n.serie.lower()), reverse=True)
    with _lock:
        _cache[clave] = (time.time(), unicos)
    return unicos
