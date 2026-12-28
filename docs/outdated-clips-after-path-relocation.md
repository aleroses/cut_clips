# Clips marcados desactualizados al reubicar rutas

El fallo de este documento ya está corregido. Abrir un proyecto en otra carpeta no marca los clips como desactualizados solo por la ruta del vídeo.

Al abrir `Todd_McFarlanes_Spawn_S01E04.anki-project.json` después del primer cambio de rutas portables, la lista mostró **114 desactualizadas**. En el JSON seguían **114 generadas** y **115 pendientes**. El archivo no se había guardado: la fecha seguía siendo 2026-10-23. El estado falso existía solo en la sesión de la GUI.

Ese marcado ya no ocurre. Al cargar, también se reubica `generation_fingerprint.video_path`. Tras reabrir S01E04, la comprobación dejó 113 generadas y 1 desactualizada: la línea cuyo texto sí difiere.

Antes de este cambio, la misma apertura mostraba 113 generadas y 1 desactualizada. Esa única línea sí tenía una diferencia real de texto.

## Qué pasó

Cada clip generado guarda un `generation_fingerprint`. Al abrir el proyecto, la GUI compara ese fingerprint con la configuración actual. Si algún campo difiere, marca el clip como `outdated`.

El fingerprint incluye `video_path`, la ruta del vídeo fuente usada al cortar. En este proyecto esa ruta sigue siendo la de la otra máquina:

```text
/home/ale/Documents/projects/anki_video_tool/data/Spawn_S01/S01E04/Todd.McFarlanes.Spawn.S01E04.1080p.HMAX.WEB-DL.DD2.0.H.264-SLiGNOME.mkv
```

La reubicación de rutas actualizó el vídeo del episodio, los subtítulos y los clips, pero no el `video_path` dentro del fingerprint. Al abrir, la GUI comparó:

| Campo | Fingerprint guardado | Configuración actual |
| --- | --- | --- |
| `video_path` | `/home/ale/Documents/projects/anki_video_tool/.../S01E04/....mkv` | `/home/ghost/Documents/projects/cut_clips/.../S01E04/....mkv` |

Esa diferencia de ruta bastó para marcar los 114 clips generados. No cambiaste tiempos, texto ni pistas. El archivo de vídeo es el mismo episodio, en la carpeta local.

La comprobación sobre el proyecto cargado dio este resultado:

- 114 clips con diferencia en `video_path`
- 1 de esos 114 también difiere en `text`
- 0 clips quedaron como generados después de la reevaluación

Por eso la cabecera pasó de `(113 generadas) (1 desactualizada)` a `(114 desactualizada(s))`.

## Qué no cambió

- El JSON en disco no se reescribió al abrir.
- Los `.webm` y `.mp3` de `output_files/` siguen en su sitio.
- Los tiempos, el padding y las pistas de audio y vídeo no intervinieron en el marcado masivo.

Si guardas el proyecto mientras la GUI muestra los 114 como desactualizados, ese estado falso sí quedaría escrito. Conviene cerrar sin guardar y volver a abrir después de la corrección.

## Solución

Al cargar el proyecto, se reubica también `generation_fingerprint.video_path` con la misma regla que el vídeo del episodio. El fingerprint y la ruta actual apuntan al archivo local, y un cambio de máquina no marca el clip como desactualizado.

Al guardar, esa ruta del fingerprint se escribe relativa, igual que el resto de rutas del proyecto.

La línea cuyo texto sí cambió sigue apareciendo como desactualizada. Las otras 113 vuelven a generadas al reabrir el proyecto.

## Cómo comprobarlo

1. Arranca la GUI con `./run_gui.sh`.
2. Abre el JSON de S01E04.
3. La cabecera debe mostrar las generadas y solo la desactualizada real.
4. Selecciona un clip generado. No debe aparecer una diferencia de ruta de vídeo.
