#!/usr/bin/env python3
"""Local audio matching. Positive offset: video t=0 occurs at audio t=offset."""
import argparse, csv, hashlib, io, json, os, shutil, subprocess, sys, tempfile
from datetime import datetime
from pathlib import Path

RATE = 2000
VIDEO = {'.mp4', '.mov', '.m4v', '.mts', '.mkv', '.avi'}
AUDIO = {'.wav', '.aif', '.aiff', '.flac', '.mp3', '.m4a'}
VERSION = 2

def dependencies():
    global np, signal
    import numpy as np
    from scipy import signal

def absolute(p):
    return Path(os.path.abspath(os.path.expanduser(p)))

def fingerprint(p):
    s = p.stat()
    return {'size': s.st_size, 'mtime_ns': s.st_mtime_ns}

def digest(p):
    h = hashlib.sha256()
    with p.open('rb') as f:
        for block in iter(lambda: f.read(4 * 1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()

def probe(p):
    r = subprocess.run(['ffprobe', '-v', 'error', '-show_format', '-show_streams', '-of', 'json', str(p)], capture_output=True, text=True, check=True)
    d = json.loads(r.stdout)
    streams = [s for s in d['streams'] if s['codec_type'] == 'audio']
    if not streams:
        raise ValueError('No embedded audio stream')
    tags = d.get('format', {}).get('tags', {})
    stamp = tags.get('creation_time', streams[0].get('tags', {}).get('creation_time'))
    try:
        when = datetime.fromisoformat((stamp or '').replace('Z', '+00:00')).timestamp()
    except (ValueError, TypeError):
        when = p.stat().st_mtime
    return float(d['format']['duration']), when

def decode(p, cache):
    key = hashlib.sha256((str(p) + json.dumps(fingerprint(p), sort_keys=True) + ':2000:band-v1').encode()).hexdigest()
    dest = cache / (key + '.f32')
    if not dest.exists():
        fd, tmp = tempfile.mkstemp(dir=cache, suffix='.tmp'); os.close(fd)
        try:
            subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-i', str(p), '-map', '0:a:0', '-vn', '-ac', '1', '-af', 'highpass=f=150,lowpass=f=850', '-ar', str(RATE), '-f', 'f32le', '-y', tmp], check=True, capture_output=True)
            os.replace(tmp, dest)
        finally:
            Path(tmp).unlink(missing_ok=True)
    if dest.stat().st_size < RATE * 4:
        raise ValueError('Audio shorter than one second')
    x = np.memmap(dest, dtype='<f4', mode='r')
    if not np.isfinite(x).all() or float(np.std(x)) < 1e-6:
        raise ValueError('Silent or invalid audio')
    return x

def correlate_window(audio, window):
    """Normalized, mean-centered correlation at every valid lag."""
    n = len(window)
    w = np.asarray(window, dtype=np.float64); w -= w.mean()
    energy = float(np.dot(w, w))
    if energy < 1e-9 or len(audio) < n:
        return None
    a = np.asarray(audio, dtype=np.float64)
    sums = np.r_[0., np.cumsum(a)]
    squares = np.r_[0., np.cumsum(a*a)]
    variance = np.maximum(squares[n:] - squares[:-n] - (sums[n:] - sums[:-n])**2/n, 0)
    corr = signal.correlate(a, w, mode='valid', method='fft')
    return np.abs(corr) / np.sqrt(np.maximum(variance * energy, 1e-20))

def compare(v, a, threshold=.30):
    # Search several positions, then require separate sections to agree on lag.
    seconds = min(8., len(v)/RATE/5, len(a)/RATE/5)
    n = int(seconds*RATE)
    if seconds < 1.:
        return {'verified': False, 'score': 0., 'reason': 'Insufficient audio'}
    positions = sorted(set(int(f*(len(v)-n)) for f in (.05, .23, .41, .59, .77, .95)))
    peaks = []
    for pos in positions:
        peak = None
        # Bound FFT working memory even for multi-hour external recordings.
        block_size = max(RATE*600, n*2)
        for start in range(0, max(1, len(a)-n+1), block_size-n+1):
            c = correlate_window(a[start:start+block_size], v[pos:pos+n])
            if c is None: continue
            idx = int(np.argmax(c)); score = float(c[idx])
            if peak is None or score > peak[1]: peak = (start+idx, score)
        if peak is None: continue
        idx, score = peak
        peaks.append({'offset': (idx-pos)/RATE, 'score': score, 'video_time': pos/RATE})
    if not peaks: return {'verified': False, 'score': 0., 'reason': 'No usable sections'}
    groups = [[q for q in peaks if abs(q['offset']-p['offset']) <= .15 and q['score'] >= threshold] for p in peaks]
    best = max(groups, key=lambda g: (len(g), sum(p['score'] for p in g)))
    offset = float(np.median([p['offset'] for p in best])) if best else max(peaks, key=lambda p:p['score'])['offset']
    score = float(np.median([p['score'] for p in best])) if best else max(p['score'] for p in peaks)
    span = max((p['video_time'] for p in best), default=0) - min((p['video_time'] for p in best), default=0)
    start, end = max(0., -offset), min(len(v)/RATE, len(a)/RATE-offset)
    coverage = max(0., end-start)/(len(v)/RATE)
    return {'verified': len(best)>=3 and span>=seconds*2, 'score': round(score, 5), 'offset_seconds': round(offset, 4), 'sections_agreeing': len(best), 'sections_tested': len(peaks), 'coverage_fraction': round(coverage, 5), 'video_coverage_seconds': [round(start,3), round(end,3)], 'evidence': peaks}

def inventory(root, extensions, output):
    found=[]
    for base, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if not d.startswith('.') and d != 'MatchedFiles' and not (Path(base)/d).is_symlink() and not (Path(base)/d).resolve().is_relative_to(output.resolve()))
        for name in sorted(files):
            p=Path(base)/name
            if p.suffix.lower() in extensions and not p.is_symlink() and not p.resolve().is_relative_to(output.resolve()):
                found.append(p)
    return found

def atomic_text(path, text):
    if path.is_symlink():
        raise ValueError(f'Refusing report symlink: {path}')
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix='.report-tmp')
    try:
        with os.fdopen(fd, 'w') as f:
            f.write(text)
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def atomic_json(path, data):
    atomic_text(path, json.dumps(data, indent=2) + '\n')


