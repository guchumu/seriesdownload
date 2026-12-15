from __future__ import annotations

from . import db, notify, plugins
from .downloader import downloader, human_size


def get_series(series_id: int) -> dict | None:
    return db.one(
        "SELECT s.*, p.name AS platform_name, p.kind AS platform_kind, p.plugin AS platform_plugin"
        " FROM series s JOIN platforms p ON p.key = s.platform_key WHERE s.id=?",
        (series_id,),
    )


def list_series(only_monitored: bool = False) -> list[dict]:
    where = "WHERE s.monitored=1" if only_monitored else ""
    rows = db.q(
        "SELECT s.*, p.name AS platform_name, p.kind AS platform_kind,"
        " (SELECT COUNT(*) FROM episodes e WHERE e.series_id=s.id) AS total,"
        " (SELECT COUNT(*) FROM episodes e WHERE e.series_id=s.id AND e.status='done') AS done,"
        " (SELECT COUNT(*) FROM episodes e WHERE e.series_id=s.id AND e.status IN ('new','error')) AS pending,"
        " (SELECT COUNT(*) FROM episodes e WHERE e.series_id=s.id AND e.status='tracked') AS tracked,"
        " (SELECT COUNT(*) FROM episodes e WHERE e.series_id=s.id AND e.got=0 AND e.status!='skipped'"
        "  AND (e.air_date IS NULL OR e.air_date <= date('now'))) AS sin_bajar"
        f" FROM series s JOIN platforms p ON p.key=s.platform_key {where}"
        " ORDER BY s.added_at DESC"
    )
    return rows


def episodes_of(series_id: int) -> list[dict]:
    return db.q(
        "SELECT e.*, j.id AS job_id, j.status AS job_status, j.progress AS job_progress,"
        " j.error AS job_error FROM episodes e LEFT JOIN jobs j ON j.episode_id=e.id"
        " WHERE e.series_id=? ORDER BY e.season DESC, e.number DESC",
        (series_id,),
    )


def _remap_by_external_id(series_id: int, infos) -> None:
    """Si la plataforma renumera (p.ej. temporadas por año), mueve cada fila a su nuevo
    hueco según external_id para que estado, descarga y cola sigan al capítulo correcto."""
    destino = {ep.external_id: (ep.season, ep.number) for ep in infos if ep.external_id}
    if not destino:
        return
    rows = db.q("SELECT id, season, number, external_id, status, got FROM episodes"
                " WHERE series_id=? ORDER BY id", (series_id,))

    def libre_de_estado(r: dict) -> bool:
        return not r["got"] and r["status"] in ("new", "tracked", "error", "skipped")

    # Un reescaneo antiguo que solo casaba por hueco pudo dejar el mismo capítulo en dos
    # filas (la vieja en el hueco equivocado y otra nueva en el bueno). Se queda una: la
    # que tenga algo bajado o en cola y, a igualdad, la que ya está en su sitio.
    por_eid: dict[str, list[dict]] = {}
    for r in rows:
        eid = r["external_id"] or ""
        if eid in destino:
            por_eid.setdefault(eid, []).append(r)
    duplicados: set[int] = set()
    elegidas: list[dict] = []
    for eid, grupo in por_eid.items():
        grupo.sort(key=lambda r: (libre_de_estado(r),
                                  (r["season"], r["number"]) != destino[eid]))
        elegidas.append(grupo[0])
        duplicados.update(r["id"] for r in grupo[1:] if libre_de_estado(r))
    rows = [r for r in rows if r["id"] not in duplicados]

    por_hueco = {(r["season"], r["number"]): r for r in rows}
    movers: dict[int, tuple[int, int]] = {}
    for r in elegidas:
        hueco = destino[r["external_id"]]
        if (r["season"], r["number"]) != hueco:
            movers[r["id"]] = hueco
    for rid in duplicados:
        db.x("DELETE FROM episodes WHERE id=?", (rid,))
    if duplicados:
        db.log(f"Serie {series_id}: {len(duplicados)} capítulos duplicados eliminados", "info",
               f"/series/{series_id}")
    if not movers:
        return

    # El hueco destino puede estar ocupado por un capítulo que ya no lista la plataforma:
    # se borra si no tiene nada bajado ni en cola; si no, ese capítulo no se mueve.
    borrar: set[int] = set()
    cambiado = True
    while cambiado:
        cambiado = False
        borrar.clear()
        for rid, hueco in list(movers.items()):
            ocupante = por_hueco.get(hueco)
            if not ocupante or ocupante["id"] in movers:
                continue
            if libre_de_estado(ocupante) and (ocupante["external_id"] or "") not in destino:
                borrar.add(ocupante["id"])
            else:
                del movers[rid]
                cambiado = True

    for rid in borrar:
        db.x("DELETE FROM episodes WHERE id=?", (rid,))
    for rid in movers:
        db.x("UPDATE episodes SET season=?, number=0 WHERE id=?", (-rid, rid))
    for rid, (season, number) in movers.items():
        db.x("UPDATE episodes SET season=?, number=?, updated_at=? WHERE id=?",
             (season, number, db.now(), rid))
    db.log(f"Serie {series_id}: {len(movers)} capítulos renumerados por la plataforma", "info",
           f"/series/{series_id}")


