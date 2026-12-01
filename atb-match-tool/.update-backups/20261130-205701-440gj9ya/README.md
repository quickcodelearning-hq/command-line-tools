# atb-match

Local waveform matching for At The Books. Original media is never renamed,
trimmed, synchronized, or deleted. No AI services or paid APIs are used.

## Commands

- `atb-match help`: show command usage; use `atb-match scan --help` for scan options.
- `atb-match doctor`: check FFmpeg, ffprobe, Python, NumPy and SciPy locally.
- `atb-match scan --video-dir "VIDEO FOLDER" --audio-dir "AUDIO FOLDER" --output-dir "DESTINATION/MatchedFiles"`: analyze recursively and produce JSON, CSV and text reports. Does not copy media.
- Add `--limit 1` to validate one video against every audio candidate first. This writes `sample-analysis.json` rather than `analysis.json`.
- `atb-match copy --report "/path/to/MatchedFiles/analysis.json"`: copy confirmed full and partial matches; checksum-verify every copy. Uncertain files are not copied.
- Add `--keep-cache` to scan to retain reusable decoded audio. Otherwise it is cleaned after scanning.

## Installation

Requires macOS, Python 3.11+ and FFmpeg/ffprobe on PATH. Install FFmpeg separately
if doctor reports it missing. The project-specific environment keeps dependencies
out of system Python.

Place this directory beside `atb-tools` in
`~/Documents/code/command-line-tools/atb-match-tool`, then run:

```sh
./setup.sh
./install.sh
atb-match doctor
mycommands atb
```

Installer creates `~/.local/bin/atb-match`, refuses unrelated existing paths,
and is safe to repeat. Your existing shell already puts that directory on PATH.
`mycommands` automatically reads this folder's `## Commands` section, including
when filtering with `mycommands atb`; no change to its existing guide is needed.
Do not move a virtual environment: recreate it using setup.sh at the final path.
`ATB_MATCH_PYTHON` can select a different compatible Python environment.

## Matching and interpretation

Timestamps prioritize candidates only. Every candidate is checked, so camera clock
errors cannot exclude matches. Audio is decoded to mono at 2 kHz and filtered to
150–850 Hz. Six windows distributed over the video are independently searched
across each external recording using normalized, mean-centered FFT correlation.
At least three sections must exceed the threshold (default 0.30), agree within
150 ms on offset, and span at least two window lengths. A second verified candidate
within 0.08 correlation makes the result uncertain. Scores are not probabilities.
Thresholds are configurable and should be checked with representative recordings.

Offset convention: `audio_time = video_time + offset_seconds`.
Positive means the external audio started before the video. Coverage is the
geometrical overlap inferred from that offset, not proof every sample is present.
Partial matches are explicitly labeled and are included by copy.

Short clips, silence, music, repetitive sounds, severe microphone differences,
clock drift, and weak camera audio may remain uncertain or unmatched. This is a
conservative correlation matcher, not a trained audio fingerprinting service.
Each input is required to contain at least one second; in practice agreement
across several speech sections needs substantially more. Very short overlaps
may be missed. Unmatched does not mean safe to delete.

## Output and safety

JSON retains all candidate evidence, section scores, source size/mtime snapshots,
match relationships, planned destinations and copy verification. CSV and text
summarize all scanned files. A sample scan contains all audio but only the selected
videos; its unmatched-audio results are not a full inventory conclusion.

Videos go under `episodes/<source-parent-hash>/<original episode folder>/`.
The extra hash separates different source folders with identical episode names.
Video copies use `<episode>_M001_VIDEO.<ext>`. Each shared audio source is copied
once under `shared-audio/<source-path-hash>_AUDIO.<ext>`. Each video's JSON match
records its match ID and audio destination; multiple videos can reference it.
All original names and paths remain in reports, including trailing spaces.

A scan refuses to overwrite an existing same-name analysis; choose another output
directory for a new scan. Copy checks every input's size and modification time
before starting. During copying it calculates SHA-256, verifies a temporary copy,
and publishes without replacing an existing destination. Identical existing files
are reverified; different files are refused. Source change detection uses metadata,
not a scan-time content hash. Keep the report and media together and do not edit
JSON destinations manually. Copy errors are recorded and can be retried safely.

Use separate output directories for sample validation and production. Review
matches and play the media before manually removing originals. There is no delete
command. Analysis caches contain audio only; no video is re-encoded.

Exit codes: 0 completed, 2 usage/setup/input failure, 3 analysis uncertainty/errors
or copy failures. Unmatched files alone are normal results and do not cause code 3.

## Tests

```sh
.venv/bin/python -m unittest discover -s . -v
```

## Prepared installation from the ChatGPT project folder

Run `install-to-tools.sh` from this directory to copy source files (excluding the
virtual environment) into your existing command-line-tools repository, recreate
the environment there, install the command symlink and run doctor. It refuses an
existing destination directory rather than replacing anything. If setup fails
after copying, run setup.sh and install.sh inside the destination to resume.

## Example sample validation

```sh
atb-match scan \
  --video-dir "/Users/kennethlowrey/Documents/At The Books/RawFiles/101EEP36" \
  --audio-dir "/Users/kennethlowrey/Documents/At The Books/RawFiles" \
  --output-dir "$HOME/Documents/At The Books/MatchValidation/MatchedFiles" \
  --limit 1
```

For a production scan use the complete video source directory, a new output
directory, and omit `--limit`. Review its analysis.txt before using the copy command.
