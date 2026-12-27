"""The host client and sandboxed game must share one bridge directory."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from ..client_support.context.run_library import ClientRunLibraryMixin
from ..client_support.context.seed_policy import ClientSeedPolicyMixin


class Context(ClientRunLibraryMixin, ClientSeedPolicyMixin):
    pass


@pytest.mark.parametrize("platform,override,expected", [
    ("linux", None, "game/Archipelago/bridge/egs"),
    ("win32", None, "user/kh3/bridge/egs"),
    ("linux", "custom", "custom/egs"),
])
def test_run_library_and_offline_startup_share_bridge(tmp_path, monkeypatch, platform, override, expected):
    monkeypatch.setattr("worlds.kh3.client_support.context.run_library.sys.platform", platform)
    context = Context()
    context.kh3_dir = tmp_path / "game"
    context.bridge_root_override = tmp_path / override if override else None
    context._client_api = SimpleNamespace(
        Path=Path,
        Utils=SimpleNamespace(user_path=lambda *parts: str(tmp_path / "user" / Path(*parts))),
        OfflineBridgeInitializationInput=lambda **kwargs: SimpleNamespace(**kwargs),
    )
    context.bridge_dir = None
    context.kh3_mods_dir = context.kh3_dir / "Content/Paks/~mods"
    context.expected_seed_id = lambda: "fresh-seed"
    context.auth = "Player"
    context.server_address = None
    context.team = 0
    root = (tmp_path / expected).resolve()
    assert context.kh3_bridge_root() == root
    assert context._offline_bridge_initialization_input().bridge_root == root


@pytest.mark.parametrize("system", ["win32", "linux"])
def test_changing_installations_rebinds_offline_and_online_bridges(tmp_path, monkeypatch, system):
    from ..Client import KH3Context
    from ..installer_support.paths import wine_visible_path_text
    from .test_seed_startup_version import compatible_metadata, seed_pak
    from unittest.mock import Mock
    import asyncio
    import random
    import Utils

    monkeypatch.setattr("worlds.kh3.client_support.context.run_library.sys.platform", system)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setattr(Utils.user_path, "cached_path", str(tmp_path / "user"), raising=False)
    monkeypatch.setattr(Utils.persistent_load, "storage", None, raising=False)
    steam, epic = tmp_path / "steamapps/common/KINGDOM HEARTS III", tmp_path / "EGS/KH_3/KINGDOM HEARTS III"
    for game in (steam, epic):
        (game / "Binaries/Win64").mkdir(parents=True)
        mods = game / "Content/Paks/~mods"
        mods.mkdir(parents=True)
        (game / "source").mkdir()
        (game / "source" / "fixture.bin").write_bytes(random.Random(42).randbytes(8192))
        pak = seed_pak(game, compatible_metadata())
        pak.replace(mods / pak.name)

    async def run():
        ctx = KH3Context(None, None, kh3_dir=str(steam), integrated_bridge=False)
        monkeypatch.setattr("worlds.kh3.client_support.custom_music.sync_runtime", Mock())
        ctx._reconcile_olympus_coliseum_reward_companion = Mock()
        ctx._get_run_manager_service().process_running = lambda: False
        assert ctx.try_initialize_offline_bridge_from_installed_pak()
        for game, store in ((steam, "steam"), (epic, "egs"), (steam, "steam")):
            if ctx.kh3_dir != game:
                ctx.set_kh3_dir(game)
            base = game / "Archipelago/bridge" if system == "linux" else tmp_path / "user/kh3/bridge"
            expected = base / store / "AP_12345678-1"
            assert ctx.bridge_dir == expected
            assert ctx.seed_save_dir.parent.name == expected.name
            [installed] = ctx.list_kh3_runs(force_refresh=True)
            assert installed.bridge_dirs == (expected,)
            assert (expected / "ap_status.json").exists()
            assert ctx.probe_config_path.is_relative_to(game)
            config = ctx.probe_config_path.read_text(encoding="utf-8")
            assert wine_visible_path_text(expected / "runtime_loot_event.json") in config
            marker = expected / "test-store.txt"
            if marker.exists():
                assert marker.read_text() == store
            marker.write_text(store)
            ctx.seed_name, ctx.slot, ctx.auth = "AP_12345678", 1, "Other login"
            ctx.initialize_bridge()
            assert ctx.bridge_dir == expected
        ctx.server = SimpleNamespace(socket=SimpleNamespace(closed=False))
        with pytest.raises(ValueError, match="Disconnect"):
            ctx.set_kh3_dir(epic)
        assert ctx.bridge_dir == expected and ctx.kh3_dir == steam
        ctx.server = None
        await ctx.shutdown()

    asyncio.run(run())
