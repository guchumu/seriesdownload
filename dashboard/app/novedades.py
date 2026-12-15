"""Novedades de televisión española en abierto.

Fuentes (sin cookies ni DRM):
  1. Atresplayer U7D — grabaciones de los últimos días (Antena 3, laSexta,
     Neox, Nova, Mega, Atreseries).
  2. Parrilla TVmaze ` /schedule?country=ES ` — capítulos con red (TVE,
     Antena 3, Cuatro, Telecinco…).
  3. RTVE Play API — vídeos recientes con programa asociado.

El foco del panel es Atresplayer / RTVE / Mitele (Mediaset). Netflix, Disney,
Prime, Max, etc. quedan fuera de este listado.
"""

from __future__ import annotations

import datetime as dt
import re
import threading
import time
from dataclasses import dataclass
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

import httpx

TZ_ES = ZoneInfo("Europe/Madrid")

ATRES_API = "https://api.atresplayer.com"
ATRES_WEB = "https://www.atresplayer.com"
TVMAZE_SCHEDULE = "https://api.tvmaze.com/schedule"
RTVE_VIDEOS = "https://www.rtve.es/api/videos.json"
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
      "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36")
CACHE_TTL = 1800  # 30 min

# Canal / red TVmaze o Atresplayer → clave del panel
PLATAFORMAS: dict[str, str] = {
    # Atresmedia → Atresplayer
    "antena 3": "atresplayer",
    "lasexta": "atresplayer",
    "la sexta": "atresplayer",
    "neox": "atresplayer",
    "nova": "atresplayer",
    "mega": "atresplayer",
    "atreseries": "atresplayer",
    "atresplayer": "atresplayer",
    "atresplayer premium": "atresplayer",
    # RTVE
    "tve": "rtve",
    "la 1": "rtve",
    "la 2": "rtve",
    "clan": "rtve",
    "teledeporte": "rtve",
    "24 horas": "rtve",
    "rtve": "rtve",
    "rtve play": "rtve",
    # Mediaset → Mitele
    "telecinco": "mitele",
    "cuatro": "mitele",
    "fdf": "mitele",
    "energy": "mitele",
    "divinity": "mitele",
    "boing": "mitele",
    "be mad": "mitele",
    "mitele": "mitele",
    "mediaset": "mitele",
    "mediaset infinity": "mitele",
}

# Nombres bonitos para el filtro de la UI
NOMBRES_FOCO: dict[str, str] = {
    "atresplayer": "Atresplayer (A3, laSexta…)",
    "rtve": "RTVE Play",
    "mitele": "Mitele (Telecinco, Cuatro…)",
}

EP_RE = re.compile(r"(?:T|S)?(\d{1,2})\s*[xXeE]\s*(\d{1,3})|Cap[ií]tulo\s+(\d+)", re.I)


@dataclass
class Novedad:
    fecha: str
    serie: str
    capitulo: str
    temporada: int
    numero: int
    plataforma: str
    canal: str
    poster: str
    tvmaze_id: int = 0
    estreno: bool = False
    url: str = ""
    fuente: str = ""
    # Rellenados en la vista
    en_biblioteca: bool = False
    serie_id: int = 0


_cache: dict[str, tuple[float, list[Novedad]]] = {}
_lock = threading.Lock()


def _clave(nombre: str) -> str:
    return PLATAFORMAS.get((nombre or "").strip().lower(), "")


def _poster_atres(img: dict | None) -> str:
    if not img:
        return ""
    base = img.get("pathVertical") or img.get("pathHorizontal") or ""
    if not base:
        return ""
    if base.endswith("/"):
        return base + "300x450.jpg"
    return base


def _parse_ep(titulo: str) -> tuple[int, int]:
    m = EP_RE.search(titulo or "")
    if not m:
        return 0, 0
    if m.group(3):
        return 1, int(m.group(3))
    return int(m.group(1)), int(m.group(2))


