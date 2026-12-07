"""Log en memoria + informes de depuración.

- `applog`: buffer circular que la página /debug muestra en vivo y que además se
  escribe en /data/debug.log.
- `reports`: cualquier JSON/texto que envíe el usuario (o que el panel capture al
  fallar) se guarda en /data/reports y se puede descargar desde /debug.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from collections import deque
from pathlib import Path

from . import db

_MAX = 600
_buffer: deque[dict] = deque(maxlen=_MAX)
_lock = threading.Lock()
_inicio = time.time()

# Nunca se muestran valores con pinta de secreto.
_SECRETOS = re.compile(
    r"(cookie|authorization|token|netflixid|securenetflixid|session|password|"
    r"private|secret|bearer|jwt|signature|nerid|auth=)",
    re.I,
)


def _limpiar(valor) -> str:
    """Recorta y oculta lo que parezca una credencial."""
    texto = str(valor)
    if len(texto) > 400:
        texto = texto[:400] + "…"
    return texto


def _es_secreto(clave: str) -> bool:
    return bool(_SECRETOS.search(clave or ""))


def mask(mapping: dict) -> dict:
    """Copia un dict ocultando claves sensibles."""
    salida = {}
    for clave, valor in (mapping or {}).items():
        if _es_secreto(str(clave)):
            if isinstance(valor, str):
                salida[clave] = f"<oculto: {len(valor)} car.>"
            else:
                salida[clave] = "<oculto>"
        elif isinstance(valor, dict):
            salida[clave] = mask(valor)
        else:
            salida[clave] = _limpiar(valor)
    return salida


def log(nivel: str, mensaje: str) -> None:
    """Añade una línea al log de depuración."""
    entrada = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "nivel": nivel,
               "msg": _limpiar(mensaje)}
    with _lock:
        _buffer.append(entrada)
        try:
            with (db.DATA / "debug.log").open("a", encoding="utf-8") as fh:
                fh.write(f"[{entrada['ts']}] {nivel.upper():7} {entrada['msg']}\n")
        except OSError:
            pass


def entries(limit: int = 200) -> list[dict]:
    with _lock:
        return list(_buffer)[-limit:]


def uptime() -> float:
    return time.time() - _inicio


# --------------------------------------------------------------------------
# Informes
# --------------------------------------------------------------------------
def reports_dir() -> Path:
    path = db.DATA / "reports"
    path.mkdir(parents=True, exist_ok=True)
    return path


def save_report(nombre: str, contenido) -> str:
    """Guarda un informe y devuelve su nombre de fichero."""
    limpio = re.sub(r"[^A-Za-z0-9._-]+", "-", nombre or "informe")[:60] or "informe"
    sello = time.strftime("%Y%m%d-%H%M%S")
    base = f"{sello}-{limpio}"
    if isinstance(contenido, (dict, list)):
        datos = json.dumps(contenido, ensure_ascii=False, indent=1)
        ext = ".json"
    elif isinstance(contenido, bytes):
        datos = contenido
        ext = ".png" if contenido[:8] == b"\x89PNG\r\n\x1a\n" else ".bin"
    else:
        datos = str(contenido)
        ext = ".json" if datos.lstrip().startswith(("{", "[")) else ".txt"

    destino = reports_dir() / (base + ext)
    if isinstance(datos, bytes):
        destino.write_bytes(datos)
    else:
        destino.write_text(datos, encoding="utf-8")
    log("info", f"Informe guardado: {destino.name} ({destino.stat().st_size} bytes)")
    return destino.name


def list_reports(limit: int = 50) -> list[dict]:
    carpeta = reports_dir()
    items = []
    for path in sorted(carpeta.glob("*"), reverse=True)[:limit]:
        if not path.is_file() or path.name == "debug.log":
            continue
        items.append({"name": path.name, "size": path.stat().st_size,
                      "mtime": time.strftime("%Y-%m-%d %H:%M",
                                             time.localtime(path.stat().st_mtime))})
    return items


def read_report(name: str, max_bytes: int = 400_000) -> str:
    path = reports_dir() / name
    if not path.is_file() or path.parent != reports_dir():
        raise FileNotFoundError(name)
    data = path.read_bytes()[:max_bytes]
    return data.decode("utf-8", "replace")
