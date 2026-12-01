# atb-match

Match camera videos to external audio locally using FFmpeg, Python, NumPy and
SciPy. Matched media goes directly into the original episode folder name under
MatchedFiles. Each pair shares an M1, M2, etc. prefix. Source media is untouched.

## Commands

- Everyday workflow: `cd "/path/to/raw files"`, then **`atb-match`**. With no arguments it discovers video/audio recursively, matches, copies confirmed full/partial pairs, verifies checksums, and writes reports under `./MatchedFiles`.
- If MatchedFiles already exists (directory, file, or symlink), it stops immediately: “No mas. MatchedFiles already exists. Rename or remove it before running again.” It never replaces or cleans it automatically.

- `atb-match help`: usage and available commands.
- `atb-match doctor`: check local dependencies.
- From a raw files directory: `atb-match scan --video-dir . --audio-dir . --output-dir ./MatchedFiles` analyzes recursively and writes JSON, CSV and text reports, without copying media.
- `atb-match copy --report ./MatchedFiles/analysis.json --preview`: show the proposed layout and readable report without changing any files.
- `atb-match copy --report ./MatchedFiles/analysis.json`: copy matched video/audio pairs into `MatchedFiles/<original episode name>/`, using `M1_<original filename>`, `M2_<original filename>`, etc. Verify all copies with SHA-256.
- The same copy command accepts an existing version 1 analysis.json. No waveform matching rerun is needed. Old episodes/hash folders and shared-audio copies are retained for later manual cleanup.
- `atb-match scan --help` and `atb-match copy --help`: detailed options.

## One-command workflow and recovery

```sh
cd "/path/to/raw files"
atb-match
```

The current folder is both the video and external audio search root. Dependencies
and presence of both kinds of media are checked before creating MatchedFiles.
The directory is reserved exclusively; concurrent runs cannot share the output.
Existing MatchedFiles is rejected before dependency checks, scanning or decoding.

Uncertain or unmatched media is not copied. Other confirmed pairs still copy,
including partial matches. Input/analysis issues and copy failures are included in
the summary. Sources remain untouched. The default threshold and waveform matcher
are the same as for explicit scan. Missing embedded timestamps use file times.

If interrupted or failed after creating output, the directory, reports and verified
copies are retained. An interrupted scan is marked incomplete and copy refuses it.
The command prints recovery guidance; it does not restart or remove output.

For a completed scan with interrupted/failed copying, inspect and resume:

```sh
open ./MatchedFiles/analysis.txt
atb-match copy --report ./MatchedFiles/analysis.json
```

If scanning itself did not complete, keep the old output and explicitly scan into
a different directory, then copy from that report:

```sh
atb-match scan --video-dir . --audio-dir . --output-dir ./MatchedFiles-retry
atb-match copy --report ./MatchedFiles-retry/analysis.json
```

Default exit codes: 0 completed successfully (unmatched files may remain);
2 existing output, missing prerequisites, fatal scan/preflight failure;
3 completed with uncertain matches, input errors or copy failures; 130 interrupted.
Confirmed pairs are still copied when scanning completes with code 3.
A full run can take time; progress is printed during inspection, matching and copying.

## Finder layout

```text
MatchedFiles/
  analysis.json
  analysis.csv
  analysis.txt
  121CST01/
    M1_MVI_6849.MP4
    M1_261118-211846.WAV
  122CST02/
    M1_MVI_6850.MP4
    M1_261118-214907.WAV
    M2_MVI_6851.MP4
    M2_261118-215144.WAV
```

Numbering restarts in every episode. Pairs are sorted deterministically by the
original video filename (lexical order). Filenames retain their original stems
and extensions. Spaces and trailing spaces in source directory names are preserved.
Episode name collisions, including case/Unicode aliases on macOS, are reported
instead of being silently merged or given opaque names.

Every matched video gets a complete external audio copy next to it. If the same
WAV matches several clips, it is copied once per pair, with that pair's token.
This deliberately uses more space to keep editing simple. Media is not trimmed,
merged, synchronized or re-encoded. In Final Cut, synchronize each pair separately.

## Existing analysis and previous output

Use your current analysis.json; do not scan again to change the layout:

```sh
atb-match copy --report "/Users/kennethlowrey/Documents/At The Books/A Christmas Carol/Rawfiles/MatchedFiles/analysis.json" --preview
atb-match copy --report "/Users/kennethlowrey/Documents/At The Books/A Christmas Carol/Rawfiles/MatchedFiles/analysis.json"
```

