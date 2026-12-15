"""Descargas programadas: lo marcado como «próximo» se encola al emitirse.

Dos orígenes:
  * Capítulos de una ficha con air_date futura → `episodes.want = 1`.
  * Emisiones futuras de Novedades (aún sin ficha) → tabla `scheduled`.

`procesar()` corre cada 30 min y tras «Comprobar todo». Solo actúa con Auto en
▶ Activo: en Pausa/Parado espera (igual que el resto del encolado automático).
"""

from __future__ import annotations

import asyncio
import datetime as dt

from . import db, plugins, router, service
from . import novedades as novedades_mod

EXPIRA_DIAS = 7  # tras la emisión, días buscando enlace antes de rendirse


def clave(titulo: str) -> str:
    return novedades_mod._norm(titulo)


def _hoy() -> str:
    return dt.date.today().isoformat()


# --------------------------------------------------------------------------
# Novedades
# --------------------------------------------------------------------------
def programar_novedad(platform: str, title: str, url: str, tipo: str, air_date: str,
                      season: int = 0, number: int = 0) -> tuple[bool, str]:
    title = (title or "").strip()
    if platform not in db.FOCO_KEYS or not title or not air_date:
        return False, "Faltan datos para programar."
    try:
        dt.date.fromisoformat(air_date[:10])
    except ValueError:
        return False, "Fecha no válida."
    key = clave(title)
    serie = db.one("SELECT id FROM series WHERE lower(title)=lower(?)", (title,))
    db.x(
        "INSERT INTO scheduled(platform,title,title_key,url,tipo,air_date,season,number,"
        "series_id,status,detail,created_at) VALUES (?,?,?,?,?,?,?,?,?,'pending',?,?)"
        " ON CONFLICT(platform,title_key,air_date) DO UPDATE SET status='pending',"
        " url=COALESCE(NULLIF(excluded.url,''),scheduled.url), detail=excluded.detail",
        (platform, title, key, url or "", "pelicula" if tipo == "pelicula" else "serie",
         air_date[:10], int(season or 0), int(number or 0),
         serie["id"] if serie else None, "Esperando a la emisión", db.now()),
    )
    db.log(f"Programado: {title} ({air_date[:10]})", "info", "/queue")
    aviso = "" if db.auto_mode() == "play" else " (Auto no está en ▶ Activo: se encolará al activarlo)"
    if not serie and (not url or "?s=" in url) and platform == "mitele":
        aviso += (" Ojo: de Mitele solo hay búsqueda, no ficha; añade la serie a la Biblioteca"
                  " para que pueda bajarse sola.")
    return True, f"{title}: se descargará cuando se emita el {air_date[:10]}.{aviso}"


def cancelar(sched_id: int) -> bool:
    return db.x("UPDATE scheduled SET status='cancelled' WHERE id=? AND status='pending'",
                (sched_id,)) > 0


def claves_pendientes() -> set[tuple[str, str, str]]:
    return {(r["platform"], r["title_key"], r["air_date"]) for r in db.q(
        "SELECT platform, title_key, air_date FROM scheduled WHERE status='pending'")}


def listado() -> list[dict]:
    """Pendientes (episodios y Novedades) para la página de Cola."""
    eps = db.q(
        "SELECT e.id, e.season, e.number, e.title, e.air_date, s.id AS series_id,"
        " s.title AS series_title FROM episodes e JOIN series s ON s.id=e.series_id"
        " WHERE e.want=1 AND e.got=0 AND e.status NOT IN ('done','skipped')"
        " ORDER BY e.air_date, s.title, e.season, e.number LIMIT 200")
    novs = db.q(
        "SELECT * FROM scheduled WHERE status='pending'"
        " OR (status IN ('done','expired') AND created_at >= ?)"
        " ORDER BY status='pending' DESC, air_date LIMIT 200",
        ((dt.datetime.now() - dt.timedelta(days=7)).isoformat(timespec="seconds"),))
    return [{"kind": "episode", **e} for e in eps] + [{"kind": "novedad", **n} for n in novs]


# --------------------------------------------------------------------------
# Capítulos de una ficha
# --------------------------------------------------------------------------
def programar_episodio(eid: int, want: bool) -> dict | None:
    ep = db.one("SELECT * FROM episodes WHERE id=?", (eid,))
    if not ep:
        return None
    db.x("UPDATE episodes SET want=?, updated_at=? WHERE id=?", (1 if want else 0, db.now(), eid))
    return {**ep, "want": 1 if want else 0}