def inside_output(p, out):
    p = absolute(str(p))
    if p.is_symlink() or not p.resolve().is_relative_to(out.resolve()) or p.resolve() == out.resolve():
        raise ValueError(f'Unsafe output path: {p}')
    for parent in p.parents:
        if parent == out: break
        if parent.is_symlink(): raise ValueError(f'Refusing output symlink: {parent}')
    return p


def jobs(data):
    result = [v for v in data['videos'] if v.get('destination')]
    result.extend(c for a in data['audios'] for c in a.get('copies', []))
    return result


def plan_layout(data):
    """Pure in-memory upgrade; matching evidence and originals remain unchanged."""
    import unicodedata
    if data.get('version') not in (1, VERSION):
        raise ValueError('Unsupported report version')
    out = absolute(data['output_dir'])
    legacy = {c['destination']: c for c in data.get('legacy_copies', [])}
    old_layout = data.get('layout_version') != 2
    if old_layout:
        for row in data['videos'] + data['audios']:
            if row.get('destination'):
                p = inside_output(row['destination'], out)
                legacy[str(p)] = {k: row[k] for k in ('path', 'destination', 'sha256', 'copy_status') if k in row}
    groups = {}
    owners = {}
    for v in data['videos']:
        parent = absolute(v['path']).parent
        key = unicodedata.normalize('NFC', parent.name).casefold()
        owners.setdefault(key, set()).add(str(parent))
        if v['status'] in ('matched', 'partial') and v.get('match'):
            groups.setdefault(str(parent), []).append(v)
    conflicts = [f'Episode folder name conflict: {", ".join(sorted(paths))}' for paths in owners.values() if len(paths) > 1]
    if conflicts:
        raise ValueError('\n'.join(conflicts))
    audio = {a['path']: a for a in data['audios']}
    previous_audio_jobs = {c['destination']: c for a in data['audios'] for c in a.get('copies', [])}
    for a in data['audios']:
        a['copies'] = []
        a['matched_videos'] = []
        for field in ('destination', 'copy_status', 'sha256'):
            a.pop(field, None)
        if a['status'] != 'error':
            a['status'] = 'unmatched'
    for v in data['videos']:
        if v['status'] not in ('matched', 'partial') or not v.get('match'):
            for field in ('destination', 'copy_status', 'sha256'):
                v.pop(field, None)
    for parent, videos in sorted(groups.items()):
        folder = out / Path(parent).name
        inside_output(folder, out)
        if folder.exists() and not folder.is_dir():
            raise ValueError(f'Episode destination is not a directory: {folder}')
        for number, v in enumerate(sorted(videos, key=lambda r: (Path(r['path']).name, r['path'])), 1):
            token = f'M{number}'
            a = audio.get(v['match']['audio'])
            if a is None or a['status'] == 'error':
                raise ValueError(f'Missing or invalid audio record for {v["path"]}')
            vd = str(folder / (token + '_' + Path(v['path']).name))
            ad = str(folder / (token + '_' + Path(a['path']).name))
            if v.get('destination') != vd:
                for field in ('copy_status', 'sha256', 'copy_error', 'reused_from'):
                    v.pop(field, None)
            v['destination'] = vd
            v['episode'] = Path(parent).name
            v['match_token'] = token
            v['match']['match_id'] = token
            v['match']['audio_destination'] = ad
            previous = previous_audio_jobs.get(ad, {})
            c = {'path': a['path'], 'destination': ad, 'video': v['path'], 'episode': Path(parent).name, 'match_token': token}
            for field in ('sha256', 'copy_status', 'copy_error', 'reused_from'):
                if field in previous: c[field] = previous[field]
            a['copies'].append(c)
            a['matched_videos'].append(v['path'])
            a['status'] = 'matched'
            m = v['match']
            duration = float(v.get('duration', 0))
            offset = float(m.get('offset_seconds', 0))
            coverage = m.get('video_coverage_seconds')
            start = float(coverage[0]) if coverage else max(0., -offset)
            end = float(coverage[1]) if coverage else min(duration, float(a.get('duration', 0)) - offset)
            m['missing_start_seconds'] = round(min(duration, max(0., start)), 3)
            m['missing_end_seconds'] = round(min(duration, max(0., duration - end)), 3)
    destinations = set()
    for c in jobs(data):
        dest = inside_output(c['destination'], out)
        key = unicodedata.normalize('NFC', str(dest)).casefold()
        if key in destinations: raise ValueError(f'Copy destination conflict: {dest}')
        destinations.add(key)
        if dest.resolve() == absolute(c['path']).resolve(): raise ValueError('Destination is source')
    new_paths = {c['destination'] for c in jobs(data)}
    data['legacy_copies'] = [c for p, c in sorted(legacy.items()) if p not in new_paths]
    existing = []
    for parent in groups:
        folder = out / Path(parent).name
        if folder.is_dir():
            existing.extend(str(p) for p in sorted(folder.iterdir()) if str(p) not in new_paths)
    data['existing_episode_files'] = existing
    data['version'] = VERSION
    data['layout_version'] = 2
    return data


