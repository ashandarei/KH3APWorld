"""Launch paths retain explicit overrides and detected-root defaults."""

from dataclasses import FrozenInstanceError
from pathlib import Path
from unittest.mock import Mock

import pytest

from ..client_support import client_paths as paths


@pytest.fixture
def discovery(monkeypatch, tmp_path):
    callbacks = {}
    for name, value in (
        ("normalize_kh3_root_dir", tmp_path / "normalized"),
        ("resolve_default_kh3_root_dir", tmp_path / "egs"),
        ("resolve_kh3_save_dir_for_root", tmp_path / "detected-saves"),
        ("kh3_ue4ss_log_from_root", tmp_path / "UE4SS.log"),
        ("kh3_probe_config_from_root", tmp_path / "config.lua"),
        ("kh3_mods_dir_from_root", tmp_path / "mods"),
    ):
        callbacks[name] = Mock(return_value=value)
        monkeypatch.setattr(paths, name, callbacks[name])
    return callbacks


def resolve(**changes):
    defaults = dict(
        kh3_dir=None, ue4ss_log=None, probe_config=None, mods_dir=None
    )
    return paths.resolve_client_paths(**(defaults | changes))


def test_default_paths_follow_the_detected_egs_root(discovery):
    result = resolve()
    assert result.kh3_dir == discovery["resolve_default_kh3_root_dir"].return_value
    discovery["normalize_kh3_root_dir"].assert_not_called()
    discovery["resolve_kh3_save_dir_for_root"].assert_called_once_with(result.kh3_dir)
    assert result.config_save_dir == discovery["resolve_kh3_save_dir_for_root"].return_value
    assert result.ue4ss_log == discovery["kh3_ue4ss_log_from_root"].return_value
    assert result.probe_config == discovery["kh3_probe_config_from_root"].return_value
    assert result.mods_dir == discovery["kh3_mods_dir_from_root"].return_value.resolve()
    assert not any(
        (
            result.ue4ss_log_override,
            result.probe_config_override,
            result.mods_dir_override,
        )
    )
    with pytest.raises(FrozenInstanceError):
        result.kh3_dir = Path("changed")


def test_explicit_game_paths_still_discover_the_account_config(discovery, tmp_path):
    root, log, probe, mods = (str(tmp_path / name) for name in ("game", "log", "probe", "mods"))
    result = resolve(kh3_dir=root, ue4ss_log=log, probe_config=probe, mods_dir=mods)
    discovery["normalize_kh3_root_dir"].assert_called_once_with(Path(root))
    discovery["resolve_kh3_save_dir_for_root"].assert_called_once_with(result.kh3_dir)
    assert result.config_save_dir == discovery["resolve_kh3_save_dir_for_root"].return_value
    assert (result.ue4ss_log, result.probe_config, result.mods_dir) == tuple(
        Path(p).resolve() for p in (log, probe, mods)
    )
    assert result.ue4ss_log_override and result.probe_config_override and result.mods_dir_override


@pytest.mark.parametrize("log_override", [False, True])
@pytest.mark.parametrize("probe_override", [False, True])
@pytest.mark.parametrize("mods_override", [False, True])
def test_game_root_changes_refresh_only_discovered_install_paths(
    discovery, log_override, probe_override, mods_override
):
    current = (Path("previous.log"), Path("previous.lua"), Path("previous-mods"))
    result = paths.resolve_game_root_paths(
        "selected-root",
        ue4ss_log=current[0],
        probe_config=current[1],
        mods_dir=current[2],
        ue4ss_log_override=log_override,
        probe_config_override=probe_override,
        mods_dir_override=mods_override,
    )
    assert result.root == discovery["normalize_kh3_root_dir"].return_value
    discovery["normalize_kh3_root_dir"].assert_called_once_with(Path("selected-root"))
    for override, value, actual, discover in (
        (log_override, current[0], result.ue4ss_log, "kh3_ue4ss_log_from_root"),
        (probe_override, current[1], result.probe_config, "kh3_probe_config_from_root"),
        (mods_override, current[2], result.mods_dir, "kh3_mods_dir_from_root"),
    ):
        if override:
            assert actual == value
            discovery[discover].assert_not_called()
        else:
            discovery[discover].assert_called_once_with(result.root)
            expected = discovery[discover].return_value
            assert actual == (expected.resolve() if discover == "kh3_mods_dir_from_root" else expected)
    discovery["resolve_kh3_save_dir_for_root"].assert_not_called()


def test_game_root_change_preserves_explicit_unavailable_optional_paths(discovery):
    result = paths.resolve_game_root_paths(
        "selected-root",
        ue4ss_log=None,
        probe_config=None,
        mods_dir=Path("mods"),
        ue4ss_log_override=True,
        probe_config_override=True,
        mods_dir_override=True,
    )
    assert result.ue4ss_log is None
    assert result.probe_config is None
    discovery["kh3_ue4ss_log_from_root"].assert_not_called()
    discovery["kh3_probe_config_from_root"].assert_not_called()
