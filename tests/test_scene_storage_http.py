import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import urllib.request


class SceneStorageHttpTests(unittest.TestCase):
    def test_save_endpoint_backup_conflicts_and_invalid_input(self):
        root=Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as folder:
            result=Path(folder)/'result'
            result.mkdir()
            path=result/'scenes.json'
            original=json.dumps({'scenes':[{'idx':1,'start':0,'end':10,'category':'gameplay'}]}).encode()
            path.write_bytes(original)
            process=subprocess.Popen([sys.executable,'-u','-m','pipeline.preview','--serve',
                '--dir',str(result),'--port','0'],cwd=root,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                text=True,encoding='utf-8')
            try:
                base=process.stdout.readline().strip()
                self.assertTrue(base.startswith('http://127.0.0.1:'),base)
                def request(data=None,origin=None):
                    headers={'Content-Type':'application/json'}
                    if origin:headers['Origin']=origin
                    body=json.dumps(data).encode() if data is not None else None
                    with urllib.request.urlopen(urllib.request.Request(base+'scene-document',data=body,headers=headers),timeout=10) as response:
                        return json.load(response)
                loaded=request()
                loaded['document']['scenes'][0]['category']='cutscene'
                first=request(loaded)
                self.assertTrue(first['backup_created'])
                self.assertEqual((result/'scenes.json.bak').read_bytes(),original)
                self.assertEqual(request()['document']['scenes'][0]['category'],'cutscene')
                with self.assertRaises(urllib.error.HTTPError) as conflict:
                    request(loaded)
                self.assertEqual(conflict.exception.code,409)
                loaded=request()
                loaded['document']['scenes'][0]['category']='black'
                second=request(loaded)
                self.assertFalse(second['backup_created'])
                self.assertEqual((result/'scenes.json.bak').read_bytes(),original)
                invalid=request()
                invalid['document']['scenes'][0]['end']=-1
                before=path.read_bytes()
                with self.assertRaises(urllib.error.HTTPError) as bad:
                    request(invalid)
                self.assertEqual(bad.exception.code,400)
                self.assertEqual(path.read_bytes(),before)
                with self.assertRaises(urllib.error.HTTPError) as bad_origin:
                    request(request(),origin='http://different.example')
                self.assertEqual(bad_origin.exception.code,403)
            finally:
                process.terminate()
                process.wait(timeout=10)
                process.stdout.close()
                process.stderr.close()


if __name__ == '__main__':
    unittest.main()