def copy_label(row):
    if row.get('copy_status') == 'error':
        return 'Error: ' + row.get('copy_error', row.get('error', 'Copy failed'))
    if row.get('copy_status') in ('verified', 'verified-existing'):
        return 'Verified'
    return 'Not copied yet'


def summary(data):
    videos, audios = data['videos'], data['audios']
    return {
        'Videos scanned': len(videos),
        'Fully matched videos': sum(v['status'] == 'matched' for v in videos),
        'Partially matched videos': sum(v['status'] == 'partial' for v in videos),
        'Uncertain videos': sum(v['status'] == 'uncertain' for v in videos),
        'Unmatched videos': sum(v['status'] == 'unmatched' for v in videos),
        'Matched audio recordings': sum(a['status'] == 'matched' for a in audios),
        'Unmatched audio recordings': sum(a['status'] == 'unmatched' for a in audios),
        'Errors': sum(r['status'] == 'error' for r in videos + audios)
                  + sum(len(v.get('comparison_errors', [])) for v in videos)
                  + sum(r.get('copy_status') == 'error' for r in jobs(data))
                  + int(bool(data.get('copy_preflight_error')) and not any(r.get('copy_status') == 'error' for r in jobs(data))),
        'Copies successfully verified': sum(r.get('copy_status') in ('verified', 'verified-existing') for r in jobs(data)),
    }


