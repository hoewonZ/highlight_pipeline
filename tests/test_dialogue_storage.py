from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

from pipeline.dialogue_storage import (dialogue_hash, read_dialogue_storage,
                                       apply_annotations, save_dialogue_storage, save_preview_dialogue_text, DialogueRevisionConflict)


class DialogueStorageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.original = {'speech': [{'start': 1, 'end': 3, 'text': '你好', 'speaker': 'player',
                                    'confidence': .93}], 'stats': {'custom': 7}}
        self.path = self.root/'speech.json'
        self.path.write_text(json.dumps(self.original, ensure_ascii=False), encoding='utf-8')
        self.loaded = read_dialogue_storage(self.root)

    def changed(self):
        doc = deepcopy(self.original)
        doc['players'] = [{'id': 1, 'name': '玩家甲', 'color': '#185FA5'}, {'id': 2, 'name': '玩家乙', 'color': '#d85a30'}]
        doc['speech'][0].update(player_id=1, emotion='happy')
        return doc

    def test_group_assignment_override_survives_save_rebind_and_draft(self):
        original = dict(video='game.mkv', player_voice={'count': 2},
                        players=[dict(id=1, name='甲'), dict(id=2, name='乙'), dict(id=3, name='丙')],
                        voice_bindings={'player1': 1},
                        speech=[dict(start=i, end=i + 1, text=str(i), speaker='player1') for i in range(4)])
        incoming = deepcopy(original)
        incoming['speech'][0]['player_override_id'] = 2
        incoming['speech'][1]['player_override_id'] = None
        saved = apply_annotations(original, incoming)
        self.assertEqual([row['player_id'] for row in saved['speech']], [2, None, 1, 1])
        from pipeline.build_jianying import enrich_preview_for_draft
        preview = dict(video='game.mkv', tracks=[dict(clips=[
            dict(track='voice', src=f'sp{i}', start=i, end=i + 1, label=str(i)) for i in range(4)])])
        clips = enrich_preview_for_draft(preview, saved)['tracks'][0]['clips']
        self.assertEqual([clip['player_id'] for clip in clips], [2, None, 1, 1])
        rebound = deepcopy(saved)
        rebound['voice_bindings']['player1'] = 3
        rebound['speech'][1].pop('player_override_id')
        revised = apply_annotations(saved, rebound)
        self.assertEqual([row['player_id'] for row in revised['speech']], [2, 3, 3, 3])
        self.assertNotIn('player_override_id', revised['speech'][1])

    def test_save_only_annotations_and_hash(self):
        doc = self.changed()
        doc['speech'][0]['confidence'] = 0
        saved = save_dialogue_storage(self.root, doc, self.loaded['revision'])
        self.assertEqual(saved['document']['speech'][0]['confidence'], .93)
        self.assertEqual(saved['document']['stats'], self.original['stats'])
        self.assertEqual(saved['document']['players'][0]['color'], '#185fa5')
        self.assertEqual(saved['dialogue_hash'], dialogue_hash(saved['document']))
        self.assertNotEqual(saved['dialogue_hash'], self.loaded['dialogue_hash'])
        saved['document']['speech'][0].update(player_id=2, emotion='speechless')
        again = save_dialogue_storage(self.root, saved['document'], saved['revision'])
        self.assertEqual(again['document']['speech'][0]['player_id'], 2)
        self.assertNotEqual(again['dialogue_hash'], saved['dialogue_hash'])
        again['document']['speech'][0].update(player_id=None, emotion=None)
        cleared = save_dialogue_storage(self.root, again['document'], again['revision'])
        self.assertIsNone(cleared['document']['speech'][0]['emotion'])

    def test_conflict_and_invalid_annotations_leave_file_intact(self):
        raw = self.path.read_bytes()
        with self.assertRaises(DialogueRevisionConflict):
            save_dialogue_storage(self.root, self.changed(), 'stale')
        for field, value in [('player_id', [1, 2]), ('emotion', ['happy', 'angry']),
                             ('player_id', 'missing'), ('emotion', 'invalid'), ('start', 2), ('text', '改写')]:
            with self.subTest(field=field, value=value):
                doc = self.changed()
                doc['speech'][0][field] = value
                with self.assertRaises(ValueError):
                    save_dialogue_storage(self.root, doc, self.loaded['revision'])
        self.assertEqual(self.path.read_bytes(), raw)

    def test_hash_ignores_other_statistics(self):
        doc = self.changed()
        digest = dialogue_hash(doc)
        doc['stats'] = {'new': 99}
        doc['dialogue_hash'] = 'old'
        self.assertEqual(dialogue_hash(doc), digest)

    def test_preview_text_sync_preserves_source_fields_and_checks_revision(self):
        original = deepcopy(self.original)
        original['speech'].append(dict(start=4, end=7, text='NPC对白', speaker='npc'))
        self.path.write_text(json.dumps(original, ensure_ascii=False), encoding='utf-8')
        state = read_dialogue_storage(self.root)
        updates = [dict(src='sp0', text='纠正后的玩家对白', expected_text='你好')]
        saved = save_preview_dialogue_text(self.root, updates, state['revision'])
        expected = deepcopy(original)
        expected['speech'][0]['text'] = updates[0]['text']
        self.assertEqual(saved['document']['speech'], expected['speech'])
        self.assertEqual(saved['document']['stats'], original['stats'])
        self.assertNotEqual(saved['dialogue_hash'], state['dialogue_hash'])
        with self.assertRaises(DialogueRevisionConflict):
            save_preview_dialogue_text(self.root, updates, state['revision'])
        raw = self.path.read_bytes()
        for bad in ([dict(src='sp1', text='改NPC', expected_text='NPC对白')],
                    [dict(src='sp99', text='不存在')],
                    [dict(src='sp0', text=' ', expected_text=updates[0]['text'])],
                    [dict(src='sp0', text='过时修改', expected_text='你好')]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                save_preview_dialogue_text(self.root, bad, saved['revision'])
            self.assertEqual(self.path.read_bytes(), raw)

    def test_player_color_changes_hash_and_invalid_color_is_rejected(self):
        doc = self.changed()
        digest = dialogue_hash(doc)
        doc['players'][0]['color'] = '#00ccaa'
        self.assertNotEqual(dialogue_hash(doc), digest)
        for invalid in ['red', '#000', '#gggggg', None, []]:
            doc['players'][0]['color'] = invalid
            with self.subTest(color=invalid), self.assertRaises(ValueError):
                save_dialogue_storage(self.root, doc, self.loaded['revision'])

    def test_legacy_ids_migrate_with_references_and_keep_existing_numbers(self):
        doc = self.changed()
        doc['players'][0]['id'] = 'player-long-old-id'
        doc['speech'][0]['player_id'] = 'player-long-old-id'
        saved = save_dialogue_storage(self.root, doc, self.loaded['revision'])
        self.assertEqual([p['id'] for p in saved['document']['players']], [3, 2])
        self.assertEqual(saved['document']['speech'][0]['player_id'], 3)
        again = save_dialogue_storage(self.root, saved['document'], saved['revision'])
        self.assertEqual(again['document']['players'], saved['document']['players'])

    def test_group_binding_drives_every_row_and_existing_draft_preview(self):
        from pipeline.build_jianying import load_preview_for_draft, speaker_key

        root = self.root
        result_dir = root / 'result'
        result_dir.mkdir()
        rows = [
            dict(start=1, end=3, text='你好', speaker='player1'),
            dict(start=4, end=6, text='再来', speaker='player1'),
            dict(start=7, end=9, text='好', speaker='player_unknown'),
        ]
        source = dict(video='game.mkv', speech=rows, player_voice={'count': 2})
        changes = deepcopy(source)
        changes.update(players=[{'id': 1, 'name': '玩家甲', 'color': '#185fa5'},
                                {'id': 2, 'name': '玩家乙', 'color': '#d85a30'}], voice_bindings={'player1': 1})
        changes['speech'][1].update(emotion='playing', player_id=2)
        changes['speech'][2].update(player_id=2)
        saved = apply_annotations(source, changes)
        self.assertEqual([r['player_id'] for r in saved['speech']], [1, 1, 2])
        self.assertEqual(saved['speech'][2]['manual_player_id'], 2)
        self.assertEqual(saved['speech'][2]['speaker'], 'player_unknown')
        self.assertEqual(saved['player_voice'], source['player_voice'])
        (result_dir / 'speech.json').write_text(json.dumps(saved), encoding='utf-8')
        path = root / 'preview_tracks.json'
        clips = [dict(track='voice', src=f'sp{i}', start=r['start']+.2, end=r['end'], label=r['text'],
                      sub='player', emotion='happy') for i, r in enumerate(rows)]
        clips.append(dict(clips[0], label='旧的内容'))
        path.write_text(json.dumps({'video': 'game.mkv', 'tracks': [{'clips': clips}]}), encoding='utf-8')
        original = path.read_bytes()
        resolved = load_preview_for_draft(path)['tracks'][0]['clips']
        self.assertEqual([speaker_key(c) for c in resolved],
                         ['player:1', 'player:1', 'player:2', 'unassigned:player'])
        self.assertEqual([c['emotion'] for c in resolved], ['happy', 'happy', 'happy', 'happy'])
        self.assertEqual(resolved[0]['start'], 1.2)
        self.assertEqual(path.read_bytes(), original)
        cleared = deepcopy(saved)
        cleared['speech'][2]['player_id'] = None
        cleared = apply_annotations(saved, cleared)
        self.assertIsNone(cleared['speech'][2]['manual_player_id'])
        self.assertIsNone(cleared['speech'][2]['player_id'])
        self.assertEqual(cleared['voice_bindings'], saved['voice_bindings'])
        (result_dir / 'speech.json').write_text(json.dumps(cleared), encoding='utf-8')
        self.assertEqual(speaker_key(load_preview_for_draft(path)['tracks'][0]['clips'][2]),
                         'unassigned:player_unknown')
        changes['voice_bindings'] = {'player99': 1}
        with self.assertRaises(ValueError):
            apply_annotations(source, changes)


if __name__ == '__main__':
    unittest.main()
