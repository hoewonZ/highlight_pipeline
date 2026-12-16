"""Exercise saving generated previews after adding dialogue and a virtual scene."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import urllib.request


class PreviewStorageHttpTests(unittest.TestCase):
    def test_save_and_reload_supplemented_generated_preview(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            result = work / 'result'
            result.mkdir()
            (result / 'game_sound.json').write_text('{}', encoding='utf-8')
            source = {'schema_version': 1, 'revision': 'generated', 'tracks': [
                {'id': 'pv-generated', 'name': '已生成的预览', 'clips': [
                    {'src': 'sc1', 'track': 'scenes', 'sub': 'gameplay', 'start': 0, 'end': 2}]}]}
            preview = work / 'preview_tracks.json'
            preview.write_text(json.dumps(source), encoding='utf-8')
            process = subprocess.Popen([sys.executable, '-u', '-m', 'pipeline.preview',
                '--serve', '--dir', str(result), '--port', '0'],
                cwd=Path(__file__).resolve().parents[1], stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True, encoding='utf-8')
            try:
                base = process.stdout.readline().strip()
                self.assertTrue(base.startswith('http://127.0.0.1:'), base)
                with urllib.request.urlopen(base + 'data/game_sound.json', timeout=10) as response:
                    self.assertEqual(json.load(response), {})
                for method in ('GET', 'HEAD'):
                    with self.subTest(method=method), self.assertRaises(urllib.error.HTTPError) as caught:
                        urllib.request.urlopen(
                            urllib.request.Request(base + 'pipeline/preview.py', method=method), timeout=10)
                    self.assertEqual(caught.exception.code, 404)
                    caught.exception.close()

                def request(document=None):
                    body = json.dumps(document).encode() if document is not None else None
                    req = urllib.request.Request(base + 'preview-tracks', data=body,
                        headers={'Content-Type': 'application/json'})
                    with urllib.request.urlopen(req, timeout=10) as response:
                        return json.load(response)

                loaded = request()
                clips = loaded['tracks'][0]['clips']
                clips.extend([
                    {'src': 'sp0', 'track': 'voice', 'sub': 'player', 'start': 5, 'end': 6,
                     'label': '手动加入的对白', 'subtitle_override': {'size': 19, 'color': '#33CCFF', 'x': 35, 'y': 80}},
                    {'src': 'virtual-scene:test', 'track': 'scenes', 'sub': 'dialogue',
                     'start': 5, 'end': 6, 'virtual_scene': True, 'virtual_voice_src': 'sp0'},
                    {'src': 'zn0', 'track': 'zones', 'sub': 'ambience', 'start': 4, 'end': 7},
                    {'src': 'preview-split:first-gap', 'track': 'scenes', 'sub': 'gameplay',
                     'start': 2, 'end': 3, 'scene_split': {'source': 'sc1', 'start': 2, 'end': 3}},
                    {'src': 'preview-split:second-gap', 'track': 'scenes', 'sub': 'gameplay',
                     'start': 4, 'end': 5, 'scene_split': {'source': 'sc1', 'start': 4, 'end': 5}}])
                saved = request(loaded)
                reloaded = request()
                self.assertEqual(reloaded['revision'], saved['revision'])
                self.assertEqual(reloaded['tracks'][0]['clips'], clips)
                self.assertEqual(json.loads(preview.read_text(encoding='utf-8'))['tracks'],
                                 reloaded['tracks'])
                # A second save must use the returned revision and preserve the virtual source.
                reloaded['tracks'][0]['clips'][2]['end'] = 6.5
                request(reloaded)
                self.assertEqual(request()['tracks'][0]['clips'][2]['end'], 6.5)
            finally:
                process.terminate()
                process.wait(timeout=10)
                process.stdout.close()
                process.stderr.close()


if __name__ == '__main__':
    unittest.main()
