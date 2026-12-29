"""Etiquetas de calidad (resolución, fuente y códec) para filtrar y auto-encolar.

Los usuarios piden filtrar por «4K, 1080, HDTV, 720…», mezclando resolución y
fuente. Aquí se normaliza todo a un conjunto de etiquetas canónicas:

- Resolución: 4K, 1080p, 720p, 480p, SD
- Fuente/formato: WEBRip, WEB-DL, HDTV, BluRay, BDRip, BDremux, HDRip, DVDRip,
  TVRip, MicroHD, Micro4K, Reescalado IA
- Códec: x264, x265

Un filtro con varias etiquetas de la misma dimensión es un OR (4K o 1080p); si
se combinan dimensiones, es un AND (1080p y WEBRip).
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any, Iterable

RESOLUTIONS = ("4K", "1080p", "720p", "480p", "SD")
SOURCES = (
    "WEBRip",
    "WEB-DL",
    "HDTV",
    "BluRay",
    "BDRip",
    "BDremux",
    "HDRip",
    "DVDRip",
    "TVRip",
    "MicroHD",
    "Micro4K",
    "Reescalado IA",
)
CODECS = ("x264", "x265")

FILTER_GROUPS = (
    ("res", "Resolución", RESOLUTIONS),
    ("fuente", "Fuente", SOURCES),
    ("codec", "Códec", CODECS),
)

DIMENSION_OF: dict[str, str] = {}
for _dim, _label, _opts in FILTER_GROUPS:
    for _tag in _opts:
        DIMENSION_OF[_tag] = _dim

ALL_TAGS = tuple(DIMENSION_OF)
DIMENSION_ORDER = ("res", "fuente", "codec")
DIMENSION_NAMES = {dim: label for dim, label, _ in FILTER_GROUPS}
DIMENSION_OPTIONS = {dim: opts for dim, _, opts in FILTER_GROUPS}


def _norm(text: str | None) -> str:
    """Minúsculas, sin acentos y con separadores convertidos en espacios."""
    s = unicodedata.normalize("NFKD", str(text or ""))
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = s.lower()
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def canonical_tag(token: str | None) -> str | None:
    """Lleva un token suelto («1080», «webdl», «hdtv-1080p»…) a una etiqueta."""
    n = _norm(token)
    if not n:
        return None
    aliases = {
        "4k": "4K", "2160": "4K", "2160p": "4K", "uhd": "4K", "micro4k": "Micro4K",
        "1080": "1080p", "1080p": "1080p", "fhd": "1080p", "fullhd": "1080p", "full hd": "1080p",
        "720": "720p", "720p": "720p", "hd": "720p",
        "480": "480p", "480p": "480p", "576": "480p", "576p": "480p", "sd": "SD",
        "webrip": "WEBRip", "web rip": "WEBRip",
        "webdl": "WEB-DL", "web dl": "WEB-DL", "web": "WEB-DL",
        "hdtv": "HDTV", "hdtvrip": "HDTV",
        "bluray": "BluRay", "blu ray": "BluRay",
        "bdrip": "BDRip", "bd rip": "BDRip",
        "bdremux": "BDremux", "bd remux": "BDremux", "remux": "BDremux",
        "hdrip": "HDRip", "hd rip": "HDRip",
        "dvdrip": "DVDRip", "dvd rip": "DVDRip",
        "tvrip": "TVRip", "tv rip": "TVRip",
        "microhd": "MicroHD", "micro4k": "Micro4K",
        "reescalado ia": "Reescalado IA", "reescalado": "Reescalado IA",
        "x264": "x264", "h264": "x264", "h 264": "x264", "avc": "x264",
        "x265": "x265", "h265": "x265", "h 265": "x265", "hevc": "x265",
    }
    return aliases.get(n)


def parse_quality_string(value: Iterable[str] | str | None) -> dict[str, set[str]]:
    """Convierte «4K,1080p,HDTV» o una lista en {dimensión: {etiquetas}}."""
    if value is None:
        return {}
    if isinstance(value, str):
        parts = re.split(r"[,;\s]+", value)
    else:
        parts = []
        for item in value:
            parts.extend(re.split(r"[,;\s]+", str(item or "")))
    selected: dict[str, set[str]] = {}
    for part in parts:
        tag = canonical_tag(part)
        if tag:
            selected.setdefault(DIMENSION_OF[tag], set()).add(tag)
    return selected


def normalize_quality_string(value: Iterable[str] | str | None) -> str:
    """Devuelve una lista canónica ordenada y sin duplicados («4K,1080p»)."""
    selected = parse_quality_string(value)
    out: list[str] = []
    for dim in DIMENSION_ORDER:
        for tag in DIMENSION_OPTIONS[dim]:
            if tag in selected.get(dim, set()):
                out.append(tag)
    return ",".join(out)


def _res_tags(text: str) -> set[str]:
    tags: set[str] = set()
    if re.search(r"\b(?:2160p?|4k|uhd|micro4k)\b", text):
        tags.add("4K")
    elif re.search(r"\b(?:1080p?|m1080p|fullhd|full hd|fhd)\b", text):
        tags.add("1080p")
    elif re.search(r"\b(?:720p?|m720p)\b", text):
        tags.add("720p")
    elif re.search(r"\b(?:480p?|576p?|m480p)\b", text):
        tags.add("480p")
    return tags


def _source_tags(text: str) -> set[str]:
    tags: set[str] = set()
    if re.search(r"\bweb\s?rip\b", text):
        tags.add("WEBRip")
    if re.search(r"\bweb\s?dl\b", text):
        tags.add("WEB-DL")
    if re.search(r"\bhdtv(?:rip)?\b", text):
        tags.add("HDTV")
    if re.search(r"\bblu\s?ray\b", text):
        tags.add("BluRay")
    if re.search(r"\bbd\s?remux\b|\bremux\b", text):
        tags.add("BDremux")
    elif re.search(r"\bbd\s?rip\b", text):
        tags.add("BDRip")
    if re.search(r"\bhd\s?rip\b", text):
        tags.add("HDRip")
    if re.search(r"\bdvd\s?rip\b", text):
        tags.add("DVDRip")
    if re.search(r"\btv\s?rip\b", text):
        tags.add("TVRip")
    if re.search(r"\bmicrohd\b", text):
        tags.add("MicroHD")
    if re.search(r"\bmicro4k\b", text):
        tags.add("Micro4K")
    if re.search(r"\breescalado(?:\s+ia)?\b", text):
        tags.add("Reescalado IA")
    return tags


def _codec_tags(text: str) -> set[str]:
    tags: set[str] = set()
    if re.search(r"\b(?:x264|h\s?264|avc)\b", text):
        tags.add("x264")
    if re.search(r"\b(?:x265|h\s?265|hevc)\b", text):
        tags.add("x265")
    return tags


def tags_for(
    *,
    source: str = "",
    release_name: str = "",
    quality: str | None = None,
    meta: dict[str, Any] | None = None,
    item_title: str = "",
) -> set[str]:
    """Extrae las etiquetas canónicas de un release.

    Manda lo específico del release (nombre, `quality`, meta de la API). El
    título de la ficha solo se usa como respaldo para resolución/fuente y para
    el códec (las tarjetas de WolfTorrent llevan «[x265]» en el título).
    """
    meta = meta or {}
    main_text = _norm(" ".join([
        release_name or "",
        quality or "",
        str(meta.get("release_info") or ""),
        str(meta.get("quality_raw") or ""),
        str(meta.get("format") or ""),
        str(meta.get("codec_video") or ""),
        str(meta.get("codec_audio") or ""),
        str(meta.get("category") or ""),
    ]))
    title_text = _norm(item_title or "")

    tags = _res_tags(main_text)
    if not (tags & {"4K", "1080p", "720p", "480p"}):
        tags |= _res_tags(title_text)
    src = _source_tags(main_text)
    if not src:
        src = _source_tags(title_text)
    tags |= src
    tags |= _codec_tags(main_text) | _codec_tags(title_text)

    # Sin resolución explícita: los ripeos SD típicos se marcan como SD.
    if not (tags & {"4K", "1080p", "720p", "480p"}):
        if tags & {"DVDRip", "TVRip", "HDRip", "HDTV"}:
            tags.add("SD")
        elif re.search(r"\b(?:sdtv|dvdscr|camrip|ts)\b", main_text):
            tags.add("SD")

    # MicroHD suele ser 720p; Micro4K ya está como 4K.
    if "Micro4K" in tags:
        tags.add("4K")
    if "MicroHD" in tags and not (tags & {"4K", "1080p", "720p", "480p"}):
        tags.add("720p")
    return tags


def matches(tags: Iterable[str], selected: dict[str, set[str]] | None) -> bool:
    """¿El release cumple el filtro? OR dentro de una dimensión, AND entre ellas."""
    if not selected:
        return True
    tset = set(tags or ())
    for dim, wanted in selected.items():
        if wanted and not (tset & set(wanted)):
            return False
    return True


def selected_count(selected: dict[str, set[str]] | None) -> int:
    return sum(len(v) for v in (selected or {}).values())


def filter_tags_from_request(query: Any) -> dict[str, set[str]]:
    """Lee `res`, `fuente` y `codec` de los query params (multi-valor)."""
    out: dict[str, set[str]] = {}
    for dim, _label, options in FILTER_GROUPS:
        try:
            raw = query.getlist(dim)
        except AttributeError:
            raw = query.get(dim) or []
            if isinstance(raw, str):
                raw = [raw]
        vals = {v for v in raw if v in options}
        if vals:
            out[dim] = vals
    return out
