# SerieDash

Panel web para gestionar series de varias plataformas: catálogo, suscripciones,
comprobación semanal de capítulos nuevos y cola de descargas con progreso en vivo.

- Backend: FastAPI + SQLite + APScheduler.
- Descargas: `yt-dlp` + `ffmpeg` dentro del contenedor.
- UI: HTML server-side + un poco de JS para refrescar la cola. Sin build de Node.

## Arranque (Windows + Docker Desktop)

```powershell
cd dashboard
docker compose up -d --build
```

Abre `http://localhost:8090`. Los datos quedan en `dashboard/data` (base de datos,
cookies y series descargadas).

Para actualizar yt-dlp cuando una plataforma cambie:

```powershell
docker compose build --no-cache
docker compose up -d
```

## Primeros pasos

1. **Atresplayer**: doble clic en `exportar_cookies.bat` (junto a
   `iniciar.bat`), elige el navegador y listo: deja
   `data/cookies/atresplayer.txt`. La app lo detecta sola, sin configuración.
   Alternativa sin scripts: exporta con la extensión *Get cookies.txt LOCALLY* y
   súbelo en *Ajustes → Plataformas → Atresplayer → Subir cookies*. Sin cookies
   el catálogo se lista, pero la descarga falla con aviso.
2. **Añadir serie**: pega la URL de la serie, temporada o capítulo (Atresplayer) o
   de la ficha del programa (RTVE). El plugin enumera temporadas y capítulos.
3. **Perfil**: calidad (480/720/1080), audio, subtítulos y temporada de inicio.
4. **Cola**: al añadir una serie no se descarga nada (el catálogo puede ser
   enorme). Pulsa *Descargar pendientes* en la ficha, o espera: la comprobación
   semanal encola solo los capítulos que aparezcan a partir de ese momento.
5. **Semanal**: por defecto lunes a las 04:00 (Europe/Madrid). Se cambia en
   Ajustes con un cron de 5 campos. Cada pasada compara la lista remota con la
   base de datos y encola solo lo nuevo.
6. **Control Auto** (Biblioteca y Panel): *▶ Activo* = cron + descarga
   automática (si está marcada en Ajustes) · *⏸ Pausa* = sin escaneos ni
   encolado automático, la cola actual termina · *⏹ Parar* = cancela la cola
   (pendientes y en curso), pone `auto_download=0` y no descarga nada hasta
   volver a Activo o Pausa. Se guarda en el ajuste `auto_mode`. En
   instalaciones nuevas `auto_download` empieza desactivado.
7. **Auto por serie** (columna *Auto-descarga* de Biblioteca y botón en la ficha):
   *▶ Auto: activo* / *⏸ Auto: pausada*, guardado en `series.monitored`. Una serie
   se encola sola solo si Auto global = Activo, `auto_download=1` y la serie está
   activa. Pausada se sigue comprobando (lista de capítulos y aviso de nuevos)
   pero no encola nada; *Bajar* y *Descargar pendientes* a mano siguen
   funcionando. En series de solo aviso el botón pausa la comprobación y los avisos.

## Torrents y eD2k (WolfTorrent + HispaShare)

La sección **Torrents** (`/torrents`) es un camino alternativo al streaming:
lee subidas nuevas y búsquedas de **WolfTorrent** (**Torrent**) y **HispaShare**
(**eMule** / eD2k), deja **elegir** qué bajar, **filtrar por
resolución/fuente/códec**, permite **seguir títulos o grupos de versión/calidad**
para avisar de capítulos nuevos y prepara los enlaces para **eMule/aMule** o
**Transmission**.

1. **Catálogo** (`/torrents`): listado visual por **carátula, título y año**,
   separado en **Series** y **Películas**. Cada tarjeta es un título con sus
   protocolos (**Torrent** / **eMule**), webs, año y versiones. Al abrir una
   tarjeta se ve la ficha agregada: para series, cada versión/calidad con
   **Seguir grupo** / **+ Auto**; para películas, secciones **Torrent** y
   **eMule**.
2. **HispaShare**: copia el token de <https://www.hispashare.org/token/> (con
   la sesión iniciada) y pégalo en *Ajustes → Torrents / eD2k*. Sin token solo
   se lee WolfTorrent. El token también se puede dejar en `data/hispa_token.txt`.
