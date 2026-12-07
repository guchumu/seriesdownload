"""Sonda mínima de MP4: qué pistas trae y en qué idioma.

Sirve para saber si un fichero descargado es vídeo, audio o subtítulos, y para
etiquetar los idiomas al unir varios audios en un mismo contenedor. Se lee el
`moov` (o el `moof` inicial) y se interpretan `hdlr` y `mdhd`.

No sustituye a ffprobe: solo mira la estructura, sin decodificar.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from pathlib import Path

HANDLERS = {
    b"vide": "video",
    b"soun": "audio",
    b"text": "subtitle",
    b"sbtl": "subtitle",
    b"subt": "subtitle",
    b"clcp": "subtitle",
}

ISO639 = {
    "spa": "es", "eng": "en", "fra": "fr", "fre": "fr", "deu": "de", "ger": "de",
    "ita": "it", "por": "pt", "cat": "ca", "eus": "eu", "baq": "eu", "glg": "gl",
    "jpn": "ja", "kor": "ko", "zho": "zh", "chi": "zh", "rus": "ru", "ara": "ar",
    "hin": "hi", "nld": "nl", "dut": "nl", "pol": "pl", "tur": "tr", "swe": "sv",
    "nor": "no", "dan": "da", "fin": "fi", "ell": "el", "gre": "el", "heb": "he",
    "ces": "cs", "cze": "cs", "hun": "hu", "ron": "ro", "rum": "ro", "ukr": "uk",
    "tha": "th", "vie": "vi", "ind": "id", "msa": "ms", "may": "ms",
}


@dataclass
class TrackInfo:
    kind: str          # video | audio | subtitle | unknown
    language: str      # código ISO-639-1 si se reconoce
    raw_language: str  # tal cual venía


def _boxes(data: bytes, start: int, end: int):
    """Itera cajas de nivel superior dentro de [start, end)."""
    pos = start
    while pos + 8 <= end:
        size = struct.unpack(">I", data[pos:pos + 4])[0]
        kind = data[pos + 4:pos + 8]
        header = 8
        if size == 1:  # caja de 64 bits
            if pos + 16 > end:
                break
            size = struct.unpack(">Q", data[pos + 8:pos + 16])[0]
            header = 16
        elif size == 0:
            size = end - pos
        if size < header or pos + size > end:
            break
        yield kind, pos + header, pos + size
        pos += size


def _find(data: bytes, name: bytes, start: int, end: int, depth: int = 0):
    """Busca la primera caja con ese nombre, recorriendo contenedores conocidos."""
    if depth > 6:
        return None
    for kind, body_start, body_end in _boxes(data, start, end):
        if kind == name:
            return body_start, body_end
        if kind in (b"moov", b"trak", b"mdia", b"minf", b"stbl", b"udta", b"moof", b"traf"):
            found = _find(data, name, body_start, body_end, depth + 1)
            if found:
                return found
    return None


def _language(data: bytes, start: int, end: int) -> tuple[str, str]:
    mdhd = _find(data, b"mdhd", start, end)
    if not mdhd:
        return "", ""
    body_start, body_end = mdhd
    if body_end - body_start < 22:
        return "", ""
    version = data[body_start]
    offset = body_start + 4
    if version == 1:
        offset += 16  # creation + modification (64 bits cada uno)
    else:
        offset += 8   # creation + modification (32 bits)
    offset += 4       # timescale
    if version == 1:
        offset += 8   # duration 64
    else:
        offset += 4   # duration 32
    if offset + 2 > body_end:
        return "", ""
    packed = struct.unpack(">H", data[offset:offset + 2])[0]
    if packed == 0 or packed == 0x7FFF:
        return "", ""
    letters = "".join(chr(((packed >> shift) & 0x1F) + 0x60) for shift in (10, 5, 0))
    if not letters.isalpha():
        return "", ""
    return ISO639.get(letters, ""), letters


def tracks(path: Path, limit: int = 4 * 1024 * 1024) -> list[TrackInfo]:
    """Lista las pistas del fichero leyendo como mucho `limit` bytes del inicio."""
    try:
        with path.open("rb") as fh:
            data = fh.read(limit)
    except OSError:
        return []
    if len(data) < 32:
        return []

    moov = _find(data, b"moov", 0, len(data))
    if not moov:
        return []

    out: list[TrackInfo] = []
    moov_start, moov_end = moov
    for kind, body_start, body_end in _boxes(data, moov_start, moov_end):
        if kind != b"trak":
            continue
        hdlr = _find(data, b"hdlr", body_start, body_end)
        handler = b""
        if hdlr:
            hs, _he = hdlr
            if hs + 12 <= len(data):
                handler = data[hs + 8:hs + 12]
        lang, raw = _language(data, body_start, body_end)
        out.append(TrackInfo(HANDLERS.get(handler, "unknown"), lang, raw))
    return out


def kind_of(path: Path) -> str:
    """Clasifica el fichero por su primera pista relevante."""
    info = tracks(path)
    for t in info:
        if t.kind in ("video", "audio", "subtitle"):
            return t.kind
    return "unknown"


def audio_language(path: Path, fallback: str = "") -> str:
    for t in tracks(path):
        if t.kind == "audio" and t.language:
            return t.language
    return fallback
