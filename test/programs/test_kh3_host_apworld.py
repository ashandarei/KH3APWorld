"""Verify the slim archive through AP's real loader, without loose KH3 files."""

import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import unittest
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("host_apworld_builder", ROOT / "scripts/kh3_apworld_archive.py")
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)

LOAD_WORLD = r'''
import sys
from pathlib import Path
from worlds import AutoWorldRegister, failed_world_loads, kh3
source = Path(sys.argv[1])
expected = source / 'kh3' if source.is_file() else source
assert Path(kh3.__file__) == expected / '__init__.py', kh3.__file__
assert 'kh3' not in failed_world_loads, failed_world_loads['kh3']
assert AutoWorldRegister.world_types['Kingdom Hearts III'] is kh3.KH3World
'''

SNAPSHOT = r'''
import hashlib, importlib.util, json, tempfile, zipfile
from worlds.LauncherComponents import components
from test.general import setup_multiworld
options = [
    {'level_up_limit': 1},
    {'include_space': 1, 'include_grindy_space_missions': 1, 'include_space_superbosses': 1,
     'adversary_checks': 1,
     'music_chest_count': 5, 'music_chest_vanilla_conversion': 32,
     'synthesis_pool': 'randomize', 'photo_missions_pool': 'randomize',
     'keyblade_upgrade_rewards_pool': 'randomize', 'moogle_shop_checks': 1},
]
fingerprints = []
for race, overrides in ((False, options[0]), (False, options[1]), (True, options[0])):
    mw = setup_multiworld(kh3.KH3World, seed=10092026, options=overrides)
    mw.is_race = race
    mw.seed_name = 'host-package-test'
    world = mw.worlds[1]
    pool = sorted((item.name, item.code, int(item.classification)) for item in mw.itempool)
    for location in mw.get_unfilled_locations(1):
        location.item = world.create_item('Potion')
    kh3.KH3World.stage_pre_output(mw)
    slot_data = world.fill_slot_data()
    with tempfile.TemporaryDirectory() as directory:
        world.generate_output(directory)
        with zipfile.ZipFile(next(Path(directory).glob('*.apkh3'))) as archive:
            assert archive.testzip() is None
            payload = json.loads(archive.read(kh3.KH3_CONTAINER_PAYLOAD))
    data = {'pool': pool, 'payload': payload, 'server_slot_data': slot_data,
            'datapackage': kh3.KH3World.get_data_package_data()}
    fingerprints.append(hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest())
print(json.dumps({'host_only': kh3.KH3_HOST_ONLY,
                  'has_client': importlib.util.find_spec('worlds.kh3.Client') is not None,
                  'components': sorted(component.display_name for component in components
                                       if component.display_name.startswith('KH3 ')),
                  'fingerprints': fingerprints}))
'''


