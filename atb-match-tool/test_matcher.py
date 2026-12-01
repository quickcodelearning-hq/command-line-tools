import unittest, tempfile, json
from pathlib import Path
import matcher as m
m.dependencies()
np=m.np

class MatchingTests(unittest.TestCase):
    def setUp(self):
        rng=np.random.default_rng(28)
        self.audio=m.signal.sosfilt(m.signal.butter(4,[.15,.85],btype='bandpass',output='sos'),rng.normal(size=m.RATE*65)).astype('float32')
    def test_offset_gain_noise_and_shared_audio(self):
        rng=np.random.default_rng(3)
        for offset in (4,29):
            video=self.audio[offset*m.RATE:(offset+25)*m.RATE]*.2+rng.normal(scale=.025,size=25*m.RATE)
            r=m.compare(video,self.audio)
            self.assertTrue(r['verified']); self.assertAlmostEqual(r['offset_seconds'],offset,places=2)
    def test_partial_coverage(self):
        video=np.r_[np.zeros(4*m.RATE),self.audio[:25*m.RATE]]
        r=m.compare(video,self.audio)
        self.assertTrue(r['verified']); self.assertLess(r['coverage_fraction'],1)
        self.assertAlmostEqual(r['offset_seconds'],-4,places=2)
    def test_unrelated_audio(self):
        r=m.compare(np.random.default_rng(55).normal(size=m.RATE*25),self.audio)
        self.assertFalse(r['verified'])
    def test_duplicate_audio_is_ambiguous(self):
        v=self.audio[4*m.RATE:29*m.RATE]
        a=m.compare(v,self.audio); b=m.compare(v,self.audio.copy())
        self.assertTrue(a['verified'] and b['verified'])
        self.assertLess(abs(a['score']-b['score']),.08)
    def test_trailing_space_and_excluded_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/'Book '; root.mkdir(); out=root/'MatchedFiles'; out.mkdir()
            source=root/'clip.MP4'; source.write_bytes(b'video'); (out/'copy.mp4').write_bytes(b'copy')
            self.assertEqual(m.inventory(root,m.VIDEO,out),[source])
            self.assertEqual(m.absolute(str(root)).name,'Book ')
    def test_safe_copy_and_rerun(self):
        with tempfile.TemporaryDirectory() as tmp:
            src=Path(tmp)/'original '; src.write_bytes(b'abc'*1000)
            dest=Path(tmp)/'output'/'copy '
            h,status=m.verified_copy(src,dest); self.assertEqual(status,'verified')
            self.assertEqual(m.verified_copy(src,dest),(h,'verified-existing'))
            dest.write_bytes(b'different')
            with self.assertRaises(ValueError): m.verified_copy(src,dest)
            self.assertEqual(dest.read_bytes(),b'different')
    def test_source_change_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            src=Path(tmp)/'src'; src.write_bytes(b'old')
            report=Path(tmp)/'analysis.json'
            data={'version':1,'output_dir':str(Path(tmp)/'out'),'videos':[{'path':str(src),'fingerprint':m.fingerprint(src),'status':'unmatched','destination':str(Path(tmp)/'out'/'video')}],'audios':[]}
            report.write_text(json.dumps(data)); src.write_bytes(b'newer')
            with self.assertRaises(ValueError): m.copy_report(type('Args',(),{'report':str(report)})())
            self.assertFalse((Path(tmp)/'out').exists())


class WorkflowTests(unittest.TestCase):
    def run_scan(self, tmp, duplicate=False):
        from unittest.mock import patch
        root=Path(tmp)/'Book '; root.mkdir()
        episode=root/'Episode '; episode.mkdir()
        audio=root/'audio'; audio.mkdir()
        videos=[episode/'one.MP4',episode/'two.MP4']
        for p in videos: p.write_bytes(b'video')
        a=audio/'recording.WAV'; a.write_bytes(b'audio')
        if duplicate: (audio/'duplicate.WAV').write_bytes(b'audio')
        rng=np.random.default_rng(7); wave=rng.normal(size=m.RATE*65).astype('float32')
        def decode(p,cache):
            if p.suffix=='.WAV': return wave
            off=4 if p.name=='one.MP4' else 29
            return wave[off*m.RATE:(off+25)*m.RATE]
        out=Path(tmp)/'MatchedFiles'
        args=type('Args',(),dict(video_dir=str(root),audio_dir=str(audio),output_dir=str(out),limit=None,threshold=.3,keep_cache=False))()
        with patch.object(m,'probe',return_value=(65.,123.)), patch.object(m,'decode',side_effect=decode):
            m.scan(args)
        report=out/'analysis.json'
        return report,json.loads(report.read_text())
    def test_shared_audio_report_and_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            report,data=self.run_scan(tmp)
            self.assertTrue(all(v['status']=='matched' for v in data['videos']))
            self.assertEqual(len(data['audios'][0]['matched_videos']),2)
            self.assertEqual(Path(data['videos'][0]['destination']).parent.name,'Episode ')
            args=type('Args',(),dict(report=str(report)))()
            self.assertEqual(m.copy_report(args),0)
            self.assertEqual(m.copy_report(args),0)
            self.assertFalse((Path(tmp)/'MatchedFiles'/'shared-audio').exists())
            folder=Path(tmp)/'MatchedFiles'/'Episode '
            self.assertEqual({p.name for p in folder.iterdir()}, {'M1_one.MP4','M1_recording.WAV','M2_two.MP4','M2_recording.WAV'})
    def test_ambiguous_scan_does_not_plan_copies(self):
        with tempfile.TemporaryDirectory() as tmp:
            report,data=self.run_scan(tmp,duplicate=True)
            self.assertTrue(all(v['status']=='uncertain' for v in data['videos']))
            self.assertFalse(any(v.get('destination') for v in data['videos']))

class InstallTests(unittest.TestCase):
    def test_installer_rerun_and_conflict(self):
        import os, subprocess
        script=Path(__file__).parent/'install.sh'
        with tempfile.TemporaryDirectory() as tmp:
            env=dict(os.environ,HOME=tmp)
            def run(): return subprocess.run(['/bin/zsh',str(script)],env=env,capture_output=True,text=True)
            self.assertEqual(run().returncode,0)
            self.assertEqual(run().returncode,0)
            link=Path(tmp)/'.local/bin/atb-match'
            link.unlink(); link.write_text('keep me')
            self.assertNotEqual(run().returncode,0)
            self.assertEqual(link.read_text(),'keep me')
    def test_mycommands_discovers_tool(self):
        import shutil, subprocess
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            shutil.copy2('/Users/kennethlowrey/Documents/code/command-line-tools/mycommands',root/'mycommands')
            tool=root/'atb-match-tool'; tool.mkdir()
            shutil.copy2(Path(__file__).parent/'README.md',tool/'README.md')
            r=subprocess.run(['/bin/zsh',str(root/'mycommands'),'atb'],capture_output=True,text=True)
            self.assertEqual(r.returncode,0)
            self.assertIn('atb-match scan',r.stdout)
            self.assertIn('atb-match copy',r.stdout)

if __name__=='__main__': unittest.main()
