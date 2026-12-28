# Desfase entre las oraciones y el texto de Whisper

Informe del desfase visto en Spawn S01E05 y del cambio que lo corrige.

## Qué se vio

En la línea `[0713] [46.746 - 51.518]` el editor muestra:

`Or do you think he's some naked red guy with horns and a goatee and a tail?`

La caja **Whisper (Generado)** mostraba otra frase:

`True evil is never what or who you expect. Sometimes it's grotesque, sometimes beautiful, sometimes it's not.`

Esa frase del episodio está más adelante, hacia `53.920 - 64.864`. El estado decía `Whisper generó la referencia: 159 diferencia(s) detectada(s)`.

## Qué se comprobó

El audio de esa ventana sí corresponde a la oración pendiente.

| Ventana de audio | Lo que se oye al transcribir solo ese tramo |
| --- | --- |
| `46.746 - 51.518` | Or do you think he's some naked red guy with horns and a goatee and a tail? |
| `38.000 - 43.000` | Would you know the devil if you saw him? Would you know his face? |
| `53.920 - 57.023` | True evil is never what or who you expect. |

Los tiempos de las oraciones pendientes coinciden con el audio y con `track2.srt`. El desfase estaba en el `.whisper.srt`.

En `Todd.McFarlanes.Spawn.S01E05...whisper.srt`, la frase del hombre rojo quedó en `00:00:38,000 --> 00:00:43,000`. La comparación por tiempo, con la tolerancia de 0.5 s, tomó entonces las cues de Whisper que caen en `46.746 - 51.518`. Esas cues eran `True evil...` y `Sometimes it's grotesque...`.

La misma llamada por defecto, sin detección de voz, puso el inicio del diálogo cerca de `30.000`, unos 9 segundos antes que el subtítulo `00:00:39,172`. Todos esos tiempos salieron en segundos enteros. Más adelante el desfase ya no era el mismo: `Scary, huh?` quedó cerca del subtítulo. No era un offset fijo del contenedor. Vídeo y audio empiezan en `0`.

Al cortar solo el tramo de la oración, Whisper sí devolvió el texto correcto. El fallo aparece al transcribir el archivo completo con los tiempos por defecto.

## Causa

`faster-whisper` se llamaba sin `vad_filter`. En este episodio el diálogo no empieza al inicio: antes hay música o silencio. Los timestamps por defecto se adelantaron. La GUI no desplazó las oraciones. Comparó bien contra un SRT de Whisper cuyos tiempos no eran los del vídeo.

## Cambio

`media/whisper_transcribe.py` pide `vad_filter=True`. La detección de voz deja cada frase en el tiempo del audio original.

Con esa opción, en el mismo tramo inicial:

| Frase | Subtítulo del episodio | Whisper con VAD |
| --- | --- | --- |
| Would you know the devil if you saw him? | 39.172 | 39.79 |
| Or do you think he's some naked red guy | 46.746 | 46.83 |
| with horns and a goatee and a tail? | 48.915 - 51.518 | 48.67 - 51.43 |
| True evil is never what or who you expect. | 53.920 | 54.15 |

Hacia el final, `Hello little girl` del subtítulo está en `1595.193` y Whisper con VAD lo situó en `1594.58 - 1599.22`.

**Generar con Whisper** quedó en la misma fila que **Cargar externo…**.

## Qué hay que repetir

El `.whisper.srt` ya generado sigue con los tiempos viejos. Hay que reiniciar la GUI y pulsar otra vez **Generar con Whisper**. La línea `46.746 - 51.518` debe mostrar la frase del hombre rojo, no `True evil...`.

Extraer subtítulos, abrir un `.srt` y **Cargar externo…** no cambian.
