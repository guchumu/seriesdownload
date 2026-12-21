CREATE TABLE IF NOT EXISTS platforms (
  key         TEXT PRIMARY KEY,
  name        TEXT NOT NULL,
  plugin      TEXT NOT NULL,
  kind        TEXT NOT NULL DEFAULT 'download',   -- download | track
  enabled     INTEGER NOT NULL DEFAULT 1,
  config      TEXT NOT NULL DEFAULT '{}',
  created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS series (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  platform_key  TEXT NOT NULL REFERENCES platforms(key),
  external_id   TEXT NOT NULL,
  title         TEXT NOT NULL,
  url           TEXT,
  poster        TEXT,
  year          TEXT,
  description   TEXT,
  quality       INTEGER NOT NULL DEFAULT 720,
  audio         TEXT NOT NULL DEFAULT 'es',
  subs          TEXT NOT NULL DEFAULT 'es',
  season_from   INTEGER NOT NULL DEFAULT 1,
  monitored     INTEGER NOT NULL DEFAULT 1,
  added_at      TEXT NOT NULL,
  last_check    TEXT,
  UNIQUE(platform_key, external_id)
);

CREATE TABLE IF NOT EXISTS episodes (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  series_id   INTEGER NOT NULL REFERENCES series(id) ON DELETE CASCADE,
  season      INTEGER NOT NULL,
  number      INTEGER NOT NULL,
  title       TEXT,
  air_date    TEXT,
  external_id TEXT,
  url         TEXT,
  status      TEXT NOT NULL DEFAULT 'new',   -- new|queued|downloading|done|error|tracked|skipped
  got         INTEGER NOT NULL DEFAULT 0,    -- descargado (por la app o marcado a mano)
  file        TEXT,
  size        INTEGER,
  updated_at  TEXT,
  UNIQUE(series_id, season, number)
);

CREATE TABLE IF NOT EXISTS jobs (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  episode_id  INTEGER NOT NULL UNIQUE REFERENCES episodes(id) ON DELETE CASCADE,
  status      TEXT NOT NULL DEFAULT 'pending',  -- pending|running|done|error|cancelled
  progress    REAL NOT NULL DEFAULT 0,
  speed       TEXT,
  eta         TEXT,
  error       TEXT,
  log         TEXT,
  created_at  TEXT NOT NULL,
  started_at  TEXT,
  finished_at TEXT,
  position    INTEGER,                           -- orden en la cola (menor = antes)
  phase       TEXT                               -- qué hace ahora: Descargando vídeo, Mezclando…
);

CREATE TABLE IF NOT EXISTS settings (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
  id      INTEGER PRIMARY KEY AUTOINCREMENT,
  ts      TEXT NOT NULL,
  level   TEXT NOT NULL DEFAULT 'info',
  message TEXT NOT NULL,
  link    TEXT
);

CREATE INDEX IF NOT EXISTS idx_episodes_series ON episodes(series_id);
CREATE INDEX IF NOT EXISTS idx_series_platform ON series(platform_key);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);

-- Capturas obtenidas por el agente local (navegador con Widevine)
CREATE TABLE IF NOT EXISTS captures (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  target      TEXT NOT NULL UNIQUE,   -- gti, playbackId o id del capitulo
  payload     TEXT NOT NULL,          -- JSON con manifest/license/media/headers
  created_at  TEXT NOT NULL
);

-- Descargas programadas desde Novedades («próximo»): se encolan al emitirse.
CREATE TABLE IF NOT EXISTS scheduled (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  platform    TEXT NOT NULL,
  title       TEXT NOT NULL,
  title_key   TEXT NOT NULL,                     -- título normalizado (para casar)
  url         TEXT,
  tipo        TEXT NOT NULL DEFAULT 'serie',     -- serie | pelicula
  air_date    TEXT NOT NULL,
  season      INTEGER NOT NULL DEFAULT 0,
  number      INTEGER NOT NULL DEFAULT 0,
  series_id   INTEGER,
  status      TEXT NOT NULL DEFAULT 'pending',   -- pending | done | expired | cancelled
  detail      TEXT,
  created_at  TEXT NOT NULL,
  last_try    TEXT,
  UNIQUE(platform, title_key, air_date)
);

-- Año y nota de películas (IMDb / TMDB), cacheados.
CREATE TABLE IF NOT EXISTS ratings (
  key         TEXT PRIMARY KEY,                  -- título normalizado
  title       TEXT,
  year        TEXT,
  rating      REAL,
  votes       INTEGER,
  source      TEXT,
  url         TEXT,
  fetched_at  REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS capture_requests (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  target      TEXT NOT NULL,
  url         TEXT NOT NULL,
  episode_id  INTEGER,
  status      TEXT NOT NULL DEFAULT 'pending',  -- pending | done | failed
  error       TEXT,
  created_at  TEXT NOT NULL
);
