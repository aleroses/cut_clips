"""Local Whisper transcription to a timed SRT reference.

The GUI imports this module without requiring faster-whisper at startup.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
from collections.abc import Callable, Iterable

DEFAULT_MODEL = "small"
DEFAULT_DEVICE = "cpu"
DEFAULT_COMPUTE_TYPE = "int8"
WHISPER_REFERENCE_SOURCE = "whisper"
INSTALL_HINT = (
    ".venv/bin/python -m pip install -r requirements-whisper.txt"
)

CancelCheck = Callable[[], bool]
SegmentSource = Callable[[str, str], Iterable[object]]


class WhisperUnavailable(RuntimeError):
    """faster-whisper is not installed in this environment."""


class TranscriptionCancelled(RuntimeError):
    """The caller asked to stop before the SRT was finished."""


class TranscriptionError(RuntimeError):
    """Audio extraction or transcription failed."""


def whisper_available() -> bool:
    try:
        import faster_whisper  # noqa: F401
    except ImportError:
        return False
    return True


def whisper_srt_path(media_path: str) -> str:
    """Return a sidecar name that the normal subtitle loader does not pick up."""
    base, _ext = os.path.splitext(os.path.abspath(media_path))
    return f"{base}.whisper.srt"


def external_reference_blocks_whisper(alignment: dict | None) -> bool:
    """True when a loaded reference did not come from Whisper."""
    if not alignment:
        return False
    return alignment.get("reference_source") != WHISPER_REFERENCE_SOURCE


def format_srt_timestamp(seconds: float) -> str:
    if seconds < 0:
        seconds = 0.0
    total_ms = int(round(seconds * 1000.0))
    hours, remainder = divmod(total_ms, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    secs, millis = divmod(remainder, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def render_srt(segments: Iterable[tuple[float, float, str]]) -> str:
    blocks = []
    index = 1
    for start, end, text in segments:
        cleaned = " ".join(str(text or "").split())
        if not cleaned:
            continue
        if end < start:
            end = start
        blocks.append(
            f"{index}\n"
            f"{format_srt_timestamp(start)} --> {format_srt_timestamp(end)}\n"
            f"{cleaned}\n"
        )
        index += 1
    return "\n".join(blocks)


def whisper_model_cached(model_name: str = DEFAULT_MODEL) -> bool:
    """True when the faster-whisper weights are already on disk."""
    repo_dir = "models--Systran--faster-whisper-" + model_name
    hub = _huggingface_hub_dir()
    snapshot_root = os.path.join(hub, repo_dir, "snapshots")
    if not os.path.isdir(snapshot_root):
        return False
    for root, _dirs, files in os.walk(snapshot_root):
        if "model.bin" not in files:
            continue
        model_path = os.path.join(root, "model.bin")
        try:
            if os.path.getsize(model_path) > 1_000_000:
                return True
        except OSError:
            continue
    return False


def transcribe_media_to_srt(
    media_path: str,
    output_path: str | None = None,
    *,
    language: str = "en",
    model_name: str = DEFAULT_MODEL,
    audio_track: int = 0,
    should_cancel: CancelCheck | None = None,
    segment_source: SegmentSource | None = None,
) -> str:
    """Transcribe media and write a UTF-8 SRT. Returns the output path.

    A cancelled or failed run does not replace an existing SRT.
    """
    media_path = os.path.abspath(media_path)
    if not os.path.isfile(media_path):
        raise TranscriptionError(f"No se encontró el archivo: {media_path}")
    output_path = os.path.abspath(output_path or whisper_srt_path(media_path))
    _raise_if_cancelled(should_cancel)
    if segment_source is None and not whisper_available():
        raise WhisperUnavailable(
            "Falta faster-whisper. Instálalo con:\n" + INSTALL_HINT
        )

    wav_path = None
    partial_path = output_path + ".partial"
    try:
        audio_path = media_path
        if segment_source is None:
            wav_path = _extract_mono_wav(media_path, audio_track)
            audio_path = wav_path
        _raise_if_cancelled(should_cancel)
        source = segment_source or _faster_whisper_segments(model_name)
        collected = []
        for segment in source(audio_path, language or "en"):
            _raise_if_cancelled(should_cancel)
            start, end, text = _segment_fields(segment)
            collected.append((start, end, text))
        body = render_srt(collected)
        if not body.strip():
            raise TranscriptionError("Whisper no encontró diálogo en el audio.")
        parent = os.path.dirname(output_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(partial_path, "w", encoding="utf-8") as handle:
            handle.write(body)
            if not body.endswith("\n"):
                handle.write("\n")
        os.replace(partial_path, output_path)
        return output_path
    finally:
        if wav_path and os.path.isfile(wav_path):
            try:
                os.remove(wav_path)
            except OSError:
                pass
        if os.path.isfile(partial_path):
            try:
                os.remove(partial_path)
            except OSError:
                pass


def _huggingface_hub_dir() -> str:
    hub = os.environ.get("HUGGINGFACE_HUB_CACHE")
    if hub:
        return hub
    home = os.environ.get("HF_HOME")
    if home:
        return os.path.join(home, "hub")
    return os.path.join(os.path.expanduser("~"), ".cache", "huggingface", "hub")


def _raise_if_cancelled(should_cancel: CancelCheck | None) -> None:
    if should_cancel is not None and should_cancel():
        raise TranscriptionCancelled("Transcripción cancelada.")


def _segment_fields(segment: object) -> tuple[float, float, str]:
    if isinstance(segment, dict):
        return (
            float(segment["start"]),
            float(segment["end"]),
            str(segment.get("text") or ""),
        )
    return (
        float(getattr(segment, "start")),
        float(getattr(segment, "end")),
        str(getattr(segment, "text") or ""),
    )


def _faster_whisper_segments(model_name: str) -> SegmentSource:
    if not whisper_available():
        raise WhisperUnavailable(
            "Falta faster-whisper. Instálalo con:\n" + INSTALL_HINT
        )

    def _source(audio_path: str, language: str) -> Iterable[object]:
        from faster_whisper import WhisperModel

        model = WhisperModel(
            model_name,
            device=DEFAULT_DEVICE,
            compute_type=DEFAULT_COMPUTE_TYPE,
        )
        # Default timestamps drift on files that start with music or silence.
        # VAD keeps each cue on the same timeline as the video.
        segments, _info = model.transcribe(
            audio_path,
            language=language or None,
            vad_filter=True,
        )
        return segments

    return _source


def _extract_mono_wav(media_path: str, audio_track: int) -> str:
    handle, wav_path = tempfile.mkstemp(prefix="cut_clips_whisper_", suffix=".wav")
    os.close(handle)
    command = [
        "ffmpeg",
        "-y",
        "-i",
        media_path,
        "-map",
        f"0:a:{int(audio_track)}",
        "-vn",
        "-ac",
        "1",
        "-ar",
        "16000",
        wav_path,
    ]
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=900,
        )
    except FileNotFoundError as exc:
        _remove_quietly(wav_path)
        raise TranscriptionError("FFmpeg no está instalado.") from exc
    except subprocess.TimeoutExpired as exc:
        _remove_quietly(wav_path)
        raise TranscriptionError("FFmpeg tardó demasiado al extraer el audio.") from exc
    if result.returncode != 0:
        _remove_quietly(wav_path)
        detail = (result.stderr or "").strip() or "error desconocido"
        raise TranscriptionError(f"No se pudo extraer el audio:\n{detail}")
    return wav_path


def _remove_quietly(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass
