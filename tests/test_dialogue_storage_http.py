import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import urllib.request


class DialogueHttpTests(unittest.TestCase):
    def test_annotations_and_preview_hash_survive_save_reload(self):
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as folder:
            result = Path(folder)/'result'
            result.mkdir()
            (result/'speech.json').write_text(json.dumps({'speech': [
                {'start': 1, 'end': 4, 'text': 'test', 'speaker': 'player'}],
                'stats': {'keep': 1}}), encoding='utf-8')
            process = subprocess.Popen([sys.executable, '-u', '-m', 'pipeline.preview', '--serve',
                                        '--dir', str(result), '--port', '0'], cwd=root,
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding='utf-8')
            try:
                base = process.stdout.readline().strip()
                self.assertTrue(base.startswith('http://127.0.0.1:'), base)

                def request(route, data=None, origin=None):
                    headers = {'Content-Type': 'application/json'}
                    if origin:
                        headers['Origin'] = origin
                    body = json.dumps(data).encode() if data is not None else None
                    with urllib.request.urlopen(urllib.request.Request(base+route, data=body, headers=headers), timeout=10) as response:
                        return json.load(response)

                loaded = request('speech-document')
                loaded['document']['players'] = [{'id': 1, 'name': 'Player One'}]
                loaded['document']['speech'][0].update(player_id=1, emotion='focused')
                saved = request('speech-document', loaded)
                self.assertEqual(request('speech-document')['document']['speech'][0]['emotion'], 'focused')
                track = dict(id='pv1', name='test', dialogue_hash=saved['dialogue_hash'], hidden=[], expanded=[],
                             clips=[dict(src='sp0', track='voice', sub='player', start=2, end=3,
                                         player_id=1, player_name='Player One', emotion='focused')])
                request('preview-tracks', dict(schema_version=1, revision='', tracks=[track]))
                restored = request('preview-tracks')['tracks'][0]
                self.assertEqual(restored['dialogue_hash'], saved['dialogue_hash'])
                self.assertEqual(restored['clips'][0]['start'], 2)
                saved['document']['speech'][0]['emotion'] = 'happy'
                second = request('speech-document', saved)
                self.assertNotEqual(restored['dialogue_hash'], second['dialogue_hash'])
                self.assertEqual(request('preview-tracks')['tracks'][0]['clips'][0]['emotion'], 'focused')
                with self.assertRaises(urllib.error.HTTPError) as conflict:
                    request('speech-document', loaded)
                self.assertEqual(conflict.exception.code, 409)
                with self.assertRaises(urllib.error.HTTPError) as denied:
                    request('speech-document', second, 'http://different.example')
                self.assertEqual(denied.exception.code, 403)
                synced = request('speech-document', dict(revision=second['revision'], text_updates=[
                    dict(src='sp0', text='edited preview text', expected_text='test')]))
                row = request('speech-document')['document']['speech'][0]
                self.assertEqual(row['text'], 'edited preview text')
                self.assertEqual((row['start'], row['end'], row['emotion']), (1, 4, 'happy'))
                self.assertEqual(request('preview-tracks')['tracks'][0]['clips'][0]['emotion'], 'focused')
                self.assertNotEqual(synced['dialogue_hash'], second['dialogue_hash'])
                with self.assertRaises(urllib.error.HTTPError) as conflict:
                    request('speech-document', dict(revision=second['revision'], text_updates=[
                        dict(src='sp0', text='stale edit', expected_text='test')]))
                self.assertEqual(conflict.exception.code, 409)
            finally:
                process.terminate()
                process.wait(timeout=10)
                process.stdout.close()
                process.stderr.close()


if __name__ == '__main__':
    unittest.main()
