"""Fuente WolfTorrent (wolftorrent.com): novedades, búsqueda y fichas.

La web es pública para listados, búsqueda y fichas. Los botones «Descargar»
están protegidos por Cloudflare Turnstile y no se pueden automatizar desde
aquí: este módulo guarda la URL de la ficha de cada release y deja `links`
vacío. El cliente HTTP es `httpx`; el parseo usa BeautifulSoup.
"""

from __future__ import annotations

import re
from typing import Any, Iterable
from urllib.parse import quote, urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

from .models import (
    Item,
    Release,
    clean_title,
    parse_episode,
    parse_quality,
    parse_season,
    parse_size,
    title_key,
    to_iso_utc,
)

BASE_URL = "https://wolftorrent.com"
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36"
)
DEFAULT_TIMEOUT = 25.0
DEFAULT_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "es-ES,es;q=0.9,en;q=0.6",
}

_CATEGORY_KIND = {
    "pelicula": "movie",
    "peliculas": "movie",
    "serie": "series",
    "series": "series",
    "documental": "documentary",
    "documentales": "documentary",
    "animacion": "animation",
    "animaciones": "animation",
    "telenovela": "telenovela",
    "telenovelas": "telenovela",
    "episodio": "other",
}


class WolftorrentError(Exception):
    """Error de red o de respuesta de WolfTorrent."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


# ---------------------------------------------------------------------------
# Utilidades de URLs / títulos
# ---------------------------------------------------------------------------

def _base(base_url: str | None) -> str:
    return (base_url or BASE_URL).rstrip("/")


def _abs(href: str | None, base_url: str) -> str:
    if not href:
        return ""
    return urljoin(_base(base_url) + "/", href)


def _path_parts(url: str) -> list[str]:
    path = urlparse(url).path
    return [p for p in path.split("/") if p]


def _category_from_url(url: str) -> str:
    parts = _path_parts(url)
    return parts[0].lower() if parts else ""


def _kind_from_url(url: str) -> str:
    return _CATEGORY_KIND.get(_category_from_url(url), "other")


def _is_episode_url(url: str) -> bool:
    parts = [p.lower() for p in _path_parts(url)]
    return len(parts) >= 2 and parts[1] == "episodio"


def _code_from_url(url: str) -> str:
    parts = _path_parts(url)
    if not parts:
        return ""
    if len(parts) >= 3 and parts[1].lower() == "episodio":
        return parts[2]
    return parts[-1]


def _clean_quality_raw(text: str | None) -> str:
    """Quita el tamaño y deja la etiqueta de calidad («HDTV-1080p», «4K»…)."""
    if not text:
        return ""
    t = clean_title(text)
    t = re.sub(r"\bTamaño del contenido:\s*", "", t, flags=re.I)
    t = re.sub(r"[\d.,]+\s*(?:TB|GB|MB|KB|B)\b", "", t, flags=re.I).strip()
    return re.sub(r"\s+", " ", t).strip(" ·-–—")


def _clean_episode_label(text: str | None) -> str:
    if not text:
        return ""
    t = clean_title(text)
    t = re.sub(r"^(?:Episodio|Cap[ií]tulo)\s+", "", t, flags=re.I)
    return t.strip()


_SEASON_SUFFIX = re.compile(
    r"\s*[-–—]\s*(?:(?:\d{1,2}\s*[ªºa]?\s*)?temporada(?:\s*(?:\d{1,2}|[úu]nica))?|t\s*\d{1,2})\s*$",
    re.I,
)
_BRACKET_SUFFIX = re.compile(r"\s*\[[^\]]+\]\s*$")


def derive_base_title(title: str | None, kind: str = "series") -> tuple[str, int | None]:
    """Devuelve (título base, temporada) a partir del título de una tarjeta.

    - «Verdades ocultas - 2ª Temporada [1080p]» → («Verdades ocultas», 2)
    - «Dexter: Resurrección - 2ª Temporada [4k]» → («Dexter: Resurrección», 2)
    - «Tierra desacostumbrada-  1ª Temporada [480p]» → («Tierra desacostumbrada», 1)
    - «Fatherland» → («Fatherland», None)
    """
    t = clean_title(title)
    if not t:
        return "", None
    season = parse_season(t)
    if kind == "movie":
        return _BRACKET_SUFFIX.sub("", t).strip(), None
    base = t
    # Quita corchetes finales de calidad («[1080p]», «[4k]», «[x265]»…).
    while True:
        new = _BRACKET_SUFFIX.sub("", base).strip()
        if new == base:
            break
        base = new
    base = _SEASON_SUFFIX.sub("", base).strip(" -–—")
    # Si no había sufijo de temporada, puede que la temporada venga dentro de
    # outro patrón («Temporada 2» al final sin guion).
    if not base:
        base = t
    return clean_title(base), season


def _episode_label(season: int | None, episode: int | None, raw: str = "") -> str:
    if season is not None and episode is not None:
        return f"{season}x{episode:02d}"
    return _clean_episode_label(raw)


# ---------------------------------------------------------------------------
# Parseo de tarjetas (listados y búsqueda)
# ---------------------------------------------------------------------------

def _card_releases(card, *, base_title: str, kind: str, card_title: str,
                   card_added: str | None, base_url: str) -> list[Release]:
    out: list[Release] = []
    seen: set[str] = set()
    for li in card.select("li.wolf-card-file"):
        btn = li.select_one("button.protected-download[data-content-code]")
        fmt_a = li.select_one("a.wolf-card-format")
        href = fmt_a.get("href") if fmt_a else None
        code = (btn.get("data-content-code") if btn else "") or _code_from_url(_abs(href, base_url))
        if not code or code in seen:
            continue
        seen.add(code)
        strong = fmt_a.select_one("strong") if fmt_a else None
        strong_text = clean_title(strong.get_text(" ", strip=True) if strong else "")
        qspan = None
        if fmt_a:
            spans = fmt_a.find_all("span")
            qspan = spans[0] if spans else None
        quality_raw = clean_title(qspan.get_text(" ", strip=True) if qspan else "")
        episode_text = strong_text if kind != "movie" else ""
        if kind != "movie" and not episode_text:
            episode_text = clean_title(btn.get("aria-label") if btn else "")
        season, episode = parse_episode(episode_text)
        episode_text = _clean_episode_label(episode_text)
        if kind == "movie":
            quality_raw = quality_raw or strong_text
            rel_name = f"{card_title} [{quality_raw or '—'}]"
            rel_kind = "movie"
        elif episode is not None:
            ep = _episode_label(season, episode, episode_text)
            rel_name = f"{base_title} - {ep} [{quality_raw or '—'}]"
            rel_kind = "episode"
        else:
            rel_name = f"{card_title} [{quality_raw or '—'}]"
            rel_kind = "season_pack" if kind in ("series", "documentary", "animation", "telenovela") else "other"
        size_el = li.select_one(".wolf-card-size")
        size_text = clean_title(size_el.get_text(" ", strip=True) if size_el else "")
        url = _abs(href, base_url) or ""
        tabla = (btn.get("data-tabla") if btn else "") or ""
        quality = parse_quality(f"{quality_raw} {strong_text} {card_title}")
        out.append(
            Release(
                source="wolftorrent",
                release_key=code,
                title=card_title,
                release_name=rel_name,
                kind=rel_kind,
                season=season if rel_kind == "episode" else None,
                episode=episode if rel_kind == "episode" else None,
                quality=quality,
                size_bytes=parse_size(size_text),
                added_at=card_added,
                url=url,
                links=[],
                meta={
                    "tabla": tabla,
                    "category": kind,
                    "wolf_code": code,
                    "page_url": url,
                    "quality_raw": quality_raw,
                    "episode_label": episode_text,
                    "size_text": size_text,
                    "needs_turnstile": True,
                },
            )
        )
    return out


def _merge_items(items: Iterable[Item]) -> list[Item]:
    """Fusiona tarjetas repetidas (misma ficha) sin perder sus releases.

    WolfTorrent parte una serie en varios lotes de episodios dentro de
    `/ultimos` (misma URL de ficha, lotes disjuntos). Fusionamos por
    `(source, external_id)` conservando todos los releases.
    """
    merged: dict[tuple[str, str, str], Item] = {}
    order: list[tuple[str, str, str]] = []
    for it in items:
        key = (it.source, it.external_id, it.url)
        prev = merged.get(key)
        if prev is None:
            merged[key] = it
            order.append(key)
            continue
        have = {r.release_key for r in prev.releases}
        for r in it.releases:
            if r.release_key not in have:
                prev.releases.append(r)
                have.add(r.release_key)
        if it.added_at and (not prev.added_at or it.added_at > prev.added_at):
            prev.added_at = it.added_at
        prev.poster = prev.poster or it.poster
        prev.synopsis = prev.synopsis or it.synopsis
        prev.year = prev.year or it.year
        if not prev.genres and it.genres:
            prev.genres = it.genres
    out = [merged[k] for k in order]
    for it in out:
        it.dedupe_releases()
    return out


def parse_cards(html: str, base_url: str = BASE_URL, *, merge_duplicates: bool = True) -> list[Item]:
    """Parsea las tarjetas `.wolf-card` de `/ultimos` o de `/buscar/...`.

    Con ``merge_duplicates=True`` (por defecto) las tarjetas repetidas de una
    misma ficha se fusionan conservando todos los releases.
    """
    soup = BeautifulSoup(html or "", "html.parser")
    items: list[Item] = []
    for card in soup.select("article.wolf-card"):
        main = card.select_one("a.wolf-card-main") or card.select_one("a.wolf-card-poster")
        if not main:
            continue
        url = _abs(main.get("href"), base_url)
        if not url:
            continue
        kind = _kind_from_url(url)
        title = clean_title(main.get_text(" ", strip=True))
        if not title:
            h3 = card.select_one("h3")
            title = clean_title(h3.get_text(" ", strip=True) if h3 else "")
        if not title:
            continue
        base_title, season = derive_base_title(title, kind)
        if not base_title:
            base_title = title
        meta_el = card.select_one("p.wolf-card-meta")
        year: int | None = None
        genres: list[str] = []
        if meta_el:
            for span in meta_el.find_all("span"):
                text = clean_title(span.get_text(" ", strip=True))
                if not text:
                    continue
                if year is None and re.fullmatch(r"(?:19|20)\d{2}", text):
                    year = int(text)
                else:
                    genres.append(text)
        poster_img = card.select_one("a.wolf-card-poster img")
        poster = ""
        if poster_img:
            poster = poster_img.get("src") or poster_img.get("data-original") or ""
            if poster.startswith("//"):
                poster = "https:" + poster
        synopsis_el = card.select_one("p.wolf-card-summary")
        synopsis = clean_title(synopsis_el.get_text(" ", strip=True) if synopsis_el else "")
        time_el = card.select_one("time[datetime]")
        added = to_iso_utc(time_el.get("datetime")) if time_el else None
        releases = _card_releases(
            card, base_title=base_title, kind=kind, card_title=title,
            card_added=added, base_url=base_url,
        )
        # El código de la ficha (la URL principal) identifica el ítem. Las
        # versiones de una película van como releases dentro de la misma ficha.
        ext = _code_from_url(url)
        item = Item(
            source="wolftorrent",
            external_id=ext,
            kind=kind,
            title=title,
            base_title=base_title,
            url=url,
            year=year,
            poster=poster or None,
            synopsis=synopsis or None,
            genres=genres,
            added_at=added,
            releases=releases,
            raw={"card_url": url, "card_title": title, "season": season, "category": kind},
        )
        item.dedupe_releases()
        if releases:
            dates = [r.added_at for r in releases if r.added_at]
            if dates:
                item.added_at = max(dates)
        items.append(item)
    return _merge_items(items) if merge_duplicates else items


# ---------------------------------------------------------------------------
# Parseo de ficha de serie y del ZIP diario
# ---------------------------------------------------------------------------

def _release_from_episode_row(row, *, base_title: str, base_url: str, kind: str) -> Release | None:
    a = row.select_one('a[href*="/episodio/"]') or row.select_one("a[href]")
    href = a.get("href") if a else None
    if not href:
        return None
    url = _abs(href, base_url)
    btn = row.select_one("button.protected-download[data-content-code]")
    code = (btn.get("data-content-code") if btn else "") or _code_from_url(url)
    if not code:
        return None
    link_text = clean_title(a.get_text(" ", strip=True) if a else "")
    season, episode = parse_episode(link_text)
    if episode is None:
        aria = clean_title(btn.get("aria-label") if btn else "")
        season, episode = parse_episode(aria)
    fmt = row.select_one(".wolf-episode-format")
    size_el = row.select_one(".wolf-episode-size")
    size_text = clean_title(size_el.get_text(" ", strip=True) if size_el else "")
    if size_el and size_el.get("aria-label"):
        size_text = clean_title(size_el.get("aria-label"))
    fmt_text = clean_title(fmt.get_text(" ", strip=True) if fmt else "")
    if size_text and fmt_text:
        fmt_text = fmt_text.replace(size_text, "").strip()
    quality_raw = _clean_quality_raw(fmt_text)
    time_el = row.select_one("time[datetime]")
    added = to_iso_utc(time_el.get("datetime")) if time_el else None
    ep = _episode_label(season, episode, link_text)
    rel_name = f"{base_title} - {ep} [{quality_raw or '—'}]"
    url_path = urlparse(url).path
    tabla = (btn.get("data-tabla") if btn else "") or ""
    if not tabla:
        cat = _category_from_url(url)
        tabla = {"serie": "series", "documental": "documentales", "animacion": "animaciones",
                 "telenovela": "telenovelas"}.get(cat, cat)
    return Release(
        source="wolftorrent",
        release_key=code,
        title=base_title,
        release_name=rel_name,
        kind="episode" if episode is not None else "season_pack",
        season=season if episode is not None else None,
        episode=episode if episode is not None else None,
        quality=parse_quality(f"{quality_raw} {base_title}"),
        size_bytes=parse_size(size_text),
        added_at=added,
        url=url,
        links=[],
        meta={
            "tabla": tabla,
            "category": kind,
            "wolf_code": code,
            "page_url": url,
            "quality_raw": quality_raw,
            "episode_label": _clean_episode_label(link_text),
            "size_text": size_text,
            "needs_turnstile": True,
            "path": url_path,
        },
    )


def parse_series_page(html: str, url: str, base_url: str = BASE_URL) -> Item:
    """Parsea una ficha `/serie/<code>`, `/documental/<code>`, etc."""
    url = _abs(url, base_url)
    base_url = _base(base_url)
    soup = BeautifulSoup(html or "", "html.parser")
    kind = _kind_from_url(url)
    if kind == "movie":
        kind = "series"
    h1 = soup.select_one("h1")
    title = clean_title(h1.get_text(" ", strip=True) if h1 else "")
    if not title:
        t = soup.title.get_text(" ", strip=True) if soup.title else ""
        title = clean_title(re.sub(r"\s*\|\s*WolfTorrent.*$", "", t))
        title = re.sub(r"^Descargar\s+", "", title, flags=re.I)
    base_title, season = derive_base_title(title, kind)
    if not base_title:
        base_title = title
    poster_img = soup.select_one("img.wolf-detail-art") or soup.select_one("img.wolf-detail-poster")
    poster = ""
    if poster_img:
        poster = poster_img.get("src") or poster_img.get("data-original") or ""
        if poster.startswith("//"):
            poster = "https:" + poster
    syn_el = soup.select_one(".wolf-synopsis")
    synopsis = clean_title(syn_el.get_text(" ", strip=True) if syn_el else "")
    text = clean_title(soup.get_text(" ", strip=True))
    year_m = re.search(r"\bAño\s+((?:19|20)\d{2})\b", text)
    year = int(year_m.group(1)) if year_m else None
    genres: list[str] = []
    gen_m = re.search(r"\bG[ée]nero\s+([^·|]{2,80}?)(?:\s+(?:Direcci[oó]n|Reparto|Pa[ií]s|Duraci[oó]n|Valoraci[oó]n)\b|$)", text)
    if gen_m:
        genres = [clean_title(g) for g in gen_m.group(1).split("·") if clean_title(g)]

    releases: list[Release] = []
    seen: set[str] = set()
    for row in soup.select(".wolf-episode"):
        rel = _release_from_episode_row(row, base_title=base_title, base_url=base_url, kind=kind)
        if rel and rel.release_key not in seen:
            seen.add(rel.release_key)
            rel.title = title
            releases.append(rel)
    releases.sort(key=lambda r: (r.season or 0, r.episode or 0), reverse=True)
    added = max((r.added_at for r in releases if r.added_at), default=None)
    item = Item(
        source="wolftorrent",
        external_id=_code_from_url(url),
        kind=kind,
        title=title,
        base_title=base_title,
        url=url,
        year=year,
        poster=poster or None,
        synopsis=synopsis or None,
        genres=genres,
        added_at=added,
        releases=releases,
        raw={"url": url, "season": season, "category": kind, "episodes": len(releases)},
    )
    return item


def parse_daily_page(html: str, base_url: str = BASE_URL) -> dict[str, Any]:
    """Datos de `/torrents-del-dia` (sin descargar el ZIP)."""
    soup = BeautifulSoup(html or "", "html.parser")
    text = clean_title(soup.get_text(" ", strip=True))
    date_m = re.search(r"Torrents publicados el\s+(\d{2})/(\d{2})/(\d{4})", text)
    date_iso = f"{date_m.group(3)}-{date_m.group(2)}-{date_m.group(1)}" if date_m else None
    count_m = re.search(r"Archivos\s+\.torrent\s+(\d[\d.]*)", text)
    count = int(count_m.group(1).replace(".", "")) if count_m else None
    size_m = re.search(r"Tama[ñn]o del ZIP\s+([\d.,]+\s*(?:TB|GB|MB|KB))", text)
    gen_m = re.search(r"Generado el\s+(\d{2}/\d{2}/\d{4}\s+\d{2}:\d{2})", text)
    zip_a = soup.select_one('a[href*="/descarga/dia/"]')
    zip_url = _abs(zip_a.get("href"), base_url) if zip_a else None
    return {
        "date": date_iso,
        "date_label": f"{date_m.group(1)}/{date_m.group(2)}/{date_m.group(3)}" if date_m else None,
        "count": count,
        "zip_size": clean_title(size_m.group(1)) if size_m else None,
        "zip_url": zip_url,
        "generated_at": gen_m.group(1) if gen_m else None,
    }


# ---------------------------------------------------------------------------
# Cliente HTTP
# ---------------------------------------------------------------------------

class WolftorrentClient:
    """Cliente asíncrono de WolfTorrent."""

    def __init__(
        self,
        base_url: str = BASE_URL,
        timeout: float = DEFAULT_TIMEOUT,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.base_url = _base(base_url)
        self.timeout = timeout
        self._transport = transport
        self._client: httpx.AsyncClient | None = None

    def _ensure_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                base_url=self.base_url,
                headers=DEFAULT_HEADERS,
                timeout=self.timeout,
                follow_redirects=True,
                transport=self._transport,
            )
        return self._client

    async def close(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()

    async def aclose(self) -> None:
        await self.close()

    async def __aenter__(self) -> "WolftorrentClient":
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self.close()

    async def _get(self, path_or_url: str, *, headers: dict[str, str] | None = None,
                   allow_404: bool = False) -> str:
        url = path_or_url
        if not re.match(r"^https?://", url):
            url = "/" + url.lstrip("/")
        try:
            resp = await self._ensure_client().get(url, headers=headers)
        except httpx.HTTPError as exc:
            raise WolftorrentError(f"No se pudo conectar con WolfTorrent: {exc}") from exc
        if resp.status_code == 404 and allow_404:
            return ""
        if resp.status_code >= 400:
            raise WolftorrentError(
                f"WolfTorrent respondió HTTP {resp.status_code}", status=resp.status_code
            )
        return resp.text

    async def _post_json(self, path: str, payload: dict[str, Any], *, referer: str | None = None) -> dict[str, Any]:
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "X-Requested-With": "XMLHttpRequest",
            "Origin": self.base_url,
        }
        if referer:
            headers["Referer"] = referer
        try:
            resp = await self._ensure_client().post(path, json=payload, headers=headers)
        except httpx.HTTPError as exc:
            raise WolftorrentError(f"No se pudo conectar con WolfTorrent: {exc}") from exc
        if resp.status_code == 429:
            raise WolftorrentError("WolfTorrent ha limitado las peticiones; prueba más tarde.", status=429)
        if resp.status_code >= 400:
            raise WolftorrentError(
                f"WolfTorrent respondió HTTP {resp.status_code}", status=resp.status_code
            )
        try:
            data = resp.json()
        except ValueError as exc:
            raise WolftorrentError("Respuesta no JSON de WolfTorrent") from exc
        if not isinstance(data, dict):
            raise WolftorrentError("Respuesta inesperada de WolfTorrent")
        return data

    async def fetch_new(self) -> list[Item]:
        html = await self._get("/ultimos")
        return parse_cards(html, self.base_url, merge_duplicates=True)

    async def search(self, query: str = "", pages: int = 1) -> list[Item]:
        q = clean_title(query)
        if len(q) < 2:
            return []
        pages = max(1, int(pages or 1))
        from urllib.parse import quote as _quote

        path = "/buscar/" + _quote(q, safe="")
        try:
            html = await self._get(path, allow_404=True)
        except WolftorrentError as exc:
            if exc.status == 404:
                return []
            raise
        if not html:
            return []
        soup = BeautifulSoup(html, "html.parser")
        items = parse_cards(html, self.base_url)
        if pages <= 1:
            return _merge_items(items)
        catalog = soup.select_one("[data-wolf-catalog]")
        catalog_url = (catalog.get("data-catalog-url") if catalog else None) or path
        checkpoint = (catalog.get("data-catalog-checkpoint") if catalog else None) or ("0" * 64)
        cursor: str | None = None
        first = True
        for _ in range(pages - 1):
            payload = {"url": catalog_url, "checkpoint": checkpoint} if first else {"cursor": cursor}
            try:
                data = await self._post_json("/api/catalogo", payload, referer=f"{self.base_url}{path}")
            except WolftorrentError:
                break
            first = False
            chunk_html = data.get("html")
            if data.get("reset"):
                items = []
            if isinstance(chunk_html, str) and chunk_html.strip():
                items.extend(parse_cards(chunk_html, self.base_url))
            items = _merge_items(items)
            cursor = data.get("cursor") if isinstance(data.get("cursor"), str) else None
            if not data.get("has_more") or not cursor:
                break
        return _merge_items(items)

    async def fetch_series(self, url_or_code: str) -> Item | None:
        """Ficha completa de una serie (todos los episodios) a partir de URL o código."""
        raw = (url_or_code or "").strip()
        if not raw:
            return None
        candidates: list[str]
        if raw.startswith("http://") or raw.startswith("https://") or raw.startswith("/"):
            candidates = [raw]
        else:
            # Código suelto: no sabemos la categoría; probamos las series.
            candidates = [f"/serie/{raw}", f"/documental/{raw}", f"/animacion/{raw}", f"/telenovela/{raw}"]
        for path in candidates:
            try:
                html = await self._get(path, allow_404=True)
            except WolftorrentError:
                continue
            if not html:
                continue
            effective = _abs(path, self.base_url)
            # Si es la ficha de un episodio, seguimos «Ver temporada» para
            # devolver la temporada completa.
            if _is_episode_url(effective):
                soup = BeautifulSoup(html, "html.parser")
                parent = None
                for a in soup.select("a.wolf-season-link[href], a[href]"):
                    href = a.get("href") or ""
                    if "/reportar/" in href:
                        continue
                    if "/episodio/" not in href and _path_parts(_abs(href, self.base_url)) and                             _path_parts(_abs(href, self.base_url))[0] in ("serie", "documental", "animacion", "telenovela"):
                        parent = _abs(href, self.base_url)
                        break
                if parent:
                    try:
                        phtml = await self._get(parent, allow_404=True)
                    except WolftorrentError:
                        phtml = ""
                    if phtml:
                        return parse_series_page(phtml, parent, self.base_url)
            item = parse_series_page(html, effective, self.base_url)
            if item.releases or len(candidates) == 1 or item.url:
                return item
        return None

    async def fetch_daily(self) -> dict[str, Any]:
        html = await self._get("/torrents-del-dia")
        return parse_daily_page(html, self.base_url)
