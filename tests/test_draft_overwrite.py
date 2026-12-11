from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from pipeline.draft_export import existing_draft, replace_draft


class DraftOverwriteTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.target = self.root / "project"
        self.stage = self.root / "stage"
        for folder, content in ((self.target, "old"), (self.stage, "new")):
            folder.mkdir()
            (folder / "draft_content.json").write_text(content)
        self.registration = Mock()
        self.payload = {"all_draft_store": [{"draft_fold_path": str(self.target)}]}

    def test_existing_draft_requires_opt_in_and_other_files_are_protected(self):
        with self.assertRaises(FileExistsError):
            existing_draft(self.target, False)
        self.assertIsNotNone(existing_draft(self.target, True))
        (self.target / "draft_content.json").rename(self.target / "notes.txt")
        with self.assertRaises(FileExistsError):
            existing_draft(self.target, True)

    def test_replaces_draft_and_registers_new_payload(self):
        replace_draft(self.stage, self.target, self.registration, self.payload, replacing=True)
        self.assertEqual((self.target / "draft_content.json").read_text(), "new")
        self.registration.write_root_meta_info.assert_called_once_with(self.payload)
        self.assertFalse(list(self.root.glob(".draft-backup-*")))

    def test_restores_old_draft_if_registration_fails(self):
        self.registration.write_root_meta_info.side_effect = PermissionError("registration locked")
        with self.assertRaises(PermissionError):
            replace_draft(self.stage, self.target, self.registration, self.payload, replacing=True)
        self.assertEqual((self.target / "draft_content.json").read_text(), "old")
        self.assertEqual((self.stage / "draft_content.json").read_text(), "new")
        self.assertFalse(list(self.root.glob(".draft-backup-*")))
