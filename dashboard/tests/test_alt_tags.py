"""Pruebas de etiquetas de calidad y agrupación por versión/calidad."""

from __future__ import annotations

import unittest

from starlette.datastructures import QueryParams

from app.alt import grouping, tags


class TagsTest(unittest.TestCase):
    def test_wolf_quality_raw(self):
        self.assertEqual(tags.tags_for(source="wolftorrent", release_name="HDTV-1080p", quality="1080p", meta={"quality_raw": "HDTV-1080p"}), {"HDTV", "1080p"})
        self.assertEqual(tags.tags_for(source="wolftorrent", release_name="HDTV-720p", quality="720p", meta={"quality_raw": "HDTV-720p"}), {"HDTV", "720p"})
        self.assertEqual(tags.tags_for(source="wolftorrent", release_name="4K", quality="4K", meta={"quality_raw": "4K"}), {"4K"})
        self.assertEqual(tags.tags_for(source="wolftorrent", release_name="BluRay-1080p", quality="1080p", meta={"quality_raw": "BluRay-1080p"}), {"BluRay", "1080p"})
        self.assertEqual(tags.tags_for(source="wolftorrent", release_name="BDremux-1080p", quality="1080p", meta={"quality_raw": "BDremux-1080p"}), {"BDremux", "1080p"})
        self.assertEqual(tags.tags_for(source="wolftorrent", release_name="DVDRip", quality="DVDRip", meta={"quality_raw": "DVDRip"}), {"DVDRip", "SD"})
        self.assertEqual(tags.tags_for(source="wolftorrent", release_name="HDRip", quality="HDRip", meta={"quality_raw": "HDRip"}), {"HDRip", "SD"})

    def test_hispashare_release_info(self):
        meta = {"release_info": "Reescalado IA 1080p", "format": "mkv", "codec_video": "x265", "codec_audio": "AAC"}
        self.assertEqual(
            tags.tags_for(source="hispashare", release_name="Serie.1x01.Reescalado.IA.1080p.x265-AAC.by.Locarro.mkv", quality="1080p", meta=meta),
            {"1080p", "Reescalado IA", "x265"},
        )
        meta = {"release_info": "Micro4K 2160p HDR10 DV 10Bits", "format": "mkv", "codec_video": "x265", "codec_audio": "EAC3"}
        self.assertEqual(
            tags.tags_for(source="hispashare", release_name="X.2026.Micro4K.2160p.HDR10.DV.10Bits.x265-EAC3.mkv", quality="4K", meta=meta),
            {"4K", "Micro4K", "x265"},
        )
        meta = {"release_info": "WEB-DL 2160p HDR", "format": "mkv", "codec_video": "x264", "codec_audio": "AC3"}
        self.assertEqual(tags.tags_for(release_name="X.WEB-DL.2160p.HDR.x264-AC3.mkv", quality="4K", meta=meta), {"4K", "WEB-DL", "x264"})
        meta = {"release_info": "BDRip m1080p", "format": "mkv", "codec_video": "x264", "codec_audio": "AC3"}
        self.assertEqual(tags.tags_for(release_name="X.BDRip.m1080p.x264-AC3.mkv", quality="1080p", meta=meta), {"1080p", "BDRip", "x264"})
        meta = {"release_info": "TVRip", "format": "avi", "codec_video": "XviD", "codec_audio": "MP3"}
        self.assertEqual(tags.tags_for(release_name="X.TVRip.XviD-MP3.avi", quality="TVRip", meta=meta), {"TVRip", "SD"})
        meta = {"release_info": "HDrip", "format": "avi", "codec_video": "XviD", "codec_audio": "AC3"}
        self.assertEqual(tags.tags_for(release_name="X.HDrip.XviD-AC3.by.Marc27.avi", quality="HDrip", meta=meta), {"HDRip", "SD"})

    def test_parse_and_normalize(self):
        selected = tags.parse_quality_string("4k, 1080, web-dl, HDTV, x265")
        self.assertEqual(selected["res"], {"4K", "1080p"})
        self.assertEqual(selected["fuente"], {"WEB-DL", "HDTV"})
        self.assertEqual(selected["codec"], {"x265"})
        self.assertEqual(tags.normalize_quality_string("x265,1080,4k,HDTV,webdl"), "4K,1080p,WEB-DL,HDTV,x265")
        self.assertEqual(tags.normalize_quality_string("inventada"), "")
        self.assertEqual(tags.parse_quality_string(""), {})

    def test_matches_dimensions(self):
        t = {"1080p", "WEBRip", "x264"}
        self.assertTrue(tags.matches(t, {}))
        self.assertTrue(tags.matches(t, tags.parse_quality_string("1080p")))
        self.assertTrue(tags.matches(t, tags.parse_quality_string("4K,1080p")))
        self.assertTrue(tags.matches(t, tags.parse_quality_string("1080p,WEBRip")))
        self.assertFalse(tags.matches(t, tags.parse_quality_string("720p")))
        self.assertFalse(tags.matches(t, tags.parse_quality_string("1080p,HDTV")))
        self.assertTrue(tags.matches(t, tags.parse_quality_string("WEBRip,x264")))
        self.assertFalse(tags.matches(t, tags.parse_quality_string("x265")))

    def test_filter_tags_from_request(self):
        q = QueryParams("res=4K&res=1080p&fuente=HDTV&codec=x265&fuente=inventada&q=hola")
        sel = tags.filter_tags_from_request(q)
        self.assertEqual(sel, {"res": {"4K", "1080p"}, "fuente": {"HDTV"}, "codec": {"x265"}})
        self.assertEqual(tags.selected_count(sel), 4)
        self.assertEqual(tags.filter_tags_from_request(QueryParams("")), {})