3. **Escanear**: pulsa *Escanear ahora* en `/torrents` o espera al escaneo
   automático (cada 30 min por defecto).
4. **Elegir**: en **Novedades** (`/torrents/novedades`) o **Buscar**, *Bajar*
   encola un capítulo/versión; *Ver releases* abre la ficha del ítem; *Seguir*
   avisa de lo que aparezca después. En cada grupo (p. ej. «HDTV-1080p» o
   «Reescalado IA 1080p · x265-AAC · Locarro») están **Seguir grupo** y
   **+ Auto**: sigue solo esa versión/calidad y, si quieres, auto-descarga sus
   capítulos nuevos.
5. **Filtrar**: en Catálogo/Novedades/Buscar, el desplegable **Calidad** permite
   marcar resolución (4K/1080p/720p/480p/SD), fuente (HDTV, WEBRip, WEB-DL,
   BluRay, MicroHD…) y códec (x264/x265). Varias etiquetas de la misma dimensión
   son OR; dimensiones distintas se combinan con AND. El catálogo añade filtros
   por fuente, **Torrent / eMule**, días, orden y texto.
6. **Cola**: en `/torrents/cola` marca varias filas, pulsa **Copiar
   seleccionados** y, tras pegarlos en eMule, **Marcarlas como bajando** para que
   no vuelvan a la cola. Cada fila tiene también **✓ Bajando**, **↺ Volver a la
   cola**, **Copiar eD2k** y **Exportar** `.ed2k`; importa un `.torrent` o envía
   a Transmission si lo tienes configurado.
7. **Siguiendo**: CRUD completo en tabla: crear, ver, editar (título base,
   etiqueta del grupo, calidad, Auto y estado), activar/pausar Auto, pausar,
   marcar vistos y quitar.

- **WolfTorrent** exige Cloudflare Turnstile para el `.torrent`: la app te
  lleva a la ficha (*Abrir*); descárgalo allí y súbelo con *Importar un
  .torrent* para enviarlo a Transmission.
- **HispaShare** da los enlaces `ed2k` directamente; con cliente *eMule/aMule*
  se envían con `amulecmd`, o se exportan como `.ed2k`.
- **Transmission** se configura en *Ajustes → Torrents / eD2k* (URL RPC,
  usuario/contraseña) y se prueba con *Probar Transmission*.
- Límites: cuota de 250 peticiones/hora en HispaShare; Turnstile no se
  automatiza; `amulecmd` no se ha probado contra un aMule real.
- Detalles, rutas, tests y próximos pasos: [`docs/torrents.md`](docs/torrents.md).

## Cookies paso a paso

`exportar_cookies.bat` usa `yt-dlp` para leer el perfil por defecto del navegador
y filtra solo las cookies de `atresplayer.com`:

