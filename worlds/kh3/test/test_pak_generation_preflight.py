from __future__ import annotations

import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from .. import PakGenerator


class PakGenerationPreflightTest(unittest.TestCase):
    def test_player_package_includes_reward_export_library_and_debug_bundle(self) -> None:
        from Utils import read_apignore

        world = Path(PakGenerator.__file__).parent
        rules = read_apignore(world.parents[1] / "data/GLOBAL.apignore") + read_apignore(world / ".apignore")
        members = {Path(name).as_posix() for name in rules.match_tree_files(str(world), negate=True)}
        self.assertIn("export_ap_kh3_randomized_options/__init__.py", members)
        self.assertIn("client_support/debug_bundle.py", members)
        self.assertNotIn("export_ap_kh3_randomized_options/__main__.py", members)
        self.assertNotIn("BridgeStub.py", members)
        self.assertNotIn("MemoryProbe.py", members)
        self.assertNotIn("RuntimeReader.py", members)
        self.assertNotIn("runtime/KH02/MemberVariableLayout.ini", members)
        self.assertNotIn("runtime/KH02/VTableLayout.ini", members)

    def test_packaged_settings_preserve_every_active_line(self) -> None:
        from scripts.kh3_apworld_archive import write_apworld

        world = Path(PakGenerator.__file__).parent
        names = ["runtime/Win64/UE4SS-settings.ini", "runtime/Win64/KINGDOM HEARTS III/UE4SS-settings.ini"]
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "settings.zip"
            write_apworld(output, world, names, "kh3", {})
            with zipfile.ZipFile(output) as archive:
                for name in names:
                    source = (world / name).read_bytes()
                    packed = archive.read("kh3/" + name)
                    self.assertLess(len(packed), len(source))
                    self.assertEqual(packed.splitlines(), [
                        line for line in source.splitlines() if line.strip() and not line.lstrip().startswith(b";")
                    ])

    def test_generation_needs_no_external_sdk_tools_or_network(self) -> None:
        with patch.dict(os.environ, {"PATH": "", "KH3_DOTNET_PATH": "/missing/dotnet"}, clear=True), \
                patch.object(PakGenerator.subprocess, "run", side_effect=AssertionError("external process")), \
                patch.object(PakGenerator, "_download_file", side_effect=AssertionError("tool download")):
            tools = PakGenerator.ensure_kh3_generation_tools_available()
        self.assertEqual(tools["randomizer"]["implementation"], "python")
        self.assertEqual(tools["pak"]["implementation"], "python")

    def test_invalid_inputs_fail_before_workspace_setup(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for suffix, generate in (
                (".apkh3", PakGenerator.generate_kh3_pak_from_container),
                (".zip", PakGenerator.generate_kh3_paks_from_ap_zip),
            ):
                with self.subTest(suffix=suffix):
                    source = root / f"truncated{suffix}"
                    source.write_bytes(b"not a zip")
                    output = root / f"output{suffix}"
                    with patch.object(PakGenerator, "prepare_randomizer_root") as prepare:
                        with self.assertRaises(PakGenerator.KH3PakGenerationError):
                            generate(source, output_dir=output)
                    prepare.assert_not_called()
                    self.assertFalse(output.exists())

    def test_invalid_container_manifest_is_a_player_actionable_error(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "invalid.apkh3"
            for manifest in ([], None, "a manifest", b"{broken"):
                with self.subTest(manifest=manifest):
                    with zipfile.ZipFile(source, "w") as archive:
                        archive.writestr("archipelago.json", manifest if isinstance(manifest, bytes) else json.dumps(manifest))
                        archive.writestr(PakGenerator.KH3_CONTAINER_PAYLOAD, json.dumps({"format": "kh3_ap_seed"}))
                    with self.assertRaises(PakGenerator.KH3PakGenerationError):
                        PakGenerator.load_kh3_container_data(source)
