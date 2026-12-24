# SPDX-License-Identifier: GPL-3.0-only
from collections import Counter

import pytest

from ..Data import AERIAL_DODGE, DEFAULT_BASE_ABILITY_CHRINIT_FIELDS, PARTY_MEMBER_UNLOCK_ITEM_NAMES
from ..PakGenerator import auto_map_checks
from ..RuntimeSeed import SETTINGS_FILE, runtime_documents
from ..export_ap_kh3_randomized_options import suppress_default_base_chrinit_abilities
from ..yaml_options import PlayerOptions
from ..yaml_preview import inactive_settings, preview_world


def settings(world):
    slot = world.build_runtime_slot_data()
    return runtime_documents({"slot_data": slot, "auto_map": auto_map_checks(slot)})[SETTINGS_FILE]


def items(world):
    mw = world.multiworld
    assert len(mw.itempool) == len(mw.get_unfilled_locations())
    return Counter(item.name for item in mw.itempool + mw.precollected_items[world.player])


@pytest.mark.parametrize("base", [0, 1])
def test_banish_aerial_dodge(base):
    world, _ = preview_world({"default_base_abilities": base, "banish_aerial_dodge": 1,
                              "start_inventory": {AERIAL_DODGE: 1},
                              "start_inventory_from_pool": {AERIAL_DODGE: 1}})
    assert not items(world)[AERIAL_DODGE]
    player = {key: token for key, token, _ in DEFAULT_BASE_ABILITY_CHRINIT_FIELDS}
    config = settings(world)["slot_data"]["kh3_randomizer"]
    suppressed = suppress_default_base_chrinit_abilities({"ChrInit": {"m_PlayerSora": player}}, config)
    assert player["EquipAbility3"] == "ETresAbilityKind::NONE\0"
    assert len(suppressed) == (1 if base else len(DEFAULT_BASE_ABILITY_CHRINIT_FIELDS))


@pytest.mark.parametrize("mode,forced", [("keyblades", False), ("mixed", True), ("party_members", True)])
def test_friend_unlocks(mode, forced):
    model = PlayerOptions()
    assert model.values["friend_unlocks"] is True
    model.values.update(portal_unlocks=mode, friend_unlocks=False)
    assert ("friend_unlocks" in inactive_settings(model.values)) == forced
    assert model.validated_values()["friend_unlocks"] == forced
    world, _ = preview_world(model.values)
    counts = items(world)
    assert all(counts[key] == int(forced) for key in PARTY_MEMBER_UNLOCK_ITEM_NAMES)
    assert settings(world)["slot_data"]["friend_unlocks"] == int(forced)


def test_map_choices_and_music_filter_round_trip():
    model = PlayerOptions()
    model.values.update(map_chest_icons="off", map_emblem_icons="auto", map_ingredient_icons="on",
                        minimap_icons="on", large_map_icons="auto",
                        melody_of_memory_song_blacklist=["Theme: Copyright"])
    loaded = PlayerOptions.from_text(model.export_text())
    for key in ("map_chest_icons", "map_emblem_icons", "map_ingredient_icons", "minimap_icons",
                "large_map_icons", "melody_of_memory_song_blacklist"):
        assert loaded.values[key] == model.values[key]


def test_auto_maps_follow_actual_checks():
    world, _ = preview_world({"lucky_emblems_pool": "randomize", "lucky_emblem_limit": 50,
                              "lucky_emblems_per_check": 3, "ingredients": "ingredientsanity",
                              "exclude_caribbean_ingredients": True, "junk_san_fransokyo_chests": True,
                              "kh02_enabled": True})
    data = settings(world)
    for key in ("map_chest_icons", "map_emblem_icons", "map_ingredient_icons", "minimap_icons", "large_map_icons"):
        assert data["slot_data"][key] == 2
    checks = data["auto_map"]
    assert checks["emblem_target"] == 48
    assert "DW_BOX018" in checks["chests"]
    assert not any(key.startswith("BX_") for key in checks["chests"])
    assert checks["ingredients"]
    assert all(spot["drops"] and not spot["id"].startswith("CA_") for spot in checks["ingredients"])


def test_auto_maps_junk_emblems_and_spot_checks():
    world, _ = preview_world({"lucky_emblems_pool": "junk", "ingredients": "ingredientsanity_plus"})
    checks = settings(world)["auto_map"]
    assert not checks["emblem_target"]
    assert checks["ingredients"] and all("drops" not in spot for spot in checks["ingredients"])
    world, _ = preview_world({"ingredients": "off"})
    assert not settings(world)["auto_map"]["ingredients"]
