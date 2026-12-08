#!/usr/bin/env python3
"""Agente de captura para SerieDash (se ejecuta en tu PC, con tu Chrome).

El contenedor no puede reproducir contenido con Widevine, así que este agente
usa tu Chrome real (que sí lo tiene), abre los capítulos, pulsa play y captura
manifiesto/pistas y la licencia. Después las envía al panel, que descarga solo.

Requisitos (una vez, en el PC con Chrome):
    python -m pip install playwright
    # no hace falta "playwright install": usamos tu Chrome instalado

Uso:
    python agente_captura.py --api http://192.168.1.200:8090 --cookies prime.json --auto
    python agente_captura.py --api http://192.168.1.200:8090 --cookies prime.json \
        --capitulo https://www.primevideo.com/detail/amzn1.dv.gti... 

Opciones:
    --auto           procesa en bucle las capturas que pida el panel (Ctrl+C para salir)
    --cookies FILE   cookies.txt o JSON exportado con la sesión iniciada
    --perfil DIR     usar un perfil de Chrome ya logueado (alternativa a --cookies)
    --token TOKEN    sólo si en Ajustes definiste debug_token
    --visible        muestra la ventana de Chrome (por defecto sí se muestra)
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import re
import subprocess
import sys
import time
import time
from pathlib import Path
from urllib.parse import urlsplit

import urllib.error
import urllib.request

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")

VERBOSO = False

MANIFEST_HINTS = (".mpd", ".m3u8", "/dm/", "manifest.mpd")
CDN_HINTS = ("vod-dash", "aiv-delivery", "aiv-cdn", "pv-cdn", "dssott", "akamaized")


def es_manifiesto(url: str) -> bool:
    """Sólo cuenta como manifiesto lo que de verdad lo es (no _buildManifest.js)."""
    low = url.lower().split("?", 1)[0]
    if low.endswith((".js", ".css", ".png", ".jpg", ".webp", ".woff2", ".json")):
        return False
    if low.endswith((".mpd", ".m3u8")):
        return True
    if "/dm/" in low:
        return True
    return any(c in low for c in CDN_HINTS)
LICENSE_HINTS = ("license", "widevine", "obtain-license", "drm-proxy")
CERT_HINTS = ("certificate", "widevine.bin", "playback-certs", "getwidevinecertificate")
MEDIA_HINTS = (".mp4", ".m4s", ".ts")


# --------------------------------------------------------------------------
# Cookies
# --------------------------------------------------------------------------
def leer_cookies(ruta: str) -> list[dict]:
    if not ruta:
        return []
    texto = Path(ruta).expanduser().read_text("utf-8", "ignore").strip()
    salida: list[dict] = []
    if texto.startswith("[") or texto.startswith("{"):
        datos = json.loads(texto)
        items = datos.get("cookies") if isinstance(datos, dict) else datos
        for c in items or []:
            if not isinstance(c, dict) or not c.get("name"):
                continue
            dom = str(c.get("domain") or "").strip()
            if not dom.startswith("."):
                dom = "." + dom.lstrip(".")
            salida.append({"name": c["name"], "value": str(c.get("value") or ""),
                           "domain": dom or ".primevideo.com", "path": "/"})
        return salida
    for linea in texto.splitlines():
        if not linea.strip() or linea.startswith("#"):
            continue
        partes = linea.split("\t")
        if len(partes) >= 7:
            dom = partes[0] if partes[0].startswith(".") else "." + partes[0].lstrip(".")
            salida.append({"name": partes[5], "value": partes[6].strip(),
                           "domain": dom, "path": "/"})
    return salida


def buscar_chrome() -> str | None:
    """Ruta del ejecutable de Chrome o Edge instalado."""
    candidatos = [
        Path(os.environ.get("PROGRAMFILES", "")) / "Google/Chrome/Application/chrome.exe",
        Path(os.environ.get("PROGRAMFILES(X86)", "")) / "Google/Chrome/Application/chrome.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Google/Chrome/Application/chrome.exe",
        Path(os.environ.get("PROGRAMFILES(X86)", "")) / "Microsoft/Edge/Application/msedge.exe",
        Path(os.environ.get("PROGRAMFILES", "")) / "Microsoft/Edge/Application/msedge.exe",
    ]
    for ruta in candidatos:
        if ruta.is_file():
            return str(ruta)
    return None


def lanzar_chrome(perfil: str | None, puerto: int = 9222) -> subprocess.Popen | None:
    """Arranca Chrome SIN los flags de Playwright y devuelve el proceso."""
    exe = buscar_chrome()
    if not exe:
        return None
    args = [exe, f"--remote-debugging-port={puerto}", "--no-first-run",
            "--no-default-browser-check", "--autoplay-policy=no-user-gesture-required"]
    if perfil:
        args.append(f"--user-data-dir={perfil}")
    print(f"  lanzando Chrome aparte (puerto {puerto})")
    return subprocess.Popen(args)


def copiar_perfil(origen: Path, destino: Path, refrescar: bool = False) -> Path:
    """Copia lo mínimo del perfil de Chrome: sesión y módulo Widevine.

    Chrome bloquea el perfil original mientras está abierto, así que se trabaja
    sobre una copia. Se copian cookies, preferencias, Local State y WidevineCdm.
    """
    import shutil

    if destino.exists() and refrescar:
        shutil.rmtree(destino, ignore_errors=True)
    if (destino / "Default" / "Cookies").exists():
        return destino

    destino.mkdir(parents=True, exist_ok=True)
    for fichero in ("Local State", "First Run"):
        origen_fichero = origen / fichero
        if origen_fichero.is_file():
            try:
                shutil.copy2(origen_fichero, destino / fichero)
            except OSError:
                pass
    widevine = origen / "WidevineCdm"
    if widevine.is_dir():
        shutil.copytree(widevine, destino / "WidevineCdm", dirs_exist_ok=True)

    perfil_origen = origen / "Default"
    perfil_destino = destino / "Default"
    perfil_destino.mkdir(parents=True, exist_ok=True)
    obviar = {"Cache", "Code Cache", "GPUCache", "Service Worker", "DawnCache",
              "ShaderCache", "GrShaderCache", "CacheStorage", "File System"}
    minimos = ("Cookies", "Cookies-journal", "Login Data", "Login Data For Account",
               "Preferences", "Secure Preferences", "Web Data", "Local Storage",
               "Network", "Session Storage", "Bookmarks")
    if perfil_origen.is_dir():
        for nombre in minimos:
            entrada = perfil_origen / nombre
            if not entrada.exists():
                continue
            destino_entrada = perfil_destino / nombre
            try:
                if entrada.is_dir():
                    shutil.copytree(entrada, destino_entrada, dirs_exist_ok=True,
                                    ignore=shutil.ignore_patterns(*obviar))
                else:
                    shutil.copy2(entrada, destino_entrada)
            except OSError:
                continue
    return destino


# --------------------------------------------------------------------------
# Captura con Chrome real
# --------------------------------------------------------------------------
async def capturar(url: str, cookies: list[dict], perfil: str | None,
                   segundos: int = 25, copia_perfil: bool = False,
                   refrescar: bool = False, modo_cdp: bool = False) -> dict:
    from playwright.async_api import async_playwright

    peticiones: list[dict] = []
    todas: list[str] = []
    certificados: list[str] = []

    if copia_perfil:
        origen = Path(perfil or (Path(os.environ.get("LOCALAPPDATA", "")) /
                                 "Google/Chrome/User Data"))
        destino = Path(os.environ.get("TEMP", ".")) / "seriedash-perfil"
        print(f"  copiando perfil {origen} -> {destino}")
        perfil = str(copiar_perfil(origen, destino, refrescar))

    proceso_chrome = None
    async with async_playwright() as pw:
        navegador = None
        contexto = None

        if modo_cdp:
            proceso_chrome = lanzar_chrome(perfil)
            if not proceso_chrome:
                raise RuntimeError("No encuentro Chrome/Edge para lanzar por CDP")
            time.sleep(4)
            navegador = await pw.chromium.connect_over_cdp("http://127.0.0.1:9222")
            contexto = (navegador.contexts[0] if navegador.contexts
                        else await navegador.new_context())
            print("  conectado a Chrome por CDP (sin flags de automatización)")
            if cookies:
                try:
                    await contexto.add_cookies(cookies)
                    print(f"  cookies inyectadas: {len(cookies)}")
                except Exception as exc:  # noqa: BLE001
                    print("  no pude inyectar cookies:", type(exc).__name__)
        else:
            canales = ["chrome", "msedge", None]
            ultimo_error = None
            for canal in canales:
                try:
                    if perfil:
                        contexto = await pw.chromium.launch_persistent_context(
                            perfil, channel=canal, headless=False, locale="es-ES",
                            ignore_default_args=["--enable-automation"],
                            args=["--autoplay-policy=no-user-gesture-required",
                                  "--disable-blink-features=AutomationControlled",
                                  "--excludeSwitches=enable-automation"])
                    else:
                        navegador = await pw.chromium.launch(
                            channel=canal, headless=False,
                            ignore_default_args=["--enable-automation"],
                            args=["--autoplay-policy=no-user-gesture-required",
                                  "--disable-blink-features=AutomationControlled",
                                  "--excludeSwitches=enable-automation"])
                        contexto = await navegador.new_context(locale="es-ES", user_agent=UA)
                    if canal:
                        print(f"  navegador: {canal}")
                    break
                except Exception as exc:  # noqa: BLE001
                    ultimo_error = exc
                    contexto = None
                    navegador = None
            if contexto is None:
                raise RuntimeError(
                    f"No encuentro Chrome ni Edge ({ultimo_error}). Instala Chrome.")
            if cookies and not perfil:
                await contexto.add_cookies(cookies)

        def guardar(req) -> None:
            u = req.url
            if len(todas) < 400:
                todas.append(u)
            low = u.lower()
            if (es_manifiesto(u) or any(low.split("?")[0].endswith(e) for e in MEDIA_HINTS)
                    or any(k in low for k in LICENSE_HINTS)):
                peticiones.append({"url": u, "headers": dict(req.headers or {})})

        contexto.on("request", guardar)

        async def mirar_respuesta(resp) -> None:
            try:
                url = resp.url.lower()
                ctype = (await resp.all_headers()).get("content-type", "")
                if not (any(k in url for k in CERT_HINTS) or "octet-stream" in ctype):
                    return
                cuerpo = await resp.body()
                if cuerpo and cuerpo[:2] == b"\x08\x01" and len(cuerpo) < 8192:
                    certificados.append(base64.b64encode(cuerpo).decode())
            except Exception:  # noqa: BLE001
                return

        contexto.on("response", lambda r: asyncio.create_task(mirar_respuesta(r)))

        paginas = getattr(contexto, "pages", [])
        pagina = paginas[0] if paginas else await contexto.new_page()

        print(f"  abriendo {url[:90]}")
        await pagina.goto(url, wait_until="domcontentloaded", timeout=90_000)
        await asyncio.sleep(3)

        # Aceptar consentimiento y elegir perfil si aparece
        for texto in ("Aceptar", "Acepto", "Accept", "Entendido"):
            try:
                b = pagina.get_by_role("button", name=texto, exact=False).first
                if await b.count():
                    await b.click(timeout=2000)
                    break
            except Exception:  # noqa: BLE001
                continue
        try:
            cuerpo = (await pagina.evaluate("document.body.innerText"))[:2000]
            if "Añadir perfil" in cuerpo or "PERFILES" in cuerpo:
                for sel in ("a[href*='/profile']", "[class*='profile'] a", "li a"):
                    try:
                        e = pagina.locator(sel).first
                        if await e.count():
                            await e.click(timeout=4000)
                            await asyncio.sleep(3)
                            await pagina.goto(url, wait_until="domcontentloaded")
                            break
                    except Exception:  # noqa: BLE001
                        continue
        except Exception:  # noqa: BLE001
            pass

        # Pulsar reproducir
        pulsado = False
        for sel in ("[data-testid='dp-atf-play-button']", "[data-testid*='play' i]",
                    "a[href*='autoplay=1']",
                    "button:has-text('Reproducir')", "a:has-text('Reproducir')",
                    "button:has-text('Play')", ".fbl-play-btn", ".playIcon", ".play-button"):
            try:
                el = pagina.locator(sel).first
                if await el.count():
                    await el.click(timeout=5000)
                    print(f"  play pulsado con {sel}")
                    pulsado = True
                    break
            except Exception:  # noqa: BLE001
                continue
        if not pulsado:
            try:
                enlace = pagina.get_by_text("Reproducir", exact=False).first
                if await enlace.count():
                    await enlace.click(timeout=5000)
                    print("  play pulsado por texto 'Reproducir'")
                    pulsado = True
            except Exception:  # noqa: BLE001
                pass
        if not pulsado:
            print("  no encontré el botón de play")

        # Aviso previo al play: hay que darle a "Reproducir" (con anuncios).
        # "Continuar sin anuncios" es una oferta aparte y no debe pulsarse.
        for texto in ("Reproducir con anuncios", "Reproducir",
                      "Play with ads", "Reproducir ahora", "Ver ahora",
                      "Play"):
            for elemento in (pagina.get_by_role("button", name=texto, exact=False).first,
                             pagina.get_by_role("link", name=texto, exact=False).first,
                             pagina.get_by_text(texto, exact=False).first):
                try:
                    if await elemento.count():
                        await elemento.click(timeout=3000)
                        print(f"  pulsado: {texto}")
                        await asyncio.sleep(2)
                        break
                except Exception:  # noqa: BLE001
                    continue
            else:
                continue
            break

        # Esperar reproductor y arrancarlo
        for intento in range(4):
            await asyncio.sleep(4)
            try:
                estado = await pagina.evaluate(
                    """() => { const v = document.querySelector('video');
                         return v ? {ready: v.readyState, paused: v.paused,
                                     src: (v.currentSrc||'').slice(0,60)} : null; }""")
            except Exception:  # noqa: BLE001
                estado = None
            print(f"  intento {intento + 1}: {estado}")
            if estado and estado["ready"] > 0 and not estado["paused"]:
                break
            if estado:
                try:
                    caja = await pagina.evaluate(
                        """() => { const v = document.querySelector('video');
                             if (!v) return null; const r = v.getBoundingClientRect();
                             return {x: r.x + r.width/2, y: r.y + r.height/2}; }""")
                    if caja:
                        await pagina.mouse.click(caja["x"], caja["y"])
                except Exception:  # noqa: BLE001
                    pass
                for tecla in ("k", " ", "Enter"):
                    try:
                        await pagina.keyboard.press(tecla)
                        break
                    except Exception:  # noqa: BLE001
                        continue
                try:
                    await pagina.evaluate(
                        """() => { const v = document.querySelector('video');
                             if (!v) return; v.muted = true;
                             const pr = v.play(); if (pr && pr.catch) pr.catch(() => {}); }""")
                except Exception:  # noqa: BLE001
                    pass

        # Texto de error del player, si lo hubiera
        try:
            texto_pagina = (await pagina.evaluate("document.body.innerText"))[:400]
            if "no disponible" in texto_pagina.lower():
                print("  AVISO: el player dice 'Vídeo no disponible'")
                print("   ", texto_pagina[:160].replace("\n", " | "))
        except Exception:  # noqa: BLE001
            pass

        # Distinguir anuncio de capítulo por la duración del vídeo.
        # Un anuncio dura < 5 min; el capítulo, mucho más.
        duracion = None
        for _ in range(30):
            try:
                duracion = await pagina.evaluate(
                    """() => { const v = document.querySelector('video');
                         return v && isFinite(v.duration) ? Math.round(v.duration) : null; }""")
            except Exception:  # noqa: BLE001
                duracion = None
            if duracion and duracion > 300:
                break
            await asyncio.sleep(2)
        print("  duración detectada:", duracion, "s")

        if duracion and duracion <= 300:
            # Sigue el anuncio: se descarta lo capturado y se espera al capítulo
            print("  parece un anuncio; descarto lo capturado y espero al capítulo")
            ids_anuncio = {m for u in todas for m in re.findall(r"_video_(\d+)", u)}
            peticiones.clear()
            todas.clear()
            for intento in range(100):
                await asyncio.sleep(3)
                try:
                    duracion = await pagina.evaluate(
                        """() => { const v = document.querySelector('video');
                             return v && isFinite(v.duration) ? Math.round(v.duration) : null; }""")
                except Exception:  # noqa: BLE001
                    duracion = None
                ids_ahora = {m for u in todas for m in re.findall(r"_video_(\d+)", u)}
                nuevos = ids_ahora - ids_anuncio
                if intento % 5 == 0:
                    print(f"    esperando capítulo: dur={duracion} ids={sorted(ids_ahora)}")
                if (duracion and duracion > 300) or (nuevos and not peticiones):
                    print("  empieza el capítulo:", duracion, "s | ids nuevos:", sorted(nuevos))
                    break
            # Un momento para que pida manifiesto y licencia del capítulo
            await asyncio.sleep(10)

        # Esperar pistas o licencia del contenido real
        for _ in range(max(6, segundos)):
            await asyncio.sleep(2)
            if peticiones:
                await asyncio.sleep(4)
                break

        try:
            print("  url:", pagina.url[:110])
            print("  titulo:", (await pagina.title())[:90])
            estado_final = await pagina.evaluate(
                """() => { const v = document.querySelector('video');
                     return v ? {ready: v.readyState, paused: v.paused,
                                 red: v.networkState,
                                 err: v.error && v.error.code} : null; }""")
            print("  estado final:", estado_final)
        except Exception as exc:  # noqa: BLE001
            print("  (sin diagnóstico:", type(exc).__name__, ")")

        print(f"  peticiones totales: {len(todas)} | interesantes: {len(peticiones)}")
        if VERBOSO:
            from urllib.parse import urlsplit as _split

            hosts: dict[str, int] = {}
            for u in todas:
                h = _split(u).netloc
                hosts[h] = hosts.get(h, 0) + 1
            print("  hosts:", sorted(hosts.items(), key=lambda kv: -kv[1])[:8])
            for u in todas[:25]:
                print("    ", u.split("?")[0][-100:])

        if not certificados:
            try:
                hallado = await buscar_certificado_js(contexto, pagina, todas)
                if hallado:
                    certificados.append(hallado)
                    print("  certificado encontrado en el JS del player")
            except Exception as exc:  # noqa: BLE001
                print("  sin certificado en JS:", type(exc).__name__)

        await contexto.close()
        if navegador is not None:
            await navegador.close()
        if proceso_chrome is not None:
            try:
                proceso_chrome.terminate()
            except Exception:  # noqa: BLE001
                pass

    resumen = resumir(url, peticiones, certificados[0] if certificados else "")
    print("  peticiones:", len(todas),
          "| manifiesto:", "sí" if resumen["manifest"] else "no",
          "| pistas:", len(resumen["media"]),
          "| licencia:", "sí" if resumen["license"] else "no",
          "| cert:", "sí" if resumen.get("service_cert") else "no")
    return resumen


async def buscar_certificado_js(contexto, pagina, urls: list[str]) -> str:
    """Busca el certificado de servicio (blob base64 que empieza por CAEB) en el JS."""
    import base64 as b64
    import re as _re

    candidatas = [u for u in urls if ".js" in u.split("?")[0].lower()]
    try:
        scripts = await pagina.evaluate(
            "() => [...document.scripts].map(s => s.src).filter(Boolean)")
        candidatas += [u for u in scripts if u not in candidatas]
    except Exception:  # noqa: BLE001
        pass

    vistos: set[str] = set()
    for url in candidatas[:40]:
        if url in vistos:
            continue
        vistos.add(url)
        try:
            resp = await contexto.request.get(url, timeout=30000)
            if not resp.ok:
                continue
            texto = await resp.text()
        except Exception:  # noqa: BLE001
            continue
        for trozo in _re.findall(r"[A-Za-z0-9+/]{400,}={0,2}", texto):
            if not trozo.startswith("CAEB"):
                continue
            try:
                crudo = b64.b64decode(trozo + "=" * (-len(trozo) % 4))
            except Exception:  # noqa: BLE001
                continue
            if crudo[:2] == b"\x08\x01" and len(crudo) < 8192:
                return b64.b64encode(crudo).decode()
    return ""


def resumir(url: str, peticiones: list[dict], cert_b64: str = "") -> dict:
    manifest = ""
    license_url = ""
    service_cert = ""
    media: list[str] = []
    license_headers: dict = {}
    service_cert: str = ""

    for p in peticiones:
        u = p["url"]
        low = u.lower().split("?", 1)[0]
        if not manifest and es_manifiesto(u):
            manifest = u
        if not service_cert and any(k in u.lower() for k in CERT_HINTS):
            service_cert = u
        if not license_url and any(k in u.lower() for k in LICENSE_HINTS):
            license_url = u
            license_headers = {k: v for k, v in p["headers"].items()
                               if k.lower() in ("authorization", "user-agent",
                                                "referer", "origin", "content-type")}
        if any(low.endswith(e) for e in MEDIA_HINTS):
            if all(u.split("?", 1)[0] != m.split("?", 1)[0] for m in media):
                media.append(u)

    # Preferir pistas de vídeo/audio de Prime; descartar otras cosas.
    principales = [u for u in media if "_video_" in u.lower() or "_audio_" in u.lower()]
    if principales:
        media = principales

    return {"manifest": manifest, "license": license_url, "media": media[:6],
            "service_cert": service_cert,
            "service_cert_b64": cert_b64,
            "license_headers": license_headers, "url": url,
            "peticiones": len(peticiones)}


# --------------------------------------------------------------------------
# Panel (sin dependencias: urllib)
# --------------------------------------------------------------------------
class Cliente:
    def __init__(self, base: str, token: str = ""):
        self.base = base.rstrip("/")
        self.token = token

    def _cabeceras(self) -> dict:
        cab = {"Content-Type": "application/json"}
        if self.token:
            cab["x-debug-token"] = self.token
        return cab

    def get(self, ruta: str) -> dict:
        peticion = urllib.request.Request(self.base + ruta, headers=self._cabeceras())
        with urllib.request.urlopen(peticion, timeout=30) as respuesta:
            return json.loads(respuesta.read().decode("utf-8"))

    def post(self, ruta: str, datos: dict) -> dict:
        cuerpo = json.dumps(datos).encode("utf-8")
        peticion = urllib.request.Request(self.base + ruta, data=cuerpo,
                                          headers=self._cabeceras(), method="POST")
        with urllib.request.urlopen(peticion, timeout=60) as respuesta:
            return json.loads(respuesta.read().decode("utf-8"))


def api(base: str, token: str) -> Cliente:
    return Cliente(base, token)


def pendientes(cliente: Cliente) -> list[dict]:
    return cliente.get("/api/capturas/pendientes").get("tareas") or []


def enviar(cliente: Cliente, target: str, payload: dict) -> dict:
    return cliente.post("/api/captura", {"target": target, "payload": payload})


def objetivo(url: str) -> str:
    m = re.search(r"amzn1\.dv\.gti\.[0-9a-fA-F-]+", url)
    return m.group(0) if m else url


def main() -> int:
    ap = argparse.ArgumentParser(description="Agente de captura de SerieDash")
    ap.add_argument("--api", required=True, help="URL del panel, ej. http://192.168.1.200:8090")
    ap.add_argument("--cookies", help="cookies.txt o JSON con la sesión")
    ap.add_argument("--perfil", help="perfil de Chrome ya logueado (cerrado)")
    ap.add_argument("--token", default="", help="token si lo pusiste en Ajustes")
    ap.add_argument("--capitulo", help="URL del capítulo a capturar (una vez)")
    ap.add_argument("--auto", action="store_true", help="procesar pendientes en bucle")
    ap.add_argument("--segundos", type=int, default=25)
    ap.add_argument("--cdp", action="store_true",
                    help="lanza Chrome aparte y se conecta por CDP (sin flags de automatizacion)")
    ap.add_argument("--perfil-copia", action="store_true",
                    help="copia tu perfil de Chrome (sesion + Widevine) y lo usa")
    ap.add_argument("--refrescar-perfil", action="store_true",
                    help="vuelve a copiar el perfil")
    ap.add_argument("--verboso", action="store_true",
                    help="muestra todas las peticiones (para depurar)")
    ap.add_argument("--lento", action="store_true",
                    help="espera más (red lenta o player que tarda)")
    args = ap.parse_args()
    global VERBOSO
    VERBOSO = bool(args.verboso)
    if args.lento:
        args.segundos = max(args.segundos, 60)

    cookies = leer_cookies(args.cookies) if args.cookies else []
    if not cookies and not args.perfil:
        print("Aviso: sin --cookies ni --perfil; probablemente no haya sesión.")

    cliente = api(args.api, args.token)

    if args.capitulo:
        print("Capturando", args.capitulo)
        cap = asyncio.run(capturar(args.capitulo, cookies, args.perfil, args.segundos,
                                   args.perfil_copia, args.refrescar_perfil, args.cdp))
        print("  manifiesto:", "sí" if cap["manifest"] else "no",
              "| pistas:", len(cap["media"]), "| licencia:", "sí" if cap["license"] else "no")
        if not (cap["manifest"] or cap["media"]):
            print("  No se capturó nada. ¿Está la sesión iniciada y el vídeo reproduciendo?")
            return 2
        print("  enviado:", enviar(cliente, objetivo(args.capitulo), cap))
        return 0

    if not args.auto:
        print("Nada que hacer: usa --capitulo URL o --auto")
        return 1

    print("Agente en marcha. Ctrl+C para salir.")
    vistos: set[int] = set()
    while True:
        try:
            tareas = pendientes(cliente)
        except Exception as exc:
            print("  no puedo consultar el panel:", exc)
            time.sleep(10)
            continue
        for tarea in tareas:
            if tarea["id"] in vistos:
                continue
            print(f"[{time.strftime('%H:%M:%S')}] capturando {tarea['url'][:80]}")
            try:
                cap = asyncio.run(capturar(tarea["url"], cookies, args.perfil, args.segundos,
                                           args.perfil_copia, args.refrescar_perfil, args.cdp))
            except Exception as exc:
                print("  fallo:", exc)
                try:
                    cliente.post("/api/captura/fallo",
                                 {"id": tarea["id"], "error": str(exc)[:300]})
                except Exception:
                    pass
                vistos.add(tarea["id"])
                continue
            if not (cap["manifest"] or cap["media"]):
                print("  sin pistas; se reintentará en la próxima pasada")
                continue
            print("  enviado:", enviar(cliente, tarea["target"], cap))
            vistos.add(tarea["id"])
        time.sleep(5)


if __name__ == "__main__":
    raise SystemExit(main())