def _atres_u7d(desde: dt.date, hasta: dt.date, timeout: float = 25.0) -> list[Novedad]:
    """Grabaciones U7D de Atresplayer (canales en abierto + temáticos)."""
    salida: list[Novedad] = []
    headers = {"User-Agent": UA, "Accept": "application/json"}
    try:
        with httpx.Client(timeout=timeout, headers=headers, follow_redirects=True) as client:
            info = client.get(f"{ATRES_API}/client/v1/info/u7d/").json()
            # Página «Todos»: una fila por canal.
            todos = next((c for c in info if (c.get("title") or "").lower() == "todos"), None)
            if not todos:
                return []
            page = client.get(todos["link"]["href"]).json()
            for row in page.get("rows") or []:
                href = row.get("href")
                if not href:
                    continue
                titulo_fila = row.get("title") or ""
                # «Antena 3 U7D» → canal Antena 3
                canal = titulo_fila.replace(" U7D", "").replace("U7D", "").strip() or "Atresplayer"
                if canal.lower().startswith("cine"):
                    continue  # películas sueltas: ruido para series
                clave = _clave(canal) or "atresplayer"
                try:
                    data = client.get(href, params={"size": 40, "page": 0}).json()
                except httpx.HTTPError:
                    continue
                for item in data.get("itemRows") or []:
                    start = item.get("startTime")
                    if not start:
                        continue
                    when = dt.datetime.fromtimestamp(start / 1000, tz=dt.timezone.utc)
                    fecha = when.astimezone(TZ_ES).date()
                    if fecha < desde or fecha > hasta:
                        continue
                    titulo = (item.get("title") or "?").strip()
                    temporada, numero = _parse_ep(titulo)
                    # Preferimos la ficha del programa (FORMAT) para poder añadirla;
                    # la grabación U7D es solo la emisión concreta.
                    fmt = (item.get("linkFormat") or {}).get("url") or ""
                    grab = (item.get("link") or {}).get("url") or ""
                    url = urljoin(ATRES_WEB, fmt or grab) if (fmt or grab) else ""
                    salida.append(Novedad(
                        fecha=fecha.isoformat(),
                        serie=titulo,
                        capitulo=item.get("stickerU7D") or "Emitido en TV",
                        temporada=temporada,
                        numero=numero,
                        plataforma=clave,
                        canal=canal,
                        poster=_poster_atres(item.get("image")),
                        url=url,
                        fuente="atresplayer-u7d",
                    ))
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return salida
    return salida


def _tvmaze_es(fecha: dt.date, timeout: float = 20.0) -> list[Novedad]:
    try:
        with httpx.Client(timeout=timeout, headers={"User-Agent": UA}) as client:
            resp = client.get(TVMAZE_SCHEDULE, params={"country": "ES", "date": fecha.isoformat()})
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
        show = ep.get("show") or {}
        red = ((show.get("network") or {}).get("name") or "").strip()
        web = ((show.get("webChannel") or {}).get("name") or "").strip()
        clave = _clave(web) or _clave(red)
        if not clave:
            continue
        temporada = int(ep.get("season") or 0)
        numero = int(ep.get("number") or 0)
        titulo = f"T{temporada:02d}E{numero:02d}" if temporada or numero else ""
        if ep.get("name"):
            titulo = f"{titulo} · {ep['name']}" if titulo else ep["name"]
        poster = ((show.get("image") or {}).get("medium")
                  or (ep.get("image") or {}).get("medium") or "")
        salida.append(Novedad(
            fecha=ep.get("airdate") or fecha.isoformat(),
            serie=show.get("name") or "?",
            capitulo=titulo or "Capítulo",
            temporada=temporada,
            numero=numero,
            plataforma=clave,
            canal=web or red,
            poster=poster,
            tvmaze_id=int(show.get("id") or 0),
            url=show.get("officialSite") or show.get("url") or "",
            fuente="tvmaze",
        ))
    return salida