def report_rows(data):
    rows = []
    audio = {a['path']: a for a in data['audios']}
    for kind in ('videos', 'audios'):
        for r in data[kind]:
            m = r.get('match', {})
            copies = r.get('copies', []) if kind == 'audios' else [r]
            for c in copies or [{}]:
                ac = next((x for x in audio.get(m.get('audio'), {}).get('copies', []) if x.get('video') == r['path']), {})
                rows.append({
                    'kind': 'video' if kind == 'videos' else 'audio',
                    'source': r['path'], 'status': r['status'],
                    'episode': c.get('episode', r.get('episode', '')),
                    'match_token': c.get('match_token', r.get('match_token', '')),
                    'audio': m.get('audio', ''), 'score': m.get('score', ''),
                    'offset_seconds': m.get('offset_seconds', ''),
                    'coverage_fraction': m.get('coverage_fraction', ''),
                    'missing_start_seconds': m.get('missing_start_seconds', ''),
                    'missing_end_seconds': m.get('missing_end_seconds', ''),
                    'destination': c.get('destination', ''),
                    'audio_destination': m.get('audio_destination', ''),
                    'copy_status': copy_label(c) if c.get('destination') else '',
                    'audio_copy_status': copy_label(ac) if ac else '',
                    'sha256': c.get('sha256', ''),
                    'error': c.get('copy_error', r.get('error', '')),
                    'details': json.dumps(r.get('candidates', r.get('matched_videos', []))),
                })
    return rows


def readable_report(data):
    lines = ['ATB Match report']
    lines.extend(f'{name}: {count}' for name, count in summary(data).items())
    lines.extend(['', 'Matched means identified as belonging together. External audio has NOT been merged into the video.',
                  'Media is copied without trimming, synchronization, or re-encoding.',
                  'Full match: at least 99% estimated audio coverage; exact missing seconds appear below.',
                  'Coverage is estimated from timing and duration; scores are correlations, not probabilities.',
                  'Copy verification records the last successful checksum check, not continuous monitoring.'])
    if data.get('scan_state', 'complete') != 'complete':
        lines.append('SCAN NOT COMPLETE: ' + data['scan_state'] + '. Do not copy from this report.')
        if data.get('scan_error'): lines.append('Scan error: ' + data['scan_error'])
    if data.get('sample_only'):
        lines.append('SAMPLE ONLY: unmatched audio counts apply only to the selected videos.')
    audio = {a['path']: a for a in data['audios']}
    for v in data['videos']:
        lines.extend(['', f'{v["status"].upper()}: {v["path"]}'])
        m = v.get('match')
        if m and v.get('destination'):
            offset = float(m['offset_seconds'])
            direction = 'before' if offset >= 0 else 'after'
            ac = next((c for c in audio[m['audio']]['copies'] if c['video'] == v['path']), {})
            lines.extend([
                f'  Episode: {v["episode"]} | Match: {v["match_token"]}',
                f'  Original video: {Path(v["path"]).name}',
                f'  Original audio: {Path(m["audio"]).name}',
                f'  Folder: {Path(v["destination"]).parent}',
                f'  Video copy: {Path(v["destination"]).name} — {copy_label(v)}',
                f'  Audio copy: {Path(m["audio_destination"]).name} — {copy_label(ac)}',
                f'  Audio coverage: {"Full (at least 99%)" if v["status"] == "matched" else "Partial"} ({m.get("coverage_fraction", 0):.1%})',
                f'  Missing audio: beginning {m.get("missing_start_seconds", 0):.3f}s; end {m.get("missing_end_seconds", 0):.3f}s',
                f'  Offset: external audio started {abs(offset):.4f}s {direction} the video (audio time = video time + {offset:.4f}s).',
            ])
        if v.get('error'): lines.append('  Error: ' + v['error'])
        for e in v.get('comparison_errors', []):
            lines.append(f'  Comparison error: {e["audio"]}: {e["error"]}')
    for a in data['audios']:
        lines.extend(['', f'{a["status"].upper()} AUDIO: {a["path"]}'])
        for c in a.get('copies', []):
            lines.append(f'  {c["episode"]} / {c["match_token"]}: {c["destination"]} — {copy_label(c)}')
        if a.get('error'): lines.append('  Error: ' + a['error'])
    if data.get('legacy_copies'):
        lines.extend(['', 'Superseded generated paths — retained; review verified new pairs before manual cleanup:'])
        for c in data['legacy_copies']: lines.append('  ' + c['destination'])
    if data.get('existing_episode_files'):
        lines.extend(['', 'Other existing episode entries — left untouched; not automatically classified as disposable:'])
        lines.extend('  ' + p for p in data['existing_episode_files'])
    if data.get('copy_preflight_error'):
        lines.extend(['', 'Copy blocked: ' + data['copy_preflight_error']])
    for note in data.get('copy_warnings', []): lines.append('Warning: ' + note)
    return '\n'.join(lines) + '\n'


