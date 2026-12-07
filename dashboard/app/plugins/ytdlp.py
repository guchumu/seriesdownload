from __future__ import annotations

import asyncio
import json
import os
import re
import shutil

from .base import BasePlugin, EpisodeInfo, PluginError, SeriesInfo

YTDLP = os.environ.get("YTDLP_BIN") or shutil.which("yt-dlp") or "yt-dlp"
CLEAN = re.compile(r"\s*-\s*Ver serie.*$", re.I)


class YtdlpPlugin(BasePlugin):
    """Plataformas que yt-dlp ya sabe leer: RTVE, Mitele y casi cualquier web con HLS/MP4."""

    key = "ytdlp"
    name = "yt-dlp generico"
    kind = "download"

    async def _dump(self, url: str) -> dict:
        cmd = [YTDLP, "-J", "--flat-playlist", "--no-warnings", "--no-color", url]
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
            )
            out, err = await asyncio.wait_for(proc.communicate(), timeout=240)
        except asyncio.TimeoutError as e:
            raise PluginError("yt-dlp tardo demasiado en leer la ficha.") from e
        except FileNotFoundError as e:
            raise PluginError("No se encontro el ejecutable yt-dlp en el contenedor.") from e
        if proc.returncode != 0:
            detail = (err or b"").decode("utf-8", "replace").strip().splitlines()
            raise PluginError("yt-dlp: " + (detail[-1] if detail else "fallo desconocido"))
        try:
            return json.loads(out.decode("utf-8", "replace"))
        except ValueError as e:
            raise PluginError("yt-dlp devolvio una respuesta no valida.") from e

    async def browse(self, url: str) -> SeriesInfo:
        data = await self._dump(url)
        title = CLEAN.sub("", (data.get("title") or "Serie")).strip()
        entries = data.get("entries") or []

        episodes: list[EpisodeInfo] = []
        if entries:
            for idx, ent in enumerate(entries, start=1):
                season = int(ent.get("season_number") or 1)
                number = int(ent.get("episode_number") or idx)
                episodes.append(
                    EpisodeInfo(
                        season=season,
                        number=number,
                        title=CLEAN.sub("", (ent.get("title") or f"T{season}E{number}")).strip(),
                        url=ent.get("url") or ent.get("webpage_url") or "",
                        external_id=str(ent.get("id") or ""),
                        description=(ent.get("description") or "")[:400],
                    )
                )
        elif data.get("id"):
            episodes.append(
                EpisodeInfo(
                    season=1,
                    number=1,
                    title=title,
                    url=data.get("webpage_url") or url,
                    external_id=str(data.get("id")),
                    description=(data.get("description") or "")[:400],
                )
            )

        if not episodes:
            raise PluginError("No se encontraron capitulos en esa URL.")

        episodes.sort(key=lambda e: (e.season, e.number))
        return SeriesInfo(
            external_id=str(data.get("id") or url),
            title=title,
            url=url,
            poster=data.get("thumbnail") or "",
            year=(data.get("upload_date") or "")[:4],
            description=(data.get("description") or "")[:800],
            episodes=episodes,
        )
