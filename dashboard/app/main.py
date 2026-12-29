from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
from datetime import date
from urllib.parse import quote, urlencode
from pathlib import Path
from contextlib import asynccontextmanager

from fastapi import FastAPI, File, Request, UploadFile
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import (FileResponse, HTMLResponse, JSONResponse,
                               RedirectResponse)
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import applog
from . import lab
from . import capturas
from .alt import service as alt_service
from .alt import tags as alt_tags
from . import cookies as cookies_mod
from . import curlparse
from . import harparse
from . import langs
from . import prime
from . import novedades as novedades_mod
from . import programados
from . import ratings
from . import router
from . import db, notify, plugins, scheduler, service
from .downloader import downloader, human_size

APP_VERSION = "2026-12-29.2"

# Sirve para saber exactamente qué código corre en el contenedor, sin depender
# del número de versión (que se olvida de subir).
FEATURES = [
    "captura_mp4",        # pistas MP4 sueltas para Prime
    "cookies_dominios",   # respeta el dominio de cada cookie
    "aviso_login",        # avisa si la pagina pide iniciar sesion
    "debug_cookies",      # nombres de cookies en /debug
    "disney_catalogo",
    "lab",
    "browse_dirs",        # selector de carpeta para export_dir
    "novedades_peliculas",  # películas (CINE U7D, EPG, RTVE) en Novedades
    "h264_aac",           # yt-dlp prioriza H.264+AAC y convierte si hace falta
    "auto_mode",          # play/pausa/parar de escaneo y auto-descarga en Biblioteca
    "novedades_rapidas",  # Novedades en caché caliente + fuentes en paralelo, gzip
    "cola_control",       # pausar/reanudar/cancelar/reordenar la cola en /queue
    "cola_arrastrar",     # reordenar pendientes arrastrando (HTML5 drag and drop)
    "subs_incrustados",   # subtítulos dentro del MP4 (mov_text), no sueltos
    "idiomas_casillas",   # audio/subtítulos por casillas (serie y Ajustes)
    "programados",        # «próximo» → se encola solo al emitirse
    "notas_peliculas",    # año + nota IMDb (TMDB opcional) en Novedades
    "reparar_temporadas",  # botón en la ficha + Comprobar recoloca por external_id
    "exige_video",        # un fichero sin vídeo (solo audio) es error, no «descargado»
    "atres_sin_drm",      # Atresplayer: HLS sin DRM (legacy/HEVC) si el principal es FairPlay
    "cola_fases",         # fase en la cola (mezclando, codificando…) con %, ETA y hora de fin
    "torrents_alt",       # sección Torrents y eD2k (WolfTorrent + HispaShare)
    "alt_seguir",         # seguir títulos/series y avisar de lo nuevo
    "alt_transmission",   # envío a Transmission por RPC + exportación .ed2k
]

BASE = Path(__file__).resolve().parent

# Dominio orientativo de cada plataforma, solo para avisar si el fichero no pega.
COOKIE_DOMAIN = {
    "atresplayer": ["atresplayer.com"],
    "rtve": ["rtve.es"],
    "mitele": ["mitele.es", "mediasetinfinity.es", "mediaset.es"],
    "netflix": ["netflix.com"],
    "prime": ["primevideo.com", "amazon."],
    "disney": ["disneyplus.com", "bamgrid.com"],
    "hbo": ["max.com", "hbomax.com"],
    "appletv": ["apple.com"],
    "filmin": ["filmin.es"],
    "movistar": ["movistar"],
    "skyshowtime": ["skyshowtime.com"],
    "primedrm": ["primevideo.com", "amazon."],
    "disneydrm": ["disneyplus.com", "bamgrid.com"],
    "maxdrm": ["max.com", "hbomax.com", "discomax.com"],
}


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init()
    await downloader.start()
    scheduler.configure()
    novedades_mod.calentar(arranque=True)
    applog.log("info", f"SerieDash {APP_VERSION} arrancado")
    db.log("Dashboard iniciado")
    yield
    await downloader.stop()


class CachedStatic(StaticFiles):
    """Con ?v= (o vendor) el navegador no vuelve a preguntar; el resto revalida por ETag."""

    def file_response(self, full_path, stat_result, scope, status_code=200):
        resp = super().file_response(full_path, stat_result, scope, status_code)
        if b"v=" in (scope.get("query_string") or b"") or "/vendor/" in scope.get("path", ""):
            resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        else:
            resp.headers["Cache-Control"] = "no-cache"
        return resp


app = FastAPI(title="SerieDash", lifespan=lifespan)
app.add_middleware(GZipMiddleware, minimum_size=1024)
app.mount("/static", CachedStatic(directory=BASE / "static"), name="static")
templates = Jinja2Templates(directory=str(BASE / "templates"))
templates.env.globals.update(LANGS=langs.LANGS, lang_codes=langs.parse, lang_label=langs.label)


def render(request: Request, name: str, **ctx) -> HTMLResponse:
    base = {
        "request": request,
        "stats": service.stats(),
        "next_run": scheduler.next_run(),
        "auto": service.auto_status(),
        "msg": request.query_params.get("msg", ""),
        "err": request.query_params.get("err", ""),
        "app_version": APP_VERSION,
        "alt_badge": alt_service.nav_badge(),
        "alt_daily": alt_service.wolf_daily(),
    }
    base.update(ctx)
    return templates.TemplateResponse(request, name, base)


def back(url: str, msg: str = "", err: str = "") -> RedirectResponse:
    sep = "&" if "?" in url else "?"
    q = []
    if msg:
        q.append("msg=" + msg)
    if err:
        q.append("err=" + err)
    return RedirectResponse(url + (sep + "&".join(q) if q else ""), status_code=303)


@app.get("/", response_class=HTMLResponse)
async def dashboard(request: Request):
    return render(
        request,
        "dashboard.html",
        series=service.list_series()[:6],
        queue=service.queue(8)[:8],
        events=service.recent_events(),
    )


@app.get("/library", response_class=HTMLResponse)
async def library(request: Request):
    return render(request, "library.html", series=service.list_series())


@app.get("/series/{sid}", response_class=HTMLResponse)
async def series_detail(request: Request, sid: int):
    s = service.get_series(sid)
    if not s:
        return back("/library", err="Serie no encontrada")
    eps = service.episodes_of(sid)
    return render(
        request, "series.html", s=s, episodes=eps,
        seasons=service.season_groups(eps),
        today=date.today().isoformat(),
    )


@app.get("/add", response_class=HTMLResponse)
async def add_page(request: Request, prefill: str = "", platform: str = ""):
    return render(
        request,
        "add.html",
        platforms=db.q("SELECT * FROM platforms WHERE enabled=1 ORDER BY kind DESC, name"),
        results=[],
        q="",
        prefill=prefill,
        prefill_platform=platform,
    )


@app.post("/add/auto")
async def add_auto(request: Request):
    form = await request.form()
    url = (form.get("url") or "").strip()
    if not url:
        return back("/add", err="Pega un enlace.")

    destino = router.detect(url)
    if destino.aviso:
        return back("/add", err=destino.aviso)
    if not destino.platform:
        return back("/add", err=f"No reconozco ese enlace ({destino.motivo}). "
                                f"Pega una ficha de Atresplayer, RTVE Play o Mitele.")
    try:
        res = await service.add_series(destino.platform, url)
    except plugins.PluginError as exc:
        return back("/add", err=str(exc)[:300])
    except Exception as exc:  # noqa: BLE001
        return back("/add", err=f"Error inesperado: {exc}"[:300])
    return back(f"/series/{res['series_id']}",
                msg=f"Detectado {destino.platform} ({destino.motivo}): "
                    f"{res['new']} capitulos nuevos.")


@app.post("/add")
async def add_submit(request: Request):
    form = await request.form()
    platform = (form.get("platform") or "").strip()
    url = (form.get("url") or "").strip()
    if not url:
        return back("/add", err="Pega una URL")
    try:
        res = await service.add_series(platform, url)
    except plugins.PluginError as exc:
        return back("/add", err=str(exc)[:300])
    except Exception as exc:  # noqa: BLE001
        return back("/add", err=f"Error inesperado: {exc}"[:300])
    return back(f"/series/{res['series_id']}", msg=f"Añadida: {res['new']} capitulos. Pulsa Descargar pendientes")


@app.get("/search", response_class=HTMLResponse)
async def search(request: Request, q: str = ""):
    results = []
    if q.strip():
        tv = plugins.TvmazePlugin({"config": "{}"})
        results = await tv.search(q.strip())
    return render(
        request,
        "add.html",
        platforms=db.q("SELECT * FROM platforms WHERE enabled=1 ORDER BY kind DESC, name"),
        results=results,
        q=q,
    )


@app.post("/search/add")
async def search_add(request: Request):
    form = await request.form()
    platform = (form.get("platform") or "").strip()
    tvmaze_url = (form.get("url") or "").strip()
    try:
        res = await service.add_series(platform, tvmaze_url)
    except plugins.PluginError as exc:
        return back("/add", err=str(exc)[:300])
    return back(f"/series/{res['series_id']}", msg="Serie en seguimiento")


@app.post("/series/{sid}/check")
async def series_check(sid: int):
    try:
        res = await service.refresh_series(sid)
    except plugins.PluginError as exc:
        return back(f"/series/{sid}", err=str(exc)[:300])
    pausa = "" if res.get("auto_on", True) else " (Auto pausada en esta serie)"
    return back(f"/series/{sid}", msg=f"{res['new']} nuevos, {res['queued']} en cola{pausa}")


@app.post("/series/{sid}/repair")
async def series_repair(sid: int):
    try:
        resumen = await service.repair_series(sid)
    except plugins.PluginError as exc:
        return back(f"/series/{sid}", err=str(exc)[:300])
    return back(f"/series/{sid}", msg=resumen[:600])


def _aviso_parado() -> str:
    if db.auto_mode() == "stop":
        return " (Auto parado: no se descarga hasta pulsar Activo o Pausa)"
    if db.queue_paused():
        return " (Cola pausada: no empieza hasta pulsar Reanudar en Cola)"
    return ""


@app.post("/series/{sid}/download")
async def series_download(sid: int):
    n = service.enqueue_series(sid)
    return back(f"/series/{sid}", msg=f"{n} capitulos a la cola{_aviso_parado()}")


def _es_fetch(request: Request) -> bool:
    return request.headers.get("x-requested-with", "").lower() == "fetch"


