"""Regresión: HLS FairPlay no se elige; un fichero solo de audio no es el capítulo.

    cd dashboard && python tools/test_atres_hls.py

Sin red. Comprueba pick_source, subtítulos Atresmedia, formato yt-dlp y restos de audio.
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="sd_test_")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.downloader import Downloader, _YT_PP_RE, atres_sub_url, ytdlp_format  # noqa: E402
from app.plugins.atresplayer import pick_source  # noqa: E402
from app.plugins.base import PluginError  # noqa: E402

# Como el player de FoQ T2C1: HLS principal FairPlay, legacy y HEVC en claro.
FOQ_DRM = [
    {"type": "application/vnd.apple.mpegurl",
     "drm": {"fairplay": "https://fps.ezdrm.com/api/licenses/"},
     "src": "https://cdn.example/hls.smil/playlist.m3u8"},
    {"type": "application/dash+xml",
     "drm": {"widevine": "https://example/wv"},
     "src": "https://cdn.example/manifest.mpd"},
    {"type": "application/hls+legacy", "drm": None,
     "src": "https://cdn.example/smooth.smil/playlist.m3u8"},
    {"type": "application/hls+hevc", "drm": None,
     "src": "https://cdn.example/hevc/packaged/cmaf/playlist.m3u8"},
]

FOQ_CLEAR = [
    {"type": "application/vnd.apple.mpegurl", "drm": None,
     "src": "https://cdn.example/clear.m3u8"},
    {"type": "application/hls+legacy", "drm": None,
     "src": "https://cdn.example/legacy.m3u8"},
]


def test_pick_legacy_si_hls_tiene_fairplay():
    assert pick_source(FOQ_DRM) == "https://cdn.example/smooth.smil/playlist.m3u8"


def test_pick_mpegurl_si_esta_en_claro():
    assert pick_source(FOQ_CLEAR) == "https://cdn.example/clear.m3u8"


def test_pick_hevc_si_legacy_tambien_drm():
    sources = [
        {"type": "application/vnd.apple.mpegurl", "drm": {"fairplay": "x"},
         "src": "https://cdn.example/a.m3u8"},
        {"type": "application/hls+legacy", "drm": {"fairplay": "x"},
         "src": "https://cdn.example/b.m3u8"},
        {"type": "application/hls+hevc", "drm": None,
         "src": "https://cdn.example/c.m3u8"},
    ]
    assert pick_source(sources) == "https://cdn.example/c.m3u8"


def test_solo_drm_es_error():
    sources = [
        {"type": "application/vnd.apple.mpegurl", "drm": {"fairplay": "x"},
         "src": "https://cdn.example/a.m3u8"},
        {"type": "application/hls+legacy", "drm": {"fairplay": "x"},
         "src": "https://cdn.example/b.m3u8"},
    ]
    try:
        pick_source(sources)
    except PluginError as exc:
        assert "DRM" in str(exc)
        assert "fairplay" in str(exc)
    else:
        raise AssertionError("debía fallar si solo queda DRM")


def test_formato_ytdlp_exige_video():
    fmt = ytdlp_format(720, ["es"])
    assert "[vcodec!=?none]" in fmt
    assert not fmt.endswith("/b")
    assert fmt.split("/")[-1] != "b"


def test_subtitulos_atres_legacy_si_hevc_no():
    legacy = ("https://nogeovod-fy.atresmedia.com/vsgtv/_definst_/assets3/2026/11/04/"
              "AA128A21-BC4D-43A0-8C9D-6F0676E9263F/smooth.smil/playlist.m3u8")
    hevc = ("https://cloud3-atres-st-ams.atresmedia.com/nogeo/assets3/2026/11/04/"
            "AA128A21-BC4D-43A0-8C9D-6F0676E9263F/hevc/packaged/cmaf/playlist.m3u8")
    assert atres_sub_url(legacy, "es").endswith(
        "AA128A21-BC4D-43A0-8C9D-6F0676E9263F/es.vtt")
    assert atres_sub_url(hevc, "es") is None


def test_fase_mezcla_y_remux():
    merger = _YT_PP_RE.match('[Merger] Merging formats into "/tmp/Serie - S02E01 - Cap.mp4"')
    assert merger and merger.group(1) == "Merger"
    assert merger.group(2).endswith("Cap.mp4")
    remux = _YT_PP_RE.match(
        "[VideoRemuxer] Remuxing video from ts to mp4; Destination: /tmp/Serie - S02E01 - Cap.mp4")
    assert remux and remux.group(1) == "VideoRemuxer"
    assert (remux.group(3) or "").endswith("Cap.mp4")


def test_no_toma_m4a_ni_faac_como_capitulo():
    with tempfile.TemporaryDirectory() as tmp:
        outdir = Path(tmp)
        base = "Serie - S02E01 - Cap"
        (outdir / f"{base}.m4a").write_bytes(b"x" * 2000)
        (outdir / f"{base}.faac-Spanish.mp4").write_bytes(b"x" * 4000)
        assert Downloader._find_output(outdir, base) is None
        leftover = Downloader._audio_leftover(outdir, base)
        assert leftover is not None
        assert leftover.name.endswith(".faac-Spanish.mp4")
        (outdir / f"{base}.mp4").write_bytes(b"x" * 100)
        assert Downloader._find_output(outdir, base).name == f"{base}.mp4"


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
