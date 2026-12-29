"""Lógica del camino alternativo: novedades, búsqueda, seguimientos y cola.

Todo se guarda en las tablas `alt_*` (ver `app/schema.sql`). Las fuentes
(`wolftorrent.py` y `hispashare.py`) solo saben leer sus webs y devolver `Item`;
aquí se normaliza, se cruza con los seguimientos y se prepara la descarga.

Clientes de descarga:
- Sin cliente: los enlaces quedan pendientes y se pueden copiar/exportar.
- Transmission: para magnet / .torrent (no entiende ed2k).
- eMule/aMule: ed2k por `amulecmd` (si está configurado) o exportando .ed2k.
"""

from __future__ import annotations

import asyncio
import json
import re
import subprocess
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

from .. import db, notify
from . import grouping, models
from . import tags as alt_tags
from .models import Item, Link, Release, SOURCE_NAMES, KIND_NAMES

ALT_DIR = db.DATA / "alt"
OUTBOX_DIR = ALT_DIR / "outbox"
NEW_WINDOW = timedelta(hours=72)
FOLLOW_MIN_MINUTES = 10
MAX_FOLLOWS_PER_PASS = 20
MAX_SERIES_FETCH_PER_FOLLOW = 4

_scan_lock = asyncio.Lock()


# ---------------------------------------------------------------------------
# Utilidades
# ---------------------------------------------------------------------------

def _now() -> str:
    return models.now_iso()


def _dt() -> datetime:
    return datetime.now(timezone.utc)


