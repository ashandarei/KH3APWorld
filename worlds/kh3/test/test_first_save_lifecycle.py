"""First AP saves must survive restart and repeated runtime installation."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from ..client_support.run_manager import KH3RunManagerService
from ..Client import KH3Context
from ..gui.config import ConfigView
from ..client_support.seed_policy_service import KH3_MINIMUM_SEED_PAK_SIZE_BYTES


SEED = "22949505740782083774"


@pytest.mark.parametrize("case", [
    "existing_saves", "empty", "missing", "existing_backup",
    "missing_kh3", "error", "partial", "blocked", "priority_failed", "settings_only",
])
def test_patch_never_offers_or_moves_vanilla_saves(tmp_path, monkeypatch, case):
    save_dir = tmp_path / "SaveGames"
    system = save_dir / "kh3sv2/data/KHIII_system.bin"
    slot = system.with_name("KHIII_slot1.bin")
    if case != "missing":
        save_dir.mkdir()
    if case not in {"empty", "missing", "settings_only"}:
        system.parent.mkdir(parents=True)
        system.write_bytes(b"language")
        slot.write_bytes(b"progress")
    if case == "settings_only":
        (save_dir / "settings.ini").write_bytes(b"keep")
    backup = save_dir.with_name("SaveGames-vanilla-backup")
    if case == "existing_backup":
        backup.mkdir()
        (backup / "KHIII_slot1.bin").write_bytes(b"original")
    ctx = KH3Context.__new__(KH3Context)
    ctx.kh3_dir = tmp_path / "game"
    ctx.kh3_mods_dir = tmp_path / "mods"
    ctx.config_save_dir = save_dir
    ctx.bridge_dir = None
    ctx.kh3_run_action_running = False
    ctx._ensure_modloader_pak_priority = Mock(return_value=case != "priority_failed")
    ctx.ensure_goa_mod_installed = Mock()
    ctx.configure_probe_for_current_bridge = Mock()
    running = Mock(return_value=case == "blocked")
    monkeypatch.setattr("worlds.kh3.Client.is_process_running", running)
    executor = "worlds.kh3.client_support.runtime_artifact_executor."
    status = case if case in {"missing_kh3", "error", "partial"} else "ok"
    install = Mock(return_value={"status": status})
    monkeypatch.setattr(executor + "install_kh3_runtime_files", install)
    monkeypatch.setattr(executor + "provision_host", Mock())
    monkeypatch.setattr(executor + "RuntimeArtifactExecutor._install_uobject_config", Mock())

    inspect = Mock(side_effect=AssertionError("Patching must not enumerate vanilla saves"))
    monkeypatch.setattr("worlds.kh3.client_support.run_manager.inspect_save_tree", inspect)
    view = ConfigView.__new__(ConfigView)
    view.app = SimpleNamespace(action_running=False, closed=False, tabs=Mock(),
                               pages={"Archipelago": object()}, form=AsyncMock())
    view.ctx = ctx
    view.apply = AsyncMock(return_value=True)
    view.patch_button = Mock()
    asyncio.run(view.patch())
    assert install.call_count == (0 if case in {"blocked", "priority_failed"} else 1)
    view.app.form.assert_not_awaited()
    inspect.assert_not_called()
    if case == "existing_backup":
        assert (backup / "KHIII_slot1.bin").read_bytes() == b"original"
    else:
        assert not backup.exists()
    if case not in {"empty", "missing", "settings_only"}:
        assert system.read_bytes() == b"language"
        assert slot.read_bytes() == b"progress"


@pytest.fixture
def vanilla_view(tmp_path, monkeypatch):
    ctx = KH3Context.__new__(KH3Context)
    ctx.kh3_dir = tmp_path / "game"
    ctx.kh3_mods_dir = tmp_path / "mods"
    ctx.config_save_dir = tmp_path / "SaveGames"
    ctx.kh3_run_action_running = False
    ctx.disconnect_from_ap_server_after_uninstall = Mock()
    monkeypatch.setattr("worlds.kh3.Client.is_process_running", lambda _: False)
    monkeypatch.setattr("worlds.kh3.platform_support.process_status.is_process_running", lambda _: False)
    uninstall = Mock(return_value={"errors": []})
    monkeypatch.setattr("worlds.kh3.client_support.runtime_artifact_executor.uninstall_kh3_ap_files", uninstall)
    view = ConfigView.__new__(ConfigView)
    view.ctx = ctx
    view.app = SimpleNamespace(action_running=False, closed=False, form=AsyncMock(return_value=None))
    view.vanilla_button = Mock()
    return view, uninstall


def test_remove_mod_without_backup_leaves_all_saves_in_place(vanilla_view):
    view, uninstall = vanilla_view
    root = view.ctx.config_save_dir
    root.mkdir()
    live = root / "KHIII_slot0.bin"
    live.write_bytes(b"vanilla")
    view.ctx.seed_save_dir = root.parent / "Saves/egs/AP_123-1/SaveGames"
    view.ctx.seed_save_dir.mkdir(parents=True)
    ap = view.ctx.seed_save_dir / "KHIII_slot0.bin"
    ap.write_bytes(b"randomizer")
    view.ctx.stop_integrated_bridge = Mock()
    view.ctx._schedule_integrated_bridge_restart_for_save_directory_change = Mock()
    view.app.form.return_value = {}
    asyncio.run(view.vanilla_action())
    assert "vanilla saves will stay in place" in view.app.form.await_args.args[1]
    uninstall.assert_called_once()
    view.ctx.stop_integrated_bridge.assert_called_once()
    view.ctx._schedule_integrated_bridge_restart_for_save_directory_change.assert_not_called()
    assert live.read_bytes() == b"vanilla" and ap.read_bytes() == b"randomizer"
    assert not root.with_name("SaveGames-vanilla-backup").exists()
    assert not list(root.parent.glob("SaveGames-AP_Restore-*"))


@pytest.mark.parametrize("case", ["cancel", "confirm", "changed_directory", "running"])
def test_uninstall_leaves_existing_backups_untouched(vanilla_view, monkeypatch, case):
    view, uninstall = vanilla_view
    root = view.ctx.config_save_dir
    live = root / "KHIII_slot0.bin"
    root.mkdir()
    live.write_bytes(b"live")
    backup = root.with_name("SaveGames-vanilla-backup") / live.name
    backup.parent.mkdir()
    backup.write_bytes(b"older")

    async def accept(title, message, **kwargs):
        if title == "Restore Vanilla KH3":
            assert "backup" not in message
            if case == "changed_directory":
                view.ctx.kh3_dir = root.parent / "different"
        return None if case == "cancel" else {}

    view.app.form.side_effect = accept
    if case == "running":
        monkeypatch.setattr("worlds.kh3.platform_support.process_status.is_process_running", lambda _: True)
    asyncio.run(view.vanilla_action())
    assert uninstall.call_count == int(case == "confirm")
    assert live.read_bytes() == b"live"
    assert backup.read_bytes() == b"older"


@pytest.mark.parametrize("server_address", ["localhost:38281", "localhost:38282"])
@pytest.mark.parametrize("existing_store_save_dir", [False, True])
def test_first_save_without_snapshot_survives_manager_restart(tmp_path, server_address, existing_store_save_dir):
    epic_root = tmp_path / "KINGDOM HEARTS III" / "Epic Games Store"
    account = epic_root / ("a" * 32)
    account.mkdir(parents=True)
    (epic_root / "Logs").mkdir()
    # Older clients could also have created this folder before the first launch.
    if existing_store_save_dir:
        (epic_root / "SaveGames").mkdir()
    options = dict(run_root=tmp_path / "runs", bridge_root=tmp_path / "bridge",
                   seed_save_root=lambda: tmp_path / "Saves" / "egs",
                   mods_dir=tmp_path / "mods",
                   process_running=lambda: False, platform="egs")
    manager = KH3RunManagerService(**options)
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    pak = downloads / f"pakchunk9-FirstSaveRepro-randomizer-AP_{SEED}-1_99_P.pak"
    pak.write_bytes(b"P" * KH3_MINIMUM_SEED_PAK_SIZE_BYTES)
    run = manager.import_pak(pak, server_address="localhost:38281", connection_slot_name="FirstSaveRepro")
    manager.activate(run.run_id)
    game_save_dir = run.seed_save_dir
    assert game_save_dir != account / "SaveGames"
    first_save = game_save_dir / "KHIII_slot0.bin"
    first_save.write_bytes(b"first AP progress")

    restarted = KH3RunManagerService(**options)
    assert restarted.get_run(run.run_id).seed_save_dir == game_save_dir
    enrolled = restarted.ensure_pak_managed(manager.mods_dir / pak.name,
        expected_seed_id=SEED, server_address=server_address, connection_slot_name="FirstSaveRepro").run
    result = restarted.activate(enrolled.run_id)
    assert not result.switched
    assert first_save.read_bytes() == b"first AP progress"

    restarted.suspend_installed_run()
    assert first_save.read_bytes() == b"first AP progress"
    next_pak = downloads / pak.name.replace(SEED, "33333333333333333333")
    next_pak.write_bytes(b"N" * KH3_MINIMUM_SEED_PAK_SIZE_BYTES)
    next_run = restarted.import_pak(next_pak, server_address="localhost:38283", connection_slot_name="FirstSaveRepro")
    assert restarted.activate(next_run.run_id).run.seed_save_dir != game_save_dir
    assert first_save.read_bytes() == b"first AP progress"
    assert restarted.activate(run.run_id).run.seed_save_dir == game_save_dir
    assert first_save.read_bytes() == b"first AP progress"
