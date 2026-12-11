"""Exercise cleanup gates, retained-track resume, old pair migration and disk failures."""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import numpy as np
import soundfile as sf
from pipeline import phase3
from pipeline.audio_lifecycle import load_tracks, record_tracks, finish_cleanup, remove_files
from pipeline.audio_cache import file_identity, cache_record, ANALYSIS_PCM_VERSION
from pipeline.checkpoints import phase3_key
from pipeline.common import write_json
from pipeline.config import make_config, AUDIO_ANALYSIS_VERSION
from pipeline.echo_cancel import preprocessing_signature


class LifecycleTests(unittest.TestCase):
    def test_pre_timestamp_analysis_cannot_be_adopted(self):
        from pipeline.audio_lifecycle import adopt_legacy_tracks
        for index, path in [(0, self.game), (1, self.voice)]:
            cache_record(str(path)+'.cache.json', dict(source=file_identity(self.video),
                track=index, sr=16000, channels=1, codec='pcm_s16le', version=1), [path])
        self.p3['voice']['separate'] = False
        self.assertIsNone(adopt_legacy_tracks(self.cfg, self.p3))
        self.assertTrue(self.voice.exists())

    def test_retained_tracks_expire_when_pcm_clock_changes(self):
        record_tracks(self.cfg, self.p3, str(self.voice), str(self.game), [])
        self.assertIsNotNone(load_tracks(self.cfg, self.p3))
        with patch('pipeline.audio_cache.ANALYSIS_PCM_VERSION', ANALYSIS_PCM_VERSION + 1):
            self.assertIsNone(load_tracks(self.cfg, self.p3))

    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);self.video=self.root/'source.mkv';self.video.write_bytes(b'video identity fixture')
        self.cfg=make_config(str(self.video),workdir=str(self.root/'work'))
        self.p3=self.cfg['phase3'];self.p3['aec']['enabled']=False;self.p3['player_voice_enabled']=False
        raw=Path(self.cfg['tmp']['raw']);raw.mkdir(parents=True)
        self.voice=raw/'voice_1_16k_mono.wav';self.game=raw/'game_0_16k_mono.wav'
        for p in (self.voice,self.game):sf.write(p,np.full(16000*4,.2),16000,subtype='PCM_16')
        self.tracks={'voice':(1,str(self.voice)),'game':(0,str(self.game))}
        self.calls=[]
        self.quiet=contextlib.redirect_stdout(io.StringIO());self.quiet.__enter__();self.addCleanup(self.quiet.__exit__,None,None,None)

    def separate(self,cmd,*args):
        self.calls.append(cmd)
        target=Path(cmd[cmd.index('-o')+1])/self.p3['demucs']['model']/Path(cmd[-1]).stem
        target.mkdir(parents=True)
        for name in ('vocals.wav','no_vocals.wav'):shutil.copyfile(cmd[-1],target/name)
        return subprocess.CompletedProcess(cmd,0,'','')

    def resolve(self):
        with patch.object(phase3,'_demucs_call',side_effect=self.separate):
            return phase3.resolve_tracks(self.cfg,self.p3,self.tracks)

    def complete(self):
        speech=dict(video=self.cfg['video'],analysis_version=AUDIO_ANALYSIS_VERSION,
            analysis_signature=phase3_key(self.cfg),asr_batch_size=4,speech=[],
            stats=dict(n_speech=0,n_player=0,n_npc=0,n_timing_review=0,player_sec=0,npc_sec=0),
            reference_aec=dict(signature=preprocessing_signature(self.cfg)))
        write_json(self.cfg['paths']['speech'],speech)
        write_json(self.cfg['paths']['game_sound'],dict(video=self.cfg['video'],zones=[],stats=dict(n_zones=0,zone_seconds={})))
        for tag in ('voice','game'):
            write_json(Path(self.cfg['tmp']['asr_tmp'])/(tag+'_timing_review.json'),dict(n_sentences=0,n_review=0,sentences=[]))

    def test_split_success_removes_resample_and_background_then_stage_commit_removes_upstream(self):
        voice,game=self.resolve();self.assertEqual(len(self.calls),1)
        sep=Path(self.cfg['tmp']['sep']);self.assertFalse(list(sep.glob('*_44k_stereo.wav')))
        self.assertFalse(list(sep.rglob('no_vocals.wav')))
        self.assertTrue(self.voice.exists(),'raw input is needed until the full stage commits')
        self.assertEqual(finish_cleanup(self.cfg,self.p3),[])
        self.complete();deleted=finish_cleanup(self.cfg,self.p3)
        self.assertEqual({r['path'] for r in deleted},{os.path.normcase(str(self.voice.resolve()))})
        self.assertFalse(self.voice.exists());self.assertTrue(Path(voice).exists());self.assertTrue(Path(game).exists())
        with patch.object(phase3,'_prepare_source_tracks',side_effect=AssertionError('no upstream rebuild')),patch.object(phase3,'_demucs_separate',side_effect=AssertionError('no inference')):
            retained=phase3.resolve_tracks(self.cfg,self.p3)
            self.assertEqual([Path(p).resolve() for p in retained],[Path(p).resolve() for p in (voice,game)])
        self.p3['asr']['beam_size']+=1
        self.assertIsNotNone(load_tracks(self.cfg,self.p3),'ASR changes do not invalidate preprocessing')

    def test_capacity_sources_removed_only_after_commit_and_resume_does_not_recreate_them(self):
        with patch.object(phase3,'_WAV_SAFE_BYTES',44100*4*3):voice,game=self.resolve()
        self.assertIsInstance(voice,list);self.assertEqual(len(voice),2)
        parts=Path(self.cfg['tmp']['sep'])/'voice1_parts'
        self.assertEqual(len(list(parts.glob('source_*.wav'))),2)
        self.complete();finish_cleanup(self.cfg,self.p3)
        self.assertFalse(list(parts.glob('source_*.wav')))
        with patch.object(phase3,'_prepare_source_tracks',side_effect=AssertionError('no extraction')):
            retained=phase3.resolve_tracks(self.cfg,self.p3)
        self.assertEqual([Path(p).resolve() for p in retained[0]],[Path(p).resolve() for p in voice])
        self.assertEqual(sum(sf.info(p).frames for p in voice),44100*4)

    def test_source_or_parameters_changed_invalidates_retained_audio_and_blocks_cleanup(self):
        self.resolve();self.complete()
        self.p3['voice']['separate']=False
        self.assertIsNone(load_tracks(self.cfg,self.p3))
        self.assertEqual(finish_cleanup(self.cfg,self.p3),[]);self.assertTrue(self.voice.exists())
        self.p3['voice']['separate']=True
        self.video.write_bytes(b'new source')
        self.assertIsNone(load_tracks(self.cfg,self.p3))
        self.assertEqual(finish_cleanup(self.cfg,self.p3),[]);self.assertTrue(self.voice.exists())

    def test_corrupt_final_audio_or_uncommitted_result_never_releases_upstream(self):
        voice,game=self.resolve();self.complete();Path(voice).write_bytes(b'broken')
        self.assertIsNone(load_tracks(self.cfg,self.p3));self.assertEqual(finish_cleanup(self.cfg,self.p3),[])
        self.assertTrue(self.voice.exists())

    def test_marker_commit_failure_preserves_upstream(self):
        with patch('pipeline.audio_lifecycle.write_json',side_effect=OSError('commit failed')):
            with self.assertRaisesRegex(OSError,'commit failed'):self.resolve()
        self.assertTrue(self.voice.exists());self.assertTrue(self.game.exists())
        self.assertFalse((Path(self.cfg['tmp_dir'])/'retained_audio.json').exists())

    def test_old_pair_migrates_without_inference_and_missing_background_does_not_invalidate_vocals(self):
        sep=str(Path(self.cfg['tmp']['sep']))
        with patch.object(phase3,'_demucs_call',side_effect=self.separate):
            voice,bg=phase3._demucs_separate(str(self.voice),sep,self.p3,'legacy')
        self.assertTrue(Path(bg).exists());self.assertEqual(len(self.calls),1)
        with patch.object(phase3,'_demucs_call',side_effect=AssertionError('must migrate')):
            adopted=phase3._demucs_separate(str(self.voice),sep,self.p3,'legacy',keep_background=False)
            self.assertEqual(adopted,(voice,None));self.assertFalse(Path(bg).exists())
            self.assertEqual(phase3._demucs_separate(str(self.voice),sep,self.p3,'legacy',keep_background=False),adopted)

    def test_cleanup_preserves_modified_inputs_protected_outputs_and_external_files(self):
        original=file_identity(self.voice);self.voice.write_bytes(b'changed after marker')
        outside=self.root/'external.wav';outside.write_bytes(b'keep')
        deleted=remove_files([original,file_identity(outside),file_identity(self.game)],self.cfg['tmp_dir'],[self.game])
        self.assertEqual(deleted,[]);self.assertTrue(self.voice.exists());self.assertTrue(outside.exists());self.assertTrue(self.game.exists())

    def test_old_chunk_pair_is_reused_as_vocals_only_and_unused_cached_stem_is_removed(self):
        inp=self.root/'stereo.wav';sf.write(inp,np.full((44100*4,2),.2),44100,subtype='PCM_16')
        out=self.root/'chunk-output';outputs=[str(out/n) for n in ('vocals.wav','no_vocals.wav')]
        with patch.object(phase3,'_demucs_call',side_effect=self.separate),patch.object(phase3,'_demucs_chunk_limit',return_value=44100*2):
            phase3._demucs_chunks(str(inp),outputs,'htdemucs','cpu',str(self.root/'log'),'test')
        count=len(self.calls)
        with patch.object(phase3,'_demucs_call',side_effect=AssertionError('must reuse pair chunks')):
            phase3._demucs_chunks(str(inp),outputs[:1],'htdemucs','cpu',str(self.root/'log'),'test')
        self.assertEqual(len(self.calls),count)
        self.assertFalse(list(Path(str(inp)+'.demucs_chunks').rglob('no_vocals.wav')))
        self.assertEqual(sf.info(outputs[0]).frames,44100*4)

    def test_completed_legacy_task_is_adopted_and_cleaned_without_extraction_or_models(self):
        sep=str(Path(self.cfg['tmp']['sep']))
        for index,path in [(0,self.game),(1,self.voice)]:
            cache_record(str(path)+'.cache.json',dict(source=file_identity(self.video),track=index,sr=16000,channels=1,codec='pcm_s16le',version=ANALYSIS_PCM_VERSION),[path])
        with patch.object(phase3,'_demucs_call',side_effect=self.separate):
            voice,bg=phase3._demucs_separate(str(self.voice),sep,self.p3,'voice1')
        # Simulate a completed older task with no retained-track marker.
        self.complete()
        with patch.object(phase3,'sh',side_effect=AssertionError('no extraction')),patch.object(phase3,'_demucs_call',side_effect=AssertionError('no inference')):
            removed=finish_cleanup(self.cfg,self.p3)
        self.assertTrue(removed);self.assertFalse(Path(bg).exists());self.assertFalse(self.voice.exists())
        self.assertTrue(Path(voice).exists());self.assertIsNotNone(load_tracks(self.cfg,self.p3))

    def test_mixed_mode_keeps_both_required_stems_and_reuses_them_after_cleanup(self):
        self.p3['audio']['mixed']=True
        source=self.voice.parent/'track0_16k_mono.wav';shutil.copyfile(self.voice,source)
        self.tracks={'track':(0,str(source))}
        voice,game=self.resolve();self.complete();finish_cleanup(self.cfg,self.p3)
        self.assertFalse(source.exists());self.assertTrue(Path(voice).exists());self.assertTrue(Path(game).exists())
        with patch.object(phase3,'_prepare_source_tracks',side_effect=AssertionError('no extraction')):
            kept=phase3.resolve_tracks(self.cfg,self.p3)
        self.assertEqual([Path(p).resolve() for p in kept],[Path(p).resolve() for p in (voice,game)])

    def test_completed_legacy_capacity_parts_are_adopted_before_upstream_cleanup(self):
        for index,path in [(0,self.game),(1,self.voice)]:
            cache_record(str(path)+'.cache.json',dict(source=file_identity(self.video),track=index,sr=16000,channels=1,codec='pcm_s16le',version=ANALYSIS_PCM_VERSION),[path])
        with patch.object(phase3,'_WAV_SAFE_BYTES',44100*4*3),patch.object(phase3,'_demucs_call',side_effect=self.separate):
            voice,background=phase3._demucs_separate(str(self.voice),self.cfg['tmp']['sep'],self.p3,'voice1')
        self.complete()
        with patch.object(phase3,'_WAV_SAFE_BYTES',44100*4*3),patch.object(phase3,'sh',side_effect=AssertionError('no extraction')),patch.object(phase3,'_demucs_call',side_effect=AssertionError('no inference')):
            removed=finish_cleanup(self.cfg,self.p3)
        self.assertTrue(removed)
        self.assertTrue(all(Path(p).exists() for p in voice))
        self.assertFalse(any(Path(p).exists() for p in background))
        self.assertFalse(list((Path(self.cfg['tmp']['sep'])/'voice1_parts').glob('source_*.wav')))
        self.assertIsNotNone(load_tracks(self.cfg,self.p3))

    def test_superseded_model_outputs_are_retained_until_new_stage_commits(self):
        old_voice,_=self.resolve()
        self.p3['demucs']['model']='other-model'
        new_voice,game=self.resolve()
        self.assertTrue(Path(old_voice).exists(),'old result survives an interrupted replacement run')
        self.complete();finish_cleanup(self.cfg,self.p3)
        self.assertFalse(Path(old_voice).exists());self.assertTrue(Path(new_voice).exists());self.assertTrue(Path(game).exists())
        self.assertIsNotNone(load_tracks(self.cfg,self.p3))

    def test_malformed_marker_cannot_delete_non_audio_or_crash_reuse(self):
        marker=Path(self.cfg['tmp_dir'])/'retained_audio.json';marker.write_text('[]')
        self.assertIsNone(load_tracks(self.cfg,self.p3))
        image=Path(self.cfg['tmp_dir'])/'scene.jpg';image.write_bytes(b'keep image')
        self.assertEqual(remove_files([file_identity(image)],self.cfg['tmp_dir']),[])
        self.assertTrue(image.exists())

    def test_redirected_final_audio_can_be_reused_but_never_deleted_by_task_cleanup(self):
        outside=self.root/'redirected-vocals.wav';shutil.copyfile(self.voice,outside)
        record_tracks(self.cfg,self.p3,str(outside),str(self.game),[self.voice,outside])
        self.complete();finish_cleanup(self.cfg,self.p3)
        self.assertTrue(outside.exists());self.assertFalse(self.voice.exists())
        self.assertIsNotNone(load_tracks(self.cfg,self.p3))

    def test_low_disk_fails_before_inference_and_keeps_inputs(self):
        with patch('pipeline.audio_lifecycle.shutil.disk_usage',return_value=shutil._ntuple_diskusage(100,100,0)),patch.object(phase3,'_demucs_call') as model:
            with self.assertRaisesRegex(OSError,'reuse'):self.resolve()
        model.assert_not_called();self.assertTrue(self.voice.exists());self.assertTrue(self.game.exists())


if __name__=='__main__':unittest.main()
