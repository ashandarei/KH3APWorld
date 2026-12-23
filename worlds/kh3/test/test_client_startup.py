from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path
from zipfile import ZipFile

import pytest

REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
KH3_WORLD_ROOT = REPOSITORY_ROOT / "worlds" / "kh3"
WORLD_LOAD_PATHS_ENV = "AP_WORLD_LOAD_PATHS"


@pytest.mark.parametrize("entry", ["launcher", "script"])
def test_client_and_save_manager_messages_reach_debug_zip(tmp_path, entry):
    # Utils.init_logging replaces the process's root handlers. Keep pytest's
    # handlers intact and isolate Archipelago log cleanup in a temporary root.
    environment = dict(os.environ, SKIP_REQUIREMENTS_UPDATE="1",
                       AP_WORLD_LOAD_PATHS=json.dumps([str(KH3_WORLD_ROOT)]))
    result = subprocess.run(
        [sys.executable, "-c", textwrap.dedent("""
            import runpy, sys
            from pathlib import Path
            from types import SimpleNamespace
            import KH3Client
            import Utils
            from worlds import kh3
            from worlds.kh3 import Client
            from worlds.kh3.client_support import debug_bundle, mom_installation
            from worlds.kh3.client_support.run_actions import RunActionService

            root, entry = Path(sys.argv[1]), sys.argv[2]
            sys.argv = ["KH3Client.py"]
            Utils.user_path = lambda *parts: str(root.joinpath(*parts))
            Utils.persistent_load = lambda: {}
            Utils.is_kivy_running = lambda: False
            mom_installation.discover_installs = lambda: []
            debug_bundle._kh3_process_summary = lambda: {"running": False}
            debug_bundle.snapshot_uobject_pool = lambda *a: {"status": "not_running"}

            async def export(*args, **kwargs):
                Client.logger.info("Test client session password=private-test-value")
                run = SimpleNamespace(slot_name="Sora", seed_id="11111111111111111111", player=1)
                RunActionService._log_activation(SimpleNamespace(
                    run=run, saved_current_files=4, restored_target_files=2))
                debug_bundle.export_kh3_debug_bundle(
                    kh3_dir=root / "game", kh3_mods_dir=root / "mods", bridge_dir=None,
                    save_dir=root / "saves", ue4ss_log=None, output_dir=root)

            Client.main = export
            if entry == "launcher":
                kh3.launch_client()
            else:
                runpy.run_path("KH3Client.py", run_name="__main__")
        """), str(tmp_path), entry],
        env=environment, cwd=REPOSITORY_ROOT, capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    [bundle] = tmp_path.glob("kh3-debug-*.zip")
    with ZipFile(bundle) as archive:
        [name] = [name for name in archive.namelist() if name.startswith("logs/client/")]
        log = archive.read(name).decode()
    assert log.count("Test client session") == 1
    assert "private-test-value" not in log
    assert "Activated KH3 run Sora" in log
    assert "stored 4 current save file(s), restored 2 selected save file(s)" in log


def test_direct_entrypoint_loads_the_registered_kh3_client() -> None:
    environment = os.environ.copy()
    environment.pop("AP_TEST_WORLDS", None)
    environment[WORLD_LOAD_PATHS_ENV] = '["existing-world"]'
    environment["SKIP_REQUIREMENTS_UPDATE"] = "1"
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            textwrap.dedent(
                """
                import os

                previous = os.environ.get("AP_WORLD_LOAD_PATHS")
                import KH3Client
                from pathlib import Path
                from worlds import AutoWorldRegister, kh3
                from worlds.kh3.Client import launch

                assert KH3Client.launch is launch
                assert AutoWorldRegister.world_types["Kingdom Hearts III"] is kh3.KH3World
                assert os.environ.get("AP_WORLD_LOAD_PATHS") == previous
                print(Path(kh3.__file__).resolve().parent)
                """
            ),
        ],
        cwd=REPOSITORY_ROOT,
        env=environment,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    assert Path(result.stdout.splitlines()[-1]) == KH3_WORLD_ROOT.resolve()


@pytest.mark.parametrize("previous_value", [None, '["existing-world"]'])
def test_launcher_scopes_kh3_world_filter_to_child_start(
    monkeypatch: pytest.MonkeyPatch,
    previous_value: str | None,
) -> None:
    import worlds.kh3 as kh3_world

    observed: dict[str, object] = {}

    def capture_launch(function, name: str | None = None, args: tuple[str, ...] = ()) -> None:
        observed["function"] = function
        observed["name"] = name
        observed["args"] = args
        observed["world_load_paths"] = os.environ[WORLD_LOAD_PATHS_ENV]

    monkeypatch.delenv("APPIMAGE", raising=False)
    if previous_value is None:
        monkeypatch.delenv(WORLD_LOAD_PATHS_ENV, raising=False)
    else:
        monkeypatch.setenv(WORLD_LOAD_PATHS_ENV, previous_value)
    monkeypatch.setattr(kh3_world, "launch_component", capture_launch)

    kh3_world.launch_client("--name", "Sora")

    assert observed["name"] == "KH3Client"
    assert observed["args"] == ("--name", "Sora")
    requested = json.loads(str(observed["world_load_paths"]))
    assert [Path(path).resolve() for path in requested] == [KH3_WORLD_ROOT.resolve()]
    if previous_value is None:
        assert WORLD_LOAD_PATHS_ENV not in os.environ
    else:
        assert os.environ[WORLD_LOAD_PATHS_ENV] == previous_value
