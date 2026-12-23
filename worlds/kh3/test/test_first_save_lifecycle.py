"""First AP saves must survive restart and repeated runtime installation."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from ..client_support.run_manager import KH3RunManagerService
from ..client_support.save_management import vanilla_save_backup_dir
from ..Client import KH3Context
from ..gui.config import ConfigView
from ..client_support.seed_guard import KH3_SAVE_SEED_GUARD_VERSION, SeedGuardService
from ..client_support.seed_policy_service import KH3_MINIMUM_SEED_PAK_SIZE_BYTES
from ..platform_support.save_discovery import resolve_kh3_save_dir_input


SEED = "22949505740782083774"


@pytest.mark.parametrize("case", [
    "accept", "decline", "empty", "missing", "existing_backup", "changed", "running",
    "missing_kh3", "error", "partial", "blocked", "priority_failed", "settings_only",
])
def test_patch_offers_vanilla_backup_only_after_success(tmp_path, monkeypatch, case):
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
    backup = vanilla_save_backup_dir(save_dir)
    if case == "existing_backup":
        backup.mkdir()
        (backup / "KHIII_slot1.bin").write_bytes(b"original")
    ctx = KH3Context.__new__(KH3Context)
    ctx.kh3_dir = tmp_path / "game"
    ctx.kh3_mods_dir = tmp_path / "mods"
    ctx.bridge_save_dir = save_dir
    ctx.bridge_dir = None
    ctx.kh3_run_action_running = False
    ctx._ensure_modloader_pak_priority = Mock(return_value=case != "priority_failed")
    ctx.disable_steam_cloud_during_patch_game = Mock()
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

    async def answer(title, message, **buttons):
        if title == "Vanilla Backup Incomplete":
            return None
        assert title == "KH3 Patched Successfully"
        assert "vanilla (unmodded)" in message
        assert "Yes moves" in message and "No leaves" in message
        assert buttons == {"submit": "Yes", "cancel": "No"}
        ctx.configure_probe_for_current_bridge.assert_called_once()
        if case == "changed":
            (save_dir / "RandomizerLevelUp.sav").write_bytes(b"new progress")
        if case == "running":
            running.return_value = True
        return None if case in {"decline", "settings_only"} else {}

    view = ConfigView.__new__(ConfigView)
    view.app = SimpleNamespace(action_running=False, closed=False, tabs=Mock(),
                               pages={"Archipelago": object()}, form=AsyncMock(side_effect=answer))
    view.ctx = ctx
    view.apply = AsyncMock(return_value=True)
    view.patch_button = Mock()
    asyncio.run(view.patch())
    assert install.call_count == (0 if case in {"blocked", "priority_failed"} else 1)
    if case in {"empty", "missing", "missing_kh3", "error", "partial", "blocked", "priority_failed"}:
        view.app.form.assert_not_awaited()
    else:
        assert view.app.form.await_count == (2 if case in {"existing_backup", "changed", "running"} else 1)
    if case == "accept":
        assert not system.exists() and not slot.exists()
        assert (backup / system.relative_to(save_dir)).read_bytes() == b"language"
        assert (backup / slot.relative_to(save_dir)).read_bytes() == b"progress"
    else:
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
    ctx.bridge_save_dir = tmp_path / "SaveGames"
    ctx.kh3_run_action_running = False
    ctx.disconnect_from_ap_server_for_vanilla_restore = Mock()
    monkeypatch.setattr("worlds.kh3.Client.is_process_running", lambda _: False)
    monkeypatch.setattr("worlds.kh3.platform_support.process_status.is_process_running", lambda _: False)
    uninstall = Mock(return_value={"errors": []})
    monkeypatch.setattr("worlds.kh3.client_support.runtime_artifact_executor.uninstall_kh3_ap_files", uninstall)
    view = ConfigView.__new__(ConfigView)
    view.ctx = ctx
    view.app = SimpleNamespace(action_running=False, closed=False, form=AsyncMock(return_value=None))
    view.vanilla_button = Mock()
    view.invalidate_vanilla_button()
    return view, uninstall


def test_decline_patch_then_back_up_manually_and_restore(vanilla_view):
    view, uninstall = vanilla_view
    root = view.ctx.vanilla_save_dir
    relative = "kh3sv2/data/KHIII_slot1.bin"
    live = root / relative
    live.parent.mkdir(parents=True)
    live.write_bytes(b"vanilla")
    backup = vanilla_save_backup_dir(root) / relative
    backup.parent.mkdir(parents=True)  # Empty directories aren't an existing backup.
    asyncio.run(view.offer_vanilla_backup())
    asyncio.run(view.refresh_vanilla_button())
    view.vanilla_button.configure.assert_called_with(text="Back Up Vanilla Saves")

    asyncio.run(view.vanilla_action())
    assert "Are you sure" in view.app.form.await_args.args[1]
    assert live.read_bytes() == b"vanilla" and not backup.exists()
    view.app.form.return_value = {}
    asyncio.run(view.vanilla_action())
    assert backup.read_bytes() == b"vanilla" and not live.exists()
    view.vanilla_button.configure.assert_called_with(text="Restore Vanilla KH3")
    uninstall.assert_not_called()

    live.parent.mkdir(parents=True, exist_ok=True)
    live.write_bytes(b"randomizer")
    view.app.form.return_value = None
    asyncio.run(view.vanilla_action())
    assert "archives your current saves" in view.app.form.await_args.args[1]
    uninstall.assert_not_called()
    assert live.read_bytes() == b"randomizer" and backup.read_bytes() == b"vanilla"
    view.app.form.return_value = {}
    asyncio.run(view.vanilla_action())
    uninstall.assert_called_once()
    assert live.read_bytes() == b"vanilla" and not backup.exists()
    [archive] = root.parent.glob("SaveGames-AP_Restore-*")
    assert (archive / relative).read_bytes() == b"randomizer"
    view.vanilla_button.configure.assert_called_with(text="Back Up Vanilla Saves")


@pytest.mark.parametrize("case", ["appeared", "removed", "changed_directory", "running"])
def test_vanilla_button_never_silently_switches_actions(vanilla_view, monkeypatch, case):
    view, uninstall = vanilla_view
    root = view.ctx.vanilla_save_dir
    live = root / "KHIII_slot0.bin"
    root.mkdir()
    live.write_bytes(b"live")
    backup = vanilla_save_backup_dir(root) / live.name
    backup.parent.mkdir()
    if case != "appeared":
        backup.write_bytes(b"older")
    asyncio.run(view.refresh_vanilla_button())

    async def accept(title, *args, **kwargs):
        if case == "changed_directory":
            view.ctx.bridge_save_dir = root.parent / "different"
        return {}

    view.app.form.side_effect = accept
    if case == "appeared":
        backup.write_bytes(b"older")
    elif case == "removed":
        backup.unlink()
    elif case == "running":
        monkeypatch.setattr("worlds.kh3.platform_support.process_status.is_process_running", lambda _: True)
    asyncio.run(view.vanilla_action())
    uninstall.assert_not_called()
    assert live.read_bytes() == b"live"
    if case != "removed":
        assert backup.read_bytes() == b"older"
    else:
        assert not backup.exists()
    expected = "Back Up Vanilla Saves" if case in {"changed_directory", "removed"} else "Restore Vanilla KH3"
    view.vanilla_button.configure.assert_called_with(text=expected)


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
                   mods_dir=tmp_path / "mods", save_dir=resolve_kh3_save_dir_input(epic_root),
                   process_running=lambda: False, platform="egs")
    manager = KH3RunManagerService(**options)
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    pak = downloads / f"pakchunk9-FirstSaveRepro-randomizer-AP_{SEED}-1_99_P.pak"
    pak.write_bytes(b"P" * KH3_MINIMUM_SEED_PAK_SIZE_BYTES)
    run = manager.import_pak(pak, server_address="localhost:38281", connection_slot_name="FirstSaveRepro")
    manager.activate(run.run_id)
    persistent = {"save_seed_associations": {
        SeedGuardService.save_seed_scope_key(manager.save_dir): {
            "seed_id": SEED, "run_id": run.run_id, "guard_version": KH3_SAVE_SEED_GUARD_VERSION,
        },
    }}
    game_save_dir = account / "SaveGames"
    game_save_dir.mkdir(exist_ok=True)
    first_save = game_save_dir / "KHIII_slot0.bin"
    first_save.write_bytes(b"first AP progress")

    options["save_dir"] = resolve_kh3_save_dir_input(epic_root)
    restarted = KH3RunManagerService(**options)
    assert manager.save_dir == restarted.save_dir == game_save_dir
    guard = SeedGuardService(SimpleNamespace())
    owner_seed, _ = guard.save_seed_association_for_dir(restarted.save_dir, persistent)
    owner_run = guard.save_run_association_for_dir(restarted.save_dir, persistent)
    assert (owner_seed, owner_run) == (SEED, run.run_id)
    enrolled = restarted.ensure_pak_managed(manager.mods_dir / pak.name,
        expected_seed_id=SEED, server_address=server_address, connection_slot_name="FirstSaveRepro").run
    assert not enrolled.has_save  # No switch has created a stored snapshot yet.
    result = restarted.activate(enrolled.run_id, active_save_seed_id=owner_seed, active_save_run_id=owner_run)

    assert not result.switched
    assert first_save.read_bytes() == b"first AP progress"

    suspended = restarted.suspend_installed_run(active_save_seed_id=owner_seed, active_save_run_id=owner_run)
    assert suspended.saved_current_files == 1
    next_pak = downloads / pak.name.replace(SEED, "33333333333333333333")
    next_pak.write_bytes(b"N" * KH3_MINIMUM_SEED_PAK_SIZE_BYTES)
    next_run = restarted.import_pak(next_pak, server_address="localhost:38283", connection_slot_name="FirstSaveRepro")
    restarted.activate(next_run.run_id, active_save_seed_id=owner_seed, active_save_run_id=owner_run)
    assert not first_save.exists()
    restarted.activate(run.run_id, active_save_seed_id=next_run.seed_id, active_save_run_id=next_run.run_id)
    assert first_save.read_bytes() == b"first AP progress"