def _encolar_varios(sid: int, ids: list[int]) -> dict:
    """Encola capítulos; los aún no emitidos se programan para su fecha."""
    hoy = date.today().isoformat()
    encolados, programados_ids, omitidos = [], [], 0
    for eid in ids:
        ep = db.one("SELECT id, series_id, air_date, status FROM episodes WHERE id=?", (eid,))
        if not ep or ep["series_id"] != sid:
            continue
        if ep["air_date"] and ep["air_date"] > hoy:
            programados.programar_episodio(eid, True)
            programados_ids.append(eid)
        elif ep["status"] in ("queued", "downloading") or service.enqueue_episode(eid):
            encolados.append(eid)
        else:
            omitidos += 1
    partes = [f"{len(encolados)} capítulo(s) a la cola"]
    if programados_ids:
        partes.append(f"{len(programados_ids)} programado(s) para cuando se emitan")
    if omitidos:
        partes.append(f"{omitidos} omitido(s) (ya descargados o antes de «Desde temp.»)")
    return {"ok": True, "ids": encolados, "scheduled": programados_ids, "skipped": omitidos,
            "msg": ", ".join(partes) + _aviso_parado()}


@app.post("/series/{sid}/download-selected")
async def series_download_selected(sid: int, request: Request):
    form = await request.form()
    res = _encolar_varios(sid, _parse_ids(form.getlist("ep")))
    if _es_fetch(request):
        return JSONResponse(res)
    return back(f"/series/{sid}", msg=res["msg"])


@app.post("/series/{sid}/seasons/{season}/download")
async def season_download(sid: int, season: int, request: Request):
    """Toda la temporada: lo emitido a la cola y lo próximo, programado."""
    ids = [r["id"] for r in db.q(
        "SELECT id FROM episodes WHERE series_id=? AND season=? AND IFNULL(got,0)=0"
        " AND status NOT IN ('done','skipped') ORDER BY number", (sid, season))]
    res = _encolar_varios(sid, ids)
    res["season"] = season
    if _es_fetch(request):
        return JSONResponse(res)
    return back(f"/series/{sid}", msg=f"Temporada {season}: {res['msg']}")


@app.post("/episodes/{eid}/want")
async def episode_want(eid: int, request: Request):
    form = await request.form()
    want = str(form.get("want") or "1") not in ("0", "", "false")
    ep = programados.programar_episodio(eid, want)
    if not ep:
        if _es_fetch(request):
            return JSONResponse({"ok": False, "error": "Capítulo no encontrado"}, status_code=404)
        return back("/library", err="Capítulo no encontrado")
    msg = ("Programado: se encolará solo cuando se emita" if want else "Programación quitada")
    if want and db.auto_mode() != "play":
        msg += " (Auto no está en ▶ Activo: esperará a que lo actives)"
    if _es_fetch(request):
        return JSONResponse({"ok": True, "id": eid, "want": int(want), "msg": msg})
    nxt = (form.get("next") or "").strip()
    return back(nxt if nxt.startswith("/") else f"/series/{ep['series_id']}", msg=msg)


def _series_auto_msg(s: dict) -> str:
    if s["platform_kind"] != "download":
        return f"{s['title']}: avisos {'activos' if s['monitored'] else 'pausados'}"
    if not s["monitored"]:
        return (f"{s['title']}: Auto pausada. Se siguen buscando capítulos nuevos "
                f"pero no se encolan solos; Bajar a mano sigue funcionando.")
    extra = ""
    if db.auto_mode() != "play":
        extra = f" (Auto global {service.AUTO_LABELS[db.auto_mode()]}: no encolará hasta ▶ Activo)"
    elif db.settings().get("auto_download", "0") != "1":
        extra = " (descarga automática desactivada en Ajustes)"
    return f"{s['title']}: Auto activo{extra}"


@app.post("/series/{sid}/auto/{state}")
async def series_auto(sid: int, state: str, request: Request):
    form = await request.form()
    nxt = (form.get("next") or f"/series/{sid}").strip()
    if not nxt.startswith("/"):
        nxt = f"/series/{sid}"
    if state not in ("on", "off"):
        return back(nxt, err="Acción desconocida")
    s = service.set_series_auto(sid, state == "on")
    if not s:
        return back("/library", err="Serie no encontrada")
    ruta, _, ancla = nxt.partition("#")
    resp = back(ruta, msg=_series_auto_msg(s))
    if ancla:
        resp.headers["location"] += "#" + ancla
    return resp


@app.post("/series/{sid}/toggle")
async def series_toggle(sid: int):
    s = service.get_series(sid)
    if not s:
        return back("/library", err="Serie no encontrada")
    s = service.set_series_auto(sid, not s["monitored"])
    return back(f"/series/{sid}", msg=_series_auto_msg(s))


@app.post("/series/{sid}/profile")
async def series_profile(sid: int, request: Request):
    form = await request.form()
    audio = langs.from_form(form.getlist("audio"), "any")
    subs = langs.from_form(form.getlist("subs"), "")
    db.x(
        "UPDATE series SET quality=?, audio=?, subs=?, season_from=? WHERE id=?",
        (
            int(form.get("quality") or 720),
            audio,
            subs,
            int(form.get("season_from") or 1),
            sid,
        ),
    )
    return back(f"/series/{sid}",
                msg=f"Perfil guardado · audio: {langs.label(audio, 'el de la fuente')}"
                    f" · subtítulos: {langs.label(subs, 'ninguno')}")


@app.post("/series/{sid}/delete")
async def series_delete(sid: int):
    db.x("DELETE FROM series WHERE id=?", (sid,))
    return back("/library", msg="Serie eliminada")


@app.post("/episodes/{eid}/download")
async def episode_download(eid: int):
    ep = db.one("SELECT * FROM episodes WHERE id=?", (eid,))
    ok = service.enqueue_episode(eid)
    target = f"/series/{ep['series_id']}" if ep else "/library"
    return back(target, msg=f"A la cola{_aviso_parado()}" if ok else "",
                err="" if ok else "No se pudo encolar")


@app.post("/episodes/{eid}/skip")
async def episode_skip(eid: int):
    ep = db.one("SELECT * FROM episodes WHERE id=?", (eid,))
    job = db.one("SELECT * FROM jobs WHERE episode_id=?", (eid,))
    if job and job["status"] in ("pending", "running"):
        downloader.cancel(job["id"])
    db.x("UPDATE episodes SET status='skipped' WHERE id=?", (eid,))
    return back(f"/series/{ep['series_id']}" if ep else "/library", msg="Omitido")


@app.post("/library/auto/{action}")
async def library_auto(action: str, request: Request):
    form = await request.form()
    nxt = (form.get("next") or "/library").strip()
    if not nxt.startswith("/"):
        nxt = "/library"
    if action not in db.AUTO_MODES:
        return back(nxt, err="Acción desconocida")
    resumen = service.set_auto_mode(action)
    try:
        scheduler.configure()
    except Exception:  # noqa: BLE001
        pass
    return back(nxt, msg=resumen)


@app.get("/api/auto")
async def api_auto():
    return JSONResponse({**service.auto_status(), "next_run": scheduler.next_run()})


@app.post("/check-all")
async def check_all_now():
    asyncio.create_task(scheduler.check_all(manual=True))
    if db.auto_mode() != "play":
        return back("/", msg="Comprobando todas las series (auto no activo: no se encola nada)")
    return back("/", msg="Comprobando todas las series en segundo plano")


QUEUE_MAX = 200  # filas por estado en /queue y /api/queue


@app.get("/queue", response_class=HTMLResponse)
async def queue_page(request: Request):
    from .downloader import export_dir

    exp = export_dir()
    discos = []
    for etiqueta, ruta in (("Descargas", db.SERIES_DIR), ("Destino final", exp)):
        if not ruta:
            continue
        try:
            # Un share SMB/NFS colgado no debe bloquear la página.
            libre = (await asyncio.wait_for(
                asyncio.to_thread(shutil.disk_usage, str(ruta)), timeout=2)).free
        except (OSError, asyncio.TimeoutError):
            libre = None
        discos.append({"label": etiqueta, "path": str(ruta),
                       "free": human_size(libre) if libre is not None else "?"})
    return render(request, "queue.html", queue=service.queue(QUEUE_MAX), discos=discos,
                  programados=programados.listado())


@app.post("/scheduled/{sched_id}/cancel")
async def scheduled_cancel(sched_id: int):
    ok = programados.cancelar(sched_id)
    return back("/queue", msg="Programación cancelada" if ok else "",
                err="" if ok else "Ya no estaba pendiente")


@app.post("/scheduled/run")
async def scheduled_run():
    if db.auto_mode() != "play":
        return back("/queue", err="Auto no está en ▶ Activo: lo programado espera (actívalo en Biblioteca).")
    n = await programados.procesar()
    return back("/queue", msg=f"Programados revisados: {n} capítulo(s) a la cola")


@app.get("/api/queue")
async def api_queue(limit: int = QUEUE_MAX):
    """`limit` < QUEUE_MAX: solo las primeras filas (el panel pide 8)."""
    limit = max(1, min(QUEUE_MAX, limit))
    jobs = service.queue(limit)
    if limit < QUEUE_MAX:
        jobs = jobs[:limit]
    return JSONResponse({"jobs": jobs, "stats": service.stats(),
                         "paused": db.queue_paused() or db.auto_mode() == "stop"})


# Raíces típicas donde se montan shares (Docker, Synology, QNAP, Unraid, macOS).
BROWSE_ROOTS = ["/mnt", "/media", "/volume1", "/share", "/srv", "/Volumes"]
BROWSE_HIDDEN = {"/proc", "/sys", "/dev", "/run", "/boot", "/etc", "/bin", "/sbin",
                 "/lib", "/lib64", "/usr", "/var", "/tmp", "/private", "/System"}
BROWSE_MAX = 500


def _browse_shortcuts() -> list[dict]:
    seen, out = set(), []
    for raw in BROWSE_ROOTS + [str(db.DATA), str(Path.home()), "/"]:
        p = os.path.realpath(raw)
        if p not in seen and os.path.isdir(p):
            seen.add(p)
            out.append({"name": raw, "path": p})
    return out


@app.get("/api/browse-dirs")
def api_browse_dirs(path: str = ""):
    """Lista subcarpetas (solo nombres) del sistema de ficheros donde corre SerieDash."""
    raw = (path or "").strip()
    if not raw:
        cur = (db.settings().get("export_dir") or "").strip()
        cands = [cur] + BROWSE_ROOTS + [str(db.DATA)]
        raw = next((c for c in cands if c and os.path.isdir(os.path.expanduser(c))), "/")
    if "\x00" in raw:
        return JSONResponse({"ok": False, "error": "Ruta no válida"}, status_code=400)
    raw = os.path.expanduser(raw)
    if not os.path.isabs(raw):
        return JSONResponse({"ok": False, "error": "La ruta debe ser absoluta"}, status_code=400)
    cwd = os.path.realpath(raw)
    if not os.path.isdir(cwd):
        return JSONResponse({"ok": False, "error": f"No existe o no es una carpeta: {cwd}"}, status_code=404)
    entries = []
    try:
        with os.scandir(cwd) as it:
            for e in it:
                if e.name.startswith("."):
                    continue
                full = os.path.join(cwd, e.name)
                if full in BROWSE_HIDDEN:
                    continue
                try:
                    if not e.is_dir():
                        continue
                except OSError:
                    continue
                entries.append({"name": e.name, "path": full})
    except OSError as exc:
        return JSONResponse({"ok": False, "error": f"No se puede leer {cwd}: {exc.strerror}"},
                            status_code=403)
    entries.sort(key=lambda x: x["name"].lower())
    parent = os.path.dirname(cwd)
    return {
        "ok": True,
        "cwd": cwd,
        "parent": parent if parent != cwd else None,
        "writable": os.access(cwd, os.W_OK),
        "truncated": len(entries) > BROWSE_MAX,
        "entries": entries[:BROWSE_MAX],
        "shortcuts": _browse_shortcuts(),
    }


@app.post("/jobs/{jid}/cancel")
async def job_cancel(jid: int):
    ok = downloader.cancel(jid)
    return back("/queue", msg="Cancelado (se borran los restos a medias)" if ok else "",
                err="" if ok else "Ese trabajo ya no está pendiente ni en curso")


@app.post("/api/licencia/probar")
async def api_licencia_probar(request: Request):
    """Prueba variantes del intercambio de licencia con una captura guardada.

    Sirve para depurar respuestas 400/403 sin tocar el flujo normal.
    Cuerpo: {"target": "amzn1.dv.gti...", "platform": "primedrm"}
    """
    if not _debug_token_ok(request):
        return JSONResponse({"ok": False, "error": "token requerido"}, status_code=401)
    try:
        datos = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": "JSON invalido"}, status_code=400)

    target = str(datos.get("target") or "").strip()
    clave = str(datos.get("platform") or "primedrm")
    capt = capturas.obtener(target)
    if not capt:
        return JSONResponse({"ok": False, "error": "sin captura vigente"})
    fila = db.one("SELECT * FROM platforms WHERE key=?", (clave,))
    cfg = db.platform_config(fila) if fila else {}
    from .downloader import downloader as dl

    cfg = dl._ensure_prime_device(fila, cfg)
    licencia = capt.get("license") or ""
    medios = capt.get("media") or []
    if not licencia or not medios:
        return JSONResponse({"ok": False, "error": "captura sin licencia o pistas"})

    import httpx

    from . import drm

    # PSSH: se baja el principio del primer vídeo y se extrae
    pssh = None
    try:
        with httpx.Client(timeout=60, follow_redirects=True) as cliente:
            r = cliente.get(medios[0], headers={"Range": "bytes=0-262143"})
            pssh = drm.pssh_from_mp4(r.content)
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": f"sin pssh: {exc}"})
    if not pssh:
        return JSONResponse({"ok": False, "error": "el video no trae pssh Widevine"})

    cookies = cfg.get("cookies") or ""
    cab_lic = capt.get("license_headers") or {}
    base_cab = {"Content-Type": "application/octet-stream"}
    if cab_lic.get("user-agent"):
        base_cab["User-Agent"] = cab_lic["user-agent"]
    if cab_lic.get("referer"):
        base_cab["Referer"] = cab_lic["referer"]

    variantes = []
    for nombre, url in (("deviceID capturado", licencia),
                        ("deviceID propio", drm.url_licencia(licencia, cfg.get("device_id", "")))):
        for con_cookies in (True, False):
            variantes.append((f"{nombre} / cookies={'si' if con_cookies else 'no'}",
                              url, base_cab, cookies if con_cookies else ""))

    resultados = []
    for nombre, url, cab, ck in variantes:
        try:
            claves = await asyncio.to_thread(
                drm.get_keys, license_url=url, pssh=pssh, headers=dict(cab),
                cookies=ck)
            resultados.append({"variante": nombre, "ok": True, "claves": len(claves.keys)})
            break
        except Exception as exc:  # noqa: BLE001
            resultados.append({"variante": nombre, "ok": False,
                               "detalle": str(exc)[:220]})
    return JSONResponse({"ok": True, "pssh": str(pssh)[:40], "resultados": resultados})


@app.get("/api/captura")
async def api_captura_ver(target: str = "", request: Request = None):
    if request is not None and not _debug_token_ok(request):
        return JSONResponse({"ok": False, "error": "token requerido"}, status_code=401)
    datos = capturas.obtener(target)
    if not datos:
        return JSONResponse({"ok": False, "error": "sin captura vigente"})
    cabeceras = sorted((datos.get("license_headers") or {}).keys())
    return JSONResponse({
        "ok": True,
        "manifest": (datos.get("manifest") or "")[:120],
        "license": (datos.get("license") or "")[:160],
        "media": len(datos.get("media") or []),
        "service_cert": (datos.get("service_cert") or "")[:120],
        "cabeceras_licencia": cabeceras,
    })


@app.get("/api/episode/{eid}/info")
async def episode_info(eid: int):
    """Pistas del archivo descargado (idiomas, resolución) usando ffmpeg."""
    import subprocess

    from .downloader import ffmpeg_bin, media_path

    ep = db.one("SELECT file, title, status FROM episodes WHERE id=?", (eid,))
    if not ep or not ep.get("file"):
        return JSONResponse({"ok": False, "error": "sin archivo"})
    ruta = media_path(ep["file"])
    if not ruta or not ruta.is_file():
        return JSONResponse({"ok": False, "error": "archivo no encontrado"})
    try:
        salida = subprocess.run([ffmpeg_bin(), "-hide_banner", "-i", str(ruta)],
                                capture_output=True, text=True, timeout=60).stderr
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": str(exc)[:200]})
    pistas = [ln.strip() for ln in salida.splitlines() if "Stream #" in ln]
    duracion = next((ln.strip() for ln in salida.splitlines() if "Duration:" in ln), "")
    return JSONResponse({"ok": True, "archivo": ep["file"],
                         "tamano": ruta.stat().st_size,
                         "duracion": duracion, "pistas": pistas})


@app.post("/episodes/{eid}/reset")
async def episode_reset(eid: int):
    """Vuelve a dejar un capítulo como pendiente (borra su trabajo)."""
    ep = db.one("SELECT * FROM episodes WHERE id=?", (eid,))
    if not ep:
        return back("/library", err="Capítulo no encontrado")
    db.x("DELETE FROM jobs WHERE episode_id=?", (eid,))
    db.x("UPDATE episodes SET status='new', got=0, file=NULL, size=NULL, updated_at=?"
         " WHERE id=?", (db.now(), eid))
    return back(f"/series/{ep['series_id']}", msg="Capítulo listo para volver a descargar")


@app.post("/jobs/{jid}/retry")
async def job_retry(jid: int):
    ok = downloader.retry_job(jid)
    return back("/queue", msg="A la cola" if ok else "", err="" if ok else "No se pudo reintentar")


@app.post("/jobs/{jid}/delete")
async def job_delete(jid: int):
    ok = downloader.delete_job(jid)
    return back("/queue", msg="Trabajo eliminado" if ok else "", err="" if ok else "No se pudo eliminar")


@app.post("/jobs/{jid}/move")
async def job_move(jid: int, request: Request):
    form = await request.form()
    ok = downloader.move_job(jid, str(form.get("where") or ""))
    if request.headers.get("X-Requested-With") == "fetch":
        return JSONResponse({"ok": ok})
    return back("/queue", err="" if ok else "Solo se pueden mover trabajos pendientes")


@app.post("/queue/pause")
async def queue_pause():
    return back("/queue", msg=service.pause_queue())


@app.post("/queue/resume")
async def queue_resume():
    return back("/queue", msg=service.resume_queue())


@app.post("/queue/cancel-pending")
async def queue_cancel_pending():
    return back("/queue", msg=service.cancel_queue(running=False))


@app.post("/queue/cancel-all")
async def queue_cancel_all():
    return back("/queue", msg=service.cancel_queue(running=True))


@app.post("/queue/clear-cancelled")
async def queue_clear_cancelled():
    n = downloader.clear_cancelled()
    return back("/queue", msg=f"{n} cancelados eliminados")


@app.post("/queue/retry-errors")
async def queue_retry():
    n = downloader.requeue_errors()
    return back("/queue", msg=f"{n} reintentos")


@app.get("/settings", response_class=HTMLResponse)
async def settings_page(request: Request):
    st = db.settings()
    plats = db.q("SELECT * FROM platforms ORDER BY kind DESC, name")
    for p in plats:
        cfg = db.platform_config(p)
        p["config"] = cfg
        p["cookies_n"] = 0
        fname = (cfg.get("cookies_file") or "").strip()
        if fname:
            path = db.COOKIES_DIR / fname
            if path.is_file():
                try:
                    p["cookies_n"] = cookies_mod.count(path.read_text("utf-8", "ignore"),
                                                       COOKIE_DOMAIN.get(p["key"]) or None)
                except OSError:
                    pass
    return render(
        request, "settings.html", st=st, platforms=plats,
        alt_sources=alt_service.source_info(),
        alt_token_set=bool(alt_service.hispa_token()),
        alt_pass_set=bool((st.get("alt_transmission_pass") or "").strip()),
    )


@app.post("/settings")
async def settings_save(request: Request):
    form = await request.form()
    for key in ("quality", "workers", "cron", "timezone",
                "auto_download", "telegram_token", "telegram_chat", "export_dir",
                "tmdb_api_key"):
        if key in form:
            db.set_setting(key, str(form.get(key) or "").strip())
    # Casillas: sin marcar no llegan, así que el formulario lleva `langs_form`.
    if form.get("langs_form"):
        db.set_setting("audio", langs.from_form(form.getlist("audio"), "any"))
        db.set_setting("subs", langs.from_form(form.getlist("subs"), ""))
    db.set_setting("auto_download", "1" if form.get("auto_download") else "0")
    db.set_setting("auto_download_prev", "")
    try:
        scheduler.configure()
    except Exception:  # noqa: BLE001
        pass
    return back("/settings", msg="Ajustes guardados")


