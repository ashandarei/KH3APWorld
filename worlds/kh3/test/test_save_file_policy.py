"""Exercise client save actions against synthetic files and real filesystem links."""

import os
from pathlib import Path

import pytest

from ..client_support import run_manager
from ..client_support.save_file_policy import SaveFileError, is_gameplay_save
from ..gui.config import ConfigView
from . import test_run_manager as run_fixtures


def write(root, relative, data=b"synthetic save"):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


@pytest.fixture
def directory_link():
    links = []

    def create(link, target):
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(target), str(link))
        else:
            link.symlink_to(target, target_is_directory=True)
        links.append(link)

    yield create
    for link in reversed(links):
        if os.name == "nt":
            link.rmdir()  # Remove only the test junction, never its target.
        else:
            link.unlink()


@pytest.mark.parametrize("relative", [
    "KHIII_slot0.bin", "KHIII_slot99.sav", "kh3sv2/data/KHIII_slot50.bin",
    "kh3sv2/data/KHIII_system.bin", "ChoicesMade.sav", "RandomizerChests.sav",
    "RandomizerEvents.sav", "RandomizerLevelUp.sav", "RandomizerVBonus.sav",
    "RandomizerRetry.sav", "PlayerStart.sav", "WorldSaveDone.sav", "FlagDataDW.sav",
    "SavePointKGRE.sav", "SavePointMIDiscoveredTankYard.sav", "ColiseumMod_Slot12.sav",
])
def test_recognized_save_names_and_locations(relative):
    assert is_gameplay_save(Path(relative))


@pytest.mark.parametrize("relative", [
    "slot.bin", "other.sav", "unrelated.bin", "ModLoaderSaves.sav", "settings.json",
    "KHIII_slot1.bin.bak", "KHIII_slot.bin", "KHIII_slot-1.bin",
    "backup/KHIII_slot0.bin", "kh3sv2/KHIII_slot0.bin",
    "kh3sv2/data/RandomizerEvents.sav", "nested/PlayerStart.sav",
    "FlagDataUnrelated.sav", "ColiseumMod_Slot.sav", "../KHIII_slot0.bin",
])
def test_other_files_are_not_gameplay_saves(relative):
    assert not is_gameplay_save(Path(relative))


def test_config_cannot_delete_gameplay_saves():
    assert not hasattr(ConfigView, "delete_save_files")
    assert not hasattr(ConfigView, "delete_confirmed_save_files")


def test_redirected_native_directory_fails_before_touching_any_save(tmp_path, directory_link):
    root = tmp_path / "SaveGames"
    local = write(root, "ChoicesMade.sav")
    outside = tmp_path / "outside"
    external = write(outside, "data/KHIII_slot0.bin", b"outside")
    directory_link(root / "kh3sv2", outside)
    with pytest.raises((SaveFileError, run_manager.KH3RunManagerError), match="linked|redirected"):
        run_manager.KH3RunManagerService._iter_gameplay_save_files(root)
    assert local.read_bytes() == b"synthetic save"
    assert external.read_bytes() == b"outside"


def test_run_switch_round_trip_keeps_unknown_live_files(tmp_path):
    service = run_fixtures.KH3RunManagerTest()._service(tmp_path)
    first = service.import_pak(run_fixtures._write_seed_pak(tmp_path / "downloads", seed="11111111111111111111", player=1, slot="Sora"))
    second = service.import_pak(run_fixtures._write_seed_pak(tmp_path / "downloads", seed="22222222222222222222", player=1, slot="Sora"))
    service.activate(first.run_id)
    slot = write(first.seed_save_dir, "kh3sv2/data/KHIII_slot0.bin", b"first run")
    sidecar = write(first.seed_save_dir, "FlagDataHE.sav", b"flags")
    kept = [write(first.seed_save_dir, name, b"keep") for name in (
        "other.sav", "unrelated.bin", "ModLoaderSaves.sav", "backup/KHIII_slot0.bin",
    )]
    switched = service.activate(second.run_id)
    assert switched.run.seed_save_dir == second.seed_save_dir
    assert slot.exists() and sidecar.exists()
    assert all(path.read_bytes() == b"keep" for path in kept)
    restored = service.activate(first.run_id)
    assert restored.run.seed_save_dir == first.seed_save_dir
    assert slot.read_bytes() == b"first run" and sidecar.read_bytes() == b"flags"
    assert all(path.read_bytes() == b"keep" for path in kept)


def test_run_move_rolls_back_if_native_directory_is_redirected_mid_operation(tmp_path, directory_link, monkeypatch):
    root, destination = tmp_path / "SaveGames", tmp_path / "stage"
    first = write(root, "ChoicesMade.sav", b"first")
    write(root, "kh3sv2/data/KHIII_slot0.bin", b"second")
    outside = tmp_path / "outside"
    external = write(outside, "data/KHIII_slot0.bin", b"outside")
    original_transfer = run_manager.transfer_save

    def redirect_after_first_move(source_root, destination_root, source, target, **kwargs):
        original_transfer(source_root, destination_root, source, target, **kwargs)
        if source == first:
            (root / "kh3sv2").rename(root / "retained")
            directory_link(root / "kh3sv2", outside)

    monkeypatch.setattr(run_manager, "transfer_save", redirect_after_first_move)
    with pytest.raises(run_manager.KH3RunManagerError, match="linked|redirected"):
        run_manager.KH3RunManagerService._move_gameplay_save_files(root, destination)
    assert first.read_bytes() == b"first"
    assert (root / "retained/data/KHIII_slot0.bin").read_bytes() == b"second"
    assert external.read_bytes() == b"outside"
    assert not (destination / first.name).exists()
