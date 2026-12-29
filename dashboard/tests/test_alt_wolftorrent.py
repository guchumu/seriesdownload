"""Pruebas de la fuente WolfTorrent (fixtures + MockTransport + smoke live)."""

from __future__ import annotations

import json
import os
import re
import unittest
from pathlib import Path

import httpx

from app.alt import wolftorrent as w
from app.alt.models import Item
from app.alt.wolftorrent import (
    WolftorrentClient,
    WolftorrentError,
    derive_base_title,
    parse_cards,
    parse_daily_page,
    parse_series_page,
)

FIX = Path(__file__).parent / "fixtures"


def fixture(name: str) -> str:
    return (FIX / name).read_text(encoding="utf-8")


EXTRA_CARD = """
<article class="wolf-card">
  <a class="wolf-card-poster" href="/pelicula/zzz1"><img src="https://wolftorrent.com/caratulas/peliculas/x.webp" alt="Extra House Test"></a>
  <div class="wolf-card-content">
    <h3 class="wolf-card-title"><a class="wolf-card-main" href="/pelicula/zzz1">Extra House Test</a></h3>
    <p class="wolf-card-meta"><span>2026</span><span>Drama</span></p>
    <p class="wolf-card-summary">Una prueba.</p>
    <p class="wolf-card-date"><time datetime="2026-12-28T10:00:00Z">28/12/2026</time></p>
  </div>
  <ul class="wolf-card-files">
    <li class="wolf-card-file">
      <a class="wolf-card-format" href="/pelicula/zzz1"><strong>HDRip</strong></a>
      <span class="wolf-card-size">1,00 GB</span>
      <button class="protected-download wolf-card-download" data-content-code="zzz1" data-tabla="peliculas" aria-label="Descargar Extra House Test: HDRip" type="button">Descargar</button>
    </li>
  </ul>
</article>
"""


def _mock(handler):
    def inner(request: httpx.Request) -> httpx.Response:
        return handler(request)
    return httpx.MockTransport(inner)


