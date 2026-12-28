# Interfaz gráfica (GUI)

Documentación de la aplicación PySide6 (`gui_app.py`).

## Arranque

```bash
./run_gui.sh
# equivalente: .venv/bin/python gui_app.py
```

Desde la carpeta del proyecto, `./run_gui.sh` abre la interfaz. En Pop!_OS el doble clic abre el código del script. Arrastrar `run_gui.sh` a la terminal también abre la interfaz.

Requisitos Python (venv recomendado): PySide6, python-mpv, deepl, google-genai (`pip install -r requirements.txt`).

Whisper es opcional. Sin `faster-whisper` la ventana abre y el resto de funciones sigue igual. Para transcribir:

```bash
.venv/bin/python -m pip install -r requirements-whisper.txt
```

Requisitos de sistema (Debian/Ubuntu/Pop!_OS): `ffmpeg`/`ffprobe`, `libmpv2` (o `libmpv1`), y **`libxcb-cursor0`** (Qt 6.5+ necesita este paquete para el plugin `xcb`; sin él la GUI aborta al arrancar).

Los iconos usan QtSvg: en Debian por apt, `python3-pyside6.qtsvg`. El wheel de pip y Windows ya lo traen. Sin QtSvg la ventana arranca y los botones quedan solo con texto.

## Flujo principal

![Flujo del programa](images/workflow-overview.svg)

1. **Archivo → Abrir vídeo** — analiza el archivo con ffprobe y muestra el diálogo de pistas.
2. **Archivo → Abrir subtítulo (.srt)** o **Extraer subtítulos del vídeo** — con opciones de parseo. Si hay un `.srt` junto al vídeo, o una pista textual, la carga puede ser automática.
3. Seleccionar línea → ajustar Start/End → previsualizar con mpv (A–B loop). La previsualización no escribe archivos.
4. Comparar el texto, si hace falta. **Cargar externo…** acepta `.txt`, `.md` o `.srt`. **Generar con Whisper** solo corre cuando no hay una referencia externa cargada.
5. **Generar clip** — genera WebM + MP3 en `output_files/` junto al vídeo.
6. **Guardar proyecto** — escribe el `.anki-project.json` y también el TSV. Si hay proveedor y clave, traduce las líneas generadas que aún no tienen traducción.
7. **Exportar TSV** — clips ya cortados (`exported` y `outdated`). La traducción, si está activa, corre en ese momento.

![Revisión de una oración](images/gui-review-flow.svg)

![Origen del texto de comparación](images/text-comparison.svg)

## Fase 3 — Análisis multimedia al abrir vídeo

Al elegir un vídeo, la aplicación:

1. Ejecuta `media.probe.probe()` (ffprobe JSON).
2. Muestra `ui.media_info_dialog.MediaInfoDialog` con:
   - **Vídeo:** códec, resolución, FPS, bitrate por pista.
   - **Audio:** índice relativo (`audio_track`) e absoluto, idioma, canales, frecuencia.
   - **Subtítulos:** índice absoluto, idioma, tipo texto vs imagen.
3. Permite filtrar por idioma (código ISO 639-1/2) para sugerir pistas.
4. Guarda la selección en la ventana principal:
   - `audio_track`, `video_track` — usados al cortar clips.
   - `subtitle_track_index` — usado para extracción embebida (Fase 4).
   - `media_summary` — resumen para persistencia futura.

### Mensajes al usuario

- **ffprobe no instalado:** diálogo claro con instrucción `apt install ffmpeg`.
- **Subtítulos gráficos (PGS):** aviso en el diálogo; confirmación si se elige esa pista.
- **Sin subtítulos embebidos:** indicación de usar archivo `.srt` externo.

### Cancelar el diálogo

Si se pulsa Cancelar, el vídeo no se carga (no se modifica el estado anterior).

## Estado en memoria (MainWindow)

