# CDM Widevine (material sensible)

Aquí van las credenciales del dispositivo Widevine L3 que usa el panel:

- `device.wvd` — dispositivo empaquetado, **o**
- `client_id.bin` + `private_key.pem` — la pareja original (el panel la acepta
  directamente y la convierte sola).

También puedes definir `CDM_DIR` para apuntar a otra ruta.

No subas estos ficheros a git: quedan excluidos en `.gitignore`. Un CDM L3 solo
sirve para contenido HD (720p); el 4K exige L1 y hardware específico.
