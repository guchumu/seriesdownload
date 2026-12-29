from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from . import db, novedades, programados, service
from .alt import service as alt_service

scheduler = AsyncIOScheduler()


async def check_all(manual: bool = False) -> None:
    if not manual and db.auto_mode() != "play":
        db.log(f"Comprobación programada omitida: auto {service.AUTO_LABELS[db.auto_mode()]}")
        return
    for sid in service.series_to_scan():
        if not manual and db.auto_mode() != "play":
            db.log("Comprobación programada interrumpida desde Biblioteca", "warn")
            return
        try:
            await service.refresh_series(sid)
        except Exception as exc:  # noqa: BLE001
            db.log(f"Comprobacion fallida (serie {sid}): {exc}", "error")
        await asyncio.sleep(1)
    await run_programados()


async def run_programados() -> None:
    try:
        await programados.procesar()
    except Exception as exc:  # noqa: BLE001
        db.log(f"Programados: {type(exc).__name__}: {exc}", "error")


async def alt_scan_job() -> None:
    """Escanea novedades de WolfTorrent/HispaShare y los seguimientos activos."""
    st = db.settings()
    if (st.get("alt_auto_scan") or "0") != "1":
        return
    try:
        res = await alt_service.scan_all(force=False)
    except Exception as exc:  # noqa: BLE001
        db.log(f"Torrents: escaneo fallido: {type(exc).__name__}: {exc}"[:300], "error", "/torrents")
        return
    if res.get("busy"):
        return
    sources = res.get("sources") or {}
    for source, data in sources.items():
        if not data.get("ok"):
            db.log(f"Torrents: {data.get('error', 'error')}"[:250], "warn", "/torrents")
    if not sources and not (res.get("follows") or {}).get("follows"):
        return
    new = sum(int(s.get("new_releases") or 0) for s in sources.values())
    new += int((res.get("follows") or {}).get("hits") or 0)
    if new:
        db.log(f"Torrents: {new} releases nuevos en el escaneo automático", "info", "/torrents")


def _trigger() -> CronTrigger:
    st = db.settings()
    cron = st.get("cron") or "0 6 * * *"
    tz = st.get("timezone") or "Europe/Madrid"
    try:
        return CronTrigger.from_crontab(cron, timezone=tz)
    except ValueError:
        return CronTrigger.from_crontab("0 6 * * *", timezone="Europe/Madrid")


def configure() -> None:
    scheduler.add_job(
        check_all,
        _trigger(),
        id="check_all",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    # Solo lectura de parrillas: va aparte del modo auto de Biblioteca.
    scheduler.add_job(
        novedades.calentar,
        IntervalTrigger(minutes=5),
        id="novedades_calentar",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    # Lo programado («próximo») se mira a menudo; procesar() no hace nada salvo en ▶ Activo.
    scheduler.add_job(
        run_programados,
        IntervalTrigger(minutes=30),
        id="programados",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    # Camino alternativo: novedades y seguimientos de WolfTorrent/HispaShare.
    # Es independiente del modo Auto de la Biblioteca (aquí se decide con alt_auto_scan).
    st = db.settings()
    if (st.get("alt_auto_scan") or "0") == "1":
        try:
            minutos = max(5, int(st.get("alt_scan_min") or 30))
        except ValueError:
            minutos = 30
        scheduler.add_job(
            alt_scan_job,
            IntervalTrigger(minutes=minutos),
            id="alt_scan",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            next_run_time=datetime.now(timezone.utc) + timedelta(seconds=12),
        )
    elif scheduler.get_job("alt_scan"):
        scheduler.remove_job("alt_scan")
    if not scheduler.running:
        scheduler.start()
    if db.auto_mode() != "play":
        scheduler.pause_job("check_all")


def next_run() -> str | None:
    job = scheduler.get_job("check_all") if scheduler.running else None
    return job.next_run_time.strftime("%Y-%m-%d %H:%M") if job and job.next_run_time else None


def alt_next_run() -> str | None:
    job = scheduler.get_job("alt_scan") if scheduler.running else None
    return job.next_run_time.astimezone().strftime("%d/%m/%Y %H:%M") if job and job.next_run_time else None