@app.post("/platforms/{key}/cookies")
async def platform_cookies(key: str, file: UploadFile = File(...)):
    platform = db.one("SELECT * FROM platforms WHERE key=?", (key,))
    if not platform:
        return back("/settings", err="Plataforma desconocida")
    data = await file.read()
    if len(data) < 10:
        return back("/settings", err="El archivo esta vacio o no parece cookies.")

    text = data.decode("utf-8", "ignore")
    items = cookies_mod.parse(text)
    if not items:
        return back("/settings", err="No se han encontrado cookies: usa cookies.txt (Netscape) o JSON de Cookie-Editor.")

    suffix = (Path(file.filename or "").suffix or ".txt").lower()
    if suffix not in (".txt", ".json"):
        suffix = ".txt"
    name = f"{key}{suffix}"
    (db.COOKIES_DIR / name).write_bytes(data)

    cfg = db.platform_config(platform)
    cfg["cookies_file"] = name
    db.x("UPDATE platforms SET config=? WHERE key=?", (json.dumps(cfg), key))

    domains = COOKIE_DOMAIN.get(key) or []
    total = len({n for _d, n, _v in items})
    matching = cookies_mod.count(text, domains) if domains else total
    if domains and not matching:
        encontrados = ", ".join(cookies_mod.domains_of(text)[:4]) or "sin dominio"
        # El archivo se ha guardado igualmente: solo avisamos.
        return back("/settings",
                    msg=f"{platform['name']}: guardadas {total} cookies, pero ninguna es de "
                        f"{', '.join(domains)} (dominios del archivo: {encontrados}). "
                        f"Se usaran igualmente si no hay otras.")
    if domains:
        aciertos = [d for d in domains if cookies_mod.count(text, [d])]
        detalle = f"{matching} de {' / '.join(aciertos or domains)}"
    else:
        detalle = f"{matching} cookies"
    return back("/settings", msg=f"Cookies de {platform['name']} guardadas: {detalle}.")


@app.post("/platforms/{key}/prime")
async def prime_catalog(key: str, request: Request):
    platform = db.one("SELECT * FROM platforms WHERE key=?", (key,))
    if not platform:
        return back("/settings", err="Plataforma desconocida")
    form = await request.form()
    blob = (form.get("url") or "").strip()
    if not blob:
        return back("/settings", err="Pega la URL de la ficha de Prime.")

    try:
        cat = await asyncio.to_thread(prime.catalog_from_page, blob)
    except prime.PrimeError as exc:
        return back("/settings", err=str(exc)[:220])

    titulo, caps = cat.title, cat.episodes
    ident = "prime:" + cat.page_id
    existing = db.one("SELECT id FROM series WHERE platform_key=? AND external_id=?", (key, ident))
    if existing:
        sid = existing["id"]
        db.x("UPDATE series SET title=? WHERE id=?", (titulo, sid))
    else:
        st = db.settings()
        sid = db.x(
            "INSERT INTO series(platform_key,external_id,title,url,poster,year,description,"
            "quality,audio,subs,season_from,monitored,added_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,1,?)",
            (key, ident, titulo, blob, "", "", "Catalogo Prime", int(st.get("quality", "720")),
             st.get("audio", "es"), st.get("subs", "es"), 1, db.now()),
        )

    nuevos = 0
    for cap in caps:
        row = db.one("SELECT id FROM episodes WHERE series_id=? AND season=? AND number=?",
                     (sid, cap.season, cap.number))
        if row:
            db.x("UPDATE episodes SET title=?, external_id=?, updated_at=? WHERE id=?",
                 (cap.title, cap.entity_id, db.now(), row["id"]))
        else:
            db.x("INSERT INTO episodes(series_id,season,number,title,external_id,url,status,updated_at)"
                 " VALUES (?,?,?,?,?,?,?,?)",
                 (sid, cap.season, cap.number, cap.title, cap.entity_id, "", "new", db.now()))
            nuevos += 1

    db.log(f"Catalogo Prime: {titulo} ({len(caps)} capitulos)", "ok", f"/series/{sid}")
    return back(f"/series/{sid}",
                msg=f"{titulo}: {len(caps)} capitulos ({nuevos} nuevos). "
                    f"Cada uno necesita su captura de reproduccion para descargar.")


@app.post("/platforms/{key}/har")
async def platform_har(key: str, file: UploadFile = File(...)):
    platform = db.one("SELECT * FROM platforms WHERE key=?", (key,))
    if not platform:
        return back("/settings", err="Plataforma desconocida")
    raw = await file.read()
    if len(raw) < 100:
        return back("/settings", err="El HAR esta vacio.")
    try:
        cap = harparse.parse(raw)
    except harparse.HarError as exc:
        return back("/settings", err=str(exc)[:220])

    if (platform.get("plugin") or "") != "dashdrm":
        destino = db.one("SELECT * FROM platforms WHERE key='drm'")
        if destino:
            platform = destino
            key = "drm"

    cfg = db.platform_config(platform)
    avisos: list[str] = []
    if cap.license_url:
        cfg["license_url"] = cap.license_url
        cfg.update({k: v for k, v in prime.params_from_url(cap.license_url).items()
                    if k != "entity_id"})
        if cap.licence_headers:
            cfg["headers"] = json.dumps(harparse.tidy_headers(cap.licence_headers))
    else:
        avisos.append("sin licencia en el HAR")
    if cap.cookies:
        cfg["cookie"] = cap.cookies
    if cap.service_cert_url:
        cfg["service_cert_url"] = cap.service_cert_url
    if cap.manifest_url:
        cfg["last_manifest"] = cap.manifest_url
    db.x("UPDATE platforms SET config=? WHERE key=?", (json.dumps(cfg), key))

    if not cap.license_url:
        return back("/settings",
                    err="HAR leido, pero no contiene la peticion de licencia. "
                        "Reproduce el capitulo entero y guarda el HAR con contenido.")

    detalle = []
    if cap.license_url:
        detalle.append("licencia")
    if cfg.get("headers"):
        detalle.append("cabeceras")
    if cap.cookies:
        detalle.append("cookies")
    if cap.manifest_url:
        detalle.append("manifiesto")
    elif cap.media_urls:
        detalle.append(f"{len(cap.media_urls)} pista(s)")
    destino = "/add?platform=" + key
    pista = cap.manifest_url or " ".join(cap.media_urls)
    if pista:
        destino += "&prefill=" + quote(pista + "#Capitulo", safe="")
    return back(destino, msg=f"{platform['name']}: importado " + ", ".join(detalle))


@app.post("/platforms/{key}/curl")
async def platform_curl(key: str, request: Request):
    platform = db.one("SELECT * FROM platforms WHERE key=?", (key,))
    if not platform:
        return back("/settings", err="Plataforma desconocida")
    form = await request.form()
    blob = (form.get("curl") or "").strip()
    if not blob:
        return back("/settings", err="Pega antes la linea cURL de la licencia.")
    try:
        data = curlparse.parse(blob)
    except curlparse.CurlError as exc:
        return back("/settings", err=str(exc)[:200])

    cfg = db.platform_config(platform)
    cfg["license_url"] = data["url"]
    cfg.update({k: v for k, v in prime.params_from_url(data["url"]).items()
                if k != "entity_id"})
    if data["headers"]:
        cfg["headers"] = json.dumps(data["headers"])
    if data["cookies"]:
        cfg["cookie"] = data["cookies"]
    db.x("UPDATE platforms SET config=? WHERE key=?", (json.dumps(cfg), key))

    detalle = [f"URL de licencias guardada"]
    if data["headers"]:
        detalle.append(f"{len(data['headers'])} cabecera(s)")
    if data["cookies"]:
        detalle.append(f"{data['cookies'].count(';') + 1} cookies")
    return back("/settings", msg=f"{platform['name']}: " + ", ".join(detalle))


@app.post("/platforms/{key}/config")
async def platform_config(key: str, request: Request):
    form = await request.form()
    platform = db.one("SELECT * FROM platforms WHERE key=?", (key,))
    cfg = db.platform_config(platform) if platform else {}
    cfg["cookies_file"] = (form.get("cookies_file") or "").strip()
    cfg["cookie"] = (form.get("cookie") or "").strip()
    if "license_url" in form:
        cfg["license_url"] = (form.get("license_url") or "").strip()
        cfg.update({k: v for k, v in prime.params_from_url(cfg["license_url"]).items()
                    if k != "entity_id"})
    if "pssh" in form:
        cfg["pssh"] = (form.get("pssh") or "").strip()
    if "headers" in form:
        cfg["headers"] = (form.get("headers") or "").strip()
    if "device_id" in form:
        cfg["device_id"] = (form.get("device_id") or "").strip()
    if "device_type_id" in form:
        cfg["device_type_id"] = (form.get("device_type_id") or "").strip()
    db.x("UPDATE platforms SET config=? WHERE key=?", (json.dumps(cfg), key))
    return back("/settings", msg=f"Configuracion de {key} guardada")


@app.post("/settings/test-telegram")
async def test_telegram():
    ok, detail = await notify.send("SerieDash: prueba de notificaciones correcta.")
    return back("/settings", msg=f"Telegram: {detail}" if ok else "", err="" if ok else f"Telegram: {detail}")


# --------------------------------------------------------------------------
# Depuración
# --------------------------------------------------------------------------
def _debug_token_ok(request: Request) -> bool:
    esperado = (db.settings().get("debug_token") or "").strip()
    if not esperado:
        return True
    enviado = (request.headers.get("x-debug-token")
               or request.query_params.get("token") or "")
    return enviado == esperado


