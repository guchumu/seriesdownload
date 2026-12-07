"""Laboratorio: enviar peticiones y probar captura/catálogo/descarga.

Pensado para depurar plataformas sin tocar el resto del panel: se pega una URL,
se elige qué probar y la página muestra el resultado (estado, tipo, bytes y un
trozo de la respuesta), o si la descarga se ha encolado.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

import httpx


class LabError(Exception):
    """Error esperable del laboratorio."""


@dataclass
class Resultado:
    ok: bool
    titulo: str
    lineas: list[dict]
    cuerpo: str = ""

    def to_dict(self) -> dict:
        return {"ok": self.ok, "titulo": self.titulo,
                "lineas": self.lineas, "cuerpo": self.cuerpo}


def _cabeceras(texto: str) -> dict:
    texto = (texto or "").strip()
    if not texto:
        return {}
    try:
        datos = json.loads(texto)
    except ValueError as exc:
        raise LabError(f"Las cabeceras no son JSON válido: {exc}") from exc
    if not isinstance(datos, dict):
        raise LabError("Las cabeceras deben ser un objeto JSON {nombre: valor}.")
    return {str(k): str(v) for k, v in datos.items()}


def peticion(metodo: str, url: str, cabeceras: str = "", cuerpo: str = "",
             timeout: float = 30.0) -> Resultado:
    """Lanza una petición HTTP y devuelve estado, tipo, tamaño y vista previa."""
    if not url.lower().startswith(("http://", "https://")):
        raise LabError("La URL debe empezar por http:// o https://")
    metodo = (metodo or "GET").upper()
    datos = {"method": metodo, "url": url, "headers": _cabeceras(cabeceras)}
    if cuerpo and metodo in ("POST", "PUT", "PATCH"):
        datos["content"] = cuerpo.encode("utf-8")

    try:
        with httpx.Client(timeout=timeout, follow_redirects=True) as cliente:
            resp = cliente.request(**datos)
    except httpx.HTTPError as exc:
        raise LabError(f"Fallo de red: {type(exc).__name__}: {exc}") from exc

    tipo = resp.headers.get("content-type", "")
    contenido = resp.content
    vista = ""
    if "json" in tipo or "xml" in tipo or "text" in tipo:
        vista = contenido[:4000].decode("utf-8", "replace")
    else:
        vista = contenido[:64].hex()

    lineas = [
        {"k": "URL final", "v": str(resp.url)[:180]},
        {"k": "Estado", "v": f"{resp.status_code} {resp.reason_phrase}"},
        {"k": "Tipo", "v": tipo or "(sin cabecera)"},
        {"k": "Tamaño", "v": f"{len(contenido)} bytes"},
        {"k": "Redirecciones", "v": str(len(resp.history))},
        {"k": "Cookie enviada", "v": "sí" if "cookie" in {k.lower() for k in resp.request.headers} else "no"},
    ]
    return Resultado(ok=resp.status_code < 400, titulo=f"{metodo} {url.split('?')[0][:70]}",
                     lineas=lineas, cuerpo=vista)


def captura(url: str, cookies: str = "", segundos: float = 15.0) -> Resultado:
    """Abre la URL con el navegador y resume lo capturado."""
    from . import browser_capture

    try:
        cap = browser_capture.capturar(url, cookies, segundos)
    except browser_capture.CaptureError as exc:
        raise LabError(str(exc)) from exc

    lineas = [
        {"k": "Peticiones vistas", "v": str(cap.peticiones)},
        {"k": "Manifiesto", "v": cap.manifest or "(no capturado)"},
        {"k": "Licencia", "v": cap.license or "(no capturada)"},
        {"k": "Pistas sueltas", "v": str(len(cap.media))},
    ]
    cuerpo = json.dumps(cap.to_dict(), ensure_ascii=False, indent=1)[:6000]
    return Resultado(ok=bool(cap.manifest or cap.license), titulo="Captura",
                     lineas=lineas, cuerpo=cuerpo)


def catalogo(url: str, cookies: str = "") -> Resultado:
    """Prueba el listado de capítulos de una ficha."""
    from . import browser_capture, disney, prime

    texto = url.lower()
    try:
        if "primevideo" in texto:
            cat = prime.catalog_from_page(url)
            lineas = [{"k": "Serie", "v": cat.title},
                      {"k": "Poster", "v": cat.poster or "-"},
                      {"k": "Capítulos", "v": str(len(cat.episodes))}]
            cuerpo = "\n".join(f"T{e.season}E{e.number}  {e.title}" for e in cat.episodes)
            return Resultado(ok=True, titulo="Catálogo Prime", lineas=lineas, cuerpo=cuerpo)

        cuerpos = browser_capture._json_de_captura(url, cookies)
        lineas = [{"k": "JSON capturados", "v": str(len(cuerpos))}]
        caps = []
        for cuerpo_json in cuerpos:
            _t, _p, lista = disney.catalogo_desde_json(cuerpo_json)
            if lista:
                caps = lista
                break
        if not caps:
            raise LabError("No se han reconocido capítulos en el JSON capturado.")
        lineas.append({"k": "Capítulos", "v": str(len(caps))})
        texto_caps = "\n".join(f"T{c.season}E{c.number}  {c.title}" for c in caps)
        return Resultado(ok=True, titulo="Catálogo", lineas=lineas, cuerpo=texto_caps)
    except (browser_capture.CaptureError, prime.PrimeError, LabError) as exc:
        raise LabError(str(exc)) from exc
