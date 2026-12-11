"""Preview player assignments must survive loading and produce draft overlays."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

from PIL import Image

from pipeline.build_jianying import build_content, load_preview_for_draft, speaker_key
from pipeline.emotion_mapping import emotion_image_name
from tests import test_draft_frame_alignment as frame_fixture


class PreviewDraftAnnotationTests(unittest.TestCase):
    def test_preview_annotations_survive_conflicting_source_and_generate_overlays(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'result').mkdir()
            players = [dict(id=1, name='源玩家', color='#123456'),
                       dict(id=2, name='预览玩家', color='#abcdef')]
            source = dict(video='source.mkv', players=players, player_voice={'count': 2},
                          voice_bindings={'player1': 1}, speech=[])
            clips = []
            for i, group in enumerate(('player_unknown', 'player1', 'player_unknown')):
                row = dict(speaker=group, start=i*3+1, end=i*3+3, text='原始对白',
                           player_id=None, emotion='angry', rms_dbfs=-25)
                source['speech'].append(row)
                clips.append(dict(track='voice', src=f'sp{i}', sub=group,
                                  start=row['start']+.2, end=row['end']-.2,
                                  label='纠正后的对白' if i == 2 else row['text'],
                                  player_id=2, player_name='预览玩家', player_color='#abcdef',
                                  emotion='happy'))
            # Explicitly unassigned/default annotations are also preview decisions.
            clips.append(dict(clips[0], player_id=None, player_name='', player_color='', emotion=None))
            preview = dict(video='source.mkv', tracks=[dict(id='pv1', name='test', clips=clips)])
            (root / 'result/speech.json').write_text(json.dumps(source), encoding='utf-8')
            path = root / 'preview_tracks.json'
            path.write_text(json.dumps(preview), encoding='utf-8')
            before = path.read_bytes()
            loaded = load_preview_for_draft(path)
            for original, resolved in zip(clips, loaded['tracks'][0]['clips']):
                for key in original:
                    self.assertEqual(resolved[key], original[key])
            self.assertEqual([speaker_key(c) for c in loaded['tracks'][0]['clips']],
                             ['player:2']*3 + ['unassigned:player_unknown'])
            self.assertEqual(path.read_bytes(), before)
            fixture = frame_fixture.DraftFrameAlignmentTests()
            fixture.setUp()
            loaded['tracks'][0]['clips'].append(dict(track='scenes', start=0, end=10))
            Image.new('RGBA', (32, 32), 'red').save(root / emotion_image_name('happy'))
            output, report = build_content(deepcopy(fixture.template), loaded,
                selected_people={'player:2'}, emotion_dirs={'player:2': directory})
            self.assertEqual(report['dialogue_count'], 3)
            self.assertTrue(all(d['subtitle_segment_ids'] and d['expression_segment_ids']
                                for d in report['dialogues']))
            texts = [json.loads(m['content'])['text'] for m in output['materials']['texts']]
            self.assertIn('纠正后的对白', texts)


if __name__ == '__main__':
    unittest.main()