def upsert_episodes(series_id: int, infos, track: bool) -> list:
    infos = list(infos)
    _remap_by_external_id(series_id, infos)
    new = []
    for ep in infos:
        row = db.one(
            "SELECT id FROM episodes WHERE series_id=? AND season=? AND number=?",
            (series_id, ep.season, ep.number),
        )
        if row:
            db.x(
                "UPDATE episodes SET title=?, air_date=?, external_id=?, url=?, updated_at=?"
                " WHERE id=?",
                (ep.title, ep.air_date or None, ep.external_id, ep.url, db.now(), row["id"]),
            )
        else:
            db.x(
                "INSERT INTO episodes(series_id,season,number,title,air_date,external_id,url,status,updated_at)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (series_id, ep.season, ep.number, ep.title, ep.air_date or None,
                 ep.external_id, ep.url, "tracked" if track else "new", db.now()),
            )
            new.append(ep)
    return new


def enqueue_episode(episode_id: int) -> bool:
    ep = db.one("SELECT * FROM episodes WHERE id=?", (episode_id,))
    if not ep or ep["status"] == "done":
        return False
    series = db.one("SELECT * FROM series WHERE id=?", (ep["series_id"],))
    platform = db.one("SELECT * FROM platforms WHERE key=?", (series["platform_key"],)) if series else None
    if not platform or platform["kind"] != "download":
        return False
    if ep["season"] < int(series["season_from"] or 1):
        return False
    db.x(
        "INSERT INTO jobs(episode_id,status,progress,created_at,position)"
        f" VALUES (?, 'pending', 0, ?, ({db.NEXT_POSITION}))"
        " ON CONFLICT(episode_id) DO UPDATE SET status='pending', progress=0, error=NULL,"
        " started_at=NULL, finished_at=NULL,"
        " position=CASE WHEN jobs.status='pending' THEN jobs.position ELSE excluded.position END",
        (episode_id, db.now()),
    )
    job = db.one("SELECT id FROM jobs WHERE episode_id=?", (episode_id,))
    if job:
        downloader.cancelled.discard(job["id"])
    db.x("UPDATE episodes SET status='queued', updated_at=? WHERE id=?", (db.now(), episode_id))
    return True


def enqueue_series(series_id: int) -> int:
    series = db.one("SELECT * FROM series WHERE id=?", (series_id,))
    if not series:
        return 0
    rows = db.q(
        "SELECT id FROM episodes WHERE series_id=? AND status IN ('new','error')"
        " AND IFNULL(got,0)=0 AND season>=? ORDER BY season, number",
        (series_id, int(series["season_from"] or 1)),
    )
    return sum(1 for r in rows if enqueue_episode(r["id"]))


