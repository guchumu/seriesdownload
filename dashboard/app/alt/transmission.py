"""Cliente mínimo para el JSON-RPC de Transmission (daemon ``transmission-daemon``).

Protocolo (https://github.com/transmission/transmission/blob/main/docs/rpc-spec.md):

* ``POST`` a ``/transmission/rpc`` con cuerpo JSON
  ``{"method": "<método>", "arguments": {...}}``.
* La primera petición sin sesión recibe ``409 Conflict`` con la cabecera
  ``X-Transmission-Session-Id``. Se guarda ese valor, se reenvía la misma
  petición con la cabecera y, a partir de ahí, se manda en todas las llamadas.
* Respuesta JSON: ``{"result": "success", "arguments": {...}}``. Cualquier
  ``result`` distinto de ``"success"`` es un error (``TransmissionError``).
* Autenticación básica HTTP opcional (``username``/``password``).

El cliente usa ``httpx.AsyncClient`` y no imprime ni registra credenciales.

Notas de contrato:
* ``add()`` devuelve **el diccionario ``arguments`` tal cual** lo manda
  Transmission, es decir ``{"torrent-added": {...}}`` o
  ``{"torrent-duplicate": {...}}`` (sin desenvolver). El consumidor debe leer
  ``hashString``/``id``/``name`` del interior.
* ``torrents()`` solo manda ``fields`` si se indica; ``status()`` manda siempre
  la lista ``DEFAULT_STATUS_FIELDS``.
"""

from __future__ import annotations

import base64
import json
from typing import Any
from urllib.parse import urlsplit

import httpx

__all__ = [
    "DEFAULT_STATUS_FIELDS",
    "TransmissionClient",
    "TransmissionError",
]

#: Campos que pide ``status()`` (los que necesita la UI/cola de la sección).
DEFAULT_STATUS_FIELDS: list[str] = [
    "id",
    "hashString",
    "name",
    "status",
    "percentDone",
    "rateDownload",
    "rateUpload",
    "error",
    "errorString",
    "totalSize",
    "downloadDir",
]

DEFAULT_URL = "http://127.0.0.1:9091"
DEFAULT_RPC_PATH = "/transmission/rpc"
_HEADER_SESSION = "X-Transmission-Session-Id"


