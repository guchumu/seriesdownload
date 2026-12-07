"""Captura automática con un navegador real (Playwright/Chromium).

Los reproductores de Prime, Disney+ y Max generan el manifiesto y la licencia
desde su JavaScript, con tokens que no salen en ninguna API estable. La forma
fiable de automatizarlo es abrir la página con las cookies del usuario, dar al
play y quedarse con las peticiones que hace el propio reproductor.

Este módulo no descarga nada: solo devuelve URLs/cabeceras. La descarga, el
descifrado y el empaquetado siguen en el pipeline normal (dash.py + pywidevine).

Requiere `playwright` y el navegador instalado (ver Dockerfile). Si falta, el
panel sigue funcionando y avisa de que la captura no está disponible.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from . import applog, db

MANIFEST_HINTS = (".mpd", ".m3u8", "/dm/", "manifest")
LICENSE_HINTS = ("license", "widevine", "obtain-license", "drm-proxy", "getwidevinelicense")
MEDIA_HINTS = (".mp4", ".m4s", ".ts")
PLAY_TIMEOUT = float(os.environ.get("CAPTURE_PLAY_SECONDS", "18"))


class CaptureError(Exception):
    """No se pudo capturar (sin navegador, sin cookies o sin reproducción)."""


@dataclass
class Captura:
    manifest: str = ""
    license: str = ""
    headers: dict = field(default_factory=dict)
    license_headers: dict = field(default_factory=dict)
    media: list[str] = field(default_factory=list)
    cookies: str = ""
    peticiones: int = 0
    notas: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "manifest": self.manifest,
            "license": self.license,
            "headers": self.headers,
            "license_headers": self.license_headers,
            "media": self.media[:8],
            "peticiones": self.peticiones,
            "notas": self.notas,
        }


def disponible() -> bool:
    try:
        import playwright  # noqa: F401

        return True
    except ImportError:
        return False


DOMINIOS_CONOCIDOS = (".primevideo.com", ".disneyplus.com", ".max.com",
                      ".hbomax.com", ".netflix.com", ".amazon.com")


def _cookies_playwright(jar_text: str) -> list[dict]:
    """Convierte cookies.txt/JSON en cookies de Playwright, respetando dominios."""
    from . import cookies as cookies_mod

    salida: list[dict] = []
    vistos: set[tuple[str, str]] = set()
    for dominio, nombre, valor in cookies_mod.parse(jar_text or ""):
        dom = (dominio or "").strip() or ".primevideo.com"
        if not dom.startswith("."):
            dom = "." + dom.lstrip(".")
        if (dom, nombre) in vistos:
            continue
        vistos.add((dom, nombre))
        salida.append({"name": nombre, "value": valor, "domain": dom, "path": "/"})
    if salida:
        return salida

    # Sin dominio en el fichero (cabecera Cookie suelta): se prueba en los conocidos.
    from . import drm

    crudo = drm.parse_cookie_text(jar_text)
    for trozo in (crudo or "").split(";"):
        nombre, _, valor = trozo.strip().partition("=")
        if not nombre:
            continue
        for dominio in DOMINIOS_CONOCIDOS:
            salida.append({"name": nombre, "value": valor, "domain": dominio,
                           "path": "/"})
    return salida


def _parece(url: str, claves) -> bool:
    low = url.lower().split("?", 1)[0]
    return any(k in low for k in claves)


async def _capturar_async(url: str, cookies: str, segundos: float) -> Captura:
    from playwright.async_api import async_playwright

    cap = Captura()
    interesantes: list[dict] = []

    async with async_playwright() as pw:
        try:
            browser = await pw.chromium.launch(
                headless=True,
                args=["--autoplay-policy=no-user-gesture-required",
                      "--disable-blink-features=AutomationControlled"],
            )
        except Exception as exc:  # noqa: BLE001
            raise CaptureError(f"No se pudo abrir Chromium: {exc}") from exc

        contexto = await browser.new_context(
            locale="es-ES",
            user_agent=("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"),
        )
        galletas = _cookies_playwright(cookies)
        cap.notas.append(f"cookies recibidas: {len(galletas)}")
        if galletas:
            try:
                await contexto.add_cookies(galletas)
                cap.notas.append(f"cookies inyectadas: {len(galletas)}")
            except Exception as exc:  # noqa: BLE001
                cap.notas.append(f"ERROR al inyectar cookies: {type(exc).__name__}: {exc}")

        pagina = await contexto.new_page()

        async def guardar(resp) -> None:
            try:
                peticion = resp.request
                if peticion.method not in ("GET", "POST", "PUT", "OPTIONS"):
                    return
                if resp.request.resource_type in ("image", "font", "stylesheet"):
                    return
                tipo = (resp.headers or {}).get("content-type", "")
                cuerpo = ""
                if "json" in tipo or "xml" in tipo or "text" in tipo:
                    try:
                        cuerpo = await resp.text()
                    except Exception:  # noqa: BLE001
                        cuerpo = ""
                interesantes.append({
                    "url": resp.url,
                    "status": resp.status,
                    "tipo": tipo,
                    "method": peticion.method,
                    "headers": dict(peticion.headers or {}),
                    "body": cuerpo[:400_000],
                })
            except Exception:  # noqa: BLE001
                return

        pagina.on("response", lambda r: asyncio.ensure_future(guardar(r)))

        def _nueva_pestana(nueva) -> None:
            nueva.on("response", lambda r: asyncio.ensure_future(guardar(r)))

        contexto.on("page", _nueva_pestana)

        try:
            await pagina.goto(url, wait_until="domcontentloaded", timeout=60_000)
        except Exception as exc:  # noqa: BLE001
            cap.notas.append(f"Aviso al cargar: {exc}")

        await asyncio.sleep(2.5)

        # 0) Selector de perfiles ("¿Quién está viendo?"): elegir el primero
        try:
            texto_perfiles = await pagina.evaluate(
                "() => (document.body && document.body.innerText || '').slice(0, 1500)")
            if any(clave in texto_perfiles for clave in
                   ("PERFILES", "Añadir perfil", "Quién está viendo", "Who's watching")):
                elegido = False
                for selector in ("a[href*='/profile']", "[data-testid*='profile'] a",
                                 "[class*='profile'] a", "li a", "a[role='link']"):
                    try:
                        enlace = pagina.locator(selector).first
                        if await enlace.count():
                            await enlace.click(timeout=4000)
                            elegido = True
                            cap.notas.append(f"perfil elegido con {selector}")
                            break
                    except Exception:  # noqa: BLE001
                        continue
                if elegido:
                    await asyncio.sleep(3)
                    try:
                        await pagina.goto(url, wait_until="domcontentloaded", timeout=60_000)
                        await asyncio.sleep(3)
                    except Exception:  # noqa: BLE001
                        pass
        except Exception:  # noqa: BLE001
            pass

        # 1) Aceptar avisos de cookies si aparecen
        for texto in ("Aceptar", "Acepto", "Accept", "Got it", "Entendido",
                      "Aceptar todo", "Aceptar todas"):
            try:
                b = pagina.get_by_role("button", name=texto, exact=False).first
                if await b.count():
                    await b.click(timeout=2000)
                    await asyncio.sleep(0.6)
                    break
            except Exception:  # noqa: BLE001
                continue

        # 2) Botón de reproducir: varios idiomas y estilos
        candidatos = [
            "[data-testid='dp-atf-play-button']",
            "a[data-testid*='play' i]", "[data-testid*='playButton' i]",
            "a[href*='autoplay=1']",
            "button:has-text('Reproducir')", "a:has-text('Reproducir')",
            "button:has-text('Play')", ".fbl-play-btn", ".play-button",
            "[data-testid*='play' i]", "button[aria-label*='eproducir' i]",
        ]
        pulsado = False
        for selector in candidatos:
            try:
                b = pagina.locator(selector).first
                if await b.count():
                    await b.click(timeout=2500)
                    pulsado = True
                    cap.notas.append(f"play por selector {selector}")
                    break
            except Exception:  # noqa: BLE001
                continue

        # Esperar a que el reproductor arranque: hasta 30 s vigilando peticiones
        for _ in range(15):
            await asyncio.sleep(2)
            if any(_parece(pet["url"], MANIFEST_HINTS) or _parece(pet["url"], MEDIA_HINTS)
                   for pet in interesantes):
                cap.notas.append("manifiesto/pistas detectadas")
                break

        # 3) Si sigue sin haber <video>, intentar arrancar por JS
        try:
            info_video = await pagina.evaluate(
                """() => {
                    const v = document.querySelector('video');
                    if (!v) return null;
                    try { v.muted = true; v.play(); } catch (e) {}
                    return {src: (v.currentSrc || v.src || '').slice(0, 200),
                            ready: v.readyState, paused: v.paused};
                }"""
            )
            if info_video:
                cap.notas.append(f"video: {info_video}")
                if not pulsado:
                    cap.notas.append("play por JS")
        except Exception:  # noqa: BLE001
            pass

        await asyncio.sleep(segundos)

        # 4) Diagnóstico: titulo, texto visible, URL y captura de pantalla
        try:
            cap.notas.append(f"titulo: {await pagina.title()}")
            try:
                visible = await pagina.evaluate(
                    "() => (document.body && document.body.innerText || '').slice(0, 600)")
                cap.notas.append(f"texto: {visible}")
            except Exception:  # noqa: BLE001
                pass
            cap.notas.append(f"url: {pagina.url[:160]}")
            png = await pagina.screenshot(full_page=False)
            from . import applog as _applog
            nombre = _applog.save_report(f"captura-{urlsplit(url).netloc}", png)
            cap.notas.append(f"pantalla: {nombre}")
        except Exception:  # noqa: BLE001
            pass
        await pagina.close()
        await contexto.close()
        await browser.close()

    cap.peticiones = len(interesantes)

    for peticion in interesantes:
        url_pet = peticion["url"]
        if not cap.manifest and _parece(url_pet, MANIFEST_HINTS):
            cap.manifest = url_pet
            cap.headers = {k: v for k, v in peticion["headers"].items()
                           if k.lower() in ("user-agent", "referer", "origin",
                                            "authorization", "accept")}
        if not cap.license and _parece(url_pet, LICENSE_HINTS) and peticion["status"] < 400:
            cap.license = url_pet
            cap.license_headers = {k: v for k, v in peticion["headers"].items()
                                   if k.lower() in ("user-agent", "referer", "origin",
                                                   "authorization", "content-type")}
        if _parece(url_pet, MEDIA_HINTS):
            base = url_pet.split("?", 1)[0]
            if all(base != m.split("?", 1)[0] for m in cap.media):
                cap.media.append(url_pet)

    cap.cookies = cookies
    return cap


def capturar(url: str, cookies: str = "", segundos: float | None = None) -> Captura:
    """Abre la URL con cookies y devuelve manifiesto/licencia capturados."""
    if not disponible():
        raise CaptureError(
            "El navegador de captura no está instalado en el contenedor "
            "(falta playwright/chromium)."
        )
    segundos = segundos if segundos is not None else PLAY_TIMEOUT
    try:
        cap = asyncio.run(_capturar_async(url, cookies, segundos))
    except CaptureError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise CaptureError(f"Fallo capturando: {type(exc).__name__}: {exc}") from exc

    try:
        nombre = applog.save_report("captura", cap.to_dict())
        applog.log("info", f"Captura de {urlsplit(url).netloc}: {cap.peticiones} "
                           f"peticiones -> {nombre}")
    except Exception:  # noqa: BLE001
        pass

    # Hay plataformas (Prime) que sirven pistas MP4 por rangos en vez de un .mpd.
    if not cap.manifest and not cap.license and not cap.media:
        texto_pagina = " ".join(str(n) for n in cap.notas).lower()
        if any(clave in texto_pagina for clave in
               ("suscribirse", "iniciar sesión", "iniciar sesion", "sign in", "regístrate")):
            raise CaptureError(
                "La página se abrió SIN sesión (pide suscribirse o iniciar sesión). "
                "Sube las cookies de la plataforma en Ajustes y reintenta.")
        raise CaptureError(
            "El navegador no capturó manifiesto, licencia ni pistas. Puede que el "
            "play no se pulsara o que la sesión no esté iniciada."
        )
    return cap


# --------------------------------------------------------------------------
# Catálogo a partir de las respuestas JSON de la página
# --------------------------------------------------------------------------
SEASON_KEYS = ("seasonNumber", "season_number", "season")
EPISODE_KEYS = ("episodeNumber", "episode_number", "episode", "episodeIndex")
ID_KEYS = ("titleId", "contentId", "entityId", "id", "videoId")
TITLE_KEYS = ("title", "name", "episodeTitle", "displayTitle")


def _json_de_captura(url: str, cookies: str, segundos: float = 12.0) -> list[str]:
    """Devuelve los cuerpos JSON capturados al abrir una página."""
    if not disponible():
        raise CaptureError("Falta playwright/chromium en el contenedor.")
    import asyncio

    async def correr():
        from playwright.async_api import async_playwright

        cuerpos: list[str] = []
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True)
            contexto = await browser.new_context(locale="es-ES")
            galletas = _cookies_playwright(cookies)
            if galletas:
                try:
                    await contexto.add_cookies(galletas)
                except Exception:  # noqa: BLE001
                    pass
            pagina = await contexto.new_page()

            async def guardar(resp) -> None:
                tipo = (resp.headers or {}).get("content-type", "")
                if "json" not in tipo:
                    return
                try:
                    texto = await resp.text()
                except Exception:  # noqa: BLE001
                    return
                if len(texto) > 500:
                    cuerpos.append(texto[:1_500_000])

            pagina.on("response", lambda r: asyncio.ensure_future(guardar(r)))
            try:
                await pagina.goto(url, wait_until="domcontentloaded", timeout=60_000)
            except Exception:  # noqa: BLE001
                pass
            # Desplazar para forzar la carga de la lista de capítulos
            for _ in range(4):
                await pagina.mouse.wheel(0, 2000)
                await asyncio.sleep(1.5)
            await asyncio.sleep(segundos)
            await browser.close()
        return cuerpos

    return asyncio.run(correr())


def _primer_entero(nodo: dict, claves) -> int | None:
    for clave in claves:
        if clave in nodo:
            try:
                return int(str(nodo[clave]).strip())
            except (TypeError, ValueError):
                continue
    return None


def _primer_texto(nodo: dict, claves) -> str:
    for clave in claves:
        valor = nodo.get(clave)
        if isinstance(valor, str) and valor.strip():
            return valor.strip()
    return ""


def catalog(url: str, cookies: str = "") -> tuple[str, list[dict], str]:
    """Devuelve (titulo, capitulos, poster) leyendo los JSON de la página.

    Cada capítulo: {"season", "number", "title", "id"}.
    """
    cuerpos = _json_de_captura(url, cookies)
    if not cuerpos:
        raise CaptureError("No se capturó ningún JSON de la ficha.")

    encontrados: dict[str, dict] = {}
    poster = ""
    titulo = ""

    def visitar(nodo, profundidad: int = 0) -> None:
        nonlocal poster, titulo
        if profundidad > 12:
            return
        if isinstance(nodo, dict):
            numero = _primer_entero(nodo, EPISODE_KEYS)
            ident = _primer_texto(nodo, ID_KEYS)
            if numero is not None and ident:
                temporada = _primer_entero(nodo, SEASON_KEYS)
                if temporada is not None:
                    nombre = _primer_texto(nodo, TITLE_KEYS) or f"T{temporada:02d}E{numero:02d}"
                    encontrados[ident] = {"season": temporada, "number": numero,
                                          "title": nombre, "id": ident}
            if not poster:
                for clave in ("poster", "image", "images", "coverImage", "boxart"):
                    valor = nodo.get(clave)
                    if isinstance(valor, str) and valor.startswith("http") and (
                            valor.endswith((".jpg", ".jpeg", ".png", ".webp"))):
                        poster = valor
                        break
            for valor in nodo.values():
                visitar(valor, profundidad + 1)
        elif isinstance(nodo, list):
            for valor in nodo:
                visitar(valor, profundidad + 1)

    for cuerpo in cuerpos:
        if not titulo:
            m = re.search(r'"(?:seriesTitle|showTitle|title)"\s*:\s*"([^"]{3,80})"', cuerpo)
            if m:
                titulo = m.group(1)
        try:
            visitar(json.loads(cuerpo))
        except ValueError:
            continue

    capitulos = sorted(encontrados.values(), key=lambda c: (c["season"], c["number"]))
    return titulo, capitulos, poster
