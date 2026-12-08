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
import json
import os
import re
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

import urllib.error
import urllib.request

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")

VERBOSO = False

MANIFEST_HINTS = (".mpd", ".m3u8", "/dm/", "manifest")
LICENSE_HINTS = ("license", "widevine", "obtain-license", "drm-proxy")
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
                   refrescar: bool = False) -> dict:
    from playwright.async_api import async_playwright

    peticiones: list[dict] = []
    todas: list[str] = []

    async with async_playwright() as pw:
        navegador = None
        contexto = None

        if copia_perfil:
            origen = Path(perfil or (Path(os.environ.get("LOCALAPPDATA", "")) /
                                     "Google/Chrome/User Data"))
            destino = Path(os.environ.get("TEMP", ".")) / "seriedash-perfil"
            print(f"  copiando perfil {origen} -> {destino}")
            perfil = str(copiar_perfil(origen, destino, refrescar))

        # Chrome real (tiene Widevine). Si no está, Edge también sirve.
        canales = ["chrome", "msedge", None]
        ultimo_error = None
        for canal in canales:
            try:
                if perfil:
                    contexto = await pw.chromium.launch_persistent_context(
                        perfil, channel=canal, headless=False, locale="es-ES",
                        args=["--autoplay-policy=no-user-gesture-required",
                              "--disable-blink-features=AutomationControlled"])
                else:
                    navegador = await pw.chromium.launch(
                        channel=canal, headless=False,
                        args=["--autoplay-policy=no-user-gesture-required"])
                    contexto = await navegador.new_context(locale="es-ES", user_agent=UA)
                if canal:
                    print(f"  navegador: {canal}")
                break
            except Exception as exc:  # noqa: BLE001
                ultimo_error = exc
                contexto = None
                navegador = None
                continue
        if contexto is None:
            raise RuntimeError(
                f"No encuentro Chrome ni Edge instalados ({ultimo_error}). "
                "Instala Google Chrome o usa --perfil.")
        if cookies and not perfil:
            await contexto.add_cookies(cookies)

        pagina = await contexto.new_page()

        def guardar(req) -> None:
            u = req.url
            if len(todas) < 400:
                todas.append(u)
            if any(k in u.lower() for k in MEDIA_HINTS + MANIFEST_HINTS + LICENSE_HINTS):
                peticiones.append({"url": u, "headers": dict(req.headers or {})})

        contexto.on("request", guardar)

        print(f"  abriendo {url[:90]}")
        await pagina.goto(url, wait_until="domcontentloaded", timeout=90_000)
        await asyncio.sleep(3)

        # Aceptar cookies y elegir perfil si aparece
        for texto in ("Aceptar", "Acepto", "Accept", "Entendido"):
            try:
                b = pagina.get_by_role("button", name=texto, exact=False).first
                if await b.count():
                    await b.click(timeout=2000)
                    break
            except Exception:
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
                    except Exception:
                        continue
        except Exception:
            pass

        # Pulsar reproducir (Prime usa data-testid; otros, botones de play)
        pulsado = False
        for sel in ("[data-testid='dp-atf-play-button']",
                    "a[href*='autoplay=1']",
                    "button:has-text('Reproducir')", "button:has-text('Play')",
                    "[data-testid*='play' i]", ".playIcon", ".play-button"):
            try:
                el = pagina.locator(sel).first
                if await el.count():
                    await el.click(timeout=5000)
                    print(f"  play pulsado con {sel}")
                    pulsado = True
                    break
            except Exception:
                continue
        if not pulsado:
            print("  no encontré el botón de play; intenta darle tú en la ventana")

        # Aviso de anuncios de Prime ("Continuar sin anuncios"): puede ser
        # botón, enlace o simple texto clicable.
        for texto in ("Continuar sin anuncios", "Continuar sin publicidad",
                      "Continue without ads", "Omitir anuncios", "Saltar anuncios",
                      "Saltar"):
            variantes = (
                pagina.get_by_role("button", name=texto, exact=False).first,
                pagina.get_by_role("link", name=texto, exact=False).first,
                pagina.get_by_text(texto, exact=False).first,
            )
            for elemento in variantes:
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

        # Tras el aviso, esperar a que el reproductor cargue de verdad
        try:
            for _ in range(10):
                await asyncio.sleep(2)
                if "/watch" in pagina.url or await pagina.evaluate(
                        "() => !!document.querySelector('video')"):
                    break
            print("  url tras aviso:", pagina.url[:90])
        except Exception:  # noqa: BLE001
            pass

        # Si el reproductor se abrió pero está en pausa, arrancarlo de todas las formas
        for intento in range(3):
            await asyncio.sleep(4)
            try:
                estado = await pagina.evaluate(
                    """() => { const v = document.querySelector('video');
                         return v ? {ready: v.readyState, paused: v.paused,
                                     src: (v.currentSrc||'').slice(0,60)} : null; }""")
            except Exception:  # noqa: BLE001
                estado = None
            if not estado:
                continue
            print(f"  intento {intento + 1}: video ready={estado['ready']} paused={estado['paused']}")
            if estado["ready"] > 0 and not estado["paused"]:
                break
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
                         if (!v) return; v.muted = true; const p = v.play();
                         if (p && p.catch) p.catch(() => {}); }""")
            except Exception:  # noqa: BLE001
                pass

        # Esperar a que salgan pistas o licencia
        for _ in range(max(6, segundos)):
            await asyncio.sleep(2)
            if any(any(k in p["url"].lower() for k in MEDIA_HINTS + MANIFEST_HINTS + LICENSE_HINTS)
                   for p in peticiones):
                await asyncio.sleep(4)
                break

        # Diagnóstico por consola: qué se ve y qué se ha capturado
        try:
            print("  url:", pagina.url[:110])
            print("  titulo:", (await pagina.title())[:90])
            estado = await pagina.evaluate(
                """() => { const v = document.querySelector('video');
                     return v ? {ready: v.readyState, paused: v.paused,
                                 src: (v.currentSrc||'').slice(0,60)} : null; }""")
            print("  video:", estado)
            texto = (await pagina.evaluate("document.body.innerText"))[:120].replace("\n", " | ")
            print("  texto:", texto)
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
        for peticion in peticiones[:6]:
            print("    ", peticion["url"].split("?")[0][-90:])
        estado_final = await pagina.evaluate(
            """() => { const v = document.querySelector('video');
                 return v ? {ready: v.readyState, paused: v.paused,
                             red: v.networkState, err: v.error && v.error.code} : null; }""") \
            if True else None
        print("  estado final:", estado_final)

        await contexto.close()
        if navegador is not None:
            await navegador.close()

    resumen = resumir(url, peticiones)
    print("  peticiones:", len(peticiones),
          "| manifiesto:", "sí" if resumen["manifest"] else "no",
          "| pistas:", len(resumen["media"]),
          "| licencia:", "sí" if resumen["license"] else "no")
    return resumen


def resumir(url: str, peticiones: list[dict]) -> dict:
    manifest = ""
    license_url = ""
    media: list[str] = []
    license_headers: dict = {}

    for p in peticiones:
        u = p["url"]
        low = u.lower().split("?", 1)[0]
        if not manifest and any(k in u.lower() for k in MANIFEST_HINTS):
            manifest = u
        if not license_url and any(k in u.lower() for k in LICENSE_HINTS):
            license_url = u
            license_headers = {k: v for k, v in p["headers"].items()
                               if k.lower() in ("authorization", "user-agent",
                                                "referer", "origin", "content-type")}
        if any(low.endswith(e) for e in MEDIA_HINTS):
            if all(u.split("?", 1)[0] != m.split("?", 1)[0] for m in media):
                media.append(u)

    return {"manifest": manifest, "license": license_url, "media": media[:6],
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
                                   args.perfil_copia, args.refrescar_perfil))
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
                                           args.perfil_copia, args.refrescar_perfil))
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
