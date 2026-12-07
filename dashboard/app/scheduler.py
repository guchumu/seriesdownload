from __future__ import annotations

import asyncio

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from . import db, service

scheduler = AsyncIOScheduler()


async def check_all() -> None:
    ids = [r["id"] for r in db.q("SELECT id FROM series WHERE monitored=1 ORDER BY id")]
    for sid in ids:
        try:
            await service.refresh_series(sid)
        except Exception as exc:  # noqa: BLE001
            db.log(f"Comprobacion fallida (serie {sid}): {exc}", "error")
        await asyncio.sleep(1)


def _trigger() -> CronTrigger:
    st = db.settings()
    cron = st.get("cron") or "0 4 * * 1"
    tz = st.get("timezone") or "Europe/Madrid"
    try:
        return CronTrigger.from_crontab(cron, timezone=tz)
    except ValueError:
        return CronTrigger.from_crontab("0 4 * * 1", timezone="Europe/Madrid")


def configure() -> None:
    scheduler.add_job(
        check_all,
        _trigger(),
        id="check_all",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    if not scheduler.running:
        scheduler.start()


def next_run() -> str | None:
    job = scheduler.get_job("check_all") if scheduler.running else None
    return job.next_run_time.strftime("%Y-%m-%d %H:%M") if job and job.next_run_time else None
