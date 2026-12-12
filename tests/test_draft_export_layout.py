from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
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

    def test_export_cli_saves_and_reopens_only_the_project_layout(self):
        with TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            video = workspace / "source.mp4"
            video.touch()  # Layout persistence and dialog-info loading do not decode media.
            config = workspace / "jianying_config.json"
            project = {
                "audio_sources": {"recording": [1, 2]},
                "cover_mode": "frame",
                "classic_layout": True,
                "subtitle_style": {"size": 17},
                "people": {self.person: {"expression_directory": "unchanged"}, "player:other": {"gif_slot": "left"}},
                "layout_positions": {"text_center": self.legacy},
                "person_styles": {self.person: {"mode": "custom", "outline_width": 2}, "player:other": {"size": 13}},
            }
            config.write_text(json.dumps(project), encoding="utf-8")
            second = workspace / "another-project"
            second.mkdir()
            other_config = second / config.name
            other_config.write_text('{"classic_layout": true}', encoding="utf-8")
            moved = {"transform": {"x": .22, "y": .06}, "scale": {"x": .67, "y": .67},
                     "text_box": {"width": .65, "height": .15}, "text_align": "left"}
            visual = {"classic_layout": False,
                      "people": {self.person: {"custom_avatar_position": True, "gif_slot": "right",
                                               "flip_horizontal": True, "enabled": False, "companion": True,
                                               "expression_directory": "temporary"}},
                      "layers": {self.person: {"avatar": moved, "subtitle": moved, "style": {"size": 21}},
                                 "player:absent": {"avatar": moved}}}
            track = {"id": "first", **self.track}
            request = {"video": str(video), "preview": {"tracks": [track]}, "track_id": "first",
                       "settings": default_settings({}), "visual_layout": visual}

            def cli(action, folder=workspace, **extra):
                result = subprocess.run([sys.executable, "-m", "pipeline.draft_export"],
                                        input=json.dumps({**request, **extra, "action": action,
                                                          "workspace": str(folder)}),
                                        capture_output=True, encoding="utf-8", check=True, timeout=30)
                response = json.loads(result.stdout)
                self.assertNotIn("error", response, response)
                return response

            before = config.read_bytes()
            cli("layout")
            self.assertEqual(config.read_bytes(), before)
            saved = cli("save-project-layout")["layout"]
            result = json.loads(config.read_bytes())
            self.assertEqual(result["audio_sources"], project["audio_sources"])
            self.assertEqual(result["cover_mode"], project["cover_mode"])
            self.assertEqual(result["subtitle_style"], project["subtitle_style"])
            self.assertEqual(result["person_styles"]["player:other"], {"size": 13})
            self.assertEqual(result["person_styles"][self.person]["outline_width"], 2)
            self.assertEqual(result["people"]["player:other"], {"gif_slot": "left"})
            self.assertNotIn("player:absent", result["people"])
            self.assertEqual(result["people"][self.person]["expression_directory"], "unchanged")
            self.assertNotIn("enabled", result["people"][self.person])
            self.assertNotIn("companion", result["people"][self.person])
            self.assertEqual(other_config.read_text(encoding="utf-8"), '{"classic_layout": true}')

            reopened = cli("info")
            self.assertTrue(reopened["project_layout_mode"])
            self.assertFalse(reopened["settings"]["classic_layout"])
            for key in saved:
                self.assertEqual(reopened["settings"][key], saved[key])
            editor = cli("layout", settings=reopened["settings"], visual_layout={})
            person = editor["people"][0]
            self.assertEqual(person["custom"]["avatar"], moved)
            self.assertEqual(person["custom"]["subtitle"], moved)
            self.assertEqual(person["custom"]["style"]["size"], 21)
            self.assertTrue(person["flip_horizontal"])
            self.assertTrue(person["enabled"])
            # A different preview in this project inherits the saved layout.
            second_track = {"id": "second", **self.track}
            layout = layout_settings(second_track, reopened["settings"])
            speaker = layout["speaker_layouts"][self.person]
            self.assertEqual(speaker["gif_slot"], "right")
            self.assertEqual(layout["layout_positions"][speaker["gif_layout"]], moved)
            self.assertEqual(layout["layout_positions"]["text_" + speaker["text_slot"]], moved)

            classic = cli("save-project-layout", settings=reopened["settings"],
                          visual_layout={"classic_layout": True})["layout"]
            self.assertTrue(classic["classic_layout"])
            self.assertEqual(classic["layout_positions"], saved["layout_positions"])
            editor = cli("layout", settings=cli("info")["settings"], visual_layout={})
            self.assertEqual(editor["people"][0]["classic"]["avatar"], moved)
            self.assertNotEqual(editor["people"][0]["classic"]["subtitle"], moved)
