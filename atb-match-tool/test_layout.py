import contextlib, copy, io, json, tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import matcher as m

class LayoutTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name); self.source=self.root/'Book '
        self.out=self.root/'MatchedFiles'; self.out.mkdir()
        self.report=self.out/'analysis.json'
    def fixture(self, episodes=('121CST01',), shared=False):
        data={'version':1,'video_root':str(self.source),'output_dir':str(self.out),'videos':[],'audios':[]}
        a=self.source/'audio'/'recording.WAV'; a.parent.mkdir(parents=True,exist_ok=True); a.write_bytes(b'external audio')
        old_audio=self.out/'shared-audio'/'123456789abc_AUDIO.WAV'; old_audio.parent.mkdir(); old_audio.write_bytes(a.read_bytes())
        data['audios']=[dict(path=str(a),fingerprint=m.fingerprint(a),status='matched',duration=30.,destination=str(old_audio),sha256=m.digest(a),copy_status='verified')]
        names=('B.MP4','A.MP4') if shared else ('A.MP4',)
        for number,episode in enumerate(episodes):
            for name in names:
                v=self.source/episode/name; v.parent.mkdir(parents=True,exist_ok=True); v.write_bytes((episode+name).encode())
                old=self.out/'episodes'/str(number)/episode/name; old.parent.mkdir(parents=True,exist_ok=True); old.write_bytes(v.read_bytes())
                data['videos'].append(dict(path=str(v),fingerprint=m.fingerprint(v),status='matched',duration=25.,destination=str(old),sha256=m.digest(v),copy_status='verified',match=dict(audio=str(a),offset_seconds=2.,coverage_fraction=1.,video_coverage_seconds=[0.,25.],evidence=[{'score':.5}]),candidates=[{'verified':True,'score':.5}]))
        self.report.write_text(json.dumps(data)); return data
    def run_copy(self):
        with contextlib.redirect_stdout(io.StringIO()), patch.object(m,'compare',side_effect=AssertionError('must not rematch')):
            return m.copy_report(SimpleNamespace(report=str(self.report)))
    def test_v1_upgrade_tokens_restart_and_shared_audio(self):
        old=self.fixture(('121CST01','122CST02 '),shared=True)
        self.assertEqual(self.run_copy(),0)
        d=json.loads(self.report.read_text()); self.assertEqual(d['layout_version'],2)
        for episode in ('121CST01','122CST02 '):
            self.assertEqual({p.name for p in (self.out/episode).iterdir()},{'M1_A.MP4','M1_recording.WAV','M2_B.MP4','M2_recording.WAV'})
        self.assertEqual(d['summary']['Copies successfully verified'],8)
        self.assertEqual(len(d['audios'][0]['copies']),4)
        for original,new in zip(old['videos'],d['videos']):
            self.assertEqual(original['match']['evidence'],new['match']['evidence'])
            self.assertTrue(Path(original['destination']).exists())
            self.assertEqual(new['reused_from'],original['destination'])
        self.assertEqual(self.run_copy(),0)
        self.assertEqual(json.loads(self.report.read_text())['summary']['Copies successfully verified'],8)
        text=self.report.with_suffix('.txt').read_text()
        self.assertIn('Superseded generated paths',text); self.assertNotIn('[]',text)
        self.assertIn('Missing audio: beginning 0.000s; end 0.000s',text)
        self.assertTrue((self.out/'shared-audio').exists())  # retained, never removed
    def test_existing_different_destination_refused_before_any_copy(self):
        self.fixture(); target=self.out/'121CST01'; target.mkdir()
        conflict=target/'M1_recording.WAV'; conflict.write_bytes(b'keep me')
        with self.assertRaisesRegex(ValueError,'refusing overwrite'): self.run_copy()
        self.assertEqual(conflict.read_bytes(),b'keep me')
        self.assertFalse((target/'M1_A.MP4').exists())
        self.assertIn('Copy blocked:',self.report.with_suffix('.txt').read_text())
    def test_identical_destination_is_verified(self):
        old=self.fixture(); target=self.out/'121CST01'; target.mkdir()
        p=target/'M1_A.MP4'; p.write_bytes(Path(old['videos'][0]['path']).read_bytes())
        before=p.stat().st_mtime_ns
        self.assertEqual(self.run_copy(),0)
        d=json.loads(self.report.read_text())
        self.assertEqual(d['videos'][0]['copy_status'],'verified-existing')
        self.assertEqual(p.stat().st_mtime_ns,before)
    def test_corrupt_legacy_falls_back_to_original(self):
        old=self.fixture(); Path(old['videos'][0]['destination']).write_bytes(b'bad copy')
        self.assertEqual(self.run_copy(),0)
        d=json.loads(self.report.read_text())
        self.assertEqual(Path(d['videos'][0]['destination']).read_bytes(),Path(old['videos'][0]['path']).read_bytes())
        self.assertTrue(d['copy_warnings'])
        self.assertEqual(Path(old['videos'][0]['destination']).read_bytes(),b'bad copy')
    def test_existing_unprefixed_episode_files_retained_and_reused(self):
        old=self.fixture(); dest=self.out/'121CST01'; dest.mkdir()
        legacy=Path(old['videos'][0]['destination']); legacy.unlink()
        existing=dest/'A.MP4'; existing.write_bytes(Path(old['videos'][0]['path']).read_bytes())
        unrelated=dest/'notes.txt'; unrelated.write_text('keep')
        self.assertEqual(self.run_copy(),0)
        d=json.loads(self.report.read_text()); self.assertEqual(d['videos'][0]['reused_from'],str(existing))
        self.assertIn(str(existing),d['existing_episode_files'])
        self.assertEqual(unrelated.read_text(),'keep')
    def test_same_episode_names_conflict(self):
        d=self.fixture(); v=copy.deepcopy(d['videos'][0]); v['path']=str(self.source/'Other'/'121CST01'/'Other.MP4')
        d['videos'].append(v)
        with self.assertRaisesRegex(ValueError,'Episode folder name conflict'): m.plan_layout(d)
    def test_preview_changes_nothing(self):
        self.fixture(); before=self.report.read_bytes(); paths=set(self.out.rglob('*'))
        with contextlib.redirect_stdout(io.StringIO()) as text:
            self.assertEqual(m.copy_report(SimpleNamespace(report=str(self.report),preview=True)),0)
        self.assertEqual(before,self.report.read_bytes()); self.assertEqual(paths,set(self.out.rglob('*')))
        self.assertIn('Not copied yet',text.getvalue())
    def test_report_missing_start_end_counts_and_errors(self):
        d=self.fixture(); v=d['videos'][0]; v['status']='partial'; v['match'].update(offset_seconds=-1.,coverage_fraction=.8,video_coverage_seconds=[1.,21.])
        m.plan_layout(d)
        text=m.readable_report(d)
        self.assertIn('beginning 1.000s; end 4.000s',text)
        self.assertIn('1.0000s after the video',text)
        self.assertEqual(m.summary(d)['Partially matched videos'],1)
        self.assertEqual(m.summary(d)['Copies successfully verified'],0)
        v.update(copy_status='error',copy_error='disk full')
        self.assertIn('Error: disk full',m.readable_report(d)); self.assertEqual(m.summary(d)['Errors'],1)
        m.reports(self.report,d)
        self.assertIn('missing_end_seconds',self.report.with_suffix('.csv').read_text())
    def test_source_changed_blocks_upgrade_copy(self):
        d=self.fixture(); Path(d['videos'][0]['path']).write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError,'Source changed'): self.run_copy()
        self.assertFalse((self.out/'121CST01').exists())
    def test_symlink_episode_refused(self):
        self.fixture(); external=self.root/'outside'; external.mkdir()
        (self.out/'121CST01').symlink_to(external,target_is_directory=True)
        with self.assertRaisesRegex(ValueError,'Unsafe output path'): self.run_copy()
        self.assertEqual(list(external.iterdir()),[])


class ExtraSafetyTests(unittest.TestCase):
    setUp = LayoutTests.setUp
    fixture = LayoutTests.fixture
    run_copy = LayoutTests.run_copy
    def test_checksum_baseline_detects_content_change_with_restored_metadata(self):
        import os
        d=self.fixture(); src=Path(d['videos'][0]['path']); st=src.stat()
        src.write_bytes(b'x'*st.st_size); os.utime(src,ns=(st.st_atime_ns,st.st_mtime_ns))
        with self.assertRaisesRegex(ValueError,'Source content changed'): self.run_copy()
        self.assertFalse((self.out/'121CST01').exists())
    def test_report_symlink_never_overwrites_another_file(self):
        d=self.fixture(); m.plan_layout(d)
        target=self.root/'keep.txt'; target.write_text('keep')
        self.report.with_suffix('.txt').symlink_to(target)
        with self.assertRaisesRegex(ValueError,'report symlink'): m.reports(self.report,d)
        self.assertEqual(target.read_text(),'keep')

if __name__=='__main__': unittest.main()