- Descarga `yt-dlp.exe` a `tools\` la primera vez (necesita internet).
- Pregunta el navegador: Chrome, Edge, Firefox, Brave, Opera o Vivaldi.
- Escribe `data/cookies/atresplayer.txt` y muestra cuántas cookies ha guardado.
- No hay que reiniciar el contenedor: el archivo está montado.

También vale un **JSON exportado con Cookie-Editor** (`www.atresplayer.com_cookies.json`
o similar): súbelo en *Ajustes → Plataformas → Atresplayer → Subir cookies* y la
app lo detecta igual. Formatos aceptados: `cookies.txt` (Netscape) y JSON de
Cookie-Editor/EditThisCookie.

También puedes subir cookies de **cualquier** plataforma (Netflix, Amazon, Disney+…)
desde Ajustes: se guardan y se muestra cuántas hay, útil para pruebas. Ojo: en las
de solo seguimiento no habilitan descarga, solo se almacenan.

Si falla con "database is locked", cierra el navegador y repite. En Chrome/Edge
127+ el cifrado *App-Bound* puede impedir la lectura: usa Firefox o la extensión.

## Elegir qué descargar

En la ficha de cada serie, marca los capítulos (o la temporada entera) y pulsa
*Descargar seleccionados*. También hay *Descargar pendientes* para todo lo que
falte, y por capítulo suelto. Nada se encola solo al añadir la serie.

El puerto por defecto es 8090. Si está ocupado:

```powershell
set SERIEDASH_PORT=8095
iniciar.bat
```

## Descargados y emisiones

- **Copiar URL**: botón en la biblioteca y en la ficha de serie; copia al portapapeles
  la URL de la plataforma (Atresplayer, RTVE, TVmaze...).
- **Marcar descargado**: en la ficha (columna *Descargado*) o desde el listado
  *Pendientes*. Sirve para capítulos que bajaste por fuera: la app no vuelve a
  contarlos como pendientes.
- **Pendientes** (`/pendientes`): todos los capítulos ya emitidos o disponibles que
  no están descargados ni marcados. Los de fecha futura quedan fuera y en la ficha
  salen con la etiqueta *próximo*.
- Un capítulo descargado por la app queda marcado solo; su marca no se puede quitar
  (el archivo existe).

## Notificaciones

Ajustes → *Notificaciones Telegram*: token del bot y chat ID. El cron envía un
mensaje con la lista de capítulos nuevos de cada serie (también de las de solo
seguimiento como Netflix o Disney+). Hay botón de prueba.

## Plataformas (foco)

SerieDash está centrado en televisión española en abierto / catch-up:

| Plataforma | Canales típicos | Descarga |
|---|---|---|
| **Atresplayer** | Antena 3, laSexta, Neox, Nova, Mega, Atreseries | API + cookies → HLS |
| **RTVE Play** | La 1, La 2, Clan, 24h… | yt-dlp |
| **Mitele** | Telecinco, Cuatro, FDF… | yt-dlp |

Netflix, Disney+, Prime, Max, etc. quedan **fuera del foco** (desactivadas en
alta). El código DRM legado puede seguir en el repo, pero el panel no las ofrece.

## Añadir una plataforma

Dos pasos:

1. Crea `app/plugins/miplataforma.py` con una clase que herede de `BasePlugin` e
   implemente `browse(url)` (devuelve `SeriesInfo` con sus `EpisodeInfo`) y, si
   aplica, `resolve(series, episode)` (devuelve la URL que entiende yt-dlp).
2. Regístrala en `app/plugins/__init__.py` y añade la fila en `PLATFORMS` de
   `app/db.py`.

El resto (BD, cola, perfiles, UI, cron) es automático.

## Estructura

```
dashboard/
  app/
    main.py          rutas y vistas
    service.py       alta de series, diff de capítulos, cola
    downloader.py    workers y progreso
    scheduler.py     cron semanal
    db.py            SQLite + semillas
    plugins/         atresplayer, ytdlp, tvmaze
    templates/       UI
  data/              volumen (app.db, cookies/, Series/)
```

Salida de descargas:

```
data/Series/<serie>/Season X/<serie> - S0XE0X - <capitulo>.mp4
data/Series/<serie>/Season X/<serie> - S0XE0X - <capitulo>.es.vtt
```

## API rápida

- `GET /api/queue` — cola y contadores en JSON.
- `GET /health` — estado.
- `POST /check-all` — lanza la comprobación de todas las series.

## Notas

- Sin autenticación: pensado para LAN. Si lo expones fuera, ponle un proxy con
  basic auth o Tailscale.
- La cola sobrevive a reinicios: los trabajos a medias vuelven a `pending` y
  yt-dlp reanuda los `.part`.
- Si una plataforma cambia su web, el fallo aparece en la cola con el mensaje de
  yt-dlp y el capítulo queda en `error` para reintentar.

## DASH con DRM (Prime Video, Disney+ y cualquier plataforma con MPD)

Estas plataformas no las puede bajar `yt-dlp`: el vídeo va cifrado con Widevine.
El panel trae su propio camino:

1. **CDM**: deja `device.wvd` o la pareja `client_id.bin` + `private_key.pem` en
   `cdms/` (raíz del repo) o define `CDM_DIR`. Sin CDM válido no hay claves.
2. **Ajustes → Plataformas → la que corresponda (Prime Video, Disney+ o genérica)**:
   - *URL de licencias* (obligatoria): la del servidor Widevine de la plataforma.
   - *PSSH* (opcional): solo si el manifiesto no lo trae.
   - *Cabeceras extra* (opcional): JSON con `Authorization`/`X-…` si la licencia
     los exige.
   - *Cookies*: sube el `cookies.txt` de tu sesión (formato Netscape o JSON).
3. **Añadir**: pega la URL del manifiesto `.mpd` del capítulo. Ponle nombre con un
   fragmento: `https://…/manifest.mpd#Mi serie T1E1`.
