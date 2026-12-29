# Torrents y eD2k (WolfTorrent + HispaShare)

Sección **Torrents** de SerieDash: un camino alternativo al streaming de
Atresplayer/RTVE/Mitele. Lee novedades y búsquedas de **WolfTorrent**
(**Torrent**) y **HispaShare** (**eMule** / eD2k), permite **elegir** qué bajar,
**filtrar por resolución/fuente/códec**, **seguir títulos o grupos de
versión/calidad** para detectar capítulos nuevos y **preparar la descarga** para
eMule/aMule o Transmission.

La entrada de la sección es el **Catálogo** (`/torrents`): listado visual por
carátula, título y año, **separado en Series y Películas**, con el protocolo
(**Torrent** / **eMule**) bien visible en cada tarjeta.

> No descarga vídeo por sí mismo ni resuelve Cloudflare Turnstile. Es una capa
> de catálogo, seguimiento y cola: guarda los enlaces, los exporta o se los
> entrega al cliente que configures.

## Puesta en marcha

1. Arranca SerieDash como siempre (`docker compose up -d --build` o el modo
   local). La sección aparece en la barra como **Torrents** (`/torrents`).
2. **HispaShare** necesita un token de la API:
   1. Inicia sesión en <https://www.hispashare.org> (el token solo se ve con
      la sesión iniciada).
   2. Abre <https://www.hispashare.org/token/> y copia el token (32 caracteres
      hexadecimales). Si esa página devuelve un token distinto cada vez que
      recargas, guarda el último: los anteriores dejan de valer y la API
      responde `401 token is missing or invalid`.
   3. Pégalo en **Ajustes → Torrents / eD2k → Token de HispaShare** y pulsa
      *Guardar ajustes de Torrents*. También puedes dejarlo en
      `data/hispa_token.txt` (una línea, sin espacios); se lee si el ajuste está
      vacío. El token es un secreto: no se sube a git ni se muestra en la UI.
   4. Pulsa **Probar HispaShare** para validarlo (debe decir «HispaShare OK ·
      cuota restante N/250»).
3. **WolfTorrent** no necesita cuenta ni token.
4. Pulsa **Escanear ahora** en `/torrents` (Catálogo) o `/torrents/novedades`, o
   espera al primer escaneo automático (arranca ~12 s después de iniciar y luego
   cada 30 min por defecto).
5. Ve a **Siguiendo** y pulsa *Buscar nuevos ahora* cuando quieras comprobar
   los seguimientos sin esperar al ciclo.

Ajustes relacionados (todos en **Ajustes → Torrents / eD2k**):

| Ajuste | Para qué |
|---|---|
| Token de HispaShare | Acceso a `api.hispashare.org`. Sin él solo funciona WolfTorrent. |
| WolfTorrent / HispaShare | Activar o desactivar cada fuente. |
| Escanear automáticamente / cada N minutos | Escaneo periódico de novedades y seguimientos (mín. 5 min). |
| Páginas HispaShare | 20 títulos por página; 2 por defecto. Más páginas gastan más cuota (250 peticiones/hora). |
| Avisar por Telegram | Reutiliza el bot de Ajustes → Telegram para avisar de lo nuevo seguido. |
| Cliente de descargas | Ninguno, Transmission o eMule/aMule. |
| URL/usuario/contraseña/carpeta de Transmission | RPC de Transmission (`/transmission/rpc` se añade solo). |
| Ruta de `amulecmd` | Para enviar eD2k a aMule con `amulecmd -c "Add <ed2k>"`. |
| Carpeta para exportar | Dónde se escriben los `.ed2k`/`.torrent`; vacío = `data/alt/outbox`. |

## Capturas

**Catálogo de series** — por carátula, título y año; una tarjeta por serie con Torrent/eMule:

![Catálogo de series](torrents_catalogo_series.png)

**Catálogo de películas** — pestaña separada, con año y protocolos:

![Catálogo de películas](torrents_catalogo_movies.png)

**Filtros de calidad** — resolución, fuente y códec, combinables con el resto de filtros:

![Filtros de calidad](torrents_filtros.png)

**Ficha de serie** — versiones/calidades agrupadas, con Torrent o eMule y Seguir grupo:

![Ficha de serie](torrents_titulo_serie.png)

**Ficha de película** — versiones separadas en Torrent y eMule:

![Ficha de película](torrents_titulo_peli.png)

**Novedades** — subidas recientes detalladas, con Torrent/eMule y releases:

![Novedades](torrents_novedades.png)

