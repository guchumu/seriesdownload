"""Cliente de la API oficial de HispaShare (eD2k) para el camino alternativo.

HispaShare expone una API JSON en ``https://api.hispashare.org`` con
autenticación ``Authorization: Bearer <token>``.  El token se obtiene en
https://www.hispashare.org/token/ y NUNCA debe escribirse en el código ni en
los logs.  Este módulo lo resuelve, por orden, de:

1. el argumento ``token`` del constructor,
2. la variable de entorno ``HISPASHARE_TOKEN``,
3. ``dashboard/data/hispa_token.txt`` (gitignored) o el ``token_file`` indicado.

El límite publicado es de 250 peticiones/hora.  La API devuelve las cabeceras
``RateLimit-Limit`` y ``RateLimit-Remaining``; cuando se agota responde 429 con
``Retry-After``.  El cliente guarda el último estado en ``last_rate_limit`` y
``last_status``.

Notas de normalización:

* Un ``Release`` por cada enlace eD2k (no por versión).  ``release_key`` es el
  hash eD2k (32 hex, en mayúsculas tal y como viene en el enlace); si el enlace
  no trae hash se usa ``sha1(enlace)``.
* ``meta["version_index"]`` es el índice de la versión de la ficha (el bloque
  de ``releases[]``) de la que salió el enlace.  Al deduplicar por
  ``release_key`` se conserva la primera aparición (la versión más reciente de
  la ficha).
* ``meta["type"]`` es el tipo normalizado (``Item.kind``) y
  ``meta["source_type"]`` el ``type`` original de la API; para los tipos
  habituales (series, movie, documentary, music) coinciden.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import os
import re
import urllib.parse
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

import httpx

from .models import (
    Item,
    Link,
    Release,
    clean_title,
    hash_ed2k,
    parse_episode,
    parse_quality,
    parse_season,
    parse_size,
    title_key,
    to_iso_utc,
)

API_BASE_URL = "https://api.hispashare.org"
WEB_BASE_URL = "https://www.hispashare.org"
DEFAULT_TOKEN_FILE = (
    Path(__file__).resolve().parents[2] / "data" / "hispa_token.txt"
)
DEFAULT_TIMEOUT = 30.0
USER_AGENT = "SerieDash/1.0 (HispaShare API client)"

__all__ = [
    "API_BASE_URL",
    "WEB_BASE_URL",
    "DEFAULT_TOKEN_FILE",
    "HispashareError",
    "HispashareAuthError",
    "HispashareRateLimit",
    "HispashareClient",
    "resolve_token",
    "base_title",
    "extract_title_season",
    "parse_title",
    "parse_titles",
]


# ---------------------------------------------------------------------------
# Errores
# ---------------------------------------------------------------------------

class HispashareError(Exception):
    """Error al consultar la API de HispaShare.

    ``status`` es el código HTTP si la petición llegó a recibir respuesta; es
    ``None`` en errores de red, timeout o respuestas no válidas.
    """

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class HispashareAuthError(HispashareError):
    """Falta el token o la API lo ha rechazado (HTTP 401/403)."""


class HispashareRateLimit(HispashareError):
    """Se superó el límite de peticiones (HTTP 429)."""

    def __init__(
        self,
        message: str,
        retry_after: int | float | None = None,
        status: int | None = 429,
    ):
        super().__init__(message, status=status)
        self.retry_after = retry_after


# ---------------------------------------------------------------------------
# Token
# ---------------------------------------------------------------------------

_MISSING_TOKEN_MSG = (
    "Falta el token de HispaShare. Guárdalo en dashboard/data/hispa_token.txt "
    "o define la variable de entorno HISPASHARE_TOKEN (se obtiene en "
    "https://www.hispashare.org/token/)."
)


def resolve_token(
    token: str | None = None,
    token_file: str | os.PathLike[str] | None = None,
) -> str:
    """Devuelve el token de HispaShare o lanza ``HispashareAuthError``.

    Precedencia: argumento ``token`` > variable de entorno ``HISPASHARE_TOKEN``
    > fichero ``token_file`` (por defecto ``dashboard/data/hispa_token.txt``).
    Un valor vacío o solo con espacios se considera ausente.  El token no se
    incluye nunca en los mensajes de error.
    """
    if token is not None and str(token).strip():
        return str(token).strip()

    env_token = os.environ.get("HISPASHARE_TOKEN", "")
    if env_token.strip():
        return env_token.strip()

    path = Path(token_file) if token_file is not None else DEFAULT_TOKEN_FILE
    try:
        if path.is_file():
            content = path.read_text(encoding="utf-8").strip()
            if content:
                return content
    except OSError:
        pass

    raise HispashareAuthError(_MISSING_TOKEN_MSG)


# ---------------------------------------------------------------------------
# Normalización de títulos (base_title, temporadas)
# ---------------------------------------------------------------------------

_NUM = r"\d{1,2}"
_SEP = r"(?:\s*(?:[-–—]|a|y|e|,|/|&)\s*)"
_RANGE = rf"{_NUM}(?:{_SEP}{_NUM})*"
_ORDINAL_WORDS = (
    r"primera|segunda|tercera|cuarta|quinta|sexta|s[ée]ptima|octava|novena|"
    r"d[ée]cima|und[ée]cima|duod[ée]cima|d[ée]cimo\s+primera|"
    r"d[ée]cimo\s+segunda"
)
_ORDINAL_MAP = {
    "primera": 1,
    "segunda": 2,
    "tercera": 3,
    "cuarta": 4,
    "quinta": 5,
    "sexta": 6,
    "séptima": 7,
    "septima": 7,
    "octava": 8,
    "novena": 9,
    "décima": 10,
    "decima": 10,
    "undécima": 11,
    "undecima": 11,
    "duodécima": 12,
    "duodecima": 12,
    "décimo primera": 11,
    "decimo primera": 11,
    "décimo segunda": 12,
    "decimo segunda": 12,
}

# Etiqueta de temporada "pura": «Temporada 1», «Temporadas 1-2», «2ª Temporada»,
# «T1», «Primera temporada»…
_SEASON_LABEL = (
    rf"(?:"
    rf"temporadas?\s*(?:{_RANGE}|[úu]nica|completa|final)(?:\s+(?:completa|final))?"
    rf"|{_NUM}\s*[ªº](?:\s*{_SEP}\s*{_NUM}\s*[ªº])?\s*temporada"
    rf"|(?:{_ORDINAL_WORDS})\s+temporada"
    rf"|t\s*{_NUM}(?:\s*[-–—]\s*{_NUM})?"
    rf")"
)

# Etiquetas de paquete que se quitan del título (siempre entre paréntesis o
# corchetes, para no comerse títulos como «La historia completa»).
_PACK_LABEL = (
    rf"(?:"
    rf"{_SEASON_LABEL}"
    rf"|serie\s+completa"
    rf"|miniserie|mini\s*serie"
    rf"|todas\s+las\s+temporadas"
    rf"|temporada\s+completa"
    rf"|colecci[oó]n\s+completa"
    rf"|completa"
    rf")"
)

_PACK_LABEL_RE = re.compile(rf"^{_PACK_LABEL}$", re.I)
_BRACKET_GROUP_RE = re.compile(r"[\(\[]\s*([^()\[\]]+?)\s*[\)\]]")
_TRAILING_GROUP_RE = re.compile(r"\s*[\(\[]\s*([^()\[\]]+?)\s*[\)\]]\s*$")
# Sufijos sin paréntesis: «Wilfred - 2ª Temporada», «Wilfred Temporada 1».  No
# incluimos «completa» suelto para no romper títulos reales.
_TRAILING_DASH_RE = re.compile(rf"\s+[-–—]\s+(?P<label>{_SEASON_LABEL}|serie\s+completa)\s*$", re.I)
_TRAILING_SPACE_RE = re.compile(rf"\s+(?P<label>{_SEASON_LABEL}|serie\s+completa)\s*$", re.I)
_FILENAME_PACK_RE = re.compile(
    r"(?:serie[\s._-]*completa|miniserie|mini[\s._-]*serie|"
    r"temporada[\s._-]*(?:[úu]nica|completa))",
    re.I,
)


def _season_from_label(label: str) -> int | None:
    """Extrae la temporada (la menor si es un rango) de una etiqueta."""
    text = clean_title(label).lower()
    if not text:
        return None

    m = re.search(
        r"temporadas?\s*([0-9]+(?:\s*(?:[-–—]|a|y|e|,|/|&)\s*[0-9]+)*)",
        text,
    )
    if m:
        nums = [int(x) for x in re.findall(r"\d+", m.group(1))]
        if nums:
            return min(nums)

    m = re.search(
        r"(\d{1,2})\s*[ªº](?:\s*(?:[-–—]|y|e)\s*\d{1,2}\s*[ªº])?\s*temporada",
        text,
    )
    if m:
        nums = [int(x) for x in re.findall(r"\d+", m.group(0))]
        if nums:
            return min(nums)

    m = re.search(rf"\b({_ORDINAL_WORDS})\s+temporada\b", text)
    if m:
        return _ORDINAL_MAP.get(clean_title(m.group(1)).lower())

    if re.search(r"temporada\s+[úu]nica", text):
        return 1

    m = re.search(r"(?:^|[\s\-–—:(])t\s*(\d{1,2})\b", text)
    if m:
        return int(m.group(1))
    return None


def extract_title_season(title: str | None) -> int | None:
    """Temporada que indica el título de la ficha, si la hay.

    «Wilfred (2ª Temporada)» → 2; «El instituto (Temporadas 1-2)» → 1 (la
    menor del rango); «Instituto McKinley (Temporada única)» → 1;
    «Cuentos asombrosos (Serie completa)» → ``None``.
    """
    s = clean_title(title)
    if not s:
        return None
    # Primero las etiquetas entre paréntesis/corchetes, de izquierda a derecha.
    for m in _BRACKET_GROUP_RE.finditer(s):
        label = m.group(1)
        if _PACK_LABEL_RE.match(label):
            season = _season_from_label(label)
            if season is not None:
                return season
    return _season_from_label(s)


def _strip_trailing_pack_suffix(text: str) -> str:
    """Quita del final « - 2ª Temporada», « Temporada 1», « - Serie completa»…"""
    s = text
    while True:
        m = _TRAILING_DASH_RE.search(s) or _TRAILING_SPACE_RE.search(s)
        if not m:
            return s
        candidate = s[: m.start()].rstrip(" -–—:·,;/")
        if not candidate:
            return s
        s = candidate


def base_title(title: str | None) -> str:
    """Título sin los sufijos de temporada/paquete de la ficha.

    Ejemplos: «Wilfred (2ª Temporada)» → «Wilfred»; «El instituto
    (Temporadas 1-2)» → «El instituto»; «Cuentos asombrosos (Serie
    completa)» → «Cuentos asombrosos»; «Instituto McKinley (Temporada
    única)» → «Instituto McKinley»; «Apocalipsis en el instituto (High
    school of the Dead) (Temporada única)» → «Apocalipsis en el instituto
    (High school of the Dead)».  Los años y otros paréntesis que forman
    parte del título se conservan.
    """
    original = clean_title(title)
    if not original:
        return ""

    s = original
    # 1) Separar el sufijo de grupos entre paréntesis/corchetes al final.
    suffix: list[tuple[str, str]] = []  # (texto del grupo, etiqueta)
    end = len(s)
    while True:
        m = _TRAILING_GROUP_RE.search(s[:end])
        if not m:
            break
        suffix.append((m.group(0).strip(), m.group(1)))
        end = m.start()
    base = s[:end].rstrip(" -–—:·,;/")
    if not base:
        # El título entero era un grupo tipo «(Temporada 1)»: no lo vaciamos.
        return original

    kept_groups = [
        group_text
        for group_text, label in reversed(suffix)
        if not _PACK_LABEL_RE.match(label)
    ]

    # 2) Sufijos de temporada sin paréntesis al final del título base.
    base = _strip_trailing_pack_suffix(base)

    rebuilt = base
    for group_text in kept_groups:
        rebuilt = f"{rebuilt} {group_text}".strip()
    return clean_title(rebuilt) or original


def _title_pack_hint(title: str) -> bool:
    """¿El título indica temporada/paquete (aunque no dé un número)?"""
    s = clean_title(title)
    if not s:
        return False
    if extract_title_season(s) is not None:
        return True
    for m in _BRACKET_GROUP_RE.finditer(s):
        if _PACK_LABEL_RE.match(m.group(1)):
            return True
    return bool(_TRAILING_DASH_RE.search(s) or _TRAILING_SPACE_RE.search(s))


def _season_from_filename(filename: str) -> int | None:
    """Temporada indicada en el nombre del fichero, si la hay."""
    s = clean_title(filename)
    if not s:
        return None
    # Los nombres de fichero usan puntos/guiones bajos como separadores.
    normalized = re.sub(r"[._-]+", " ", s)
    season = parse_season(normalized)
    if season is not None:
        return season
    return _season_from_label(s)


# ---------------------------------------------------------------------------
# eD2k
# ---------------------------------------------------------------------------

_ED2K_RE = re.compile(
    r"^ed2k://\|file\|(?P<name>.+)\|(?P<size>\d+)\|(?P<hash>[0-9A-Fa-f]{32})\|/?$",
    re.I,
)


def _parse_ed2k(url: str) -> tuple[str, int | None, str]:
    """Devuelve ``(filename decodificado, tamaño, hash)`` de un enlace eD2k.

    Tolera enlaces sin hash (el hash queda vacío) y nombres con ``|``.  Si el
    enlace no es eD2k devuelve el texto como nombre y no falla.
    """
    raw = (url or "").strip()
    if not raw:
        return "", None, ""

    m = _ED2K_RE.match(raw)
    if m:
        name = urllib.parse.unquote(m.group("name"))
        return name, int(m.group("size")), m.group("hash").upper()

    # Camino tolerante: partes desde la derecha, por si falta el hash o el
    # nombre contiene «|».
    hash_value = hash_ed2k(raw)
    parts = raw.split("|")
    if len(parts) >= 3 and parts[0].strip().lower().startswith("ed2k:"):
        end = len(parts)
        while end > 2 and parts[end - 1].strip() in ("", "/"):
            end -= 1
        if end > 2 and re.fullmatch(r"[0-9A-Fa-f]{32}", parts[end - 1].strip()):
            # El hash fiable es el que está a la derecha (junto al tamaño); el
            # de hash_ed2k() puede ser un trozo del nombre si éste lleva «|».
            hash_value = parts[end - 1].strip().upper()
            end -= 1
        size: int | None = None
        if end > 2 and re.fullmatch(r"\d+", parts[end - 1].strip()):
            size = int(parts[end - 1].strip())
            end -= 1
        name = urllib.parse.unquote("|".join(parts[2:end]))
        return name, size, hash_value

    return urllib.parse.unquote(raw), None, hash_value


def _release_key(ed2k: str, hash_value: str) -> str:
    """Hash eD2k si existe; si no, ``sha1(enlace)`` en hexadecimal."""
    if hash_value:
        return hash_value
    return hashlib.sha1(ed2k.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# Utilidades de parseo
# ---------------------------------------------------------------------------

_KIND_MAP = {
    "series": "series",
    "movie": "movie",
    "documentary": "documentary",
    "music": "music",
}

_EP_X_RE = re.compile(r"(?<=\d)\s*[xX×]\s*(?=\d)")


def _normalize_episode_text(text: str) -> str:
    """Normaliza «2X01» → «2x01» para que ``parse_episode`` lo entienda.

    ``models.parse_episode`` solo reconoce la «x» minúscula; algunos ficheros
    de HispaShare usan «2X01» (p. ej. la versión DVDRip de «Salto al
    infinito»).
    """
    return _EP_X_RE.sub("x", text)


def _to_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    text = str(value).strip()
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        try:
            return int(float(text))
        except ValueError:
            return parse_size(text)


def _genre_names(raw_genres: Any) -> list[str]:
    names: list[str] = []
    seen: set[str] = set()
    if not isinstance(raw_genres, (list, tuple)):
        return names
    for genre in raw_genres:
        if isinstance(genre, dict):
            raw_name = genre.get("name")
        else:
            raw_name = genre
        if raw_name is None:
            continue
        name = clean_title(str(raw_name))
        if name and name not in seen:
            seen.add(name)
            names.append(name)
    return names


def _health_is_ok(text: str) -> bool:
    body = (text or "").strip()
    if not body:
        return False
    if body.upper().startswith("OK"):
        return True
    try:
        data = json.loads(body)
    except ValueError:
        return False
    if isinstance(data, dict):
        if data.get("ok") is True:
            return True
        status = str(data.get("status", "")).strip().lower()
        return status in ("ok", "healthy", "up")
    return False


def _parse_retry_after(value: str | None) -> int | float | None:
    """Segundos de ``Retry-After`` (número o fecha HTTP)."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        number = float(text)
        return int(number) if number.is_integer() else number
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(text)
    except (TypeError, ValueError, OverflowError):
        return None
    if when is None:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=dt.timezone.utc)
    seconds = (when - dt.datetime.now(dt.timezone.utc)).total_seconds()
    return max(0, int(math.ceil(seconds)))


