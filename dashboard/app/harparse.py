"""Extrae manifiesto y licencia de un HAR guardado desde DevTools.

Chrome/Edge: pestaña Red -> clic derecho -> "Save all as HAR with content".
El panel lee ese fichero y saca:

  - la URL del manifiesto DASH (.mpd) o HLS (.m3u8)
  - la peticion de licencia Widevine (URL, cabeceras y cookies)

Asi no hay que ir copiando campo por campo.
"""

from __future__ import annotations

import base64
import json
import re
from dataclasses import dataclass, field

LICENSE_HINTS = ("license", "widevine", "drm", "acquirelicense", "playready")
PLAYBACK_HINTS = ("playback", "keyrequest", "getkey", "certificate", "cadmium")
BINARY_MIMES = ("application/octet-stream", "application/x-protobuf",
                "application/protobuf", "application/octet-stream; charset=utf-8")
MANIFEST_HINTS = (".mpd", ".m3u8", "manifest")
SKIP_HEADERS = {
    "host", "content-length", "connection", "accept-encoding", "cookie",
    "referer", "origin", "sec-fetch-mode", "sec-fetch-site", "sec-fetch-dest",
    "sec-ch-ua", "sec-ch-ua-mobile", "sec-ch-ua-platform", ":authority",
    ":method", ":path", ":scheme",
}


class HarError(Exception):
    """El HAR no contiene lo necesario."""


@dataclass
class Captura:
    manifest_url: str = ""
    license_url: str = ""
    headers: dict = field(default_factory=dict)
    cookies: str = ""
    licence_headers: dict = field(default_factory=dict)
    total_entries: int = 0
    hosts: list[str] = field(default_factory=list)
    candidates: list[str] = field(default_factory=list)
    media_urls: list[str] = field(default_factory=list)
    service_cert_url: str = ""
    _manifest_score: int = 0
    _license_score: int = 0


def _headers(entry: dict) -> dict:
    out: dict = {}
    for h in (entry.get("request") or {}).get("headers") or []:
        name = (h.get("name") or "").strip()
        value = h.get("value")
        if not name or value is None:
            continue
        if name.lower() in SKIP_HEADERS:
            continue
        if name.startswith(":"):
            continue
        out[name] = value
    return out


def _cookies(entry: dict) -> str:
    for h in (entry.get("request") or {}).get("headers") or []:
        if (h.get("name") or "").lower() == "cookie":
            return h.get("value") or ""
    return ""


def _cookie_list(entry: dict) -> str:
    """Algunos HAR guardan las cookies como lista estructurada."""
    jar = ((entry.get("request") or {}).get("cookies") or [])
    if not jar:
        return ""
    return "; ".join(f"{c.get('name')}={c.get('value')}" for c in jar
                     if c.get("name") and c.get("value") is not None)


MEDIA_EXTS = (".mp4", ".m4s", ".m4v", ".cmfv", ".webm", ".ts")


def _is_media(url: str, entry: dict) -> bool:
    """Pista de video/audio servida como fichero suelto (Amazon lo hace asi)."""
    path = url.split("?", 1)[0].lower()
    if not any(path.endswith(ext) for ext in MEDIA_EXTS):
        return False
    content = (entry.get("response") or {}).get("content") or {}
    size = content.get("size") or 0
    mime = (content.get("mimeType") or "").lower()
    if mime.startswith("text/") or "vtt" in path or "ttml" in path:
        return False
    return size == 0 or size > 200_000


def _is_manifest(url: str, entry: dict) -> bool:
    low = url.lower()
    resp = entry.get("response") or {}
    mime = ((resp.get("content") or {}).get("mimeType") or "").lower()
    if mime in ("application/dash+xml", "application/x-mpegurl", "vnd.apple.mpegurl"):
        return True
    return any(h in low for h in MANIFEST_HINTS)


def _license_score(url: str, entry: dict) -> int:
    """Cuanto mas alto, mas probable que sea la peticion de licencia."""
    low = url.lower()
    if _is_manifest(url, entry):
        return 0

    req = entry.get("request") or {}
    resp = entry.get("response") or {}
    method = (req.get("method") or "GET").upper()
    status = resp.get("status") or 0
    if status and status >= 400:
        return 0
    if method != "POST" and not req.get("postData"):
        return 0

    score = 0
    if "obtain-license" in low:
        score += 6
    if "widevine" in low:
        score += 5
    if "license" in low:
        score += 4
    if any(h in low for h in LICENSE_HINTS):
        score += 2
    if any(h in low for h in PLAYBACK_HINTS):
        score += 1

    content = resp.get("content") or {}
    mime = (content.get("mimeType") or "").lower()
    size = content.get("size") or 0
    if any(m in mime for m in BINARY_MIMES):
        score += 3
    elif req.get("postData") and 0 < size <= 65536:
        score += 1
    return score


def _is_license(url: str, entry: dict) -> bool:
    return _license_score(url, entry) > 0


def _manifest_score(url: str, entry: dict) -> int:
    if not _is_manifest(url, entry):
        return 0
    low = url.lower().split("?", 1)[0]
    if low.endswith(".mpd"):
        return 3
    if low.endswith(".m3u8"):
        return 2
    return 1


def parse(raw: str | bytes) -> Captura:
    if isinstance(raw, bytes):
        try:
            raw = raw.decode("utf-8", "ignore")
        except Exception as exc:  # noqa: BLE001
            raise HarError(f"No se pudo leer el HAR: {exc}") from exc
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise HarError("El archivo no es un HAR valido (JSON).") from exc

    log = (data.get("log") or {}) if isinstance(data, dict) else {}
    entries = log.get("entries") or data.get("entries") or []
    if not entries:
        raise HarError("El HAR no tiene peticiones.")

    cap = Captura(total_entries=len(entries))
    hosts: set[str] = set()

    for entry in entries:
        req = entry.get("request") or {}
        url = (req.get("url") or "").strip()
        if not url:
            continue
        m = re.match(r"https?://([^/]+)", url)
        if m:
            hosts.add(m.group(1))

        mscore = _manifest_score(url, entry)
        if mscore > cap._manifest_score:
            cap._manifest_score = mscore
            cap.manifest_url = url
            cap.headers = _headers(entry)
            cap.cookies = _cookies(entry) or _cookie_list(entry)

        if _is_media(url, entry) and url not in cap.media_urls and len(cap.media_urls) < 6:
            cap.media_urls.append(url)

        lscore = _license_score(url, entry)
        if lscore:
            cap.candidates.append(url)
            if lscore > cap._license_score:
                cap._license_score = lscore
                cap.license_url = url
                cap.licence_headers = _headers(entry)
                cap.cookies = cap.cookies or _cookies(entry) or _cookie_list(entry)

        if "widevine.bin" in url.lower() or "playback-certs" in url.lower():
            cap.service_cert_url = url

    cap.hosts = sorted(hosts)[:8]

    if not cap.manifest_url and not cap.license_url:
        vistos = ", ".join(cap.candidates[:3]) or ", ".join(cap.hosts[:4])
        raise HarError(
            "No he encontrado ni manifiesto ni licencia. Reproduce el capitulo "
            f"antes de guardar el HAR (peticiones vistas: {vistos})."
        )
    return cap


def tidy_headers(headers: dict) -> dict:
    """Quita cabeceras que no aportan o rompen la peticion repetida."""
    out = {}
    for k, v in (headers or {}).items():
        low = k.lower()
        if low in ("content-type", "content-length", "accept-encoding", "te"):
            continue
        out[k] = v
    return out
