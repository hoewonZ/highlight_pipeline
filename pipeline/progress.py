"""Progress protocol isolated from console modules cached by older workers."""
import json


def progress(phase, step, current=None, total=None, *, state='running'):
    print('[progress] ' + json.dumps(dict(phase=phase, step=step, current=current,
          total=total, state=state), ensure_ascii=False), flush=True)
