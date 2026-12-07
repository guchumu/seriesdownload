"""Descargador DASH mínimo para contenido CENC.

ffmpeg no sirve aquí: al remuxear el manifiesto descarta las cajas de cifrado
(senc/tenc) y el resultado no se puede descifrar. Este módulo baja el init y los
segmentos tal cual y los concatena en un MP4 fragmentado que sí conserva el
cifrado, listo para mp4decrypt o para ffmpeg con -decryption_key.

Soporta SegmentTemplate con $Number$/$Time$ (incluido SegmentTimeline),
SegmentList y BaseURL encadenados, que es lo que usan Netflix, Prime, Disney+...
"""

from __future__ import annotations

import base64
import math
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable
from urllib.parse import urljoin

import httpx


class DashError(Exception):
    """Error esperable del descargador DASH."""


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _children(node, name: str):
    return [c for c in node if _local(c.tag) == name]


def _child(node, name: str):
    for c in node:
        if _local(c.tag) == name:
            return c
    return None


def _attr(node, name: str, default=None):
    if node is None:
        return default
    return node.get(name, default)


@dataclass
class Track:
    kind: str                     # video | audio | text
    bandwidth: int = 0
    height: int = 0
    lang: str = ""
    codecs: str = ""
    rep_id: str = ""
    segments: list[tuple[str, float]] = field(default_factory=list)  # (url, duracion)
    init_url: str = ""

    @property
    def mp4(self) -> bool:
        """True si la pista viene en MP4 (compatible con el remux final)."""
        url = self.segments[0][0] if self.segments else self.init_url
        path = url.split("?", 1)[0].lower()
        if path.endswith((".webm", ".weba", ".ts", ".aac", ".vtt")):
            return False
        codec = self.codecs.lower()
        return not codec.startswith(("vp8", "vp9", "av01", "opus", "vorbis"))


@dataclass
class Manifest:
    tracks: list[Track]
    duration: float
    protected: bool


# --------------------------------------------------------------------------
# Plantillas
# --------------------------------------------------------------------------
_FMT = re.compile(r"\$(RepresentationID|Number|Time|Bandwidth)(%0(\d+)d)?\$")


def _expand(template: str, *, rep_id: str, number: int, time: int, bandwidth: int) -> str:
    def sub(m: re.Match) -> str:
        name, _, width = m.group(1), m.group(2), m.group(3)
        if name == "RepresentationID":
            return rep_id
        if name == "Bandwidth":
            return str(bandwidth)
        value = number if name == "Number" else time
        if width:
            return f"{value:0{int(width)}d}"
        return str(value)

    return _FMT.sub(sub, template)


def _duration_seconds(raw: str | None) -> float:
    """Convierte una duracion ISO-8601 (PT1H2M3.5S) a segundos."""
    if not raw:
        return 0.0
    m = re.match(r"P(?:(?P<d>\d+)D)?T?(?:(?P<h>\d+)H)?(?:(?P<m>\d+)M)?(?:(?P<s>\d+(?:\.\d+)?)S)?", raw)
    if not m:
        return 0.0
    return (int(m.group("d") or 0) * 86400 + int(m.group("h") or 0) * 3600
            + int(m.group("m") or 0) * 60 + float(m.group("s") or 0))


