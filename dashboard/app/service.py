from __future__ import annotations

import re
from collections import Counter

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


_YEAR_RE = re.compile(r"\b(19[5-9]\d|20\d\d)\b")
_EP_NUM_RE = re.compile(r"(?:Cap[ií]tulo\s+|Programa\s+|\bP)(\d+)\b", re.I)
_LIBRE = ("new", "tracked", "error", "skipped")


def _year_of(title: str | None) -> int | None:
    m = _YEAR_RE.search(title or "")
    return int(m.group(1)) if m else None


def _title_key(title: str | None) -> str:
    return " ".join((title or "").lower().split())


def _url_key(url: str | None) -> str:
    return (url or "").split("?", 1)[0].split("#", 1)[0].rstrip("/").lower()


def _otro_capitulo(row: dict, ep) -> bool:
    """La fila guardada es otro capítulo distinto de `ep` (otro id, o sin id y otra URL)."""
    if row["external_id"] and ep.external_id:
        return row["external_id"] != ep.external_id
    return bool(_url_key(row["url"]) and _url_key(ep.url)
                and _url_key(row["url"]) != _url_key(ep.url))


def _year_seasons(pares) -> dict[int, int]:
    """{año: temporada} cuando las temporadas van por año («La Voz 2019» … «La Voz 2026»):
    cada temporada tiene un año mayoritario en sus títulos y ninguno se repite."""
    total: Counter = Counter()
    anios: dict[int, Counter] = {}
    for season, title in pares:
        total[season] += 1
        y = _year_of(title)
        if y:
            anios.setdefault(season, Counter())[y] += 1
    out: dict[int, int] = {}
    for season, n in total.items():
        if season not in anios:
            return {}
        year, veces = anios[season].most_common(1)[0]
        if veces * 2 < n or year in out:
            return {}
        out[year] = season
    return out if len(out) >= 2 else {}


def _con_estado(r: dict) -> bool:
    """Bajado, con fichero o en la cola: no se borra nunca."""
    return (bool(r["got"]) or bool(r["file"]) or r["status"] not in _LIBRE
            or r["job_status"] in ("pending", "running"))