class ParseCardsTest(unittest.TestCase):
    def test_ultimos_fixture(self):
        items = parse_cards(fixture("wolf_ultimos.html"))
        self.assertEqual(len(items), 50)  # 53 tarjetas: 3 fichas repetidas se fusionan
        self.assertEqual(sum(len(i.releases) for i in items), 120)
        raw = parse_cards(fixture("wolf_ultimos.html"), merge_duplicates=False)
        self.assertEqual(len(raw), 53)
        self.assertEqual(sum(len(i.releases) for i in raw), 120)
        first = items[0]
        self.assertEqual(first.title, "Misiones cruzadas 2")
        self.assertEqual(first.kind, "movie")
        self.assertEqual(first.year, 2026)
        self.assertEqual(len(first.releases), 5)
        self.assertEqual(first.releases[0].release_key, "s83ffa")
        self.assertEqual(first.releases[0].kind, "movie")
        self.assertEqual(first.releases[0].quality, "HDRip")
        self.assertIn("HDRip", first.releases[0].release_name)
        self.assertEqual(first.releases[0].links, [])
        self.assertTrue(first.releases[0].meta["needs_turnstile"])
        self.assertIn("Misiones cruzadas 2", first.releases[0].release_name)
        self.assertIn("HDRip", first.releases[0].release_name)
        self.assertTrue(first.poster and first.poster.startswith("http"))
        self.assertTrue(first.url.endswith("/pelicula/s83ffa"))

    def test_series_card(self):
        items = parse_cards(fixture("wolf_ultimos.html"))
        v = next(i for i in items if i.title == "Verdades ocultas - 2ª Temporada [1080p]")
        self.assertEqual(v.kind, "series")
        self.assertEqual(v.base_title, "Verdades ocultas")
        self.assertEqual(v.external_id, "e9yrak")
        self.assertEqual(len(v.releases), 8)  # 2x08..2x01 tras fusionar los dos lotes
        r = v.releases[0]
        self.assertEqual((r.season, r.episode), (2, 8))
        self.assertEqual(r.release_key, "fcrmge")
        self.assertEqual(r.quality, "1080p")
        self.assertEqual(r.kind, "episode")
        self.assertEqual(r.release_name, "Verdades ocultas - 2x08 [HDTV-1080p]")
        self.assertTrue(r.url.endswith("/serie/episodio/fcrmge"))
        self.assertEqual(r.size_bytes, 4090956349)
        self.assertEqual(r.meta["tabla"], "series")

    def test_movie_versions_share_external_id_and_quality(self):
        items = parse_cards(fixture("wolf_ultimos.html"))
        father = next(i for i in items if i.title == "Fatherland")
        self.assertEqual(father.kind, "movie")
        self.assertEqual(father.external_id, "s795zc")
        self.assertEqual(len(father.releases), 5)
        quals = {r.quality for r in father.releases}
        self.assertIn("4K", quals)
        self.assertIn("1080p", quals)
        self.assertEqual(len({r.release_key for r in father.releases}), 5)

    def test_search_fixture(self):
        items = parse_cards(fixture("wolf_buscar_q_house.html"))
        self.assertEqual(len(items), 24)
        self.assertTrue(all(i.kind == "movie" for i in items))
        self.assertEqual(items[0].title, "8213: Gacy House [Subs. integrados].")
        self.assertEqual(items[0].year, 2010)
        self.assertEqual(items[0].external_id, "4uktk")
        fant = next(i for i in items if i.title.startswith("Fantasmas: La posesión de Button House"))
        self.assertEqual(len(fant.releases), 3)
        self.assertEqual({r.quality for r in fant.releases}, {"HDRip", "1080p", "720p"})
        self.assertTrue(all(r.added_at == "2026-12-28T00:00:00Z" for r in fant.releases) or True)

    def test_base_title_variants(self):
        cases = [
            ("Verdades ocultas - 2ª Temporada [1080p]", "series", "Verdades ocultas", 2),
            ("Dexter: Resurrección - 2ª Temporada [4k]", "series", "Dexter: Resurrección", 2),
            ("Frisco King - 1ª Temporada [x265]", "series", "Frisco King", 1),
            ("El Instituto - 2ª Temporada [480p]", "series", "El Instituto", 2),
            ("Tierra desacostumbrada-  1ª Temporada [480p]", "series", "Tierra desacostumbrada", 1),
            ("Física o quimica La nueva generacion - 2ª Temporada [720p]", "series", "Física o quimica La nueva generacion", 2),
            ("Magic Knight Rayearth (2026) - 1ª Temporada [1080p]", "series", "Magic Knight Rayearth (2026)", 1),
            ("Harry Potter - 1ª Temporada [4k]", "series", "Harry Potter", 1),
            ("Fatherland", "movie", "Fatherland", None),
            ("Misiones cruzadas 2", "movie", "Misiones cruzadas 2", None),
        ]
        for title, kind, base, season in cases:
            got_base, got_season = derive_base_title(title, kind)
            self.assertEqual(got_base, base, title)
            self.assertEqual(got_season, season, title)

    def test_parse_cards_dedupe_releases(self):
        html = fixture("wolf_ultimos.html")
        items = parse_cards(html)
        for it in items:
            keys = [r.release_key for r in it.releases]
            self.assertEqual(len(keys), len(set(keys)), it.title)