# --------------------------------------------------------------------------
# Parseo del MPD
# --------------------------------------------------------------------------
def parse_manifest(text: str, base_url: str) -> Manifest:
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise DashError(f"El MPD no es XML valido: {exc}") from exc

    protected = any(_local(e.tag) == "ContentProtection" for e in root.iter())
    total = _duration_seconds(root.get("mediaPresentationDuration"))

    tracks: list[Track] = []
    for period in _children(root, "Period"):
        period_base = period.get("baseURL") or ""
        for aset in _children(period, "AdaptationSet"):
            kind = aset.get("contentType") or aset.get("mimeType") or ""
            if kind.startswith("video"):
                kind = "video"
            elif kind.startswith("audio"):
                kind = "audio"
            elif kind.startswith("text") or kind.startswith("application"):
                kind = "text"
            else:
                kind = ""
            if not kind:
                continue

            aset_base = (period_base + (aset.get("baseURL") or "")) if False else ""
            # BaseURL puede estar en el AdaptationSet como elemento hijo
            aset_base_el = _child(aset, "BaseURL")
            aset_base = (period_base or "") + (aset_base_el.text.strip() if aset_base_el is not None and aset_base_el.text else "")

            for rep in _children(aset, "Representation"):
                rep_base_el = _child(rep, "BaseURL")
                rep_base = aset_base + (rep_base_el.text.strip() if rep_base_el is not None and rep_base_el.text else "")

                track = Track(
                    kind=kind,
                    bandwidth=int(rep.get("bandwidth") or aset.get("bandwidth") or 0),
                    height=int(rep.get("height") or aset.get("height") or 0),
                    lang=rep.get("lang") or aset.get("lang") or "",
                    codecs=rep.get("codecs") or aset.get("codecs") or "",
                    rep_id=rep.get("id") or "",
                )

                # SegmentTemplate: Representation > AdaptationSet > Period
                tmpl = _child(rep, "SegmentTemplate") or _child(aset, "SegmentTemplate") or _child(period, "SegmentTemplate")
                lst = _child(rep, "SegmentList") or _child(aset, "SegmentList")

                if tmpl is not None:
                    _fill_template(track, tmpl, rep, period, rep_base, base_url, total)
                elif lst is not None:
                    _fill_list(track, lst, base_url, rep_base)
                else:
                    base_el = _child(rep, "SegmentBase") or _child(aset, "SegmentBase")
                    if base_el is not None:
                        # Un solo fichero: se baja entero (sin init aparte)
                        url = urljoin(base_url, rep_base)
                        track.init_url = ""
                        track.segments = [(url, total)]
                    else:
                        url = urljoin(base_url, rep_base)
                        if url != base_url:
                            track.init_url = ""
                            track.segments = [(url, total)]

                if track.segments:
                    tracks.append(track)
        break  # solo el primer Period

    if not tracks:
        raise DashError("El MPD no contiene pistas descargables (SegmentTemplate/List).")
    return Manifest(tracks=tracks, duration=total, protected=protected)


def _fill_template(track: Track, tmpl, rep, period, rep_base: str, base_url: str,
                   total: float) -> None:
    timescale = int(tmpl.get("timescale") or 1)
    pto = int(tmpl.get("presentationTimeOffset") or 0)
    start = int(tmpl.get("startNumber") or 1)
    media = tmpl.get("media") or ""
    init = tmpl.get("initialization") or ""
    seg_dur = int(tmpl.get("duration") or 0)

    common = dict(rep_id=track.rep_id, number=start, time=pto, bandwidth=track.bandwidth)

    if init:
        track.init_url = urljoin(base_url, rep_base + _expand(init, **common))

    timeline = _child(tmpl, "SegmentTimeline")
    segs: list[tuple[str, float]] = []
    if timeline is not None:
        t = pto
        number = start
        for s in _children(timeline, "S"):
            if s.get("t") is not None:
                t = int(s.get("t"))
            d = int(s.get("d") or 0)
            r = int(s.get("r") or 0)
            count = r + 1 if r >= 0 else 1
            if r < 0 and seg_dur:
                remaining = total - (t - pto) / timescale
                count = max(1, int(math.ceil(remaining / (d / timescale))))
            for _ in range(count):
                url = urljoin(base_url, rep_base + _expand(
                    media, rep_id=track.rep_id, number=number, time=t,
                    bandwidth=track.bandwidth))
                segs.append((url, d / timescale if timescale else 0.0))
                t += d
                number += 1
        track.segments = segs
        return

    if seg_dur and total:
        seconds = seg_dur / timescale
        count = max(1, int(math.ceil(total / seconds)))
        for i in range(count):
            number = start + i
            url = urljoin(base_url, rep_base + _expand(
                media, rep_id=track.rep_id, number=number,
                time=pto + i * seg_dur, bandwidth=track.bandwidth))
            segs.append((url, seconds))
        track.segments = segs


