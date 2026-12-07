#!/usr/bin/env python3
"""Prueba rapida del CDM y de una licencia Widevine, sin pasar por el panel.

Uso:
  python tools/drm_doctor.py --mpd "<url .mpd>" --license "<url licencias>" \
      [--cookies data/cookies/netflix.txt] [--headers '{"X-Foo":"bar"}'] \
      [--pssh "<base64 o hex>"] [--download ./salida]

Comprueba en este orden: CDM -> manifiesto -> PSSH -> licencia -> claves.
Con --download baja y descifra el capitulo igual que el panel.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import curlparse, dash, drm  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description="Diagnostico Widevine de SerieDash")
    ap.add_argument("--mpd", help="URL del manifiesto .mpd (o pasa --mpd-curl)")
    ap.add_argument("--license", help="URL del servidor de licencias (o --license-curl)")
    ap.add_argument("--mpd-curl", help="Linea cURL de la peticion del manifiesto")
    ap.add_argument("--license-curl", help="Linea cURL de la peticion de licencia")
    ap.add_argument("--cookies", help="Fichero cookies.txt o JSON")
    ap.add_argument("--headers", default="{}", help="Cabeceras extra en JSON")
    ap.add_argument("--pssh", default="", help="PSSH manual (base64 o hex)")
    ap.add_argument("--download", help="Carpeta donde descargar y descifrar")
    ap.add_argument("--quality", type=int, default=1080)
    ap.add_argument("--lang", default="")
    args = ap.parse_args()

    print("== CDM ==")
    try:
        device = drm.load_device()
        print(f"  system_id={device.system_id} level={device.security_level} type={device.type.name}")
    except drm.DrmError as exc:
        print(f"  ERROR: {exc}")
        return 2

    # cURL pegado: saca URL, cabeceras y cookies de una vez
    if args.mpd_curl:
        try:
            data = curlparse.parse(args.mpd_curl)
            args.mpd = args.mpd or data["url"]
            if data["headers"]:
                extra = json.loads(args.headers or "{}")
                extra.update(data["headers"])
                args.headers = json.dumps(extra)
            if data["cookies"] and not args.cookies:
                args.cookies = None
                print("== Cookies del cURL ==")
                print(f"  {data['cookies'].count(';') + 1} cookies")
                globals()["_CURL_COOKIES"] = data["cookies"]
        except curlparse.CurlError as exc:
            print(f"  ERROR en --mpd-curl: {exc}")
            return 2
    if args.license_curl:
        try:
            data = curlparse.parse(args.license_curl)
            args.license = args.license or data["url"]
            if data["headers"]:
                extra = json.loads(args.headers or "{}")
                extra.update(data["headers"])
                args.headers = json.dumps(extra)
            if data["cookies"] and not args.cookies and not globals().get("_CURL_COOKIES"):
                globals()["_CURL_COOKIES"] = data["cookies"]
        except curlparse.CurlError as exc:
            print(f"  ERROR en --license-curl: {exc}")
            return 2

    if not args.mpd or not args.license:
        print("ERROR: faltan --mpd/--license (o los cURL correspondientes).")
        return 2

    cookies = globals().get("_CURL_COOKIES", "")
    if args.cookies:
        cookies = drm.parse_cookie_text(Path(args.cookies).read_text("utf-8", "ignore"))
        print(f"== Cookies ==\n  {cookies.count(';') + 1 if cookies else 0} cookies cargadas")

    try:
        headers = json.loads(args.headers or "{}")
    except ValueError:
        print("  ERROR: --headers no es JSON valido")
        return 2

    print("== Manifiesto ==")
    try:
        text = drm.fetch_mpd(args.mpd, headers=headers, cookies=cookies)
    except drm.DrmError as exc:
        print(f"  ERROR: {exc}")
        return 2
    try:
        manifest = dash.parse_manifest(text, args.mpd)
    except dash.DashError as exc:
        print(f"  ERROR: {exc}")
        return 2
    print(f"  protegido={manifest.protected} duracion={manifest.duration:.0f}s "
          f"pistas={len(manifest.tracks)}")
    for track in dash.pick_tracks(manifest, quality=args.quality, lang=args.lang):
        print(f"  - {track.kind} {track.height}p {track.bandwidth // 1000}kbps "
              f"lang={track.lang or '-'} mp4={track.mp4} segs={len(track.segments)}")

    print("== PSSH ==")
    try:
        pssh = (drm.pssh_from_string(args.pssh) if args.pssh
                else drm.pssh_from_mpd(text))
        print(f"  {pssh.dumps()[:48]}...")
    except drm.DrmError as exc:
        print(f"  ERROR: {exc}")
        return 2

    print("== Licencia ==")
    try:
        keys = drm.get_keys(license_url=args.license, pssh=pssh,
                            headers=headers, cookies=cookies)
    except drm.DrmError as exc:
        print(f"  ERROR: {exc}")
        return 3
    print(f"  {len(keys.keys)} clave(s):")
    for kid, key in keys.keys:
        print(f"    {kid}:{key}")

    if not args.download:
        print("\nOK: el CDM y la licencia funcionan. Añade --download para bajar.")
        return 0

    out = Path(args.download)
    out.mkdir(parents=True, exist_ok=True)
    print(f"== Descarga en {out} ==")
    tracks = dash.pick_tracks(manifest, quality=args.quality, lang=args.lang)

    def progress(done: int, total: int, kind: str) -> None:
        print(f"\r  {kind}: {done}/{total} segmentos", end="", flush=True)

    try:
        files = dash.download(manifest, base_url=args.mpd, out_dir=out, prefix="doctor",
                              tracks=tracks,
                              headers=drm._headers(headers, cookies), progress=progress)
    except dash.DashError as exc:
        print(f"\n  ERROR: {exc}")
        return 4
    print()

    return asyncio.run(_decrypt(out, files, keys))


async def _decrypt(out: Path, files: list[Path], keys) -> int:
    from app.downloader import _is_encrypted, _replace, downloader

    decrypted: list[Path] = []
    for index, path in enumerate(files):
        if not _is_encrypted(path):
            print(f"  pista {index + 1}: sin cifrar")
            decrypted.append(path)
            continue
        dst = out / f"doctor.dec{index}.mp4"
        print(f"  pista {index + 1}: descifrando...")
        if not await downloader._drm_decrypt(0, path, dst, keys.keys):
            print("  ERROR: ninguna clave valida para esta pista")
            return 5
        decrypted.append(dst)

    final = out / "doctor.mp4"
    if len(decrypted) == 1:
        _replace(decrypted[0], final)
    else:
        from app.downloader import ffmpeg_bin

        cmd = [ffmpeg_bin(), "-hide_banner", "-y", "-loglevel", "error"]
        for path in decrypted:
            cmd += ["-i", str(path)]
        cmd += ["-c", "copy", "-movflags", "+faststart", str(final)]
        proc = await asyncio.create_subprocess_exec(*cmd)
        await proc.wait()
    print(f"\nOK -> {final} ({final.stat().st_size / 1048576:.1f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