**Siguiendo** — tabla CRUD: crear, ver, editar, Auto, pausar y quitar:

![Seguimientos](torrents_siguiendo.png)

**Editar un seguimiento** — formulario en línea:

![Editar seguimiento](torrents_siguiendo_editar.png)

**Cola** — selección múltiple, copiar en bloque, marcar como bajando e importar `.torrent`:

![Cola de descargas](torrents_cola.png)

## Qué hay en cada pestaña

- **Catálogo** (`/torrents`, entrada por defecto): listado visual por
  **carátula, título y año**, con pestañas **Series** y **Películas**. Cada
  tarjeta es un **título** (no una temporada/calidad suelta): agrupa todas sus
  temporadas, versiones y fuentes. Muestra los protocolos (**Torrent** y/o
  **eMule**), las webs de origen, año, nº de capítulos/versiones, «Nuevo»,
  «Siguiendo» y avisos sin ver. Filtros: texto por título, fuente, protocolo
  (Torrent / eMule), días (24 h / 3 / 7 / 30 / todo), orden (recientes, A-Z,
  año), «Solo nuevos» y **calidad** (chips de resolución/fuente/códec).
  Al pulsar una tarjeta se abre la **ficha del título**.
  - En **Series** cuentan como serie las de tipo serie/telenovela, y los
    documentales/animaciones que traen episodios. En **Películas** van las de
    tipo película y los documentales/animaciones sin episodios. Si un mismo
    nombre existe como serie y como película (p. ej. «Verdades ocultas»), son
    dos tarjetas: una en cada pestaña.
- **Ficha de título** (`/torrents/titulo?clave=…`): cabecera con carátula,
  título, año, sinopsis, protocolos y fuentes; botón **Seguir título**. Debajo,
  para series, las **versiones/calidades agregadas** de todas las fichas
  (temporadas y fuentes), cada una con su protocolo, **Seguir grupo**, **+ Auto**
  y **Bajar versión**. Para películas, secciones separadas **Torrent** y
  **eMule** con sus versiones. Cada fila permite **Abrir/Encolar** (Torrent) o
  **Bajar/Copiar** (eMule).
- **Novedades** (`/torrents/novedades`): subidas recientes de ambas fuentes,
  ordenadas por fecha, en tarjetas detalladas con sus releases. Debajo del
  estado se muestra **Torrents del día** de WolfTorrent (fecha, nº de
  `.torrent`, tamaño y enlace al ZIP; el ZIP se baja en la web tras Turnstile).
  Filtros por fuente, tipo, días, «Solo nuevos» y **calidad**. Desde aquí se
  **sigue el título**, se **sigue un grupo concreto** o se **baja** un capítulo,
  una versión completa o un release suelto. *Ver releases* abre la ficha de ese
  ítem con todos sus archivos.
- **Buscar** (`/torrents/buscar?q=…`): consulta **a la vez** WolfTorrent y
  HispaShare y mezcla los resultados (coincidencia exacta primero). Guarda lo
  encontrado en la base local para poder seguirlo o encolarlo, y enlaza a la
  búsqueda nativa de cada web. Admite los mismos filtros de calidad.
- **Siguiendo** (`/torrents/siguiendo`): lista de títulos **y grupos de
  versión/calidad** seguidos, contador de novedades sin ver, releases
  enlazados, último chequeo, calidad para Auto (en seguimientos de título),
  botones para activar Auto, pausar, marcar vistos, quitar o ver las novedades
  del seguimiento. Los seguimientos de grupo llevan la etiqueta **Grupo** y su
  botón *Ver* enseña solo los releases de ese grupo.
- **Cola** (`/torrents/cola`): lo elegido para bajar, con estado, acciones
  (copiar eD2k/magnet, abrir ficha, exportar `.ed2k`, reintentar, cancelar,
  quitar), importación de `.torrent` y estado de Transmission.
  - **Selección múltiple**: marca las casillas de varias filas (o la cabecera
    para todas) y pulsa **Copiar seleccionados (N)** para copiar sus enlaces
    (eD2k o magnet) al portapapeles, uno por línea, y pegarlos de una vez en
    eMule (Transferencias → Director de descargas → Pegar enlaces eD2k) o en
    Transmission. Los contadores
    indican cuántas filas marcadas tienen enlace y cuántas son eD2k.
  - **Solo eD2k de seleccionados (N)**: copia únicamente los enlaces eD2k de las
    filas marcadas (ignora magnets/recordatorios sin enlace).
  - **Marcarlas como bajando**: tras copiar y pegar los enlaces en eMule, marca
    las filas seleccionadas como «bajando a mano». Dejan de estar pendientes
    (no vuelven a salir en la cola ni a mostrarse en el contador pendiente de la
    pestaña) y quedan en el historial como **Descargando** con «bajando desde
    …». También hay un botón **✓ Bajando** por fila.
  - **↺ Volver a la cola**: devuelve una fila marcada como bajando a pendiente,
    por si quieres repetirla o quitarla.
  - Al copiar un enlace (por fila o en bloque) la fila queda con «copiado
    hh:mm» y el botón de marcar se pone verde cuando todas las seleccionadas
    con enlace están copiadas; el estado se guarda en la base (`copied_at`,
    `started_at`) y no se pierde al recargar.

