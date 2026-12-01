#!/usr/bin/env python3
"""Local audio matching. Positive offset: video t=0 occurs at audio t=offset."""
import argparse, csv, hashlib, json, os, shutil, subprocess, sys, tempfile
from datetime import datetime
from pathlib import Path

RATE = 2000
VIDEO = {'.mp4', '.mov', '.m4v', '.mts', '.mkv', '.avi'}
AUDIO = {'.wav', '.aif', '.aiff', '.flac', '.mp3', '.m4a'}
VERSION = 1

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
        when = datetime.fromisoformat(stamp.replace('Z', '+00:00')).timestamp()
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

def atomic_json(path, data):
    tmp=path.with_suffix('.json.tmp')
    tmp.write_text(json.dumps(data, indent=2)+'\n')
    os.replace(tmp,path)

def reports(path, data):
    atomic_json(path,data)
    rows=[]
    for kind in ('videos','audios'):
        for r in data[kind]:
            m=r.get('match',{})
            rows.append({'kind':kind[:-1], 'source':r['path'], 'status':r['status'], 'audio':m.get('audio',''), 'score':m.get('score',''), 'offset_seconds':m.get('offset_seconds',''), 'coverage_fraction':m.get('coverage_fraction',''), 'destination':r.get('destination',''), 'copy_status':r.get('copy_status',''), 'sha256':r.get('sha256',''), 'error':r.get('error',''), 'details':json.dumps(r.get('candidates',r.get('matched_videos',[])))})
    with path.with_suffix('.csv').open('w', newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]) if rows else ['kind','source','status']); w.writeheader(); w.writerows(rows)
    lines=['ATB Match report', 'Offset: video time 0 occurs at external audio time offset_seconds.', 'A positive offset means external audio started first.', 'Scores are correlations, not probabilities.', '']
    for row in rows:
        lines.append(f"{row['status'].upper()}: {row['source']}")
        if row['audio']: lines.append(f"  Audio: {row['audio']} | score {row['score']} | offset {row['offset_seconds']}s | coverage {row['coverage_fraction']}")
        if row['error']: lines.append('  Error: '+row['error'])
        if row['destination']: lines.append(f"  Copy: {row['destination']} [{row['copy_status']}]")
    path.with_suffix('.txt').write_text('\n'.join(lines)+'\n')

def scan(args):
    dependencies()
    vr,ar,out=map(absolute,(args.video_dir,args.audio_dir,args.output_dir))
    if not vr.is_dir() or not ar.is_dir(): raise ValueError('Both source directories must exist (paths are not trimmed)')
    if vr.resolve().is_relative_to(out.resolve()) or ar.resolve().is_relative_to(out.resolve()): raise ValueError('Output cannot contain a source directory')
    videos=inventory(vr,VIDEO,out); audios=inventory(ar,AUDIO,out)
    if not videos or not audios: raise ValueError('No video or external audio files found')
    if args.limit: videos=videos[:args.limit]
    out.mkdir(parents=True,exist_ok=True)
    cache=out/'.analysis-cache'; cache.mkdir(exist_ok=True)
    data={'version':VERSION, 'video_root':str(vr), 'audio_root':str(ar), 'output_dir':str(out), 'threshold':args.threshold, 'sample_only':bool(args.limit), 'offset_definition':'audio_time = video_time + offset_seconds', 'videos':[], 'audios':[]}
    report=out/('sample-analysis.json' if args.limit else 'analysis.json')
    if report.exists(): raise ValueError(f'Report already exists: {report}; use a new output directory to preserve it')
    try:
        for kind,paths in [('audios',audios),('videos',videos)]:
            for i,p in enumerate(paths,1):
                print(f'Inspecting {kind} {i}/{len(paths)}: {p.name}',flush=True)
                r={'path':str(p),'fingerprint':fingerprint(p),'status':'unmatched'}
                try:
                    r['duration'],r['timestamp']=probe(p)
                    decode(p,cache)
                except Exception as e: r.update(status='error',error=str(e))
                data[kind].append(r)
        valid_audio=[r for r in data['audios'] if r['status']!='error']
        for i,v in enumerate(data['videos'],1):
            if v['status']=='error': continue
            print(f'Matching video {i}/{len(videos)}: {Path(v["path"]).name}',flush=True)
            candidates=[]
            for a in sorted(valid_audio,key=lambda a:abs(a['timestamp']-v['timestamp'])):
                try:
                    m=compare(decode(Path(v['path']),cache),decode(Path(a['path']),cache),args.threshold)
                    m['audio']=a['path']; candidates.append(m)
                except Exception as e:
                    v.setdefault('comparison_errors',[]).append({'audio':a['path'],'error':str(e)})
            candidates.sort(key=lambda m:(m['verified'],m['score']),reverse=True)
            v['candidates']=candidates
            good=[m for m in candidates if m['verified']]
            if good and (len(good)==1 or good[0]['score']-good[1]['score']>=.08):
                v['match']=good[0]; v['status']='matched' if good[0]['coverage_fraction']>=.99 else 'partial'
            elif good or (candidates and candidates[0]['score']>=args.threshold): v['status']='uncertain'
            if v.get('comparison_errors'): v['status']='uncertain'
            reports(report,data)
        # Plan deterministic names; hash relative parent prevents cross-source collisions.
        for i,v in enumerate(data['videos'],1):
            if v['status'] not in ('matched','partial'): continue
            parent=Path(v['path']).parent
            rel=str(parent.relative_to(vr))
            group=out/'episodes'/hashlib.sha256((str(vr)+'/'+rel).encode()).hexdigest()[:12]/parent.name
            ident=f'{parent.name}_M{i:03d}'
            v['destination']=str(group/(ident+'_VIDEO'+Path(v['path']).suffix))
            a=next(a for a in data['audios'] if a['path']==v['match']['audio'])
            a.setdefault('matched_videos',[]).append(v['path']); a['status']='matched'
            # Shared audio gets one stable physical copy, referenced by every match.
            aid=hashlib.sha256(a['path'].encode()).hexdigest()[:12]
            a['destination']=str(out/'shared-audio'/(aid+'_AUDIO'+Path(a['path']).suffix))
            v['match']['audio_destination']=a['destination']
            v['match']['match_id']=ident
        reports(report,data)
        print(f'Report: {report}',flush=True)
        return 3 if any(r['status'] in ('error','uncertain') for r in data['videos']+data['audios']) else 0
    finally:
        if not args.keep_cache: shutil.rmtree(cache,ignore_errors=True)

