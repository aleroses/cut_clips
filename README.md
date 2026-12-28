# cut_clips
A tool to cut video clips, translate subtitles, and generate TSV files ready for Anki import.

`cut_clips` is designed to streamline language learning through audiovisual content. The tool processes video episodes to:

- Extract video and/or audio clips from subtitles.
- Manually adjust timestamps and subtitle text before generating the clips.
- Automatically translate subtitles into the target language using DeepL or Gemini.
- Generate a `.tsv` file compatible with Anki imports.
- Maintain sequential clip numbering across multiple episodes.

This makes it possible to turn an entire video episode into Anki study material with just a few steps.

## Pendiente para Windows

La rama `linux` tiene cambios que todavía no están en la rama de Windows. La lista, con commits y archivos, está en [docs/PENDING_WINDOWS.md](docs/PENDING_WINDOWS.md).

## Key Features

- Precise video and audio clip cutting.
- `.srt` subtitle processing, including extraction from the video.
- GUI review of timings and sentence text, with mpv preview.
- Optional comparison against an external `.txt`, `.md`, or `.srt`.
- Optional local Whisper transcription when no external reference is loaded.
- Project save and reopen through `.anki-project.json`.
- Automatic subtitle translation using DeepL or Gemini.
- Anki-compatible TSV generation.
- Sequential clip numbering across episodes.
- Translation caching to avoid translating the same content repeatedly.

## Workflow

The usual path is the graphical editor. Open a video, load its subtitles, review each sentence, optionally compare the text, cut the clips, and export a TSV for Anki.

![Program flow from video to Anki TSV](docs/images/workflow-overview.svg)

Each sentence is reviewed on its own. Preview plays the interval and does not write files. **Generate clip** writes the `.webm` and `.mp3`.

![Review one sentence before cutting](docs/images/gui-review-flow.svg)

The sentence list comes from the video subtitles or an opened `.srt`. Comparison text is separate. An external file is used when one is loaded. Whisper runs only when no external `.txt`, `.md`, or `.srt` is loaded, and it does not replace the sentence list.

![How comparison text is chosen](docs/images/text-comparison.svg)

The CLI path remains available: inspect the media, extract or open an `.srt`, review a CSV, then cut with `cut_clips.py`.

## Requirements

You need the following:

- Python 3.10+ (3.12 on Pop!_OS / Ubuntu 24.04 is fine)
- FFmpeg and ffprobe
- Anki for importing the generated `.tsv` file

For the GUI (Debian / Ubuntu / Pop!_OS):

- `libmpv2` (or `libmpv1` on older releases) — embedded preview
- `libxcb-cursor0` — required by Qt 6.5+ for the `xcb` platform plugin (needed on Wayland/XWayland)

Optional translation:

- **GUI** — DeepL or Gemini, chosen in **Traducción (opcional)**. Translation starts when you save the project or export the TSV.
- **CLI** `cut_clips.py --translate` — DeepL (`DEEPL_API_KEY` or `--deepl-key`).
- **DeepL** (`deepl`) — `DEEPL_API_KEY` or key saved in the GUI
- **Gemini** (`google-genai`) — `GEMINI_API_KEY` or key saved in the GUI. Current AI Studio keys, including the `AQ.` format, are accepted. The key stays in the GUI, in `GEMINI_API_KEY`, or in `~/.config/anki_video_tool/gemini_key.txt`. It is not written to the project JSON or the repository. The model and API version live in `core/clip_engine.py` and can be overridden with `GEMINI_MODEL` and `GEMINI_API_VERSION`. The default is `gemini-flash-latest` on API `v1beta`.

## Installation (Debian / Ubuntu / Pop!_OS)

```bash
sudo apt update
sudo apt install -y python3 python3-pip python3-venv ffmpeg libmpv2 libxcb-cursor0

cd /path/to/cut_clips
python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt
```

`requirements.txt` installs `deepl`, `google-genai`, `PySide6`, and `python-mpv`.

Optional local transcription, only when no external reference text is loaded:

```bash
.venv/bin/python -m pip install -r requirements-whisper.txt
```

The GUI still starts if that package is missing.

> Prefer a virtual environment. Installing with system `pip … --break-system-packages` works but mixes project packages into the OS Python.

Quick GUI start after setup, from the project directory:

```bash
./run_gui.sh
# or: .venv/bin/python gui_app.py
```

On Pop!_OS a double-click opens `run_gui.sh` in an editor. From the project folder, `./run_gui.sh` opens the GUI. Dragging `run_gui.sh` onto a terminal does the same.