4. **Descargar** el capítulo desde su ficha. La cola muestra el progreso real.

Qué hace por dentro:

- Baja el MPD y saca el PSSH (base64 o `default_KID`).
- Pide el challenge a la licencia con tus cookies/cabeceras y obtiene las claves
  con `pywidevine`.
- Descarga init + segmentos **conservando el cifrado** (`app/dash.py`): ffmpeg
  descarta las cajas `senc/tenc` al remuxear y el resultado ya no se puede
  descifrar.
- Descifra pista a pista con ffmpeg (clave a clave, comprobando que el vídeo
  decodifica) y `mp4decrypt` como respaldo, y une vídeo+audio en MP4.

### Cómo usarlo con cualquier plataforma (flujo general)

El panel no adivina nada: necesita **manifiesto** y **licencia**. Se capturan una
vez por capítulo y se pegan; el resto es automático.

1. **Cookies**: Ajustes → plataforma → subir `cookies.txt` o JSON. Verás
   «N de dominio».
2. **Licencia (automático)**: reproduce 30 s el capítulo, en Red haz clic derecho
   → *Save all as HAR with content*, y en Ajustes → plataforma → **Importar HAR**.
   El panel detecta licencia, cabeceras, cookies y el manifiesto, y te deja el
   formulario de alta prerelleno. Si prefieres ir a mano, también acepta el
   *Copy as cURL* de la petición de licencia.
3. **Manifiesto**: filtra `mpd` (o `nflxvideo`, `manifest`), copia la URL del
   `.mpd` y pégala en *Añadir* con nombre: `<url>#Mi serie T1E1`.
4. **Descargar** desde la ficha del capítulo.

Plataformas DRM incluidas, cada una con su configuración independiente:

- *Prime Video (DASH con DRM)*
- *Disney+ (DASH con DRM)*
- *DRM genérico (DASH)* para cualquier otra que exponga MPD + licencia

### Laboratorio (/lab)

Página para probar sin tocar la biblioteca:

- **Petición HTTP**: método, cabeceras (JSON) y cuerpo; devuelve estado, tipo,
  tamaño y vista previa. Sirve para comprobar si una URL de licencia responde 200
  con binario o si un manifiesto se puede bajar.
- **Probar catálogo**: lista capítulos de una ficha (Prime por página pública,
  Disney/Max por captura).
- **Probar captura**: abre el reproductor con Chromium y enseña manifiesto,
  licencia y número de peticiones.
- **Probar descarga**: añade la serie y encola de verdad; debajo se ven los
  últimos trabajos con archivo y tamaño para saber si descargó.

### Depuración (página /debug y API)

- `GET /debug`: estado de las plataformas DRM (licencia/deviceID/certificado, con
  valores ocultos), últimos 15 trabajos con su error, informes guardados y el log
  en vivo. Nunca muestra cookies ni claves.
- `POST /debug/report` (formulario) o `POST /api/debug` con JSON
  `{"name":"prime_playback","data":{...}}`: guarda el informe en `/data/reports`
  y aparece en la página.
- `GET /api/debug`: lista de informes + últimas 120 líneas de log.
- Si defines `debug_token` en Ajustes, la API exige `x-debug-token`.
- Cuando la reproducción de Prime no trae pistas, el panel guarda el volcado
  automáticamente y el error enlaza al informe.

### Novedades (televisión española)

Página **Novedades**: emisiones recientes / próximas de Atresplayer, RTVE y
Mitele, más lo emitido en tu biblioteca (30 días) con botón de descarga.

Fuentes (sin cookies):

1. **Atresplayer U7D** — grabaciones de los últimos días por canal (A3, laSexta…).
2. **RTVE Play API** — vídeos recientes con programa (filtra informativos puros).
3. **TVmaze** `/schedule?country=ES` — parrilla con red (TVE, Antena 3, Cuatro…).