## Torrent o eMule: cómo se distingue

Cada tarjeta, ficha, grupo y fila de la cola lleva una insignia de protocolo:

| Insignia | Origen | Qué enlaces da | Cliente |
|---|---|---|---|
| **Torrent** (naranja) | WolfTorrent y `.torrent` importados | `.torrent` / magnet | Transmission; el `.torrent` de WolfTorrent se baja en su web tras Turnstile |
| **eMule** (azul) | HispaShare | Enlaces `ed2k` | eMule/aMule (por `amulecmd` o exportando `.ed2k`) |

- En el catálogo, una tarjeta puede llevar **las dos insignias** si el título
  existe en ambas webs; debajo se listan las webs (`WolfTorrent · HispaShare`).
- En la ficha de un título, cada grupo lleva su insignia; en películas hay
  secciones separadas **Torrent** y **eMule**.
- En **Novedades** y **Buscar** las tarjetas llevan la insignia de protocolo
  junto al nombre de la web.
- En cada release con enlaces eD2k el botón **Copiar eD2k** copia el enlace
  listo para pegar en eMule (o aMule). Si el release trae varios (vídeo +
  subtítulos), el botón se llama **eD2k (N)** y copia todos, uno por línea.
  Cada grupo/versión tiene **Copiar eD2k (N)** para todos sus archivos, y las
  películas tienen **Copiar eD2k (N)** por sección.
- En la **Cola** la fuente muestra protocolo + web; la pista de cada fila dice
  si el enlace es eD2k o magnet/.torrent.
- En **Siguiendo** se muestra `Torrent · WolfTorrent`, `eMule · HispaShare` o
  `Torrent + eMule · Ambas webs` según el seguimiento.
- El desplegable de **fuente** incluye el protocolo (`WolfTorrent · Torrent`,
  `HispaShare · eMule`, `Importados · Torrent`) y el catálogo tiene además un
  filtro **Solo Torrent / Solo eMule**.

## Cómo se leen las fuentes

### WolfTorrent

- **Novedades**: `GET /ultimos`. Se parsean las tarjetas (`.wolf-card`) y todos
  sus archivos (`.wolf-card-file`, incluidos los de «Ver más»): código de
  descarga, calidad, tamaño, fecha y URL de la ficha.
- **Búsqueda**: `GET /buscar/<q>`; la paginación de «Cargar más» se hace con
  `POST /api/catalogo` (`{url, checkpoint}` y luego `{cursor}`). El buscador
  pide 1 página por defecto.
- **Seguimientos**: además de `/ultimos`, se busca el título base y se pide la
  ficha completa (`/serie/<code>` o equivalente) para ver todos los episodios,
  incluidos los que la tarjeta esconde tras «Ver todos».
- **Búsqueda y episodios**: en los resultados de búsqueda, las series de páginas
  ≥3 solo traen 2 episodios en la tarjeta. En su ficha (o al seguir la serie) se
  pide la temporada completa; también puedes pulsar **↻ Actualizar ficha** en
  `/torrents/item/<id>` o en la ficha del título del catálogo.
- **Torrents del día**: `GET /torrents-del-dia` se parsea (fecha, nº de
  archivos, tamaño y enlace del ZIP), se muestra en la barra de Novedades y está
  disponible en `WolftorrentClient.fetch_daily()`. **No se descarga el ZIP**: la
  web exige Cloudflare Turnstile; el botón «Abrir ZIP» te lleva a la web.
- **Descarga**: el `.torrent` solo se entrega en la web tras superar Turnstile.
  Por eso, en un release de WolfTorrent el botón principal es **Abrir** (te
  lleva a la ficha); **Encolar** solo deja un recordatorio en la cola. Para
  llevar el torrent a Transmission: descárgalo en la web y súbelo con
  **Importar un .torrent** en `/torrents/cola`; la app calcula su magnet y lo
  encola.

