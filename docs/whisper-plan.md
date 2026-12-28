# Whisper plan

Plan para añadir transcripción local con Whisper. La primera versión ya está en el editor.

El Whisper que ya estaba en este equipo sirve: `faster-whisper` 1.2.1, modelo `small` en caché, CPU e `int8`. Esa instalación vivía en otro entorno. La GUI de cut_clips usa el mismo motor desde su propio `.venv`.

Ninguna función actual cambia. Whisper se añade como una fuente más: extrae subtítulos o texto del audio, los muestra en pantalla y permite compararlos con el texto del clip.

Si no hay un `.txt` de diálogos, esa transcripción cubre la comparación. Extraer pistas embebidas, abrir un `.srt` y cargar un `.txt` siguen igual.

## Estado actual

Hoy el editor ya tiene tres entradas de texto:

| Entrada | Dónde | Qué produce |
| --- | --- | --- |
| Extraer subtítulos del vídeo | `Archivo → Extraer subtítulos del vídeo…` | `.srt` desde una pista textual embebida |
| Abrir subtítulo | `Archivo → Abrir subtítulo (.srt)…` | Carga un `.srt` externo |
| Cargar externo | Botón **Cargar externo…** | Compara el clip con un `.txt`, `.md` o `.srt` |

La extracción usa FFmpeg y deja el archivo en `{video}.track{N}.srt`. El parseo posterior pasa por `generate_sentences()` en `core/subtitle_parser.py`.

La comparación vive en `core/reference_alignment.py` y `core/subtitle_text.py`:

- Un `.txt` o `.md` se alinea por palabras contra los cues del vídeo.
- Un `.srt` se compara por solape de tiempo, con 0.5 s de tolerancia.

Si la pista es gráfica (PGS/VobSub), la app pide un `.srt` de otra fuente. Ahí Whisper encaja de forma natural.

`TASKS.md` pide una pestaña Whisper aparte. Ese diseño de pestañas sigue sin autorizarse. Este plan no implementa pestañas.

## Objetivo

Añadir una acción nueva: transcribir el audio con Whisper, mostrar ese texto en pantalla y usarlo para comparar.

Casos de uso:

1. No hay `.txt` de diálogos y hace falta una referencia para comparar.
2. El vídeo no tiene subtítulos textuales útiles y hace falta un texto en pantalla.

El resultado de Whisper se muestra en la interfaz. Si trae tiempos, puede guardarse como `.srt`. Las funciones actuales no se sustituyen ni se reescriben.

## Qué no cambia

- Extraer subtítulos embebidos sigue igual.
- Abrir un `.srt` sigue igual.
- Cargar un `.txt`, `.md` o `.srt` de referencia sigue igual.
- El corte, el TSV y el manifiesto de serie no dependen de Whisper.
- La CLI actual (`cut_clips.py`, `parse_srt_preview.py`, `inspect_media.py`) no se reescribe.
- El diseño de pestañas de `TASKS.md` no entra en esta primera versión.

## Motor recomendado

Recomendación: **faster-whisper** (CTranslate2), ejecutado en local.

Motivos:

- Devuelve segmentos con inicio, fin y texto, suficientes para escribir un `.srt`.
- En CPU usa `int8` y cabe en un equipo sin NVIDIA.
- El modelo se descarga una vez y luego funciona sin red.
- Se puede aislar en un módulo propio y llamar desde un `QRunnable`, igual que `ExtractSubtitleTask`.

Otras opciones, y por qué no son la primera elección:

| Opción | Ventaja | Inconveniente |
| --- | --- | --- |
| `openai-whisper` | API conocida | Más lento y más pesado en CPU |
| `whisper.cpp` | Binario ligero | Hay que empaquetar o exigir un ejecutable aparte |
| Gemini | Ya está en `requirements.txt` | Necesita red y clave; el audio sale del equipo |

