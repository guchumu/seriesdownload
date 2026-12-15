"""Año y nota de películas para Novedades, cacheados en la tabla `ratings`.

Fuentes (sin clave):
  1. IMDb suggestion (`v3.sg.media-imdb.com`): busca el título (también títulos en
     español) y da id + año.
  2. IMDb GraphQL público: nota media y votos de ese id.
Opcional: con `TMDB_API_KEY` (entorno o ajuste `tmdb_api_key`) se usa TMDB si IMDb
no encuentra nada. FilmAffinity bloquea peticiones automáticas (403), por eso no se usa.
"""

from __future__ import annotations

import os
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote

import httpx

from . import applog, db
from .novedades import _norm

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
      "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36")
TIMEOUT = httpx.Timeout(8.0, connect=4.0)
TTL_OK = 14 * 86400      # con nota: dos semanas
TTL_MISS = 2 * 86400     # sin resultado: se reintenta a los dos días
MAX_TITLES = 60
IMDB_SUGGEST = "https://v3.sg.media-imdb.com/suggestion/x/{q}.json"
IMDB_GQL = "https://caching.graphql.imdb.com/"
TIPOS_PELI = ("movie", "tvMovie", "video")


def _clave(titulo: str) -> str:
    return _norm(titulo)


def cached(titles: list[str]) -> dict[str, dict]:
    """Lo que ya hay en caché (vigente o no) para esos títulos, por título original."""
    claves = {_clave(t): t for t in titles if t}
    if not claves:
        return {}
    marks = ",".join("?" for _ in claves)
    rows = db.q(f"SELECT * FROM ratings WHERE key IN ({marks})", list(claves))
    return {claves[r["key"]]: _public(r) for r in rows if r["key"] in claves}


def _public(row: dict) -> dict:
    return {"year": row.get("year") or "", "rating": row.get("rating"),
            "votes": row.get("votes") or 0, "source": row.get("source") or "",
            "url": row.get("url") or "", "found": bool(row.get("source"))}


def _vigente(row: dict | None) -> bool:
    if not row:
        return False
    ttl = TTL_OK if row.get("rating") is not None else TTL_MISS
    return time.time() - float(row.get("fetched_at") or 0) < ttl


def _imdb(client: httpx.Client, titulo: str) -> dict | None:
    r = client.get(IMDB_SUGGEST.format(q=quote(titulo.lower()[:60])))
    if r.status_code >= 400:
        return None
    hits = [h for h in (r.json().get("d") or []) if str(h.get("id", "")).startswith("tt")]
    pelis = [h for h in hits if h.get("qid") in TIPOS_PELI]
    objetivo = _clave(titulo)
    # Mejor el que casa exacto por título; si no, la primera película de la lista.
    hit = next((h for h in pelis if _clave(h.get("l") or "") == objetivo), None) or \
        (pelis[0] if pelis else None)
    if not hit:
        return None
    tid = hit["id"]
    out = {"year": str(hit.get("y") or ""), "rating": None, "votes": 0, "source": "IMDb",
           "url": f"https://www.imdb.com/title/{tid}/", "title": hit.get("l") or titulo}
    try:
        g = client.post(
            IMDB_GQL,
            json={"query": '{ title(id:"%s"){ ratingsSummary{ aggregateRating voteCount }'
                           ' releaseYear{ year } } }' % tid},
            headers={"Origin": "https://www.imdb.com", "Referer": "https://www.imdb.com/",
                     "x-imdb-client-name": "imdb-web-next", "Content-Type": "application/json"},
        )
        data = ((g.json().get("data") or {}).get("title") or {}) if g.status_code < 400 else {}
        resumen = data.get("ratingsSummary") or {}
        if resumen.get("aggregateRating") is not None:
            out["rating"] = float(resumen["aggregateRating"])
            out["votes"] = int(resumen.get("voteCount") or 0)
        if not out["year"] and (data.get("releaseYear") or {}).get("year"):
            out["year"] = str(data["releaseYear"]["year"])
    except (httpx.HTTPError, ValueError, TypeError):
        pass
    return out


def _tmdb_key() -> str:
    return (os.environ.get("TMDB_API_KEY") or db.settings().get("tmdb_api_key") or "").strip()


def _tmdb(client: httpx.Client, titulo: str, key: str) -> dict | None:
    r = client.get("https://api.themoviedb.org/3/search/movie",
                   params={"api_key": key, "query": titulo, "language": "es-ES"})
    if r.status_code >= 400:
        return None
    res = r.json().get("results") or []
    if not res:
        return None
    hit = res[0]
    return {"year": (hit.get("release_date") or "")[:4],
            "rating": float(hit["vote_average"]) if hit.get("vote_count") else None,
            "votes": int(hit.get("vote_count") or 0), "source": "TMDB",
            "url": f"https://www.themoviedb.org/movie/{hit.get('id')}",
            "title": hit.get("title") or titulo}


def _buscar(titulo: str) -> dict:
    datos: dict | None = None
    try:
        with httpx.Client(timeout=TIMEOUT, headers={"User-Agent": UA},
                          follow_redirects=True) as client:
            try:
                datos = _imdb(client, titulo)
            except (httpx.HTTPError, ValueError):
                datos = None
            key = _tmdb_key()
            if key and (not datos or datos.get("rating") is None):
                try:
                    datos = _tmdb(client, titulo, key) or datos
                except (httpx.HTTPError, ValueError):
                    pass
    except Exception as exc:  # noqa: BLE001 - una nota nunca debe romper la página
        applog.log("warn", f"Notas: {titulo}: {type(exc).__name__}: {exc}")
    datos = datos or {}
    db.x("INSERT INTO ratings(key,title,year,rating,votes,source,url,fetched_at)"
         " VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(key) DO UPDATE SET title=excluded.title,"
         " year=excluded.year, rating=excluded.rating, votes=excluded.votes,"
         " source=excluded.source, url=excluded.url, fetched_at=excluded.fetched_at",
         (_clave(titulo), datos.get("title") or titulo, datos.get("year") or "",
          datos.get("rating"), datos.get("votes") or 0, datos.get("source") or "",
          datos.get("url") or "", time.time()))
    return _public(datos)


def lookup(titles: list[str]) -> dict[str, dict]:
    """Año y nota de cada título: caché vigente al momento, el resto en paralelo."""
    titles = [t for t in dict.fromkeys(t.strip() for t in titles if t and t.strip())][:MAX_TITLES]
    if not titles:
        return {}
    marks = ",".join("?" for _ in titles)
    filas = {r["key"]: r for r in db.q(f"SELECT * FROM ratings WHERE key IN ({marks})",
                                       [_clave(t) for t in titles])}
    out: dict[str, dict] = {}
    faltan: list[str] = []
    for t in titles:
        fila = filas.get(_clave(t))
        if _vigente(fila):
            out[t] = _public(fila)
        else:
            faltan.append(t)
    if faltan:
        with ThreadPoolExecutor(max_workers=6) as pool:
            for t, datos in zip(faltan, pool.map(_buscar, faltan)):
                out[t] = datos
    return out
