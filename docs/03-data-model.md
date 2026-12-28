# Modelo de datos (Fase 2)

El proyecto usa un modelo interno JSON como fuente de verdad. CSV y TSV
permanecen como formatos de importación/exportación.

## Jerarquía

```text
Project
 └── Episode (1..N)
      ├── SubtitleCue[]
      └── Clip[]
```

## Project

| Campo | Tipo | Descripción |
|-------|------|-------------|
| `series_name` | string | Nombre de la serie para archivos |
| `root_dir` | string | Carpeta del episodio. Al guardar junto al JSON queda `"."`. Al abrir se resuelve a la carpeta local. |
| `last_clip_id` | int | Último ID de clip usado (numeración global) |
| `episodes` | Episode[] | Episodios del proyecto |

Archivo sugerido por la ventana: `{series}_{S01E01}.anki-project.json`. Una película usa `{nombre}.anki-project.json`.

## Episode

| Campo | Tipo | Descripción |
|-------|------|-------------|
| `video_path` | string | Ruta al MKV/MP4. Relativa al JSON si el archivo está en su carpeta. |
| `season`, `episode` | int | Valores estructurados |
| `episode_label` | string | Etiqueta interna, por ejemplo `S01-Ep04`. Los archivos de la ventana usan la forma compacta `S01E04`. |
| `media_kind` | string | `series` o `movie`. Un JSON antiguo sin este campo se lee como serie. |
| `episode_title` | string | Título del contenedor. Se inserta en el TSV y conserva sus espacios. |
| `subtitle_path` | string | SRT externo, si aplica. Misma regla de ruta portable que el vídeo. |
| `subtitle_track_index` | int? | Índice absoluto ffprobe |
| `subtitle_language` | string | Código idioma |
| `audio_track`, `video_track` | int | Índices relativos FFmpeg |
| `padding_start`, `padding_end` | float | Segundos |
| `media_info` | object | Salida resumida de ffprobe. Puede incluir `gui_reference_map` con la referencia de comparación, incluida la ruta de un `.srt` externo o de `{video}.whisper.srt`. |
| `subtitles` | SubtitleCue[] | Bloques de subtítulo |
| `clips` | Clip[] | Clips de estudio |
| `translation` | TranslationConfig | Proveedor e idioma (sin API key) |
| `output_dir` | string | Carpeta de salida, normalmente `output_files` |

## SubtitleCue

| Campo | Tipo |
|-------|------|
| `index` | int |
| `start`, `end` | float (segundos) |
| `text` | string |

## Clip

| Campo | Tipo | Descripción |
|-------|------|-------------|
| `id` | int | ID global del clip |
| `internal_index` | int | Orden dentro del episodio |
| `subtitle_indices` | int[] | Subtítulos que componen el clip |
| `text`, `translation` | string | Diálogo original y traducido |
| `start`, `end` | float | Ventana de corte |
| `padding_start`, `padding_end` | float | Margen antes/después |
| `status` | ClipStatus | Ver abajo |
| `video_path`, `audio_path` | string | Rutas de salida, relativas al JSON si están en `output_files/` |
| `generation_fingerprint` | object | Config usada al generar. Su `video_path` sigue la misma regla portable que el vídeo del episodio. |
| `error_message` | string | Si status=error |

## Estados (ClipStatus)

| Estado | Significado |
|--------|-------------|
| `pending` | Sin generar |
| `modified` | Editado, no generado o pendiente de regenerar |
| `preview` | Previsualizado con mpv, sin archivos |
| `generated` | Archivos generados con fingerprint actual |
| `outdated` | Generado pero la config cambió |
| `error` | Falló el procesamiento |

### Detección OUTDATED

`Clip.compute_fingerprint()` captura tiempos, padding, texto y parámetros de
encoding. `Clip.is_outdated(current)` compara con la fingerprint guardada en
`generation_fingerprint` cuando `status == generated`.

## TranslationConfig

| Campo | Tipo | Notas |
|-------|------|-------|
| `provider` | string | `none`, `deepl` o `gemini` |
| `target_lang` | string | Ej. `ES` |
| `cache_path` | string | Ruta al JSON de caché, si se guarda |

**La API key nunca se guarda en el proyecto.** La GUI usa `translations_cache.json` junto al JSON abierto. Ese archivo tiene un cubo `deepl` y otro `gemini`. Una caché antigua plana se lee como cubo DeepL.

## API de persistencia

```python
from persistence import Project, save_project, load_project
from persistence.builders import new_project, clips_from_subtitles

project = new_project(series_name="MySeries", season=1, episode=1)
save_project(project, "MySeries_S01E01.anki-project.json")
project = load_project("MySeries_S01E01.anki-project.json")
```

Escritura atómica: `save_project()` escribe a un archivo temporal y renombra.
Antes de escribir, convierte a relativas las rutas que viven junto al JSON.
`load_project()` resuelve esas rutas, y también las absolutas antiguas que ya no existen, respecto a la carpeta del archivo abierto. Ver `docs/portable-project-paths.md`.

## Esquema JSON

`schema_version: 1` en la raíz del documento. Versiones futuras pueden migrar
con funciones en `persistence/store.py`.
