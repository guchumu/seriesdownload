"""Detecta la plataforma a partir de una URL.

Foco del panel: Atresplayer, RTVE Play y Mitele (Mediaset).
"""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlsplit


@dataclass
class Destino:
    platform: str
    motivo: str
    aviso: str = ""


DOMINIOS: list[tuple[tuple[str, ...], str]] = [
    (("atresplayer.com",), "atresplayer"),
    (("rtve.es",), "rtve"),
    (("mitele.es", "mediasetinfinity.es", "telecinco.es", "cuatro.com"), "mitele"),
]

FUERA_DE_FOCO = (
    "netflix.com", "disneyplus.com", "primevideo.com", "amazon.",
    "max.com", "hbomax.com", "appletv.com", "tv.apple.com",
    "filmin.es", "movistarplus.es", "skyshowtime.com",
)


def _host(url: str) -> str:
    try:
        return (urlsplit(url).netloc or "").lower()
    except ValueError:
        return ""


def detect(url: str) -> Destino:
    """Devuelve a qué plataforma pertenece la URL."""
    texto = (url or "").strip()
    if not texto:
        return Destino("", "URL vacía")

    host = _host(texto)
    if not host and not texto.lower().startswith(("http://", "https://")):
        return Destino("", "no parece una URL")

    for dominios, platform in DOMINIOS:
        if any(d in host for d in dominios):
            return Destino(platform, f"dominio {host}")

    if any(d in host for d in FUERA_DE_FOCO):
        return Destino(
            "",
            f"dominio {host}",
            "SerieDash está centrado en Atresplayer, RTVE y Mitele. "
            "Netflix/Disney/Prime/Max y similares quedan fuera de este panel.",
        )

    return Destino("", f"no reconozco el dominio {host}")