@app.get("/debug", response_class=HTMLResponse)
async def debug_page(request: Request, msg: str = ""):
    plat = []
    for row in db.q("SELECT * FROM platforms WHERE plugin='dashdrm' ORDER BY key"):
        cfg = db.platform_config(row)
        nombres: list[str] = []
        fichero = (cfg.get("cookies_file") or "").strip()
        if fichero:
            ruta = db.COOKIES_DIR / fichero
            if ruta.is_file():
                from . import cookies as cookies_mod

                nombres = sorted({n for _d, n, _v in cookies_mod.parse(
                    ruta.read_text("utf-8", "ignore"))})
        from .downloader import downloader as _dl

        try:
            motor = _dl._drm_config(row)
            raw = motor.get("cookies_raw") or ""
            from . import cookies as _ck

            motor_n = len(_ck.parse(raw)) or len([x for x in raw.split(";") if "=" in x])
            motor_txt = f"crudo {len(raw)} car."
        except Exception:  # noqa: BLE001
            motor_n, motor_txt = 0, "error"
        plat.append({
            "cookies_motor": motor_n,
            "cookies_motor_txt": motor_txt,
            "key": row["key"],
            "name": row["name"],
            "license": bool(cfg.get("license_url")),
            "device": bool(cfg.get("device_id")),
            "cert": bool(cfg.get("service_cert_url")),
            "cookies_file": fichero or "-",
            "cookies_nombres": nombres,
            "config": applog.mask(cfg),
        })
    jobs = db.q(
        "SELECT j.id, j.status, j.progress, j.created_at, j.finished_at,"
        " substr(coalesce(j.error,''),1,400) AS error, substr(coalesce(j.log,''),1,300) AS log,"
        " e.title AS episode, s.title AS serie"
        " FROM jobs j LEFT JOIN episodes e ON e.id=j.episode_id"
        " LEFT JOIN series s ON s.id=e.series_id ORDER BY j.id DESC LIMIT 15")
    return render(request, "debug.html",
                  msg=msg,
                  debug_version=APP_VERSION,
                  uptime=applog.uptime(),
                  plataformas=plat,
                  jobs=jobs,
                  entradas=applog.entries(200),
                  informes=applog.list_reports(),
                  token_activo=bool((db.settings().get("debug_token") or "").strip()))


@app.post("/debug/report")
async def debug_report_form(request: Request):
    form = await request.form()
    texto = (form.get("data") or "").strip()
    if not texto:
        return back("/debug", err="Pega algo antes de enviar.")
    nombre = (form.get("name") or "manual").strip()
    applog.save_report(nombre, texto)
    return back("/debug", msg="Informe guardado.")


@app.get("/debug/report/{name}", response_class=HTMLResponse)
async def debug_report_view(request: Request, name: str):
    try:
        contenido = applog.read_report(name)
    except FileNotFoundError:
        return back("/debug", err="Ese informe no existe.")
    return render(request, "debug_report.html", fichero=name, contenido=contenido)


@app.get("/debug/raw/{name}")
async def debug_raw(name: str):
    """Devuelve el informe tal cual (imágenes incluidas)."""
    from fastapi import HTTPException

    ruta = applog.reports_dir() / name
    if not ruta.is_file() or ruta.parent != applog.reports_dir():
        raise HTTPException(status_code=404, detail="No existe")
    return FileResponse(ruta)


@app.get("/api/capturas/pendientes")
async def api_capturas_pendientes(request: Request):
    if not _debug_token_ok(request):
        return JSONResponse({"ok": False, "error": "token requerido"}, status_code=401)
    return JSONResponse({"ok": True, "tareas": capturas.pendientes()})


@app.post("/api/captura")
async def api_captura(request: Request):
    """Recibe una captura del agente: {target, payload}."""
    if not _debug_token_ok(request):
        return JSONResponse({"ok": False, "error": "token requerido"}, status_code=401)
    try:
        datos = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": "JSON invalido"}, status_code=400)
    target = str(datos.get("target") or "").strip()
    payload = datos.get("payload") or {}
    if not target or not isinstance(payload, dict):
        return JSONResponse({"ok": False, "error": "faltan target o payload"}, status_code=400)

    episodios = capturas.resolver(target, payload)
    applog.log("info", f"Captura del agente: {target[:24]}… ({len(episodios)} episodios)")
    reencolados = 0
    for ep_id in episodios:
        if service.enqueue_episode(ep_id):
            reencolados += 1
    return JSONResponse({"ok": True, "episodios": episodios, "reencolados": reencolados})


@app.post("/api/captura/fallo")
async def api_captura_fallo(request: Request):
    if not _debug_token_ok(request):
        return JSONResponse({"ok": False, "error": "token requerido"}, status_code=401)
    try:
        datos = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False}, status_code=400)
    capturas.marcar(int(datos.get("id") or 0), "failed", str(datos.get("error") or ""))
    return JSONResponse({"ok": True})


@app.get("/api/debug")
async def api_debug_list(request: Request):
    if not _debug_token_ok(request):
        return JSONResponse({"ok": False, "error": "token requerido"}, status_code=401)
    return JSONResponse({"ok": True, "version": APP_VERSION,
                         "informes": applog.list_reports(),
                         "log": applog.entries(120)})


@app.post("/api/debug")
async def api_debug_post(request: Request):
    """Recibe un informe desde fuera (JSON o texto) y lo guarda en /data/reports.

    Cuerpo JSON: {"name": "prime_playback", "data": {...}} o cualquier JSON/texto.
    """
    if not _debug_token_ok(request):
        return JSONResponse({"ok": False, "error": "token requerido"}, status_code=401)
    crudo = await request.body()
    if not crudo:
        return JSONResponse({"ok": False, "error": "cuerpo vacio"}, status_code=400)
    texto = crudo.decode("utf-8", "ignore")
    nombre = "api"
    datos = texto
    try:
        parsed = json.loads(texto)
        if isinstance(parsed, dict) and "data" in parsed:
            nombre = str(parsed.get("name") or "api")
            datos = parsed["data"]
        elif isinstance(parsed, dict) and "name" in parsed:
            nombre = str(parsed.get("name"))
    except ValueError:
        pass
    guardado = applog.save_report(nombre, datos)
    return JSONResponse({"ok": True, "name": guardado})


# --------------------------------------------------------------------------
# Laboratorio
# --------------------------------------------------------------------------
@app.get("/lab", response_class=HTMLResponse)
async def lab_page(request: Request):
    jobs = db.q(
        "SELECT j.id, j.status, j.progress, substr(coalesce(j.error,''),1,200) AS error,"
        " e.title AS episodio, e.file, e.size, s.title AS serie"
        " FROM jobs j LEFT JOIN episodes e ON e.id=j.episode_id"
        " LEFT JOIN series s ON s.id=e.series_id ORDER BY j.id DESC LIMIT 10")
    return render(request, "lab.html", resultado=None, jobs=jobs,
                  plataformas=db.q("SELECT * FROM platforms WHERE plugin='dashdrm' ORDER BY name"))


@app.post("/lab/request", response_class=HTMLResponse)
async def lab_request(request: Request):
    form = await request.form()
    try:
        res = await asyncio.to_thread(
            lab.peticion,
            form.get("metodo") or "GET",
            (form.get("url") or "").strip(),
            form.get("cabeceras") or "",
            form.get("cuerpo") or "",
        )
    except lab.LabError as exc:
        res = lab.Resultado(ok=False, titulo="Petición", lineas=[{"k": "Error", "v": str(exc)}])
    return render(request, "lab.html", resultado=res,
                  plataformas=db.q("SELECT * FROM platforms WHERE plugin='dashdrm' ORDER BY name"),
                  jobs=[])


@app.post("/lab/captura", response_class=HTMLResponse)
async def lab_captura(request: Request):
    form = await request.form()
    try:
        res = await asyncio.to_thread(lab.captura, (form.get("url") or "").strip(),
                                      form.get("cookies") or "")
    except lab.LabError as exc:
        res = lab.Resultado(ok=False, titulo="Captura", lineas=[{"k": "Error", "v": str(exc)}])
    return render(request, "lab.html", resultado=res,
                  plataformas=db.q("SELECT * FROM platforms WHERE plugin='dashdrm' ORDER BY name"),
                  jobs=[])


@app.post("/lab/catalogo", response_class=HTMLResponse)
async def lab_catalogo(request: Request):
    form = await request.form()
    try:
        res = await asyncio.to_thread(lab.catalogo, (form.get("url") or "").strip(),
                                      form.get("cookies") or "")
    except lab.LabError as exc:
        res = lab.Resultado(ok=False, titulo="Catálogo", lineas=[{"k": "Error", "v": str(exc)}])
    return render(request, "lab.html", resultado=res,
                  plataformas=db.q("SELECT * FROM platforms WHERE plugin='dashdrm' ORDER BY name"),
                  jobs=[])


@app.post("/lab/selftest", response_class=HTMLResponse)
async def lab_selftest(request: Request):
    try:
        res = await asyncio.to_thread(lab.autotest)
    except Exception as exc:  # noqa: BLE001
        res = lab.Resultado(False, "Autotest", [{"k": "Error", "v": str(exc)[:300]}])
    return render(request, "lab.html", resultado=res,
                  plataformas=db.q("SELECT * FROM platforms WHERE plugin='dashdrm' ORDER BY name"),
                  jobs=[])


@app.post("/lab/descarga")
async def lab_descarga(request: Request):
    form = await request.form()
    url = (form.get("url") or "").strip()
    if not url:
        return back("/lab", err="Pega una URL para probar la descarga.")
    destino = router.detect(url)
    if not destino.platform:
        return back("/lab", err=f"No reconozco el enlace ({destino.motivo}).")
    try:
        res = await service.add_series(destino.platform, url)
    except plugins.PluginError as exc:
        return back("/lab", err=str(exc)[:250])
    salida = service.enqueue_series(res["series_id"])
    return back(f"/series/{res['series_id']}",
                msg=f"Plataforma {destino.platform}: {res['new']} capítulos, "
                    f"{salida} en cola. Mira la cola para el resultado.")


@app.get("/health")
async def health():
    return {"ok": True, "version": APP_VERSION, "features": FEATURES,
            "stats": service.stats()}

# --- Rutas añadidas (marcado manual de capítulos descargados) -------------

def _parse_ids(values) -> list[int]:
    ids: list[int] = []
    for raw in values:
        try:
            ids.append(int(raw))
        except (TypeError, ValueError):
            continue
    return ids


def _mark_got(ids: list[int], got: int) -> None:
    for eid in ids:
        if got:
            db.x("UPDATE episodes SET got=1, status='done', updated_at=? WHERE id=?", (db.now(), eid))
        else:
            db.x("UPDATE episodes SET got=0, updated_at=? WHERE id=?", (db.now(), eid))


NOVEDADES_ESPERA = 2.5  # segundos que /novedades espera en frío antes de salir sin datos


