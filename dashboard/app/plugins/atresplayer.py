from __future__ import annotations

import asyncio
import re
from pathlib import Path
from urllib.parse import parse_qs, urljoin, urlparse

import httpx

from .. import cookies, db
from .base import BasePlugin, EpisodeInfo, PluginError, SeriesInfo

API = "https://api.atresplayer.com"
WEB = "https://www.atresplayer.com"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"

EP_RE = re.compile(r"Cap[ií]tulo\s+(\d+)", re.I)


def cookie_header_from_text(text: str) -> str:
    return cookies.header(text, "atresplayer")


def cookie_header_from_netscape(path: Path) -> str:
    try:
        return cookie_header_from_text(path.read_text(encoding="utf-8", errors="ignore"))
    except OSError:
        return ""


class AtresplayerPlugin(BasePlugin):
    key = "atresplayer"
    name = "Atresplayer"
    kind = "download"

    def _cookies(self) -> str:
        if self.cfg.get("cookie"):
            return self.cfg["cookie"]
        fname = self.cfg.get("cookies_file") or ""
        if not fname:
            # Sin configuracion: vale cualquier .txt que deje el exportador.
            for candidate in ("atresplayer.txt", "atresplayer.json",
                              "atresplayer_cookies.txt", "atresplayer_cookies.json"):
                if (db.COOKIES_DIR / candidate).exists():
                    fname = candidate
                    break
        if fname:
            p = Path(fname)
            if not p.is_absolute():
                p = db.COOKIES_DIR / fname
            return cookie_header_from_netscape(p)
        return ""

    async def _get(self, client: httpx.AsyncClient, url: str, what: str) -> dict:
        try:
            r = await client.get(url)
        except httpx.HTTPError as e:
            raise PluginError(f"Atresplayer: fallo de red ({what}): {e}") from e
        if r.status_code != 200:
            raise PluginError(f"Atresplayer: {what} devolvio HTTP {r.status_code}")
        try:
            return r.json()
        except ValueError as e:
            raise PluginError(f"Atresplayer: respuesta no JSON en {what}") from e

    async def browse(self, url: str) -> SeriesInfo:
        path = urlparse(url).path
        headers = {"User-Agent": UA, "Accept": "application/json"}
        cookies = self._cookies()

        async with httpx.AsyncClient(timeout=30, headers=headers, follow_redirects=True) as client:
            entry = await self._get(client, f"{API}/client/v1/url?href={path}", "resolucion de URL")
            page = await self._get(client, entry["href"], "ficha")
            if page.get("pageType") not in ("FORMAT", "SEASON", "EPISODE"):
                raise PluginError("Atresplayer: pega la URL de una serie, temporada o capitulo.")

            fmt = page.get("format") or {}
            fmt_id = fmt.get("id")
            if not fmt_id:
                raise PluginError("Atresplayer: no se encontro el identificador de la serie.")

            title = (fmt.get("title") or page.get("title") or "Serie").strip()
            poster = ""
            img = page.get("image") or {}
            if img.get("pathHorizontal"):
                poster = f"{img['pathHorizontal']}1280x720.jpg"

            seasons = page.get("seasons") or []
            episodes: list[EpisodeInfo] = []
            for idx, season in enumerate(seasons, start=1):
                sid = parse_qs(urlparse(season["link"]["href"]).query).get("seasonId", [""])[0]
                if not sid:
                    continue
                spage = await self._get(
                    client,
                    f"{API}/client/v1/page/format/{fmt_id}?seasonId={sid}",
                    f"temporada {idx}",
                )
                current = spage.get("currentSeason") or {}
                m2 = re.search(r"Temporada\s+(\d+)", season.get("title") or "", re.I)
                snum = int(
                    season.get("seasonNumber")
                    or current.get("seasonNumber")
                    or (int(m2.group(1)) if m2 else 0)
                    or idx
                )
                rows = spage.get("rows") or []
                ep_row = next((r for r in rows if r.get("type") == "EPISODE"), None)
                if not ep_row:
                    continue
                row = await self._get(client, ep_row["href"], f"capitulos T{snum}")
                for idx, item in enumerate(row.get("itemRows") or [], start=1):
                    link = (item.get("link") or {}).get("url") or ""
                    if not link:
                        continue
                    m = EP_RE.search(item.get("title") or "")
                    num = int(m.group(1)) if m else idx
                    episodes.append(
                        EpisodeInfo(
                            season=snum,
                            number=num,
                            title=(item.get("title") or f"T{snum}E{num}").strip(),
                            url=urljoin(WEB, link),
                            external_id=item.get("contentId") or "",
                            air_date="",
                            description=(item.get("description") or "")[:400],
                        )
                    )

            if not episodes:
                raise PluginError("Atresplayer: la ficha no devolvio capitulos.")

            episodes.sort(key=lambda e: (e.season, e.number))
            return SeriesInfo(
                external_id=str(fmt_id),
                title=title,
                url=url,
                poster=poster,
                year="",
                description=(page.get("shortDescription") or "")[:800],
                episodes=episodes,
            )

    async def resolve(self, series: dict, episode: dict) -> str:
        cookies = self._cookies()
        if not cookies:
            raise PluginError(
                "Atresplayer necesita cookies. Exporta las cookies del navegador a /data/cookies/atresplayer.txt "
                "y pon 'atresplayer.txt' en Ajustes > Atresplayer."
            )
        eid = episode.get("external_id") or ""
        if not eid:
            raise PluginError("Atresplayer: el capítulo no tiene external_id; vuelve a escanear la serie.")
        headers = {
            "User-Agent": UA,
            "Cookie": cookies,
            "Accept": "application/json",
            "Origin": WEB,
            "Referer": f"{WEB}/",
        }
        ultimo = ""
        async with httpx.AsyncClient(timeout=30, headers=headers, follow_redirects=True) as client:
            for intento in range(3):
                try:
                    r = await client.get(f"{API}/player/v1/episode/{eid}")
                except httpx.HTTPError as exc:
                    ultimo = str(exc)
                    await asyncio.sleep(1.2 * (intento + 1))
                    continue
                if r.status_code == 403:
                    raise PluginError(
                        "Atresplayer: sesión caducada o cuenta sin acceso (renueva la cookie)."
                    )
                if r.status_code != 200:
                    raise PluginError(f"Atresplayer: player HTTP {r.status_code}")
                data = r.json()
                for source in data.get("sources") or []:
                    if source.get("type") == "application/vnd.apple.mpegurl" and source.get("src"):
                        return source["src"]
                raise PluginError("Atresplayer: el player no devolvió un manifiesto HLS.")
        raise PluginError(f"Atresplayer: sin conexión al player ({ultimo or 'error de red'}).")
