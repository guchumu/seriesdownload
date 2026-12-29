"""Exportación de descargas al «outbox» local (eD2k y .torrent).

El camino alternativo no descarga directamente con eMule ni con Transmission:
deja los enlaces en una carpeta de salida que luego consume el usuario o un
demonio de la cola. Este módulo se encarga de:

* sanear nombres de fichero (``safe_filename``): sin acentos, sin rutas ni
  ``..``, longitud limitada y conservando la extensión;
* escribir ``<nombre>.ed2k`` (un enlace por línea, UTF-8) y ``<nombre>.torrent``
  de forma atómica (fichero temporal en el mismo directorio + ``os.replace``);
* listar el contenido del outbox (``read_outbox``).

Las escrituras son atómicas: o queda el fichero completo con el contenido nuevo
o queda el anterior; nunca un fichero a medias ni un ``.tmp`` residual.
"""

from __future__ import annotations

import datetime as dt
import os
import re
import tempfile
import unicodedata
from pathlib import Path
from typing import Any, Iterable

__all__ = [
    "safe_filename",
    "write_ed2k_outbox",
    "write_torrent",
    "read_outbox",
]

_FALLBACK = "descarga"

#: Extensión conservada: punto + 1..10 caracteres alfanuméricos al final.
#: Se pide que el tallo no quede vacío y que el punto no sea el primer carácter.
_EXT_RE = re.compile(r"\.([A-Za-z0-9]{1,10})$")


# ---------------------------------------------------------------------------
# Nombres de fichero
# ---------------------------------------------------------------------------

def safe_filename(name: str, max_len: int = 120) -> str:
    """Convierte ``name`` en un nombre de fichero seguro (sin rutas).

    * Normaliza Unicode y quita diacríticos (``Película`` → ``Pelicula``).
    * Todo lo que no sea ``[A-Za-z0-9._-]`` (espacios, ``/``, ``\\``, ``:``,
      ``[]``, emojis, etc.) pasa a ``_``; se colapsan separadores repetidos.
    * Elimina ``..`` (nunca puede quedar una secuencia de dos puntos), puntos,
      guiones o guiones bajos en los extremos.
    * Conserva la extensión final si existe (``.mkv``, ``.torrent``…); si hay
      que recortar por ``max_len``, se recorta el tallo y la extensión se
      mantiene siempre que quepa.
    * Si no queda nada útil devuelve ``"descarga"`` (recortado a ``max_len``).

    Es determinista y no toca el sistema de ficheros.
    """
    try:
        limit = int(max_len)
    except (TypeError, ValueError) as exc:
        raise ValueError("max_len debe ser un entero positivo") from exc
    if limit < 1:
        raise ValueError("max_len debe ser un entero positivo")

    if isinstance(name, str):
        raw = name
    elif isinstance(name, (bytes, bytearray, memoryview)):
        raw = bytes(name).decode("utf-8", "replace")
    elif name is None:
        raw = ""
    else:
        raw = str(name)

    # Quitar acentos/diacríticos: NFKD separa la letra de la tilde.
    normalized = unicodedata.normalize("NFKD", raw)
    ascii_text = "".join(ch for ch in normalized if not unicodedata.combining(ch))

    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", ascii_text)
    cleaned = re.sub(r"_+", "_", cleaned)
    cleaned = re.sub(r"[-_]{2,}", "_", cleaned)
    cleaned = re.sub(r"\.{2,}", ".", cleaned)
    cleaned = cleaned.strip("._-")

    if not cleaned:
        return _FALLBACK[:limit]

    cleaned = _tidy_extension(cleaned)
    if len(cleaned) > limit:
        cleaned = _truncate(cleaned, limit)
    return cleaned or _FALLBACK[:limit]


def _split_extension(text: str) -> tuple[str, str]:
    """Devuelve ``(tallo, extensión)``; extensión vacía si no es reconocible."""
    match = _EXT_RE.search(text)
    if match and match.start() > 0:
        stem = text[: match.start()].rstrip("._-")
        if stem:
            return stem, text[match.start():]
    return text, ""


def _tidy_extension(text: str) -> str:
    stem, ext = _split_extension(text)
    return stem + ext if ext else text


def _truncate(text: str, limit: int) -> str:
    stem, ext = _split_extension(text)
    if ext and len(ext) < limit:
        keep = limit - len(ext)
        stem = stem[:keep].rstrip("._-")
        if stem:
            return stem + ext
    return text[:limit].rstrip("._-")


# ---------------------------------------------------------------------------
# Escritura atómica
# ---------------------------------------------------------------------------