def reports(path, data):
    data['summary'] = summary(data)
    atomic_json(path, data)
    rows = report_rows(data)
    csv_text = io.StringIO(newline='')
    w = csv.DictWriter(csv_text, fieldnames=list(rows[0]) if rows else ['kind', 'source', 'status'])
    w.writeheader(); w.writerows(rows)
    atomic_text(path.with_suffix('.csv'), csv_text.getvalue())
    atomic_text(path.with_suffix('.txt'), readable_report(data))


def scan(args):
    dependencies()
    vr, ar, out = map(absolute, (args.video_dir, args.audio_dir, args.output_dir))
    if not vr.is_dir() or not ar.is_dir(): raise ValueError('Both source directories must exist (paths are not trimmed)')
    if vr.resolve().is_relative_to(out.resolve()) or ar.resolve().is_relative_to(out.resolve()): raise ValueError('Output cannot contain a source directory')
    videos = inventory(vr, VIDEO, out); audios = inventory(ar, AUDIO, out)
    if not videos or not audios: raise ValueError('No video or external audio files found')
    if args.limit: videos = videos[:args.limit]
    out.mkdir(parents=True, exist_ok=True)
    report = out / ('sample-analysis.json' if args.limit else 'analysis.json')
    if os.path.lexists(report): raise ValueError(f'Report already exists: {report}; use a new output directory to preserve it')
    cache = out / '.analysis-cache'
    data = {'version': VERSION, 'video_root': str(vr), 'audio_root': str(ar), 'output_dir': str(out),
            'threshold': args.threshold, 'sample_only': bool(args.limit),
            'offset_definition': 'audio_time = video_time + offset_seconds', 'scan_state': 'incomplete',
            'videos': [{'path': str(p), 'status': 'pending'} for p in videos],
            'audios': [{'path': str(p), 'status': 'pending'} for p in audios]}
    try:
        reports(report, data)
        cache.mkdir(exist_ok=True)
        for kind in ('audios', 'videos'):
            for i, r in enumerate(data[kind], 1):
                p = Path(r['path'])
                print(f'Inspecting {kind} {i}/{len(data[kind])}: {p.name}', flush=True)
                try:
                    r['fingerprint'] = fingerprint(p)
                    r['duration'], r['timestamp'] = probe(p)
                    decode(p, cache)
                    r['status'] = 'unmatched'
                except Exception as e: r.update(status='error', error=str(e))
                reports(report, data)
        valid_audio = [r for r in data['audios'] if r['status'] != 'error']
        for i, v in enumerate(data['videos'], 1):
            if v['status'] == 'error': continue
            print(f'Matching video {i}/{len(videos)}: {Path(v["path"]).name}', flush=True)
            candidates = []
            for a in sorted(valid_audio, key=lambda a: abs(a['timestamp'] - v['timestamp'])):
                try:
                    m = compare(decode(Path(v['path']), cache), decode(Path(a['path']), cache), args.threshold)
                    m['audio'] = a['path']; candidates.append(m)
                except Exception as e:
                    v.setdefault('comparison_errors', []).append({'audio': a['path'], 'error': str(e)})
            candidates.sort(key=lambda m: (m['verified'], m['score']), reverse=True)
            v['candidates'] = candidates
            good = [m for m in candidates if m['verified']]
            if good and (len(good) == 1 or good[0]['score'] - good[1]['score'] >= .08):
                v['match'] = good[0]; v['status'] = 'matched' if good[0]['coverage_fraction'] >= .99 else 'partial'
            elif good or (candidates and candidates[0]['score'] >= args.threshold): v['status'] = 'uncertain'
            if v.get('comparison_errors'): v['status'] = 'uncertain'
            reports(report, data)
        plan_layout(data)
        data['scan_state'] = 'complete'
        reports(report, data)
        print(f'Report: {report}', flush=True)
        return 3 if any(r['status'] in ('error', 'uncertain') for r in data['videos'] + data['audios']) else 0
    except BaseException as e:
        data['scan_state'] = 'interrupted' if isinstance(e, KeyboardInterrupt) else 'failed'
        data['scan_error'] = str(e) or type(e).__name__
        try: reports(report, data)
        except Exception: pass  # Never mask the original failure if storage is unavailable.
        raise
    finally:
        if not args.keep_cache: shutil.rmtree(cache, ignore_errors=True)