## Basic Structure

```bash
.
├── core/                  # Shared logic (parser, clip engine, naming)
├── media/                 # ffprobe analysis, subtitle extraction, optional Whisper
├── persistence/           # Project/episode/clip model (JSON save/load)
├── ui/                    # Dialogs, theme, icons, mpv embed
├── docs/                  # Current behavior, diagrams, and docs/TASKS.md
├── cut_clips.py           # CLI: CSV + video → clips + TSV
├── parse_srt_preview.py   # CLI: SRT → preview CSV
├── inspect_media.py       # CLI: analyze tracks, extract subtitles
├── gui_app.py             # GUI: edit timings, preview, cut clips
├── run_gui.sh             # Launch GUI with the project .venv
├── data/                  # Empty in git; optional place for videos
├── requirements.txt
├── requirements-whisper.txt
└── README.md
```

## Working folder

Put a series in `data/Serie/SxxExx/` and a movie in `data/Pelicula/`. The repository includes `data/` empty. Git ignores videos, subtitles, clips, projects, and the manifest added there, and keeps `data/.gitkeep` so the folder exists after a clone. Using `data/` is optional.

A series writes `series_manifest.json` in the parent of the episode, for example `data/Serie/`. If the episode folder is named `data`, or its parent is the project root, the file stays inside the episode folder. It is never written in the project root. A movie does not read or write that file, in any folder.

Keep the `.anki-project.json` in the same folder as the video, subtitles, and `output_files/`. Saving writes those paths relative to the JSON. Opening an older project relocates missing absolute paths to that folder. See [docs/portable-project-paths.md](docs/portable-project-paths.md).

The editor writes clips as `.webm` and `.mp3` in `output_files/`. Saving the project also writes the TSV and `translations_cache.json` next to the `.anki-project.json`. Clip numbers in a series continue from one episode to the next. A movie starts at `Line_0001` and does not use a season or episode label.

### Series example: Spawn

This is the layout of a series already in progress. `series_manifest.json` sits in the season folder and stores the last clip number. Each episode keeps its own video, project, TSV, and clips.

```text
data/Spawn_S01/
├── series_manifest.json
├── S01E04/
│   ├── Todd.McFarlanes.Spawn.S01E04.1080p.HMAX.WEB-DL.DD2.0.H.264-SLiGNOME.mkv
│   ├── Todd.McFarlanes.Spawn.S01E04.1080p.HMAX.WEB-DL.DD2.0.H.264-SLiGNOME.track2.srt
│   ├── S01E04_Dominoes.txt
│   ├── Todd_McFarlanes_Spawn_S01E04.anki-project.json
│   ├── translations_cache.json
│   ├── Todd_McFarlanes_Spawn_S01E04_Dominoes_anki.tsv
│   └── output_files/
│       ├── Todd_McFarlanes_Spawn_S01E04_Line_0547.webm
│       ├── Todd_McFarlanes_Spawn_S01E04_Line_0547.mp3
│       └── ...
└── S01E05/
    ├── Todd.McFarlanes.Spawn.S01E05.1080p.HMAX.WEB-DL.DD2.0.H.264-SLiGNOME.mkv
    ├── Todd.McFarlanes.Spawn.S01E05.1080p.HMAX.WEB-DL.DD2.0.H.264-SLiGNOME.track2.srt
    ├── Todd.McFarlanes.Spawn.S01E05.1080p.HMAX.WEB-DL.DD2.0.H.264-SLiGNOME.whisper.srt
    ├── Todd_McFarlanes_Spawn_S01E05.anki-project.json
    ├── Todd_McFarlanes_Spawn_S01E05_Souls in the Balance_anki.tsv
    └── output_files/
        ├── Todd_McFarlanes_Spawn_S01E05_Line_0709.webm
        ├── Todd_McFarlanes_Spawn_S01E05_Line_0709.mp3
        └── ...
```

`S01E04_Dominoes.txt` is an optional external reference. The `.track2.srt` file is the subtitle track extracted from the video. `{video}.whisper.srt` appears only after **Generate with Whisper**, and it is used for comparison. The `.anki-project.json` and TSV appear when the episode is saved. `translations_cache.json` appears beside the project when a translation is stored. The container title is inserted before `_anki.tsv` with its spaces kept, as in `Todd_McFarlanes_Spawn_S01E04_Dominoes_anki.tsv` and `Todd_McFarlanes_Spawn_S01E05_Souls in the Balance_anki.tsv`.

