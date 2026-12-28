#!/usr/bin/env python3
"""
gui_app.py

Fase 2 del pipeline Anki-Video: interfaz gráfica para revisar, fusionar,
eliminar y ajustar los tiempos de cada oración, y cortar los clips sin
tener que editar el CSV a mano.

Requiere (Debian/Ubuntu/Pop!_OS):
    sudo apt install libmpv2 libxcb-cursor0   # libmpv1 en releases antiguos
    # libxcb-cursor0: plugin Qt xcb (Qt 6.5+); sin él la GUI no arranca
    python3 -m venv .venv && .venv/bin/pip install -r requirements.txt

Uso:
    ./run_gui.sh
    # o: .venv/bin/python gui_app.py

Flujo:
    1. Archivo > Abrir vídeo... (mkv/mp4/webm) — diálogo ffprobe de pistas
    2. Archivo > Abrir subtítulo (.srt)... — con opciones de parseo
       o Archivo > Extraer subtítulos del vídeo... — desde pista embebida
    3. La lista de la derecha se llena con las oraciones agrupadas
    4. Seleccionas una línea -> se previsualiza en el panel izquierdo
    5. Ajustas Start/End si hace falta, das "Cortar" para exportar esa línea
    6. Al terminar todo el episodio: Archivo > Exportar TSV...

Notas de diseño:
    - La previsualización NO corta nada: carga el vídeo original una sola
      vez y usa el "A-B loop" nativo de mpv (ab-loop-a/ab-loop-b) para
      reproducir en bucle solo el segmento seleccionado. Cortar con ffmpeg
      solo ocurre al presionar "Cortar".
    - El corte corre en un hilo aparte (QThreadPool) para no congelar la UI.
    - "Fusionar con siguiente" une el texto y extiende el end al de la
      siguiente línea, igual que hacía la agrupación automática por oración.
    - Al exportar, se reescribe el TSV completo con las líneas restantes.
    - La traducción con DeepL es OPCIONAL: si no ingresas una API key, el
      TSV se exporta igual, solo que con la columna de traducción vacía.
"""

import difflib
import html
import os
import re
import sys
import threading
import time
import traceback
import unicodedata
import webbrowser
from dataclasses import replace

# Sustituye por tu enlace real (Ko-fi, Buy Me a Coffee, etc.)
DONATION_URL = "https://ko-fi.com/TU_USUARIO_AQUI"

from PySide6.QtCore import Qt, QEvent, QRunnable, QThreadPool, Signal, QObject, QTimer, QSize, Slot
from PySide6.QtGui import QColor, QKeyEvent, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QHBoxLayout, QVBoxLayout,
    QListWidget, QListWidgetItem, QPushButton, QLabel, QDoubleSpinBox,
    QFileDialog, QMessageBox, QFrame, QSplitter, QStatusBar, QGroupBox,
    QLineEdit, QCheckBox, QDialog, QSpinBox, QAbstractSpinBox, QPlainTextEdit,
    QTextEdit, QProgressBar, QProgressDialog, QScrollArea, QComboBox,
    QToolButton,
)

from core.subtitle_parser import generate_sentences, normalize_case, fix_punctuation_spacing, parse_srt_blocks
from core.clip_engine import (
    cut_single_clip, write_anki_tsv, detect_video_title,
    extract_episode_title, translate_texts, translate_texts_gemini, compute_padded_window,
    load_translation_cache, lookup_cached_translation,
    sanitize_filename_component, run_batch, BatchCancelToken, MIN_DURATION,
)
from core.naming import (
    choose_tsv_basename,
    clip_audio_filename,
    clip_video_filename,
    format_episode_label,
    tsv_filename,
    tsv_lock_after_mode_change,
)
from core.preview_marker import (
    preview_mark_after_delete,
    preview_mark_after_edit,
    preview_mark_after_probe,
    preview_mark_after_select,
    preview_mark_after_stop,
    row_shows_preview_mark,
)
from core.reference_alignment import align_reference_text
from core.segment_selection import next_id_after_removal
from core.subtitle_text import (
    align_reference_to_clip,
    load_reference_cues,
    reference_differences,
    reread_reference_cues,
)
from media.probe import (
    probe, summarize_media, extract_subtitle, find_subtitle_stream,
    find_sidecar_subtitle, subtitle_extract_path,
)
from media.whisper_transcribe import (
    INSTALL_HINT,
    WHISPER_REFERENCE_SOURCE,
    TranscriptionCancelled,
    TranscriptionError,
    WhisperUnavailable,
    external_reference_blocks_whisper,
    transcribe_media_to_srt,
    whisper_available,
    whisper_model_cached,
    whisper_srt_path,
)
from ui.media_info_dialog import MediaInfoDialog
from ui.no_scroll_spinbox import NoScrollDoubleSpinBox
from ui.mpv_embed import configure_mpv_environment, mpv_player_kwargs
from ui.parser_options_widget import ParserOptions
from ui.subtitle_load_dialog import SubtitleLoadDialog
from ui.icons import ICON_SIZE, load_icon
from ui.srt_split_dialog import SrtSplitDialog
from ui.theme import (
    DIFF_BORDER,
    DIFF_TEXT,
    POSITIVE,
    POSITIVE_HOVER,
    PRIMARY,
    PRIMARY_HOVER,
    TEXT,
    TEXT_DISABLED,
    TEXT_SECONDARY,
    WINDOW,
    StatusColorDelegate,
    apply_theme,
    apply_video_background,
    donation_button_style,
    fingerprint_difference_style,
    note_style,
    reference_difference_style,
    sentence_foreground,
    search_active_style,
    search_toggle_style,
)
from ui.undo_stack import EditHistory
from persistence.gui_bridge import (
    apply_outdated_status,
    build_project_from_gui,
    build_segment_fingerprint,
    clip_output_paths,
    guess_series_name,
    load_gui_state_from_project,
    parse_season_episode,
    resolve_media_kind,
)
from persistence.store import default_project_path, load_project, save_project
from persistence.series_manifest import (
    confirm_lower_series_manifest,
    episode_output_has_clips,
    highest_prior_line,
    manifest_dir_for_episode,
    read_series_manifest,
    stale_manifest_bounds,
    write_series_manifest,
)

try:
    import mpv
except (ImportError, OSError):
    mpv = None


def _safe_task_emit(emit_fn):
    """Evita traceback si la UI ya fue destruida al emitir desde un QRunnable."""
    try:
        emit_fn()
    except RuntimeError:
        pass


def _ensure_mpv_numeric_locale():
    """libmpv exige LC_NUMERIC=C; Qt lo cambia al crear QApplication."""
    import locale
    locale.setlocale(locale.LC_NUMERIC, "C")


def _configure_qt_platform_for_mpv():
    """Wayland + XWayland: forzar xcb para que wid embeba mpv en el QFrame."""
    if os.environ.get("ANKI_FORCE_MPV_GL", "").lower() in ("1", "true", "yes"):
        return
    if os.environ.get("QT_QPA_PLATFORM"):
        return
    session = os.environ.get("XDG_SESSION_TYPE", "").lower()
    if session == "wayland" and os.environ.get("DISPLAY"):
        os.environ["QT_QPA_PLATFORM"] = "xcb"


def _should_use_opengl_embed() -> bool:
    """Capa 2: Render API cuando wid no es viable (Wayland nativo sin XWayland)."""
    if os.environ.get("ANKI_FORCE_MPV_GL", "").lower() in ("1", "true", "yes"):
        return True
    if os.environ.get("ANKI_FORCE_MPV_WID", "").lower() in ("1", "true", "yes"):
        return False
    session = os.environ.get("XDG_SESSION_TYPE", "").lower()
    if session == "wayland" and not os.environ.get("DISPLAY"):
        return True
    app = QApplication.instance()
    if app is not None and app.platformName() == "wayland":
        return True
    return False


def _mpv_vo_for_embed() -> str:
    """VO recomendado para embed con wid según plataforma Qt efectiva."""
    app = QApplication.instance()
    if app is not None and app.platformName() in ("xcb", "linux"):
        return "x11,xv"
    return "gpu,x11"


def _mpv_log(level, prefix, text):
    """Registra mensajes de libmpv en consola (errores de carga/render)."""
    print(f"[mpv/{level}] {prefix}: {text}", file=sys.stderr, flush=True)