# ---------------------------------------------------------------------------
# Parseo de fichas
# ---------------------------------------------------------------------------

def parse_title(payload: dict[str, Any]) -> Item:
    """Convierte una ficha (``Title``) de la API en un ``Item``.

    Es una función pura: no hace red ni toca el token.  Deduplica los
    ``Release`` por ``release_key`` conservando la primera aparición.
    """
    if not isinstance(payload, dict):
        raise TypeError("parse_title espera un dict con la ficha de HispaShare")

    raw_id = payload.get("id")
    external_id = "" if raw_id is None else str(raw_id)
    item_url = f"{WEB_BASE_URL}/?view=title&id={external_id}"

    raw_title = clean_title(payload.get("title"))
    original_title = clean_title(payload.get("original_title"))
    if not raw_title:
        raw_title = original_title
    if original_title and title_key(original_title) != title_key(raw_title):
        item_original_title: str | None = original_title
    else:
        item_original_title = None
    item_base_title = base_title(raw_title)

    raw_type = str(payload.get("type") or "").strip().lower()
    item_kind = _KIND_MAP.get(raw_type, "other")

    cover = payload.get("cover")
    poster = clean_title(str(cover)) if cover else None
    synopsis_raw = payload.get("synopsis")
    synopsis = clean_title(str(synopsis_raw)) if synopsis_raw else None

    raw_releases = payload.get("releases")
    if not isinstance(raw_releases, list):
        raw_releases = []

    title_season = extract_title_season(raw_title)
    title_pack_hint = _title_pack_hint(raw_title)
    imdb_id = str(payload.get("imdb_id") or "").strip() or None

    releases: list[Release] = []
    for version_index, raw_release in enumerate(raw_releases):
        if not isinstance(raw_release, dict):
            continue

        release_info = raw_release.get("release_info")
        release_info = str(release_info).strip() if release_info else None
        fmt = raw_release.get("format")
        fmt = str(fmt).strip() if fmt else None
        codec_video = raw_release.get("codec_video")
        codec_video = str(codec_video).strip() if codec_video else None
        codec_audio = raw_release.get("codec_audio")
        codec_audio = str(codec_audio).strip() if codec_audio else None
        languages = raw_release.get("language")
        if isinstance(languages, (list, tuple)):
            language_list = [str(x) for x in languages if x is not None]
        elif languages:
            language_list = [str(languages)]
        else:
            language_list = []
        release_date = raw_release.get("date") or None
        release_added_at = to_iso_utc(release_date)
        release_size = _to_int(raw_release.get("size"))

        raw_elinks = raw_release.get("elinks")
        if isinstance(raw_elinks, str):
            raw_elinks = [raw_elinks]
        if not isinstance(raw_elinks, list):
            raw_elinks = []

        for raw_elink in raw_elinks:
            if not isinstance(raw_elink, str):
                continue
            ed2k = raw_elink.strip()
            if not ed2k:
                continue

            filename, link_size, ed2k_hash = _parse_ed2k(ed2k)
            release_name = filename or release_info or "archivo"
            size_bytes = link_size if link_size is not None else release_size

            ep_season, episode = parse_episode(_normalize_episode_text(filename))
            name_season = _season_from_filename(filename)
            if ep_season is not None:
                season = ep_season
            elif name_season is not None:
                season = name_season
            else:
                season = title_season

            filename_pack_hint = (
                name_season is not None or bool(_FILENAME_PACK_RE.search(filename))
            )
            if episode is not None:
                release_kind = "episode"
            elif (
                season is not None
                or title_pack_hint
                or filename_pack_hint
            ):
                release_kind = "season_pack"
            elif item_kind == "movie":
                release_kind = "movie"
            else:
                release_kind = "other"

            quality = parse_quality(f"{release_info or ''} {filename}".strip())
            release_key = _release_key(ed2k, ed2k_hash)
            meta: dict[str, Any] = {
                "release_info": release_info,
                "format": fmt,
                "codec_video": codec_video,
                "codec_audio": codec_audio,
                "language": language_list,
                "imdb_id": imdb_id,
                "type": item_kind,
                "version_index": version_index,
                "release_date": release_date,
                "source_type": raw_type or None,
            }
            releases.append(
                Release(
                    source="hispashare",
                    release_key=release_key,
                    title=raw_title,
                    release_name=release_name,
                    kind=release_kind,
                    season=season,
                    episode=episode,
                    quality=quality,
                    size_bytes=size_bytes,
                    added_at=release_added_at,
                    url=item_url,
                    links=[
                        Link(
                            type="ed2k",
                            url=ed2k,
                            filename=release_name,
                            size=size_bytes,
                        )
                    ],
                    meta=meta,
                )
            )

    item = Item(
        source="hispashare",
        external_id=external_id,
        kind=item_kind,
        title=raw_title,
        base_title=item_base_title,
        url=item_url,
        original_title=item_original_title,
        year=_to_int(payload.get("production_year")),
        poster=poster,
        synopsis=synopsis,
        genres=_genre_names(payload.get("genres")),
        added_at=to_iso_utc(payload.get("updated_at")),
        releases=releases,
        raw=payload,
    )
    item.dedupe_releases()
    return item


