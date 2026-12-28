# Rutas portables en `.anki-project.json`

Este es el comportamiento actual al abrir y guardar un proyecto.

Un `.anki-project.json` se puede abrir en otra máquina si la carpeta del episodio viaja completa. Al abrir, las rutas se resuelven respecto al JSON. Al guardar, las rutas que están dentro de esa carpeta se escriben relativas, con `/`.

La lógica está en `persistence/project_paths.py`. `load_project()` y `save_project()` la aplican en `persistence/store.py`.

## Qué se guarda

Campos que dependen de una ruta de disco:

| Campo | Dónde vive | Uso al abrir |
|-------|------------|--------------|
| `root_dir` | raíz del JSON | Carpeta del episodio. De aquí sale `series_manifest.json`. |
| `video_path` | episodio | Vídeo que carga mpv y FFmpeg. |
| `subtitle_path` | episodio | SRT externo o extraído. |
| `output_dir` | episodio | Carpeta de clips. |
| `clips[].video_path` y `clips[].audio_path` | cada clip generado | Ruta del `.webm` y del `.mp3`. |
| `generation_fingerprint.video_path` | cada clip generado | Vídeo fuente usado al cortar. |
| `gui_reference_map.reference_path` | dentro de `media_info` | SRT, TXT o MD de referencia. |
| `translation.cache_path` | episodio | Caché de traducción, si tiene ruta. |

`translations_cache.json` no depende de una ruta guardada: la GUI lo busca junto al JSON abierto.

`series_manifest.json` no va dentro del JSON del episodio. Tiene que viajar en la carpeta de la serie, junto a `S01E04/`.

## Estructura esperada

```text
Spawn_S01/
  series_manifest.json
  S01E04/
    Todd_McFarlanes_Spawn_S01E04.anki-project.json
    episodio.mkv
    episodio.track2.srt
    S01E04_Dominoes.txt
    translations_cache.json
    output_files/
      ...Line_0660.webm
      ...Line_0660.mp3
```

Si el vídeo queda fuera de esa carpeta, el guardado conserva su ruta absoluta.

## Al abrir

`load_project()` lee el JSON y llama a `resolve_project_paths()`.

1. Una ruta relativa se une a la carpeta del `.anki-project.json`.
2. Una ruta absoluta POSIX, de unidad Windows o UNC se conserva si el archivo o la carpeta todavía existen en esta máquina.
3. Si esa ruta absoluta ya no existe, se prueba el mismo final de ruta bajo la carpeta del JSON: primero las carpetas finales y el nombre del archivo.
4. Si `root_dir` no queda en una carpeta existente, se usa la carpeta del JSON.
5. La misma regla se aplica a `generation_fingerprint.video_path`, para que un cambio de máquina no marque los clips generados como desactualizados.

Abrir el proyecto no reescribe el JSON. Las rutas viejas siguen en disco hasta el siguiente Guardar.

La resolución ocurre una vez, al cargar. Durante la edición, la sesión usa las rutas ya resueltas en memoria. No hay un recorrido recursivo del disco.

Si después de reubicar falta el vídeo, la GUI muestra el aviso de vídeo no encontrado y permite abrirlo a mano.

Si la carpeta de la serie no existe y su padre tampoco, no se intenta crear el manifiesto en una ruta de otro usuario.

## Al guardar

`save_project()` escribe una copia portable del JSON:

```text
root_dir: "."
video_path: "Todd.McFarlanes.Spawn.S01E04....mkv"
subtitle_path: "Todd.McFarlanes.Spawn.S01E04....track2.srt"
output_dir: "output_files"
clips[].video_path: "output_files/Todd_McFarlanes_Spawn_S01E04_Line_0547.webm"
generation_fingerprint.video_path: "Todd.McFarlanes.Spawn.S01E04....mkv"
reference_path: "S01E04_Dominoes.txt"
```

Una ruta fuera de la carpeta del JSON se deja absoluta, con `/`. En memoria, la sesión sigue usando rutas absolutas de esta máquina.

Los JSON antiguos con rutas absolutas se siguen leyendo. El próximo Ctrl+S los deja relativos si los medios están junto al proyecto.

## JSON antiguos

Un proyecto guardado en otra máquina puede seguir teniendo rutas como:

```text
/home/ale/Documents/projects/anki_video_tool/data/Spawn_S01/S01E04
```

Si copias la carpeta del episodio con el vídeo, el SRT, `output_files/` y el JSON, al abrirlo se reencuentran esos archivos. No hace falta editar el JSON a mano.

## Pruebas

`tests/test_project_paths.py` cubre rutas relativas, absolutas que todavía existen, absolutas de otra máquina, rutas de Windows, el round trip al guardar y el `video_path` del fingerprint.