def _outbox_target(directory: str | Path, name: str, suffix: str) -> Path:
    """Construye la ruta ``<dir>/<safe><suffix>`` sin duplicar el sufijo."""
    safe = safe_filename(name)
    if safe.lower().endswith(suffix):
        filename = safe
    else:
        filename = safe + suffix
    return Path(directory) / filename


def _atomic_write(target: Path, data: bytes) -> Path:
    """Escribe ``data`` en ``target`` con temporal + ``os.replace``.

    El temporal se crea en el mismo directorio (para que ``os.replace`` sea
    atómico dentro del mismo sistema de ficheros) y se borra si algo falla.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(target.parent), prefix=f".{target.name}.", suffix=".tmp"
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
    except BaseException:
        try:
            tmp_path.unlink()
        except FileNotFoundError:
            pass
        raise
    return target


def _prepare_ed2k_links(links: Iterable[str]) -> list[str]:
    if isinstance(links, (str, bytes, bytearray)):
        raise TypeError("links debe ser una lista de enlaces, no una cadena suelta")
    prepared: list[str] = []
    for link in links:
        if not isinstance(link, str):
            raise TypeError(f"cada enlace debe ser str, no {type(link).__name__}")
        line = link.strip()
        if not line:
            continue
        if "\n" in line or "\r" in line:
            raise ValueError("un enlace eD2k no puede contener saltos de línea")
        prepared.append(line)
    return prepared


# ---------------------------------------------------------------------------
# API pública de escritura / lectura
# ---------------------------------------------------------------------------

def write_ed2k_outbox(
    directory: str | Path, name: str, links: Iterable[str]
) -> Path:
    """Escribe ``<directorio>/<safe>.ed2k`` con un enlace por línea (UTF-8).

    Crea el directorio si no existe, termina el fichero con ``\\n`` y
    sobrescribe de forma atómica si ya existía. Ignora enlaces vacíos o con
    solo espacios; rechaza enlaces con saltos de línea. Devuelve la ruta final.
    """
    lines = _prepare_ed2k_links(links)
    content = "".join(line + "\n" for line in lines)
    target = _outbox_target(directory, name, ".ed2k")
    return _atomic_write(target, content.encode("utf-8"))


def write_torrent(directory: str | Path, name: str, data: bytes) -> Path:
    """Escribe ``<directorio>/<safe>.torrent`` con ``data`` de forma atómica.

    ``data`` son los bytes tal cual del ``.torrent`` (no se valida aquí el
    bencode; para eso está ``bencode.parse_torrent``). Devuelve la ruta final.
    """
    if isinstance(data, (bytearray, memoryview)):
        data = bytes(data)
    if not isinstance(data, bytes):
        raise TypeError(f"data debe ser bytes, no {type(data).__name__}")
    target = _outbox_target(directory, name, ".torrent")
    return _atomic_write(target, data)


def read_outbox(directory: str | Path) -> list[dict[str, Any]]:
    """Lista los ``.ed2k`` y ``.torrent`` del outbox (orden alfabético).

    Cada entrada es un dict con::

        {
            "name": <nombre sin extensión>,
            "filename": <nombre del fichero>,
            "type": "ed2k" | "torrent",
            "path": <ruta como str>,
            "links": [<enlaces>],   # [] para .torrent
            "size_bytes": <tamaño>,
            "mtime": <ISO 8601 UTC>,
        }

    Si el directorio no existe devuelve ``[]``. Se ignoran ficheros ocultos
    (incluidos los temporales) y cualquier extensión que no sea ``.ed2k`` o
    ``.torrent``. Un fallo de lectura puntual omite ese fichero.
    """
    folder = Path(directory)
    if not folder.is_dir():
        return []

    entries: list[dict[str, Any]] = []
    try:
        candidates = sorted(folder.iterdir(), key=lambda item: item.name)
    except OSError:
        return []

    for path in candidates:
        if path.name.startswith(".") or not path.is_file():
            continue
        lower = path.name.lower()
        if lower.endswith(".ed2k"):
            kind = "ed2k"
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            links = [line.strip() for line in text.splitlines() if line.strip()]
        elif lower.endswith(".torrent"):
            kind = "torrent"
            links = []
        else:
            continue
        try:
            stat = path.stat()
        except OSError:
            continue
        entries.append(
            {
                "name": path.stem,
                "filename": path.name,
                "type": kind,
                "path": str(path),
                "links": links,
                "size_bytes": stat.st_size,
                "mtime": dt.datetime.fromtimestamp(
                    stat.st_mtime, tz=dt.timezone.utc
                ).strftime("%Y-%m-%dT%H:%M:%SZ"),
            }
        )
    return entries
