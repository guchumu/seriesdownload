"""SQLite access + small helpers. No ORM on purpose: the schema is small."""

from __future__ import annotations

import datetime as dt
import json
import os
import sqlite3
from pathlib import Path
from typing import Any, Iterable

def _default_data() -> Path:
    """En Docker los datos viven en /data; en local, junto al proyecto."""
    env = os.environ.get("DATA_DIR")
    if env:
        return Path(env).expanduser()
    if Path("/data").is_dir() and os.access("/data", os.W_OK):
        return Path("/data")
    return Path(__file__).resolve().parent.parent / "data"


DATA = _default_data()
DATA.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA / "app.db"
SERIES_DIR = DATA / "Series"
COOKIES_DIR = DATA / "cookies"
for d in (SERIES_DIR, COOKIES_DIR):
    d.mkdir(parents=True, exist_ok=True)

SCHEMA = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")


def now() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def conn() -> sqlite3.Connection:
    c = sqlite3.connect(DB_PATH, timeout=30)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    # En WAL, NORMAL no arriesga la BD y evita un fsync por cada commit (NAS lentos).
    c.execute("PRAGMA synchronous=NORMAL")
    c.execute("PRAGMA foreign_keys=ON")
    return c


def q(sql: str, args: Iterable[Any] = ()) -> list[dict]:
    with conn() as c:
        return [dict(r) for r in c.execute(sql, tuple(args)).fetchall()]


def one(sql: str, args: Iterable[Any] = ()) -> dict | None:
    rows = q(sql, args)
    return rows[0] if rows else None


def x(sql: str, args: Iterable[Any] = ()) -> int:
    with conn() as c:
        cur = c.execute(sql, tuple(args))
        return cur.lastrowid or cur.rowcount


DEFAULT_SETTINGS = {
    "quality": "720",
    "audio": "es",
    "subs": "es",
    "workers": "2",
    "cron": "0 6 * * *",          # todos los días 06:00
    "timezone": "Europe/Madrid",
    # Instalaciones nuevas: no encolar solo (llenó un disco). Las BD existentes conservan su valor.
    "auto_download": "0",
    # Control de Biblioteca: play = cron + auto-descarga · pause = sin escaneo ni encolado
    # automático (la cola sigue) · stop = nada descarga, cola vaciada, auto_download=0.
    "auto_mode": "play",
    # auto_download que había antes de pulsar Parar, para restaurarlo con Play.
    "auto_download_prev": "",
    # Cola pausada (botón en /queue): ningún trabajo pendiente empieza; los en curso terminan.
    "queue_paused": "0",
    "telegram_token": "",
    "telegram_chat": "",
    # Carpeta (p.ej. montaje SMB/NFS) a la que mover tras descargar. Vacío = no mover.
    "export_dir": "",
    # --- Camino alternativo (WolfTorrent + HispaShare) ---
    "hispa_token": "",                 # token de https://www.hispashare.org/token/
    "alt_auto_scan": "1",              # escaneo periódico de novedades y seguimientos
    "alt_scan_min": "30",              # cada cuántos minutos
    "alt_scan_pages": "2",             # páginas de /titles por pasada de HispaShare
    "alt_client": "",                  # '' | transmission | amule
    "alt_transmission_url": "http://127.0.0.1:9091",
    "alt_transmission_user": "",
    "alt_transmission_pass": "",
    "alt_transmission_dir": "",        # carpeta de descarga en Transmission (vacío = la suya)
    "alt_amule_cmd": "",               # ruta a amulecmd (opcional, para eMule/aMule)
    "alt_export_dir": "",              # vacío = data/alt/outbox
    "alt_wolf_enabled": "1",
    "alt_hispa_enabled": "1",
    "alt_notify": "1",                 # avisar por Telegram de lo nuevo seguido
}

# Foco del panel: televisión en abierto española (descarga sin DRM).
FOCO_KEYS = ("atresplayer", "rtve", "mitele")

PLATFORMS = [
    # key, name, plugin, kind
    ("atresplayer", "Atresplayer (A3, laSexta…)", "atresplayer", "download"),
    ("rtve", "RTVE Play", "ytdlp", "download"),
    ("mitele", "Mitele / Mediaset Infinity (Telecinco, Cuatro…)", "ytdlp", "download"),
    # El resto se mantiene en BD por compatibilidad con series ya dadas de alta,
    # pero se desactiva al arrancar (enabled=0).
    ("netflix", "Netflix", "tvmaze", "track"),
    ("disney", "Disney+", "tvmaze", "track"),
    ("hbo", "Max / HBO", "tvmaze", "track"),
    ("prime", "Amazon Prime Video", "tvmaze", "track"),
    ("appletv", "Apple TV+", "tvmaze", "track"),
    ("filmin", "Filmin", "tvmaze", "track"),
    ("movistar", "Movistar Plus+", "tvmaze", "track"),
    ("skyshowtime", "SkyShowtime", "tvmaze", "track"),
    ("drm", "DRM genérico (DASH)", "dashdrm", "download"),
    ("primedrm", "Prime Video (DASH con DRM)", "dashdrm", "download"),
    ("disneydrm", "Disney+ (DASH con DRM)", "dashdrm", "download"),
    ("maxdrm", "Max / HBO (DASH con DRM)", "dashdrm", "download"),
]