class GroupingTest(unittest.TestCase):
    def test_uploader(self):
        self.assertEqual(grouping.uploader_from_filename("A.1x01.x264-AC3.by.Mony2007.mkv"), "Mony2007")
        self.assertEqual(grouping.uploader_from_filename("A.1x01.x265-EAC3.by.Legan.mkv"), "Legan")
        self.assertEqual(grouping.uploader_from_filename("A.1x01.x264-AC3.by.althus.(sharerip).mkv"), "althus")
        self.assertEqual(grouping.uploader_from_filename("A.1x01.x264-AC3.by.Marc27.(hispashare.org).mkv"), "Marc27")
        self.assertEqual(grouping.uploader_from_filename("A.1x01.by.Bryan_122.mkv"), "Bryan_122")
        self.assertEqual(grouping.uploader_from_filename("A.1x01.sin.grupo.mkv"), "")

    def test_hispashare_group_stable(self):
        meta = {"release_info": "Reescalado IA 1080p", "format": "mkv", "codec_video": "x265", "codec_audio": "AAC"}
        k1, l1 = grouping.group_for(source="hispashare", release_name="Serie.1x01.x265-AAC.by.Locarro.mkv", quality="1080p", meta=meta)
        k2, l2 = grouping.group_for(source="hispashare", release_name="Serie.1x02.x265-AAC.by.Locarro.mkv", quality="1080p", meta=meta)
        self.assertEqual(k1, k2)
        self.assertTrue(k1.startswith("h:"))
        self.assertEqual(l1, "Reescalado IA 1080p · MKV · x265-AAC · Locarro")
        self.assertEqual(l1, l2)
        # Otro uploader/códec es otro grupo.
        meta2 = {"release_info": "Reescalado IA 1080p", "format": "mkv", "codec_video": "x265", "codec_audio": "EAC3"}
        k3, l3 = grouping.group_for(source="hispashare", release_name="Serie.1x01.x265-EAC3.by.Otro.mkv", quality="1080p", meta=meta2)
        self.assertNotEqual(k1, k3)
        self.assertIn("Otro", l3)

    def test_wolf_group_stable(self):
        k1, l1 = grouping.group_for(source="wolftorrent", release_name="Serie - 1x01 [HDTV-1080p]", quality="1080p", meta={"quality_raw": "HDTV-1080p"})
        k2, l2 = grouping.group_for(source="wolftorrent", release_name="Serie - 1x02 [HDTV-1080p]", quality="1080p", meta={"quality_raw": "HDTV-1080p"})
        k3, l3 = grouping.group_for(source="wolftorrent", release_name="Serie - 1x01 [HDTV-720p]", quality="720p", meta={"quality_raw": "HDTV-720p"})
        self.assertEqual(k1, k2)
        self.assertEqual(l1, "HDTV-1080p")
        self.assertNotEqual(k1, k3)
        self.assertEqual(l3, "HDTV-720p")
        self.assertTrue(k1.startswith("w:"))
        # El códec de la tarjeta («[x265]») separa grupos con la misma calidad.
        k4, l4 = grouping.group_for(
            source="wolftorrent", release_name="Serie - 1x01 [HDTV-1080p]",
            quality="1080p", meta={"quality_raw": "HDTV-1080p"},
            item_title="Frisco King - 1ª Temporada [x265]",
        )
        self.assertNotEqual(k1, k4)
        self.assertEqual(l4, "HDTV-1080p · x265")
        self.assertTrue(k4.endswith("|x265"))

    def test_hispashare_fallback_version(self):
        k, label = grouping.group_for(source="hispashare", release_name="X.mkv", meta={"version_index": 0})
        self.assertTrue(k.startswith("h:"))
        self.assertEqual(label, "MKV")


if __name__ == "__main__":
    unittest.main()
