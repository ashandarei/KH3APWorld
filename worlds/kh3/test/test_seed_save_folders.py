"""Switch real managed pak fixtures while keeping all saves inside tmp_path."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from ..client_support.run_manager import KH3RunManagerError
from ..client_support.seed_guard import SeedGuardService
from ..client_support.seed_policy_service import SeedPolicyService
from ..platform_support import seed_saves
from .test_auto_activation import NEW, OLD, write_pak
from .test_run_platforms import manager


@pytest.mark.parametrize("store", ["steam", "egs"])
def test_switch_without_save_transfers(tmp_path, store, monkeypatch):
    root = tmp_path / "Saves" / store
    service = manager(tmp_path, store, seed_save_root=lambda: root)
    monkeypatch.setattr(service, "_move_gameplay_save_files", lambda *a: pytest.fail("Unexpected transfer"))
    monkeypatch.setattr(service, "_iter_gameplay_save_files", lambda *a: pytest.fail("Unexpected scan"))
    original = tmp_path / "vanilla" / "RandomizerLevelUp.sav"
    original.parent.mkdir(parents=True)
    original.write_bytes(b"untouched")
    runs = []
    for seed, player in [(OLD, 1), (NEW, 1), (NEW, 2)]:
        pak = write_pak(tmp_path / "imports", seed)
        if player == 2:
            pak = pak.rename(pak.with_name(pak.name.replace("-1_99", "-2_99")))
        run = service.import_pak(pak)
        runs.append(run)
        result = service.activate(run.run_id)
        assert result.run.seed_save_dir == root / f"AP_{seed}-{player}" / "SaveGames"
        assert not list(result.run.seed_save_dir.iterdir())
        (result.run.seed_save_dir / "RandomizerLevelUp.sav").write_text(run.run_id)
    assert service.suspend_installed_run().run.run_id == runs[-1].run_id
    for run in reversed(runs):
        result = service.activate(run.run_id)
        assert (result.run.seed_save_dir / "RandomizerLevelUp.sav").read_text() == run.run_id
    assert original.read_bytes() == b"untouched"
    service.process_running = lambda: True
    with pytest.raises(KH3RunManagerError, match="Close"):
        service.activate(runs[1].run_id)


def test_deleting_inactive_run_only_removes_its_own_saves(tmp_path):
    root = tmp_path / "Saves" / "egs"
    service = manager(tmp_path, "egs", seed_save_root=lambda: root)
    first = service.activate(service.import_pak(write_pak(tmp_path / "imports", OLD)).run_id)
    second = service.activate(service.import_pak(write_pak(tmp_path / "imports", NEW)).run_id)
    for result in (first, second):
        (result.run.seed_save_dir / "RandomizerLevelUp.sav").write_bytes(b"test")
    service.delete_run(first.run.run_id)
    assert not (first.run.seed_save_dir / "RandomizerLevelUp.sav").exists()
    assert (second.run.seed_save_dir / "RandomizerLevelUp.sav").read_bytes() == b"test"


def test_two_servers_for_one_player_share_saves_until_last_profile_is_deleted(tmp_path):
    root = tmp_path / "Saves" / "egs"
    service = manager(tmp_path, "egs", seed_save_root=lambda: root)
    pak = write_pak(tmp_path / "imports", NEW)
    runs = [service.import_pak(pak, server_address=f"{host}:38281", connection_slot_name="Sora")
            for host in ("first.example", "second.example")]
    first, second = runs
    assert first.run_id != second.run_id and first.seed_save_dir == second.seed_save_dir
    result = service.activate(second.run_id)
    save = result.run.seed_save_dir / "RandomizerLevelUp.sav"
    save.write_bytes(b"keep")
    service.delete_run(first.run_id)
    assert save.read_bytes() == b"keep"


def test_seed_guard_rejects_other_player_and_stale_bridge_without_save_scan(tmp_path):
    selected = seed_saves.directory(tmp_path, NEW, 1)
    source = SimpleNamespace(seed_name=NEW, slot=1, seed_save_root=tmp_path, seed_save_dir=selected)
    service = SeedPolicyService.__new__(SeedPolicyService)
    service.seed_guard = SeedGuardService(source)
    def decision():
        return service.build_save_seed_decision(restart_required_seed=None)
    assert not decision().mismatch
    source.slot = 2
    assert decision().mismatch
    source.slot = 1
    source.seed_name = OLD
    assert decision().mismatch
    source.seed_name = NEW
    source.seed_save_dir = tmp_path / "wrong"
    assert decision().mismatch


@pytest.mark.parametrize("linux", [False, True])
def test_storage_base(tmp_path, monkeypatch, linux):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    with patch.object(seed_saves, "is_likely_steam_kh3_root_dir", return_value=False), \
            patch.object(seed_saves.sys, "platform", "linux" if linux else "win32"):
        expected = tmp_path / ("Archipelago" if linux else "Local/KH3AP") / "Saves/egs"
        assert seed_saves.storage_root(tmp_path) == expected
    for seed, player in (("../123", 1), ("123", 0), ("123", -1), ("123", True)):
        with pytest.raises(ValueError):
            seed_saves.directory(Path("Saves"), seed, player)

@pytest.mark.parametrize("store", ["steam", "egs"])
def test_display_tracks_installed_pak_even_before_patch(tmp_path, monkeypatch, store):
    from ..Client import KH3Context

    ctx = KH3Context.__new__(KH3Context)
    ctx.kh3_dir = tmp_path / "game"
    ctx.kh3_mods_dir = tmp_path / "mods"
    ctx.config_save_dir = tmp_path / "Documents" / "Steam" / "account" / "SaveGames"
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "AppData"))
    monkeypatch.setattr(seed_saves, "is_likely_steam_kh3_root_dir", lambda _: store == "steam")
    assert ctx._refresh_seed_save_storage() == 0
    assert ctx.seed_save_dir is None
    first = write_pak(ctx.kh3_mods_dir, OLD)
    assert ctx._refresh_seed_save_storage() == 1
    assert ctx.seed_save_dir == seed_saves.directory(seed_saves.storage_root(ctx.kh3_dir), OLD, 1)
    second = write_pak(ctx.kh3_mods_dir, NEW)
    assert ctx._refresh_seed_save_storage() == 2
    assert ctx.seed_save_dir is None
    first.unlink()
    ctx._refresh_seed_save_storage()
    assert ctx.seed_save_dir == seed_saves.directory(seed_saves.storage_root(ctx.kh3_dir), NEW, 1)
    second.unlink()
    ctx._refresh_seed_save_storage()
    assert ctx.seed_save_dir is None
    assert not ctx.config_save_dir.exists()

def test_unmanaged_pak_still_selects_its_folder_in_the_library(tmp_path):
    from ..Client import KH3Context

    service = manager(tmp_path, "egs")
    ctx = KH3Context.__new__(KH3Context)
    ctx._get_run_manager_service = lambda: service
    pak = write_pak(service.mods_dir, NEW)
    [run] = ctx.list_kh3_runs()
    assert run.installed and not run.managed
    assert ctx.seed_save_dir == run.seed_save_dir
    ctx.integrated_bridge_save_dir = run.seed_save_dir
    ctx.stop_integrated_bridge = Mock()
    ctx.list_kh3_runs()
    ctx.stop_integrated_bridge.assert_not_called()
    pak.unlink()
    assert not ctx.list_kh3_runs(force_refresh=True)
    ctx.stop_integrated_bridge.assert_called_once()
    assert ctx.seed_save_dir is None
