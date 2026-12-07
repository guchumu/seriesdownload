"""Plugin DASH con DRM (Netflix, Prime Video, Disney+, etc.).

No adivina el manifiesto: la URL que pegues en "Añadir" debe ser el .mpd
(cópialo de la pestaña Red del navegador mientras reproduces el capítulo).
El título de la serie se toma del fragmento de la URL:

    https://.../manifest.mpd#Nombre de la serie T1E1

La URL de licencias y las cabeceras se configuran en Ajustes → Plataformas.
"""

from __future__ import annotations

import hashlib
import re
from urllib.parse import urlsplit, urlunsplit, unquote

from .base import BasePlugin, EpisodeInfo, PluginError, SeriesInfo

MANIFEST_HINTS = (".mpd", ".ism/manifest", "manifest(", "manifest.mpd", ".m3u8")
MEDIA_HINTS = (".mp4", ".m4s", ".m4v", ".cmfv", ".webm", ".ts")
SUBS_HINTS = (".vtt", ".ttml", ".srt", ".dfxp", ".xml")
URL_RE = re.compile(r"https?://[^\s'\"<>]+", re.I)
FICHAS = ("netflix.com", "primevideo.com", "amazon.", "disneyplus.com", "max.com",
          "hbomax.com", "filmin.es", "movistar", "appletv")
CDN = ("pv-cdn.net", "akamaized.net", "aiv-cdn.net", "nflxvideo.net", "cloudfront.net",
       "amazonaws.com", "media-amazon.com")
EPISODIO = re.compile(r"(?:T|S)(\d{1,2})\s*[Ex](\d{1,3})|(\d{1,2})x(\d{1,3})", re.I)


