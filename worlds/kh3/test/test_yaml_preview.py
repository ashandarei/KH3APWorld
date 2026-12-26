# SPDX-License-Identifier: GPL-3.0-only
"""Check the Creator's pool preview without generating or placing a seed."""

from copy import deepcopy
import random

import pytest

from ..kh02.locations import SUPPORTED_CHALLENGES
from ..yaml_options import PlayerOptions
from ..yaml_presets import BUILTIN_PRESETS, load_builtin_preset
from ..yaml_preview import estimate_pool, inactive_settings


@pytest.mark.parametrize("name", BUILTIN_PRESETS)
def test_preview_presets(name):
    model = load_builtin_preset(name)
    estimate = estimate_pool(model.values)
    assert estimate.checks >= estimate.shuffled > 0
    assert estimate.progression and estimate.useful and estimate.filler


def test_checks_include_fixed_rewards_and_omit_local_junk():
    values = PlayerOptions().values
    base = estimate_pool(values)
    assert base.checks > base.shuffled
    junk = estimate_pool(values | {"olympus_pool": "junk"})
    assert junk.checks < base.checks
    assert base.checks - junk.checks == base.shuffled - junk.shuffled == base.filler - junk.filler
    assert estimate_pool(values | {"moogle_shop_checks": 5}).checks == base.checks + 5
    music = values | {"music_chest_count": 2, "music_chest_vanilla_conversion": 3}
    assert estimate_pool(music).checks == base.checks + 7
    assert estimate_pool(music | {"olympus_pool": "junk"}).sampled
    assert estimate_pool(values | {"ingredients": "ingredientsanity"}).checks == base.checks + 51
    chapter = values | {"kh02_enabled": True, "kh02_challenges": False}
    challenges = estimate_pool(chapter | {"kh02_challenges": True})
    assert challenges.checks == estimate_pool(chapter).checks + len(SUPPORTED_CHALLENGES)


def test_traps_and_starting_inventory_replace_pool_items():
    values = PlayerOptions().values
    base = estimate_pool(values)
    traps = estimate_pool(values | {"trap_percentage": 25})
    assert traps.traps > 0 and traps.traps + traps.filler == base.filler
    assert traps.shuffled == base.shuffled
    taken = estimate_pool(values | {"start_inventory_from_pool": {"Heart Piece": 1}})
    assert taken.progression == base.progression - 1
    assert taken.filler == base.filler + 1


def test_sample_is_repeatable_and_preserves_yaml_and_rng():
    model = PlayerOptions()
    model.values.update(include_space="random", heart_piece_count="random-range-4-9",
                        ultima_weapon_mode=["shards", "shop"], death_link={"on": 3, "off": 1})
    before = deepcopy(model.values)
    state = random.getstate()
    first = estimate_pool(model.values)
    assert first.sampled and first == estimate_pool(model.values)
    assert model.values == before and random.getstate() == state


def test_dim_only_when_no_possible_parent_enables_option():
    values = PlayerOptions().values
    inactive = inactive_settings(values)
    assert {"include_space_superbosses", "kh02_challenges", "death_link_amnesty", "moogle_shop_price",
            "verum_rex_max_rank", "melody_of_memory_party", "exclude_caribbean_ingredients"} <= inactive.keys()
    assert "lucky_emblem_limit" not in inactive
    assert "boss_blacklist" not in inactive  # Boss swaps can be turned on after generation.
    values.update(include_space="random", death_link={"off": 1, "on": 0}, moogle_shop_checks=1,
                  ultima_weapon_mode=["yozora", "shop"], music_chest_vanilla_conversion=1)
    inactive = inactive_settings(values)
    assert {"death_link_amnesty", "ultima_weapon_shard_count"} <= inactive.keys()
    assert not {"include_space_superbosses", "moogle_shop_price", "melody_of_memory_party"} & inactive.keys()
    values.update(ultima_weapon_mode=["shards", "yozora"], death_link={"off": 1, "on": 1})
    assert not {"death_link_amnesty", "ultima_weapon_shard_count"} & inactive_settings(values).keys()