Preview reads only; it does not save the upgraded report or create folders. Copy
upgrades the report to version 2, retains matching evidence, and writes the new
layout. Original source files must still exist and match the scan's size and
modification-time snapshots. After an earlier verified copy, SHA-256 baselines
also detect changed source content. Reports stay directly inside MatchedFiles.

Known older output copies are compared to the source checksum before reuse.
An existing unprefixed file in an episode folder can also be verified and reused.
If an older copy differs, it is left untouched and the original source is used.
No original, old copy, or existing episode file is automatically removed.

All new destinations are checked before copying starts. A different existing
file is a conflict and stops copying; identical files are verified and reused
without replacement. Copy writes a temporary file, verifies it, and publishes
without overwriting. A safe rerun rechecks copies and retries failed work.

The report lists superseded generated paths and other existing episode entries
separately. These lists are guidance for manual review, not deletion instructions.
Do not delete anything until the new pairs are verified and reviewed in your editor.

## Reports

The text report starts with counts for videos scanned, fully/partially matched,
uncertain/unmatched videos, matched/unmatched audio recordings, errors, and verified
copies. Verified copies count physical destinations, not unique source recordings.
Errors count input errors, comparison failures and failed copy jobs.

Each match shows its episode, M token, original and copied filenames, folder,
coverage percentage, seconds missing at each end, offset explanation, and separate
video/audio copy status: Not copied yet, Verified, or Error with a reason.
A full match uses the existing threshold of at least 99% coverage; it may still
have a small missing portion, which is shown in seconds.

Offset convention: `audio_time = video_time + offset_seconds`. A positive value
means the external recorder started before the camera. Coverage is inferred from
recording durations and offset, not proof every sample exists. Correlation scores
are not probabilities. Copy verification records the last completed check.

CSV includes every scanned file and one row per planned audio copy. JSON retains
all candidates, window evidence, original metadata, destinations, checksums,
per-pair audio copy records, and prior output paths. Unmatched audio is not
necessarily disposable. Preview copy status is based on saved verification state;
it does not checksum files until the real copy command.

## Matching and performance

The waveform matcher is unchanged. Timestamps prioritize candidates but never
exclude them. FFmpeg decodes mono audio at 2 kHz, filtered to 150–850 Hz. Six
sections are searched using normalized FFT correlation. At least three must agree
on offset within 150 ms, exceed the threshold (default .30), and span two window
lengths. Competing verified candidates within .08 correlation are uncertain.
FFT working memory is bounded by ten-minute blocks. No paid APIs or AI services.

Short clips, silence, repeated sounds, clock drift, weak camera audio, and severe
microphone differences may remain unmatched or uncertain. Partial matches are
copied and clearly flagged. Review playback before relying on them for editing.

Use --limit 1 for sample validation; this checks one video against all audio
candidates and writes sample-analysis.json. Unmatched audio in a sample report is
not a conclusion about unscanned videos. --keep-cache retains decoded audio for
reuse; otherwise it is cleaned after scanning. All output folders named MatchedFiles
and the configured output directory are excluded from recursive scans.
A new scan refuses an existing same-name report; choose another output directory.

## Installation and command guide

Requires macOS, Python 3.11+ and FFmpeg/ffprobe on PATH. The local .venv keeps NumPy
and SciPy separate from system Python. Existing dependencies need no update for
this layout change.

For a fresh installation, place the tool in
~/Documents/code/command-line-tools/atb-match-tool and run:

```sh
./setup.sh
./install.sh
atb-match doctor
mycommands atb
```

The safe installer creates ~/.local/bin/atb-match and refuses unrelated paths.
Existing mycommands automatically reads this README's Commands section, so both
mycommands and mycommands atb show the updated examples. No guide script edit is
needed. ATB_MATCH_PYTHON optionally selects a compatible interpreter.

If this update was prepared outside the installed repository, run its
update-installed.py to install the reviewed source and documentation updates.
It checks the installed files against the reviewed baseline, backs them up,
refuses unrelated changes, and does not touch media or analysis reports.

## Validation

```sh
.venv/bin/python -m unittest discover -s . -v
```

Tests cover matching, ambiguity, partial coverage, direct episode folders,
per-episode tokens, repeated audio, v1 report upgrade without matching, existing
copies and conflicts, spaces/trailing spaces, report wording/counts, source changes,
symlink protection, checksums, safe reruns, preview, installer and mycommands.
No-argument tests cover existing outputs, prerequisite checks, exclusive directory
reservation, uncertainty, fatal failures, interruption recovery, CLI dispatch, and
a complete run using temporary MP4/WAV media with a known offset.

Exit codes: 0 completed; 2 usage/setup/input/conflict failure; 3 analysis uncertainty
or processing/copy errors. Unmatched files alone are normal results.