def _iso_cutoff(hours: float = 0) -> str:
    return (_dt() - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _json(value: Any, default: Any) -> Any:
    if value is None:
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def _settings() -> dict[str, str]:
    return db.settings()


def _enabled(source: str) -> bool:
    st = _settings()
    if source == "wolftorrent":
        return (st.get("alt_wolf_enabled") or "1") == "1"
    if source == "hispashare":
        return (st.get("alt_hispa_enabled") or "1") == "1"
    return False


def hispa_token() -> str:
    """Token de la API: ajuste guardado o fichero local `data/hispa_token.txt`."""
    st = _settings()
    token = (st.get("hispa_token") or "").strip()
    if token:
        return token
    path = db.DATA / "hispa_token.txt"
    try:
        return path.read_text("utf-8").strip()
    except OSError:
        return ""


def outbox_dir() -> Path:
    raw = (_settings().get("alt_export_dir") or "").strip()
    return Path(raw).expanduser() if raw else OUTBOX_DIR


def _alt_client() -> str:
    return (_settings().get("alt_client") or "").strip().lower()


def client_name() -> str:
    """Cliente de descargas configurado: '' | transmission | amule."""
    return _alt_client()


def client_label() -> str:
    return {"transmission": "Transmission", "amule": "eMule/aMule", "": "Sin cliente"}.get(
        _alt_client(), _alt_client()
    )


def _source_name(source: str) -> str:
    return SOURCE_NAMES.get(source, source or "—")


# Protocolo de descarga: WolfTorrent (y los .torrent importados) son Torrent;
# HispaShare entrega enlaces eD2k, que se usan con eMule/aMule.
_PROTOCOLS = {
    "wolftorrent": ("Torrent", "torrent"),
    "local": ("Torrent", "torrent"),
    "hispashare": ("eMule", "emule"),
}


def _protocol(source: str) -> tuple[str, str]:
    return _PROTOCOLS.get(source or "", ("—", ""))


async def _close_client(client) -> None:
    """Cierra el httpx interno si el cliente lo expone (idempotente)."""
    for name in ("close", "aclose"):
        fn = getattr(client, name, None)
        if callable(fn):
            try:
                await fn()
            except Exception:  # noqa: BLE001
                pass
            return


def _fmt_date(value: str | None) -> str:
    d = models.parse_iso(value)
    if not d:
        return ""
    return d.astimezone().strftime("%d/%m/%Y")


def _fmt_datetime(value: str | None) -> str:
    d = models.parse_iso(value)
    if not d:
        return ""
    return d.astimezone().strftime("%d/%m/%Y %H:%M")


def _source_client(source: str):
    """Instancia el cliente de una fuente. Import perezoso para no romper el arranque."""
    if source == "wolftorrent":
        from .wolftorrent import WolftorrentClient

        return WolftorrentClient()
    if source == "hispashare":
        token = hispa_token()
        if not token:
            from .hispashare import HispashareAuthError

            raise HispashareAuthError(
                "Falta el token de HispaShare. Pégalo en Ajustes → Torrents / eD2k "
                "(se obtiene en https://www.hispashare.org/token/)."
            )
        from .hispashare import HispashareClient

        return HispashareClient(token=token)
    raise ValueError(f"Fuente desconocida: {source}")


# ---------------------------------------------------------------------------
# Seguimientos (lógica de coincidencia)
# ---------------------------------------------------------------------------

def _keys_for_item(item: dict | Item) -> tuple[set[str], set[str]]:
    """Devuelve (claves exactas, claves holgadas) de un ítem o fila."""
    if isinstance(item, Item):
        base = item.base_title or item.title
        orig = item.original_title or ""
        exact = {models.title_key(base)}
        loose = {models.loose_key(base)}
        if orig:
            exact.add(models.title_key(orig))
            loose.add(models.loose_key(orig))
        exact.discard("")
        loose.discard("")
        return exact, loose
    exact = {
        (item.get("title_key") or "").strip(),
        (item.get("original_key") or "").strip(),
    }
    loose = {
        (item.get("loose_key") or "").strip(),
        models.loose_key(item.get("original_title") or ""),
    }
    exact.discard("")
    loose.discard("")
    return exact, loose


def _follow_matches(follow: dict, item: dict | Item) -> bool:
    source = (follow.get("source") or "").strip()
    item_source = item.source if isinstance(item, Item) else item.get("source", "")
    if source and source != item_source:
        return False
    exact, loose = _keys_for_item(item)
    # Los seguimientos de grupo guardan title_key = «base::grupo»; para casar
    # con la ficha usamos base_key (o el título base).
    base_key = (follow.get("base_key") or follow.get("title_key") or "").strip()
    if "::" in base_key and not follow.get("base_key"):
        base_key = base_key.split("::", 1)[0]
    fkeys = {
        base_key,
        (follow.get("original_key") or "").strip(),
    }
    fkeys.discard("")
    if fkeys & exact:
        return True
    flo = {
        (follow.get("loose_key") or "").strip(),
        models.loose_key(follow.get("base_title") or ""),
        models.loose_key(follow.get("original_key") or ""),
    }
    flo.discard("")
    return bool(flo & loose)


def _quality_ok(wanted: str | None, release_tags: Iterable[str] | str | None) -> bool:
    """Filtro Auto: etiquetas de calidad (resolución/fuente/códec)."""
    selected = alt_tags.parse_quality_string(wanted)
    if not selected:
        return True
    if release_tags is None:
        return False
    if isinstance(release_tags, str):
        tset = alt_tags.tags_for(quality=release_tags)
    else:
        tset = set(release_tags)
    return alt_tags.matches(tset, selected)


# ---------------------------------------------------------------------------
# Upsert de ítems y releases
# ---------------------------------------------------------------------------

def _choose_link(links: list[dict]) -> tuple[str, str]:
    for kind in ("magnet", "torrent", "ed2k"):
        for link in links or []:
            if link.get("type") == kind and link.get("url"):
                return kind, str(link["url"])
    return "", ""


def _queue_download(conn, item: dict, release: dict, now: str) -> int | None:
    """Inserta en la cola si ese release no está ya. Devuelve el id o None."""
    existing = conn.execute(
        "SELECT id FROM alt_downloads WHERE release_id=?", (release["id"],)
    ).fetchone()
    if existing:
        return None
    links = _json(release.get("links"), [])
    link_type, link = _choose_link(links)
    cur = conn.execute(
        """INSERT INTO alt_downloads(release_id,item_id,source,title,release_name,size_bytes,
               link_type,link,page_url,client,status,created_at,updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            release["id"], item["id"], item.get("source", ""), item.get("title", ""),
            release.get("release_name", ""), release.get("size_bytes"),
            link_type, link, release.get("url") or item.get("url") or "",
            _alt_client(), "pending", now, now,
        ),
    )
    return cur.lastrowid or None


def _process_follow_hits(conn, item_row: dict, new_releases: list[dict], now: str) -> tuple[list[int], int]:
    """Crea avisos de seguimiento para releases nuevos y auto-encola si toca."""
    if not new_releases:
        return [], 0
    auto_ids: list[int] = []
    hits = 0
    follows = [dict(r) for r in conn.execute("SELECT * FROM alt_follows WHERE active=1")]
    for f in follows:
        if not _follow_matches(f, item_row):
            continue
        # Línea base: solo avisamos de releases con fecha posterior al alta del
        # seguimiento. Así, al seguir una serie, sus capítulos antiguos (que
        # pueden aparecer ahora al pedir la ficha completa) no cuentan como
        # novedad ni se auto-encolan.
        follow_created = f.get("created_at") or ""
        is_group = (f.get("scope") or "title") == "group"
        for rel in new_releases:
            rel_date = rel.get("added_at") or ""
            if not rel_date or (follow_created and rel_date < follow_created):
                continue
            # Seguimiento de grupo: solo los releases de ESE grupo.
            if is_group and rel.get("group_key") != f.get("group_key"):
                continue
            cur = conn.execute(
                "INSERT OR IGNORE INTO alt_follow_hits(follow_id,release_id,created_at) VALUES (?,?,?)",
                (f["id"], rel["id"], now),
            )
            if not cur.rowcount:
                continue
            hits += 1
            conn.execute("UPDATE alt_follows SET last_new_at=? WHERE id=?", (now, f["id"]))
            if f.get("auto") and _quality_ok(f.get("quality"), rel.get("tags")):
                dl_id = _queue_download(conn, item_row, rel, now)
                if dl_id:
                    auto_ids.append(dl_id)
                    conn.execute(
                        "UPDATE alt_follow_hits SET auto_queued=1 WHERE follow_id=? AND release_id=?",
                        (f["id"], rel["id"]),
                    )
    return auto_ids, hits


def _upsert_items(items: Iterable[Item], now: str | None = None) -> dict:
    """Guarda ítems y releases. Devuelve estadísticas e ids en el orden de entrada."""
    now = now or _now()
    items = list(items)
    stats = {
        "items": len(items),
        "new_items": 0,
        "new_releases": 0,
        "item_ids": [],
        "new_release_ids": [],
        "auto_download_ids": [],
        "follow_hits": 0,
    }
    if not items:
        return stats

    conn = db.conn()
    try:
        with conn:
            for item in items:
                item.dedupe_releases()
                base = item.base_title or item.title
                tkey = models.title_key(base)
                lkey = models.loose_key(base)
                okey = models.title_key(item.original_title)
                item_added = models.to_iso_utc(item.added_at)
                if not item_added:
                    dates = [models.to_iso_utc(r.added_at) for r in item.releases]
                    dates = [d for d in dates if d]
                    item_added = max(dates) if dates else now
                genres = json.dumps(item.genres or [], ensure_ascii=False)
                raw = json.dumps(item.raw or {}, ensure_ascii=False)
                existing = conn.execute(
                    "SELECT * FROM alt_items WHERE source=? AND external_id=?",
                    (item.source, item.external_id),
                ).fetchone()
                if existing:
                    item_id = existing["id"]
                    old_added = existing["added_at"]
                    added = max(filter(None, [old_added, item_added]), default=item_added)
                    conn.execute(
                        """UPDATE alt_items SET kind=?, title=?, base_title=?, title_key=?, loose_key=?,
                               original_title=?, original_key=?, year=?, url=?, poster=?, synopsis=?,
                               genres=?, added_at=?, last_seen=?, raw=? WHERE id=?""",
                        (
                            item.kind, item.title, base, tkey, lkey,
                            item.original_title or None, okey or None, item.year,
                            item.url or None, item.poster or None, item.synopsis or None,
                            genres, added, now, raw, item_id,
                        ),
                    )
                else:
                    cur = conn.execute(
                        """INSERT INTO alt_items(source,external_id,kind,title,base_title,title_key,
                               loose_key,original_title,original_key,year,url,poster,synopsis,genres,
                               added_at,first_seen,last_seen,raw)
                           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (
                            item.source, item.external_id, item.kind, item.title, base, tkey,
                            lkey, item.original_title or None, okey or None, item.year,
                            item.url or None, item.poster or None, item.synopsis or None,
                            genres, item_added, now, now, raw,
                        ),
                    )
                    item_id = cur.lastrowid
                    stats["new_items"] += 1
                stats["item_ids"].append(item_id)
                item_row = {
                    "id": item_id,
                    "source": item.source,
                    "title": item.title,
                    "url": item.url,
                    "base_title": base,
                    "title_key": tkey,
                    "loose_key": lkey,
                    "original_title": item.original_title,
                    "original_key": okey,
                }
                new_rels: list[dict] = []
                for rel in item.releases:
                    if _is_aux_release(rel.release_name):
                        continue
                    links = [
                        {
                            "type": l.type,
                            "url": l.url,
                            "filename": l.filename,
                            "size": l.size,
                            "title": l.title,
                        }
                        for l in rel.links
                    ]
                    links_json = json.dumps(links, ensure_ascii=False)
                    meta_json = json.dumps(rel.meta or {}, ensure_ascii=False)
                    rel_added = models.to_iso_utc(rel.added_at) or item_added
                    ex_rel = conn.execute(
                        "SELECT id FROM alt_releases WHERE item_id=? AND release_key=?",
                        (item_id, rel.release_key),
                    ).fetchone()
                    if ex_rel:
                        rel_id = ex_rel["id"]
                        conn.execute(
                            """UPDATE alt_releases SET title=?, release_name=?, kind=?, season=?, episode=?,
                                   quality=?, size_bytes=?, added_at=COALESCE(added_at,?), url=?, links=?,
                                   meta=?, last_seen=? WHERE id=?""",
                            (
                                item.title, rel.release_name, rel.kind, rel.season, rel.episode,
                                rel.quality, rel.size_bytes, rel_added, rel.url or item.url or None,
                                links_json, meta_json, now, rel_id,
                            ),
                        )
                    else:
                        cur = conn.execute(
                            """INSERT INTO alt_releases(item_id,source,release_key,title,release_name,kind,
                                   season,episode,quality,size_bytes,added_at,url,links,meta,
                                   first_seen,last_seen,is_new)
                               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                            (
                                item_id, item.source, rel.release_key, item.title, rel.release_name,
                                rel.kind, rel.season, rel.episode, rel.quality, rel.size_bytes,
                                rel_added, rel.url or item.url or None, links_json, meta_json,
                                now, now, 1,
                            ),
                        )
                        rel_id = cur.lastrowid
                        stats["new_releases"] += 1
                        stats["new_release_ids"].append(rel_id)
                        gkey, glabel = grouping.group_for(
                            source=item.source, release_name=rel.release_name,
                            quality=rel.quality, meta=rel.meta, item_title=item.title,
                        )
                        new_rels.append(
                            {
                                "id": rel_id,
                                "release_name": rel.release_name,
                                "quality": rel.quality,
                                "kind": rel.kind,
                                "links": links_json,
                                "url": rel.url or item.url,
                                "size_bytes": rel.size_bytes,
                                "added_at": rel_added,
                                "group_key": gkey,
                                "group_label": glabel,
                                "tags": sorted(alt_tags.tags_for(
                                    source=item.source, release_name=rel.release_name,
                                    quality=rel.quality, meta=rel.meta, item_title=item.title,
                                )),
                            }
                        )
                if new_rels:
                    auto_ids, hits = _process_follow_hits(conn, item_row, new_rels, now)
                    stats["auto_download_ids"].extend(auto_ids)
                    stats["follow_hits"] += hits
    finally:
        conn.close()
    return stats


# ---------------------------------------------------------------------------
# Lectura / hidratación para las vistas
# ---------------------------------------------------------------------------

def _download_map(release_ids: list[int]) -> dict[int, dict]:
    if not release_ids:
        return {}
    placeholders = ",".join("?" * len(release_ids))
    rows = db.q(
        f"SELECT id,release_id,status,error,client,link_type,link,external_id,created_at,updated_at "
        f"FROM alt_downloads WHERE release_id IN ({placeholders})",
        release_ids,
    )
    return {r["release_id"]: r for r in rows}


def _unseen_hits_by_item(item_ids: list[int]) -> dict[int, int]:
    if not item_ids:
        return {}
    placeholders = ",".join("?" * len(item_ids))
    rows = db.q(
        f"""SELECT r.item_id AS item_id, COUNT(*) AS n
            FROM alt_follow_hits h JOIN alt_releases r ON r.id=h.release_id
            WHERE h.seen=0 AND r.item_id IN ({placeholders}) GROUP BY r.item_id""",
        item_ids,
    )
    return {r["item_id"]: r["n"] for r in rows}


def _release_view(row: dict, item: dict, downloads: dict[int, dict]) -> dict:
    r = dict(row)
    r["links"] = _json(r.get("links"), [])
    r["meta"] = _json(r.get("meta"), {})
    r["size_human"] = models.human_size(r.get("size_bytes"))
    r["added_fmt"] = _fmt_date(r.get("added_at"))
    r["added_dt"] = _fmt_datetime(r.get("added_at"))
    r["page_url"] = r.get("url") or item.get("url") or ""
    r["source"] = item["source"]
    r["source_name"] = _source_name(item["source"])
    r["protocol"], r["protocol_key"] = _protocol(item["source"])
    r["quality_label"] = r.get("quality") or r["meta"].get("release_info") or ""
    r["version_label"] = (
        r["meta"].get("quality_raw") or r["meta"].get("release_info")
        or r.get("quality") or "—"
    )
    # Etiquetas de calidad y grupo de versión (calculadas siempre, también
    # para releases antiguos que no las tuvieran guardadas).
    r["tags"] = sorted(
        alt_tags.tags_for(
            source=item["source"], release_name=r.get("release_name") or "",
            quality=r.get("quality"), meta=r["meta"], item_title=item.get("title") or "",
        )
    )
    r["group_key"], r["group_label"] = grouping.group_for(
        source=item["source"], release_name=r.get("release_name") or "",
        quality=r.get("quality"), meta=r["meta"], item_title=item.get("title") or "",
    )
    r["link_type"], r["link"] = _choose_link(r["links"])
    r["has_link"] = bool(r["link"])
    # Todos los enlaces eD2k del release (un release de HispaShare puede traer
    # vídeo + subtítulos): para copiar/pegar en eMule uno a uno o todo el lote.
    r["ed2k_links"] = [str(l["url"]) for l in r["links"]
                       if l.get("type") == "ed2k" and l.get("url")]
    r["ed2k_text"] = "\n".join(r["ed2k_links"])
    r["ed2k_count"] = len(r["ed2k_links"])
    r["can_ed2k"] = r["ed2k_count"] > 0
    if r.get("season") is not None and r.get("episode") is not None:
        r["code"] = f"{r['season']}x{int(r['episode']):02d}"
    elif r.get("episode") is not None:
        r["code"] = f"{int(r['episode']):02d}"
    else:
        r["code"] = ""
    dl = downloads.get(r["id"])
    r["download"] = dl
    if dl:
        r["queued"] = dl.get("status") not in (None, "cancelled")
        r["downloaded"] = dl.get("status") == "done"
    else:
        r["queued"] = False
        r["downloaded"] = False
    return r


def _group_releases(item: dict, releases: list[dict],
                    group_follows: dict[str, dict] | None = None) -> list[dict]:
    """Agrupa episodios por versión/calidad (el «grupo» que se puede seguir)."""
    if not releases:
        return []
    has_episodes = any(r.get("episode") is not None for r in releases)
    if not has_episodes:
        return []
    gf = group_follows or {}
    groups: dict[str, dict] = {}
    for r in releases:
        gkey = r.get("group_key") or "?"
        label = r.get("group_label") or r.get("quality_label") or "Versión"
        g = groups.setdefault(
            gkey,
            {"key": gkey, "label": label, "releases": [], "added_at": r.get("added_at") or ""},
        )
        g["releases"].append(r)
        if (r.get("added_at") or "") > g["added_at"]:
            g["added_at"] = r.get("added_at") or ""
    out = list(groups.values())
    for g in out:
        g["releases"].sort(
            key=lambda r: (r.get("season") or 0, r.get("episode") or 0), reverse=True
        )
        g["count"] = len(g["releases"])
        g["bajar_ids"] = ",".join(str(r["id"]) for r in g["releases"])
        g["has_link"] = any(r.get("has_link") for r in g["releases"])
        g["ed2k_links"] = [u for r in g["releases"] for u in (r.get("ed2k_links") or [])]
        g["ed2k_text"] = "\n".join(g["ed2k_links"])
        g["ed2k_count"] = len(g["ed2k_links"])
        g["can_ed2k"] = g["ed2k_count"] > 0
        g["follow"] = gf.get(g["key"])
    out.sort(key=lambda g: (g["added_at"], g["count"]), reverse=True)
    return out


def _hydrate_items(rows: list[dict], *, filters: dict[str, set[str]] | None = None,
                   group_key: str | None = None) -> list[dict]:
    """Completa ítems/releases. Si hay filtros o grupo, solo deja lo que casa."""
    if not rows:
        return []
    items = [dict(r) for r in rows]
    ids = [i["id"] for i in items]
    placeholders = ",".join("?" * len(ids))
    rel_rows = db.q(
        f"SELECT * FROM alt_releases WHERE item_id IN ({placeholders})", ids
    )
    rel_by_item: dict[int, list[dict]] = {}
    for r in rel_rows:
        rel_by_item.setdefault(r["item_id"], []).append(r)
    all_rel_ids = [r["id"] for r in rel_rows]
    downloads = _download_map(all_rel_ids)
    hits = _unseen_hits_by_item(ids)
    follows = db.q("SELECT * FROM alt_follows ORDER BY id")
    title_follows = [f for f in follows if (f.get("scope") or "title") != "group"]
    group_follows = [
        f for f in follows
        if (f.get("scope") or "title") == "group" and f.get("active")
    ]
    cutoff72 = _iso_cutoff(72)
    filtered = bool(filters) or bool(group_key)
    out: list[dict] = []

    for item in items:
        item["genres"] = _json(item.get("genres"), [])
        item["source_name"] = _source_name(item["source"])
        item["protocol"], item["protocol_key"] = _protocol(item["source"])
        item["kind_name"] = KIND_NAMES.get(item["kind"], item["kind"])
        rels = [_release_view(r, item, downloads) for r in rel_by_item.get(item["id"], [])]
        if group_key:
            rels = [r for r in rels if r.get("group_key") == group_key]
        if filters:
            rels = [r for r in rels if alt_tags.matches(r.get("tags") or [], filters)]
        if filtered and not rels:
            continue
        # Orden: episodios por temporada/capítulo; películas por tamaño.
        if any(r.get("episode") is not None for r in rels):
            rels.sort(
                key=lambda r: (
                    r.get("season") or 0,
                    r.get("episode") or 0,
                    r.get("quality") or "",
                ),
                reverse=True,
            )
        else:
            rels.sort(key=lambda r: (r.get("size_bytes") or 0, r.get("added_at") or ""), reverse=True)
        item["releases"] = rels
        item["added_fmt"] = _fmt_date(item.get("added_at"))
        item["added_dt"] = _fmt_datetime(item.get("added_at"))
        item["first_seen_fmt"] = _fmt_datetime(item.get("first_seen"))
        # «Nuevo» = subido/actualizado estos días, no solo descubierto ahora:
        # una búsqueda que encuentra una ficha antigua no debe marcarla como nueva.
        if filtered:
            is_recent = any((r.get("added_at") or "") >= cutoff72 for r in rels)
        else:
            is_recent = bool(
                (item.get("added_at") or "") >= cutoff72
                or any((r.get("added_at") or "") >= cutoff72 for r in rels)
            )
        item["is_recent"] = is_recent
        item["new_hits"] = hits.get(item["id"], 0)
        item["has_episodes"] = any(r.get("episode") is not None for r in rels)
        item["has_link"] = any(r.get("has_link") for r in rels)
        # Seguimientos de título (los de grupo se muestran en cada grupo).
        item["follow"] = None
        for f in title_follows:
            if f.get("active") and _follow_matches(f, item):
                item["follow"] = f
                break
        item["follow_id"] = item["follow"]["id"] if item["follow"] else None
        item["is_followed"] = bool(item["follow"])
        # Seguimientos de grupo que casan con esta ficha.
        gf_map: dict[str, dict] = {}
        for f in group_follows:
            if _follow_matches(f, item):
                gf_map[f.get("group_key") or ""] = f
        item["groups"] = _group_releases(item, rels, gf_map)
        out.append(item)
    return out


def get_item(item_id: int) -> dict | None:
    rows = db.q("SELECT * FROM alt_items WHERE id=?", (item_id,))
    return _hydrate_items(rows)[0] if rows else None


def get_items_by_ids(ids: list[int], *, filters: dict[str, set[str]] | None = None) -> list[dict]:
    if not ids:
        return []
    unique = list(dict.fromkeys(ids))
    placeholders = ",".join("?" * len(unique))
    rows = db.q(f"SELECT * FROM alt_items WHERE id IN ({placeholders})", unique)
    by_id = {i["id"]: i for i in _hydrate_items(rows, filters=filters)}
    return [by_id[i] for i in unique if i in by_id]


def list_items(
    *,
    source: str = "",
    kind: str = "",
    q: str = "",
    days: int | None = None,
    only_new: bool = False,
    follow_id: int | None = None,
    followed_only: bool = False,
    quality_filters: dict[str, set[str]] | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[dict]:
    where: list[str] = []
    args: list[Any] = []
    if source:
        where.append("i.source=?")
        args.append(source)
    if kind:
        where.append("i.kind=?")
        args.append(kind)
    if q.strip():
        like = f"%{q.strip()}%"
        where.append("(i.title LIKE ? OR i.base_title LIKE ? OR i.original_title LIKE ?)")
        args += [like, like, like]
    if days and days > 0:
        where.append("COALESCE(i.added_at, i.first_seen) >= ?")
        args.append(_iso_cutoff(hours=days * 24))
    follow = None
    group_key = None
    if follow_id:
        follow = db.one("SELECT * FROM alt_follows WHERE id=?", (follow_id,))
        if not follow:
            return []
        if (follow.get("scope") or "title") == "group":
            group_key = follow.get("group_key") or ""
    sql = "SELECT i.* FROM alt_items i"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY COALESCE(i.added_at, i.first_seen) DESC, i.id DESC LIMIT ?"
    args.append(500)
    rows = db.q(sql, args)
    items = _hydrate_items(rows, filters=quality_filters, group_key=group_key)
    if follow:
        items = [it for it in items if _follow_matches(follow, it)]
    if followed_only:
        items = [it for it in items if it["is_followed"]]
    if only_new:
        items = [it for it in items if it["is_recent"] or it["new_hits"]]
    return items[offset: offset + limit]


async def refresh_item(item_id: int) -> dict:
    """Vuelve a pedir la ficha a la fuente y trae todos sus releases.

    Útil en WolfTorrent: la búsqueda solo enseña 2 episodios por tarjeta; la
    ficha completa se pide aquí (o en el escaneo de seguimientos).
    """
    it = get_item(item_id)
    if not it:
        return {"ok": False, "error": "Ítem no encontrado."}
    if it["source"] == "local":
        return {"ok": False, "error": "Los torrents importados no tienen ficha remota."}
    if it["source"] == "wolftorrent" and it["kind"] == "movie":
        return {"ok": False, "error": "Las películas de WolfTorrent ya traen todas sus versiones."}
    client = None
    try:
        client = _source_client(it["source"])
        full = None
        if it["source"] == "wolftorrent":
            full = await client.fetch_series(it.get("url") or it.get("external_id") or "")
        else:
            items = await client.search(it["base_title"] or it["title"], pages=1)
            full = next((x for x in items if x.external_id == it["external_id"]), None)
            if full is None:
                full = next(
                    (x for x in items if models.title_key(x.base_title) == it["title_key"]),
                    None,
                )
        if full is None:
            return {"ok": False, "error": "La fuente no devolvió la ficha."}
        res = _upsert_items([full], _now())
        return {
            "ok": True,
            "title": full.title,
            "new_releases": res["new_releases"],
            "releases": len(full.releases),
        }
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}
    finally:
        if client is not None:
            await _close_client(client)


def stats() -> dict:
    def count(sql: str, args: tuple = ()) -> int:
        row = db.one(sql, args)
        return int(row["n"]) if row else 0

    return {
        "items": count("SELECT COUNT(*) n FROM alt_items"),
        "releases": count("SELECT COUNT(*) n FROM alt_releases"),
        "follows": count("SELECT COUNT(*) n FROM alt_follows WHERE active=1"),
        "follow_hits": count("SELECT COUNT(*) n FROM alt_follow_hits WHERE seen=0"),
        "downloads": count("SELECT COUNT(*) n FROM alt_downloads WHERE status NOT IN ('cancelled')"),
        "pending_downloads": count(
            "SELECT COUNT(*) n FROM alt_downloads WHERE status IN ('pending')"
        ),
        "manual_downloads": count(
            "SELECT COUNT(*) n FROM alt_downloads WHERE status='downloading' AND started_at IS NOT NULL"
        ),
    }


def nav_badge() -> int:
    row = db.one("SELECT COUNT(*) n FROM alt_follow_hits WHERE seen=0")
    return int(row["n"]) if row else 0


def recent_searches(limit: int = 8) -> list[dict]:
    return db.q("SELECT * FROM alt_searches ORDER BY id DESC LIMIT ?", (limit,))


def last_scans() -> dict[str, dict]:
    out: dict[str, dict] = {}
    for source in ("wolftorrent", "hispashare"):
        row = db.one(
            "SELECT * FROM alt_scans WHERE source=? ORDER BY id DESC LIMIT 1", (source,)
        )
        if row:
            row["finished_fmt"] = _fmt_datetime(row.get("finished_at"))
            row["started_fmt"] = _fmt_datetime(row.get("started_at"))
            out[source] = row
    return out


def wolf_daily() -> dict | None:
    """Último «Torrents del día» de WolfTorrent (metadatos; el ZIP pide Turnstile)."""
    row = db.one("SELECT value FROM settings WHERE key='alt_wolf_daily'")
    if not row:
        return None
    data = _json(row["value"], None)
    return data if isinstance(data, dict) else None


def source_info() -> dict[str, dict]:
    st = _settings()
    scans = last_scans()
    info = {}
    for source in ("wolftorrent", "hispashare"):
        enabled = _enabled(source)
        configured = True
        detail = ""
        if source == "hispashare":
            configured = bool(hispa_token())
            if not configured:
                detail = "Falta el token (Ajustes → Torrents / eD2k)."
        info[source] = {
            "source": source,
            "name": _source_name(source),
            "protocol": _protocol(source)[0],
            "enabled": enabled,
            "configured": configured,
            "detail": detail,
            "last_scan": scans.get(source),
            "url": "https://wolftorrent.com/ultimos" if source == "wolftorrent"
                   else "https://www.hispashare.org/",
        }
    return info


# ---------------------------------------------------------------------------
# Escaneo de novedades y seguimientos
# ---------------------------------------------------------------------------

def _record_scan(source: str, started: str, ok: bool, items: int, new: int, error: str = "") -> None:
    db.x(
        """INSERT INTO alt_scans(source,started_at,finished_at,ok,items,new_releases,error)
           VALUES (?,?,?,?,?,?,?)""",
        (source, started, _now(), 1 if ok else 0, items, new, error[:500]),
    )


_AUX_EXT = (".srt", ".ass", ".ssa", ".sub", ".idx", ".nfo", ".txt", ".jpg", ".jpeg", ".png", ".webp", ".url", ".html", ".htm")


def _is_aux_release(name: str | None) -> bool:
    """Subtítulos, carátulas y metadatos: no se encolan como vídeo."""
    return bool(name) and str(name).lower().endswith(_AUX_EXT)


async def _scan_source_new(source: str, now: str) -> dict:
    started = _now()
    client = None
    try:
        client = _source_client(source)
        if source == "hispashare":
            try:
                pages = max(1, min(5, int(_settings().get("alt_scan_pages") or 2)))
            except ValueError:
                pages = 2
            items = await client.fetch_new(pages=pages)
        else:
            items = await client.fetch_new()
            # La página «Torrents del día» es solo metadatos: el ZIP exige Turnstile.
            if hasattr(client, "fetch_daily"):
                try:
                    daily = await client.fetch_daily()
                    if isinstance(daily, dict) and daily.get("zip_url"):
                        db.set_setting("alt_wolf_daily", json.dumps(daily, ensure_ascii=False))
                except Exception:  # noqa: BLE001
                    pass
        res = _upsert_items(items, now)
        _record_scan(source, started, True, res["items"], res["new_releases"])
        return {
            "ok": True,
            "source": source,
            "items": res["items"],
            "new_items": res["new_items"],
            "new_releases": res["new_releases"],
            "auto_download_ids": res["auto_download_ids"],
        }
    except Exception as exc:  # noqa: BLE001
        msg = f"{type(exc).__name__}: {exc}"
        _record_scan(source, started, False, 0, 0, msg)
        db.log(f"Torrents: fallo al escanear {_source_name(source)}: {msg}"[:300], "error", "/torrents")
        return {"ok": False, "source": source, "error": msg}
    finally:
        if client is not None:
            await _close_client(client)


async def _scan_follows(now: str, force: bool = False) -> dict:
    follows = db.q("SELECT * FROM alt_follows WHERE active=1 ORDER BY COALESCE(last_check,''), id")
    cutoff = _dt() - timedelta(minutes=FOLLOW_MIN_MINUTES)
    todo = []
    for f in follows:
        lc = models.parse_iso(f.get("last_check"))
        if force or lc is None or lc < cutoff:
            todo.append(f)
    todo = todo[:MAX_FOLLOWS_PER_PASS]
    stats = {"follows": len(todo), "items": 0, "new_releases": 0, "hits": 0,
             "auto_download_ids": [], "errors": []}
    if not todo:
        return stats

    clients: dict[str, Any] = {}
    for source in ("wolftorrent", "hispashare"):
        if not _enabled(source):
            continue
        try:
            clients[source] = _source_client(source)
        except Exception as exc:  # noqa: BLE001
            stats["errors"].append(f"{_source_name(source)}: {exc}")

    for f in todo:
        matched_any = False
        for source, client in clients.items():
            if f.get("source") and f["source"] != source:
                continue
            try:
                items = await client.search(f["base_title"], pages=1)
            except Exception as exc:  # noqa: BLE001
                stats["errors"].append(f"{_source_name(source)} «{f['title']}»: {exc}")
                continue
            matched = [it for it in items if _follow_matches(f, it)]
            for it in matched:
                matched_any = True
                res = _upsert_items([it], now)
                stats["items"] += res["items"]
                stats["new_releases"] += res["new_releases"]
                stats["hits"] += res.get("follow_hits", 0)
                stats["auto_download_ids"] += res.get("auto_download_ids", [])
                # En WolfTorrent la tarjeta puede no traer todos los episodios:
                # pedimos la ficha completa de la serie para detectar los nuevos.
                if source == "wolftorrent" and it.kind != "movie" and "/episodio/" not in (it.url or ""):
                    if not hasattr(client, "fetch_series"):
                        continue
                    try:
                        full = await client.fetch_series(it.url or it.external_id)
                    except Exception:  # noqa: BLE001
                        full = None
                    if full:
                        res2 = _upsert_items([full], now)
                        stats["new_releases"] += res2["new_releases"]
                        stats["hits"] += res2.get("follow_hits", 0)
                        stats["auto_download_ids"] = stats.get("auto_download_ids", []) + res2.get("auto_download_ids", [])
                # límite de fichas completas por seguimiento y pasada
                if source == "wolftorrent" and matched.index(it) + 1 >= MAX_SERIES_FETCH_PER_FOLLOW:
                    break
            await asyncio.sleep(0.15)
        db.x("UPDATE alt_follows SET last_check=? WHERE id=?", (now, f["id"]))
    for client in clients.values():
        await _close_client(client)
    return stats


async def scan_all(force: bool = False) -> dict:
    """Escanea novedades de ambas fuentes y los seguimientos activos."""
    if _scan_lock.locked():
        return {"busy": True, "ok": False, "error": "Ya hay un escaneo en curso."}
    async with _scan_lock:
        now = _now()
        res: dict[str, Any] = {"ok": True, "started_at": now, "sources": {}, "follows": {}}
        for source in ("wolftorrent", "hispashare"):
            if _enabled(source):
                res["sources"][source] = await _scan_source_new(source, now)
        follows = await _scan_follows(now, force=force)
        res["follows"] = follows
        new_hits = await _notify_new_hits()
        res["notified"] = new_hits
        if follows.get("auto_download_ids") or any(
            (s.get("auto_download_ids") or []) for s in res["sources"].values()
        ):
            res["dispatched"] = await dispatch_pending(limit=30)
        res["ok"] = all(s.get("ok") for s in res["sources"].values()) if res["sources"] else True
        res["finished_at"] = _now()
        return res


async def _notify_new_hits() -> int:
    rows = db.q(
        """SELECT h.id, h.follow_id, h.auto_queued, f.title AS follow_title, f.id AS fid,
                  r.title, r.release_name, r.season, r.episode, r.quality, r.source
           FROM alt_follow_hits h
           JOIN alt_follows f ON f.id=h.follow_id
           JOIN alt_releases r ON r.id=h.release_id
           WHERE h.notified=0 ORDER BY h.id"""
    )
    if not rows:
        return 0
    by_follow: dict[str, list[dict]] = {}
    for r in rows:
        by_follow.setdefault(r["follow_title"], []).append(r)
    lines = []
    for title, hits in by_follow.items():
        for r in hits[:6]:
            if r["season"] is not None and r["episode"] is not None:
                desc = f"{r['season']}x{int(r['episode']):02d}"
            else:
                desc = r["release_name"]
            q = f" [{r['quality']}]" if r.get("quality") else ""
            extra = " · encolado" if r.get("auto_queued") else ""
            lines.append(f"• {title}: {desc}{q} ({_source_name(r['source'])}){extra}")
        if len(hits) > 6:
            lines.append(f"• {title}: y {len(hits) - 6} más")
    text = "SerieDash · nuevos en seguimientos\n\n" + "\n".join(lines[:25])
    if len(lines) > 25:
        text += f"\n… y {len(lines) - 25} más"
    db.log(
        f"Torrents: {len(rows)} novedades en {len(by_follow)} seguimiento(s)",
        "info",
        "/torrents/siguiendo",
    )
    st = _settings()
    if (st.get("alt_notify") or "1") == "1" and notify.configured():
        try:
            ok, detail = await notify.send(text)
            if not ok:
                db.log(f"Torrents: Telegram falló: {detail}"[:250], "warn")
        except Exception as exc:  # noqa: BLE001
            db.log(f"Torrents: Telegram falló: {exc}"[:250], "warn")
    ids = [r["id"] for r in rows]
    placeholders = ",".join("?" * len(ids))
    db.x(f"UPDATE alt_follow_hits SET notified=1 WHERE id IN ({placeholders})", ids)
    return len(rows)


# ---------------------------------------------------------------------------
# Búsqueda en ambas fuentes
# ---------------------------------------------------------------------------

async def search_all(q: str, pages: int = 1,
                     filters: dict[str, set[str]] | None = None) -> dict:
    q = q.strip()
    if not q:
        return {"q": "", "items": [], "counts": {"wolftorrent": 0, "hispashare": 0}, "errors": []}
    errors: list[str] = []
    item_ids: list[int] = []
    counts = {"wolftorrent": 0, "hispashare": 0}
    now = _now()

    async def run(source: str):
        client = _source_client(source)
        try:
            return await client.search(q, pages=pages)
        finally:
            await _close_client(client)

    tasks = []
    for source in ("wolftorrent", "hispashare"):
        if not _enabled(source):
            continue
        tasks.append((source, asyncio.create_task(run(source))))
    for source, task in tasks:
        try:
            items = await task
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{_source_name(source)}: {exc}")
            continue
        counts[source] = len(items)
        if items:
            res = _upsert_items(items, now)
            item_ids.extend(res["item_ids"])
    items_out = get_items_by_ids(item_ids, filters=filters)
    if not items_out:
        # Si las fuentes fallan (o el filtro de calidad deja fuera todo), al
        # menos busca en lo ya guardado.
        items_out = list_items(q=q, quality_filters=filters, limit=60)
    # Los contadores reflejan lo que se enseña (tras filtros).
    counts = {
        "wolftorrent": sum(1 for it in items_out if it["source"] == "wolftorrent"),
        "hispashare": sum(1 for it in items_out if it["source"] == "hispashare"),
    }
    # Relevancia: coincidencia exacta de título primero.
    qk = models.title_key(q)

    def score(it: dict):
        tks = {it.get("title_key") or "", it.get("original_key") or ""}
        exact = qk in tks
        starts = any(k.startswith(qk) for k in tks if k)
        contains = any(qk in k for k in tks if k) or qk in (it.get("base_title") or "").lower()
        s = 0 if exact else 1 if starts else 2 if contains else 3
        return (s, not it.get("is_recent"), it.get("added_at") or "")

    items_out.sort(key=score)
    try:
        db.x(
            "INSERT INTO alt_searches(q,created_at,summary) VALUES (?,?,?)",
            (q, now, json.dumps({"counts": counts, "errors": errors}, ensure_ascii=False)),
        )
        # conserva solo las 50 últimas
        db.x("DELETE FROM alt_searches WHERE id NOT IN (SELECT id FROM alt_searches ORDER BY id DESC LIMIT 50)")
    except Exception:  # noqa: BLE001
        pass
    return {"q": q, "items": items_out, "counts": counts, "errors": errors}


# ---------------------------------------------------------------------------
# Seguimientos: alta, baja, ajustes
# ---------------------------------------------------------------------------

def follow_from_item(item_id: int, auto: bool = False, quality: str = "") -> int | None:
    item = get_item(item_id)
    if not item:
        return None
    base = item["base_title"] or item["title"]
    tkey = item["title_key"] or models.title_key(base)
    okey = item.get("original_key") or ""
    existing = db.one(
        "SELECT * FROM alt_follows WHERE title_key=? AND source=''", (tkey,)
    )
    if existing:
        return existing["id"]
    q = alt_tags.normalize_quality_string(quality)
    return db.x(
        """INSERT INTO alt_follows(source,title,base_title,title_key,base_key,loose_key,original_key,
               kind,year,url,auto,quality,active,scope,group_key,group_label,created_at)
           VALUES ('',?,?,?,?,?,?,?,?,?,?,?,1,'title','','',?)""",
        (
            base, base, tkey, tkey, models.loose_key(base), okey or None, item["kind"],
            item.get("year"), item.get("url"), 1 if auto else 0, q, _now(),
        ),
    )


def follow_manual(title: str, auto: bool = False, quality: str = "") -> int | None:
    title = models.clean_title(title)
    if not title:
        return None
    tkey = models.title_key(title)
    if not tkey:
        return None
    existing = db.one("SELECT id FROM alt_follows WHERE title_key=? AND source=''", (tkey,))
    if existing:
        return existing["id"]
    q = alt_tags.normalize_quality_string(quality)
    return db.x(
        """INSERT INTO alt_follows(source,title,base_title,title_key,base_key,loose_key,kind,auto,
               quality,active,scope,group_key,group_label,created_at)
           VALUES ('',?,?,?,?,?, 'series', ?, ?, 1, 'title', '', '', ?)""",
        (title, title, tkey, tkey, models.loose_key(title), 1 if auto else 0, q, _now()),
    )


def follow_group_from_item(item_id: int, group_key: str, group_label: str = "",
                           auto: bool = False, quality: str = "") -> int | None:
    """Sigue una versión/calidad concreta de una serie (p. ej. «HDTV-1080p»)."""
    item = get_item(item_id)
    if not item:
        return None
    gkey = (group_key or "").strip()
    if not gkey:
        return None
    base = item["base_title"] or item["title"]
    tkey = item["title_key"] or models.title_key(base)
    okey = item.get("original_key") or ""
    glabel = models.clean_title(group_label) or gkey
    composite = f"{tkey}::{gkey}"
    existing = db.one(
        "SELECT * FROM alt_follows WHERE title_key=? AND source=''", (composite,)
    )
    if existing:
        if auto:
            follow_set_auto(existing["id"], True)
        return existing["id"]
    q = alt_tags.normalize_quality_string(quality)
    return db.x(
        """INSERT INTO alt_follows(source,title,base_title,title_key,base_key,loose_key,original_key,
               kind,year,url,auto,quality,active,scope,group_key,group_label,created_at)
           VALUES ('',?,?,?,?,?,?,?,?,?,?,?,1,'group',?,?,?)""",
        (
            f"{base} · {glabel}", base, composite, tkey, models.loose_key(base), okey or None,
            item["kind"], item.get("year"), item.get("url"), 1 if auto else 0, q,
            gkey, glabel, _now(),
        ),
    )


def follow_toggle(follow_id: int, field: str = "auto") -> None:
    if field not in ("auto", "active"):
        return
    row = db.one("SELECT * FROM alt_follows WHERE id=?", (follow_id,))
    if not row:
        return
    db.x(f"UPDATE alt_follows SET {field}=? WHERE id=?", (0 if row[field] else 1, follow_id))


def follow_set_quality(follow_id: int, quality: str) -> None:
    q = alt_tags.normalize_quality_string(quality)
    db.x("UPDATE alt_follows SET quality=? WHERE id=?", (q, follow_id))


def follow_set_auto(follow_id: int, auto: bool) -> None:
    db.x("UPDATE alt_follows SET auto=? WHERE id=?", (1 if auto else 0, follow_id))


def follow_set_active(follow_id: int, active: bool) -> None:
    db.x("UPDATE alt_follows SET active=? WHERE id=?", (1 if active else 0, follow_id))


def follow_delete(follow_id: int) -> None:
    db.x("DELETE FROM alt_follows WHERE id=?", (follow_id,))


def follow_mark_seen(follow_id: int | None = None) -> None:
    if follow_id:
        db.x(
            "UPDATE alt_follow_hits SET seen=1 WHERE follow_id=?", (follow_id,)
        )
    else:
        db.x("UPDATE alt_follow_hits SET seen=1")


def list_follows() -> list[dict]:
    follows = db.q("SELECT * FROM alt_follows ORDER BY COALESCE(last_new_at,'') DESC, id DESC")
    if not follows:
        return []
    hit_rows = db.q(
        """SELECT follow_id, COUNT(*) AS total,
                  SUM(CASE WHEN seen=0 THEN 1 ELSE 0 END) AS unseen,
                  MAX(created_at) AS last_hit
           FROM alt_follow_hits GROUP BY follow_id"""
    )
    hits = {r["follow_id"]: r for r in hit_rows}
    items = _hydrate_items(db.q("SELECT * FROM alt_items ORDER BY id"))
    for f in follows:
        h = hits.get(f["id"], {})
        f["hits_total"] = int(h.get("total") or 0)
        f["new_count"] = int(h.get("unseen") or 0)
        f["last_hit"] = h.get("last_hit")
        f["last_hit_fmt"] = _fmt_datetime(f.get("last_hit"))
        f["last_check_fmt"] = _fmt_datetime(f.get("last_check"))
        f["created_fmt"] = _fmt_date(f.get("created_at"))
        scope = f.get("scope") or "title"
        f["scope"] = scope
        f["is_group"] = scope == "group"
        f["group_label"] = f.get("group_label") or ""
        f["base_title"] = f.get("base_title") or f["title"]
        matching = [it for it in items if _follow_matches(f, it)]
        if scope == "group":
            gk = f.get("group_key") or ""
            with_group = [it for it in matching if any(r.get("group_key") == gk for r in it["releases"])]
            f["items_count"] = len(with_group)
            f["releases_count"] = sum(
                1 for it in with_group for r in it["releases"] if r.get("group_key") == gk
            )
            f["quality_label"] = "el grupo"
        else:
            f["items_count"] = len(matching)
            f["releases_count"] = sum(len(it["releases"]) for it in matching)
            f["quality_label"] = f.get("quality") or "cualquiera"
        if scope == "group":
            gk = f.get("group_key") or ""
            if gk.startswith("w:"):
                f["protocol_label"], f["source_label"] = "Torrent", "WolfTorrent"
            elif gk.startswith("h:"):
                f["protocol_label"], f["source_label"] = "eMule", "HispaShare"
            else:
                f["protocol_label"], f["source_label"] = "—", "Ambas"
        elif not f.get("source"):
            f["protocol_label"], f["source_label"] = "Torrent + eMule", "Ambas webs"
        else:
            f["protocol_label"] = _protocol(f["source"])[0]
            f["source_label"] = _source_name(f["source"])
    return follows


# ---------------------------------------------------------------------------
# Seguimientos: CRUD editable (título, base, calidad, auto, activo, notas)
# ---------------------------------------------------------------------------

def get_follow(follow_id: int) -> dict | None:
    row = db.one("SELECT * FROM alt_follows WHERE id=?", (follow_id,))
    if not row:
        return None
    row["is_group"] = (row.get("scope") or "title") == "group"
    return row


def follow_update(follow_id: int, **fields) -> tuple[bool, str]:
    """Edita un seguimiento. Devuelve (ok, mensaje).

    Campos admitidos: base_title (título base), group_label (solo grupo),
    quality, auto (bool), active (bool).
    """
    row = get_follow(follow_id)
    if not row:
        return False, "Seguimiento no encontrado."
    scope = row.get("scope") or "title"
    sets: list[str] = []
    args: list[Any] = []
    if "base_title" in fields and fields["base_title"] is not None:
        base = models.clean_title(str(fields["base_title"]))
        if not base:
            return False, "El título no puede estar vacío."
        bkey = models.title_key(base)
        if not bkey:
            return False, "El título no es válido."
        if scope == "group":
            gkey = row.get("group_key") or ""
            composite = f"{bkey}::{gkey}"
            dup = db.one(
                "SELECT id FROM alt_follows WHERE title_key=? AND source='' AND id<>?",
                (composite, follow_id),
            )
            if dup:
                return False, "Ya sigues ese grupo de ese título."
            sets += ["base_title=?", "title_key=?", "base_key=?", "loose_key=?"]
            args += [base, composite, bkey, models.loose_key(base)]
        else:
            dup = db.one(
                "SELECT id FROM alt_follows WHERE title_key=? AND source='' AND id<>?",
                (bkey, follow_id),
            )
            if dup:
                return False, "Ya sigues ese título."
            sets += ["base_title=?", "title=?", "title_key=?", "base_key=?", "loose_key=?"]
            args += [base, base, bkey, bkey, models.loose_key(base)]
    if "group_label" in fields and fields["group_label"] is not None and scope == "group":
        glabel = models.clean_title(str(fields["group_label"])) or (row.get("group_key") or "")
        sets.append("group_label=?")
        args.append(glabel)
        base = fields.get("base_title") or row.get("base_title") or row.get("title") or ""
        sets.append("title=?")
        args.append(f"{models.clean_title(base)} · {glabel}")
    if "quality" in fields and fields["quality"] is not None:
        q = alt_tags.normalize_quality_string(str(fields["quality"]))
        sets.append("quality=?")
        args.append(q)
    if "auto" in fields and fields["auto"] is not None:
        sets.append("auto=?")
        args.append(1 if fields["auto"] else 0)
    if "active" in fields and fields["active"] is not None:
        sets.append("active=?")
        args.append(1 if fields["active"] else 0)
    if not sets:
        return False, "No hay cambios que guardar."
    db.x(f"UPDATE alt_follows SET {', '.join(sets)} WHERE id=?", (*args, follow_id))
    return True, "Seguimiento actualizado."


# ---------------------------------------------------------------------------
# Catálogo visual: títulos agrupados (una tarjeta por serie/película)
# ---------------------------------------------------------------------------

def _item_class(item: dict) -> str:
    """Clasifica para el catálogo: series (con capítulos) o películas."""
    kind = item.get("kind") or "other"
    if kind in ("series", "telenovela"):
        return "series"
    if kind == "movie":
        return "movie"
    if item.get("has_episodes"):
        return "series"
    return "movie"


def catalog_key(item: dict) -> str:
    """Clave de agrupación en el catálogo: título base + clase + variante."""
    base = item.get("base_title") or item.get("title") or ""
    key = models.loose_key(base) or models.title_key(base) or f"id{item.get('id', '')}"
    cls = "s" if _item_class(item) == "series" else "m"
    return f"{key}|{cls}"


def _aggregate_title(items: list[dict], meta_items: list[dict] | None = None) -> dict:
    """Resume varios ítems (temporadas/calidades/fuentes) en una ficha de catálogo.

    `meta_items` (opcional) son todos los ítems del mismo título sin los filtros
    de calidad/fuente: de ahí salen título, año, carátula, sinopsis y géneros,
    para que una tarjeta filtrada no pierda el año. Los protocolos, fuentes,
    conteos y avisos salen de `items` (ya filtrados).
    """
    meta = meta_items or items
    cls = _item_class(items[0])
    bases = Counter(clean for clean in (
        models.clean_title(it.get("base_title") or it.get("title") or "") for it in meta
    ) if clean)
    title = bases.most_common(1)[0][0] if bases else (meta[0].get("title") or "")
    years = Counter(it.get("year") for it in meta if it.get("year"))
    year = max(years, key=lambda y: (years[y], y)) if years else None
    if not year:
        m = re.search(r"\b(19\d{2}|20\d{2})\b", title or "")
        year = int(m.group(1)) if m else None
    best = max(
        meta,
        key=lambda it: (bool(it.get("poster")), len(it.get("releases") or []), it["id"]),
    )
    poster = best.get("poster") or next((it.get("poster") for it in meta if it.get("poster")), None)
    synopsis = max((it.get("synopsis") or "" for it in meta), key=len, default="") or None
    genres: list[str] = []
    for it in meta:
        for g in it.get("genres") or []:
            if g not in genres:
                genres.append(g)
    protocols = [p for p in ("Torrent", "eMule") if any(it.get("protocol") == p for it in items)]
    sources: list[str] = []
    for it in items:
        nm = it.get("source_name") or it.get("source") or ""
        if nm and nm not in sources:
            sources.append(nm)
    releases = [r for it in items for r in (it.get("releases") or [])]
    episodes = {
        (r.get("season"), r.get("episode"))
        for r in releases if r.get("episode") is not None
    }
    groups = {
        r.get("group_key") for r in releases if r.get("group_key") and r.get("episode") is not None
    }
    dates = [it.get("added_at") or "" for it in items] + [r.get("added_at") or "" for r in releases]
    added_at = max(dates) if dates else None
    cutoff72 = _iso_cutoff(72)
    is_recent = any(it.get("is_recent") for it in items) or any(
        (r.get("added_at") or "") >= cutoff72 for r in releases
    )
    follow = next((it.get("follow") for it in items if it.get("follow")), None)
    return {
        "title": title,
        "title_key": models.title_key(title),
        "clase": cls,
        "year": year,
        "poster": poster,
        "synopsis": synopsis,
        "genres": genres[:8],
        "protocols": protocols,
        "sources": sources,
        "releases": releases,
        "releases_count": len(releases),
        "episodes_count": len(episodes),
        "groups_count": len(groups),
        "items": items,
        "items_count": len(items),
        "item_id": max(items, key=lambda it: (len(it.get("releases") or []), it["id"]))["id"],
        "added_at": added_at,
        "added_fmt": _fmt_date(added_at),
        "is_recent": bool(is_recent),
        "new_hits": sum(int(it.get("new_hits") or 0) for it in items),
        "follow": follow,
        "follow_id": follow["id"] if follow else None,
    }


def catalog_groups(items: list[dict], meta_items: list[dict] | None = None) -> list[dict]:
    """Agrupa ítems hidratados por título en una tarjeta de catálogo cada uno.

    `meta_items` permite conservar año/carátula/sinopsis de todos los ítems del
    título aunque `items` venga filtrado por calidad, fuente o protocolo.
    """
    buckets: dict[str, list[dict]] = {}
    order: list[str] = []
    for it in items:
        k = catalog_key(it)
        if k not in buckets:
            buckets[k] = []
            order.append(k)
        buckets[k].append(it)
    meta_buckets: dict[str, list[dict]] = {}
    if meta_items:
        for it in meta_items:
            meta_buckets.setdefault(catalog_key(it), []).append(it)
    out: list[dict] = []
    for k in order:
        agg = _aggregate_title(buckets[k], meta_buckets.get(k))
        agg["key"] = k
        out.append(agg)
    return out


def sort_catalog_groups(groups: list[dict], orden: str = "recientes") -> list[dict]:
    if orden == "titulo":
        groups.sort(key=lambda g: (g.get("title_key") or "", g.get("year") or 0))
    elif orden == "anio":
        groups.sort(key=lambda g: (-(g.get("year") or 0), g.get("title_key") or ""))
    else:
        groups.sort(
            key=lambda g: (g.get("added_at") or "", g.get("releases_count") or 0),
            reverse=True,
        )
    return groups


def title_detail(clave: str) -> dict | None:
    """Ficha agregada de un título del catálogo: todos sus ítems, grupos y releases."""
    clave = (clave or "").strip()
    if not clave:
        return None
    all_items = _hydrate_items(db.q("SELECT * FROM alt_items ORDER BY id"))
    items = [it for it in all_items if catalog_key(it) == clave]
    if not items:
        return None
    agg = _aggregate_title(items)
    agg["key"] = clave

    # Grupos de versión/calidad agregados entre todas las fichas del título.
    gmap: dict[str, dict] = {}
    for it in items:
        for g in it.get("groups") or []:
            gkey = g.get("key") or "?"
            gg = gmap.get(gkey)
            if gg is None:
                gg = {
                    "key": gkey,
                    "label": g.get("label") or "Versión",
                    "releases": [],
                    "seen": set(),
                    "item": it,
                    "item_id": it["id"],
                    "added_at": g.get("added_at") or "",
                    "follow": g.get("follow"),
                    "protocols": [],
                    "sources": [],
                }
                gmap[gkey] = gg
            for r in g.get("releases") or []:
                if r["id"] in gg["seen"]:
                    continue
                gg["seen"].add(r["id"])
                gg["releases"].append(r)
            if g.get("added_at") and g["added_at"] > gg["added_at"]:
                gg["added_at"] = g["added_at"]
            if g.get("follow") and not gg.get("follow"):
                gg["follow"] = g["follow"]
            if it.get("protocol") and it["protocol"] not in gg["protocols"]:
                gg["protocols"].append(it["protocol"])
            if it.get("source_name") and it["source_name"] not in gg["sources"]:
                gg["sources"].append(it["source_name"])
    groups: list[dict] = []
    for gg in gmap.values():
        gg.pop("seen", None)
        gg["releases"].sort(
            key=lambda r: (r.get("season") or 0, r.get("episode") or 0,
                           r.get("added_at") or ""),
            reverse=True,
        )
        gg["count"] = len(gg["releases"])
        gg["bajar_ids"] = ",".join(str(r["id"]) for r in gg["releases"])
        gg["has_link"] = any(r.get("has_link") for r in gg["releases"])
        seen_links: list[str] = []
        for r in gg["releases"]:
            for u in r.get("ed2k_links") or []:
                if u not in seen_links:
                    seen_links.append(u)
        gg["ed2k_links"] = seen_links
        gg["ed2k_text"] = "\n".join(seen_links)
        gg["ed2k_count"] = len(seen_links)
        gg["can_ed2k"] = bool(seen_links)
        groups.append(gg)
    groups.sort(key=lambda g: (g.get("added_at") or "", g.get("count") or 0), reverse=True)

    # Películas (o títulos sin capítulos): secciones por protocolo Torrent/eMule.
    sections: list[dict] = []
    if not groups:
        smap: dict[str, dict] = {}
        for it in items:
            for r in it.get("releases") or []:
                p = r.get("protocol") or "—"
                sec = smap.setdefault(p, {
                    "protocol": p,
                    "protocol_key": r.get("protocol_key") or "",
                    "sources": [],
                    "releases": [],
                })
                sec["releases"].append(r)
                if it.get("source_name") and it["source_name"] not in sec["sources"]:
                    sec["sources"].append(it["source_name"])
        for sec in smap.values():
            sec["releases"].sort(
                key=lambda r: (r.get("size_bytes") or 0, r.get("added_at") or ""), reverse=True
            )
            sec["count"] = len(sec["releases"])
            seen_links = []
            for r in sec["releases"]:
                for u in r.get("ed2k_links") or []:
                    if u not in seen_links:
                        seen_links.append(u)
            sec["ed2k_links"] = seen_links
            sec["ed2k_text"] = "\n".join(seen_links)
            sec["ed2k_count"] = len(seen_links)
            sec["can_ed2k"] = bool(seen_links)
            sections.append(sec)
        sections.sort(key=lambda s: (0 if s["protocol"] == "Torrent" else 1))

    agg["groups"] = groups
    agg["sections"] = sections
    agg["follow"] = agg.get("follow")
    return agg


# ---------------------------------------------------------------------------
# Cola de descargas y clientes
# ---------------------------------------------------------------------------

def _download_hint(d: dict) -> str:
    source = d.get("source") or ""
    client = (d.get("client") or "").strip().lower()
    status = d.get("status") or ""
    if status == "downloading":
        return "Marcada como bajando a mano (p. ej. pegada en eMule). No volverá a la cola."
    if status == "done":
        return "Terminada."
    if status == "cancelled":
        return "Cancelada."
    if client == "" and d.get("copied_at") and d.get("link_type") == "ed2k":
        return "Enlace copiado: pégalo en eMule y pulse «Bajando» cuando lo tengas."
    if d.get("link_type") == "ed2k":
        if client == "transmission":
            return "Transmission no entiende eD2k: usa eMule/aMule o exporta el .ed2k."
        if client == "amule":
            return "eMule/aMule: se envía por amulecmd si está configurado."
        return "Sin cliente: copia el enlace o expórtalo como .ed2k."
    if d.get("link_type") in ("magnet", "torrent"):
        if client == "transmission":
            return "Listo para Transmission."
        return "Sin cliente: configura Transmission o copia el enlace."
    if source == "wolftorrent":
        return "WolfTorrent pide Turnstile para el .torrent: abre la ficha y descárgalo (aún no se automatiza)."
    return "Sin enlace directo."


def enqueue_releases(release_ids: list[int], auto: bool = False) -> list[int]:
    """Añade releases a la cola. Devuelve los ids de `alt_downloads` nuevos."""
    ids = [int(x) for x in release_ids if str(x).strip().isdigit()]
    if not ids:
        return []
    now = _now()
    out: list[int] = []
    conn = db.conn()
    try:
        with conn:
            for rid in ids:
                row = conn.execute(
                    """SELECT r.*, i.title AS item_title, i.url AS item_url, i.source AS item_source
                       FROM alt_releases r JOIN alt_items i ON i.id=r.item_id WHERE r.id=?""",
                    (rid,),
                ).fetchone()
                if not row:
                    continue
                r = dict(row)
                item = {
                    "id": r["item_id"],
                    "source": r["item_source"],
                    "title": r["item_title"],
                    "url": r["item_url"],
                }
                dl_id = _queue_download(conn, item, r, now)
                if dl_id:
                    out.append(dl_id)
                else:
                    ex = conn.execute(
                        "SELECT id FROM alt_downloads WHERE release_id=?", (rid,)
                    ).fetchone()
                    if ex:
                        out.append(ex["id"])
    finally:
        conn.close()
    return out


def enqueue_item(item_id: int, quality: str = "") -> list[int]:
    item = get_item(item_id)
    if not item:
        return []
    ids = []
    for r in item["releases"]:
        if quality and not _quality_ok(quality, r.get("quality")):
            continue
        if r.get("kind") == "season_pack" or r.get("episode") is not None or item["kind"] == "movie":
            ids.append(r["id"])
    return enqueue_releases(ids)


def queue_release(release_id: int) -> list[int]:
    return enqueue_releases([release_id])


def list_downloads(limit: int = 300) -> list[dict]:
    rows = db.q(
        """SELECT d.*, r.quality, r.season, r.episode, r.added_at AS release_added,
                  r.url AS release_url
           FROM alt_downloads d JOIN alt_releases r ON r.id=d.release_id
           ORDER BY d.id DESC LIMIT ?""",
        (limit,),
    )
    out = []
    for r in rows:
        r["size_human"] = models.human_size(r.get("size_bytes"))
        r["source_name"] = _source_name(r.get("source", ""))
        r["protocol"], r["protocol_key"] = _protocol(r.get("source", ""))
        r["created_fmt"] = _fmt_datetime(r.get("created_at"))
        r["sent_fmt"] = _fmt_datetime(r.get("sent_at"))
        r["copied_fmt"] = _fmt_datetime(r.get("copied_at"))
        r["started_fmt"] = _fmt_datetime(r.get("started_at"))
        r["manual"] = bool(r.get("started_at"))
        r["hint"] = _download_hint(r)
        r["status_label"] = {
            "pending": "Pendiente", "sent": "Enviado", "downloading": "Descargando",
            "done": "Terminado", "error": "Error", "cancelled": "Cancelado",
        }.get(r.get("status", ""), r.get("status", ""))
        r["client_label"] = {
            "transmission": "Transmission", "amule": "eMule/aMule", "": "Sin cliente",
        }.get((r.get("client") or "").lower(), r.get("client") or "")
        out.append(r)
    return out


def download_cancel(dl_id: int) -> None:
    db.x("UPDATE alt_downloads SET status='cancelled', updated_at=? WHERE id=?", (_now(), dl_id))


def download_delete(dl_id: int) -> None:
    db.x("DELETE FROM alt_downloads WHERE id=?", (dl_id,))


def download_retry(dl_id: int) -> None:
    db.x(
        "UPDATE alt_downloads SET status='pending', error=NULL, updated_at=? WHERE id=?",
        (_now(), dl_id),
    )


def download_mark_copied(dl_id: int | None = None, ids: list[int] | None = None) -> int:
    """Marca enlaces como copiados (sin tocar el estado). Devuelve filas tocadas."""
    now = _now()
    if ids:
        ids = [int(x) for x in ids if str(x).strip().isdigit()]
        if not ids:
            return 0
        ph = ",".join("?" * len(ids))
        return db.x(
            f"UPDATE alt_downloads SET copied_at=COALESCE(copied_at,?), updated_at=? "
            f"WHERE id IN ({ph}) AND link_type='ed2k' AND link IS NOT NULL AND link<>''",
            (now, now, *ids),
        )
    if dl_id:
        return db.x(
            "UPDATE alt_downloads SET copied_at=COALESCE(copied_at,?), updated_at=? WHERE id=?",
            (now, now, dl_id),
        )
    return 0


def download_mark_started(ids: list[int] | None = None, dl_id: int | None = None) -> int:
    """Marca como «bajando» a mano: sale de pendientes y no vuelve a la cola."""
    now = _now()
    raw = list(ids or []) + ([dl_id] if dl_id else [])
    clean = [int(x) for x in raw if str(x).strip().isdigit()]
    if not clean:
        return 0
    ph = ",".join("?" * len(clean))
    return db.x(
        f"""UPDATE alt_downloads SET status='downloading', started_at=?,
                sent_at=COALESCE(sent_at,?), error=NULL, updated_at=?
            WHERE id IN ({ph}) AND status IN ('pending','error')""",
        (now, now, now, *clean),
    )


def download_reopen(dl_id: int) -> None:
    """Devuelve una fila marcada como bajando a la cola (pendiente)."""
    db.x(
        """UPDATE alt_downloads SET status='pending', started_at=NULL, updated_at=?
           WHERE id=? AND status='downloading'""",
        (_now(), dl_id),
    )


def download_clear_started() -> int:
    """Devuelve a la cola las filas marcadas como bajando (para rehacer)."""
    return db.x(
        """UPDATE alt_downloads SET status='pending', started_at=NULL, updated_at=?
           WHERE status='downloading' AND started_at IS NOT NULL""",
        (_now(),),
    )


def download_mark_started_by_releases(release_ids: list[int]) -> int:
    """Marca como bajando las filas de la cola de esos releases (si existen)."""
    clean = [int(x) for x in release_ids if str(x).strip().isdigit()]
    if not clean:
        return 0
    ph = ",".join("?" * len(clean))
    rows = db.q(f"SELECT id FROM alt_downloads WHERE release_id IN ({ph})", clean)
    return download_mark_started(ids=[r["id"] for r in rows])


def _transmission_client():
    from .transmission import TransmissionClient

    st = _settings()
    url = (st.get("alt_transmission_url") or "http://127.0.0.1:9091").strip()
    return TransmissionClient(
        url=url,
        username=(st.get("alt_transmission_user") or "").strip(),
        password=(st.get("alt_transmission_pass") or ""),
    )


async def test_transmission() -> dict:
    client = None
    try:
        client = _transmission_client()
        info = await client.session()
        return {
            "ok": True,
            "version": info.get("version"),
            "rpc_version": info.get("rpc-version"),
            "download_dir": info.get("download-dir"),
        }
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}
    finally:
        if client is not None:
            try:
                await client.close()
            except Exception:  # noqa: BLE001
                pass


async def test_hispashare() -> dict:
    client = None
    try:
        client = _source_client("hispashare")
        res = await client.check()
        return {"ok": True, **(res or {})}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}
    finally:
        if client is not None:
            await _close_client(client)


def _amule_add(link: str) -> tuple[bool, str]:
    cmd = (_settings().get("alt_amule_cmd") or "").strip()
    if not cmd:
        return False, "Falta la ruta de amulecmd en Ajustes."
    try:
        proc = subprocess.run(
            [cmd, "-c", f"Add {link}"],
            capture_output=True, text=True, timeout=25,
        )
    except FileNotFoundError:
        return False, "No se encontró amulecmd."
    except subprocess.TimeoutExpired:
        return False, "amulecmd tardó demasiado."
    except Exception as exc:  # noqa: BLE001
        return False, f"Error al ejecutar amulecmd: {exc}"
    out = (proc.stdout or "") + (proc.stderr or "")
    if proc.returncode == 0:
        return True, out.strip()[:200] or "enviado"
    return False, out.strip()[:300] or f"amulecmd salió con {proc.returncode}"


async def dispatch_pending(limit: int = 30) -> dict:
    """Intenta enviar a los clientes configurados las descargas pendientes."""
    client_name = _alt_client()
    res = {"client": client_name, "sent": 0, "errors": 0, "skipped": 0}
    if client_name == "transmission":
        rows = db.q(
            """SELECT d.* FROM alt_downloads d
               WHERE d.status IN ('pending','error')
                 AND d.link_type IN ('magnet','torrent') AND d.link IS NOT NULL AND d.link<>''
               ORDER BY d.id LIMIT ?""",
            (limit,),
        )
        if not rows:
            return res
        try:
            client = _transmission_client()
        except Exception as exc:  # noqa: BLE001
            for r in rows:
                db.x(
                    "UPDATE alt_downloads SET error=?, updated_at=? WHERE id=?",
                    (str(exc)[:300], _now(), r["id"]),
                )
            res["errors"] = len(rows)
            return res
        st = _settings()
        dl_dir = (st.get("alt_transmission_dir") or "").strip() or None
        for r in rows:
            try:
                added = await client.add(filename=r["link"], download_dir=dl_dir)
                torrent = added.get("torrent-added") or added.get("torrent-duplicate") or {}
                ext = torrent.get("hashString") or torrent.get("hashString") or ""
                db.x(
                    """UPDATE alt_downloads SET status='sent', client='transmission', external_id=?,
                           error=NULL, sent_at=?, updated_at=? WHERE id=?""",
                    (ext, _now(), _now(), r["id"]),
                )
                res["sent"] += 1
            except Exception as exc:  # noqa: BLE001
                db.x(
                    "UPDATE alt_downloads SET status='error', error=?, updated_at=? WHERE id=?",
                    (str(exc)[:300], _now(), r["id"]),
                )
                res["errors"] += 1
        try:
            await client.close()
        except Exception:  # noqa: BLE001
            pass
        return res

    if client_name == "amule":
        rows = db.q(
            """SELECT d.* FROM alt_downloads d
               WHERE d.status IN ('pending','error') AND d.link_type='ed2k'
                 AND d.link IS NOT NULL AND d.link<>'' ORDER BY d.id LIMIT ?""",
            (limit,),
        )
        for r in rows:
            ok, detail = await asyncio.to_thread(_amule_add, r["link"])
            if ok:
                db.x(
                    """UPDATE alt_downloads SET status='sent', client='amule', error=NULL,
                           sent_at=?, updated_at=? WHERE id=?""",
                    (_now(), _now(), r["id"]),
                )
                res["sent"] += 1
            else:
                db.x(
                    "UPDATE alt_downloads SET status='error', client='amule', error=?, updated_at=? WHERE id=?",
                    (detail[:300], _now(), r["id"]),
                )
                res["errors"] += 1
        return res

    res["skipped"] = db.one(
        "SELECT COUNT(*) n FROM alt_downloads WHERE status='pending'"
    )["n"]
    return res


async def refresh_downloads() -> dict:
    """Actualiza el estado de lo enviado a Transmission."""
    client_name = _alt_client()
    if client_name != "transmission":
        return {"ok": False, "error": "El cliente configurado no es Transmission."}
    rows = db.q(
        "SELECT id, external_id, release_name FROM alt_downloads WHERE client='transmission' AND external_id IS NOT NULL"
    )
    if not rows:
        return {"ok": True, "updated": 0}
    try:
        client = _transmission_client()
        remote = await client.status()
        await client.close()
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}
    by_hash = {str(t.get("hashString") or "").lower(): t for t in remote}
    updated = 0
    for r in rows:
        t = by_hash.get(str(r["external_id"]).lower())
        if not t:
            continue
        status_code = int(t.get("status") or 0)
        pct = float(t.get("percentDone") or 0)
        err_code = int(t.get("error") or 0)
        if err_code:
            status = "error"
            error = t.get("errorString") or f"Transmission error {err_code}"
        elif status_code == 6 or pct >= 1:
            status = "done"
            error = None
        elif status_code in (1, 2, 3, 4, 5):
            status = "downloading"
            error = None
        else:
            status = "pending"
            error = None
        db.x(
            "UPDATE alt_downloads SET status=?, error=?, updated_at=? WHERE id=?",
            (status, error, _now(), r["id"]),
        )
        updated += 1
    return {"ok": True, "updated": updated, "remote": len(remote)}


def export_ed2k(dl_id: int) -> tuple[bool, str]:
    row = db.one("SELECT * FROM alt_downloads WHERE id=?", (dl_id,))
    if not row:
        return False, "Descarga no encontrada"
    if row.get("link_type") != "ed2k" or not row.get("link"):
        return False, "Esa descarga no tiene enlace eD2k"
    try:
        from .exports import write_ed2k_outbox

        name = f"{row['title']} - {row['release_name']}" if row.get("release_name") else row["title"]
        path = write_ed2k_outbox(outbox_dir(), name, [row["link"]])
        return True, str(path)
    except Exception as exc:  # noqa: BLE001
        return False, f"No se pudo exportar: {exc}"


def export_downloads_ed2k(ids: list[int] | None = None) -> tuple[int, str]:
    """Exporta a .ed2k todos los enlaces eD2k pendientes (o los ids indicados)."""
    try:
        from .exports import write_ed2k_outbox
    except Exception as exc:  # noqa: BLE001
        return 0, str(exc)
    if ids:
        placeholders = ",".join("?" * len(ids))
        rows = db.q(
            f"SELECT * FROM alt_downloads WHERE id IN ({placeholders}) AND link_type='ed2k' AND link IS NOT NULL",
            ids,
        )
    else:
        rows = db.q(
            "SELECT * FROM alt_downloads WHERE link_type='ed2k' AND link IS NOT NULL "
            "AND status IN ('pending','error') ORDER BY id"
        )
    n = 0
    last = ""
    try:
        for r in rows:
            name = f"{r['title']} - {r['release_name']}" if r.get("release_name") else r["title"]
            last = str(write_ed2k_outbox(outbox_dir(), name, [r["link"]]))
            n += 1
    except Exception as exc:  # noqa: BLE001
        return n, f"Error al exportar: {exc}"
    return n, last



def import_torrent(data: bytes, filename: str = "") -> dict:
    """Importa un .torrent (descargado a mano o de otra fuente) y lo deja listo.

    Crea una ficha `local` con un release cuyo enlace es el magnet derivado del
    propio .torrent (info_hash + trackers). Así se puede encolar y enviar a
    Transmission aunque WolfTorrent no nos haya dado el archivo por Turnstile.
    """
    from .bencode import parse_torrent

    if not data:
        raise ValueError("El archivo .torrent está vacío.")
    try:
        meta = parse_torrent(data)
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"No es un .torrent válido: {exc}") from exc
    if not meta.info_hash:
        raise ValueError("El .torrent no tiene info_hash.")
    now = _now()
    title = models.clean_title(meta.name) or models.clean_title(filename) or "Torrent importado"
    title = re.sub(r"\.(mkv|mp4|avi|mov|ts|m2ts|wmv|flv|webm|iso)$", "", title, flags=re.I)
    quality = models.parse_quality(title)
    kind = "movie" if not meta.is_multi_file else "other"
    rel_kind = "movie" if not meta.is_multi_file else "season_pack"
    item = Item(
        source="local",
        external_id=meta.info_hash,
        kind=kind,
        title=title,
        base_title=title,
        url="",
        added_at=now,
        releases=[
            Release(
                source="local",
                release_key=meta.info_hash,
                title=title,
                release_name=title,
                kind=rel_kind,
                quality=quality,
                size_bytes=meta.total_size,
                added_at=now,
                url="",
                links=[Link(type="magnet", url=meta.magnet, filename=title, size=meta.total_size)],
                meta={
                    "info_hash": meta.info_hash,
                    "files": len(meta.files),
                    "trackers": meta.trackers[:8],
                    "imported": True,
                    "orig_filename": filename,
                },
            )
        ],
        raw={
            "torrent": {
                "name": meta.name,
                "info_hash": meta.info_hash,
                "total_size": meta.total_size,
                "files": meta.files[:80],
                "trackers": meta.trackers[:8],
            }
        },
    )
    res = _upsert_items([item], now)
    item_id = res["item_ids"][0]
    rel = db.one(
        "SELECT id FROM alt_releases WHERE item_id=? AND release_key=?",
        (item_id, meta.info_hash),
    )
    return {
        "item_id": item_id,
        "release_id": int(rel["id"]) if rel else None,
        "title": title,
        "info_hash": meta.info_hash,
        "size_bytes": meta.total_size,
        "files": len(meta.files),
        "trackers": meta.trackers,
        "magnet": meta.magnet,
    }

def last_scan_payload() -> dict | None:
    row = db.one("SELECT payload FROM alt_cache WHERE key='last_scan'")
    return _json(row["payload"], None) if row else None
