import os
import subprocess
import sys
import tempfile
import unittest
import uuid

from pipeline.resource_locks import resource_lock


class ResourceLockTests(unittest.TestCase):
    def test_cross_process_exclusion_and_release(self):
        name = 'test-' + uuid.uuid4().hex
        code = ("from pipeline.resource_locks import resource_lock; "
                "import sys; "
                "exec('try:\\n with resource_lock(sys.argv[1], wait=False): pass\\nexcept RuntimeError:\\n sys.exit(3)')")
        def run():
            return subprocess.run([sys.executable, '-c', code, name], capture_output=True).returncode
        with resource_lock(name):
            self.assertEqual(run(), 3)
        self.assertEqual(run(), 0)

    def test_lock_released_after_exception(self):
        name = 'test-' + uuid.uuid4().hex
        with self.assertRaises(ValueError):
            with resource_lock(name):
                raise ValueError()
        with resource_lock(name, wait=False):
            pass


if __name__ == '__main__':
    unittest.main()
