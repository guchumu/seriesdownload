"""Novedades de televisión española en abierto.

Fuentes (sin cookies ni DRM):
  1. Atresplayer U7D por canal y día (Antena 3, laSexta, Neox…).
  2. Movistar+ EPG (Telecinco/Cuatro/… → Mitele; laSexta refuerzo).
  3. RTVE Play API (vídeos recientes con programa).
  4. Parrilla TVmaze `/schedule?country=ES` (poco cobertura Mediaset).

Foco: Atresplayer / RTVE / Mitele. Incluye series y películas (`tipo`).
"""

from __future__ import annotations

import datetime as dt
import re
import threading
import time
import unicodedata
from dataclasses import dataclass, field
from urllib.parse import urljoin, quote
from zoneinfo import ZoneInfo

import httpx

from .plugins.atresplayer import clean_cine_title

TZ_ES = ZoneInfo("Europe/Madrid")

ATRES_API = "https://api.atresplayer.com"
ATRES_WEB = "https://www.atresplayer.com"
TVMAZE_SCHEDULE = "https://api.tvmaze.com/schedule"
RTVE_VIDEOS = "https://www.rtve.es/api/videos.json"
MOVISTAR_EPG = (
    "https://ottcache.dof6.com/movistarplus/webplayer/OTT/epg"
    "?from={from_ts}&span={span}&channel={channel}"
    "&version=8&mdrm=true&tlsstream=true&demarcation=18"
)
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
      "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36")
CACHE_TTL = 900  # 15 min

PLATAFORMAS: dict[str, str] = {
    "antena 3": "atresplayer",
    "lasexta": "atresplayer",
    "la sexta": "atresplayer",
    "neox": "atresplayer",
    "nova": "atresplayer",
    "mega": "atresplayer",
    "atreseries": "atresplayer",
    "atresplayer": "atresplayer",
    "atresplayer premium": "atresplayer",
    "tve": "rtve",
    "la 1": "rtve",
    "la 2": "rtve",
    "clan": "rtve",
    "teledeporte": "rtve",
    "24 horas": "rtve",
    "rtve": "rtve",
    "rtve play": "rtve",
    "telecinco": "mitele",
    "cuatro": "mitele",
    "fdf": "mitele",
    "factoría de ficción": "mitele",
    "factoria de ficcion": "mitele",
    "energy": "mitele",
    "divinity": "mitele",
    "boing": "mitele",
    "be mad": "mitele",
    "bemad": "mitele",
    "mitele": "mitele",
    "mediaset": "mitele",
    "mediaset infinity": "mitele",
}

NOMBRES_FOCO: dict[str, str] = {
    "atresplayer": "Atresplayer",
    "rtve": "RTVE Play",
    "mitele": "Mitele",
}

# Canales Movistar+ → (nombre visible, plataforma SerieDash).
MOVISTAR_CANALES: dict[str, tuple[str, str]] = {
    "T5": ("Telecinco", "mitele"),
    "C4": ("Cuatro", "mitele"),
    "FDFIC": ("FDF", "mitele"),
    "ENERGY": ("Energy", "mitele"),
    "DIVINI": ("Divinity", "mitele"),
    "BOING": ("Boing", "mitele"),
    "BEMAD": ("Be Mad", "mitele"),
    "SEXTA": ("laSexta", "atresplayer"),
}

# Ruido habitual: televenta / casinos (siempre) e informativos de relleno (no en películas).
RUIDO_VENTA = re.compile(
    r"juwelo|galer[ií]a del coleccionista|sportium|mega casino|"
    r"casa de juego|pokerstars|televenta|teletienda|love shopping|"
    r"miramim[uú]sica|enphorma|pazy:|hor[oó]scopo",
    re.I,
)
RUIDO = re.compile(
    RUIDO_VENTA.pattern + r"|"
    r"el tiempo\b|el tiempo justo|informativos?\b|telediario|"
    r"el desmarque|noticias\b|matinal\b",
    re.I,
)