| Campo | Uso |
|-------|-----|
| `probe_data` | JSON crudo de ffprobe |
| `media_summary` | Resumen via `summarize_media()` |
| `audio_track` | Índice relativo FFmpeg `0:a:N` |
| `video_track` | Índice relativo FFmpeg `0:v:N` |
| `subtitle_track_index` | Índice absoluto para extracción |
| `subtitle_language` | Código idioma preferido |
| `subtitle_path` | Ruta del SRT cargado o extraído |
| `parser_options` | Últimas opciones de parseo usadas |
| `segments` | Lista de dicts `{id, start, end, text, status}` |

## Fase 4 — Carga y extracción de subtítulos

### Abrir subtítulo (.srt)

1. Elige un archivo `.srt`.
2. Aparece el diálogo **Cargar subtítulos** con opciones equivalentes a `parse_srt_preview.py`:
   - idioma, offset, scale, shift, trim inicio/final, duración/palabras mínimas.
3. Las oraciones agrupadas reemplazan la lista (con confirmación si ya había líneas).

### Extraer subtítulos del vídeo

Requiere vídeo abierto con pista de subtítulos embebida seleccionada (Fase 3).

1. **Archivo → Extraer subtítulos del vídeo…**
2. Valida que la pista sea textual (no PGS/VobSub).
3. Muestra opciones de parseo.
4. Extrae con FFmpeg a `{video}.track{N}.srt` (async, no bloquea la UI).
5. Parsea y carga las oraciones.

### Mensajes de error

- Pista gráfica: explicación clara, sin intentar extraer.
- FFmpeg no instalado / extracción fallida.
- Parseo fallido (archivo corrupto o formato no SRT).

## Fase 5 — Controles de reproducción mpv

Panel **Reproducción** junto al vídeo:

| Control | Acción |
|---------|--------|
| ▶ Reproducir segmento / ⏸ Pausar | Bucle A–B entre Start y End |
| ■ Detener | Pausa y desactiva el bucle |
| ⏮ Inicio clip | Salta al Start |
| ⏭ Final clip | Salta cerca del End y pausa |
| ◀ −1 s / +1 s ▶ | Seek relativo (limitado al segmento si el bucle está activo) |

- Etiqueta de **posición actual** y rango del segmento (actualizada cada 200 ms durante reproducción).
- Al cambiar Start/End con el bucle activo, mpv actualiza `ab-loop-a/b` al instante.
- **Atajos** (solo cuando el foco no está en un campo de texto/número):
  - `Espacio` — play/pausa del segmento
  - `←` / `→` — retroceder / avanzar 1 s
- `closeEvent` libera la instancia mpv al cerrar la ventana.

## Fase 6 — Deshacer / Rehacer

Menú **Edición** con operaciones sobre segmentos:

| Acción | Atajo |
|--------|-------|
| Deshacer | Ctrl+Z |
| Rehacer | Ctrl+Shift+Z |

Operaciones registradas en el historial:

- Aplicar tiempos a la línea seleccionada
- Fusionar con siguiente
- Eliminar línea

Cada entrada guarda una instantánea de todos los segmentos, `next_id` y la línea
seleccionada. Al cargar subtítulos nuevos, el historial se reinicia.

Los atajos no se activan cuando el foco está en un campo de texto o número
(API key, opciones de parseo, spinboxes Start/End).

## Fase 7 — Previsualizar vs generar

Dos acciones claramente separadas:

| Acción | Botón | Efecto |
|--------|-------|--------|
| **Previsualizar** | 🔁 Probar clip | mpv A–B loop; **no escribe archivos** |
| **Generar** | 💾 Generar clip | FFmpeg → `.webm` + `.mp3` en `output_files/` |

### Estado PREVIEW

Tras «Probar clip», la línea muestra la etiqueta `[PREVIEW]` en verde.
Si cambias Start/End en los spinboxes sin aplicar, vuelve a `pending`.
«Generar clip» pide confirmación si los archivos ya existen.

La previsualización se puede repetir las veces que haga falta antes de generar.

## Fase 8 — Unir subtítulos con trazabilidad

