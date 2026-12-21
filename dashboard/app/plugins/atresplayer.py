from __future__ import annotations

import asyncio
import re
import unicodedata
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urljoin, urlparse

import httpx

from .. import cookies, db
from .base import BasePlugin, EpisodeInfo, PluginError, SeriesInfo

API = "https://api.atresplayer.com"
WEB = "https://www.atresplayer.com"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"

EP_RE = re.compile(r"(?:Cap[ií]tulo\s+|Programa\s+|\bP)(\d+)\b", re.I)
ROW_PAGE_SIZE = 50
ROW_MAX_PAGES = 40
# premium.atresplayer.com/foo → suele existir en www como /programas/foo-espana/
_SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$", re.I)


# Franjas de cine con las que Atresmedia titula las películas emitidas.
_CINE_RE = re.compile(
    r"^\s*(?:(?:multi)?cine\b[^:]*|el taquillazo|neox kidz|supernova)\s*:\s*", re.I
)


def clean_cine_title(title: str, image_title: str = "") -> str:
    """«CINE: WONDER» (+ imagen «Cine: Wonder») → «Wonder»; «CINE SUPERNOVA: EL FAVOR» → «El favor»."""
    def limpiar(t: str) -> str:
        t = _CINE_RE.sub("", (t or "").strip())
        return re.sub(r"\s*\((?:estreno|reestreno)\)\s*$", "", t, flags=re.I).strip()

    def clave(t: str) -> str:
        t = unicodedata.normalize("NFKD", t.casefold())
        return "".join(ch for ch in t if ch.isalnum())

    t = limpiar(title)
    alt = limpiar(image_title)
    # El título de la imagen trae mejor capitalización, pero a veces lleva añadidos («(sección)»).
    if alt and clave(alt) == clave(t):
        t = alt
    if t.isupper():
        t = t.capitalize()
    return t or (title or "").strip()


def cookie_header_from_text(text: str) -> str:
    return cookies.header(text, "atresplayer")


def cookie_header_from_netscape(path: Path) -> str:
    try:
        return cookie_header_from_text(path.read_text(encoding="utf-8", errors="ignore"))
    except OSError:
        return ""


def normalize_web_url(url: str) -> str:
    """Fuerza www.atresplayer.com (premium.* no resuelve en la API de fichas)."""
    raw = (url or "").strip()
    if not raw:
        return raw
    parsed = urlparse(raw)
    host = (parsed.netloc or "").lower()
    if "atresplayer.com" not in host:
        return raw
    path = parsed.path or "/"
    return urljoin(WEB, path)


def _path_candidates(path: str) -> list[str]:
    """Variantes de path cuando el slug corto (p.ej. /drag-race/) no existe en la API."""
    path = "/" + (path or "").strip("/")
    if not path.endswith("/"):
        path += "/"
    seen: list[str] = []
    out: list[str] = []

    def add(p: str) -> None:
        p = "/" + p.strip("/") + "/"
        if p not in seen:
            seen.append(p)
            out.append(p)

    add(path)
    parts = [p for p in path.strip("/").split("/") if p]
    if not parts:
        return out
    slug = parts[-1]
    # Si ya viene /programas/… o /series/…, probar también el slug suelto no aporta.
    if len(parts) == 1 and _SLUG_RE.match(slug):
        add(f"/programas/{slug}/")
        add(f"/series/{slug}/")
        if not slug.endswith("-espana"):
            add(f"/programas/{slug}-espana/")
            add(f"/series/{slug}-espana/")
        for canal in ("antena3", "lasexta", "neox", "nova", "mega", "atreseries"):
            add(f"/{canal}/programas/{slug}/")
            if not slug.endswith("-espana"):
                add(f"/{canal}/programas/{slug}-espana/")
    elif len(parts) >= 2 and parts[0] in ("programas", "series") and _SLUG_RE.match(slug):
        if not slug.endswith("-espana"):
            add(f"/{parts[0]}/{slug}-espana/")
    return out


_TEMPORADA_RE = re.compile(r"Temporada\s+(\d{1,2})\b", re.I)
_TEMPORADA_URL_RE = re.compile(r"/temporada-(\d{1,2})/?$", re.I)
_YEAR_RE = re.compile(r"\b(19[5-9]\d|20\d\d)\b")