def _rtve_recientes(desde: dt.date, hasta: dt.date, timeout: float = 25.0) -> list[Novedad]:
    """Vídeos RTVE con programa; prioriza los que traen episodio/temporada."""
    salida: list[Novedad] = []
    try:
        with httpx.Client(timeout=timeout, headers={"User-Agent": UA}, follow_redirects=True) as client:
            resp = client.get(RTVE_VIDEOS, params={
                "size": 60, "page": 0,
                "order": "publicationDate", "orderCriteria": "DESC",
            })
    except httpx.HTTPError:
        return []
    if resp.status_code >= 400:
        return []
    try:
        items = (resp.json().get("page") or {}).get("items") or []
    except ValueError:
        return []

    for it in items:
        pub = (it.get("publicationDate") or "").strip()
        # "15-12-2026 11:52:28"
        try:
            fecha = dt.datetime.strptime(pub[:10], "%d-%m-%Y").date()
        except ValueError:
            continue
        if fecha < desde or fecha > hasta:
            continue
        prog = it.get("programInfo") or {}
        serie = (prog.get("title") if isinstance(prog, dict) else None) or it.get("anteTitle") or ""
        if not serie:
            continue
        topic = (it.get("mainTopic") or "") + " " + (it.get("title") or "")
        # Filtra informativos puros sin número de episodio.
        episodio = int(it.get("episode") or 0)
        temp_txt = it.get("temporada") or ""
        mtemp = re.search(r"(\d+)", str(temp_txt))
        temporada = int(mtemp.group(1)) if mtemp else 0
        if episodio <= 0 and re.search(r"informativo|telediario|noticias|news", topic, re.I):
            continue
        titulo_cap = (it.get("title") or "").strip()
        if episodio:
            capitulo = f"T{temporada:02d}E{episodio:02d}" if temporada else f"E{episodio:02d}"
            if titulo_cap:
                capitulo += f" · {titulo_cap}"
        else:
            capitulo = titulo_cap or "Programa"
        thumb = it.get("thumbnail") or ""
        if isinstance(thumb, dict):
            thumb = thumb.get("url") or ""
        salida.append(Novedad(
            fecha=fecha.isoformat(),
            serie=serie.strip(),
            capitulo=capitulo,
            temporada=temporada,
            numero=episodio,
            plataforma="rtve",
            canal="RTVE",
            poster=thumb if isinstance(thumb, str) else "",
            url=it.get("htmlUrl") or "",
            fuente="rtve",
        ))
    return salida


def _agrupar(items: list[Novedad], hoy: str) -> list[Novedad]:
    vistos: set[tuple[str, str, str, str]] = set()
    unicos: list[Novedad] = []
    for item in items:
        marca = (item.fecha, item.serie.lower(), item.plataforma, item.capitulo.lower())
        if marca in vistos:
            continue
        vistos.add(marca)
        item.estreno = item.fecha > hoy
        unicos.append(item)

    grupos: dict[tuple[str, str, str], list[Novedad]] = {}
    for item in unicos:
        grupos.setdefault((item.fecha, item.serie.lower(), item.plataforma), []).append(item)

    agrupados: list[Novedad] = []
    for _clave, lista in grupos.items():
        lista.sort(key=lambda n: (n.temporada, n.numero, n.capitulo))
        base = lista[0]
        if len(lista) > 1:
            numeros = sorted({(n.temporada, n.numero) for n in lista if n.numero})
            if len(numeros) > 1 and len({t for t, _n in numeros}) == 1:
                temporada = numeros[0][0]
                rango = f"T{temporada:02d}E{numeros[0][1]:02d}"
                if numeros[-1][1] != numeros[0][1]:
                    rango += f"–E{numeros[-1][1]:02d}"
                base.capitulo = f"{rango} · {len(lista)} emisiones"
            else:
                base.capitulo = f"{len(lista)} emisiones · {base.capitulo}"
        agrupados.append(base)

    agrupados.sort(key=lambda n: (n.fecha, n.serie.lower()), reverse=True)
    return agrupados


def novedades(desde: int = -3, hasta: int = 3) -> list[Novedad]:
    """Emisiones entre hoy+desde y hoy+hasta (días). Cacheado."""
    hoy = dt.date.today()
    clave = f"es:{desde}:{hasta}:{hoy.isoformat()}"
    with _lock:
        guardado = _cache.get(clave)
        if guardado and time.time() - guardado[0] < CACHE_TTL:
            return guardado[1]

    d0 = hoy + dt.timedelta(days=desde)
    d1 = hoy + dt.timedelta(days=hasta)

    items: list[Novedad] = []
    items.extend(_atres_u7d(d0, d1))
    items.extend(_rtve_recientes(d0, d1))
    for delta in range(desde, hasta + 1):
        items.extend(_tvmaze_es(hoy + dt.timedelta(days=delta)))

    resultado = _agrupar(items, hoy.isoformat())
    with _lock:
        _cache[clave] = (time.time(), resultado)
    return resultado
