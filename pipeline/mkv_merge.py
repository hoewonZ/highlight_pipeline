# -*- coding: utf-8 -*-
"""Headless MKV stream-copy concatenation backend."""
import json
import os
import subprocess
import tempfile

NO_CONSOLE = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
FIELDS = ('codec_type', 'codec_name', 'profile', 'width', 'height', 'pix_fmt',
          'r_frame_rate', 'sample_rate', 'channels', 'channel_layout', 'time_base',
          'extradata_hash')


def probe(path):
    result = subprocess.run(['ffprobe', '-v', 'error', '-show_streams', '-show_format',
                             '-show_data_hash', 'sha256', '-of', 'json', path],
                            capture_output=True, text=True, encoding='utf-8', errors='replace',
                            creationflags=NO_CONSOLE, check=True)
    return json.loads(result.stdout)


def check_inputs(paths):
    infos = [probe(path) for path in paths]
    base = infos[0]['streams']
    if not base or not any(s.get('codec_type') == 'video' for s in base):
        raise ValueError('第一个文件没有视频轨道。')
    for path, info in zip(paths[1:], infos[1:]):
        streams = info['streams']
        if len(streams) != len(base):
            raise ValueError(f'{os.path.basename(path)} 的轨道数量与第一个文件不同。')
        for i, (a, b) in enumerate(zip(base, streams)):
            different = [key for key in FIELDS if a.get(key) != b.get(key)]
            if different:
                raise ValueError(f'{os.path.basename(path)} 的第 {i + 1} 条轨道参数不同：{", ".join(different)}。')
    duration = sum(float(info['format']['duration']) for info in infos)
    if duration <= 0:
        raise ValueError('无法获取视频时长。')
    return infos, duration


def merge_files(paths, output, emit, cancelled, attach):
    list_path = None
    try:
        infos, duration = check_inputs(paths)
        counts = {}
        for stream in infos[0]['streams']:
            kind = stream.get('codec_type', 'unknown')
            counts[kind] = counts.get(kind, 0) + 1
        detail = '检查通过：' + '，'.join(f'{kind} {count} 条' for kind, count in counts.items()) + f'；总时长约 {duration / 60:.1f} 分钟。\n轨道顺序及编码参数一致，将直接复制所有轨道。'
        emit(('detail', detail))
        if cancelled():
            raise InterruptedError('已取消。')
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', newline='\n', suffix='.ffconcat', delete=False) as f:
            list_path = f.name
            for path in paths:
                # concat 文件使用单引号；文件名中的单引号需要跳出引号并转义。
                escaped = os.path.abspath(path).replace('\\', '/').replace("'", "'\\''")
                f.write(f"file '{escaped}'\n")
        with tempfile.TemporaryFile(mode='w+', encoding='utf-8', errors='replace') as err:
            process = subprocess.Popen(['ffmpeg', '-hide_banner', '-nostdin', '-n', '-f', 'concat', '-safe', '0', '-i', list_path, '-map', '0', '-c', 'copy', '-progress', 'pipe:1', '-nostats', output], stdout=subprocess.PIPE, stderr=err, text=True, encoding='utf-8', errors='replace', creationflags=NO_CONSOLE)
            attach(process)
            if cancelled() and process.poll() is None:
                process.terminate()
            for line in process.stdout:
                if line.startswith('out_time_us='):
                    try:
                        emit(('progress', min(99.9, int(line.split('=', 1)[1]) / 1000000 / duration * 100)))
                    except ValueError:
                        pass
            code = process.wait()
            err.seek(0)
            log = err.read()
        attach(None)
        if cancelled():
            raise InterruptedError('已取消。未完成的输出文件已保留，请手动删除。')
        if code:
            raise RuntimeError('FFmpeg 合并失败：\n' + log[-3000:])
        emit(('done', output))
    except Exception as exc:
        emit(('error', str(exc)))
    finally:
        attach(None)
        if list_path and os.path.exists(list_path):
            os.unlink(list_path)
