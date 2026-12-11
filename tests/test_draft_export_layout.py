from copy import deepcopy
import unittest

from pipeline.draft_export import default_settings, layout_settings


class NativeDraftLayoutTests(unittest.TestCase):
    def setUp(self):
        self.track = {"clips": [{"track": "voice", "sub": "player", "player_id": "one", "label": "对白"}]}
        self.person = "player:one"
        self.legacy = {"transform": {"x": -.2, "y": -.5}, "scale": {"x": .5, "y": .5}}
        self.settings = default_settings({})
        self.settings.update(people={self.person: {"gif_layout": "gif_legacy", "text_slot": "text_legacy",
                                                   "custom_avatar_position": True}},
                             layout_positions={"gif_legacy": self.legacy, "text_legacy": self.legacy},
                             classic_layout=False)

    def test_visual_layout_overlays_a_snapshot_without_changing_legacy(self):
        original = deepcopy(self.settings)
        moved = {"transform": {"x": .3, "y": .2}, "scale": {"x": .8, "y": .8},
                 "text_box": {"width": .6, "height": .17}, "text_align": "right"}
        edits = {"layers": {self.person: {"subtitle": moved, "avatar": moved,
                                          "style": {"size": 12, "color": [1, 0, 0]}}}}
        layout = layout_settings(self.track, self.settings, edits)
        person = layout["speaker_layouts"][self.person]
        self.assertEqual(layout["layout_positions"][person["text_slot"]], moved)
        self.assertEqual(layout["layout_positions"][person["gif_layout"]], moved)
        self.assertEqual(person["subtitle_style"]["size"], 12)
        self.assertEqual(self.settings, original)

    def test_classic_locks_subtitle_and_honors_only_enabled_avatar_override(self):
        moved = {"transform": {"x": .4, "y": .1}, "scale": {"x": .7, "y": .7}}
        edits = {"classic_layout": True, "layers": {self.person: {"avatar": moved, "subtitle": moved}}}
        layout = layout_settings(self.track, self.settings, edits)
        person = layout["speaker_layouts"][self.person]
        self.assertEqual(layout["layout_positions"][person["gif_layout"]], moved)
        self.assertNotEqual(layout["layout_positions"][person["text_slot"]], moved)
        edits["people"] = {self.person: {"custom_avatar_position": False}}
        layout = layout_settings(self.track, self.settings, edits)
        person = layout["speaker_layouts"][self.person]
        self.assertIn("edge_anchor", layout["layout_positions"][person["gif_layout"]])

    def test_explicitly_disabling_every_person_keeps_export_empty(self):
        edits = {"people": {self.person: {"enabled": False}}}
        self.assertEqual(layout_settings(self.track, self.settings, edits)["selected_people"], set())
