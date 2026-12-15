"""Classic preset must render and export consistent edges without losing custom settings."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

from PIL import Image

from pipeline.build_jianying import (
    CLASSIC_AVATAR_SCALE, CLASSIC_SUBTITLE_STYLE, CLASSIC_TEXT_SCALE,
    CLASSIC_TEXT_Y, DEFAULT_LAYOUT_POSITIONS, build_content,
    classic_layout_positions, classic_speaker_layouts, resolve_edge_placement,
)
from tests import test_draft_frame_alignment as frame_fixture


class ClassicLayoutTests(unittest.TestCase):
    def test_player_order_single_player_and_swap_ignore_legacy_side_and_npc(self):
        layouts = {'unassigned:npc': {'gif_slot': 'left'},
                   'player:1': {'gif_slot': 'right', 'flip_horizontal': True},
                   'player:2': {'gif_slot': 'right'}}
        original = deepcopy(layouts)
        for swap in (False, True):
            assigned = classic_speaker_layouts(layouts, set(layouts), swap=swap)
            self.assertEqual(assigned['player:1']['gif_slot'], 'right' if swap else 'left')
            self.assertEqual(assigned['player:2']['gif_slot'], 'left' if swap else 'right')
            self.assertTrue(assigned['player:1']['flip_horizontal'])
            for person in ('player:1', 'player:2'):
                assigned = classic_speaker_layouts(layouts, {person, 'unassigned:npc'}, swap=swap)
                self.assertEqual(assigned[person]['gif_slot'], 'left')
            assigned = classic_speaker_layouts({'unassigned:player': {'gif_slot': 'right'}},
                                               {'unassigned:player'}, swap=swap)
            self.assertEqual(assigned['unassigned:player']['gif_slot'], 'left')
        self.assertEqual(layouts, original)

    def test_symmetric_edges_for_different_assets_and_canvas_sizes(self):
        original = deepcopy(DEFAULT_LAYOUT_POSITIONS)
        positions = classic_layout_positions(original, {})
        self.assertEqual(original, DEFAULT_LAYOUT_POSITIONS)
        for width, height in ((1920, 1080), (3840, 2160), (1080, 1920)):
            for media_width, media_height in ((512, 512), (160, 80), (80, 160)):
                for side in ('left', 'right'):
                    placement = resolve_edge_placement(positions['gif_' + side],
                        {'width': width, 'height': height}, media_width, media_height)
                    fit = min(width/media_width, height/media_height) * CLASSIC_AVATAR_SCALE
                    x = width * (1 + placement['transform']['x']) / 2
                    y = height * (1 - placement['transform']['y']) / 2
                    margin = x - media_width*fit/2 if side == 'left' else width-x-media_width*fit/2
                    self.assertAlmostEqual(margin, width*.125)
                    self.assertAlmostEqual(height-y-media_height*fit/2, height*.025)
                    self.assertNotIn('edge_anchor', placement)

    def test_export_uses_common_subtitle_and_asset_edge_anchors(self):
        fixture = frame_fixture.DraftFrameAlignmentTests()
        fixture.setUp()
        layouts = {f'player:{i}': {'gif_slot': 'left', 'gif_layout': f'gif_person_{i}',
                    'text_slot': f'person_{i}', 'subtitle_style': CLASSIC_SUBTITLE_STYLE}
                   for i, side in ((1, 'left'), (2, 'right'))}
        layouts = classic_speaker_layouts(layouts, set(layouts))
        positions = classic_layout_positions(DEFAULT_LAYOUT_POSITIONS, layouts)
        with tempfile.TemporaryDirectory() as folder:
            dirs = {}
            for i, size in ((1, (160, 80)), (2, (512, 512))):
                path = Path(folder) / str(i)
                path.mkdir()
                Image.new('RGBA', size, 'red').save(path / 'Playing.png')
                dirs[f'player:{i}'] = str(path)
            preview = {'tracks': [{'id': 'test', 'name': 'test', 'clips': [
                {'track': 'scenes', 'start': 1, 'end': 4},
                *[{'track': 'voice', 'sub': 'player', 'player_id': i, 'start': i, 'end': i+.5,
                   'label': '测试对白', 'src': f'sp{i}'} for i in (1, 2)]]}]}
            output, report = build_content(fixture.template, preview, emotion_dirs=dirs,
                speaker_layouts=layouts, layout_positions=positions, subtitle_style=CLASSIC_SUBTITLE_STYLE)
            self.assertEqual(report['dialogue_count'], 2)
            texts = {m['id']: m for m in output['materials']['texts']}
            for segment in output['tracks'][3]['segments']:
                self.assertEqual(segment['clip']['transform'], {'x': 0.0, 'y': CLASSIC_TEXT_Y})
                self.assertEqual(segment['clip']['scale']['x'], CLASSIC_TEXT_SCALE)
                rich = json.loads(texts[segment['material_id']]['content'])
                self.assertEqual(rich['styles'][0]['size'], 10)
            for i, side, size in ((1, 'left', (160, 80)), (2, 'right', (512, 512))):
                segment, = output['tracks'][i]['segments']
                expected = resolve_edge_placement(positions['gif_person_' + str(i)],
                    output.get('canvas_config') or {}, *size)
                self.assertEqual(segment['clip']['transform'], expected['transform'])
                self.assertEqual(segment['clip']['scale']['x'], CLASSIC_AVATAR_SCALE)
            # Swapping must change the actual output tracks, not just the preview.
            for selected, expected_people in ((set(layouts), {1: 2, 2: 1}),
                                               ({'player:2'}, {1: 2})):
                assigned = classic_speaker_layouts(layouts, selected, swap=True)
                output, _ = build_content(fixture.template, preview, emotion_dirs=dirs,
                    selected_people=selected, speaker_layouts=assigned,
                    layout_positions=classic_layout_positions(DEFAULT_LAYOUT_POSITIONS, assigned),
                    subtitle_style=CLASSIC_SUBTITLE_STYLE)
                materials = {m['id']: m for m in output['materials']['videos']}
                for track_index in (1, 2):
                    segments = output['tracks'][track_index]['segments']
                    if track_index not in expected_people:
                        self.assertEqual(segments, [])
                        continue
                    segment, = segments
                    self.assertEqual(Path(materials[segment['material_id']]['path']).parent.name,
                                     str(expected_people[track_index]))
                    x = segment['clip']['transform']['x']
                    self.assertLess(x, 0) if track_index == 1 else self.assertGreater(x, 0)

            Image.new('RGBA', (70, 160), 'blue').save(Path(dirs['player:2']) / 'Chat.png')
            layouts['player:2'].update(companion=True, custom_avatar_position=True)
            custom = deepcopy(DEFAULT_LAYOUT_POSITIONS)
            custom['gif_person_2'] = {'transform': {'x': .28, 'y': .16}, 'scale': {'x': .42, 'y': .42}}
            positions = classic_layout_positions(custom, layouts)
            output, _ = build_content(fixture.template, preview, emotion_dirs=dirs,
                speaker_layouts=layouts, layout_positions=positions)
            segment, = output['tracks'][2]['segments']
            self.assertEqual(segment['clip']['transform'], custom['gif_person_2']['transform'])
            self.assertEqual(segment['clip']['scale'], custom['gif_person_2']['scale'])
            materials = {m['id']: m for m in output['materials']['videos']}
            self.assertEqual(Path(materials[segment['material_id']]['path']).name, 'Chat.png')




if __name__ == '__main__':
    unittest.main()