@app.get("/novedades", response_class=HTMLResponse)
async def novedades_page(request: Request, dias: int = 3, plataforma: str = "",
                         canal: str = "", tipo: str = ""):
    dias = max(0, min(7, dias))
    # Con caché (aunque esté caducada) responde al momento; en frío espera poco y,
    # si las fuentes tardan más, la página sale ya y se recarga sola al terminar.
    items = await asyncio.to_thread(novedades_mod.novedades, -dias, dias, NOVEDADES_ESPERA)
    cargando = items is None
    items = [n for n in items or [] if n.plataforma in db.FOCO_KEYS]
    canales = novedades_mod.canales_disponibles(items)
    if canal:
        items = [n for n in items if (n.canal or "").lower() == canal.lower()]
    elif plataforma:
        items = [n for n in items if n.plataforma == plataforma]
    if tipo in ("serie", "pelicula"):
        items = [n for n in items if n.tipo == tipo]

    mis_series = {
        (s["title"] or "").lower(): s
        for s in db.q("SELECT id, title, poster, platform_key FROM series")
    }
    pendientes_prog = programados.claves_pendientes()
    hoy = date.today().isoformat()
    for item in items:
        serie = mis_series.get(item.serie.lower())
        item.en_biblioteca = bool(serie)
        item.serie_id = serie["id"] if serie else 0
        if not item.poster and serie:
            item.poster = serie["poster"]
        # Próxima emisión (la primera futura): es la fecha que se programa.
        futuras = [f for f in (item.fechas or [item.fecha]) if f > hoy]
        item.fecha_prog = futuras[0] if futuras else ""
        item.programado = bool(item.fecha_prog) and (
            item.plataforma, programados.clave(item.serie), item.fecha_prog) in pendientes_prog
    notas = ratings.cached([n.serie for n in items if n.tipo == "pelicula"])

    placeholders = ",".join("?" for _ in db.FOCO_KEYS)
    recientes = db.q(
        "SELECT e.*, s.title AS serie, s.id AS serie_id, s.poster, p.name AS plataforma"
        " FROM episodes e JOIN series s ON s.id=e.series_id"
        " JOIN platforms p ON p.key=s.platform_key"
        f" WHERE s.platform_key IN ({placeholders})"
        " AND e.air_date IS NOT NULL AND e.air_date >= date('now','-30 day')"
        " ORDER BY e.air_date DESC, s.title LIMIT 60",
        db.FOCO_KEYS,
    )
    return render(request, "novedades.html", items=items, dias=dias,
                  plataforma=plataforma, canal=canal, canales=canales, tipo=tipo,
                  recientes=recientes, nombres=dict(novedades_mod.NOMBRES_FOCO),
                  cargando=cargando, notas=notas)


@app.post("/api/ratings")
async def api_ratings(request: Request):
    """Año y nota de películas: {"titles": [...]} → {"ratings": {título: {...}}}."""
    try:
        datos = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": "JSON inválido"}, status_code=400)
    titles = [str(t) for t in (datos.get("titles") or []) if t][:ratings.MAX_TITLES]
    res = await asyncio.to_thread(ratings.lookup, titles)
    return JSONResponse({"ok": True, "ratings": res})


@app.post("/novedades/programar")
async def novedades_programar(request: Request):
    form = await request.form()

    def num(k: str) -> int:
        try:
            return int(form.get(k) or 0)
        except ValueError:
            return 0

    ok, msg = programados.programar_novedad(
        (form.get("platform") or "").strip(), (form.get("title") or "").strip(),
        (form.get("url") or "").strip(), (form.get("tipo") or "serie").strip(),
        (form.get("air_date") or "").strip(), num("season"), num("number"))
    if _es_fetch(request):
        return JSONResponse({"ok": ok, "msg": msg}, status_code=200 if ok else 400)
    nxt = (form.get("next") or "/novedades").strip()
    if not nxt.startswith("/"):
        nxt = "/novedades"
    return back(nxt, msg=msg if ok else "", err="" if ok else msg)


@app.get("/api/novedades/estado")
async def novedades_estado(dias: int = 3):
    dias = max(0, min(7, dias))
    return {"listo": novedades_mod.listo(-dias, dias)}


@app.post("/novedades/descargar")
async def novedades_descargar(request: Request):
    """Película de Novedades: alta como ficha de un solo vídeo y a la cola."""
    form = await request.form()
    platform = (form.get("platform") or "").strip()
    url = (form.get("url") or "").strip()
    if not url or platform not in db.FOCO_KEYS:
        return back("/novedades", err="Falta la URL o la plataforma.")
    try:
        res = await service.add_series(platform, url)
    except plugins.PluginError as exc:
        return back("/novedades", err=str(exc)[:300])
    except Exception as exc:  # noqa: BLE001
        return back("/novedades", err=f"Error inesperado: {exc}"[:300])
    sid = res["series_id"]
    n = service.enqueue_series(sid)
    return back(f"/series/{sid}", msg=f"Añadida {res['series'].title}: {n} a la cola.")


@app.get("/pendientes", response_class=HTMLResponse)
async def pendientes_page(request: Request):
    return render(request, "pendientes.html", eps=service.aired_pending())


@app.post("/pendientes/marcar")
async def pendientes_marcar(request: Request):
    form = await request.form()
    ids = _parse_ids(form.getlist("ep"))
    _mark_got(ids, 1)
    return JSONResponse({"ok": True, "ids": ids})


@app.post("/series/{sid}/mark-got")
async def series_mark_got(sid: int, request: Request):
    form = await request.form()
    ids = _parse_ids(form.getlist("ep"))
    _mark_got(ids, 1)
    return JSONResponse({"ok": True, "ids": ids})


@app.post("/series/{sid}/seasons/{season}/mark-got")
async def season_mark_got(sid: int, season: int):
    """Marca como descargada toda la temporada (salvo lo no emitido o en curso)
    y saca de la cola lo que estuviera pendiente."""
    hoy = date.today().isoformat()
    rows = db.q(
        "SELECT e.id, e.got, e.status, e.air_date, j.id AS job_id, j.status AS job_status"
        " FROM episodes e LEFT JOIN jobs j ON j.episode_id=e.id"
        " WHERE e.series_id=? AND e.season=?",
        (sid, season),
    )
    ids: list[int] = []
    for r in rows:
        if r["got"] and r["status"] == "done":
            continue
        if r["air_date"] and r["air_date"] > hoy:
            continue
        # Uno en curso acabará como descargado; cancelarlo lo devolvería a 'new'.
        if r["job_status"] == "running":
            continue
        if r["job_status"] == "pending":
            db.x("DELETE FROM jobs WHERE id=? AND status='pending'", (r["job_id"],))
        ids.append(r["id"])
    _mark_got(ids, 1)
    return JSONResponse({"ok": True, "ids": ids, "season": season})


@app.post("/episodes/{eid}/got")
async def episode_got(eid: int, request: Request):
    form = await request.form()
    got = 0 if str(form.get("got") or "1") in ("0", "", "false", "False") else 1
    nxt = (form.get("next") or "/library").strip()
    ep = db.one("SELECT * FROM episodes WHERE id=?", (eid,))
    if not ep:
        return JSONResponse({"ok": False, "error": "Capitulo no encontrado"}, status_code=404)
    _mark_got([eid], got)
    if request.headers.get("x-requested-with") == "fetch":
        return JSONResponse({"ok": True, "id": eid, "got": got})
    return RedirectResponse(nxt, status_code=303)


# ===========================================================================
# Torrents y eD2k: WolfTorrent + HispaShare (camino alternativo)
# ===========================================================================

def _alt_next(form, default: str = "/torrents") -> str:
    nxt = (form.get("next") or "").strip()
    return nxt if nxt.startswith("/torrents") else default


def _alt_ids(form, *names: str) -> list[int]:
    out: list[int] = []
    for name in names:
        for raw in form.getlist(name):
            for part in re.split(r"[,\s]+", str(raw)):
                part = part.strip()
                if part.isdigit():
                    out.append(int(part))
    return list(dict.fromkeys(out))


def _alt_queue_msg(res: dict, n: int) -> str:
    client = res.get("client") or ""
    if client == "transmission":
        if res.get("sent"):
            return f"{n} en la cola; {res['sent']} enviados a Transmission."
        if res.get("errors"):
            return f"{n} en la cola; {res['errors']} con error al enviar a Transmission."
        return f"{n} en la cola. Transmission no admite eD2k o falta enlace: mira la Cola."
    if client == "amule":
        if res.get("sent"):
            return f"{n} en la cola; {res['sent']} enviados a eMule/aMule."
        if res.get("errors"):
            return f"{n} en la cola; {res['errors']} con error en amulecmd."
        return f"{n} en la cola. Revisa la Cola."
    return f"{n} en la cola. Sin cliente configurado: copia o exporta el enlace desde Cola."


def quality_view_payload(request: Request) -> dict:
    return _alt_quality_view(request)


def _alt_quality_view(request: Request) -> dict:
    """Estado de los chips de calidad y URLs para activar/desactivar cada uno."""
    selected = alt_tags.filter_tags_from_request(request.query_params)
    groups = []
    for dim, label, options in alt_tags.FILTER_GROUPS:
        chips = []
        for tag in options:
            active = tag in selected.get(dim, set())
            params = [(k, v) for k, v in request.query_params.multi_items() if k != dim]
            if active:
                for t in sorted(selected.get(dim, set())):
                    if t != tag:
                        params.append((dim, t))
            else:
                for t in sorted(selected.get(dim, set())):
                    params.append((dim, t))
                params.append((dim, tag))
            url = request.url.path + ("?" + urlencode(params) if params else "")
            chips.append({"tag": tag, "active": active, "url": url})
        groups.append({"dim": dim, "label": label, "chips": chips})
    clear_params = [
        (k, v) for k, v in request.query_params.multi_items()
        if k not in ("res", "fuente", "codec")
    ]
    clear_url = request.url.path + ("?" + urlencode(clear_params) if clear_params else "")
    return {
        "groups": groups,
        "selected": selected,
        "selected_list": [(dim, sorted(vals)) for dim, vals in selected.items()],
        "active_count": alt_tags.selected_count(selected),
        "clear_url": clear_url,
    }


