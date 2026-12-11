"""Verify timeline continuity and template preservation using the inspected draft."""
import json
from pathlib import Path
import unittest

from pipeline.build_jianying import build_content, frame_us


ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / 'audit_run/jianying_2026-11-05/draft_content.json'
PREVIEW = ROOT / '2026-11-03 20-36-30/preview_tracks.json'


@unittest.skipUnless(TEMPLATE.exists() and PREVIEW.exists(), 'Local draft fixtures unavailable')
class JianyingBuildTests(unittest.TestCase):
    def setUp(self):
        self.template = json.loads(TEMPLATE.read_text(encoding='utf-8'))
        self.preview = json.loads(PREVIEW.read_text(encoding='utf-8'))
        self.out, self.report = build_content(self.template, self.preview)

    def test_split_preserves_entire_source_without_gaps(self):
        segments = self.out['tracks'][0]['segments']
        self.assertEqual(segments[0]['target_timerange']['start'], 0)
        end = 0
        boundaries = {0}
        for s in segments:
            self.assertEqual(s['target_timerange']['start'], end)
            self.assertEqual(s['source_timerange'], s['target_timerange'])
            end += s['target_timerange']['duration']
            boundaries.add(end)
        self.assertEqual(end, self.template['duration'])
        for clip in self.preview['tracks'][0]['clips']:
            if clip['track'] == 'scenes':
                self.assertTrue({frame_us(clip['start'], 30), frame_us(clip['end'], 30)} <= boundaries)

    def test_subtitles_and_both_gifs_share_intervals_and_placement(self):
        lines = sorted((c for c in self.preview['tracks'][0]['clips']
                        if c['track'] == 'voice' and c['sub'] == 'player'), key=lambda c:c['start'])
        # A dialogue that crosses a scene boundary is split into several
        # grouped clips, so one dialogue may own more than one segment.
        groups = self.report['dialogues']
        segment_count = sum(len(g['subtitle_segment_ids']) for g in groups)
        texts = {m['id']: m for m in self.out['materials']['texts']}
        text_track = next(t for t in self.out['tracks'][1:] if t['type'] == 'text')
        segments_by_id = {s['id']: s for s in text_track['segments']}
        for track in self.out['tracks'][1:]:
            self.assertEqual(len(track['segments']), segment_count)
            template = next(t for t in self.template['tracks'] if t['id'] == track['id'])['segments'][0]
            for seg in track['segments']:
                self.assertEqual(seg['clip'], template['clip'])
                self.assertEqual(seg['extra_material_refs'], template['extra_material_refs'])
                if track['type'] == 'text':
                    rich = json.loads(texts[seg['material_id']]['content'])
                    self.assertEqual(rich['styles'][0]['range'], [0, len(rich['text'])])
        for clip, group in zip(lines, groups):
            segs = [segments_by_id[i] for i in group['subtitle_segment_ids']]
            start, end = frame_us(clip['start'], 30), frame_us(clip['end'], 30)
            self.assertEqual(min(s['target_timerange']['start'] for s in segs), start)
            self.assertEqual(max(s['target_timerange']['start'] + s['target_timerange']['duration']
                                 for s in segs), end)
            rich = json.loads(texts[segs[0]['material_id']]['content'])
            self.assertEqual(rich['text'], clip['label'])
        ids = [s['id'] for t in self.out['tracks'] for s in t['segments']]
        self.assertEqual(len(set(ids)), len(ids))
        self.assertEqual(self.report['gif_segment_count'], 2 * segment_count)
        self.assertEqual(len(self.template['tracks'][0]['segments']), 1)

    def test_per_player_canvas_placements_are_used_in_generated_draft(self):
        from pipeline.build_jianying import speaker_key
        voice = next(c for c in self.preview['tracks'][0]['clips']
                     if c.get('track') == 'voice' and c.get('sub') == 'player')
        person = speaker_key(voice)
        gif_position = {'transform': {'x': -.23, 'y': .31}, 'scale': {'x': .27, 'y': .27}}
        text_position = {'transform': {'x': .17, 'y': -.42}, 'scale': {'x': .83, 'y': .83}}
        output, report = build_content(self.template, self.preview, selected_people={person},
            speaker_layouts={person: {'gif_slot': 'left', 'gif_layout': 'gif_person_test',
                                      'text_slot': 'person_test'}},
            layout_positions={'gif_person_test': gif_position, 'text_person_test': text_position})
        segments = {s['id']: s for t in output['tracks'] for s in t['segments']}
        self.assertGreater(report['dialogue_count'], 0)
        for group in report['dialogues']:
            for segment_id in group['gif_segment_ids']:
                self.assertEqual(segments[segment_id]['clip']['transform'], gif_position['transform'])
                self.assertEqual(segments[segment_id]['clip']['scale'], gif_position['scale'])
            for segment_id in group['subtitle_segment_ids']:
                self.assertEqual(segments[segment_id]['clip']['transform'], text_position['transform'])
                self.assertEqual(segments[segment_id]['clip']['scale'], text_position['scale'])

    def test_scene_crop_compacts_video_dialogue_and_matching_emotions(self):
        import tempfile
        from PIL import Image
        scenes = [{'track': 'scenes', 'start': a, 'end': b}
                  for a, b in ((1, 3), (3, 4), (6, 8))]
        voices = [{'track': 'voice', 'player_id': 1, 'label': text,
                   'emotion': emotion, 'start': a, 'end': b}
                  for a, b, text, emotion in ((2.5, 3.5, '高兴', 'happy'),
                                             (3.8, 6.5, '生气', 'angry'),
                                             (4.5, 5, '应被剔除', 'happy'))]
        preview = {'tracks': [{'id': 'test', 'name': 'test', 'clips': scenes + voices}]}
        with tempfile.TemporaryDirectory() as folder:
            for emotion in ('happy', 'angry'):
                Image.new('RGB', (20, 10), 'red').save(Path(folder) / (emotion + '.gif'),
                    save_all=True, append_images=[Image.new('RGB', (20, 10), 'blue')],
                    duration=1000, loop=0)
            out, report = build_content(self.template, preview, cut_outside=True,
                emotion_dirs={'player:1': folder}, speaker_layouts={'player:1': {'gif_slot': 'left'}})
        main = out['tracks'][0]['segments']
        self.assertEqual([s['source_timerange']['start'] for s in main],
                         [1_000_000, 3_000_000, 6_000_000])
        self.assertEqual([s['target_timerange']['start'] for s in main], [0, 2_000_000, 3_000_000])
        self.assertEqual(out['duration'], 5_000_000)
        self.assertEqual(report['duration_us'], out['duration'])
        self.assertEqual(report['dialogue_count'], 2)
        segments = {s['id']: s for t in out['tracks'] for s in t['segments']}
        videos = {m['id']: m for m in out['materials']['videos']}
        for dialogue, expected in zip(report['dialogues'], ('happy', 'angry')):
            subtitles = [segments[i] for i in dialogue['subtitle_segment_ids']]
            gifs = [segments[i] for i in dialogue['gif_segment_ids']]
            self.assertEqual([s['target_timerange'] for s in subtitles],
                             [s['target_timerange'] for s in gifs])
            self.assertEqual(len(subtitles), 2)
            for gif in gifs:
                self.assertEqual(Path(videos[gif['material_id']]['path']).stem, expected)
                video = next(s for s in main if s['group_id'] == gif['group_id'])
                start = gif['target_timerange']['start']
                end = start + gif['target_timerange']['duration']
                self.assertGreaterEqual(start, video['target_timerange']['start'])
                self.assertLessEqual(end, video['target_timerange']['start'] + video['target_timerange']['duration'])
        self.assertEqual(report['dialogues'][0]['start_us'], 1_500_000)
        self.assertEqual(report['dialogues'][1]['end_us'], 3_500_000)

    def test_missing_emotion_does_not_export_a_different_expression(self):
        import tempfile
        preview = {'tracks': [{'id': 'test', 'name': 'test', 'clips': [
            {'track': 'scenes', 'start': 1, 'end': 3},
            {'track': 'voice', 'player_id': 1, 'label': '缺失表情',
             'start': 1.01, 'end': 2.01, 'emotion': 'angry'}]}]}
        with tempfile.TemporaryDirectory() as folder:
            out, report = build_content(self.template, preview, cut_outside=True,
                                        emotion_dirs={'player:1': folder})
        self.assertEqual(report['gif_segment_count'], 0)
        self.assertEqual(report['missing_emotions'][0]['emotion'], 'angry')
        self.assertEqual(report['dialogues'][0]['start_us'], frame_us(1.01, 30) - frame_us(1, 30))

    def test_gif_loops_cover_dialogue_without_exceeding_source(self):
        from pipeline.build_jianying import split_gif_loops
        segment = {'id': 'test', 'material_id': 'gif', 'group_id': 'dialogue',
                   'target_timerange': {'start': 1_033_333, 'duration': 2_266_667},
                   'source_timerange': {'start': 0, 'duration': 2_266_667}}
        pieces = split_gif_loops(segment, 600_000, 30)
        self.assertGreater(len(pieces), 1)
        cursor = 1_033_333
        for piece in pieces:
            self.assertEqual(piece['target_timerange']['start'], cursor)
            self.assertLessEqual(piece['source_timerange']['duration'], 600_000)
            self.assertEqual(piece['group_id'], 'dialogue')
            cursor += piece['target_timerange']['duration']
        self.assertEqual(cursor, 3_300_000)
        self.assertEqual(len({p['id'] for p in pieces}), len(pieces))

    def test_media_library_is_populated_and_paths_are_validated(self):
        import tempfile
        from pipeline.build_jianying import sync_media_metadata
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'media.gif'
            path.write_bytes(b'media')
            material = {'path': str(path), 'duration': 600_000, 'width': 20, 'height': 10, 'type': 'video'}
            content = {'materials': {'videos': [material, dict(material)]}}
            meta = {'draft_materials': [{'type': 0, 'value': []}]}
            sync_media_metadata(content, meta)
            sync_media_metadata(content, meta)
            self.assertEqual(len(meta['draft_materials'][0]['value']), 1)
            self.assertEqual(meta['draft_materials'][0]['value'][0]['file_Path'], str(path))
            self.assertEqual(meta['draft_timeline_materials_size_'], 5)
            path.unlink()
            with self.assertRaises(FileNotFoundError):
                sync_media_metadata(content, meta)

    def test_ambiguous_preview_and_out_of_bounds_are_rejected(self):
        self.preview['tracks'].append(self.preview['tracks'][0])
        with self.assertRaises(ValueError):
            build_content(self.template,self.preview)
        self.preview['tracks'].pop()
        self.preview['tracks'][0]['clips'][0]['end']=99999
        with self.assertRaises(ValueError):
            build_content(self.template,self.preview)


if __name__ == '__main__':
    unittest.main()