EXISTS_MESSAGE = 'No mas. MatchedFiles already exists. Rename or remove it before running again.'


def recovery_help(out):
    import shlex
    report = out / 'analysis.json'
    print(f'Output retained: {out}', file=sys.stderr)
    print(f'Inspect: open {shlex.quote(str(out / "analysis.txt"))}', file=sys.stderr)
    if report.is_file():
        try:
            complete = json.loads(report.read_text()).get('scan_state') == 'complete'
        except (OSError, ValueError): complete = False
        if complete:
            print(f'Resume copies: atb-match copy --report {shlex.quote(str(report))}', file=sys.stderr)
        else:
            print('Scan is incomplete; do not copy from this report. Keep this output, then use an explicit scan with a NEW output directory:', file=sys.stderr)
            print('atb-match scan --video-dir . --audio-dir . --output-dir "./MatchedFiles-retry"', file=sys.stderr)
    else:
        print('No completed analysis is available. Keep this output and use an explicit scan with a new output directory.', file=sys.stderr)


def workflow_summary(data, title='ATB Match finished'):
    totals = summary(data)
    print('\n' + title)
    for name in ('Videos scanned', 'Fully matched videos', 'Partially matched videos', 'Uncertain videos',
                 'Unmatched videos', 'Matched audio recordings', 'Unmatched audio recordings', 'Copies successfully verified'):
        print(f'{name}: {totals[name]}')
    failures = sum(r.get('copy_status') == 'error' for r in jobs(data))
    print(f'Copy failures: {failures}')
    print(f'Errors: {totals["Errors"]}')
    print(f'Output: {data["output_dir"]}')
    print(f'Report: {Path(data["output_dir"]) / "analysis.txt"}')


