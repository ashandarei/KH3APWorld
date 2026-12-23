from pathlib import Path
from unittest.mock import Mock

import pytest

from .. import Client
from ..client_support.presentation import ClientStatusPresenter
from ..platform_support import steam_local_saves as local


@pytest.fixture
def steam(tmp_path, monkeypatch):
    root = tmp_path / "steamapps" / "common" / "KINGDOM HEARTS III"
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    monkeypatch.setattr(local, "available", lambda path: "steamapps" in path.parts)
    monkeypatch.setattr(Client, "is_process_running", lambda _: False)
    dll = root / "Binaries/Win64/Mods/KH3APProbeCpp/dlls/main.dll"
    dll.parent.mkdir(parents=True)
    dll.write_bytes(local.MARKER.encode("utf-16-le"))
    ctx = Client.KH3Context.__new__(Client.KH3Context)
    ctx.kh3_dir = root
    ctx.kh3_run_action_running = False
    ctx.save_dir_override = True
    ctx.bridge_save_dir = tmp_path / "custom" / "SaveGames"
    ctx._schedule_integrated_bridge_restart_for_save_directory_change = Mock()
    return ctx


def test_local_save_switch_round_trip(steam, tmp_path):
    original = steam.bridge_save_dir
    original.mkdir(parents=True)
    untouched = original / "RandomizerEvents.sav"
    untouched.write_bytes(b"custom")
    expected = (tmp_path / "Local/KH3AP/SteamSaveTestV3/KINGDOM HEARTS III/Steam" / ("0" * 32) / "SaveGames")
    manager = steam._get_run_manager_service()
    presenter = ClientStatusPresenter(steam)
    steam._load_bridge_payload = Mock(return_value={"status": "running", "save_dir": str(original)})
    steam.set_steam_local_saves(True)
    assert local.selected_directory(steam.kh3_dir) == expected
    assert expected.is_dir() and not (expected / "kh3sv2").exists()
    assert manager.save_dir == steam.display_kh3_save_dir() == expected
    assert presenter.active_runtime_save_directory()[0] == expected
    assert steam.save_cleanup_targets(include_steam_siblings=True) == [expected]
    with pytest.raises(ValueError):
        steam.set_kh3_save_dir(original)
    sidecar = expected / "RandomizerEvents.sav"
    sidecar.write_bytes(b"local")
    assert steam.vanilla_backup_candidates() == (untouched,)
    assert untouched.read_bytes() == b"custom"
    assert manager._iter_gameplay_save_files(manager.save_dir) == [sidecar]
    snapshot = tmp_path / "run-backup"
    assert manager._copy_gameplay_save_files(manager.save_dir, snapshot) == 1
    sidecar.unlink()
    assert manager._move_gameplay_save_files(snapshot, manager.save_dir) == 1
    assert sidecar.read_bytes() == b"local"
    steam._load_bridge_payload.return_value["save_dir"] = str(expected)
    steam.set_steam_local_saves(False)
    assert local.selected_directory(steam.kh3_dir) is None
    assert presenter.active_runtime_save_directory()[0] == manager.save_dir == original
    assert sidecar.read_bytes() == b"local" and untouched.read_bytes() == b"custom"
    assert steam._schedule_integrated_bridge_restart_for_save_directory_change.call_count == 2


def test_refuse_unsupported_switch(steam, tmp_path, monkeypatch):
    with pytest.raises(ValueError):
        local.select(tmp_path / "Epic", True)
    steam.kh3_run_action_running = True
    with pytest.raises(ValueError):
        steam.set_steam_local_saves(True)
    steam.kh3_run_action_running = False
    monkeypatch.setattr(Client, "is_process_running", lambda _: True)
    with pytest.raises(ValueError):
        steam.set_steam_local_saves(True)
    next(steam.kh3_dir.rglob("main.dll")).write_bytes(b"old")
    with pytest.raises(ValueError, match="runtime"):
        local.select(steam.kh3_dir, True)
    assert local.selected_directory(steam.kh3_dir) is None