def season_numbers(seasons: list[dict]) -> list[int]:
    """Número de cada temporada de la ficha, en el orden de la API (la más nueva primero).

    «Temporada N» manda. Si todas llevan año («La Voz 2026» … «La Voz 2019»), la más
    antigua es la 1 y la más nueva la N. Si no, /temporada-N/ de la URL o el orden inverso.
    """
    total = len(seasons)
    explicit: list[int | None] = []
    years: list[int | None] = []
    for season in seasons:
        title = season.get("title") or ""
        m = _TEMPORADA_RE.search(title)
        explicit.append(int(season.get("seasonNumber") or 0) or (int(m.group(1)) if m else None))
        y = _YEAR_RE.search(title)
        years.append(int(y.group(1)) if y else None)

    if total and all(explicit):
        return [int(n) for n in explicit]
    if total and all(years):
        # Empate de año: la que la API lista más abajo es la más vieja.
        cronologico = sorted(range(total), key=lambda i: (years[i], -i))
        out = [0] * total
        for rank, i in enumerate(cronologico, start=1):
            out[i] = rank
        return out

    out = []
    for idx, season in enumerate(seasons):
        m = _TEMPORADA_URL_RE.search((season.get("link") or {}).get("url") or "")
        out.append(explicit[idx] or (int(m.group(1)) if m else 0) or (total - idx))
    return out


_SLUG_NUM_RE = re.compile(r"(?:^|-)(?:cap[ií]tulo|programa|episodio|p)-?(\d+)(?=-|$)", re.I)
_OBJECT_ID_RE = re.compile(r"^[0-9a-f]{24}$", re.I)


def _item_number(item: dict) -> int | None:
    m = EP_RE.search(item.get("title") or "")
    if m:
        return int(m.group(1))
    slug = ((item.get("link") or {}).get("url") or "").rstrip("/").rsplit("/", 1)[-1]
    m = _SLUG_NUM_RE.search(slug.split("_", 1)[0])
    return int(m.group(1)) if m else None


def episode_numbers(items: list[dict]) -> list[int]:
    """Número de cada capítulo de una fila, en el orden de la fila.

    El de «Capítulo N» / «P N» del título o del slug manda. Los que no lo traen reciben
    números libres en orden de publicación (contentId es un ObjectId con fecha), nunca por
    su posición: la fila viene a veces de más nuevo a más viejo.
    """
    nums: list[int | None] = []
    used: set[int] = set()
    for item in items:
        n = _item_number(item)
        if n in used:
            n = None
        if n is not None:
            used.add(n)
        nums.append(n)

    ids = [str(it.get("contentId") or "") for it in items]
    if all(_OBJECT_ID_RE.match(i) for i in ids):
        cronologico = sorted(range(len(items)), key=lambda i: (int(ids[i], 16), i))
    else:
        conocidos = [n for n in nums if n is not None]
        nuevo_primero = len(conocidos) >= 2 and conocidos[0] > conocidos[-1]
        cronologico = list(range(len(items)))
        if nuevo_primero:
            cronologico.reverse()

    next_free = max(used, default=0) + 1
    for i in cronologico:
        if nums[i] is None:
            nums[i] = next_free
            next_free += 1
    return [int(n) for n in nums]


# Algunos capítulos traen el HLS principal con FairPlay (SAMPLE-AES): yt-dlp solo
# baja el audio. El «legacy» (H.264+AAC mezclado) y el HEVC suelen venir en claro.
_HLS_TYPES = ("application/vnd.apple.mpegurl", "application/hls+legacy", "application/hls+hevc")


def _source_has_drm(source: dict) -> bool:
    drm = source.get("drm")
    return bool(drm)


