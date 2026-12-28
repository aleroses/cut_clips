# Tareas pendientes

Lista de trabajo futuro. Incluye funciones nuevas y partes de la interfaz que todavía no funcionan.

## Reglas

- No cambiar funciones ni características que ya funcionan.
- No modificar código que ya hace su trabajo, salvo el punto de entrada mínimo para abrir una pestaña nueva.
- El diseño de cada pestaña está por ver. Se pueden proponer opciones, pero no se implementa un diseño hasta que se autorice.
- Se pueden añadir más tareas aquí.

## Pestañas

La ventana tendrá pestañas para no mezclar estas herramientas con el editor actual:

1. **Editor** — la interfaz clásica, tal como está ahora.
2. **yt-dlp** — descarga desde un enlace.
3. **Whisper** — generar subtítulos cuando los existentes no sirven.

## Tareas

### 1. Cortar audio con un SRT

Poder abrir un audio (podcast u otro archivo solo de audio) junto con su `.srt` y cortar por los tiempos elegidos.

- Genera un `.mp3` con el tramo cortado.
- Genera un `.tsv` que se subira en Anki.
- Genera todo lo que genera cuando se trabaja con videos pero sin el clip `.webm`.
- No genera clip de vídeo.
- El resto del flujo (revisar tiempos, cortar, exportar) debe poder usarse igual que con un vídeo, limitado a audio.

Hoy la interfaz abre vídeo y, al generar, escribe `.webm` y `.mp3`. El corte solo de audio existe en la línea de comandos (`cut_clips.py --media audio`), no como flujo de la interfaz.

### 2. Descargar con yt-dlp

En la pestaña de yt-dlp, pegar un enlace de YouTube y descargar el vídeo con su `.srt`.

- Al terminar, poder pasar ese archivo al editor como vídeo para cortar.
- Valorar también pasarlo como audio, si el material se va a cortar solo en `.mp3`.

### 3. Subtítulos con Whisper

En la pestaña de Whisper, generar subtítulos cuando los que vienen con el archivo no están bien y hace falta otra opción.

- El resultado debe poder usarse como el `.srt` del editor.
- La herramienta concreta (Whisper u otra) y dónde queda el archivo generado se deciden con el diseño de esa pestaña.

La primera versión de Whisper ya está en el editor, como referencia de comparación cuando no hay texto externo. Esa pestaña sigue pendiente.

### 4. Generar todos los pendientes y cancelar el lote

**Generar todos pendientes** y **Cancelar lote** todavía no funcionan. Quedan para más adelante. Hasta entonces, el corte que se usa es **Generar clip**, de uno en uno.

Cuando se retome:

- Al pulsar **Generar todos pendientes**, primero debe salir una advertencia. El mensaje propuesto es:

  > Las oraciones pendientes pueden no estar bien alineadas con el audio. Si hay un desfase de tiempos o de texto, el lote cortaría esos errores en todos los clips. Conviene revisar unas cuantas líneas con **Probar clip** antes de continuar.

- Aunque el botón diga generar todos los pendientes, el trabajo debe ir poco a poco: un clip, o un grupo pequeño, y luego el siguiente. No debe lanzar el episodio entero de una sola vez.
- Mientras avanza, la ventana debe decir cuántos clips lleva hechos y cuántos faltan.
- Después de cada paso debe preguntar si continuar o detenerse, para poder revisar lo que ya se generó.
- Así una máquina con pocos recursos no se congela, y un desfase se ve antes de cortar el resto.
- Cada clip generado debe quedar igual que al pulsar **Generar clip**: `.webm` y `.mp3` en `output_files/`, nombres correctos y estado exportado.
- El diálogo puede seguir ofreciendo omitir archivos que ya existen o sobrescribirlos.
- **Cancelar lote**, o detenerse en la pregunta, debe parar el trabajo. Los clips ya escritos se conservan. Los que no llegaron a generarse vuelven a su estado anterior.
- Mientras el lote corre, **Generar clip** individual sigue bloqueado.
- Hay que comprobarlo con un episodio real, no solo con el código ya escrito.
