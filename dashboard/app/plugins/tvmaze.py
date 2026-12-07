from __future__ import annotations

import re

import httpx

from .base import BasePlugin, EpisodeInfo, PluginError, SeriesInfo

API = "https://api.tvmaze.com"
TAG = re.compile(r"<[^>]+>")
SHOW_ID = re.compile(r"(\d+)")


class TvmazePlugin(BasePlugin):
    """Solo seguimiento: usa TVmaze para saber que capitulos existen y cuando se emiten."""

    key = "tvmaze"
    name = "TVmaze (seguimiento)"
    kind = "track"

    PLATAFORMAS = ("netflix.com", "primevideo.com", "amazon.", "disneyplus.com",
                   "max.com", "hbomax.com", "filmin.es", "appletv", "movistar")

    async def browse(self, url: str) -> SeriesInfo:
        if any(p in url.lower() for p in self.PLATAFORMAS):
            raise PluginError(
                "Esa URL es de la plataforma, no de TVmaze. Para descargar con DRM usa "
                "la plataforma 'Netflix / Prime (DASH con DRM)' y pega el manifiesto .mpd. "
                "El seguimiento semanal se hace con la URL o el ID de TVmaze."
            )
        m = SHOW_ID.search(url)
        if not m:
            raise PluginError("Pega la URL de TVmaze o el ID numerico de la serie.")
        show_id = m.group(1)
        try:
            async with httpx.AsyncClient(timeout=30) as client:
                r = await client.get(f"{API}/shows/{show_id}?embed=episodes")
        except httpx.HTTPError as e:
            raise PluginError(f"TVmaze: fallo de red: {e}") from e
        if r.status_code != 200:
            raise PluginError(f"TVmaze: HTTP {r.status_code}")
        show = r.json()

        image = (show.get("image") or {}).get("medium") or ""
        premiered = show.get("premiered") or ""
        summary = TAG.sub("", show.get("summary") or "").strip()

        episodes: list[EpisodeInfo] = []
        for ep in (show.get("_embedded") or {}).get("episodes") or []:
            if ep.get("season") is None or ep.get("number") is None:
                continue
            episodes.append(
                EpisodeInfo(
                    season=int(ep["season"]),
                    number=int(ep["number"]),
                    title=ep.get("name") or f"T{ep['season']}E{ep['number']}",
                    url=ep.get("url") or "",
                    external_id=str(ep.get("id") or ""),
                    air_date=ep.get("airdate") or "",
                    description=(TAG.sub("", ep.get("summary") or ""))[:400],
                )
            )
        if not episodes:
            raise PluginError("TVmaze no tiene capitulos para esa serie.")

        episodes.sort(key=lambda e: (e.season, e.number))
        return SeriesInfo(
            external_id=str(show["id"]),
            title=show.get("name") or "Serie",
            url=f"https://www.tvmaze.com/shows/{show['id']}",
            poster=image,
            year=premiered[:4],
            description=summary[:800],
            episodes=episodes,
        )

    async def resolve(self, series: dict, episode: dict) -> str:
        raise PluginError("Serie solo de seguimiento: su descarga no es posible desde esta app.")

    async def search(self, term: str) -> list[dict]:
        try:
            async with httpx.AsyncClient(timeout=20) as client:
                r = await client.get(f"{API}/search/shows", params={"q": term})
            if r.status_code != 200:
                return []
            data = r.json()
        except (httpx.HTTPError, ValueError):
            return []
        out = []
        for item in data[:12]:
            show = item.get("show") or {}
            out.append(
                {
                    "id": show.get("id"),
                    "title": show.get("name"),
                    "year": (show.get("premiered") or "")[:4],
                    "poster": ((show.get("image") or {}).get("medium")) or "",
                    "description": TAG.sub("", show.get("summary") or "")[:180],
                    "url": f"https://www.tvmaze.com/shows/{show.get('id')}",
                }
            )
        return out
