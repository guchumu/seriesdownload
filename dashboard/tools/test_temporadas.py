"""Regresión de La Voz (Atresplayer): temporadas por año y capítulos duplicados.

    cd dashboard && .venv/bin/python tools/test_temporadas.py

Usa una BD temporal; no toca data/app.db ni la red.
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from collections import Counter
from pathlib import Path

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="sd_test_")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import db, plugins, service  # noqa: E402
from app.plugins.base import EpisodeInfo, PluginError  # noqa: E402

db.init()

# Lo que lista hoy Atresplayer: 2019 (24) … 2026 (13) = 119, T1 = 2019 … T8 = 2026.
CAPS = dict(zip(range(2019, 2027), [24, 13, 13, 13, 14, 15, 14, 13]))
TOTAL = sum(CAPS.values())


def browse() -> list[EpisodeInfo]:
    return [EpisodeInfo(season=y - 2018, number=n, title=f"La Voz {y} - P{n}: Gala",
                        external_id=f"e{y}-{n}", url=f"https://x/{y}/{n}")
            for y, c in CAPS.items() for n in range(1, c + 1)]


class FakeAtres:
    full_listing = True
    fail = False

    def __init__(self, platform):
        pass

    async def refresh(self, series):
        if FakeAtres.fail:
            raise PluginError("sin red")
        return browse()


plugins.get = lambda platform: FakeAtres(platform)


def nueva_serie() -> int:
    db.x("DELETE FROM series")
    return db.x("INSERT INTO series(platform_key,external_id,title,url,monitored,added_at)"
                " VALUES ('atresplayer','lavoz','La Voz','https://x',0,?)", (db.now(),))


def fila(sid, season, number, year, n, status="new", got=0, file=None, eid=None, title=None):
    return db.x(
        "INSERT INTO episodes(series_id,season,number,title,external_id,url,status,got,file)"
        " VALUES (?,?,?,?,?,?,?,?,?)",
        (sid, season, number, title or f"La Voz {year} - P{n}: Gala",
         f"e{year}-{n}" if eid is None else eid, "u", status, got, file))


def encolar(eid: int, status: str = "pending"):
    db.x("INSERT INTO jobs(episode_id,status,created_at,position) VALUES (?,?,?,1)",
         (eid, status, db.now()))
    db.x("UPDATE episodes SET status=? WHERE id=?",
         ("downloading" if status == "running" else "queued", eid))


def rota_134(sid, en_cola=False) -> None:
    """Estado tras .19: 119 en su sitio + 15 copias en los huecos de la numeración vieja
    (T8E14-24 = 2019 P14-24, T2E14 = 2025 P14, T3E14-15 = 2024 P14-15, T4E14 = 2023 P14)."""
    for y, c in CAPS.items():
        for n in range(1, c + 1):
            rid = fila(sid, y - 2018, n, y, n)
            if en_cola:
                encolar(rid)
    copias = [(8, y_n) for y_n in [(2019, n) for n in range(14, 25)]]
    copias += [(2, (2025, 14)), (3, (2024, 14)), (3, (2024, 15)), (4, (2023, 14))]
    for season, (y, n) in copias:
        rid = fila(sid, season, n, y, n)
        if en_cola:
            encolar(rid)


def comprobar(sid) -> None:
    asyncio.run(service.refresh_series(sid))


def resumen(sid) -> dict:
    rows = db.q("SELECT * FROM episodes WHERE series_id=?", (sid,))
    por_temp: dict[int, list[dict]] = {}
    for r in rows:
        por_temp.setdefault(r["season"], []).append(r)
    return {"total": len(rows), "temps": por_temp,
            "eids": Counter(r["external_id"] for r in rows)}


def assert_bien(sid, total=TOTAL) -> dict:
    r = resumen(sid)
    assert r["total"] == total, r["total"]
    for y, c in CAPS.items():
        t = r["temps"][y - 2018]
        assert all(f"La Voz {y}" in e["title"] for e in t), (y, [e["title"] for e in t])
        assert sorted(e["number"] for e in t)[:c] == list(range(1, c + 1)), y
    assert len(r["temps"][8]) == 13 and len(r["temps"][1]) == 24
    assert max(r["eids"].values()) == 1, "external_id repetido"
    grupos = service.season_groups(service.episodes_of(sid))
    assert [g["season"] for g in grupos] == list(range(8, 0, -1))
    for g in grupos:
        assert all(e["season"] == g["season"] for e in g["items"])
    return r


def test_134_libres():
    sid = nueva_serie()
    rota_134(sid)
    assert resumen(sid)["total"] == 134
    assert sum("2019" in e["title"] for e in resumen(sid)["temps"][8]) == 11
    comprobar(sid)
    assert_bien(sid)


def test_134_todo_en_cola():
    """El caso que .21 no arreglaba: las copias también estaban en la cola."""
    sid = nueva_serie()
    rota_134(sid, en_cola=True)
    comprobar(sid)
    assert_bien(sid)
    jobs = db.one("SELECT COUNT(*) n FROM jobs j JOIN episodes e ON e.id=j.episode_id"
                  " WHERE e.series_id=?", (sid,))["n"]
    assert jobs == TOTAL, jobs


def test_copia_en_cola_original_libre():
    sid = nueva_serie()
    rota_134(sid)
    t8_2019 = db.q("SELECT id FROM episodes WHERE series_id=? AND season=8 AND number>=14", (sid,))
    for r in t8_2019:
        encolar(r["id"])
    comprobar(sid)
    r = assert_bien(sid)
    t1 = {e["number"]: e for e in r["temps"][1]}
    assert all(t1[n]["status"] == "queued" for n in range(14, 25))


def test_bajado_en_la_copia_se_conserva():
    sid = nueva_serie()
    rota_134(sid)
    rid = db.one("SELECT id FROM episodes WHERE series_id=? AND season=8 AND number=20", (sid,))["id"]
    db.x("UPDATE episodes SET got=1, status='done', file='/x/LaVoz.S08E20.mp4' WHERE id=?", (rid,))
    comprobar(sid)
    r = assert_bien(sid)
    e = next(e for e in r["temps"][1] if e["number"] == 20)
    assert e["id"] == rid and e["got"] == 1 and e["file"]


def test_titulos_2019_en_t8_con_ids_viejos():
    """Títulos «La Voz 2019» con season=8 e ids que la plataforma ya no da."""
    sid = nueva_serie()
    for y, c in CAPS.items():
        for n in range(1, c + 1):
            season = 2027 - y  # numeración invertida antigua: 2019 en T8
            fila(sid, season, n, y, n, eid=f"viejo-{y}-{n}")
    # Bajado con otro título pero mismo año y programa: es 2019 P3 y conserva lo bajado.
    db.x("UPDATE episodes SET title='La Voz 2019 - Programa 3 (bajado)', got=1, status='done',"
         " file='/x/a.mp4' WHERE series_id=? AND external_id='viejo-2019-3'", (sid,))
    # Libre sin casar: se borra.
    db.x("UPDATE episodes SET title='La Voz 2019 - Avance' WHERE series_id=?"
         " AND external_id='viejo-2019-5'", (sid,))
    comprobar(sid)
    r = assert_bien(sid)
    t1 = {e["number"]: e for e in r["temps"][1]}
    assert t1[3]["got"] == 1 and t1[3]["external_id"] == "e2019-3"
    assert t1[3]["title"] == "La Voz 2019 - P3: Gala"
    assert t1[1]["external_id"] == "e2019-1"


def test_bajado_sin_casar_va_a_su_anio():
    """Un bajado que ya no existe y no se puede casar: va a la temporada de su año."""
    sid = nueva_serie()
    rota_134(sid)
    fila(sid, 8, 30, 2019, 0, status="done", got=1, file="/x/e.mp4", eid="viejo-especial",
         title="La Voz 2019 - Especial Navidad")
    comprobar(sid)
    r = resumen(sid)
    assert r["total"] == TOTAL + 1, r["total"]
    assert len(r["temps"][8]) == 13 and all("2026" in e["title"] for e in r["temps"][8])
    esp = next(e for e in r["temps"][1] if e["external_id"] == "viejo-especial")
    assert esp["number"] == 30 and esp["got"] == 1


def test_titulos_2019_en_t8_mismo_id():
    """Mismo id pero season=8: la lista fresca manda."""
    sid = nueva_serie()
    for y, c in CAPS.items():
        for n in range(1, c + 1):
            fila(sid, 2027 - y, n, y, n)
    comprobar(sid)
    assert_bien(sid)


def test_descargando_no_se_toca():
    sid = nueva_serie()
    rota_134(sid)
    rid = db.one("SELECT id FROM episodes WHERE series_id=? AND season=8 AND number=24", (sid,))["id"]
    encolar(rid, "running")
    comprobar(sid)
    r = resumen(sid)
    assert r["total"] == TOTAL, r["total"]
    assert any(e["id"] == rid for e in r["temps"][8]), "se movió mientras se bajaba"
    db.x("UPDATE jobs SET status='done' WHERE episode_id=?", (rid,))
    db.x("UPDATE episodes SET status='done', got=1, file='/x/b.mp4' WHERE id=?", (rid,))
    comprobar(sid)
    r = assert_bien(sid)
    assert next(e for e in r["temps"][1] if e["number"] == 24)["got"] == 1


def test_reparar_sin_red():
    sid = nueva_serie()
    rota_134(sid, en_cola=True)
    FakeAtres.fail = True
    try:
        msg = asyncio.run(service.repair_series(sid))
    finally:
        FakeAtres.fail = False
    assert "134 → 119" in msg, msg
    assert_bien(sid)


def test_reparar_boton():
    sid = nueva_serie()
    rota_134(sid)
    msg = asyncio.run(service.repair_series(sid))
    assert "134 → 119" in msg and "T8: 13" in msg and "T1: 24" in msg, msg
    assert_bien(sid)


def test_idempotente():
    sid = nueva_serie()
    rota_134(sid, en_cola=True)
    comprobar(sid)
    antes = db.q("SELECT id, season, number, status FROM episodes WHERE series_id=? ORDER BY id", (sid,))
    comprobar(sid)
    assert antes == db.q("SELECT id, season, number, status FROM episodes WHERE series_id=?"
                         " ORDER BY id", (sid,))


def test_plataforma_parcial_no_borra():
    """Plugins sin catálogo completo: no se borran capítulos que no salgan."""
    sid = nueva_serie()
    fila(sid, 1, 99, 2019, 99, eid="otro")
    n = service.upsert_episodes(sid, browse()[:5], track=False, completa=False)
    assert len(n) == 5
    assert db.one("SELECT COUNT(*) n FROM episodes WHERE series_id=?", (sid,))["n"] == 6


if __name__ == "__main__":
    fallos = 0
    for nombre, fn in list(globals().items()):
        if nombre.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"ok    {nombre}")
            except AssertionError as exc:
                fallos += 1
                print(f"FALLO {nombre}: {exc!r}")
    sys.exit(1 if fallos else 0)
