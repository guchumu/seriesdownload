"""Capturas de reproducción obtenidas por el agente local.

El contenedor no puede reproducir con Widevine (Chromium headless no trae CDM),
así que un pequeño agente en el equipo del usuario abre el capítulo con su
**Chrome real**, captura manifiesto/pistas y licencia, y las envía aquí.

Flujo:
  1. El panel pide una captura (`request`) cuando no puede obtenerla.
  2. El agente consulta las pendientes, captura y hace `POST /api/captura`.
  3. Al guardarla, el episodio vuelve a la cola y la descarga usa esos datos.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from . import db

VIGENCIA = 30 * 60  # segundos que se considera válida una captura


def guardar(target: str, payload: dict) -> None:
    """Guarda (o reemplaza) la captura de un objetivo."""
    if not target:
        raise ValueError("target vacío")
    db.x(
        "INSERT INTO captures(target,payload,created_at) VALUES (?,?,?)"
        " ON CONFLICT(target) DO UPDATE SET payload=excluded.payload,"
        " created_at=excluded.created_at",
        (target, json.dumps(payload), db.now()),
    )


def obtener(target: str) -> dict | None:
    """Devuelve la captura vigente de ese objetivo, o None."""
    if not target:
        return None
    fila = db.one(
        "SELECT payload, created_at FROM captures WHERE target=?", (target,))
    if not fila:
        return None
    from datetime import datetime

    try:
        edad = (datetime.now() - datetime.fromisoformat(fila["created_at"])).total_seconds()
    except ValueError:
        edad = VIGENCIA + 1
    if edad > VIGENCIA:
        return None
    try:
        datos = json.loads(fila["payload"])
    except ValueError:
        return None
    return datos if isinstance(datos, dict) else None


@dataclass
class Peticion:
    target: str
    url: str
    episode_id: int | None = None


def pedir(target: str, url: str, episode_id: int | None = None) -> None:
    """Anota una captura pendiente (idempotente por objetivo)."""
    if not target or not url:
        return
    existente = db.one(
        "SELECT id FROM capture_requests WHERE target=? AND status='pending'", (target,))
    if existente:
        return
    db.x(
        "INSERT INTO capture_requests(target,url,episode_id,status,created_at)"
        " VALUES (?,?,?,'pending',?)",
        (target, url, episode_id, db.now()),
    )


def pendientes(limite: int = 20) -> list[dict]:
    return db.q(
        "SELECT id, target, url, episode_id FROM capture_requests"
        " WHERE status='pending' ORDER BY id LIMIT ?", (limite,))


def marcar(id_peticion: int, estado: str = "done", error: str | None = None) -> None:
    db.x("UPDATE capture_requests SET status=?, error=? WHERE id=?",
         (estado, (error or "")[:500], id_peticion))


def resolver(target: str, payload: dict) -> list[int]:
    """Guarda la captura y devuelve los episodios a reencolar."""
    guardar(target, payload)
    episodios = []
    for fila in db.q(
            "SELECT id, episode_id FROM capture_requests WHERE target=? AND status='pending'",
            (target,)):
        marcar(fila["id"], "done")
        if fila["episode_id"]:
            episodios.append(int(fila["episode_id"]))
    return episodios