class KH3HostApworldTests(unittest.TestCase):
    world_relevant = True

    @classmethod
    def setUpClass(cls):
        cls.temporary = TemporaryDirectory()
        cls.addClassCleanup(cls.temporary.cleanup)
        cls.root = Path(cls.temporary.name)
        cls.world = ROOT / "worlds/kh3"
        # The stock loader gives loose worlds precedence over archives. Give the host
        # a real worlds package with the stock loader, generic rules and no loose KH3.
        cls.host_root = cls.root / "host"
        host_worlds = cls.host_root / "worlds"
        host_worlds.mkdir(parents=True)
        # Stock Archipelago resolves its user directory relative to Utils.py.
        for directory in (cls.root, cls.host_root):
            shutil.copy2(ROOT / "Utils.py", directory)
        for module in (ROOT / "worlds").glob("*.py"):
            shutil.copy2(module, host_worlds)
        shutil.copytree(ROOT / "worlds/generic", host_worlds / "generic", ignore=shutil.ignore_patterns("__pycache__"))
        cls.archive = cls.host_root / "custom_worlds/kh3.apworld"
        builder.build_world_apworld(cls.world, "Kingdom Hearts III", cls.archive, variant="host")

    def run_with_world(self, script: str, source: Path, *args: Path) -> str:
        result = subprocess.run(
            [sys.executable, "-c", LOAD_WORLD + script, str(source), *map(str, args)],
            cwd=self.host_root if source == self.archive else self.root,
            env={**os.environ, "PYTHONPATH": str(ROOT), "SKIP_REQUIREMENTS_UPDATE": "1"},
            text=True, capture_output=True, timeout=60,
        )
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        return result.stdout

    def test_host_archive_contains_only_generation_files(self):
        with zipfile.ZipFile(self.archive) as archive:
            self.assertIsNone(archive.testzip())
            names = archive.namelist()
            for module in ("CharacterUnlocks.py", "MoMSongCatalog.py", "RaceMode.py", "WallRun.py",
                           "kh02/__init__.py", "kh02/locations.py", "kh02/objectives.py"):
                self.assertIn("kh3/" + module, names)
            self.assertNotIn("kh3/kh02/runtime_install.py", names)
            notices = {
                "kh3/LICENSE",
                "kh3/COPYRIGHT.txt",
                "kh3/LICENSE-Archipelago.txt",
                "kh3/LICENSE-KH3RandomizerClient.txt",
                "kh3/THIRD_PARTY_NOTICES.txt",
                "kh3/UPSTREAM-KH3RandomizerClient-CREDITS.txt",
            }
            self.assertTrue(all(name.endswith((".py", ".json", ".md")) or name in notices for name in names))
            for name in notices:
                self.assertIn(name, names)
                self.assertEqual((self.world / name.removeprefix("kh3/")).read_bytes(), archive.read(name))
            self.assertFalse(any(name.startswith(("kh3/runtime/", "kh3/gui/", "kh3/randomizer/",
                                                  "kh3/client_support/", "kh3/transport/",
                                                  "kh3/bridge_support/", "kh3/diagnostics/")) for name in names))
            self.assertNotIn("kh3/Client.py", names)
            self.assertCountEqual(
                [name for name in names if name.startswith("kh3/seedgen/")],
                ["kh3/seedgen/" + module for module in ("__init__.py", "assets.py", "localization.py", "rng.py")],
            )
            self.assertNotIn("kh3/PakGenerator.py", names)
            self.assertFalse(any(name.startswith("kh3/installer_support/") for name in names))
            source_manifest = json.loads((self.world / "archipelago.json").read_text())
            manifest = json.loads(archive.read("kh3/archipelago.json"))
            self.assertEqual(source_manifest["game"], manifest["game"])
            self.assertEqual(source_manifest["world_version"], manifest["world_version"])
            self.assertEqual("GPL-3.0-only", manifest["license"])
            self.assertIn(b"GNU GENERAL PUBLIC LICENSE", archive.read("kh3/LICENSE"))
            self.assertIn(b"Version 3, 29 June 2007", archive.read("kh3/LICENSE"))
            self.assertTrue((ROOT / "LICENSE").read_bytes().startswith(b"MIT License"))
            self.assertEqual((ROOT / "LICENSE").read_text(), archive.read("kh3/LICENSE-Archipelago.txt").decode())
            for runtime_license in (
                "runtime/Mods/KH3APProbeCpp/LICENSE", "runtime/KH02/02-GoA-Licenses/LICENSE"
            ):
                self.assertTrue((self.world / runtime_license).read_bytes().startswith(b"MIT License"))
            self.assertEqual("host", manifest["package_variant"])
            # Generation modules are copied unchanged from the player source.
            for name in names:
                if name.endswith(".py"):
                    self.assertEqual((self.world / name.removeprefix("kh3/")).read_bytes(), archive.read(name))

    def test_real_loader_generates_matching_seed_output_without_player_components(self):
        host = json.loads(self.run_with_world(SNAPSHOT, self.archive).splitlines()[-1])
        player = json.loads(self.run_with_world(SNAPSHOT, self.world).splitlines()[-1])
        self.assertTrue(host["host_only"])
        self.assertFalse(host["has_client"])
        self.assertEqual([], host["components"])
        self.assertFalse(player["host_only"])
        self.assertEqual(["KH3 Client", "KH3 Pak Generator", "KH3 YAML Creator"], player["components"])
        self.assertEqual(player["fingerprints"], host["fingerprints"])

    def test_host_archive_completes_normal_archipelago_generation(self):
        from MultiServer import Context
        from worlds.kh3.PakGenerator import iter_kh3_slots
        from worlds.kh3.SlotData import decode_slot_data

        players = self.root / "players"
        players.mkdir()
        (players / "Sora.yaml").write_text(
            "name: Sora\ngame: Kingdom Hearts III\nKingdom Hearts III:\n"
            "  level_up_limit: 1\n  adversary_checks: 1\n  include_space: 1\n"
            "  synthesis_pool: randomize\n  photo_missions_pool: randomize\n"
            "  keyblade_upgrade_rewards_pool: randomize\n",
            encoding="utf-8")
        output = self.root / "generated"
        script = r'''
players, output = map(Path, sys.argv[2:])
import settings
settings.no_gui = True
settings.skip_autosave = True
import Generate
from worlds.LauncherComponents import components
assert kh3.KH3_HOST_ONLY
assert not failed_world_loads
assert not any(component.display_name.startswith('KH3 ') for component in components)
args = Generate.mystery_argparse(['--seed', '10092026', '--multi', '1', '--spoiler', '0',
                                 '--player_files_path', str(players), '--outputpath', str(output)])
generation_args, seed = Generate.main(args)
from Main import main
main(generation_args, seed)
'''
        self.run_with_world(script, self.archive, players, output)
        with zipfile.ZipFile(next(output.glob("AP_*.zip"))) as archive:
            self.assertIsNone(archive.testzip())
            multidata = next(name for name in archive.namelist() if name.endswith(".archipelago"))
            server = Context.decompress(archive.read(multidata))
            seed = next(name for name in archive.namelist() if name.endswith(".apkh3"))
            with zipfile.ZipFile(io.BytesIO(archive.read(seed))) as player_archive:
                self.assertIsNone(player_archive.testzip())
                payload = json.loads(player_archive.read("kh3_seed.json"))
        self.assertEqual("Sora", payload["slot_name"])
        archived_slot, = iter_kh3_slots(server, 1)
        runtime = decode_slot_data(payload["slot_data"])
        self.assertEqual(archived_slot["slot_data"], runtime)
        self.assertEqual(runtime["adversary_checks"], 1)
        rows = runtime["bridge"]["locations"]
        self.assertEqual(sum(row["type"] == "adversary" for row in rows), 48)
        self.assertCountEqual([row["ap_location_id"] for row in rows], server["locations"][1].keys())
        for row in rows:
            item, recipient, flags = server["locations"][1][row["ap_location_id"]]
            self.assertEqual((row["assigned_item_id"], row["assigned_item_player"]), (item, recipient))
            self.assertEqual(row["assigned_item_classification"] & 7, flags)


if __name__ == "__main__":
    unittest.main()
