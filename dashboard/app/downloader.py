from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import time
import uuid
from pathlib import Path

from . import applog, capturas, db, langs

def _certificado(cfg: dict) -> bytes | None:
    """Certificado de servicio Widevine: de la captura o de una URL."""
    import base64

    b64 = (cfg.get("service_cert_b64") or "").strip()
    if b64:
        try:
            return base64.b64decode(b64)
        except Exception:  # noqa: BLE001
            pass
    url = (cfg.get("service_cert_url") or "").strip()
    if url:
        try:
            from . import drm as _drm

            return _drm.fetch_service_certificate(url)
        except Exception:  # noqa: BLE001
            return None
    return None


YTDLP = os.environ.get("YTDLP_BIN") or shutil.which("yt-dlp") or "yt-dlp"

# Las renditions de audio HLS (Atresplayer, RTVE…) no declaran códec: acodec~=? las admite.
_H264 = "[vcodec~='^(avc|h264)']"
_AAC = "[acodec~=?'^(mp4a|aac)']"


def _lang_filter(code: str) -> str:
    """Filtro de formato yt-dlp para un idioma («es» casa con es, es-ES y spa)."""
    return f"[language~='^({re.escape(code)}|{_iso3(code)})']"


def ytdlp_format(quality: int, audio_langs: list[str] | None = None) -> str:
    """H.264 + AAC hasta `quality` de alto; si no existe, lo mejor dentro de esa altura.

    Con idiomas de audio elegidos se piden primero esas pistas (varias = multipista);
    si la fuente no etiqueta el idioma se cae al formato normal.
    """
    q = int(quality or 720)
    # Ninguna alternativa puede quedarse en solo audio: «b» a secas cae en audio
    # cuando la fuente no lista vídeo, de ahí el [vcodec!=?none] final.
    base = (
        f"bv*[height<={q}]{_H264}+ba{_AAC}"
        f"/b[height<={q}]{_H264}{_AAC}"
        f"/bv*[height<={q}]+ba*/b[height<={q}]/bv*+ba*/b[vcodec!=?none]"
    )
    langs = [code for code in (audio_langs or []) if code != "any"]
    if not langs:
        return base
    first = f"ba{_lang_filter(langs[0])}"
    pref = [f"bv*[height<={q}]{_H264}+{first}", f"bv*[height<={q}]+{first}"]
    if len(langs) > 1:
        multi = "+".join(f"ba{_lang_filter(code)}" for code in langs)
        pref = [f"bv*[height<={q}]{_H264}+{multi}", f"bv*[height<={q}]+{multi}"] + pref
    return "/".join(pref) + "/" + base


def ytdlp_sort() -> str:
    return "vcodec:h264,acodec:aac"


def ytdlp_sub_langs(codes: list[str]) -> str:
    """["es", "en"] → «es.*,spa,en.*,eng» para --sub-langs."""
    return ",".join(f"{code}.*,{_iso3(code)}" for code in codes)


SUB_EXTS = (".srt", ".vtt", ".ass")

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
      "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36")

# Carpeta del asset en los CDN de Atresmedia (…/<UUID>/hls.smil/…, …/<UUID>/smooth.smil/…).
# Junto a ella está <idioma>.vtt entero; el que anuncia el HLS es una lista de
# trozos que yt-dlp guarda tal cual y luego no se puede incrustar.
# El HLS HEVC/CMAF no publica ese VTT (404): ahí se deja que yt-dlp pida los del manifiesto.
_ATRES_ASSET_RE = re.compile(
    r"^(https?://[^/?#]*atresmedia\.com/[^?#]*?/"
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/)", re.I)


def atres_sub_url(stream: str, lang: str) -> str | None:
    raw = stream or ""
    low = raw.lower()
    if "/hevc/" in low or "/cmaf/" in low:
        return None
    m = _ATRES_ASSET_RE.match(raw)
    return f"{m.group(1)}{lang}.vtt" if m else None


def _fetch_atres_subs(stream: str, codes: list[str], outdir: Path, base: str) -> list[Path]:
    """Baja <asset>/<idioma>.vtt de Atresmedia como <base>.<idioma>.vtt."""
    import httpx

    out: list[Path] = []
    headers = {"User-Agent": UA, "Referer": "https://www.atresplayer.com/"}
    with httpx.Client(timeout=30, follow_redirects=True, headers=headers) as client:
        for code in codes:
            url = atres_sub_url(stream, code)
            if not url:
                break
            try:
                r = client.get(url)
            except httpx.HTTPError:
                continue
            if r.status_code != 200 or b"-->" not in r.content[:4000]:
                continue
            dst = outdir / f"{base}.{code}.vtt"
            try:
                dst.write_bytes(r.content)
            except OSError:
                continue
            out.append(dst)
    return out


def _is_subtitle_text(path: Path) -> bool:
    """False si el «subtítulo» es otra cosa (p.ej. una lista HLS de trozos .vtt)."""
    try:
        head = path.read_bytes()[:8000]
    except OSError:
        return False
    return b"-->" in head or (path.suffix.lower() == ".ass" and b"Dialogue:" in head)


