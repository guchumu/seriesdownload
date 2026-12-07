"""Detecta la plataforma a partir de una URL.

Así el alta no obliga a elegir plataforma a mano: se pega el enlace y el panel
enruta al plugin correspondiente.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlsplit

MANIFEST = (".mpd", ".m3u8", "manifest.mpd", ".ism/manifest")
MEDIA = (".mp4", ".m4s", ".m4v", ".webm", ".ts")
GTI = re.compile(r"amzn1\.dv\.gti\.[0-9a-fA-F-]+")


@dataclass
class Destino:
    platform: str
    motivo: str
    aviso: str = ""


DOMINIOS: list[tuple[tuple[str, ...], str]] = [
    (("primevideo.com", "amazon.com", "amazon.es", "amazon.co.uk", "aiv-cdn.net"), "primedrm"),
    (("netflix.com",), "netflix"),
    (("disneyplus.com",), "disneydrm"),
    (("max.com", "hbomax.com"), "hbo"),
    (("atresplayer.com",), "atresplayer"),
    (("rtve.es",), "rtve"),
    (("mitele.es",), "mitele"),
    (("filmin.es",), "filmin"),
    (("movistarplus.es", "movistar.es"), "movistar"),
    (("skyshowtime.com",), "skyshowtime"),
    (("appletv.com", "tv.apple.com"), "appletv"),
]

# Plataformas cuya ficha todavía no sabe leer el panel.
PENDIENTES = {
    "netflix": "Netflix usa MSL: manifiesto y licencia viajan cifrados en la misma "
               "petición, así que aún no se puede descargar desde el panel.",
    "disneydrm": "Disney+ aún no tiene resolver de catálogo en el panel.",
    "hbo": "Max/HBO no está soportado para descarga todavía.",
    "filmin": "Filmin no está soportado para descarga todavía.",
    "movistar": "Movistar+ no está soportado para descarga todavía.",
    "skyshowtime": "SkyShowtime no está soportado para descarga todavía.",
    "appletv": "Apple TV+ no está soportado para descarga todavía.",
}


def _host(url: str) -> str:
    try:
        return (urlsplit(url).netloc or "").lower()
    except ValueError:
        return ""


def _es_media(url: str) -> bool:
    path = url.split("?", 1)[0].lower()
    return any(path.endswith(ext) for ext in MEDIA + MANIFEST)


def detect(url: str) -> Destino:
    """Devuelve a qué plataforma pertenece la URL."""
    texto = (url or "").strip()
    if not texto:
        return Destino("", "URL vacía")

    # Varias URLs (lista de capítulos o pistas): genérico si son de CDN.
    if len([ln for ln in texto.splitlines() if ln.strip()]) > 1:
        return Destino("drm", "varias líneas: lista de capítulos")

    host = _host(texto)
    if not host and not texto.lower().startswith(("http://", "https://")):
        # Un gti suelto o un ID
        if GTI.search(texto):
            return Destino("primedrm", "identificador de Prime")
        if re.fullmatch(r"[A-Za-z0-9]{8,}", texto):
            return Destino("primedrm", "ID corto de Prime")
        return Destino("", "no parece una URL")

    if _es_media(texto) and ("amazon" in host or "akamaized" in host or "pv-cdn" in host
                             or "cloudfront" in host or "amazonaws" in host):
        return Destino("primedrm", "pista de vídeo/audio de un CDN")

    if _es_media(texto):
        return Destino("drm", "manifiesto o pista directa")

    for dominios, platform in DOMINIOS:
        if any(d in host for d in dominios):
            aviso = PENDIENTES.get(platform, "")
            return Destino(platform, f"dominio {host}", aviso)

    return Destino("", f"no reconozco el dominio {host}")