def season_groups(episodes: list[dict]) -> list[dict]:
    """Agrupa capítulos por temporada (más nueva arriba) y marca completas."""
    from itertools import groupby

    # Temporada más alta arriba (la 1 abajo) y, dentro, el capítulo más alto primero.
    ordenados = sorted(
        episodes,
        key=lambda e: (int(e["season"] or 0), int(e["number"] or 0)),
        reverse=True,
    )
    grupos: list[dict] = []
    for season, items_iter in groupby(ordenados, key=lambda e: int(e["season"] or 0)):
        items = list(items_iter)
        completa = all(
            bool(e.get("got")) or e.get("status") in ("done", "skipped")
            for e in items
        )
        bajados = sum(1 for e in items if e.get("got") or e.get("status") == "done")
        grupos.append({
            "season": season,
            "items": items,
            "completa": completa,
            "bajados": bajados,
            "total": len(items),
        })
    # Abrir la temporada más nueva incompleta (la primera no completa de la lista).
    abierta = None
    for g in grupos:
        if not g["completa"]:
            abierta = g["season"]
            break
    if abierta is None and grupos:
        abierta = grupos[0]["season"]
    for g in grupos:
        g["abierta"] = g["season"] == abierta
    return grupos


async def add_series(platform_key: str, url: str) -> dict:
    platform = db.one("SELECT * FROM platforms WHERE key=?", (platform_key,))
    if not platform:
        raise plugins.PluginError("Plataforma desconocida.")
    plugin = plugins.get(platform)
    info = await plugin.browse(url)
    existing = db.one(
        "SELECT * FROM series WHERE platform_key=? AND external_id=?",
        (platform_key, info.external_id),
    )
    st = db.settings()
    if existing:
        series_id = existing["id"]
        db.x(
            "UPDATE series SET title=?, url=?, poster=?, year=?, description=? WHERE id=?",
            (info.title, info.url, info.poster, info.year, info.description, series_id),
        )
        created = False
    else:
        series_id = db.x(
            "INSERT INTO series(platform_key,external_id,title,url,poster,year,description,"
            "quality,audio,subs,season_from,monitored,added_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,1,?)",
            (
                platform_key, info.external_id, info.title, info.url, info.poster,
                info.year, info.description, int(st.get("quality", "720")),
                st.get("audio", "es"), st.get("subs", "es"), 1, db.now(),
            ),
        )
        created = True

    nuevos = upsert_episodes(series_id, info.episodes, track=(platform["kind"] != "download"))
    new = len(nuevos)
    db.log(
        f"Añadida {info.title} ({platform['name']}) con {len(info.episodes)} capitulos",
        "ok",
        f"/series/{series_id}",
    )
    # Al dar de alta no se encola nada: el catalogo puede ser enorme.
    # Las descargas arrancan con "Descargar pendientes" o cuando el cron
    # detecte capitulos nuevos en las siguientes pasadas.
    return {"series_id": series_id, "created": created, "new": new, "series": info}


async def refresh_series(series_id: int) -> dict:
    series = get_series(series_id)
    if not series:
        raise plugins.PluginError("Serie no encontrada.")
    platform = db.one("SELECT * FROM platforms WHERE key=?", (series["platform_key"],))
    plugin = plugins.get(platform)
    infos = await plugin.refresh(series)
    nuevos = upsert_episodes(series_id, infos, track=(platform["kind"] != "download"))
    new = len(nuevos)
    db.x("UPDATE series SET last_check=? WHERE id=?", (db.now(), series_id))
    queued = 0
    mode = db.auto_mode()
    serie_activa = series_auto_on(series)
    if (platform["kind"] == "download" and serie_activa and mode == "play"
            and db.settings().get("auto_download", "0") == "1"):
        queued = enqueue_series(series_id)
    if new:
        db.log(
            f"{new} capitulo(s) nuevo(s) en {series['title']}",
            "new",
            f"/series/{series_id}",
        )
        nuevos.sort(key=lambda e: (e.season, e.number))
        detalle = "\n".join(
            f"  T{e.season:02d}E{e.number:02d}  {e.title}" for e in nuevos[:8]
        )
        msg = (
            f"Nuevos capitulos: {series['title']} ({platform['name']})\n{detalle}"
            + (f"\n  ... y {new - 8} mas" if new > 8 else "")
        )
        if queued:
            msg += f"\nEncolados para descarga: {queued}"
        elif mode != "play":
            msg += f"\nAuto {AUTO_LABELS[mode]}: no se encola nada."
        elif platform["kind"] == "download" and not serie_activa:
            msg += "\nAuto pausada en esta serie: no se encola (usa Bajar en la ficha)."
        if notify.configured():
            await notify.send(msg)
    return {"new": new, "queued": queued, "total": len(infos), "auto_on": serie_activa}


