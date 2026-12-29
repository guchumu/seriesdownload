# Series download

Dos cosas en este repo:

| Carpeta | Qué es |
|---|---|
| [`dashboard/`](dashboard/README.md) | **SerieDash**: panel web (Docker) para catalogar y descargar series de **Atresplayer, RTVE Play y Mitele**, con novedades de la parrilla española y cola de descargas. Incluye la sección **Torrents**: catálogo visual de **series y películas** por carátula/título/año, con **Torrent** (WolfTorrent) y **eMule** (HispaShare) bien diferenciados, filtros por resolución/fuente/códec, seguimiento por título o por grupo de versión/calidad y cola hacia eMule/aMule o Transmission. |
| [`dashboard/docs/torrents.md`](dashboard/docs/torrents.md) | **Torrents y eD2k**: cómo va el camino alternativo (catálogo series/películas, Torrent vs eMule, token de HispaShare, filtros de calidad, seguimiento por título o grupo, `.torrent`, Transmission, eMule/aMule y limitaciones). |
| [`hispania/`](hispania/README.md) | Descarga puntual de *Hispania, la leyenda*: `.bat` + lista `.tsv` con los 20 capítulos. |
| [`cdms/`](cdms/README.md) | CDM Widevine L3 del panel (`device.wvd` o `client_id.bin` + `private_key.pem`). Material sensible: no se sube a git. |

## Arranque rápido del panel

```powershell
cd dashboard
docker compose up -d --build
```

Luego abre `http://localhost:8080` y añade tus series. Detalles de configuración,
cookies, DRM y plataformas en [dashboard/README.md](dashboard/README.md).

## Despliegue con git (push / pull)

Lo que **sí** viaja en el repositorio: código, Dockerfile, compose, plantilla de
configuración. Lo que **no**: CDM, cookies y base de datos.

```bash
# primera vez en cada equipo
git clone <tu-repo>
cd seriesdownload
mkdir -p cdms            # copia aquí client_id.bin + private_key.pem (o device.wvd)
cp dashboard/.env.example dashboard/.env
cp dashboard/config/seed.example.json dashboard/config/seed.json   # rellena URLs
cd dashboard && docker compose up -d --build
```

```bash
# actualizar tras un push
git pull
cd dashboard && docker compose up -d --build   # solo si cambió código
```

- `cdms/` y `data/` están en `.gitignore`: **nunca** se suben. Si algún día ves
  `client_id.bin` en `git status`, para y bórralo del índice.
- `dashboard/config/seed.json` tampoco se sube: ahí van tus URLs de licencia y
  `deviceID`. La plantilla sí, para saber el formato.
- Tras un `pull`, la semilla no pisa lo que hayas cambiado en Ajustes.
- Para llevar cookies y base de datos a otro equipo, copia `dashboard/data/` a
  mano (o vuelve a subir las cookies): son secretos de sesión.

## Modo local (sin Docker)

```bash
cd dashboard
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt pywidevine
DATA_DIR="$PWD/data" .venv/bin/uvicorn app.main:app --port 8090
```

`ffmpeg` y `mp4decrypt` se buscan en `dashboard/tools/` y, si no están, en el `PATH`.
