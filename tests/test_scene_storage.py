from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from pipeline.scene_storage import read_scene_storage, save_scene_storage, SceneRevisionConflict


class SceneStorageTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.result=Path(self.temp.name)/'result'
        self.result.mkdir()
        self.path=self.result/'scenes.json'
        self.original={'video':'test.mkv','custom':{'preserve':True},'scenes':[
            {'idx':10,'start':0,'end':5,'category':'gameplay','frames':['scene_010.jpg']}],
            'stats':{'duration_sec':5}}
        self.raw=json.dumps(self.original,ensure_ascii=False).encode('utf-8')
        self.path.write_bytes(self.raw)

    def test_first_save_backs_up_original_then_writes_new_document(self):
        loaded=read_scene_storage(self.result)
        changed=deepcopy(loaded['document'])
        changed['scenes'][0]['category']='cutscene'
        saved=save_scene_storage(self.result,changed,loaded['revision'])
        self.assertTrue(saved['backup_created'])
        self.assertEqual((self.result/'scenes.json.bak').read_bytes(),self.raw)
        self.assertEqual(read_scene_storage(self.result)['document']['scenes'][0]['category'],'cutscene')
        self.assertEqual(saved['document']['custom'],{'preserve':True})
        self.assertEqual(saved['document']['stats']['n_scenes'],1)
        self.assertEqual(saved['document']['next_scene_idx'],11)

    def test_subsequent_save_keeps_first_backup(self):
        first=save_scene_storage(self.result,self.original,read_scene_storage(self.result)['revision'])
        changed=deepcopy(self.original)
        changed['scenes'][0]['category']='black'
        saved=save_scene_storage(self.result,changed,first['revision'])
        self.assertFalse(saved['backup_created'])
        self.assertEqual((self.result/'scenes.json.bak').read_bytes(),self.raw)
        self.assertEqual(read_scene_storage(self.result)['document']['scenes'][0]['category'],'black')

    def test_stale_page_does_not_overwrite_external_changes(self):
        revision=read_scene_storage(self.result)['revision']
        changed=deepcopy(self.original)
        changed['video']='another.mkv'
        self.path.write_text(json.dumps(changed),encoding='utf-8')
        with self.assertRaises(SceneRevisionConflict):
            save_scene_storage(self.result,self.original,revision)
        self.assertEqual(read_scene_storage(self.result)['document']['video'],'another.mkv')
        self.assertFalse((self.result/'scenes.json.bak').exists())

    def test_invalid_document_leaves_source_and_backup_untouched(self):
        invalid=deepcopy(self.original)
        invalid['scenes'][0]['end']=-1
        with self.assertRaises(ValueError):
            save_scene_storage(self.result,invalid,read_scene_storage(self.result)['revision'])
        self.assertEqual(self.path.read_bytes(),self.raw)
        self.assertFalse((self.result/'scenes.json.bak').exists())

    def test_replace_failure_preserves_source_and_valid_backup(self):
        with patch('pipeline.scene_storage.os.replace',side_effect=OSError('locked')):
            with self.assertRaises(OSError):
                save_scene_storage(self.result,self.original,read_scene_storage(self.result)['revision'])
        self.assertEqual(self.path.read_bytes(),self.raw)
        self.assertEqual((self.result/'scenes.json.bak').read_bytes(),self.raw)
        self.assertFalse(list(self.result.glob('*.scenes.tmp')))

    def test_missing_scene_file_can_be_created_for_partial_outputs(self):
        self.path.unlink()
        loaded=read_scene_storage(self.result)
        saved=save_scene_storage(self.result,{'scenes':[]},loaded['revision'])
        self.assertFalse(saved['backup_created'])
        self.assertIsNone(saved['backup_path'])
        self.assertEqual(saved['document']['scenes'],[])


if __name__ == '__main__':
    unittest.main()