Este equipo de trabajo tiene CPU AMD, gráfica integrada Phoenix, 16 hilos y 14 GiB de RAM. No hay CUDA. El plan asume CPU.

Modelo inicial sugerido: `small`. `medium` queda como opción si la calidad no basta. `large-v3` no es el valor por defecto en 14 GiB de RAM.

La dependencia debe ser opcional. La app tiene que arrancar aunque Whisper no esté instalado.

Propuesta de archivos de dependencias:

- `requirements.txt` se queda como está.
- `requirements-whisper.txt` añade `faster-whisper`.

## Arquitectura

Módulo nuevo, con nombre en inglés:

```text
media/whisper_transcribe.py
```

Responsabilidad:

- Recibir la ruta del vídeo o del audio.
- Extraer audio temporal con FFmpeg si hace falta.
- Transcribir con faster-whisper.
- Escribir un `.srt` UTF-8.
- Devolver la ruta del `.srt` y un resumen (idioma, modelo, duración).

La GUI no llama al modelo en el hilo principal. Un worker nuevo, `WhisperTranscribeTask`, sigue el mismo patrón que `ExtractSubtitleTask`: `QThreadPool`, señal `finished`, mensaje de error si falta el paquete o FFmpeg.

Cuando el `.srt` existe, el editor lo usa como referencia de comparación:

```text
Whisper → {video}.whisper.srt → comparación por tiempo con las oraciones ya cargadas
```

No pasa por **Abrir subtítulo** ni reemplaza la lista de oraciones. El parseo de comparación reutiliza la lectura de un `.srt` externo.

### Nombre del archivo

Junto al vídeo, para no pisar un sidecar ni una extracción:

```text
{video}.whisper.srt
```

Ejemplo: `episode.mkv` produce `episode.whisper.srt`.

`.gitignore` ya ignora `*.srt`. El archivo generado no entra al repositorio.

### Audio de entrada

Usar la pista de audio ya elegida en el diálogo ffprobe (`audio_track`). Si el archivo es solo audio, transcribir ese archivo.

FFmpeg puede dejar un WAV temporal mono a 16 kHz. El temporal se borra al terminar, también si la transcripción falla.

## Flujo nuevo

Whisper no reemplaza ningún botón actual. Añade un camino paralelo.

1. El usuario abre el vídeo y carga los subtítulos, igual que ahora.
2. Si no hay un texto externo cargado, pulsa **Generar con Whisper**.
3. La app usa el idioma de subtítulos, el modelo `small` y detección de voz.
4. Escribe `{video}.whisper.srt`.
5. El texto del clip seleccionado aparece debajo, marcado **Whisper (Generado)**.
6. Esa transcripción se compara con las oraciones ya cargadas. No las reemplaza.

Hace falta tener subtítulos cargados para comparar. El `.txt` manual sigue disponible. Si se carga con **Cargar externo…**, Whisper queda deshabilitado.

## Interfaz

La acción está en el grupo **Texto y referencia**, sin pestañas y sin tocar el menú Archivo.

- Botón **Generar con Whisper**, en la misma fila que **Cargar externo…**.
- El texto del clip seleccionado aparece debajo, con la marca **Whisper (Generado)**.
- El botón solo se habilita cuando no hay un `.txt`, `.md` o `.srt` cargado con **Cargar externo…**.

`TASKS.md` habla de una pestaña Whisper. Esa pestaña queda fuera de esta primera versión, salvo que se autorice más adelante. El módulo `media/whisper_transcribe.py` serviría igual en los dos diseños.

Textos visibles de la GUI pueden seguir en español, como el resto de la interfaz. Nombres de módulos, funciones, clases y archivos nuevos van en inglés.

## Transcripción

No hay un diálogo aparte. El botón usa estos valores:

| Campo | Valor |
| --- | --- |
| Idioma | El idioma de subtítulos ya elegido, o `en` |
| Modelo | `small` |
| Dispositivo | `cpu` |
| Compute type | `int8` |
| VAD | activado, para conservar los tiempos del vídeo |
| Salida | `{video}.whisper.srt` |

Durante el trabajo:

- La ventana no se congela.
- La barra de estado indica que Whisper está transcribiendo.
- Se puede cancelar. Si se cancela, no se carga un `.srt` a medias.

Si falta `faster-whisper`, el mensaje dice cómo instalarlo:

```bash
.venv/bin/python -m pip install -r requirements-whisper.txt
```

`requirements-whisper.txt` fija `av<19`, porque `faster-whisper` 1.2.1 no abre el audio con `av` 19.

La primera ejecución descarga el modelo si no está en caché. Eso puede tardar y ocupar disco. La aplicación lo avisa antes de empezar.

## Fases

### Fase 0 — Decisiones

Quedó autorizado el botón en el editor actual, con modelo `small`. No se modifica ninguna función actual.

### Fase 1 — Núcleo

- Crear `media/whisper_transcribe.py`.
- Escribir el `.srt` con timestamps `HH:MM:SS,mmm`.
- Añadir `requirements-whisper.txt`.
- Tests con un doble del modelo: no descargar Whisper en cada test.

### Fase 2 — Worker y pantalla

- `WhisperTranscribeTask` en la GUI.
- Acción nueva para transcribir.
- Mostrar el texto generado en pantalla.
- No alterar extraer, abrir `.srt` ni cargar `.txt`.

### Fase 3 — Comparación

- Si ya hay cues, usar el `.srt` de Whisper como referencia.
- Reutilizar `_load_external_srt_reference()`.
- No reemplazar los segmentos del editor.

### Fase 4 — Documentación

- Actualizar `docs/04-gui.md` y `README.md`.
- Anotar el cambio en `docs/PENDING_WINDOWS.md` cuando exista el commit.

### Fase 5 — Pestaña, solo si se autoriza

Mover la misma lógica a una pestaña. El módulo de transcripción no cambia.

## Pruebas

Tests automáticos, sin modelo real:

- El escritor SRT produce bloques válidos.
- Un worker cancelado no deja un `.srt` parcial como resultado bueno.
- Si `faster-whisper` no está instalado, la GUI muestra el error y sigue usable.
- El texto de Whisper se muestra en pantalla.
- Si ya hay segmentos abiertos, la comparación no los borra.
- Extraer subtítulos, abrir un `.srt` y cargar un `.txt` siguen funcionando igual.

Prueba manual:

1. Vídeo con pista textual: extraer con FFmpeg, como ahora.
2. Cargar un `.txt` de referencia, como ahora.
3. Vídeo sin `.txt`: transcribir con Whisper, ver el texto en pantalla y comparar.
4. Cancelar a mitad de una transcripción.

## Riesgos

| Riesgo | Mitigación |
| --- | --- |
| CPU lenta en un episodio largo | Modelo `small`, aviso de duración, trabajo en segundo plano |
| Primera descarga del modelo | Aviso previo; no bloquear el arranque de la app |
| RAM justa con `medium` | Dejar `small` por defecto |
| Tiempos de Whisper distintos a los del `.srt` del vídeo | La comparación usa el solape y la tolerancia ya existentes |
| Texto inventado o nombres propios mal oídos | El editor sigue permitiendo corregir cada línea |
| Dependencia pesada | Paquete opcional, fuera de `requirements.txt` |

## Fuera de alcance

- yt-dlp.
- Corte solo de audio en la GUI.
- Traducir con Whisper.
- Sustituir DeepL o Gemini.
- Enviar audio a un servicio en la nube.

## Criterio de listo

La primera versión está lista cuando:

1. Whisper puede transcribir el audio y mostrar el texto en pantalla.
2. Si no hay `.txt`, esa transcripción sirve para comparar.
3. Extraer subtítulos, abrir un `.srt` y cargar un `.txt` siguen funcionando igual.
4. Sin el paquete de Whisper, la app abre y el resto de funciones no se rompe.
