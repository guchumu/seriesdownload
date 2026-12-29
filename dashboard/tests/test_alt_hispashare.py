"""Tests de la fuente HispaShare (``dashboard/app/alt/hispashare.py``).

Los tests offline usan los fixtures ``hs_*.json`` y ``httpx.MockTransport``;
no hacen red ni necesitan el token.  La clase ``TestLiveHispashare`` es un
smoke test opcional contra la API real: se salta si no hay token local o si no
hay red.  El token NUNCA se imprime ni se escribe en los tests.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

import httpx

# Permite importar ``app.alt`` ejecutando pytest desde la raíz del repo
# (misma convención que el resto de tests del camino alternativo).
DASHBOARD_DIR = Path(__file__).resolve().parents[1]
ROOT = DASHBOARD_DIR.parent
if str(DASHBOARD_DIR) not in sys.path:
    sys.path.insert(0, str(DASHBOARD_DIR))

from app.alt import hispashare as hs  # noqa: E402
from app.alt.hispashare import (  # noqa: E402
    DEFAULT_TOKEN_FILE,
    HispashareAuthError,
    HispashareClient,
    HispashareError,
    HispashareRateLimit,
    base_title,
    extract_title_season,
    parse_title,
    parse_titles,
)
from app.alt.models import KINDS  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures"
ISO_UTC_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
HEX32_RE = re.compile(r"^[0-9A-Fa-f]{32}$")
HEX40_RE = re.compile(r"^[0-9a-f]{40}$")
TEST_TOKEN = "TOKENSECRETO-XYZ-123"

_FIXTURE_CACHE: dict[str, dict] = {}


def load_fixture(name: str) -> dict:
    if name not in _FIXTURE_CACHE:
        _FIXTURE_CACHE[name] = json.loads(
            (FIXTURES / name).read_text(encoding="utf-8")
        )
    return _FIXTURE_CACHE[name]


def _no_env_token():
    """Neutraliza ``HISPASHARE_TOKEN`` durante un test."""
    return mock.patch.dict(os.environ, {"HISPASHARE_TOKEN": ""}, clear=False)


def _link_hash(ed2k: str) -> str:
    return ed2k.split("|")[4].upper()


# ---------------------------------------------------------------------------
# Token y errores
# ---------------------------------------------------------------------------

class TestTokenResolution(unittest.TestCase):
    def test_default_token_file_path(self):
        self.assertEqual(
            DEFAULT_TOKEN_FILE,
            ROOT / "dashboard" / "data" / "hispa_token.txt",
        )

    def test_token_argument_wins_over_env_and_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            token_file = Path(tmp) / "token.txt"
            token_file.write_text("file-token\n", encoding="utf-8")
            with mock.patch.dict(
                os.environ, {"HISPASHARE_TOKEN": "env-token"}, clear=False
            ):
                client = HispashareClient(
                    token="  arg-token  ", token_file=token_file
                )
                self.assertEqual(client._token, "arg-token")
                self.assertNotIn("arg-token", repr(client))
                self.assertNotIn("env-token", repr(client))
                self.assertNotIn("file-token", repr(client))

    def test_token_from_env_when_no_argument(self):
        with tempfile.TemporaryDirectory() as tmp:
            token_file = Path(tmp) / "token.txt"
            token_file.write_text("file-token\n", encoding="utf-8")
            with mock.patch.dict(
                os.environ, {"HISPASHARE_TOKEN": "  env-token  "}, clear=False
            ):
                client = HispashareClient(token_file=token_file)
                self.assertEqual(client._token, "env-token")

    def test_token_from_file_when_no_argument_or_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            token_file = Path(tmp) / "token.txt"
            token_file.write_text("  file-token\n", encoding="utf-8")
            with _no_env_token():
                client = HispashareClient(token_file=token_file)
                self.assertEqual(client._token, "file-token")

    def test_missing_token_raises_auth_error_with_clear_message(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "no-existe.txt"
            with _no_env_token():
                with self.assertRaises(HispashareAuthError) as ctx:
                    HispashareClient(token_file=missing)
        msg = str(ctx.exception)
        self.assertIn("Falta el token de HispaShare", msg)
        self.assertIn("HISPASHARE_TOKEN", msg)
        self.assertIn("hispa_token.txt", msg)

    def test_blank_argument_falls_through(self):
        with tempfile.TemporaryDirectory() as tmp:
            token_file = Path(tmp) / "token.txt"
            token_file.write_text("file-token", encoding="utf-8")
            with _no_env_token():
                client = HispashareClient(token="   ", token_file=token_file)
                self.assertEqual(client._token, "file-token")

    def test_error_classes_hierarchy(self):
        self.assertTrue(issubclass(HispashareAuthError, HispashareError))
        self.assertTrue(issubclass(HispashareRateLimit, HispashareError))
        self.assertEqual(
            HispashareRateLimit("x", retry_after=7).retry_after, 7
        )
        self.assertEqual(HispashareError("x", status=500).status, 500)


# ---------------------------------------------------------------------------
# base_title / temporadas
# ---------------------------------------------------------------------------

class TestBaseTitle(unittest.TestCase):
    def test_base_title_cases(self):
        cases = [
            ("Wilfred (2ª Temporada)", "Wilfred"),
            ("Wilfred (1ª Temporada)", "Wilfred"),
            ("El instituto (Temporadas 1-2)", "El instituto"),
            ("Frisco King (Temporada 1)", "Frisco King"),
            ("Cuentos asombrosos (Serie completa)", "Cuentos asombrosos"),
            ("Salto al infinito (Serie completa)", "Salto al infinito"),
            ("Instituto McKinley (Temporada única)", "Instituto McKinley"),
            (
                "Al otro lado del instituto (Temporada única)",
                "Al otro lado del instituto",
            ),
            (
                "Apocalipsis en el instituto (High school of the Dead) "
                "(Temporada única)",
                "Apocalipsis en el instituto (High school of the Dead)",
            ),
            (
                "La otra hermana Bennet (Temporadas 0-1)",
                "La otra hermana Bennet",
            ),
            ("Título (Miniserie)", "Título"),
            ("Título (Temporada 1)", "Título"),
            ("Título (Temporadas 1-3)", "Título"),
            ("Título (2ª-3ª Temporada)", "Título"),
            ("Título (Primera temporada)", "Título"),
            ("Título (T1)", "Título"),
            # Los años y otros paréntesis que forman parte del título se conservan.
            ("Título (2024)", "Título (2024)"),
            ("Título (2024) (Temporada 1)", "Título (2024)"),
            ("Título (Temporada 1) (2024)", "Título (2024)"),
            (
                "Un soir de réveillon (Casados y felices)",
                "Un soir de réveillon (Casados y felices)",
            ),
            ("El marginal (1983)", "El marginal (1983)"),
            ("La historia completa", "La historia completa"),
            ("Padre no hay más que uno 5: Nido repleto", "Padre no hay más que uno 5: Nido repleto"),
            # Sufijos de temporada sin paréntesis.
            ("Wilfred - 2ª Temporada", "Wilfred"),
            ("Wilfred Temporada 1", "Wilfred"),
            ("Wilfred 1ª Temporada", "Wilfred"),
            # Un título que solo es un grupo de temporada no se vacía.
            ("(Temporada 1)", "(Temporada 1)"),
            ("", ""),
            (None, ""),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(base_title(raw), expected)

    def test_extract_title_season(self):
        cases = [
            ("Wilfred (2ª Temporada)", 2),
            ("Wilfred (1ª Temporada)", 1),
            ("El instituto (Temporadas 1-2)", 1),
            ("Frisco King (Temporada 1)", 1),
            ("Instituto McKinley (Temporada única)", 1),
            ("La otra hermana Bennet (Temporadas 0-1)", 0),
            ("Título (Primera temporada)", 1),
            ("Título (T2)", 2),
            ("Título (Temporadas 1 a 3)", 1),
            ("Cuentos asombrosos (Serie completa)", None),
            ("Un soir de réveillon (Casados y felices)", None),
            ("Título (2024)", None),
            ("El marginal", None),
            (None, None),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(extract_title_season(raw), expected)


# ---------------------------------------------------------------------------
# Parseo de fixtures reales
# ---------------------------------------------------------------------------

class TestParseTitlesFixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.body = load_fixture("hs_titles.json")
        cls.items = parse_titles(cls.body)

    def test_twenty_items_unique(self):
        self.assertEqual(len(self.items), 20)
        ids = [it.external_id for it in self.items]
        self.assertEqual(len(set(ids)), 20)
        self.assertEqual(ids[0], "4627")
        self.assertEqual(self.items[0].title, "Cuentos asombrosos (Serie completa)")

    def test_item_fields(self):
        for item, payload in zip(self.items, self.body["data"]):
            with self.subTest(item=item.external_id):
                self.assertEqual(item.source, "hispashare")
                self.assertEqual(item.external_id, str(payload["id"]))
                self.assertEqual(item.title, payload["title"])
                self.assertEqual(
                    item.url,
                    f"https://www.hispashare.org/?view=title&id={payload['id']}",
                )
                self.assertIn(item.kind, KINDS)
                self.assertTrue(item.base_title)
                self.assertFalse(item.base_title.startswith(" "))
                self.assertEqual(item.year, payload["production_year"])
                self.assertEqual(item.poster, payload["cover"])
                self.assertEqual(
                    item.genres, [g["name"] for g in payload.get("genres", [])]
                )
                self.assertRegex(item.added_at, ISO_UTC_RE)
                self.assertTrue(item.releases)
                # raw conserva el payload original tal cual.
                self.assertIs(item.raw, payload)

    def test_every_elink_is_a_release(self):
        expected_total = sum(
            len(rel.get("elinks", []))
            for payload in self.body["data"]
            for rel in payload["releases"]
        )
        self.assertEqual(expected_total, 259)

        total = 0
        for item in self.items:
            for release in item.releases:
                total += 1
                with self.subTest(item=item.external_id, key=release.release_key):
                    self.assertEqual(release.source, "hispashare")
                    self.assertEqual(release.title, item.title)
                    self.assertEqual(release.url, item.url)
                    self.assertRegex(release.release_key, HEX32_RE)
                    self.assertTrue(release.release_name)
                    self.assertIn(
                        release.kind,
                        {"episode", "movie", "season_pack", "other"},
                    )
                    self.assertRegex(release.added_at, ISO_UTC_RE)
                    self.assertIsNotNone(release.size_bytes)
                    self.assertGreater(release.size_bytes, 0)
                    self.assertEqual(len(release.links), 1)

                    link = release.links[0]
                    self.assertEqual(link.type, "ed2k")
                    self.assertTrue(link.url.startswith("ed2k://|file|"))
                    self.assertEqual(link.filename, release.release_name)
                    self.assertEqual(link.size, release.size_bytes)
                    # El hash del enlace es la release_key.
                    self.assertEqual(release.release_key, _link_hash(link.url))

                    meta = release.meta
                    self.assertEqual(
                        set(meta),
                        {
                            "release_info",
                            "format",
                            "codec_video",
                            "codec_audio",
                            "language",
                            "imdb_id",
                            "type",
                            "version_index",
                            "release_date",
                            "source_type",
                        },
                    )
                    self.assertEqual(meta["type"], item.kind)
                    self.assertEqual(meta["source_type"], item.raw["type"])
                    self.assertEqual(meta["imdb_id"], item.raw.get("imdb_id"))
                    self.assertIsInstance(meta["language"], list)
                    self.assertIsInstance(meta["version_index"], int)
                    self.assertGreaterEqual(meta["version_index"], 0)
        self.assertEqual(total, 259)

    def test_series_are_grouped_and_parsed(self):
        by_id = {it.external_id: it for it in self.items}

        amazing = by_id["4627"]
        self.assertEqual(amazing.base_title, "Cuentos asombrosos")
        self.assertEqual(amazing.kind, "series")
        self.assertEqual(amazing.year, 1985)
        self.assertEqual(amazing.original_title, "Amazing Stories")
        self.assertEqual(len(amazing.releases), 45)
        self.assertEqual({r.kind for r in amazing.releases}, {"episode"})
        self.assertEqual({r.season for r in amazing.releases}, {1, 2})
        self.assertEqual({r.quality for r in amazing.releases}, {"1080p"})
        self.assertTrue(amazing.genres)
        self.assertTrue(all(isinstance(g, str) for g in amazing.genres))

        sliders = by_id["4426"]
        self.assertEqual(sliders.base_title, "Salto al infinito")
        self.assertEqual(len(sliders.releases), 165)
        self.assertEqual({r.kind for r in sliders.releases}, {"episode"})
        self.assertEqual(
            {r.season for r in sliders.releases}, {1, 2, 3, 4, 5}
        )
        # La versión DVDRip usa «2X01» (X mayúscula): debe detectarse igualmente.
        upper_x = [
            r for r in sliders.releases if "2X01" in r.release_name
        ]
        self.assertEqual(len(upper_x), 1)
        self.assertEqual(upper_x[0].season, 2)
        self.assertEqual(upper_x[0].episode, 1)
        self.assertEqual(upper_x[0].kind, "episode")
        self.assertEqual(upper_x[0].meta["version_index"], 7)
        self.assertEqual(
            Counter(r.meta["version_index"] for r in sliders.releases),
            Counter({0: 22, 1: 25, 2: 22, 3: 18, 4: 18, 5: 22, 6: 25, 7: 13}),
        )

        bennet = by_id["51495"]
        self.assertEqual(bennet.base_title, "La otra hermana Bennet")
        self.assertEqual(len(bennet.releases), 13)
        self.assertEqual({r.kind for r in bennet.releases}, {"episode"})
        self.assertEqual({r.season for r in bennet.releases}, {0, 1})
        first = bennet.releases[0]
        self.assertEqual((first.season, first.episode), (0, 1))
        self.assertEqual(first.release_key, "52940F33D6CB2634F9A6E6A34ECDE446")
        self.assertEqual(first.size_bytes, 811192724)
        self.assertEqual(first.quality, "1080p")
        self.assertEqual(
            (bennet.releases[-1].season, bennet.releases[-1].episode),
            (1, 10),
        )

    def test_movies_and_specials(self):
        by_id = {it.external_id: it for it in self.items}
        movie_ids = [
            "48354",
            "44370",
            "38004",
            "38005",
            "38006",
            "51498",
            "51497",
            "18248",
            "25905",
            "18236",
            "51475",
            "51488",
            "8499",
            "51496",
            "17849",
            "18260",
        ]
        for external_id in movie_ids:
            item = by_id[external_id]
            with self.subTest(item=external_id):
                self.assertEqual(item.kind, "movie")
                self.assertEqual(item.base_title, item.title)
                self.assertEqual({r.kind for r in item.releases}, {"movie"})

        # Un release por elink, también subtítulos.
        self.assertEqual(len(by_id["18248"].releases), 3)
        self.assertEqual(len(by_id["18236"].releases), 3)
        self.assertEqual(len(by_id["8499"].releases), 4)
        self.assertEqual(len(by_id["51488"].releases), 4)
        # original_title None si es igual al título (o vacío).
        self.assertIsNone(by_id["38004"].original_title)
        self.assertIsNone(by_id["51496"].original_title)
        self.assertEqual(by_id["51496"].title, "Digger")
        # Si difiere, se conserva.
        self.assertEqual(by_id["8499"].original_title, "Nosferatu: Phantom der Nacht")
        self.assertEqual(by_id["51475"].original_title, "Ghosts: The Possession of Button House")

    def test_quality_and_dates(self):
        by_id = {it.external_id: it for it in self.items}
        scrooge = by_id["51488"]
        self.assertEqual(
            {r.quality for r in scrooge.releases}, {"1080p", "4K"}
        )
        # 4K para «WEB-DL 2160p» y «Micro4K 2160p HDR10+».
        four_k = [r for r in scrooge.releases if r.quality == "4K"]
        self.assertEqual(len(four_k), 2)

        first = self.items[0]
        self.assertEqual(first.added_at, "2026-12-28T21:09:46Z")
        r0 = first.releases[0]
        self.assertEqual(r0.added_at, "2026-12-28T21:09:46Z")
        self.assertEqual(r0.meta["release_date"], "2026-12-28T21:09:46.000Z")
        self.assertEqual(r0.release_key, "0E793B41AD9F1448F4BCE637E301E2D0")
        self.assertEqual(r0.size_bytes, 786282529)
        self.assertEqual(r0.quality, "1080p")
        self.assertEqual((r0.season, r0.episode), (1, 1))
        self.assertEqual(r0.meta["release_info"], "Reescalado IA 1080p")
        self.assertEqual(r0.meta["version_index"], 0)


class TestElInstituto(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.body = load_fixture("hs_q_instituto.json")
        cls.items = parse_titles(cls.body)
        cls.by_id = {it.external_id: it for it in cls.items}

    def test_base_titles(self):
        self.assertEqual(
            self.by_id["47356"].base_title, "El instituto"
        )
        self.assertEqual(
            self.by_id["47401"].base_title, "Instituto McKinley"
        )
        self.assertEqual(
            self.by_id["37566"].base_title,
            "Al otro lado del instituto",
        )
        self.assertEqual(
            self.by_id["12849"].base_title,
            "Apocalipsis en el instituto (High school of the Dead)",
        )
        self.assertEqual(
            self.by_id["47708"].base_title,
            "Número desconocido: Falsa identidad en el instituto",
        )

    def test_el_instituto_item_and_32_files(self):
        item = self.by_id["47356"]
        self.assertEqual(item.title, "El instituto (Temporadas 1-2)")
        self.assertEqual(item.kind, "series")
        self.assertEqual(item.original_title, "The Institute")
        self.assertEqual(item.year, 2025)
        self.assertEqual(
            item.url, "https://www.hispashare.org/?view=title&id=47356"
        )
        self.assertEqual(
            item.poster,
            "https://www.hispashare.org/images/titles/47356/cover.jpg",
        )
        self.assertEqual(
            item.genres, ["Terror", "Ciencia ficción", "Thriller"]
        )
        self.assertEqual(item.added_at, "2026-12-21T09:41:11Z")
        self.assertIn("Stephen King", item.synopsis)

        releases = item.releases
        self.assertEqual(len(releases), 32)
        self.assertEqual(len({r.release_key for r in releases}), 32)
        self.assertEqual({r.kind for r in releases}, {"episode"})
        self.assertEqual({r.quality for r in releases}, {"1080p"})
        self.assertEqual({r.season for r in releases}, {1, 2})
        self.assertEqual({r.meta["release_info"] for r in releases}, {"WEBRip 1080p"})

        counts = Counter((r.season, r.episode) for r in releases)
        expected = {
            (1, ep): 2 for ep in range(1, 9)
        }
        expected.update({(2, ep): 2 for ep in range(1, 9)})
        self.assertEqual(counts, Counter(expected))

        # 4 versiones de 8 ficheros cada una.
        self.assertEqual(
            Counter(r.meta["version_index"] for r in releases),
            Counter({0: 8, 1: 8, 2: 8, 3: 8}),
        )

        first = releases[0]
        self.assertEqual(
            first.release_name,
            "El.Instituto.2x01.Ajuste.de.cuentas."
            "(Spanish.English.Subs).WEBRip.1080p.x264-AC3.by.Mony2007.mkv",
        )
        self.assertEqual(first.release_key, "474C40C4B0594B8B2610119E075DDB89")
        self.assertEqual(first.size_bytes, 1830957495)
        self.assertEqual(first.added_at, "2026-12-21T09:41:11Z")
        self.assertEqual(first.meta["release_date"], "2026-12-21T09:41:11.000Z")
        self.assertEqual(first.meta["release_info"], "WEBRip 1080p")
        self.assertEqual(first.meta["format"], "mkv")
        self.assertEqual(first.meta["codec_video"], "x264")
        self.assertEqual(first.meta["codec_audio"], "AC3")
        self.assertEqual(
            first.meta["language"],
            ["Spanish", "English", "Spanishsub", "Englishsub"],
        )
        self.assertEqual(first.meta["imdb_id"], "tt10946316")
        self.assertEqual(first.meta["type"], "series")
        self.assertEqual(first.meta["source_type"], "series")
        self.assertEqual(first.meta["version_index"], 0)
        self.assertEqual((first.season, first.episode), (2, 1))

        link = first.links[0]
        self.assertEqual(link.type, "ed2k")
        self.assertEqual(
            link.url,
            "ed2k://|file|El.Instituto.2x01.Ajuste.de.cuentas."
            "(Spanish.English.Subs).WEBRip.1080p.x264-AC3.by.Mony2007.mkv"
            "|1830957495|474C40C4B0594B8B2610119E075DDB89|/",
        )
        self.assertEqual(link.filename, first.release_name)
        self.assertEqual(link.size, 1830957495)

        # Las versiones 2 y 3 son la temporada 1 (1x01…1x08).
        t1_first = releases[16]
        self.assertEqual((t1_first.season, t1_first.episode), (1, 1))
        self.assertEqual(t1_first.meta["version_index"], 2)
        self.assertEqual(
            t1_first.release_name,
            "El.Instituto.1x01.El.chico.."
            "(Spanish.English.Subs).WEBRip.1080p.x264-AC3.by.mony2007.mkv",
        )
        t1_alt = releases[24]
        self.assertEqual((t1_alt.season, t1_alt.episode), (1, 1))
        self.assertEqual(t1_alt.meta["version_index"], 3)
        self.assertEqual(t1_alt.meta["codec_video"], "x265")
        self.assertEqual(t1_alt.meta["codec_audio"], "EAC3")

    def test_other_titles_in_search(self):
        mckinley = self.by_id["47401"]
        self.assertEqual(mckinley.kind, "series")
        self.assertEqual(len(mckinley.releases), 54)
        self.assertEqual({r.kind for r in mckinley.releases}, {"episode"})
        self.assertEqual({r.season for r in mckinley.releases}, {1})
        self.assertEqual(
            Counter(r.meta["version_index"] for r in mckinley.releases),
            Counter({0: 18, 1: 18, 2: 18}),
        )
        self.assertEqual(
            {r.quality for r in mckinley.releases}, {"1080p", "720p"}
        )

        just_beyond = self.by_id["37566"]
        self.assertEqual(len(just_beyond.releases), 8)
        self.assertEqual({r.kind for r in just_beyond.releases}, {"episode"})
        self.assertEqual(
            {(r.season, r.episode) for r in just_beyond.releases},
            {(1, ep) for ep in range(1, 9)},
        )

        doc = self.by_id["47708"]
        self.assertEqual(doc.kind, "documentary")
        self.assertEqual({r.kind for r in doc.releases}, {"other"})
        self.assertEqual(doc.releases[0].quality, "1080p")

        movie = self.by_id["43672"]
        self.assertEqual(movie.kind, "movie")
        self.assertEqual({r.kind for r in movie.releases}, {"movie"})

        # Anime con numeración no estándar: se conserva la ficha y sus 38
        # enlaces; parse_episode no reconoce «(01-12)» ni «01.» y por eso
        # quedan como season_pack (limitación conocida de parse_episode).
        apoc = self.by_id["12849"]
        self.assertEqual(apoc.kind, "series")
        self.assertEqual(len(apoc.releases), 38)
        self.assertTrue(all(r.episode is None for r in apoc.releases))


class TestWilfredAndFrisco(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.wilfred = parse_titles(load_fixture("hs_q_wilfred.json"))
        cls.frisco = parse_titles(load_fixture("hs_q_frisco.json"))

    def test_wilfred_grouped_by_base_title(self):
        self.assertEqual(len(self.wilfred), 2)
        by_id = {it.external_id: it for it in self.wilfred}
        self.assertEqual(set(by_id), {"19966", "19965"})

        s2, s1 = by_id["19966"], by_id["19965"]
        self.assertEqual(s2.title, "Wilfred (2ª Temporada)")
        self.assertEqual(s1.title, "Wilfred (1ª Temporada)")
        for item in self.wilfred:
            self.assertEqual(item.base_title, "Wilfred")
            self.assertEqual(item.original_title, "Wilfred")
            self.assertEqual(item.kind, "series")
            self.assertEqual(item.url, f"https://www.hispashare.org/?view=title&id={item.external_id}")
            self.assertEqual(len(item.releases), 26)
            self.assertEqual({r.kind for r in item.releases}, {"episode"})
            self.assertEqual(
                Counter(r.quality for r in item.releases),
                Counter({"720p": 13, "BDrip": 13}),
            )
            self.assertEqual(
                Counter(r.meta["version_index"] for r in item.releases),
                Counter({0: 13, 1: 13}),
            )
            self.assertEqual(
                {r.meta["imdb_id"] for r in item.releases}, {"tt1703925"}
            )

        self.assertEqual(s2.year, 2012)
        self.assertEqual(s1.year, 2011)
        self.assertEqual({r.season for r in s2.releases}, {2})
        self.assertEqual({r.season for r in s1.releases}, {1})
        self.assertEqual(
            {(r.season, r.episode) for r in s2.releases},
            {(2, ep) for ep in range(1, 14)},
        )
        self.assertEqual(
            {(r.season, r.episode) for r in s1.releases},
            {(1, ep) for ep in range(1, 14)},
        )

        self.assertEqual(s2.added_at, "2013-12-07T17:06:08Z")
        self.assertEqual(s1.added_at, "2013-10-23T15:46:26Z")
        first = s2.releases[0]
        self.assertEqual(
            first.release_name,
            "Wilfred.2x01.Progreso..(Spanish.English.Subs)."
            "BDrip.720p.x264-DTS.by.althus.(sharerip).mkv",
        )
        self.assertEqual(first.release_key, "F3FC979C39453F29A5FE3BA4573476DD")
        self.assertEqual(first.size_bytes, 964175114)
        self.assertEqual(first.added_at, "2013-12-07T17:06:08Z")
        self.assertEqual(first.quality, "720p")
        self.assertEqual(first.meta["version_index"], 0)
        self.assertEqual(first.meta["release_info"], "BDrip 720p")

        avi_first = [r for r in s2.releases if r.meta["version_index"] == 1][0]
        self.assertEqual(
            avi_first.release_name,
            "Wilfred.2x01.Progreso.(Spanish.English)."
            "BDrip.by.althus.(sharerip).avi",
        )
        self.assertEqual(avi_first.release_key, "A60B578DB1807BF31128EE74B5361850")
        self.assertEqual(avi_first.size_bytes, 345952256)
        self.assertEqual(avi_first.quality, "BDrip")
        self.assertEqual(avi_first.meta["format"], "avi")

    def test_frisco_king(self):
        by_id = {it.external_id: it for it in self.frisco}
        frisco = by_id["51446"]
        self.assertEqual(frisco.title, "Frisco King (Temporada 1)")
        self.assertEqual(frisco.base_title, "Frisco King")
        self.assertEqual(frisco.original_title, "Frisco King")
        self.assertEqual(frisco.kind, "series")
        self.assertEqual(frisco.year, 2026)
        self.assertEqual(frisco.added_at, "2026-12-28T10:41:32Z")
        self.assertEqual(len(frisco.releases), 3)
        self.assertEqual({r.kind for r in frisco.releases}, {"episode"})
        self.assertEqual({r.season for r in frisco.releases}, {1})
        self.assertEqual(
            [r.episode for r in frisco.releases], [1, 2, 3]
        )
        self.assertEqual({r.quality for r in frisco.releases}, {"1080p"})
        self.assertEqual(
            [r.release_key for r in frisco.releases],
            [
                "B6BF568105D7A8B14992F30CD7748988",
                "ACF6F907F3758904B179C2ABB05AD7BB",
                "BDEAF5D030F579FFB2B1CC7C62846F92",
            ],
        )
        first = frisco.releases[0]
        self.assertEqual(
            first.release_name,
            "Frisco.King.1x01.La.vida.es.muy.perra.y.tiene.dientes."
            "(Spanish.English.Subs).WEBRip.1080p.x265-EAC3.EAC3.Atmos."
            "by.Legan.mkv",
        )
        self.assertEqual(first.size_bytes, 2168474877)
        self.assertEqual(first.added_at, "2026-12-28T10:41:32Z")
        self.assertEqual(first.meta["codec_audio"], "EAC3 EAC3 Atmos")
        self.assertEqual(first.links[0].url, _ed2k_of(first))

        # Películas del mismo resultado: no se confunden con la serie.
        siniestra = by_id["36658"]
        self.assertEqual(siniestra.kind, "movie")
        self.assertEqual(siniestra.base_title, "La ciudad siniestra")
        self.assertEqual(siniestra.original_title, "Frisco Kid")
        self.assertEqual(len(siniestra.releases), 1)
        self.assertEqual(siniestra.releases[0].kind, "movie")
        self.assertEqual(
            siniestra.releases[0].release_key,
            "F017EDCA22C69250E7B49DE26C6811A3",
        )
        self.assertEqual(siniestra.releases[0].size_bytes, 1669684058)

        rabino = by_id["18724"]
        self.assertEqual(rabino.kind, "movie")
        self.assertEqual(rabino.original_title, "The Frisco Kid")
        self.assertEqual(len(rabino.releases), 2)
        self.assertEqual({r.kind for r in rabino.releases}, {"movie"})
        self.assertEqual(
            [r.quality for r in rabino.releases], ["1080p", None]
        )
        self.assertEqual(
            [r.size_bytes for r in rabino.releases],
            [5599833617, 1887467520],
        )


def _ed2k_of(release) -> str:
    """Reconstruye el enlace eD2k esperado a partir del release."""
    link = release.links[0]
    assert link.url.startswith("ed2k://|file|")
    return link.url


# ---------------------------------------------------------------------------
# Dedupe y casos sintéticos
# ---------------------------------------------------------------------------

SYNTHETIC_SERIES = {
    "id": 999,
    "imdb_id": "tt1234567",
    "imdb_score": 70,
    "title": "Serie de Prueba (2ª Temporada)",
    "original_title": "Test Show",
    "synopsis": "Sinopsis  de   prueba ",
    "directors": ["Alguien"],
    "genres": [
        {"id": "1", "name": "Drama"},
        {"id": "2", "name": "Comedia"},
        {"id": "2", "name": "Comedia"},
    ],
    "production_year": 2024,
    "type": "series",
    "cover": "https://example.com/cover.jpg",
    "updated_at": "2026-01-02T03:04:05.000Z",
    "releases": [
        {
            "date": "2026-01-02T03:04:05.000Z",
            "codec_video": "x265",
            "codec_audio": "EAC3",
            "language": ["Spanish"],
            "format": "mkv",
            "release_info": "WEBRip 1080p",
            "size": "111",
            "elinks": [
                "ed2k://|file|Serie.de.Prueba.2x01.Piloto.1080p.mkv|1000|AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA|/",
                "ed2k://|file|Serie.de.Prueba.Temporada.2.1080p.mkv|2000|BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB|/",
                "ed2k://|file|Serie%20de%20Prueba%202x02%20Cap%C3%ADtulo.mkv|3000|CCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCC|/",
                "ed2k://|file|Serie.de.Prueba.Sin.Hash.720p.mkv|4000|/",
            ],
        },
        {
            "date": "2026-01-01T00:00:00Z",
            "codec_video": "",
            "codec_audio": "AC3",
            "language": ["English"],
            "format": "avi",
            "release_info": "HDTV 720p",
            "size": "5000",
            "elinks": [
                # Duplicado de 2x01 con el hash en minúsculas: debe deduplicarse.
                "ed2k://|file|Serie.de.Prueba.2x01.Piloto.1080p.mkv|1000|aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa|/",
                "ed2k://|file|Serie.de.Prueba.2x03.Tercero.720p.mkv|5001|DDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDD|/",
            ],
        },
    ],
}


class TestDedupeAndSynthetic(unittest.TestCase):
    def test_synthetic_series(self):
        item = parse_title(SYNTHETIC_SERIES)

        self.assertEqual(item.source, "hispashare")
        self.assertEqual(item.external_id, "999")
        self.assertEqual(item.kind, "series")
        self.assertEqual(item.title, "Serie de Prueba (2ª Temporada)")
        self.assertEqual(item.base_title, "Serie de Prueba")
        self.assertEqual(item.original_title, "Test Show")
        self.assertEqual(item.year, 2024)
        self.assertEqual(item.poster, "https://example.com/cover.jpg")
        self.assertEqual(item.synopsis, "Sinopsis de prueba")
        self.assertEqual(item.genres, ["Drama", "Comedia"])
        self.assertEqual(item.added_at, "2026-01-02T03:04:05Z")
        self.assertEqual(
            item.url, "https://www.hispashare.org/?view=title&id=999"
        )
        self.assertIs(item.raw, SYNTHETIC_SERIES)

        # 6 elinks en bruto, uno duplicado (2x01 en dos versiones) → 5 releases.
        self.assertEqual(len(item.releases), 5)
        keys = [r.release_key for r in item.releases]
        self.assertEqual(len(set(keys)), 5)

        by_name = {r.release_name: r for r in item.releases}

        ep1 = by_name["Serie.de.Prueba.2x01.Piloto.1080p.mkv"]
        self.assertEqual(ep1.release_key, "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA")
        self.assertEqual(ep1.kind, "episode")
        self.assertEqual((ep1.season, ep1.episode), (2, 1))
        self.assertEqual(ep1.quality, "1080p")
        self.assertEqual(ep1.size_bytes, 1000)
        self.assertEqual(ep1.meta["version_index"], 0)
        # Gana la primera versión (WEBRip 1080p), no la duplicada de HDTV 720p.
        self.assertEqual(ep1.meta["release_info"], "WEBRip 1080p")
        self.assertEqual(ep1.meta["format"], "mkv")
        self.assertEqual(ep1.meta["codec_video"], "x265")
        self.assertEqual(ep1.meta["codec_audio"], "EAC3")
        self.assertEqual(ep1.meta["language"], ["Spanish"])
        self.assertEqual(ep1.meta["imdb_id"], "tt1234567")
        self.assertEqual(ep1.meta["release_date"], "2026-01-02T03:04:05.000Z")
        self.assertEqual(ep1.added_at, "2026-01-02T03:04:05Z")
        self.assertEqual(ep1.links[0].filename, ep1.release_name)
        self.assertEqual(ep1.links[0].size, 1000)

        pack = by_name["Serie.de.Prueba.Temporada.2.1080p.mkv"]
        self.assertEqual(pack.kind, "season_pack")
        self.assertEqual(pack.season, 2)
        self.assertIsNone(pack.episode)
        self.assertEqual(pack.quality, "1080p")
        self.assertEqual(pack.size_bytes, 2000)
        self.assertEqual(pack.meta["version_index"], 0)

        decoded = by_name["Serie de Prueba 2x02 Capítulo.mkv"]
        self.assertEqual(decoded.release_key, "CCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCC")
        self.assertEqual(decoded.kind, "episode")
        self.assertEqual((decoded.season, decoded.episode), (2, 2))
        self.assertEqual(decoded.quality, "1080p")
        self.assertEqual(decoded.links[0].filename, "Serie de Prueba 2x02 Capítulo.mkv")
        self.assertEqual(decoded.size_bytes, 3000)

        # Enlace sin hash: release_key = sha1(enlace); tamaño del eD2k (4000),
        # no el de la versión (111).
        no_hash_url = "ed2k://|file|Serie.de.Prueba.Sin.Hash.720p.mkv|4000|/"
        no_hash = by_name["Serie.de.Prueba.Sin.Hash.720p.mkv"]
        self.assertEqual(
            no_hash.release_key,
            hashlib.sha1(no_hash_url.encode("utf-8")).hexdigest(),
        )
        self.assertRegex(no_hash.release_key, HEX40_RE)
        self.assertEqual(no_hash.size_bytes, 4000)
        self.assertEqual(no_hash.links[0].url, no_hash_url)
        self.assertEqual(no_hash.links[0].size, 4000)
        # Sin episodio: temporada 2 sacada del nombre; el título también dice 2ª.
        self.assertEqual(no_hash.kind, "season_pack")
        self.assertEqual(no_hash.season, 2)
        # parse_quality(release_info + filename): manda «WEBRip 1080p» de la
        # versión sobre el «720p» que aparece en el nombre del fichero.
        self.assertEqual(no_hash.quality, "1080p")

        ep3 = by_name["Serie.de.Prueba.2x03.Tercero.720p.mkv"]
        self.assertEqual(ep3.release_key, "DDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDD")
        self.assertEqual((ep3.season, ep3.episode), (2, 3))
        self.assertEqual(ep3.quality, "720p")
        self.assertEqual(ep3.size_bytes, 5001)
        self.assertEqual(ep3.meta["version_index"], 1)
        self.assertEqual(ep3.meta["format"], "avi")
        self.assertEqual(ep3.meta["release_info"], "HDTV 720p")
        self.assertEqual(ep3.added_at, "2026-01-01T00:00:00Z")

    def test_original_title_none_and_year_preserved(self):
        payload = {
            "id": 1,
            "title": "Película (2020)",
            "original_title": "Película (2020)",
            "type": "movie",
            "production_year": "2020",
            "updated_at": "2024-01-01T00:00:00Z",
            "genres": ["Acción"],
            "releases": [
                {
                    "date": "2024-01-01T00:00:00Z",
                    "release_info": "WEBRip 720p",
                    "format": "mkv",
                    "size": "123",
                    "language": ["Spanish"],
                    "elinks": [
                        "ed2k://|file|Pelicula.2020.720p.mkv|123|EEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEE|/"
                    ],
                }
            ],
        }
        item = parse_title(payload)
        self.assertEqual(item.title, "Película (2020)")
        self.assertEqual(item.base_title, "Película (2020)")  # el año se conserva
        self.assertIsNone(item.original_title)
        self.assertEqual(item.year, 2020)
        self.assertEqual(item.kind, "movie")
        self.assertEqual(item.releases[0].kind, "movie")
        self.assertEqual(item.releases[0].quality, "720p")
        self.assertIsNone(item.releases[0].season)
        self.assertEqual(item.releases[0].meta["type"], "movie")
        self.assertEqual(item.releases[0].meta["source_type"], "movie")

        # Si solo cambia mayúsculas/minúsculas, también es el mismo título.
        same = dict(payload, id=2, title="Digger", original_title="digger")
        self.assertIsNone(parse_title(same).original_title)
        # Vacío → None.
        empty = dict(payload, id=3, original_title="  ")
        self.assertIsNone(parse_title(empty).original_title)

    def test_kind_mapping_and_source_type(self):
        base = {
            "id": 10,
            "title": "Anime X",
            "original_title": "",
            "type": "anime",
            "releases": [],
        }
        item = parse_title(base)
        self.assertEqual(item.kind, "other")
        self.assertIsNone(item.original_title)
        self.assertEqual(item.releases, [])

        for raw_type, expected in [
            ("series", "series"),
            ("movie", "movie"),
            ("documentary", "documentary"),
            ("music", "music"),
            ("anime", "other"),
            ("", "other"),
        ]:
            with self.subTest(raw_type=raw_type):
                payload = dict(base, type=raw_type)
                self.assertEqual(parse_title(payload).kind, expected)

        # meta.type = tipo normalizado; meta.source_type = type original.
        payload = {
            "id": 11,
            "title": "Ficha rara",
            "type": "anime",
            "releases": [
                {
                    "date": "2024-01-01T00:00:00Z",
                    "release_info": "WEBRip 1080p",
                    "elinks": [
                        "ed2k://|file|Ficha.rara.1080p.mkv|10|1234567890ABCDEF1234567890ABCDEF|/"
                    ],
                }
            ],
        }
        rel = parse_title(payload).releases[0]
        self.assertEqual(rel.meta["type"], "other")
        self.assertEqual(rel.meta["source_type"], "anime")

    def test_season_fallback_from_title_and_filename(self):
        # Temporada solo en el título; el fichero no trae episodio ni temporada.
        payload = {
            "id": 5,
            "title": "Otra Serie (3ª Temporada)",
            "type": "series",
            "releases": [
                {
                    "date": "2024-01-01",
                    "release_info": "WEBRip 1080p",
                    "elinks": [
                        "ed2k://|file|Otra.Serie.Pack.1080p.mkv|10|FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF|/"
                    ],
                }
            ],
        }
        item = parse_title(payload)
        rel = item.releases[0]
        self.assertEqual(item.base_title, "Otra Serie")
        self.assertEqual(rel.kind, "season_pack")
        self.assertEqual(rel.season, 3)
        self.assertIsNone(rel.episode)
        self.assertEqual(rel.quality, "1080p")

        # Temporada solo en el nombre del fichero («Temporada.2»).
        payload2 = {
            "id": 6,
            "title": "Serie Sin Pista",
            "type": "series",
            "releases": [
                {
                    "date": "2024-01-01",
                    "release_info": "WEBRip 1080p",
                    "elinks": [
                        "ed2k://|file|Serie.Sin.Pista.Temporada.2.1080p.mkv|10|1234567890ABCDEF1234567890ABCDEF|/"
                    ],
                }
            ],
        }
        rel2 = parse_title(payload2).releases[0]
        self.assertEqual(rel2.kind, "season_pack")
        self.assertEqual(rel2.season, 2)
        self.assertIsNone(rel2.episode)

    def test_parse_titles_tolerates_shapes(self):
        single = {"id": 1, "title": "Suelta", "type": "movie"}
        self.assertEqual(len(parse_titles({"data": [single]})), 1)
        self.assertEqual(len(parse_titles({"data": single})), 1)
        self.assertEqual(len(parse_titles({"id": 1, "title": "Suelta 2", "type": "movie"})), 1)
        self.assertEqual(len(parse_titles([single])), 1)
        self.assertEqual(parse_titles({}), [])
        self.assertEqual(parse_titles({"data": []}), [])
        self.assertEqual(parse_titles(None), [])
        self.assertEqual(parse_titles({"data": [None, "x", {"id": 2, "title": "Ok", "type": "movie"}]})[0].title, "Ok")

    def test_parse_title_rejects_non_dict(self):
        with self.assertRaises(TypeError):
            parse_title([1, 2, 3])  # type: ignore[arg-type]

    def test_dedupe_keeps_first_even_within_same_version(self):
        payload = {
            "id": 7,
            "title": "Peli Repetida",
            "type": "movie",
            "releases": [
                {
                    "date": "2024-02-02T00:00:00Z",
                    "release_info": "WEBRip 1080p",
                    "elinks": [
                        "ed2k://|file|Peli.Repetida.1080p.mkv|50|ABABABABABABABABABABABABABABABAB|/",
                        "ed2k://|file|Peli.Repetida.1080p.mkv|50|ABABABABABABABABABABABABABABABAB|/",
                    ],
                },
                {
                    "date": "2024-01-01T00:00:00Z",
                    "release_info": "BDRip 720p",
                    "elinks": [
                        "ed2k://|file|Peli.Repetida.720p.mkv|40|CDCDCDCDCDCDCDCDCDCDCDCDCDCDCDCD|/"
                    ],
                },
            ],
        }
        item = parse_title(payload)
        self.assertEqual(len(item.releases), 2)
        self.assertEqual(item.releases[0].meta["release_info"], "WEBRip 1080p")
        self.assertEqual(item.releases[0].meta["version_index"], 0)
        self.assertEqual(item.releases[1].meta["version_index"], 1)

    def test_ed2k_parser_edge_cases(self):
        # Nombres con «|» y enlaces sin hash.
        url = "ed2k://|file|Peli|con|pipes.2020.mkv|12345|AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA|/"
        self.assertEqual(
            hs._parse_ed2k(url),
            ("Peli|con|pipes.2020.mkv", 12345, "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"),
        )
        self.assertEqual(
            hs._parse_ed2k("ed2k://|file|Peli%20con%20espacios.mkv|12345|")
            [0],
            "Peli con espacios.mkv",
        )
        self.assertEqual(hs._parse_ed2k(""), ("", None, ""))

    def test_parse_retry_after(self):
        self.assertEqual(hs._parse_retry_after("60"), 60)
        self.assertEqual(hs._parse_retry_after(" 1.5 "), 1.5)
        self.assertIsNone(hs._parse_retry_after(None))
        self.assertIsNone(hs._parse_retry_after(""))
        self.assertIsNone(hs._parse_retry_after("basura"))
        # Fecha HTTP en el pasado → 0.
        self.assertEqual(
            hs._parse_retry_after("Wed, 21 Oct 2015 07:28:00 GMT"), 0
        )

    def test_health_is_ok(self):
        self.assertTrue(hs._health_is_ok("OK"))
        self.assertTrue(hs._health_is_ok("ok\n"))
        self.assertTrue(hs._health_is_ok('{"status":"ok"}'))
        self.assertTrue(hs._health_is_ok('{"ok":true}'))
        self.assertFalse(hs._health_is_ok(""))
        self.assertFalse(hs._health_is_ok("KO"))
        self.assertFalse(hs._health_is_ok("<html>error</html>"))


# ---------------------------------------------------------------------------
# Cliente offline con httpx.MockTransport
# ---------------------------------------------------------------------------

class MockClientTestCase(unittest.IsolatedAsyncioTestCase):
    def make_client(self, handler) -> HispashareClient:
        client = HispashareClient(
            token=TEST_TOKEN,
            transport=httpx.MockTransport(handler),
        )
        self.addAsyncCleanup(client.close)
        return client

    @staticmethod
    def json_response(payload, status=200, headers=None):
        return httpx.Response(status, json=payload, headers=headers or {})


class TestClientOffline(MockClientTestCase):
    async def test_fetch_new_one_page(self):
        calls: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            return self.json_response(
                load_fixture("hs_titles.json"),
                headers={"RateLimit-Limit": "250", "RateLimit-Remaining": "249"},
            )

        client = self.make_client(handler)
        items = await client.fetch_new(pages=1)

        self.assertEqual(len(items), 20)
        self.assertEqual(len(calls), 1)
        request = calls[0]
        self.assertEqual(request.method, "GET")
        self.assertEqual(request.url.scheme, "https")
        self.assertEqual(request.url.host, "api.hispashare.org")
        self.assertEqual(request.url.path, "/titles")
        self.assertEqual(request.url.params.get("sort_by"), "updated_at")
        self.assertEqual(request.url.params.get("sort_order"), "desc")
        self.assertNotIn("cursor", request.url.params)
        self.assertNotIn("q", request.url.params)
        # Token en la cabecera Bearer y nunca en la URL.
        self.assertEqual(request.headers.get("authorization"), f"Bearer {TEST_TOKEN}")
        self.assertEqual(request.headers.get("accept"), "application/json")
        self.assertIn("SerieDash", request.headers.get("user-agent", ""))
        self.assertNotIn(TEST_TOKEN, str(request.url))

        self.assertEqual(client.last_status, 200)
        self.assertEqual(
            client.last_rate_limit, {"limit": 250, "remaining": 249}
        )
        self.assertEqual(items[0].external_id, "4627")
        self.assertEqual(items[0].base_title, "Cuentos asombrosos")

    async def test_fetch_new_paginates_and_dedupes(self):
        data = load_fixture("hs_titles.json")["data"]
        page1 = {"data": [data[0], data[2]], "has_more": True, "next_cursor": "CUR-1"}
        page2 = {"data": [data[2], data[3]], "has_more": False, "next_cursor": None}
        calls: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            cursor = request.url.params.get("cursor")
            body = page2 if cursor == "CUR-1" else page1
            return self.json_response(body)

        client = self.make_client(handler)
        items = await client.fetch_new(pages=2)

        self.assertEqual(len(calls), 2)
        self.assertNotIn("cursor", calls[0].url.params)
        self.assertEqual(calls[1].url.params.get("cursor"), "CUR-1")
        self.assertEqual(calls[1].url.params.get("sort_by"), "updated_at")
        self.assertEqual(calls[1].url.params.get("sort_order"), "desc")
        # data[2] (48354) aparece en las dos páginas y se devuelve una vez.
        self.assertEqual(
            [it.external_id for it in items], ["4627", "48354", "44370"]
        )

        # Con pages=5 se para en cuanto has_more=False (no pide una 3.ª página).
        items_again = await client.fetch_new(pages=5)
        self.assertEqual(len(items_again), 3)
        self.assertEqual(len(calls), 4)

    async def test_fetch_new_stops_without_cursor(self):
        calls: list[httpx.Request] = []
        body = {
            "data": load_fixture("hs_titles.json")["data"][:1],
            "has_more": True,
            "next_cursor": None,
        }

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            return self.json_response(body)

        client = self.make_client(handler)
        items = await client.fetch_new(pages=4)
        self.assertEqual(len(items), 1)
        # has_more=True pero sin cursor: no debe entrar en bucle.
        self.assertEqual(len(calls), 1)

    async def test_fetch_new_zero_or_negative_pages_no_requests(self):
        def handler(request: httpx.Request) -> httpx.Response:
            raise AssertionError("no debería hacer peticiones")

        client = self.make_client(handler)
        self.assertEqual(await client.fetch_new(pages=0), [])
        self.assertEqual(await client.fetch_new(pages=-2), [])

    async def test_search(self):
        calls: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            return self.json_response(
                load_fixture("hs_q_wilfred.json"),
                headers={"RateLimit-Limit": "250", "RateLimit-Remaining": "240"},
            )

        client = self.make_client(handler)
        items = await client.search("wilfred")

        self.assertEqual(len(items), 2)
        self.assertEqual(len(calls), 1)
        request = calls[0]
        self.assertEqual(request.url.path, "/titles")
        self.assertEqual(request.url.params.get("q"), "wilfred")
        self.assertEqual(request.url.params.get("sort_by"), "updated_at")
        self.assertEqual(request.url.params.get("sort_order"), "desc")
        self.assertEqual({it.base_title for it in items}, {"Wilfred"})
        self.assertEqual(client.last_rate_limit, {"limit": 250, "remaining": 240})

        # Alias q= (además de query posicional).
        items_alias = await client.search(q="wilfred")
        self.assertEqual(len(items_alias), 2)
        self.assertEqual(calls[-1].url.params.get("q"), "wilfred")

    async def test_search_empty_no_requests(self):
        def handler(request: httpx.Request) -> httpx.Response:
            raise AssertionError("no debería hacer peticiones")

        client = self.make_client(handler)
        self.assertEqual(await client.search(""), [])
        self.assertEqual(await client.search("   "), [])
        self.assertEqual(await client.search(), [])
        self.assertEqual(await client.search(None), [])  # type: ignore[arg-type]

    async def test_search_paginates_with_query_and_cursor(self):
        frisco = load_fixture("hs_q_frisco.json")["data"]
        page1 = {"data": [frisco[0]], "has_more": True, "next_cursor": "C1"}
        page2 = {"data": [frisco[1], frisco[2]], "has_more": False, "next_cursor": None}
        calls: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            return self.json_response(
                page2 if request.url.params.get("cursor") == "C1" else page1
            )

        client = self.make_client(handler)
        items = await client.search("frisco", pages=2)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0].url.params.get("q"), "frisco")
        self.assertNotIn("cursor", calls[0].url.params)
        self.assertEqual(calls[1].url.params.get("q"), "frisco")
        self.assertEqual(calls[1].url.params.get("cursor"), "C1")
        self.assertEqual([it.external_id for it in items], ["51446", "36658", "18724"])

    async def test_fetch_by_imdb(self):
        calls: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            if request.url.path == "/titles/imdb/tt1703925":
                return self.json_response(load_fixture("hs_q_wilfred.json"))
            return self.json_response({"data": []})

        client = self.make_client(handler)

        items = await client.fetch_by_imdb("tt1703925")
        self.assertEqual(len(items), 2)
        self.assertEqual(
            {it.base_title for it in items}, {"Wilfred"}
        )
        self.assertEqual(calls[-1].url.path, "/titles/imdb/tt1703925")

        # Acepta URL de IMDb y solo dígitos.
        items_url = await client.fetch_by_imdb(
            "https://www.imdb.com/title/tt1703925/"
        )
        self.assertEqual(len(items_url), 2)
        self.assertEqual(calls[-1].url.path, "/titles/imdb/tt1703925")

        items_digits = await client.fetch_by_imdb("1703925")
        self.assertEqual(len(items_digits), 2)
        self.assertEqual(calls[-1].url.path, "/titles/imdb/tt1703925")

        # Sólo una petición por llamada.
        self.assertEqual(len(calls), 3)

    async def test_fetch_by_imdb_empty_and_single_data(self):
        calls: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            if request.url.path.endswith("/tt0000001"):
                return self.json_response({"data": []})
            if request.url.path.endswith("/tt0000002"):
                return self.json_response(
                    {"data": {"id": 2, "title": "Única", "type": "movie"}}
                )
            return self.json_response(
                {"id": 3, "title": "Suelta", "type": "movie"}
            )

        client = self.make_client(handler)
        self.assertEqual(await client.fetch_by_imdb("tt0000001"), [])
        single = await client.fetch_by_imdb("tt0000002")
        self.assertEqual(len(single), 1)
        self.assertEqual(single[0].title, "Única")
        direct = await client.fetch_by_imdb("tt0000003")
        self.assertEqual(len(direct), 1)
        self.assertEqual(direct[0].title, "Suelta")

        # Ids no válidos: sin peticiones.
        before = len(calls)
        self.assertEqual(await client.fetch_by_imdb(""), [])
        self.assertEqual(await client.fetch_by_imdb("no-es-un-imdb"), [])
        self.assertEqual(len(calls), before)

    async def test_check(self):
        calls: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            if request.url.path == "/health":
                return httpx.Response(200, text="OK")
            return self.json_response(
                load_fixture("hs_titles.json"),
                headers={"RateLimit-Limit": "250", "RateLimit-Remaining": "241"},
            )

        client = self.make_client(handler)
        result = await client.check()

        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], 200)
        self.assertEqual(result["health"], "OK")
        self.assertEqual(result["health_status"], 200)
        self.assertEqual(result["titles"], 20)
        self.assertEqual(
            result["rate_limit"], {"limit": 250, "remaining": 241}
        )
        self.assertEqual([r.url.path for r in calls], ["/health", "/titles"])
        self.assertEqual(client.last_status, 200)
        self.assertEqual(
            client.last_rate_limit, {"limit": 250, "remaining": 241}
        )

    async def test_check_health_not_ok(self):
        calls: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            return httpx.Response(200, text="KO")

        client = self.make_client(handler)
        with self.assertRaises(HispashareError) as ctx:
            await client.check()
        self.assertIn("no respondió OK", str(ctx.exception))
        self.assertEqual(len(calls), 1)  # no llega a /titles

    async def test_check_health_http_error(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(503, text="mantenimiento")

        client = self.make_client(handler)
        with self.assertRaises(HispashareError) as ctx:
            await client.check()
        self.assertEqual(ctx.exception.status, 503)
        self.assertIn("servidor", str(ctx.exception))

    async def test_auth_error_401(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                401, json={"error": "token is missing or invalid"}
            )

        client = self.make_client(handler)
        with self.assertRaises(HispashareAuthError) as ctx:
            await client.fetch_new(pages=1)
        exc = ctx.exception
        msg = str(exc)
        self.assertEqual(exc.status, 401)
        self.assertIn("HTTP 401", msg)
        self.assertIn("token", msg.lower())
        self.assertTrue("rechazó" in msg or "Comprueba" in msg)
        # El token nunca se filtra en el error.
        self.assertNotIn(TEST_TOKEN, msg)
        self.assertEqual(client.last_status, 401)

    async def test_auth_error_403(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(403, json={"error": "forbidden"})

        client = self.make_client(handler)
        with self.assertRaises(HispashareAuthError) as ctx:
            await client.check()
        self.assertEqual(ctx.exception.status, 403)
        self.assertIn("HTTP 403", str(ctx.exception))
        self.assertNotIn(TEST_TOKEN, str(ctx.exception))

    async def test_rate_limit_429_with_retry_after(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                429,
                json={"error": "rate limit exceeded"},
                headers={
                    "Retry-After": "60",
                    "RateLimit-Limit": "250",
                    "RateLimit-Remaining": "0",
                },
            )

        client = self.make_client(handler)
        with self.assertRaises(HispashareRateLimit) as ctx:
            await client.search("wilfred")
        exc = ctx.exception
        msg = str(exc)
        self.assertEqual(exc.status, 429)
        self.assertEqual(exc.retry_after, 60)
        self.assertIn("429", msg)
        self.assertIn("60", msg)
        self.assertIn("límite", msg.lower())
        self.assertNotIn(TEST_TOKEN, msg)
        self.assertEqual(client.last_status, 429)
        self.assertEqual(
            client.last_rate_limit, {"limit": 250, "remaining": 0}
        )

    async def test_rate_limit_429_without_retry_after(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(429, json={"error": "rate limit exceeded"})

        client = self.make_client(handler)
        with self.assertRaises(HispashareRateLimit) as ctx:
            await client.fetch_new()
        self.assertIsNone(ctx.exception.retry_after)
        self.assertIn("Reintenta más tarde", str(ctx.exception))

    async def test_network_error(self):
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("fallo de red simulado", request=request)

        client = self.make_client(handler)
        with self.assertRaises(HispashareError) as ctx:
            await client.fetch_new()
        exc = ctx.exception
        self.assertNotIsInstance(exc, HispashareAuthError)
        self.assertNotIsInstance(exc, HispashareRateLimit)
        self.assertIsNone(exc.status)
        msg = str(exc)
        self.assertIn("No se pudo conectar con HispaShare", msg)
        self.assertIn("fallo de red simulado", msg)
        self.assertNotIn(TEST_TOKEN, msg)
        self.assertIsNone(client.last_status)

    async def test_timeout(self):
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("demasiado lento", request=request)

        client = self.make_client(handler)
        with self.assertRaises(HispashareError) as ctx:
            await client.fetch_new()
        exc = ctx.exception
        self.assertIsNone(exc.status)
        msg = str(exc)
        self.assertIn("Tiempo de espera agotado", msg)
        self.assertIn("HispaShare", msg)
        self.assertNotIn(TEST_TOKEN, msg)

    async def test_server_and_client_errors(self):
        cases = [
            (500, {"error": "db caída"}, "servidor", "db caída", 500),
            (400, {"error": "cursor is invalid"}, "rechazó la petición", "cursor is invalid", 400),
            (404, {"error": "not found"}, "no encontró", "not found", 404),
        ]
        for status, body, phrase, detail, expected_status in cases:
            with self.subTest(status=status):
                def handler(request: httpx.Request, status=status, body=body):
                    return httpx.Response(status, json=body)

                client = self.make_client(handler)
                with self.assertRaises(HispashareError) as ctx:
                    await client.fetch_new()
                exc = ctx.exception
                msg = str(exc)
                self.assertEqual(exc.status, expected_status)
                self.assertIn(phrase, msg)
                self.assertIn(detail, msg)
                self.assertIn(f"HTTP {status}", msg)
                self.assertEqual(client.last_status, status)

    async def test_invalid_json(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text="<html>no es json</html>")

        client = self.make_client(handler)
        with self.assertRaises(HispashareError) as ctx:
            await client.fetch_new()
        self.assertIn("no es JSON", str(ctx.exception))
        self.assertEqual(client.last_status, 200)

    async def test_error_detail_sanitizes_token(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                400, json={"error": f"token inválido: {TEST_TOKEN}"}
            )

        client = self.make_client(handler)
        with self.assertRaises(HispashareError) as ctx:
            await client.fetch_new()
        msg = str(ctx.exception)
        self.assertNotIn(TEST_TOKEN, msg)
        self.assertIn("***", msg)

    async def test_rate_limit_headers_partial_and_sticky(self):
        responses = iter(
            [
                httpx.Response(200, json=load_fixture("hs_q_frisco.json")),
                httpx.Response(
                    200,
                    json=load_fixture("hs_q_frisco.json"),
                    headers={"RateLimit-Remaining": "123"},
                ),
                httpx.Response(
                    200,
                    json=load_fixture("hs_q_frisco.json"),
                    headers={"RateLimit-Limit": "250", "RateLimit-Remaining": "122"},
                ),
            ]
        )

        def handler(request: httpx.Request) -> httpx.Response:
            return next(responses)

        client = self.make_client(handler)
        await client.fetch_new()
        self.assertEqual(
            client.last_rate_limit, {"limit": None, "remaining": None}
        )
        await client.fetch_new()
        self.assertEqual(
            client.last_rate_limit, {"limit": None, "remaining": 123}
        )
        await client.fetch_new()
        self.assertEqual(
            client.last_rate_limit, {"limit": 250, "remaining": 122}
        )

    async def test_context_manager_closes(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return self.json_response(load_fixture("hs_q_frisco.json"))

        async with HispashareClient(
            token=TEST_TOKEN, transport=httpx.MockTransport(handler)
        ) as client:
            items = await client.fetch_new()
            self.assertEqual(len(items), 3)
        # Cerrado (idempotente) y sin token en repr.
        self.assertTrue(client._client is None or client._client.is_closed)
        await client.close()
        self.assertNotIn(TEST_TOKEN, repr(client))


# ---------------------------------------------------------------------------
# Smoke test opcional contra la API real
# ---------------------------------------------------------------------------

def _live_token_available() -> bool:
    """¿Hay token para el smoke test live? No imprime ni devuelve el token."""
    try:
        return bool(hs.resolve_token())
    except HispashareAuthError:
        return False


_LIVE_TOKEN_AVAILABLE = _live_token_available()


@unittest.skipUnless(
    _LIVE_TOKEN_AVAILABLE,
    "No hay token de HispaShare (dashboard/data/hispa_token.txt o HISPASHARE_TOKEN)",
)
class TestLiveHispashare(unittest.IsolatedAsyncioTestCase):
    """Pruebas opcionales contra la API real; se saltan si no hay red."""

    async def asyncSetUp(self):
        self.client = HispashareClient()
        self.addAsyncCleanup(self.client.close)

    async def _live(self, coroutine):
        try:
            return await coroutine
        except HispashareError as exc:
            if exc.status is None:
                self.skipTest(f"Sin red o API de HispaShare inaccesible: {exc}")
            raise

    async def test_fetch_new_live(self):
        items = await self._live(self.client.fetch_new(pages=1))
        self.assertEqual(len(items), 20)
        self.assertEqual(self.client.last_status, 200)
        self.assertEqual(self.client.last_rate_limit["limit"], 250)
        self.assertIsNotNone(self.client.last_rate_limit["remaining"])
        self.assertGreaterEqual(self.client.last_rate_limit["remaining"], 0)
        self.assertLessEqual(self.client.last_rate_limit["remaining"], 250)
        self.assertTrue(all(it.source == "hispashare" for it in items))
        self.assertTrue(all(it.releases for it in items))
        self.assertTrue(all(it.added_at for it in items))

    async def test_search_live(self):
        items = await self._live(self.client.search("wilfred"))
        self.assertTrue(items, "La búsqueda de «wilfred» no devolvió resultados")
        self.assertTrue(
            any("wilfred" in it.title.lower() for it in items),
            [it.title for it in items],
        )
        self.assertTrue(any(it.base_title == "Wilfred" for it in items))
        self.assertEqual(self.client.last_status, 200)
        self.assertIsNotNone(self.client.last_rate_limit["limit"])

    async def test_check_live(self):
        result = await self._live(self.client.check())
        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], 200)
        self.assertEqual(result["rate_limit"]["limit"], 250)
        self.assertIsNotNone(result["rate_limit"]["remaining"])
        self.assertGreaterEqual(result["rate_limit"]["remaining"], 0)
        self.assertLessEqual(result["rate_limit"]["remaining"], 250)


if __name__ == "__main__":
    unittest.main()