### HispaShare

- API oficial `https://api.hispashare.org` con `Authorization: Bearer <token>`:
  - `GET /titles?sort_by=updated_at&sort_order=desc` → novedades (20 por página,
    paginación por cursor).
  - `GET /titles?q=<texto>` → búsqueda por título u original.
  - `GET /titles/imdb/{tt…}` → ficha(s) por IMDb.
  - `GET /health`.
- Cada `release` de la API trae `elinks` (`ed2k://|file|nombre|tamaño|hash|/`).
  La app **aplana un release por fichero**; el `release_key` es el hash eD2k.
  Así se elige capítulo a capítulo y se detectan nuevos capítulos dentro de una
  ficha ya existente.
- Se filtran subtítulos sueltos (`.srt`, `.ass`, `.sub`…) y metadatos; solo
  quedan vídeos y paquetes.
- Límite de la API: 250 peticiones/hora; respeta `RateLimit-Remaining` y
  `Retry-After` (429). Las búsquedas y los escaneos no están cacheados en disco;
  el escaneo automático usa 2 páginas por defecto.
- Los títulos de HispaShare suelen separar temporadas en fichas distintas
  («Wilfred (1ª Temporada)», «Wilfred (2ª Temporada)»). El seguimiento usa el
  **título base** («Wilfred»), así que agrupa ambas.
- **Token**: es por sesión y se regenera al pedir otro en `/token/`; las
  cookies del navegador (`HSLOGIN`, `PHPSESSID`, `cf_clearance`) solo sirven
  para que `/token/` te muestre el token, no son la API. La web no ofrece
  usuario/contraseña a la app: el token es la única credencial.

#### Error 401 «token is missing or invalid»

Si **Probar HispaShare**, **Escanear** o **Buscar** devuelven `401`:

1. Entra en <https://www.hispashare.org/token/> con la sesión activa y copia
   el token que muestra **ahora** (no reutilices uno guardado de ayer).
2. Pégalo en *Ajustes → Torrents / eD2k → Token de HispaShare* y guarda.
3. Pulsa *Probar HispaShare*: debe responder «HispaShare OK · cuota restante
   N/250».
4. No guardes tokens distintos en Ajustes y en `data/hispa_token.txt`: si el
   ajuste está relleno, manda el ajuste.
5. Comprobación rápida desde fuera:
   `curl -H "Authorization: Bearer <token>" https://api.hispashare.org/health`
   (`200` = válido; `401` = caducado/sustituido).

- **Dos instalaciones a la vez** (p. ej. la de este Mac en `127.0.0.1:8090` y
  otra en `192.168.x.x:8090`): cada una guarda su token en su propia base de
  datos. Si guardas el token en una, la otra seguirá con el suyo; guarda el
  actual en **ambas** o usa una sola.
- Si el escaneo falla por token, se avisa en la cabecera de **Novedades** con
  *Avisos: … 401 …*; WolfTorrent sigue funcionando.

### Búsqueda unificada

`service.search_all(q)` lanza ambas fuentes en paralelo, guarda los resultados
y los ordena por relevancia (título exacto → empieza por → contiene → resto) y
luego por fecha. Si una fuente falla, se muestran los resultados de la otra y
un aviso; si fallan las dos, se recurre a lo ya guardado.

## Filtros de calidad (resolución, fuente y códec)

En **Catálogo**, **Novedades** y **Buscar** hay un desplegable **Calidad:
resolución, fuente y códec** con chips que se activan/desactivan al pulsar (sin
recargar la página desde cero: el enlace conserva el resto de filtros y la
búsqueda):

| Dimensión | Etiquetas |
|---|---|
| **Resolución** | 4K, 1080p, 720p, 480p, SD |
| **Fuente** | WEBRip, WEB-DL, HDTV, BluRay, BDRip, BDremux, HDRip, DVDRip, TVRip, MicroHD, Micro4K, Reescalado IA |
| **Códec** | x264, x265 |

Reglas de combinación:

- Varias etiquetas de **la misma dimensión** son un **OR**: `4K` + `1080p`
  muestra lo que sea 4K **o** 1080p.
- Etiquetas de **dimensiones distintas** son un **AND**: `1080p` + `HDTV`
  muestra solo releases que sean 1080p **y** HDTV; `1080p` + `x265` + `WEBRip`
  exige las tres.
- El filtro se aplica **a los releases**, no solo a la ficha: una tarjeta que
  casa enseña únicamente sus archivos que cumplen. Si una ficha no tiene
  ningún release que cumpla, desaparece.