AUTO_LABELS = {"play": "activo", "pause": "pausado", "stop": "parado"}


def series_auto_on(series: dict) -> bool:
    """Auto-descarga por serie: la columna `monitored` (1 = Auto activo, 0 = pausada).

    Pausada sigue refrescando la lista de capítulos pero nunca encola sola;
    Bajar / Descargar pendientes a mano siguen funcionando.
    """
    return bool(series.get("monitored"))


def set_series_auto(series_id: int, on: bool) -> dict | None:
    series = get_series(series_id)
    if not series:
        return None
    db.x("UPDATE series SET monitored=? WHERE id=?", (1 if on else 0, series_id))
    db.log(f"Auto {'activo' if on else 'pausada'}: {series['title']}", "info",
           f"/series/{series_id}")
    return {**series, "monitored": 1 if on else 0}


def series_to_scan() -> list[int]:
    """Series que repasa «Comprobar todo»: todas las de descarga (las pausadas solo
    refrescan capítulos) y las de solo aviso que sigan activas."""
    return [r["id"] for r in db.q(
        "SELECT s.id FROM series s JOIN platforms p ON p.key=s.platform_key"
        " WHERE p.kind='download' OR s.monitored=1 ORDER BY s.id")]


def auto_status() -> dict:
    st = db.settings()
    mode = db.auto_mode()
    counts = db.one(
        "SELECT (SELECT COUNT(*) FROM jobs WHERE status='pending') AS pending,"
        " (SELECT COUNT(*) FROM jobs WHERE status='running') AS running"
    ) or {}
    return {
        "mode": mode,
        "label": AUTO_LABELS[mode],
        "auto_download": st.get("auto_download", "0") == "1",
        "pending": counts.get("pending") or 0,
        "running": counts.get("running") or 0,
        "queue_paused": db.queue_paused(),
    }


def pause_queue() -> str:
    """Pausa la cola (no empieza nada) y el Auto (no encola nada nuevo)."""
    db.set_setting("queue_paused", "1")
    extra = ""
    if db.auto_mode() == "play":
        db.set_setting("auto_mode", "pause")
        extra = " Auto pasa a Pausa: no se escanea ni encola nada nuevo."
    resumen = "Cola pausada: no empieza ninguna descarga nueva; las en curso terminan." + extra
    db.log(resumen, "warn")
    return resumen


def resume_queue() -> str:
    db.set_setting("queue_paused", "0")
    extra = ""
    if db.auto_mode() == "stop":
        # Parar bloquea la cola: se pasa a Pausa para que lo encolado descargue.
        db.set_setting("auto_mode", "pause")
        extra = " Auto pasa de Parado a Pausa (no encola solo)."
    elif db.auto_mode() == "pause":
        extra = " Auto sigue en Pausa: no se encola nada nuevo solo (actívalo en Biblioteca)."
    resumen = "Cola reanudada: los pendientes empiezan a descargar." + extra
    db.log(resumen, "info")
    return resumen


def cancel_queue(running: bool) -> str:
    pend, run, freed = downloader.cancel_all(
        running=running, reason="Cancelado desde la cola")
    resumen = f"{pend} pendiente(s) cancelados"
    if running:
        resumen += f" y {run} en curso cortados"
    if freed:
        resumen += f"; liberados {human_size(freed)} de descargas a medias"
    resumen += "."
    if db.auto_mode() == "play" and db.settings().get("auto_download", "0") == "1":
        resumen += " Ojo: Auto sigue activo y el próximo escaneo puede encolar más (usa Pausar cola)."
    db.log(resumen, "warn")
    return resumen