def _fill_list(track: Track, lst, base_url: str, rep_base: str) -> None:
    init_el = _child(lst, "Initialization")
    if init_el is not None and init_el.get("sourceURL"):
        track.init_url = urljoin(base_url, rep_base + init_el.get("sourceURL"))
    dur = int(lst.get("duration") or 0)
    scale = int(lst.get("timescale") or 1)
    segs = []
    for s in _children(lst, "SegmentURL"):
        src = s.get("media")
        if src:
            segs.append((urljoin(base_url, rep_base + src), dur / scale if scale else 0.0))
    track.segments = segs


# --------------------------------------------------------------------------
# Seleccion de pistas
# --------------------------------------------------------------------------
def pick_tracks(manifest: Manifest, quality: int = 1080,
                lang: str = "", all_audio: bool = False) -> list[Track]:
    video = [t for t in manifest.tracks if t.kind == "video"]
    audio = [t for t in manifest.tracks if t.kind == "audio"]

    chosen: list[Track] = []
    if video:
        fits = [t for t in video if t.height and t.height <= quality] or video
        # Dentro de la mejor calidad, preferir MP4 (el remux final es MP4).
        chosen.append(max(fits, key=lambda t: (t.mp4, t.height, t.bandwidth)))
    if audio:
        pedidos = [x.strip().lower() for x in (lang or "").split(",") if x.strip()]
        pool = audio
        if pedidos and pedidos != ["any"]:
            matches = [t for t in audio
                       if any(t.lang.lower().startswith(p) for p in pedidos)]
            pool = matches or audio
        compatibles = [t for t in pool if t.mp4] or pool
        if all_audio:
            vistos: set[str] = set()
            for track in sorted(compatibles, key=lambda t: t.bandwidth, reverse=True):
                clave = (track.lang or "").lower()
                if clave in vistos:
                    continue
                vistos.add(clave)
                chosen.append(track)
        else:
            chosen.append(max(pool, key=lambda t: (t.mp4, t.bandwidth)))
    return chosen


# --------------------------------------------------------------------------
# Descarga
# --------------------------------------------------------------------------
def download(manifest: Manifest, *, base_url: str, out_dir: Path, prefix: str,
             tracks: list[Track], headers: dict | None = None,
             timeout: float = 30.0,
             progress: Callable[[int, int, str], None] | None = None) -> list[Path]:
    """Baja init+segmentos de cada pista y los concatena. Devuelve los ficheros."""
    out_dir.mkdir(parents=True, exist_ok=True)
    outputs: list[Path] = []
    done = 0
    total = sum(len(t.segments) for t in tracks) or 1

    with httpx.Client(timeout=timeout, follow_redirects=True, headers=headers or {}) as client:
        for index, track in enumerate(tracks):
            target = out_dir / f"{prefix}.{track.kind}{index}.enc.mp4"
            with target.open("wb") as fh:
                if track.init_url:
                    fh.write(_get(client, track.init_url))
                for url, _dur in track.segments:
                    fh.write(_get(client, url))
                    done += 1
                    if progress:
                        progress(done, total, track.kind)
            outputs.append(target)
    return outputs


def _get(client: httpx.Client, url: str) -> bytes:
    try:
        resp = client.get(url)
    except httpx.HTTPError as exc:
        raise DashError(f"No se pudo bajar un segmento: {exc}") from exc
    if resp.status_code >= 400:
        raise DashError(f"Segmento con HTTP {resp.status_code}: {url[:120]}")
    return resp.content


def pick_text(manifest: Manifest, langs: str = "") -> list[Track]:
    """Pistas de subtítulos (texto) que pide el perfil de la serie."""
    textos = [t for t in manifest.tracks if t.kind == "text"]
    if not textos:
        return []
    pedidos = [x.strip().lower() for x in (langs or "").split(",") if x.strip()]
    if not pedidos or pedidos == ["any"]:
        return textos
    elegidas = [t for t in textos
                if any(t.lang.lower().startswith(p) for p in pedidos)]
    return elegidas or textos
