"""Linux Epic Launcher Preview and Heroic may own different installs."""

import json
import os
from pathlib import Path
from unittest.mock import Mock

import pytest

from ..client_support.settings import KH3ClientSettings
from ..installer_support import platform_config
from ..platform_support import epic_preview, game_discovery, game_launch, xinput_runtime


@pytest.fixture
def native_install(tmp_path, monkeypatch):
    monkeypatch.setattr(epic_preview.sys, "platform", "linux")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.delenv("KH3_EPIC_MANIFEST_DIR", raising=False)
    index = tmp_path / ".local/share/com.epicgames.eglv2/installations.jsonl"
    index.parent.mkdir(parents=True)
    outer = tmp_path / "Epic Games/KH_3"
    exe = outer / "KINGDOM HEARTS III/Binaries/Win64/KINGDOM HEARTS III.exe"
    exe.parent.mkdir(parents=True)
    exe.touch()
    record = dict(installationId="one", complete=True, platform="Windows", dir=str(outer),
                  namespace="namespace", itemId="item", artifactId="kh3",
                  launchExecutable=str(exe.relative_to(outer)).replace("/", "\\"))
    index.write_text(json.dumps(record), encoding="utf-8")
    return index, record, exe


def test_linux_epic_prefix_uses_exact_artifact(native_install, tmp_path, monkeypatch):
    index, record, exe = native_install
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "other"))
    assert epic_preview.linux_preview_index() is None
    moved = tmp_path / "other" / index.parent.name / index.name
    moved.parent.mkdir(parents=True)
    index.rename(moved)
    assert xinput_runtime.wine_prefix_for_kh3(exe.parents[2]) == moved.parent / "compat/compatdata/kh3/pfx"
    assert epic_preview.linux_proton_prefix(tmp_path / exe.name) is None
    for artifact in ("..", "../other", "a/b", "a\\b"):
        moved.write_text(json.dumps({**record, "artifactId": artifact}), encoding="utf-8")
        assert epic_preview.linux_proton_prefix(exe) is None


@pytest.mark.skipif(os.name == "nt", reason="Linux store integration")
def test_patch_uses_epic_prefix_without_moving_store_files(native_install, monkeypatch):
    index, _, exe = native_install
    registry = index.parent / "compat/compatdata/kh3/pfx/user.reg"
    game = exe.parents[2]
    with pytest.raises(ValueError, match="Launch KH3 once"):
        platform_config.prepare_xinput_runtime(game, "test")
    assert not registry.exists()
    registry.parent.mkdir(parents=True)
    registry.write_text("WINE REGISTRY Version 2\n")
    local = exe.with_name("xinput1_3.dll")
    local.write_bytes(b"epic-supplied")
    monkeypatch.setattr(platform_config, "_known_xinput", lambda path: path == local)
    result = platform_config.prepare_xinput_runtime(game, "test")
    assert result["ready"] and result["changed"] and not result["legacy_backup"]
    assert local.read_bytes() == b"epic-supplied"
    assert '"xinput1_3"="builtin"' in registry.read_text()
    assert '"dwmapi"="native,builtin"' in registry.read_text()
    assert not platform_config.prepare_xinput_runtime(game, "test")["changed"]


@pytest.mark.skipif(os.name == "nt", reason="Linux store integration")
def test_native_first_then_matching_heroic(native_install, tmp_path, monkeypatch):
    index, record, exe = native_install
    heroic = tmp_path / "Games/Heroic/KH_3"
    other = heroic / exe.relative_to(record["dir"])
    other.parent.mkdir(parents=True)
    other.touch()
    database = tmp_path / ".config/heroic/legendaryConfig/legendary/installed.json"
    database.parent.mkdir(parents=True)
    database.write_text(json.dumps({"abc": {"install_path": str(heroic),
                                           "executable": record["launchExecutable"]}}))
    settings = KH3ClientSettings()
    steam = tmp_path / "steam"
    monkeypatch.setattr(game_discovery, "detect_steam_kh3_install_dir", lambda settings: steam)
    assert game_discovery.detect_kh3_install_dir(settings) == exe.parents[2]
    explicit = KH3ClientSettings(kh3_steamapps_dir=steam / "steamapps")
    assert game_discovery.detect_kh3_install_dir(explicit) == steam
    assert game_discovery.detect_kh3_install_dir(settings, source="steam") == steam
    assert game_discovery.detect_kh3_install_dir(settings, source="egs") == exe.parents[2]
    assert game_discovery.resolve_epic_launch_uri_for_kh3_executable(other, settings) == (
        "heroic://launch?appName=abc&runner=legendary")
    launch = Mock()
    monkeypatch.setattr(game_launch.subprocess, "Popen", launch)
    monkeypatch.setattr(game_launch.shutil, "which", lambda name: "/bin/" + name)
    game_launch.launch_kh3_game(exe.parents[2])
    uri = "com.epicgames.launcher://apps/namespace%3Aitem%3Akh3?action=launch&silent=true"
    launch.assert_called_once()
    assert launch.call_args.args[0] == ["/bin/EpicGamesLauncher", uri]
    monkeypatch.setattr(game_launch.shutil, "which", lambda name: "/bin/xdg-open" if name == "xdg-open" else None)
    assert game_launch.launch_epic_game(exe, uri)
    assert launch.call_args.args[0] == ["/bin/xdg-open", uri]
    with index.open("a", encoding="utf-8") as stream:
        stream.write("\n" + json.dumps({**record, "complete": False}))
    assert game_discovery.detect_kh3_install_dir(settings, source="egs") == other.parents[2]
    assert game_discovery.resolve_epic_launch_uri_for_kh3_executable(exe, settings) is None
    assert epic_preview.linux_proton_prefix(exe) is None