def fmt_eta(seconds: float) -> str:
    s = max(0, int(seconds))
    h, rem = divmod(s, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def _size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def _line_has_drm(line: str) -> bool:
    """True si yt-dlp/ffmpeg tropieza con un HLS FairPlay (SAMPLE-AES)."""
    low = (line or "").lower()
    return (
        "drm protected" in low
        or "sample-aes" in low
        or "skd://" in low
        or "unable to open key file" in low
    )


def _parse_duration(info: str) -> float | None:
    m = re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", info or "")
    if not m:
        return None
    dur = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    return dur or None


# Líneas de yt-dlp que marcan en qué está (para la fase que se ve en la cola).
_YT_FORMATS_RE = re.compile(r"^\[info\] .*: Downloading \d+ format\(s\): (\S+)")
_YT_DEST_RE = re.compile(r"^\[download\] Destination: (.+)$")
_YT_DONE_RE = re.compile(r"^\[download\] (.+) has already been downloaded")
# Pasos de ffmpeg dentro de yt-dlp: escriben en <fichero>.temp.<ext> y no informan.
# Merger/Fixup/Metadata citan la ruta; Remuxer/Convertor usan «Destination: ruta».
_YT_PP_RE = re.compile(
    r'^\[(Merger|EmbedSubtitle|Fixup\w+|VideoRemuxer|VideoConvertor|Metadata)\] '
    r'(?:.*?"([^"]+)"|.*?Destination:\s*(.+))\s*$')
_YT_PP_LABELS = {
    "Merger": "Mezclando audio y vídeo",
    "EmbedSubtitle": "Incrustando subtítulos",
    "VideoRemuxer": "Remuxando a MP4",
    "VideoConvertor": "Codificando vídeo",
    "Metadata": "Escribiendo metadatos",
}
_SIDE_EXTS = {".vtt", ".srt", ".ass", ".ttml", ".json3", ".srv3", ".dfxp", ".jpg", ".webp", ".png"}


_TOOLS = Path(__file__).resolve().parent.parent / "tools"


def _unlink(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


# Restos de una descarga sin terminar, relativos al nombre base del capítulo:
# .part/.ytdl de yt-dlp, pistas sin unir (.f137.mp4), temporales de mezcla,
# conversión y DRM. El fichero final `<base>.<ext>` nunca encaja.
_PARTIAL_RE = re.compile(
    r"\.part(-Frag\d+)?$|\.part\.|\.ytdl$|^\.temp\.\w+$|\.h264aac\.mp4$|\.subs\.mp4$"
    r"|^\.(enc|dec)\d+\.mp4$"
    r"|^\.f[\w-]+\.(mp4|m4a|m4v|webm|mkv|ts|mp3|aac|opus)$",
    re.I,
)


def human_size(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def remove_partials(targets: list[tuple[Path, str]]) -> int:
    """Borra los restos sin terminar de cada (carpeta, base). Devuelve bytes liberados."""
    by_dir: dict[Path, set[str]] = {}
    for outdir, base in targets:
        by_dir.setdefault(outdir, set()).add(base)
    freed = 0
    for outdir, bases in by_dir.items():
        try:
            entries = [p for p in outdir.iterdir() if p.is_file()]
        except OSError:
            continue
        for p in entries:
            for base in bases:
                if not p.name.startswith(base + "."):
                    continue
                if not _PARTIAL_RE.search(p.name[len(base):]):
                    continue
                try:
                    size = p.stat().st_size
                    p.unlink()
                    freed += size
                except OSError:
                    pass
                break
    return freed


def _partial_targets(episode_ids: list[int]) -> list[tuple[Path, str]]:
    out = []
    for ep_id in episode_ids:
        row = db.one(
            "SELECT e.season, e.number, e.title, e.status, s.title AS series_title"
            " FROM episodes e JOIN series s ON s.id=e.series_id WHERE e.id=?", (ep_id,))
        if not row or row["status"] == "done":
            continue
        outdir, base, _ = episode_paths({"title": row["series_title"]}, row)
        out.append((outdir, base))
    return out


def _replace(src: Path, dst: Path) -> None:
    try:
        if dst.exists():
            dst.unlink()
        src.replace(dst)
    except OSError:
        pass


MEDIA_EXTS = (".mp4", ".m4s", ".m4v", ".cmfv", ".webm", ".ts")


_LANGS = ("es", "en", "fr", "de", "it", "pt", "ca", "eu", "gl", "ja", "ko", "zh",
          "ru", "ar", "hi", "nl", "pl", "tr", "sv", "da", "fi", "el", "he", "cs")

# MP4/Matroska esperan ISO-639-2 (tres letras) en las etiquetas de idioma.
_ISO639_2 = {
    "es": "spa", "en": "eng", "fr": "fra", "de": "deu", "it": "ita", "pt": "por",
    "ca": "cat", "eu": "eus", "gl": "glg", "ja": "jpn", "ko": "kor", "zh": "zho",
    "ru": "rus", "ar": "ara", "hi": "hin", "nl": "nld", "pl": "pol", "tr": "tur",
    "sv": "swe", "da": "dan", "fi": "fin", "el": "ell", "he": "heb", "cs": "ces",
}


def _iso3(code: str) -> str:
    return _ISO639_2.get((code or "").lower(), code or "und")


def _lang_from_name(name: str) -> str:
    """Intenta sacar el idioma del nombre del fichero de subtítulos."""
    import re as _re

    low = name.lower()
    for code in _LANGS:
        if _re.search(rf"(^|[._-]){code}([._-]|$)", low):
            return code
    return "und"


def _is_media_url(url: str) -> bool:
    path = url.split("?", 1)[0].lower()
    return any(path.endswith(ext) for ext in MEDIA_EXTS)


def _is_encrypted(path: Path) -> bool:
    """True si el MP4 contiene cajas de cifrado CENC (tenc/encv/enca)."""
    try:
        with path.open("rb") as fh:
            data = fh.read(4 * 1024 * 1024)
    except OSError:
        return True
    return any(tag in data for tag in (b"tenc", b"encv", b"enca"))


def mp4decrypt_bin() -> str | None:
    env = os.environ.get("MP4DECRYPT_BIN")
    if env:
        return env
    local = _TOOLS / "mp4decrypt"
    if local.is_file():
        return str(local)
    return shutil.which("mp4decrypt")


def ffmpeg_bin() -> str:
    env = os.environ.get("FFMPEG_BIN")
    if env:
        return env
    local = _TOOLS / "ffmpeg"
    if local.is_file():
        return str(local)
    return shutil.which("ffmpeg") or "ffmpeg"

BAD = '<>:"/\\|?*'
_EP_PREFIX = __import__("re").compile(
    r"^\s*(?:T|S)?\d{1,2}\s*[-xXeE]\s*(?:C|E)?\d{1,3}\s*[:.\-]?\s*",
    __import__("re").I,
)


def safe_name(name: str) -> str:
    clean = "".join(c for c in (name or "") if c not in BAD).strip().strip(".")
    clean = " ".join(clean.split())
    return clean[:180] or "serie"


def episode_title_clean(title: str) -> str:
    """Quita prefijos tipo 'T2 - C1:' del título del capítulo."""
    t = _EP_PREFIX.sub("", (title or "").strip())
    return safe_name(t) or "Capitulo"


def episode_paths(series: dict, episode: dict) -> tuple[Path, str, Path]:
    """Devuelve (carpeta, nombre_base_sin_ext, ruta_final_mp4_preferida).

    Estructura:
      Series/<serie>/Season X/<serie> - S0XE0X - <capitulo>.mp4
    """
    serie = safe_name(series.get("title") or "Serie")
    season = int(episode.get("season") or 1)
    number = int(episode.get("number") or 0)
    cap = episode_title_clean(episode.get("title") or "")
    code = f"S{season:02d}E{number:02d}"
    outdir = db.SERIES_DIR / serie / f"Season {season}"
    base = f"{serie} - {code} - {cap}"
    # Límite razonable de nombre de fichero en filesystems comunes.
    if len(base) > 200:
        base = base[:200].rstrip(" .-_")
    return outdir, base, outdir / f"{base}.mp4"


def media_path(file_value: str | None) -> Path | None:
    """Resuelve la ruta guardada en episodes.file (relativa a DATA o absoluta)."""
    if not file_value:
        return None
    p = Path(file_value)
    if p.is_absolute():
        return p
    return db.DATA / p


def export_dir() -> Path | None:
    raw = (db.settings().get("export_dir") or "").strip()
    if not raw:
        return None
    return Path(raw).expanduser()


def export_season_dir(dest_root: Path, series: dict, episode: dict) -> Path:
    serie = safe_name(series.get("title") or "Serie")
    return dest_root / serie / f"Season {int(episode.get('season') or 1)}"


def relocate_download(final: Path, series: dict, episode: dict) -> Path:
    """Si hay export_dir, mueve el vídeo (y sidecars) a la carpeta compartida.

    Mantiene Series/<serie>/Season X/…. Si falla el destino, deja el fichero local.
    """
    dest_root = export_dir()
    if not dest_root:
        return final
    try:
        dest_root.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        db.log(f"export_dir no usable ({dest_root}): {exc}", "warn")
        return final

    target_dir = export_season_dir(dest_root, series, episode)
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        db.log(f"No se pudo crear {target_dir}: {exc}", "warn")
        return final

    moved = final
    # Vídeo + posibles subtítulos/sidecars con el mismo stem.
    stem = final.stem
    parent = final.parent
    candidates = [final]
    try:
        for p in parent.glob(f"{stem}.*"):
            if p != final and p.is_file():
                candidates.append(p)
    except OSError:
        pass

    for src in candidates:
        dst = target_dir / src.name
        try:
            if dst.exists():
                dst.unlink()
            shutil.move(str(src), str(dst))
            if src == final:
                moved = dst
        except OSError as exc:
            db.log(f"No se pudo mover {src.name} → {dst}: {exc}", "warn")
            return final
    return moved


def store_file_ref(path: Path) -> str:
    """Guarda ruta relativa a DATA si cabe; si no, absoluta (export en red)."""
    try:
        return str(path.resolve().relative_to(db.DATA.resolve()))
    except ValueError:
        return str(path.resolve())


class Downloader:
    def __init__(self) -> None:
        self.tasks: list[asyncio.Task] = []
        self.procs: dict[int, asyncio.subprocess.Process] = {}
        self.cancelled: set[int] = set()
        self._progress_ts: dict[int, float] = {}

    async def start(self) -> None:
        # Jobs que quedaron a medias en un reinicio vuelven a la cola.
        db.x("UPDATE jobs SET status='pending', progress=0, phase=NULL WHERE status='running'")
        db.x("UPDATE episodes SET status='queued' WHERE status='downloading'")
        workers = max(1, min(4, int(db.settings().get("workers", "2") or 2)))
        for i in range(workers):
            self.tasks.append(asyncio.create_task(self._worker(i)))

    async def stop(self) -> None:
        for p in list(self.procs.values()):
            try:
                p.terminate()
            except ProcessLookupError:
                pass
        for t in self.tasks:
            t.cancel()

    # ------------------------------------------------------------------
    async def _worker(self, wid: int) -> None:
        while True:
            job = self._claim()
            if not job:
                await asyncio.sleep(2)
                continue
            try:
                await self._run(job)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - se refleja en la UI
                import traceback

                detalle = f"{type(exc).__name__}: {exc}".strip()
                applog.log("error", f"job {job['id']} excepcion {detalle}\n"
                                    + traceback.format_exc()[:1500])
                self._fail(job["id"], job["episode_id"], f"Error interno · {detalle}")

    def _claim(self) -> dict | None:
        if db.auto_mode() == "stop" or db.queue_paused():
            return None
        with db.conn() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute(
                "SELECT id, episode_id FROM jobs WHERE status='pending'"
                " ORDER BY position, id LIMIT 1"
            ).fetchone()
            if not row:
                c.commit()
                return None
            c.execute(
                "UPDATE jobs SET status='running', started_at=?, progress=0,"
                " speed=NULL, eta=NULL, phase='Preparando' WHERE id=?",
                (db.now(), row["id"]),
            )
            c.execute("UPDATE episodes SET status='downloading', updated_at=? WHERE id=?",
                      (db.now(), row["episode_id"]))
            c.commit()
            return {"id": row["id"], "episode_id": row["episode_id"]}

    # ------------------------------------------------------------------
    async def _run(self, job: dict) -> None:
        job_id, ep_id = job["id"], job["episode_id"]
        episode = db.one("SELECT * FROM episodes WHERE id=?", (ep_id,))
        if not episode:
            self._fail(job_id, ep_id, "El capitulo ya no existe.")
            return
        series = db.one("SELECT * FROM series WHERE id=?", (episode["series_id"],))
        platform = db.one("SELECT * FROM platforms WHERE key=?", (series["platform_key"],)) if series else None
        if not series or not platform:
            self._fail(job_id, ep_id, "Serie o plataforma borrada.")
            return

        from . import plugins  # import perezoso para evitar ciclos

        plugin = plugins.get(platform)
        try:
            stream = await self._resolve_con_reintentos(plugin, series, episode)
        except plugins.PluginError as exc:
            self._fail(job_id, ep_id, str(exc))
            return

        outdir, base, _prefer = episode_paths(series, episode)

        # Contenido protegido con Widevine (Netflix, Prime, Disney+...):
        # se obtienen las claves con el CDM y se descifra al vuelo con ffmpeg.
        if platform.get("plugin") == "dashdrm":
            await self._run_drm(job, series, episode, platform, stream, outdir, base)
            return

        outdir.mkdir(parents=True, exist_ok=True)
        quality = int(series.get("quality") or 720)
        sub_langs = langs.parse(series.get("subs"))
        audio_langs = langs.parse(series.get("audio"))
        cfg = db.platform_config(platform)

        atres_subs = bool(sub_langs) and atres_sub_url(stream, sub_langs[0]) is not None
        cmd = [
            YTDLP, "--no-color", "--newline", "--no-playlist", "--continue",
            # Un solo vídeo: no dar por buena una descarga a medias.
            "--abort-on-error",
            "-f", ytdlp_format(quality, audio_langs),
            "--merge-output-format", "mp4",
            "--retries", "15", "--fragment-retries", "30",
            "--concurrent-fragments", "4",
        ]
        if len(audio_langs) > 1:
            cmd += ["--audio-multistreams"]
        cmd += self._ytdlp_session_args(platform, cfg, stream)
        cmd += ["-S", ytdlp_sort()]
        if sub_langs and not atres_subs:
            # --embed-subs sin --write-subs: yt-dlp los mete en el MP4 (mov_text) y borra
            # los sueltos. Si no puede, quedan sueltos y _embed_sidecar_subs lo reintenta.
            cmd += ["--sub-langs", ytdlp_sub_langs(sub_langs), "--sub-format", "srt/vtt/best",
                    "--convert-subs", "srt", "--embed-subs"]
        cmd += ["-o", str(outdir / f"{base}.%(ext)s"), stream]

        if job_id in self.cancelled:
            self._finish_cancel(job_id, ep_id)
            return
        self._phase(job_id, "Conectando")
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT
        )
        self.procs[job_id] = proc

        tail: list[str] = []
        drm = False
        last_push = 0.0
        loop = asyncio.get_running_loop()
        ctx: dict = {"n": 1, "parts": [], "watch": None}
        assert proc.stdout is not None
        try:
            async for raw in proc.stdout:
                line = raw.decode("utf-8", "replace").rstrip()
                tail = (tail + [line])[-30:]
                drm = drm or _line_has_drm(line)
                self._ytdlp_stage(job_id, line, ctx)
                self._parse_progress(job_id, line)
                if loop.time() - last_push > 1.5:
                    last_push = loop.time()
                    self._push(job_id, line)
            code = await proc.wait()
        finally:
            self._stop_watch(ctx)
            self.procs.pop(job_id, None)

        if job_id in self.cancelled:
            self._finish_cancel(job_id, ep_id)
            return

        if drm:
            remove_partials([(outdir, base)])
            self._fail(job_id, ep_id,
                       "El vídeo de este capítulo viene cifrado con DRM (FairPlay/SAMPLE-AES); "
                       "solo se podía bajar el audio y no se guarda.")
            return
        final = self._find_output(outdir, base)
        if final is None:
            leftover = self._audio_leftover(outdir, base)
            if leftover is not None:
                size = leftover.stat().st_size
                remove_partials([(outdir, base)])
                _unlink(leftover)
                self._fail(job_id, ep_id,
                           f"La descarga dejó solo audio ({leftover.name}, {human_size(size)}), "
                           "sin vídeo. No se marca como descargado.")
                return
            self._fail(job_id, ep_id, self._ytdlp_error(tail, code))
            return
        # Si yt-dlp salió con error pero el fichero está completo, lo damos por bueno.
        if code != 0 and final.stat().st_size < 100_000:
            self._fail(job_id, ep_id, self._ytdlp_error(tail, code))
            return
        problem = await self._media_problem(final)
        if problem:
            _unlink(final)
            remove_partials([(outdir, base)])
            detalle = f"\n{self._ytdlp_error(tail, code)}" if code else ""
            self._fail(job_id, ep_id, problem + detalle)
            return

        final = await self._ensure_h264_aac(job_id, final)
        if job_id in self.cancelled:
            self._finish_cancel(job_id, ep_id)
            return
        extra = ""
        if atres_subs:
            self._phase(job_id, "Bajando subtítulos")
            await asyncio.to_thread(_fetch_atres_subs, stream, sub_langs, outdir, base)
        if sub_langs:
            final, n_subs = await self._embed_sidecar_subs(job_id, final, outdir, base)
            extra = f" (subtítulos incrustados: {n_subs})" if n_subs else " (sin subtítulos en la fuente)"
        if job_id in self.cancelled:
            self._finish_cancel(job_id, ep_id)
            return
        await self._mark_done(job_id, ep_id, series, episode, final, extra=extra)

    @staticmethod
    async def _probe(path: Path) -> str:
        """Salida de `ffmpeg -i` (vacía si falla)."""
        try:
            proc = await asyncio.create_subprocess_exec(
                ffmpeg_bin(), "-hide_banner", "-i", str(path),
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
            )
            _, err = await asyncio.wait_for(proc.communicate(), timeout=60)
        except (OSError, asyncio.TimeoutError):
            return ""
        return (err or b"").decode("utf-8", "replace")

    async def _embed_sidecar_subs(self, job_id: int, path: Path, outdir: Path,
                                  base: str) -> tuple[Path, int]:
        """Mete en el MP4 los subtítulos que yt-dlp haya dejado sueltos.

        Devuelve (fichero, nº de pistas de subtítulos dentro). Si ffmpeg no puede,
        los sueltos se quedan junto al vídeo como último recurso.
        """
        sidecars = []
        for p in sorted(outdir.glob(f"{base}.*")):
            if p.suffix.lower() not in SUB_EXTS or not p.is_file():
                continue
            if _is_subtitle_text(p):
                sidecars.append(p)
            else:
                db.log(f"Subtítulo no válido descartado: {p.name}", "warn")
                _unlink(p)
        info = await self._probe(path)
        dentro = len(re.findall(r"Stream #\S+.*?: Subtitle:", info))
        if not sidecars:
            return path, dentro
        if dentro and path.suffix.lower() == ".mp4":
            for p in sidecars:
                _unlink(p)
            return path, dentro

        tmp = path.with_name(path.stem + ".subs.mp4")
        cmd = [ffmpeg_bin(), "-hide_banner", "-y", "-loglevel", "error", "-i", str(path)]
        for p in sidecars:
            cmd += ["-i", str(p)]
        cmd += ["-map", "0:v", "-map", "0:a?"]
        for i in range(len(sidecars)):
            cmd += ["-map", f"{i + 1}:0"]
        cmd += ["-c", "copy", "-c:s", "mov_text"]
        for i, p in enumerate(sidecars):
            lang = _lang_from_name(p.name[len(base):])
            cmd += [f"-metadata:s:s:{i}", f"language={_iso3(lang)}"]
        cmd += ["-movflags", "+faststart", str(tmp)]
        self._push(job_id, f"Incrustando {len(sidecars)} subtítulo(s) en el MP4…")
        code = await self._spawn(job_id, cmd, duration=_parse_duration(info),
                                 phase="Incrustando subtítulos")
        if code != 0 or not tmp.is_file() or tmp.stat().st_size < path.stat().st_size * 0.9:
            _unlink(tmp)
            db.log(f"No se pudieron incrustar los subtítulos de {path.name}; "
                   f"se dejan como fichero aparte.", "warn")
            return path, dentro
        target = path.with_suffix(".mp4")
        _replace(tmp, target)
        if not target.is_file() or tmp.exists():
            _unlink(tmp)
            return path, dentro
        if path != target:
            _unlink(path)
        for p in sidecars:
            _unlink(p)
        return target, len(sidecars)

    async def _ensure_h264_aac(self, job_id: int, path: Path) -> Path:
        """Deja el fichero en MP4 con vídeo H.264 y audio AAC (copia lo que ya cumple)."""
        ffmpeg = ffmpeg_bin()
        info = await self._probe(path)
        if not info:
            return path
        vcodecs = re.findall(r"Stream #\S+.*?: Video: (\w+)", info)
        acodecs = re.findall(r"Stream #\S+.*?: Audio: (\w+)", info)
        scodecs = re.findall(r"Stream #\S+.*?: Subtitle: (\w+)", info)
        video_ok = all(c == "h264" for c in vcodecs)
        audio_ok = all(c == "aac" for c in acodecs)
        subs_ok = all(c == "mov_text" for c in scodecs)
        if video_ok and audio_ok and subs_ok and path.suffix.lower() == ".mp4":
            return path

        dur = _parse_duration(info)
        dst = path.with_name(path.stem + ".h264aac.mp4")
        if not video_ok:
            fase = "Codificando vídeo a H.264"
        elif not audio_ok:
            fase = "Convirtiendo audio a AAC"
        else:
            fase = "Remuxando a MP4"

        def build(con_subs: bool) -> list[str]:
            cmd = [ffmpeg, "-hide_banner", "-y", "-loglevel", "error", "-nostats",
                   "-progress", "pipe:1", "-i", str(path),
                   "-map", "0:v:0", "-map", "0:a?"]
            if con_subs:
                cmd += ["-map", "0:s?"]
            cmd += ["-c", "copy"]
            if not video_ok:
                cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p"]
            if not audio_ok:
                cmd += ["-c:a", "aac", "-b:a", "192k"]
            if con_subs:
                cmd += ["-c:s", "mov_text"]
            return cmd + ["-movflags", "+faststart", str(dst)]

        self._push(job_id, f"Convirtiendo a H.264/AAC (vídeo {','.join(vcodecs) or '?'}, "
                           f"audio {','.join(acodecs) or '?'})…")
        code = await self._spawn(job_id, build(bool(scodecs)), duration=dur, phase=fase)
        if code != 0 and scodecs:
            # Subtítulos de imagen (DVB/PGS) no caben en mov_text: mejor sin ellos que nada.
            self._push(job_id, "Los subtítulos no se pueden pasar a MP4; se convierte sin ellos.")
            code = await self._spawn(job_id, build(False), duration=dur, phase=fase)
        if code != 0 or not dst.is_file() or dst.stat().st_size < 100_000:
            _unlink(dst)
            db.log(f"No se pudo convertir {path.name} a H.264/AAC; se deja el original.", "warn")
            return path
        target = path.with_suffix(".mp4")
        _replace(dst, target)
        if not target.is_file() or dst.exists():
            _unlink(dst)
            return path
        if path != target:
            _unlink(path)
        return target

    # ------------------------------------------------------------------
    # yt-dlp (Atresplayer / RTVE / Mitele)
    # ------------------------------------------------------------------
    async def _resolve_con_reintentos(self, plugin, series: dict, episode: dict,
                                      intentos: int = 3) -> str:
        """Resuelve la URL de descarga; reintenta cortes de red (ConnectError)."""
        import httpx

        from . import plugins

        ultimo: Exception | None = None
        for n in range(intentos):
            try:
                return await plugin.resolve(series, episode)
            except plugins.PluginError:
                raise
            except (httpx.HTTPError, OSError, TimeoutError) as exc:
                ultimo = exc
                await asyncio.sleep(1.5 * (n + 1))
        raise plugins.PluginError(
            f"No se pudo resolver el capítulo tras {intentos} intentos: {ultimo}"
        )

    @staticmethod
    def _ytdlp_session_args(platform: dict, cfg: dict, stream: str) -> list[str]:
        """Cookies y cabeceras de sesión para que los fragmentos HLS no fallen a mitad."""
        args: list[str] = ["--user-agent", UA]
        referer = ""
        key = platform.get("key") or ""
        if key == "atresplayer" or "atresplayer" in (stream or ""):
            referer = "https://www.atresplayer.com/"
        elif key == "rtve" or "rtve.es" in (stream or ""):
            referer = "https://www.rtve.es/"
        elif "mediasetinfinity" in (stream or ""):
            referer = "https://www.mediasetinfinity.es/"
        elif key == "mitele" or "mitele" in (stream or ""):
            referer = "https://www.mitele.es/"
        if referer:
            args += ["--referer", referer, "--add-header", f"Origin: {referer.rstrip('/')}"]

        netscape = Downloader._netscape_cookies_path(platform, cfg)
        if netscape:
            args += ["--cookies", str(netscape)]
        return args

    @staticmethod
    def _netscape_cookies_path(platform: dict, cfg: dict) -> Path | None:
        """Devuelve un .txt Netscape para yt-dlp (convierte JSON si hace falta)."""
        from . import cookies as cookies_mod

        key = platform.get("key") or "plat"
        domain_hint = {
            "atresplayer": "atresplayer.com",
            "rtve": "rtve.es",
            "mitele": ["mitele.es", "mediasetinfinity.es"],
        }.get(key, "")

        raw = ""
        src = Downloader._cookie_file_for(platform, cfg)
        if src and src.is_file():
            try:
                raw = src.read_text("utf-8", "ignore")
            except OSError:
                raw = ""
        if not raw:
            raw = (cfg.get("cookie") or "").strip()
        if not raw:
            return None

        out = db.COOKIES_DIR / f".ytdlp-{key}.netscape.txt"
        try:
            out.write_text(cookies_mod.to_netscape(raw, domain_hint), encoding="utf-8")
            return out
        except OSError:
            return None

    @staticmethod
    def _find_output(outdir: Path, base: str) -> Path | None:
        """El fichero final `<base>.<ext>` aunque yt-dlp haya dejado mkv/webm en vez de mp4.

        Solo el nombre exacto: las pistas sin unir (`<base>.f3480.mp4`,
        `<base>.faac-Spanish.mp4`) no son el capítulo.
        """
        for ext in (".mp4", ".mkv", ".webm", ".m4v", ".mov", ".ts"):
            p = outdir / f"{base}{ext}"
            if p.is_file() and p.stat().st_size > 0:
                return p
        return None

    @staticmethod
    def _audio_leftover(outdir: Path, base: str) -> Path | None:
        """Pista de audio suelta (`base.m4a`, `base.faac-Spanish.mp4`) si no hay vídeo final."""
        audio_ext = {".m4a", ".aac", ".mp3", ".opus"}
        try:
            entries = [p for p in outdir.iterdir() if p.is_file()]
        except OSError:
            return None
        found: list[Path] = []
        for p in entries:
            if not p.name.startswith(base + "."):
                continue
            suf = p.suffix.lower()
            mid = p.name[len(base):].lower()
            if suf in audio_ext or ".faac" in mid:
                if p.stat().st_size > 0:
                    found.append(p)
        if not found:
            return None
        found.sort(key=lambda p: -p.stat().st_size)
        return found[0]

    @staticmethod
    def _ytdlp_error(tail: list[str], code: int) -> str:
        errores = [ln for ln in tail if "ERROR:" in ln or "error:" in ln]
        if errores:
            return "\n".join(errores[-3:])[:1200]
        utiles = [ln for ln in tail if ln and not ln.startswith("[download]")]
        if utiles:
            return ("\n".join(utiles[-6:]) + f"\n(yt-dlp código {code})")[:1200]
        return f"yt-dlp salió con código {code} y no dejó fichero final."

    # ------------------------------------------------------------------
    # Descarga de DASH protegido con Widevine
    # ------------------------------------------------------------------
    @staticmethod
    def _cookie_file_for(platform: dict, cfg: dict) -> Path | None:
        """Fichero de cookies configurado o, si no, el que haya en la carpeta."""
        name = (cfg.get("cookies_file") or "").strip()
        if name:
            path = db.COOKIES_DIR / name
            if path.is_file():
                return path
        candidates = [platform["key"] + ext for ext in (".txt", ".json")]
        if platform["key"] == "drm":
            candidates += ["netflix.txt", "netflix.json", "prime.txt",
                           "prime.json", "amazon.txt", "amazon.json"]
        for candidate in candidates:
            path = db.COOKIES_DIR / candidate
            if path.is_file():
                return path
        return None

    @staticmethod
    def _save_platform_cfg(platform: dict, cambios: dict) -> None:
        """Guarda cambios sueltos en la config de la plataforma."""
        if not cambios:
            return
        actual = db.platform_config(platform)
        actual.update(cambios)
        crudo = json.dumps(actual)
        db.x("UPDATE platforms SET config=? WHERE key=?", (crudo, platform["key"]))
        # Refrescar la copia en memoria para que _drm_config la vea al momento.
        try:
            platform["config"] = crudo
        except TypeError:
            pass

    def _ensure_prime_device(self, platform: dict, cfg: dict) -> dict:
        """Prime necesita un deviceID estable; si no hay, se genera y se guarda.

        El reproductor web lo crea en el navegador y lo guarda en localStorage,
        asi que uno propio y persistente sirve igual.
        """
        if (cfg.get("device_id") or "").strip():
            return cfg
        cfg["device_id"] = str(uuid.uuid4())
        actual = db.platform_config(platform)
        actual["device_id"] = cfg["device_id"]
        db.x("UPDATE platforms SET config=? WHERE key=?",
             (json.dumps(actual), platform["key"]))
        return cfg

    def _drm_config(self, platform: dict) -> dict:
        from . import drm

        cfg = db.platform_config(platform)
        headers: dict = {}
        raw_headers = cfg.get("headers")
        if isinstance(raw_headers, str) and raw_headers.strip():
            try:
                headers = json.loads(raw_headers)
            except ValueError:
                headers = {}
            if not isinstance(headers, dict):
                headers = {}
        elif isinstance(raw_headers, dict):
            headers = raw_headers

        cookies = ""
        cookies_raw = ""
        path = self._cookie_file_for(platform, cfg)
        if path is not None:
            try:
                cookies_raw = path.read_text("utf-8", "ignore")
            except OSError:
                cookies_raw = ""
            cookies = drm.parse_cookie_text(cookies_raw)
        if not cookies and (cfg.get("cookie") or "").strip():
            cookies = drm.parse_cookie_text(cfg["cookie"])
            cookies_raw = cookies_raw or cfg["cookie"]

        return {
            "license_url": (cfg.get("license_url") or "").strip(),
            "pssh": (cfg.get("pssh") or "").strip(),
            "headers": headers,
            "cookies": cookies,
            "cookies_raw": cookies_raw,
            "service_cert_url": (cfg.get("service_cert_url") or "").strip(),
            "device_id": (cfg.get("device_id") or "").strip(),
            "device_type_id": (cfg.get("device_type_id") or "").strip(),
            "marketplace_id": (cfg.get("marketplace_id") or "").strip(),
        }

    async def _run_drm(self, job: dict, series: dict, episode: dict, platform: dict,
                       mpd_url: str, outdir: Path, base: str) -> None:
        from . import dash, drm

        job_id, ep_id = job["id"], job["episode_id"]
        outdir.mkdir(parents=True, exist_ok=True)
        final = outdir / f"{base}.mp4"

        # Capítulo capturado con navegador (Disney+, Max...): se abre, se da al
        # play y se toman manifiesto y licencia de las peticiones reales.
        cfg = self._drm_config(platform)
        if (mpd_url or "").startswith("capture://"):
            from . import browser_capture

            pagina = mpd_url[len("capture://"):]
            previa = capturas.obtener(pagina)
            if previa and (previa.get("media") or previa.get("manifest")):
                if previa.get("license"):
                    cfg["license_url"] = previa["license"]
                if previa.get("media"):
                    await self._run_drm_tracks(job, series, episode, platform,
                                               previa["media"][:4], outdir, base, cfg=cfg)
                    return
                mpd_url = previa["manifest"]
            self._push(job_id, "Abriendo el reproductor para capturar manifiesto y licencia...")
            try:
                cap = await asyncio.to_thread(
                    browser_capture.capturar, pagina,
                    cfg.get("cookies_raw") or cfg["cookies"])
            except browser_capture.CaptureError as exc:
                self._fail(job_id, ep_id, str(exc))
                return
            if not cap.manifest:
                self._fail(job_id, ep_id, "Se capturó la licencia pero no el manifiesto.")
                return
            mpd_url = cap.manifest
            if cap.license:
                cfg["license_url"] = cap.license
                self._save_platform_cfg(platform, {"license_url": cap.license})
            if cap.license_headers:
                cfg["headers"] = {**cfg.get("headers", {}), **cap.license_headers}
                self._save_platform_cfg(platform, {"headers": cfg["headers"]})
            self._push(job_id, f"Capturado: {mpd_url[:60]}...")

        if not cfg["license_url"] and not mpd_url.startswith(("prime://", "capture://")):
            pass

        # Capítulo del catálogo de Prime: se piden pistas y licencia ahora.
        if (mpd_url or "").startswith("disney://"):
            from . import disney as disney_mod

            playback_id = mpd_url[len("disney://"):]
            self._push(job_id, "Pidiendo la reproducción a Disney+...")
            try:
                pb = await asyncio.to_thread(disney_mod.playback, playback_id)
            except disney_mod.DisneyError as exc:
                self._fail(job_id, ep_id, str(exc))
                return
            mpd_url = pb.manifest
            cfg["license_url"] = pb.license_url or cfg["license_url"]
            cfg["service_cert_url"] = disney_mod.CERT
            if pb.headers:
                cfg["headers"] = {**cfg.get("headers", {}), **pb.headers}
            self._save_platform_cfg(platform, {
                "license_url": cfg["license_url"],
                "service_cert_url": disney_mod.CERT,
                "headers": cfg.get("headers", {}),
            })
            self._push(job_id, f"Disney+: {mpd_url[:60]}...")

        if (mpd_url or "").startswith("prime://"):
            from . import prime as prime_mod

            gti = mpd_url[len("prime://"):]

            # El deviceID se necesita también para la licencia capturada.
            cfg = self._ensure_prime_device(platform, cfg)
            self._push(job_id, f"deviceID de Prime: {cfg['device_id'][:8]}...")

            # 1) ¿Hay captura del agente local?
            capt = capturas.obtener(gti)
            if capt:
                self._push(job_id, "Usando captura del agente local")
                if capt.get("license"):
                    cfg["license_url"] = capt["license"]
                    self._save_platform_cfg(platform, {"license_url": capt["license"]})
                if capt.get("license_headers"):
                    cfg["headers"] = {**cfg.get("headers", {}), **capt["license_headers"]}
                if capt.get("service_cert_b64"):
                    cfg["service_cert_b64"] = capt["service_cert_b64"]
                if capt.get("service_cert"):
                    cfg["service_cert_url"] = capt["service_cert"]
                    self._save_platform_cfg(platform, {"service_cert_url": capt["service_cert"]})
                manifiesto = (capt.get("manifest") or "").strip()
                es_dash = "/dm/" in manifiesto.lower() or manifiesto.lower().split(
                    "?", 1)[0].endswith(".mpd")
                if manifiesto and es_dash:
                    # El MPD trae todas las pistas de audio: permite elegir idioma.
                    await self._run_drm(job, series, episode, platform,
                                        manifiesto, outdir, base)
                    return
                if capt.get("media"):
                    await self._run_drm_tracks(
                        job, series, episode, platform, capt["media"][:4],
                        outdir, base, cfg=cfg)
                    return
                if manifiesto:
                    await self._run_drm(job, series, episode, platform,
                                        manifiesto, outdir, base)
                    return

            cfg = self._ensure_prime_device(platform, cfg)
            self._push(job_id, f"deviceID de Prime: {cfg['device_id'][:8]}...")
            self._push(job_id, "Pidiendo la reproduccion a Prime...")
            try:
                pb = await asyncio.to_thread(prime_mod.playback, gti, cfg, cfg["cookies"])
            except prime_mod.PrimeError as exc_playback:
                # Amazon rechaza la API segun la cuenta: se intenta con navegador.
                from . import browser_capture

                pagina = f"https://www.primevideo.com/detail/{gti}"
                self._push(job_id, "La API de Prime falló; probando captura con navegador...")
                try:
                    capt = await asyncio.to_thread(
                        browser_capture.capturar, pagina,
                        cfg.get("cookies_raw") or cfg["cookies"])
                except browser_capture.CaptureError:
                    # Sin CDM en el contenedor no se puede reproducir: se pide
                    # al agente local que capture con tu Chrome.
                    capturas.pedir(gti, f"https://www.primevideo.com/detail/{gti}", ep_id)
                    self._fail(
                        job_id, ep_id,
                        "Falta la captura de este capítulo (el navegador del servidor "
                        "no tiene Widevine). Arranca el agente local: "
                        "python agente_captura.py --api http://<panel>:8090 "
                        "--cookies prime.json --auto")
                    return
                if not capt.manifest and not capt.media:
                    self._fail(job_id, ep_id, str(exc_playback))
                    return
                if capt.manifest and not capt.media:
                    pass
                elif not capt.manifest and capt.media:
                    # Prime sirve pistas MP4 sueltas: se descargan tal cual.
                    if capt.license:
                        self._save_platform_cfg(platform, {"license_url": capt.license})
                    self._push(job_id, f"Capturadas {len(capt.media)} pista(s) MP4")
                    await self._run_drm_tracks(
                        job, series, episode, platform,
                        capt.media[:4], outdir, base,
                        cfg={**cfg, "license_url": capt.license or cfg["license_url"]})
                    return
                if capt.license:
                    self._save_platform_cfg(platform, {"license_url": capt.license})
                if capt.license_headers:
                    self._save_platform_cfg(platform, {"headers": capt.license_headers})
                await self._run_drm(job, series, episode, platform, capt.manifest,
                                    outdir, base)
                return
            if pb.license_url:
                cfg["license_url"] = pb.license_url
            await self._run_drm_tracks(job, series, episode, platform, pb.tracks,
                                       outdir, base, cfg=cfg)
            return

        if ".m3u8" in (mpd_url or "").lower():
            self._fail(job_id, ep_id,
                       "Ese enlace es HLS (.m3u8). El panel descarga DASH (.mpd); "
                       "el soporte HLS con DRM aun no esta implementado.")
            return

        # Pistas sueltas (MP4/fMP4 cifrados) en vez de un manifiesto .mpd.
        # Formato: "pista1;pista2" y, si hay, una segunda linea con subtitulos.
        partes = (mpd_url or "").split("\n", 1)
        urls = [u for u in partes[0].split(";") if u.strip()]
        sub_urls = [u for u in partes[1].split(";") if u.strip()] if len(partes) > 1 else []
        if urls and all(_is_media_url(u) for u in urls):
            await self._run_drm_tracks(job, series, episode, platform, urls, outdir, base)
            return

        cfg = self._drm_config(platform)

        if not cfg["license_url"]:
            self._fail(job_id, ep_id,
                       f"Falta la URL de licencias en la plataforma "
                       f"'{platform.get('name') or platform['key']}'. "
                       f"Ajustes > esa plataforma > URL del servidor de licencias.")
            return

        # 1) Manifiesto y claves
        self._push(job_id, "Leyendo el manifiesto y pidiendo claves...")
        try:
            mpd_text = await asyncio.to_thread(
                drm.fetch_mpd, mpd_url, cfg["headers"], cfg["cookies"])
            manifest = dash.parse_manifest(mpd_text, mpd_url)
            keys = await asyncio.to_thread(
                drm.get_keys,
                license_url=cfg["license_url"],
                pssh=(drm.pssh_from_string(cfg["pssh"]) if cfg["pssh"]
                      else drm.pssh_from_mpd(mpd_text)),
                headers=cfg["headers"],
                cookies=cfg["cookies"],
                service_certificate=_certificado(cfg),
            )
        except (drm.DrmError, dash.DashError) as exc:
            self._fail(job_id, ep_id, str(exc))
            return

        try:
            (outdir / f"{base}.keys.txt").write_text(keys.as_text(), "utf-8")
        except OSError:
            pass

        quality = int(series.get("quality") or 720)
        lang = (series.get("audio") or "").strip()
        tracks = dash.pick_tracks(manifest, quality=quality, lang=lang, all_audio=True)
        if not tracks:
            self._fail(job_id, ep_id, "El manifiesto no tiene pistas de video o audio.")
            return

        # 2) Descarga conservando el cifrado (ffmpeg lo perderia)
        total_segments = sum(len(t.segments) for t in tracks) or 1
        self._push(job_id, f"Descargando {total_segments} segmentos "
                           f"({', '.join(t.kind for t in tracks)})...")

        def report(done: int, total: int, _kind: str) -> None:
            pct = 5.0 + 70.0 * (done / max(1, total))
            db.x("UPDATE jobs SET progress=? WHERE id=?", (pct, job_id))

        try:
            enc_files = await asyncio.to_thread(
                dash.download,
                manifest,
                base_url=mpd_url,
                out_dir=outdir,
                prefix=base,
                tracks=tracks,
                headers=dict(drm._headers(cfg["headers"], cfg["cookies"])),
                progress=report,
            )
        except dash.DashError as exc:
            self._fail(job_id, ep_id, str(exc))
            return
        if job_id in self.cancelled:
            self._finish_cancel(job_id, ep_id, final, *enc_files)
            return

        # 3) Descifrado
        decrypted: list[Path] = []
        for index, enc in enumerate(enc_files):
            if _is_encrypted(enc):
                self._push(job_id, f"Descifrando pista {index + 1}/{len(enc_files)}...")
                dst = outdir / f"{base}.dec{index}.mp4"
                ok = await self._drm_decrypt(job_id, enc, dst, keys.keys)
                if job_id in self.cancelled:
                    self._finish_cancel(job_id, ep_id, final, dst, *enc_files)
                    return
                if not ok:
                    self._fail(job_id, ep_id,
                               "Ninguna clave descifro el contenido. Revisa la licencia, "
                               "la region de la cuenta o si el manifiesto ha caducado.")
                    _unlink(enc)
                    return
                decrypted.append(dst)
            else:
                self._push(job_id, "La pista no venia cifrada.")
                decrypted.append(enc)

        # 4) Subtítulos del propio manifiesto (TTML/VTT)
        subs_locales: list[str] = []
        pedidos_subs = (series.get("subs") or "").strip()
        if pedidos_subs:
            textos = dash.pick_text(manifest, pedidos_subs)
            if textos:
                self._push(job_id, f"Bajando {len(textos)} subtítulo(s)...")
                try:
                    crudos = await asyncio.to_thread(
                        dash.download, manifest, base_url=mpd_url, out_dir=outdir,
                        prefix=base + ".sub", tracks=textos,
                        headers=dict(drm._headers(cfg["headers"], cfg["cookies"])),
                    )
                    normalizados = self._norm_subs(crudos)
                    for path, track in zip(normalizados, textos):
                        if track.lang:
                            nuevo_nombre = path.with_name(
                                f"{base}.sub.{track.lang}{path.suffix}")
                            try:
                                path.replace(nuevo_nombre)
                                path = nuevo_nombre
                            except OSError:
                                pass
                        subs_locales.append(str(path))
                except dash.DashError as exc:
                    self._push(job_id, f"Aviso: subtítulos no disponibles ({exc})")

        # 5) Unir pistas (varios audios y subtitulos si los hay)
        db.x("UPDATE jobs SET progress=90 WHERE id=?", (job_id,))
        if subs_locales or len(decrypted) > 2:
            await self._mux_multitrack(job_id, ep_id, decrypted, subs_locales,
                                       outdir, base, final, series)
            for resto in list(enc_files) + list(decrypted):
                if resto.exists():
                    _unlink(resto)
            return

        ffmpeg = ffmpeg_bin()
        if len(decrypted) == 1:
            _replace(decrypted[0], final)
        else:
            cmd = [ffmpeg, "-hide_banner", "-y", "-loglevel", "error"]
            for path in decrypted:
                cmd += ["-i", str(path)]
            cmd += ["-c", "copy", "-movflags", "+faststart", str(final)]
            dur = _parse_duration(await self._probe(decrypted[0]))
            code = await self._spawn(job_id, cmd, duration=dur, phase="Mezclando pistas")
            if code != 0 or not final.exists():
                self._fail(job_id, ep_id, "No se pudieron unir las pistas.")
                return

        for path in enc_files + decrypted:
            if path != final:
                _unlink(path)

        if not final.exists() or final.stat().st_size < 1024:
            self._fail(job_id, ep_id, "El archivo final quedo vacio.")
            return
        if not await self._decodes_cleanly(final):
            self._fail(job_id, ep_id,
                       "El archivo final no se decodifica bien (clave incorrecta).")
            return

        await self._mark_done(
            job_id, ep_id, series, episode, final,
            extra=f" ({len(keys.keys)} clave(s) Widevine)",
        )

    async def _run_drm_tracks(self, job: dict, series: dict, episode: dict,
                              platform: dict, urls: list[str], outdir: Path,
                              base: str, cfg: dict | None = None,
                              sub_urls: list[str] | None = None) -> None:
        """Descarga pistas MP4 directas (video y/o audio), las descifra y las une."""
        import httpx

        from . import drm

        job_id, ep_id = job["id"], job["episode_id"]
        cfg = cfg or self._drm_config(platform)
        sub_urls = sub_urls or []
        final = outdir / f"{base}.mp4"

        headers = drm._headers(cfg["headers"], cfg["cookies"])
        descargados: list[Path] = []
        # Se pide una pista por peticion; el progreso se reparte por bytes.
        total_urls = len(urls)
        for index, url in enumerate(urls):
            enc = outdir / f"{base}.enc{index}.mp4"
            self._push(job_id, f"Descargando pista {index + 1}/{total_urls}...")
            try:
                size = await asyncio.to_thread(
                    self._download_track, url, enc, headers, job_id, index, total_urls
                )
            except drm.DrmError as exc:
                self._fail(job_id, ep_id, str(exc))
                return
            self._push(job_id, f"Pista {index + 1}: {size / 1048576:.1f} MB")
            descargados.append(enc)

        if job_id in self.cancelled:
            self._finish_cancel(job_id, ep_id, final, *descargados)
            return

        encrypted = [path for path in descargados if _is_encrypted(path)]
        if encrypted:
            if not cfg["license_url"]:
                limpio = [path for path in descargados if not _is_encrypted(path)]
                self._finish_cancel(job_id, ep_id, *limpio)
                self._set(job_id, "error",
                          f"Falta la URL de licencias en la plataforma "
                          f"'{platform.get('name') or platform['key']}'. "
                          f"Ajustes > esa plataforma > URL del servidor de licencias "
                          f"(o Importar HAR / Importar cURL).")
                db.x("UPDATE episodes SET status='error', updated_at=? WHERE id=?",
                     (db.now(), ep_id))
                return
            cert = b""
            if cfg.get("service_cert_url"):
                try:
                    cert = await asyncio.to_thread(
                        drm.fetch_service_certificate, cfg["service_cert_url"],
                        cfg["headers"], cfg["cookies"])
                except drm.DrmError as exc:
                    self._push(job_id, f"Aviso: {exc}")
            try:
                pssh = drm.pssh_from_mp4(encrypted[0].read_bytes()[:8 * 1024 * 1024])
            except drm.DrmError as exc:
                self._fail(job_id, ep_id, str(exc))
                return
            self._push(job_id, "Pidiendo claves al servidor de licencias...")
            try:
                keys = await asyncio.to_thread(
                    drm.get_keys, license_url=cfg["license_url"], pssh=pssh,
                    headers=cfg["headers"], cookies=cfg["cookies"],
                    service_certificate=cert or _certificado(cfg),
                )
            except drm.DrmError as exc:
                self._fail(job_id, ep_id, str(exc))
                return
            try:
                (outdir / f"{base}.keys.txt").write_text(keys.as_text(), "utf-8")
            except OSError:
                pass

            descifrados: list[Path] = []
            for index, path in enumerate(descargados):
                if not _is_encrypted(path):
                    descifrados.append(path)
                    continue
                dst = outdir / f"{base}.dec{index}.mp4"
                self._push(job_id, f"Descifrando pista {index + 1}...")
                if not await self._drm_decrypt(job_id, path, dst, keys.keys):
                    self._fail(job_id, ep_id,
                               "Ninguna clave descifro las pistas. Revisa licencia o region.")
                    return
                descifrados.append(dst)
            descargados = descifrados

        if job_id in self.cancelled:
            self._finish_cancel(job_id, ep_id, final, *descargados)
            return

        if len(descargados) == 1:
            _replace(descargados[0], final)
        else:
            ffmpeg = ffmpeg_bin()
            cmd = [ffmpeg, "-hide_banner", "-y", "-loglevel", "error"]
            for path in descargados:
                cmd += ["-i", str(path)]
            cmd += ["-c", "copy", "-movflags", "+faststart", str(final)]
            dur = _parse_duration(await self._probe(descargados[0]))
            if (await self._spawn(job_id, cmd, duration=dur, phase="Mezclando pistas") != 0
                    or not final.exists()):
                self._fail(job_id, ep_id, "No se pudieron unir las pistas.")
                return

        for path in descargados:
            if path != final:
                _unlink(path)

        if not final.exists() or final.stat().st_size < 1024:
            self._fail(job_id, ep_id, "El archivo final quedo vacio.")
            return
        if not await self._decodes_cleanly(final):
            self._fail(job_id, ep_id, "El resultado no se decodifica (clave incorrecta).")
            return

        await self._mark_done(job_id, ep_id, series, episode, final)

    def _norm_subs(self, files: list[Path]) -> list[Path]:
        """Renombra los subtítulos descargados según su contenido real."""
        out: list[Path] = []
        for path in files:
            try:
                head = path.read_bytes()[:400]
            except OSError:
                continue
            destino = path
            if b"WEBVTT" in head:
                destino = path.with_suffix(".vtt")
            elif head.lstrip().startswith(b"<") or b"<tt" in head:
                destino = path.with_suffix(".ttml")
            else:
                continue
            if destino != path:
                try:
                    path.replace(destino)
                except OSError:
                    continue
            out.append(destino)
        return out

    async def _mux_multitrack(self, job_id: int, ep_id: int, files: list[Path],
                              sub_urls: list[str], outdir: Path, base: str,
                              final: Path, series: dict) -> None:
        """Une vídeo + varios audios + subtítulos en un solo fichero."""
        import httpx

        from . import mp4probe

        video: Path | None = None
        audios: list[tuple[Path, str]] = []
        for path in files:
            kind = mp4probe.kind_of(path)
            if kind == "video" and video is None:
                video = path
            elif kind == "audio":
                audios.append((path, mp4probe.audio_language(path)))
            elif video is None:
                video = path  # sin datos: se usa como pista principal

        if video is None and audios:
            video = audios.pop(0)[0]

        # Filtrar por los idiomas pedidos en el perfil de la serie.
        pedidos = [x.strip() for x in (series.get("audio") or "").split(",") if x.strip()]
        if pedidos and pedidos != ["any"]:
            filtrados = [(p, l) for p, l in audios if not l or l in pedidos]
            audios = filtrados or audios

        self._push(job_id, f"Pistas: 1 vídeo, {len(audios)} audio(s)")

        # Subtítulos: se descargan aparte y se convierten a SRT al unir.
        subs: list[Path] = []
        headers = {"User-Agent": "Mozilla/5.0", "Accept": "*/*"}
        for index, url in enumerate(sub_urls):
            local = Path(url)
            if local.is_file():
                subs.append(local)
                continue
            suffix = ".vtt" if ".vtt" in url.lower() else ".ttml" if "ttml" in url.lower() else ".srt"
            destino = outdir / f"{base}.sub{index}{suffix}"
            try:
                with httpx.Client(timeout=60, follow_redirects=True, headers=headers) as client:
                    data = client.get(url).content
                destino.write_bytes(data)
                if len(data) >= 10:
                    subs.append(destino)
            except (httpx.HTTPError, OSError):
                continue
        if sub_urls:
            self._push(job_id, f"Subtítulos: {len(subs)}/{len(sub_urls)} descargados")

        if not video:
            self._fail(job_id, ep_id, "No se reconoció ninguna pista de vídeo.")
            return

        contenedor = final.with_suffix(".mkv") if (len(audios) > 1 or subs) else final
        ffmpeg = ffmpeg_bin()
        dur = _parse_duration(await self._probe(video))

        async def mux(salida: Path, con_subs: bool) -> int:
            cmd = [ffmpeg, "-hide_banner", "-y", "-loglevel", "error", "-i", str(video)]
            for path, _lang in audios:
                cmd += ["-i", str(path)]
            if con_subs:
                for path in subs:
                    cmd += ["-i", str(path)]
            cmd += ["-map", "0:v:0"]
            for i in range(len(audios)):
                cmd += ["-map", f"{i + 1}:a:0"]
            if con_subs:
                for j in range(len(subs)):
                    cmd += ["-map", f"{1 + len(audios) + j}:s:0"]
            cmd += ["-c:v", "copy", "-c:a", "copy"]
            if con_subs:
                cmd += ["-c:s", "srt"]
            for i, (_p, lang) in enumerate(audios):
                if lang:
                    cmd += [f"-metadata:s:a:{i}", f"language={_iso3(lang)}"]
            if con_subs:
                for j, path in enumerate(subs):
                    cmd += [f"-metadata:s:s:{j}",
                            f"language={_iso3(_lang_from_name(path.name))}"]
            if salida.suffix.lower() == ".mp4":
                cmd += ["-movflags", "+faststart"]
            cmd += [str(salida)]
            return await self._spawn(job_id, cmd, duration=dur, phase="Mezclando pistas")

        code = await mux(contenedor, bool(subs))
        if code != 0 and subs:
            self._push(job_id, "No se pudieron incrustar los subtítulos; se unen solo audio y vídeo.")
            code = await mux(contenedor, False)

        if code != 0 or not contenedor.exists() or contenedor.stat().st_size < 1024:
            self._fail(job_id, ep_id, "No se pudieron unir las pistas.")
            return
        if not await self._decodes_cleanly(contenedor):
            self._fail(job_id, ep_id, "El fichero final no decodifica bien.")
            return

        for path in files + subs:
            if path != contenedor:
                _unlink(path)

        await self._mark_done(
            job_id, ep_id, series, episode, contenedor,
            extra=f" (vídeo + {len(audios)} audio(s) + {len(subs)} subtítulo(s))",
        )

    def _download_track(self, url: str, dest: Path, headers: dict, job_id: int,
                        index: int, total_urls: int) -> float:
        """Descarga una pista con httpx y actualiza el progreso por bytes."""
        import httpx

        from . import drm

        try:
            with httpx.Client(timeout=60, follow_redirects=True, headers=headers) as client:
                with client.stream("GET", url) as resp:
                    if resp.status_code >= 400:
                        raise drm.DrmError(
                            f"La pista devolvio HTTP {resp.status_code}. "
                            "El token caduca: captura la URL otra vez."
                        )
                    total = int(resp.headers.get("content-length") or 0)
                    done = 0
                    with dest.open("wb") as fh:
                        for chunk in resp.iter_bytes(1024 * 512):
                            fh.write(chunk)
                            done += len(chunk)
                            if total:
                                pct = (index + done / total) / total_urls * 70.0
                                db.x("UPDATE jobs SET progress=? WHERE id=?", (min(70.0, pct), job_id))
        except httpx.HTTPError as exc:
            raise drm.DrmError(f"No se pudo descargar la pista: {exc}") from exc
        return dest.stat().st_size

    def _drm_duration(self, mpd_url: str) -> float | None:
        """Duracion en segundos leyendo mediaPresentationDuration del MPD."""
        import re as _re

        from . import drm

        try:
            text = drm.fetch_mpd(mpd_url)
        except drm.DrmError:
            return None
        m = _re.search(r'mediaPresentationDuration="([^"]+)"', text)
        if not m:
            return None
        parts = _re.match(
            r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+(?:\.\d+)?)S)?", m.group(1)
        )
        if not parts:
            return None
        d, h, mi, se = parts.groups()
        total = (int(d or 0) * 86400 + int(h or 0) * 3600 + int(mi or 0) * 60 + float(se or 0))
        return total or None

    async def _spawn(self, job_id: int, cmd: list[str], duration: float | None = None,
                     phase: str | None = None) -> int:
        """Ejecuta un proceso; si es ffmpeg y hay duración, publica %, velocidad y ETA."""
        if phase:
            self._phase(job_id, phase)
        if (duration and "-progress" not in cmd
                and Path(cmd[0]).name.lower().startswith("ffmpeg")):
            cmd = [cmd[0], "-nostats", "-progress", "pipe:1", *cmd[1:]]
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT
        )
        self.procs[job_id] = proc
        tail: list[str] = []
        out_s = 0.0
        speed_x = 0.0
        last_write = 0.0
        assert proc.stdout is not None
        async for raw in proc.stdout:
            line = raw.decode("utf-8", "replace").strip()
            if not line:
                continue
            if line.startswith("out_time_us="):
                try:
                    out_s = max(out_s, float(line.split("=", 1)[1]) / 1e6)
                except ValueError:
                    pass
            elif line.startswith("speed="):
                try:
                    speed_x = float(line.split("=", 1)[1].strip().rstrip("x"))
                except ValueError:
                    pass
            elif line.startswith("progress=") and duration:
                # Un bloque de -progress termina en progress=continue|end: una escritura
                # por segundo como mucho, igual que el progreso de yt-dlp.
                ahora = time.monotonic()
                if ahora - last_write >= 1.0 or line.endswith("end"):
                    last_write = ahora
                    pct = min(99.0, out_s / duration * 100)
                    eta = fmt_eta((duration - out_s) / speed_x) if speed_x > 0 else None
                    speed = (f"×{speed_x:.0f}" if speed_x >= 10 else f"×{speed_x:.1f}"
                             if speed_x else None)
                    db.x("UPDATE jobs SET progress=?, speed=?, eta=? WHERE id=?",
                         (pct, speed, eta, job_id))
            elif not line.startswith(("frame=", "fps=", "bitrate=", "total_size=",
                                      "out_time=", "out_time_us=", "out_time_ms=",
                                      "speed=", "progress=", "dup_frames=",
                                      "drop_frames=", "stream_")):
                tail = (tail + [line])[-12:]
        code = await proc.wait()
        self.procs.pop(job_id, None)
        if tail:
            self._push(job_id, "\n".join(tail[-3:]))
        return code

    def _phase(self, job_id: int, label: str | None) -> None:
        """Qué está haciendo el trabajo (se ve en la cola); el % vuelve a 0 para esa fase."""
        db.x("UPDATE jobs SET phase=?, progress=0, speed=NULL, eta=NULL WHERE id=?",
             (label, job_id))

    async def _watch_growth(self, job_id: int, target: Path, expected: int) -> None:
        """Progreso de un paso que no lo informa: lo que ocupa `target` frente a `expected`."""
        start = time.monotonic()
        while True:
            await asyncio.sleep(1.0)
            size = _size(target)
            if not size or expected <= 0:
                continue
            rate = size / max(0.001, time.monotonic() - start)
            pct = min(99.0, size * 100.0 / expected)
            eta = fmt_eta((expected - size) / rate) if size < expected else None
            db.x("UPDATE jobs SET progress=?, speed=?, eta=? WHERE id=?",
                 (pct, f"{human_size(rate)}/s", eta, job_id))

    @staticmethod
    def _stop_watch(ctx: dict) -> None:
        watch = ctx.get("watch")
        if watch:
            watch.cancel()
            ctx["watch"] = None

    def _ytdlp_stage(self, job_id: int, line: str, ctx: dict) -> None:
        """Fase de yt-dlp a partir de su salida: qué pista baja, si mezcla, incrusta…

        Mezclar e incrustar los hace ffmpeg dentro de yt-dlp sin dar progreso; se
        estima por lo que va ocupando <fichero>.temp.<ext> frente a las entradas.
        """
        m = _YT_FORMATS_RE.match(line)
        if m:
            ctx["n"] = m.group(1).count("+") + 1
            return
        m = _YT_DONE_RE.match(line)
        if m:
            path = Path(m.group(1).strip())
            if path.suffix.lower() not in _SIDE_EXTS:
                ctx["parts"].append(path)
            return
        m = _YT_DEST_RE.match(line)
        if m:
            self._stop_watch(ctx)
            path = Path(m.group(1).strip())
            if path.suffix.lower() in _SIDE_EXTS:
                self._phase(job_id, "Bajando subtítulos")
                return
            ctx["parts"].append(path)
            i = len(ctx["parts"])
            n = max(ctx["n"], i)
            if n == 1:
                self._phase(job_id, "Descargando")
            else:
                self._phase(job_id, f"Descargando {'vídeo' if i == 1 else 'audio'} ({i}/{n})")
            return
        m = _YT_PP_RE.match(line)
        if m:
            self._stop_watch(ctx)
            name = m.group(1)
            target = Path((m.group(2) or m.group(3) or "").strip())
            if not target.name:
                return
            if name == "Merger":
                expected = sum(_size(p) for p in ctx["parts"])
            else:
                expected = _size(target)
            label = _YT_PP_LABELS.get(name) or (
                "Reparando el contenedor" if name.startswith("Fixup") else "Procesando")
            self._phase(job_id, label)
            temp = target.with_name(f"{target.stem}.temp{target.suffix}")
            ctx["watch"] = asyncio.create_task(self._watch_growth(job_id, temp, expected))

    async def _media_problem(self, path: Path) -> str | None:
        """Por qué `path` no vale como capítulo (None si tiene vídeo y un tamaño normal)."""
        size = _size(path)
        if not size:
            return "El fichero final no existe o está vacío."
        info = await self._probe(path) or await self._probe(path)
        if "Stream #" not in info:
            return f"ffmpeg no puede leer el fichero final ({human_size(size)})."
        streams = [ln for ln in info.splitlines() if "Stream #" in ln]
        video = [ln for ln in streams if ": Video:" in ln and "attached pic" not in ln]
        if not video:
            audios = sum(1 for ln in streams if ": Audio:" in ln)
            solo = f": solo {audios} pista(s) de audio" if audios else ""
            return (f"El fichero final ({human_size(size)}) no tiene vídeo{solo}. "
                    "No se marca como descargado.")
        if size < 1_000_000:
            return f"El fichero final es demasiado pequeño ({human_size(size)})."
        return None

    async def _drm_decrypt(self, job_id: int, src: Path, dst: Path,
                           keys: list[tuple[str, str]]) -> bool:
        """Descifra CENC y valida el resultado decodificando unos fotogramas.

        Una clave incorrecta no da error: produce video corrupto, por eso se
        prueba clave a clave con ffmpeg y se comprueba el resultado.
        """
        ffmpeg = ffmpeg_bin()
        dur = _parse_duration(await self._probe(src))
        for _kid, key in keys:
            if dst.exists():
                dst.unlink()
            cmd = [ffmpeg, "-hide_banner", "-y", "-loglevel", "error",
                   "-decryption_key", key, "-i", str(src), "-c", "copy", str(dst)]
            code = await self._spawn(job_id, cmd, duration=dur, phase="Descifrando")
            if code == 0 and await self._decodes_cleanly(dst):
                return True

        mp4decrypt = mp4decrypt_bin()
        if mp4decrypt:
            if dst.exists():
                dst.unlink()
            cmd = [mp4decrypt]
            for kid, key in keys:
                cmd += ["--key", f"{kid}:{key}" if kid else key]
            cmd += [str(src), str(dst)]
            code = await self._spawn(job_id, cmd, phase="Descifrando (mp4decrypt)")
            if code == 0 and await self._decodes_cleanly(dst):
                return True
        return False

    async def _decodes_cleanly(self, path: Path) -> bool:
        """Decodifica unos fotogramas y comprueba que no haya errores."""
        if not path.exists() or path.stat().st_size < 1024:
            return False
        ffmpeg = ffmpeg_bin()
        proc = await asyncio.create_subprocess_exec(
            ffmpeg, "-hide_banner", "-v", "error", "-i", str(path),
            "-frames:v", "25", "-f", "null", "-",
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
        )
        try:
            _, err = await asyncio.wait_for(proc.communicate(), timeout=180)
        except asyncio.TimeoutError:
            proc.kill()
            return False
        text = (err or b"").decode("utf-8", "replace").lower()
        bad = ("error while decoding", "invalid data", "corrupt",
               "failed to read", "out of range", "no frame!")
        return proc.returncode == 0 and not any(token in text for token in bad)

    def _finish_cancel(self, job_id: int, ep_id: int, *paths: Path) -> None:
        self.cancelled.discard(job_id)
        self._set(job_id, "cancelled", error="Cancelado por el usuario")
        db.x("UPDATE episodes SET status='new', updated_at=? WHERE id=?", (db.now(), ep_id))
        for path in paths:
            _unlink(path)
        freed = remove_partials(_partial_targets([ep_id]))
        if freed:
            db.log(f"Cancelado: borrados {human_size(freed)} de descarga a medias", "info")

    # ------------------------------------------------------------------
    def _parse_progress(self, job_id: int, line: str) -> None:
        if "[download]" not in line or "%" not in line:
            return
        try:
            chunk = line.split("[download]", 1)[1].strip()
            pct = float(chunk.split("%", 1)[0].strip())
        except (ValueError, IndexError):
            return
        speed = eta = None
        if " at " in chunk:
            rest = chunk.split(" at ", 1)[1].strip()
            parts = rest.split()
            if parts:
                speed = parts[0]
            if "ETA" in rest:
                eta = rest.split("ETA", 1)[1].strip()
        # yt-dlp --newline saca varias líneas por segundo; cada escritura en SQLite
        # (con commit) bloquea el bucle de eventos, así que como mucho una por segundo.
        ahora = time.monotonic()
        if pct < 100 and ahora - self._progress_ts.get(job_id, 0.0) < 1.0:
            return
        self._progress_ts[job_id] = ahora
        db.x("UPDATE jobs SET progress=?, speed=?, eta=? WHERE id=?", (pct, speed, eta, job_id))

    def _push(self, job_id: int, line: str) -> None:
        db.x("UPDATE jobs SET log=? WHERE id=?", ("\n".join([line])[:2000], job_id))

    async def _mark_done(self, job_id: int, ep_id: int, series: dict, episode: dict,
                         final: Path, extra: str = "") -> None:
        """Marca descarga OK y, si hay export_dir, mueve a la carpeta compartida.

        Antes comprueba que el fichero tenga vídeo: un MP4 solo de audio es un error.
        """
        self._phase(job_id, "Comprobando el fichero")
        problem = await self._media_problem(final)
        if problem:
            _unlink(final)
            self._fail(job_id, ep_id, problem)
            return
        outdir, base, _ = episode_paths(series, episode)
        remove_partials([(outdir, base)])

        dest = export_dir()
        watch = None
        if dest:
            # Mover a un share SMB/NFS copia el fichero entero: fuera del bucle de eventos
            # o el panel deja de responder mientras dura la copia.
            self._phase(job_id, "Moviendo a la carpeta de destino")
            target = export_season_dir(dest, series, episode) / final.name
            watch = asyncio.create_task(self._watch_growth(job_id, target, _size(final)))
        try:
            final = await asyncio.to_thread(relocate_download, final, series, episode)
        finally:
            if watch:
                watch.cancel()
        ref = store_file_ref(final)
        size = await asyncio.to_thread(lambda: final.stat().st_size)
        db.x(
            "UPDATE episodes SET status='done', got=1, file=?, size=?, updated_at=? WHERE id=?",
            (ref, size, db.now(), ep_id),
        )
        db.x(
            "UPDATE jobs SET status='done', progress=100, finished_at=?,"
            " speed=NULL, eta=NULL, error=NULL, phase=NULL WHERE id=?",
            (db.now(), job_id),
        )
        where = ""
        if dest:
            try:
                if final.resolve().is_relative_to(dest.expanduser().resolve()):
                    where = f" → {dest}"
            except (OSError, ValueError):
                pass
        db.log(
            f"Descargado {series['title']} "
            f"T{int(episode.get('season') or 0):02d}E{int(episode.get('number') or 0):02d}"
            f"{extra}{where}",
            "ok",
            f"/series/{series['id']}",
        )

    def _set(self, job_id: int, status: str, error: str | None = None) -> None:
        db.x("UPDATE jobs SET status=?, error=?, finished_at=?, phase=NULL,"
             " speed=NULL, eta=NULL WHERE id=?",
             (status, error, db.now(), job_id))

    def _fail(self, job_id: int, ep_id: int, message: str) -> None:
        self._set(job_id, "error", message[:1500])
        db.x("UPDATE episodes SET status='error', updated_at=? WHERE id=?", (db.now(), ep_id))
        db.log(f"Fallo al descargar: {message[:300]}", "error")

    def cancel(self, job_id: int) -> bool:
        """Cancela un trabajo en cualquier estado y libera el capítulo."""
        job = db.one("SELECT * FROM jobs WHERE id=?", (job_id,))
        if not job:
            return False
        if job["status"] == "running":
            self.cancelled.add(job_id)
            proc = self.procs.get(job_id)
            if proc:
                proc.terminate()
            return True
        if job["status"] != "pending":
            return False
        self._set(job_id, "cancelled", error="Cancelado por el usuario")
        db.x("UPDATE episodes SET status='new', updated_at=? WHERE id=? AND status!='done'",
             (db.now(), job["episode_id"]))
        remove_partials(_partial_targets([job["episode_id"]]))
        return True

    def retry_job(self, job_id: int) -> bool:
        """Devuelve un trabajo en error/cancelado a la cola (al final)."""
        job = db.one("SELECT * FROM jobs WHERE id=?", (job_id,))
        if not job or job["status"] not in ("error", "cancelled"):
            return False
        db.x("UPDATE jobs SET status='pending', progress=0, error=NULL, log=NULL,"
             " started_at=NULL, finished_at=NULL, speed=NULL, eta=NULL, phase=NULL,"
             f" position=({db.NEXT_POSITION}) WHERE id=?", (job_id,))
        db.x("UPDATE episodes SET status='queued', updated_at=? WHERE id=?",
             (db.now(), job["episode_id"]))
        self.cancelled.discard(job_id)
        return True

    def delete_job(self, job_id: int) -> bool:
        """Borra el trabajo de la cola (el capítulo queda pendiente de nuevo)."""
        job = db.one("SELECT * FROM jobs WHERE id=?", (job_id,))
        if not job:
            return False
        if job["status"] == "running":
            self.cancel(job_id)
        db.x("DELETE FROM jobs WHERE id=?", (job_id,))
        db.x("UPDATE episodes SET status='new', updated_at=? WHERE id=? AND status!='done'",
             (db.now(), job["episode_id"]))
        return True

    def cancel_all(self, running: bool = True,
                   reason: str = "Parado desde Biblioteca") -> tuple[int, int, int]:
        """Cancela los pendientes (y, si se pide, los que están en curso).

        Devuelve (pendientes, en curso, bytes liberados de restos de los pendientes);
        los en curso borran sus restos al cortarse el proceso.
        """
        with db.conn() as c:
            c.execute("BEGIN IMMEDIATE")
            pend = [r["episode_id"] for r in c.execute(
                "SELECT episode_id FROM jobs WHERE status='pending'").fetchall()]
            c.execute("UPDATE jobs SET status='cancelled', error=?,"
                      " finished_at=? WHERE status='pending'", (reason, db.now()))
            for ep_id in pend:
                c.execute("UPDATE episodes SET status='new', updated_at=? WHERE id=?"
                          " AND status!='done'", (db.now(), ep_id))
            c.commit()
        freed = remove_partials(_partial_targets(pend))
        n_running = 0
        if running:
            for row in db.q("SELECT id FROM jobs WHERE status='running'"):
                n_running += 1 if self.cancel(row["id"]) else 0
        return len(pend), n_running, freed

    def move_job(self, job_id: int, where: str) -> bool:
        """Mueve un pendiente: top | up | down | bottom | before:<id> | after:<id>.

        Renumera solo los pendientes. before/after vienen de arrastrar y soltar.
        """
        kind, _, ref = (where or "").partition(":")
        with db.conn() as c:
            c.execute("BEGIN IMMEDIATE")
            rows = c.execute("SELECT id, position FROM jobs WHERE status='pending'"
                             " ORDER BY position, id").fetchall()
            ids = [r["id"] for r in rows]
            valido = kind in ("top", "up", "down", "bottom") or (
                kind in ("before", "after") and ref.isdigit())
            if job_id not in ids or not valido:
                c.commit()
                return False
            i = ids.index(job_id)
            ids.pop(i)
            if kind in ("before", "after"):
                ref_id = int(ref)
                if ref_id not in ids:
                    c.commit()
                    return False
                j = ids.index(ref_id) + (1 if kind == "after" else 0)
            else:
                j = {"top": 0, "up": max(0, i - 1), "down": min(len(ids), i + 1),
                     "bottom": len(ids)}[kind]
            ids.insert(j, job_id)
            start = min((r["position"] for r in rows if r["position"] is not None), default=1)
            c.executemany("UPDATE jobs SET position=? WHERE id=?",
                          [(start + k, jid) for k, jid in enumerate(ids)])
            c.commit()
        return True

    def clear_cancelled(self) -> int:
        rows = db.q("SELECT id FROM jobs WHERE status='cancelled'")
        for row in rows:
            self.delete_job(row["id"])
        return len(rows)

    def requeue_errors(self) -> int:
        rows = db.q("SELECT id, episode_id FROM jobs WHERE status='error'")
        for r in rows:
            db.x("UPDATE jobs SET status='pending', error=NULL, progress=0,"
                 f" position=({db.NEXT_POSITION}) WHERE id=?", (r["id"],))
            db.x("UPDATE episodes SET status='queued' WHERE id=?", (r["episode_id"],))
        return len(rows)


downloader = Downloader()
