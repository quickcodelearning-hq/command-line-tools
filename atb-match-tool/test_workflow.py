import contextlib, copy, io, json, os, shutil, subprocess, sys, tempfile, unittest, wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import matcher as m
m.dependencies()


class DefaultWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)/'Book '; self.root.mkdir()
        self.previous=Path.cwd(); os.chdir(self.root); self.addCleanup(os.chdir,self.previous)
        self.stdout=io.StringIO(); self.stderr=io.StringIO()
    def inputs(self):
        folder=self.root/'Episode '; folder.mkdir()
        v=folder/'clip.MP4'; a=self.root/'recording.WAV'
        v.write_bytes(b'video'); a.write_bytes(b'audio')
        return v,a
    def run_default(self):
        with contextlib.redirect_stdout(self.stdout),contextlib.redirect_stderr(self.stderr):
            return m.run_default()
    def fake_scan(self,args,uncertain=False):
        v,a=self.v,self.a
        data={'version':2,'video_root':str(self.root),'output_dir':str(self.root/'MatchedFiles'),'scan_state':'complete',
              'videos':[dict(path=str(v),fingerprint=m.fingerprint(v),status='matched',duration=12.,match=dict(audio=str(a),offset_seconds=0.,coverage_fraction=1.,video_coverage_seconds=[0.,12.]))],
              'audios':[dict(path=str(a),fingerprint=m.fingerprint(a),status='matched',duration=12.)]}
        if uncertain:
            second=v.parent/'uncertain.MP4'; second.write_bytes(b'uncertain')
            data['videos'].append(dict(path=str(second),fingerprint=m.fingerprint(second),status='uncertain'))
        m.plan_layout(data); m.reports(self.root/'MatchedFiles'/'analysis.json',data)
        return 3 if uncertain else 0
    def test_existing_output_all_types_rejected_before_processing(self):
        for kind in ('directory','file','symlink','broken-symlink'):
            with self.subTest(kind=kind):
                out=self.root/'MatchedFiles'
                if kind=='directory': out.mkdir(); (out/'keep').write_text('keep')
                elif kind=='file': out.write_text('keep')
                elif kind=='symlink': out.symlink_to(self.root,target_is_directory=True)
                else: out.symlink_to(self.root/'missing')
                with patch.object(m,'dependencies',side_effect=AssertionError('dependency check occurred')),patch.object(m,'inventory',side_effect=AssertionError('scanned')),patch.object(m,'scan',side_effect=AssertionError('processed')):
                    self.assertEqual(self.run_default(),2)
                self.assertIn(m.EXISTS_MESSAGE,self.stderr.getvalue())
                if out.is_symlink() or out.is_file(): out.unlink()
                else: self.assertEqual((out/'keep').read_text(),'keep'); shutil.rmtree(out)
    def test_missing_dependencies_no_output(self):
        self.inputs()
        with patch.object(m.shutil,'which',return_value=None): self.assertEqual(self.run_default(),2)
        self.assertFalse((self.root/'MatchedFiles').exists())
        with patch.object(m.shutil,'which',return_value='/tool'),patch.object(m,'dependencies',side_effect=ImportError('numpy missing')):
            self.assertEqual(self.run_default(),2)
        self.assertFalse((self.root/'MatchedFiles').exists())
    def test_missing_media_no_output(self):
        with patch.object(m.shutil,'which',return_value='/tool'),patch.object(m,'dependencies'):
            self.assertEqual(self.run_default(),2)
            (self.root/'clip.mp4').write_bytes(b'video')
            self.assertEqual(self.run_default(),2)
        self.assertFalse((self.root/'MatchedFiles').exists())
    def test_confirmed_copies_despite_uncertainty(self):
        self.v,self.a=self.inputs()
        with patch.object(m,'scan',side_effect=lambda a:self.fake_scan(a,uncertain=True)):
            self.assertEqual(self.run_default(),3)
        folder=self.root/'MatchedFiles'/'Episode '
        self.assertEqual({p.name for p in folder.iterdir()},{'M1_clip.MP4','M1_recording.WAV'})
        self.assertIn('Uncertain videos: 1',self.stdout.getvalue())
        self.assertIn('Copies successfully verified: 2',self.stdout.getvalue())
        self.assertIn('Copy failures: 0',self.stdout.getvalue())
    def test_fatal_scan_does_not_copy(self):
        self.inputs()
        with patch.object(m,'scan',side_effect=ValueError('fatal matching error')),patch.object(m,'copy_report') as c:
            self.assertEqual(self.run_default(),2); c.assert_not_called()
        self.assertTrue((self.root/'MatchedFiles').is_dir())
        self.assertIn('No completed analysis',self.stderr.getvalue())
    def test_incomplete_scan_report_never_copied(self):
        self.v,self.a=self.inputs()
        def incomplete(args):
            self.fake_scan(args)
            p=self.root/'MatchedFiles'/'analysis.json'; d=json.loads(p.read_text()); d['scan_state']='failed'; m.reports(p,d)
            return 3
        with patch.object(m,'scan',side_effect=incomplete),patch.object(m,'copy_report') as c:
            self.assertEqual(self.run_default(),2); c.assert_not_called()
        with self.assertRaisesRegex(ValueError,'incomplete'):
            m.copy_report(SimpleNamespace(report=str(self.root/'MatchedFiles'/'analysis.json')))
        self.assertIn('NEW output directory',self.stderr.getvalue())
    def test_copy_verification_failure_retains_report_and_resume_command(self):
        self.v,self.a=self.inputs()
        with patch.object(m,'scan',side_effect=self.fake_scan),patch.object(m,'verified_copy',side_effect=ValueError('Checksum mismatch')):
            self.assertEqual(self.run_default(),3)
        self.assertIn('Copy failures: 2',self.stdout.getvalue())
        self.assertIn('Resume copies:',self.stderr.getvalue())
        d=json.loads((self.root/'MatchedFiles'/'analysis.json').read_text())
        self.assertEqual(d['summary']['Errors'],2)
    def test_atomic_reservation_race_loser_leaves_competitor_untouched(self):
        self.inputs(); real_mkdir=Path.mkdir
        def race(path,*a,**kw):
            if path==Path.cwd()/'MatchedFiles':
                real_mkdir(path); (path/'competitor').write_text('keep')
                raise FileExistsError(str(path))
            return real_mkdir(path,*a,**kw)
        with patch.object(Path,'mkdir',race),patch.object(m,'scan') as scan:
            self.assertEqual(self.run_default(),2); scan.assert_not_called()
        self.assertEqual((self.root/'MatchedFiles'/'competitor').read_text(),'keep')
    def test_interrupted_inspection_retains_report_and_blocks_copy(self):
        self.inputs()
        with patch.object(m,'probe',side_effect=KeyboardInterrupt): self.assertEqual(self.run_default(),130)
        p=self.root/'MatchedFiles'/'analysis.json'; self.assertEqual(json.loads(p.read_text())['scan_state'],'interrupted')
        self.assertIn('NEW output directory',self.stderr.getvalue())
        with self.assertRaisesRegex(ValueError,'incomplete'): m.copy_report(SimpleNamespace(report=str(p)))
    def test_wrapper_rejects_existing_output_even_without_python_environment(self):
        tool=self.root/'tool'; tool.mkdir()
        wrapper=tool/'atb-match'; shutil.copy2(Path(m.__file__).parent/'atb-match',wrapper)
        (self.root/'MatchedFiles').mkdir()
        r=subprocess.run(['/bin/zsh',str(wrapper)],cwd=self.root,capture_output=True,text=True)
        self.assertEqual(r.returncode,2); self.assertEqual(r.stderr.strip(),m.EXISTS_MESSAGE)

    def test_explicit_cli_commands_remain_available(self):
        for command in (['help'], ['doctor'], ['scan','--help'], ['copy','--help']):
            r=subprocess.run([sys.executable,str(Path(m.__file__).resolve()),*command],cwd=self.root,capture_output=True,text=True)
            self.assertEqual(r.returncode,0,r.stderr)
            self.assertFalse((self.root/'MatchedFiles').exists())

    def test_noarg_cli_dispatch_and_explicit_help(self):
        with patch.object(sys,'argv',['atb-match']),patch.object(m,'run_default',return_value=7) as run:
            self.assertEqual(m.main(),7); run.assert_called_once()
        with contextlib.redirect_stdout(io.StringIO()) as out,patch.object(sys,'argv',['atb-match','help']),patch.object(m,'run_default') as run:
            self.assertEqual(m.main(),0); run.assert_not_called()
        self.assertIn('without arguments',out.getvalue())


@unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'),'FFmpeg required')
class RealTemporaryMediaTest(unittest.TestCase):
    def test_end_to_end_default_with_temporary_media(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/'Raw files '; root.mkdir(); episode=root/'Episode '; episode.mkdir()
            # Unique speech-band-like noise; independent decoder/resampling path for video audio.
            x=m.np.random.default_rng(11).normal(0,.12,16000*16)
            raw=root/'recording.WAV'
            with wave.open(str(raw),'wb') as w:
                w.setparams((1,2,16000,0,'NONE','not compressed'))
                w.writeframes((x*32767).astype('<i2').tobytes())
            video=episode/'clip.MP4'
            subprocess.run(['ffmpeg','-v','error','-nostdin','-f','lavfi','-i','color=c=black:s=16x16:r=10:d=12','-ss','2','-i',str(raw),'-t','12','-c:v','libx264','-c:a','aac',str(video)],check=True,capture_output=True)
            script=Path(m.__file__).resolve()
            result=subprocess.run([sys.executable,str(script)],cwd=root,capture_output=True,text=True)
            self.assertEqual(result.returncode,0,result.stderr+'\n'+result.stdout+'\n'+(root/'MatchedFiles'/'analysis.txt').read_text())
            folder=root/'MatchedFiles'/'Episode '
            self.assertEqual(m.digest(folder/'M1_clip.MP4'),m.digest(video))
            self.assertEqual(m.digest(folder/'M1_recording.WAV'),m.digest(raw))
            d=json.loads((root/'MatchedFiles'/'analysis.json').read_text())
            self.assertEqual(d['scan_state'],'complete'); self.assertEqual(d['summary']['Copies successfully verified'],2)
            self.assertAlmostEqual(d['videos'][0]['match']['offset_seconds'],2.,places=1)
            second=subprocess.run([sys.executable,str(script)],cwd=root,capture_output=True,text=True)
            self.assertEqual(second.returncode,2); self.assertEqual(second.stderr.strip(),m.EXISTS_MESSAGE)

if __name__=='__main__': unittest.main()