Filtros ±1/3/7 días y por plataforma. Desde cada tarjeta se puede abrir o
**Añadir serie** si hay URL de ficha.

Las fuentes se piden en paralelo y en segundo plano: el rango ±3 se calienta al
arrancar y cada 5 min (mientras alguien haya mirado Novedades en las últimas 3 h).
La página sirve siempre lo guardado al momento (aunque tenga más de 15 min) y lo
refresca detrás; ±1 sale del mismo ±3. Solo en frío (p. ej. ±7 por primera vez)
muestra «Descargando parrillas…» y se recarga sola. Tiempos por fuente en /debug.

### Alta automática: pega el enlace

*Añadir* tiene un campo único: pegas cualquier enlace y el panel detecta la
plataforma por el dominio (`app/router.py`).

| Enlace | Qué hace |
|---|---|
| `primevideo.com/detail/…` o su ID corto | catálogo completo de la temporada |
| `.mpd` o pistas `.mp4` | descarga DRM genérica |
| `atresplayer.com`, `rtve.es`, `mitele.es` | plugins existentes |
| `max.com` / `hbomax.com` | plataforma Max (descarga vía HAR) |
| `netflix.com` | aviso: MSL aún no soportado |
| Disney+ | aviso: entrega HLS, pendiente |
| Filmin, Movistar, SkyShowtime | aviso: pendientes |

## Estado por plataforma

| Plataforma | Catálogo automático | Descarga |
|---|---|---|
| Prime Video | sí, pegando la ficha (público) | sí: pide reproducción + licencia |
| Max / HBO | no: requiere HAR de la ficha | sí: el HAR da MPD + licencia |
| Disney+ | no | no: sirve HLS (`.m3u8`), falta soporte |
| Netflix | no | no: MSL |
| Atresplayer / RTVE / Mitele | sí (plugins propios) | sí (yt-dlp) |

El importador de HAR puntúa candidatos: prefiere `.mpd` sobre `.m3u8`, detecta
`obtain-license`/`widevine` como licencia y guarda el certificado de servicio
(`playback-certs/widevine.bin`) cuando aparece.

### Catálogo automático de Prime

Pega en *Añadir* la URL de la ficha (`https://www.primevideo.com/detail/amzn1.dv.gti…`)
y el panel lista temporada, capítulos y sus títulos. Sale de la página pública de
Prime (`dv-web-page-hydration-data`), sin cookies.

Al pulsar **Descargar** en un capítulo, el panel pide la reproducción a Prime
(`GetPlaybackResources`) con tus cookies y el `deviceID`, recibe las pistas y la
URL de licencia de ese capítulo, y sigue solo: descarga, pide claves, descifra y
une.

El `deviceID` se guarda automáticamente al importar el cURL/HAR de la licencia
(o se escribe a mano en Ajustes). Si la reproducción falla, arranca el contenedor
con `PRIME_DEBUG=1` para guardar `/data/prime_playback.json` y poder ajustar el
parser.

### Agente local de captura (recomendado para Prime/Disney/Max)

El Chromium del contenedor **no tiene Widevine**, así que no puede arrancar el
reproductor. La solución es `tools/agente_captura.py`, que corre en tu PC y usa
**tu Chrome real**:

1. El panel, al no poder capturar, deja una **petición de captura** y el trabajo
   falla con un aviso claro.
2. El agente consulta `GET /api/capturas/pendientes`, abre el capítulo con Chrome,
   pulsa play y captura manifiesto/pistas y licencia.
3. Envía todo a `POST /api/captura`; el panel guarda la captura **y reencola el
   capítulo**, que se descarga solo.

```bash
python -m pip install playwright      # usa tu Chrome, no descarga navegadores
python tools/agente_captura.py --api http://192.168.1.200:8090 --cookies prime.json --auto
```

Las capturas caducan a los 30 minutos; si expiran se vuelven a pedir.
El agente admite `--perfil "C:\Users\PC\AppData\Local\Google\Chrome\User Data"`
para usar tu sesión ya abierta (con Chrome cerrado).

### Automatización con navegador (Prime, Disney+, Max)

