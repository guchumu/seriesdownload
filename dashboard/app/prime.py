"""Catálogo de Prime Video: lista temporadas y capítulos de una serie.

Usa la llamada que hace el reproductor web (`playerChromeResources` con
`desiredResources=catalogMetadataV2`). El JSON de Amazon cambia de forma según la
región y el título, así que el parser es tolerante: busca recursivamente objetos
que parezcan un capítulo (número de episodio + identificador + título) en vez de
depender de una ruta fija.

Requiere cookies de sesión. Con `PRIME_DEBUG=1` guarda la respuesta cruda para
afinar el parser.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

import httpx

GTI = re.compile(r"amzn1\.dv\.gti\.[0-9a-fA-F-]+")
API = "https://atv-ps-eu.primevideo.com/cdp/lumina/playerChromeResources/v1"
PLAYBACK = "https://atv-ps-eu.primevideo.com/cdp/catalog/GetPlaybackResources"
PAGE = "https://www.primevideo.com/detail/{gti}"
HYDRATION = re.compile(
    r'<script id="dv-web-page-hydration-data"[^>]*>(.*?)</script>', re.S)
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")

SEASON_KEYS = ("seasonNumber", "season_number", "season")
EPISODE_KEYS = ("episodeNumber", "episode_number", "episode")
ID_KEYS = ("titleId", "titleID", "gti", "entityId", "id")
TITLE_KEYS = ("title", "displayTitle", "name", "episodeTitle")


class PrimeError(Exception):
    """Error esperable del catálogo de Prime."""


@dataclass
class PrimeCatalog:
    title: str
    page_id: str
    episodes: list["PrimeEpisode"]
    poster: str = ""
    seasons: list[int] = field(default_factory=list)


@dataclass
class PrimeEpisode:
    season: int
    number: int
    title: str
    entity_id: str


def gti_from(text: str) -> str:
    m = GTI.search(text or "")
    return m.group(0) if m else ""


def params_from_url(url: str) -> dict:
    """Saca deviceID/deviceTypeID/marketplaceID de una URL copiada."""
    from urllib.parse import parse_qs, urlsplit

    q = parse_qs(urlsplit(url).query)
    out: dict[str, str] = {}
    for key, target in (("deviceID", "device_id"), ("deviceTypeID", "device_type_id"),
                        ("marketplaceID", "marketplace_id")):
        if q.get(key):
            out[target] = q[key][0]
    gti = gti_from(url) or (q.get("entityId") or [""])[0]
    if gti:
        out["entity_id"] = gti
    return out


def fetch_catalog(entity_id: str, cfg: dict, cookies: str = "",
                  timeout: float = 30.0) -> dict:
    """Pide catalogMetadataV2 para un entityId (serie, temporada o capítulo)."""
    device_id = (cfg.get("device_id") or "").strip()
    device_type = (cfg.get("device_type_id") or "AOAGZA014O5RE").strip()
    marketplace = (cfg.get("marketplace_id") or "A3K6Y4MI8GDYMT").strip()
    if not device_id:
        raise PrimeError(
            "Falta deviceID de Prime. Pega en Ajustes la URL de "
            "playerChromeResources o de la serie (contiene deviceID)."
        )

    params = {
        "deviceID": device_id,
        "deviceTypeID": device_type,
        "gascEnabled": "true",
        "marketplaceID": marketplace,
        "uxLocale": "es_ES",
        "desiredResources": "catalogMetadataV2,inPlaybackRatingV3,playbackRestrictions",
        "entityId": entity_id,
        "firmware": "1",
        "widgetScheme": "pvplayer-web-v6",
        "excludeProfileLockRestrictions": "true",
    }
    headers = {
        "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                       "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"),
        "Accept": "application/json",
    }
    if cookies:
        headers["Cookie"] = cookies

    try:
        with httpx.Client(timeout=timeout, follow_redirects=True) as client:
            resp = client.get(API, params=params, headers=headers)
    except httpx.HTTPError as exc:
        raise PrimeError(f"No se pudo consultar el catalogo: {exc}") from exc
    if resp.status_code >= 400:
        raise PrimeError(
            f"El catalogo respondio {resp.status_code}. Cookies caducadas o deviceID "
            "de otra sesion."
        )
    try:
        data = resp.json()
    except ValueError as exc:
        raise PrimeError("El catalogo no devolvio JSON.") from exc

    if os.environ.get("PRIME_DEBUG"):
        try:
            out = Path(os.environ.get("DATA_DIR", ".")) / "prime_catalog.json"
            out.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")
        except OSError:
            pass
    return data


def _first_int(node: dict, keys) -> int | None:
    for key in keys:
        if key in node:
            try:
                return int(str(node[key]).strip())
            except (TypeError, ValueError):
                continue
    return None


def _first_str(node: dict, keys) -> str:
    for key in keys:
        value = node.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def series_title(data: dict) -> str:
    """Busca un titulo de serie en el JSON sin depender de la ruta exacta."""
    candidatos: list[str] = []

    def visit(node, depth: int = 0) -> None:
        if depth > 6:
            return
        if isinstance(node, dict):
            for key in ("title", "displayTitle", "name", "seriesTitle"):
                value = node.get(key)
                if isinstance(value, str) and 2 < len(value) < 90:
                    candidatos.append(value.strip())
            for value in node.values():
                visit(value, depth + 1)
        elif isinstance(node, list):
            for value in node:
                visit(value, depth + 1)

    visit(data)
    for c in candidatos:
        if not c.upper().startswith(("T1", "S1")) and "amzn1" not in c:
            return c
    return ""


def episodes_from_json(data: dict) -> list[PrimeEpisode]:
    """Recorre el JSON buscando objetos con pinta de capítulo."""
    encontrados: dict[str, PrimeEpisode] = {}

    def visit(node) -> None:
        if isinstance(node, dict):
            number = _first_int(node, EPISODE_KEYS)
            ident = _first_str(node, ID_KEYS)
            if number is not None and ident.startswith("amzn1.dv.gti"):
                season = _first_int(node, SEASON_KEYS) or 1
                titulo = _first_str(node, TITLE_KEYS) or f"T{season:02d}E{number:02d}"
                encontrados[ident] = PrimeEpisode(season, number, titulo, ident)
            for value in node.values():
                visit(value)
        elif isinstance(node, list):
            for value in node:
                visit(value)

    visit(data)
    return sorted(encontrados.values(), key=lambda e: (e.season, e.number))


# --------------------------------------------------------------------------
# Catálogo desde la página pública de detalle
# --------------------------------------------------------------------------
def _hydration(data: dict) -> dict:
    """Devuelve el estado con los nodos de detalle de la página."""
    try:
        return (data["init"]["preparations"]["body"]["btf"]["state"])
    except (KeyError, TypeError):
        return {}


def page_key(text: str) -> str:
    """Acepta un gti completo o el ID corto de /detail/ (0NGJWN4I3V9O8AY50RRY31MQV4)."""
    gti = gti_from(text)
    if gti:
        return gti
    m = re.search(r"/(?:detail|storefront|region|watch|gp/video/detail)/([A-Za-z0-9]{8,})", text)
    if m:
        return m.group(1)
    m = re.search(r"\b([A-Z0-9]{12,})\b", text)
    return m.group(1) if m else ""


def catalog_from_page(gti_or_url: str, timeout: float = 30.0,
                      langs: str = "es-ES,es;q=0.9") -> PrimeCatalog:
    """Lista los capítulos de la temporada de un gti leyendo la página pública.

    No necesita cookies: Prime publica la ficha con los episodios embebidos.
    Devuelve (titulo_serie, capitulos) con el gti de cada capítulo.
    """
    gti = page_key(gti_or_url)
    if not gti:
        raise PrimeError("No encuentro un identificador de Prime en esa URL.")

    url = PAGE.format(gti=gti)
    headers = {"User-Agent": UA, "Accept-Language": langs,
               "Accept": "text/html,application/xhtml+xml"}
    try:
        with httpx.Client(timeout=timeout, follow_redirects=True) as client:
            resp = client.get(url, headers=headers)
    except httpx.HTTPError as exc:
        raise PrimeError(f"No se pudo abrir la ficha de Prime: {exc}") from exc
    if resp.status_code >= 400:
        raise PrimeError(f"La ficha de Prime devolvio HTTP {resp.status_code}.")

    match = HYDRATION.search(resp.text)
    if not match:
        raise PrimeError("La ficha no trae los datos de capítulos (formato cambiado).")
    try:
        data = json.loads(match.group(1))
    except ValueError as exc:
        raise PrimeError("Los datos de la ficha no son JSON valido.") from exc

    estado = _hydration(data)
    nodos = ((estado.get("detail") or {}).get("detail") or {})
    if not nodos:
        raise PrimeError("La ficha no tiene nodos de detalle.")

    # Temporada(s) presentes en la página
    temporadas: dict[str, int] = {}
    series = ""
    for key, node in nodos.items():
        if node.get("titleType") == "season":
            num = node.get("seasonNumber")
            if num is not None:
                try:
                    temporadas[key] = int(num)
                except (TypeError, ValueError):
                    pass
            titulo = node.get("title") or ""
            if titulo:
                series = re.sub(r"\s*[-:·]\s*Temporada.*$", "", titulo).strip() or series

    season_default = next(iter(temporadas.values()), 1)

    poster = ""
    for _k, n in nodos.items():
        if n.get("titleType") == "season":
            imgs = n.get("images") or {}
            poster = (imgs.get("covershot") or imgs.get("packshot")
                      or imgs.get("coverImage") or "")
            if poster:
                break
    if not poster:
        for _k, n in nodos.items():
            imgs = n.get("images") or {}
            poster = imgs.get("packshot") or imgs.get("coverImage") or ""
            if poster:
                break

    capitulos: list[PrimeEpisode] = []
    for key, node in nodos.items():
        if node.get("titleType") != "episode":
            continue
        try:
            number = int(str(node.get("episodeNumber")))
        except (TypeError, ValueError):
            continue
        titulo = (node.get("title") or f"T{season_default:02d}E{number:02d}").strip()
        capitulos.append(PrimeEpisode(season_default, number, titulo, key))

    if not capitulos:
        raise PrimeError("No he encontrado capítulos en esa ficha de Prime.")

    if not series:
        series = _series_from_state(estado) or "Prime"

    pagina = (estado.get("pageTitleId") or "").strip()
    if not pagina:
        pagina = next((k for k, n in nodos.items() if n.get("titleType") == "season"), gti)

    capitulos.sort(key=lambda e: (e.season, e.number))
    temporadas_vistas = sorted({e.season for e in capitulos})
    return PrimeCatalog(title=series, page_id=pagina or gti, episodes=capitulos,
                        poster=poster, seasons=temporadas_vistas)


def _series_from_state(estado: dict) -> str:
    """Intenta sacar el titulo de la serie del encabezado de la página."""
    for contenedor in ("headerDetail", "detail"):
        bloque = estado.get(contenedor) or {}
        if isinstance(bloque, dict):
            for valor in bloque.values():
                if isinstance(valor, dict):
                    titulo = valor.get("seriesTitle") or valor.get("title")
                    if isinstance(titulo, str) and titulo.strip():
                        return re.sub(r"\s*[-:·]\s*Temporada.*$", "", titulo).strip()
    return ""


# --------------------------------------------------------------------------
# Reproducción: pistas + licencia de un capítulo
# --------------------------------------------------------------------------
@dataclass
class PrimePlayback:
    tracks: list[str]
    license_url: str
    raw_keys: list[str] = field(default_factory=list)


def _walk_strings(node, pred, out: list[str], depth: int = 0) -> None:
    if depth > 10:
        return
    if isinstance(node, dict):
        for value in node.values():
            _walk_strings(value, pred, out, depth + 1)
    elif isinstance(node, list):
        for value in node:
            _walk_strings(value, pred, out, depth + 1)
    elif isinstance(node, str):
        if pred(node) and node not in out:
            out.append(node)


def playback(title_id: str, cfg: dict, cookies: str = "",
             timeout: float = 30.0) -> PrimePlayback:
    """Pide PlaybackUrls del capítulo. Devuelve pistas .mp4 y URL de licencia."""
    device_id = (cfg.get("device_id") or "").strip()
    if not device_id:
        raise PrimeError(
            "Falta deviceID de Prime para pedir la reproduccion. "
            "Pega una vez la URL de playerChromeResources en Ajustes."
        )

    params = {
        "deviceID": device_id,
        "deviceTypeID": (cfg.get("device_type_id") or "AOAGZA014O5RE").strip(),
        "gascEnabled": "true",
        "marketplaceID": (cfg.get("marketplace_id") or "A3K6Y4MI8GDYMT").strip(),
        "uxLocale": "es_ES",
        "firmware": "1",
        "titleId": title_id,
        "consumptionType": "Streaming",
        "desiredResources": "PlaybackUrls,SubtitleUrls,ForcedNarratives,PlaybackSettings",
        "widgetScheme": "pvplayer-web-v6",
        "excludeProfileLockRestrictions": "true",
    }
    headers = {
        "User-Agent": UA,
        "Accept": "application/json",
        "Referer": "https://www.primevideo.com/",
        "Origin": "https://www.primevideo.com",
    }
    if cookies:
        headers["Cookie"] = cookies

    try:
        with httpx.Client(timeout=timeout, follow_redirects=True) as client:
            resp = client.get(PLAYBACK, params=params, headers=headers)
    except httpx.HTTPError as exc:
        raise PrimeError(f"No se pudo pedir la reproduccion: {exc}") from exc

    if os.environ.get("PRIME_DEBUG"):
        try:
            out = Path(os.environ.get("DATA_DIR", ".")) / "prime_playback.json"
            out.write_text(resp.text[:2_000_000], "utf-8")
        except OSError:
            pass

    if resp.status_code >= 400:
        raise PrimeError(
            f"La reproduccion respondio {resp.status_code}. Cookies caducadas, "
            "titulo no incluido en la suscripcion o deviceID de otra sesion."
        )
    try:
        data = resp.json()
    except ValueError:
        # Algunas respuestas llegan con prefijo anti-JSON-hijacking
        texto = resp.text
        inicio = texto.find("{")
        if inicio < 0:
            raise PrimeError("La reproduccion no devolvio JSON.")
        try:
            data = json.loads(texto[inicio:])
        except ValueError as exc:
            raise PrimeError("La reproduccion devolvio un JSON invalido.") from exc

    pistas: list[str] = []
    licencias: list[str] = []

    CDN_HINTS = ("vod-dash", "aiv-cdn", "aiv-delivery", "pv-cdn", "akamaized",
                 "cloudfront", "amazonaws", "media-amazon")

    def es_pista(url: str) -> bool:
        # Prime sirve el DASH en URLs sin extensión: .../dm/3$<token>
        if not url.lower().startswith(("http://", "https://")):
            return False
        base = url.split("?", 1)[0].lower()
        if base.endswith((".mp4", ".m4s", ".mpd", ".m3u8", ".ts")):
            return True
        if "/dm/" in base:
            return True
        return any(h in base for h in CDN_HINTS)

    def es_licencia(url: str) -> bool:
        low = url.lower()
        return "license" in low or "widevine" in low

    _walk_strings(data, es_pista, pistas)
    _walk_strings(data, es_licencia, licencias)

    # Se descartan subtítulos; el manifiesto DASH de Prime es la URL con /dm/.
    def _limpia(url: str) -> bool:
        low = url.lower().split("?", 1)[0]
        return not low.endswith((".vtt", ".ttml", ".srt", ".dfxp"))

    manifiestos = [u for u in pistas if "/dm/" in u.lower().split("?", 1)[0]
                   or u.lower().split("?", 1)[0].endswith((".mpd", ".m3u8"))]
    mp4 = [u for u in pistas if u.lower().split("?", 1)[0].endswith((".mp4", ".m4s"))
           and _limpia(u)]
    elegidas = manifiestos or mp4 or [u for u in pistas if _limpia(u)]
    if not elegidas:
        from . import applog

        guardado = ""
        try:
            guardado = applog.save_report("prime_playback", data)
        except Exception:  # noqa: BLE001
            pass
        pista = (f" Se guardo el volcado en /debug/report/{guardado}."
                 if guardado else " Revisa /debug para el volcado.")
        raise PrimeError("La reproduccion no trajo pistas." + pista)

    licencia = next((u for u in licencias if "GetWidevineLicense" in u), "") \
        or (licencias[0] if licencias else "")

    return PrimePlayback(tracks=elegidas[:4], license_url=licencia, raw_keys=pistas[:8])