def init() -> None:
    with conn() as c:
        c.executescript(SCHEMA)
        cols = {r["name"] for r in c.execute("PRAGMA table_info(episodes)")}
        if "got" not in cols:
            c.execute("ALTER TABLE episodes ADD COLUMN got INTEGER NOT NULL DEFAULT 0")
            c.execute("UPDATE episodes SET got=1 WHERE status='done'")
        # want=1: programado, se encola solo cuando llegue su air_date.
        if "want" not in cols:
            c.execute("ALTER TABLE episodes ADD COLUMN want INTEGER NOT NULL DEFAULT 0")
        # Orden de la cola: menor `position` sale antes (reordenable desde /queue).
        job_cols = {r["name"] for r in c.execute("PRAGMA table_info(jobs)")}
        if "position" not in job_cols:
            c.execute("ALTER TABLE jobs ADD COLUMN position INTEGER")
        c.execute("UPDATE jobs SET position=id WHERE position IS NULL")
        if "phase" not in job_cols:
            c.execute("ALTER TABLE jobs ADD COLUMN phase TEXT")
        c.execute("CREATE INDEX IF NOT EXISTS idx_jobs_status_pos ON jobs(status, position)")
        # Camino alternativo: columnas de grupo en seguimientos (bases ya creadas).
        alt_cols = {r["name"] for r in c.execute("PRAGMA table_info(alt_follows)")}
        if alt_cols:
            for col, ddl in (
                ("scope", "TEXT NOT NULL DEFAULT 'title'"),
                ("base_key", "TEXT NOT NULL DEFAULT ''"),
                ("group_key", "TEXT NOT NULL DEFAULT ''"),
                ("group_label", "TEXT NOT NULL DEFAULT ''"),
            ):
                if col not in alt_cols:
                    c.execute(f"ALTER TABLE alt_follows ADD COLUMN {col} {ddl}")
            c.execute("UPDATE alt_follows SET base_key=title_key WHERE base_key='' OR base_key IS NULL")
        # Camino alternativo: estado manual de la cola (copiado / bajando).
        dl_cols = {r["name"] for r in c.execute("PRAGMA table_info(alt_downloads)")}
        if dl_cols:
            for col, ddl in (("copied_at", "TEXT"), ("started_at", "TEXT")):
                if col not in dl_cols:
                    c.execute(f"ALTER TABLE alt_downloads ADD COLUMN {col} {ddl}")
        for key, name, plugin, kind in PLATFORMS:
            activo = 1 if key in FOCO_KEYS else 0
            c.execute(
                "INSERT OR IGNORE INTO platforms(key,name,plugin,kind,enabled,config,created_at)"
                " VALUES (?,?,?,?,?,'{}',?)",
                (key, name, plugin, kind, activo, now()),
            )
            c.execute(
                "UPDATE platforms SET name=?, plugin=?, kind=?, enabled=? WHERE key=?",
                (name, plugin, kind, activo, key),
            )
        for k, v in DEFAULT_SETTINGS.items():
            c.execute("INSERT OR IGNORE INTO settings(key,value) VALUES (?,?)", (k, v))
        # Migración suave: el cron antiguo semanal pasa a diario.
        c.execute(
            "UPDATE settings SET value='0 6 * * *' WHERE key='cron' AND value='0 4 * * 1'"
        )
    apply_seed()


def settings() -> dict[str, str]:
    return {r["key"]: r["value"] for r in q("SELECT key,value FROM settings")}


def set_setting(key: str, value: str) -> None:
    x("INSERT INTO settings(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
      (key, value))


AUTO_MODES = ("play", "pause", "stop")


def auto_mode() -> str:
    row = one("SELECT value FROM settings WHERE key='auto_mode'")
    mode = (row["value"] if row else "play").strip().lower()
    return mode if mode in AUTO_MODES else "play"


# Subconsulta para mandar un trabajo al final de la cola.
NEXT_POSITION = "SELECT COALESCE(MAX(position), 0) + 1 FROM jobs"


def queue_paused() -> bool:
    row = one("SELECT value FROM settings WHERE key='queue_paused'")
    return bool(row) and row["value"].strip() == "1"


def log(message: str, level: str = "info", link: str | None = None) -> None:
    x("INSERT INTO events(ts,level,message,link) VALUES (?,?,?,?)", (now(), level, message, link))


def platform_config(platform: dict) -> dict:
    try:
        return json.loads(platform.get("config") or "{}")
    except json.JSONDecodeError:
        return {}


def seed_path() -> Path:
    env = os.environ.get("SEED_FILE")
    if env:
        return Path(env)
    return Path(__file__).resolve().parent.parent / "config" / "seed.json"


def apply_seed() -> None:
    """Aplica config/seed.json sin pisar lo que ya haya configurado el usuario.

    Sirve para que, tras un `git clone`, el panel arranque con las URLs de
    licencia y los identificadores ya puestos. Nunca contiene cookies ni CDM.
    """
    path = seed_path()
    if not path.is_file():
        return
    try:
        data = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return
    if not isinstance(data, dict):
        return

    for key, nuevo in (data.get("platforms") or {}).items():
        if not isinstance(nuevo, dict):
            continue
        row = one("SELECT * FROM platforms WHERE key=?", (key,))
        if not row:
            continue
        actual = platform_config(row)
        merged = {**{k: v for k, v in nuevo.items() if v not in ("", None)},
                  **{k: v for k, v in actual.items() if v not in ("", None)}}
        if merged != actual:
            x("UPDATE platforms SET config=? WHERE key=?", (json.dumps(merged), key))

    for key, value in (data.get("settings") or {}).items():
        if value is None or str(value) == "":
            continue
        actual = one("SELECT value FROM settings WHERE key=?", (key,))
        # Se aplica la semilla solo si sigue en el valor por defecto.
        if actual is None or actual["value"] == DEFAULT_SETTINGS.get(key):
            x("INSERT INTO settings(key,value) VALUES (?,?)"
              " ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))
