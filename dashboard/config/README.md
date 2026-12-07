# Configuración de arranque

`seed.example.json` es la plantilla. Cópialo a `seed.json` y rellena lo que
quieras que el panel tenga ya puesto al arrancar:

- `platforms.<clave>`: `license_url`, `device_id`, `device_type_id`,
  `marketplace_id`, `psssh`, `headers`…
- `settings`: `quality`, `audio`, `subs`, `workers`, `cron`, `timezone`…

Reglas:

- Solo se aplica lo que esté **vacío o en su valor por defecto**. Lo que cambies
  en Ajustes manda siempre, así que un `pull` no te pisa la configuración.
- **Nunca** metas cookies ni el CDM aquí: esos viven en `data/cookies` y `cdms/`,
  que están fuera de git.

`seed.json` está en `.gitignore`, así que tus URLs no se publican.
