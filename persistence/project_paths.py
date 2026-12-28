"""Resolve and store project media paths so a JSON can move between machines."""

from __future__ import annotations

import os
from typing import Any

from persistence.models import Project


def is_stored_absolute(path: str) -> bool:
    """True for POSIX, Windows drive, and UNC paths, on any host OS."""
    if not path:
        return False
    if path.startswith("/") or path.startswith("\\"):
        return True
    return len(path) >= 2 and path[1] == ":"


def _stored_parts(path: str) -> list[str]:
    parts = [part for part in path.replace("\\", "/").split("/") if part and part != "."]
    if parts and len(parts[0]) == 2 and parts[0][1] == ":":
        return parts[1:]
    return parts


def _exists(path: str, *, directory: bool) -> bool:
    if directory:
        return os.path.isdir(path)
    return os.path.exists(path)


def resolve_stored_path(
    stored: str,
    project_dir: str,
    *,
    directory: bool = False,
) -> str:
    """Return a local path for a value stored in the project JSON.

    Relative paths are joined to the JSON folder. An absolute path is kept
    when it still exists on this machine. A missing absolute path is matched
    by its trailing folders and file name under the JSON folder.
    """
    if not stored:
        return stored

    project_dir = os.path.abspath(project_dir)

    if not is_stored_absolute(stored):
        relative = stored.replace("\\", os.sep)
        return os.path.normpath(os.path.join(project_dir, relative))

    if _exists(stored, directory=directory):
        return os.path.abspath(stored)

    parts = _stored_parts(stored)
    for index in range(len(parts)):
        candidate = os.path.join(project_dir, *parts[index:])
        if _exists(candidate, directory=directory):
            return os.path.abspath(candidate)

    if directory:
        if parts and parts[-1] == os.path.basename(project_dir):
            return project_dir
        if parts:
            return os.path.abspath(os.path.join(project_dir, parts[-1]))
        return project_dir

    if "output_files" in parts:
        start = len(parts) - 1 - parts[::-1].index("output_files")
        return os.path.abspath(os.path.join(project_dir, *parts[start:]))
    if parts:
        return os.path.abspath(os.path.join(project_dir, parts[-1]))
    return stored


def to_portable_path(path: str, project_dir: str) -> str:
    """Store a path relative to the JSON folder when the file lives there."""
    if not path:
        return path

    project_dir = os.path.abspath(project_dir)
    if not is_stored_absolute(path):
        return path.replace("\\", "/")

    if os.name != "nt" and (path.startswith("\\") or (len(path) >= 2 and path[1] == ":")):
        return path.replace("\\", "/")

    absolute = os.path.abspath(path)
    try:
        relative = os.path.relpath(absolute, project_dir)
    except ValueError:
        return absolute.replace(os.sep, "/")

    if relative == ".":
        return "."
    if relative.startswith(".."):
        return absolute.replace(os.sep, "/")
    return relative.replace(os.sep, "/")


def _resolve_fingerprint_path(fingerprint: dict[str, Any], project_dir: str) -> None:
    stored = fingerprint.get("video_path")
    if isinstance(stored, str) and stored:
        fingerprint["video_path"] = resolve_stored_path(stored, project_dir)


def _portable_fingerprint_path(fingerprint: dict[str, Any], project_dir: str) -> None:
    stored = fingerprint.get("video_path")
    if isinstance(stored, str) and stored:
        fingerprint["video_path"] = to_portable_path(stored, project_dir)


def _resolve_reference_path(media_info: dict[str, Any], project_dir: str) -> None:
    alignment = media_info.get("gui_reference_map")
    if not isinstance(alignment, dict):
        return
    stored = alignment.get("reference_path")
    if isinstance(stored, str) and stored:
        alignment["reference_path"] = resolve_stored_path(stored, project_dir)


def _portable_reference_path(media_info: dict[str, Any], project_dir: str) -> None:
    alignment = media_info.get("gui_reference_map")
    if not isinstance(alignment, dict):
        return
    stored = alignment.get("reference_path")
    if isinstance(stored, str) and stored:
        alignment["reference_path"] = to_portable_path(stored, project_dir)


def resolve_project_paths(project: Project, project_path: str) -> None:
    """Rewrite loaded paths to this machine, using the JSON folder as anchor."""
    project_dir = os.path.dirname(os.path.abspath(project_path)) or os.path.abspath(".")
    root_dir = resolve_stored_path(
        project.root_dir or ".",
        project_dir,
        directory=True,
    )
    project.root_dir = root_dir if os.path.isdir(root_dir) else project_dir
    for episode in project.episodes:
        episode.video_path = resolve_stored_path(episode.video_path, project_dir)
        episode.subtitle_path = resolve_stored_path(episode.subtitle_path, project_dir)
        episode.output_dir = resolve_stored_path(
            episode.output_dir,
            project_dir,
            directory=True,
        )
        if episode.translation.cache_path:
            episode.translation.cache_path = resolve_stored_path(
                episode.translation.cache_path,
                project_dir,
            )
        _resolve_reference_path(episode.media_info, project_dir)
        for clip in episode.clips:
            clip.video_path = resolve_stored_path(clip.video_path, project_dir)
            clip.audio_path = resolve_stored_path(clip.audio_path, project_dir)
            if clip.generation_fingerprint:
                clip.generation_fingerprint = dict(clip.generation_fingerprint)
                _resolve_fingerprint_path(clip.generation_fingerprint, project_dir)


def portable_project_dict(data: dict[str, Any], project_dir: str) -> dict[str, Any]:
    """Return a JSON-ready copy whose paths are relative to the JSON folder."""
    portable = dict(data)
    portable["root_dir"] = to_portable_path(str(data.get("root_dir", ".")), project_dir)
    episodes = []
    for episode in data.get("episodes", []):
        item = dict(episode)
        item["video_path"] = to_portable_path(str(episode.get("video_path", "")), project_dir)
        item["subtitle_path"] = to_portable_path(
            str(episode.get("subtitle_path", "")),
            project_dir,
        )
        item["output_dir"] = to_portable_path(
            str(episode.get("output_dir", "output_files")),
            project_dir,
        )
        translation = dict(episode.get("translation") or {})
        cache_path = str(translation.get("cache_path", ""))
        if cache_path:
            translation["cache_path"] = to_portable_path(cache_path, project_dir)
        item["translation"] = translation
        media_info = dict(episode.get("media_info") or {})
        alignment = media_info.get("gui_reference_map")
        if isinstance(alignment, dict):
            alignment = dict(alignment)
            media_info["gui_reference_map"] = alignment
            _portable_reference_path(media_info, project_dir)
        item["media_info"] = media_info
        clips = []
        for clip in episode.get("clips", []):
            clip_item = dict(clip)
            clip_item["video_path"] = to_portable_path(
                str(clip.get("video_path", "")),
                project_dir,
            )
            clip_item["audio_path"] = to_portable_path(
                str(clip.get("audio_path", "")),
                project_dir,
            )
            fingerprint = dict(clip.get("generation_fingerprint") or {})
            if fingerprint:
                _portable_fingerprint_path(fingerprint, project_dir)
                clip_item["generation_fingerprint"] = fingerprint
            clips.append(clip_item)
        item["clips"] = clips
        episodes.append(item)
    portable["episodes"] = episodes
    return portable