def reconcile_episodes(series_id: int, infos, completa: bool) -> dict:
    """Coloca cada capítulo en el hueco (temporada, número) que dice la lista fresca de la
    plataforma, casando por external_id y nunca por el hueco que tuviera guardado.

    - Mismo external_id en varias filas: se queda la mejor (bajada > en cola > en su sitio)
      y hereda la cola de las demás, que se borran aunque estuvieran en cola.
    - Fila sin external_id conocido pero con la misma URL o el mismo título que un capítulo
      sin fila: se adopta (fila antigua sin id, o la plataforma cambió el id).
    - completa=True (la plataforma lista todo): lo que ya no sale se borra si no tiene nada
      bajado ni en cola; si lo tiene y su título lleva el año de una temporada por años,
      va a esa temporada.
    """
    stats = {"duplicados": 0, "huerfanos": 0, "movidos": 0}
    infos = list(infos)
    destino: dict[str, tuple[int, int]] = {}
    usados: set[tuple[int, int]] = set()
    for ep in infos:
        hueco = (ep.season, ep.number)
        if ep.external_id and ep.external_id not in destino and hueco not in usados:
            destino[ep.external_id] = hueco
            usados.add(hueco)
    if not destino:
        return stats
    veces_titulo = Counter(_title_key(ep.title) for ep in infos)
    titulo_eid = {_title_key(ep.title): ep.external_id for ep in infos
                  if ep.external_id in destino and _title_key(ep.title)
                  and veces_titulo[_title_key(ep.title)] == 1}
    veces_url = Counter(_url_key(ep.url) for ep in infos)
    url_eid = {_url_key(ep.url): ep.external_id for ep in infos
               if ep.external_id in destino and _url_key(ep.url)
               and veces_url[_url_key(ep.url)] == 1}
    temporadas = {s for s, _ in destino.values()}
    por_anio = _year_seasons((ep.season, ep.title) for ep in infos) if completa else {}

    with db.conn() as c:
        rows = [dict(r) for r in c.execute(
            "SELECT e.id, e.season, e.number, e.title, e.external_id, e.url, e.status, e.got,"
            " e.file, j.status AS job_status FROM episodes e LEFT JOIN jobs j ON j.episode_id=e.id"
            " WHERE e.series_id=? ORDER BY e.id", (series_id,))]
        actual = {r["id"]: (r["season"], r["number"]) for r in rows}

        grupos: dict[str, list[dict]] = {}
        for r in rows:
            if (r["external_id"] or "") in destino:
                grupos.setdefault(r["external_id"], []).append(r)
        huerfanos = [r for r in rows if (r["external_id"] or "") not in destino]
        eid_de_hueco = {h: eid for eid, h in destino.items()}
        for r in sorted(huerfanos, key=lambda r: (not _con_estado(r), r["id"])):
            eid = url_eid.get(_url_key(r["url"])) or titulo_eid.get(_title_key(r["title"]))
            m = _EP_NUM_RE.search(r["title"] or "")
            if not eid and m and _year_of(r["title"]) in por_anio:
                eid = eid_de_hueco.get((por_anio[_year_of(r["title"])], int(m.group(1))))
            if eid and eid not in grupos:
                c.execute("UPDATE episodes SET external_id=? WHERE id=?", (eid, r["id"]))
                r["external_id"] = eid
                grupos[eid] = [r]
        huerfanos = [r for r in huerfanos if (r["external_id"] or "") not in destino]

        def puntos(r: dict, hueco: tuple[int, int]) -> tuple:
            return (r["job_status"] == "running",
                    bool(r["got"]) or r["status"] == "done",
                    bool(r["file"]),
                    r["job_status"] == "pending" or r["status"] in ("queued", "downloading"),
                    r["status"] == "skipped",
                    (r["season"], r["number"]) == hueco,
                    -r["id"])

        # Una fila bajándose ahora mismo no se toca: el descargador ya leyó su hueco.
        final: dict[int, tuple[int, int]] = {}
        for eid, grupo in grupos.items():
            hueco = destino[eid]
            grupo.sort(key=lambda r: puntos(r, hueco), reverse=True)
            buena = grupo[0]
            final[buena["id"]] = actual[buena["id"]] if buena["job_status"] == "running" else hueco
            for r in grupo[1:]:
                if r["job_status"] == "running":
                    final[r["id"]] = actual[r["id"]]
                    continue
                if r["job_status"] and not buena["job_status"]:
                    c.execute("UPDATE jobs SET episode_id=? WHERE episode_id=?",
                              (buena["id"], r["id"]))
                    buena["job_status"] = r["job_status"]
                    if buena["status"] in _LIBRE and r["status"] not in _LIBRE:
                        c.execute("UPDATE episodes SET status=? WHERE id=?",
                                  (r["status"], buena["id"]))
                        buena["status"] = r["status"]
                c.execute("DELETE FROM jobs WHERE episode_id=?", (r["id"],))
                c.execute("DELETE FROM episodes WHERE id=?", (r["id"],))
                stats["duplicados"] += 1

        reservados = set(final.values())
        ocupados = reservados | set(destino.values())
        for r in huerfanos:
            s, n = actual[r["id"]]
            if not _con_estado(r) and (completa and s in temporadas
                                       or not completa and (s, n) in reservados):
                c.execute("DELETE FROM jobs WHERE episode_id=?", (r["id"],))
                c.execute("DELETE FROM episodes WHERE id=?", (r["id"],))
                stats["huerfanos"] += 1
                continue
            if completa and r["job_status"] != "running":
                s = por_anio.get(_year_of(r["title"]), s)
                if (s, n) in ocupados:
                    n = max((m for t, m in ocupados if t == s), default=0) + 1
            final[r["id"]] = (s, n)
            ocupados.add((s, n))

        # Si dos filas acaban en el mismo hueco (un capítulo bajándose ahora mismo, o uno
        # con estado que no se puede reubicar), las que se movían se quedan donde estaban.
        while True:
            cuenta = Counter(final.values())
            choques = [rid for rid, h in final.items()
                       if cuenta[h] > 1 and h != actual[rid]]
            if not choques:
                break
            for rid in choques:
                final[rid] = actual[rid]

        mover = {rid: h for rid, h in final.items() if h != actual[rid]}
        for rid in mover:
            c.execute("UPDATE episodes SET season=?, number=0 WHERE id=?", (-rid, rid))
        for rid, (season, number) in mover.items():
            c.execute("UPDATE episodes SET season=?, number=?, updated_at=? WHERE id=?",
                      (season, number, db.now(), rid))
        stats["movidos"] = len(mover)

    partes = [f"{stats['duplicados']} duplicados eliminados" if stats["duplicados"] else "",
              f"{stats['huerfanos']} que ya no lista la plataforma eliminados"
              if stats["huerfanos"] else "",
              f"{stats['movidos']} recolocados en su temporada" if stats["movidos"] else ""]
    if any(partes):
        db.log(f"Serie {series_id}: " + ", ".join(p for p in partes if p), "info",
               f"/series/{series_id}")
    return stats


