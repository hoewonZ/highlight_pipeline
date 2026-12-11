"""Atomic result publication under transient locks and permanent disk failures."""
import contextlib
import ctypes
import errno
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from pipeline.common import read_json, write_json
from pipeline.checkpoints import ResultPublisher, load_checkpoint


def access_denied():
    exc = PermissionError('模拟Windows拒绝访问')
    exc.winerror = 5
    return exc


class JsonPublicationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'scenes.json'
        write_json(self.path, {'old': True})
        self.logs = io.StringIO()
        self.redirect = contextlib.redirect_stdout(self.logs)
        self.redirect.__enter__()
        self.addCleanup(self.redirect.__exit__, None, None, None)

    def test_transient_windows_denial_retries_and_recovers(self):
        replace = os.replace
        with patch('pipeline.common.os.replace', side_effect=[access_denied(), access_denied(), None]) as call, \
                patch('pipeline.common.time.sleep') as sleep:
            # Perform the final real replacement after inspecting intermediate state.
            def attempt(source, target):
                self.assertEqual(read_json(target), {'old': True})
                if call.call_count < 3:
                    raise access_denied()
                replace(source, target)
            call.side_effect = attempt
            write_json(self.path, {'new': True})
        self.assertEqual(read_json(self.path), {'new': True})
        self.assertEqual(sleep.call_count, 2)
        self.assertIn('重试后保存成功', self.logs.getvalue())
        self.assertFalse(list(self.path.parent.glob('.json-*.tmp')))

    def test_persistent_denial_is_bounded_and_preserves_old_document(self):
        failure = access_denied()
        with patch('pipeline.common.os.replace', side_effect=failure) as call, \
                patch('pipeline.common.time.sleep') as sleep:
            with self.assertRaises(PermissionError) as caught:
                write_json(self.path, {'new': True})
        self.assertIs(caught.exception, failure)
        self.assertEqual(call.call_count, 8)
        self.assertEqual(sleep.call_count, 7)
        self.assertEqual(read_json(self.path), {'old': True})
        self.assertIn('保存失败', self.logs.getvalue())
        self.assertFalse(list(self.path.parent.glob('.json-*.tmp')))

    def test_disk_full_is_not_retried(self):
        with patch('pipeline.common.os.replace', side_effect=OSError(errno.ENOSPC, 'disk full')), \
                patch('pipeline.common.time.sleep') as sleep:
            with self.assertRaises(OSError):
                write_json(self.path, {'new': True})
        sleep.assert_not_called()
        self.assertEqual(read_json(self.path), {'old': True})
        self.assertIn('磁盘空间不足', self.logs.getvalue())

    def test_cleanup_failure_does_not_hide_write_failure(self):
        failure = RuntimeError('serialization failed')
        unlink = os.unlink
        with patch('pipeline.common.json.dump', side_effect=failure), \
                patch('pipeline.common.os.unlink', side_effect=PermissionError('locked')):
            with self.assertRaises(RuntimeError) as caught:
                write_json(self.path, {'new': True})
        self.assertIs(caught.exception, failure)
        self.assertIn('清理警告', self.logs.getvalue())
        for item in self.path.parent.glob('.json-*.tmp'):
            unlink(item)

    def test_background_error_is_propagated_without_masking_body_error(self):
        save_error = access_denied()
        body_error = ValueError('original classification error')
        with patch('pipeline.checkpoints.write_json', side_effect=save_error):
            with self.assertRaises(ValueError) as caught:
                with ResultPublisher(self.path) as publisher:
                    publisher.submit({'new': True})
                    # Synchronize failure before testing the context exit.
                    with self.assertRaises(PermissionError):
                        publisher.future.result()
                    with self.assertRaises(PermissionError):
                        publisher.submit({'later': True})
                    raise body_error
        self.assertIs(caught.exception, body_error)
        self.assertIn('后台保存失败', self.logs.getvalue())
        with patch('pipeline.checkpoints.write_json', side_effect=save_error):
            with self.assertRaises(PermissionError):
                with ResultPublisher(self.path) as publisher:
                    publisher.submit({'new': True})

    def test_missing_cache_is_quiet_but_corruption_is_explained(self):
        self.assertEqual(load_checkpoint(self.path.parent / 'absent.json', {}), {})
        self.assertEqual(self.logs.getvalue(), '')
        self.path.write_text('{broken', encoding='utf-8')
        self.assertEqual(load_checkpoint(self.path, {}), {})
        self.assertIn('断点警告', self.logs.getvalue())

    @unittest.skipUnless(os.name == 'nt', 'Windows file sharing semantics')
    def test_real_windows_reader_without_delete_sharing(self):
        from ctypes import wintypes
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                      ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        kernel.CreateFileW.restype = wintypes.HANDLE
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.CloseHandle.restype = wintypes.BOOL
        handle = kernel.CreateFileW(str(self.path), 0x80000000, 1, None, 3, 0, None)
        self.assertNotEqual(handle, wintypes.HANDLE(-1).value)
        replace = os.replace
        released = False
        def attempt(source, target):
            nonlocal released
            try:
                replace(source, target)
            except PermissionError:
                self.assertEqual(read_json(target), {'old': True})
                kernel.CloseHandle(handle)
                released = True
                raise
        try:
            with patch('pipeline.common.os.replace', side_effect=attempt), \
                    patch('pipeline.common.time.sleep'):
                write_json(self.path, {'new': True})
            self.assertTrue(released, 'The reader must cause a real sharing violation')
            self.assertEqual(read_json(self.path), {'new': True})
        finally:
            if not released:
                kernel.CloseHandle(handle)


if __name__ == '__main__':
    unittest.main()