class TransmissionError(Exception):
    """Error hablando con Transmission o devuelto por su RPC.

    ``status`` es el código HTTP cuando lo hay (409, 401, 500…) y ``result`` el
    texto de ``result`` de Transmission si la respuesta era un error RPC.
    """

    def __init__(
        self,
        message: str,
        status: int | None = None,
        result: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.result = result


def _normalize_rpc_path(rpc_path: str | None) -> str:
    rpc = "/" + (rpc_path or "").strip().strip("/")
    if rpc == "/":
        rpc = DEFAULT_RPC_PATH
    return rpc


def _normalize_url(url: str, rpc_path: str) -> tuple[str, str]:
    """Devuelve ``(base_url, rpc_url)`` normalizados.

    Acepta ``http://host:9091``, ``http://host:9091/``,
    ``http://host:9091/transmission/rpc`` y ``…/transmission/rpc/`` sin
    duplicar la ruta RPC. También acepta ``host:9091`` (se asume ``http``) y
    ``http://host:9091/transmission`` (se añade ``/rpc``). Se conserva un
    posible prefijo de proxy (``http://host/proxy/transmission/rpc``).
    """
    raw = (url or "").strip()
    if not raw:
        raise ValueError("La URL de Transmission no puede estar vacía")
    if "://" not in raw:
        raw = "http://" + raw
    parts = urlsplit(raw)
    if parts.scheme not in ("http", "https"):
        raise ValueError(
            f"Esquema no soportado para Transmission: {parts.scheme!r} "
            "(usa http o https)"
        )
    if not parts.netloc:
        raise ValueError(f"URL de Transmission sin host: {url!r}")

    path = (parts.path or "").rstrip("/")
    if path.endswith(rpc_path):
        rpc_path_used = path
        prefix = path[: -len(rpc_path)]
    elif rpc_path == DEFAULT_RPC_PATH and path.endswith("/transmission"):
        # http://host:9091/transmission → /transmission/rpc
        prefix = path
        rpc_path_used = path + "/rpc"
    else:
        prefix = path
        rpc_path_used = path + rpc_path

    origin = f"{parts.scheme}://{parts.netloc}"
    base_url = origin + prefix
    rpc_url = origin + rpc_path_used
    return base_url, rpc_url


class TransmissionClient:
    """Cliente asíncrono para el RPC de Transmission.

    :param url: URL del daemon (``http://host:9091`` o la RPC completa).
    :param username: usuario de Basic auth; vacío = sin autenticación.
    :param password: contraseña de Basic auth.
    :param timeout: timeout total en segundos para cada petición.
    :param rpc_path: ruta RPC si el daemon no usa la de por defecto.
    :param transport: transporte de ``httpx`` (los tests inyectan aquí un
        ``httpx.MockTransport``; en producción se deja ``None``).
    """

    def __init__(
        self,
        url: str = DEFAULT_URL,
        username: str = "",
        password: str = "",
        timeout: float = 20,
        rpc_path: str = DEFAULT_RPC_PATH,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        rpc = _normalize_rpc_path(rpc_path)
        base_url, endpoint = _normalize_url(url, rpc)
        self.base_url = base_url
        self.rpc_path = rpc
        #: URL completa del endpoint RPC, ya normalizada.
        self.url = endpoint
        self.endpoint = endpoint
        self.username = username or ""
        self.password = password or ""
        self.timeout = timeout
        #: Último ``X-Transmission-Session-Id`` recibido (se reutiliza).
        self.session_id: str | None = None

        auth = (
            httpx.BasicAuth(self.username, self.password)
            if self.username
            else None
        )
        self._auth = auth
        self._client = httpx.AsyncClient(
            timeout=timeout,
            auth=auth,
            transport=transport,
            headers={
                "Accept": "application/json",
                "User-Agent": "SeriesDash/alt-transmission",
            },
        )

    # -- ciclo de vida ------------------------------------------------------

    async def close(self) -> None:
        """Cierra el ``httpx.AsyncClient`` subyacente (idempotente)."""
        await self._client.aclose()

    async def aclose(self) -> None:
        """Alias de ``close()``."""
        await self.close()

    async def __aenter__(self) -> "TransmissionClient":
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        await self.close()
        return False

    # -- transporte JSON-RPC -------------------------------------------------

    async def _post_with_session(self, body: bytes) -> httpx.Response:
        """POST con negociación de sesión: si 409, reintenta UNA vez."""
        for attempt in range(2):
            headers = {"Content-Type": "application/json"}
            if self.session_id:
                headers[_HEADER_SESSION] = self.session_id
            try:
                response = await self._client.post(
                    self.url, content=body, headers=headers
                )
            except httpx.HTTPError as exc:
                raise TransmissionError(
                    f"No se pudo conectar con Transmission en {self.url}: {exc}"
                ) from exc

            if response.status_code != 409:
                return response

            new_session = response.headers.get(_HEADER_SESSION)
            if not new_session:
                raise TransmissionError(
                    "Transmission respondió 409 (sesión) sin la cabecera "
                    f"{_HEADER_SESSION}",
                    status=409,
                )
            self.session_id = new_session
            if attempt == 1:
                raise TransmissionError(
                    "Transmission siguió respondiendo 409 tras reintentar con el "
                    "session id recibido",
                    status=409,
                )
        raise AssertionError("inalcanzable")  # pragma: no cover

    @staticmethod
    def _parse_response(response: httpx.Response) -> dict[str, Any]:
        """Valida la respuesta y devuelve su diccionario ``arguments``."""
        status = response.status_code
        body_text = response.text
        try:
            data = response.json()
        except ValueError as exc:
            if status >= 400:
                detail = body_text.strip()[:300] or response.reason_phrase
                raise TransmissionError(
                    f"Transmission respondió HTTP {status}: {detail}",
                    status=status,
                ) from exc
            raise TransmissionError(
                f"Transmission devolvió una respuesta que no es JSON (HTTP {status})",
                status=status,
            ) from exc

        if not isinstance(data, dict):
            raise TransmissionError(
                f"Transmission devolvió un JSON inesperado (HTTP {status})",
                status=status,
            )

        result = data.get("result")
        result_text = result if isinstance(result, str) else None

        if status >= 400:
            detail = result_text or body_text.strip()[:300] or response.reason_phrase
            raise TransmissionError(
                f"Transmission respondió HTTP {status}: {detail}",
                status=status,
                result=result_text,
            )

        if result != "success":
            message = result_text or "resultado desconocido"
            raise TransmissionError(message, status=status, result=result_text)

        arguments = data.get("arguments")
        if arguments is None:
            return {}
        if not isinstance(arguments, dict):
            raise TransmissionError(
                "Transmission devolvió 'arguments' con un tipo inesperado",
                status=status,
            )
        return arguments

    async def _call(self, method: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        """Ejecuta un método RPC y devuelve su diccionario ``arguments``."""
        payload = {"method": method, "arguments": arguments or {}}
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode(
            "utf-8"
        )
        response = await self._post_with_session(body)
        return self._parse_response(response)

    # -- métodos públicos ----------------------------------------------------

    async def session(self) -> dict[str, Any]:
        """``session-get``: configuración y estado de la sesión de Transmission."""
        return await self._call("session-get", {})

    async def add(
        self,
        *,
        filename: str | None = None,
        metainfo_b64: str | None = None,
        download_dir: str | None = None,
        paused: bool = False,
    ) -> dict[str, Any]:
        """``torrent-add``: añade un magnet/URL o un ``.torrent`` en base64.

        Debe indicarse exactamente uno de ``filename`` (magnet o URL) o
        ``metainfo_b64`` (contenido del ``.torrent`` codificado en base64; si se
        pasa ``bytes`` se codifica aquí). ``download_dir`` y ``paused`` se
        mandan tal cual.

        Devuelve el diccionario ``arguments`` de Transmission, es decir
        ``{"torrent-added": {...}}`` o ``{"torrent-duplicate": {...}}``. Si la
        respuesta no trae ninguno de los dos, lanza ``TransmissionError``.
        """
        if (filename is None) == (metainfo_b64 is None):
            raise ValueError(
                "Debes indicar exactamente uno de 'filename' o 'metainfo_b64'"
            )

        arguments: dict[str, Any] = {}
        if filename is not None:
            if not isinstance(filename, str) or not filename.strip():
                raise ValueError("'filename' debe ser un magnet o una URL no vacía")
            arguments["filename"] = filename.strip()
        else:
            raw_metainfo: Any = metainfo_b64
            if isinstance(raw_metainfo, (bytes, bytearray, memoryview)):
                raw_metainfo = base64.b64encode(bytes(raw_metainfo)).decode("ascii")
            if not isinstance(raw_metainfo, str) or not raw_metainfo.strip():
                raise ValueError("'metainfo_b64' debe ser una cadena base64 no vacía")
            arguments["metainfo"] = raw_metainfo.strip()

        if download_dir is not None:
            if not isinstance(download_dir, str) or not download_dir.strip():
                raise ValueError("'download_dir' debe ser una ruta no vacía")
            arguments["download-dir"] = download_dir
        arguments["paused"] = bool(paused)

        result = await self._call("torrent-add", arguments)
        added = result.get("torrent-added") or result.get("torrent-duplicate")
        if not isinstance(added, dict):
            raise TransmissionError(
                "Transmission no devolvió 'torrent-added' ni 'torrent-duplicate'",
                status=200,
            )
        return result

    async def torrents(
        self,
        ids: list[int] | None = None,
        fields: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """``torrent-get``: devuelve la lista de torrents (con ``ids``/``fields``).

        Si ``ids`` es ``None`` se piden todos; si ``fields`` es ``None`` no se
        manda la clave y Transmission usa su conjunto por defecto.
        """
        arguments: dict[str, Any] = {}
        if ids is not None:
            if isinstance(ids, int) and not isinstance(ids, bool):
                ids = [ids]
            arguments["ids"] = list(ids)
        if fields is not None:
            arguments["fields"] = list(fields)

        result = await self._call("torrent-get", arguments)
        torrents = result.get("torrents")
        if torrents is None:
            return []
        if not isinstance(torrents, list):
            raise TransmissionError(
                "Transmission devolvió 'torrents' con un tipo inesperado",
                status=200,
            )
        return torrents

    async def status(self, ids: list[int] | None = None) -> list[dict[str, Any]]:
        """Estado de los torrents con los campos de ``DEFAULT_STATUS_FIELDS``."""
        return await self.torrents(ids=ids, fields=list(DEFAULT_STATUS_FIELDS))
