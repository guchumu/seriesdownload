"""Modelos y utilidades comunes para las fuentes del camino alternativo.

Las fuentes (wolftorrent.py, hispashare.py) devuelven `Item` con sus `Release`.
El servicio (`service.py`) los guarda en SQLite y los cruza con los seguimientos.
"""

from __future__ import annotations

import datetime as dt
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

SOURCES = ("hispashare", "wolftorrent", "local")
SOURCE_NAMES = {"hispashare": "HispaShare", "wolftorrent": "WolfTorrent", "local": "Importado"}

# Tipos normalizados. `series`, `documentary`, `animation` y `telenovela` pueden
# traer episodios; `movie` y `music` no.
KINDS = ("movie", "series", "documentary", "animation", "telenovela", "music", "other")
KIND_NAMES = {
    "movie": "Película",
    "series": "Serie",
    "documentary": "Documental",
    "animation": "Animación",
    "telenovela": "Telenovela",
    "music": "Música",
    "other": "Otro",
}


@dataclass
class Link:
    """Enlace descargable de un release (ed2k, magnet o .torrent)."""

    type: str                       # ed2k | magnet | torrent
    url: str
    filename: str | None = None
    size: int | None = None
    title: str | None = None


@dataclass
class Release:
    """Un fichero o versión concreta que se puede bajar."""

    source: str
    release_key: str                # estable y único dentro de la fuente
    title: str                      # título de la ficha (para mostrar)
    release_name: str               # nombre del fichero / capítulo / versión
    kind: str = "other"             # episode | movie | season_pack | other
    season: int | None = None
    episode: int | None = None
    quality: str | None = None      # 4K | 1080p | 720p | 480p | ...
    size_bytes: int | None = None
    added_at: str | None = None     # ISO 8601 UTC
    url: str | None = None          # ficha en la web de origen
    links: list[Link] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)

    def best_link(self, *types: str) -> Link | None:
        for t in types or ("magnet", "torrent", "ed2k"):
            for link in self.links:
                if link.type == t and link.url:
                    return link
        return None

    @property
    def is_episode(self) -> bool:
        return self.kind == "episode" or self.episode is not None


@dataclass
class Item:
    """Ficha de una película o serie (con sus releases)."""

    source: str
    external_id: str
    kind: str
    title: str
    base_title: str
    url: str
    original_title: str | None = None
    year: int | None = None
    poster: str | None = None
    synopsis: str | None = None
    genres: list[str] = field(default_factory=list)
    added_at: str | None = None
    releases: list[Release] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)

    def dedupe_releases(self) -> None:
        """Deja un release por release_key (el primero gana)."""
        seen: set[str] = set()
        out: list[Release] = []
        for r in self.releases:
            if not r.release_key or r.release_key in seen:
                continue
            seen.add(r.release_key)
            out.append(r)
        self.releases = out

    def sort_releases(self) -> None:
        def key(r: Release):
            return (
                r.season if r.season is not None else 0,
                r.episode if r.episode is not None else 0,
                r.added_at or "",
                r.release_name,
            )

        self.releases.sort(key=key, reverse=True)


# ---------------------------------------------------------------------------
# Utilidades de texto, fechas y tamaños
# ---------------------------------------------------------------------------

def title_key(text: str | None) -> str:
    """Clave de comparación: minúsculas, sin acentos ni puntuación."""
    if not text:
        return ""
    s = unicodedata.normalize("NFKD", text)
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = s.lower()
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def loose_key(text: str | None) -> str:
    """Como title_key pero quita años sueltos al final: «serie 2026» → «serie»."""
    return re.sub(r"\s+(19|20)\d{2}$", "", title_key(text)).strip()


def clean_title(text: str | None) -> str:
    """Limpia espacios y entidades básicas sin tocar el título."""
    if not text:
        return ""
    s = text.replace("\xa0", " ").replace("&amp;", "&").replace("&quot;", '"')
    s = s.replace("&#39;", "'").replace("&apos;", "'")
    return re.sub(r"\s+", " ", s).strip()


_SEASON_RE = re.compile(
    r"(?:^|[\s\-–—:(])(?:(\d{1,2})\s*[ªºa]\s*temporada|temporada\s*(\d{1,2})|t\s*(\d{1,2}))\b",
    re.I,
)


