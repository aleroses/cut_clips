"""Portable project paths across machines and user folders."""

import json
import os

from persistence.models import Clip, ClipStatus, Episode, Project
from persistence.project_paths import resolve_stored_path, to_portable_path
from persistence.store import load_project, save_project


def test_relative_path_joins_the_json_folder(tmp_path):
    resolved = resolve_stored_path("episode.mkv", str(tmp_path))
    assert resolved == os.path.join(tmp_path, "episode.mkv")


def test_existing_absolute_path_is_kept(tmp_path):
    video = tmp_path / "episode.mkv"
    video.write_bytes(b"video")
    resolved = resolve_stored_path(str(video), str(tmp_path / "other"))
    assert resolved == os.path.abspath(video)


def test_missing_absolute_path_uses_the_same_name_beside_the_json(tmp_path):
    video = tmp_path / "episode.mkv"
    video.write_bytes(b"video")
    stored = "/home/ale/Documents/projects/anki_video_tool/data/Spawn_S01/S01E04/episode.mkv"
    resolved = resolve_stored_path(stored, str(tmp_path))
    assert resolved == os.path.abspath(video)


def test_missing_clip_path_keeps_the_output_files_folder(tmp_path):
    output_dir = tmp_path / "output_files"
    output_dir.mkdir()
    clip = output_dir / "Line_0001.webm"
    clip.write_bytes(b"clip")
    stored = (
        "/home/ale/Documents/projects/anki_video_tool/data/Spawn_S01/"
        "S01E04/output_files/Line_0001.webm"
    )
    resolved = resolve_stored_path(stored, str(tmp_path))
    assert resolved == os.path.abspath(clip)


def test_windows_path_relocates_on_this_machine(tmp_path):
    video = tmp_path / "episode.mkv"
    video.write_bytes(b"video")
    stored = r"C:\Users\ale\anki_video_tool\data\Spawn_S01\S01E04\episode.mkv"
    resolved = resolve_stored_path(stored, str(tmp_path))
    assert resolved == os.path.abspath(video)


def test_save_writes_relative_paths_and_load_restores_local_absolutes(tmp_path):
    video = tmp_path / "episode.mkv"
    subtitle = tmp_path / "episode.srt"
    output_dir = tmp_path / "output_files"
    output_dir.mkdir()
    clip_video = output_dir / "Line_0001.webm"
    clip_audio = output_dir / "Line_0001.mp3"
    video.write_bytes(b"video")
    subtitle.write_text("1\n", encoding="utf-8")
    clip_video.write_bytes(b"webm")
    clip_audio.write_bytes(b"mp3")

    project = Project(
        series_name="Spawn",
        root_dir=str(tmp_path),
        episodes=[
            Episode(
                video_path=str(video),
                subtitle_path=str(subtitle),
                output_dir=str(output_dir),
                clips=[
                    Clip(
                        id=1,
                        internal_index=0,
                        status=ClipStatus.GENERATED,
                        video_path=str(clip_video),
                        audio_path=str(clip_audio),
                        generation_fingerprint={"video_path": str(video), "start": 1.0},
                    )
                ],
                media_info={
                    "gui_reference_map": {
                        "reference_path": str(tmp_path / "reference.txt"),
                    }
                },
            )
        ],
    )
    (tmp_path / "reference.txt").write_text("ref", encoding="utf-8")

    path = tmp_path / "episode.anki-project.json"
    save_project(project, str(path))

    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["root_dir"] == "."
    assert raw["episodes"][0]["video_path"] == "episode.mkv"
    assert raw["episodes"][0]["subtitle_path"] == "episode.srt"
    assert raw["episodes"][0]["output_dir"] == "output_files"
    assert raw["episodes"][0]["clips"][0]["video_path"] == "output_files/Line_0001.webm"
    assert raw["episodes"][0]["clips"][0]["generation_fingerprint"]["video_path"] == (
        "episode.mkv"
    )
    assert raw["episodes"][0]["media_info"]["gui_reference_map"]["reference_path"] == (
        "reference.txt"
    )
    assert project.episodes[0].video_path == str(video)

    loaded = load_project(str(path))
    episode = loaded.episodes[0]
    assert loaded.root_dir == os.path.abspath(tmp_path)
    assert episode.video_path == os.path.abspath(video)
    assert episode.subtitle_path == os.path.abspath(subtitle)
    assert episode.clips[0].video_path == os.path.abspath(clip_video)
    assert episode.clips[0].generation_fingerprint["video_path"] == os.path.abspath(video)
    assert episode.media_info["gui_reference_map"]["reference_path"] == os.path.abspath(
        tmp_path / "reference.txt"
    )


def test_legacy_absolute_project_opens_beside_copied_media(tmp_path):
    video = tmp_path / "episode.mkv"
    video.write_bytes(b"video")
    path = tmp_path / "episode.anki-project.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "series_name": "Spawn",
                "root_dir": "/home/ale/Documents/projects/anki_video_tool/data/Spawn_S01/S01E04",
                "last_clip_id": 0,
                "episodes": [
                    {
                        "video_path": (
                            "/home/ale/Documents/projects/anki_video_tool/"
                            "data/Spawn_S01/S01E04/episode.mkv"
                        ),
                        "subtitle_path": "",
                        "output_dir": (
                            "/home/ale/Documents/projects/anki_video_tool/"
                            "data/Spawn_S01/S01E04/output_files"
                        ),
                        "clips": [
                            {
                                "id": 1,
                                "status": "generated",
                                "generation_fingerprint": {
                                    "video_path": (
                                        "/home/ale/Documents/projects/anki_video_tool/"
                                        "data/Spawn_S01/S01E04/episode.mkv"
                                    )
                                },
                            }
                        ],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    loaded = load_project(str(path))
    assert loaded.root_dir == os.path.abspath(tmp_path)
    assert loaded.episodes[0].video_path == os.path.abspath(video)
    assert loaded.episodes[0].output_dir == os.path.abspath(tmp_path / "output_files")
    assert loaded.episodes[0].clips[0].generation_fingerprint["video_path"] == (
        os.path.abspath(video)
    )
    assert path.read_text(encoding="utf-8").count("/home/ale") == 4


def test_path_outside_the_project_folder_stays_absolute(tmp_path):
    outside = to_portable_path("/tmp/video.mkv", str(tmp_path))
    assert outside == os.path.abspath("/tmp/video.mkv").replace(os.sep, "/")