@app.get("/torrents", response_class=HTMLResponse)
async def torrents_catalog(
    request: Request,
    clase: str = "",
    tipo: str = "",
    source: str = "",
    proto: str = "",
    dias: str = "0",
    q: str = "",
    solo_nuevos: int = 0,
    orden: str = "recientes",
    pagina: int = 1,
    siguiendo: int = 0,
):
    # Compatibilidad con enlaces antiguos de seguimiento: van al listado detallado.
    if siguiendo:
        return RedirectResponse(f"/torrents/novedades?siguiendo={siguiendo}&dias=0", status_code=303)
    raw_cls = (clase or tipo or "").strip().lower()
    active_cls = "movie" if raw_cls in (
        "movie", "movies", "pelicula", "peliculas", "película", "películas", "m",
    ) else "series"
    try:
        days = int(dias) if dias not in ("", "0") else None
    except ValueError:
        days = None
    if orden not in ("recientes", "titulo", "anio"):
        orden = "recientes"
    proto = proto.strip().lower()
    if proto not in ("torrent", "emule"):
        proto = ""
    quality_filters = alt_tags.filter_tags_from_request(request.query_params)
    items = alt_service.list_items(
        source=source, q=q, days=days, only_new=bool(solo_nuevos),
        quality_filters=quality_filters, limit=1000,
    )
    if proto:
        items = [it for it in items if it.get("protocol_key") == proto]
    # Metadatos (año, carátula, sinopsis) de todas las fichas del título, aunque
    # los filtros de calidad/fuente/protocolo dejen solo algunas versiones.
    meta_items = alt_service.list_items(days=None, limit=1000)
    groups = alt_service.catalog_groups(items, meta_items)
    series_groups = [g for g in groups if g["clase"] == "series"]
    movie_groups = [g for g in groups if g["clase"] == "movie"]
    active = series_groups if active_cls == "series" else movie_groups
    active = alt_service.sort_catalog_groups(active, orden)
    page_size = 48
    total = len(active)
    max_page = max(1, (total + page_size - 1) // page_size)
    pagina = min(max(1, pagina), max_page)
    shown = active[(pagina - 1) * page_size: pagina * page_size]
    return render(
        request, "alt/catalogo.html",
        groups=shown, counts={"series": len(series_groups), "movie": len(movie_groups)},
        total=total, clase=active_cls, source=source, proto=proto,
        dias=dias if days is not None else "0", q=q, solo_nuevos=solo_nuevos,
        orden=orden, pagina=pagina, page_size=page_size,
        quality=quality_view_payload(request),
        sources=alt_service.source_info(), alt_stats=alt_service.stats(),
        alt_next=scheduler.alt_next_run(), client_name=alt_service.client_name(),
        token_set=bool(alt_service.hispa_token()),
    )


@app.get("/Torrents")
async def torrents_capital_redirect(request: Request):
    """La barra se llama «Torrents»; si alguien escribe /Torrents, redirigir."""
    qs = request.url.query
    return RedirectResponse("/torrents" + ("?" + qs if qs else ""), status_code=307)


@app.get("/torrents/catalogo")
async def torrents_catalog_alias(request: Request):
    qs = request.url.query
    return RedirectResponse("/torrents" + ("?" + qs if qs else ""), status_code=303)


@app.get("/torrents/novedades", response_class=HTMLResponse)
async def torrents_page(
    request: Request,
    source: str = "",
    tipo: str = "",
    dias: str = "7",
    q: str = "",
    siguiendo: int = 0,
    solo_nuevos: int = 0,
    pagina: int = 1,
):
    follow = None
    if siguiendo:
        follow = db.one("SELECT * FROM alt_follows WHERE id=?", (siguiendo,))
        if not follow:
            return back("/torrents", err="Seguimiento no encontrado")
    try:
        days = int(dias) if dias not in ("", "0") else None
    except ValueError:
        days = 7
    page_size = 24
    pagina = max(1, pagina)
    quality_filters = alt_tags.filter_tags_from_request(request.query_params)
    items = alt_service.list_items(
        source=source, kind=tipo, q=q, days=days,
        only_new=bool(solo_nuevos), follow_id=siguiendo or None,
        quality_filters=quality_filters,
        limit=page_size, offset=(pagina - 1) * page_size,
    )
    return render(
        request, "alt/novedades.html",
        items=items, source=source, tipo=tipo, dias=dias if days is not None else "0",
        q=q, siguiendo=siguiendo, follow=follow, solo_nuevos=solo_nuevos,
        pagina=pagina, page_size=page_size, quality=quality_view_payload(request),
        sources=alt_service.source_info(), alt_stats=alt_service.stats(),
        alt_next=scheduler.alt_next_run(), client_name=alt_service.client_name(),
        token_set=bool(alt_service.hispa_token()),
    )


@app.get("/torrents/item/{item_id}", response_class=HTMLResponse)
async def torrents_item(request: Request, item_id: int):
    it = alt_service.get_item(item_id)
    if not it:
        return back("/torrents", err="Ítem no encontrado")
    return render(
        request, "alt/item.html", it=it,
        sources=alt_service.source_info(), alt_stats=alt_service.stats(),
        alt_next=scheduler.alt_next_run(), client_name=alt_service.client_name(),
        token_set=bool(alt_service.hispa_token()),
    )


@app.post("/torrents/item/{item_id}/actualizar")
async def torrents_item_refresh(item_id: int, request: Request):
    form = await request.form()
    nxt = _alt_next(form, f"/torrents/item/{item_id}")
    res = await alt_service.refresh_item(item_id)
    if not res.get("ok"):
        return back(nxt, err=str(res.get("error") or "No se pudo actualizar la ficha.")[:300])
    return back(nxt, msg=f"Ficha actualizada: {res.get('new_releases', 0)} releases nuevos ({res.get('releases', 0)} en total).")


@app.get("/torrents/titulo", response_class=HTMLResponse)
async def torrents_title(request: Request, clave: str = ""):
    t = alt_service.title_detail(clave)
    if not t:
        return back("/torrents", err="Título no encontrado")
    return render(
        request, "alt/titulo.html", t=t,
        sources=alt_service.source_info(), alt_stats=alt_service.stats(),
        alt_next=scheduler.alt_next_run(), client_name=alt_service.client_name(),
        token_set=bool(alt_service.hispa_token()),
    )


@app.get("/torrents/buscar", response_class=HTMLResponse)
async def torrents_search(request: Request, q: str = "", pages: int = 1):
    quality_filters = alt_tags.filter_tags_from_request(request.query_params)
    data = await alt_service.search_all(q, pages=max(1, min(pages, 3)), filters=quality_filters)
    return render(
        request, "alt/buscar.html",
        q=q, items=data["items"], counts=data["counts"], errors=data["errors"],
        recientes=alt_service.recent_searches(), sources=alt_service.source_info(),
        alt_stats=alt_service.stats(), pages=pages, alt_next=scheduler.alt_next_run(),
        client_name=alt_service.client_name(), token_set=bool(alt_service.hispa_token()),
        quality=quality_view_payload(request),
    )


@app.get("/torrents/siguiendo", response_class=HTMLResponse)
async def torrents_follows(request: Request):
    return render(
        request, "alt/siguiendo.html",
        follows=alt_service.list_follows(), sources=alt_service.source_info(),
        alt_stats=alt_service.stats(), alt_next=scheduler.alt_next_run(),
        client_name=alt_service.client_name(), token_set=bool(alt_service.hispa_token()),
        quality_groups=alt_tags.FILTER_GROUPS, all_tags=alt_tags.ALL_TAGS,
    )


@app.get("/torrents/cola", response_class=HTMLResponse)
async def torrents_queue(request: Request):
    return render(
        request, "alt/cola.html",
        downloads=alt_service.list_downloads(),
        alt_stats=alt_service.stats(), alt_next=scheduler.alt_next_run(),
        client_name=alt_service.client_name(), client_label=alt_service.client_label(),
        outbox=str(alt_service.outbox_dir()), token_set=bool(alt_service.hispa_token()),
    )


@app.post("/torrents/escanear")
async def torrents_scan(request: Request):
    form = await request.form()
    nxt = _alt_next(form)
    res = await alt_service.scan_all(force=True)
    if res.get("busy"):
        return back(nxt, err="Ya hay un escaneo en curso.")
    total = sum(s.get("new_releases", 0) for s in res.get("sources", {}).values())
    total += int((res.get("follows") or {}).get("hits", 0))
    errs = [s.get("error", "") for s in res.get("sources", {}).values() if not s.get("ok")]
    errs += [str(e) for e in (res.get("follows") or {}).get("errors", [])]
    msg = f"Escaneo hecho: {total} novedades."
    if res.get("notified"):
        msg += f" {res['notified']} avisos de seguimiento."
    if errs:
        msg += " Avisos: " + " | ".join(errs)[:220]
    return back(nxt, msg=msg[:450])


@app.post("/torrents/seguir")
async def torrents_follow(request: Request):
    form = await request.form()
    nxt = _alt_next(form)
    raw_item = (form.get("item_id") or "").strip()
    title = (form.get("title") or "").strip()
    quality = (form.get("quality") or "").strip()
    auto = str(form.get("auto") or "") in ("1", "on", "true")
    fid = None
    if raw_item.isdigit():
        fid = alt_service.follow_from_item(int(raw_item), auto=auto, quality=quality)
    elif title:
        fid = alt_service.follow_manual(title, auto=auto, quality=quality)
    if not fid:
        return back(nxt, err="No se pudo seguir: falta el título o el ítem.")
    if auto:
        alt_service.follow_set_auto(fid, True)
    if quality:
        alt_service.follow_set_quality(fid, quality)
    return back(nxt, msg="Siguiendo. En Siguiendo puedes activar Auto y filtrar por calidad.")


@app.post("/torrents/seguir-grupo")
async def torrents_follow_group(request: Request):
    form = await request.form()
    nxt = _alt_next(form)
    raw_item = (form.get("item_id") or "").strip()
    group_key = (form.get("group_key") or "").strip()
    group_label = (form.get("group_label") or "").strip()
    auto = str(form.get("auto") or "") in ("1", "on", "true")
    if not raw_item.isdigit() or not group_key:
        return back(nxt, err="No se indicó el grupo a seguir.")
    fid = alt_service.follow_group_from_item(
        int(raw_item), group_key, group_label, auto=auto,
    )
    if not fid:
        return back(nxt, err="No se pudo seguir ese grupo.")
    return back(
        nxt,
        msg=("Siguiendo ese grupo con Auto activo: sus capítulos nuevos se encolarán solos."
             if auto else
             "Siguiendo ese grupo. Te avisaré de sus capítulos nuevos; activa Auto en Siguiendo para encolarlos solos."),
    )


@app.post("/torrents/seguir/{fid}/editar")
async def torrents_follow_edit(fid: int, request: Request):
    """Edita un seguimiento: título base, etiqueta de grupo, calidad, auto y activo."""
    form = await request.form()
    nxt = _alt_next(form, "/torrents/siguiendo")
    fields = {}
    if "base_title" in form:
        fields["base_title"] = form.get("base_title") or ""
    if "group_label" in form:
        fields["group_label"] = form.get("group_label") or ""
    if "quality" in form:
        fields["quality"] = form.get("quality") or ""
    if "auto" in form:
        fields["auto"] = str(form.get("auto") or "") in ("1", "on", "true")
    if "active" in form:
        fields["active"] = str(form.get("active") or "") in ("1", "on", "true")
    ok, msg = alt_service.follow_update(fid, **fields)
    if not ok:
        return back(nxt, err=msg)
    return back(nxt, msg=msg)


@app.post("/torrents/seguir/{fid}/auto")
async def torrents_follow_auto(fid: int, request: Request):
    form = await request.form()
    nxt = _alt_next(form, "/torrents/siguiendo")
    alt_service.follow_toggle(fid, "auto")
    row = db.one("SELECT auto FROM alt_follows WHERE id=?", (fid,))
    return back(nxt, msg="Auto activado: lo nuevo se encolará solo." if row and row["auto"]
                else "Auto pausado: se sigue avisando, pero no se encola solo.")


@app.post("/torrents/seguir/{fid}/activo")
async def torrents_follow_active(fid: int, request: Request):
    form = await request.form()
    nxt = _alt_next(form, "/torrents/siguiendo")
    alt_service.follow_toggle(fid, "active")
    row = db.one("SELECT active FROM alt_follows WHERE id=?", (fid,))
    return back(nxt, msg="Seguimiento reactivado." if row and row["active"] else "Seguimiento pausado.")


@app.post("/torrents/seguir/{fid}/calidad")
async def torrents_follow_quality(fid: int, request: Request):
    form = await request.form()
    nxt = _alt_next(form, "/torrents/siguiendo")
    alt_service.follow_set_quality(fid, str(form.get("quality") or ""))
    return back(nxt, msg="Calidad del seguimiento guardada.")


@app.post("/torrents/seguir/{fid}/vistos")
async def torrents_follow_seen(fid: int, request: Request):
    form = await request.form()
    nxt = _alt_next(form, "/torrents/siguiendo")
    alt_service.follow_mark_seen(fid)
    return back(nxt, msg="Novedades del seguimiento marcadas como vistas.")


@app.post("/torrents/seguir/{fid}/borrar")
async def torrents_follow_delete(fid: int, request: Request):
    form = await request.form()
    nxt = _alt_next(form, "/torrents/siguiendo")
    alt_service.follow_delete(fid)
    return back(nxt, msg="Seguimiento eliminado (los ítems siguen en la biblioteca).")


@app.post("/torrents/bajar")
async def torrents_download(request: Request):
    form = await request.form()
    nxt = _alt_next(form)
    ids = _alt_ids(form, "release_id", "release_ids")
    if not ids:
        return back(nxt, err="No se indicó qué bajar.")
    dl_ids = alt_service.enqueue_releases(ids)
    res = await alt_service.dispatch_pending(limit=60) if alt_service.client_name() else {
        "client": "", "sent": 0, "errors": 0,
    }
    return back(nxt, msg=_alt_queue_msg(res, len(dl_ids)))


@app.post("/torrents/bajar-item")
async def torrents_download_item(request: Request):
    form = await request.form()
    nxt = _alt_next(form)
    raw = (form.get("item_id") or "").strip()
    if not raw.isdigit():
        return back(nxt, err="Ítem no válido.")
    quality = (form.get("quality") or "").strip()
    ids = alt_service.enqueue_item(int(raw), quality=quality)
    if not ids:
        return back(nxt, err="Ese ítem no tiene releases que se puedan encolar.")
    res = await alt_service.dispatch_pending(limit=60) if alt_service.client_name() else {
        "client": "", "sent": 0, "errors": 0,
    }
    return back(nxt, msg=_alt_queue_msg(res, len(ids)))


@app.post("/torrents/descarga/{did}/cancelar")
async def torrents_dl_cancel(did: int, request: Request):
    form = await request.form()
    nxt = _alt_next(form, "/torrents/cola")
    alt_service.download_cancel(did)
    return back(nxt, msg="Descarga cancelada.")


@app.post("/torrents/descarga/{did}/empezar")
async def torrents_dl_start(did: int, request: Request):
    form = await request.form()
    nxt = _alt_next(form, "/torrents/cola")
    n = alt_service.download_mark_started(dl_id=did)
    if not n:
        return back(nxt, err="No se pudo marcar como bajando (ya no está pendiente).")
    return back(nxt, msg="Marcada como bajando a mano: ya no vuelve a la cola.")


@app.post("/torrents/descarga/{did}/reabrir")
async def torrents_dl_reopen(did: int, request: Request):
    form = await request.form()
    nxt = _alt_next(form, "/torrents/cola")
    alt_service.download_reopen(did)
    return back(nxt, msg="Vuelta a la cola como pendiente.")


@app.post("/torrents/descarga/{did}/reintentar")
async def torrents_dl_retry(did: int, request: Request):
    form = await request.form()
    nxt = _alt_next(form, "/torrents/cola")
    alt_service.download_retry(did)
    res = await alt_service.dispatch_pending(limit=60) if alt_service.client_name() else {
        "client": "", "sent": 0, "errors": 0,
    }
    return back(nxt, msg=_alt_queue_msg(res, 1))


@app.post("/torrents/descarga/{did}/borrar")
async def torrents_dl_delete(did: int, request: Request):
    form = await request.form()
    nxt = _alt_next(form, "/torrents/cola")
    alt_service.download_delete(did)
    return back(nxt, msg="Entrada de la cola eliminada.")


@app.post("/torrents/descarga/{did}/exportar-ed2k")
async def torrents_dl_export(did: int, request: Request):
    form = await request.form()
    nxt = _alt_next(form, "/torrents/cola")
    ok, detail = alt_service.export_ed2k(did)
    if not ok:
        return back(nxt, err=detail)
    return back(nxt, msg=f"Exportado a {detail}")


@app.post("/torrents/cola/copiado")
async def torrents_queue_copied(request: Request):
    """Marca enlaces como copiados (lo llama el JS al copiar)."""
    form = await request.form()
    ids = _alt_ids(form, "id", "ids")
    n = alt_service.download_mark_copied(ids=ids)
    return JSONResponse({"ok": True, "ids": ids, "n": n})


@app.post("/torrents/cola/empezar")
async def torrents_queue_start(request: Request):
    form = await request.form()
    nxt = _alt_next(form, "/torrents/cola")
    ids = _alt_ids(form, "ids", "id")
    n = alt_service.download_mark_started(ids=ids)
    if not n:
        return back(nxt, err="No se marcó ninguna fila como bajando.")
    return back(nxt, msg=f"{n} marcada{'s' if n != 1 else ''} como bajando: ya no vuelven a la cola.")


@app.post("/torrents/importar-torrent")
async def torrents_import_torrent(request: Request, file: UploadFile = File(...)):
    data = await file.read()
    if not data:
        return back("/torrents/cola", err="El archivo .torrent está vacío.")
    if len(data) > 20 * 1024 * 1024:
        return back("/torrents/cola", err="El .torrent es demasiado grande (máx. 20 MB).")
    try:
        info = alt_service.import_torrent(data, file.filename or "")
    except ValueError as exc:
        return back("/torrents/cola", err=str(exc)[:300])
    ids = alt_service.enqueue_releases([info["release_id"]]) if info.get("release_id") else []
    res = await alt_service.dispatch_pending(limit=30) if alt_service.client_name() else {
        "client": "", "sent": 0, "errors": 0,
    }
    msg = f"Torrent importado: «{info['title']}» ({info['files']} archivo(s)). "
    if ids:
        msg += _alt_queue_msg(res, len(ids))
    else:
        msg += "No se pudo encolar; revisa la cola."
    return back("/torrents/cola", msg=msg[:450])


@app.post("/torrents/exportar-ed2k")
async def torrents_export_pending(request: Request):
    form = await request.form()
    nxt = _alt_next(form, "/torrents/cola")
    n, detail = alt_service.export_downloads_ed2k()
    if not n:
        return back(nxt, err="No hay enlaces eD2k pendientes que exportar.")
    return back(nxt, msg=f"{n} enlaces eD2k exportados (último: {detail}).")


@app.post("/torrents/transmission/actualizar")
async def torrents_tr_refresh(request: Request):
    form = await request.form()
    nxt = _alt_next(form, "/torrents/cola")
    res = await alt_service.refresh_downloads()
    if not res.get("ok"):
        return back(nxt, err=f"Transmission: {res.get('error')}"[:300])
    return back(nxt, msg=f"Estado actualizado: {res.get('updated', 0)} descargas.")


@app.post("/torrents/transmission/probar")
async def torrents_tr_test(request: Request):
    res = await alt_service.test_transmission()
    if res.get("ok"):
        return back("/settings", msg=f"Transmission OK (RPC {res.get('rpc_version')}, versión {res.get('version')}).")
    return back("/settings", err=f"Transmission: {res.get('error')}"[:300])


@app.post("/torrents/hispashare/probar")
async def torrents_hs_test(request: Request):
    res = await alt_service.test_hispashare()
    if res.get("ok"):
        rl = res.get("rate_limit") or {}
        extra = f" · cuota restante {rl.get('remaining')}/{rl.get('limit')}" if rl.get("remaining") is not None else ""
        return back("/settings", msg=f"HispaShare OK{extra}.")
    return back("/settings", err=f"HispaShare: {res.get('error')}"[:300])


@app.post("/settings/alt")
async def settings_alt_save(request: Request):
    form = await request.form()
    for key in ("alt_scan_min", "alt_scan_pages", "alt_client", "alt_transmission_url",
                "alt_transmission_user", "alt_transmission_dir", "alt_amule_cmd",
                "alt_export_dir"):
        if key in form:
            db.set_setting(key, str(form.get(key) or "").strip())
    for key in ("alt_auto_scan", "alt_wolf_enabled", "alt_hispa_enabled", "alt_notify"):
        db.set_setting(key, "1" if form.get(key) else "0")
    # Secretos: no se pisan con vacío salvo que se marque «borrar».
    if form.get("hispa_token_clear"):
        db.set_setting("hispa_token", "")
    elif (form.get("hispa_token") or "").strip():
        db.set_setting("hispa_token", str(form.get("hispa_token")).strip())
    if form.get("alt_transmission_pass_clear"):
        db.set_setting("alt_transmission_pass", "")
    elif form.get("alt_transmission_pass"):
        db.set_setting("alt_transmission_pass", str(form.get("alt_transmission_pass")))
    # Cliente y números válidos.
    if (db.settings().get("alt_client") or "").strip().lower() not in ("", "transmission", "amule"):
        db.set_setting("alt_client", "")
    for key, lo, hi, default in (("alt_scan_min", 5, 720, 30), ("alt_scan_pages", 1, 5, 2)):
        try:
            val = int(db.settings().get(key) or default)
        except ValueError:
            val = default
        db.set_setting(key, str(max(lo, min(hi, val))))
    try:
        scheduler.configure()
    except Exception:  # noqa: BLE001
        pass
    return back("/settings", msg="Ajustes de Torrents / eD2k guardados.")