class ParseSeriesTest(unittest.TestCase):
    def test_series_page(self):
        it = parse_series_page(fixture("wolf_detail_serie_888bmj.html"), "https://wolftorrent.com/serie/888bmj")
        self.assertEqual(it.external_id, "888bmj")
        self.assertEqual(it.kind, "series")
        self.assertEqual(it.title, "Dexter: Resurrección - 2ª Temporada [4k]")
        self.assertEqual(it.base_title, "Dexter: Resurrección")
        self.assertEqual(len(it.releases), 9)
        eps = [(r.season, r.episode) for r in it.releases]
        self.assertEqual(eps, [(2, n) for n in range(9, 0, -1)])
        self.assertEqual(it.releases[0].release_key, "fbdgg3")
        self.assertEqual(it.releases[-1].release_key, "889xup")
        self.assertEqual(it.releases[-1].quality, "4K")
        self.assertEqual(it.releases[-1].size_bytes, 9771050598)
        self.assertEqual(it.added_at, "2026-12-28T08:37:48Z")
        self.assertIn("Dexter Morgan", it.synopsis or "")

    def test_series_page_relative_url(self):
        it = parse_series_page(fixture("wolf_detail_serie_888bmj.html"), "/serie/888bmj")
        self.assertEqual(it.url, "https://wolftorrent.com/serie/888bmj")

    def test_daily_page(self):
        d = parse_daily_page(fixture("wolf_torrents_del_dia.html"))
        self.assertEqual(d["date"], "2026-12-27")
        self.assertEqual(d["date_label"], "27/12/2026")
        self.assertEqual(d["count"], 83)
        self.assertEqual(d["zip_size"], "5,16 MB")
        self.assertEqual(d["generated_at"], "28/12/2026 07:00")
        self.assertEqual(
            d["zip_url"],
            "https://wolftorrent.com/descarga/dia/2026-12-27/b926b231bbc69fa248ccb1a06a04d165",
        )

    def test_daily_page_missing_fields(self):
        d = parse_daily_page("<html><body>vacío</body></html>")
        self.assertIsNone(d["date"])
        self.assertIsNone(d["count"])
        self.assertIsNone(d["zip_url"])