**Generate all pending** and **Cancel batch** are visible, but they are not working yet. Cut clips one at a time with **Generate clip**. The pending work is in [docs/TASKS.md](docs/TASKS.md).

### Movie or single MKV example

A movie, or any single `.mkv` without `SxxExx` in the name, lives in its own folder. There is no `series_manifest.json`, and the clip names have no episode label.

```text
data/Ratatouille/
├── Ratatouille.mkv
├── Ratatouille.track2.srt
├── Ratatouille.anki-project.json
├── translations_cache.json
├── Ratatouille_anki.tsv
└── output_files/
    ├── Ratatouille_Line_0001.webm
    ├── Ratatouille_Line_0001.mp3
    ├── Ratatouille_Line_0002.webm
    └── Ratatouille_Line_0002.mp3
```

If the movie file has a container title, the TSV becomes `Ratatouille_Title_anki.tsv`. Spaces in that title stay in the file name. The same layout works for any one-off video: one folder, one project, one `output_files/`, and one TSV.

The rest of the current documentation is in [docs/README.md](docs/README.md).

## 0. Inspect Media (recommended first step)

Before extracting subtitles manually, analyze the video file:

```bash
python3 inspect_media.py "episode.mkv" --language en
```

This lists video, audio, and subtitle tracks with absolute and relative indexes,
distinguishes text subtitles from image-based (PGS) tracks, and can extract SRT:

```bash
python3 inspect_media.py "episode.mkv" --extract-subtitle 2 -o S01E01.srt
```

Use the absolute stream index shown in the report (`abs=N`), not the relative audio index.

## Graphical editor (gui_app.py)

