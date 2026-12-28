# Rutas portables en `.anki-project.json`

Hoy el proyecto guarda rutas absolutas de la máquina donde se creó. Al abrirlo en otro equipo, esas rutas no se reescriben. Si la carpeta del episodio viaja completa, los archivos están al lado del JSON, pero la GUI sigue buscando el disco antiguo.

Este documento compara formas de hacer que el mismo JSON se reconozca en cualquier máquina, siempre que el vídeo, los subtítulos, `output_files/` y el propio proyecto se copien juntos.

## Qué se guarda ahora

En los proyectos de Spawn, por ejemplo, aparecen rutas como:

```text
/home/ale/Documents/projects/anki_video_tool/data/Spawn_S01/S01E04
```

Campos que dependen de una ruta de disco:

| Campo | Dónde vive | Uso al abrir |
|-------|------------|--------------|
| `root_dir` | raíz del JSON | Carpeta del episodio. De aquí sale `series_manifest.json`. |
| `video_path` | episodio | Vídeo que carga mpv y FFmpeg. |
| `subtitle_path` | episodio | SRT externo o extraído. |
| `output_dir` | episodio | Carpeta de clips. |
| `clips[].video_path` y `clips[].audio_path` | cada clip generado | Ruta del `.webm` y del `.mp3`. |
| `gui_reference_map.reference_path` | dentro de `media_info` | SRT, TXT o MD de referencia. |

`translations_cache.json` no depende de una ruta guardada: la GUI lo busca junto al JSON abierto.

Al abrir, `load_project()` lee el JSON tal cual. `_apply_loaded_project_state()` asigna `root_dir` y `video_path` sin comprobar si existen en esta máquina. Si hay clips ya exportados, intenta escribir el manifiesto de la serie en la carpeta padre de `root_dir`. Con una ruta de otra máquina eso puede intentar crear `/home/otro-usuario` y fallar por permisos.

Guardar el proyecto otra vez escribe las rutas absolutas de la sesión actual. Abrir el JSON no actualiza el archivo.

## Condición para que funcione en otra máquina

El JSON solo puede reencontrar los medios si la estructura relativa se mantiene. El caso habitual de este repositorio es:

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

Si el vídeo queda fuera de esa carpeta, hace falta una ruta absoluta o que la persona lo vuelva a elegir.

En el JSON conviene guardar separadores `/`, también en Windows. Al resolver en disco se usa `pathlib` o `os.path`, para que el mismo archivo sirva en Linux y en Windows.

## Formas de solucionarlo

### 1. Guardar rutas relativas al JSON

Al guardar, convertir cada ruta que esté dentro de la carpeta del proyecto a una ruta relativa:

```text
root_dir: "."
video_path: "Todd.McFarlanes.Spawn.S01E04....mkv"
subtitle_path: "Todd.McFarlanes.Spawn.S01E04....track2.srt"
output_dir: "output_files"
clips[].video_path: "output_files/Todd_McFarlanes_Spawn_S01E04_Line_0547.webm"
reference_path: "S01E04_Dominoes.txt"
```

Al abrir, unir esas rutas con la carpeta donde está el `.anki-project.json`.

Ventajas:

- El JSON queda portable mientras la carpeta del episodio se copie entera.
- No depende del nombre de usuario ni de `Documents/projects/...`.
- Encaja con el flujo actual: el proyecto sugerido ya se guarda junto al vídeo.

Límites:

- Los JSON antiguos siguen teniendo rutas absolutas. Hace falta leer también ese formato.
- Si alguien guarda el JSON en otra carpeta, lejos del vídeo, la ruta relativa deja de apuntar al medio.
- Un archivo fuera de la carpeta del proyecto necesita otra regla: dejarlo absoluto, o guardar `../otra-carpeta/archivo`.

Esta es la base más estable para compartir proyectos.

### 2. Al abrir, reubicar rutas absolutas que ya no existen

Sin cambiar todavía el formato de guardado:

1. Abrir el JSON.
2. Si `video_path` existe, usarlo.
3. Si no existe, buscar el mismo nombre de archivo en la carpeta del JSON.
4. Hacer lo mismo con el SRT, la referencia, `output_dir` y los clips.
5. Poner `root_dir` en la carpeta del JSON cuando la ruta guardada no exista.
6. Seguir la carga con esas rutas locales.

Ventajas:

- Arregla los proyectos actuales de Spawn sin editarlos a mano.
- Sirve cuando copias la carpeta a otra máquina o a otro usuario.

Límites:

- El JSON en disco sigue con la ruta vieja hasta el siguiente guardado.
- Si hay dos archivos con el mismo nombre, el nombre solo no basta.
- Si la carpeta se reorganizó, la búsqueda por nombre de archivo falla.

Esta opción es la compatibilidad necesaria para no romper lo ya guardado.

### 3. Guardar ruta relativa y conservar la absoluta como pista

Cada medio llevaría dos datos, o una ruta relativa más un campo opcional con la última ruta absoluta conocida.

Al abrir, el orden sería:

1. Ruta relativa junto al JSON, si el archivo está ahí.
2. Ruta absoluta, si todavía existe en esta máquina.
3. Nombre de archivo en la carpeta del JSON.
4. Si nada coincide, pedir el archivo.