Cada clip guarda `cue_indices`: qué bloques del SRT original lo componen.

- Al cargar subtítulos, el parser registra los índices en cada oración.
- La lista muestra `(SRT #12–#14 (3 cues))` junto a cada línea.
- El panel **Subtítulos incluidos en el clip** detalla cada bloque con tiempos y texto.
- **Fusionar con siguiente** concatena textos, extiende `end` y **une** las listas de índices.

## Fase 9 — Guardar y cargar proyecto JSON

La GUI usa el modelo de `persistence/` como fuente de verdad interna.

| Acción | Atajo | Efecto |
|--------|-------|--------|
| **Guardar proyecto** | Ctrl+S | Escribe `.anki-project.json` (pide ruta la primera vez) |
| **Guardar proyecto como…** | — | Elige ruta explícita |
| **Abrir proyecto…** | — | Restaura vídeo, pistas, subtítulos y clips. Si una ruta absoluta ya no existe, busca el archivo junto al JSON. |

### Indicador de cambios

- Título de ventana con `*` si hay cambios sin guardar.
- Al cerrar: **Guardar** / **No guardar** / **Cancelar**.
- Al abrir otro vídeo o proyecto con cambios: confirmación de descarte.

### Contenido del JSON

Episodio actual: rutas de vídeo/SRT, pistas ffprobe, `cue_map`, clips con
`cue_indices`, estados (`pending`, `preview`, `exported`), opciones de parseo
y preferencia de traducción (sin API key).

Al guardar, las rutas que están en la carpeta del JSON se escriben relativas, con `/`: `root_dir` queda `"."`, el vídeo queda con su nombre de archivo y los clips quedan bajo `output_files/`. Una ruta fuera de esa carpeta se conserva absoluta.

Al abrir, una ruta relativa se une a la carpeta del JSON. Una ruta absoluta antigua se usa si el archivo todavía existe; si no existe, se busca el mismo final de ruta junto al proyecto. Abrir no reescribe el JSON. El detalle está en `docs/portable-project-paths.md`.

Ruta sugerida junto al vídeo: `{serie}_{S01E01}.anki-project.json`. Una película usa `{nombre}.anki-project.json`.

## Fase 10 — Naming CLI y padding al generar

Panel **Generación (FFmpeg)**:

| Campo | Uso |
|-------|-----|
| **Serie** | Nombre base para archivos (mismo rol que `--series-name` en cut_clips.py) |
| **Padding inicio / final** | Segundos extra al cortar (equivalente a `--padding`, por separado) |

### Naming de archivos

`cut_clips.py` sigue el formato histórico `S01-Ep01`. La ventana usa `S01E01`, o ningún episodio si es una película; ver «Película y serie».

```text
{serie}_{S01E01}_Line_{id:04d}.webm
{serie}_{S01E01}_Line_{id:04d}.mp3
```

Ejemplo: `Todd_McFarlanes_Spawn_S01E04_Line_0547.webm`. El TSV conserva los espacios del título del contenedor: `Todd_McFarlanes_Spawn_S01E05_Souls in the Balance_anki.tsv`.

### Padding

- La **previsualización mpv** usa los tiempos Start/End del diálogo (sin padding).
- **Generar clip** aplica padding respetando límites de la línea anterior/siguiente
  (misma lógica que `compute_padded_windows()` en el CLI).
- El TSV exportado usa los nombres de la ventana y la etiqueta compacta del episodio.

## Película y serie

En **Generación**, el desplegable es **Película** o **Serie**. **Temporada** y **Episodio** solo aparecen en Serie.

Al abrir un vídeo, el modo sale del nombre del archivo y del título del contenedor. Gana el primero que tenga `SxxExx` o `Episode N`. `Episode N` usa la temporada 1. Si ninguno trae patrón, es película: `Ratatouille`, `Blade Runner 2049` o `Apollo 13` no se leen como episodio.

Nombres que escribe la ventana, con la etiqueta compacta `S01E01`:

