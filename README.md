# Series download

Dos cosas en este repo:

| Carpeta | Qué es |
|---|---|
| [`dashboard/`](dashboard/README.md) | **SerieDash**: panel web (Docker) para catalogar series de varias plataformas, seguir capítulos nuevos cada semana y descargarlos en cola. Incluye descarga de DASH con DRM (Netflix, Prime Video…) a partir de un manifiesto `.mpd`. |
| [`hispania/`](hispania/README.md) | Descarga puntual de *Hispania, la leyenda*: `.bat` + lista `.tsv` con los 20 capítulos. |
| [`cdms/`](cdms/README.md) | CDM Widevine L3 del panel (`device.wvd` o `client_id.bin` + `private_key.pem`). Material sensible: no se sube a git. |

## Arranque rápido del panel

```powershell
cd dashboard
docker compose up -d --build
```

Luego abre `http://localhost:8080` y añade tus series. Detalles de configuración,
cookies, DRM y plataformas en [dashboard/README.md](dashboard/README.md).

## Modo local (sin Docker)

```bash
cd dashboard
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt pywidevine
DATA_DIR="$PWD/data" .venv/bin/uvicorn app.main:app --port 8090
```

`ffmpeg` y `mp4decrypt` se buscan en `dashboard/tools/` y, si no están, en el `PATH`.