# --------------------------------------------------------------------------
# Proceso periódico
# --------------------------------------------------------------------------
def _url_resoluble(row: dict) -> str:
    """URL de ficha descargable: la guardada o la que traiga ya Novedades tras emitirse."""
    candidatas = [row.get("url") or ""]
    items = novedades_mod.novedades(-3, 3, 0) or []
    hoy = _hoy()
    for n in items:
        if (n.plataforma == row["platform"] and clave(n.serie) == row["title_key"]
                and n.fecha <= hoy and n.url):
            candidatas.append(n.url)
    for url in candidatas:
        if not url or "?s=" in url:  # búsqueda de Mitele: no es una ficha
            continue
        if router.detect(url).platform == row["platform"]:
            return url
    return ""


def _objetivo_serie(sid: int, row: dict) -> list[int]:
    """Capítulos a encolar para una emisión programada de una serie."""
    eps = db.q("SELECT id, season, number, air_date, got, status FROM episodes"
               " WHERE series_id=? ORDER BY season DESC, number DESC", (sid,))
    libres = [e for e in eps if not e["got"] and e["status"] in ("new", "error")]
    if row["season"] and row["number"]:
        return [e["id"] for e in libres
                if e["season"] == row["season"] and e["number"] == row["number"]]
    hoy = _hoy()
    por_fecha = [e["id"] for e in libres
                 if e["air_date"] and row["air_date"] <= e["air_date"][:10] <= hoy]
    if por_fecha:
        return por_fecha
    if not any(e["air_date"] for e in eps) and libres:
        return [libres[0]["id"]]  # la ficha no trae fechas: el más reciente
    return []


async def _procesar_episodios(hoy: str) -> int:
    rows = db.q(
        "SELECT id, series_id, status FROM episodes WHERE want=1 AND got=0"
        " AND status NOT IN ('done','skipped') AND (air_date IS NULL OR air_date <= ?)",
        (hoy,))
    refrescadas: set[int] = set()
    n = 0
    for r in rows:
        if r["series_id"] not in refrescadas:
            refrescadas.add(r["series_id"])
            try:
                await service.refresh_series(r["series_id"])
            except Exception as exc:  # noqa: BLE001 - se reintenta en la siguiente pasada
                db.log(f"Programado: no se pudo comprobar la serie {r['series_id']}: {exc}", "warn")
        ep = db.one("SELECT status FROM episodes WHERE id=?", (r["id"],)) or {}
        if ep.get("status") in ("queued", "downloading") or service.enqueue_episode(r["id"]):
            db.x("UPDATE episodes SET want=0 WHERE id=?", (r["id"],))
            n += 1
    return n


async def _procesar_novedades(hoy: str) -> int:
    rows = db.q("SELECT * FROM scheduled WHERE status='pending' AND air_date <= ?", (hoy,))
    n = 0
    for row in rows:
        sid = row["series_id"]
        if sid and not db.one("SELECT id FROM series WHERE id=?", (sid,)):
            sid = None
        if not sid:
            serie = db.one("SELECT id FROM series WHERE platform_key=? AND lower(title)=lower(?)",
                           (row["platform"], row["title"]))
            sid = serie["id"] if serie else None
        detalle = ""
        try:
            if sid:
                await service.refresh_series(sid)
            else:
                url = await asyncio.to_thread(_url_resoluble, row)
                if url:
                    res = await service.add_series(row["platform"], url)
                    sid = res["series_id"]
                else:
                    detalle = "Emitido, pero aún sin enlace descargable"
        except plugins.PluginError as exc:
            detalle = str(exc)[:200]
        except Exception as exc:  # noqa: BLE001 - se reintenta en la siguiente pasada
            detalle = f"Error: {exc}"[:200]

        encolados = 0
        if sid:
            if row["tipo"] == "pelicula":
                encolados = service.enqueue_series(sid)
            else:
                encolados = sum(1 for eid in _objetivo_serie(sid, row)
                                if service.enqueue_episode(eid))
            if not encolados:
                detalle = detalle or "En biblioteca, esperando a que aparezca el capítulo"

        caduca = (dt.date.fromisoformat(hoy) - dt.date.fromisoformat(row["air_date"])).days > EXPIRA_DIAS
        if encolados:
            estado, detalle = "done", f"{encolados} a la cola"
            db.log(f"Programado: {row['title']} → {encolados} a la cola", "ok",
                   f"/series/{sid}")
            n += encolados
        elif caduca:
            estado = "expired"
            db.log(f"Programado caducado: {row['title']} ({detalle})", "warn", "/queue")
        else:
            estado = "pending"
        db.x("UPDATE scheduled SET status=?, detail=?, series_id=?, last_try=? WHERE id=?",
             (estado, detalle, sid, db.now(), row["id"]))
    return n


async def procesar() -> int:
    """Encola lo programado cuya fecha ya llegó. Devuelve cuántos capítulos encoló."""
    if db.auto_mode() != "play":
        return 0
    hoy = _hoy()
    n = await _procesar_episodios(hoy)
    n += await _procesar_novedades(hoy)
    return n