def parse_titles(body: Any) -> list[Item]:
    """Convierte una respuesta de ``/titles`` en una lista de ``Item``.

    Acepta ``{"data": [Title, ...]}``, ``{"data": Title}`` (algunas respuestas
    de IMDb traen un único objeto) y, por tolerancia, una lista directa o una
    ficha suelta.  Las entradas que no sean diccionarios se ignoran.
    """
    if isinstance(body, list):
        raw_titles = body
    elif isinstance(body, dict):
        if "data" in body:
            data = body.get("data")
            if isinstance(data, list):
                raw_titles = data
            elif isinstance(data, dict):
                raw_titles = [data]
            else:
                raw_titles = []
        elif "id" in body:
            raw_titles = [body]
        else:
            raw_titles = []
    else:
        raw_titles = []

    items: list[Item] = []
    for payload in raw_titles:
        if isinstance(payload, dict):
            items.append(parse_title(payload))
    return items


# ---------------------------------------------------------------------------
# Cliente HTTP
# ---------------------------------------------------------------------------

class HispashareClient:
    """Cliente asíncrono de la API de HispaShare.

    Uso::

        async with HispashareClient() as client:   # token de env/fichero
            items = await client.fetch_new(pages=2)

    El cliente no imprime ni registra el token.  Se puede pasar un
    ``httpx.AsyncBaseTransport`` (p. ej. ``httpx.MockTransport``) para pruebas.
    """

    def __init__(
        self,
        token: str | None = None,
        base_url: str = API_BASE_URL,
        timeout: float = DEFAULT_TIMEOUT,
        token_file: str | os.PathLike[str] | None = None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self._token = resolve_token(token=token, token_file=token_file)
        self.base_url = str(base_url or API_BASE_URL).rstrip("/")
        self.timeout = timeout
        self._transport = transport
        self._client: httpx.AsyncClient | None = None
        self.last_rate_limit: dict[str, int | None] = {
            "limit": None,
            "remaining": None,
        }
        self.last_status: int | None = None

    # -- ciclo de vida ------------------------------------------------------

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._token}",
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        }

    def _ensure_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                headers=self._headers(),
                timeout=self.timeout,
                transport=self._transport,
                follow_redirects=False,
            )
        return self._client

    async def close(self) -> None:
        """Cierra el cliente HTTP subyacente (idempotente)."""
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()

    async def aclose(self) -> None:
        await self.close()

    async def __aenter__(self) -> "HispashareClient":
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self.close()

    def __repr__(self) -> str:
        # Nunca incluir el token.
        return f"HispashareClient(base_url={self.base_url!r}, timeout={self.timeout!r})"

    # -- HTTP ---------------------------------------------------------------

    def _sanitize(self, text: str) -> str:
        if self._token:
            text = text.replace(self._token, "***")
        return text

    def _error_detail(self, response: httpx.Response) -> str:
        detail = ""
        try:
            data = response.json()
        except (ValueError, json.JSONDecodeError):
            data = None
        if isinstance(data, dict):
            for key in ("error", "detail", "message"):
                value = data.get(key)
                if isinstance(value, str) and value.strip():
                    detail = value.strip()
                    break
                if isinstance(value, (dict, list)):
                    detail = json.dumps(value, ensure_ascii=False)
                    break
        if not detail:
            detail = clean_title(response.text or "")
        return self._sanitize(detail)[:200]

    def _update_rate_limit(self, response: httpx.Response) -> None:
        for key, header_names in (
            ("limit", ("RateLimit-Limit", "X-RateLimit-Limit")),
            ("remaining", ("RateLimit-Remaining", "X-RateLimit-Remaining")),
        ):
            for header in header_names:
                value = response.headers.get(header)
                if value is None:
                    continue
                try:
                    self.last_rate_limit[key] = int(str(value).strip())
                except (TypeError, ValueError):
                    pass
                break

    async def _request(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
    ) -> httpx.Response:
        client = self._ensure_client()
        self.last_status = None
        url = f"{self.base_url}{path}"
        try:
            response = await client.request(method, url, params=params)
        except httpx.TimeoutException as exc:
            raise HispashareError(
                "Tiempo de espera agotado al consultar HispaShare "
                f"(timeout de {self.timeout} s). Inténtalo de nuevo más tarde."
            ) from exc
        except httpx.RequestError as exc:
            detail = self._sanitize(str(exc) or exc.__class__.__name__)[:200]
            raise HispashareError(
                f"No se pudo conectar con HispaShare: {detail}. "
                "Comprueba la conexión a internet."
            ) from exc

        self.last_status = response.status_code
        self._update_rate_limit(response)
        status = response.status_code

        if status in (401, 403):
            detail = self._error_detail(response)
            suffix = f" Detalle: {detail}." if detail else ""
            raise HispashareAuthError(
                "HispaShare rechazó el token o el acceso "
                f"(HTTP {status}). Comprueba que el token de HispaShare es "
                f"válido y no ha caducado.{suffix}",
                status=status,
            )
        if status == 429:
            retry_after = _parse_retry_after(response.headers.get("Retry-After"))
            if retry_after is not None:
                message = (
                    "Se alcanzó el límite de peticiones de HispaShare "
                    f"(HTTP 429). Reintenta en {retry_after} s."
                )
            else:
                message = (
                    "Se alcanzó el límite de peticiones de HispaShare "
                    "(HTTP 429). Reintenta más tarde."
                )
            raise HispashareRateLimit(message, retry_after=retry_after, status=429)
        if status == 404:
            detail = self._error_detail(response)
            suffix = f" Detalle: {detail}." if detail else ""
            raise HispashareError(
                f"HispaShare no encontró el recurso solicitado (HTTP 404).{suffix}",
                status=status,
            )
        if status >= 500:
            detail = self._error_detail(response)
            suffix = f" Detalle: {detail}." if detail else ""
            raise HispashareError(
                f"HispaShare falló en el servidor (HTTP {status}). "
                f"Inténtalo de nuevo más tarde.{suffix}",
                status=status,
            )
        if status >= 400:
            detail = self._error_detail(response)
            suffix = f" Detalle: {detail}." if detail else ""
            raise HispashareError(
                f"HispaShare rechazó la petición (HTTP {status}).{suffix}",
                status=status,
            )
        if status >= 300:
            detail = self._error_detail(response)
            suffix = f" Detalle: {detail}." if detail else ""
            raise HispashareError(
                f"HispaShare respondió con una redirección inesperada "
                f"(HTTP {status}).{suffix}",
                status=status,
            )
        return response

    async def _get_json(
        self,
        path: str,
        params: dict[str, Any] | None = None,
    ) -> Any:
        response = await self._request("GET", path, params=params)
        try:
            data = response.json()
        except (ValueError, json.JSONDecodeError) as exc:
            raise HispashareError(
                "Respuesta no válida de HispaShare "
                f"(HTTP {response.status_code}): no es JSON.",
                status=response.status_code,
            ) from exc
        if not isinstance(data, (dict, list)):
            raise HispashareError(
                "Respuesta no válida de HispaShare: se esperaba un objeto JSON.",
                status=response.status_code,
            )
        return data

    # -- consultas ----------------------------------------------------------

    async def _fetch_pages(
        self,
        params: dict[str, Any],
        pages: int,
    ) -> list[Item]:
        try:
            max_pages = int(pages)
        except (TypeError, ValueError):
            max_pages = 1
        if max_pages <= 0:
            return []

        items: list[Item] = []
        seen_ids: set[str] = set()
        cursor: str | None = None

        for _ in range(max_pages):
            page_params = dict(params)
            if cursor:
                page_params["cursor"] = cursor
            body = await self._get_json("/titles", page_params)
            for item in parse_titles(body):
                if item.external_id:
                    if item.external_id in seen_ids:
                        continue
                    seen_ids.add(item.external_id)
                items.append(item)
            if not isinstance(body, dict):
                break
            has_more = bool(body.get("has_more"))
            next_cursor = body.get("next_cursor")
            cursor = str(next_cursor) if next_cursor else None
            if not has_more or not cursor:
                break
        return items

    async def fetch_new(self, pages: int = 1) -> list[Item]:
        """Novedades: ``/titles`` ordenado por ``updated_at`` descendente.

        ``pages`` es el número máximo de páginas de 20 títulos a recorrer; se
        para antes si la API indica ``has_more = false``.  Los títulos
        repetidos entre páginas se devuelven una sola vez.
        """
        return await self._fetch_pages(
            {"sort_by": "updated_at", "sort_order": "desc"},
            pages,
        )

    async def search(
        self,
        query: str = "",
        pages: int = 1,
        *,
        q: str | None = None,
    ) -> list[Item]:
        """Busca títulos por texto (``q``) ordenados por actualización.

        Acepta tanto ``search("wilfred")`` como ``search(q="wilfred")``.  Una
        consulta vacía devuelve ``[]`` sin hacer peticiones.
        """
        if not query and q is not None:
            query = q
        text = str(query).strip() if query is not None else ""
        if not text:
            return []
        return await self._fetch_pages(
            {"q": text, "sort_by": "updated_at", "sort_order": "desc"},
            pages,
        )

    async def fetch_by_imdb(self, imdb_id: str) -> list[Item]:
        """Fichas de un IMDb id (``tt1234567``), p. ej. todas las temporadas.

        Acepta también la URL de IMDb o solo los dígitos.  Si el id no es
        válido devuelve ``[]`` sin hacer peticiones.
        """
        raw = str(imdb_id or "").strip()
        if not raw:
            return []
        m = re.search(r"tt\s*(\d+)", raw, re.I)
        if m:
            imdb = f"tt{m.group(1)}"
        elif raw.isdigit():
            imdb = f"tt{raw}"
        else:
            return []
        body = await self._get_json(f"/titles/imdb/{imdb}")
        return parse_titles(body)

    async def check(self) -> dict[str, Any]:
        """Comprueba que la API responde, el token vale y las cuotas.

        Hace ``GET /health`` y una llamada mínima a ``/titles``.  Devuelve
        ``{"ok": True, "status": <HTTP de /titles>, "rate_limit": {...}, ...}``.
        Lanza ``HispashareAuthError``, ``HispashareRateLimit`` o
        ``HispashareError`` si algo falla.
        """
        health_response = await self._request("GET", "/health")
        health_text = (health_response.text or "").strip()
        health_status = health_response.status_code
        if not _health_is_ok(health_text):
            raise HispashareError(
                "HispaShare /health no respondió OK "
                f"(HTTP {health_status}): {self._sanitize(health_text)[:120]}",
                status=health_status,
            )

        body = await self._get_json(
            "/titles",
            {"sort_by": "updated_at", "sort_order": "desc"},
        )
        titles = parse_titles(body)
        return {
            "ok": True,
            "status": self.last_status or 200,
            "health": health_text,
            "health_status": health_status,
            "titles": len(titles),
            "rate_limit": dict(self.last_rate_limit),
        }


# Alias de clase por comodidad para quien prefiera llamarlos desde el cliente.
HispashareClient.parse_title = staticmethod(parse_title)  # type: ignore[attr-defined]
HispashareClient.parse_titles = staticmethod(parse_titles)  # type: ignore[attr-defined]