- «Quitar calidad» limpia solo `res`/`fuente`/`codec`; mantiene fuente, tipo,
  días, búsqueda y seguimiento.
- Los filtros se conservan al cambiar de fuente/tipo/días, de pestaña
  Series/Películas o al lanzar una búsqueda desde Novedades/Catálogo.
- En el Catálogo, el filtro de calidad decide qué releases cuentan en las
  tarjetas (capítulos/versiones); al abrir la ficha del título se ven todas sus
  versiones.

Cómo se asignan las etiquetas:

- **WolfTorrent**: se parte de `quality_raw` (p. ej. `HDTV-1080p` →
  `HDTV` + `1080p`; `BluRay-720p` → `BluRay` + `720p`; `4K` → `4K`;
  `BDremux-1080p` → `BDremux` + `1080p`).
- **HispaShare**: se combinan `release_info`, formato, códecs y nombre del
  fichero (`Reescalado IA 1080p`, `Micro4K 2160p…`, `WEB-DL 1080p`, etc.).
- Sin resolución explícita, `DVDRip`/`TVRip`/`HDRip`/`HDTV` se marcan como
  `SD`; `MicroHD` se considera `720p`; `Micro4K` es `4K`.
- Los códecs `H.264/AVC` cuentan como `x264` y `H.265/HEVC` como `x265`.

El filtro de calidad **Auto** de un seguimiento de título usa las mismas
etiquetas (un desplegable con resolución, fuente y códec). En un seguimiento de
**grupo**, el propio grupo ya fija la versión/calidad y no hace falta filtro
extra.

## Seguimientos

Hay dos tipos de seguimiento, que se pueden combinar para la misma serie:

### Seguir un título (todas sus versiones)

- Al pulsar **Seguir** en una tarjeta se guarda el **título base normalizado**
  (sin acentos, mayúsculas, temporada ni calidad) y, si existe, el título
  original. El seguimiento es global: casa con fichas de **ambas fuentes**.
- Sirve para «quiero enterarme de todo lo de esta serie». Con **Auto** y una
  etiqueta de calidad (p. ej. `1080p` o `HDTV`) se encolan solo los capítulos
  nuevos que cumplan; sin filtro, se encola todo lo nuevo.

### Seguir un grupo (una versión/calidad concreta)

- En cada grupo de una tarjeta o ficha (la línea «HDTV-1080p»,
  «Reescalado IA 1080p · MKV · x265-AAC · Locarro», etc.) están **Seguir
  grupo** y **+ Auto**:
  - **Seguir grupo**: avisa de los capítulos nuevos de *ese* grupo.
  - **+ Auto**: además los encola solos.
- Un grupo se identifica por:
  - **WolfTorrent**: la calidad/fuente (`HDTV-1080p`, `HDTV-720p`, `4K`,
    `BluRay-1080p`, `DVDRip`…) y el códec si la tarjeta lo indica
    (`HDTV-1080p · x265`, que queda como grupo aparte de `HDTV-1080p`).
  - **HispaShare**: `release_info` + formato + códecs + uploader
    (`Reescalado IA 1080p · MKV · x265-AAC · Locarro`,
    `WEBRip 1080p · MKV · x264-AC3 · Mony2007`…). La etiqueta incluye el
    uploader para distinguir versiones que coinciden en calidad y códec.
- La clave es **estable entre capítulos**: no usa el índice de la API (que
  cambia al añadir versiones), sino los atributos del release. Un capítulo nuevo
  del mismo grupo casa aunque se haya pedido la ficha completa o la búsqueda.
- `Siguiendo` muestra el grupo con etiqueta **Grupo** y su botón *Ver* abre
  `/torrents/novedades?siguiendo=<id>&dias=0`, que enseña solo los releases de
  ese grupo. El desplegable de calidad Auto se oculta porque el grupo ya define
  la versión.
- Si un capítulo nuevo cambia de uploader/códec, es **otro grupo** y no avisará
  al grupo anterior. Para cubrir «cualquier 1080p» de la serie, usa el
  seguimiento de **título** con Auto `1080p` (o sigue varios grupos).

### Avisos y Auto

- **Línea base**: solo los releases con fecha posterior al alta del
  seguimiento generan aviso (`alt_follow_hits`). Lo que ya existía antes se
  busca y se baja a mano; los capítulos antiguos que se descubren al pedir la
  ficha completa de WolfTorrent no cuentan como novedad ni se auto-encolan.