class DashDrmPlugin(BasePlugin):
    key = "dashdrm"
    name = "DASH con DRM (Netflix/Prime)"
    kind = "download"
    can_browse = False

    # -- utilidades --------------------------------------------------------
    @staticmethod
    def _split(url: str) -> tuple[str, str]:
        """Separa (url_sin_fragmento, titulo_del_fragmento)."""
        parts = urlsplit(url.strip())
        title = unquote(parts.fragment).strip()
        clean = urlunsplit((parts.scheme, parts.netloc, parts.path, parts.query, ""))
        return clean, title

    @staticmethod
    def _external_id(url: str) -> str:
        """ID estable: ignora la query (las URLs de sesión caducan)."""
        parts = urlsplit(url)
        base = urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
        return "drm:" + hashlib.sha1(base.encode()).hexdigest()[:16]

    @staticmethod
    def _title(url: str, fallback: str) -> str:
        _clean, frag = DashDrmPlugin._split(url)
        if frag:
            return frag[:120]
        parts = urlsplit(url)
        host = (parts.netloc or "drm").split(":")[0].replace("www.", "")
        name = unquote(parts.path.rsplit("/", 1)[-1]) or "capitulo"
        return f"{host} · {name}"[:120]

    # -- API del plugin ----------------------------------------------------
    @staticmethod
    def _urls(blob: str) -> tuple[str, list[str], list[str]]:
        """Separa (manifiesto, pistas, subtitulos) de un pegado o cURL."""
        manifest = ""
        medias: list[str] = []
        subs: list[str] = []
        for match in URL_RE.finditer(blob):
            url = match.group(0).rstrip("\\,;")
            low = url.lower()
            if not manifest and any(h in low for h in MANIFEST_HINTS):
                manifest = url
                continue
            path = low.split("?", 1)[0]
            # Prime sirve el DASH sin extensión: .../dm/3$<token>
            if "/dm/" in path or ("vod-dash" in low and "no-ext" not in low):
                if url not in medias:
                    manifest = manifest or url
                continue
            if any(path.endswith(ext) for ext in SUBS_HINTS) and url not in subs:
                subs.append(url)
                continue
            if any(path.endswith(ext) for ext in MEDIA_HINTS) and url not in medias:
                medias.append(url)
        return manifest, medias, subs

    @classmethod
    def _extraer_mpd(cls, blob: str) -> str:
        return cls._urls(blob)[0]

    async def browse(self, url: str) -> SeriesInfo:
        lineas = [ln.strip() for ln in url.splitlines() if ln.strip()]
        if len(lineas) > 1:
            return self._browse_lista(lineas)
        clean, _frag = self._split(url)
        manifest, medias, sub_urls = self._urls(url)
        if not manifest and medias:
            # Pistas sueltas (MP4/fMP4 cifrados): se guardan juntas con ";".
            # El titulo va tras el ultimo '#', fuera de las URLs.
            resto = url.rsplit("#", 1)[1] if "#" in url else ""
            titulo = resto.strip() or _frag or self._title(medias[0], "Capitulo")
            joined = ";".join(medias)
            if sub_urls:
                joined += "\n" + ";".join(sub_urls)
            ep = EpisodeInfo(season=1, number=1, title=titulo, url=joined,
                             external_id=self._external_id(medias[0]))
            return SeriesInfo(external_id=self._external_id(medias[0]), title=titulo,
                              url=joined, description="Pista(s) directa(s) con DRM.",
                              episodes=[ep])
        clean = manifest or clean
        if not clean.lower().startswith(("http://", "https://")):
            raise PluginError(
                "Pega la URL del manifiesto .mpd. En el navegador: F12 > Red, "
                "reproduce el capítulo y filtra por 'mpd'."
            )
        low = clean.lower()
        es_cdn = any(c in low for c in CDN)

        # Disney+: catálogo desde el JSON de explore capturado por el navegador.
        if not es_cdn and "disneyplus.com" in low:
            from .. import browser_capture, disney

            try:
                cuerpos = browser_capture._json_de_captura(url, self.cfg.get("cookie") or "")
            except browser_capture.CaptureError as exc:
                raise PluginError(str(exc)) from exc
            titulo, poster, caps = "", "", []
            for cuerpo in cuerpos:
                t, po, lista = disney.catalogo_desde_json(cuerpo)
                if lista:
                    titulo, poster, caps = t or titulo, po or poster, lista
                    break
            if not caps:
                raise PluginError(
                    "No se han reconocido capítulos en la ficha de Disney+. "
                    "Revisa el informe 'captura' en /debug.")
            episodios = [
                EpisodeInfo(season=c.season, number=c.number, title=c.title,
                            url="disney://" + c.playback_id, external_id=c.item_id)
                for c in caps
            ]
            ident = "disney:" + hashlib.sha1(url.encode()).hexdigest()[:16]
            return SeriesInfo(external_id=ident, title=titulo or "Disney+",
                              url=url, poster=poster,
                              description=f"Catálogo Disney+ ({len(episodios)} capítulos).",
                              episodes=episodios)

        # Disney+ / Max: el catalogo se captura con el navegador.
        if not es_cdn and any(h in low for h in ("disneyplus.com", "max.com", "hbomax.com")):
            from .. import browser_capture

            try:
                titulo, caps, poster = browser_capture.catalog(url)
            except browser_capture.CaptureError as exc:
                raise PluginError(str(exc)) from exc
            if not caps:
                raise PluginError(
                    "No se han reconocido capítulos en esa ficha. "
                    "Abre la serie en el panel de debug y revisa el informe 'captura'."
                )
            episodios = [
                EpisodeInfo(season=c["season"], number=c["number"],
                            title=c["title"], url="capture://" + url,
                            external_id=str(c["id"]))
                for c in caps
            ]
            ident = "cap:" + hashlib.sha1((titulo or url).encode()).hexdigest()[:16]
            return SeriesInfo(external_id=ident, title=titulo or "Serie", url=url,
                              poster=poster,
                              description=f"Catálogo capturado ({len(episodios)} capítulos).",
                              episodes=episodios)

        # Ficha de Prime: se lista el catalogo desde la pagina publica.
        if not es_cdn and "primevideo.com" in low:
            from .. import prime as prime_mod

            try:
                cat = prime_mod.catalog_from_page(url)
            except prime_mod.PrimeError as exc:
                raise PluginError(str(exc)) from exc
            if not cat.episodes:
                raise PluginError("La ficha de Prime no ha devuelto capitulos.")
            episodios = [
                EpisodeInfo(season=c.season, number=c.number, title=c.title,
                            url="", external_id=c.entity_id)
                for c in cat.episodes
            ]
            ident = "prime:" + (cat.page_id or hashlib.sha1(cat.title.encode()).hexdigest()[:16])
            return SeriesInfo(
                external_id=ident, title=cat.title, url=url, poster=cat.poster,
                description=f"Catálogo Prime ({len(episodios)} capítulos). "
                            "Cada capítulo necesita su captura de reproducción.",
                episodes=episodios,
            )

        if any(f in low for f in FICHAS) and not es_cdn and not any(
                h in low for h in MANIFEST_HINTS):
            raise PluginError(
                "Esa es la ficha del capítulo, no el manifiesto. Abre DevTools (F12) > "
                "Red, reproduce el capítulo y copia la petición que acaba en .mpd "
                "(suele ser de *.nflxvideo.net). Puedes pegar la línea cURL entera."
            )
        if not any(h in low for h in MANIFEST_HINTS) and not es_cdn:
            raise PluginError(
                "No reconozco esa URL. Pega el manifiesto .mpd o las pistas "
                ".mp4 (vídeo y audio) separadas por un espacio, y '#Titulo' al final."
            )
        title = self._title(url, "Capitulo DRM")
        ep = EpisodeInfo(season=1, number=1, title=title, url=clean, external_id=self._external_id(clean))
        return SeriesInfo(
            external_id=self._external_id(clean),
            title=title,
            url=clean,
            description="Manifiesto DASH protegido con Widevine. Licencia en Ajustes.",
            episodes=[ep],
        )

    @staticmethod
    def _episodio(texto: str, indice: int) -> tuple[int, int, str]:
        """Saca (temporada, capitulo, titulo) de 'Serie T1E2' o 'Serie 1x02'."""
        m = EPISODIO.search(texto)
        if not m:
            return 1, indice, texto.strip() or f"Capitulo {indice}"
        if m.group(1):
            season, number = int(m.group(1)), int(m.group(2))
        else:
            season, number = int(m.group(3)), int(m.group(4))
        titulo = EPISODIO.sub("", texto).strip(" -·|") or f"Capitulo {number}"
        return season, number, titulo

    def _browse_lista(self, lineas: list[str]) -> SeriesInfo:
        """Carga una temporada pegando una linea por capitulo.

        Formato por linea: <url .mpd> o <url video> <url audio>, y opcional
        '#Serie T1E1' al final para numerar.
        """
        episodios: list[EpisodeInfo] = []
        titulo_serie = ""
        primera = ""

        for indice, linea in enumerate(lineas, start=1):
            manifest, medias, sub_linea = self._urls(linea)

            # Cada linea puede ser una ficha de Prime (temporada distinta).
            if not manifest and not medias and "primevideo" in linea.lower():
                from .. import prime as prime_mod

                try:
                    cat = prime_mod.catalog_from_page(linea)
                except prime_mod.PrimeError as exc:
                    raise PluginError(str(exc)) from exc
                if not titulo_serie:
                    titulo_serie = cat.title
                if cat.poster and not primera:
                    primera = f"prime-poster::{cat.poster}"
                for cap in cat.episodes:
                    episodios.append(EpisodeInfo(
                        season=cap.season, number=cap.number, title=cap.title,
                        url="", external_id=cap.entity_id))
                continue

            if not manifest and not medias:
                continue
            fragmento = linea.rsplit("#", 1)[1].strip() if "#" in linea else ""
            season, number, titulo = self._episodio(fragmento, indice)
            if not titulo_serie and fragmento:
                titulo_serie = titulo
            url = manifest or ";".join(medias)
            if sub_linea and not manifest:
                url += "\n" + ";".join(sub_linea)
            primera = primera or url
            episodios.append(EpisodeInfo(season=season, number=number, title=titulo,
                                         url=url, external_id=""))

        if not episodios:
            raise PluginError(
                "No he encontrado ni manifiestos ni pistas. Pega una linea por "
                "capitulo: <url .mpd o url .mp4 de video + audio> #Serie T1E1"
            )

        poster = ""
        if primera.startswith("prime-poster::"):
            poster, primera = primera.split("::", 1)[1], ""
        titulo_serie = titulo_serie or self._title(primera, "Serie")
        # Quitar duplicados (misma temporada y capitulo pegados dos veces).
        unicos: dict[tuple[int, int], EpisodeInfo] = {}
        for ep in episodios:
            unicos.setdefault((ep.season, ep.number), ep)
        episodios = list(unicos.values())
        for ep in episodios:
            if ep.title.strip().lower() == titulo_serie.strip().lower():
                ep.title = f"T{ep.season:02d}E{ep.number:02d}"
        episodios.sort(key=lambda e: (e.season, e.number))
        ident = "drm:lista:" + hashlib.sha1(titulo_serie.encode()).hexdigest()[:16]
        return SeriesInfo(
            external_id=ident,
            title=titulo_serie,
            url=primera,
            poster=poster,
            description=f"Lista pegada a mano ({len(episodios)} capitulo(s)).",
            episodes=episodios,
        )

    async def refresh(self, series: dict) -> list[EpisodeInfo]:
        # El manifiesto caduca: se conserva el que ya estaba guardado.
        return [
            EpisodeInfo(
                season=1,
                number=1,
                title=series.get("title") or "Capitulo",
                url=series.get("url") or "",
                external_id=self._external_id(series.get("url") or ""),
            )
        ]

    async def resolve(self, series: dict, episode: dict) -> str:
        url = (episode.get("url") or "").strip()
        gti = (episode.get("external_id") or "").strip()
        if not url and gti.startswith("amzn1.dv.gti"):
            # Capítulo del catálogo: la reproducción se pide en el momento.
            return "prime://" + gti
        if not url:
            raise PluginError(
                "Este capitulo esta en el catalogo pero sin URL de reproduccion. "
                "Importa su HAR (Ajustes > Importar HAR) o pega sus pistas en la lista."
            )
        return url