def set_auto_mode(mode: str) -> str:
    """Cambia el modo automático y devuelve un resumen para la UI."""
    if mode not in db.AUTO_MODES:
        raise ValueError(mode)
    st = db.settings()
    previo = db.auto_mode()
    if mode == "stop":
        if previo != "stop":
            db.set_setting("auto_download_prev", st.get("auto_download", "0"))
        db.set_setting("auto_download", "0")
        db.set_setting("auto_mode", "stop")
        pend, run, _freed = downloader.cancel_all(running=True)
        resumen = (f"Auto parado: {pend} pendiente(s) y {run} en curso cancelados; "
                   f"descarga automática desactivada.")
        db.log(resumen, "warn")
        return resumen
    prev = st.get("auto_download_prev") or ""
    if mode == "play" and prev in ("0", "1"):
        db.set_setting("auto_download", prev)
        db.set_setting("auto_download_prev", "")
    db.set_setting("auto_mode", mode)
    if mode == "pause":
        resumen = "Auto pausado: sin escaneos ni encolados automáticos; la cola actual termina."
        if db.queue_paused():
            resumen = "Auto pausado: sin escaneos ni encolados automáticos; la cola sigue pausada."
    else:
        # Activo = todo en marcha: también la cola.
        db.set_setting("queue_paused", "0")
        auto = db.settings().get("auto_download", "0") == "1"
        resumen = ("Auto activo: escaneo programado " +
                   ("y descarga automática de capítulos nuevos." if auto
                    else "sin descarga automática (actívala en Ajustes)."))
    db.log(resumen, "info")
    return resumen


def aired_pending(limit: int = 1000) -> list[dict]:
    return db.q(
        "SELECT e.*, s.title AS series_title, s.id AS series_id, p.name AS platform_name,"
        " p.kind AS platform_kind"
        " FROM episodes e JOIN series s ON s.id=e.series_id JOIN platforms p ON p.key=s.platform_key"
        " WHERE e.got=0 AND e.status!='skipped'"
        " AND (e.air_date IS NULL OR e.air_date <= date('now'))"
        " ORDER BY s.title, e.season, e.number LIMIT ?",
        (limit,),
    )


def stats() -> dict:
    s = db.one(
        "SELECT (SELECT COUNT(*) FROM series) AS series,"
        " (SELECT COUNT(*) FROM series WHERE monitored=1) AS monitored,"
        " (SELECT COUNT(*) FROM episodes WHERE status='done') AS done,"
        " (SELECT COUNT(*) FROM episodes WHERE got=0 AND status!='skipped'"
        "  AND (air_date IS NULL OR air_date <= date('now'))) AS aired_pending,"
        " (SELECT COUNT(*) FROM episodes WHERE status IN ('new','queued','downloading')) AS pending,"
        " (SELECT COUNT(*) FROM jobs WHERE status='running') AS running,"
        " (SELECT COUNT(*) FROM jobs WHERE status='pending') AS queued,"
        " (SELECT COUNT(*) FROM jobs WHERE status='error') AS errors"
    )
    return s or {}


def queue(per_status: int = -1) -> list[dict]:
    """Trabajos en curso, pendientes y con error (como mucho `per_status` de cada).

    Sin el log y con el error recortado: la cola se sondea cada 2 s y con miles de
    pendientes la respuesta pasaba de 1 MB.
    """
    return db.q(
        "SELECT * FROM ("
        " SELECT j.id, j.episode_id, j.status, j.progress, j.speed, j.eta,"
        " substr(coalesce(j.error,''),1,300) AS error, j.created_at, j.started_at, j.finished_at,"
        " e.season, e.number, e.title AS episode_title, s.title AS series_title,"
        " s.id AS series_id, p.name AS platform_name,"
        " ROW_NUMBER() OVER (PARTITION BY j.status ORDER BY j.position, j.id) AS rn"
        " FROM jobs j JOIN episodes e ON e.id=j.episode_id JOIN series s ON s.id=e.series_id"
        " JOIN platforms p ON p.key=s.platform_key"
        " WHERE j.status IN ('pending','running','error'))"
        " WHERE ? < 0 OR rn <= ?"
        " ORDER BY CASE status WHEN 'running' THEN 0 WHEN 'pending' THEN 1 ELSE 2 END, rn",
        (per_status, per_status),
    )


def recent_events(limit: int = 12) -> list[dict]:
    return db.q("SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,))