- **Auto**: si está activo, los releases nuevos que coincidan con la calidad
  elegida (o con el grupo) se encolan solos. Si el cliente es Transmission y el
  release es eD2k, se queda pendiente con el aviso correspondiente
  (Transmission no entiende eD2k). En WolfTorrent sin enlace directo, auto
  encola el recordatorio; el `.torrent` se baja en la ficha.
- **Avisos**: contador en la barra (Torrents), en la pestaña Siguiendo, en
  `/torrents/novedades?siguiendo=<id>&dias=0` y una caja en Novedades. Si Telegram está
  configurado y «Avisar por Telegram» está activo, se manda un mensaje con las
  novedades (incluye el grupo seguido). Los avisos no se repiten; se marcan
  vistos con el botón *Marcar vistos* de cada seguimiento
  (o `follow_mark_seen()` para todos).
- `Buscar nuevos ahora` fuerza una pasada completa de seguimientos; el ciclo
  automático solo revisa los que llevan más de 10 minutos sin mirarse (hasta 20
  seguimientos por pasada).

### CRUD de seguimientos (`/torrents/siguiendo`)

La página es una tabla de **Mis seguimientos** con una fila por seguimiento y
sus acciones:

| Acción | Qué hace |
|---|---|
| **Crear** (arriba) | Alta de un seguimiento por título, con calidad para Auto y Auto opcional. |
| **Ver** | Abre `/torrents/novedades?siguiendo=<id>&dias=0`: novedades de ese seguimiento. |
| **✎ Editar** | Despliega el formulario en línea: título base, etiqueta del grupo (en grupos), calidad para Auto (en títulos), Auto y estado. |
| **▶ Auto: activo / ⏸ Auto: pausado** | Alterna el encolado automático. |
| **Pausar / Reactivar** | Deja de comprobar el seguimiento (no lo borra ni oculta sus avisos). |
| **Marcar vistos** | Pone a cero el contador de novedades (solo si hay). |
| **Quitar** | Borra el seguimiento; no borra ítems, releases ni descargas. |

- **Editar título base** normaliza el nombre (sin acentos ni mayúsculas) y
  mueve el seguimiento a ese nombre; si ya existe otro seguimiento de título
  igual, no deja duplicarlo y avisa.
- En un seguimiento de **grupo**, editar el título base mantiene la clave del
  grupo (`base::grupo`); la etiqueta visible del grupo se puede cambiar aparte.
- Los campos vacíos no se guardan: el título base es obligatorio.
- La tabla muestra para cada seguimiento: título, etiqueta Grupo/Título,
  protocolo (Torrent/eMule/Ambos), web, nº de fichas y releases, estado,
  Auto/calidad, último chequeo, última novedad y avisos totales.

Rutas nuevas:

| Método | Ruta | Uso |
|---|---|---|
| `POST` | `/torrents/seguir/{id}/editar` | Guarda título base, etiqueta de grupo, calidad, Auto y estado. |
| `POST` | `/torrents/cola/copiado` | (JS) marca filas como copiadas; devuelve `{ok, ids}`. |
| `POST` | `/torrents/cola/empezar` | Marca en bloque las filas seleccionadas como bajando. |
| `POST` | `/torrents/descarga/{id}/empezar` | Marca una fila como bajando. |
| `POST` | `/torrents/descarga/{id}/reabrir` | Devuelve una fila bajando a la cola. |

## Cola y clientes

Estados: `pending` (en cola), `sent` (entregado al cliente), `downloading`
(Transmission lo está bajando), `done`, `error`, `cancelled`.

### Sin cliente (por defecto)

Los enlaces se quedan en la cola. Desde ahí puedes:
- **Copiar eD2k** / **Copiar magnet** al portapapeles.
- **Exportar** un `.ed2k` (o todos los pendientes) a la carpeta de exportación.
  Los `.ed2k` son texto con un enlace por línea; eMule/aMule los abre
  directamente. El nombre del fichero incluye título y release para no
  pisarse.
- **Abrir** la ficha original.

### Transmission

1. Instala Transmission y activa el servidor RPC (por defecto
   `http://127.0.0.1:9091`; en Ajustes de Transmission, *Remote*).
2. En SerieDash, **Ajustes → Torrents / eD2k**: cliente *Transmission*, URL,
   usuario/contraseña si los tienes y carpeta de descarga opcional.
3. Pulsa **Probar Transmission** (usa `session-get`).
4. Encola un magnet o un `.torrent` importado. La app usa `torrent-add` y
   guarda el `hashString` para poder refrescar el estado con **Actualizar
   estado** (`torrent-get`). Si Transmission devuelve 409, se reintenta con
   `X-Transmission-Session-Id`.