def pick_source(sources: list[dict]) -> str:
    """HLS en claro con vídeo: mpegurl si no lleva DRM; si no, legacy H.264+AAC y HEVC.

    El HLS principal de algunos capítulos (FoQ T2C1) es FairPlay: yt-dlp solo baja
    el audio (~65 MB). El legacy y el HEVC suelen venir sin cifrar.
    """
    hls = [s for s in sources if s.get("src") and s.get("type") in _HLS_TYPES]
    for kind in _HLS_TYPES:
        for source in hls:
            if source.get("type") == kind and not _source_has_drm(source):
                return source["src"]
    if hls:
        sistemas = sorted({k for s in hls for k in (s.get("drm") or {})})
        raise PluginError(
            "Atresplayer: este capítulo solo se ofrece cifrado con DRM "
            f"({', '.join(sistemas) or 'desconocido'}); no se puede bajar el vídeo.")
    raise PluginError("Atresplayer: el player no devolvió un manifiesto HLS.")


def _search_query_from_path(path: str) -> str:
    parts = [p for p in (path or "").strip("/").split("/") if p]
    if not parts:
        return ""
    slug = unquote(parts[-1])
    slug = re.sub(r"-espana$", "", slug, flags=re.I)
    return slug.replace("-", " ").strip()


class AtresplayerPlugin(BasePlugin):
    key = "atresplayer"
    name = "Atresplayer"
    kind = "download"
    full_listing = True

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

    async def _row_items(self, client: httpx.AsyncClient, href: str, what: str) -> list[dict]:
        """Todos los itemRows de una fila paginada (la API sirve 10 por pagina por defecto)."""
        items: list[dict] = []
        for page_n in range(ROW_MAX_PAGES):
            # copy_merge_params: params= de httpx sustituiria la query (entityType, seasonId...).
            url = httpx.URL(href).copy_merge_params({"size": ROW_PAGE_SIZE, "page": page_n})
            data = await self._get(client, str(url), what)
            batch = data.get("itemRows") or []
            items.extend(batch)
            if not batch or not (data.get("pageInfo") or {}).get("hasNext"):
                break
        return items

    async def _resolve_entry(self, client: httpx.AsyncClient, url: str) -> tuple[dict, str]:
        """Resuelve la ficha API a partir de una URL web (con fallbacks)."""
        clean = normalize_web_url(url)
        path = urlparse(clean).path or "/"
        last_err = ""

        for candidate in _path_candidates(path):
            try:
                entry = await self._get(
                    client,
                    f"{API}/client/v1/url?href={quote(candidate, safe='/')}",
                    "resolucion de URL",
                )
            except PluginError as exc:
                last_err = str(exc)
                if "HTTP 404" not in last_err and "HTTP 400" not in last_err:
                    raise
                continue
            if entry.get("href"):
                return entry, urljoin(WEB, candidate)

        # Buscador de formatos (drag-race → Drag Race España → /programas/drag-race-espana/).
        query = _search_query_from_path(path)
        if query:
            try:
                data = await self._get(
                    client,
                    f"{API}/client/v1/row/search?entityType=ATPFormat&text={quote(query)}",
                    "busqueda",
                )
            except PluginError as exc:
                last_err = str(exc)
                data = {}
            slug = path.strip("/").split("/")[-1].lower() if path.strip("/") else ""
            slug_base = re.sub(r"-espana$", "", slug)
            best = None
            for item in data.get("itemRows") or []:
                link = item.get("link") or {}
                if link.get("pageType") != "FORMAT" or not link.get("href"):
                    continue
                link_url = (link.get("url") or "").lower()
                title = (item.get("title") or "").lower()
                score = 0
                if slug and slug in link_url:
                    score += 5
                if slug_base and slug_base in link_url:
                    score += 4
                if query and query.lower() in title:
                    score += 2
                if score and (best is None or score > best[0]):
                    best = (score, item, link)
            if best:
                _score, item, link = best
                web = urljoin(WEB, link.get("url") or path)
                return {"href": link["href"], "pageType": "FORMAT"}, web

        raise PluginError(
            last_err or "Atresplayer: resolucion de URL devolvio HTTP 404. "
            "Usa la URL de www.atresplayer.com (p.ej. /programas/…), no premium."
        )

    async def refresh(self, series: dict) -> list[EpisodeInfo]:
        # Una grabación no gana capítulos y su URL caduca a los 7 días.
        if str(series.get("external_id") or "").startswith("recording:"):
            return []
        return await super().refresh(series)

    async def browse(self, url: str) -> SeriesInfo:
        headers = {"User-Agent": UA, "Accept": "application/json"}
        cookies = self._cookies()

        async with httpx.AsyncClient(timeout=30, headers=headers, follow_redirects=True) as client:
            entry, canonical = await self._resolve_entry(client, url)
            page = await self._get(client, entry["href"], "ficha")
            if page.get("pageType") == "RECORDING":
                return self._recording_info(page, canonical or normalize_web_url(url))
            if page.get("pageType") not in ("FORMAT", "SEASON", "EPISODE"):
                raise PluginError("Atresplayer: pega la URL de una serie, temporada, capitulo o grabación.")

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
            for season, snum in zip(seasons, season_numbers(seasons)):
                sid = parse_qs(urlparse(season["link"]["href"]).query).get("seasonId", [""])[0]
                if not sid:
                    continue
                spage = await self._get(
                    client,
                    f"{API}/client/v1/page/format/{fmt_id}?seasonId={sid}",
                    f"temporada {snum}",
                )
                rows = spage.get("rows") or []
                ep_row = next((r for r in rows if r.get("type") == "EPISODE"), None)
                if not ep_row:
                    continue
                items = [
                    it for it in await self._row_items(client, ep_row["href"], f"capitulos T{snum}")
                    if (it.get("link") or {}).get("url")
                ]
                for item, num in zip(items, episode_numbers(items)):
                    link = item["link"]["url"]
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
                url=canonical or normalize_web_url(url),
                poster=poster,
                year="",
                description=(page.get("shortDescription") or "")[:800],
                episodes=episodes,
            )

    @staticmethod
    def _recording_info(page: dict, canonical: str) -> SeriesInfo:
        """Grabación U7D (películas «CINE: …»): una ficha con un único vídeo."""
        rid = page.get("id") or ""
        if not rid:
            raise PluginError("Atresplayer: la grabación no trae identificador.")
        img = page.get("image") or {}
        title = clean_cine_title(page.get("title") or img.get("title") or "Película",
                                 img.get("title") or "")
        poster = ""
        if img.get("pathHorizontal"):
            poster = f"{img['pathHorizontal']}1280x720.jpg"
        return SeriesInfo(
            external_id=f"recording:{rid}",
            title=title,
            url=canonical,
            poster=poster,
            year="",
            description=(page.get("description") or "")[:800],
            episodes=[EpisodeInfo(season=1, number=1, title=title, url=canonical,
                                  external_id=rid)],
        )

    async def resolve(self, series: dict, episode: dict) -> str:
        eid = episode.get("external_id") or ""
        if not eid:
            raise PluginError("Atresplayer: el capítulo no tiene external_id; vuelve a escanear la serie.")
        grabacion = (str(series.get("external_id") or "").startswith("recording:")
                     or "/grabaciones/" in (episode.get("url") or ""))
        cookies = self._cookies()
        if not cookies and not grabacion:
            raise PluginError(
                "Atresplayer necesita cookies. Exporta las cookies del navegador a /data/cookies/atresplayer.txt "
                "y pon 'atresplayer.txt' en Ajustes > Atresplayer."
            )
        headers = {
            "User-Agent": UA,
            "Accept": "application/json",
            "Origin": WEB,
            "Referer": f"{WEB}/",
        }
        if cookies:
            headers["Cookie"] = cookies
        endpoint = "recording" if grabacion else "episode"
        ultimo = ""
        async with httpx.AsyncClient(timeout=30, headers=headers, follow_redirects=True) as client:
            for intento in range(3):
                try:
                    r = await client.get(f"{API}/player/v1/{endpoint}/{eid}")
                except httpx.HTTPError as exc:
                    ultimo = str(exc)
                    await asyncio.sleep(1.2 * (intento + 1))
                    continue
                if r.status_code == 403:
                    raise PluginError(
                        "Atresplayer: sesión caducada o cuenta sin acceso (renueva la cookie)."
                    )
                if r.status_code == 404 and grabacion:
                    raise PluginError(
                        "Atresplayer: la grabación ya no está disponible (U7D caduca a los 7 días)."
                    )
                if r.status_code != 200:
                    raise PluginError(f"Atresplayer: player HTTP {r.status_code}")
                return pick_source(r.json().get("sources") or [])
        raise PluginError(f"Atresplayer: sin conexión al player ({ultimo or 'error de red'}).")
