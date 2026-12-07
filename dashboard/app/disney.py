"""Disney+: catálogo y reproducción.

- El catálogo sale del JSON de `explore/v1.21/page/entity-…`, que trae las
  temporadas y, dentro, los capítulos con su `resourceId` (un base64 con
  mediaId/availId). Ese JSON se obtiene con el navegador (ver browser_capture).
- La reproducción es un POST a `v7/playback/ctr-regular` con ese `playbackId`
  y las cabeceras del SDK web; devuelve las fuentes firmadas y los derechos de
  reproducción (JWT) que usa la licencia.
"""

from __future__ import annotations

import base64
import json
import os
import uuid
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from . import applog

PLAYBACK = "https://disney.playback.edge.bamgrid.com/v7/playback/ctr-regular"
LICENSE = "https://disney.playback.edge.bamgrid.com/widevine/v1/obtain-license"
CERT = "https://playback-certs.bamgrid.com/static/v1.0/widevine.bin"

CABECERAS_SDK = {
    "accept": "application/vnd.media-service+json",
    "content-type": "application/json",
    "origin": "https://www.disneyplus.com",
    "referer": "https://www.disneyplus.com/",
    "x-application-version": "61922840_bap",
    "x-bamsdk-client-id": "disney-svod-3d9324fc",
    "x-bamsdk-platform": "javascript/macosx/chrome",
    "x-bamsdk-version": "36.0.9",
    "x-dss-edge-accept": "vnd.dss.edge+json; version=2",
    "x-dss-feature-filtering": "true",
    "user-agent": ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                   "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"),
}


class DisneyError(Exception):
    """Error esperable de Disney+."""


@dataclass
class DisneyEpisode:
    season: int
    number: int
    title: str
    playback_id: str
    item_id: str = ""


@dataclass
class DisneyPlayback:
    manifest: str
    license_url: str = LICENSE
    headers: dict = field(default_factory=dict)
    rights: str = ""


def _entero(valor, defecto: int = 0) -> int:
    try:
        return int(str(valor).strip())
    except (TypeError, ValueError):
        return defecto


def catalogo_desde_json(texto: str) -> tuple[str, str, list[DisneyEpisode]]:
    """Interpreta el JSON de la página de Disney+ (explore)."""
    try:
        data = json.loads(texto)
    except ValueError:
        return "", "", []

    pagina = (data.get("data") or {}).get("page")
    if not isinstance(pagina, dict):
        return "", "", []

    poster = ""
    visuales = pagina.get("visuals") or {}
    for valor in visuales.values():
        if isinstance(valor, dict):
            imagen = valor.get("image") or valor.get("background")
            if isinstance(imagen, str) and imagen.startswith("http"):
                poster = poster or imagen
    if not poster:
        for valor in visuales.values():
            if isinstance(valor, str) and valor.startswith("http") and valor.endswith(
                    (".jpg", ".jpeg", ".png", ".webp")):
                poster = valor
                break

    episodios: dict[str, DisneyEpisode] = {}
    titulo_serie = ""

    for contenedor in pagina.get("containers") or []:
        for temporada in contenedor.get("seasons") or []:
            num_temporada = _entero((temporada.get("visuals") or {}).get("seasonNumber"))
            for item in temporada.get("items") or []:
                vis = item.get("visuals") or {}
                accion = (item.get("actions") or [{}])[0]
                playback_id = accion.get("resourceId") or ""
                if not playback_id:
                    continue
                numero = _entero(vis.get("episodeNumber"))
                temporada_item = _entero(vis.get("seasonNumber"), num_temporada or 1)
                titulo = (vis.get("title") or vis.get("episodeTitle")
                          or f"T{temporada_item:02d}E{numero:02d}")
                if not titulo_serie:
                    serie = vis.get("seriesTitle") or vis.get("seriesName")
                    if isinstance(serie, str):
                        titulo_serie = serie
                episodios[playback_id] = DisneyEpisode(
                    season=temporada_item, number=numero, title=titulo,
                    playback_id=playback_id, item_id=str(item.get("id") or ""))
                if not poster:
                    for clave in ("image", "thumbnail", "tile"):
                        imagen = vis.get(clave)
                        if isinstance(imagen, str) and imagen.startswith("http"):
                            poster = imagen
                            break

    lista = sorted(episodios.values(), key=lambda e: (e.season, e.number))
    return titulo_serie, poster, lista


def playback(playback_id: str, timeout: float = 30.0) -> DisneyPlayback:
    """Pide las fuentes de reproducción para un playbackId."""
    if not playback_id:
        raise DisneyError("Falta el playbackId del capítulo.")

    cuerpo = {
        "playbackId": playback_id,
        "playback": {
            "attributes": {
                "resolution": {"max": ["1920x1080"]},
                "protocol": "HTTPS",
                "frameRates": [60],
                "playbackInitiationContext": "ONLINE",
            },
        },
    }
    cabeceras = dict(CABECERAS_SDK)
    cabeceras["x-request-id"] = str(uuid.uuid4())

    try:
        with httpx.Client(timeout=timeout, follow_redirects=True) as cliente:
            resp = cliente.post(PLAYBACK, json=cuerpo, headers=cabeceras)
    except httpx.HTTPError as exc:
        raise DisneyError(f"No se pudo pedir la reproducción: {exc}") from exc

    if os.environ.get("DISNEY_DEBUG"):
        try:
            (Path(os.environ.get("DATA_DIR", ".")) / "disney_playback.json").write_text(
                resp.text[:2_000_000], "utf-8")
        except OSError:
            pass

    if resp.status_code >= 400:
        raise DisneyError(
            f"Disney respondió {resp.status_code} al pedir la reproducción. "
            "El playbackId caduca: vuelve a capturar la ficha.")
    try:
        datos = resp.json()
    except ValueError as exc:
        raise DisneyError("Disney no devolvió JSON en la reproducción.") from exc

    flujo = datos.get("stream") or {}
    fuentes = flujo.get("sources") or []
    urls = []
    for fuente in fuentes:
        completo = fuente.get("complete") or {}
        url = completo.get("url") or ""
        if url:
            urls.append(url)
    if not urls:
        raise applog_error(datos)

    manifest = next((u for u in urls if ".m3u8" in u or ".mpd" in u), urls[0])
    derechos = ((flujo.get("playbackRights") or {}).get("playbackRightsContext") or "")
    return DisneyPlayback(manifest=manifest, license_url=LICENSE,
                          headers={"Authorization": f"Bearer {derechos}"} if derechos else {},
                          rights=derechos)


def applog_error(datos: dict):
    """Guarda el JSON y devuelve un error con pista."""
    guardado = ""
    try:
        guardado = applog.save_report("disney_playback", datos)
    except Exception:  # noqa: BLE001
        pass
    extra = f" Volcado en /debug/report/{guardado}." if guardado else ""
    return DisneyError("La reproducción no trajo fuentes de vídeo." + extra)
