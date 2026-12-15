from __future__ import annotations

import json
from dataclasses import dataclass, field


class PluginError(Exception):
    """Error esperable: se muestra en la UI sin traza."""


@dataclass
class EpisodeInfo:
    season: int
    number: int
    title: str
    url: str = ""
    external_id: str = ""
    air_date: str = ""
    description: str = ""


@dataclass
class SeriesInfo:
    external_id: str
    title: str
    url: str
    poster: str = ""
    year: str = ""
    description: str = ""
    episodes: list[EpisodeInfo] = field(default_factory=list)


class BasePlugin:
    key = ""
    name = ""
    kind = "download"          # download | track
    can_browse = True
    # browse() devuelve el catálogo entero con external_id estables: lo que no salga
    # ya no existe y se puede limpiar al comprobar.
    full_listing = False

    def __init__(self, platform: dict):
        self.platform = platform
        try:
            self.cfg = json.loads(platform.get("config") or "{}")
        except json.JSONDecodeError:
            self.cfg = {}

    async def browse(self, url: str) -> SeriesInfo:
        raise PluginError(f"{self.name}: no se pueden listar capítulos desde una URL.")

    async def refresh(self, series: dict) -> list[EpisodeInfo]:
        info = await self.browse(series["url"])
        return info.episodes

    async def resolve(self, series: dict, episode: dict) -> str:
        return episode["url"]

    async def search(self, term: str) -> list[dict]:
        return []