# Atresplayer marca las películas como «CINE: …», «MULTICINE: …», «EL TAQUILLAZO: …».
CINE_ATRES = re.compile(r"^\s*(?:(?:multi)?cine\b[^:]*|el taquillazo)\s*:", re.I)
# Géneros de ficción en la EPG de Movistar+ (GeneroComAntena) que indican película.
GENEROS_CINE = re.compile(
    r"acci[oó]n|aventura|animaci[oó]n|anime|b[eé]lic|biogr|ciencia ficci[oó]n|cine|"
    r"comedia|drama|fant[aá]stic|hist[oó]ric|intriga|misterio|musical|oeste|western|"
    r"polic[ií]ac|rom[aá]ntic|suspense|terror|thriller",
    re.I,
)
RTVE_PELICULA_SUBTYPE = "130734"

EP_RE = re.compile(
    r"(?:T|S)?(\d{1,2})\s*[xXeE]\s*(\d{1,3})"
    r"|Cap[ií]tulo\s+(\d+)"
    r"|Episodio\s+(\d+)"
    r"|\(T(\d+)\)",
    re.I,
)
FUENTE_PRIO = {
    "atresplayer-u7d": 0,
    "rtve": 1,
    "movistar-epg": 2,
    "tvmaze": 3,
}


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
    emisiones: int = 1
    en_biblioteca: bool = False
    serie_id: int = 0
    fechas: list[str] = field(default_factory=list)
    tipo: str = "serie"  # serie | pelicula


_cache: dict[str, tuple[float, list[Novedad]]] = {}
_lock = threading.Lock()


def _clave(nombre: str) -> str:
    return PLATAFORMAS.get((nombre or "").strip().lower(), "")


