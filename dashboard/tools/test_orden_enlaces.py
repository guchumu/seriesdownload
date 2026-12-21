"""Regresión: cada fila (temporada, número) descarga SU capítulo, liste la plataforma
de más nuevo a más viejo o al revés.

    cd dashboard && .venv/bin/python tools/test_orden_enlaces.py

Usa una BD temporal; no toca data/app.db ni la red.
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from pathlib import Path

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="sd_test_")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import db, plugins, service  # noqa: E402
from app.plugins import atresplayer  # noqa: E402
from app.plugins.base import EpisodeInfo  # noqa: E402

db.init()

# A = capítulo 3 (el más nuevo), C = capítulo 1. La API los da de más nuevo a más viejo.
API = [("A", 3), ("B", 2), ("C", 1)]


def lista(orden=API) -> list[EpisodeInfo]:
    return [EpisodeInfo(season=1, number=n, title=f"Capítulo {n}", external_id=eid,
                        url=f"https://x/cap-{n}_{eid}") for eid, n in orden]


class Fake:
    full_listing = True
    infos: list[EpisodeInfo] = []

    def __init__(self, platform):
        pass

    async def refresh(self, series):
        return Fake.infos


plugins.get = lambda platform: Fake(platform)


def nueva_serie() -> int:
    db.x("DELETE FROM series")
    return db.x("INSERT INTO series(platform_key,external_id,title,url,monitored,added_at)"
                " VALUES ('atresplayer','s','Serie','https://x',0,?)", (db.now(),))


def fila(sid, number, eid, url, title=None, **extra) -> int:
    cols = {"series_id": sid, "season": 1, "number": number, "title": title or f"Capítulo {number}",
            "external_id": eid, "url": url, "status": "new", **extra}
    return db.x(f"INSERT INTO episodes({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                tuple(cols.values()))


def comprobar(sid, infos=None, completa=True) -> None:
    Fake.infos = lista() if infos is None else infos
    Fake.full_listing = completa
    asyncio.run(service.refresh_series(sid))


def por_numero(sid) -> dict[int, dict]:
    return {e["number"]: e for e in service.episodes_of(sid)}


def assert_casan(sid) -> None:
    """La fila con número N tiene el id y la URL del capítulo N (orden DESC de la ficha)."""
    filas = service.episodes_of(sid)
    assert [e["number"] for e in filas] == [3, 2, 1], [e["number"] for e in filas]
    for e in filas:
        eid = {3: "A", 2: "B", 1: "C"}[e["number"]]
        assert e["external_id"] == eid, (e["number"], e["external_id"])
        assert e["url"] == f"https://x/cap-{e['number']}_{eid}", (e["number"], e["url"])
        assert e["title"] == f"Capítulo {e['number']}", (e["number"], e["title"])


def test_alta_nueva_mas_reciente_primero():
    sid = nueva_serie()
    comprobar(sid)
    assert_casan(sid)


def test_alta_nueva_mas_antiguo_primero():
    sid = nueva_serie()
    comprobar(sid, lista(list(reversed(API))))
    assert_casan(sid)


def test_numeracion_invertida_guardada():
    """Filas de una versión vieja: el hueco 1 tenía el capítulo 3 y viceversa."""
    sid = nueva_serie()
    fila(sid, 1, "A", "https://x/cap-3_A", title="Capítulo 3")
    fila(sid, 2, "B", "https://x/cap-2_B")
    fila(sid, 3, "C", "https://x/cap-1_C", title="Capítulo 1")
    comprobar(sid)
    assert_casan(sid)


def test_bajado_viaja_con_su_capitulo():
    sid = nueva_serie()
    rid = fila(sid, 1, "A", "https://x/cap-3_A", title="Capítulo 3",
               got=1, status="done", file="/x/cap3.mp4")
    fila(sid, 3, "C", "https://x/cap-1_C", title="Capítulo 1")
    comprobar(sid)
    assert_casan(sid)
    e3 = por_numero(sid)[3]
    assert e3["id"] == rid and e3["got"] == 1 and e3["file"] == "/x/cap3.mp4"
    assert por_numero(sid)[1]["got"] == 0


def test_url_desfasada_en_la_fila():
    """external_id correcto pero URL de otro capítulo: Comprobar la corrige."""
    sid = nueva_serie()
    fila(sid, 3, "A", "https://x/cap-1_C")
    fila(sid, 1, "C", "https://x/cap-3_A")
    comprobar(sid)
    assert_casan(sid)


def test_filas_sin_id_casan_por_url():
    """Filas antiguas sin external_id: la URL dice quién son, no el hueco."""
    sid = nueva_serie()
    r3 = fila(sid, 1, "", "https://x/cap-3_A/", title="Título viejo X",
              got=1, status="done", file="/x/cap3.mp4")
    r1 = fila(sid, 3, "", "https://x/cap-1_C", title="Título viejo Y", status="queued")
    comprobar(sid)
    assert_casan(sid)
    filas = por_numero(sid)
    assert filas[3]["id"] == r3 and filas[3]["got"] == 1
    assert filas[1]["id"] == r1 and filas[1]["got"] == 0 and filas[1]["status"] == "queued"


def test_sin_external_id_en_la_plataforma():
    """Plugins sin ids: la URL identifica; el hueco con algo bajado no cambia de capítulo."""
    sid = nueva_serie()
    rid = fila(sid, 3, "", "https://x/cap-1_C", title="Título viejo",
               got=1, status="done", file="/x/cap1.mp4")
    infos = [EpisodeInfo(season=1, number=n, title=f"Capítulo {n}", external_id="",
                         url=f"https://x/cap-{n}_{e}") for e, n in API]
    service.upsert_episodes(sid, infos, track=False, completa=False)
    r = db.one("SELECT * FROM episodes WHERE id=?", (rid,))
    assert r["url"] == "https://x/cap-1_C" and r["title"] == "Capítulo 1", dict(r)
    assert r["number"] == 3 and r["got"] == 1


def test_hueco_ocupado_por_otro_no_se_pisa():
    """Plataforma sin catálogo completo: el hueco 3 lo tiene otro capítulo (otro id);
    no se le cambia la identidad para meterle la URL del capítulo 3."""
    sid = nueva_serie()
    rid = fila(sid, 3, "Z", "https://x/especial_Z", title="Especial",
               got=1, status="done", file="/x/esp.mp4")
    comprobar(sid, completa=False)
    z = db.one("SELECT * FROM episodes WHERE id=?", (rid,))
    assert z["external_id"] == "Z" and z["url"] == "https://x/especial_Z", dict(z)
    assert z["got"] == 1 and z["file"] == "/x/esp.mp4"
    for e in service.episodes_of(sid):
        assert e["external_id"] == "Z" or e["url"].endswith("_" + e["external_id"]), dict(e)


def test_descargando_bloquea_y_luego_se_recoloca():
    """Una fila bajándose no se mueve; en la siguiente comprobación todo casa."""
    sid = nueva_serie()
    ra = fila(sid, 1, "A", "https://x/cap-3_A", title="Capítulo 3")
    fila(sid, 3, "C", "https://x/cap-1_C", title="Capítulo 1")
    db.x("INSERT INTO jobs(episode_id,status,created_at,position) VALUES (?,?,?,1)",
         (ra, "running", db.now()))
    comprobar(sid)
    for e in service.episodes_of(sid):
        assert e["url"].endswith("_" + e["external_id"]), (e["number"], e["external_id"], e["url"])
    db.x("UPDATE jobs SET status='done' WHERE episode_id=?", (ra,))
    comprobar(sid)
    assert_casan(sid)


def _items(titulos_ids):
    return [{"title": t, "contentId": cid, "link": {"url": f"/s/t1/{slug}_{cid}/"}}
            for t, slug, cid in titulos_ids]


def test_atresplayer_sin_numero_en_titulo():
    """Títulos sin «Capítulo N» y fila de más nuevo a más viejo: el número sale del slug
    o, si no, del orden cronológico del contentId, nunca de la posición en la fila."""
    nuevo_primero = _items([
        ("La boda", "la-boda", "6a9ff457b7d2d00007081072"),
        ("El viaje", "el-viaje", "6a9ff457b7d2d00007081071"),
        ("El principio", "el-principio", "6a9ff457b7d2d00007081070"),
    ])
    nums = atresplayer.episode_numbers(nuevo_primero)
    assert nums == [3, 2, 1], nums
    assert atresplayer.episode_numbers(list(reversed(nuevo_primero))) == [1, 2, 3]

    con_slug = _items([
        ("Gran final", "capitulo-3", "6a9ff457b7d2d00007081072"),
        ("Semifinal", "programa-2-semifinal", "6a9ff457b7d2d00007081071"),
        ("Inicio", "capitulo-1", "6a9ff457b7d2d00007081070"),
    ])
    assert atresplayer.episode_numbers(con_slug) == [3, 2, 1]

    mezcla = _items([
        ("Especial", "especial", "6a9ff457b7d2d00007081075"),
        ("Capítulo 2", "capitulo-2", "6a9ff457b7d2d00007081071"),
        ("Capítulo 1", "capitulo-1", "6a9ff457b7d2d00007081070"),
    ])
    assert atresplayer.episode_numbers(mezcla) == [3, 2, 1]


def test_atresplayer_titulos_con_numero():
    items = _items([
        ("La Voz 2026 - P14: La gran final", "programa-14-la-gran-final", "6a9ff457b7d2d00007081070"),
        ("La Voz 2026 - P13: Semifinal", "programa-13-semifinal", "6a9ff457b7d2d0000708106f"),
        ("Programa 1: Audiciones", "programa-1", "6a9ff457b7d2d00007081063"),
    ])
    assert atresplayer.episode_numbers(items) == [14, 13, 1]


if __name__ == "__main__":
    fallos = 0
    for nombre, fn in list(globals().items()):
        if nombre.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"ok    {nombre}")
            except Exception as exc:  # noqa: BLE001
                fallos += 1
                print(f"FALLO {nombre}: {exc!r}")
    sys.exit(1 if fallos else 0)
