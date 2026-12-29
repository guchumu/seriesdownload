"""Pruebas de integración del servicio del camino alternativo (sin red)."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import httpx

from app import db
from app.alt import service
from app.alt.models import Item, Link, Release
from app.alt.transmission import TransmissionClient


def mk_item(
    *,
    source="hispashare",
    ext="1",
    title="Mi Serie (Temporada 1)",
    base="Mi Serie",
    original="My Show",
    kind="series",
    date=None,
    releases=None,
):
    from app.alt import models

    date = date or models.now_iso()
    item = Item(
        source=source,
        external_id=ext,
        kind=kind,
        title=title,
        base_title=base,
        url=f"https://example.test/item/{ext}",
        original_title=original,
        year=2026,
        added_at=date,
    )
    item.releases = releases if releases is not None else [
        Release(
            source=source,
            release_key=ext + "-1",
            title=title,
            release_name="Mi.Serie.1x01.Piloto.1080p.WEBRip.mkv",
            kind="episode",
            season=1,
            episode=1,
            quality="1080p",
            size_bytes=1_000_000_000,
            added_at=date,
            url=item.url,
            links=[Link(type="ed2k", url="ed2k://|file|Mi.Serie.1x01.Piloto.1080p.WEBRip.mkv|1000000000|0123456789ABCDEF0123456789ABCDEF|/", filename="Mi.Serie.1x01.Piloto.1080p.WEBRip.mkv", size=1_000_000_000)],
            meta={"release_info": "WEBRip 1080p", "format": "mkv", "version_index": 0},
        )
    ]
    return item


class FakeClient:
    def __init__(self, items=None, fail=False, series_item=None):
        self.items = items or []
        self.fail = fail
        self.series_item = series_item
        self.closed = False
        self.search_calls = []

    async def fetch_new(self, pages=1):
        if self.fail:
            raise RuntimeError("red caída")
        return list(self.items)

    async def search(self, q, pages=1):
        self.search_calls.append((q, pages))
        return [it for it in self.items if q.lower() in (it.base_title or "").lower()]

    async def fetch_series(self, url):
        return self.series_item

    async def close(self):
        self.closed = True


class AltServiceTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._old = (db.DATA, db.DB_PATH, db.SERIES_DIR, db.COOKIES_DIR)
        db.DATA = Path(self.tmp.name)
        db.DB_PATH = db.DATA / "app.db"
        db.SERIES_DIR = db.DATA / "Series"
        db.COOKIES_DIR = db.DATA / "cookies"
        db.SERIES_DIR.mkdir(parents=True, exist_ok=True)
        db.COOKIES_DIR.mkdir(parents=True, exist_ok=True)
        self._old_outbox = service.OUTBOX_DIR
        service.OUTBOX_DIR = db.DATA / "alt" / "outbox"
        db.init()
        db.set_setting("alt_wolf_enabled", "0")
        db.set_setting("alt_hispa_enabled", "1")
        db.set_setting("alt_auto_scan", "0")
        db.set_setting("alt_client", "")
        db.set_setting("alt_notify", "0")
        db.set_setting("alt_export_dir", str(service.OUTBOX_DIR))

    def tearDown(self):
        service.OUTBOX_DIR = self._old_outbox
        db.DATA, db.DB_PATH, db.SERIES_DIR, db.COOKIES_DIR = self._old
        self.tmp.cleanup()

    async def test_upsert_and_follow_hits(self):
        # Un seguimiento manual antes del escaneo: debe recibir hit y auto-encolar.
        fid = service.follow_manual("Mi Serie", auto=True, quality="1080p")
        self.assertTrue(fid)
        with mock.patch.object(service, "_source_client", return_value=FakeClient([mk_item()])):
            res = await service.scan_all(force=True)
        self.assertTrue(res["ok"])
        self.assertEqual(res["sources"]["hispashare"]["new_releases"], 1)
        follows = service.list_follows()
        self.assertEqual(follows[0]["new_count"], 1)
        self.assertEqual(follows[0]["items_count"], 1)
        stats = service.stats()
        self.assertEqual(stats["items"], 1)
        self.assertEqual(stats["releases"], 1)
        self.assertEqual(stats["pending_downloads"], 1)
        dl = service.list_downloads()[0]
        self.assertEqual(dl["link_type"], "ed2k")
        self.assertEqual(dl["status"], "pending")
        self.assertEqual(dl["client"], "")
        self.assertIn("Sin cliente", dl["hint"])
        # Segunda pasada: no duplica release, ni hit, ni descarga.
        with mock.patch.object(service, "_source_client", return_value=FakeClient([mk_item()])):
            res2 = await service.scan_all(force=True)
        self.assertEqual(res2["sources"]["hispashare"]["new_releases"], 0)
        self.assertEqual(service.stats()["releases"], 1)
        self.assertEqual(service.stats()["pending_downloads"], 1)
        self.assertEqual(service.list_follows()[0]["new_count"], 1)

    async def test_follow_quality_filter(self):
        service.follow_manual("Mi Serie", auto=True, quality="4K")
        with mock.patch.object(service, "_source_client", return_value=FakeClient([mk_item()])):
            await service.scan_all(force=True)
        self.assertEqual(service.stats()["pending_downloads"], 0)
        self.assertEqual(service.list_follows()[0]["new_count"], 1)

    async def test_aux_release_is_skipped(self):
        item = mk_item()
        sub = Release(
            source="hispashare", release_key="sub-1", title=item.title,
            release_name="Mi.Serie.1x01.srt", kind="other", added_at=item.added_at,
            links=[Link(type="ed2k", url="ed2k://|file|Mi.Serie.1x01.srt|10|AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA|/")],
        )
        item.releases.append(sub)
        with mock.patch.object(service, "_source_client", return_value=FakeClient([item])):
            await service.scan_all(force=True)
        names = [r["release_name"] for r in service.list_items(limit=5)[0]["releases"]]
        self.assertEqual(names, ["Mi.Serie.1x01.Piloto.1080p.WEBRip.mkv"])

    async def test_queue_export_and_cancel(self):
        with mock.patch.object(service, "_source_client", return_value=FakeClient([mk_item()])):
            await service.scan_all(force=True)
        item = service.list_items(limit=5)[0]
        rid = item["releases"][0]["id"]
        ids = service.enqueue_releases([rid])
        self.assertEqual(len(ids), 1)
        # Encolar dos veces no duplica.
        self.assertEqual(service.enqueue_releases([rid]), ids)
        ok, path = service.export_ed2k(ids[0])
        self.assertTrue(ok)
        content = Path(path).read_text("utf-8")
        self.assertTrue(content.startswith("ed2k://|file|Mi.Serie.1x01"))
        self.assertTrue(content.endswith("\n"))
        self.assertIn("Mi_Serie", Path(path).name)
        service.download_cancel(ids[0])
        self.assertEqual(service.list_downloads()[0]["status"], "cancelled")
        service.download_delete(ids[0])
        self.assertEqual(service.list_downloads(), [])

    async def test_follow_crud_and_mark_seen(self):
        fid = service.follow_manual("Otra Serie", auto=False)
        self.assertEqual(len(service.list_follows()), 1)
        service.follow_set_auto(fid, True)
        self.assertEqual(service.list_follows()[0]["auto"], 1)
        service.follow_set_quality(fid, "720p")
        self.assertEqual(service.list_follows()[0]["quality"], "720p")
        service.follow_set_quality(fid, "inventada")
        self.assertEqual(service.list_follows()[0]["quality"], "")
        service.follow_toggle(fid, "active")
        self.assertEqual(service.list_follows()[0]["active"], 0)
        service.follow_delete(fid)
        self.assertEqual(service.list_follows(), [])

    async def test_search_both_sources_and_persist(self):
        w = mk_item(source="wolftorrent", ext="w1", title="Mi Serie - 1ª Temporada [1080p]", base="Mi Serie", kind="series",
                    releases=[Release(source="wolftorrent", release_key="c1", title="Mi Serie - 1ª Temporada [1080p]",
                                      release_name="Mi Serie - 1x01 [HDTV-1080p]", kind="episode", season=1, episode=1,
                                      quality="1080p", size_bytes=500_000_000, added_at="2026-12-28T09:00:00Z",
                                      url="https://wolftorrent.test/serie/w1", meta={"quality_raw": "HDTV-1080p"})])
        h = mk_item()
        with mock.patch.object(service, "_source_client", side_effect=lambda src: FakeClient([w] if src == "wolftorrent" else [h])):
            # activar ambas fuentes para la búsqueda
            db.set_setting("alt_wolf_enabled", "1")
            res = await service.search_all("mi serie")
        self.assertEqual(res["counts"], {"wolftorrent": 1, "hispashare": 1})
        self.assertEqual(res["errors"], [])
        self.assertEqual(len(res["items"]), 2)
        self.assertEqual({i["source"] for i in res["items"]}, {"wolftorrent", "hispashare"})
        # Los resultados quedan guardados y se pueden seguir.
        self.assertEqual(service.stats()["items"], 2)
        fid = service.follow_from_item(res["items"][0]["id"])
        self.assertTrue(fid)
        # El mismo seguimiento casa con el ítem de la otra fuente (título original).
        self.assertEqual(service.list_follows()[0]["items_count"], 2)

    async def test_import_torrent_and_dedupe(self):
        from app.alt.bencode import make_torrent

        data = make_torrent("Peli.Importada.2026.1080p.mkv", b"x" * 2048, trackers=["udp://tracker.test:80/announce"])
        info = service.import_torrent(data, "peli.torrent")
        self.assertEqual(info["files"], 1)
        self.assertIsNotNone(info["release_id"])
        self.assertTrue(info["magnet"].startswith("magnet:?xt=urn:btih:"))
        item = service.get_item(info["item_id"])
        self.assertEqual(item["source"], "local")
        self.assertEqual(item["source_name"], "Importado")
        self.assertEqual(len(item["releases"]), 1)
        rel = item["releases"][0]
        self.assertEqual(rel["link_type"], "magnet")
        self.assertEqual(rel["release_key"], info["info_hash"])
        # Reimportar el mismo .torrent no duplica nada.
        info2 = service.import_torrent(data, "peli.torrent")
        self.assertEqual(info2["item_id"], info["item_id"])
        self.assertEqual(service.stats()["items"], 1)
        self.assertEqual(service.stats()["releases"], 1)
        # Se encola y, con Transmission, se envía el magnet.
        db.set_setting("alt_client", "transmission")
        ids = service.enqueue_releases([info["release_id"]])
        self.assertEqual(len(ids), 1)

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            self.assertEqual(body["method"], "torrent-add")
            self.assertIn("magnet:?xt=urn:btih:", body["arguments"]["filename"])
            return httpx.Response(200, json={"result": "success", "arguments": {
                "torrent-added": {"id": 9, "hashString": info["info_hash"], "name": "Peli Importada"},
            }})

        with mock.patch.object(service, "_transmission_client", side_effect=lambda: TransmissionClient(transport=httpx.MockTransport(handler))):
            res = await service.dispatch_pending()
        self.assertEqual(res["sent"], 1)
        self.assertEqual(service.list_downloads()[0]["status"], "sent")
        self.assertEqual(service.list_downloads()[0]["source"], "local")
        self.assertEqual(service.list_downloads()[0]["link_type"], "magnet")

    async def test_group_follow_and_quality_filters(self):
        from app.alt import models, tags as alt_tags

        def ep(key, n, qraw, date, quality="1080p"):
            return Release(
                source="wolftorrent", release_key=key, title="Mi Serie - 1ª Temporada [1080p]",
                release_name=f"Mi Serie - 1x{n:02d} [{qraw}]", kind="episode", season=1, episode=n,
                quality=quality, size_bytes=500_000_000, added_at=date,
                url=f"https://wolftorrent.test/serie/episodio/{key}", meta={"quality_raw": qraw},
            )

        old = "2026-12-01T10:00:00Z"
        now = models.now_iso()
        base = mk_item(
            source="wolftorrent", ext="w77", title="Mi Serie - 1ª Temporada [1080p]", base="Mi Serie",
            original=None, date=old,
            releases=[ep("c1", 1, "HDTV-1080p", old), ep("c2", 2, "HDTV-720p", old, "720p")],
        )
        with mock.patch.object(service, "_source_client", return_value=FakeClient([base])):
            await service.scan_all(force=True)
        item = service.list_items(limit=5)[0]
        groups = {g["label"]: g for g in item["groups"]}
        self.assertEqual(set(groups), {"HDTV-1080p", "HDTV-720p"})
        g1080 = groups["HDTV-1080p"]
        fid = service.follow_group_from_item(item["id"], g1080["key"], g1080["label"], auto=True)
        self.assertTrue(fid)
        # La ficha ahora tiene dos capítulos nuevos, uno de cada grupo.
        # Las fechas deben ser posteriores al alta del seguimiento.
        now2 = models.now_iso()
        new = mk_item(
            source="wolftorrent", ext="w77", title="Mi Serie - 1ª Temporada [1080p]", base="Mi Serie",
            original=None, date=now2,
            releases=[ep("c3", 3, "HDTV-1080p", now2), ep("c4", 4, "HDTV-720p", now2, "720p")],
        )
        res = service._upsert_items([new], now2)
        self.assertEqual(res["follow_hits"], 1)  # solo c3 es del grupo seguido
        self.assertEqual(len(res["auto_download_ids"]), 1)
        fl = service.list_follows()[0]
        self.assertTrue(fl["is_group"])
        self.assertEqual(fl["new_count"], 1)
        self.assertEqual(fl["hits_total"], 1)
        self.assertEqual(fl["items_count"], 1)
        self.assertEqual(fl["releases_count"], 2)  # c1 + c3
        self.assertIn("HDTV-1080p", fl["title"])
        # Ver el seguimiento de grupo deja solo los releases de ese grupo.
        only = service.list_items(follow_id=fid)
        self.assertEqual(len(only), 1)
        self.assertEqual({r["release_key"] for r in only[0]["releases"]}, {"c1", "c3"})
        # Filtros de calidad: OR dentro de dimensión, AND entre dimensiones.
        def keys_for(sel):
            its = service.list_items(quality_filters=alt_tags.parse_quality_string(sel))
            return {r["release_key"] for it in its for r in it["releases"]}
        self.assertEqual(keys_for("720p"), {"c2", "c4"})
        self.assertEqual(keys_for("1080p"), {"c1", "c3"})
        self.assertEqual(keys_for("HDTV"), {"c1", "c2", "c3", "c4"})
        self.assertEqual(keys_for("1080p,HDTV"), {"c1", "c3"})
        self.assertEqual(keys_for("720p,HDTV"), {"c2", "c4"})
        self.assertEqual(keys_for("WEBRip"), set())
        # Auto por etiqueta en seguimiento de título (100% compatible con el básico).
        service.follow_delete(fid)
        tfid = service.follow_manual("Mi Serie", auto=True, quality="HDTV")
        self.assertTrue(tfid)
        now3 = models.now_iso()
        res2 = service._upsert_items([mk_item(
            source="wolftorrent", ext="w77", title="Mi Serie - 1ª Temporada [1080p]", base="Mi Serie",
            original=None, date=now3,
            releases=[ep("c5", 5, "HDTV-1080p", now3)],
        )], now3)
        self.assertEqual(res2["follow_hits"], 1)
        self.assertEqual(len(res2["auto_download_ids"]), 1)
        self.assertEqual(service.list_follows()[0]["auto"], 1)

    async def test_group_follow_via_follow_scan(self):
        from app.alt import models

        def ep(key, n, qraw, date, quality="1080p"):
            return Release(
                source="wolftorrent", release_key=key, title="Mi Serie - 1ª Temporada [1080p]",
                release_name=f"Mi Serie - 1x{n:02d} [{qraw}]", kind="episode", season=1, episode=n,
                quality=quality, size_bytes=500_000_000, added_at=date,
                url=f"https://wolftorrent.test/serie/episodio/{key}", meta={"quality_raw": qraw},
            )

        db.set_setting("alt_wolf_enabled", "1")
        db.set_setting("alt_hispa_enabled", "0")
        old = "2026-12-01T10:00:00Z"
        initial = mk_item(
            source="wolftorrent", ext="w88", title="Mi Serie - 1ª Temporada [1080p]", base="Mi Serie",
            original=None, date=old, releases=[ep("c1", 1, "HDTV-1080p", old)],
        )
        with mock.patch.object(service, "_source_client", return_value=FakeClient([initial])):
            await service.scan_all(force=True)
        item = service.list_items(limit=5)[0]
        g = item["groups"][0]
        fid = service.follow_group_from_item(item["id"], g["key"], g["label"], auto=True)
        self.assertTrue(fid)
        soon = models.now_iso()
        full = mk_item(
            source="wolftorrent", ext="w88", title="Mi Serie - 1ª Temporada [1080p]", base="Mi Serie",
            original=None, date=soon,
            releases=[
                ep("c1", 1, "HDTV-1080p", old),
                ep("c2", 2, "HDTV-1080p", soon),
                ep("c3", 3, "HDTV-720p", soon, "720p"),
            ],
        )
        fake = FakeClient([initial], series_item=full)
        with mock.patch.object(service, "_source_client", return_value=fake):
            res = await service.scan_all(force=True)
        # El escaneo de seguimientos ha insertado 2 capítulos, pero solo c2 es
        # del grupo seguido; además se ha auto-encolado.
        self.assertEqual(res["follows"]["hits"], 1)
        self.assertEqual(len(res["follows"]["auto_download_ids"]), 1)
        fl = service.list_follows()[0]
        self.assertEqual(fl["new_count"], 1)
        self.assertEqual(fl["releases_count"], 2)  # c1 + c2
        self.assertEqual(service.stats()["pending_downloads"], 1)
        self.assertTrue(fake.closed)

    async def test_catalog_groups_protocols_and_title_detail(self):
        from app.alt import models

        def ep(source, key, n, qraw, name):
            return Release(
                source=source, release_key=key, title="Mi Serie", release_name=name,
                kind="episode", season=1, episode=n, quality="1080p",
                size_bytes=100, added_at=models.now_iso(), url="",
                links=[], meta={"quality_raw": qraw} if source == "wolftorrent" else {
                    "release_info": "Reescalado IA 1080p", "format": "mkv",
                    "codec_video": "x265", "codec_audio": "AAC",
                },
            )

        wolf = Item(
            source="wolftorrent", external_id="ws1", kind="series",
            title="Mi Serie - 1ª Temporada [1080p]", base_title="Mi Serie", url="u", year=2025,
            releases=[ep("wolftorrent", "w1", 1, "HDTV-1080p", "Mi Serie - 1x01 [HDTV-1080p]")],
        )
        hispa = Item(
            source="hispashare", external_id="hs1", kind="series",
            title="Mi Serie (Temporada 1)", base_title="Mi Serie", url="h", year=2025,
            poster="https://img/x.jpg", original_title="My Series",
            releases=[ep("hispashare", "h1", 1, "", "Mi.Serie.1x01.Reescalado.IA.1080p.x265-AAC.by.Locarro.mkv"),
                      ep("hispashare", "h2", 2, "", "Mi.Serie.1x02.Reescalado.IA.1080p.x265-AAC.by.Locarro.mkv")],
        )
        wmovie = Item(
            source="wolftorrent", external_id="wm1", kind="movie", title="Mi Peli", base_title="Mi Peli",
            url="m", year=2026, added_at=models.now_iso(),
            releases=[Release(source="wolftorrent", release_key="wm1", title="Mi Peli",
                              release_name="Mi Peli [1080p]", kind="movie", quality="1080p",
                              size_bytes=1000, added_at=models.now_iso(), meta={"quality_raw": "BluRay-1080p"})],
        )
        hmovie = Item(
            source="hispashare", external_id="hm1", kind="movie", title="Mi Peli", base_title="Mi Peli",
            url="hm", year=2026, added_at=models.now_iso(),
            releases=[Release(source="hispashare", release_key="hm1", title="Mi Peli",
                              release_name="Mi.Peli.2026.WEB-DL.1080p.x264-AC3.mkv", kind="movie",
                              quality="1080p", size_bytes=2000, added_at=models.now_iso(),
                              meta={"release_info": "WEB-DL 1080p", "format": "mkv",
                                    "codec_video": "x264", "codec_audio": "AC3"})],
        )
        # Mismo título en serie y película: deben quedar separados en el catálogo.
        dup_series = Item(
            source="wolftorrent", external_id="ds1", kind="series", title="Doble", base_title="Doble",
            url="d", year=2024,
            releases=[Release(source="wolftorrent", release_key="d1", title="Doble",
                              release_name="Doble - 1x01 [HDTV-720p]", kind="episode", season=1, episode=1,
                              quality="720p", added_at=models.now_iso(), meta={"quality_raw": "HDTV-720p"})],
        )
        dup_movie = Item(
            source="wolftorrent", external_id="dm1", kind="movie", title="Doble", base_title="Doble",
            url="dm", year=2024,
            releases=[Release(source="wolftorrent", release_key="dm1", title="Doble",
                              release_name="Doble [BluRay-1080p]", kind="movie", quality="1080p",
                              added_at=models.now_iso(), meta={"quality_raw": "BluRay-1080p"})],
        )
        service._upsert_items([wolf, hispa, wmovie, hmovie, dup_series, dup_movie], models.now_iso())

        items = service.list_items(limit=50)
        self.assertTrue(all(it["protocol"] in ("Torrent", "eMule") for it in items))
        groups = service.catalog_groups(items)
        by_key = {g["key"]: g for g in groups}
        self.assertIn("mi serie|s", by_key)
        self.assertIn("mi peli|m", by_key)
        self.assertIn("doble|s", by_key)
        self.assertIn("doble|m", by_key)

        serie = by_key["mi serie|s"]
        self.assertEqual(serie["clase"], "series")
        self.assertEqual(serie["protocols"], ["Torrent", "eMule"])
        self.assertEqual(serie["items_count"], 2)
        self.assertEqual(serie["episodes_count"], 2)
        self.assertEqual(serie["groups_count"], 2)
        self.assertEqual(serie["year"], 2025)
        self.assertTrue(serie["poster"])

        # Filtrada solo la fuente Torrent, la tarjeta conserva el año de la otra
        # ficha, pero solo muestra el protocolo/fuente que cumple el filtro.
        wolf_only = [it for it in items if service.catalog_key(it) == "mi serie|s" and it["source"] == "wolftorrent"]
        g2 = service.catalog_groups(wolf_only, items)[0]
        self.assertEqual(g2["year"], 2025)
        self.assertTrue(g2["poster"])
        self.assertEqual(g2["protocols"], ["Torrent"])
        self.assertEqual(g2["items_count"], 1)

        peli = by_key["mi peli|m"]
        self.assertEqual(peli["clase"], "movie")
        self.assertEqual(peli["protocols"], ["Torrent", "eMule"])
        self.assertEqual(peli["releases_count"], 2)
        self.assertEqual(peli["groups_count"], 0)

        # Ficha agregada de la serie: grupos de ambas fuentes con protocolo.
        t = service.title_detail("mi serie|s")
        self.assertIsNotNone(t)
        self.assertEqual(t["items_count"], 2)
        self.assertEqual(t["protocols"], ["Torrent", "eMule"])
        gkeys = {g["key"] for g in t["groups"]}
        self.assertEqual(len(gkeys), 2)
        for g in t["groups"]:
            self.assertTrue(g["protocols"])
            self.assertEqual(g["count"], len(g["releases"]))
        self.assertTrue(all(r["protocol"] in ("Torrent", "eMule") for g in t["groups"] for r in g["releases"]))

        # Ficha agregada de película: secciones Torrent / eMule.
        tm = service.title_detail("mi peli|m")
        self.assertEqual({s["protocol"] for s in tm["sections"]}, {"Torrent", "eMule"})
        self.assertEqual(sum(s["count"] for s in tm["sections"]), 2)

        self.assertIsNone(service.title_detail("no existe|m"))

    async def test_release_and_group_keep_all_ed2k_links(self):
        from app.alt import models

        ed2k1 = "ed2k://|file|Mi.Serie.1x01.1080p.mkv|100|AA|/"
        ed2k2 = "ed2k://|file|Mi.Serie.1x01.1080p.srt|2|BB|/"
        item = Item(
            source="hispashare", external_id="hs9", kind="series",
            title="Mi Serie (Temporada 1)", base_title="Mi Serie", url="h", year=2024,
            releases=[Release(
                source="hispashare", release_key="hs9r1", title="Mi Serie (Temporada 1)",
                release_name="Mi.Serie.1x01.1080p.mkv", kind="episode", season=1, episode=1,
                quality="1080p", size_bytes=100, added_at=models.now_iso(),
                links=[Link(type="ed2k", url=ed2k1), Link(type="ed2k", url=ed2k2)],
                meta={"release_info": "WEB-DL 1080p", "format": "mkv",
                      "codec_video": "x264", "codec_audio": "AAC"},
            ), Release(
                source="hispashare", release_key="hs9r2", title="Mi Serie (Temporada 1)",
                release_name="Mi.Serie.1x02.1080p.mkv", kind="episode", season=1, episode=2,
                quality="1080p", size_bytes=100, added_at=models.now_iso(),
                links=[Link(type="ed2k", url="ed2k://|file|Mi.Serie.1x02.1080p.mkv|101|CC|/")],
                meta={"release_info": "WEB-DL 1080p", "format": "mkv",
                      "codec_video": "x264", "codec_audio": "AAC"},
            )],
        )
        service._upsert_items([item], models.now_iso())
        got = service.list_items(limit=5)[0]
        rels = {r["release_key"]: r for r in got["releases"]}
        r1 = rels["hs9r1"]
        self.assertEqual(r1["ed2k_count"], 2)
        self.assertEqual(r1["ed2k_links"], [ed2k1, ed2k2])
        self.assertEqual(r1["ed2k_text"], ed2k1 + "\n" + ed2k2)
        self.assertTrue(r1["can_ed2k"])
        # El grupo (misma versión/calidad) agrega todos sus eD2k.
        g = got["groups"][0]
        self.assertEqual(g["ed2k_count"], 3)
        self.assertIn(ed2k1, g["ed2k_text"])
        self.assertIn("Mi.Serie.1x02", g["ed2k_text"])
        # La ficha agregada y su grupo conservan los enlaces.
        t = service.title_detail(service.catalog_key(got))
        tg = t["groups"][0]
        self.assertEqual(tg["ed2k_count"], 3)
        self.assertEqual(len(tg["ed2k_links"]), 3)

    async def test_queue_download_carries_ed2k_link(self):
        from app.alt import models

        link = "ed2k://|file|Mi.Serie.1x01.1080p.mkv|100|AA|/"
        item = Item(
            source="hispashare", external_id="hs10", kind="series",
            title="Mi Serie (Temporada 1)", base_title="Mi Serie", url="h", year=2024,
            releases=[Release(
                source="hispashare", release_key="hs10r1", title="Mi Serie (Temporada 1)",
                release_name="Mi.Serie.1x01.1080p.mkv", kind="episode", season=1, episode=1,
                quality="1080p", size_bytes=100, added_at=models.now_iso(),
                links=[Link(type="ed2k", url=link)],
                meta={"release_info": "WEB-DL 1080p", "format": "mkv",
                      "codec_video": "x264", "codec_audio": "AAC"},
            )],
        )
        service._upsert_items([item], models.now_iso())
        got = service.list_items(limit=5)[0]
        rid = got["releases"][0]["id"]
        queued = service.queue_release(rid)
        self.assertEqual(queued, [rid])
        dls = service.list_downloads()
        self.assertEqual(dls[0]["link_type"], "ed2k")
        self.assertEqual(dls[0]["link"], link)
        self.assertEqual(dls[0]["protocol"], "eMule")
        # Para la cola, el "Copiar seleccionados" debe tener el enlace y tipo.
        self.assertTrue(dls[0]["link"])
        self.assertEqual(dls[0]["link_type"], "ed2k")

    async def test_queue_manual_copied_and_started(self):
        from app.alt import models

        link = "ed2k://|file|Mi.Serie.1x01.1080p.mkv|100|AA|/"
        item = Item(
            source="hispashare", external_id="hs11", kind="series",
            title="Mi Serie (Temporada 1)", base_title="Mi Serie", url="h", year=2024,
            releases=[Release(
                source="hispashare", release_key="hs11r1", title="Mi Serie (Temporada 1)",
                release_name="Mi.Serie.1x01.1080p.mkv", kind="episode", season=1, episode=1,
                quality="1080p", size_bytes=100, added_at=models.now_iso(),
                links=[Link(type="ed2k", url=link)],
                meta={"release_info": "WEB-DL 1080p", "format": "mkv",
                      "codec_video": "x264", "codec_audio": "AAC"},
            )],
        )
        service._upsert_items([item], models.now_iso())
        got = service.list_items(limit=5)[0]
        rid = got["releases"][0]["id"]
        queued = service.queue_release(rid)
        self.assertEqual(queued, [rid])
        dl = service.list_downloads()[0]
        self.assertEqual(dl["status"], "pending")
        self.assertFalse(dl["manual"])

        # Copiar el enlace deja constancia sin cambiar el estado.
        self.assertEqual(service.download_mark_copied(ids=[dl["id"]]), 1)
        dl = service.list_downloads()[0]
        self.assertEqual(dl["status"], "pending")
        self.assertTrue(dl["copied_fmt"])
        self.assertIn("Enlace copiado", dl["hint"])

        # Tras marcar como bajando, la fila sigue en el historial de la cola
        # pero ya no cuenta como pendiente.
        started = service.download_mark_started(ids=[dl["id"]])
        self.assertEqual(started, 1)
        dl = service.list_downloads()[0]
        self.assertEqual(dl["status"], "downloading")
        self.assertTrue(dl["manual"])
        self.assertEqual(service.stats()["pending_downloads"], 0)
        self.assertEqual(service.stats()["manual_downloads"], 1)
        # Al marcar el release «Bajar» otra vez no se duplica ni vuelve a pendiente.
        self.assertEqual(service.queue_release(rid), [rid])
        self.assertEqual(service.list_downloads()[0]["status"], "downloading")

        # No se puede volver a marcar (ya no está pendiente).
        self.assertEqual(service.download_mark_started(ids=[dl["id"]]), 0)
        # Reabrir la devuelve a pendientes.
        service.download_reopen(dl["id"])
        dl = service.list_downloads()[0]
        self.assertEqual(dl["status"], "pending")
        self.assertFalse(dl["manual"])

    async def test_follow_update_edits_and_validates(self):
        from app.alt import models

        fid = service.follow_manual("Mi Serie", auto=False, quality="1080p")
        self.assertTrue(fid)
        ok, msg = service.follow_update(fid, base_title="Mi Otra Serie", quality="4K,HDTV", auto=True, active=False)
        self.assertTrue(ok, msg)
        f = service.get_follow(fid)
        self.assertEqual(f["base_title"], "Mi Otra Serie")
        self.assertEqual(f["title"], "Mi Otra Serie")
        self.assertEqual(f["base_key"], models.title_key("Mi Otra Serie"))
        self.assertEqual(f["quality"], "4K,HDTV")
        self.assertEqual(f["auto"], 1)
        self.assertEqual(f["active"], 0)
        # Duplicado: no deja crear dos seguimientos del mismo título.
        other = service.follow_manual("Otra", auto=False)
        ok, msg = service.follow_update(other, base_title="Mi Otra Serie")
        self.assertFalse(ok)
        self.assertIn("Ya sigues", msg)
        # Vacío no se acepta.
        ok, msg = service.follow_update(fid, base_title="   ")
        self.assertFalse(ok)
        # Grupo: editar el título base mantiene la clave del grupo y la etiqueta.
        item = Item(
            source="wolftorrent", external_id="w-g1", kind="series",
            title="Frisco King - 1ª Temporada [1080p]", base_title="Frisco King", url="u",
            releases=[Release(
                source="wolftorrent", release_key="w-g1-r1", title="Frisco King - 1ª Temporada [1080p]",
                release_name="Frisco King - 1x01 [HDTV-1080p]", kind="episode", season=1, episode=1,
                quality="1080p", size_bytes=100, added_at=models.now_iso(),
                meta={"quality_raw": "HDTV-1080p"},
            )],
        )
        service._upsert_items([item], models.now_iso())
        got = service.list_items(q="Frisco King", limit=5)[0]
        gkey = got["groups"][0]["key"]
        gfid = service.follow_group_from_item(got["id"], gkey, "HDTV-1080p", auto=True)
        self.assertTrue(gfid)
        ok, msg = service.follow_update(gfid, base_title="Frisco King 2", group_label="HDTV 1080p bueno")
        self.assertTrue(ok, msg)
        f = service.get_follow(gfid)
        self.assertEqual(f["base_title"], "Frisco King 2")
        self.assertEqual(f["group_label"], "HDTV 1080p bueno")
        self.assertEqual(f["group_key"], gkey)
        self.assertEqual(f["title_key"], f"{models.title_key('Frisco King 2')}::{gkey}")
        self.assertEqual(f["title"], "Frisco King 2 · HDTV 1080p bueno")

    async def test_refresh_item_brings_full_series(self):
        from app.alt import models

        base = mk_item(
            source="wolftorrent", ext="w7", title="Mi Serie - 1ª Temporada [1080p]", base="Mi Serie",
            original=None,
            releases=[Release(
                source="wolftorrent", release_key="c1", title="Mi Serie - 1ª Temporada [1080p]",
                release_name="Mi Serie - 1x01 [HDTV-1080p]", kind="episode", season=1, episode=1,
                quality="1080p", size_bytes=500_000_000, added_at=None,
                url="https://wolftorrent.test/serie/episodio/c1", meta={"quality_raw": "HDTV-1080p"},
            )],
        )
        with mock.patch.object(service, "_source_client", return_value=FakeClient([base])):
            await service.scan_all(force=True)
        self.assertEqual(len(service.list_items(limit=5)[0]["releases"]), 1)
        # La ficha completa trae un capítulo nuevo (fecha actual) y uno antiguo.
        full = mk_item(
            source="wolftorrent", ext="w7", title="Mi Serie - 1ª Temporada [1080p]", base="Mi Serie",
            original=None,
            releases=[
                Release(source="wolftorrent", release_key="c1", title="Mi Serie - 1ª Temporada [1080p]",
                        release_name="Mi Serie - 1x01 [HDTV-1080p]", kind="episode", season=1, episode=1,
                        quality="1080p", size_bytes=500_000_000, added_at=None,
                        url="https://wolftorrent.test/serie/episodio/c1", meta={}),
                Release(source="wolftorrent", release_key="c2", title="Mi Serie - 1ª Temporada [1080p]",
                        release_name="Mi Serie - 1x02 [HDTV-1080p]", kind="episode", season=1, episode=2,
                        quality="1080p", size_bytes=500_000_000, added_at=models.now_iso(),
                        url="https://wolftorrent.test/serie/episodio/c2", meta={}),
            ],
        )
        with mock.patch.object(service, "_source_client", return_value=FakeClient(series_item=full)):
            res = await service.refresh_item(service.list_items(limit=5)[0]["id"])
        self.assertTrue(res["ok"])
        self.assertEqual(res["new_releases"], 1)
        self.assertEqual(len(service.list_items(limit=5)[0]["releases"]), 2)
        # Un ítem local no tiene ficha remota.
        from app.alt.bencode import make_torrent

        info = service.import_torrent(make_torrent("x.mkv", b"z" * 100), "x.torrent")
        self.assertFalse((await service.refresh_item(info["item_id"]))["ok"])

    async def test_source_failure_is_recorded(self):
        with mock.patch.object(service, "_source_client", return_value=FakeClient(fail=True)):
            res = await service.scan_all(force=True)
        self.assertFalse(res["ok"])
        self.assertFalse(res["sources"]["hispashare"]["ok"])
        self.assertIn("red caída", res["sources"]["hispashare"]["error"])
        scans = service.last_scans()
        self.assertIn("hispashare", scans)
        self.assertEqual(scans["hispashare"]["ok"], 0)
        self.assertEqual(service.stats()["items"], 0)

    async def test_transmission_dispatch_and_refresh(self):
        item = mk_item(
            source="wolftorrent", ext="w9", title="Peli Torrent", base="Peli Torrent", kind="movie",
            original=None,
            releases=[Release(
                source="wolftorrent", release_key="m1", title="Peli Torrent",
                release_name="Peli.Torrent.2026.1080p.mkv", kind="movie", quality="1080p",
                size_bytes=2_000_000_000, added_at=None,
                url="https://wolftorrent.test/pelicula/w9",
                links=[Link(type="magnet", url="magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567&dn=Peli")],
                meta={},
            )],
        )
        with mock.patch.object(service, "_source_client", return_value=FakeClient([item])):
            await service.scan_all(force=True)
        db.set_setting("alt_client", "transmission")
        rid = service.list_items(limit=5)[0]["releases"][0]["id"]
        dl_ids = service.enqueue_releases([rid])
        # El encolado usa el cliente configurado en ese momento.
        self.assertEqual(service.list_downloads()[0]["client"], "transmission")

        calls = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            calls.append(body)
            method = body.get("method")
            if method == "torrent-add":
                return httpx.Response(200, json={
                    "result": "success",
                    "arguments": {"torrent-added": {"id": 7, "hashString": "abc123", "name": "Peli Torrent"}},
                })
            if method == "torrent-get":
                return httpx.Response(200, json={
                    "result": "success",
                    "arguments": {"torrents": [{
                        "hashString": "abc123", "status": 4, "percentDone": 0.5,
                        "error": 0, "errorString": "", "name": "Peli Torrent",
                    }]},
                })
            if method == "session-get":
                return httpx.Response(200, json={"result": "success", "arguments": {"version": "4.0", "rpc-version": 17}})
            return httpx.Response(400, json={"result": "bad"})

        def make_client(h):
            return TransmissionClient(transport=httpx.MockTransport(h))

        with mock.patch.object(service, "_transmission_client", side_effect=lambda: make_client(handler)):
            res = await service.dispatch_pending()
            self.assertEqual(res["sent"], 1)
            dl = service.list_downloads()[0]
            self.assertEqual(dl["status"], "sent")
            self.assertEqual(dl["external_id"], "abc123")
            self.assertEqual(dl["client"], "transmission")
            # Al refrescar, Transmission dice que está descargando al 50 %.
            refreshed = await service.refresh_downloads()
            self.assertTrue(refreshed["ok"])
            self.assertEqual(service.list_downloads()[0]["status"], "downloading")
            # Volver a refrescar con el torrent terminado.
            def handler_done(request: httpx.Request) -> httpx.Response:
                body = json.loads(request.content.decode("utf-8"))
                return httpx.Response(200, json={
                    "result": "success",
                    "arguments": {"torrents": [{
                        "hashString": "abc123", "status": 6, "percentDone": 1,
                        "error": 0, "errorString": "", "name": "Peli Torrent",
                    }]},
                })
            with mock.patch.object(service, "_transmission_client", side_effect=lambda: make_client(handler_done)):
                await service.refresh_downloads()
            self.assertEqual(service.list_downloads()[0]["status"], "done")
        self.assertTrue(any(c.get("method") == "torrent-add" for c in calls))
        add_args = next(c["arguments"] for c in calls if c.get("method") == "torrent-add")
        self.assertTrue(add_args["filename"].startswith("magnet:?xt=urn:btih:"))

    async def test_transmission_does_not_send_ed2k(self):
        db.set_setting("alt_client", "transmission")
        with mock.patch.object(service, "_source_client", return_value=FakeClient([mk_item()])):
            await service.scan_all(force=True)
        rid = service.list_items(limit=5)[0]["releases"][0]["id"]
        service.enqueue_releases([rid])
        called = []

        def handler(request: httpx.Request) -> httpx.Response:
            called.append(request)
            return httpx.Response(500)

        with mock.patch.object(service, "_transmission_client", side_effect=lambda: TransmissionClient(transport=httpx.MockTransport(handler))):
            res = await service.dispatch_pending()
        self.assertEqual(res["sent"], 0)
        self.assertEqual(called, [])
        self.assertEqual(service.list_downloads()[0]["status"], "pending")
        self.assertIn("Transmission no entiende", service.list_downloads()[0]["hint"])

    async def test_search_falls_back_to_db(self):
        with mock.patch.object(service, "_source_client", return_value=FakeClient([mk_item()])):
            await service.scan_all(force=True)
        with mock.patch.object(service, "_source_client", side_effect=RuntimeError("sin red")):
            res = await service.search_all("Mi Serie")
        self.assertTrue(res["errors"])
        self.assertEqual(len(res["items"]), 1)
        self.assertEqual(res["items"][0]["title"], "Mi Serie (Temporada 1)")


if __name__ == "__main__":
    unittest.main()
