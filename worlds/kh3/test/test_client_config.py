from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import unittest
import zipfile
from datetime import datetime
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from .. import Data, PakGenerator
from ..Bridge import BRIDGE_PROTOCOL_NAME, BRIDGE_PROTOCOL_VERSION
from ..Client import (
    KH3Context,
)
from ..client_support import goa_download, runtime_cleanup, seed_paks
from ..client_support.debug_bundle import export_kh3_debug_bundle
from ..client_support.goa_download import goa_mod_install_status
from ..client_support.settings import KH3ClientSettings, load_kh3_client_settings, resolve_default_kh3_mods_dir
from ..installer_support import (
    file_ops as installer_file_ops,
)
from ..installer_support import (
    installation as installer_installation,
)
from ..installer_support import (
    paths as installer_paths,
)
from ..installer_support import (
    platform_config as installer_platform,
)
from ..installer_support import (
    resources as installer_resources,
)
from ..installer_support import (
    status as installer_status,
)
from ..installer_support import (
    ue4ss_config as installer_ue4ss_config,
)
from ..platform_support import game_discovery, game_launch, path_opening, runtime_install, save_discovery
from ..platform_support.game_discovery import (
    detect_kh3_install_dir,
    is_epic_kh3_root_dir,
    kh3_ue4ss_log_from_root,
    normalize_kh3_root_dir,
    resolve_kh3_executable_path,
    resolve_steam_launch_uri_for_kh3_executable,
)
from ..platform_support.game_launch import launch_kh3_game as launch_kh3_game_config
from ..platform_support.runtime_install import install_kh3_runtime_files
from ..platform_support.save_discovery import (
    resolve_kh3_save_dir_for_root,
)
from ..platform_support.save_paths import default_save_directory, normalize_save_directory
from .runtime_download_fixture import runtime_release_fixture, probe_release_fixture, probe_release_payload