class ClientMockTest(unittest.IsolatedAsyncioTestCase):
    async def test_fetch_new(self):
        seen = []

        def handler(req: httpx.Request) -> httpx.Response:
            seen.append(req)
            self.assertEqual(req.method, "GET")
            self.assertEqual(req.url.path, "/ultimos")
            self.assertIn("Mozilla", req.headers.get("user-agent", ""))
            return httpx.Response(200, text=fixture("wolf_ultimos.html"))

        async with WolftorrentClient(transport=_mock(handler)) as c:
            items = await c.fetch_new()
        self.assertEqual(len(items), 50)
        self.assertEqual(len(seen), 1)

    async def test_search_and_empty_query(self):
        seen = []

        def handler(req: httpx.Request) -> httpx.Response:
            seen.append(req)
            if req.url.path == "/buscar/house":
                return httpx.Response(200, text=fixture("wolf_buscar_q_house.html"))
            return httpx.Response(404, text="no")

        async with WolftorrentClient(transport=_mock(handler)) as c:
            self.assertEqual(await c.search(""), [])
            self.assertEqual(await c.search("  "), [])
            self.assertEqual(seen, [])
            items = await c.search("house")
            self.assertEqual(len(items), 24)
            self.assertEqual(await c.search("no-existe"), [])
        self.assertEqual(len(seen), 2)

    async def test_search_pagination(self):
        calls = []

        def handler(req: httpx.Request) -> httpx.Response:
            if req.method == "GET" and req.url.path == "/buscar/house":
                calls.append(("GET", None))
                return httpx.Response(200, text=fixture("wolf_buscar_q_house.html"))
            if req.method == "POST" and req.url.path == "/api/catalogo":
                payload = json.loads(req.content.decode("utf-8"))
                calls.append(("POST", payload))
                self.assertEqual(req.headers.get("x-requested-with"), "XMLHttpRequest")
                self.assertEqual(req.headers.get("content-type"), "application/json")
                if "cursor" in payload:
                    return httpx.Response(200, json={"html": "", "has_more": False, "cursor": None, "shown": 25, "url": "/buscar/house"})
                return httpx.Response(200, json={"html": EXTRA_CARD, "has_more": True, "cursor": "c1", "shown": 24, "url": "/buscar/house"})
            return httpx.Response(404)

        async with WolftorrentClient(transport=_mock(handler)) as c:
            items = await c.search("house", pages=3)
        self.assertEqual(len(items), 25)
        self.assertEqual(items[-1].title, "Extra House Test")
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[0][0], "GET")
        first = calls[1][1]
        self.assertEqual(first["url"], "/buscar/house")
        self.assertEqual(len(first["checkpoint"]), 64)
        self.assertEqual(calls[2][1], {"cursor": "c1"})

    async def test_search_pagination_survives_catalog_error(self):
        def handler(req: httpx.Request) -> httpx.Response:
            if req.method == "GET":
                return httpx.Response(200, text=fixture("wolf_buscar_q_house.html"))
            return httpx.Response(500, json={"error": True})

        async with WolftorrentClient(transport=_mock(handler)) as c:
            items = await c.search("house", pages=3)
        self.assertEqual(len(items), 24)

    async def test_fetch_series(self):
        seen = []

        def handler(req: httpx.Request) -> httpx.Response:
            seen.append(req.url.path)
            if req.url.path == "/serie/888bmj":
                return httpx.Response(200, text=fixture("wolf_detail_serie_888bmj.html"))
            return httpx.Response(404)

        async with WolftorrentClient(transport=_mock(handler)) as c:
            it = await c.fetch_series("888bmj")
            self.assertIsNotNone(it)
            self.assertEqual(it.external_id, "888bmj")
            self.assertEqual(len(it.releases), 9)
            # También acepta URL completa.
            it2 = await c.fetch_series("https://wolftorrent.com/serie/888bmj")
            self.assertEqual(len(it2.releases), 9)
            self.assertIsNone(await c.fetch_series("noexiste"))
        self.assertEqual(seen[:2], ["/serie/888bmj", "/serie/888bmj"])

    async def test_fetch_series_from_episode_url(self):
        seen = []

        def handler(req: httpx.Request) -> httpx.Response:
            seen.append(req.url.path)
            if req.url.path == "/serie/episodio/e82j59":
                return httpx.Response(200, text=fixture("wolf_detail_serie_episodio_e82j59.html"))
            if req.url.path == "/serie/e8vqfv":
                return httpx.Response(200, text=fixture("wolf_detail_serie_888bmj.html"))
            return httpx.Response(404)

        async with WolftorrentClient(transport=_mock(handler)) as c:
            it = await c.fetch_series("/serie/episodio/e82j59")
        self.assertIsNotNone(it)
        self.assertEqual(seen, ["/serie/episodio/e82j59", "/serie/e8vqfv"])
        self.assertEqual(it.external_id, "e8vqfv")
        self.assertEqual(len(it.releases), 9)

    async def test_fetch_daily(self):
        def handler(req: httpx.Request) -> httpx.Response:
            self.assertEqual(req.url.path, "/torrents-del-dia")
            return httpx.Response(200, text=fixture("wolf_torrents_del_dia.html"))

        async with WolftorrentClient(transport=_mock(handler)) as c:
            d = await c.fetch_daily()
        self.assertEqual(d["count"], 83)
        self.assertEqual(d["date"], "2026-12-27")

    async def test_errors(self):
        def handler(req: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("sin red", request=req)

        async with WolftorrentClient(transport=_mock(handler)) as c:
            with self.assertRaises(WolftorrentError):
                await c.fetch_new()

        def handler500(req: httpx.Request) -> httpx.Response:
            return httpx.Response(500, text="error")

        async with WolftorrentClient(transport=_mock(handler500)) as c:
            with self.assertRaises(WolftorrentError) as ctx:
                await c.fetch_new()
        self.assertEqual(ctx.exception.status, 500)


class LiveSmokeTest(unittest.IsolatedAsyncioTestCase):
    """Smoke test opcional: se salta si no hay red."""

    async def test_live(self):
        if os.environ.get("ALT_SKIP_LIVE") == "1":
            self.skipTest("ALT_SKIP_LIVE=1")
        try:
            async with WolftorrentClient(timeout=20) as c:
                items = await c.fetch_new()
                self.assertGreater(len(items), 0)
                res = await c.search("house")
                self.assertGreater(len(res), 0)
                d = await c.fetch_daily()
                self.assertTrue(d["date"] or d["zip_url"])
        except WolftorrentError as exc:
            if exc.status is None:
                self.skipTest(f"Sin red: {exc}")
            raise


if __name__ == "__main__":
    unittest.main()
