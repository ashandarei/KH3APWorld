"""Save Manager handoffs between a copied seed pak and the previous seed's save folder."""
from unittest.mock import patch

import pytest
import Utils

from ..client_support.run_manager import KH3RunManagerError
from . import test_run_manager as fixtures


@pytest.fixture
def manager(tmp_path, monkeypatch):
    monkeypatch.setattr(Utils.user_path, "cached_path", str(tmp_path), raising=False)
    monkeypatch.setattr(Utils.persistent_load, "storage", None, raising=False)
    return fixtures.KH3RunManagerTest()._service(tmp_path)


OLD = "69341036334653361371"
NEW = "04234211236097921587"


def import_run(manager, folder, seed):
    return manager.import_pak(fixtures._write_seed_pak(folder, seed=seed, player=1, slot="Violin"))


def test_switch_ignores_old_staging_and_unowned_files(manager, tmp_path):
    first = import_run(manager, tmp_path / "imports", OLD)
    second = import_run(manager, tmp_path / "imports", NEW)
    legacy = first.run_dir / "save" / "RandomizerLevelUp.sav"
    legacy.parent.mkdir()
    legacy.write_bytes(b"old snapshot")
    vanilla = (manager.run_root / "test-vanilla" / "SaveGames") / "KHIII_slot0.bin"
    vanilla.parent.mkdir(parents=True)
    vanilla.write_bytes(b"untouched")
    for target in (first, second, first):
        result = manager.activate(target.run_id)
        assert result.run.seed_save_dir == target.seed_save_dir
        assert not list(result.run.seed_save_dir.iterdir())
        assert legacy.read_bytes() == b"old snapshot"
        assert vanilla.read_bytes() == b"untouched"
    assert not list((manager.run_root / "test-vanilla" / "SaveGames").parent.glob("*Recovered*"))


def test_delete_copied_pak_leaves_first_runs_saves(manager):
    target = import_run(manager, manager.mods_dir, NEW)
    live = (manager.run_root / "test-vanilla" / "SaveGames") / "RandomizerLevelUp.sav"
    live.parent.mkdir(parents=True)
    live.write_bytes(b"old")
    result = manager.delete_run(target.run_id, allow_active=True)
    assert result.removed_installed_pak and result.removed_active_save_files == 0
    assert manager.list_runs(force_refresh=True) == [] and live.read_bytes() == b"old"


def test_profile_edit_keeps_the_seed_directory(manager):
    run = import_run(manager, manager.mods_dir, OLD)
    for host in ("first.example", "second.example"):
        updated = manager.update_connection_profile(run.run_id, slot_name="Violin", server=host, port="1234", room_url="")
    assert run.run_id != updated.run_id
    assert updated.seed_save_dir == run.seed_save_dir


def test_failed_profile_edit_rolls_back_profile_and_marker(manager):
    run = import_run(manager, manager.mods_dir, OLD)
    manager.activate(run.run_id)
    manager.update_connection_profile(run.run_id, slot_name="Violin", server="first.example", port="1234", room_url="")
    original = manager._write_active_run_id

    def fail_new_marker(run_id):
        if run_id != run.run_id:
            raise OSError("profile write failed")
        original(run_id)

    with patch.object(manager, "_write_active_run_id", side_effect=fail_new_marker):
        with pytest.raises(KH3RunManagerError, match="profile write failed"):
            manager.update_connection_profile(run.run_id, slot_name="Violin", server="second.example", port="1234", room_url="")
    [restored] = manager.list_runs(force_refresh=True)
    assert restored.run_id == run.run_id and restored.connection_host == "first.example"
    assert manager._read_active_run_id() == run.run_id
