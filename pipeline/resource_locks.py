"""Cross-process resource locks for independent pipeline invocations."""
import contextlib
import hashlib
import os
from pathlib import Path
import tempfile
import time


@contextlib.contextmanager
def resource_lock(name, *, wait=True, task_id=''):
    directory = Path(tempfile.gettempdir()) / 'highlight-pipeline-locks'
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (hashlib.sha256(name.encode('utf-8')).hexdigest() + '.lock')
    with path.open('a+b') as file:
        file.seek(0, os.SEEK_END)
        if file.tell() == 0:
            file.write(b'0')
            file.flush()
        announced = False
        while True:
            try:
                file.seek(0)
                if os.name == 'nt':
                    import msvcrt
                    msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if not wait:
                    raise RuntimeError('工作目录正在被其他任务使用，请使用不同的工作目录或等待任务结束。')
                if not announced:
                    print(f'[调度] 任务 {task_id} 等待资源：{name}', flush=True)
                    announced = True
                time.sleep(0.5)
        try:
            if announced:
                print(f'[调度] 任务 {task_id} 已获得资源：{name}', flush=True)
            yield
        finally:
            file.seek(0)
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(file.fileno(), fcntl.LOCK_UN)
