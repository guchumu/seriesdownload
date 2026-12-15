from __future__ import annotations

import asyncio

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from . import db, novedades, service

scheduler = AsyncIOScheduler()


async def check_all(manual: bool = False) -> None:
    if not manual and db.auto_mode() != "play":
        db.log(f"Comprobación programada omitida: auto {service.AUTO_LABELS[db.auto_mode()]}")
        return
    ids = [r["id"] for r in db.q("SELECT id FROM series WHERE monitored=1 ORDER BY id")]
    for sid in ids:
        if not manual and db.auto_mode() != "play":
            db.log("Comprobación programada interrumpida desde Biblioteca", "warn")
            return
        try:
            await service.refresh_series(sid)
        except Exception as exc:  # noqa: BLE001
            db.log(f"Comprobacion fallida (serie {sid}): {exc}", "error")
        await asyncio.sleep(1)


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
    if not scheduler.running:
        scheduler.start()
    if db.auto_mode() != "play":
        scheduler.pause_job("check_all")


def next_run() -> str | None:
    job = scheduler.get_job("check_all") if scheduler.running else None
    return job.next_run_time.strftime("%Y-%m-%d %H:%M") if job and job.next_run_time else None
