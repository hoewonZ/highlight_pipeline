import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from pipeline import draft_export, player_profiles


class PlayerProfileTests(unittest.TestCase):
    def test_slots_keep_separate_rosters_and_leave_legacy_settings_intact(self):
        legacy = {"expression_directory": "", "players": [
            {"name": "玩家甲", "color": "#185fa5", "expression_directory": "legacy"},
        ]}
        with TemporaryDirectory() as folder:
            path = Path(folder)
            with (
                patch.object(player_profiles, "PROFILE_PATH", path / "profiles.json"),
                patch.object(player_profiles, "load_player_settings", return_value=legacy),
            ):
                self.assertEqual(player_profiles.SLOT_COUNT, 10)
                self.assertEqual(player_profiles.get_profile(1)["players"], legacy["players"])
                for slot in (2, 10):
                    existing = player_profiles.get_profile(slot)
                    new = {"name": f"第{slot}组", "players": [
                        {"name": "玩家甲", "color": "#185fa5", "expression_directory": str(path / str(slot))},
                    ]}
                    player_profiles.save_profile(slot, new, expected=existing)
                self.assertEqual(player_profiles.profile_directories(player_profiles.export_profile("2"), "玩家甲")[0], str(path / "2"))
                self.assertEqual(player_profiles.profile_directories(player_profiles.export_profile("10"), "玩家甲")[0], str(path / "10"))
                self.assertEqual(legacy["players"][0]["expression_directory"], "legacy")

    def test_selected_profile_matches_player_and_visual_folder_override_takes_priority(self):
        track = {"clips": [{"track": "voice", "sub": "player", "player_id": "01", "player_name": "Player A"}]}
        settings = draft_export.default_settings({})
        settings["people"] = {"player:01": {"expression_directory": "project-png", "companion": True,
                                             "companion_expression_directory": "project-companion"}}
        profile = {"expression_directory": "shared-png", "players": [
            {"name": "player a", "expression_directory": "profile-png", "companion_expression_directory": "profile-companion"},
        ]}
        self.assertEqual(draft_export.layout_settings(track, settings, profile=profile)["emotion_dirs"]["player:01"],
                         "profile-companion")
        edits = {"people": {"player:01": {"companion_expression_directory": "manual-companion"}}}
        self.assertEqual(draft_export.layout_settings(track, settings, edits, profile)["emotion_dirs"]["player:01"],
                         "manual-companion")
        self.assertEqual(draft_export.layout_settings(track, settings)["emotion_dirs"]["player:01"], "project-companion")

    def test_export_defaults_are_separate_from_project_history(self):
        with TemporaryDirectory() as folder:
            workspace = Path(folder)
            (workspace / "jianying_config.json").write_text(json.dumps(
                {"game_volume": 25, "draft_root": "legacy-drafts",
                 "people": {"player:01": {"expression_directory": "legacy-png"}}}), encoding="utf-8")
            defaults = draft_export.default_settings({})
            defaults["game_volume"] = 65
            defaults["draft_root"] = "global-drafts"
            with (
                patch.object(draft_export, "default_settings", return_value=defaults),
                patch.object(draft_export, "audio_streams", return_value=[]),
                patch.object(draft_export, "load_profiles", return_value={}),
            ):
                info = draft_export.dialog_info(workspace, workspace / "demo.mp4")
            self.assertEqual(info["defaults"]["game_volume"], 65)
            self.assertEqual(info["settings"]["game_volume"], 25)
            self.assertEqual(info["settings"]["draft_root"], "global-drafts")
            self.assertEqual(info["settings"]["people"]["player:01"]["expression_directory"], "legacy-png")
            self.assertNotIn("people", info["defaults"])

    def test_player_options_match_the_current_track_and_share_export_overrides(self):
        track = {"clips": [
            {"track": "voice", "sub": "player", "player_id": "one", "player_name": "Player A"},
            {"track": "voice", "sub": "npc"},
        ]}
        person = "player:one"
        settings = draft_export.default_settings({})
        settings["people"] = {person: {"flip_vertical": True}}
        profile = {"expression_directory": "shared", "players": [
            {"name": "Player A", "companion_expression_directory": "companion"},
            {"name": "Other Player", "expression_directory": "other"},
        ]}
        original, = draft_export.player_export_options(track, settings, None, profile)
        self.assertTrue(original["flip_horizontal"])
        self.assertEqual(original["expression_directory"], "shared")
        self.assertEqual(original["companion_expression_directory"], "companion")

        changes = {"people": {person: {"companion": True, "flip_horizontal": False}}}
        row, = draft_export.player_export_options(track, settings, changes, profile)
        exported = draft_export.layout_settings(track, settings, changes, profile)
        self.assertTrue(row["companion"])
        self.assertEqual(row["flip_horizontal"], exported["speaker_layouts"][person]["flip_horizontal"])
        self.assertFalse(row["flip_horizontal"])
        self.assertEqual(exported["emotion_dirs"][person], "companion")

        changes["people"][person]["enabled"] = False
        row, = draft_export.player_export_options(track, settings, changes, profile)
        self.assertFalse(row["enabled"])