The PySide6 editor is the usual way to review subtitle timings, preview segments
with mpv (A–B loop), merge or delete lines, cut individual clips, and export TSV.
The diagrams in [Workflow](#workflow) show that path.

```bash
./run_gui.sh
# equivalent: .venv/bin/python gui_app.py
```

Use the project venv Python. Plain `python3 gui_app.py` fails with `No module named 'PySide6'` if packages were only installed in `.venv`.

On Pop!_OS, double-clicking the script opens the source. Run `./run_gui.sh` in the project directory, or drag `run_gui.sh` onto a terminal, and the interface opens.

Flow: **File → Open video** → review track dialog (ffprobe) →
**Open subtitle (.srt)** or **Extract subtitles from video** (with parser options) →
review times and text → optional comparison → **Generate clip** →
**Save project** or **Export TSV**.

In **Text and reference**, **Load external…** compares the selected line with a `.txt`, `.md`, or `.srt`. **Generate with Whisper** sits on the same row. It transcribes the selected audio track to `{video}.whisper.srt` and uses that text for comparison only when no external reference is loaded. Whisper does not replace the sentence list. Details are in [docs/04-gui.md](docs/04-gui.md).

Requires PySide6, python-mpv, libmpv, and `libxcb-cursor0`. Preview works without
cutting. Translation is optional: choose DeepL or Gemini, then save the project
or export the TSV. Cutting a clip does not translate it.

## 1. Extract Subtitles and Create the Preview File

Open a terminal in the directory containing the scripts and video file.

First, select the episode you want to process:

```bash
# Specify the episode
EPISODE="S01E01"

# Find the video file and store its name in a variable
VIDEO1=$(ls Todd.McFarlanes.Spawn.${EPISODE}*.mkv)

# Name of the preview CSV file
CSV1="${EPISODE}_preview.csv"

# Extract the subtitles from the corresponding track
# Prefer inspect_media.py to find the correct stream index:
#   python3 inspect_media.py "$VIDEO1" --extract-subtitle N -o "${EPISODE}.srt"
ffmpeg -i "$VIDEO1" -map 0:2 "${EPISODE}.srt"

# Create a CSV file for manually reviewing and correcting
# subtitle timestamps and text
python3 parse_srt_preview.py "${EPISODE}.srt" -o "$CSV1" --shift -0.4
```

The generated `.csv` file allows you to review the subtitles before creating the final clips.

If a subtitle starts or ends too early or too late, you can manually adjust its timestamps in this file.

## 2. Generate Video + Audio Clips

The CLI translates with DeepL. Configure the DeepL API key:

```bash
# DEEPL API
export DEEPL_API_KEY="Replace this with your API key"

# Generar clips (video + audio)
python3 cut_clips.py \
  --video "$VIDEO1" \
  --csv "$CSV1" \
  --series-name Todd_McFarlanes_Spawn_Anki_Video \
  --episode-label S01-Ep01 \
  --media both \
  --translate \
  --limit 5
```

Gemini translation is available in the GUI.

The `--limit 5` option is useful for testing the process with a small number of clips before processing the entire episode.

Once you have verified that the clips are generated correctly, increase the `--limit` value to continue processing the episode.

### Notes

- CLI `--translate` needs a valid DeepL API key. The GUI translates with DeepL or Gemini.
- To process more clips, increase the value of `--limit 5` or remove the limit according to the options supported by the program.
- It is recommended to test the process with a small number of clips before processing an entire episode.

☣️☢️ Important 🔥☠️

You must change the names of the files listed in the commands to be executed, depending on your specific situation.

## 3. Continue the Numbering from the Next Episode

After finishing an episode, you can retrieve the ID of the last generated clip:

```bash
# Get the ID of the last generated clip
tail -n1 Todd_McFarlanes_Spawn_Anki_Video_S01-Ep01_anki.tsv | cut -f1

# Get the ID of the last generated clip
LAST_ID=$(tail -n1 Todd_McFarlanes_Spawn_Anki_Video_S01-Ep01_anki.tsv | cut -f1)

# Calculate the next ID
NEXT_START=$((10#$LAST_ID + 1))
echo $NEXT_START
```

> **Note:** If this is the first episode you are processing, `--start-index` is not required.

## 4. Process the Next Episode

For example, to process episode `S01E02`:

```bash
# Specify the episode
EPISODE="S01E02"

# Find the video file
VIDEO2=$(ls Todd.McFarlanes.Spawn.${EPISODE}*.mkv)

# Name of the preview CSV file
CSV2="${EPISODE}_preview.csv"

# Extract the subtitles
ffmpeg -i "$VIDEO2" -map 0:2 "${EPISODE}.srt"

# Create the CSV for manually reviewing and correcting
# subtitle timestamps and text
python3 parse_srt_preview.py "${EPISODE}.srt" -o "$CSV2" --shift -0.4
```

Then generate the clips:

```bash
# DEEPL API para traducir texto (CLI --translate)
export DEEPL_API_KEY="Replace this with your API key"

# Generar clips (video + audio)
python3 cut_clips.py \
  --video "$VIDEO2" \
  --csv "$CSV2" \
  --series-name Todd_McFarlanes_Spawn_Anki_Video \
  --episode-label S01-Ep02 \
  --start-index $NEXT_START \
  --media both \
  --translate \
  --limit 5
```

The `--start-index` option allows the clip numbering to continue from the previous episode.

## 5. Generate Audio Only

If you only need audio files, use `--media audio`:

```bash
python3 cut_clips.py \
  --video "Todd.McFarlanes.Spawn.S01E01.1080p.HMAX.WEB-DL.DD2.0.H.264-SLiGNOME.mkv" \
  --csv S01E01_preview.csv \
  --series-name Todd_McFarlanes_Spawn_Anki_Video \
  --episode-label S01-Ep01 \
  --media audio
```

## 6. Fixing an Incorrectly Generated Clip

If a clip was not generated correctly:

1. Delete the corresponding clip from the `output_files` directory.
2. Open the `.csv` file.
3. Manually correct the timestamps or subtitle text.
4. Run the generation command again.

There is no need to regenerate clips that are already correct.

## Project Structure After Processing

The editor layout is in [Working folder](#working-folder): a Spawn series under `data/Spawn_S01/`, and a movie or single `.mkv` under its own folder.

The command-line path still writes next to the files you pass it. Those clip names keep the older `S01-Ep01` label:

```text
output_files/
├── Todd_McFarlanes_Spawn_Anki_Video_S01-Ep01_Line_0001.webm
├── Todd_McFarlanes_Spawn_Anki_Video_S01-Ep01_Line_0001.mp3
└── ...
S01E01.srt
S01E01_preview.csv
Todd_McFarlanes_Spawn_Anki_Video_S01-Ep01_anki.tsv
```

## CLI workflow

The diagrams in [Workflow](#workflow) describe the editor. The command-line path is:

```text
Video (.mkv)
     │
     ▼
Subtitles (.srt)
     │
     ▼
Preview and manual correction
     │
     ▼
CSV (.csv)
     │
     ▼
Clip generation
     │
     ├──► Video (.webm)
     └──► Audio (.mp3)
     │
     ▼
TSV for Anki
```

CLI `--translate` uses DeepL. The GUI can translate with DeepL or Gemini when the project is saved or the TSV is exported. The generated TSV contains the information required to import the clips and text into Anki.