def _norm(texto: str) -> str:
    t = unicodedata.normalize("NFKD", (texto or "").lower())
    t = "".join(ch for ch in t if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


def _poster_atres(img: dict | None) -> str:
    """Atresplayer solo sirve bien 1280x720 en muchos clippings (300x450 → 503)."""
    if not img:
        return ""
    candidatos = [
        img.get("pathVertical"),
        img.get("pathHorizontal"),
        ((img.get("images") or {}).get("VERTICAL") or {}).get("path"),
        ((img.get("images") or {}).get("HORIZONTAL") or {}).get("path"),
    ]
    for base in candidatos:
        if not base:
            continue
        if base.endswith("/"):
            return base + "1280x720.jpg"
        if re.search(r"\.(jpe?g|png|webp)(\?|$)", base, re.I):
            return base
        return base.rstrip("/") + "/1280x720.jpg"
    return ""


def _parse_ep(titulo: str) -> tuple[int, int]:
    m = EP_RE.search(titulo or "")
    if not m:
        return 0, 0
    if m.group(3):
        return 1, int(m.group(3))
    if m.group(4):
        return 1, int(m.group(4))
    if m.group(5):
        return int(m.group(5)), 0
    return int(m.group(1)), int(m.group(2))


def _mitele_busqueda(titulo: str) -> str:
    q = quote((titulo or "").strip())
    return f"https://www.mitele.es/?s={q}" if q else "https://www.mitele.es/"


def _item_atres(item: dict, canal: str, desde: dt.date, hasta: dt.date,
                cine_ids: set[str] | frozenset[str] = frozenset()) -> Novedad | None:
    start = item.get("startTime")
    if not start:
        return None
    when = dt.datetime.fromtimestamp(start / 1000, tz=dt.timezone.utc)
    fecha = when.astimezone(TZ_ES).date()
    if fecha < desde or fecha > hasta:
        return None
    titulo = (item.get("title") or "?").strip()
    pelicula = bool(CINE_ATRES.match(titulo)) or (item.get("contentId") or "") in cine_ids
    if (RUIDO_VENTA if pelicula else RUIDO).search(titulo):
        return None
    estreno_tv = bool(re.search(r"\(estreno\)\s*$", titulo, re.I))
    if pelicula:
        titulo = clean_cine_title(titulo, (item.get("image") or {}).get("title") or "")
        temporada, numero = 0, 0
    else:
        temporada, numero = _parse_ep(titulo)
    fmt = (item.get("linkFormat") or {}).get("url") or ""
    grab = (item.get("link") or {}).get("url") or ""
    # Película: la grabación U7D se descarga sin cookies ni DRM; la ficha /cine/ puede ser premium.
    raw = (grab or fmt) if pelicula else (fmt or grab)
    if raw:
        # premium.atresplayer.com no resuelve en la API de fichas → forzar www.
        if raw.startswith("http"):
            from urllib.parse import urlparse as _up
            p = _up(raw)
            url = urljoin(ATRES_WEB, p.path or "/") if "atresplayer.com" in (p.netloc or "") else raw
        else:
            url = urljoin(ATRES_WEB, raw)
    else:
        url = ""
    hora = when.astimezone(TZ_ES).strftime("%H:%M")
    sticker = item.get("stickerU7D") or "Emitido en TV"
    capitulo = f"{sticker} · {hora}"
    if pelicula:
        capitulo = ("Estreno en TV · " if estreno_tv else "") + capitulo
    return Novedad(
        fecha=fecha.isoformat(),
        serie=titulo,
        capitulo=capitulo,
        temporada=temporada,
        numero=numero,
        plataforma=_clave(canal) or "atresplayer",
        canal=canal,
        poster=_poster_atres(item.get("image")),
        url=url,
        fuente="atresplayer-u7d",
        tipo="pelicula" if pelicula else "serie",
    )


def _filas_dia(page: dict, desde: dt.date, hasta: dt.date) -> list[tuple[dt.date, str]]:
    """Filas tipo 'Martes 15' → (fecha, href)."""
    out: list[tuple[dt.date, str]] = []
    for row in page.get("rows") or []:
        href = row.get("href") or ""
        m = re.search(r"/(\d{2})-(\d{2})-(\d{4})$", href)
        if not m:
            continue
        try:
            dia = dt.date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        except ValueError:
            continue
        if desde <= dia <= hasta:
            out.append((dia, href))
    return out


def _paginas_fila(client: httpx.Client, href: str, max_pages: int = 3) -> list[dict]:
    items: list[dict] = []
    for page_n in range(max_pages):
        try:
            data = client.get(href, params={"size": 40, "page": page_n}).json()
        except httpx.HTTPError:
            break
        lote = data.get("itemRows") or []
        items.extend(lote)
        if not lote or not (data.get("pageInfo") or {}).get("hasNext"):
            break
    return items


def _atres_u7d(desde: dt.date, hasta: dt.date, timeout: float = 30.0) -> list[Novedad]:
    """U7D por canal: filas diarias (cubre laSexta/A3…) + últimas emisiones + cine."""
    salida: list[Novedad] = []
    headers = {"User-Agent": UA, "Accept": "application/json"}
    try:
        with httpx.Client(timeout=timeout, headers=headers, follow_redirects=True) as client:
            info = client.get(f"{ATRES_API}/client/v1/info/u7d/").json()
            canales = [c for c in info if (c.get("title") or "").lower() != "todos"]
            paginas: list[tuple[str, dict]] = []
            for canal_info in canales:
                canal = (canal_info.get("title") or "Atresplayer").strip()
                if "premium" in canal.lower():
                    continue
                try:
                    paginas.append((canal, client.get(canal_info["link"]["href"]).json()))
                except (httpx.HTTPError, KeyError, TypeError, ValueError):
                    continue

            # «Últimas emisiones cine» es común a todos los canales y trae las películas
            # aunque no lleven el prefijo «CINE:» (Ballerina, MULTICINE:…, EL TAQUILLAZO:…).
            cine_href = next(
                (row.get("href") for _c, page in paginas for row in page.get("rows") or []
                 if "emisiones cine" in (row.get("title") or "").lower() and row.get("href")),
                "",
            )
            cine_items = _paginas_fila(client, cine_href) if cine_href else []
            cine_ids = {it.get("contentId") for it in cine_items if it.get("contentId")}
            por_slug = {_norm(c).replace(" ", ""): c for c, _p in paginas}
            vistos: set[str] = set()
            for item in cine_items:
                cid = item.get("contentId") or ""
                if cid in vistos:
                    continue
                vistos.add(cid)
                m = re.match(r"/grabaciones/([^/]+)/", (item.get("link") or {}).get("url") or "")
                slug = m.group(1) if m else ""
                canal = por_slug.get(slug) or slug.capitalize() or "Atresplayer"
                nov = _item_atres(item, canal, desde, hasta, cine_ids)
                if nov:
                    salida.append(nov)

            for canal, page in paginas:
                hrefs: list[str] = [h for _d, h in _filas_dia(page, desde, hasta)]
                # Fallback: «Últimas emisiones | Canal»
                if not hrefs:
                    for row in page.get("rows") or []:
                        titulo = (row.get("title") or "").lower()
                        if "últimas emisiones" in titulo or "ultimas emisiones" in titulo:
                            if "cine" in titulo or "otros canales" in titulo:
                                continue
                            if row.get("href"):
                                hrefs.append(row["href"])
                                break

                for href in hrefs:
                    for item in _paginas_fila(client, href):  # hasta ~120 ítems/canal/día
                        cid = item.get("contentId") or ""
                        if cid and cid in vistos:
                            continue
                        nov = _item_atres(item, canal, desde, hasta, cine_ids)
                        if nov:
                            salida.append(nov)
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


def _rtve_poster(thumb) -> str:
    if isinstance(thumb, str) and thumb.startswith("http"):
        return thumb
    if isinstance(thumb, dict):
        for key in ("url", "src", "href"):
            val = thumb.get(key) or ""
            if isinstance(val, str) and val.startswith("http"):
                return val
    return ""


def _rtve_items(client: httpx.Client, size: int, **extra) -> list[dict]:
    try:
        resp = client.get(RTVE_VIDEOS, params={
            "size": size, "page": 0,
            "order": "publicationDate", "orderCriteria": "DESC",
            **extra,
        })
    except httpx.HTTPError:
        return []
    if resp.status_code >= 400:
        return []
    try:
        return (resp.json().get("page") or {}).get("items") or []
    except ValueError:
        return []


def _rtve_recientes(desde: dt.date, hasta: dt.date, timeout: float = 25.0) -> list[Novedad]:
    salida: list[Novedad] = []
    with httpx.Client(timeout=timeout, headers={"User-Agent": UA}, follow_redirects=True) as client:
        items = _rtve_items(client, 80)
        # Las películas se pierden entre clips: pedirlas aparte (subType «Película»).
        items += _rtve_items(client, 40, subType=RTVE_PELICULA_SUBTYPE)

    vistos: set[str] = set()
    for it in items:
        vid = str(it.get("id") or "")
        if vid:
            if vid in vistos:
                continue
            vistos.add(vid)
        pub = (it.get("publicationDate") or "").strip()
        try:
            fecha = dt.datetime.strptime(pub[:10], "%d-%m-%Y").date()
        except ValueError:
            continue
        if fecha < desde or fecha > hasta:
            continue
        prog = it.get("programInfo") or {}
        serie = (prog.get("title") if isinstance(prog, dict) else None) or it.get("anteTitle") or ""
        sub = it.get("subType") or {}
        if isinstance(sub, dict) and str(sub.get("id") or "") == RTVE_PELICULA_SUBTYPE:
            titulo_peli = (it.get("title") or "").strip()
            if not titulo_peli or RUIDO_VENTA.search(titulo_peli):
                continue
            salida.append(Novedad(
                fecha=fecha.isoformat(),
                serie=titulo_peli,
                capitulo=serie or "Cine",
                temporada=0,
                numero=0,
                plataforma="rtve",
                canal="RTVE",
                poster=_rtve_poster(it.get("thumbnail")),
                url=it.get("htmlUrl") or "",
                fuente="rtve",
                tipo="pelicula",
            ))
            continue
        if not serie:
            continue
        topic = (it.get("mainTopic") or "") + " " + (it.get("title") or "")
        episodio = int(it.get("episode") or 0)
        temp_txt = it.get("temporada") or ""
        mtemp = re.search(r"(\d+)", str(temp_txt))
        temporada = int(mtemp.group(1)) if mtemp else 0
        # Informativos / deportes sueltos sin episodio → ruido.
        if episodio <= 0 and re.search(
            r"informativo|telediario|noticias|news|deportes|voleibol|f[uú]tbol",
            topic, re.I,
        ):
            continue
        if RUIDO.search(serie) or RUIDO.search(it.get("title") or ""):
            continue
        titulo_cap = (it.get("title") or "").strip()
        if episodio:
            capitulo = f"T{temporada:02d}E{episodio:02d}" if temporada else f"E{episodio:02d}"
            if titulo_cap:
                capitulo += f" · {titulo_cap}"
        else:
            capitulo = titulo_cap or "Programa"
        salida.append(Novedad(
            fecha=fecha.isoformat(),
            serie=serie.strip(),
            capitulo=capitulo,
            temporada=temporada,
            numero=episodio,
            plataforma="rtve",
            canal="RTVE",
            poster=_rtve_poster(it.get("thumbnail")),
            url=it.get("htmlUrl") or "",
            fuente="rtve",
        ))
    return salida


def _es_pelicula_epg(ev: dict) -> bool:
    """Evento suelto (sin serie), de ficción y de duración de largometraje."""
    if (ev.get("TipoContenido") or "") != "Individual" or ev.get("TituloSerie"):
        return False
    try:
        minutos = int(ev.get("Duracion") or 0)
    except (TypeError, ValueError):
        minutos = 0
    if minutos < 60:
        return False
    return bool(GENEROS_CINE.search(ev.get("GeneroComAntena") or ""))


def _movistar_epg(desde: dt.date, hasta: dt.date, timeout: float = 30.0) -> list[Novedad]:
    """Parrilla Mediaset (y laSexta) vía EPG Movistar+ — sin cookies."""
    span = max(1, (hasta - desde).days + 1)
    from_ts = dt.datetime.combine(desde, dt.time.min, tzinfo=TZ_ES).strftime("%Y-%m-%dT%H:%M:%S")
    headers = {
        "User-Agent": UA,
        "Accept": "application/json,*/*",
        "Accept-Language": "es-ES,es;q=0.9",
        "Referer": "https://www.movistarplus.es/programacion-tv",
    }
    salida: list[Novedad] = []
    try:
        with httpx.Client(timeout=timeout, headers=headers, follow_redirects=True) as client:
            for channel, (canal, plataforma) in MOVISTAR_CANALES.items():
                url = MOVISTAR_EPG.format(from_ts=from_ts, span=span, channel=channel)
                try:
                    resp = client.get(url)
                except httpx.HTTPError:
                    continue
                if resp.status_code >= 400:
                    continue
                try:
                    eventos = resp.json()
                except ValueError:
                    continue
                if not isinstance(eventos, list):
                    continue
                for ev in eventos:
                    serie = (
                        (ev.get("TituloSerie") or "").strip()
                        or (ev.get("Titulo") or "").strip()
                    )
                    if not serie:
                        continue
                    # Huecos de parrilla «Cine» / «BE MAD» sin ficha real.
                    if _norm(serie) in ("cine", _norm(canal)):
                        continue
                    pelicula = _es_pelicula_epg(ev)
                    ruido = RUIDO_VENTA if pelicula else RUIDO
                    if ruido.search(serie) or ruido.search(ev.get("Titulo") or ""):
                        continue
                    fecha_txt = (ev.get("FechaEmision") or "").strip()
                    if not fecha_txt:
                        start_ms = ev.get("FechaHoraInicio")
                        try:
                            when = dt.datetime.fromtimestamp(int(start_ms) / 1000, tz=dt.timezone.utc)
                            fecha_txt = when.astimezone(TZ_ES).date().isoformat()
                        except (TypeError, ValueError, OSError):
                            continue
                    try:
                        fecha = dt.date.fromisoformat(fecha_txt[:10])
                    except ValueError:
                        continue
                    if fecha < desde or fecha > hasta:
                        continue
                    temp_txt = f"{ev.get('Temporada') or ''} {ev.get('TituloEpisodio') or ''} {ev.get('TituloHorLinea2') or ''}"
                    cap_bits = []
                    if pelicula:
                        temporada, numero = 0, 0
                        if ev.get("Estreno"):
                            cap_bits.append("Estreno")
                        genero = (ev.get("GeneroComAntena") or "").strip()
                        if genero:
                            cap_bits.append(genero)
                    else:
                        temporada, numero = _parse_ep(temp_txt)
                        if not temporada:
                            temporada, numero = _parse_ep(serie)
                    if temporada or numero:
                        if temporada and numero:
                            cap_bits.append(f"T{temporada:02d}E{numero:02d}")
                        elif temporada:
                            cap_bits.append(f"T{temporada:02d}")
                        elif numero:
                            cap_bits.append(f"E{numero:02d}")
                    epi = (ev.get("TituloEpisodio") or "").strip().strip('"')
                    if epi and epi.lower() not in serie.lower():
                        cap_bits.append(epi)
                    try:
                        start_ms = int(ev.get("FechaHoraInicio") or 0)
                        hora = dt.datetime.fromtimestamp(start_ms / 1000, tz=dt.timezone.utc)
                        cap_bits.append(hora.astimezone(TZ_ES).strftime("%H:%M"))
                    except (TypeError, ValueError, OSError):
                        pass
                    poster = (ev.get("Imagen") or "").strip()
                    if not poster:
                        for im in ev.get("Imagenes") or []:
                            if isinstance(im, dict) and im.get("uri"):
                                poster = im["uri"]
                                break
                    salida.append(Novedad(
                        fecha=fecha.isoformat(),
                        serie=serie,
                        capitulo=" · ".join(cap_bits) or "Emisión",
                        temporada=temporada,
                        numero=numero,
                        plataforma=plataforma,
                        canal=canal,
                        poster=poster,
                        url=_mitele_busqueda(serie) if plataforma == "mitele" else "",
                        fuente="movistar-epg",
                        tipo="pelicula" if pelicula else "serie",
                    ))
    except (httpx.HTTPError, ValueError, TypeError):
        return salida
    return salida


def _mejor(a: Novedad, b: Novedad) -> Novedad:
    """Elige la ficha más útil al fusionar duplicados."""
    pa, pb = FUENTE_PRIO.get(a.fuente, 9), FUENTE_PRIO.get(b.fuente, 9)
    if pa != pb:
        base, other = (a, b) if pa < pb else (b, a)
    else:
        # Preferir la emisión más reciente si empatan.
        if a.fecha != b.fecha:
            base, other = (a, b) if a.fecha >= b.fecha else (b, a)
        else:
            base, other = (a, b) if bool(a.poster) >= bool(b.poster) else (b, a)
    if not base.poster and other.poster:
        base.poster = other.poster
    if not base.url and other.url:
        base.url = other.url
    if other.tipo == "pelicula":
        base.tipo = "pelicula"
    if other.temporada and not base.temporada and base.tipo != "pelicula":
        base.temporada, base.numero = other.temporada, other.numero
        if other.capitulo and "T" in other.capitulo:
            base.capitulo = other.capitulo
    fechas = sorted({*(a.fechas or [a.fecha]), *(b.fechas or [b.fecha]), a.fecha, b.fecha})
    base.fechas = fechas
    base.emisiones = (a.emisiones or 1) + (b.emisiones or 1)
    if fechas:
        base.fecha = fechas[-1]
    return base


def _agrupar(items: list[Novedad], hoy: str) -> list[Novedad]:
    # 1) Una entrada por programa+día+canal (colapsa reemisiones del mismo día).
    por_canal: dict[tuple[str, str, str], Novedad] = {}
    for item in items:
        item.estreno = item.fecha > hoy
        if not item.fechas:
            item.fechas = [item.fecha]
        key = (item.fecha, _norm(item.serie), _norm(item.canal) or item.plataforma)
        if key in por_canal:
            por_canal[key] = _mejor(por_canal[key], item)
        else:
            item.emisiones = 1
            por_canal[key] = item

    # 2) Mismo día + misma plataforma (U7D + EPG + TVmaze).
    por_dia: dict[tuple[str, str, str], Novedad] = {}
    for item in por_canal.values():
        key = (item.fecha, _norm(item.serie), item.plataforma)
        if key in por_dia:
            por_dia[key] = _mejor(por_dia[key], item)
        else:
            por_dia[key] = item

    # 3) Misma serie+plataforma+canal en el rango → una tarjeta (días agrupados).
    por_serie: dict[tuple[str, str, str], Novedad] = {}
    for item in por_dia.values():
        canal_k = _norm(item.canal) or item.plataforma
        key = (_norm(item.serie), item.plataforma, canal_k)
        if key in por_serie:
            por_serie[key] = _mejor(por_serie[key], item)
        else:
            por_serie[key] = item

    agrupados = list(por_serie.values())
    for item in agrupados:
        fechas = sorted(set(item.fechas or [item.fecha]))
        item.fechas = fechas
        if len(fechas) > 1:
            rango = f"{fechas[0]} → {fechas[-1]}"
            pref = f"{len(fechas)} días · {rango}"
        elif item.emisiones > 1:
            pref = f"{item.emisiones} emisiones"
        else:
            pref = ""
        if pref:
            cap = item.capitulo or ""
            if "días ·" not in cap.lower() and "emisiones" not in cap.lower():
                item.capitulo = f"{pref} · {cap}" if cap else pref
        item.fecha = fechas[-1] if fechas else item.fecha
        item.estreno = item.fecha > hoy
    agrupados.sort(key=lambda n: (n.fecha, n.canal.lower(), n.serie.lower()), reverse=True)
    return agrupados


def canales_disponibles(items: list[Novedad]) -> list[str]:
    vistos = sorted({i.canal for i in items if i.canal}, key=str.lower)
    return vistos


def novedades(desde: int = -3, hasta: int = 3) -> list[Novedad]:
    """Emisiones entre hoy+desde y hoy+hasta (días). Cacheado."""
    hoy = dt.date.today()
    clave = f"es4:{desde}:{hasta}:{hoy.isoformat()}"
    with _lock:
        guardado = _cache.get(clave)
        if guardado and time.time() - guardado[0] < CACHE_TTL:
            return guardado[1]

    d0 = hoy + dt.timedelta(days=desde)
    d1 = hoy + dt.timedelta(days=hasta)

    items: list[Novedad] = []
    items.extend(_atres_u7d(d0, d1))
    items.extend(_movistar_epg(d0, d1))
    items.extend(_rtve_recientes(d0, d1))
    for delta in range(desde, hasta + 1):
        items.extend(_tvmaze_es(hoy + dt.timedelta(days=delta)))

    resultado = _agrupar(items, hoy.isoformat())
    with _lock:
        _cache[clave] = (time.time(), resultado)
    return resultado
