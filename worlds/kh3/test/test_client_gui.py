from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

REPOSITORY_ROOT = Path(__file__).resolve().parents[3]


def run_isolated_python(source: str) -> subprocess.CompletedProcess[str]:
    environment = os.environ.copy()
    environment["SKIP_REQUIREMENTS_UPDATE"] = "1"
    return subprocess.run(
        [sys.executable, "-c", textwrap.dedent(source)],
        cwd=REPOSITORY_ROOT,
        env=environment,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def test_client_gui_import_does_not_require_gui_dependencies() -> None:
    result = run_isolated_python(
        """
        import sys

        class RejectGuiImports:
            def find_spec(self, fullname, path=None, target=None):
                if fullname == "kvui" or fullname.startswith(("kivy", "kivymd")):
                    raise ImportError(f"unexpected GUI dependency import: {fullname}")
                return None

        sys.meta_path.insert(0, RejectGuiImports())
        import worlds.kh3.ClientGui as client_gui
        import worlds.kh3.client_support.presentation as presentation

        assert callable(client_gui.run_kh3_gui)
        assert presentation.ClientStatusPresenter
        assert not any(
            name == "kvui" or name.startswith(("kivy", "kivymd"))
            for name in sys.modules
        )
        print("KH3_CLIENT_GUI_HEADLESS_IMPORT_OK")
        """
    )
    assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    assert "KH3_CLIENT_GUI_HEADLESS_IMPORT_OK" in result.stdout


@pytest.mark.skipif(sys.platform != "win32", reason="Native Windows client UI smoke test")
def test_save_directory_only_offers_the_selected_seed_folder() -> None:
    result = run_isolated_python(
        """
        import asyncio
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch

        from worlds.kh3.Client import KH3Context
        from worlds.kh3.gui.manager import KH3Manager

        async def smoke(root):
            import os
            os.environ["LOCALAPPDATA"] = str(root / "Local")
            game = root / "steamapps" / "common" / "game"
            saves = root / "Local/KH3AP/Saves/steam/AP_123456789-1/SaveGames"
            native = saves / "kh3sv2/data/KHIII_slot0.bin"
            native.parent.mkdir(parents=True)
            native.write_bytes(b"synthetic native")
            sidecar = saves / "RandomizerEvents.sav"
            sidecar.write_bytes(b"synthetic sidecar")
            kept = []
            for name in ("other.sav", "unrelated.bin", "ModLoaderSaves.sav", "backup/KHIII_slot0.bin"):
                path = saves / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"keep")
                kept.append(path)
            # Use the actual context and Tk frontend, with every filesystem path
            # isolated and no server, game launch, or background bridge/status loop.
            ctx = KH3Context(None, None, bridge_root=str(root / "bridge"), integrated_bridge=False,
                kh3_dir=str(game),
                ue4ss_log=str(root / "UE4SS.log"), probe_config=str(root / "probe.json"),
                kh3_mods_dir=str(root / "mods"))
            app = KH3Manager(ctx)
            ctx.ui = app
            view = app.views["KH3 Config"]

            try:
                assert "Save Dir" not in view.paths and "Save Dir" not in view.detect_buttons
                assert not hasattr(view, "local_switch")
                view.busy = True
                ctx._select_seed_saves("123456789", 2)
                await view.refresh()
                assert view.labels["save"].cget("text") == str(saves.parents[1] / "AP_123456789-2/SaveGames")
                ctx._select_seed_saves("123456789", 1)
                await view.refresh()
                assert view.labels["save"].cget("text") == str(saves)
                assert ctx.seed_save_dir == saves
                assert not view.open_save_button.instate(["disabled"])
                assert not hasattr(view, "delete_saves_button")
                assert not hasattr(view, "junction")
                ctx.seed_save_dir = None
                await view.refresh()
                assert view.labels["save"].cget("text") == "No active seed"
                assert view.open_save_button.instate(["disabled"])
                with patch.object(ctx, "_apply_client_facade_plan") as launch:
                    view.open_save_button.invoke()
                    ctx.open_kh3_save_dir()
                    launch.assert_not_called()
                assert native.read_bytes() == b"synthetic native"
                assert sidecar.read_bytes() == b"synthetic sidecar"
            finally:
                app.stop()
                ctx.keep_alive_task.cancel()
                await asyncio.gather(ctx.keep_alive_task, return_exceptions=True)

        with TemporaryDirectory() as temporary, \\
             patch("Utils.persistent_load", return_value={}), \\
             patch("Utils.persistent_store"), \\
             patch("worlds.kh3.platform_support.process_status.is_process_running", return_value=False):
            asyncio.run(smoke(Path(temporary).resolve()))
        print("KH3_CLIENT_SAVE_CLEANUP_UI_OK")
        """
    )
    assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    assert "KH3_CLIENT_SAVE_CLEANUP_UI_OK" in result.stdout