Los reproductores generan manifiesto y licencia desde su JavaScript, con tokens
que no salen en ninguna API fija. Para que no haya que copiar nada, el panel
levanta un Chromium headless con tus cookies, abre el capítulo, pulsa play y se
queda con lo que pide el reproductor (`app/browser_capture.py`).

- **Prime**: si `GetPlaybackResources` responde `PRS.InvalidRequest`, se abre el
  `detail` del capítulo y se capturan manifiesto y licencia.
- **Disney+ / Max**: al añadir la serie se captura el JSON de la ficha para listar
  capítulos; al descargar, se captura la reproducción.
- Requiere `playwright` + Chromium (ya en el Dockerfile). La imagen crece ~400 MB.
  Ajusta el tiempo de reproducción con `CAPTURE_PLAY_SECONDS` (por defecto 18 s).
- Cada captura queda como informe en `/debug` (`captura`), útil para depurar.

### Varios audios y subtítulos en un solo fichero

- `audio` y `subs` del perfil aceptan listas separadas por comas (`es,en`);
  vacío o `any` significa todas.
- La sonda `app/mp4probe.py` lee `hdlr`/`mdhd` del MP4: clasifica cada pista
  (vídeo/audio/subtítulo) y saca su idioma, así que las etiquetas salen bien.
- Se unen con ffmpeg en **MKV** cuando hay más de un audio o subtítulos, y en MP4
  cuando solo hay uno. Los subtítulos se convierten a SRT al incrustarlos.
- En DASH se bajan las pistas de texto del propio manifiesto; en pistas directas
  se aceptan URLs `.vtt/.ttml/.srt` (o ficheros locales) junto a las de vídeo.

### Pistas MP4 directas (así sirve Prime)

Prime no siempre entrega un `.mpd`: el reproductor pide pistas sueltas
(`..._video_6.mp4`, `..._audio_1.mp4`) ya cifradas con CENC. El panel las acepta
también:

- Pega una o varias URLs de pista separadas por espacios, con `#Titulo` al final.
- Descarga cada pista, **saca el PSSH del propio MP4** (elige el de Widevine,
  porque estos ficheros suelen traer PlayReady y Widevine juntos), pide las
  claves, descifra y une vídeo+audio.
- Hace falta la URL de licencias, igual que con un `.mpd`.

**Netflix no entra por aquí**: su reproductor usa MSL, donde manifiesto y licencia
viajan juntos y cifrados en `licensedmanifest`, así que no existe una URL `.mpd`
que copiar. Para Netflix hace falta un cliente MSL aparte.

### Diagnóstico sin el panel

```bash
# dentro del contenedor
docker exec -it seriedash python tools/drm_doctor.py \
  --mpd "<url .mpd>" --license "<url licencias>" \
  --cookies /data/cookies/prime.txt --download /data/prueba
```

También acepta los cURL pegados tal cual:

```bash
docker exec -it seriedash python tools/drm_doctor.py \
  --mpd-curl "curl 'https://…/manifest.mpd?…'" \
  --license-curl "curl 'https://…/license' -H 'Cookie: …'"
```

Comprueba CDM → manifiesto → PSSH → licencia → claves y, con `--download`, baja y
descifra el capítulo. Es la forma rápida de ver si el fallo es de cookies, de
región o de CDM.

### Límites reales

- L3 da máximo 720p/1080p según título; 4K requiere L1 (hardware).
- Las URLs `.mpd` y las licencias caducan: si falla con 403, vuelve a copiarlas.
- Si la licencia devuelve 400/403, revisa cookies, cabeceras y que el CDM no esté
  bloqueado por la plataforma.

## Tamaño del proyecto

El código pesa menos de 1 MB; lo grande son los binarios y el entorno local:

| Ruta | Tamaño | Qué es |
|---|---|---|
| `.venv/` | ~85 MB | dependencias de Python para ejecutar sin Docker |
| `tools/ffmpeg` | 77 MB | ffmpeg estático para macOS |
| `tools/mp4decrypt` | 1,8 MB | Bento4, descifrado CENC |
| `app/`, `docs/`, `data/` | < 1 MB | código y datos |

Si usas **Docker**, puedes borrar `.venv/` y `tools/ffmpeg` + `tools/mp4decrypt`:
la imagen ya trae `ffmpeg` y `mp4decrypt`, y el panel los busca en el `PATH`.
