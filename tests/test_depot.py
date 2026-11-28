import os
from pathlib import Path
import plistlib
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import setup_client as setup


class DepotTests(unittest.TestCase):
    def test_play_binds_both_installations_to_native_assets_and_preserves_save(self):
        import client_paths as paths
        alternate = self.root/"other installation"
        save = self.root/"independent save"
        alternate.mkdir()
        save.mkdir()
        with patch.dict(os.environ, Z2BN_CLIENT_DIR=str(alternate), Z2BN_SAVE_DIR=str(save)), patch.object(setup,"setup") as prepare:
            paths.bind_native_game(self.depot)
            prepare.assert_called_once_with(self.depot, alias=self.depot)
            self.assertEqual(paths.client_directory(),self.depot)
            self.assertEqual(paths.state_directory(),save)
            self.assertNotEqual(paths.path_id(alternate),paths.path_id(paths.client_directory()))
            paths.bind_native_game(self.depot)
            self.assertEqual(prepare.call_count,1)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.library = self.root / "Steam 库"
        self.depot = self.library / "steamapps/content/app_251670/depot_251671"
        for name in setup.REQUIRED:
            file = self.depot / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(b"test")
        self.bundle = self.depot / "assets/MainBundleInfo.plist"
        self.bundle.write_bytes(plistlib.dumps({"CFBundleVersion": "4.7.1"}))

    def test_folder_and_steam_library_detection(self):
        for folder in (self.depot, self.depot.parent, self.depot.parents[1], self.library):
            self.assertEqual(setup.depot_folder(folder), self.depot)
        steam = self.root / "Steam"
        (steam / "steamapps").mkdir(parents=True)
        path = str(self.library).replace(chr(92), chr(92) * 2)
        (steam / "steamapps/libraryfolders.vdf").write_text(f'"libraryfolders"\n{{\n "1"\n {{\n "path" "{path}"\n }}\n}}', encoding="utf-8")
        self.assertEqual(setup.find_depots([steam, self.library]), [self.depot])

    def test_patch_file_and_wrong_version(self):
        update = self.depot.parent / "state_251670_251671.patch"
        update.write_bytes(b"state")
        with self.assertRaisesRegex(ValueError, r"\.patch"):
            setup.import_client(update, self.root / "copy")
        self.bundle.write_bytes(plistlib.dumps({"CFBundleVersion": "2.0"}))
        with self.assertRaisesRegex(ValueError, "需要旧 Z2"):
            setup.depot_folder(self.depot.parent)
        self.assertEqual(setup.find_depots([self.library]), [])

    def test_existing_regular_folder_wins_over_other_depot(self):
        alias = self.root/"alias"
        shutil.copytree(self.depot, alias)
        with patch.object(setup, "choose_source", side_effect=AssertionError), \
             patch.object(setup, "steam_roots", side_effect=AssertionError):
            self.assertEqual(setup.select_installation(self.depot, self.root, alias), alias)
            self.assertEqual(setup.select_installation(None, self.root, alias), alias)

    @unittest.skipUnless(os.name == "nt", "Windows 使用目录联接")
    def test_auto_detect_or_manual_selection_creates_junction(self):
        for number, candidates in enumerate(([self.depot], [], [self.depot, self.root/"other"])):
            alias = self.root/f"alias-{number}"
            with patch.object(setup, "steam_roots", return_value=[]), patch.object(setup, "find_depots", return_value=candidates), \
                 patch.object(setup, "choose_source", return_value=self.depot.parent) as picker:
                self.assertEqual(setup.select_installation(None, self.root, alias), self.depot)
                self.assertEqual(picker.call_count, int(len(candidates) != 1))
            self.assertTrue(alias.is_junction() and alias.samefile(self.depot))
            self.assertFalse((self.root/"client").exists())

    @unittest.skipUnless(os.name == "nt", "Windows 使用目录联接")
    def test_broken_link_is_kept_and_rejected_before_search(self):
        import _winapi
        alias, target = self.root/"alias", self.root/"missing"
        target.mkdir()
        _winapi.CreateJunction(str(target), str(alias))
        target.rmdir()
        with self.assertRaisesRegex(ValueError, "失效"), patch.object(setup, "choose_source", side_effect=AssertionError):
            setup.select_installation(self.depot, self.root, alias)
        self.assertTrue(alias.is_junction())
        self.assertFalse((self.root/"client").exists())

    def test_wrong_version_and_occupied_file_are_preserved(self):
        alias = self.root/"alias"
        alias.write_bytes(b"existing file")
        with self.assertRaisesRegex(ValueError, "占用"):
            setup.select_installation(self.depot, self.root, alias)
        self.assertEqual(alias.read_bytes(), b"existing file")
        invalid = plistlib.dumps({"CFBundleVersion": "2.0"})
        self.bundle.write_bytes(invalid)
        with self.assertRaisesRegex(ValueError, "2.0"):
            setup.select_installation(None, self.root, self.depot)
        self.assertEqual(self.bundle.read_bytes(), invalid)
        self.assertFalse((self.root/"local").exists())

    def test_upgrade_keeps_previous_copy_backups_and_save(self):
        old = self.root/"client"
        shutil.copytree(self.depot, old)
        state = self.root/"local"
        state.mkdir()
        profile = state/"profile.json"
        profile.write_bytes(b"old save")
        old_backup = setup.backup_config(old, self.root)
        new_backup = setup.backup_config(self.depot, self.root)
        self.assertNotEqual(old_backup, new_backup)
        setup.remember_client(self.depot, self.root)
        self.assertEqual(setup.client_directory(self.root), self.depot)
        self.assertEqual(profile.read_bytes(), b"old save")
        self.assertTrue((old/"bin/battlenations.exe").exists())