```text
Serie_S01E01_Line_0001.webm
Serie_S01E01_Line_0001.mp3
Serie_S01E01_Titulo_anki.tsv
```

Película, sin etiqueta de episodio:

```text
Nombre_Line_0001.webm
Nombre_Line_0001.mp3
Nombre_anki.tsv
```

Si el contenedor tiene título, ese título se inserta antes de `_anki.tsv` en los dos modos (`Nombre_Titulo_anki.tsv`).

Si el proyecto ya tiene clips generados, cambiar el desplegable abre **Cambiar película o serie**. Esos clips conservan su ruta. Los clips nuevos usan el modo elegido. Si el TSV ya existe, no cambia de nombre.

Conviene dejar las series en `data/Serie/SxxExx/` y las películas en `data/Pelicula/`. Una película no lee ni escribe `series_manifest.json`, en ninguna carpeta. Una serie lo guarda en la carpeta padre del episodio, por ejemplo `data/Serie/`. Si la carpeta del episodio se llama `data`, o si su padre es la raíz del proyecto, el archivo se queda dentro del episodio y no se escribe en la raíz. Si se borra, se reconstruye en seco con:

```bash
python3 tools/rebuild_series_manifest.py --series-dir /ruta/a/la/serie --series-name Nombre
```

`--apply` lo escribe. El detalle está en `docs/20-rebuild-series-manifest.md`.

**Cargar externo** acepta `.txt`, `.md` y `.srt`.

### Whisper, solo sin texto externo

En **Texto y referencia**, **Generar con Whisper** está en la misma fila que **Cargar externo…**. Transcribe la pista de audio elegida y escribe `{video}.whisper.srt` junto al vídeo. Ese nombre no lo carga el buscador de subtítulos sidecar. La transcripción usa detección de voz para que los tiempos de cada frase coincidan con el vídeo.

El texto generado aparece debajo de la línea seleccionada, con la marca **Whisper (Generado)**, y se compara con el clip igual que un `.srt` de referencia. No reemplaza las oraciones del editor.

Whisper solo funciona cuando no hay un `.txt`, `.md` o `.srt` cargado con **Cargar externo…**. Si esa referencia ya está cargada, el botón queda deshabilitado. Extraer subtítulos, abrir un `.srt` y cargar un texto externo siguen igual.

La transcripción corre en segundo plano y se puede cancelar. Si se cancela, no se carga un `.srt` a medias. El modelo por defecto es `small`, en CPU. La primera vez puede descargar el modelo; en este equipo el modelo `small` ya estaba en caché.

## Fase 11 — Detección OUTDATED (fingerprint)

Tras **Generar clip**, se guarda un `generation_fingerprint` con tiempos,
padding, texto, vídeo y pistas usadas al cortar.

Si cambia la configuración (padding global, pista de audio/vídeo, texto, tiempos, etc.),
los clips ya generados pasan a **`[OUTDATED]`** (amarillo en la lista).
Cambiar de máquina o de carpeta no los marca desactualizados: al abrir se reubica también la ruta del vídeo guardada en el fingerprint.

| Estado | Lista | Significado |
|--------|-------|-------------|
| `pending` / `preview` | Visible | Sin generar o solo previsualizado |
| `exported` | Visible, con `[✓]` | Archivos coinciden con la config |
| `outdated` | Visible `[OUTDATED]` | Archivos en disco ya no coinciden |

- Regenera con **Generar clip** para actualizar el fingerprint.
- **Exportar TSV** avisa si hay clips desactualizados e incluye los `exported` y los `outdated`.

## Fase 12 — Generación por lotes y cancelación

Los botones **Generar todos pendientes** y **Cancelar lote** están en la ventana, pero todavía no funcionan. El corte que se usa es **Generar clip**, de uno en uno. El trabajo futuro está en `TASKS.md`.

## Fase 13 — Edición, lista y layout

