"""Whisper SRT writing and cancellation, without downloading a model."""

import os

from media.probe import find_sidecar_subtitle
from media.whisper_transcribe import (
    WHISPER_REFERENCE_SOURCE,
    TranscriptionCancelled,
    TranscriptionError,
    WhisperUnavailable,
    external_reference_blocks_whisper,
    format_srt_timestamp,
    render_srt,
    transcribe_media_to_srt,
    whisper_srt_path,
)


def test_timestamp_uses_srt_comma():
    assert format_srt_timestamp(0) == "00:00:00,000"
    assert format_srt_timestamp(3661.5) == "01:01:01,500"


def test_render_srt_skips_empty_segments():
    body = render_srt([
        (1.0, 2.0, "  Hola   mundo "),
        (2.0, 3.0, "   "),
        (3.0, 4.5, "Adiós"),
    ])
    assert body == (
        "1\n"
        "00:00:01,000 --> 00:00:02,000\n"
        "Hola mundo\n"
        "\n"
        "2\n"
        "00:00:03,000 --> 00:00:04,500\n"
        "Adiós\n"
    )


def test_whisper_path_is_not_a_normal_sidecar(tmp_path):
    video = tmp_path / "episode.mkv"
    video.write_bytes(b"video")
    whisper_path = whisper_srt_path(str(video))
    assert whisper_path.endswith("episode.whisper.srt")
    with open(whisper_path, "w", encoding="utf-8") as handle:
        handle.write("1\n00:00:00,000 --> 00:00:01,000\nHola\n")
    assert find_sidecar_subtitle(str(video)) is None


def test_external_reference_blocks_whisper_but_whisper_source_does_not():
    assert external_reference_blocks_whisper(None) is False
    assert external_reference_blocks_whisper({"reference_cues": []}) is True
    assert external_reference_blocks_whisper({
        "reference_source": WHISPER_REFERENCE_SOURCE,
        "reference_cues": [],
    }) is False


def test_transcribe_writes_utf8_srt_from_fake_segments(tmp_path):
    media = tmp_path / "episode.mkv"
    media.write_bytes(b"video")
    output = tmp_path / "episode.whisper.srt"

    def fake_segments(_audio_path, language):
        assert language == "en"
        return [
            {"start": 0.0, "end": 1.25, "text": "If you'll take a look"},
            {"start": 1.25, "end": 2.0, "text": "at line 26"},
        ]

    written = transcribe_media_to_srt(
        str(media),
        str(output),
        segment_source=fake_segments,
    )

    assert written == str(output)
    text = output.read_text(encoding="utf-8")
    assert "If you'll take a look" in text
    assert "00:00:00,000 --> 00:00:01,250" in text
    assert not (tmp_path / "episode.whisper.srt.partial").exists()


def test_cancel_does_not_replace_existing_srt(tmp_path):
    media = tmp_path / "episode.mkv"
    media.write_bytes(b"video")
    output = tmp_path / "episode.whisper.srt"
    output.write_text("previous\n", encoding="utf-8")
    seen = {"count": 0}

    def fake_segments(_audio_path, _language):
        yield {"start": 0.0, "end": 1.0, "text": "uno"}
        yield {"start": 1.0, "end": 2.0, "text": "dos"}

    def should_cancel():
        seen["count"] += 1
        return seen["count"] > 2

    try:
        transcribe_media_to_srt(
            str(media),
            str(output),
            segment_source=fake_segments,
            should_cancel=should_cancel,
        )
    except TranscriptionCancelled:
        pass
    else:
        raise AssertionError("expected cancellation")

    assert output.read_text(encoding="utf-8") == "previous\n"
    assert not os.path.exists(str(output) + ".partial")


def test_empty_transcript_is_an_error(tmp_path):
    media = tmp_path / "episode.mkv"
    media.write_bytes(b"video")
    output = tmp_path / "episode.whisper.srt"

    def fake_segments(_audio_path, _language):
        return [{"start": 0.0, "end": 1.0, "text": "   "}]

    try:
        transcribe_media_to_srt(
            str(media),
            str(output),
            segment_source=fake_segments,
        )
    except TranscriptionError:
        pass
    else:
        raise AssertionError("expected empty transcript error")

    assert not output.exists()


def test_transcribe_asks_whisper_to_keep_video_timestamps(monkeypatch, tmp_path):
    media = tmp_path / "episode.wav"
    media.write_bytes(b"wav")
    seen = {}

    class FakeSegment:
        start = 46.83
        end = 51.43
        text = "Or do you think he's some naked red guy"

    class FakeModel:
        def __init__(self, *_args, **_kwargs):
            pass

        def transcribe(self, audio_path, language=None, vad_filter=False):
            seen["audio_path"] = audio_path
            seen["language"] = language
            seen["vad_filter"] = vad_filter
            return [FakeSegment()], None

    fake_module = type("faster_whisper", (), {"WhisperModel": FakeModel})
    monkeypatch.setitem(__import__("sys").modules, "faster_whisper", fake_module)
    monkeypatch.setattr("media.whisper_transcribe.whisper_available", lambda: True)
    monkeypatch.setattr(
        "media.whisper_transcribe._extract_mono_wav",
        lambda media_path, _audio_track: media_path,
    )

    output = tmp_path / "episode.whisper.srt"
    transcribe_media_to_srt(
        str(media),
        str(output),
        language="en",
    )

    assert seen["vad_filter"] is True
    assert seen["language"] == "en"
    body = output.read_text(encoding="utf-8")
    assert "00:00:46,830 --> 00:00:51,430" in body
    assert "naked red guy" in body


def test_missing_package_raises_install_hint(monkeypatch, tmp_path):
    media = tmp_path / "clip.wav"
    media.write_bytes(b"wav")

    monkeypatch.setattr(
        "media.whisper_transcribe.whisper_available",
        lambda: False,
    )

    try:
        transcribe_media_to_srt(str(media), str(tmp_path / "clip.whisper.srt"))
    except WhisperUnavailable as exc:
        assert "requirements-whisper.txt" in str(exc)
    else:
        raise AssertionError("expected missing package error")
