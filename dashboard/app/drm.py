"""Soporte Widevine (CDM L3) para contenido DASH/CENC.

Flujo:
  1. Cargar el dispositivo (.wvd o pareja client_id.bin + private_key.pem).
  2. Descargar el manifiesto .mpd y extraer el PSSH (o la default_KID).
  3. Pedir el challenge al servidor de licencias con las cabeceras/cookies.
  4. Obtener las claves (KID -> KEY) con pywidevine.

Las claves se devuelven en el formato que espera ffmpeg/mp4decrypt.
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import re
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

import httpx

from pywidevine.cdm import Cdm
from pywidevine.device import Device, DeviceTypes
from pywidevine.license_protocol_pb2 import ClientIdentification, DrmCertificate, SignedDrmCertificate
from pywidevine.pssh import PSSH

WIDEVINE_SYSTEM_ID = uuid.UUID("edef8ba9-79d6-4ace-a3c8-27dcd51d21ed")


class DrmError(Exception):
    """Error esperable del flujo DRM (se muestra en la UI)."""


# --------------------------------------------------------------------------
# Dispositivo (CDM)
# --------------------------------------------------------------------------
def cdm_dir() -> Path:
    raw = os.environ.get("CDM_DIR")
    if raw:
        return Path(raw)
    # cdms/ en la raíz del proyecto (hermano de dashboard/)
    here = Path(__file__).resolve()
    for parent in (here.parent.parent.parent, here.parent.parent):
        cand = parent / "cdms"
        if cand.is_dir():
            return cand
    return Path("/data/cdms")


def load_device(directory: Path | None = None) -> Device:
    """Carga el CDM: primero device.wvd, si no la pareja client_id.bin + private_key.pem."""
    base = directory or cdm_dir()
    wvd = base / "device.wvd"
    if wvd.is_file():
        try:
            return Device.load(wvd)
        except Exception as exc:  # noqa: BLE001
            raise DrmError(f"device.wvd no es valido: {exc}") from exc

    cid_path = base / "client_id.bin"
    key_path = base / "private_key.pem"
    if not cid_path.is_file() or not key_path.is_file():
        raise DrmError(
            f"No hay CDM en {base}. Coloca device.wvd o client_id.bin + private_key.pem."
        )

    client_id = cid_path.read_bytes()
    private_key = key_path.read_bytes()
    level = int(os.environ.get("CDM_SECURITY_LEVEL", "3") or 3)
    # El tipo real se deduce del certificado; Android es lo habitual en L3.
    try:
        cid = ClientIdentification()
        cid.ParseFromString(client_id)
        signed = SignedDrmCertificate()
        signed.ParseFromString(cid.token)
        cert = DrmCertificate()
        cert.ParseFromString(signed.drm_certificate)
        kind = DeviceTypes.ANDROID if cert.type == DrmCertificate.ANDROID else DeviceTypes.CHROME
    except Exception:  # noqa: BLE001
        kind = DeviceTypes.ANDROID
    try:
        return Device(type_=kind, security_level=level, flags=None,
                      private_key=private_key, client_id=client_id)
    except Exception as exc:  # noqa: BLE001
        raise DrmError(f"La pareja CDM no es valida: {exc}") from exc


# --------------------------------------------------------------------------
# Manifiesto / PSSH
# --------------------------------------------------------------------------
_PSSH_RE = re.compile(
    r'<cenc:pssh[^>]*>\s*([A-Za-z0-9+/=\s]+?)\s*</cenc:pssh>', re.I | re.S
)
_KID_ATTR_RE = re.compile(r'cenc:default_KID\s*=\s*"([^"]+)"', re.I)
_KID_ELEM_RE = re.compile(r"<cenc:default_KID>\s*([^<\s]+)\s*</cenc:default_KID>", re.I)


def _b64(data: str) -> bytes:
    return base64.b64decode("".join(data.split()))


def pssh_from_mpd(text: str) -> PSSH:
    """Saca el PSSH del MPD; si solo hay default_KID, lo construye."""
    m = _PSSH_RE.search(text)
    if m:
        try:
            return PSSH(_b64(m.group(1)))
        except (binascii.Error, ValueError) as exc:
            raise DrmError(f"El PSSH del manifiesto esta corrupto: {exc}") from exc

    kids: list[uuid.UUID] = []
    for raw in _KID_ATTR_RE.findall(text) + _KID_ELEM_RE.findall(text):
        val = raw.strip().lower()
        if val.startswith("urn:uuid:"):
            val = val[9:]
        try:
            kids.append(uuid.UUID(val))
        except ValueError:
            continue
    if not kids:
        raise DrmError("El manifiesto no trae PSSH ni default_KID: no parece un MPD CENC.")
    return PSSH.new(system_id=WIDEVINE_SYSTEM_ID, key_ids=kids)


def pssh_from_mp4(data: bytes, offset: int = 0) -> PSSH:
    """Saca el box pssh de un MP4/fMP4 (moov o moof) o lo construye desde tenc.

    Busca la caja `pssh` completa (size + 'pssh' + payload) porque pywidevine la
    acepta tal cual.
    """
    if not data:
        raise DrmError("El archivo esta vacio.")

    # Un mismo MP4 puede traer varios pssh (PlayReady, Widevine...). Se recogen
    # todos y se prefiere el de Widevine, que es el que entiende el CDM.
    candidatos: list[bytes] = []
    idx = 0
    while True:
        pos = data.find(b"pssh", idx)
        if pos < 0:
            break
        start = pos - 4
        if start >= 0:
            size = int.from_bytes(data[start:start + 4], "big")
            if 24 <= size <= 8192 and start + size <= len(data):
                box = data[start:start + size]
                candidatos.append(box)
        idx = pos + 4

    widevine = WIDEVINE_SYSTEM_ID.bytes
    # systemID vive en los bytes 12..28 de la caja (size 4 + type 4 + ver/flags 4)
    for box in candidatos:
        if len(box) >= 28 and box[12:28] == widevine:
            try:
                return PSSH(box)
            except Exception:  # noqa: BLE001
                continue
    for box in candidatos:
        try:
            return PSSH(box)
        except Exception:  # noqa: BLE001
            continue

    # Sin caja pssh: usar la default_KID de la caja tenc.
    kid = _kid_from_tenc(data)
    if kid:
        return PSSH.new(system_id=WIDEVINE_SYSTEM_ID, key_ids=[kid])
    raise DrmError("El MP4 no trae PSSH ni default_KID; no parece CENC.")


def _kid_from_tenc(data: bytes) -> uuid.UUID | None:
    """La caja tenc guarda el KID por defecto (version 0: offset 12..28)."""
    pos = data.find(b"tenc")
    if pos < 0 or pos + 12 + 16 > len(data):
        return None
    version = data[pos + 4]
    if version == 0:
        raw = data[pos + 12:pos + 28]
    else:
        raw = data[pos + 18:pos + 34]
    if len(raw) != 16 or raw == b"\x00" * 16:
        return None
    return uuid.UUID(bytes=raw)


def pssh_from_string(value: str) -> PSSH:
    """Acepta un PSSH en base64 o en hexadecimal."""
    raw = value.strip()
    if not raw:
        raise DrmError("PSSH vacio.")
    if raw.lower().startswith("0x"):
        raw = raw[2:]
    try:
        if re.fullmatch(r"[0-9a-fA-F]+", raw) and len(raw) % 2 == 0:
            return PSSH(bytes.fromhex(raw))
        return PSSH(_b64(raw))
    except Exception as exc:  # noqa: BLE001
        raise DrmError(f"PSSH no valido: {exc}") from exc


# --------------------------------------------------------------------------
# Peticion
# --------------------------------------------------------------------------
@dataclass
class LicenseKeys:
    keys: list[tuple[str, str]]      # [(kid_hex, key_hex)]
    pssh: str                        # base64, informativo

    def ffmpeg_args(self) -> list[str]:
        """ffmpeg solo acepta la clave en hex (no admite kid:key)."""
        out: list[str] = []
        for _kid, key in self.keys:
            out += ["-decryption_key", key]
        return out

    def as_text(self) -> str:
        return "\n".join(f"{kid}:{key}" for kid, key in self.keys)


def _headers(raw: dict | None, cookies: str | None) -> dict:
    headers = {str(k): str(v) for k, v in (raw or {}).items()}
    if cookies:
        headers.setdefault("Cookie", cookies)
    headers.setdefault("User-Agent", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                                       "AppleWebKit/537.36 (KHTML, like Gecko) "
                                       "Chrome/126.0 Safari/537.36")
    return headers


def get_keys(
    *,
    license_url: str,
    pssh: PSSH,
    headers: dict | None = None,
    cookies: str | None = None,
    service_certificate: bytes | None = None,
    timeout: float = 30.0,
) -> LicenseKeys:
    """Hace el intercambio challenge/licencia y devuelve las claves."""
    if not license_url:
        raise DrmError("Falta la URL del servidor de licencias.")

    device = load_device()
    cdm = Cdm.from_device(device)
    session = cdm.open()
    try:
        if service_certificate:
            cdm.set_service_certificate(session, service_certificate)
        challenge = cdm.get_license_challenge(session, pssh)

        req_headers = _headers(headers, cookies)
        req_headers.setdefault("Content-Type", "application/octet-stream")
        try:
            with httpx.Client(timeout=timeout, follow_redirects=True) as client:
                resp = client.post(license_url, content=challenge, headers=req_headers)
        except httpx.HTTPError as exc:
            raise DrmError(f"No se pudo contactar con el servidor de licencias: {exc}") from exc

        if resp.status_code >= 400:
            snippet = resp.text[:300].replace("\n", " ")
            raise DrmError(
                f"El servidor de licencias respondio {resp.status_code}. "
                f"Cookies caducadas, IP distinta o cabeceras incompletas. {snippet}"
            )
        if not resp.content:
            raise DrmError("El servidor de licencias devolvio una respuesta vacia.")

        cdm.parse_license(session, resp.content)
        out: list[tuple[str, str]] = []
        for key in cdm.get_keys(session):
            if key.type != "CONTENT":
                continue
            out.append((key.kid.hex, key.key.hex()))
        if not out:
            raise DrmError("La licencia no contenia claves de contenido.")
        return LicenseKeys(keys=out, pssh=_b64_txt(pssh.dumps()))
    finally:
        try:
            cdm.close(session)
        except Exception:  # noqa: BLE001
            pass


def _b64_txt(data: bytes | str) -> str:
    if isinstance(data, str):
        return data
    return base64.b64encode(data).decode()


def fetch_service_certificate(url: str, headers: dict | None = None,
                              cookies: str | None = None,
                              timeout: float = 30.0) -> bytes:
    """Descarga el certificado de servicio (p.ej. playback-certs/widevine.bin)."""
    if not url:
        return b""
    try:
        with httpx.Client(timeout=timeout, follow_redirects=True) as client:
            resp = client.get(url, headers=_headers(headers, cookies))
    except httpx.HTTPError as exc:
        raise DrmError(f"No se pudo descargar el certificado de servicio: {exc}") from exc
    if resp.status_code >= 400:
        raise DrmError(f"El certificado de servicio devolvio HTTP {resp.status_code}.")
    return resp.content


def fetch_mpd(url: str, headers: dict | None = None, cookies: str | None = None,
              timeout: float = 30.0) -> str:
    try:
        with httpx.Client(timeout=timeout, follow_redirects=True) as client:
            resp = client.get(url, headers=_headers(headers, cookies))
    except httpx.HTTPError as exc:
        raise DrmError(f"No se pudo descargar el manifiesto: {exc}") from exc
    if resp.status_code >= 400:
        raise DrmError(f"El manifiesto devolvio HTTP {resp.status_code}.")
    return resp.text


def keys_for_manifest(
    mpd_url: str,
    license_url: str,
    *,
    headers: dict | None = None,
    cookies: str | None = None,
    pssh_value: str | None = None,
) -> LicenseKeys:
    pssh = pssh_from_string(pssh_value) if pssh_value else pssh_from_mpd(
        fetch_mpd(mpd_url, headers=headers, cookies=cookies)
    )
    return get_keys(license_url=license_url, pssh=pssh, headers=headers, cookies=cookies)


def parse_cookie_text(text: str) -> str:
    """Convierte cookies.txt (Netscape) o JSON en una cabecera Cookie."""
    text = (text or "").strip()
    if not text:
        return ""
    if text.startswith("{") or text.startswith("["):
        try:
            data = json.loads(text)
        except ValueError:
            return ""
        items = data.get("cookies") if isinstance(data, dict) else data
        return "; ".join(
            f"{c.get('name')}={c.get('value')}"
            for c in items or []
            if isinstance(c, dict) and c.get("name") and c.get("value") is not None
        )
    pairs: list[str] = []
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) >= 7:
            pairs.append(f"{parts[5]}={parts[6]}")
    return "; ".join(pairs)


def url_licencia(url: str, device_id: str) -> str:
    """Cambia el deviceID de la URL de licencia por el de nuestro CDM."""
    if not url or not device_id:
        return url
    from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

    partes = urlsplit(url)
    query = parse_qsl(partes.query, keep_blank_values=True)
    cambiado = False
    nuevo = []
    for clave, valor in query:
        if clave.lower() == "deviceid":
            nuevo.append((clave, device_id))
            cambiado = True
        else:
            nuevo.append((clave, valor))
    if not cambiado:
        nuevo.append(("deviceID", device_id))
    return urlunsplit((partes.scheme, partes.netloc, partes.path,
                       urlencode(nuevo), partes.fragment))