| Control | Efecto |
|---------|--------|
| **Texto** (panel izquierdo) | Edita la oración seleccionada; se refleja al instante en la lista |
| **Dividir clip** | Parte el clip en la posición de reproducción (o punto medio) |
| **Fusionar / Eliminar** | Sin cambio de comportamiento |
| Lista `[✓]` | Clips ya generados permanecen visibles con marca de verificación |
| Scroll panel izquierdo | Acceso a «Traducción (opcional)» en ventanas pequeñas |

- La trazabilidad SRT (`#1`, `#2`…) sigue en **Subtítulos incluidos en el clip** (panel derecho).
- «Aplicar tiempos» mantiene la fila seleccionada.

## Traducción (opcional)

El grupo **Traducción (opcional)** elige el proveedor: **Ninguna**, **DeepL** o **Gemini (Google AI Studio)**. Solo se ve la fila de clave del proveedor activo.

En la GUI la traducción arranca al guardar el proyecto, en segundo plano, o al pulsar **Exportar TSV**, de forma síncrona. Se piden líneas de clips generados (`exported` u `outdated`) que todavía no tienen traducción. Si falta la clave, el TSV se escribe igual y la columna de traducción queda vacía.

La clave no se guarda en el `.anki-project.json` ni en el repositorio. DeepL usa `DEEPL_API_KEY` o `~/.config/anki_video_tool/deepl_key.txt`. Gemini usa `GEMINI_API_KEY` o `~/.config/anki_video_tool/gemini_key.txt`. **Recordar API key** escribe ese archivo local.

Gemini acepta la clave de AI Studio, también las nuevas que empiezan por `AQ.`. El modelo y la versión de API están en `core/clip_engine.py`. Para cambiarlos sin tocar el resto del código, usa `GEMINI_MODEL` y `GEMINI_API_VERSION`. El valor por defecto es `gemini-flash-latest` sobre `v1beta`. `google-genai` 3 usa `v1` por defecto, y en esa versión `gemini-flash-latest` responde 404 aunque la clave sea válida.

La caché de la GUI es `translations_cache.json` junto al JSON del proyecto. Tiene un cubo `deepl` y otro `gemini`. Una traducción vacía no se guarda.

El CLI `cut_clips.py --translate` usa DeepL.

## Cómo abrir un vídeo para editar

Desde la raíz del proyecto:

```bash
sudo apt install -y python3-venv ffmpeg libmpv2 libxcb-cursor0
# Opcional si PySide6 viene de apt: python3-pyside6.qtsvg

python3 -m venv .venv
.venv/bin/pip install -r requirements.txt   # PySide6, python-mpv, deepl, google-genai

./run_gui.sh
```

### Pasos en la interfaz

1. **Archivo → Abrir vídeo…** — elige tu `.mkv` / `.mp4` / `.webm`.
2. En el diálogo **Análisis del archivo multimedia**:
   - Revisa pistas de vídeo, audio y subtítulos.
   - Elige **pista de audio** (para los clips).
   - Elige **pista de subtítulos embebida** (si la hay) o deja «Ninguno».
   - Pulsa **OK** (Cancelar no carga el vídeo).
3. Carga subtítulos de una de estas formas:
   - **Archivo → Extraer subtítulos del vídeo…** (si elegiste pista embebida en el paso 2).
   - **Archivo → Abrir subtítulo (.srt)…** (archivo `.srt` externo).
4. Ajusta opciones de parseo (shift, idioma, etc.) y confirma.
5. Selecciona una línea en la lista → **Probar clip** → edita tiempos → **Generar clip**.
6. **Ctrl+S** o **Archivo → Guardar proyecto** para retomar más tarde.

El vídeo se reproduce en el panel negro izquierdo (requiere `python-mpv` + `libmpv`).

## Trabajo pendiente

La edición de texto, dividir clip, la lista con `[✓]`, la traducción y Whisper ya forman parte del editor. Lo que falta está en `TASKS.md`: corte solo de audio, yt-dlp, la pestaña de Whisper y el lote.