5. Los enlaces `ed2k` **no** se envían a Transmission: quedan pendientes con
   aviso; usa eMule/aMule o expórtalos.

> Ahora mismo el flujo útil con Transmission es: **WolfTorrent → Abrir ficha →
> bajar el `.torrent` a mano → Importar un .torrent en la Cola → Transmission**.
> Los magnet que lleguen por fuentes futuras (o el ZIP diario) también se
> enviarán solos.

### eMule / aMule

- Opción **eMule / aMule** + ruta de `amulecmd`: por cada eD2k se ejecuta
  `amulecmd -c "Add <enlace>"`. Si falla, queda en `error` con el detalle y
  puedes exportar el `.ed2k`.
- Si tu versión de aMule no soporta `Add` por `amulecmd` (o no lo tienes
  instalado), usa el cliente «Ninguno» y **Copiar eD2k** (por release, por
  versión o en bloque desde la cola) para pegar los enlaces en eMule
  (Transferencias → Director de descargas → Pegar enlaces eD2k); también puedes
  **Exportar .ed2k** y
  abrir el fichero con eMule/aMule. La integración directa con el protocolo EC
  de aMule queda como siguiente paso.

## Importar `.torrent`

En **Cola** hay un formulario para subir un `.torrent` (máx. 20 MB). La app:
1. Lo decodifica con `bencode.parse_torrent` y saca nombre, tamaño total,
   ficheros, trackers, `info_hash` y magnet.
2. Crea una ficha **Importado** (`source=local`) con un release cuyo enlace es
   el magnet; reimportar el mismo fichero no duplica nada.
3. Lo encola y, si el cliente es Transmission, lo envía.

Así se cierra el circuito de WolfTorrent sin automatizar Turnstile y se puede
usar Transmission con torrents bajados a mano.

## Limitaciones conocidas

- **WolfTorrent Turnstile**: probado en Chromium headless y con ventana; el
  reto no se resuelve solo y el `.torrent`/ZIP diario no se pueden bajar de
  forma automática. No se intenta evadir la verificación. Queda abierto:
  importar `.torrent`/ZIP manualmente (hoy), o un flujo asistido con el Chrome
  real del usuario.
- **HispaShare sin token**: la sección de HispaShare no lee nada. El token se
  pega una vez; si se filtra, se regenera en `/token/?update=true`.
- **Cuota**: 250 peticiones/hora. Muchos seguimientos activos con escaneo cada
  5 min pueden acercarse al límite; el cliente respeta 429 y `Retry-After`, pero
  no hay caché persistente de búsquedas.
- **Numeración irregular**: capítulos con formatos raros (p. ej. `(01-12)` o
  `01.`) pueden quedar como `season_pack` sin episodio; el número se saca del
  nombre del fichero (`2x01`, `S02E01`; se normaliza `2X01`).
- **Colisiones de título**: el catálogo agrupa por título base normalizado
  (sin año); dos títulos distintos con el mismo nombre pueden compartir
  tarjeta, salvo que uno sea serie y otro película. Los seguimientos usan la
  misma normalización.
- **Grupos de HispaShare**: la etiqueta incluye uploader y códecs. Si el mismo
  «Reescalado IA 1080p» lo sube otro uploader, será otro grupo; para un aviso
  más amplio usa el seguimiento de título con Auto por calidad.
- **Filtro de calidad y Auto de título**: el desplegable Auto de un seguimiento
  admite una etiqueta; para combinar varias (p. ej. `4K` + `1080p`) usa los
  filtros de Catálogo/Novedades/Buscar o sigue los grupos concretos. El filtro
  de la lista sí admite varias etiquetas a la vez (OR dentro de dimensión, AND
  entre dimensiones).
- **Año en el catálogo**: se toma de la ficha (HispaShare lo trae; WolfTorrent
  no siempre) o, si falta, de un año entre paréntesis en el título. Si no hay
  ningún dato, la tarjeta muestra «—».
- **Subtítulos**: se descartan los ficheros sueltos de subtítulos; los vídeos
  con subtítulos integrados no se separan.
- **Episodios en búsqueda**: como se explica arriba, las tarjetas de búsqueda de
  WolfTorrent pueden venir recortadas a 2 episodios; la ficha de título agrega
  lo que haya y el escaneo de seguimientos trae la temporada completa.
  `fetch_series` también acepta la URL de un episodio y resuelve «Ver
  temporada».
- **Transmission**: no se ha probado contra un daemon real en este entorno; sí
  contra un servidor RPC simulado (handshake 409, `torrent-add`, `torrent-get`,
  auth, errores).