class TestKH3SettingsAndDiscovery(unittest.TestCase):
    def test_nested_vanilla_save_directory_uses_sidecar_root(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir) / "KINGDOM HEARTS III"
            epic_save = root / "Epic Games Store" / "example-account" / "SaveGames"
            steam_save = root / "Steam" / "76561197982685695" / "SaveGames"
            for supplied, expected in (
                (epic_save / "kh3sv2", epic_save),
                (epic_save / "KH3SV2", epic_save),
                (epic_save, epic_save),
                (steam_save / "kh3sv2", steam_save),
                (root / "custom" / "kh3sv2", root / "custom" / "kh3sv2"),
            ):
                with self.subTest(supplied=supplied):
                    self.assertEqual(normalize_save_directory(supplied), expected.resolve())

    def test_steam_save_discovery_uses_platform_specific_roots(self) -> None:
        for platform in ("win32", "linux"):
            for existing in (False, True):
                with self.subTest(platform=platform, existing=existing), TemporaryDirectory() as temp_dir:
                    root = Path(temp_dir)
                    steamapps = root / "SteamLibrary" / "steamapps"
                    game_root = steamapps / "common" / "KINGDOM HEARTS III" / "KINGDOM HEARTS III"
                    windows_root = root / "Documents" / "My Games" / "KINGDOM HEARTS III" / "Steam"
                    proton_root = (steamapps / "compatdata" / "2552450" / "pfx" / "drive_c"
                                   / "users" / "steamuser" / "My Documents" / "My Games"
                                   / "KINGDOM HEARTS III" / "Steam")
                    if existing:
                        windows_root.mkdir(parents=True)
                        proton_root.mkdir(parents=True)
                    expected_root = proton_root if platform == "linux" else windows_root
                    with (
                        patch.object(save_discovery.sys, "platform", platform),
                        patch.object(save_discovery, "_candidate_documents_dirs", return_value=[root / "Documents"]),
                        patch.object(save_discovery, "is_epic_kh3_root_dir", return_value=False),
                    ):
                        self.assertEqual(
                            resolve_kh3_save_dir_for_root(game_root, KH3ClientSettings(kh3_steam_account_id="76561197982685695")),
                            (expected_root / "76561197982685695" / "SaveGames").resolve(),
                        )

    def test_client_settings_parse_kh3_environment_in_one_typed_model(self) -> None:
        settings = load_kh3_client_settings(
            {
                "KH3_DIR": "game-root",
                "KH3_WIN64_DIR": "win64-root",
                "KH3_SAVE_DIR": "save-root",
                "KH3_MODS_DIR": "mods-root",
                "KH3_UE4SS_LOG": "ue4ss.log",
                "KH3_AP_PROBE_CONFIG": "config.lua",
                "KH3_STEAMAPPS_DIR": "steamapps-root",
                "KH3_EPIC_MANIFEST_DIR": "manifest-root",
                "KH3_STEAM_ACCOUNT_ID": "76561197982685695",
            }
        )

        self.assertIsInstance(settings, KH3ClientSettings)
        self.assertEqual(settings.kh3_dir, Path("game-root"))
        self.assertEqual(settings.kh3_win64_dir, Path("win64-root"))
        self.assertFalse(hasattr(settings, "kh3_save_dir"))
        self.assertEqual(settings.kh3_mods_dir, Path("mods-root"))
        self.assertEqual(settings.kh3_ue4ss_log, Path("ue4ss.log"))
        self.assertEqual(settings.kh3_ap_probe_config, Path("config.lua"))
        self.assertEqual(settings.kh3_steamapps_dir, Path("steamapps-root"))
        self.assertEqual(settings.kh3_epic_manifest_dir, Path("manifest-root"))
        self.assertEqual(settings.kh3_steam_account_id, "76561197982685695")

    def test_client_settings_normalize_empty_environment_values(self) -> None:
        settings = load_kh3_client_settings(
            {
                "KH3_DIR": "",
                "KH3_STEAM_ACCOUNT_ID": "",
            }
        )

        self.assertIsNone(settings.kh3_dir)
        self.assertIsNone(settings.kh3_steam_account_id)

    def test_platform_path_opening_can_create_the_target_directory(self) -> None:
        with TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / "created" / "directory"
            with patch.object(path_opening.Utils, "open_file") as open_file:
                path_opening.open_path(target, description="test directory", create_directory=True)

            self.assertTrue(target.is_dir())
            open_file.assert_called_once_with(target)

    def test_platform_runtime_install_writes_probe_config(self) -> None:
        with TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "Mods" / "KH3APProbeCpp" / "config.lua"
            bridge_dir = Path(temp_dir) / "bridge"
            with patch.object(
                runtime_install,
                "wine_visible_path_text",
                return_value=r"Z:\bridge\runtime_loot_event.json",
            ):
                runtime_install.write_probe_config(config_path, bridge_dir)

            self.assertEqual(
                config_path.read_text(encoding="utf-8"),
                "return {\n"
                "    event_output_paths = {\n"
                "        [[Mods\\KH3APProbeCpp\\runtime_loot_event.json]],\n"
                "        [[Z:\\bridge\\runtime_loot_event.json]],\n"
                "    },\n"
                "}\n",
            )

    def test_platform_steam_launch_requests_proton_override_before_uri(self) -> None:
        with TemporaryDirectory() as temp_dir:
            steamapps = Path(temp_dir) / "Steam" / "steamapps"
            install_dir = steamapps / "common" / "KINGDOM HEARTS III"
            game_root = install_dir / "KINGDOM HEARTS III"
            executable = game_root / "Binaries" / "Win64" / "KINGDOM HEARTS III.exe"
            executable.parent.mkdir(parents=True)
            executable.write_bytes(b"executable")
            (steamapps / "appmanifest_2552450.acf").write_text(
                '"AppState"\n{\n"appid" "2552450"\n"installdir" "KINGDOM HEARTS III"\n}\n',
                encoding="utf-8",
            )

            with (
                patch.object(game_launch, "_ensure_kh3_proton_dwmapi_override") as ensure_override,
                patch.object(game_launch, "_open_launch_uri", return_value=True) as uri_launch,
            ):
                launch_kh3_game_config(game_root)

            ensure_override.assert_called_once_with(game_root)
            uri_launch.assert_called_once_with("steam://run/2552450", description="Steam")

    def test_steam_configuration_uses_active_account(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            steamapps_dir = root / "Steam" / "steamapps"
            game_root = steamapps_dir / "common" / "KINGDOM HEARTS III" / "KINGDOM HEARTS III"
            executable = game_root / "Binaries" / "Win64" / "KINGDOM HEARTS III.exe"
            executable.parent.mkdir(parents=True)
            executable.write_bytes(b"exe")
            (steamapps_dir / "appmanifest_2552450.acf").write_text(
                '"AppState"\n{\n"appid" "2552450"\n"installdir" "KINGDOM HEARTS III"\n}\n',
                encoding="utf-8",
            )
            account_id = "76561197982685695"
            account_save_dir = (
                root
                / "Documents"
                / "My Games"
                / "KINGDOM HEARTS III"
                / "Steam"
                / account_id
                / "SaveGames"
            )
            account_save_dir.mkdir(parents=True)
            settings = KH3ClientSettings(
                kh3_steamapps_dir=steamapps_dir,
                kh3_steam_account_id=account_id,
            )

            self.assertEqual(game_discovery.detect_kh3_install_dir(settings), game_root.resolve())
            with patch.object(save_discovery, "_candidate_documents_dirs", return_value=[root / "Documents"]):
                self.assertEqual(resolve_kh3_save_dir_for_root(game_root, settings), account_save_dir.resolve())

    def test_client_detects_kh3_install_from_windows_steam_registry_and_legacy_library_vdf(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            steam_root = root / "CustomSteam"
            library_root = root / "GameLibrary"
            steamapps_dir = library_root / "steamapps"
            game_root = steamapps_dir / "common" / "KINGDOM HEARTS III" / "KINGDOM HEARTS III"
            executable = game_root / "Binaries" / "Win64" / "KINGDOM HEARTS III.exe"
            executable.parent.mkdir(parents=True)
            executable.write_bytes(b"exe")
            (steamapps_dir / "appmanifest_2552450.acf").write_text(
                '"AppState"\n{\n'
                '    "appid"        "2552450"\n'
                '    "installdir"   "KINGDOM HEARTS III"\n'
                '}\n',
                encoding="utf-8",
            )
            steam_config = steam_root / "config"
            steam_config.mkdir(parents=True)
            (steam_root / "steamapps").mkdir()
            library_path_text = str(library_root).replace("\\", "\\\\")
            (steam_config / "libraryfolders.vdf").write_text(
                '"LibraryFolders"\n{\n'
                f'    "0"        "{library_path_text}"\n'
                '}\n',
                encoding="utf-8",
            )

            class FakeRegistryKey:
                def __enter__(self):
                    return self

                def __exit__(self, *_args):
                    return False

            class FakeWinreg:
                HKEY_CURRENT_USER = "HKCU"
                HKEY_LOCAL_MACHINE = "HKLM"
                KEY_READ = 0x20019
                KEY_WOW64_64KEY = 0x100
                KEY_WOW64_32KEY = 0x200

                @staticmethod
                def OpenKey(*_args):
                    return FakeRegistryKey()

                @staticmethod
                def QueryValueEx(_key, value_name):
                    if value_name == "SteamPath":
                        return str(steam_root), 1
                    raise FileNotFoundError(value_name)

            settings = KH3ClientSettings()
            with patch.object(game_discovery, "os", wraps=os) as windows, \
                    patch.object(game_discovery, "winreg", FakeWinreg), \
                    patch.object(game_discovery, "_epic_manifest_kh3_roots", return_value=[]), \
                    patch.object(game_discovery, "_default_epic_kh3_roots", return_value=[]):
                windows.name = "nt"
                self.assertEqual(game_discovery._windows_steam_registry_roots(), [steam_root.resolve()])
                self.assertEqual(game_discovery.detect_kh3_install_dir(settings), game_root.resolve())

class TestKH3ItemConsumerPlan(unittest.TestCase):
    def setUp(self) -> None:
        # Native prerequisite execution is covered separately, never run a real
        # administrator installer from the runtime filesystem fixture tests.
        prerequisite = patch.object(installer_installation, "prepare_xinput_runtime", return_value={"ready": True})
        prerequisite.start()
        self.addCleanup(prerequisite.stop)
        self._client_cache_temp_dir = TemporaryDirectory()
        self.addCleanup(self._client_cache_temp_dir.cleanup)
        cache_dir = Path(self._client_cache_temp_dir.name)
        self.goa_status_cache_path = cache_dir / "goa-status.json"
        self.seed_pak_metadata_cache_path = cache_dir / "seed-pak-metadata.json"
        for target, return_value in (
            ("worlds.kh3.Client.goa_mod_status_cache_path", self.goa_status_cache_path),
            ("worlds.kh3.client_support.command_executor.goa_mod_status_cache_path", self.goa_status_cache_path),
            ("worlds.kh3.Client.seed_pak_metadata_cache_path", self.seed_pak_metadata_cache_path),
        ):
            patcher = patch(target, return_value=return_value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_install_update_ap_leaves_unverified_saves_in_place_before_first_install(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            save_dir = root / "SaveGames"
            mods_dir = root / "KINGDOM HEARTS III" / "Content" / "Paks" / "~mods"
            save_dir.mkdir()
            (save_dir / "KHIII_slot0.bin").write_text("vanilla", encoding="utf-8")

            ctx = KH3Context.__new__(KH3Context)
            ctx.kh3_dir = root / "KINGDOM HEARTS III"
            ctx.kh3_mods_dir = mods_dir
            ctx.config_save_dir = save_dir
            ctx.bridge_dir = None
            ctx.probe_config_path = None

            with (
                patch("worlds.kh3.Client.is_process_running", return_value=False),
                patch("worlds.kh3.client_support.command_executor.download_goa_mod") as mocked_download_goa,
                patch("worlds.kh3.client_support.runtime_artifact_executor.provision_host"),
                patch(
                    "worlds.kh3.client_support.runtime_artifact_executor.install_kh3_runtime_files",
                    return_value={"status": "ok"},
                ),
            ):
                ctx.install_kh3_runtime_files()

            backup_dir = save_dir.with_name("SaveGames-vanilla-backup")
            self.assertFalse(backup_dir.exists())
            self.assertEqual((save_dir / "KHIII_slot0.bin").read_text(encoding="utf-8"), "vanilla")
            mocked_download_goa.assert_called_once_with(
                mods_dir,
                cache_path=self.goa_status_cache_path,
            )

    def test_install_update_ap_leaves_unverified_saves_in_place(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            save_dir = root / "SaveGames"
            mods_dir = root / "KINGDOM HEARTS III" / "Content" / "Paks" / "~mods"
            save_dir.mkdir()
            mods_dir.mkdir(parents=True)
            (save_dir / "KHIII_slot0.bin").write_text("vanilla", encoding="utf-8")
            (mods_dir / "pakchunk99-GardenOfAssemblageRandomizer_99_P.pak").write_text("goa", encoding="utf-8")

            ctx = KH3Context.__new__(KH3Context)
            ctx.kh3_dir = root / "KINGDOM HEARTS III"
            ctx.kh3_mods_dir = mods_dir
            ctx.config_save_dir = save_dir
            ctx.bridge_dir = None
            ctx.probe_config_path = None

            with (
                patch("worlds.kh3.Client.is_process_running", return_value=False),
                patch("worlds.kh3.client_support.command_executor.download_goa_mod") as mocked_download_goa,
                patch("worlds.kh3.client_support.runtime_artifact_executor.provision_host"),
                patch(
                    "worlds.kh3.client_support.runtime_artifact_executor.install_kh3_runtime_files",
                    return_value={"status": "ok"},
                ),
            ):
                ctx.install_kh3_runtime_files()

            backup_dir = save_dir.with_name("SaveGames-vanilla-backup")
            self.assertFalse(backup_dir.exists())
            self.assertEqual((save_dir / "KHIII_slot0.bin").read_text(encoding="utf-8"), "vanilla")
            mocked_download_goa.assert_called_once_with(
                mods_dir,
                cache_path=self.goa_status_cache_path,
            )

    def test_default_save_directory_uses_env_override(self) -> None:
        with TemporaryDirectory() as temp_dir:
            override = Path(temp_dir) / "CustomSaveGames"
            with patch.dict(os.environ, {"KH3_SAVE_DIR": str(override)}, clear=False):
                self.assertEqual(default_save_directory(), override.resolve())

    def test_external_reader_keeps_explicit_steam_account(self) -> None:
        with TemporaryDirectory() as temp_dir:
            steam_root = Path(temp_dir) / "Documents" / "My Games" / "KINGDOM HEARTS III" / "Steam"
            real_save_dir = steam_root / "76561197982685695" / "SaveGames"
            with patch.dict(os.environ, {"KH3_SAVE_DIR": str(real_save_dir)}, clear=False):
                self.assertEqual(default_save_directory(), real_save_dir.resolve())

    def test_external_reader_has_no_vanilla_default(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(default_save_directory())

    def test_config_never_guesses_between_steam_accounts(self):
        with TemporaryDirectory() as temp_dir:
            steam = Path(temp_dir) / "Steam"
            account = steam / "76561197982685695"
            account.mkdir(parents=True)
            with (patch.object(save_discovery, "active_steam_account_id_for_kh3_root", return_value=None),
                  patch.object(save_discovery, "is_epic_kh3_root_dir", return_value=False),
                  patch.object(save_discovery, "_steam_save_root_candidates_for_kh3_root", return_value=[steam])):
                self.assertEqual(resolve_kh3_save_dir_for_root(steam), account / "SaveGames")
                (steam / "76561197982685696").mkdir()
                self.assertEqual(resolve_kh3_save_dir_for_root(steam), steam / "SaveGames")

    def test_client_steam_save_dir_detection_skips_expensive_egs_signature_scan(self) -> None:
        with TemporaryDirectory() as temp_dir:
            kh3_root = Path(temp_dir) / "SteamLibrary" / "steamapps" / "common" / "KINGDOM HEARTS III" / "KINGDOM HEARTS III"
            (kh3_root / "Binaries" / "Win64").mkdir(parents=True)

            with patch(
                "worlds.kh3.platform_support.game_discovery.resolve_epic_launch_uri_for_kh3_executable"
            ) as epic_manifest, patch(
                "worlds.kh3.platform_support.game_discovery.kh3_executable_contains_signature"
            ) as signature_scan:
                self.assertFalse(is_epic_kh3_root_dir(kh3_root))

            epic_manifest.assert_not_called()
            signature_scan.assert_not_called()

    def test_client_resolves_epic_save_dir_from_kh3_root(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            kh3_root = root / "EGS" / "KH_3" / "KINGDOM HEARTS III"
            executable = kh3_root / "Binaries" / "Win64" / "KINGDOM HEARTS III.exe"
            executable.parent.mkdir(parents=True)
            executable.write_bytes(bytes.fromhex(
                "48 8D 3D 11 22 33 44 48 89 78 08 48 8B CF FF 15 "
                "55 66 77 88 85 C0 75 0A 48 8B CF FF 15"
            ))
            epic_root = root / "Documents" / "KINGDOM HEARTS III" / "Epic Games Store"
            save_dir = epic_root / "9131d98cbe0347d68444577310d4e7d1" / "SaveGames"
            save_dir.mkdir(parents=True)

            with patch.object(save_discovery, "_candidate_documents_dirs", return_value=[root / "Documents"]):
                self.assertEqual(resolve_kh3_save_dir_for_root(kh3_root), save_dir.resolve())

    def test_epic_configuration_ignores_old_randomizer_activity(self):
        with TemporaryDirectory() as temp_dir:
            store = Path(temp_dir) / "Epic Games Store"
            account = store / ("a" * 32)
            (account / "Config").mkdir(parents=True)
            old = store / ("b" * 32) / "SaveGames"
            old.mkdir(parents=True)
            (old / "ChoicesMade.sav").touch()
            self.assertEqual(save_discovery._epic_config_save_dir(store), account / "SaveGames")
            (old.parent / "Config").mkdir()
            self.assertEqual(save_discovery._epic_config_save_dir(store), store / "SaveGames")

    def test_game_selection_refreshes_only_the_account_config_and_never_persists_a_save_override(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            ctx = KH3Context.__new__(KH3Context)
            ctx.ue4ss_log_override = ctx.probe_config_override = ctx.kh3_mods_dir_override = False
            ctx.bridge_dir = Path("bridge")
            with patch("worlds.kh3.Client.resolve_kh3_save_dir_for_root", return_value=root / "account"), \
                    patch("worlds.kh3.Client.Utils.persistent_store") as store:
                ctx.set_kh3_dir(root, persist=True)
            self.assertEqual(ctx.config_save_dir, root / "account")
            self.assertIsNone(ctx.seed_save_dir)
            store.assert_called_once_with("kh3_client", "kh3_dir", str(ctx.kh3_dir))

    def test_display_save_dir_never_falls_back_to_the_account_folder(self):
        ctx = KH3Context.__new__(KH3Context)
        for store in ("Steam", "Epic Games Store"):
            ctx.config_save_dir = Path("Documents", "My Games", "KINGDOM HEARTS III", store, "account", "SaveGames")
            self.assertIsNone(ctx.seed_save_dir)
            ctx._apply_client_facade_plan = Mock()
            ctx.open_kh3_save_dir()
            ctx._apply_client_facade_plan.assert_not_called()

    def test_client_default_kh3_mods_dir_uses_content_paks_mods(self) -> None:
        with TemporaryDirectory() as temp_dir:
            game_root = Path(temp_dir) / "KINGDOM HEARTS III"
            win64_dir = game_root / "Binaries" / "Win64"
            expected = game_root / "Content" / "Paks" / "~mods"

            with patch.dict(os.environ, {"KH3_WIN64_DIR": str(win64_dir)}, clear=False):
                os.environ.pop("KH3_MODS_DIR", None)
                self.assertEqual(resolve_default_kh3_mods_dir(), expected.resolve())


    def test_client_caches_installed_seed_pak_metadata_across_reinstall_until_pak_changes(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            mods_dir = root / "~mods"
            mods_dir.mkdir()
            pak_path = mods_dir / "pakchunk9-Sora-randomizer-AP_123456789-1_99_P.pak"
            managed_pak = root / "managed" / pak_path.name
            managed_pak.parent.mkdir()
            managed_pak.write_bytes(b"seed-pak")
            shutil.copy2(managed_pak, pak_path)
            cache_path = root / "cache" / "seed-pak-metadata.json"
            metadata = {
                "format": "kh3_ap_seed_metadata",
                "seed": "AP_123456789",
                "slot": 1,
                "slot_name": "Sora",
            }

            with patch.object(
                seed_paks,
                "extract_kh3_ap_seed_metadata_from_pak",
                return_value=metadata,
            ) as extract_metadata:
                first = seed_paks.load_installed_kh3_ap_seed_metadata(
                    mods_dir,
                    expected_seed="123456789",
                    metadata_cache_path=cache_path,
                )
                second = seed_paks.load_installed_kh3_ap_seed_metadata(
                    mods_dir,
                    expected_seed="123456789",
                    metadata_cache_path=cache_path,
                )
                pak_path.unlink()
                shutil.copy2(managed_pak, pak_path)
                third = seed_paks.load_installed_kh3_ap_seed_metadata(
                    mods_dir,
                    expected_seed="123456789",
                    metadata_cache_path=cache_path,
                )
                pak_path.write_bytes(b"changed-seed-pak")
                fourth = seed_paks.load_installed_kh3_ap_seed_metadata(
                    mods_dir,
                    expected_seed="123456789",
                    metadata_cache_path=cache_path,
                )

            self.assertEqual(first, (metadata, pak_path.resolve()))
            self.assertEqual(second, first)
            self.assertEqual(third, first)
            self.assertEqual(fourth, first)
            self.assertEqual(extract_metadata.call_count, 2)
            self.assertTrue(cache_path.is_file())


    def test_metadata_identity_accepts_sanitized_names_without_weakening_seed_or_slot(self) -> None:
        cases = (
            ("Shit Dom Fart", "Shit_Dom_Fart"),
            ("Player: /Name?", "Player_Name"),
            ("..Player__", "Player"),
            ("\u65e5\u672c", "Player"),
            ("Player_Name-2.0", "Player_Name-2.0"),
        )
        for name, filename_name in cases:
            with self.subTest(name=name):
                pak = f"pakchunk9-{filename_name}-randomizer-AP_60034101943795214820-2_99_P.pak"
                metadata = {
                    "format": "kh3_ap_seed_metadata", "seed": "AP_60034101943795214820",
                    "slot": 2, "slot_name": name,
                }
                self.assertTrue(seed_paks.kh3_ap_seed_metadata_matches_pak(metadata, pak))
                for changes in ({"slot": 3}, {"slot": True}, {"seed": "AP_99999999999999999999"},
                                {"slot_name": "Different Player"}, {"slot_name": ""}):
                    self.assertFalse(seed_paks.kh3_ap_seed_metadata_matches_pak(metadata | changes, pak))
                self.assertEqual(metadata["slot_name"], name)


    def test_client_open_kh3_mods_dir_creates_folder_before_opening(self) -> None:
        with TemporaryDirectory() as temp_dir:
            ctx = KH3Context.__new__(KH3Context)
            ctx.kh3_mods_dir = Path(temp_dir) / "KINGDOM HEARTS III" / "Content" / "Paks" / "~mods"

            with patch("worlds.kh3.Client.Utils.open_file") as open_file:
                ctx.open_kh3_mods_dir()

            self.assertTrue(ctx.kh3_mods_dir.is_dir())
            open_file.assert_called_once_with(ctx.kh3_mods_dir)

    def test_client_open_bridge_dir_uses_bound_context_method(self) -> None:
        with TemporaryDirectory() as temp_dir:
            ctx = KH3Context.__new__(KH3Context)
            ctx.bridge_dir = Path(temp_dir) / "kh3" / "bridge" / "seed_player"
            ctx.bridge_dir.mkdir(parents=True)

            with patch("worlds.kh3.Client.Utils.open_file") as open_file:
                ctx.open_bridge_dir()

            open_file.assert_called_once_with(ctx.bridge_dir)

    def _pin_goa_test_payload(self, data: bytes = b"goa") -> None:
        cache_dir = TemporaryDirectory()
        self.addCleanup(cache_dir.cleanup)
        patches = (
            patch.object(goa_download, "KH3_GOA_MOD_SIZE", len(data)),
            patch.object(goa_download, "KH3_GOA_MOD_SHA256", hashlib.sha256(data).hexdigest().upper()),
            patch("worlds.kh3.client_support.command_executor.goa_mod_status_cache_path",
                  return_value=Path(cache_dir.name) / "goa-status.json"),
        )
        for item in patches:
            item.start()
            self.addCleanup(item.stop)

    def test_client_download_goa_mod_uses_pinned_asset_without_metadata_request(self) -> None:
        self._pin_goa_test_payload()
        with TemporaryDirectory() as temp_dir:
            mods_dir = Path(temp_dir) / "~mods"
            ctx = KH3Context.__new__(KH3Context)
            ctx.kh3_mods_dir = mods_dir
            with patch.object(goa_download.urllib.request, "urlopen", return_value=BytesIO(b"goa")) as urlopen:
                ctx.download_goa_mod()
            urlopen.assert_called_once()
            self.assertEqual(urlopen.call_args.args[0].full_url, goa_download.KH3_GOA_MOD_DOWNLOAD_URL)
            self.assertIn(f"/releases/download/{goa_download.KH3_GOA_MOD_RELEASE_TAG}/", urlopen.call_args.args[0].full_url)
            self.assertEqual((mods_dir / goa_download.KH3_GOA_MOD_FILE_NAME).read_bytes(), b"goa")

    def test_client_download_goa_mod_does_not_fall_back_to_lower_release(self) -> None:
        self._pin_goa_test_payload()
        with TemporaryDirectory() as temp_dir:
            mods_dir = Path(temp_dir) / "~mods"
            ctx = KH3Context.__new__(KH3Context)
            ctx.kh3_mods_dir = mods_dir
            with patch.object(goa_download.urllib.request, "urlopen", side_effect=OSError("pinned release not found")) as urlopen:
                ctx.download_goa_mod()
            urlopen.assert_called_once()
            self.assertEqual(urlopen.call_args.args[0].full_url, goa_download.KH3_GOA_MOD_DOWNLOAD_URL)
            self.assertEqual(list(mods_dir.iterdir()), [])

    def test_client_goa_mod_status_checks_installed_bytes_without_network(self) -> None:
        self._pin_goa_test_payload()
        with TemporaryDirectory() as temp_dir:
            mods_dir = Path(temp_dir) / "~mods"
            mods_dir.mkdir()
            target = mods_dir / goa_download.KH3_GOA_MOD_FILE_NAME
            with patch.object(goa_download.urllib.request, "urlopen", side_effect=AssertionError("network used")):
                for data, expected in ((b"old", "outdated"), (b"goa", "current")):
                    with self.subTest(data=data):
                        target.write_bytes(data)
                        status = goa_mod_install_status(mods_dir)
                        self.assertEqual(status["status"], expected)
                        self.assertEqual(status["installed_path"], target)
                        self.assertEqual(status["expected_size"], 3)
                        self.assertEqual(status["expected_sha256"], hashlib.sha256(b"goa").hexdigest().upper())
                        self.assertEqual(status["expected_version"], goa_download.KH3_GOA_MOD_RELEASE_TAG)

    def test_client_goa_status_startup_path_uses_cached_hash_only(self) -> None:
        self._pin_goa_test_payload()
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            mods_dir = root / "~mods"
            mods_dir.mkdir()
            target = mods_dir / goa_download.KH3_GOA_MOD_FILE_NAME
            target.write_bytes(b"goa")
            cache_path = root / "cache" / "goa-status.json"
            with (
                patch.object(goa_download.urllib.request, "urlopen", side_effect=AssertionError("network used")),
                patch.object(goa_download, "_sha256_file", side_effect=AssertionError("hash used")),
            ):
                cold_status = goa_mod_install_status(mods_dir, cache_path=cache_path, allow_hash=False)
            self.assertEqual(cold_status["status"], "unknown")
            self.assertTrue(cold_status["verification_deferred"])
            self.assertEqual(cold_status["expected_version"], goa_download.KH3_GOA_MOD_RELEASE_TAG)
            self.assertFalse(cache_path.exists())
            with (
                patch.object(goa_download.urllib.request, "urlopen", side_effect=AssertionError("network used")),
                patch.object(goa_download, "_sha256_file", wraps=goa_download._sha256_file) as hash_file,
            ):
                refreshed_status = goa_mod_install_status(mods_dir, cache_path=cache_path)
            self.assertEqual(refreshed_status["status"], "current")
            hash_file.assert_called_once_with(target)
            with (
                patch.object(goa_download.urllib.request, "urlopen", side_effect=AssertionError("network used")),
                patch.object(goa_download, "_sha256_file", side_effect=AssertionError("hash used")),
            ):
                cached_status = goa_mod_install_status(mods_dir, cache_path=cache_path, allow_hash=False)
            self.assertEqual(cached_status["status"], "current")

    def test_client_download_goa_mod_replaces_existing_goa_paks(self) -> None:
        self._pin_goa_test_payload()
        with TemporaryDirectory() as temp_dir:
            mods_dir = Path(temp_dir) / "~mods"
            mods_dir.mkdir()
            old_goa = mods_dir / "pakchunk99-GardenOfAssemblageRandomizer_old_99_P.pak"
            unrelated_pak = mods_dir / "pakchunk9-Player-randomizer-AP_123-1_99_P.pak"
            old_goa.write_bytes(b"old")
            unrelated_pak.write_bytes(b"keep")
            ctx = KH3Context.__new__(KH3Context)
            ctx.kh3_mods_dir = mods_dir
            with patch.object(goa_download.urllib.request, "urlopen", return_value=BytesIO(b"goa")):
                ctx.download_goa_mod()
            self.assertEqual((mods_dir / goa_download.KH3_GOA_MOD_FILE_NAME).read_bytes(), b"goa")
            self.assertFalse(old_goa.exists())
            self.assertEqual(unrelated_pak.read_bytes(), b"keep")
            self.assertFalse(list(mods_dir.glob("*.download")))

    def test_client_download_goa_mod_skips_current_pak_and_removes_stale_goa_paks(self) -> None:
        self._pin_goa_test_payload()
        with TemporaryDirectory() as temp_dir:
            mods_dir = Path(temp_dir) / "~mods"
            mods_dir.mkdir()
            target = mods_dir / goa_download.KH3_GOA_MOD_FILE_NAME
            old_goa = mods_dir / "pakchunk99-GardenOfAssemblageRandomizer_old_99_P.pak"
            target.write_bytes(b"goa")
            old_goa.write_bytes(b"old")
            ctx = KH3Context.__new__(KH3Context)
            ctx.kh3_mods_dir = mods_dir
            with self.assertLogs("Client", level="INFO") as captured_logs:
                with patch.object(goa_download.urllib.request, "urlopen", side_effect=AssertionError("network used")):
                    ctx.download_goa_mod()
            self.assertEqual(target.read_bytes(), b"goa")
            self.assertFalse(old_goa.exists())
            log_output = "\n".join(captured_logs.output)
            self.assertIn("verified); no update needed.", log_output)
            self.assertIn("Removed 1 older Garden of Assemblage pak(s).", log_output)
            self.assertNotIn("sha256", log_output)

    def test_client_download_goa_mod_keeps_existing_when_download_unavailable(self) -> None:
        self._pin_goa_test_payload()
        with TemporaryDirectory() as temp_dir:
            mods_dir = Path(temp_dir) / "~mods"
            mods_dir.mkdir()
            target = mods_dir / goa_download.KH3_GOA_MOD_FILE_NAME
            target.write_bytes(b"installed")
            ctx = KH3Context.__new__(KH3Context)
            ctx.kh3_mods_dir = mods_dir
            with patch.object(goa_download.urllib.request, "urlopen", side_effect=OSError("offline")):
                ctx.download_goa_mod()
            self.assertEqual(target.read_bytes(), b"installed")

    def test_client_download_goa_mod_http_403_keeps_existing_goa_pak(self) -> None:
        self._pin_goa_test_payload()
        with TemporaryDirectory() as temp_dir:
            mods_dir = Path(temp_dir) / "~mods"
            mods_dir.mkdir()
            target = mods_dir / goa_download.KH3_GOA_MOD_FILE_NAME
            target.write_bytes(b"installed")
            error = HTTPError(goa_download.KH3_GOA_MOD_DOWNLOAD_URL, 403, "forbidden", {}, BytesIO(b"forbidden"))
            with patch.object(goa_download.urllib.request, "urlopen", side_effect=error) as urlopen:
                goa_download.download_goa_mod(mods_dir)
            urlopen.assert_called_once()
            self.assertEqual(target.read_bytes(), b"installed")

    def test_client_download_goa_mod_install_failure_keeps_existing_goa_pak(self) -> None:
        self._pin_goa_test_payload(b"replacement")
        with TemporaryDirectory() as temp_dir:
            mods_dir = Path(temp_dir) / "~mods"
            mods_dir.mkdir()
            target = mods_dir / goa_download.KH3_GOA_MOD_FILE_NAME
            target.write_bytes(b"installed")
            with (
                patch.object(goa_download.urllib.request, "urlopen", return_value=BytesIO(b"replacement")),
                patch("pathlib.Path.replace", side_effect=OSError("synthetic install failure")),
            ):
                goa_download.download_goa_mod(mods_dir)
            self.assertEqual(target.read_bytes(), b"installed")
            self.assertFalse(list(mods_dir.glob("*.download")))

    def test_client_download_goa_mod_uses_ssl_context(self) -> None:
        self._pin_goa_test_payload()
        with TemporaryDirectory() as temp_dir:
            context = object()
            ctx = KH3Context.__new__(KH3Context)
            ctx.kh3_mods_dir = Path(temp_dir) / "~mods"
            with (
                patch.object(goa_download, "_goa_mod_ssl_context", return_value=context),
                patch.object(goa_download.urllib.request, "urlopen", return_value=BytesIO(b"goa")) as urlopen,
            ):
                ctx.download_goa_mod()
            urlopen.assert_called_once()
            self.assertIs(urlopen.call_args.kwargs.get("context"), context)

    def test_client_export_debug_bundle_collects_bridge_log_and_crash_dump(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            kh3_dir = root / "KINGDOM HEARTS III"
            win64_dir = kh3_dir / "Binaries" / "Win64"
            bridge_dir = root / "bridge" / "seed_PlayerKH"
            mods_dir = kh3_dir / "Content" / "Paks" / "~mods"
            save_dir = root / "SaveGames"
            output_dir = root / "debug"
            win64_dir.mkdir(parents=True)
            bridge_dir.mkdir(parents=True)
            mods_dir.mkdir(parents=True)
            save_dir.mkdir()
            (bridge_dir / "runtime_loot_event.json").write_text('{"bridge_key":"TreasureTT:TT_SBOX_001"}', encoding="utf-8")
            (bridge_dir / "item_delivery_ledger.json").write_text(json.dumps({
                "protocol_name": BRIDGE_PROTOCOL_NAME,
                "protocol_version": BRIDGE_PROTOCOL_VERSION,
                "items": {
                    "0": {
                        "index": 0,
                        "item_name": "Mythril Shard",
                        "location_name": "AP Quest",
                        "status": "applied",
                        "replay_policy": "runtime_only",
                        "apply_source": "runtime_item_apply_event",
                        "applied_at_utc": "2026-04-30T04:56:06Z",
                    }
                },
                "updated_at_utc": "2026-04-30T04:56:07Z",
            }), encoding="utf-8")
            (win64_dir / "UE4SS.log").write_text("ue4ss log", encoding="utf-8")
            (win64_dir / "UE4SS.dll").write_bytes(b"ue4ss")
            (win64_dir / "UE4SS-settings.ini").write_text("bUseUObjectArrayCache = false\n", encoding="utf-8")
            (win64_dir / "override.txt").write_text(".\n", encoding="utf-8")
            (win64_dir / "dwmapi.dll").write_bytes(b"proxy")
            (win64_dir / "xinput1_3.dll").write_bytes(b"xinput")
            preferred_ue4ss_dir = win64_dir / "ue4ss"
            preferred_ue4ss_dir.mkdir()
            (preferred_ue4ss_dir / "UE4SS.dll").write_bytes(b"other-runtime")
            (preferred_ue4ss_dir / "UE4SS-settings.ini").write_text("other settings\n", encoding="utf-8")
            (preferred_ue4ss_dir / "MemberVariableLayout.ini").write_text("other layout\n", encoding="utf-8")
            (preferred_ue4ss_dir / "VTableLayout.ini").write_text("other vtable\n", encoding="utf-8")
            (preferred_ue4ss_dir / "Mods").mkdir()
            (preferred_ue4ss_dir / "Mods" / "mods.txt").write_text("99SaveSlots : 1\n", encoding="utf-8")
            (win64_dir / "UE4SS_Signatures").mkdir()
            (win64_dir / "UE4SS_Signatures" / "FName_Constructor.notlua").write_text("fname", encoding="utf-8")
            (win64_dir / "UE4SS_Signatures" / "GUObjectArray.lua").write_text("objects", encoding="utf-8")
            custom_config_dir = win64_dir / "CustomGameConfigs" / "Kingdom Hearts 3"
            custom_config_dir.mkdir(parents=True)
            (custom_config_dir / "MemberVariableLayout.ini").write_text("layout", encoding="utf-8")
            (custom_config_dir / "UE4SS-settings.ini").write_text("HookProcessInternal = 0\n", encoding="utf-8")
            (custom_config_dir / "VTableLayout.ini").write_text("vtable", encoding="utf-8")
            (custom_config_dir / "UE4SS_Signatures").mkdir()
            legacy_custom_config_dir = win64_dir / "KINGDOM HEARTS III"
            legacy_custom_config_dir.mkdir()
            (legacy_custom_config_dir / "MemberVariableLayout.ini").write_text("layout", encoding="utf-8")
            (legacy_custom_config_dir / "UE4SS-settings.ini").write_text("HookProcessInternal = 0\n", encoding="utf-8")
            (legacy_custom_config_dir / "VTableLayout.ini").write_text("vtable", encoding="utf-8")
            (legacy_custom_config_dir / "UE4SS_Signatures").mkdir()
            (win64_dir / "Mods").mkdir()
            (win64_dir / "Mods" / "mods.txt").write_text("KH3APProbeCpp : 1\n", encoding="utf-8")
            probe_dll = win64_dir / "Mods" / "KH3APProbeCpp" / "dlls" / "main.dll"
            probe_dll.parent.mkdir(parents=True)
            probe_dll.write_bytes(b"probe")
            (win64_dir / "Mods" / "KH3APProbeCpp" / "config.lua").write_text("return {}\n", encoding="utf-8")
            (win64_dir / "Mods" / "KH3APProbeCpp" / "runtime_item_apply_event.json").write_text(json.dumps({
                "protocol_name": BRIDGE_PROTOCOL_NAME,
                "protocol_version": BRIDGE_PROTOCOL_VERSION,
                "request_id": "runtime-grant-batch-debug-cpp",
                "action_kind": "runtime_item_grant_batch",
                "status": "applied",
                "applied_indices": [20],
            }, indent=2), encoding="utf-8")
            (win64_dir / "Mods" / "KH3APProbeCpp" / "runtime_grant_cpp_profile.jsonl").write_text(
                '{"event":"runtime_batch_apply_event_write"}\n',
                encoding="utf-8",
            )
            legacy_probe_dll = win64_dir / "KINGDOM HEARTS III" / "Mods" / "KH3APProbeCpp" / "dlls" / "main.dll"
            legacy_probe_dll.parent.mkdir(parents=True)
            legacy_probe_dll.write_bytes(b"legacy-probe")
            (win64_dir / "KINGDOM HEARTS III" / "Mods" / "mods.txt").write_text("KH3APProbeCpp : 1\n", encoding="utf-8")
            (win64_dir / "crash_2026_04_29_16_36_19.dmp").write_bytes(b"dump")
            (mods_dir / "pakchunk9-PlayerKH-randomizer-AP_123-1_99_P.pak").write_bytes(b"pak")
            randomizer_saves = {
                "ChoicesMade.sav": b"choices",
                "FlagDataDW.sav": b"flag-data",
                "PlayerStart.sav": b"player-start",
                "RandomizerRetry.sav": b"retry",
                "SavePointFZ.sav": b"save-point",
                "WorldSaveDone.sav": b"world-done",
            }
            for name, contents in randomizer_saves.items():
                (save_dir / name).write_bytes(contents)
            retired_saves = (
                "RandomizerEvents.sav", "RandomizerChests.sav", "RandomizerVBonus.sav", "RandomizerLevelUp.sav",
            )
            for name in retired_saves:
                (save_dir / name).write_bytes(b"retired-sidecar")
            (save_dir / "KHIII_slot1.sav").write_bytes(b"vanilla-slot")
            (save_dir / "UnrelatedMod.sav").write_bytes(b"not-allowlisted")
            vanilla_data_dir = save_dir / "kh3sv2" / "data"
            vanilla_data_dir.mkdir(parents=True)
            (vanilla_data_dir / "KHIII_slot1.bin").write_bytes(b"vanilla-bin-slot")
            (vanilla_data_dir / "KHIII_system.bin").write_bytes(b"vanilla-system")

            with (
                patch(
                    "worlds.kh3.client_support.debug_bundle.get_process_status",
                    return_value={"running": True, "pid": 4242, "started_at_utc": "2026-04-30T04:56:00Z"},
                ),
                patch(
                    "worlds.kh3.client_support.debug_bundle.get_process_module_snapshot",
                    return_value={
                        "status": "collected",
                        "modules": [{"name": "UE4SS.dll", "path": str(win64_dir / "UE4SS.dll"), "size": 5}],
                        "missing_modules": ["main.dll"],
                    },
                ),
            ):
                result = export_kh3_debug_bundle(
                    kh3_dir=kh3_dir,
                    bridge_dir=bridge_dir,
                    kh3_mods_dir=mods_dir,
                    save_dir=save_dir,
                    ue4ss_log=win64_dir / "UE4SS.log",
                    output_dir=output_dir,
                    include_crash_dumps=True,
                )

            bundle_path = Path(result["bundle_path"])
            self.assertTrue(bundle_path.is_file())
            with zipfile.ZipFile(bundle_path) as archive:
                names = set(archive.namelist())
                self.assertIn("debug_summary.json", names)
                self.assertIn("bridge/seed_PlayerKH/runtime_loot_event.json", names)
                self.assertIn("bridge/seed_PlayerKH/item_delivery_ledger.json", names)
                self.assertIn("logs/UE4SS.log", names)
                self.assertIn("runtime/Win64/UE4SS-settings.ini", names)
                self.assertIn("runtime/Win64/override.txt", names)
                self.assertIn("runtime/Win64/ue4ss/UE4SS-settings.ini", names)
                self.assertIn("runtime/Win64/ue4ss/MemberVariableLayout.ini", names)
                self.assertIn("runtime/Win64/ue4ss/VTableLayout.ini", names)
                self.assertIn("runtime/Win64/ue4ss/Mods/mods.txt", names)
                self.assertIn("runtime/Win64/CustomGameConfigs/Kingdom Hearts 3/UE4SS-settings.ini", names)
                self.assertIn("runtime/Win64/CustomGameConfigs/Kingdom Hearts 3/MemberVariableLayout.ini", names)
                self.assertIn("runtime/Win64/KINGDOM HEARTS III/UE4SS-settings.ini", names)
                self.assertIn("runtime/Win64/KINGDOM HEARTS III/MemberVariableLayout.ini", names)
                self.assertIn("runtime/Win64/Mods/mods.txt", names)
                self.assertIn("runtime/Win64/Mods/KH3APProbeCpp/config.lua", names)
                self.assertIn("runtime/Win64/Mods/KH3APProbeCpp/runtime_item_apply_event.json", names)
                self.assertIn("runtime/Win64/Mods/KH3APProbeCpp/runtime_grant_cpp_profile.jsonl", names)
                self.assertIn("crashes/crash_2026_04_29_16_36_19.dmp", names)
                for name, contents in randomizer_saves.items():
                    archive_name = f"randomizer-saves/{name}"
                    self.assertIn(archive_name, names)
                    self.assertEqual(archive.read(archive_name), contents)
                for name in retired_saves:
                    self.assertNotIn(f"randomizer-saves/{name}", names)
                self.assertNotIn("randomizer-saves/KHIII_slot1.sav", names)
                self.assertNotIn("randomizer-saves/UnrelatedMod.sav", names)
                self.assertNotIn("randomizer-saves/KHIII_slot1.bin", names)
                self.assertNotIn("randomizer-saves/KHIII_system.bin", names)
                self.assertNotIn("pakchunk9-PlayerKH-randomizer-AP_123-1_99_P.pak", names)
                summary = json.loads(archive.read("debug_summary.json").decode("utf-8"))
                self.assertEqual(summary["installed_paks"][0]["size"], 3)
                self.assertEqual(summary["crash_dumps"][0]["size"], 4)
                self.assertTrue(summary["bridge_files"]["item_delivery_ledger.json"]["exists"])
                self.assertEqual(summary["runtime_files"]["UE4SS.dll"]["sha256"], "35C207762B07DA5DC56F5B5AD8A1722E57065787AF5EA008177C32D80794912A")
                self.assertTrue(summary["runtime_files"]["override.txt"]["exists"])
                self.assertTrue(summary["runtime_files"]["ue4ss/UE4SS.dll"]["exists"])
                self.assertTrue(summary["runtime_files"]["ue4ss/Mods/mods.txt"]["exists"])
                self.assertTrue(summary["runtime_files"]["CustomGameConfigs/Kingdom Hearts 3/UE4SS-settings.ini"]["exists"])
                self.assertTrue(summary["runtime_files"]["KINGDOM HEARTS III/UE4SS-settings.ini"]["exists"])
                self.assertTrue(summary["runtime_files"]["Mods/KH3APProbeCpp/dlls/main.dll"]["exists"])
                self.assertTrue(summary["runtime_files"]["KINGDOM HEARTS III/Mods/mods.txt"]["exists"])
                self.assertTrue(summary["runtime_files"]["KINGDOM HEARTS III/Mods/KH3APProbeCpp/dlls/main.dll"]["exists"])
                self.assertTrue(summary["runtime_sidecar_files"]["Mods/KH3APProbeCpp/runtime_item_apply_event.json"]["exists"])
                self.assertTrue(summary["runtime_sidecar_files"]["Mods/KH3APProbeCpp/runtime_grant_cpp_profile.jsonl"]["exists"])
                self.assertTrue(summary["game_process"]["running"])
                self.assertEqual(summary["game_process"]["runtime_module_snapshot"]["missing_modules"], ["main.dll"])
                self.assertEqual(set(summary["randomizer_save_files"]), set(randomizer_saves))
                self.assertEqual(result["randomizer_save_count"], len(randomizer_saves))
                self.assertEqual(summary["item_delivery_ledger"]["status_counts"], {"applied": 1})
                self.assertEqual(summary["item_delivery_ledger"]["replay_policy_counts"], {"runtime_only": 1})

    def test_client_export_debug_bundle_collects_latest_unreal_crash_reports(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            kh3_dir = root / "KINGDOM HEARTS III"
            win64_dir = kh3_dir / "Binaries" / "Win64"
            mods_dir = kh3_dir / "Content" / "Paks" / "~mods"
            save_dir = root / "SaveGames"
            output_dir = root / "debug"
            local_appdata = root / "LocalAppData"
            crash_root = local_appdata / "KINGDOM HEARTS III" / "Saved" / "Crashes"
            win64_dir.mkdir(parents=True)
            mods_dir.mkdir(parents=True)
            save_dir.mkdir()
            crash_root.mkdir(parents=True)

            def write_report(name: str, timestamp: float, dump_name: str = "UE4Minidump.dmp") -> None:
                report_dir = crash_root / name
                report_dir.mkdir()
                dump_path = report_dir / dump_name
                context_path = report_dir / "CrashContext.runtime-xml"
                dump_path.write_bytes(name.encode("ascii"))
                context_path.write_text(f"<Crash>{name}</Crash>\n", encoding="utf-8")
                for path in (report_dir, dump_path, context_path):
                    os.utime(path, (timestamp, timestamp))

            today = datetime.now().replace(hour=12, minute=0, second=0, microsecond=0).timestamp()
            write_report("UE4CC-Windows-oldest", today)
            write_report("UE4CC-Windows-middle", today + 100)
            write_report("UE4CC-Windows-newest", today + 200, "UE4Minidump(1).dmp")

            with patch.dict(os.environ, {"LOCALAPPDATA": str(local_appdata)}):
                result = export_kh3_debug_bundle(
                    kh3_dir=kh3_dir,
                    bridge_dir=None,
                    kh3_mods_dir=mods_dir,
                    save_dir=save_dir,
                    ue4ss_log=None,
                    output_dir=output_dir,
                    include_crash_dumps=True,
                    max_crash_dumps=2,
                )

            bundle_path = Path(result["bundle_path"])
            with zipfile.ZipFile(bundle_path) as archive:
                names = set(archive.namelist())
                self.assertIn("crashes/unreal/UE4CC-Windows-newest/UE4Minidump(1).dmp", names)
                self.assertIn("crashes/unreal/UE4CC-Windows-newest/CrashContext.runtime-xml", names)
                self.assertIn("crashes/unreal/UE4CC-Windows-middle/UE4Minidump.dmp", names)
                self.assertIn("crashes/unreal/UE4CC-Windows-middle/CrashContext.runtime-xml", names)
                self.assertNotIn("crashes/unreal/UE4CC-Windows-oldest/UE4Minidump.dmp", names)
                summary = json.loads(archive.read("debug_summary.json").decode("utf-8"))
                self.assertEqual(len(summary["crash_reports"]), 2)
                self.assertEqual(len(summary["crash_dumps"]), 2)

    def test_client_uninstall_ap_removes_runtime_probe_and_randomizer_files(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            kh3_root = root / "EGS" / "KH_3" / "KINGDOM HEARTS III"
            win64 = kh3_root / "Binaries" / "Win64"
            mods_dir = kh3_root / "Content" / "Paks" / "~mods"
            win64.mkdir(parents=True)
            mods_dir.mkdir(parents=True)

            ap_pak = mods_dir / "pakchunk9-PlayerKH-randomizer-AP_22222222222222222222-1_99_P.pak"
            goa_pak = mods_dir / "pakchunk99-GardenOfAssemblageRandomizer_99_P.pak"
            unrelated_pak = mods_dir / "pakchunk99-unrelated_99_P.pak"
            ap_pak.write_bytes(b"ap")
            goa_pak.write_bytes(b"goa")
            unrelated_pak.write_bytes(b"other")

            for file_name in installer_ue4ss_config.UE4SS_MANAGED_FILES:
                (win64 / file_name).write_bytes(b"managed")
            (win64 / "UE4SS_Signatures").mkdir()
            (win64 / "UE4SS_Signatures" / "FName_Constructor.lua").write_text("sig", encoding="utf-8")
            custom_config = win64 / "CustomGameConfigs" / "Kingdom Hearts 3"
            custom_config.mkdir(parents=True)
            (custom_config / "UE4SS-settings.ini").write_text("settings", encoding="utf-8")
            probe_config = win64 / "Mods" / "KH3APProbeCpp" / "config.lua"
            probe_config.parent.mkdir(parents=True)
            probe_config.write_text("return {}\n", encoding="utf-8")
            probe_dll = win64 / "Mods" / "KH3APProbeCpp" / "dlls" / "main.dll"
            probe_dll.parent.mkdir(parents=True)
            probe_dll.write_bytes(b"probe")
            mods_txt = win64 / "Mods" / "mods.txt"
            mods_txt.write_text("ActorDumperMod : 0\nKH3APProbeCpp : 1\n", encoding="utf-8")
            legacy_mods_txt = win64 / "KINGDOM HEARTS III" / "Mods" / "mods.txt"
            legacy_mods_txt.parent.mkdir(parents=True)
            legacy_mods_txt.write_text("KH3APProbeCpp : 1\n", encoding="utf-8")
            legacy_probe = win64 / "KINGDOM HEARTS III" / "Mods" / "KH3APProbeCpp" / "dlls" / "main.dll"
            legacy_probe.parent.mkdir(parents=True)
            legacy_probe.write_bytes(b"legacy")
            path_specific_probe = win64 / "KH_3" / "Mods" / "KH3APProbeCpp" / "dlls" / "main.dll"
            path_specific_probe.parent.mkdir(parents=True)
            path_specific_probe.write_bytes(b"path-specific")
            path_specific_mods_txt = win64 / "KH_3" / "Mods" / "mods.txt"
            path_specific_mods_txt.write_text(
                "ActorDumperMod : 0\nKH3APProbeCpp : 1\n",
                encoding="utf-8",
            )

            ctx = KH3Context.__new__(KH3Context)
            ctx.kh3_dir = kh3_root
            ctx.kh3_mods_dir = mods_dir
            ctx.config_save_dir = root / "SaveGames"

            ctx.uninstall_kh3_ap_files()

            self.assertFalse(ap_pak.exists())
            self.assertFalse(goa_pak.exists())
            self.assertTrue(unrelated_pak.exists())
            self.assertFalse((win64 / "UE4SS.dll").exists())
            self.assertFalse((win64 / "UE4SS_Signatures").exists())
            self.assertFalse(custom_config.exists())
            self.assertFalse(probe_config.parent.exists())
            self.assertFalse(probe_dll.parent.parent.exists())
            self.assertFalse(legacy_probe.parent.parent.exists())
            self.assertFalse(path_specific_probe.parent.parent.exists())
            self.assertEqual(mods_txt.read_text(encoding="utf-8"), "ActorDumperMod : 0\n")
            self.assertFalse(legacy_mods_txt.exists())
            self.assertEqual(path_specific_mods_txt.read_text(encoding="utf-8"), "ActorDumperMod : 0\n")

    def test_runtime_uninstall_keeps_the_players_custom_music(self) -> None:
        with TemporaryDirectory() as temp_dir:
            kh3_root = Path(temp_dir) / "KINGDOM HEARTS III"
            win64 = kh3_root / "Binaries" / "Win64"
            probe_dir = win64 / "Mods" / "KH3APProbeCpp"
            probe_dll = probe_dir / "dlls" / "main.dll"
            probe_dll.parent.mkdir(parents=True)
            probe_dll.write_bytes(b"probe")
            (probe_dir / "config.lua").write_text("return {}\n", encoding="utf-8")
            song = probe_dir / "custom_music" / "GoA_01.ogg"
            song.parent.mkdir()
            song.write_bytes(b"music")

            result = runtime_cleanup.uninstall_kh3_ap_files(kh3_root, kh3_root / "Content" / "Paks" / "~mods")

            self.assertFalse(probe_dll.parent.exists())
            self.assertFalse((probe_dir / "config.lua").exists())
            self.assertEqual(song.read_bytes(), b"music")
            self.assertEqual(result["preserved"], [str(song.parent)])

    def test_runtime_uninstall_plan_lists_targets_without_mutating_install(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            kh3_root = root / "KINGDOM HEARTS III"
            win64 = kh3_root / "Binaries" / "Win64"
            mods_dir = kh3_root / "Content" / "Paks" / "~mods"
            probe_dir = win64 / "Mods" / "KH3APProbeCpp"
            probe_dir.mkdir(parents=True)
            mods_dir.mkdir(parents=True)
            ap_pak = mods_dir / "pakchunk9-PlayerKH-randomizer-AP_22222222222222222222-1_99_P.pak"
            goa_pak = mods_dir / "pakchunk99-GardenOfAssemblageRandomizer_99_P.pak"
            unrelated_pak = mods_dir / "pakchunk99-unrelated_99_P.pak"
            ap_pak.write_bytes(b"ap")
            goa_pak.write_bytes(b"goa")
            unrelated_pak.write_bytes(b"other")
            probe_file = probe_dir / "config.lua"
            probe_file.write_text("return {}\n", encoding="utf-8")

            plan = runtime_cleanup.plan_uninstall_kh3_ap_files(kh3_root, mods_dir)

            self.assertEqual(set(plan.pak_files), {ap_pak, goa_pak})
            self.assertIn(probe_dir, plan.runtime_dirs)
            self.assertNotIn(unrelated_pak, plan.pak_files)
            self.assertTrue(ap_pak.exists())
            self.assertTrue(goa_pak.exists())
            self.assertTrue(unrelated_pak.exists())
            self.assertTrue(probe_file.exists())

    def test_client_kh3_root_dir_accepts_win64_directory(self) -> None:
        with TemporaryDirectory() as temp_dir:
            game_root = Path(temp_dir) / "KINGDOM HEARTS III"
            win64_dir = game_root / "Binaries" / "Win64"

            self.assertEqual(normalize_kh3_root_dir(win64_dir), game_root.resolve())

    def test_client_kh3_root_dir_accepts_outer_steam_folder(self) -> None:
        with TemporaryDirectory() as temp_dir:
            steam_folder = Path(temp_dir) / "Steam" / "steamapps" / "common" / "KINGDOM HEARTS III"
            game_root = steam_folder / "KINGDOM HEARTS III"
            (game_root / "Binaries" / "Win64").mkdir(parents=True)

            self.assertEqual(normalize_kh3_root_dir(steam_folder), game_root.resolve())
            self.assertEqual(normalize_kh3_root_dir(game_root), game_root.resolve())

    def test_client_prefers_active_nested_ue4ss_log(self) -> None:
        with TemporaryDirectory() as temp_dir:
            game_root = Path(temp_dir) / "KINGDOM HEARTS III"
            win64_dir = game_root / "Binaries" / "Win64"
            nested_log = win64_dir / "KINGDOM HEARTS III" / "UE4SS.log"
            root_log = win64_dir / "UE4SS.log"
            nested_log.parent.mkdir(parents=True)
            root_log.write_text("old log", encoding="utf-8")
            nested_log.write_text("active log", encoding="utf-8")
            os.utime(root_log, (1000, 1000))
            os.utime(nested_log, (2000, 2000))

            self.assertEqual(kh3_ue4ss_log_from_root(game_root), nested_log)

    def test_client_prefers_active_proxy_preferred_ue4ss_log(self) -> None:
        with TemporaryDirectory() as temp_dir:
            game_root = Path(temp_dir) / "KINGDOM HEARTS III"
            win64_dir = game_root / "Binaries" / "Win64"
            preferred_log = win64_dir / "ue4ss" / "UE4SS.log"
            root_log = win64_dir / "UE4SS.log"
            preferred_log.parent.mkdir(parents=True)
            root_log.write_text("old root log", encoding="utf-8")
            preferred_log.write_text("active preferred log", encoding="utf-8")
            os.utime(root_log, (1000, 1000))
            os.utime(preferred_log, (3000, 3000))

            self.assertEqual(kh3_ue4ss_log_from_root(game_root), preferred_log)

    def test_client_prefers_active_egs_path_specific_ue4ss_log(self) -> None:
        with TemporaryDirectory() as temp_dir:
            outer_root = Path(temp_dir) / "Kingdom Hearts III and Re-Mind"
            game_root = outer_root / "KINGDOM HEARTS III"
            win64_dir = game_root / "Binaries" / "Win64"
            path_specific_log = win64_dir / outer_root.name / "UE4SS.log"
            root_log = win64_dir / "UE4SS.log"
            path_specific_log.parent.mkdir(parents=True)
            root_log.write_text("old root log", encoding="utf-8")
            path_specific_log.write_text("active EGS log", encoding="utf-8")
            os.utime(root_log, (1000, 1000))
            os.utime(path_specific_log, (4000, 4000))

            self.assertEqual(kh3_ue4ss_log_from_root(game_root), path_specific_log)

    def test_client_export_debug_bundle_collects_egs_path_specific_dump_and_log(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            outer_root = root / "Kingdom Hearts III and Re-Mind"
            kh3_dir = outer_root / "KINGDOM HEARTS III"
            win64_dir = kh3_dir / "Binaries" / "Win64"
            path_specific_dir = win64_dir / outer_root.name
            mods_dir = kh3_dir / "Content" / "Paks" / "~mods"
            save_dir = root / "SaveGames"
            output_dir = root / "debug"
            path_specific_dir.mkdir(parents=True)
            mods_dir.mkdir(parents=True)
            save_dir.mkdir()
            (path_specific_dir / "UE4SS.log").write_text("active EGS log", encoding="utf-8")
            (path_specific_dir / "UE4SS-settings.ini").write_text("HookProcessInternal = 0\n", encoding="utf-8")
            (path_specific_dir / "crash_2026_08_31_01_02_48.dmp").write_bytes(b"egs-dump")

            with patch.dict(os.environ, {"LOCALAPPDATA": str(root / "LocalAppData")}):
                result = export_kh3_debug_bundle(
                    kh3_dir=kh3_dir,
                    bridge_dir=None,
                    kh3_mods_dir=mods_dir,
                    save_dir=save_dir,
                    ue4ss_log=None,
                    output_dir=output_dir,
                    include_crash_dumps=True,
                )

            with zipfile.ZipFile(Path(result["bundle_path"])) as archive:
                names = set(archive.namelist())
                self.assertIn("logs/UE4SS.log", names)
                self.assertIn("crashes/crash_2026_08_31_01_02_48.dmp", names)
                self.assertIn(
                    "runtime/Win64/Kingdom Hearts III and Re-Mind/UE4SS-settings.ini",
                    names,
                )
                summary = json.loads(archive.read("debug_summary.json").decode("utf-8"))
                self.assertTrue(
                    summary["runtime_files"][
                        "Kingdom Hearts III and Re-Mind/UE4SS-settings.ini"
                    ]["exists"]
                )
                self.assertEqual(result["crash_dump_count"], 1)

    def test_client_resolves_kh3_executable_from_game_root(self) -> None:
        with TemporaryDirectory() as temp_dir:
            game_root = Path(temp_dir) / "KINGDOM HEARTS III"
            executable = game_root / "Binaries" / "Win64" / "KINGDOM HEARTS III.exe"
            executable.parent.mkdir(parents=True)
            executable.write_bytes(b"exe")

            self.assertEqual(resolve_kh3_executable_path(game_root), executable.resolve())

    def test_client_resolves_kh3_executable_from_outer_steam_folder(self) -> None:
        with TemporaryDirectory() as temp_dir:
            steam_folder = Path(temp_dir) / "KINGDOM HEARTS III"
            game_root = steam_folder / "KINGDOM HEARTS III"
            executable = game_root / "Binaries" / "Win64" / "KINGDOM HEARTS III.exe"
            executable.parent.mkdir(parents=True)
            executable.write_bytes(b"exe")

            self.assertEqual(resolve_kh3_executable_path(steam_folder), executable.resolve())

    def test_client_launch_kh3_game_uses_resolved_executable(self) -> None:
        with TemporaryDirectory() as temp_dir:
            game_root = Path(temp_dir) / "KINGDOM HEARTS III"
            executable = game_root / "Binaries" / "Win64" / "KINGDOM HEARTS III.exe"
            executable.parent.mkdir(parents=True)
            executable.write_bytes(b"exe")

            with patch("worlds.kh3.platform_support.game_launch.subprocess.Popen") as popen:
                launch_kh3_game_config(game_root)

            popen.assert_called_once()
            _, kwargs = popen.call_args
            self.assertEqual(kwargs["cwd"], str(executable.parent))
            self.assertEqual(popen.call_args.args[0], [str(executable)])

    def test_client_launch_kh3_game_uses_steam_uri_when_manifest_available(self) -> None:
        with TemporaryDirectory() as temp_dir:
            steamapps_dir = Path(temp_dir) / "SteamLibrary" / "steamapps"
            steam_folder = steamapps_dir / "common" / "KINGDOM HEARTS III"
            game_root = steam_folder / "KINGDOM HEARTS III"
            executable = game_root / "Binaries" / "Win64" / "KINGDOM HEARTS III.exe"
            executable.parent.mkdir(parents=True)
            executable.write_bytes(b"exe")
            (steamapps_dir / "appmanifest_2552450.acf").write_text(
                '"AppState"\n{\n'
                '    "appid"        "2552450"\n'
                '    "installdir"   "KINGDOM HEARTS III"\n'
                '}\n',
                encoding="utf-8",
            )

            with patch.object(game_launch, "os") as windows, \
                    patch("worlds.kh3.platform_support.game_launch.subprocess.Popen") as popen:
                windows.name = "nt"
                launch_kh3_game_config(steam_folder)

            windows.startfile.assert_called_once_with("steam://run/2552450")
            popen.assert_not_called()

    def test_client_launch_kh3_game_uses_steam_exe_without_user_id_override(self) -> None:
        with TemporaryDirectory() as temp_dir:
            steam_root = Path(temp_dir) / "Steam"
            steam_exe = steam_root / "steam.exe"
            steam_exe.parent.mkdir(parents=True)
            steam_exe.write_bytes(b"steam")
            steamapps_dir = steam_root / "steamapps"
            steam_folder = steamapps_dir / "common" / "KINGDOM HEARTS III"
            game_root = steam_folder / "KINGDOM HEARTS III"
            executable = game_root / "Binaries" / "Win64" / "KINGDOM HEARTS III.exe"
            executable.parent.mkdir(parents=True)
            executable.write_bytes(b"exe")
            (steamapps_dir / "appmanifest_2552450.acf").write_text(
                '"AppState"\n{\n'
                '    "appid"        "2552450"\n'
                '    "installdir"   "KINGDOM HEARTS III"\n'
                '}\n',
                encoding="utf-8",
            )

            with patch.dict(os.environ, {}, clear=True), \
                    patch.object(game_launch, "os") as windows, \
                    patch("worlds.kh3.platform_support.game_launch.subprocess.Popen") as popen:
                windows.name = "nt"
                launch_kh3_game_config(steam_folder)

            popen.assert_called_once()
            windows.startfile.assert_not_called()
            self.assertEqual(
                popen.call_args.args[0],
                [
                    str(steam_exe),
                    "-applaunch",
                    "2552450",
                ],
            )
            self.assertEqual(popen.call_args.kwargs["cwd"], str(steam_root))

    def test_client_resolves_steam_uri_from_app_manifest(self) -> None:
        with TemporaryDirectory() as temp_dir:
            steamapps_dir = Path(temp_dir) / "SteamLibrary" / "steamapps"
            game_root = steamapps_dir / "common" / "KINGDOM HEARTS III" / "KINGDOM HEARTS III"
            executable = game_root / "Binaries" / "Win64" / "KINGDOM HEARTS III.exe"
            executable.parent.mkdir(parents=True)
            executable.write_bytes(b"exe")
            (steamapps_dir / "appmanifest_2552450.acf").write_text(
                '"AppState"\n{\n'
                '    "appid"        "2552450"\n'
                '    "installdir"   "KINGDOM HEARTS III"\n'
                '}\n',
                encoding="utf-8",
            )

            self.assertEqual(resolve_steam_launch_uri_for_kh3_executable(executable), "steam://run/2552450")

    def test_client_detects_kh3_install_from_steam_manifest(self) -> None:
        with TemporaryDirectory() as temp_dir:
            steamapps_dir = Path(temp_dir) / "SteamLibrary" / "steamapps"
            game_root = steamapps_dir / "common" / "KINGDOM HEARTS III" / "KINGDOM HEARTS III"
            executable = game_root / "Binaries" / "Win64" / "KINGDOM HEARTS III.exe"
            executable.parent.mkdir(parents=True)
            executable.write_bytes(b"exe")
            (steamapps_dir / "appmanifest_2552450.acf").write_text(
                '"AppState"\n{\n'
                '    "appid"        "2552450"\n'
                '    "installdir"   "KINGDOM HEARTS III"\n'
                '}\n',
                encoding="utf-8",
            )

            with patch(
                "worlds.kh3.platform_support.game_discovery._default_steamapps_dirs",
                return_value=[steamapps_dir],
            ), patch(
                "worlds.kh3.platform_support.game_discovery._epic_manifest_kh3_roots",
                return_value=[],
            ), patch(
                "worlds.kh3.platform_support.game_discovery._default_epic_kh3_roots",
                return_value=[],
            ):
                self.assertEqual(detect_kh3_install_dir(), game_root.resolve())

    def test_client_can_limit_kh3_install_detection_to_steam_or_egs(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            steamapps_dir = root / "SteamLibrary" / "steamapps"
            steam_game_root = steamapps_dir / "common" / "KINGDOM HEARTS III" / "KINGDOM HEARTS III"
            steam_executable = steam_game_root / "Binaries" / "Win64" / "KINGDOM HEARTS III.exe"
            steam_executable.parent.mkdir(parents=True)
            steam_executable.write_bytes(b"exe")
            (steamapps_dir / "appmanifest_2552450.acf").write_text(
                '"AppState"\n{\n'
                '    "appid"        "2552450"\n'
                '    "installdir"   "KINGDOM HEARTS III"\n'
                '}\n',
                encoding="utf-8",
            )

            epic_root = root / "KH_3" / "KINGDOM HEARTS III"
            epic_executable = epic_root / "Binaries" / "Win64" / "KINGDOM HEARTS III.exe"
            epic_executable.parent.mkdir(parents=True)
            epic_executable.write_bytes(b"exe")

            settings = KH3ClientSettings(kh3_steamapps_dir=steamapps_dir)
            with patch.object(game_discovery, "_epic_manifest_kh3_roots", return_value=[epic_root]), \
                    patch.object(game_discovery, "_default_epic_kh3_roots", return_value=[]), \
                    patch.object(game_discovery, "DEFAULT_KH3_ROOT_DIR", root / "missing-default"):
                self.assertEqual(
                    game_discovery.detect_kh3_install_dir(settings, source="steam"),
                    steam_game_root.resolve(),
                )
                self.assertEqual(
                    game_discovery.detect_kh3_install_dir(settings, source="egs"),
                    epic_root.resolve(),
                )

    def test_client_launch_kh3_game_uses_epic_manifest_when_available(self) -> None:
        with TemporaryDirectory() as temp_dir:
            install_root = Path(temp_dir) / "KH_3"
            game_root = install_root / "KINGDOM HEARTS III"
            executable = game_root / "Binaries" / "Win64" / "KINGDOM HEARTS III.exe"
            executable.parent.mkdir(parents=True)
            executable.write_bytes(b"exe")

            manifest_dir = Path(temp_dir) / "Manifests"
            manifest_dir.mkdir()
            (manifest_dir / "kh3.item").write_text(json.dumps({
                "AppName": "fd711544a06543e0ab1b0808de334120",
                "InstallLocation": str(install_root),
                "LaunchExecutable": "KINGDOM HEARTS III/Binaries/Win64/KINGDOM HEARTS III.exe",
            }), encoding="utf-8")

            with patch.dict(os.environ, {"KH3_EPIC_MANIFEST_DIR": str(manifest_dir)}), \
                    patch.object(game_launch, "os") as windows, \
                    patch("worlds.kh3.platform_support.game_launch.subprocess.Popen") as popen:
                windows.name = "nt"
                launch_kh3_game_config(game_root)

            windows.startfile.assert_called_once_with(
                "com.epicgames.launcher://apps/fd711544a06543e0ab1b0808de334120?action=launch&silent=true"
            )
            popen.assert_not_called()

    def test_epic_preview_detects_and_launches_only_the_registered_kh3_executable(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            game = root / "KINGDOM HEARTS III"
            exe = game / "Binaries/Win64/KINGDOM HEARTS III.exe"
            exe.parent.mkdir(parents=True)
            exe.touch()
            (root / ".egstore").mkdir()
            index = root / "installations.jsonl"
            record = dict(installationId="kh3", dir=str(root), platform="Windows", complete=True,
                          launchExecutable=str(exe.relative_to(root)).replace("/", "\\"),
                          namespace="space", itemId="item", artifactId="app")
            rows = [{"version": 1, "entries": 2}, {**record, "complete": False},
                    {**record, "installationId": "other", "dir": str(root / "other")},
                    {**record, "installationId": "invalid", "artifactId": "bad:id"}, record]
            index.write_text("\n".join(map(json.dumps, rows)) + "\n{", encoding="utf-8-sig")
            with (patch.dict(os.environ, {"KH3_EPIC_MANIFEST_DIR": ""}),
                  patch.object(game_discovery, "registered_preview_index", return_value=index),
                  patch.object(game_launch, "_open_launch_uri", return_value=True) as launch,
                  patch.object(game_launch.subprocess, "Popen") as popen):
                self.assertEqual(detect_kh3_install_dir(source="egs"), game.resolve())
                self.assertIsNone(game_discovery.resolve_epic_launch_uri_for_kh3_executable(root / exe.name))
                launch_kh3_game_config(root)
                launch.assert_called_once_with("com.epicgames.launcher://apps/space%3Aitem%3Aapp?action=launch&silent=true",
                                               description="Epic Games Launcher")
                popen.assert_not_called()

    def test_epic_preview_fallback_uses_matching_executable_and_respects_overrides(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            legacy = root / "Manifests"
            legacy.mkdir()
            game = root / "KINGDOM HEARTS III"
            exe = game / "Binaries/Win64/KINGDOM HEARTS III.exe"
            exe.parent.mkdir(parents=True)
            exe.touch()
            index = root / "installations.jsonl"
            record = dict(installationId="kh3", dir=str(root), platform="Windows", complete=True,
                          launchExecutable=exe.relative_to(root).as_posix(),
                          namespace="space", itemId="item", artifactId="app")
            index.write_text(json.dumps(record))
            settings = KH3ClientSettings()
            resolve = game_discovery.resolve_epic_launch_uri_for_kh3_executable
            with (patch.object(game_discovery, "EPIC_MANIFEST_DIR", legacy),
                  patch.object(game_discovery, "registered_preview_index", return_value=None),
                  patch("worlds.kh3.platform_support.epic_preview.local_preview_index", return_value=index),
                  patch.object(game_discovery, "_default_epic_kh3_roots", return_value=[])):
                self.assertEqual(detect_kh3_install_dir(settings, source="egs"), game.resolve())
                self.assertIsNone(resolve(exe, KH3ClientSettings(kh3_epic_manifest_dir=legacy)))
                item = legacy / "other.item"
                item.write_text(json.dumps(dict(AppName="other", InstallLocation=str(root), LaunchExecutable="other.exe")))
                self.assertIn("space%3Aitem%3Aapp", resolve(exe, settings))
                for wrong in ("archive/KINGDOM HEARTS III.exe", "KINGDOM HEARTS III.exe.old"):
                    index.write_text(json.dumps({**record, "launchExecutable": wrong}))
                    self.assertIsNone(detect_kh3_install_dir(settings, source="egs"))
                    self.assertIsNone(resolve(exe, settings))
                index.write_text(json.dumps(record))
                item.write_text(json.dumps(dict(AppName="legacy", InstallLocation=str(root),
                                                LaunchExecutable=record["launchExecutable"])))
                self.assertIn("/legacy?", resolve(exe, settings))
                index.write_text(json.dumps({**record, "complete": False}))
                with patch.object(game_discovery, "registered_preview_index", return_value=index):
                    self.assertIsNone(resolve(exe, settings))

    def test_epic_incomplete_or_missing_registration_never_starts_the_game_directly(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / ".egstore").mkdir()
            exe = root / "KINGDOM HEARTS III/Binaries/Win64/KINGDOM HEARTS III.exe"
            exe.parent.mkdir(parents=True)
            exe.touch()
            index = root / "installations.jsonl"
            item = dict(installationId="kh3", dir=str(root), platform="Windows", complete=True,
                        launchExecutable=exe.relative_to(root).as_posix(),
                        namespace="space", itemId="item", artifactId="app")
            index.write_text(json.dumps(item) + '\n{"installationId":"kh3","complete":false}', encoding="utf-8")
            with (patch.dict(os.environ, {"KH3_EPIC_MANIFEST_DIR": ""}),
                  patch.object(game_discovery, "registered_preview_index", return_value=index),
                  patch.object(game_launch, "_open_launch_uri") as launch,
                  patch.object(game_launch.subprocess, "Popen") as popen,
                  self.assertLogs("Client", level="ERROR") as logs):
                launch_kh3_game_config(exe.parent)
                index.unlink()
                launch_kh3_game_config(root)
                self.assertEqual(sum("Repair" in message for message in logs.output), 2)
                launch.assert_not_called()
                popen.assert_not_called()

    def test_client_detects_kh3_install_from_epic_manifest(self) -> None:
        with TemporaryDirectory() as temp_dir:
            install_root = Path(temp_dir) / "KH_3"
            game_root = install_root / "KINGDOM HEARTS III"
            executable = game_root / "Binaries" / "Win64" / "KINGDOM HEARTS III.exe"
            executable.parent.mkdir(parents=True)
            executable.write_bytes(b"exe")

            manifest_dir = Path(temp_dir) / "Manifests"
            manifest_dir.mkdir()
            (manifest_dir / "kh3.item").write_text(json.dumps({
                "AppName": "KH_3",
                "InstallLocation": str(install_root),
                "LaunchExecutable": "KINGDOM HEARTS III/Binaries/Win64/KINGDOM HEARTS III.exe",
            }), encoding="utf-8")

            with patch.dict(os.environ, {"KH3_EPIC_MANIFEST_DIR": str(manifest_dir)}), patch(
                "worlds.kh3.platform_support.game_discovery._default_steamapps_dirs",
                return_value=[],
            ), patch(
                "worlds.kh3.platform_support.game_discovery._default_epic_kh3_roots",
                return_value=[],
            ):
                self.assertEqual(detect_kh3_install_dir(), game_root.resolve())

    def test_runtime_installer_enables_probe_mod_without_clobbering_mods_txt(self) -> None:
        with TemporaryDirectory() as temp_dir:
            mods_txt = Path(temp_dir) / "Mods" / "mods.txt"
            mods_txt.parent.mkdir(parents=True)
            mods_txt.write_text("ActorDumperMod : 0\nKH3APProbeCpp : 0\n", encoding="utf-8")

            result = installer_ue4ss_config.ensure_mod_enabled(mods_txt, "KH3APProbeCpp")

            self.assertTrue(result["changed"])
            self.assertEqual(
                mods_txt.read_text(encoding="utf-8"),
                "ActorDumperMod : 0\nKH3APProbeCpp : 1\n",
            )

    def test_runtime_installer_can_disable_probe_mod_without_clobbering_mods_txt(self) -> None:
        with TemporaryDirectory() as temp_dir:
            mods_txt = Path(temp_dir) / "Mods" / "mods.txt"
            mods_txt.parent.mkdir(parents=True)
            mods_txt.write_text("ActorDumperMod : 0\nKH3APProbeCpp : 1\n", encoding="utf-8")

            result = installer_ue4ss_config.ensure_mod_enabled(mods_txt, "KH3APProbeCpp", enabled=False)

            self.assertTrue(result["changed"])
            self.assertEqual(
                mods_txt.read_text(encoding="utf-8"),
                "ActorDumperMod : 0\nKH3APProbeCpp : 0\n",
            )

    def test_runtime_installer_disables_legacy_lua_mod_only_when_present(self) -> None:
        with TemporaryDirectory() as temp_dir:
            mods_txt = Path(temp_dir) / "Mods" / "mods.txt"
            mods_txt.parent.mkdir(parents=True)
            mods_txt.write_text("ActorDumperMod : 0\nKH3APProbe : 1\n", encoding="utf-8")

            result = installer_ue4ss_config.ensure_mod_enabled(
                mods_txt,
                "KH3APProbe",
                enabled=False,
                add_if_missing=False,
            )

            self.assertTrue(result["changed"])
            self.assertEqual(
                mods_txt.read_text(encoding="utf-8"),
                "ActorDumperMod : 0\nKH3APProbe : 0\n",
            )

            clean_mods_txt = Path(temp_dir) / "CleanMods" / "mods.txt"
            missing_result = installer_ue4ss_config.ensure_mod_enabled(
                clean_mods_txt,
                "KH3APProbe",
                enabled=False,
                add_if_missing=False,
            )

            self.assertFalse(missing_result["changed"])
            self.assertFalse(clean_mods_txt.exists())

    def test_runtime_installer_resolves_zip_resources_one_path_part_at_a_time(self) -> None:
        class SinglePartResource:
            def __init__(self, parts: tuple[str, ...] = ()) -> None:
                self.parts = parts

            def joinpath(self, part: str):
                return SinglePartResource((*self.parts, part))

        root = SinglePartResource()
        with patch.object(installer_resources.resources, "files", return_value=root):
            resource = installer_resources._runtime_resource("runtime", "Win64")

        self.assertEqual(resource.parts, ("runtime", "Win64"))

    def test_runtime_installer_reads_runtime_resources_from_apworld_without_zipfile_path(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            apworld_path = root / "kh3.apworld"
            with zipfile.ZipFile(apworld_path, "w") as archive:
                archive.writestr("kh3/runtime/Win64/UE4SS.dll", b"ue4ss")
                archive.writestr("kh3/runtime/Win64/UE4SS-settings.ini", b"settings")

            module_file = str(apworld_path) + "\\kh3\\installer_support\\resources.py"
            with patch.object(installer_resources, "__file__", module_file):
                resource = installer_resources._runtime_resource("runtime", "Win64")
                children = {child.name: child for child in resource.iterdir()}

                self.assertTrue(resource.is_dir())
                self.assertEqual(children["UE4SS.dll"].read_bytes(), b"ue4ss")
                self.assertEqual(children["UE4SS.dll"].stat().st_size, 5)
                self.assertTrue(children["UE4SS-settings.ini"].is_file())

    def test_data_loader_reads_extracted_data_from_apworld_without_zipfile_path(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            apworld_path = root / "kh3.apworld"
            payload = {"items": [{"name": "Potion", "id": "ITEM_POTION"}], "locations": [], "meta": {}}
            with zipfile.ZipFile(apworld_path, "w") as archive:
                archive.writestr("kh3/data/extracted_locations.json", json.dumps(payload))

            module_file = str(apworld_path) + "\\kh3\\Data.py"
            with patch.object(Data, "__file__", module_file), patch.object(
                Data,
                "finalize_location_catalogs",
                side_effect=lambda extracted: extracted,
            ):
                Data.load_extracted_data.cache_clear() if hasattr(Data.load_extracted_data, "cache_clear") else None
                loaded_payload = Data.load_extracted_data()

            self.assertEqual(loaded_payload, payload)


    def test_runtime_install_status_uses_resource_metadata_without_reading_bundle_bytes(self) -> None:
        class MetadataOnlyFile:
            def __init__(self, size: int) -> None:
                self._size = size

            def is_file(self) -> bool:
                return True

            def stat(self):
                return type("Stat", (), {"st_size": self._size})()

            def read_bytes(self) -> bytes:
                raise AssertionError("runtime status should not read bundled resource bytes")

        class MetadataOnlyDir:
            def is_dir(self) -> bool:
                return True

            def joinpath(self, name: str):
                if name == "ue4ss-release.json":
                    return installer_resources._MissingRuntimeResource(name)
                return MetadataOnlyFile(5)

        with TemporaryDirectory() as temp_dir:
            kh3_root = Path(temp_dir) / "KINGDOM HEARTS III"
            win64 = kh3_root / "Binaries" / "Win64"
            win64.mkdir(parents=True)
            for name in installer_ue4ss_config.UE4SS_MANAGED_FILES:
                (win64 / name).write_bytes(b"12345")

            with patch.object(installer_resources, "RUNTIME_WIN64_DIR", Path(temp_dir) / "missing-runtime"), \
                    patch.object(installer_resources, "_runtime_resource", side_effect=lambda *parts: (
                        installer_resources._MissingRuntimeResource("runtime-release.json")
                        if parts[-1] == "runtime-release.json" else MetadataOnlyDir())):
                status = installer_status.runtime_install_status(kh3_root)

        self.assertFalse(status["ue4ss_custom_conflict"])
        self.assertEqual(
            status["ue4ss_file_state"],
            {name: "installed" if name in installer_status.DLL_NAMES else "bundled"
             for name in installer_ue4ss_config.UE4SS_MANAGED_FILES},
        )

    def test_runtime_install_status_indexes_apworld_zip_once(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            apworld_path = root / "kh3.apworld"
            with zipfile.ZipFile(apworld_path, "w") as archive:
                for name in installer_ue4ss_config.UE4SS_MANAGED_FILES:
                    archive.writestr(f"kh3/runtime/Win64/{name}", b"12345")
                archive.writestr("kh3/runtime/Mods/KH3APProbeCpp/runtime-release.json", json.dumps(probe_release_payload()[0]))

            kh3_root = root / "KINGDOM HEARTS III"
            win64 = kh3_root / "Binaries" / "Win64"
            win64.mkdir(parents=True)
            for name in installer_ue4ss_config.UE4SS_MANAGED_FILES:
                (win64 / name).write_bytes(b"12345")
            (win64 / "Mods").mkdir()
            (win64 / "Mods" / "mods.txt").write_text("KH3APProbeCpp : 1\n", encoding="utf-8")
            probe_dll = win64 / "Mods" / "KH3APProbeCpp" / "dlls" / "main.dll"
            probe_dll.parent.mkdir(parents=True)
            probe_dll.write_bytes(b"probe")
            probe_config = win64 / "Mods" / "KH3APProbeCpp" / "config.lua"
            probe_config.parent.mkdir(parents=True, exist_ok=True)
            probe_config.write_text("return {}\n", encoding="utf-8")

            real_zip_file = zipfile.ZipFile
            open_count = 0

            class CountingZipFile(real_zip_file):
                def __init__(self, *args, **kwargs):
                    nonlocal open_count
                    open_count += 1
                    super().__init__(*args, **kwargs)

            module_file = str(apworld_path) + "\\kh3\\installer_support\\resources.py"
            with patch.object(installer_resources, "__file__", module_file), \
                    patch.object(installer_resources, "RUNTIME_WIN64_DIR", root / "missing-runtime"), \
                    patch.object(installer_resources.zipfile, "ZipFile", CountingZipFile):
                status = installer_status.runtime_install_status(kh3_root)

            self.assertEqual(open_count, 2)  # One ZIP index and one small release-config read.
            self.assertTrue(status["bundle_win64_exists"])
            self.assertTrue(status["bundle_probe_exists"])
            self.assertEqual(
                status["ue4ss_file_state"],
                {name: "installed" if name in installer_status.DLL_NAMES else "bundled"
                 for name in installer_ue4ss_config.UE4SS_MANAGED_FILES},
            )

    def test_runtime_install_status_treats_zipfile_internal_failure_as_unavailable(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            apworld_path = root / "kh3.apworld"
            apworld_path.write_bytes(b"not consulted")
            kh3_root = root / "KINGDOM HEARTS III"
            (kh3_root / "Binaries" / "Win64").mkdir(parents=True)

            module_file = str(apworld_path) + "\\kh3\\installer_support\\resources.py"
            with patch.object(installer_resources, "__file__", module_file), \
                    patch.object(installer_resources, "RUNTIME_WIN64_DIR", root / "missing-runtime"), \
                    patch.object(installer_resources.zipfile, "ZipFile", side_effect=TypeError("'ZipInfo' object is not iterable")):
                status = installer_status.runtime_install_status(kh3_root)

            self.assertFalse(status["bundle_win64_exists"])
            self.assertFalse(status["bundle_probe_exists"])

    def test_runtime_install_status_treats_importlib_resource_failure_as_unavailable(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            kh3_root = root / "KINGDOM HEARTS III"
            (kh3_root / "Binaries" / "Win64").mkdir(parents=True)

            with patch.object(installer_resources, "__file__", str(root / "resources.py")), \
                    patch.object(installer_resources, "RUNTIME_WIN64_DIR", root / "missing-runtime"), \
                    patch.object(installer_resources.resources, "files", side_effect=TypeError("zip path failure")):
                status = installer_status.runtime_install_status(kh3_root)

            self.assertFalse(status["bundle_win64_exists"])
            self.assertFalse(status["bundle_probe_exists"])
            self.assertFalse(status["ue4ss_custom_conflict"])

    def test_runtime_installer_applies_linux_proton_dwmapi_override(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            steamapps = root / "Steam" / "steamapps"
            kh3_root = steamapps / "common" / "KINGDOM HEARTS III" / "KINGDOM HEARTS III"
            user_reg = steamapps / "compatdata" / installer_platform.KH3_STEAM_APP_ID / "pfx" / "user.reg"
            user_reg.parent.mkdir(parents=True)
            user_reg.write_text(
                "[Software\\\\Wine\\\\DllOverrides]\n"
                '"global"="builtin"\n'
                "\n"
                "[Software\\\\Wine\\\\AppDefaults\\\\KINGDOM HEARTS III.exe\\\\DllOverrides] 1\n"
                '"dwmapi"="builtin"\n'
                '"xinput1_3"="native,builtin"\n',
                encoding="utf-8",
            )

            with patch.object(installer_platform.os, "name", "posix"):
                result = installer_platform.ensure_proton_dwmapi_override(kh3_root, "20260612-190000")
                status = installer_platform.proton_dwmapi_override_status(kh3_root)

            text = user_reg.read_text(encoding="utf-8")
            self.assertTrue(result["applicable"])
            self.assertTrue(result["changed"])
            self.assertTrue(Path(result["backup"]).is_file())
            self.assertTrue(status["installed"])
            self.assertIn('"dwmapi"="native,builtin"', text)
            self.assertIn('"xinput1_3"="native,builtin"', text)
            self.assertIn('"global"="builtin"', text)

    def test_runtime_installer_leaves_existing_proton_dwmapi_override_unchanged(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            steamapps = root / "Steam" / "steamapps"
            kh3_root = steamapps / "common" / "KINGDOM HEARTS III" / "KINGDOM HEARTS III"
            user_reg = steamapps / "compatdata" / installer_platform.KH3_STEAM_APP_ID / "pfx" / "user.reg"
            user_reg.parent.mkdir(parents=True)
            original_text = (
                "[Software\\\\Wine\\\\AppDefaults\\\\KINGDOM HEARTS III.exe\\\\DllOverrides] 1\n"
                '"dwmapi"="native,builtin"\n'
            )
            user_reg.write_text(original_text, encoding="utf-8")

            with patch.object(installer_platform.os, "name", "posix"):
                result = installer_platform.ensure_proton_dwmapi_override(kh3_root, "20260612-190000")

            self.assertTrue(result["applicable"])
            self.assertFalse(result["changed"])
            self.assertIsNone(result["backup"])
            self.assertEqual(user_reg.read_text(encoding="utf-8"), original_text)
            self.assertFalse(list(user_reg.parent.glob("user.reg.apbak-*")))

    def test_runtime_installer_skips_proton_dwmapi_override_without_steam_prefix(self) -> None:
        with TemporaryDirectory() as temp_dir:
            kh3_root = Path(temp_dir) / "KINGDOM HEARTS III"

            with patch.object(installer_platform.os, "name", "posix"):
                result = installer_platform.ensure_proton_dwmapi_override(kh3_root, "20260612-190000")

            self.assertFalse(result["applicable"])
            self.assertFalse(result["changed"])
            self.assertEqual(result["errors"], [])
            self.assertEqual(result["reason"], "steamapps_not_found")


    def test_pak_generator_tool_download_env_does_not_inject_certificate_roots(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            env = PakGenerator._tool_download_env()

        self.assertNotIn("SSL_CERT_FILE", env)
        self.assertNotIn("CURL_CA_BUNDLE", env)
        self.assertNotIn("REQUESTS_CA_BUNDLE", env)

    def test_pak_generator_tool_download_env_preserves_host_trust_settings(self) -> None:
        host_settings = {
            "SSL_CERT_FILE": "/etc/ssl/certs/ca-certificates.crt",
            "CURL_CA_BUNDLE": "/etc/ssl/certs/ca-certificates.crt",
            "REQUESTS_CA_BUNDLE": "/etc/ssl/certs/ca-certificates.crt",
        }
        with patch.dict(os.environ, host_settings, clear=True):
            env = PakGenerator._tool_download_env()

        for variable, value in host_settings.items():
            self.assertEqual(env[variable], value)

    def test_pak_generator_tool_download_env_removes_appimage_and_steam_loader_state(self) -> None:
        with patch.dict(
                os.environ,
                {
                    "LD_LIBRARY_PATH": "/tmp/.mount_Archipelago/usr/lib",
                    "LD_PRELOAD": "/home/deck/.local/share/Steam/ubuntu12_32/gameoverlayrenderer.so",
                    "HTTPS_PROXY": "http://proxy.example.test:8080",
                },
                clear=True,
            ):
            env = PakGenerator._tool_download_env()

        self.assertNotIn("LD_LIBRARY_PATH", env)
        self.assertNotIn("LD_PRELOAD", env)
        self.assertEqual(env["HTTPS_PROXY"], "http://proxy.example.test:8080")

    def test_pak_generator_tool_download_uses_https_context(self) -> None:
        with TemporaryDirectory() as temp_dir:
            destination = Path(temp_dir) / "tool.bin"
            ssl_context = object()
            with patch.object(PakGenerator, "_tool_download_ssl_context", return_value=ssl_context), \
                    patch.object(
                        PakGenerator.urllib.request,
                        "urlopen",
                        return_value=BytesIO(b"downloaded tool"),
                    ) as urlopen:
                PakGenerator._download_file("https://example.test/tool", destination)
            request = urlopen.call_args.args[0]
            self.assertEqual(request.full_url, "https://example.test/tool")
            self.assertEqual(request.get_header("User-agent"), PakGenerator.KH3_TOOL_DOWNLOAD_USER_AGENT)
            self.assertIs(urlopen.call_args.kwargs["context"], ssl_context)
            self.assertEqual(destination.read_bytes(), b"downloaded tool")

    def test_pak_generator_frozen_linux_download_skips_in_process_openssl(self) -> None:
        with TemporaryDirectory() as temp_dir:
            destination = Path(temp_dir) / "tool.bin"

            def fake_run(command, **_kwargs):
                output_index = command.index("--output") + 1
                Path(command[output_index]).write_bytes(b"downloaded with host curl")
                return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

            def fake_executable(executable: str) -> str | None:
                return "/usr/bin/curl" if executable == "curl" else None

            with patch.object(PakGenerator.Utils, "is_linux", True), \
                    patch.object(PakGenerator.Utils, "is_frozen", return_value=True), \
                    patch.object(PakGenerator.urllib.request, "urlopen") as urlopen, \
                    patch.object(PakGenerator, "_tool_download_ssl_context") as ssl_context, \
                    patch.object(PakGenerator, "executable_on_path", side_effect=fake_executable), \
                    patch.object(PakGenerator.subprocess, "run", side_effect=fake_run):
                PakGenerator._download_file("https://example.test/tool", destination)

            self.assertEqual(destination.read_bytes(), b"downloaded with host curl")
            urlopen.assert_not_called()
            ssl_context.assert_not_called()

    def test_pak_generator_tool_download_falls_back_to_host_curl(self) -> None:
        with TemporaryDirectory() as temp_dir:
            destination = Path(temp_dir) / "tool.bin"

            def fake_run(command, **_kwargs):
                output_index = command.index("--output") + 1
                Path(command[output_index]).write_bytes(b"downloaded with curl")
                return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

            def fake_executable(executable: str) -> str | None:
                return "/usr/bin/curl" if executable == "curl" else None

            with patch.object(
                    PakGenerator.urllib.request,
                    "urlopen",
                    side_effect=OSError("certificate verify failed"),
                ), patch.object(
                    PakGenerator,
                    "executable_on_path",
                    side_effect=fake_executable,
                ), patch.object(
                    PakGenerator.subprocess,
                    "run",
                    side_effect=fake_run,
                ) as run:
                PakGenerator._download_file("https://example.test/tool", destination)

            self.assertEqual(destination.read_bytes(), b"downloaded with curl")
            self.assertEqual(run.call_args.args[0][0], "/usr/bin/curl")
            self.assertIn("--fail", run.call_args.args[0])
            self.assertIn("--location", run.call_args.args[0])


    def test_pak_generator_uses_python_pak_on_windows(self) -> None:
        with patch.dict(os.environ, {}, clear=True), \
                patch.object(PakGenerator, "_download_file") as download:
            tools = PakGenerator.ensure_kh3_generation_tools_available()
        self.assertEqual(tools["randomizer"]["implementation"], "python")
        self.assertEqual(tools["pak"]["implementation"], "python")
        download.assert_not_called()


    def test_runtime_installer_installs_release_and_bundle_files(self) -> None:
        with TemporaryDirectory() as temp_dir:
            temp_root = Path(temp_dir)
            bundle_win64 = temp_root / "bundle" / "Win64"
            bundle_probe = temp_root / "bundle" / "Mods" / "KH3APProbeCpp" / "dlls" / "main.dll"
            bundle_win64.mkdir(parents=True)
            bundle_probe.parent.mkdir(parents=True)
            (bundle_win64 / "UE4SS.dll").write_bytes(b"ue4ss")
            (bundle_win64 / "UE4SS-settings.ini").write_text("[UE4SS]\n", encoding="utf-8")
            (bundle_win64 / "dwmapi.dll").write_bytes(b"proxy")
            (bundle_win64 / "xinput1_3.dll").write_bytes(b"xinput")
            bundle_probe.write_bytes(b"probe")

            kh3_root = temp_root / "KINGDOM HEARTS III"
            win64 = kh3_root / "Binaries" / "Win64"
            win64.mkdir(parents=True)
            stale_guobject_signature = win64 / "UE4SS_Signatures" / "GUObjectArray.lua"
            stale_guobject_signature.parent.mkdir(parents=True)
            stale_guobject_signature.write_text("stale", encoding="utf-8")
            legacy_lua_probe = win64 / "Mods" / "KH3APProbe"
            legacy_lua_probe.mkdir(parents=True)
            (legacy_lua_probe / "enabled.txt").write_text("", encoding="utf-8")

            with runtime_release_fixture(bundle_win64), \
                    patch.object(installer_resources, "RUNTIME_WIN64_DIR", bundle_win64), \
                    probe_release_fixture(bundle_probe):
                result = installer_installation.install_kh3_runtime(kh3_root)
                status = installer_status.runtime_install_status(kh3_root)

            self.assertEqual(result["status"], "ok")
            self.assertTrue((kh3_root / "Binaries" / "Win64" / "UE4SS.dll").is_file())
            self.assertTrue((kh3_root / "Binaries" / "Win64" / "dwmapi.dll").is_file())
            self.assertFalse((kh3_root / "Binaries" / "Win64" / "xinput1_3.dll").is_file())
            self.assertEqual(result["stale_proxies"]["removed"], [])
            self.assertEqual(result["stale_runtime_files"]["removed"], ["UE4SS_Signatures/GUObjectArray.lua"])
            self.assertFalse(stale_guobject_signature.exists())
            self.assertTrue(result["legacy_lua_probe"]["changed"])
            self.assertFalse(legacy_lua_probe.exists())
            self.assertTrue(Path(result["legacy_lua_probe"]["backup"]).is_dir())
            self.assertTrue((kh3_root / "Binaries" / "Win64" / "Mods" / "KH3APProbeCpp" / "dlls" / "main.dll").is_file())
            self.assertFalse(
                (
                    kh3_root
                    / "Binaries"
                    / "Win64"
                    / "KINGDOM HEARTS III"
                    / "Mods"
                    / "KH3APProbeCpp"
                    / "dlls"
                    / "main.dll"
                ).exists()
            )
            self.assertTrue((kh3_root / "Binaries" / "Win64" / "Mods" / "KH3APProbeCpp" / "config.lua").is_file())
            self.assertTrue(status["probe_mod_enabled"])
            self.assertFalse(status["legacy_probe_mod_enabled"])
            self.assertTrue(status["probe_mod_layouts_enabled"])
            self.assertTrue(status["probe_dll_layouts_ready"])
            self.assertTrue(status["probe_single_layout_ready"])
            self.assertTrue(status["ue4ss_settings_compliant"])
            self.assertEqual(status["ue4ss_file_state"]["UE4SS-settings.ini"], "different")
            self.assertFalse(status["ue4ss_custom_conflict"])
            self.assertEqual((kh3_root / "Binaries" / "Win64" / "Mods" / "mods.txt").read_text(encoding="utf-8"), "KH3APProbeCpp : 1\n")
            self.assertEqual(
                (
                    kh3_root
                    / "Binaries"
                    / "Win64"
                    / "KINGDOM HEARTS III"
                    / "Mods"
                    / "mods.txt"
                ).read_text(encoding="utf-8"),
                "KH3APProbeCpp : 0\n",
            )
            self.assertEqual(
                result["ue4ss_settings"]["changed"],
                [
                    "UE4SS-settings.ini",
                ],
            )
            for relative_path in installer_ue4ss_config.ue4ss_settings_relative_paths(win64):
                text = (win64 / relative_path).read_text(encoding="utf-8")
                self.assertIn("HookProcessInternal = 0", text)
                self.assertIn("HookProcessLocalScriptFunction = 0", text)
                self.assertIn("HookUObjectProcessEvent = 0", text)
                self.assertIn("HookGameViewportClientTick = 0", text)
                self.assertIn(f"ModsFolderPath = {installer_paths.wine_visible_path_text(win64 / 'Mods')}", text)
                self.assertIn(
                    f"ControllingModsTxt = {installer_paths.wine_visible_path_text(win64 / 'Mods' / 'mods.txt')}",
                    text,
                )

    def test_runtime_installer_preempts_other_mod_nested_ue4ss_without_overwriting_it(self) -> None:
        with TemporaryDirectory() as temp_dir:
            temp_root = Path(temp_dir)
            bundle_win64 = temp_root / "bundle" / "Win64"
            bundle_probe = temp_root / "bundle" / "Mods" / "KH3APProbeCpp" / "dlls" / "main.dll"
            bundle_win64.mkdir(parents=True)
            bundle_probe.parent.mkdir(parents=True)
            (bundle_win64 / "UE4SS.dll").write_bytes(b"ap-runtime")
            (bundle_win64 / "UE4SS-settings.ini").write_text("[UE4SS]\n", encoding="utf-8")
            (bundle_win64 / "dwmapi.dll").write_bytes(b"proxy")
            bundle_probe.write_bytes(b"probe")

            kh3_root = temp_root / "KINGDOM HEARTS III"
            win64 = kh3_root / "Binaries" / "Win64"
            nested_ue4ss = win64 / "ue4ss" / "UE4SS.dll"
            nested_ue4ss.parent.mkdir(parents=True)
            nested_ue4ss.write_bytes(b"other-mod-runtime")
            nested_settings = nested_ue4ss.parent / "UE4SS-settings.ini"
            nested_settings.write_text("other mod settings\n", encoding="utf-8")

            with runtime_release_fixture(bundle_win64), \
                    patch.object(installer_resources, "RUNTIME_WIN64_DIR", bundle_win64), \
                    probe_release_fixture(bundle_probe):
                before = installer_status.runtime_install_status(kh3_root)
                result = installer_installation.install_kh3_runtime(kh3_root)
                after = installer_status.runtime_install_status(kh3_root)

            root_ue4ss = win64 / "UE4SS.dll"
            self.assertTrue(before["ue4ss_loader_precedence_conflict"])
            self.assertEqual(before["ue4ss_effective_runtime_path"], str(nested_ue4ss))
            self.assertTrue(result["existing_ue4ss_custom_conflict"])
            self.assertTrue(result["ue4ss_proxy_override"]["changed"])
            self.assertIsNone(result["ue4ss_proxy_override"]["backup"])
            self.assertEqual((win64 / "override.txt").read_text(encoding="utf-8"), ".\n")
            self.assertEqual(root_ue4ss.read_bytes(), b"ap-runtime")
            self.assertEqual(nested_ue4ss.read_bytes(), b"other-mod-runtime")
            self.assertEqual(nested_settings.read_text(encoding="utf-8"), "other mod settings\n")
            self.assertTrue(after["ue4ss_proxy_override_installed"])
            self.assertFalse(after["ue4ss_loader_precedence_conflict"])
            self.assertFalse(after["ue4ss_custom_conflict"])
            self.assertEqual(after["ue4ss_effective_runtime_path"], str(root_ue4ss))
            self.assertTrue(after["probe_dll_layouts_ready"])

    def test_runtime_installer_backs_up_existing_proxy_override(self) -> None:
        with TemporaryDirectory() as temp_dir:
            win64 = Path(temp_dir) / "Win64"
            win64.mkdir()
            override = win64 / "override.txt"
            override.write_text("custom-runtime\n", encoding="utf-8")

            result = installer_ue4ss_config.ensure_ue4ss_proxy_override(win64, "20260831-020000")

            self.assertTrue(result["changed"])
            self.assertEqual(override.read_text(encoding="utf-8"), ".\n")
            self.assertEqual(Path(result["backup"]).read_text(encoding="utf-8"), "custom-runtime\n")
            self.assertTrue(installer_ue4ss_config.ue4ss_proxy_override_status(win64)["installed"])

    def test_runtime_installer_removes_retired_loader_canary(self) -> None:
        with TemporaryDirectory() as temp_dir:
            win64 = Path(temp_dir) / "Win64"
            canary = win64 / "Mods" / "KH3APProbeCpp" / "runtime_loader_canary.jsonl"
            canary.parent.mkdir(parents=True)
            canary.write_text("retired canary\n", encoding="utf-8")

            result = installer_ue4ss_config.remove_stale_runtime_files(win64, "20260831-020000")

            self.assertFalse(canary.exists())
            self.assertIn("Mods/KH3APProbeCpp/runtime_loader_canary.jsonl", result["removed"])
            self.assertEqual(len(result["backups"]), 1)
            self.assertEqual(Path(result["backups"][0]).read_text(encoding="utf-8"), "retired canary\n")

    def test_runtime_install_status_detects_split_probe_layout_drift(self) -> None:
        with TemporaryDirectory() as temp_dir:
            temp_root = Path(temp_dir)
            bundle_win64 = temp_root / "bundle" / "Win64"
            bundle_probe = temp_root / "bundle" / "Mods" / "KH3APProbeCpp" / "dlls" / "main.dll"
            bundle_win64.mkdir(parents=True)
            bundle_probe.parent.mkdir(parents=True)
            (bundle_win64 / "UE4SS.dll").write_bytes(b"ue4ss")
            (bundle_win64 / "UE4SS-settings.ini").write_text("[UE4SS]\n", encoding="utf-8")
            bundle_probe.write_bytes(b"probe-current")

            kh3_root = temp_root / "KINGDOM HEARTS III"
            win64 = kh3_root / "Binaries" / "Win64"
            root_probe = win64 / "Mods" / "KH3APProbeCpp" / "dlls" / "main.dll"
            legacy_probe = win64 / "KINGDOM HEARTS III" / "Mods" / "KH3APProbeCpp" / "dlls" / "main.dll"
            root_probe.parent.mkdir(parents=True)
            legacy_probe.parent.mkdir(parents=True)
            root_probe.write_bytes(b"probe-current")
            legacy_probe.write_bytes(b"probe-old")
            (win64 / "Mods" / "mods.txt").write_text("KH3APProbeCpp : 1\n", encoding="utf-8")
            legacy_mods_txt = win64 / "KINGDOM HEARTS III" / "Mods" / "mods.txt"
            legacy_mods_txt.parent.mkdir(parents=True, exist_ok=True)
            legacy_mods_txt.write_text("KH3APProbeCpp : 1\n", encoding="utf-8")

            with patch.object(installer_resources, "RUNTIME_WIN64_DIR", bundle_win64), \
                    probe_release_fixture(bundle_probe):
                status = installer_status.runtime_install_status(kh3_root)

            self.assertTrue(status["probe_dll_matches_bundle"])
            self.assertFalse(status["legacy_probe_dll_matches_bundle"])
            self.assertFalse(status["probe_dll_layouts_ready"])
            self.assertTrue(status["probe_mod_enabled"])
            self.assertTrue(status["legacy_probe_mod_enabled"])
            self.assertFalse(status["probe_mod_layouts_enabled"])
            self.assertTrue(status["probe_legacy_layout_present"])

    def test_runtime_installer_writes_egs_guobject_array_signature_override(self) -> None:
        with TemporaryDirectory() as temp_dir:
            temp_root = Path(temp_dir)
            bundle_win64 = temp_root / "bundle" / "Win64"
            bundle_probe = temp_root / "bundle" / "Mods" / "KH3APProbeCpp" / "dlls" / "main.dll"
            bundle_win64.mkdir(parents=True)
            bundle_probe.parent.mkdir(parents=True)
            (bundle_win64 / "UE4SS.dll").write_bytes(b"ue4ss")
            (bundle_win64 / "UE4SS-settings.ini").write_text("[UE4SS]\n", encoding="utf-8")
            (bundle_win64 / "UE4SS_Signatures").mkdir()
            (bundle_win64 / "UE4SS_Signatures" / "FName_Constructor.lua").write_text("fname", encoding="utf-8")
            steam_config_dir = bundle_win64 / "KINGDOM HEARTS III"
            steam_config_dir.mkdir()
            (steam_config_dir / "MemberVariableLayout.ini").write_text("layout", encoding="utf-8")
            (steam_config_dir / "UE4SS-settings.ini").write_text("[Hooks]\n", encoding="utf-8")
            (steam_config_dir / "VTableLayout.ini").write_text("vtable", encoding="utf-8")
            bundle_probe.write_bytes(b"probe")

            kh3_root = temp_root / "EGS" / "KH_3" / "KINGDOM HEARTS III"
            win64 = kh3_root / "Binaries" / "Win64"
            win64.mkdir(parents=True)
            (win64 / "KINGDOM HEARTS III.exe").write_bytes(bytes.fromhex(
                "48 8D 3D 11 22 33 44 48 89 78 08 48 8B CF FF 15 "
                "55 66 77 88 85 C0 75 0A 48 8B CF FF 15"
            ))

            with runtime_release_fixture(bundle_win64), \
                    patch.object(installer_resources, "RUNTIME_WIN64_DIR", bundle_win64), \
                    probe_release_fixture(bundle_probe):
                result = installer_installation.install_kh3_runtime(kh3_root)
                status = installer_status.runtime_install_status(kh3_root)

            signature_path = win64 / "UE4SS_Signatures" / "GUObjectArray.lua"
            config_signature_path = win64 / "KH_3" / "UE4SS_Signatures" / "GUObjectArray.lua"
            self.assertEqual(result["status"], "ok")
            self.assertEqual(
                result["signature_overrides"]["installed"],
                ["UE4SS_Signatures/GUObjectArray.lua", "KH_3/UE4SS_Signatures/GUObjectArray.lua"],
            )
            self.assertIn("AddressLoaded - 0x20", signature_path.read_text(encoding="utf-8"))
            self.assertIn("AddressLoaded - 0x20", config_signature_path.read_text(encoding="utf-8"))
            for name in ("MemberVariableLayout.ini", "VTableLayout.ini", "UE4SS-settings.ini"):
                self.assertTrue((win64 / "KH_3" / name).is_file())
                self.assertFalse((win64 / "KINGDOM HEARTS III" / name).exists())
            self.assertFalse((win64 / "CustomGameConfigs").exists())
            self.assertEqual((win64 / "KH_3" / "UE4SS_Signatures" / "FName_Constructor.lua").read_text(encoding="utf-8"), "fname")
            path_specific_probe = win64 / "KH_3" / "Mods" / "KH3APProbeCpp"
            self.assertEqual((path_specific_probe / "dlls" / "main.dll").read_bytes(), b"probe")
            self.assertTrue((path_specific_probe / "config.lua").is_file())
            self.assertEqual(
                (win64 / "KH_3" / "Mods" / "mods.txt").read_text(encoding="utf-8"),
                "KH3APProbeCpp : 1\n",
            )
            self.assertTrue(status["path_specific_probe_required"])
            self.assertTrue(status["path_specific_probe_dll_matches_bundle"])
            self.assertTrue(status["path_specific_probe_config_installed"])
            self.assertTrue(status["path_specific_probe_mod_enabled"])
            self.assertTrue(status["probe_dll_layouts_ready"])

    def test_runtime_install_status_reports_probe_dll_version_info(self) -> None:
        with TemporaryDirectory() as temp_dir:
            temp_root = Path(temp_dir)
            bundle_win64 = temp_root / "bundle" / "Win64"
            bundle_probe = temp_root / "bundle" / "Mods" / "KH3APProbeCpp" / "dlls" / "main.dll"
            bundle_win64.mkdir(parents=True)
            bundle_probe.parent.mkdir(parents=True)
            (bundle_win64 / "UE4SS.dll").write_bytes(b"ue4ss")
            (bundle_win64 / "UE4SS-settings.ini").write_text("[UE4SS]\n", encoding="utf-8")
            bundle_probe.write_bytes(b"probe")

            kh3_root = temp_root / "KINGDOM HEARTS III"
            win64 = kh3_root / "Binaries" / "Win64"
            probe_dll = win64 / "Mods" / "KH3APProbeCpp" / "dlls" / "main.dll"
            probe_dll.parent.mkdir(parents=True)
            probe_bytes = (
                "KH3APProbeCpp ModVersion 0.3.61 "
                "2026-05-07T04:25 dev-test-build"
            ).encode("utf-16le")
            probe_dll.write_bytes(probe_bytes)

            with patch.object(installer_resources, "RUNTIME_WIN64_DIR", bundle_win64), \
                    probe_release_fixture(bundle_probe):
                status = installer_status.runtime_install_status(kh3_root)

            self.assertEqual(status["probe_dll_version"], "0.3.61")
            self.assertEqual(status["probe_dll_build_stamp"], "2026-05-07T04:25 dev-test-build")
            self.assertEqual(status["probe_dll_short_hash"], hashlib.sha256(probe_bytes).hexdigest().upper()[:8])

    def test_runtime_installer_configures_selected_game_directory_and_preserves_unused_template(self) -> None:
        with TemporaryDirectory() as temp_dir:
            temp_root = Path(temp_dir)
            bundle_win64 = temp_root / "bundle" / "Win64"
            bundle_probe = temp_root / "bundle" / "Mods" / "KH3APProbeCpp" / "dlls" / "main.dll"
            bundle_win64.mkdir(parents=True)
            bundle_probe.parent.mkdir(parents=True)
            (bundle_win64 / "UE4SS.dll").write_bytes(b"ue4ss")
            (bundle_win64 / "UE4SS-settings.ini").write_text("HookProcessInternal = 0\n", encoding="utf-8")
            custom_settings = bundle_win64 / "CustomGameConfigs" / "Kingdom Hearts 3" / "UE4SS-settings.ini"
            custom_settings.parent.mkdir(parents=True)
            custom_settings.write_text("HookProcessLocalScriptFunction = 0\n", encoding="utf-8")
            legacy_settings = bundle_win64 / "KINGDOM HEARTS III" / "UE4SS-settings.ini"
            legacy_settings.parent.mkdir(parents=True)
            legacy_settings.write_text("[Hooks]\n", encoding="utf-8")
            bundle_probe.write_bytes(b"probe")

            kh3_root = temp_root / "KINGDOM HEARTS III" / "KINGDOM HEARTS III"
            win64 = kh3_root / "Binaries" / "Win64"
            win64.mkdir(parents=True)

            unused_settings = win64 / "CustomGameConfigs" / "Kingdom Hearts 3" / "UE4SS-settings.ini"
            unused_settings.parent.mkdir(parents=True)
            unused_settings.write_text("existing settings", encoding="utf-8")
            with runtime_release_fixture(bundle_win64), \
                    patch.object(installer_resources, "RUNTIME_WIN64_DIR", bundle_win64), \
                    probe_release_fixture(bundle_probe):
                result = installer_installation.install_kh3_runtime(kh3_root)

            self.assertEqual(result["status"], "ok")
            self.assertEqual(
                result["ue4ss_settings"]["changed"],
                [
                    "UE4SS-settings.ini",
                    "KINGDOM HEARTS III/UE4SS-settings.ini",
                ],
            )
            self.assertEqual(unused_settings.read_text(encoding="utf-8"), "existing settings")
            for relative_path in installer_ue4ss_config.ue4ss_settings_relative_paths(win64):
                text = (win64 / relative_path).read_text(encoding="utf-8")
                self.assertIn("HookProcessInternal = 0", text)
                self.assertIn("HookProcessLocalScriptFunction = 0", text)
                self.assertIn("HookUObjectProcessEvent = 0", text)
                self.assertIn("HookGameViewportClientTick = 0", text)
                self.assertIn(f"ModsFolderPath = {installer_paths.wine_visible_path_text(win64 / 'Mods')}", text)
                self.assertIn(
                    f"ControllingModsTxt = {installer_paths.wine_visible_path_text(win64 / 'Mods' / 'mods.txt')}",
                    text,
                )

    @unittest.skipIf(os.name == "nt", "POSIX directory replacement semantics")
    def test_runtime_installer_replaces_read_only_probe_in_writable_directory(self) -> None:
        with TemporaryDirectory() as temp_dir:
            temp_root = Path(temp_dir)
            source = temp_root / "bundled.dll"
            target_dir = temp_root / "game" / "dlls"
            target = target_dir / "main.dll"
            source.write_bytes(b"new probe")
            target_dir.mkdir(parents=True)
            target.write_bytes(b"old probe")
            target.chmod(0o444)

            result = installer_file_ops._copy_file(source, target, "20260819-170000")

            self.assertTrue(result["copied"])
            self.assertIsNone(result["error"])
            self.assertEqual(target.read_bytes(), b"new probe")
            self.assertEqual(Path(result["backup"]).read_bytes(), b"old probe")

    @unittest.skipIf(os.name == "nt", "POSIX directory replacement semantics")
    def test_runtime_installer_replaces_read_only_ue4ss_file_in_writable_directory(self) -> None:
        with TemporaryDirectory() as temp_dir:
            temp_root = Path(temp_dir)
            source_dir = temp_root / "bundle"
            target_dir = temp_root / "game"
            source = source_dir / "UE4SS.dll"
            target = target_dir / "UE4SS.dll"
            source_dir.mkdir()
            target_dir.mkdir()
            source.write_bytes(b"new runtime")
            target.write_bytes(b"old runtime")
            target.chmod(0o444)

            result = installer_file_ops._copy_tree_contents(source_dir, target_dir, "20260819-170000")

            self.assertEqual(result["copied"], ["UE4SS.dll"])
            self.assertEqual(result["errors"], [])
            self.assertEqual(target.read_bytes(), b"new runtime")
            self.assertEqual(Path(result["backups"][0]).read_bytes(), b"old runtime")

    def test_runtime_installer_reports_probe_copy_failure_without_raising(self) -> None:
        with TemporaryDirectory() as temp_dir:
            temp_root = Path(temp_dir)
            bundle_win64 = temp_root / "bundle" / "Win64"
            bundle_probe = temp_root / "bundle" / "Mods" / "KH3APProbeCpp" / "dlls" / "main.dll"
            bundle_win64.mkdir(parents=True)
            bundle_probe.parent.mkdir(parents=True)
            (bundle_win64 / "UE4SS.dll").write_bytes(b"ue4ss")
            (bundle_win64 / "UE4SS-settings.ini").write_text("[UE4SS]\n", encoding="utf-8")
            bundle_probe.write_bytes(b"probe")

            kh3_root = temp_root / "KINGDOM HEARTS III"
            (kh3_root / "Binaries" / "Win64").mkdir(parents=True)

            with runtime_release_fixture(bundle_win64), \
                    patch.object(installer_resources, "RUNTIME_WIN64_DIR", bundle_win64), \
                    probe_release_fixture(bundle_probe), \
                    patch("worlds.kh3.installer_support.installation._copy_file", return_value={
                        "copied": False,
                        "skipped": False,
                        "backup": None,
                        "missing": None,
                        "error": "permission denied",
                    }):
                result = installer_installation.install_kh3_runtime(kh3_root)

            self.assertEqual(result["status"], "partial")
            self.assertIn("permission denied", "; ".join(result["errors"]))

    def test_client_runtime_install_wrapper_reports_unexpected_error_without_raising(self) -> None:
        with patch.object(runtime_install, "install_kh3_runtime", side_effect=RuntimeError("boom")):
            result = install_kh3_runtime_files(Path("C:/missing"), None)

        self.assertEqual(result["status"], "error")
        self.assertEqual(result["errors"], ["boom"])

    def test_runtime_installer_backs_up_existing_ue4ss_without_cached_release(self) -> None:
        with TemporaryDirectory() as temp_dir:
            temp_root = Path(temp_dir)
            bundle_win64 = temp_root / "bundle" / "Win64"
            bundle_probe = temp_root / "bundle" / "Mods" / "KH3APProbeCpp" / "dlls" / "main.dll"
            bundle_win64.mkdir(parents=True)
            bundle_probe.parent.mkdir(parents=True)
            (bundle_win64 / "UE4SS.dll").write_bytes(b"release")
            (bundle_win64 / "UE4SS-settings.ini").write_text("[UE4SS]\n", encoding="utf-8")
            (bundle_win64 / "dwmapi.dll").write_bytes(b"proxy")
            (bundle_win64 / "xinput1_3.dll").write_bytes(b"xinput")
            bundle_probe.write_bytes(b"probe")

            kh3_root = temp_root / "KINGDOM HEARTS III"
            win64 = kh3_root / "Binaries" / "Win64"
            win64.mkdir(parents=True)
            (win64 / "UE4SS.dll").write_bytes(b"other")

            with runtime_release_fixture(bundle_win64), \
                    patch.object(installer_resources, "RUNTIME_WIN64_DIR", bundle_win64), \
                    probe_release_fixture(bundle_probe):
                before = installer_status.runtime_install_status(kh3_root)
                result = installer_installation.install_kh3_runtime(kh3_root)

            # Bundled sizes detect the mismatch even on a first install without a cache.
            self.assertEqual(before["ue4ss_file_state"]["UE4SS.dll"], "different")
            self.assertTrue(before["ue4ss_custom_conflict"])
            self.assertTrue(result["existing_ue4ss_custom_conflict"])
            self.assertTrue(result["replaced_existing_ue4ss"])
            self.assertEqual((win64 / "UE4SS.dll").read_bytes(), b"release")
            self.assertTrue(list(win64.glob("UE4SS.dll.apbak-*")))
