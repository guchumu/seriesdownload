# Hispania, la leyenda — descarga por lotes (HLS)

Lista y descargador para los **20 episodios** de la serie en Atresplayer (Antena 3):
Temporada 1: 9 · Temporada 2: 8 · Temporada 3: 3.

Los enlaces del `.tsv` son los manifiestos HLS del CDN de Atresmedia
(`cloud3-atres-st-ams.atresmedia.com`). Son URLs fijas: no caducan, no piden
cuenta, cookies ni token.

## Archivos

| Archivo | Para qué |
|---|---|
| `descargar_hispania.bat` | Descargador con menú, lotes, reintentos y progreso |
| `hispania_lista.tsv` | Listado `numero\|temporada\|nombre\|url` |

## Requisitos (en el PC de descargas)

- `yt-dlp.exe`
- `ffmpeg.exe` (obligatorio: une la pista de vídeo y la de audio)
- `mkvtoolnix\mkvmerge.exe` (opcional: remux a MKV con subtítulos dentro)

Los tres deben estar **junto al .bat**, salvo ffmpeg, que también vale si está en el PATH.

## Uso

Doble clic en `descargar_hispania.bat` y responde a tres preguntas:

1. Número de la lista por el que empezar (1–20).
2. Cuántos capítulos (Enter = hasta el final).
3. Descargas simultáneas (1–3).

También acepta parámetros:

```bat
descargar_hispania.bat --desde 10 --hasta 17 --calidad 1080 --paralelo 2
descargar_hispania.bat --calidad 1080
descargar_hispania.bat --seguir          rem sin pausa final (para scripts)
```

## Salida

```
Descargas\Hispania_la_leyenda_S01E01.mp4   (o .mkv si hay mkvmerge)
Descargas\Hispania_la_leyenda_S01E01.es.vtt
```

- Con `mkvmerge` presente: MKV con vídeo, audio y subtítulos en español; se borra el MP4.
- Sin `mkvmerge`: se conserva el MP4 y el `.vtt` al lado.
- Si el capítulo ya existe (`.mp4` o `.mkv`), se salta.

## Detalles

- Calidad por defecto 720p (~1,7 GB por capítulo; 1080p ~2,5 GB).
- Antes de empezar prueba el primer manifiesto y avisa si el CDN no responde.
- Reintento automático una vez por capítulo; reanuda fragmentos `.part` si se corta.
- Progreso por ventana y barra global; registro en `descarga_w1.log`, `descarga_w2.log`…
- Descargas simultáneas: reparte los capítulos por turnos (índice módulo N).

## Episodios

| # | Temp. | Ep. | Título | Archivo |
|---|---|---|---|---|
| 1 | 1 | 1 | Capítulo 1: El nacimiento de la leyenda | `Hispania_la_leyenda_S01E01` |
| 2 | 1 | 2 | Capítulo 2: La liberación de los esclavos | `Hispania_la_leyenda_S01E02` |
| 3 | 1 | 3 | Capítulo 3: La muerte de Viriato | `Hispania_la_leyenda_S01E03` |
| 4 | 1 | 4 | Capítulo 4: El rescate de Bárbara | `Hispania_la_leyenda_S01E04` |
| 5 | 1 | 5 | Capítulo 5: Asesinos | `Hispania_la_leyenda_S01E05` |
| 6 | 1 | 6 | Capítulo 6: Sacrificios | `Hispania_la_leyenda_S01E06` |
| 7 | 1 | 7 | Capítulo 7: La traición | `Hispania_la_leyenda_S01E07` |
| 8 | 1 | 8 | Capítulo 8: La derrota | `Hispania_la_leyenda_S01E08` |
| 9 | 1 | 9 | Capítulo 9: La batalla final | `Hispania_la_leyenda_S01E09` |
| 10 | 2 | 1 | Capítulo 1: El regreso | `Hispania_la_leyenda_S02E01` |
| 11 | 2 | 2 | Capítulo 2: Traidores | `Hispania_la_leyenda_S02E02` |
| 12 | 2 | 3 | Capítulo 3: Altea | `Hispania_la_leyenda_S02E03` |
| 13 | 2 | 4 | Capítulo 4: Caura | `Hispania_la_leyenda_S02E04` |
| 14 | 2 | 5 | Capítulo 5: Infectados | `Hispania_la_leyenda_S02E05` |
| 15 | 2 | 6 | Capítulo 6: Secretos | `Hispania_la_leyenda_S02E06` |
| 16 | 2 | 7 | Capítulo 7: Hijos | `Hispania_la_leyenda_S02E07` |
| 17 | 2 | 8 | Capítulo 8: El Intercambio | `Hispania_la_leyenda_S02E08` |
| 18 | 3 | 1 | Capítulo 1: Victoria | `Hispania_la_leyenda_S03E01` |
| 19 | 3 | 2 | Capítulo 2: Paz romana | `Hispania_la_leyenda_S03E02` |
| 20 | 3 | 3 | Capítulo 3: La leyenda | `Hispania_la_leyenda_S03E03` |

## Prueba realizada

Capítulo 1 descargado de punta a punta con este `.bat` (yt-dlp + ffmpeg en Windows):
1:13:30, 1280×720, audio AAC español, subtítulos `.es.vtt` de 55 KB.
Los 20 manifiestos responden 200 y ofrecen 720p y 1080p.