def run_default():
    from types import SimpleNamespace
    root = Path.cwd()
    out = root / 'MatchedFiles'
    # Must precede imports of optional dependencies, discovery, and all writes.
    if os.path.lexists(out):
        print(EXISTS_MESSAGE, file=sys.stderr)
        return 2
    created = False
    try:
        missing = [name for name in ('ffmpeg', 'ffprobe') if not shutil.which(name)]
        if missing: raise ValueError('Missing dependencies: ' + ', '.join(missing) + '. Run atb-match doctor.')
        dependencies()
        if not inventory(root, VIDEO, out): raise ValueError('No supported video files found in the current directory or its subfolders.')
        if not inventory(root, AUDIO, out): raise ValueError('No supported external audio files found in the current directory or its subfolders.')
        try:
            out.mkdir(exist_ok=False)  # Exclusive claim: only one workflow can own this output.
        except FileExistsError:
            print(EXISTS_MESSAGE, file=sys.stderr)
            return 2
        created = True
        args = SimpleNamespace(video_dir=str(root), audio_dir=str(root), output_dir=str(out),
                               limit=None, threshold=.30, keep_cache=False)
        scan_result = scan(args)
        report = out / 'analysis.json'
        data = json.loads(report.read_text())
        if scan_result not in (0, 3) or data.get('scan_state') != 'complete':
            raise ValueError('Matching did not complete; no media will be copied.')
        # Code 3 means a completed scan with issues; still copy the confirmed pairs.
        copy_result = copy_report(SimpleNamespace(report=str(report), preview=False))
        data = json.loads(report.read_text())
        workflow_summary(data)
        if copy_result != 0:
            recovery_help(out)
        return 3 if scan_result == 3 or copy_result != 0 else 0
    except KeyboardInterrupt:
        print('\natb-match: interrupted. Existing reports and copies are retained.', file=sys.stderr)
        if created: recovery_help(out)
        return 130
    except Exception as e:
        print('atb-match: ' + str(e), file=sys.stderr)
        if created:
            try:
                data = json.loads((out / 'analysis.json').read_text())
                if data.get('scan_state') == 'complete': workflow_summary(data, 'ATB Match stopped')
            except (OSError, ValueError, KeyError): pass
            recovery_help(out)
        return 2


def verified_copy(source, destination, expected=None):
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.is_symlink(): raise ValueError('Refusing destination symlink')
    expected = expected or digest(source)
    if destination.exists():
        if not destination.is_file() or digest(destination) != expected:
            raise ValueError(f'Existing destination differs; refusing overwrite: {destination}')
        return expected, 'verified-existing'
    fd, tmp = tempfile.mkstemp(dir=destination.parent, suffix='.copying'); os.close(fd)
    try:
        shutil.copy2(source, tmp)
        if digest(Path(tmp)) != expected: raise ValueError('Checksum mismatch')
        os.link(tmp, destination)  # Atomic publication without overwriting.
        return expected, 'verified'
    finally:
        Path(tmp).unlink(missing_ok=True)


def copy_report(args):
    path = absolute(args.report)
    data = json.loads(path.read_text())
    if data.get('scan_state', 'complete') != 'complete':
        raise ValueError('Scan is incomplete. Inspect the report and run an explicit scan with a new output directory before copying.')
    plan_layout(data)
    if getattr(args, 'preview', False):
        print('PREVIEW ONLY — no files or reports changed.\n')
        print(readable_report(data), end='')
        return 0
    out = absolute(data['output_dir'])
    if path.is_symlink() or path.parent.resolve() != out.resolve():
        raise ValueError('Analysis must be a regular JSON report directly inside its output directory')
    records = jobs(data)
    sources = {r['path']: r for r in data['videos'] + data['audios']}
    hashes = {}
    data.pop('copy_preflight_error', None)
    data['copy_warnings'] = []
    try:
        for r in sources.values():
            if fingerprint(Path(r['path'])) != r['fingerprint']:
                raise ValueError('Source changed since scan: ' + r['path'])
        for i, r in enumerate(records, 1):
            dest = inside_output(r['destination'], out)
            print(f'Checking {i}/{len(records)}: {dest.name}', flush=True)
            src = Path(r['path'])
            if r['path'] not in hashes:
                hashes[r['path']] = digest(src)
            baseline = next((c.get('sha256') for c in data.get('legacy_copies', []) if c['path'] == r['path'] and c.get('sha256')), None)
            if baseline and baseline != hashes[r['path']]:
                raise ValueError('Source content changed since verified copy: ' + r['path'])
            if dest.exists() and (not dest.is_file() or digest(dest) != hashes[r['path']]):
                r.update(copy_status='error', copy_error='Existing destination differs; refusing overwrite')
                raise ValueError(f'Existing destination differs; refusing overwrite: {dest}')
    except (OSError, ValueError) as e:
        data['copy_preflight_error'] = str(e)
        reports(path, data)
        raise ValueError(str(e)) from e
    reports(path, data)
    errors = False
    for i, r in enumerate(records, 1):
        print(f'Copying {i}/{len(records)}: {Path(r["destination"]).name}', flush=True)
        try:
            original = Path(r['path'])
            if fingerprint(original) != sources[r['path']]['fingerprint']:
                raise ValueError('Source changed during copy: ' + str(original))
            dest = inside_output(r['destination'], out)
            expected = hashes[r['path']]
            selected = original
            if not dest.exists():
                candidates = [c['destination'] for c in data.get('legacy_copies', []) if c['path'] == r['path']]
                candidates.append(str(dest.parent / original.name))
                for candidate in dict.fromkeys(candidates):
                    c = inside_output(candidate, out)
                    if c == dest or not c.is_file(): continue
                    if digest(c) == expected:
                        selected = c
                        break
                    data['copy_warnings'].append(f'Existing copy does not match original; left untouched: {c}')
            r['sha256'], r['copy_status'] = verified_copy(selected, dest, expected)
            r.pop('copy_error', None)
            if selected != original: r['reused_from'] = str(selected)
            if fingerprint(original) != sources[r['path']]['fingerprint']:
                raise ValueError('Source changed during copy: ' + str(original))
        except (ValueError, OSError) as e:
            r.update(copy_status='error', copy_error=str(e)); errors = True
        reports(path, data)
    print(f'Report: {path.with_suffix(".txt")}', flush=True)
    return 3 if errors else 0


