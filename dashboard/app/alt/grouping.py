"""Grupos de versión/calidad: la unidad que se puede seguir por separado.

Ejemplos:
- WolfTorrent: «HDTV-1080p», «HDTV-720p», «4K», «BluRay-1080p»…
- HispaShare: «Reescalado IA 1080p · MKV · x265-AAC · Locarro»,
  «WEBRip 1080p · MKV · x264-AC3 · Mony2007»…

La clave es estable entre capítulos de la misma serie: no usa el índice de la
API (que cambia si se añade una versión) sino los atributos del release.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any

from .models import clean_title, title_key

_EXT_RE = re.compile(r"\.(mkv|avi|mp4|m4v|mov|ts|m2ts|wmv|flv|webm|rar|zip|srt|ass|sub)$", re.I)
_BY_RE = re.compile(r"\bby[._ -]([A-Za-z0-9][A-Za-z0-9._-]*)", re.I)
_CODEC_X265 = re.compile(r"\b(?:x265|h[._ ]?265|hevc)\b", re.I)
_CODEC_X264 = re.compile(r"\b(?:x264|h[._ ]?264|avc)\b", re.I)


def uploader_from_filename(name: str | None) -> str:
    """Saca el uploader/ripper de nombres tipo «…x264-AC3.by.Mony2007.mkv»."""
    if not name:
        return ""
    m = _BY_RE.search(str(name))
    if not m:
        return ""
    g = m.group(1).strip("._- ")
    # El regex puede capturar la extensión si va pegada: «Legan.mkv».
    g = _EXT_RE.sub("", g).strip("._- ")
    # Corta si el nombre sigue con otro bloque entre paréntesis.
    g = g.split("(")[0].strip("._- ")
    return g


def group_for(
    *,
    source: str,
    release_name: str = "",
    quality: str | None = None,
    meta: dict[str, Any] | None = None,
    item_title: str = "",
) -> tuple[str, str]:
    """Devuelve (group_key, group_label) para un release."""
    meta = meta or {}
    if source == "wolftorrent":
        raw = clean_title(meta.get("quality_raw") or quality or "")
        if not raw:
            raw = "Versión"
        # El códec solo aparece a veces (tarjetas «[x265]»). Va en la clave para
        # no mezclar, p. ej., «HDTV-1080p» y «HDTV-1080p [x265]»; sin códec la
        # clave queda igual que antes («w:hdtv 1080p»).
        text = f"{item_title} {release_name}"
        codec = ""
        if _CODEC_X265.search(text):
            codec = "x265"
        elif _CODEC_X264.search(text):
            codec = "x264"
        key = "w:" + (title_key(raw) or "?")
        if codec:
            key += "|" + codec
        label = raw + (f" · {codec}" if codec else "")
        return key, label

    # HispaShare: release_info + formato + códecs + uploader.
    info = clean_title(meta.get("release_info") or "")
    fmt = clean_title(meta.get("format") or "")
    if not fmt:
        m = _EXT_RE.search(release_name or "")
        fmt = m.group(1) if m else ""
    cv = clean_title(meta.get("codec_video") or "")
    ca = clean_title(meta.get("codec_audio") or "")
    up = uploader_from_filename(release_name)
    sig_parts = [title_key(info), title_key(fmt), title_key(cv), title_key(ca), title_key(up)]
    signature = "|".join(sig_parts)
    if not any(sig_parts):
        # Último recurso: el índice de versión de la API (poco estable, pero
        # mejor que mezclar versiones distintas).
        version = meta.get("version_index")
        signature = f"v{version if version is not None else '?'}"
    key = "h:" + hashlib.sha1(signature.encode("utf-8")).hexdigest()[:12]
    codec = "-".join(p for p in (cv, ca) if p)
    parts = [
        info,
        fmt.upper() if fmt else "",
        codec,
        up,
    ]
    label = " · ".join(p for p in parts if p)
    if not label:
        label = clean_title(release_name)[:60] or "Versión"
    return key, label
