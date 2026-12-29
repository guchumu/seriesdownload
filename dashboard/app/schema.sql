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

-- ===========================================================================
-- Camino alternativo: WolfTorrent (torrents) + HispaShare (eD2k)
-- Independiente de series/episodes/jobs del flujo de streaming.
-- ===========================================================================

CREATE TABLE IF NOT EXISTS alt_items (
  id              INTEGER PRIMARY KEY AUTOINCREMENT,
  source          TEXT NOT NULL,                 -- wolftorrent | hispashare
  external_id     TEXT NOT NULL,                 -- código de ficha / id de título
  kind            TEXT NOT NULL DEFAULT 'other',
  title           TEXT NOT NULL,
  base_title      TEXT NOT NULL DEFAULT '',      -- título sin temporada/calidad
  title_key       TEXT NOT NULL DEFAULT '',      -- base_title normalizado
  loose_key       TEXT NOT NULL DEFAULT '',      -- title_key sin año final
  original_title  TEXT,
  original_key    TEXT,
  year            INTEGER,
  url             TEXT,
  poster          TEXT,
  synopsis        TEXT,
  genres          TEXT NOT NULL DEFAULT '[]',
  added_at        TEXT,                          -- última subida/actualización conocida
  first_seen      TEXT NOT NULL,
  last_seen       TEXT NOT NULL,
  raw             TEXT NOT NULL DEFAULT '{}',
  UNIQUE(source, external_id)
);
CREATE INDEX IF NOT EXISTS idx_alt_items_added ON alt_items(added_at DESC);
CREATE INDEX IF NOT EXISTS idx_alt_items_key ON alt_items(title_key);
CREATE INDEX IF NOT EXISTS idx_alt_items_orig ON alt_items(original_key);
CREATE INDEX IF NOT EXISTS idx_alt_items_loose ON alt_items(loose_key);

CREATE TABLE IF NOT EXISTS alt_releases (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  item_id      INTEGER NOT NULL REFERENCES alt_items(id) ON DELETE CASCADE,
  source       TEXT NOT NULL,
  release_key  TEXT NOT NULL,                    -- código wolf | hash ed2k
  title        TEXT NOT NULL,
  release_name TEXT NOT NULL,
  kind         TEXT NOT NULL DEFAULT 'other',    -- episode | movie | season_pack | other
  season       INTEGER,
  episode      INTEGER,
  quality      TEXT,
  size_bytes   INTEGER,
  added_at     TEXT,
  url          TEXT,
  links        TEXT NOT NULL DEFAULT '[]',       -- [{type,url,filename,size}]
  meta         TEXT NOT NULL DEFAULT '{}',
  first_seen   TEXT NOT NULL,
  last_seen    TEXT NOT NULL,
  is_new       INTEGER NOT NULL DEFAULT 0,       -- detectado en las últimas 48 h / desde seguimiento
  UNIQUE(item_id, release_key)
);
CREATE INDEX IF NOT EXISTS idx_alt_releases_item ON alt_releases(item_id);
CREATE INDEX IF NOT EXISTS idx_alt_releases_added ON alt_releases(added_at DESC);
CREATE INDEX IF NOT EXISTS idx_alt_releases_first ON alt_releases(first_seen DESC);

CREATE TABLE IF NOT EXISTS alt_follows (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  source       TEXT NOT NULL DEFAULT '',         -- '' = ambas fuentes
  title        TEXT NOT NULL,
  base_title   TEXT NOT NULL,
  title_key    TEXT NOT NULL,                    -- título base o base::grupo
  base_key     TEXT NOT NULL DEFAULT '',         -- clave del título base (para casar)
  loose_key    TEXT NOT NULL DEFAULT '',
  original_key TEXT,
  kind         TEXT NOT NULL DEFAULT 'series',
  year         INTEGER,
  url          TEXT,
  auto         INTEGER NOT NULL DEFAULT 0,       -- encolar automáticamente lo nuevo
  quality      TEXT NOT NULL DEFAULT '',         -- filtro Auto: '' o etiquetas separadas por comas
  active       INTEGER NOT NULL DEFAULT 1,
  scope        TEXT NOT NULL DEFAULT 'title',    -- title | group
  group_key    TEXT NOT NULL DEFAULT '',         -- clave del grupo (w:… / h:…)
  group_label  TEXT NOT NULL DEFAULT '',         -- etiqueta visible del grupo
  created_at   TEXT NOT NULL,
  last_check   TEXT,
  last_new_at  TEXT,
  UNIQUE(title_key, source)
);
CREATE INDEX IF NOT EXISTS idx_alt_follows_key ON alt_follows(title_key);

CREATE TABLE IF NOT EXISTS alt_follow_hits (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  follow_id   INTEGER NOT NULL REFERENCES alt_follows(id) ON DELETE CASCADE,
  release_id  INTEGER NOT NULL REFERENCES alt_releases(id) ON DELETE CASCADE,
  created_at  TEXT NOT NULL,
  seen        INTEGER NOT NULL DEFAULT 0,
  notified    INTEGER NOT NULL DEFAULT 0,
  auto_queued INTEGER NOT NULL DEFAULT 0,
  UNIQUE(follow_id, release_id)
);
CREATE INDEX IF NOT EXISTS idx_alt_hits_follow ON alt_follow_hits(follow_id, seen);

CREATE TABLE IF NOT EXISTS alt_downloads (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  release_id   INTEGER NOT NULL UNIQUE REFERENCES alt_releases(id) ON DELETE CASCADE,
  item_id      INTEGER NOT NULL,
  source       TEXT NOT NULL,
  title        TEXT NOT NULL,
  release_name TEXT NOT NULL,
  size_bytes   INTEGER,
  link_type    TEXT,                             -- ed2k | magnet | torrent | ''
  link         TEXT,
  page_url     TEXT,
  client       TEXT NOT NULL DEFAULT '',         -- '' | transmission | amule
  status       TEXT NOT NULL DEFAULT 'pending',  -- pending | sent | downloading | done | error | cancelled
  error        TEXT,
  external_id  TEXT,
  created_at   TEXT NOT NULL,
  updated_at   TEXT NOT NULL,
  sent_at      TEXT,
  copied_at    TEXT,                             -- el usuario copió el enlace para pegarlo a mano
  started_at   TEXT,                             -- marcado como «bajando» a mano (eMule/otro)
  UNIQUE(release_id)
);
CREATE INDEX IF NOT EXISTS idx_alt_downloads_status ON alt_downloads(status);

CREATE TABLE IF NOT EXISTS alt_scans (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  source       TEXT NOT NULL,
  started_at   TEXT NOT NULL,
  finished_at  TEXT,
  ok           INTEGER NOT NULL DEFAULT 0,
  items        INTEGER NOT NULL DEFAULT 0,
  new_releases INTEGER NOT NULL DEFAULT 0,
  error        TEXT
);

-- Búsquedas recientes en ambas fuentes (para la página de buscar).
CREATE TABLE IF NOT EXISTS alt_searches (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  q          TEXT NOT NULL,
  created_at TEXT NOT NULL,
  summary    TEXT NOT NULL DEFAULT '{}'
);