def main():
    parser=argparse.ArgumentParser(prog='atb-match', description='Run atb-match without arguments in a raw-files folder to find, match, copy and verify video/audio pairs in ./MatchedFiles. Stops if MatchedFiles exists.', epilog='Existing analysis.json works with copy: no matching rerun needed. Matched identifies a pair; it does not merge or synchronize media.')
    sub=parser.add_subparsers(dest='command')
    sub.add_parser('help'); sub.add_parser('doctor')
    p=sub.add_parser('scan')
    for name in ('video-dir','audio-dir','output-dir'): p.add_argument('--'+name,required=True)
    p.add_argument('--limit',type=int,help='Validate first N videos, checking all audio candidates; no media copied')
    p.add_argument('--threshold',type=float,default=.30,help='Minimum section correlation; default .30, not a probability')
    p.add_argument('--keep-cache',action='store_true')
    p=sub.add_parser('copy', help='Copy pairs using a new or existing analysis; upgrade old output layout without rescanning'); p.add_argument('--report',required=True)
    p.add_argument('--preview',action='store_true',help='Show the corrected layout/report without writing reports or copying media')
    args=parser.parse_args()
    try:
        if args.command is None: return run_default()
        if args.command == 'help': parser.print_help(); return 0
        if args.command=='doctor':
            ok=True
            for name in ('ffmpeg','ffprobe'):
                found=shutil.which(name); print(f'{name}: {found or "MISSING"}'); ok=ok and bool(found)
            try: dependencies(); print('NumPy / SciPy: available')
            except ImportError as e: print(str(e)); ok=False
            print('Python: '+sys.executable)
            return 0 if ok else 2
        if args.command=='scan':
            if args.limit is not None and args.limit<1: raise ValueError('--limit must be positive')
            if not 0<args.threshold<=1: raise ValueError('--threshold must be between 0 and 1')
            return scan(args)
        return copy_report(args)
    except KeyboardInterrupt:
        print('atb-match: interrupted; output retained.', file=sys.stderr)
        if args.command == 'scan': recovery_help(absolute(args.output_dir))
        elif args.command == 'copy': recovery_help(absolute(args.report).parent)
        return 130
    except (ValueError,OSError,subprocess.SubprocessError,ImportError,KeyError) as e:
        print('atb-match: '+str(e),file=sys.stderr)
        if args.command == 'scan': recovery_help(absolute(args.output_dir))
        elif args.command == 'copy': recovery_help(absolute(args.report).parent)
        return 2

if __name__=='__main__': sys.exit(main())