def format_playback_time(seconds: float) -> str:
    """Formatea segundos como H:MM:SS.mmm o MM:SS.mmm."""
    if seconds < 0:
        seconds = 0.0
    hours = int(seconds // 3600)
    minutes = int((seconds % 3600) // 60)
    secs = seconds % 60
    if hours:
        return f"{hours}:{minutes:02d}:{secs:06.3f}"
    return f"{minutes:02d}:{secs:06.3f}"


def format_cue_range_label(cue_indices: list) -> str:
    """Etiqueta compacta de subtítulos SRT incluidos en un clip."""
    if not cue_indices:
        return ""
    nums = [i + 1 for i in cue_indices]
    if len(nums) == 1:
        return f"SRT #{nums[0]}"
    return f"SRT #{nums[0]}–#{nums[-1]} ({len(nums)} cues)"


# ---------------------------------------------------------------------------
# Corte y traducción en segundo plano
# ---------------------------------------------------------------------------

def _translation_failure_note(failed: list[str], total: int | None = None) -> str:
    if total is not None and total > len(failed):
        succeeded = total - len(failed)
        return (
            f"{succeeded} de {total} clip(s) traducidos; "
            f"{len(failed)} fallaron (respuesta vacía de la API)"
        )
    return f"{len(failed)} clip(s) sin traducir: respuesta vacía de la API"


_GEMINI_RATE_LIMIT_HINT = (
    " — puedes esperar unos minutos, cambiar a DeepL temporalmente, "
    "o revisar tu cuota en https://ai.google.dev/gemini-api/docs/rate-limits"
)


def _append_gemini_rate_limit_hint(message: str) -> str:
    upper = message.upper()
    if any(
        token in upper
        for token in ("429", "503", "RESOURCE_EXHAUSTED", "UNAVAILABLE")
    ):
        hint_body = _GEMINI_RATE_LIMIT_HINT.strip(" —")
        if hint_body not in message:
            return message + _GEMINI_RATE_LIMIT_HINT
    return message


_FINGERPRINT_DIFF_FIELDS = (
    ("start", "Start"),
    ("end", "End"),
    ("padding_start", "Padding inicio"),
    ("padding_end", "Padding fin"),
    ("text", "Texto"),
    ("video_path", "Vídeo"),
    ("audio_track", "Pista audio"),
    ("video_track", "Pista vídeo"),
    ("width", "Ancho"),
    ("height", "Alto"),
    ("crf", "CRF"),
)


def _format_fingerprint_value(key: str, value) -> str:
    if value is None:
        return "—"
    if key == "video_path" and isinstance(value, str):
        return os.path.basename(value) or value
    if key == "text" and isinstance(value, str):
        return value.replace("\n", " ")
    return str(value)


_OUTDATED_DIFF_BASE = DIFF_TEXT
_OUTDATED_DIFF_HIGHLIGHT = DIFF_BORDER


def _highlight_diff_html(old: str, new: str) -> tuple[str, str]:
    """HTML de cada valor; solo los tramos distintos van en el color de [OUTDATED]."""
    matcher = difflib.SequenceMatcher(None, old, new, autojunk=False)
    old_parts: list[str] = []
    new_parts: list[str] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        old_chunk = html.escape(old[i1:i2])
        new_chunk = html.escape(new[j1:j2])
        if tag == "equal":
            old_parts.append(old_chunk)
            new_parts.append(new_chunk)
        elif tag == "delete":
            old_parts.append(
                f'<span style="color:{_OUTDATED_DIFF_HIGHLIGHT}">{old_chunk}</span>'
            )
        elif tag == "insert":
            new_parts.append(
                f'<span style="color:{_OUTDATED_DIFF_HIGHLIGHT}">{new_chunk}</span>'
            )
        else:
            old_parts.append(
                f'<span style="color:{_OUTDATED_DIFF_HIGHLIGHT}">{old_chunk}</span>'
            )
            new_parts.append(
                f'<span style="color:{_OUTDATED_DIFF_HIGHLIGHT}">{new_chunk}</span>'
            )
    return "".join(old_parts), "".join(new_parts)


def _fingerprint_field_diff_html(label: str, old: str, new: str) -> str:
    """Etiqueta, valor anterior, flecha centrada y valor nuevo."""
    old_html, new_html = _highlight_diff_html(old, new)
    base = _OUTDATED_DIFF_BASE
    label_html = html.escape(label)
    return (
        f'<p style="margin:0; color:{base}"><b>{label_html}:</b></p>'
        f'<p style="margin:0; color:{base}">{old_html}</p>'
        f'<p align="center" style="margin:0; color:{base}">↓</p>'
        f'<p style="margin:0; color:{base}">{new_html}</p>'
    )


class TranslationSignals(QObject):
    finished = Signal(bool, dict, str)  # success, translations, error_message


class TranslationTask(QRunnable):
    """Traduce textos con DeepL o Gemini en un hilo del pool."""

    def __init__(
        self,
        provider,
        texts,
        api_key,
        cache_path,
        task_generation: int,
        project_path: str | None,
        pending_count: int,
        target_lang="ES",
    ):
        super().__init__()
        self.setAutoDelete(False)
        self.provider = provider
        self.texts = texts
        self.api_key = api_key
        self.cache_path = cache_path
        self.target_lang = target_lang
        self.task_generation = task_generation
        self.project_path = project_path
        self.pending_count = pending_count
        self.signals = TranslationSignals()

    def run(self):
        try:
            if self.provider == "deepl":
                translations, failed = translate_texts(
                    self.texts, self.api_key, self.target_lang, self.cache_path
                )
            elif self.provider == "gemini":
                translations, failed = translate_texts_gemini(
                    self.texts, self.api_key, self.target_lang, self.cache_path
                )
            else:
                self.signals.finished.emit(True, {}, "")
                return
            error_message = (
                _translation_failure_note(failed, len(self.texts)) if failed else ""
            )
            self.signals.finished.emit(True, translations, error_message)
        except Exception as e:
            err = _append_gemini_rate_limit_hint(str(e))
            self.signals.finished.emit(False, {}, err)


class CutSignals(QObject):
    finished = Signal(int, bool, str)  # segment_id, success, message


class BatchGenerateSignals(QObject):
    finished = Signal(bool, str, list)  # success, message, completed_segment_ids


class BatchGenerateTask(QRunnable):
    """Genera varios clips en una pasada ffmpeg (run_batch)."""

    def __init__(
        self,
        video_path,
        jobs,
        audio_track=0,
        video_track=0,
        cancel_token=None,
    ):
        super().__init__()
        self.video_path = video_path
        self.jobs = jobs
        self.audio_track = audio_track
        self.video_track = video_track
        self.cancel_token = cancel_token or BatchCancelToken()
        self.signals = BatchGenerateSignals()

    def run(self):
        try:
            if self.cancel_token.cancelled:
                _safe_task_emit(
                    lambda: self.signals.finished.emit(False, "Cancelado por el usuario.", [])
                )
                return

            _vg, _ve, _ag, _ae, err = run_batch(
                self.video_path,
                self.jobs,
                width=640,
                height=480,
                crf=32,
                audio_bitrate="96k",
                mp3_bitrate="128k",
                audio_track=self.audio_track,
                video_track=self.video_track,
                cancel_token=self.cancel_token,
            )

            completed = []
            for job in self.jobs:
                video_ok = (
                    os.path.exists(job["video_path"])
                    and os.path.getsize(job["video_path"]) > 0
                )
                audio_ok = (
                    os.path.exists(job["audio_path"])
                    and os.path.getsize(job["audio_path"]) > 0
                )
                if video_ok and audio_ok:
                    completed.append(job["index"])

            if self.cancel_token.cancelled:
                _safe_task_emit(
                    lambda: self.signals.finished.emit(
                        False, "Cancelado por el usuario.", completed
                    )
                )
            elif err:
                _safe_task_emit(lambda: self.signals.finished.emit(False, err, completed))
            else:
                _safe_task_emit(lambda: self.signals.finished.emit(True, "", completed))
        except Exception as e:
            _safe_task_emit(lambda: self.signals.finished.emit(False, str(e), []))


class CutTask(QRunnable):
    def __init__(self, segment_id, video_path, start, end, output_path, media,
                 audio_track=0, video_track=0):
        super().__init__()
        self.segment_id = segment_id
        self.video_path = video_path
        self.start = start
        self.end = end
        self.output_path = output_path
        self.media = media
        self.audio_track = audio_track
        self.video_track = video_track
        self.signals = CutSignals()

    def run(self):
        try:
            ok, err = cut_single_clip(
                self.video_path, self.start, self.end, self.output_path,
                media=self.media, audio_track=self.audio_track, video_track=self.video_track,
            )
            _safe_task_emit(
                lambda: self.signals.finished.emit(self.segment_id, ok, err if not ok else "")
            )
        except Exception as e:
            _safe_task_emit(lambda: self.signals.finished.emit(self.segment_id, False, str(e)))


class WhisperSignals(QObject):
    finished = Signal(bool, str)


class WhisperTranscribeTask(QRunnable):
    def __init__(self, media_path, output_path, language, audio_track, cancel_event):
        super().__init__()
        self.media_path = media_path
        self.output_path = output_path
        self.language = language
        self.audio_track = audio_track
        self.cancel_event = cancel_event
        self.signals = WhisperSignals()

    def run(self):
        try:
            path = transcribe_media_to_srt(
                self.media_path,
                self.output_path,
                language=self.language,
                audio_track=self.audio_track,
                should_cancel=self.cancel_event.is_set,
            )
            _safe_task_emit(lambda: self.signals.finished.emit(True, path))
        except TranscriptionCancelled:
            _safe_task_emit(lambda: self.signals.finished.emit(False, "cancelled"))
        except (WhisperUnavailable, TranscriptionError, OSError) as e:
            message = str(e)
            _safe_task_emit(lambda: self.signals.finished.emit(False, message))
        except Exception as e:
            message = str(e)
            _safe_task_emit(lambda: self.signals.finished.emit(False, message))


class ExtractSubtitleTask(QRunnable):
    def __init__(self, video_path, stream_index, output_path):
        super().__init__()
        self.video_path = video_path
        self.stream_index = stream_index
        self.output_path = output_path
        self.signals = CutSignals()

    def run(self):
        try:
            extract_subtitle(
                self.video_path, self.stream_index, self.output_path, exit_on_error=False
            )
            _safe_task_emit(lambda: self.signals.finished.emit(0, True, self.output_path))
        except FileNotFoundError:
            _safe_task_emit(
                lambda: self.signals.finished.emit(0, False, "FFmpeg no está instalado.")
            )
        except RuntimeError as e:
            _safe_task_emit(lambda: self.signals.finished.emit(0, False, str(e)))
        except Exception as e:
            _safe_task_emit(lambda: self.signals.finished.emit(0, False, str(e)))


_SEARCH_HTML_TAG_RE = re.compile(r"<[^>]+>")
_SEARCH_WS_RE = re.compile(r"\s+")


def _normalize_search_text(text: str) -> str:
    """Minúsculas, sin tildes, sin etiquetas HTML y con espacios colapsados."""
    text = html.unescape(text or "")
    text = _SEARCH_HTML_TAG_RE.sub(" ", text)
    decomposed = unicodedata.normalize("NFD", text)
    without_marks = "".join(
        ch for ch in decomposed if unicodedata.category(ch) != "Mn"
    )
    return _SEARCH_WS_RE.sub(" ", without_marks.casefold()).strip()


def _search_text_matches(haystack: str, query: str, mode: str) -> bool:
    """query y haystack ya normalizados. Frase exacta o todas las palabras."""
    if not query:
        return True
    if mode == "words":
        tokens = [token for token in query.split(" ") if token]
        return all(
            re.search(r"\b" + re.escape(token) + r"\b", haystack) is not None
            for token in tokens
        )
    return re.search(r"\b" + re.escape(query) + r"\b", haystack) is not None


# ---------------------------------------------------------------------------
# Ventana principal
# ---------------------------------------------------------------------------

class MainWindow(QMainWindow):
    _REFERENCE_STYLE_NEUTRAL = ""
    _DEEPL_CONFIG_DIR = os.path.expanduser("~/.config/anki_video_tool")
    _DEEPL_KEY_FILE = os.path.join(_DEEPL_CONFIG_DIR, "deepl_key.txt")
    _GEMINI_KEY_FILE = os.path.join(_DEEPL_CONFIG_DIR, "gemini_key.txt")
    _BACKGROUND_TASK_CLOSE_MESSAGE_GENERIC = (
        "Hay tareas en segundo plano en curso (extracción de subtítulos, "
        "generación de clips, traducción, etc.).\n\n"
        "Cerrar ahora puede dejarlas incompletas o perder notificaciones en la interfaz."
    )

    def __init__(self):
        super().__init__()
        self.setWindowTitle("Anki Video Tool — Editor de clips")
        self.resize(1100, 650)

        self.video_path = None
        self.episode_title = ""
        self.segments = []  # lista de dicts: {id, start, end, text, status}
        self.next_id = 1
        self.player = None  # instancia de mpv.MPV
        self._mpv_gl_widget = None
        self._pending_mpv_path = None
        self._use_opengl_embed = False
        self.probe_data = None
        self.media_summary = None
        self.audio_track = 0
        self.video_track = 0
        self.subtitle_track_index = None
        self.subtitle_language = "en"
        self.subtitle_path = None
        self.parser_options = ParserOptions(language="en")
        self.cue_map = {}  # índice de bloque SRT -> {index, start, end, text}
        self.reference_alignment = None

        self._project_path = None
        self._project_modified = False
        self._series_name = ""
        self._season = 1
        self._episode_num = 1
        self._media_kind = "series"
        self._locked_tsv_basename: str | None = None
        self._project_root_dir = "."
        self._series_sequence_offset_cache: int | None = None
        self._sequence_offset_from_exports: int | None = None
        self._stale_manifest_declined = False
        self.padding_start = 0.0
        self.padding_end = 0.0

        self._batch_active = False
        self._batch_cancel_token = None
        self._batch_previous_status = {}

        self.thread_pool = QThreadPool()
        self._active_background_task_description: str | None = None
        self._status_message_protected_until = 0.0
        self._translation_task_generation = 0
        self._translation_task: TranslationTask | None = None
        self._pending_extract_options = None
        self._whisper_task_running = False
        self._whisper_cancel_event: threading.Event | None = None
        self._whisper_progress: QProgressDialog | None = None
        self._extract_started_monotonic: float | None = None
        self._extract_elapsed_timer = QTimer(self)
        self._extract_elapsed_timer.setInterval(1000)
        self._extract_elapsed_timer.timeout.connect(self._on_extract_elapsed_tick)
        self._segment_loop_active = False
        self._seek_step_sec = 1.0
        self._text_edit_undo_pending = False
        self._preview_display_id: int | None = None
        self._refreshing_list = False

        self._playback_timer = QTimer(self)
        self._playback_timer.setInterval(200)
        self._playback_timer.timeout.connect(self._update_position_label)

        self._history = EditHistory()
        self._undo_action = None
        self._redo_action = None

        self._build_ui()
        self._build_menu()
        self._update_window_title()
        self._sync_whisper_controls()

    # -- UI ---------------------------------------------------------------

    def _build_menu(self):
        menu = self.menuBar().addMenu("Archivo")
        menu.addAction("Abrir proyecto...", self.open_project)
        menu.addAction("Guardar proyecto", self.save_project).setShortcut(
            QKeySequence.StandardKey.Save
        )
        menu.addAction("Guardar proyecto como...", self.save_project_as)
        menu.addSeparator()
        menu.addAction("Abrir vídeo...", self.open_video)
        menu.addAction("Abrir subtítulo (.srt)...", self.open_subtitle)
        menu.addAction("Extraer subtítulos del vídeo...", self.extract_subtitles_from_video)
        menu.addSeparator()
        menu.addAction("Exportar TSV...", self.export_tsv)

        edit_menu = self.menuBar().addMenu("Edición")
        self._undo_action = edit_menu.addAction("Deshacer")
        self._undo_action.setShortcut(QKeySequence.StandardKey.Undo)
        self._undo_action.triggered.connect(self.undo_edit)
        self._redo_action = edit_menu.addAction("Rehacer")
        self._redo_action.setShortcut(QKeySequence.StandardKey.Redo)
        self._redo_action.triggered.connect(self.redo_edit)
        self._update_undo_actions()

    def _edit_shortcuts_blocked(self) -> bool:
        fw = self.focusWidget()
        return isinstance(fw, (QLineEdit, QSpinBox, QDoubleSpinBox, QAbstractSpinBox))

    def _current_selected_id(self):
        item = self.segment_list.currentItem()
        return item.data(Qt.UserRole) if item else None

    def _push_undo(self):
        self._history.push(self.segments, self.next_id, self._current_selected_id())
        self._update_undo_actions()

    def _update_undo_actions(self):
        if self._undo_action is not None:
            self._undo_action.setEnabled(self._history.can_undo())
        if self._redo_action is not None:
            self._redo_action.setEnabled(self._history.can_redo())

    def _mark_project_modified(self):
        if not self._project_modified:
            self._project_modified = True
            self._update_window_title()

    def _clear_project_modified(self):
        self._project_modified = False
        self._update_window_title()

    def _update_window_title(self):
        base = "Anki Video Tool — Editor de clips"
        if self._project_path:
            name = os.path.basename(self._project_path)
            prefix = "* " if self._project_modified else ""
            self.setWindowTitle(f"{prefix}{name} — {base}")
        elif self._project_modified:
            self.setWindowTitle(f"* Sin guardar — {base}")
        else:
            self.setWindowTitle(base)

    def _confirm_discard_unsaved(self, action: str) -> bool:
        if not self._project_modified:
            return True
        reply = QMessageBox.question(
            self,
            "Cambios sin guardar",
            f"Hay cambios sin guardar.\n¿Descartarlos y {action}?",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        return reply == QMessageBox.Yes

    def _prompt_save_before_close(self) -> bool:
        """True si se puede continuar (guardado, descartado o sin cambios). False = cancelar."""
        if not self._project_modified:
            return True
        box = QMessageBox(self)
        box.setWindowTitle("Cambios sin guardar")
        box.setText("¿Guardar el proyecto antes de salir?")
        box.setInformativeText(
            "Los cambios en clips, tiempos y subtítulos se perderán si no guardas."
        )
        save_btn = box.addButton("Guardar", QMessageBox.AcceptRole)
        discard_btn = box.addButton("No guardar", QMessageBox.DestructiveRole)
        cancel_btn = box.addButton("Cancelar", QMessageBox.RejectRole)
        box.setDefaultButton(save_btn)
        box.exec()
        clicked = box.clickedButton()
        if clicked == cancel_btn:
            return False
        if clicked == discard_btn:
            return True
        if clicked == save_btn:
            self.save_project()
            return not self._project_modified
        return False

    def _suggest_project_path(self) -> str:
        if self._project_path:
            return self._project_path
        if self.video_path:
            series = self._series_name or guess_series_name(self.video_path)
            label = self._file_episode_label()
            root = os.path.dirname(self.video_path)
            return default_project_path(series, label, root)
        return ""

    def _build_current_project(self):
        last_id = max((s["id"] for s in self.segments), default=0)
        last_id = max(last_id, self.next_id - 1)
        return build_project_from_gui(
            series_name=self._effective_series_name(),
            season=self._season,
            episode_num=self._episode_num,
            video_path=self.video_path,
            episode_title=self.episode_title,
            subtitle_path=self.subtitle_path,
            subtitle_track_index=self.subtitle_track_index,
            subtitle_language=self.subtitle_language,
            audio_track=self.audio_track,
            video_track=self.video_track,
            media_summary=self.media_summary,
            parser_options=self.parser_options,
            cue_map=self.cue_map,
            segments=self.segments,
            translation_provider=self._selected_translation_provider(),
            last_clip_id=last_id,
            root_dir=self._project_root_dir,
            padding_start=self.padding_start,
            padding_end=self.padding_end,
            reference_alignment=self.reference_alignment,
            sequence_offset=self._series_sequence_offset(),
            media_kind=self._media_kind,
        )

    def save_project(self):
        if not self.video_path and not self.segments:
            QMessageBox.information(
                self, "Nada que guardar",
                "Abre un vídeo o carga subtítulos antes de guardar el proyecto."
            )
            return
        if not self._project_path:
            self.save_project_as()
            return
        try:
            project = self._build_current_project()
            save_project(project, self._project_path)
            self._clear_project_modified()
            msg = f"Proyecto guardado: {self._project_path}"
            try:
                tsv_name, new_trans, trans_note = self._auto_export_tsv()
                if tsv_name:
                    msg += f". TSV exportado a {tsv_name}"
                    if new_trans:
                        msg += f" ({new_trans} traducciones nuevas)"
                if trans_note:
                    msg += f". {trans_note}"
            except Exception as e:
                msg += f". TSV no exportado: {e}"
            self.statusBar().showMessage(msg)
        except Exception as e:
            QMessageBox.critical(self, "Error al guardar", str(e))

    def save_project_as(self):
        if not self.video_path and not self.segments:
            QMessageBox.information(
                self, "Nada que guardar",
                "Abre un vídeo o carga subtítulos antes de guardar el proyecto."
            )
            return
        suggested = self._suggest_project_path()
        start_dir = os.path.dirname(suggested) if suggested else ""
        start_name = os.path.basename(suggested) if suggested else "proyecto.anki-project.json"
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Guardar proyecto",
            os.path.join(start_dir, start_name) if start_dir else start_name,
            "Proyecto Anki (*.anki-project.json);;JSON (*.json);;Todos (*.*)",
        )
        if not path:
            return
        if not path.endswith(".anki-project.json") and not path.endswith(".json"):
            path += ".anki-project.json"
        try:
            project = self._build_current_project()
            save_project(project, path)
            self._project_path = path
            self._project_root_dir = os.path.dirname(os.path.abspath(path)) or "."
            self._invalidate_series_sequence_cache()
            self._clear_project_modified()
            msg = f"Proyecto guardado: {path}"
            try:
                tsv_name, new_trans, trans_note = self._auto_export_tsv()
                if tsv_name:
                    msg += f". TSV exportado a {tsv_name}"
                    if new_trans:
                        msg += f" ({new_trans} traducciones nuevas)"
                if trans_note:
                    msg += f". {trans_note}"
            except Exception as e:
                msg += f". TSV no exportado: {e}"
            self.statusBar().showMessage(msg)
        except Exception as e:
            QMessageBox.critical(self, "Error al guardar", str(e))

    def open_project(self):
        if not self._confirm_discard_unsaved("abrir otro proyecto"):
            return
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Abrir proyecto",
            "",
            "Proyecto Anki (*.anki-project.json);;JSON (*.json);;Todos (*.*)",
        )
        if not path:
            return
        self._stop_mpv_playback()
        self._reset_gui_for_project_load()
        try:
            project = load_project(path)
            state = load_gui_state_from_project(project)
            self._apply_loaded_project_state(state, path)
        except Exception as e:
            QMessageBox.critical(self, "Error al abrir proyecto", str(e))
            return

    def _reset_gui_for_project_load(self):
        """Limpia estado editable antes de aplicar un proyecto JSON (sin destruir mpv)."""
        self._close_segment_search()
        self.stop_preview()
        self._clear_preview_display()
        self.segments = []
        self.cue_map = {}
        self.reference_alignment = None
        self.next_id = 1
        self.video_path = None
        self.probe_data = None
        self.media_summary = None
        self.subtitle_path = None
        self._history.clear()
        self._update_undo_actions()
        self.segment_text_edit.blockSignals(True)
        self.segment_text_edit.clear()
        self.segment_text_edit.blockSignals(False)
        self._update_cues_detail(None)
        self._set_reference_panel_visible(False)
        self._reset_series_sequence_state()
        self._locked_tsv_basename = None
        self._refresh_list()

    def _apply_loaded_project_state(self, state, project_path: str):
        self._project_path = project_path
        self._project_root_dir = state.root_dir
        self._reset_series_sequence_state()
        self._series_name = state.series_name
        self._season = state.season
        self._episode_num = state.episode_num
        self._media_kind = state.media_kind or "series"
        self.padding_start = state.padding_start
        self.padding_end = state.padding_end
        self.episode_title = state.episode_title
        self.subtitle_path = state.subtitle_path
        self.subtitle_track_index = state.subtitle_track_index
        self.subtitle_language = state.subtitle_language
        self.parser_options = state.parser_options
        self.audio_track = state.audio_track
        self.video_track = state.video_track
        self.media_summary = state.media_summary
        self.cue_map = state.cue_map
        self.segments = state.segments
        self.reference_alignment = state.reference_alignment
        self.next_id = state.next_id
        self._set_translation_provider(state.translation_provider)
        self.series_name_edit.setText(state.series_name)
        self._sync_media_kind_controls()
        self._sequence_offset_from_exports = state.sequence_offset
        if state.sequence_offset is not None:
            self._series_sequence_offset_cache = state.sequence_offset
        self.padding_start_spin.setValue(state.padding_start)
        self.padding_end_spin.setValue(state.padding_end)

        self._history.clear()
        self._update_undo_actions()
        self._refresh_list()
        if self.segment_list.count():
            self.segment_list.setCurrentRow(0)

        missing_video = False
        if state.video_path:
            if os.path.isfile(state.video_path):
                video_path = os.path.abspath(state.video_path)
                self.video_path = video_path
                try:
                    self.probe_data = probe(video_path, exit_on_error=False)
                    self.media_summary = summarize_media(self.probe_data)
                except (FileNotFoundError, RuntimeError):
                    self.probe_data = None
                if mpv is not None:
                    if not self._use_opengl_embed:
                        self._ensure_native_video_window()
                    self._load_media_in_player(video_path)
            else:
                missing_video = True
                self.video_path = state.video_path
        else:
            self.video_path = None

        self._clear_project_modified()
        if self._reevaluate_outdated_segments():
            self._refresh_list()
        self._publish_series_high_water()
        missing_reference = None
        if self.reference_alignment:
            missing_reference = reread_reference_cues(
                self.reference_alignment,
                language=self.subtitle_language or "en",
            )
        msg = f"Proyecto cargado: {os.path.basename(project_path)}"
        if self.reference_alignment:
            current_checksum = align_reference_text(self.cue_map, "")["checksum"]
            if current_checksum != self.reference_alignment.get("checksum"):
                msg += (
                    "  |  El texto de referencia guardado no coincide con los subtítulos "
                    "actuales, vuelve a cargarlo si lo necesitas"
                )
        if missing_reference:
            msg += (
                f"  |  No se encontró el SRT externo: {missing_reference}. "
                "Se usa el texto guardado."
            )
        if missing_video:
            msg += f"  |  Vídeo no encontrado: {state.video_path}"
        msg += self._series_numbering_status_suffix()
        self.statusBar().showMessage(msg)
        if self.reference_alignment:
            self._set_reference_panel_visible(True)
            self._update_reference_text_display(self._get_selected_segment())
        else:
            self._set_reference_panel_visible(False)
        if missing_video:
            QMessageBox.warning(
                self,
                "Vídeo no encontrado",
                f"No se encontró el archivo de vídeo:\n{state.video_path}\n\n"
                "Se cargaron subtítulos y clips; abre el vídeo manualmente si lo tienes en otra ruta."
            )

    def _load_video_from_path(self, path: str, *, show_media_dialog: bool = True):
        path = os.path.abspath(path)
        try:
            self.probe_data = probe(path, exit_on_error=False)
        except (FileNotFoundError, RuntimeError) as e:
            QMessageBox.critical(self, "Error al analizar el vídeo", str(e))
            return False

        try:
            if show_media_dialog:
                dialog = MediaInfoDialog(path, self.probe_data, self, language=self.subtitle_language)
                if dialog.exec() != MediaInfoDialog.Accepted:
                    return False
                tracks = dialog.selection()
                self.audio_track = tracks.audio_track
                self.video_track = tracks.video_track
                self.subtitle_track_index = tracks.subtitle_track_index
                self.subtitle_language = tracks.subtitle_language
                self.parser_options.language = tracks.subtitle_language
            elif self.media_summary is None:
                self.media_summary = summarize_media(self.probe_data)

            self.video_path = path
            self.media_summary = summarize_media(self.probe_data)

            raw_title = self.media_summary["format"].get("title") or detect_video_title(path)
            if not self.episode_title:
                self.episode_title = extract_episode_title(raw_title) or ""
            if not self._series_name:
                self._series_name = guess_series_name(path)
            if self._media_kind != "movie" and self._season == 1 and self._episode_num == 1:
                self._season, self._episode_num = parse_season_episode(raw_title)
                self._sync_media_kind_controls()

            if mpv is not None:
                if not self._use_opengl_embed:
                    self._ensure_native_video_window()
                self._stop_mpv_playback()
                self._load_media_in_player(path)
            return True
        except Exception:
            traceback.print_exc()
            raise

    def _finish_video_open(self, path: str) -> bool:
        """Carga vídeo, subtítulos automáticos y sincroniza la GUI."""
        path = os.path.abspath(path)
        print(f"[open_video] _finish_video_open: entrada path={path!r}", flush=True)
        try:
            load_ok = self._load_video_from_path(path, show_media_dialog=False)
            print(f"[open_video] _load_video_from_path -> {load_ok!r}", flush=True)
            if not load_ok:
                print("[open_video] _finish_video_open: salida False", flush=True)
                return False
            self._try_load_subtitles_after_video(path)
            self._sync_playback_ui_after_load()
            self._sync_whisper_controls()
            print("[open_video] _finish_video_open: salida True", flush=True)
            return True
        except Exception:
            traceback.print_exc()
            raise

    _EXTRACT_PROGRESS_HINT = (
        "Extrayendo subtítulos del vídeo, esto puede tardar varios minutos "
        "en archivos grandes (hasta 15 min)…"
    )
    _EXTRACT_STATUS_SHORT = "Extrayendo subtítulos del vídeo…"
    _EXTRACT_STATUS_LONG_PREFIX = (
        "Extrayendo subtítulos del vídeo… sigue en curso"
    )

    def _show_subtitle_extract_progress(self):
        self._extract_progress_label.setVisible(True)
        self._extract_progress_bar.setVisible(True)
        self._extract_started_monotonic = time.monotonic()
        self.statusBar().showMessage(self._EXTRACT_STATUS_SHORT)
        self._extract_elapsed_timer.start()

    def _on_extract_elapsed_tick(self):
        if self._extract_started_monotonic is None:
            return
        elapsed = int(time.monotonic() - self._extract_started_monotonic)
        if elapsed >= 30:
            msg = f"{self._EXTRACT_STATUS_LONG_PREFIX} ({elapsed} s)"
            self.statusBar().showMessage(msg)
            self._extract_progress_label.setText(
                f"{self._EXTRACT_PROGRESS_HINT} ({elapsed} s transcurridos)"
            )

    def _hide_subtitle_extract_progress(self):
        self._extract_elapsed_timer.stop()
        self._extract_started_monotonic = None
        self._extract_progress_label.setVisible(False)
        self._extract_progress_bar.setVisible(False)
        self._extract_progress_label.setText(self._EXTRACT_PROGRESS_HINT)
        self._sync_background_task_banner()

    def _set_active_background_task_description(self, description: str | None) -> None:
        self._active_background_task_description = description
        self._sync_background_task_banner()

    def _sync_background_task_banner(self) -> None:
        desc = self._active_background_task_description
        if not desc or self._extract_progress_bar.isVisible():
            self._background_task_label.setVisible(False)
            self._background_task_bar.setVisible(False)
            return
        if desc.startswith("Traduciendo"):
            text = f"{desc} — el TSV aún no incluye estas traducciones."
        else:
            text = desc
        self._background_task_label.setText(text)
        self._background_task_label.setVisible(True)
        self._background_task_bar.setVisible(True)

    def _show_persistent_status(self, msg: str, minimum_ms: int = 8000) -> None:
        self._status_message_protected_until = time.monotonic() + minimum_ms / 1000.0
        self.statusBar().showMessage(msg, minimum_ms)

    def _show_status_message(self, msg: str, timeout: int = 0) -> None:
        if time.monotonic() < self._status_message_protected_until:
            return
        self.statusBar().showMessage(msg, timeout)

    def _launch_extract_subtitle_task(self, task: ExtractSubtitleTask):
        self._show_subtitle_extract_progress()
        self._set_active_background_task_description("Extrayendo subtítulos del vídeo")
        task.signals.finished.connect(self._on_extract_finished)
        self.thread_pool.start(task)

    def _try_load_subtitles_after_video(self, video_path: str):
        """Carga subtítulos automáticamente: sidecar .srt o pista embebida textual."""
        video_path = os.path.abspath(video_path)
        print(
            f"[open_video] _try_load_subtitles_after_video: "
            f"subtitle_track_index={self.subtitle_track_index!r}",
            flush=True,
        )
        sidecar = find_sidecar_subtitle(video_path)
        if sidecar:
            print(f"[open_video] Sidecar encontrado: {sidecar}", flush=True)
        else:
            print("[open_video] Sin sidecar", flush=True)
        try:
            if sidecar:
                if self._load_subtitles_from_file(
                    sidecar,
                    replace(self.parser_options, language=self.subtitle_language),
                    source=f"Sidecar {os.path.basename(sidecar)}",
                    skip_confirm=True,
                ):
                    return
        except Exception:
            traceback.print_exc()
            raise

        extract_launched = False
        if self.subtitle_track_index is not None:
            subtitles = (self.media_summary or {}).get("subtitles", [])
            stream = find_subtitle_stream(subtitles, self.subtitle_track_index)
            if stream:
                print(
                    "[open_video] find_subtitle_stream: "
                    f"codec={stream.get('codec_name')!r}, "
                    f"is_text={stream.get('is_text')!r}, "
                    f"is_image={stream.get('is_image')!r}",
                    flush=True,
                )
            else:
                print(
                    f"[open_video] find_subtitle_stream: sin pista para "
                    f"index={self.subtitle_track_index!r}",
                    flush=True,
                )
            try:
                if stream and stream.get("is_text") and not stream.get("is_image"):
                    out_path = subtitle_extract_path(video_path, self.subtitle_track_index)
                    self._pending_extract_options = replace(
                        self.parser_options, language=self.subtitle_language
                    )
                    task = ExtractSubtitleTask(
                        video_path, self.subtitle_track_index, out_path
                    )
                    self._launch_extract_subtitle_task(task)
                    extract_launched = True
                    print(
                        f"[open_video] ExtractSubtitleTask lanzado, out_path={out_path!r}",
                        flush=True,
                    )
                    return
            except Exception:
                traceback.print_exc()
                raise

        if not extract_launched:
            print("[open_video] ExtractSubtitleTask NO lanzado", flush=True)

        msg = self.statusBar().currentMessage()
        hint = "Sin subtítulos auto: Archivo → Abrir subtítulo (.srt) o Extraer subtítulos."
        self.statusBar().showMessage(f"{msg}  |  {hint}" if msg else hint)

    def _sync_playback_ui_after_load(self):
        """Selecciona primera oración y actualiza controles tras abrir vídeo."""
        if self.segments:
            self._select_first_segment()
        else:
            self._update_position_label()
        self._update_preview_controls()

    def _select_first_segment(self):
        if self.segment_list.count() > 0:
            self.segment_list.setCurrentRow(0)
        elif self.segments:
            self.on_segment_selected(0)

    def _update_preview_controls(self):
        has_player = self.player is not None
        has_segment = self._get_selected_segment() is not None
        self.preview_btn.setEnabled(has_player and has_segment)
        if not self._batch_active:
            self.generate_btn.setEnabled(has_segment)
        self._update_play_button()

    def _sync_gl_player_ref(self):
        if not self._use_opengl_embed or self._mpv_gl_widget is None:
            return
        if self._mpv_gl_widget.player is not None:
            self.player = self._mpv_gl_widget.player
            self._update_preview_controls()
            self._update_position_label()
            return
        QTimer.singleShot(50, self._sync_gl_player_ref)

    def _ensure_native_video_window(self):
        """Garantiza ventana nativa del QFrame antes de pasar wid a mpv."""
        if self.video_frame is None:
            return
        if not self.video_frame.testAttribute(Qt.WA_WState_Created):
            self.video_frame.create()
        _ = self.video_frame.winId()
        app = QApplication.instance()
        if app is not None:
            app.processEvents()

    def _stop_mpv_playback(self):
        """Detiene reproducción y A-B loop sin destruir la instancia mpv."""
        self._stop_playback_timer()
        self._segment_loop_active = False
        player = self.player
        if player is None and self._mpv_gl_widget is not None:
            player = self._mpv_gl_widget.player
        if player is None:
            return
        try:
            player.pause = True
            player.command("stop")
            player.ab_loop_a = "no"
            player.ab_loop_b = "no"
        except Exception:
            pass

    def _ensure_mpv_player(self) -> bool:
        """Crea una única instancia mpv embebida (Capa 1 wid) si aún no existe."""
        if mpv is None:
            return False
        if self.player is not None:
            return True
        if self._use_opengl_embed:
            if self._mpv_gl_widget is not None and self._mpv_gl_widget.player is not None:
                self.player = self._mpv_gl_widget.player
                return True
            return False
        self._ensure_native_video_window()
        _ensure_mpv_numeric_locale()
        try:
            win_id = int(self.video_frame.winId())
            self.player = mpv.MPV(
                log_handler=_mpv_log,
                **mpv_player_kwargs(
                    vo=_mpv_vo_for_embed(),
                    wid=str(win_id),
                ),
            )
            return True
        except Exception as e:
            print(f"[mpv] Error al crear reproductor: {e}", file=sys.stderr, flush=True)
            self.player = None
            return False

    def _mpv_loadfile(self, player, path: str):
        player.command("loadfile", path, "replace")

    def _deferred_load_media_in_player(self):
        path = self._pending_mpv_path
        if not path:
            return
        self._pending_mpv_path = None
        self._load_media_in_player(path)

    def _load_media_in_player(self, path: str):
        """Carga un vídeo en la instancia mpv existente (sin terminate/recreate)."""
        if mpv is None:
            return
        path = os.path.abspath(path)
        try:
            if self._use_opengl_embed and self._mpv_gl_widget is not None:
                self._mpv_gl_widget.load(path)
                self._sync_gl_player_ref()
            else:
                if self.player is None and self.video_frame is not None:
                    if not self.video_frame.testAttribute(Qt.WA_WState_Created):
                        self._pending_mpv_path = path
                        QTimer.singleShot(0, self._deferred_load_media_in_player)
                        return
                if not self._ensure_mpv_player():
                    QMessageBox.warning(
                        self,
                        "Error de reproducción",
                        f"No se pudo inicializar mpv para:\n{path}",
                    )
                    return
                self._mpv_loadfile(self.player, path)
                QTimer.singleShot(300, self._pause_mpv_after_load)
            QTimer.singleShot(500, lambda p=path: self._verify_mpv_playback(p))
        except Exception as e:
            print(f"[mpv] Error al cargar {path!r}: {e}", file=sys.stderr, flush=True)
            QMessageBox.warning(
                self,
                "Error de reproducción",
                f"No se pudo cargar el vídeo en mpv:\n\n{e}",
            )
        self._segment_loop_active = False
        self._update_preview_controls()
        self._update_position_label()

    def _pause_mpv_after_load(self):
        if self.player is not None:
            try:
                self.player.pause = True
            except Exception:
                pass

    def _verify_mpv_playback(self, path: str):
        player = self.player
        if player is None and self._mpv_gl_widget is not None:
            player = self._mpv_gl_widget.player
            if player is not None:
                self.player = player
        if player is None:
            QMessageBox.warning(
                self,
                "Reproducción mpv",
                f"No se pudo crear el reproductor para:\n{path}",
            )
            return
        try:
            loaded = player.path
            if not loaded:
                print(
                    f"[mpv] Advertencia: ningún archivo cargado tras loadfile({path!r})",
                    file=sys.stderr,
                    flush=True,
                )
                QMessageBox.warning(
                    self,
                    "Reproducción mpv",
                    f"mpv no cargó el archivo:\n{path}\n\n"
                    "Revisa la consola para mensajes [mpv/error].",
                )
        except Exception as e:
            print(f"[mpv] Advertencia al verificar carga: {e}", file=sys.stderr, flush=True)
        self._update_preview_controls()

    def _shutdown_mpv_player(self):
        """Destruye mpv solo al cerrar la aplicación."""
        self._stop_playback_timer()
        self._segment_loop_active = False
        self._pending_mpv_path = None
        if self._mpv_gl_widget is not None:
            self._mpv_gl_widget.shutdown()
        elif self.player is not None:
            try:
                self.player.pause = True
                self.player.command("stop")
                self.player.ab_loop_a = "no"
                self.player.ab_loop_b = "no"
                self.player.wid = "0"
            except Exception:
                pass
            app = QApplication.instance()
            if app is not None:
                app.processEvents()
            try:
                self.player.terminate()
            except Exception:
                pass
        self.player = None

    def _select_segment_by_id(self, seg_id, *, scroll_value: int | None = None):
        bar = self.segment_list.verticalScrollBar()
        for row in range(self.segment_list.count()):
            item = self.segment_list.item(row)
            if item.data(Qt.UserRole) == seg_id:
                self.segment_list.setCurrentRow(row)
                if scroll_value is not None:
                    bar.setValue(
                        max(bar.minimum(), min(scroll_value, bar.maximum()))
                    )
                return
        pending = self._pending_segments()
        if pending:
            self.segment_list.setCurrentRow(0)
            if scroll_value is not None:
                bar.setValue(
                    max(bar.minimum(), min(scroll_value, bar.maximum()))
                )

    def _restore_snapshot(self, snap):
        self.segments = snap["segments"]
        self.next_id = snap["next_id"]
        self._refresh_list(preserve_scroll=False)
        selected_id = snap.get("selected_id")
        if selected_id is not None:
            self._select_segment_by_id(selected_id)
        elif self.segment_list.count():
            self.segment_list.setCurrentRow(0)
        self._on_segment_bounds_changed()
        self._update_undo_actions()
        seg = self._get_selected_segment()
        self._update_cues_detail(seg)
        self._update_outdated_diff_detail(seg)
        self._update_reference_text_display(seg)
        self._mark_project_modified()

    def undo_edit(self):
        if self._edit_shortcuts_blocked():
            return
        snap = self._history.undo(self.segments, self.next_id, self._current_selected_id())
        if snap is None:
            return
        self._restore_snapshot(snap)
        self.statusBar().showMessage("Deshecho.")

    def redo_edit(self):
        if self._edit_shortcuts_blocked():
            return
        snap = self._history.redo(self.segments, self.next_id, self._current_selected_id())
        if snap is None:
            return
        self._restore_snapshot(snap)
        self.statusBar().showMessage("Rehecho.")

    def _build_ui(self):
        splitter = QSplitter(Qt.Horizontal)

        # --- Panel izquierdo: previsualización + edición fina (scroll) ---
        left_scroll = QScrollArea()
        left_scroll.setWidgetResizable(True)
        left_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        left_content = QWidget()
        left_content.setObjectName("sidePanel")
        left_layout = QVBoxLayout(left_content)

        self._use_opengl_embed = _should_use_opengl_embed()
        if self._use_opengl_embed and mpv is not None:
            from ui.mpv_gl_widget import MpvGlWidget
            self._mpv_gl_widget = MpvGlWidget(
                self,
                locale_fn=_ensure_mpv_numeric_locale,
                log_handler=_mpv_log,
            )
            apply_video_background(self._mpv_gl_widget)
            self._mpv_gl_widget.setMinimumHeight(300)
            left_layout.addWidget(self._mpv_gl_widget)
            self.video_frame = None
        else:
            self.video_frame = QFrame()
            self.video_frame.setAttribute(Qt.WA_DontCreateNativeAncestors, True)
            self.video_frame.setAttribute(Qt.WA_NativeWindow, True)
            apply_video_background(self.video_frame)
            self.video_frame.setMinimumHeight(300)
            left_layout.addWidget(self.video_frame)
            self._mpv_gl_widget = None

        playback_group = QGroupBox("Previsualización (mpv — no genera archivos)")
        playback_group.setObjectName("previewGroup")
        playback_layout = QVBoxLayout(playback_group)

        self.position_label = QLabel("Posición: —")
        playback_layout.addWidget(self.position_label)

        self._extract_progress_label = QLabel(self._EXTRACT_PROGRESS_HINT)
        self._extract_progress_label.setWordWrap(True)
        self._extract_progress_label.setVisible(False)
        playback_layout.addWidget(self._extract_progress_label)

        self._extract_progress_bar = QProgressBar()
        self._extract_progress_bar.setRange(0, 0)
        self._extract_progress_bar.setVisible(False)
        playback_layout.addWidget(self._extract_progress_bar)

        preview_main_row = QHBoxLayout()
        actions_col = QVBoxLayout()
        self.preview_btn = QPushButton("Probar clip")
        self.preview_btn.setObjectName("previewButton")
        self._set_named_icon(
            self.preview_btn,
            "repeat",
            normal=PRIMARY,
            hover=PRIMARY_HOVER,
            disabled=TEXT_DISABLED,
        )
        self.preview_btn.clicked.connect(self.preview_selected_clip)
        actions_col.addWidget(self.preview_btn)
        self.play_btn = QPushButton("Pausar")
        self._set_named_icon(
            self.play_btn,
            "pause",
            normal=TEXT,
            hover=TEXT_SECONDARY,
            disabled=TEXT_DISABLED,
        )
        self.play_btn.clicked.connect(self.toggle_play_pause)
        actions_col.addWidget(self.play_btn)
        self.generate_btn = QPushButton("Generar clip")
        self._set_named_icon(
            self.generate_btn,
            "save",
            normal=PRIMARY,
            hover=PRIMARY_HOVER,
            disabled=TEXT_DISABLED,
        )
        self.generate_btn.setObjectName("generateButton")
        self.generate_btn.setToolTip("Genera .webm y .mp3 en output_files/")
        self.generate_btn.clicked.connect(self.generate_selected_clip)
        actions_col.addWidget(self.generate_btn)
        preview_main_row.addLayout(actions_col)

        vline = QFrame()
        vline.setFrameShape(QFrame.Shape.VLine)
        vline.setFrameShadow(QFrame.Shadow.Sunken)
        vline.setFixedWidth(2)
        preview_main_row.addWidget(vline)

        times_col = QVBoxLayout()
        start_row = QHBoxLayout()
        start_row.addWidget(QLabel("Start:"))
        self.start_spin = NoScrollDoubleSpinBox()
        self.start_spin.setDecimals(3)
        self.start_spin.setRange(0, 99999)
        self.start_spin.setSingleStep(0.1)
        start_row.addWidget(self.start_spin)
        times_col.addLayout(start_row)

        end_row = QHBoxLayout()
        end_row.addWidget(QLabel("End:  "))
        self.end_spin = NoScrollDoubleSpinBox()
        self.end_spin.setDecimals(3)
        self.end_spin.setRange(0, 99999)
        self.end_spin.setSingleStep(0.1)
        end_row.addWidget(self.end_spin)
        times_col.addLayout(end_row)

        self.start_spin.valueChanged.connect(self._on_segment_bounds_changed)
        self.end_spin.valueChanged.connect(self._on_segment_bounds_changed)

        apply_btn = QPushButton("Aplicar tiempos a la\nlínea seleccionada")
        apply_btn.clicked.connect(self.apply_times_to_selected)
        times_col.addWidget(apply_btn)

        preview_main_row.addLayout(times_col, 1)
        playback_layout.addLayout(preview_main_row)

        left_layout.addWidget(playback_group)

        text_group = QGroupBox("Texto y referencia")
        text_group.setObjectName("textGroup")
        text_group_layout = QVBoxLayout(text_group)
        text_group_layout.setSpacing(4)
        text_group_layout.setContentsMargins(8, 6, 8, 6)

        self.segment_text_edit = QPlainTextEdit()
        self.segment_text_edit.setPlaceholderText("Texto de la oración seleccionada…")
        self.segment_text_edit.setMaximumHeight(52)
        self.segment_text_edit.textChanged.connect(self._on_segment_text_changed)
        text_group_layout.addWidget(self.segment_text_edit)

        self.reference_panel = QWidget()
        reference_panel_layout = QVBoxLayout(self.reference_panel)
        reference_panel_layout.setContentsMargins(0, 0, 0, 0)
        reference_panel_layout.setSpacing(0)
        whisper_badge_row = QHBoxLayout()
        whisper_badge_row.addStretch()
        self.whisper_badge = QLabel("Whisper (Generado)")
        self.whisper_badge.setObjectName("whisperBadge")
        self.whisper_badge.setStyleSheet(
            f"color: {PRIMARY}; border: 1px solid {PRIMARY};"
            " border-radius: 8px; padding: 1px 8px; font-size: 11px;"
        )
        self.whisper_badge.setVisible(False)
        whisper_badge_row.addWidget(self.whisper_badge)
        reference_panel_layout.addLayout(whisper_badge_row)

        self.reference_text_display = QPlainTextEdit()
        self.reference_text_display.setReadOnly(True)
        self.reference_text_display.setMaximumHeight(52)
        self.reference_text_display.setPlaceholderText("(sin texto de referencia cargado)")
        reference_panel_layout.addWidget(self.reference_text_display)
        text_group_layout.addWidget(self.reference_panel)
        self.reference_panel.setVisible(False)

        reference_btn_row = QHBoxLayout()
        reference_btn_row.addStretch()
        self.whisper_generate_btn = QPushButton("Generar con Whisper")
        self.whisper_generate_btn.setObjectName("whisperGenerateButton")
        self.whisper_generate_btn.setEnabled(False)
        self.whisper_generate_btn.clicked.connect(self.generate_whisper_reference)
        reference_btn_row.addWidget(self.whisper_generate_btn)
        self.load_reference_btn = QPushButton("Cargar externo…")
        self.load_reference_btn.setObjectName("loadReferenceButton")
        self.load_reference_btn.clicked.connect(self.load_external_reference_text)
        reference_btn_row.addWidget(self.load_reference_btn)
        text_group_layout.addLayout(reference_btn_row)

        left_layout.addWidget(text_group)

        generate_group = QGroupBox("Generación (FFmpeg — crea archivos)")
        generate_group.setObjectName("generateGroup")
        generate_layout = QVBoxLayout(generate_group)
        gen_note = QLabel(
            "«Generar clip» escribe .webm y .mp3 en output_files/ con el mismo "
            "formato de nombre que cut_clips.py. El padding se aplica al cortar, "
            "no a la previsualización mpv."
        )
        gen_note.setWordWrap(True)
        gen_note.setStyleSheet(note_style())
        generate_layout.addWidget(gen_note)

        series_row = QHBoxLayout()
        series_row.addWidget(QLabel("Serie:"))
        self.series_name_edit = QLineEdit()
        self.series_name_edit.setPlaceholderText("Nombre para archivos (ej. Spawn_Anki_Video)")
        self.series_name_edit.textChanged.connect(self._on_series_name_changed)
        series_row.addWidget(self.series_name_edit)
        self.media_kind_combo = QComboBox()
        self.media_kind_combo.addItem("Película", "movie")
        self.media_kind_combo.addItem("Serie", "series")
        self.media_kind_combo.currentIndexChanged.connect(self._on_media_kind_changed)
        series_row.addWidget(self.media_kind_combo)
        self.season_label = QLabel("Temporada:")
        series_row.addWidget(self.season_label)
        self.season_spin = QSpinBox()
        self.season_spin.setRange(1, 99)
        self.season_spin.setValue(self._season)
        self.season_spin.valueChanged.connect(self._on_season_episode_changed)
        series_row.addWidget(self.season_spin)
        self.episode_num_label = QLabel("Episodio:")
        series_row.addWidget(self.episode_num_label)
        self.episode_spin = QSpinBox()
        self.episode_spin.setRange(1, 999)
        self.episode_spin.setValue(self._episode_num)
        self.episode_spin.valueChanged.connect(self._on_season_episode_changed)
        series_row.addWidget(self.episode_spin)
        generate_layout.addLayout(series_row)
        self._sync_media_kind_controls()

        padding_group = QGroupBox("Padding avanzado (opcional)")
        padding_group.setCheckable(True)
        padding_group.setChecked(False)
        padding_group_layout = QVBoxLayout(padding_group)
        padding_row = QHBoxLayout()
        padding_row.addWidget(QLabel("Padding inicio:"))
        self.padding_start_spin = NoScrollDoubleSpinBox()
        self.padding_start_spin.setDecimals(3)
        self.padding_start_spin.setRange(0, 30)
        self.padding_start_spin.setSingleStep(0.05)
        self.padding_start_spin.valueChanged.connect(self._on_padding_changed)
        padding_row.addWidget(self.padding_start_spin)
        padding_row.addWidget(QLabel("final:"))
        self.padding_end_spin = NoScrollDoubleSpinBox()
        self.padding_end_spin.setDecimals(3)
        self.padding_end_spin.setRange(0, 30)
        self.padding_end_spin.setSingleStep(0.05)
        self.padding_end_spin.valueChanged.connect(self._on_padding_changed)
        padding_row.addWidget(self.padding_end_spin)
        padding_group_layout.addLayout(padding_row)
        generate_layout.addWidget(padding_group)

        batch_row = QHBoxLayout()
        self.batch_generate_btn = QPushButton("Generar todos pendientes")
        self._set_named_icon(
            self.batch_generate_btn,
            "zap",
            normal=POSITIVE,
            hover=POSITIVE_HOVER,
            disabled=TEXT_DISABLED,
        )
        self.batch_generate_btn.setObjectName("batchGenerateButton")
        self.batch_generate_btn.clicked.connect(self.generate_all_pending)
        batch_row.addWidget(self.batch_generate_btn)
        self.batch_cancel_btn = QPushButton("Cancelar lote")
        self.batch_cancel_btn.setObjectName("batchCancelButton")
        self.batch_cancel_btn.setEnabled(False)
        self.batch_cancel_btn.clicked.connect(self.cancel_batch_generation)
        batch_row.addWidget(self.batch_cancel_btn)
        generate_layout.addLayout(batch_row)

        self.batch_progress = QProgressBar()
        self.batch_progress.setVisible(False)
        self.batch_progress.setRange(0, 0)
        generate_layout.addWidget(self.batch_progress)

        left_layout.addWidget(generate_group)

        # --- Traducción opcional ---
        translate_group = QGroupBox("Traducción (opcional)")
        translate_group.setObjectName("translateGroup")
        translate_layout = QVBoxLayout(translate_group)

        provider_row = QHBoxLayout()
        provider_row.addWidget(QLabel("Proveedor:"))
        self.translation_provider_combo = QComboBox()
        self.translation_provider_combo.addItem("Ninguna", "none")
        self.translation_provider_combo.addItem("DeepL", "deepl")
        self.translation_provider_combo.addItem("Gemini (Google AI Studio)", "gemini")
        self.translation_provider_combo.currentIndexChanged.connect(
            self._on_translation_provider_changed
        )
        provider_row.addWidget(self.translation_provider_combo, stretch=1)
        translate_layout.addLayout(provider_row)

        self.deepl_key_row = QWidget()
        deepl_key_layout = QHBoxLayout(self.deepl_key_row)
        deepl_key_layout.setContentsMargins(0, 0, 0, 0)
        deepl_key_layout.addWidget(QLabel("API key de DeepL:"))
        self.deepl_key_edit = QLineEdit()
        self.deepl_key_edit.setEchoMode(QLineEdit.Password)
        self.deepl_key_edit.setPlaceholderText(
            "Opcional — o deja vacío y usa la variable de entorno DEEPL_API_KEY"
        )
        deepl_key_layout.addWidget(self.deepl_key_edit, stretch=1)
        self.remember_deepl_key_checkbox = QCheckBox("Recordar API key")
        self.remember_deepl_key_checkbox.setChecked(True)
        self.remember_deepl_key_checkbox.toggled.connect(self._on_remember_deepl_key_toggled)
        deepl_key_layout.addWidget(self.remember_deepl_key_checkbox)
        self.deepl_key_edit.blockSignals(True)
        if os.path.isfile(self._DEEPL_KEY_FILE):
            self._load_deepl_key_from_config()
        else:
            env_key = os.environ.get("DEEPL_API_KEY")
            if env_key:
                self.deepl_key_edit.setText(env_key)
        self.deepl_key_edit.blockSignals(False)
        self.deepl_key_edit.textChanged.connect(self._on_deepl_key_changed)
        translate_layout.addWidget(self.deepl_key_row)

        self.gemini_key_row = QWidget()
        gemini_key_layout = QHBoxLayout(self.gemini_key_row)
        gemini_key_layout.setContentsMargins(0, 0, 0, 0)
        gemini_key_layout.addWidget(QLabel("API key de Gemini:"))
        self.gemini_key_edit = QLineEdit()
        self.gemini_key_edit.setEchoMode(QLineEdit.Password)
        self.gemini_key_edit.setPlaceholderText(
            "Opcional — o deja vacío y usa la variable de entorno GEMINI_API_KEY"
        )
        gemini_key_layout.addWidget(self.gemini_key_edit, stretch=1)
        self.remember_gemini_key_checkbox = QCheckBox("Recordar API key")
        self.remember_gemini_key_checkbox.setChecked(True)
        self.remember_gemini_key_checkbox.toggled.connect(self._on_remember_gemini_key_toggled)
        gemini_key_layout.addWidget(self.remember_gemini_key_checkbox)
        self.gemini_key_edit.blockSignals(True)
        if os.path.isfile(self._GEMINI_KEY_FILE):
            self._load_gemini_key_from_config()
        else:
            env_key = os.environ.get("GEMINI_API_KEY")
            if env_key:
                self.gemini_key_edit.setText(env_key)
        self.gemini_key_edit.blockSignals(False)
        self.gemini_key_edit.textChanged.connect(self._on_gemini_key_changed)
        translate_layout.addWidget(self.gemini_key_row)

        self._on_translation_provider_changed()
        left_layout.addWidget(translate_group)

        for btn in left_content.findChildren(QPushButton):
            btn.setMaximumHeight(32)
        # Las dos líneas no caben en 32 px cuando el botón lleva padding.
        apply_btn.ensurePolished()
        apply_height = apply_btn.sizeHint().height()
        apply_btn.setMinimumHeight(apply_height)
        apply_btn.setMaximumHeight(apply_height)

        left_scroll.setWidget(left_content)
        splitter.addWidget(left_scroll)

        # --- Panel derecho: lista dinámica de trabajo ---
        right = QWidget()
        right.setObjectName("sidePanel")
        right_layout = QVBoxLayout(right)

        header_row = QWidget()
        header_layout = QHBoxLayout(header_row)
        header_layout.setContentsMargins(0, 0, 0, 0)
        header_layout.setSpacing(4)
        self.list_header_label = QLabel("Oraciones pendientes:")
        self.list_header_label.setObjectName("sentenceListHeader")
        header_layout.addWidget(self.list_header_label, stretch=1)
        self.search_toggle_btn = QToolButton()
        self.search_toggle_btn.setText("Buscar")
        self.search_toggle_btn.setToolTip("Buscar en las oraciones")
        self.search_toggle_btn.setCheckable(True)
        self.search_toggle_btn.setAutoRaise(True)
        self.search_toggle_btn.setMaximumHeight(26)
        self.search_toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.search_toggle_btn.setStyleSheet(search_toggle_style())
        self._set_named_icon(
            self.search_toggle_btn,
            "search",
            normal=TEXT,
            hover=TEXT_SECONDARY,
            disabled=TEXT_DISABLED,
        )
        if not self.search_toggle_btn.icon().isNull():
            self.search_toggle_btn.setText("")
        self.search_toggle_btn.toggled.connect(self._on_search_toggled)
        header_layout.addWidget(self.search_toggle_btn)
        right_layout.addWidget(header_row)
        self._search_shortcut = QShortcut(QKeySequence("Ctrl+F"), self)
        self._search_shortcut.activated.connect(self.search_toggle_btn.toggle)

        self.search_bar = QWidget()
        search_layout = QHBoxLayout(self.search_bar)
        search_layout.setContentsMargins(0, 0, 0, 0)
        search_layout.setSpacing(6)
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Buscar palabra o frase (ej. give up)…")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setMaximumHeight(26)
        self.search_edit.setMinimumWidth(160)
        search_layout.addWidget(self.search_edit, stretch=1)
        self.search_mode_combo = QComboBox()
        self.search_mode_combo.addItem("Frase exacta", "phrase")
        self.search_mode_combo.addItem("Todas las palabras (cualquier orden)", "words")
        self.search_mode_combo.setMaximumHeight(26)
        search_layout.addWidget(self.search_mode_combo)
        self.search_reference_checkbox = QCheckBox("Buscar también en referencia")
        self.search_reference_checkbox.setVisible(False)
        search_layout.addWidget(self.search_reference_checkbox)
        self.search_match_label = QLabel("")
        self.search_match_label.setStyleSheet(note_style())
        search_layout.addWidget(self.search_match_label)
        self.search_close_btn = QToolButton()
        self.search_close_btn.setText("X")
        self.search_close_btn.setToolTip("Cerrar búsqueda")
        self.search_close_btn.setAutoRaise(True)
        self.search_close_btn.setMaximumHeight(26)
        self.search_close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._set_named_icon(
            self.search_close_btn,
            "x",
            normal=TEXT,
            hover=TEXT_SECONDARY,
            disabled=TEXT_DISABLED,
        )
        if not self.search_close_btn.icon().isNull():
            self.search_close_btn.setText("")
        self.search_close_btn.clicked.connect(self._close_segment_search)
        search_layout.addWidget(self.search_close_btn)
        self.search_bar.setVisible(False)
        right_layout.addWidget(self.search_bar)

        self._search_debounce = QTimer(self)
        self._search_debounce.setSingleShot(True)
        self._search_debounce.setInterval(200)
        self._search_debounce.timeout.connect(self._apply_search_filter)
        self.search_edit.textChanged.connect(self._schedule_search_filter)
        self.search_edit.installEventFilter(self)
        self.search_mode_combo.currentIndexChanged.connect(self._apply_search_filter_now)
        self.search_reference_checkbox.toggled.connect(self._apply_search_filter_now)

        self.segment_list = QListWidget()
        self.segment_list.setItemDelegate(StatusColorDelegate(self.segment_list))
        self.segment_list.currentRowChanged.connect(self.on_segment_selected)
        right_layout.addWidget(self.segment_list)

        list_controls = QHBoxLayout()
        merge_btn = QPushButton("Fusionar con siguiente")
        merge_btn.clicked.connect(self.merge_with_next)
        split_btn = QPushButton("Dividir clip")
        split_btn.clicked.connect(self.split_selected_clip)
        delete_btn = QPushButton("Eliminar")
        delete_btn.setObjectName("deleteButton")
        delete_btn.clicked.connect(self.delete_selected)
        list_controls.addWidget(merge_btn)
        list_controls.addWidget(split_btn)
        list_controls.addWidget(delete_btn)
        right_layout.addLayout(list_controls)

        cues_group = QGroupBox("Subtítulos incluidos en el clip")
        cues_group.setObjectName("cuesGroup")
        cues_layout = QVBoxLayout(cues_group)
        self.cues_detail = QPlainTextEdit()
        self.cues_detail.setReadOnly(True)
        self.cues_detail.setMaximumHeight(120)
        self.cues_detail.setPlaceholderText(
            "Selecciona una línea para ver qué bloques SRT componen este clip."
        )
        cues_layout.addWidget(self.cues_detail)
        self.outdated_diff_detail = QTextEdit()
        self.outdated_diff_detail.setReadOnly(True)
        self.outdated_diff_detail.setMaximumHeight(160)
        self.outdated_diff_detail.setPlaceholderText(
            "Cambios respecto al clip generado (solo clips [OUTDATED])."
        )
        self.outdated_diff_detail.setStyleSheet(fingerprint_difference_style())
        self.outdated_diff_detail.setVisible(False)
        cues_layout.addWidget(self.outdated_diff_detail)
        right_layout.addWidget(cues_group)

        self.donation_btn = QPushButton("Cómprame un café (un bug menos)")
        self._set_named_icon(
            self.donation_btn,
            "coffee",
            normal=WINDOW,
            hover=WINDOW,
            disabled=TEXT_DISABLED,
        )
        self.donation_btn.setToolTip(
            "Cada donación corrige aproximadamente 0.5 bugs. Ayúdanos a llegar a 1."
        )
        self.donation_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.donation_btn.setMaximumHeight(32)
        self.donation_btn.setStyleSheet(donation_button_style())
        self.donation_btn.clicked.connect(lambda: webbrowser.open(DONATION_URL))
        right_layout.addWidget(self.donation_btn)

        splitter.addWidget(right)
        splitter.setSizes([650, 450])

        central = QWidget()
        central_layout = QVBoxLayout(central)
        central_layout.setContentsMargins(0, 0, 0, 0)
        central_layout.setSpacing(4)
        central_layout.addWidget(splitter, 1)

        self._background_task_label = QLabel()
        self._background_task_label.setWordWrap(True)
        self._background_task_label.setStyleSheet(note_style())
        self._background_task_label.setVisible(False)
        central_layout.addWidget(self._background_task_label)

        self._background_task_bar = QProgressBar()
        self._background_task_bar.setRange(0, 0)
        self._background_task_bar.setFixedHeight(6)
        self._background_task_bar.setVisible(False)
        central_layout.addWidget(self._background_task_bar)

        self.setCentralWidget(central)
        self.setStatusBar(QStatusBar())
        self.statusBar().showMessage("Abre un vídeo y un subtítulo para empezar.")

    # -- Carga de archivos --------------------------------------------------

    def open_video(self):
        if not self._confirm_discard_unsaved("abrir otro vídeo"):
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "Abrir vídeo", "", "Vídeo (*.mkv *.mp4 *.webm);;Todos (*.*)"
        )
        if not path:
            return
        path = os.path.abspath(path)

        try:
            self.probe_data = probe(path, exit_on_error=False)
        except FileNotFoundError:
            QMessageBox.critical(
                self, "ffprobe no disponible",
                "FFprobe no está instalado.\n\n"
                "Instálalo con tu gestor de paquetes, por ejemplo:\n"
                "  sudo apt install ffmpeg"
            )
            return
        except RuntimeError as e:
            QMessageBox.critical(
                self, "Error al analizar el vídeo",
                f"No se pudo analizar el archivo:\n\n{e}"
            )
            return

        dialog = MediaInfoDialog(path, self.probe_data, self, language=self.subtitle_language)
        if dialog.exec() != MediaInfoDialog.Accepted:
            return

        try:
            self._close_segment_search()
            tracks = dialog.selection()
            self.audio_track = tracks.audio_track
            self.video_track = tracks.video_track
            self.subtitle_track_index = tracks.subtitle_track_index
            self.subtitle_language = tracks.subtitle_language
            self.parser_options.language = tracks.subtitle_language

            self._series_name = guess_series_name(path)
            self.series_name_edit.blockSignals(True)
            self.series_name_edit.setText(self._series_name)
            self.series_name_edit.blockSignals(False)
            raw_title = summarize_media(self.probe_data)["format"].get("title") or detect_video_title(path)
            kind, season, episode = resolve_media_kind(os.path.basename(path), raw_title)
            self._media_kind = kind
            self._season = season
            self._episode_num = episode
            self._sync_media_kind_controls()
            self.episode_title = extract_episode_title(raw_title) or ""
            self._project_path = None
            self._locked_tsv_basename = None
            self._project_root_dir = os.path.dirname(os.path.abspath(path)) or "."
            self._reset_series_sequence_state()

            self._stop_mpv_playback()
            self.reference_alignment = None
            self._set_reference_panel_visible(False)
            if not self._finish_video_open(path):
                return

            self._reevaluate_outdated_segments()
            self._mark_project_modified()

            if mpv is None:
                QMessageBox.warning(
                    self, "python-mpv no disponible",
                    "No se pudo cargar 'mpv' (revisa que libmpv esté instalado:\n"
                    "  sudo apt install libmpv2\n"
                    "  .venv/bin/pip install python-mpv\n\n"
                    "Podrás seguir editando tiempos y cortando, pero sin previsualización."
                )

            track_info = f"audio={self.audio_track}, video={self.video_track}"
            if self.subtitle_track_index is not None:
                track_info += f", subtítulo abs={self.subtitle_track_index}"
            self.statusBar().showMessage(
                f"Vídeo cargado: {os.path.basename(path)}"
                + (f'  |  Título: "{self.episode_title}"' if self.episode_title else "")
                + f"  |  Pistas: {track_info}"
                + self._series_numbering_status_suffix()
            )
        except Exception:
            traceback.print_exc()
            raise

    def load_external_reference_text(self):
        if not self.cue_map:
            QMessageBox.information(
                self,
                "Sin subtítulos",
                "Carga un vídeo con subtítulos o un archivo SRT antes de alinear texto de referencia.",
            )
            return
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Cargar texto de referencia externo",
            "",
            "Texto (*.txt);;Markdown (*.md);;Subtítulos (*.srt);;Todos (*.*)",
        )
        if not path:
            return
        if os.path.splitext(path)[1].casefold() == ".srt":
            self._load_external_srt_reference(path)
            return
        try:
            with open(path, encoding="utf-8") as f:
                text = f.read()
        except OSError as e:
            QMessageBox.critical(self, "Error al leer", str(e))
            return

        self.reference_alignment = align_reference_text(self.cue_map, text)
        diff_count = len(self.reference_alignment.get("differences", []))
        self._mark_project_modified()
        self._set_reference_panel_visible(True)
        self._update_reference_text_display(self._get_selected_segment())
        self.statusBar().showMessage(
            f"Texto de referencia cargado: {diff_count} diferencia(s) detectada(s)."
        )

    def _load_external_srt_reference(self, path: str) -> None:
        try:
            cues = load_reference_cues(path, language=self.subtitle_language or "en")
        except OSError as e:
            QMessageBox.critical(self, "Error al leer", str(e))
            return
        language = self.subtitle_language or "en"
        checksum = align_reference_text(self.cue_map, "")["checksum"]
        differences = reference_differences(self.segments, cues, language=language)
        self.reference_alignment = {
            "checksum": checksum,
            "cue_reference_text": {},
            "differences": differences,
            "reference_cues": cues,
            "reference_path": os.path.abspath(path),
        }
        self._mark_project_modified()
        self._set_reference_panel_visible(True)
        self._update_reference_text_display(self._get_selected_segment())
        diff_count = len(differences)
        self.statusBar().showMessage(
            f"Texto de referencia cargado: {diff_count} diferencia(s) detectada(s)."
        )

    def generate_whisper_reference(self):
        if self._whisper_task_running:
            return
        if external_reference_blocks_whisper(self.reference_alignment):
            QMessageBox.information(
                self,
                "Referencia externa cargada",
                "Whisper solo se usa cuando no hay un texto externo cargado.\n\n"
                "La comparación actual viene de Cargar externo…",
            )
            return
        if not self.video_path:
            QMessageBox.information(
                self,
                "Sin vídeo",
                "Primero abre un vídeo (Archivo → Abrir vídeo…).",
            )
            return
        if not self.cue_map:
            QMessageBox.information(
                self,
                "Sin subtítulos",
                "Carga un vídeo con subtítulos o un archivo SRT antes de comparar con Whisper.",
            )
            return
        if not whisper_available():
            QMessageBox.warning(
                self,
                "Whisper no instalado",
                "Falta faster-whisper en el entorno de la aplicación.\n\n"
                f"Instálalo con:\n{INSTALL_HINT}",
            )
            return
        if not whisper_model_cached():
            reply = QMessageBox.question(
                self,
                "Descargar modelo de Whisper",
                "La primera transcripción descarga el modelo small de Whisper.\n"
                "Puede tardar y ocupar disco. Después funciona sin red.\n\n"
                "¿Continuar?",
            )
            if reply != QMessageBox.StandardButton.Yes:
                return

        language = self.subtitle_language or "en"
        output_path = whisper_srt_path(self.video_path)
        self._whisper_cancel_event = threading.Event()
        self._whisper_task_running = True
        self._sync_whisper_controls()
        self._whisper_progress = QProgressDialog(
            "Transcribiendo el audio con Whisper…",
            "Cancelar",
            0,
            0,
            self,
        )
        self._whisper_progress.setWindowTitle("Whisper")
        self._whisper_progress.setWindowModality(Qt.WindowModal)
        self._whisper_progress.setMinimumDuration(0)
        self._whisper_progress.canceled.connect(self._cancel_whisper_transcription)
        self._whisper_progress.show()
        self._set_active_background_task_description("Transcribiendo con Whisper")
        self.statusBar().showMessage("Transcribiendo con Whisper…")

        task = WhisperTranscribeTask(
            self.video_path,
            output_path,
            language,
            self.audio_track,
            self._whisper_cancel_event,
        )
        task.signals.finished.connect(self._on_whisper_finished)
        self.thread_pool.start(task)

    def _cancel_whisper_transcription(self) -> None:
        if self._whisper_cancel_event is not None:
            self._whisper_cancel_event.set()
        self.statusBar().showMessage("Cancelando Whisper…")

    def _on_whisper_finished(self, success: bool, message: str) -> None:
        self._whisper_task_running = False
        if self._whisper_progress is not None:
            try:
                self._whisper_progress.canceled.disconnect(self._cancel_whisper_transcription)
            except (RuntimeError, TypeError):
                pass
            self._whisper_progress.close()
            self._whisper_progress = None
        self._whisper_cancel_event = None
        self._set_active_background_task_description(None)
        self._sync_whisper_controls()
        if not success:
            if message == "cancelled":
                self.statusBar().showMessage("Transcripción con Whisper cancelada.")
                return
            QMessageBox.critical(self, "Error de Whisper", message or "Error desconocido.")
            return
        if external_reference_blocks_whisper(self.reference_alignment):
            self.statusBar().showMessage(
                "Whisper terminó, pero ya hay un texto externo cargado. No se reemplazó."
            )
            return
        self._load_external_srt_reference(message)
        if self.reference_alignment is None:
            return
        self.reference_alignment["reference_source"] = WHISPER_REFERENCE_SOURCE
        self._sync_whisper_controls()
        diff_count = len(self.reference_alignment.get("differences") or [])
        self.statusBar().showMessage(
            f"Whisper generó la referencia: {diff_count} diferencia(s) detectada(s)."
        )

    def open_subtitle(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Abrir subtítulo", "", "Subtítulos (*.srt);;Todos (*.*)"
        )
        if not path:
            return

        dialog = SubtitleLoadDialog(
            self,
            srt_path=path,
            source_label="Archivo externo",
            options=replace(self.parser_options, language=self.subtitle_language),
        )
        dialog.options_panel.set_language(self.subtitle_language)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        self._load_subtitles_from_file(path, dialog.options(), source="Archivo externo")

    def extract_subtitles_from_video(self):
        if not self.video_path:
            QMessageBox.information(
                self, "Sin vídeo",
                "Primero abre un vídeo (Archivo → Abrir vídeo…)."
            )
            return
        if self.subtitle_track_index is None:
            QMessageBox.information(
                self, "Sin pista de subtítulos",
                "No hay pista de subtítulos seleccionada.\n\n"
                "Vuelve a abrir el vídeo y elige una pista de subtítulos embebida, "
                "o usa Archivo → Abrir subtítulo (.srt) con un archivo externo."
            )
            return

        subtitles = (self.media_summary or {}).get("subtitles", [])
        stream = find_subtitle_stream(subtitles, self.subtitle_track_index)
        if stream is None:
            QMessageBox.warning(
                self, "Pista no encontrada",
                f"No se encontró la pista de subtítulos con índice {self.subtitle_track_index}."
            )
            return
        if stream.get("is_image"):
            QMessageBox.critical(
                self, "Subtítulos gráficos",
                "La pista seleccionada es gráfica (PGS/VobSub) y no puede convertirse "
                "directamente a texto editable.\n\n"
                "Necesitas un archivo .srt de otra fuente."
            )
            return
        if not stream.get("is_text"):
            QMessageBox.critical(
                self, "Formato no soportado",
                f"La pista seleccionada ({stream['codec_name']}) no es un subtítulo "
                "textual reconocido.\n\n"
                "Formatos soportados: SRT, ASS, SSA, WebVTT, mov_text."
            )
            return

        out_path = subtitle_extract_path(self.video_path, self.subtitle_track_index)
        source_label = (
            f"Pista embebida abs={self.subtitle_track_index} "
            f"({stream['codec_name']}, {stream['language']})"
        )

        dialog = SubtitleLoadDialog(
            self,
            srt_path=out_path,
            source_label=source_label,
            options=replace(self.parser_options, language=self.subtitle_language),
        )
        dialog.options_panel.set_language(self.subtitle_language)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        self._pending_extract_options = dialog.options()
        task = ExtractSubtitleTask(self.video_path, self.subtitle_track_index, out_path)
        self._launch_extract_subtitle_task(task)

    def _on_extract_finished(self, _segment_id, success, message):
        print(
            f"[open_video] _on_extract_finished: success={success!r}, message={message!r}",
            flush=True,
        )
        try:
            if not success:
                err_display = message[-800:] if message else "Error desconocido."
                print(
                    f"[open_video] _on_extract_finished: fallo, error={err_display!r}",
                    flush=True,
                )
                QMessageBox.critical(
                    self, "Error al extraer subtítulos",
                    err_display,
                )
                self._pending_extract_options = None
                return

            srt_path = message
            options = self._pending_extract_options
            self._pending_extract_options = None
            if self._load_subtitles_from_file(
                srt_path, options,
                source=f"Pista embebida abs={self.subtitle_track_index}",
                skip_confirm=True,
            ):
                self._sync_playback_ui_after_load()
        except Exception:
            traceback.print_exc()
            raise
        finally:
            self._hide_subtitle_extract_progress()
            self._set_active_background_task_description(None)

    def _confirm_replace_segments(self) -> bool:
        active = [s for s in self.segments if s["status"] in ("pending", "exported")]
        if not active:
            return True
        reply = QMessageBox.question(
            self,
            "Reemplazar subtítulos",
            f"Ya hay {len(active)} línea(s) cargada(s).\n"
            "¿Reemplazarlas con los nuevos subtítulos?",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        return reply == QMessageBox.Yes

    def _load_subtitles_from_file(
        self,
        srt_path,
        options: ParserOptions,
        source: str = "",
        *,
        skip_confirm: bool = False,
    ) -> bool:
        srt_path = os.path.abspath(srt_path)
        if not skip_confirm and not self._confirm_replace_segments():
            return False

        try:
            result = generate_sentences(srt_path, **options.as_generate_kwargs())
        except Exception as e:
            QMessageBox.critical(
                self, "Error al parsear subtítulos",
                f"No se pudo procesar el archivo:\n\n{e}"
            )
            return False

        self.parser_options = options
        self.subtitle_path = srt_path
        self.subtitle_language = options.language

        blocks = parse_srt_blocks(
            srt_path, offset=options.offset, scale=options.scale
        )
        self.cue_map = {
            i: {
                "index": i,
                "start": b["start"],
                "end": b["end"],
                "text": b["raw_text"].strip(),
            }
            for i, b in enumerate(blocks)
        }
        self.reference_alignment = None
        self._set_reference_panel_visible(False)

        self.segments = []
        for s in result["sentences"]:
            self.segments.append({
                "id": self.next_id,
                "start": s["start"],
                "end": s["end"],
                "text": s["text"],
                "status": "pending",
                "cue_indices": list(s.get("cue_indices", [])),
            })
            self.next_id += 1

        self._history.clear()
        self._update_undo_actions()
        self._refresh_list()
        self._select_first_segment()
        self._mark_project_modified()
        filter_note = ""
        if result["skipped_by_filter"]:
            filter_note = f", {result['skipped_by_filter']} filtradas por duración/palabras"
        self.statusBar().showMessage(
            f"{len(self.segments)} oraciones cargadas "
            f"({result['discarded_blocks']} bloques SDH descartados{filter_note})."
            + (f"  Origen: {source}" if source else "")
        )
        return True

    # -- Lista de segmentos --------------------------------------------------

    def _segment_list_label(self, seg: dict) -> str:
        if seg["status"] == "outdated":
            tag = "[OUTDATED] "
        elif row_shows_preview_mark(self._preview_display_id, seg["id"]):
            tag = "[PREVIEW] "
        else:
            tag = ""
        check = "[✓] " if seg["status"] == "exported" else ""
        seq = self._export_sequence_number(seg["id"])
        return (
            f"[{seq:04d}] {tag}{check}[{seg['start']:.3f} - {seg['end']:.3f}]  "
            f"{seg['text'][:60]}"
        )

    def _refresh_list(
        self,
        *,
        select_id: int | None = None,
        preserve_scroll: bool = True,
        clear_selection: bool = False,
    ):
        if self._refreshing_list:
            return
        self._refreshing_list = True
        try:
            self.segment_list.blockSignals(True)
            try:
                if clear_selection:
                    select_id = None
                elif select_id is None:
                    item = self.segment_list.currentItem()
                    select_id = item.data(Qt.UserRole) if item else None
                bar = self.segment_list.verticalScrollBar()
                saved_scroll = bar.value() if preserve_scroll else None
                self.segment_list.clear()
                for seg in self.segments:
                    if seg["status"] == "deleted":
                        continue
                    label = self._segment_list_label(seg)
                    item = QListWidgetItem(label)
                    item.setData(Qt.UserRole, seg["id"])
                    color = sentence_foreground(
                        seg["status"],
                        preview=row_shows_preview_mark(
                            self._preview_display_id, seg["id"]
                        ),
                    )
                    if color:
                        item.setForeground(QColor(color))
                    self.segment_list.addItem(item)

                exported = self._exported_count()
                outdated = self._outdated_count()
                active = sum(1 for s in self.segments if s["status"] != "deleted")
                header = (
                    f"Oraciones pendientes: ({active} líneas) "
                    f"({exported} generadas) ({outdated} desactualizada(s))"
                )
                self.list_header_label.setText(header)

                if saved_scroll is not None:
                    bar.setValue(
                        max(bar.minimum(), min(saved_scroll, bar.maximum()))
                    )

                if clear_selection:
                    self.segment_list.setCurrentRow(-1)
                elif select_id is not None:
                    self._select_segment_by_id(
                        select_id, scroll_value=saved_scroll
                    )
                self._apply_search_filter()
            finally:
                self.segment_list.blockSignals(False)
        finally:
            self._refreshing_list = False

    def _schedule_search_filter(self, _text: str = "") -> None:
        self._search_debounce.start()

    def _apply_search_filter_now(self, *_args) -> None:
        self._search_debounce.stop()
        self._apply_search_filter()

    def _on_search_toggled(self, checked: bool) -> None:
        if checked:
            self.search_bar.setVisible(True)
            self._sync_search_reference_option()
            self.search_edit.setFocus()
            self.search_edit.selectAll()
            return
        self._dismiss_segment_search()

    def _close_segment_search(self) -> None:
        if self.search_toggle_btn.isChecked():
            self.search_toggle_btn.setChecked(False)
            return
        self._dismiss_segment_search()

    def _dismiss_segment_search(self) -> None:
        self._search_debounce.stop()
        self.search_edit.blockSignals(True)
        self.search_edit.clear()
        self.search_edit.blockSignals(False)
        self.search_bar.setVisible(False)
        self._apply_search_filter()

    def _sync_search_reference_option(self) -> None:
        checkbox = getattr(self, "search_reference_checkbox", None)
        if checkbox is None:
            return
        available = self.reference_alignment is not None
        checkbox.setVisible(available)
        if not available and checkbox.isChecked():
            checkbox.setChecked(False)

    def _segment_reference_search_text(self, seg: dict) -> str:
        alignment = self.reference_alignment
        if not alignment:
            return ""
        indices = seg.get("cue_indices") or []
        cue_reference_text = alignment.get("cue_reference_text") or {}
        parts = [
            cue_reference_text.get(int(idx), cue_reference_text.get(idx, ""))
            for idx in indices
        ]
        return " ".join(part for part in parts if part).strip()

    def _segment_search_haystack(self, seg: dict) -> str:
        text = seg.get("text") or ""
        if self.search_reference_checkbox.isChecked() and self.reference_alignment is not None:
            reference = self._segment_reference_search_text(seg)
            if reference:
                text = f"{text} {reference}"
        return _normalize_search_text(text)

    def _apply_search_filter(self) -> None:
        if not hasattr(self, "search_edit"):
            return
        query = _normalize_search_text(self.search_edit.text())
        mode = self.search_mode_combo.currentData() or "phrase"
        filtering = bool(query)
        style = search_active_style() if filtering else ""
        if self.search_edit.styleSheet() != style:
            self.search_edit.setStyleSheet(style)
        by_id = {seg["id"]: seg for seg in self.segments}
        current = self.segment_list.currentItem()
        current_id = current.data(Qt.UserRole) if current is not None else None
        scroll_bar = self.segment_list.verticalScrollBar()
        saved_scroll = scroll_bar.value()
        signals_blocked = self.segment_list.signalsBlocked()
        if not signals_blocked:
            self.segment_list.blockSignals(True)
        matches = 0
        try:
            for row in range(self.segment_list.count()):
                item = self.segment_list.item(row)
                if not filtering:
                    item.setHidden(False)
                    continue
                seg = by_id.get(item.data(Qt.UserRole))
                haystack = self._segment_search_haystack(seg) if seg is not None else ""
                hit = seg is not None and _search_text_matches(haystack, query, mode)
                item.setHidden(not hit)
                if hit:
                    matches += 1
            if current_id is not None:
                now = self.segment_list.currentItem()
                now_id = now.data(Qt.UserRole) if now is not None else None
                if now_id != current_id:
                    self._select_segment_by_id(current_id)
        finally:
            if not signals_blocked:
                self.segment_list.blockSignals(False)
            scroll_bar.setValue(
                max(scroll_bar.minimum(), min(saved_scroll, scroll_bar.maximum()))
            )
        if not filtering:
            self.search_match_label.clear()
        elif matches == 1:
            self.search_match_label.setText("1 coincidencia")
        else:
            self.search_match_label.setText(f"{matches} coincidencias")

    def _focus_adjacent_search_match(self, direction: int) -> None:
        if self._search_debounce.isActive():
            self._search_debounce.stop()
            self._apply_search_filter()
        visible = [
            row
            for row in range(self.segment_list.count())
            if not self.segment_list.item(row).isHidden()
        ]
        if not visible:
            return
        current = self.segment_list.currentRow()
        if direction < 0:
            previous = [row for row in visible if row < current]
            target = previous[-1] if previous else visible[-1]
        else:
            following = [row for row in visible if row > current]
            target = following[0] if following else visible[0]
        self.segment_list.setCurrentRow(target)

    def eventFilter(self, obj, event):
        if obj is getattr(self, "search_edit", None) and event.type() == QEvent.Type.KeyPress:
            key = event.key()
            if key == Qt.Key.Key_Escape:
                self._close_segment_search()
                return True
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                direction = -1 if event.modifiers() & Qt.KeyboardModifier.ShiftModifier else 1
                self._focus_adjacent_search_match(direction)
                return True
        return super().eventFilter(obj, event)

    def _pending_segments(self):
        return [s for s in self.segments if s["status"] in ("pending", "preview")]

    def _get_selected_segment(self):
        item = self.segment_list.currentItem()
        if item is None:
            return None
        seg_id = item.data(Qt.UserRole)
        for seg in self.segments:
            if seg["id"] == seg_id:
                return seg
        return None

    def _clear_preview_display(self):
        self._preview_display_id = None

    def _revert_preview_status_on_others(self, keep_id: int | None = None) -> bool:
        changed = False
        for s in self.segments:
            if s["id"] == keep_id or s["status"] != "preview":
                continue
            s.pop("preview_start", None)
            s.pop("preview_end", None)
            s["status"] = "pending"
            changed = True
        return changed

    def _sync_editor_widgets_to_segment(self, seg: dict):
        """Actualiza spinboxes, texto y cues_detail desde un segment dict (sin refrescar lista)."""
        self.start_spin.blockSignals(True)
        self.end_spin.blockSignals(True)
        self.start_spin.setValue(seg["start"])
        self.end_spin.setValue(seg["end"])
        self.start_spin.blockSignals(False)
        self.end_spin.blockSignals(False)
        self.segment_text_edit.blockSignals(True)
        self.segment_text_edit.setPlainText(seg["text"])
        self.segment_text_edit.blockSignals(False)
        self._update_position_label()
        self._update_cues_detail(seg)
        self._update_outdated_diff_detail(seg)
        self._update_reference_text_display(seg)

    def on_segment_selected(self, row):
        self._preview_display_id = preview_mark_after_select(self._preview_display_id)
        reverted_preview = self._revert_preview_status_on_others()
        needs_list_refresh = reverted_preview
        seg = self._get_selected_segment()
        self._text_edit_undo_pending = False
        if seg is None:
            self.segment_text_edit.blockSignals(True)
            self.segment_text_edit.clear()
            self.segment_text_edit.blockSignals(False)
            self._update_cues_detail(None)
            self._update_outdated_diff_detail(None)
            self._update_reference_text_display(None)
            if needs_list_refresh:
                self.segment_list.blockSignals(True)
                self._refresh_list()
                self.segment_list.blockSignals(False)
            self._update_preview_controls()
            return
        self._sync_editor_widgets_to_segment(seg)
        if needs_list_refresh:
            self.segment_list.blockSignals(True)
            self._refresh_list(select_id=seg["id"])
            self.segment_list.blockSignals(False)
        self._update_preview_controls()

    def _on_segment_text_changed(self):
        seg = self._get_selected_segment()
        if seg is None:
            return
        new_text = self.segment_text_edit.toPlainText()
        if seg["text"] == new_text:
            return
        if not self._text_edit_undo_pending:
            self._push_undo()
            self._text_edit_undo_pending = True
        seg["text"] = new_text
        self._refresh_list(select_id=seg["id"])
        self._update_reference_text_display(seg)
        self._mark_project_modified()

    def _update_cues_detail(self, seg):
        if seg is None:
            self.cues_detail.clear()
            return
        indices = seg.get("cue_indices", [])
        if not indices:
            self.cues_detail.setPlainText(
                "(Sin trazabilidad de subtítulos — recarga el SRT para activarla.)"
            )
            return
        lines = []
        for idx in indices:
            cue = self.cue_map.get(idx)
            if cue is None:
                lines.append(f"  #{idx + 1}: (bloque no encontrado)")
                continue
            lines.append(
                f"  #{idx + 1}  [{cue['start']:.3f} – {cue['end']:.3f}]  "
                f"{cue['text'][:70]}"
            )
        header = f"Clip id={seg['id']} — {len(indices)} bloque(s) SRT:\n"
        self.cues_detail.setPlainText(header + "\n".join(lines))

    def _update_outdated_diff_detail(self, seg: dict | None) -> None:
        if seg is None or seg.get("status") != "outdated":
            self.outdated_diff_detail.clear()
            self.outdated_diff_detail.setVisible(False)
            return
        stored = seg.get("generation_fingerprint")
        if not stored:
            self.outdated_diff_detail.setPlainText(
                "(Sin fingerprint guardado — regenera el clip.)"
            )
            self.outdated_diff_detail.setVisible(True)
            return
        current = self._segment_fingerprint(seg)
        blocks = []
        for key, label in _FINGERPRINT_DIFF_FIELDS:
            old_val = stored.get(key)
            new_val = current.get(key)
            if old_val != new_val:
                blocks.append(
                    _fingerprint_field_diff_html(
                        label,
                        _format_fingerprint_value(key, old_val),
                        _format_fingerprint_value(key, new_val),
                    )
                )
        if not blocks:
            self.outdated_diff_detail.setPlainText(
                "(Sin diferencias detectadas en fingerprint.)"
            )
        else:
            self.outdated_diff_detail.setHtml("<br>".join(blocks))
        self.outdated_diff_detail.setVisible(True)

    def _set_reference_panel_visible(self, visible: bool) -> None:
        self.reference_panel.setVisible(visible)
        self.reference_text_display.setVisible(visible)
        if not visible:
            self.reference_text_display.clear()
            self.reference_text_display.setStyleSheet(self._REFERENCE_STYLE_NEUTRAL)
            self.whisper_badge.setVisible(False)
        self._sync_search_reference_option()
        self._sync_whisper_controls()

    def _sync_whisper_controls(self) -> None:
        button = getattr(self, "whisper_generate_btn", None)
        if button is None:
            return
        blocked = external_reference_blocks_whisper(self.reference_alignment)
        can_run = (
            bool(self.video_path)
            and bool(self.cue_map)
            and not blocked
            and not self._whisper_task_running
        )
        button.setEnabled(can_run)
        whisper_shown = (
            not self.reference_panel.isHidden()
            and self.reference_alignment is not None
            and self.reference_alignment.get("reference_source") == WHISPER_REFERENCE_SOURCE
        )
        self.whisper_badge.setVisible(whisper_shown)

    def _update_reference_text_display(self, seg: dict | None) -> None:
        if self.reference_alignment is None:
            self._set_reference_panel_visible(False)
            return

        self._set_reference_panel_visible(True)

        if seg is None:
            self.reference_text_display.clear()
            self.reference_text_display.setStyleSheet("")
            return

        indices = seg.get("cue_indices") or []
        if "reference_cues" in self.reference_alignment:
            self._recompute_reference_differences()
            reference_text = align_reference_to_clip(
                str(seg.get("text") or ""),
                self.reference_alignment.get("reference_cues") or [],
                float(seg["start"]),
                float(seg["end"]),
                language=self.subtitle_language or "en",
            )
        else:
            if not indices:
                self.reference_text_display.clear()
                self.reference_text_display.setStyleSheet("")
                return

            cue_reference_text = self.reference_alignment.get("cue_reference_text") or {}
            parts = [
                cue_reference_text.get(int(idx), cue_reference_text.get(idx, ""))
                for idx in indices
            ]
            reference_text = " ".join(part for part in parts if part).strip()
            if not reference_text:
                reference_text = "(sin texto de referencia para este bloque)"

        seg_indices = set(indices)
        has_difference = any(
            set(diff.get("cue_indices") or []) & seg_indices
            for diff in (self.reference_alignment.get("differences") or [])
        )

        self.reference_text_display.setPlainText(reference_text)
        if has_difference:
            self.reference_text_display.setStyleSheet(reference_difference_style())
        else:
            self.reference_text_display.setStyleSheet("")

    def _recompute_reference_differences(self) -> None:
        """Recalcula differences en memoria. No toca el archivo del proyecto."""
        alignment = self.reference_alignment
        if not alignment or "reference_cues" not in alignment:
            return
        alignment["differences"] = reference_differences(
            self.segments,
            alignment.get("reference_cues") or [],
            language=self.subtitle_language or "en",
        )

    def _format_cue_summary(self, cue_indices: list) -> str:
        return format_cue_range_label(cue_indices)

    def apply_times_to_selected(self):
        seg = self._get_selected_segment()
        if seg is None:
            return
        new_start, new_end = self.start_spin.value(), self.end_spin.value()
        if new_end <= new_start:
            QMessageBox.warning(self, "Tiempos inválidos", "End debe ser mayor que Start.")
            return
        self._push_undo()
        seg["start"], seg["end"] = new_start, new_end
        if seg["status"] == "preview":
            seg["preview_start"] = new_start
            seg["preview_end"] = new_end
        elif seg["status"] in ("exported", "outdated"):
            current = self._segment_fingerprint(seg)
            apply_outdated_status(seg, current)
        self._refresh_list(select_id=seg["id"])
        self._mark_project_modified()
        self._show_status_message(f"Tiempos actualizados para la línea id={seg['id']}.")

    def _text_from_cue_indices(self, cue_indices: list) -> str:
        parts = []
        for idx in cue_indices:
            cue = self.cue_map.get(idx)
            if cue:
                parts.append(cue["text"].strip())
        combined = " ".join(parts)
        if not combined:
            return combined
        text = normalize_case(combined, language=self.parser_options.language)
        if self.parser_options.language != "fr":
            text = fix_punctuation_spacing(text)
        return text

    def _bounds_from_cue_indices(self, cue_indices: list) -> tuple[float, float]:
        starts, ends = [], []
        for idx in cue_indices:
            cue = self.cue_map.get(idx)
            if cue:
                starts.append(cue["start"])
                ends.append(cue["end"])
        if not starts:
            return 0.0, 0.0
        return min(starts), max(ends)

    def _restore_segment_text_and_bounds(self, seg: dict):
        cues = seg.get("cue_indices", [])
        if not cues:
            return
        seg["text"] = self._text_from_cue_indices(cues)
        seg["start"], seg["end"] = self._bounds_from_cue_indices(cues)

    def _split_text_by_words(self, text: str, ratio: float = 0.5):
        words = text.split()
        if len(words) <= 1:
            mid = max(1, len(text) // 2)
            return text[:mid].strip(), text[mid:].strip()
        cut = max(1, min(len(words) - 1, int(len(words) * ratio)))
        return " ".join(words[:cut]), " ".join(words[cut:])

    def _reset_segment_after_edit(self, seg: dict):
        seg["status"] = "pending"
        seg.pop("preview_start", None)
        seg.pop("preview_end", None)
        seg.pop("generation_fingerprint", None)

    def split_selected_clip(self):
        seg = self._get_selected_segment()
        if seg is None:
            return
        cue_indices = list(seg.get("cue_indices", []))
        if len(cue_indices) >= 2:
            split_after = self._prompt_srt_split_index(seg)
            if split_after is None:
                return
            self._push_undo()
            new_seg = self._split_at_srt_boundary(seg, split_after)
            self._finish_structure_edit(select_id=seg["id"])
            self._mark_project_modified()
            self.statusBar().showMessage(
                f"Dividido id={seg['id']} tras bloque SRT → nuevo id={new_seg['id']}."
            )
            return
        start, end = seg["start"], seg["end"]
        split_time = (start + end) / 2
        if self.player is not None:
            pos = self.player.time_pos
            if pos is not None and start < float(pos) < end:
                split_time = float(pos)
        if split_time - start < MIN_DURATION or end - split_time < MIN_DURATION:
            QMessageBox.warning(
                self,
                "No se puede dividir",
                f"Cada fragmento debe durar al menos {MIN_DURATION} s.",
            )
            return
        self._push_undo()
        self._split_by_time(seg, split_time, end)

    def _prompt_srt_split_index(self, seg) -> int | None:
        playhead = None
        if self.player is not None:
            pos = self.player.time_pos
            if pos is not None:
                playhead = float(pos)
        dialog = SrtSplitDialog(
            self,
            cue_indices=list(seg.get("cue_indices", [])),
            cue_map=self.cue_map,
            playhead_pos=playhead,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        return dialog.split_after_index()

    def _split_at_srt_boundary(self, seg: dict, split_after_idx: int) -> dict:
        cues = list(seg.get("cue_indices", []))
        first_cues = cues[: split_after_idx + 1]
        second_cues = cues[split_after_idx + 1 :]
        if not first_cues or not second_cues:
            raise ValueError("División SRT inválida: un fragmento quedaría vacío.")
        seg["cue_indices"] = first_cues
        self._restore_segment_text_and_bounds(seg)
        self._reset_segment_after_edit(seg)
        new_seg = {
            "id": self.next_id,
            "start": 0.0,
            "end": 0.0,
            "text": "",
            "status": "pending",
            "cue_indices": second_cues,
        }
        self._restore_segment_text_and_bounds(new_seg)
        self.next_id += 1
        idx = self.segments.index(seg)
        self.segments.insert(idx + 1, new_seg)
        return new_seg

    def _split_by_time(self, seg: dict, split_time: float, end: float):
        start = seg["start"]
        ratio = (split_time - start) / (end - start) if end > start else 0.5
        first_text, second_text = self._split_text_by_words(seg["text"], ratio)
        seg["end"] = split_time
        seg["text"] = first_text.strip() or seg["text"]
        seg["cue_indices"] = []
        self._reset_segment_after_edit(seg)
        new_seg = {
            "id": self.next_id,
            "start": split_time,
            "end": end,
            "text": second_text.strip() or "…",
            "status": "pending",
            "cue_indices": [],
        }
        self.next_id += 1
        idx = self.segments.index(seg)
        self.segments.insert(idx + 1, new_seg)
        self._finish_structure_edit(select_id=seg["id"])
        self._mark_project_modified()
        self.statusBar().showMessage(
            f"Dividido id={seg['id']} en {split_time:.3f} s → nuevo id={new_seg['id']}."
        )

    def merge_with_next(self):
        seg = self._get_selected_segment()
        if seg is None:
            return
        active = [s for s in self.segments if s["status"] != "deleted"]
        idx = next((i for i, s in enumerate(active) if s["id"] == seg["id"]), None)
        if idx is None or idx + 1 >= len(active):
            QMessageBox.information(self, "No se puede fusionar", "No hay una línea siguiente para fusionar.")
            return
        nxt = active[idx + 1]
        seg_prev_status = seg["status"]
        nxt_prev_status = nxt["status"]
        self._push_undo()
        merged_indices = list(seg.get("cue_indices", [])) + list(nxt.get("cue_indices", []))
        seg["cue_indices"] = merged_indices
        if merged_indices:
            self._restore_segment_text_and_bounds(seg)
        else:
            seg["text"] = f"{seg['text']} {nxt['text']}"
            seg["end"] = nxt["end"]
        if seg_prev_status == "preview":
            seg.pop("preview_start", None)
            seg.pop("preview_end", None)
            seg["status"] = "pending"
        elif seg_prev_status in ("exported", "outdated"):
            seg["status"] = "pending"
            seg.pop("preview_start", None)
            seg.pop("preview_end", None)
            seg.pop("generation_fingerprint", None)
            seg.pop("video_path", None)
            seg.pop("audio_path", None)
        nxt["status"] = "deleted"
        self._finish_structure_edit(select_id=seg["id"], removed=nxt)
        self._mark_project_modified()
        msg = (
            f"Fusionado: clip id={seg['id']} ahora incluye "
            f"{self._format_cue_summary(merged_indices)}."
        )
        if nxt_prev_status in ("exported", "outdated"):
            msg += (
                f" El clip id={nxt['id']} fusionado puede haber dejado "
                f"archivos huérfanos en disco."
            )
        self.statusBar().showMessage(msg)

    def _segment_by_id(self, seg_id: int | None) -> dict | None:
        if seg_id is None:
            return None
        for seg in self.segments:
            if seg["id"] == seg_id:
                return seg
        return None

    def _drop_removed_preview(self, seg: dict) -> None:
        seg.pop("preview_start", None)
        seg.pop("preview_end", None)
        self._preview_display_id = preview_mark_after_delete(
            self._preview_display_id, seg["id"]
        )

    def _clear_stale_preview_display(self, seg: dict) -> None:
        kept_bounds = (
            seg.get("preview_start") is not None
            and seg.get("preview_end") is not None
        )
        self._preview_display_id = preview_mark_after_edit(
            self._preview_display_id, seg["id"], kept_bounds=kept_bounds
        )

    def _clear_editor_fields(self) -> None:
        self.start_spin.blockSignals(True)
        self.end_spin.blockSignals(True)
        self.start_spin.setValue(0)
        self.end_spin.setValue(0)
        self.start_spin.blockSignals(False)
        self.end_spin.blockSignals(False)
        self.segment_text_edit.blockSignals(True)
        self.segment_text_edit.clear()
        self.segment_text_edit.blockSignals(False)
        self._update_cues_detail(None)
        self._update_outdated_diff_detail(None)
        self._update_reference_text_display(None)
        self._update_position_label()

    def _stop_segment_loop(self) -> None:
        self._segment_loop_active = False
        self._stop_playback_timer()
        player = self.player
        if player is not None:
            try:
                player.pause = True
                player.ab_loop_a = "no"
                player.ab_loop_b = "no"
            except Exception:
                pass
        self._update_play_button()
        self._update_position_label()

    def _retarget_preview_loop(self, seg: dict) -> None:
        """Mueve el A-B ya activo al clip actual. No arranca reproducción."""
        if not self._segment_loop_active or self.player is None:
            return
        start = float(seg["start"])
        end = float(seg["end"])
        if end <= start:
            self._stop_segment_loop()
            return
        try:
            self.player.command("seek", start, "absolute")
            self.player.ab_loop_a = start
            self.player.ab_loop_b = end
        except Exception:
            pass
        self._update_position_label()

    def _sync_editor_to_current_selection(self) -> None:
        seg = self._get_selected_segment()
        if seg is None:
            self._clear_editor_fields()
            self._stop_segment_loop()
        else:
            self._sync_editor_widgets_to_segment(seg)
            self._retarget_preview_loop(seg)
        self._update_preview_controls()

    def _finish_structure_edit(
        self,
        *,
        select_id: int | None,
        removed: dict | None = None,
        clear_stale_preview: bool = True,
    ) -> None:
        if removed is not None:
            self._drop_removed_preview(removed)
        if clear_stale_preview:
            current = self._segment_by_id(select_id)
            if current is not None:
                self._clear_stale_preview_display(current)
        if select_id is None:
            self._refresh_list(clear_selection=True)
        else:
            self._refresh_list(select_id=select_id)
        self._sync_editor_to_current_selection()

    def delete_selected(self):
        seg = self._get_selected_segment()
        if seg is None:
            return
        visible_ids = [s["id"] for s in self.segments if s["status"] != "deleted"]
        next_id = next_id_after_removal(visible_ids, seg["id"])
        self._push_undo()
        seg["status"] = "deleted"
        self._finish_structure_edit(
            select_id=next_id, removed=seg, clear_stale_preview=False
        )
        self._mark_project_modified()

    # -- Previsualización mpv (sin cortar nada) ------------------------------

    def _on_segment_bounds_changed(self):
        if self._segment_loop_active and self.player is not None and self._valid_segment_bounds():
            start, end = self._segment_bounds()
            self.player.ab_loop_a = start
            self.player.ab_loop_b = end
        self._invalidate_preview_status()
        self._update_position_label()

    def _invalidate_preview_status(self):
        """Si los spinboxes difieren de la última previsualización, vuelve a pending."""
        seg = self._get_selected_segment()
        if seg is None or seg["status"] != "preview":
            return
        spin_start, spin_end = self._segment_bounds()
        ps = seg.get("preview_start")
        pe = seg.get("preview_end")
        if ps is None or pe is None:
            return
        if abs(spin_start - ps) > 0.001 or abs(spin_end - pe) > 0.001:
            seg["status"] = "pending"
            seg.pop("preview_start", None)
            seg.pop("preview_end", None)
            self._refresh_list(select_id=seg["id"])

    def _require_player(self) -> bool:
        if self.player is None or self.video_path is None:
            QMessageBox.warning(
                self, "Sin vídeo",
                "Primero abre un vídeo (y ten python-mpv instalado)."
            )
            return False
        return True

    def _segment_bounds(self):
        start = self.start_spin.value()
        end = self.end_spin.value()
        return start, end

    def _valid_segment_bounds(self) -> bool:
        start, end = self._segment_bounds()
        return end > start

    def _set_named_icon(
        self,
        button,
        name: str,
        *,
        normal: str,
        hover: str,
        disabled: str,
    ) -> None:
        icon = load_icon(name, normal=normal, hover=hover, disabled=disabled)
        if icon is None:
            return
        button.setIcon(icon)
        button.setIconSize(QSize(ICON_SIZE, ICON_SIZE))

    def _update_play_button(self):
        if not self._segment_loop_active:
            self.play_btn.setEnabled(False)
            self.play_btn.setText("Pausar")
            self._set_named_icon(
                self.play_btn,
                "pause",
                normal=TEXT,
                hover=TEXT_SECONDARY,
                disabled=TEXT_DISABLED,
            )
            return
        self.play_btn.setEnabled(True)
        if self.player is not None and not self.player.pause:
            self.play_btn.setText("Pausar")
            self._set_named_icon(
                self.play_btn,
                "pause",
                normal=TEXT,
                hover=TEXT_SECONDARY,
                disabled=TEXT_DISABLED,
            )
        else:
            self.play_btn.setText("Reanudar")
            self._set_named_icon(
                self.play_btn,
                "play",
                normal=TEXT,
                hover=TEXT_SECONDARY,
                disabled=TEXT_DISABLED,
            )

    def _mark_segment_previewed(self, seg, start: float, end: float):
        self._preview_display_id = preview_mark_after_probe(seg["id"])
        if seg["status"] not in ("exported", "outdated"):
            seg["status"] = "preview"
            seg["preview_start"] = start
            seg["preview_end"] = end
        seg["start"] = start
        seg["end"] = end
        self._refresh_list(select_id=seg["id"])

    def _update_position_label(self):
        if not self.segments:
            self.position_label.setText("Posición: — (sin oraciones cargadas)")
            return
        start, end = self._segment_bounds()
        if not self._valid_segment_bounds():
            self.position_label.setText("Posición: — (tiempos inválidos)")
            return

        current = start
        if self.player is not None:
            pos = self.player.time_pos
            if pos is not None:
                current = float(pos)

        self.position_label.setText(
            f"Posición: {format_playback_time(current)}  "
            f"(segmento {format_playback_time(start)} → {format_playback_time(end)})"
        )

    def _start_playback_timer(self):
        self._playback_timer.start()

    def _stop_playback_timer(self):
        self._playback_timer.stop()

    def _enable_segment_loop(self, start: float, end: float):
        self.player.command("seek", start, "absolute")
        self.player.ab_loop_a = start
        self.player.ab_loop_b = end
        self.player.pause = False
        self._segment_loop_active = True
        self._start_playback_timer()
        self._update_play_button()
        self._update_position_label()

    def preview_selected_clip(self):
        """Previsualiza el segmento con mpv (A–B loop). No genera archivos."""
        if not self._require_player():
            return
        seg = self._get_selected_segment()
        if seg is None:
            QMessageBox.information(self, "Sin selección", "Selecciona una línea de la lista.")
            return
        start, end = self._segment_bounds()
        if end <= start:
            QMessageBox.warning(self, "Tiempos inválidos", "End debe ser mayor que Start.")
            return
        self._enable_segment_loop(start, end)
        self._mark_segment_previewed(seg, start, end)
        self._mark_project_modified()
        self._show_status_message(
            f"Previsualizando id={seg['id']} (sin generar archivos). "
            "Pulsa «Probar clip» de nuevo para repetir."
        )

    def play_selected_segment(self):
        """Alias interno — usar preview_selected_clip()."""
        self.preview_selected_clip()

    def toggle_play_pause(self):
        if not self._require_player():
            return
        if not self._valid_segment_bounds():
            QMessageBox.warning(self, "Tiempos inválidos", "End debe ser mayor que Start.")
            return

        if self.player.pause or not self._segment_loop_active:
            if not self._segment_loop_active:
                self.preview_selected_clip()
            else:
                self.player.pause = False
                self._start_playback_timer()
                self._update_play_button()
                self._update_position_label()
        else:
            self.player.pause = True
            self._stop_playback_timer()
            self._update_play_button()
            self._update_position_label()

    def stop_preview(self):
        if self.player is not None:
            self.player.pause = True
            self.player.ab_loop_a = "no"
            self.player.ab_loop_b = "no"
            self._segment_loop_active = False
            self._stop_playback_timer()
            self._update_play_button()
            self._update_position_label()
        self._preview_display_id = preview_mark_after_stop()
        self._refresh_list(select_id=self._current_selected_id())

    def seek_relative(self, delta: float):
        if not self._require_player():
            return
        start, end = self._segment_bounds()
        current = self.player.time_pos
        if current is None:
            current = start
        new_pos = float(current) + delta
        if self._segment_loop_active and self._valid_segment_bounds():
            new_pos = max(start, min(end, new_pos))
        else:
            new_pos = max(0.0, new_pos)
        self.player.command("seek", new_pos, "absolute")
        self._update_position_label()

    def keyPressEvent(self, event: QKeyEvent):
        fw = self.focusWidget()
        if isinstance(fw, (QLineEdit, QSpinBox, QDoubleSpinBox, QAbstractSpinBox)):
            super().keyPressEvent(event)
            return

        key = event.key()
        if key == Qt.Key.Key_Space:
            self.toggle_play_pause()
            event.accept()
            return
        if key == Qt.Key.Key_Left:
            self.seek_relative(-self._seek_step_sec)
            event.accept()
            return
        if key == Qt.Key.Key_Right:
            self.seek_relative(self._seek_step_sec)
            event.accept()
            return
        if event.matches(QKeySequence.StandardKey.Undo):
            self.undo_edit()
            event.accept()
            return
        if event.matches(QKeySequence.StandardKey.Redo):
            self.redo_edit()
            event.accept()
            return
        super().keyPressEvent(event)

    def _selected_translation_provider(self) -> str:
        return self.translation_provider_combo.currentData() or "none"

    def _set_translation_provider(self, provider: str) -> None:
        provider = provider or "none"
        idx = self.translation_provider_combo.findData(provider)
        if idx < 0:
            idx = 0
        self.translation_provider_combo.blockSignals(True)
        self.translation_provider_combo.setCurrentIndex(idx)
        self.translation_provider_combo.blockSignals(False)
        self._on_translation_provider_changed()

    def _translation_provider_label(self, provider: str | None = None) -> str:
        provider = provider or self._selected_translation_provider()
        return {"deepl": "DeepL", "gemini": "Gemini"}.get(provider, provider)

    def _translation_api_key(self, provider: str | None = None) -> str:
        provider = provider or self._selected_translation_provider()
        if provider == "deepl":
            return self.deepl_key_edit.text().strip() or os.environ.get("DEEPL_API_KEY", "")
        if provider == "gemini":
            return self.gemini_key_edit.text().strip() or os.environ.get("GEMINI_API_KEY", "")
        return ""

    def _on_translation_provider_changed(self) -> None:
        provider = self._selected_translation_provider()
        self.deepl_key_row.setVisible(provider == "deepl")
        self.gemini_key_row.setVisible(provider == "gemini")

    def _translate_texts_for_provider(self, texts, cache_path) -> tuple[dict[str, str], list[str]]:
        provider = self._selected_translation_provider()
        api_key = self._translation_api_key(provider)
        if provider == "deepl":
            return translate_texts(texts, api_key, "ES", cache_path)
        if provider == "gemini":
            return translate_texts_gemini(texts, api_key, "ES", cache_path)
        return {}, []

    def _load_deepl_key_from_config(self) -> None:
        if not os.path.isfile(self._DEEPL_KEY_FILE):
            return
        with open(self._DEEPL_KEY_FILE, encoding="utf-8") as f:
            key = f.read().strip()
        if key:
            self.deepl_key_edit.setText(key)

    def _clear_deepl_key_config(self) -> None:
        try:
            os.remove(self._DEEPL_KEY_FILE)
        except FileNotFoundError:
            pass

    def _save_deepl_key_to_config(self) -> None:
        if not self.remember_deepl_key_checkbox.isChecked():
            self._clear_deepl_key_config()
            return
        key = self.deepl_key_edit.text().strip()
        if not key:
            self._clear_deepl_key_config()
            return
        os.makedirs(self._DEEPL_CONFIG_DIR, exist_ok=True)
        with open(self._DEEPL_KEY_FILE, "w", encoding="utf-8") as f:
            f.write(key)

    def _on_deepl_key_changed(self) -> None:
        if self.remember_deepl_key_checkbox.isChecked():
            self._save_deepl_key_to_config()

    def _on_remember_deepl_key_toggled(self, checked: bool) -> None:
        if checked:
            self._save_deepl_key_to_config()
        else:
            self._clear_deepl_key_config()

    def _load_gemini_key_from_config(self) -> None:
        if not os.path.isfile(self._GEMINI_KEY_FILE):
            return
        with open(self._GEMINI_KEY_FILE, encoding="utf-8") as f:
            key = f.read().strip()
        if key:
            self.gemini_key_edit.setText(key)

    def _clear_gemini_key_config(self) -> None:
        try:
            os.remove(self._GEMINI_KEY_FILE)
        except FileNotFoundError:
            pass

    def _save_gemini_key_to_config(self) -> None:
        if not self.remember_gemini_key_checkbox.isChecked():
            self._clear_gemini_key_config()
            return
        key = self.gemini_key_edit.text().strip()
        if not key:
            self._clear_gemini_key_config()
            return
        os.makedirs(self._DEEPL_CONFIG_DIR, exist_ok=True)
        with open(self._GEMINI_KEY_FILE, "w", encoding="utf-8") as f:
            f.write(key)

    def _on_gemini_key_changed(self) -> None:
        if self.remember_gemini_key_checkbox.isChecked():
            self._save_gemini_key_to_config()

    def _on_remember_gemini_key_toggled(self, checked: bool) -> None:
        if checked:
            self._save_gemini_key_to_config()
        else:
            self._clear_gemini_key_config()

    def _drain_queued_background_handlers(
        self, app: QApplication, timeout_sec: float = 60.0
    ) -> None:
        """Procesa slots queued (p. ej. traducción) tras waitForDone del pool."""
        deadline = time.monotonic() + timeout_sec
        while time.monotonic() < deadline:
            app.processEvents()
            if (
                self._translation_task is None
                and self._active_background_task_description is None
                and self.thread_pool.activeThreadCount() == 0
            ):
                break
        for _ in range(20):
            app.processEvents()

    def _maybe_export_tsv_after_background_wait(self) -> None:
        """Re-export idempotente si hay traducciones en memoria tras esperar al pool."""
        if not self._project_path:
            return
        has_translations = any(
            seg.get("translation")
            for seg in self.segments
            if seg.get("status") in ("exported", "outdated")
        )
        if not has_translations:
            return
        try:
            self._auto_export_tsv(background_translation=False)
        except Exception:
            pass

    def closeEvent(self, event):
        if not self._prompt_save_before_close():
            event.ignore()
            return
        if self.thread_pool.activeThreadCount() > 0:
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Warning)
            box.setWindowTitle("Tareas en segundo plano")
            count = self.thread_pool.activeThreadCount()
            desc = self._active_background_task_description
            if count == 1 and desc:
                box.setText(
                    f"Hay una tarea en segundo plano en curso: {desc}.\n\n"
                    "Cerrar ahora puede dejarla incompleta."
                )
            else:
                box.setText(self._BACKGROUND_TASK_CLOSE_MESSAGE_GENERIC)
            wait_btn = box.addButton(
                "Esperar a que termine", QMessageBox.AcceptRole
            )
            force_btn = box.addButton("Forzar cierre", QMessageBox.DestructiveRole)
            cancel_btn = box.addButton("Cancelar", QMessageBox.RejectRole)
            box.exec()
            clicked = box.clickedButton()
            if clicked is cancel_btn or clicked is None:
                event.ignore()
                return
            if clicked is wait_btn:
                wait_dlg = QProgressDialog(
                    "Esperando a que terminen las tareas en curso…",
                    None,
                    0,
                    0,
                    self,
                )
                wait_dlg.setWindowTitle("Esperando…")
                wait_dlg.setWindowModality(Qt.WindowModal)
                wait_dlg.setMinimumDuration(0)
                wait_dlg.setCancelButton(None)
                wait_dlg.show()
                app = QApplication.instance()
                if app is not None:
                    app.processEvents()
                self.thread_pool.waitForDone(900_000)
                if app is not None:
                    self._drain_queued_background_handlers(app)
                    self._maybe_export_tsv_after_background_wait()
                wait_dlg.close()
        self._save_deepl_key_to_config()
        self._save_gemini_key_to_config()
        self._shutdown_mpv_player()
        super().closeEvent(event)

    def _on_series_name_changed(self, text: str):
        self._series_name = text.strip()
        if not self._episode_has_exported_clips():
            self._series_sequence_offset_cache = None
            self._sequence_offset_from_exports = None
        if self._reevaluate_outdated_segments():
            self._refresh_list()
        seg = self._get_selected_segment()
        if seg is not None:
            self._update_outdated_diff_detail(seg)
        self._mark_project_modified()

    def _on_padding_changed(self, _value):
        self.padding_start = self.padding_start_spin.value()
        self.padding_end = self.padding_end_spin.value()
        if self._reevaluate_outdated_segments():
            self._refresh_list()
        seg = self._get_selected_segment()
        if seg is not None:
            self._update_outdated_diff_detail(seg)
        self._mark_project_modified()

    def _segment_fingerprint(self, seg: dict) -> dict:
        return build_segment_fingerprint(
            seg,
            video_path=self.video_path or "",
            audio_track=self.audio_track,
            video_track=self.video_track,
            padding_start=self.padding_start,
            padding_end=self.padding_end,
        )

    def _reevaluate_outdated_segments(self) -> bool:
        """Marca clips generados como outdated si la config difiere. Devuelve True si hubo cambios."""
        if not self.video_path:
            return False
        changed = False
        for seg in self.segments:
            if seg.get("status") not in ("exported", "outdated"):
                continue
            current = self._segment_fingerprint(seg)
            before = seg["status"]
            apply_outdated_status(seg, current)
            if seg["status"] != before:
                changed = True
        return changed

    def _outdated_count(self) -> int:
        return sum(1 for s in self.segments if s["status"] == "outdated")

    def _exported_count(self) -> int:
        return sum(1 for s in self.segments if s["status"] == "exported")

    def _effective_series_name(self) -> str:
        raw = self.series_name_edit.text().strip() or self._series_name or "Series"
        safe = sanitize_filename_component(raw)
        return safe or "Series"

    def _episode_label(self) -> str:
        if self._media_kind == "movie":
            return ""
        return format_episode_label(self._season, self._episode_num)

    def _file_episode_label(self) -> str:
        if self._media_kind == "movie":
            return ""
        return format_episode_label(self._season, self._episode_num, style="compact")

    def _sync_media_kind_controls(self):
        kind = self._media_kind if self._media_kind in ("movie", "series") else "series"
        self._media_kind = kind
        self.media_kind_combo.blockSignals(True)
        idx = self.media_kind_combo.findData(kind)
        if idx >= 0:
            self.media_kind_combo.setCurrentIndex(idx)
        self.media_kind_combo.blockSignals(False)
        self.season_spin.blockSignals(True)
        self.episode_spin.blockSignals(True)
        self.season_spin.setValue(self._season)
        self.episode_spin.setValue(self._episode_num)
        self.season_spin.blockSignals(False)
        self.episode_spin.blockSignals(False)
        show_series = kind == "series"
        self.season_label.setVisible(show_series)
        self.season_spin.setVisible(show_series)
        self.episode_num_label.setVisible(show_series)
        self.episode_spin.setVisible(show_series)

    def _on_media_kind_changed(self):
        new_kind = self.media_kind_combo.currentData() or "series"
        if new_kind == self._media_kind:
            return
        if self._episode_has_exported_clips():
            answer = QMessageBox.question(
                self,
                "Cambiar película o serie",
                "Este proyecto ya tiene clips generados.\n\n"
                "Esos clips conservan su nombre de archivo. "
                "Los clips nuevos usarán el nombre del modo elegido.\n\n"
                "¿Cambiar el modo?",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if answer != QMessageBox.Yes:
                self.media_kind_combo.blockSignals(True)
                idx = self.media_kind_combo.findData(self._media_kind)
                if idx >= 0:
                    self.media_kind_combo.setCurrentIndex(idx)
                self.media_kind_combo.blockSignals(False)
                return
            self._locked_tsv_basename = tsv_lock_after_mode_change(
                self._locked_tsv_basename,
                self._computed_tsv_basename(),
                self._computed_tsv_exists(),
            )
        self._media_kind = new_kind
        self._sync_media_kind_controls()
        self._invalidate_series_sequence_cache()
        self._mark_project_modified()

    def _computed_tsv_basename(self) -> str:
        title = self.episode_title or None
        return tsv_filename(
            self._effective_series_name(),
            self._file_episode_label(),
            title,
        )

    def _computed_tsv_exists(self) -> bool:
        if not self._project_path:
            return False
        path = os.path.join(
            os.path.dirname(self._project_path),
            self._computed_tsv_basename(),
        )
        return os.path.isfile(path)

    def _on_season_episode_changed(self):
        self._season = self.season_spin.value()
        self._episode_num = self.episode_spin.value()
        self._mark_project_modified()

    def _reset_series_sequence_state(self) -> None:
        self._series_sequence_offset_cache = None
        self._sequence_offset_from_exports = None

    def _invalidate_series_sequence_cache(self) -> None:
        """Olvida un offset tomado del manifest si este episodio aún no exportó clips."""
        if self._sequence_offset_from_exports is not None:
            return
        if self._episode_has_exported_clips():
            return
        self._series_sequence_offset_cache = None

    def _episode_has_exported_clips(self) -> bool:
        return any(
            seg.get("status") in ("exported", "outdated") for seg in self.segments
        )

    def _episode_workspace_dir(self) -> str:
        if self._project_root_dir and self._project_root_dir != ".":
            return os.path.abspath(self._project_root_dir)
        if self._project_path:
            return os.path.dirname(os.path.abspath(self._project_path))
        if self.video_path:
            return os.path.dirname(os.path.abspath(self.video_path))
        return os.path.abspath(".")

    def _series_dir(self) -> str | None:
        return manifest_dir_for_episode(
            self._episode_workspace_dir(),
            self._media_kind,
        )

    def _local_export_sequence_number(self, seg_id: int) -> int:
        """Posición 1-based entre segmentos activos, en orden de self.segments."""
        seq = 0
        for seg in self.segments:
            if seg["status"] == "deleted":
                continue
            seq += 1
            if seg["id"] == seg_id:
                return seq
        raise ValueError(f"Segmento id={seg_id} no encontrado entre segmentos activos")

    def _series_sequence_offset(self) -> int:
        """Suma a la posición local para obtener Line_XXXX.

        Si el episodio ya exportó clips, el offset sale de esos nombres
        (Line_N - posición local) y no vuelve a sumarse el manifest.
        Si todavía no hay exports, el offset es last_sequence_number del
        manifest en la carpeta padre, o 0 si no existe.
        Una película no lee ese archivo.
        """
        if self._media_kind == "movie":
            if self._sequence_offset_from_exports is not None:
                return self._sequence_offset_from_exports
            return 0
        if self._series_sequence_offset_cache is not None:
            return self._series_sequence_offset_cache
        if self._sequence_offset_from_exports is not None:
            self._series_sequence_offset_cache = self._sequence_offset_from_exports
            return self._series_sequence_offset_cache
        series_dir = self._series_dir()
        if not series_dir:
            self._series_sequence_offset_cache = 0
            return 0
        manifest = read_series_manifest(
            series_dir,
            expected_series_name=self._effective_series_name(),
        )
        if manifest is None:
            self._series_sequence_offset_cache = 0
            return 0
        offset = max(0, int(manifest.get("last_sequence_number", 0)))
        self._series_sequence_offset_cache = offset
        return offset

    def _export_sequence_number(self, seg_id: int) -> int:
        return self._local_export_sequence_number(seg_id) + self._series_sequence_offset()

    def _publish_series_high_water(self) -> None:
        """Escribe en el manifest el Line_ más alto ya exportado por este episodio."""
        max_seq = 0
        for seg in self.segments:
            if seg.get("status") not in ("exported", "outdated"):
                continue
            try:
                max_seq = max(max_seq, self._export_sequence_number(seg["id"]))
            except ValueError:
                continue
        if max_seq:
            self._bump_series_manifest(max_seq)

    def _bump_series_manifest(self, sequence_number: int) -> None:
        series_dir = self._series_dir()
        if not series_dir:
            return
        series_parent = os.path.dirname(os.path.abspath(series_dir))
        if not os.path.isdir(series_dir) and not os.path.isdir(series_parent):
            return
        write_series_manifest(
            series_dir,
            sequence_number,
            series_name=self._effective_series_name(),
        )

    def _episode_has_clips_on_disk(self) -> bool:
        return episode_output_has_clips(
            self._output_dir(),
            self._effective_series_name(),
            self._season,
            self._episode_num,
        )

    def _ask_stale_manifest(self, manifest_last: int, prior_line: int) -> int:
        box = QMessageBox(self)
        box.setWindowTitle("Manifiesto de la serie")
        box.setText(
            f"El manifiesto indica {manifest_last}, pero los clips del capítulo "
            f"anterior terminan en {prior_line}. ¿Continuar desde {prior_line + 1}?"
        )
        yes_btn = box.addButton("Sí", QMessageBox.YesRole)
        no_btn = box.addButton("No", QMessageBox.NoRole)
        box.setDefaultButton(no_btn)
        box.exec()
        if box.clickedButton() is yes_btn:
            return QMessageBox.Yes
        return QMessageBox.No

    def _maybe_repair_stale_manifest(self) -> None:
        """Pregunta si el manifiesto quedó por encima de los capítulos anteriores."""
        if self._media_kind == "movie" or self._stale_manifest_declined:
            return
        if self._episode_has_exported_clips() or self._episode_has_clips_on_disk():
            return
        series_dir = self._series_dir()
        if not series_dir:
            return
        series_name = self._effective_series_name()
        prior = highest_prior_line(
            series_dir, series_name, self._season, self._episode_num
        )
        manifest = read_series_manifest(
            series_dir, expected_series_name=series_name
        )
        last = None if manifest is None else manifest.get("last_sequence_number")
        bounds = stale_manifest_bounds(
            media_kind=self._media_kind,
            manifest_last=last,
            prior_line=prior,
            episode_has_clips=False,
        )
        if bounds is None:
            return
        manifest_last, prior_line = bounds
        if self._ask_stale_manifest(manifest_last, prior_line) != QMessageBox.Yes:
            self._stale_manifest_declined = True
            return
        confirm_lower_series_manifest(
            series_dir,
            prior_line,
            series_name=series_name,
            accept=True,
        )
        self._series_sequence_offset_cache = None
        self._sequence_offset_from_exports = None

    def _series_numbering_status_suffix(self) -> str:
        offset = self._series_sequence_offset()
        if offset <= 0:
            self.series_name_edit.setToolTip("")
            return ""
        series_dir = self._series_dir() or ""
        start_line = offset + 1
        self.series_name_edit.setToolTip(
            f"Numeración global de la serie: este episodio empieza en "
            f"Line_{start_line:04d} (series_manifest.json en {series_dir})."
        )
        return f"  |  Numeración de serie: empieza en Line_{start_line:04d}"

    def _output_dir(self) -> str:
        if not self.video_path:
            return "output_files"
        return os.path.join(os.path.dirname(self.video_path), "output_files")

    def _sorted_active_segments(self):
        return sorted(
            (s for s in self.segments if s["status"] != "deleted"),
            key=lambda s: (s["start"], s["id"]),
        )

    def _neighbor_bounds(self, seg_id: int):
        active = self._sorted_active_segments()
        idx = next((i for i, s in enumerate(active) if s["id"] == seg_id), None)
        if idx is None:
            return None, None
        prev_end = active[idx - 1]["end"] if idx > 0 else None
        next_start = active[idx + 1]["start"] if idx + 1 < len(active) else None
        return prev_end, next_start

    def _compute_cut_window(self, seg: dict) -> tuple[float, float]:
        prev_end, next_start = self._neighbor_bounds(seg["id"])
        return compute_padded_window(
            seg["start"],
            seg["end"],
            padding_start=self.padding_start,
            padding_end=self.padding_end,
            prev_end=prev_end,
            next_start=next_start,
        )

    def _segments_needing_generation(self):
        return [
            s for s in self._sorted_active_segments()
            if s["status"] in ("pending", "preview", "outdated")
        ]

    def _set_batch_ui_active(self, active: bool):
        self._batch_active = active
        self.batch_generate_btn.setEnabled(not active)
        self.batch_cancel_btn.setEnabled(active)
        self.batch_progress.setVisible(active)
        if active:
            self.generate_btn.setEnabled(False)
        else:
            self._update_preview_controls()

    def _prepare_segment_for_cut(self, seg: dict) -> tuple[float, float] | None:
        cut_start, cut_end = self._compute_cut_window(seg)
        if cut_end - cut_start < MIN_DURATION:
            return None
        seg.pop("preview_start", None)
        seg.pop("preview_end", None)
        seg["padding_start"] = self.padding_start
        seg["padding_end"] = self.padding_end
        seg["cut_start"] = cut_start
        seg["cut_end"] = cut_end
        return cut_start, cut_end

    def _build_batch_jobs(self, segments, *, overwrite: bool):
        series_name = self._effective_series_name()
        file_episode_label = self._file_episode_label()
        output_dir = self._output_dir()
        os.makedirs(output_dir, exist_ok=True)
        jobs = []
        for seg in segments:
            cut_start, cut_end = self._compute_cut_window(seg)
            if cut_end - cut_start < MIN_DURATION:
                continue
            seq_num = self._export_sequence_number(seg["id"])
            webm_path, mp3_path, _base = clip_output_paths(
                series_name, file_episode_label, seq_num, output_dir
            )
            if not overwrite and (os.path.exists(webm_path) or os.path.exists(mp3_path)):
                continue
            seg.pop("preview_start", None)
            seg.pop("preview_end", None)
            seg["padding_start"] = self.padding_start
            seg["padding_end"] = self.padding_end
            seg["cut_start"] = cut_start
            seg["cut_end"] = cut_end
            jobs.append({
                "index": seg["id"],
                "start": cut_start,
                "end": cut_end,
                "need_video": True,
                "need_audio": True,
                "video_path": webm_path,
                "audio_path": mp3_path,
            })
        return jobs

    def _mark_segment_generated(self, seg: dict):
        seg["generation_fingerprint"] = self._segment_fingerprint(seg)
        seg["status"] = "exported"
        seg.pop("preview_start", None)
        seg.pop("preview_end", None)
        seq_num = self._export_sequence_number(seg["id"])
        webm_path, mp3_path, _base = clip_output_paths(
            self._effective_series_name(),
            self._file_episode_label(),
            seq_num,
            self._output_dir(),
        )
        seg["video_path"] = webm_path
        seg["audio_path"] = mp3_path

    def _restore_segment_status(self, seg: dict):
        prev = self._batch_previous_status.get(seg["id"])
        if prev is not None:
            seg["status"] = prev
        elif seg.get("preview_start"):
            seg["status"] = "preview"
        else:
            seg["status"] = "pending"

    def generate_all_pending(self):
        """Genera todos los clips pending/preview/outdated en una pasada ffmpeg."""
        if self._batch_active:
            return
        if not self.video_path:
            QMessageBox.warning(self, "Sin vídeo", "Abre un vídeo primero.")
            return

        candidates = self._segments_needing_generation()
        if not candidates:
            QMessageBox.information(
                self, "Nada que generar",
                "No hay clips pendientes, en preview o desactualizados."
            )
            return

        self._maybe_repair_stale_manifest()
        series_name = self._effective_series_name()
        file_episode_label = self._file_episode_label()
        output_dir = self._output_dir()
        existing = 0
        for seg in candidates:
            seq_num = self._export_sequence_number(seg["id"])
            webm_path, mp3_path, _ = clip_output_paths(
                series_name, file_episode_label, seq_num, output_dir
            )
            if os.path.exists(webm_path) or os.path.exists(mp3_path):
                existing += 1

        msg = (
            f"Se generarán hasta {len(candidates)} clip(s) en una sola pasada FFmpeg "
            f"(más rápido que uno a uno).\n\n"
            f"Pendientes/preview/outdated: {len(candidates)}"
        )
        if existing:
            msg += f"\nArchivos ya existentes: {existing} (se omitirán salvo que elijas sobrescribir)."

        box = QMessageBox(self)
        box.setWindowTitle("Generar lote")
        box.setText(msg)
        box.setInformativeText(
            "Puedes cancelar durante la decodificación con «Cancelar lote»."
        )
        proceed_btn = box.addButton("Generar", QMessageBox.AcceptRole)
        overwrite_btn = box.addButton("Generar (sobrescribir)", QMessageBox.AcceptRole)
        box.addButton("Cancelar", QMessageBox.RejectRole)
        box.setDefaultButton(proceed_btn)
        box.exec()
        clicked = box.clickedButton()
        if clicked not in (proceed_btn, overwrite_btn):
            return
        overwrite = clicked == overwrite_btn

        jobs = self._build_batch_jobs(candidates, overwrite=overwrite)
        if not jobs:
            QMessageBox.information(
                self, "Nada que generar",
                "Todos los clips pendientes ya tienen archivos en disco.\n"
                "Usa «Generar (sobrescribir)» para regenerarlos."
            )
            return

        self._batch_previous_status = {}
        job_ids = {job["index"] for job in jobs}
        for seg in self.segments:
            if seg["id"] in job_ids:
                self._batch_previous_status[seg["id"]] = seg["status"]
                seg["status"] = "cutting"

        self._batch_cancel_token = BatchCancelToken()
        self._set_batch_ui_active(True)
        self._refresh_list()
        self.statusBar().showMessage(
            f"Generando lote: {len(jobs)} clip(s) en una pasada FFmpeg…"
        )

        task = BatchGenerateTask(
            self.video_path,
            jobs,
            audio_track=self.audio_track,
            video_track=self.video_track,
            cancel_token=self._batch_cancel_token,
        )
        task.signals.finished.connect(self._on_batch_finished)
        self._set_active_background_task_description("Generando clips en lote")
        self.thread_pool.start(task)

    def cancel_batch_generation(self):
        if self._batch_cancel_token is not None:
            self._batch_cancel_token.request_cancel()
            self.batch_cancel_btn.setEnabled(False)
            self.statusBar().showMessage("Cancelando lote…")

    def _on_batch_finished(self, success: bool, message: str, completed_ids: list):
        job_count = len(self._batch_previous_status)
        completed_set = set(completed_ids)
        for seg in self.segments:
            if seg["id"] not in self._batch_previous_status:
                continue
            if seg["id"] in completed_set:
                self._mark_segment_generated(seg)
            else:
                self._restore_segment_status(seg)

        self._batch_previous_status = {}
        self._batch_cancel_token = None
        self._set_batch_ui_active(False)
        self._mark_project_modified()
        self._refresh_list()

        max_seq = 0
        for seg_id in completed_ids:
            try:
                max_seq = max(max_seq, self._export_sequence_number(seg_id))
            except ValueError:
                pass
        if max_seq:
            self._bump_series_manifest(max_seq)

        if success and not message:
            self.statusBar().showMessage(
                f"Lote completado: {len(completed_ids)} clip(s) generados."
            )
            QMessageBox.information(
                self, "Lote completado",
                f"Se generaron {len(completed_ids)} clip(s) en output_files/."
            )
        elif message and "Cancelado" in message:
            self.statusBar().showMessage(
                f"Lote cancelado. Completados: {len(completed_ids)} clip(s)."
            )
        else:
            detail = message[-800:] if message else "Error desconocido."
            self.statusBar().showMessage(
                f"Lote con errores. Completados: {len(completed_ids)} clip(s)."
            )
            QMessageBox.critical(
                self, "Error en lote",
                f"Completados: {len(completed_ids)} de {job_count}.\n\n{detail}"
            )
        self._set_active_background_task_description(None)

    # -- Generación de clips (FFmpeg) ----------------------------------------

    def generate_selected_clip(self):
        """Genera WebM + MP3 en disco. Distinto de previsualizar con mpv."""
        if self._batch_active:
            QMessageBox.information(
                self, "Lote en curso",
                "Espera a que termine o cancela el lote antes de generar un clip individual."
            )
            return
        seg = self._get_selected_segment()
        if seg is None or self.video_path is None:
            QMessageBox.warning(
                self, "Falta información",
                "Selecciona una línea y abre un vídeo primero."
            )
            return

        new_start, new_end = self.start_spin.value(), self.end_spin.value()
        if new_end <= new_start:
            QMessageBox.warning(self, "Tiempos inválidos", "End debe ser mayor que Start.")
            return

        seg["start"], seg["end"] = new_start, new_end
        window = self._prepare_segment_for_cut(seg)
        if window is None:
            QMessageBox.warning(
                self, "Ventana de corte inválida",
                "Con el padding actual la ventana de corte es demasiado corta o inválida.\n"
                "Reduce el padding o ajusta los tiempos."
            )
            return
        cut_start, cut_end = window

        self._maybe_repair_stale_manifest()
        series_name = self._effective_series_name()
        file_episode_label = self._file_episode_label()
        output_dir = self._output_dir()
        os.makedirs(output_dir, exist_ok=True)
        seq_num = self._export_sequence_number(seg["id"])
        webm_path, mp3_path, output_path = clip_output_paths(
            series_name, file_episode_label, seq_num, output_dir
        )

        if os.path.exists(webm_path) or os.path.exists(mp3_path):
            reply = QMessageBox.question(
                self,
                "Archivos existentes",
                f"Ya existen archivos para el clip {seq_num:04d}:\n"
                f"{os.path.basename(webm_path)}\n"
                "¿Regenerarlos con los tiempos actuales?",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if reply != QMessageBox.Yes:
                return

        seg["status"] = "cutting"
        self._refresh_list()
        self.statusBar().showMessage(
            f"Generando clip id={seg['id']} "
            f"({cut_start:.3f}–{cut_end:.3f}s con padding)…"
        )

        task = CutTask(
            seg["id"], self.video_path, cut_start, cut_end, output_path, media="both",
            audio_track=self.audio_track, video_track=self.video_track,
        )
        task.signals.finished.connect(self._on_cut_finished)
        self._set_active_background_task_description("Generando clip de vídeo/audio")
        self.thread_pool.start(task)

    def cut_selected_segment(self):
        """Compatibilidad — redirige a generate_selected_clip()."""
        self.generate_selected_clip()

    def _on_cut_finished(self, segment_id, success, message):
        for seg in self.segments:
            if seg["id"] == segment_id:
                if success:
                    self._mark_segment_generated(seg)
                    self._mark_project_modified()
                    series_name = self._effective_series_name()
                    file_episode_label = self._file_episode_label()
                    seq_num = self._export_sequence_number(seg["id"])
                    self._bump_series_manifest(seq_num)
                    clip_name = clip_video_filename(series_name, file_episode_label, seq_num)
                    self.statusBar().showMessage(
                        f"Clip id={segment_id} generado: {clip_name}"
                    )
                else:
                    seg["status"] = "preview" if seg.get("preview_start") else "pending"
                    QMessageBox.critical(self, "Error al generar clip", message[-800:])
                break
        self._refresh_list()
        self._set_active_background_task_description(None)

    # -- Exportar TSV ---------------------------------------------------------

    def _translation_cache_path(self, fallback_dir: str | None = None) -> str:
        if self._project_path:
            return os.path.join(
                os.path.dirname(self._project_path), "translations_cache.json"
            )
        if fallback_dir:
            return os.path.join(fallback_dir, "translations_cache.json")
        return os.path.join(".", "translations_cache.json")

    def _count_tsv_data_lines(self, path: str) -> int:
        if not os.path.isfile(path):
            return 0
        with open(path, encoding="utf-8") as f:
            lines = [line for line in f if line.strip()]
        if not lines:
            return 0
        first = lines[0]
        first_lower = first.lower()
        looks_like_header = (
            "english" in first_lower
            or "spanish" in first_lower
            or not (len(first) >= 5 and first[:4].isdigit() and first[4] == "\t")
        )
        if looks_like_header:
            return max(0, len(lines) - 1)
        return len(lines)

    def _should_skip_tsv_overwrite(self, tsv_path: str, new_row_count: int) -> str | None:
        existing = self._count_tsv_data_lines(tsv_path)
        if existing > 0 and new_row_count < existing:
            return (
                f"El TSV existente tiene más líneas ({existing}) que las que se "
                f"generarían ahora ({new_row_count}) — no se sobrescribió, "
                f"revisa manualmente"
            )
        return None

    def _build_tsv_rows(self) -> list[tuple]:
        """Filas TSV para clips exported/outdated: (seq_num, text, video, audio, episode, title, translation)."""
        series_name = self._effective_series_name()
        file_episode_label = self._file_episode_label()
        rows = []
        for seg in self.segments:
            if seg.get("status") not in ("exported", "outdated"):
                continue
            seq_num = self._export_sequence_number(seg["id"])
            stored_video = str(seg.get("video_path") or "")
            stored_audio = str(seg.get("audio_path") or "")
            if stored_video or stored_audio:
                video_filename = os.path.basename(stored_video)
                audio_filename = os.path.basename(stored_audio)
            else:
                video_filename = clip_video_filename(series_name, file_episode_label, seq_num)
                audio_filename = clip_audio_filename(series_name, file_episode_label, seq_num)
            rows.append((
                seq_num, seg["text"], video_filename, audio_filename,
                file_episode_label, self.episode_title, seg.get("translation", ""),
            ))
        return rows

    def _auto_export_tsv(
        self, background_translation: bool = True
    ) -> tuple[str | None, int, str | None]:
        """Escribe TSV junto al .anki-project.json.

        Devuelve (tsv_basename, nuevas_traducciones, aviso_traducción).
        Si hay textos pendientes y API key, lanza TranslationTask en background
        (salvo background_translation=False, p. ej. tras completar una traducción).
        """
        if not self._project_path:
            return None, 0, None
        tsv_rows = self._build_tsv_rows()
        if not tsv_rows:
            return None, 0, None

        basename = choose_tsv_basename(
            self._computed_tsv_basename(),
            self._locked_tsv_basename,
        )
        tsv_path = os.path.join(os.path.dirname(self._project_path), basename)

        translation_note: str | None = None
        provider = self._selected_translation_provider()
        pending_unique: list[str] = []

        if provider != "none":
            pending_texts = [
                seg["text"]
                for seg in self.segments
                if seg.get("status") in ("exported", "outdated")
                and not seg.get("translation")
            ]
            pending_unique = list(dict.fromkeys(pending_texts))

        translations: dict[str, str] = {}
        rows_for_write = []
        for row in tsv_rows:
            seq, text, vid, aud, ep, ep_title, seg_translation = row
            rows_for_write.append((seq, text, vid, aud, ep, ep_title))
            if seg_translation:
                translations[text] = seg_translation

        if provider != "none":
            cache = load_translation_cache(self._translation_cache_path())
            for _, text, *_ in rows_for_write:
                if not translations.get(text):
                    cached = lookup_cached_translation(cache, provider, text)
                    if cached:
                        translations[text] = cached

        skip_msg = self._should_skip_tsv_overwrite(tsv_path, len(rows_for_write))
        if skip_msg:
            self.statusBar().showMessage(skip_msg)
            return None, 0, translation_note

        write_anki_tsv(tsv_path, rows_for_write, translations)

        if (
            background_translation
            and provider != "none"
            and pending_unique
            and self._translation_api_key(provider)
        ):
            self._start_background_translation(
                provider, pending_unique, len(pending_unique)
            )
            translation_note = (
                f"Traduciendo {len(pending_unique)} clip(s) en segundo plano..."
            )
            self.statusBar().showMessage(translation_note)

        return basename, 0, translation_note

    def _translation_provider_label(self, provider: str) -> str:
        return {"deepl": "DeepL", "gemini": "Gemini"}.get(provider, provider)

    def _start_background_translation(
        self, provider: str, pending_unique: list[str], pending_count: int
    ) -> None:
        api_key = self._translation_api_key(provider)
        cache_path = self._translation_cache_path()
        self._translation_task_generation += 1
        task_generation = self._translation_task_generation
        project_path = self._project_path

        if self._translation_task is not None:
            self._release_translation_task(self._translation_task)

        task = TranslationTask(
            provider,
            pending_unique,
            api_key,
            cache_path,
            task_generation,
            project_path,
            pending_count,
        )
        self._translation_task = task
        task.signals.finished.connect(self._on_translation_task_finished)
        label = self._translation_provider_label(provider)
        self._set_active_background_task_description(f"Traduciendo texto con {label}")
        self.thread_pool.start(task)

    def _release_translation_task(self, task: TranslationTask) -> None:
        try:
            task.signals.finished.disconnect(self._on_translation_task_finished)
        except (RuntimeError, TypeError):
            pass
        if self._translation_task is task:
            self._translation_task = None

    @Slot(bool, dict, str)
    def _on_translation_task_finished(
        self,
        success: bool,
        translations: dict,
        error_message: str,
    ) -> None:
        try:
            task = self._translation_task
            if task is None:
                return
            task_generation = task.task_generation
            project_path = task.project_path
            pending_count = task.pending_count
            self._release_translation_task(task)

            if project_path != self._project_path:
                return
            if task_generation != self._translation_task_generation:
                return

            if not success:
                detail = error_message or "Error desconocido."
                detail = _append_gemini_rate_limit_hint(detail)
                self._show_persistent_status(
                    f"{pending_count} clip(s) sin traducir: {detail}"
                )
                return

            updated = False
            for seg in self.segments:
                if seg.get("status") in ("exported", "outdated"):
                    translation = translations.get(seg["text"], "")
                    if translation:
                        seg["translation"] = translation
                        updated = True
            if updated:
                self._mark_project_modified()

            self._auto_export_tsv(background_translation=False)

            if error_message:
                self._show_persistent_status(
                    "Traducción completada — TSV actualizado. Ya puedes revisarlo. "
                    f"{error_message}"
                )
            else:
                self._show_persistent_status(
                    "Traducción completada — TSV actualizado. Ya puedes revisarlo."
                )
        finally:
            self._set_active_background_task_description(None)

    def export_tsv(self):
        # Exportación manual: traducción síncrona (el usuario espera el resultado).
        if not self.segments:
            QMessageBox.information(self, "Nada que exportar", "No hay oraciones cargadas.")
            return

        exportable = [
            s for s in self.segments if s.get("status") in ("exported", "outdated")
        ]
        outdated = [s for s in self.segments if s["status"] == "outdated"]
        if outdated:
            QMessageBox.information(
                self,
                "Clips desactualizados",
                f"{len(outdated)} clip(s) están marcados [OUTDATED] "
                "(cambios de padding, pistas, etc.).\n\n"
                "Se incluirán en el TSV junto con los exportados; regenera los clips "
                "si necesitas archivos en disco alineados con la config actual."
            )
        if not exportable:
            QMessageBox.information(
                self, "Nada que exportar",
                "No hay clips generados (exported u outdated).\n"
                "Genera clips antes de exportar el TSV."
            )
            return

        path, _ = QFileDialog.getSaveFileName(self, "Exportar TSV", "", "TSV (*.tsv)")
        if not path:
            return

        tsv_rows = self._build_tsv_rows()
        rows_for_write = [row[:6] for row in tsv_rows]
        used_fallback_cache = self._project_path is None

        translations = {}
        provider = self._selected_translation_provider()
        if provider != "none":
            api_key = self._translation_api_key(provider)
            provider_label = self._translation_provider_label(provider)
            if not api_key:
                QMessageBox.warning(
                    self, "Falta la API key",
                    f"Marcaste traducir con {provider_label} pero no ingresaste una API key.\n"
                    "El TSV se exportará sin traducción."
                )
            else:
                cache_path = self._translation_cache_path(
                    fallback_dir=os.path.dirname(path)
                )
                all_texts = [row[1] for row in tsv_rows]
                try:
                    translations, failed = self._translate_texts_for_provider(
                        all_texts, cache_path
                    )
                    for seg in self.segments:
                        if seg.get("status") in ("exported", "outdated"):
                            seg["translation"] = translations.get(seg["text"], "")
                    self._mark_project_modified()
                    if failed:
                        QMessageBox.warning(
                            self,
                            "Traducción parcial",
                            _translation_failure_note(failed),
                        )
                except Exception as e:
                    QMessageBox.critical(
                        self,
                        "Error de traducción",
                        _append_gemini_rate_limit_hint(str(e)),
                    )

        skip_msg = self._should_skip_tsv_overwrite(path, len(rows_for_write))
        if skip_msg:
            self.statusBar().showMessage(skip_msg)
            QMessageBox.warning(self, "TSV no sobrescrito", skip_msg)
            return

        write_anki_tsv(path, rows_for_write, translations)
        success_msg = f"TSV guardado en:\n{path}"
        if used_fallback_cache and provider != "none" and translations:
            success_msg += (
                "\n\nLas traducciones se guardaron en la caché junto al TSV. "
                "Guarda el proyecto para que persistan correctamente en el directorio del proyecto."
            )
        QMessageBox.information(self, "Exportado", success_msg)


def main():
    configure_mpv_environment()
    _configure_qt_platform_for_mpv()
    app = QApplication(sys.argv)
    apply_theme(app)
    _ensure_mpv_numeric_locale()
    window = MainWindow()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()