Ventajas:

- Portable al copiar la carpeta.
- En la misma máquina sigue funcionando aunque el JSON se mueva y el vídeo no.

Límites:

- El esquema crece.
- Hay que decidir qué se escribe al guardar para no volver a dejar solo la ruta absoluta.

Es útil si a veces el JSON y el vídeo no viven juntos. Para el flujo actual, donde el proyecto se guarda en la carpeta del episodio, la opción 1 más la 2 cubren el mismo caso con menos campos.

### 4. Reescribir el JSON al abrirlo

Después de reubicar las rutas, guardar el proyecto con las rutas de esta máquina, relativas o absolutas.

Ventajas:

- El archivo queda alineado con el disco actual.
- El siguiente equipo recibe un JSON ya corregido si se guarda antes de copiarlo.

Límites:

- Abrir un proyecto modificaría el archivo aunque la persona no haya editado nada.
- Si se guardan otra vez rutas absolutas, el JSON vuelve a quedar atado a esa máquina.
- Conviene marcar el proyecto como modificado y dejar que Guardar lo escriba, o preguntar antes de reescribir.

Reescribir al abrir solo tiene sentido si lo que se escribe son rutas relativas.

### 5. Pedir el archivo cuando no se encuentra

Si el vídeo o el SRT no aparecen, mostrar un diálogo para elegirlos y actualizar el estado en memoria.

Ventajas:

- Cubre el caso en que los medios no viajaron junto al JSON.
- Ya existe un aviso parecido cuando falta el vídeo.

Límites:

- No resuelve solo el problema de compartir una carpeta completa.
- Si `root_dir` sigue siendo la ruta antigua, el manifiesto de la serie puede fallar aunque el vídeo ya se haya elegido a mano.
- Hay que actualizar también `root_dir`, `output_dir` y las rutas de los clips, no solo el vídeo.

Sirve como último paso, después de la búsqueda automática.

### 6. Reescribir las rutas con un script o a mano

Un reemplazo de `/home/ale/Documents/projects/anki_video_tool` por la carpeta actual deja esos JSON usables en esta máquina.

Ventajas:

- Rápido para desbloquear el trabajo de hoy.

Límites:

- Hay que repetirlo en cada máquina.
- El siguiente guardado en otro equipo vuelve a escribir rutas absolutas.
- No cambia el comportamiento de la GUI.

Sirve como parche puntual. No es la solución para compartir el JSON.

## Qué conviene hacer

La combinación que cubre tu caso es:

1. **Compatibilidad al abrir.** Si una ruta absoluta no existe, resolverla respecto a la carpeta del JSON abierto. `root_dir` pasa a ser esa carpeta cuando la guardada no existe. Así S01E01 a S01E04 se pueden abrir aquí sin editar el JSON a mano.
2. **Guardar rutas relativas.** El próximo Ctrl+S escribe rutas respecto al propio JSON, con `/`. El archivo queda usable en otra máquina si la carpeta del episodio viaja completa.
3. **Leer los dos formatos.** Rutas relativas nuevas y rutas absolutas antiguas.
4. **No escribir fuera de una carpeta válida.** Si `root_dir` no existe y no se pudo reubicar, no llamar a `os.makedirs()` sobre una ruta de otro usuario. Mostrar el error y no dejar la carga a medias.
5. **Pedir el archivo solo si la búsqueda automática falla.**

Con eso, abrir el proyecto en otra máquina reconoce los archivos que están junto al JSON. El JSON se actualiza cuando guardas, y lo que se guarda ya no depende de `/home/ale` ni de `/home/ghost`.

## Detalles a decidir antes de implementarlo

- Si una ruta absoluta antigua todavía existe en esta máquina, usarla aunque el JSON se haya abierto desde otra carpeta. Eso conserva proyectos cuyo vídeo no está junto al JSON.
- Si la ruta absoluta no existe, preferir la carpeta del JSON.
- Guardar `root_dir` como `"."` cuando el proyecto está en la carpeta del episodio.
- Reubicar también `gui_reference_map.reference_path`. El texto de referencia ya va dentro del JSON, pero al abrir se relee el archivo externo si la ruta existe.
- Los clips generados deben reencontrar `output_files/` local. Si no, la GUI puede marcarlos desactualizados o buscar clips en la ruta antigua.
- `series_manifest.json` no va dentro del JSON del episodio. Tiene que viajar en la carpeta de la serie, junto a `S01E04/`.
- Añadir pruebas de carga con rutas absolutas rotas, rutas relativas y un JSON guardado en Linux abierto con separadores `/`.
- El cambio es de persistencia multiplataforma. Si entra en la rama `linux`, anotarlo en `docs/PENDING_WINDOWS.md`.

## Qué no hace falta para este problema

- Un servicio en la nube o un identificador de máquina.
- Guardar el vídeo dentro del JSON.
- Cambiar el formato TSV de Anki.

El JSON ya contiene tiempos, textos y estado de cada línea. Lo que falta es resolver dónde están los archivos cuando cambia el disco o el usuario.