- **eMule/aMule**: `amulecmd` no está instalado en el entorno de pruebas; la
  ruta de exportación `.ed2k` y el copiado de enlaces están probados y son la
  vía recomendada mientras no se valide `Add`.
- **Sin autenticación**: como el resto de SerieDash, pensado para LAN. El token
  y la contraseña de Transmission se guardan en `data/app.db` (ignorado por
  git) y no se muestran en la UI.

## Rutas y ficheros

Rutas principales (todas en `app/main.py`, prefijo `/torrents`):

| Ruta | Qué hace |
|---|---|
| `GET /torrents` | **Catálogo**: series/películas por carátula, título y año; filtros y paginación. |
| `GET /torrents/novedades` | Novedades detalladas + filtros + paginación. |
| `GET /torrents/titulo?clave=…` | Ficha agregada de un título (todos los ítems, grupos y releases). |
| `GET /torrents/catalogo` | Alias que redirige a `/torrents`. |
| `GET /torrents/buscar?q=` | Búsqueda en ambas fuentes. |
| `GET /torrents/item/<id>` | Ficha de un ítem concreto con todos sus releases. |
| `GET /torrents/siguiendo` | Seguimientos. |
| `GET /torrents/cola` | Cola, clientes e importación. |
| `POST /torrents/escanear` | Escaneo manual de novedades y seguimientos. |
| `POST /torrents/seguir`, `/seguir-grupo`, `/seguir/<id>/auto|calidad|activo|vistos|borrar` | Gestión de seguimientos de título y de grupo. |
| `POST /torrents/bajar`, `/bajar-item` | Encolar releases. |
| `POST /torrents/importar-torrent` | Importar un `.torrent`. |
| `POST /torrents/transmission/probar`, `/transmission/actualizar` | Probar y refrescar Transmission. |
| `POST /torrents/hispashare/probar` | Probar el token y ver cuota. |
| `POST /settings/alt` | Guardar ajustes de Torrents. |

Ficheros:

```
app/alt/
  models.py        Item, Release, Link y utilidades (fechas, tamaños, parseo)
  tags.py          etiquetas de calidad (resolución/fuente/códec) y filtros
  grouping.py      grupos de versión/calidad (clave estable + etiqueta; incluye códec en WolfTorrent)
  wolftorrent.py   cliente/parser de WolfTorrent (httpx + BeautifulSoup)
  hispashare.py    cliente de la API de HispaShare (httpx)
  service.py       upsert, seguimientos (CRUD), búsqueda, cola, clientes y notificaciones
  bencode.py       bencode + parse_torrent (magnet/info_hash, single/multi-fichero)
  transmission.py  cliente JSON-RPC de Transmission (409, auth, add/status)
  exports.py       nombres seguros y escritura atómica de .ed2k/.torrent
  schema.sql       tablas alt_* (dentro de app/schema.sql)
app/templates/alt/ catálogo, título, novedades, buscar, item, siguiendo, cola y ajustes
tests/             tests offline de fuentes, clientes, etiquetas, grupos y servicio
```

Tablas: `alt_items`, `alt_releases`, `alt_follows`, `alt_follow_hits`,
`alt_downloads`, `alt_scans`, `alt_searches`.

## Tests

Con un entorno de desarrollo (no hace falta en producción):

```bash
cd dashboard
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt pytest
.venv/bin/python -m pytest tests -q
```

Cubren: parseo de fixtures reales de WolfTorrent y de la API de HispaShare,
paginación, base_title, dedupe, eD2k, bencode/.torrent, Transmission RPC con
`httpx.MockTransport`, exportación atómica, upsert/seguimientos/auto-cola/import
`.torrent` del servicio y fallback de búsqueda. Los smoke tests live de fuentes
se saltan si no hay red o token.

## Próximos pasos sugeridos

1. **Importar también el ZIP diario de WolfTorrent** (mismo `parse_torrent`):
   un `.zip` con 80 `.torrent` se convertiría en 80 fichas con magnet, y
   permitiría seguir/soltar todo el día en lote.
2. **Flujo asistido con el Chrome real** para Turnstile (abrir ficha y capturar
   la descarga) y así quitar el paso manual del `.torrent`.
3. **aMule por EC** (o validar `amulecmd Add`) para no depender de exportar.
4. **Caché persistente de búsquedas** y límite configurable de seguimientos por
   pasada para cuidar la cuota de HispaShare.
5. **Packs de temporada**: detectar y agrupar mejor `season_pack` en la UI.
