"""Native allocation failures must shrink a batch without losing its checkpoint."""
import contextlib
import errno
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import numpy as np
from pipeline import phase3
from pipeline.asr_batch import is_out_of_memory


def line(start,end,text):
    return dict(start=start,end=end,text=text,timing=dict(method='whisper_words',status='review',
        reasons=['fixture'],words=[],review_range=[start,end],source_segment=[start,end]))


class AsrMemoryTests(unittest.TestCase):
    def run_asr(self,folder,batch=4):
        return phase3.transcribe_segments(None,np.zeros(8*16000,dtype=np.float32),16000,
            [(0,1),(2,3),(4,5),(6,7)],0,'zh',5,folder,'game',pack_gap=0,
            dedup_window=0,batch_size=batch,checkpoint_key='source')

    def test_classifier_accepts_native_allocations_but_rejects_disk_and_input_errors(self):
        for error in [MemoryError('bad allocation'),MemoryError(),RuntimeError('std::bad_alloc'),
                      RuntimeError('CUDA out of memory'),RuntimeError('DefaultCPUAllocator: not enough memory'),
                      OSError(errno.ENOMEM,'Cannot allocate memory')]:
            with self.subTest(error=repr(error)):self.assertTrue(is_out_of_memory(error))
        for error in [ValueError('bad allocation'),RuntimeError('bad model input'),OSError(errno.ENOSPC,'No space left on device')]:
            with self.subTest(error=repr(error)):self.assertFalse(is_out_of_memory(error))

    def test_memory_error_discards_partial_rows_and_halves_batch(self):
        sizes=[]
        def batch(model,data,clips,*args):
            sizes.append(len(clips))
            yield line(clips[0][0],clips[0][1],str(clips[0][0]))
            if len(clips)>2:raise MemoryError('bad allocation')
            for start,end in clips[1:]:yield line(start,end,str(start))
        with tempfile.TemporaryDirectory() as folder,patch.object(phase3,'transcribe_batch',side_effect=batch),patch.object(phase3,'release_torch_cache'),contextlib.redirect_stdout(io.StringIO()):
            result=self.run_asr(folder)
            checkpoint=json.loads((Path(folder)/'game_checkpoint.json').read_text(encoding='utf8'))
            errors=[json.loads(line) for line in (Path(folder)/'game_errors.jsonl').read_text(encoding='utf8').splitlines()]
        self.assertEqual(sizes,[4,2,2]);self.assertEqual([row['start'] for row in result],[0,2,4,6])
        self.assertEqual(checkpoint['offset'],4);self.assertEqual(checkpoint['effective_batch_size'],2)
        self.assertTrue(errors[0]['retry']);self.assertEqual(errors[0]['error_type'],'MemoryError');self.assertIn('memory',errors[0])

    def test_bad_allocation_reduces_to_serial_without_changing_model_settings(self):
        sizes=[]
        def batch(model,data,clips,*args):sizes.append(len(clips));raise MemoryError('bad allocation')
        with tempfile.TemporaryDirectory() as folder,patch.object(phase3,'transcribe_batch',side_effect=batch),patch.object(phase3,'transcribe_wav',return_value=[line(0,1,'ok')]) as serial,patch.object(phase3,'release_torch_cache'),contextlib.redirect_stdout(io.StringIO()):
            result=self.run_asr(folder)
            cp=json.loads((Path(folder)/'game_checkpoint.json').read_text(encoding='utf8'))
        self.assertEqual(sizes,[4,2]);self.assertEqual(serial.call_count,4)
        self.assertEqual([r['start'] for r in result],[0,2,4,6]);self.assertEqual(cp['effective_batch_size'],1)
        self.assertTrue(all(call.args[2:] == ('zh',5) for call in serial.call_args_list))

    def test_downgrade_persists_before_retry_and_resume_keeps_original_requested_key(self):
        seen=[]
        def interrupted(model,data,clips,*args):
            seen.append(clips)
            if len(clips)==4:raise MemoryError('bad allocation')
            # A non-memory interruption after the downgrade must leave batch=2 on disk.
            raise ValueError('interrupted after fallback')
        with tempfile.TemporaryDirectory() as folder,patch.object(phase3,'release_torch_cache'),contextlib.redirect_stdout(io.StringIO()):
            with patch.object(phase3,'transcribe_batch',side_effect=interrupted):
                with self.assertRaisesRegex(ValueError,'after fallback'):self.run_asr(folder)
            saved=json.loads((Path(folder)/'game_checkpoint.json').read_text(encoding='utf8'))
            self.assertEqual(saved['offset'],0);self.assertEqual(saved['effective_batch_size'],2)
            def success(model,data,clips,*args):
                self.assertLessEqual(len(clips),2)
                return [line(a,b,str(a)) for a,b in clips]
            with patch.object(phase3,'transcribe_batch',side_effect=success):result=self.run_asr(folder)
            final=json.loads((Path(folder)/'game_checkpoint.json').read_text(encoding='utf8'))
        self.assertEqual(saved['key'],final['key']);self.assertEqual([r['start'] for r in result],[0,2,4,6])

    def test_retry_releases_temporary_buffers_retained_by_failed_native_frames(self):
        import weakref
        buffers=[]
        def batch(model,data,clips,*args):
            if len(clips)==4:
                temporary=np.ones(65536,dtype=np.float32)
                buffers.append(weakref.ref(temporary))
                raise MemoryError('bad allocation')
            self.assertTrue(all(ref() is None for ref in buffers))
            return [line(a,b,str(a)) for a,b in clips]
        with tempfile.TemporaryDirectory() as folder,patch.object(phase3,'transcribe_batch',side_effect=batch),patch.object(phase3,'release_torch_cache'),contextlib.redirect_stdout(io.StringIO()):
            result=self.run_asr(folder)
        self.assertEqual(len(result),4);self.assertTrue(all(ref() is None for ref in buffers))

    def test_committed_prefix_survives_memory_failure_in_later_batch(self):
        calls=[]
        def response(model,data,clips,*args):
            calls.append(clips)
            if clips[0][0]>=4:raise MemoryError('bad allocation')
            return [line(a,b,str(a)) for a,b in clips]
        with tempfile.TemporaryDirectory() as folder,patch.object(phase3,'release_torch_cache'),contextlib.redirect_stdout(io.StringIO()):
            with patch.object(phase3,'transcribe_batch',side_effect=response),patch.object(phase3,'transcribe_wav',side_effect=MemoryError('single clip cannot allocate')):
                with self.assertRaisesRegex(MemoryError,'single clip'):self.run_asr(folder,batch=2)
            cp=json.loads((Path(folder)/'game_checkpoint.json').read_text(encoding='utf8'))
            prefix=cp['sentences'];self.assertEqual(cp['offset'],2);self.assertEqual(cp['effective_batch_size'],1)
            with patch.object(phase3,'transcribe_batch',side_effect=AssertionError('must resume serial')),patch.object(phase3,'transcribe_wav',return_value=[line(0,1,'tail')]) as serial:
                result=self.run_asr(folder,batch=2)
            final=json.loads((Path(folder)/'game_checkpoint.json').read_text(encoding='utf8'))
            self.assertEqual(final['sentences'][:2],prefix)
            self.assertEqual(serial.call_count,2);self.assertEqual([r['start'] for r in result],[0,2,4,6])


if __name__=='__main__':unittest.main()