def verified_copy(source,destination):
    destination.parent.mkdir(parents=True,exist_ok=True)
    if destination.is_symlink(): raise ValueError('Refusing destination symlink')
    expected=digest(source)
    if destination.exists():
        if digest(destination)!=expected: raise ValueError('Existing destination differs; refusing overwrite')
        return expected,'verified-existing'
    fd,tmp=tempfile.mkstemp(dir=destination.parent,suffix='.copying'); os.close(fd)
    try:
        shutil.copy2(source,tmp)
        if digest(Path(tmp))!=expected: raise ValueError('Checksum mismatch')
        # Atomic no-clobber publication.
        os.link(tmp,destination)
        return expected,'verified'
    finally: Path(tmp).unlink(missing_ok=True)

def copy_report(args):
    path=absolute(args.report); data=json.loads(path.read_text())
    if data.get('version')!=VERSION: raise ValueError('Unsupported report version')
    out=absolute(data['output_dir']).resolve()
    records=[r for k in ('videos','audios') for r in data[k] if r.get('destination')]
    # Fail before copying if any analyzed source changed, even an unmatched competitor.
    for r in data['videos']+data['audios']:
        if fingerprint(Path(r['path']))!=r['fingerprint']: raise ValueError('Source changed since scan: '+r['path'])
    for r in records:
        dest=absolute(r['destination'])
        if not dest.resolve().is_relative_to(out): raise ValueError('Destination escapes output directory')
        if dest.resolve()==Path(r['path']).resolve(): raise ValueError('Destination is source')
    errors=False
    for i,r in enumerate(records,1):
        print(f'Copying {i}/{len(records)}: {r["path"]}',flush=True)
        try:
            r['sha256'],r['copy_status']=verified_copy(Path(r['path']),absolute(r['destination']))
            if fingerprint(Path(r['path']))!=r['fingerprint']: raise ValueError('Source changed during copy')
        except Exception as e: r.update(copy_status='error',error=str(e)); errors=True
        reports(path,data)
    return 3 if errors else 0

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest='command')
    sub.add_parser('help'); sub.add_parser('doctor')
    p=sub.add_parser('scan')
    for name in ('video-dir','audio-dir','output-dir'): p.add_argument('--'+name,required=True)
    p.add_argument('--limit',type=int,help='Validate first N videos, checking all audio candidates; no media copied')
    p.add_argument('--threshold',type=float,default=.30,help='Minimum section correlation; default .30, not a probability')
    p.add_argument('--keep-cache',action='store_true')
    p=sub.add_parser('copy'); p.add_argument('--report',required=True)
    args=parser.parse_args()
    try:
        if args.command in (None,'help'): parser.print_help(); return 0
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
    except (ValueError,OSError,subprocess.SubprocessError,ImportError,KeyError) as e:
        print('atb-match: '+str(e),file=sys.stderr); return 2

if __name__=='__main__': sys.exit(main())