def upsert_episodes(series_id: int, infos, track: bool, completa: bool = False) -> list:
    infos = list(infos)
    reconcile_episodes(series_id, infos, completa)
    new = []
    for ep in infos:
        row = None
        if ep.external_id:
            row = db.one("SELECT id FROM episodes WHERE series_id=? AND external_id=?"
                         " ORDER BY id LIMIT 1", (series_id, ep.external_id))
        elif _url_key(ep.url):
            row = next((r for r in db.q(
                "SELECT id, url FROM episodes WHERE series_id=? AND IFNULL(external_id,'')=''"
                " ORDER BY id", (series_id,)) if _url_key(r["url"]) == _url_key(ep.url)), None)
        if not row:
            row = db.one(
                "SELECT e.id, e.external_id, e.url, e.status, e.got, e.file,"
                " j.status AS job_status FROM episodes e LEFT JOIN jobs j ON j.episode_id=e.id"
                " WHERE e.series_id=? AND e.season=? AND e.number=?",
                (series_id, ep.season, ep.number),
            )
            # Hueco ocupado por otro capítulo (bajándose ahora, o con algo bajado/en cola):
            # ponerle este id y esta URL haría que esa fila descargase otro capítulo.
            if row and _otro_capitulo(row, ep) and (completa or _con_estado(row)):
                continue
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

    nuevos = upsert_episodes(series_id, info.episodes, track=(platform["kind"] != "download"),
                             completa=plugin.full_listing)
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
    nuevos = upsert_episodes(series_id, infos, track=(platform["kind"] != "download"),
                             completa=plugin.full_listing)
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


def _infos_from_titles(series_id: int) -> list:
    """Sin plataforma: reconstruye los huecos desde lo guardado. Si casi todos los títulos
    llevan año, el más viejo es la T1; el número sale de «P12» / «Capítulo 12»."""
    rows = db.q("SELECT id, season, number, title, external_id FROM episodes"
                " WHERE series_id=? AND IFNULL(external_id,'')!='' ORDER BY id", (series_id,))
    anios = sorted({y for y in (_year_of(r["title"]) for r in rows) if y})
    con_anio = sum(1 for r in rows if _year_of(r["title"]))
    por_anio = ({y: i for i, y in enumerate(anios, start=1)}
                if len(anios) >= 2 and con_anio * 10 >= len(rows) * 8 else {})
    infos, vistos, usados = [], set(), set()
    for r in rows:
        if r["external_id"] in vistos:
            continue
        vistos.add(r["external_id"])
        season = por_anio.get(_year_of(r["title"]), r["season"])
        m = _EP_NUM_RE.search(r["title"] or "")
        number = int(m.group(1)) if m and por_anio else r["number"]
        if (season, number) in usados:
            number = max(n for s, n in usados if s == season) + 1
        usados.add((season, number))
        infos.append(plugins.EpisodeInfo(season=season, number=number, title=r["title"] or "",
                                         external_id=r["external_id"]))
    return infos


async def repair_series(series_id: int) -> str:
    """«Reparar temporadas»: deja la serie exactamente como la lista ahora la plataforma
    (por external_id), borra duplicados y lo que ya no existe sin nada bajado ni en cola."""
    series = get_series(series_id)
    if not series:
        raise plugins.PluginError("Serie no encontrada.")
    platform = db.one("SELECT * FROM platforms WHERE key=?", (series["platform_key"],))
    antes = db.one("SELECT COUNT(*) AS n FROM episodes WHERE series_id=?", (series_id,))["n"]
    origen = "la plataforma"
    try:
        infos = await plugins.get(platform).refresh(series)
    except plugins.PluginError as exc:
        db.log(f"Reparar {series['title']}: sin plataforma ({exc}); se usan los títulos", "warn",
               f"/series/{series_id}")
        infos = []
    if infos:
        st = reconcile_episodes(series_id, infos, completa=True)
        upsert_episodes(series_id, infos, track=(platform["kind"] != "download"), completa=True)
        db.x("UPDATE series SET last_check=? WHERE id=?", (db.now(), series_id))
    else:
        origen = "los títulos guardados"
        st = reconcile_episodes(series_id, _infos_from_titles(series_id), completa=False)
    despues = db.one("SELECT COUNT(*) AS n FROM episodes WHERE series_id=?", (series_id,))["n"]
    temps = db.q("SELECT season, COUNT(*) AS n FROM episodes WHERE series_id=?"
                 " GROUP BY season ORDER BY season", (series_id,))
    resumen = (f"Temporadas reparadas según {origen}: {antes} → {despues} capítulos"
               f" ({st['duplicados']} duplicados y {st['huerfanos']} sobrantes borrados,"
               f" {st['movidos']} recolocados). "
               + " · ".join(f"T{t['season']}: {t['n']}" for t in temps))
    db.log(f"{series['title']}: {resumen}", "ok", f"/series/{series_id}")
    return resumen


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
        " SELECT j.id, j.episode_id, j.status, j.progress, j.speed, j.eta, j.phase,"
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
