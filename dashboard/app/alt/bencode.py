"""Bencode estricto (BEP 3) y lectura de ficheros ``.torrent``.

Implementación en Python puro, sin dependencias externas. Se usa para:

* codificar/decodificar valores bencode (``bencode``/``bdecode``);
* leer un ``.torrent`` y extraer nombre, tamaño, ficheros, trackers, magnet e
  ``info_hash`` (``parse_torrent``/``torrent_from_file``);
* fabricar ``.torrent`` sencillos de un solo fichero para pruebas
  (``make_torrent``).

Decisiones de estrictez
-----------------------
* ``bdecode`` acepta solo ``bytes``, rechaza tipos/estructuras mal formadas,
  enteros no canónicos (``i03e``, ``i-0e``…), longitudes con cero inicial,
  claves de diccionario que no sean cadenas, claves duplicadas o **fuera de
  orden**, truncamientos, ``e`` sueltos y **bytes sobrantes** al final del
  documento. Las claves de diccionario deben ir ordenadas por sus bytes, como
  manda BEP 3 (``bdecode(data, strict_keys=False)`` relaja solo el orden).
* ``parse_torrent`` decodifica con el modo permisivo en cuanto al orden: hay
  ``.torrent`` reales con el diccionario ``info`` (o el raíz) fuera de orden, y
  rechazarlos impediría leerlos. ``bencode`` sí escribe siempre las claves
  ordenadas por sus bytes.
* ``parse_torrent`` calcula el ``info_hash`` como SHA-1 del **substring exacto**
  del bencode original que ocupa el valor de ``info`` (no de una recodificación
  del diccionario). Así el hash es correcto aunque las claves de ``info`` no
  estén ordenadas o el torrent use una representación no canónica aceptada por
  el decodificador. ``make_torrent`` y ``bencode`` generan torrents canónicos
  (claves ordenadas), de modo que para ellos el hash coincide también con
  ``sha1(bencode(info))``.
* Los nombres y rutas se decodifican como UTF-8 y, si fallan, como latin-1
  (torrents antiguos). Si existe ``name.utf-8``/``path.utf-8`` se prefiere.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote

__all__ = [
    "BencodeError",
    "TorrentMeta",
    "bdecode",
    "bencode",
    "make_torrent",
    "parse_torrent",
    "torrent_from_file",
]

#: Tamaño de pieza por defecto al generar torrents de prueba (256 KiB).
PIECE_LENGTH = 256 * 1024

#: Límite de anidamiento para no desbordar la pila de Python con datos hostiles.
_MAX_DEPTH = 128


class BencodeError(ValueError):
    """Los datos bencode están mal formados o el valor no es codificable."""


# ---------------------------------------------------------------------------
# Codificación
# ---------------------------------------------------------------------------

def bencode(value: Any) -> bytes:
    """Codifica ``value`` en bencode.

    Tipos admitidos: ``bytes``/``bytearray``/``memoryview``, ``str`` (UTF-8),
    ``int`` (no ``bool``), ``list`` y ``dict``. En los diccionarios las claves
    pueden ser ``bytes`` o ``str`` (se codifican a UTF-8) y se escriben
    ordenadas por sus bytes. Cualquier otro tipo lanza ``BencodeError``.
    """
    out = bytearray()
    try:
        _encode_into(value, out)
    except RecursionError as exc:  # pragma: no cover - defensivo
        raise BencodeError("anidamiento bencode excesivo") from exc
    return bytes(out)


def _encode_into(value: Any, out: bytearray) -> None:
    # bool es subclase de int en Python, pero bencode no tiene booleanos.
    if isinstance(value, bool):
        raise BencodeError("bencode no admite bool (True/False)")
    if isinstance(value, int):
        out += b"i" + str(value).encode("ascii") + b"e"
        return
    if isinstance(value, str):
        raw = value.encode("utf-8")
        out += _length_prefix(len(raw)) + raw
        return
    if isinstance(value, (bytes, bytearray, memoryview)):
        raw = bytes(value)
        out += _length_prefix(len(raw)) + raw
        return
    if isinstance(value, list):
        out += b"l"
        for item in value:
            _encode_into(item, out)
        out += b"e"
        return
    if isinstance(value, dict):
        packed: dict[bytes, Any] = {}
        for key, item in value.items():
            raw_key = _encode_key(key)
            if raw_key in packed:
                raise BencodeError(f"clave duplicada en el diccionario: {raw_key!r}")
            packed[raw_key] = item
        out += b"d"
        for raw_key in sorted(packed):
            out += _length_prefix(len(raw_key)) + raw_key
            _encode_into(packed[raw_key], out)
        out += b"e"
        return
    raise BencodeError(f"tipo no soportado por bencode: {type(value).__name__}")


def _encode_key(key: Any) -> bytes:
    if isinstance(key, str):
        return key.encode("utf-8")
    if isinstance(key, (bytes, bytearray, memoryview)):
        return bytes(key)
    raise BencodeError(
        f"clave de diccionario no soportada: {type(key).__name__} (usa bytes o str)"
    )


def _length_prefix(length: int) -> bytes:
    return str(length).encode("ascii") + b":"


# ---------------------------------------------------------------------------
# Decodificación
# ---------------------------------------------------------------------------

def bdecode(data: bytes, *, strict_keys: bool = True) -> Any:
    """Decodifica un documento bencode y devuelve bytes/str/int/list/dict.

    Las cadenas bencode se devuelven como ``bytes`` (no se intenta adivinar su
    codificación). Los diccionarios tienen claves ``bytes``. Se rechazan los
    datos mal formados, las claves de diccionario duplicadas o fuera de orden y
    los bytes sobrantes con ``BencodeError``.

    ``strict_keys=False`` permite claves sin ordenar (útil para ``.torrent``
    reales); aun así se siguen rechazando duplicados y el resto de errores.
    ``parse_torrent`` ya usa internamente el modo permisivo.
    """
    if isinstance(data, (bytearray, memoryview)):
        data = bytes(data)
    if not isinstance(data, bytes):
        raise BencodeError(f"bdecode espera bytes, no {type(data).__name__}")
    try:
        return _Decoder(data).decode_document(strict_keys=strict_keys)
    except RecursionError as exc:  # pragma: no cover - _MAX_DEPTH lo evita
        raise BencodeError("anidamiento bencode excesivo") from exc


class _Decoder:
    """Decodificador recursivo con posición y captura del tramo de ``info``."""

    __slots__ = ("data", "pos", "depth", "info_span")

    def __init__(self, data: bytes) -> None:
        self.data = data
        self.pos = 0
        self.depth = 0
        self.info_span: tuple[int, int] | None = None

    def decode_document(
        self, capture_info: bool = False, strict_keys: bool = True
    ) -> Any:
        if not self.data:
            raise BencodeError("datos bencode vacíos")
        value = self._value(capture_root_dict=capture_info, strict_keys=strict_keys)
        if self.pos != len(self.data):
            pending = len(self.data) - self.pos
            raise BencodeError(
                f"datos sobrantes tras el valor bencode: {pending} byte(s) "
                f"en la posición {self.pos}"
            )
        return value

    # -- valores -----------------------------------------------------------

    def _value(
        self, capture_root_dict: bool = False, strict_keys: bool = True
    ) -> Any:
        if self.pos >= len(self.data):
            raise BencodeError(f"fin inesperado de los datos en la posición {self.pos}")
        byte = self.data[self.pos]
        if byte == 0x69:  # 'i'
            return self._integer()
        if byte == 0x6C:  # 'l'
            return self._list(strict_keys=strict_keys)
        if byte == 0x64:  # 'd'
            return self._dict(
                capture_info=capture_root_dict, strict_keys=strict_keys
            )
        if 0x30 <= byte <= 0x39:  # '0'..'9'
            return self._bytes()
        raise BencodeError(
            f"byte inesperado 0x{byte:02x} en la posición {self.pos}"
        )

    def _integer(self) -> int:
        start = self.pos
        self.pos += 1  # 'i'
        end = self.data.find(b"e", self.pos)
        if end == -1:
            raise BencodeError(f"entero sin 'e' de cierre en la posición {start}")
        raw = self.data[self.pos:end]
        if not raw:
            raise BencodeError(f"entero vacío en la posición {start}")
        negative = raw.startswith(b"-")
        digits = raw[1:] if negative else raw
        if not digits or not digits.isdigit():
            raise BencodeError(f"entero inválido {raw!r} en la posición {start}")
        if len(digits) > 1 and digits[0] == 0x30:
            raise BencodeError(f"cero inicial no permitido en el entero {raw!r}")
        if negative and digits == b"0":
            raise BencodeError("'-0' no es un entero bencode válido")
        try:
            number = int(digits)
        except ValueError as exc:  # p. ej. límite de dígitos de int()
            raise BencodeError(f"entero bencode demasiado grande en {start}") from exc
        self.pos = end + 1
        return -number if negative else number

    def _bytes(self) -> bytes:
        start = self.pos
        colon = self.data.find(b":", self.pos)
        if colon == -1:
            raise BencodeError(f"cadena sin ':' en la posición {start}")
        raw_len = self.data[self.pos:colon]
        if not raw_len or not raw_len.isdigit():
            raise BencodeError(f"longitud de cadena inválida en la posición {start}")
        if len(raw_len) > 1 and raw_len[0] == 0x30:
            raise BencodeError(f"cero inicial en la longitud de la cadena en {start}")
        if len(raw_len) > 20:
            raise BencodeError(f"longitud de cadena demasiado grande en {start}")
        length = int(raw_len)
        begin = colon + 1
        finish = begin + length
        if finish > len(self.data):
            raise BencodeError(
                f"cadena truncada en la posición {start}: se esperaban {length} "
                f"byte(s) y solo quedan {len(self.data) - begin}"
            )
        self.pos = finish
        return self.data[begin:finish]

    def _list(self, strict_keys: bool = True) -> list[Any]:
        start = self.pos
        self.pos += 1  # 'l'
        self.depth += 1
        if self.depth > _MAX_DEPTH:
            raise BencodeError(f"anidamiento bencode excesivo (>{_MAX_DEPTH}) en {start}")
        items: list[Any] = []
        try:
            while True:
                if self.pos >= len(self.data):
                    raise BencodeError(f"lista sin 'e' de cierre (abierta en {start})")
                if self.data[self.pos] == 0x65:  # 'e'
                    self.pos += 1
                    return items
                items.append(self._value(strict_keys=strict_keys))
        finally:
            self.depth -= 1

    def _dict(
        self, capture_info: bool = False, strict_keys: bool = True
    ) -> dict[bytes, Any]:
        start = self.pos
        self.pos += 1  # 'd'
        self.depth += 1
        if self.depth > _MAX_DEPTH:
            raise BencodeError(f"anidamiento bencode excesivo (>{_MAX_DEPTH}) en {start}")
        result: dict[bytes, Any] = {}
        previous_key: bytes | None = None
        try:
            while True:
                if self.pos >= len(self.data):
                    raise BencodeError(
                        f"diccionario sin 'e' de cierre (abierto en {start})"
                    )
                if self.data[self.pos] == 0x65:  # 'e'
                    self.pos += 1
                    return result
                if not (0x30 <= self.data[self.pos] <= 0x39):
                    raise BencodeError(
                        f"clave de diccionario que no es cadena bencode en la "
                        f"posición {self.pos}"
                    )
                key = self._bytes()
                if key in result:
                    raise BencodeError(f"clave duplicada en el diccionario: {key!r}")
                if strict_keys and previous_key is not None and key < previous_key:
                    raise BencodeError(
                        "claves de diccionario fuera de orden: "
                        f"{previous_key!r} antes de {key!r}"
                    )
                previous_key = key
                value_start = self.pos
                # Solo capturamos el tramo del valor de "info" en el dict raíz.
                is_root_info = capture_info and self.depth == 1 and key == b"info"
                value = self._value(strict_keys=strict_keys)
                if is_root_info:
                    self.info_span = (value_start, self.pos)
                result[key] = value
        finally:
            self.depth -= 1


# ---------------------------------------------------------------------------
# Lectura de .torrent
# ---------------------------------------------------------------------------

@dataclass
class TorrentMeta:
    """Metadatos extraídos de un ``.torrent``."""

    name: str
    total_size: int
    #: ``[{"path": "carpeta/fichero.ext", "size": bytes}, ...]``. En torrents de
    #: un solo fichero hay una única entrada con ``path == name``.
    files: list[dict[str, Any]]
    info_hash: str
    magnet: str
    trackers: list[str] = field(default_factory=list)
    comment: str | None = None
    created_by: str | None = None
    is_multi_file: bool = False


def _text(raw: bytes) -> str:
    """UTF-8 con fallback a latin-1 (torrents antiguos)."""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("latin-1")


def _optional_text(root: dict[bytes, Any], key: bytes) -> str | None:
    value = root.get(key)
    if isinstance(value, bytes):
        return _text(value)
    return None


def _non_negative_int(container: dict[bytes, Any], key: bytes, label: str) -> int:
    if key not in container:
        raise BencodeError(f"torrent inválido: falta {label}")
    value = container[key]
    if isinstance(value, bool) or not isinstance(value, int):
        raise BencodeError(f"torrent inválido: {label} debe ser un entero")
    if value < 0:
        raise BencodeError(f"torrent inválido: {label} no puede ser negativo")
    return value


def _info_name(info: dict[bytes, Any]) -> str:
    raw = info.get(b"name.utf-8")
    if isinstance(raw, bytes) and raw:
        return _text(raw)
    raw = info.get(b"name")
    if not isinstance(raw, bytes):
        raise BencodeError("torrent inválido: falta el nombre ('info.name')")
    return _text(raw)


def _file_path(entry: dict[bytes, Any], index: int) -> str:
    raw = entry.get(b"path.utf-8")
    if not isinstance(raw, list) or not raw:
        raw = entry.get(b"path")
    if not isinstance(raw, list) or not raw:
        raise BencodeError(
            f"torrent inválido: 'info.files[{index}].path' debe ser una lista no vacía"
        )
    parts: list[str] = []
    for part in raw:
        if not isinstance(part, bytes):
            raise BencodeError(
                f"torrent inválido: 'info.files[{index}].path' contiene un elemento "
                "que no es una cadena bencode"
            )
        text = _text(part)
        if not text or text in (".", "..") or "/" in text or "\\" in text:
            raise BencodeError(
                f"torrent inválido: componente de ruta no permitido {text!r} en "
                f"'info.files[{index}].path'"
            )
        parts.append(text)
    return "/".join(parts)


def _collect_trackers(root: dict[bytes, Any]) -> list[str]:
    """Trackers únicos en orden: ``announce`` y luego ``announce-list``."""
    trackers: list[str] = []
    seen: set[str] = set()

    def add(value: Any) -> None:
        if not isinstance(value, bytes):
            return
        tracker = _text(value).strip()
        if tracker and tracker not in seen:
            seen.add(tracker)
            trackers.append(tracker)

    add(root.get(b"announce"))
    announce_list = root.get(b"announce-list")
    if isinstance(announce_list, list):
        for row in announce_list:
            if isinstance(row, list):
                for item in row:
                    add(item)
            else:  # algunos torrents traen una lista plana en vez de anidada
                add(row)
    return trackers


def _build_magnet(info_hash: str, name: str, total_size: int, trackers: list[str]) -> str:
    # dn siempre va percent-encoded (quote(..., safe="")); los trackers se
    # añaden tal cual, que es lo que aceptan Transmission y el resto de clientes
    # para URLs normales. xt aparece una sola vez.
    parts = [
        f"xt=urn:btih:{info_hash}",
        f"dn={quote(name, safe='')}",
        f"xl={total_size}",
    ]
    parts.extend(f"tr={tracker}" for tracker in trackers)
    return "magnet:?" + "&".join(parts)


def parse_torrent(data: bytes) -> TorrentMeta:
    """Extrae los metadatos de un ``.torrent`` (single-file o multi-file).

    El ``info_hash`` es el SHA-1 en hexadecimal (40 caracteres, minúsculas) del
    bencode exacto del valor ``info`` dentro de ``data``: se localiza su tramo
    en el documento original, de modo que no importa que las claves de ``info``
    o del raíz no estén ordenadas (el decodificador interno es permisivo con el
    orden) ni que otros clientes hayan recodificado el resto del diccionario.

    Limitaciones: no se descargan ni verifican las piezas (``pieces``) contra
    el payload; ``files`` solo describe rutas y tamaños. Los torrents
    multi-fichero se detectan por la presencia de ``info.files``; si aparece,
    se ignora ``info.length``.
    """
    if isinstance(data, (bytearray, memoryview)):
        data = bytes(data)
    if not isinstance(data, bytes):
        raise BencodeError(f"parse_torrent espera bytes, no {type(data).__name__}")

    decoder = _Decoder(data)
    try:
        # Permisivo con el orden de claves: hay .torrent reales que no las
        # ordenan y el info_hash se toma del tramo original, no de una copia.
        root = decoder.decode_document(capture_info=True, strict_keys=False)
    except BencodeError as exc:
        raise BencodeError(f"torrent inválido: {exc}") from exc
    if not isinstance(root, dict):
        raise BencodeError("torrent inválido: el documento raíz debe ser un diccionario")

    info = root.get(b"info")
    if not isinstance(info, dict):
        raise BencodeError("torrent inválido: falta el diccionario 'info'")
    if decoder.info_span is None:  # pragma: no cover - garantizado por el decodificador
        raise BencodeError("torrent inválido: no se ha podido localizar 'info'")

    name = _info_name(info)
    if not name:
        raise BencodeError("torrent inválido: 'info.name' está vacío")

    files_raw = info.get(b"files")
    if files_raw is not None:
        is_multi_file = True
        if not isinstance(files_raw, list) or not files_raw:
            raise BencodeError(
                "torrent inválido: 'info.files' debe ser una lista no vacía"
            )
        files: list[dict[str, Any]] = []
        for index, entry in enumerate(files_raw):
            if not isinstance(entry, dict):
                raise BencodeError(
                    f"torrent inválido: 'info.files[{index}]' debe ser un diccionario"
                )
            size = _non_negative_int(
                entry, b"length", f"'info.files[{index}].length'"
            )
            files.append({"path": _file_path(entry, index), "size": size})
        total_size = sum(item["size"] for item in files)
    else:
        is_multi_file = False
        total_size = _non_negative_int(info, b"length", "'info.length'")
        files = [{"path": name, "size": total_size}]

    info_start, info_end = decoder.info_span
    info_hash = hashlib.sha1(data[info_start:info_end]).hexdigest()
    trackers = _collect_trackers(root)
    magnet = _build_magnet(info_hash, name, total_size, trackers)

    return TorrentMeta(
        name=name,
        total_size=total_size,
        files=files,
        info_hash=info_hash,
        magnet=magnet,
        trackers=trackers,
        comment=_optional_text(root, b"comment"),
        created_by=_optional_text(root, b"created by"),
        is_multi_file=is_multi_file,
    )


def torrent_from_file(path: str | Path) -> TorrentMeta:
    """Lee un ``.torrent`` del disco y devuelve sus metadatos."""
    return parse_torrent(Path(path).read_bytes())


# ---------------------------------------------------------------------------
# Generador sencillo para pruebas
# ---------------------------------------------------------------------------

def make_torrent(
    name: str,
    payload: bytes,
    trackers: list[str] | None = None,
    *,
    piece_length: int = PIECE_LENGTH,
    comment: str | None = None,
    created_by: str | None = None,
) -> bytes:
    """Construye un ``.torrent`` de un solo fichero con ``payload`` como datos.

    Mete ``announce`` (primer tracker) y ``announce-list`` (uno por fila) si se
    pasan trackers, y calcula ``pieces`` como SHA-1 por pieza. El resultado es
    determinista (no incluye fecha de creación) y sus claves van ordenadas.
    """
    if isinstance(name, (bytes, bytearray, memoryview)):
        name = _text(bytes(name))
    if not isinstance(name, str) or not name:
        raise BencodeError("make_torrent: el nombre debe ser una cadena no vacía")
    if isinstance(payload, (bytearray, memoryview)):
        payload = bytes(payload)
    if not isinstance(payload, bytes):
        raise BencodeError("make_torrent: 'payload' debe ser bytes")
    if (
        isinstance(piece_length, bool)
        or not isinstance(piece_length, int)
        or piece_length <= 0
    ):
        raise BencodeError("make_torrent: 'piece_length' debe ser un entero positivo")

    if isinstance(trackers, str):
        trackers = [trackers]
    tracker_list: list[str] = []
    if trackers is not None:
        for tracker in trackers:
            if not isinstance(tracker, str) or not tracker.strip():
                raise BencodeError("make_torrent: los trackers deben ser cadenas no vacías")
            tracker_list.append(tracker.strip())

    pieces = b"".join(
        hashlib.sha1(payload[offset : offset + piece_length]).digest()
        for offset in range(0, len(payload), piece_length)
    )
    info: dict[bytes, Any] = {
        b"length": len(payload),
        b"name": name.encode("utf-8"),
        b"piece length": piece_length,
        b"pieces": pieces,
    }
    document: dict[bytes, Any] = {b"info": info}
    if tracker_list:
        document[b"announce"] = tracker_list[0].encode("utf-8")
        document[b"announce-list"] = [[t.encode("utf-8")] for t in tracker_list]
    if comment is not None:
        document[b"comment"] = str(comment).encode("utf-8")
    if created_by is not None:
        document[b"created by"] = str(created_by).encode("utf-8")
    return bencode(document)