def parse_season(text: str | None) -> int | None:
    if not text:
        return None
    m = _SEASON_RE.search(text)
    if not m:
        return None
    for g in m.groups():
        if g:
            try:
                return int(g)
            except ValueError:
                return None
    return None


_EP_RE = re.compile(
    r"(?:^|[^0-9])(?:(\d{1,2})\s*[x×]\s*(\d{1,3})|[sS](\d{1,2})\s*[eE](\d{1,3})(?:\s*[eE](\d{1,3}))?)",
)


def parse_episode(text: str | None) -> tuple[int | None, int | None]:
    """Devuelve (temporada, episodio) a partir de «2x01», «S02E01»…"""
    if not text:
        return None, None
    m = _EP_RE.search(text)
    if not m:
        return None, None
    if m.group(1):
        return int(m.group(1)), int(m.group(2))
    return int(m.group(3)), int(m.group(4))


_QUALITY_PATTERNS = [
    (re.compile(r"\b(?:micro4k|4k|2160p|uhd)\b", re.I), "4K"),
    (re.compile(r"\b(?:1080p|fullhd|full hd)\b", re.I), "1080p"),
    (re.compile(r"\b720p\b", re.I), "720p"),
    (re.compile(r"\b(?:480p|576p|sd)\b", re.I), "480p"),
]


def parse_quality(text: str | None) -> str | None:
    if not text:
        return None
    for rx, label in _QUALITY_PATTERNS:
        if rx.search(text):
            return label
    # Otras etiquetas propias: devolvemos el primer token de calidad conocido.
    m = re.search(
        r"\b(?:HDRip|DVDRip|BDRip|BDremux|BluRay|WEB-?DL|WEBRip|HDTV|REMUX|MicroHD|Micro4K|Reescalado\s+IA)\b",
        text,
        re.I,
    )
    return clean_title(m.group(0)) if m else None


def human_size(n: int | None) -> str:
    if not n or n <= 0:
        return ""
    size = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            if unit == "B":
                return f"{int(size)} B"
            return f"{size:.2f} {unit}".replace(".", ",")
        size /= 1024
    return ""


_SIZE_RE = re.compile(r"([\d.,]+)\s*(TB|GB|MB|KB|B)\b", re.I)
_SIZE_MULT = {"B": 1, "KB": 1024, "MB": 1024**2, "GB": 1024**3, "TB": 1024**4}


def parse_size(text: str | None) -> int | None:
    """«1,24 GB» → bytes. Acepta coma o punto decimal y separadores de miles."""
    if not text:
        return None
    m = _SIZE_RE.search(text)
    if not m:
        return None
    num = m.group(1).replace(" ", "")
    # «1.234,5» o «1,234.5»: el último separador manda.
    if "," in num and "." in num:
        if num.rfind(",") > num.rfind("."):
            num = num.replace(".", "").replace(",", ".")
        else:
            num = num.replace(",", "")
    else:
        num = num.replace(",", ".")
    try:
        value = float(num)
    except ValueError:
        return None
    return int(value * _SIZE_MULT[m.group(2).upper()])


def to_iso_utc(value: str | dt.datetime | None) -> str | None:
    """Normaliza fechas de las fuentes a `YYYY-MM-DDTHH:MM:SSZ`."""
    if value is None:
        return None
    if isinstance(value, dt.datetime):
        d = value
    else:
        s = str(value).strip()
        if not s:
            return None
        # datetime.fromisoformat admite «Z» desde Python 3.11.
        try:
            d = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
                try:
                    d = dt.datetime.strptime(s, fmt)
                    break
                except ValueError:
                    d = None
            if d is None:
                return s
    if d.tzinfo is None:
        d = d.replace(tzinfo=dt.timezone.utc)
    return d.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(value: str | None) -> dt.datetime | None:
    if not value:
        return None
    try:
        d = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=dt.timezone.utc)
    return d


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def hash_ed2k(ed2k: str) -> str:
    """Saca el hash (32 hex) de un enlace ed2k; vacío si no lo tiene."""
    parts = ed2k.split("|")
    if len(parts) >= 5 and re.fullmatch(r"[0-9A-Fa-f]{32}", parts[4]):
        return parts[4].upper()
    return ""
