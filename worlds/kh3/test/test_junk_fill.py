from unittest import TestCase

from BaseClasses import LocationProgressType
from Fill import distribute_items_restrictive, fill_restrictive
from Options import OptionError
from test.general import gen_steps, setup_multiworld
from worlds.AutoWorld import call_all
from worlds.generic.Rules import exclusion_rules

from .. import KH3World
from ..Data import FILLER_ITEM_NAMES, MUNNY_POUCH_ITEM_NAMES
from ..MelodyOfMemory import music_chest_bonus_name
from ..Options import KH3LocationPoolMode
from ..Regions import KEYBLADE_GRAVEYARD_REMIND_SHARED_REGION_NAME
from ..Rules import is_junk_item


class TestJunkFill(TestCase):
    def test_melody_chest_and_song_bonus_follow_world_and_chest_junk_settings(self):
        for chest_world, toggle in (("San Fransokyo", "junk_san_fransokyo_chests"),
                                    ("The Caribbean", "junk_the_caribbean_chests")):
            with self.subTest(toggle=toggle):
                mw = setup_multiworld(KH3World, seed=42, options={
                    "music_chest_count": 8, "music_chest_vanilla_conversion": 120,
                    "toy_box_pool": "junk", toggle: 1,
                })
                distribute_items_restrictive(mw)
                world = mw.worlds[1]
                proof = world.create_item("Proof of Promises")
                expected_settings = {"Toy Box": "toy_box_pool", chest_world: toggle}
                for name in ("Toy Box", "San Fransokyo", "The Caribbean"):
                    chests = [row for row in world.active_locations
                              if row["world"] == name and row.get("music_chest_kind")]
                    self.assertEqual({row["music_chest_kind"] for row in chests}, {"additional", "vanilla"}, name)
                    setting = expected_settings.get(name)
                    for chest in chests:
                        for reward in (chest["name"], music_chest_bonus_name(chest["name"])):
                            location = mw.get_location(reward, 1)
                            self.assertEqual(location.junk_setting, setting, reward)
                            self.assertEqual(location.item_rule(proof), setting is None, reward)
                            if setting:
                                self.assertTrue(is_junk_item(location.item), reward)

    def test_shared_skein_chest_routes_and_fill_follow_both_world_pools(self):
        cases = (
            # Graveyard pool, Re Mind pool, Ventus route, Kairi route, junk only
            ("randomize", "junk", True, False, False),
            ("junk", "randomize", False, True, False),
            ("randomize", "randomize", True, True, False),
            ("junk", "junk", True, True, True),
        )
        for graveyard, remind, via_ventus, via_kairi, junk_only in cases:
            with self.subTest(graveyard=graveyard, remind=remind):
                # This seed converts shared chests to music chests, so the same
                # assertions exercise both the four chests and their song bonuses.
                mw = setup_multiworld(KH3World, seed=2, options={
                    "portal_unlocks": "party_members", "music_chest_vanilla_conversion": 120,
                    "keyblade_graveyard_pool": graveyard, "remind_pool": remind,
                })
                create_item = mw.worlds[1].create_item
                ventus = create_item("Party Member: Ventus")
                kairi = create_item("Party Member: Kairi")
                neither_portal = mw.get_all_state(perform_sweep=False)
                neither_portal.remove(ventus)
                neither_portal.remove(kairi)
                checks = mw.get_region(KEYBLADE_GRAVEYARD_REMIND_SHARED_REGION_NAME, 1).locations
                self.assertGreater(len(checks), 4)
                for check in checks:
                    self.assertEqual(check.filler_only, junk_only, check.name)
                    self.assertFalse(check.can_reach(neither_portal), check.name)
                    for name in ("Potion", "Stun Trap"):
                        self.assertTrue(check.can_fill(neither_portal, create_item(name), check_access=False))
                    self.assertEqual(check.can_fill(neither_portal, create_item("Party Member: Buzz Lightyear"),
                                                    check_access=False), not junk_only)
                for portal, other_portal, reachable in ((ventus, kairi, via_ventus), (kairi, ventus, via_kairi)):
                    state = neither_portal.copy()
                    state.collect(portal, True)
                    for check in checks:
                        self.assertEqual(check.can_reach(state), reachable, check.name)
                        self.assertEqual(check.can_fill(state, other_portal), reachable and not junk_only, check.name)

    def test_solo_start_needs_a_reachable_progression_check(self):
        options = dict.fromkeys((
            "olympus_pool", "arendelle_pool", "kingdom_of_corona_pool",
            "san_fransokyo_pool", "monstropolis_pool", "toy_box_pool",
        ), "junk")
        options["kh02_enabled"] = 1
        for seed in (2026112903, 2026112904):
            with self.subTest(seed=seed):
                multiworld = setup_multiworld(KH3World, seed=seed, options=options)
                with self.assertRaisesRegex(OptionError, "further progression from the starting checks.*olympus_pool"):
                    distribute_items_restrictive(multiworld)

        # With the Caribbean portal in inventory, a movement ability from a
        # level-up can open the Caribbean even though level-ups forbid portals.
        multiworld = setup_multiworld(KH3World, seed=2026112904, options=options)
        multiworld.push_precollected(multiworld.worlds[1].create_item("Wheel of Fate"))
        distribute_items_restrictive(multiworld)
        self.assertTrue(multiworld.fulfills_accessibility())

        options["olympus_pool"] = "randomize"
        multiworld = setup_multiworld(KH3World, seed=2026112903, options=options)
        distribute_items_restrictive(multiworld)
        self.assertTrue(multiworld.fulfills_accessibility())

    def test_single_shop_opening_with_junk_starting_worlds(self):
        options = dict.fromkeys((
            "olympus_pool", "arendelle_pool", "kingdom_of_corona_pool",
            "san_fransokyo_pool", "monstropolis_pool", "toy_box_pool",
        ), "junk")
        options.update(moogle_shop_checks=1, moogle_shop_price=10000, heart_piece_count=30,
                       chestsanity=1, default_base_abilities=0, start_with_attraction_flow=0,
                       level_lock=1, the_caribbean_pool="randomize", junk_the_caribbean_chests=0,
                       adversary_checks=1, synthesis_pool="randomize", moogle_synthesis_limit=67,
                       lucky_emblems_pool="junk",
                       remind_pool="randomize", keyblade_graveyard_pool="randomize")
        mw = setup_multiworld(KH3World, seed=42, options={**options, "kh02_enabled": 0, "level_up_limit": 1})
        with self.assertRaisesRegex(OptionError, "only starting check.*level_up_limit"):
            distribute_items_restrictive(mw)
        # Wall Run from the shop can open enough minigame rewards for both
        # the portal and the safety item, even with level-ups disabled.
        mw = setup_multiworld(KH3World, seed=42, options={
            **options, "kh02_enabled": 0, "level_up_limit": 1, "wall_run_mode": "shared",
            "flantastic_flans_pool": "randomize",
        })
        distribute_items_restrictive(mw)
        self.assertTrue(mw.fulfills_accessibility())
        self.assertEqual(mw.get_location("Moogle Shop - Archipelago Purchase 1", 1).item.name, "Unlock: Wall Run")

        for mode in ("keyblades", "party_members", "mixed"):
            for chapter, limit in ((1, 1), (0, 8)):
                with self.subTest(mode=mode, chapter=chapter):
                    mw = setup_multiworld(KH3World, seed=42, options={
                        **options, "portal_unlocks": mode, "kh02_enabled": chapter, "level_up_limit": limit,
                    })
                    distribute_items_restrictive(mw)
                    self.assertTrue(mw.fulfills_accessibility())
                    shop = mw.get_location("Moogle Shop - Archipelago Purchase 1", 1)
                    self.assertIn(shop.item.name, mw.worlds[1].portal_unlock_items.values())

    def test_solo_fill_keeps_movement_available_for_a_level_up_opening(self):
        mw = setup_multiworld(KH3World, seed=42, options={
            "portal_unlocks": "party_members", "kh02_enabled": 1, "default_base_abilities": 0,
        })
        world = mw.worlds[1]
        mw.push_precollected(world.create_item("Party Member: Sulley"))
        mw.push_precollected(world.create_item("Party Member: Captain Jack Sparrow"))
        level = mw.get_location("Level Ups - Sora Level 2", 1)
        ship = mw.get_location("1st Ship Battle in The Caribbean - Over the Edge", 1)
        castle = mw.get_location("0.2 - Castle Town - Chest DW_BOX002", 1)
        aqua = world.create_item("Party Member: Aqua")
        air_slide = world.create_item("Ability: Air Slide")

        # Putting Air Slide in Aqua's chapter would leave only the level-up,
        # which forbids portal items. Air Slide opens the ship check for Aqua.
        self.assertTrue(level.can_fill(mw.state, air_slide))
        self.assertFalse(level.can_fill(mw.state, aqua))
        self.assertFalse(ship.can_reach(mw.state))
        self.assertFalse(castle.can_reach(mw.state))
        locations = [castle, ship, level]
        progression = [aqua, air_slide]
        KH3World.stage_fill_hook(mw, progression, [], [], locations)
        fill_restrictive(mw, mw.state, locations, progression)
        self.assertIs(level.item, air_slide)
        self.assertIs(ship.item, aqua)

    def test_level_only_start_can_reach_a_portal_before_late_game_checks(self):
        options = dict.fromkeys((
            "olympus_pool", "arendelle_pool", "kingdom_of_corona_pool",
            "san_fransokyo_pool", "monstropolis_pool", "toy_box_pool",
        ), "junk")
        options.update(
            kh02_enabled=1, flantastic_flans_pool="randomize", level_lock=1, level_up_limit=8,
            moogle_shop_checks=0, default_base_abilities=0, unreality_pool="randomize",
            wall_run_mode="split", verum_rex_pool="junk", classic_kingdom_checks="off",
            junk_classic_kingdom_reward=0,
        )
        # Seven level-ups can open a Flan, but cannot supply all of Yozora's
        # combat requirements or all 23 Classic Kingdom games.
        for seed in (2, 5, 6):
            with self.subTest(seed=seed):
                mw = setup_multiworld(KH3World, seed=seed, options=options)
                distribute_items_restrictive(mw)
                self.assertTrue(mw.can_beat_game())
                self.assertTrue(mw.fulfills_accessibility())

    def test_solo_fill_keeps_a_scarce_shop_check_for_a_portal(self):
        mw = setup_multiworld(KH3World, seed=42, options={"moogle_shop_checks": 2})
        world = mw.worlds[1]
        shop = mw.get_location("Moogle Shop - Archipelago Purchase 1", 1)
        lobby = mw.get_location("Chest 1 (Large Chest, Monsters, Inc.: Lobby & Offices, Before Save Point)", 1)
        toy_box = mw.get_location("Chest 1 (Large Chest, Andy's House, Near Save Point)", 1)
        heart = world.create_item("Heart Piece")
        gear = world.create_item("Happy Gear")
        deputy = world.create_item("Favorite Deputy")
        self.assertTrue(shop.can_fill(mw.state, heart))
        self.assertFalse(lobby.can_reach(mw.state))
        self.assertFalse(toy_box.can_reach(mw.state))

        locations = [shop, lobby, toy_box]
        progression = [heart, gear, deputy]
        KH3World.stage_fill_hook(mw, progression, [], [], locations)
        self.assertEqual(progression, [gear, deputy, heart])
        fill_restrictive(mw, mw.state, locations, progression)
        self.assertIs(shop.item, deputy)
        self.assertIs(toy_box.item, gear)
        self.assertIs(lobby.item, heart)

    def test_starting_portal_opens_a_progression_check_beyond_the_hub(self):
        check = "Chest 1 (Large Chest, Monsters, Inc.: Lobby & Offices, Before Save Point)"
        hub_check = "100 Acre Wood - EVENT_KEYBLADE_006 - RandomizedItem"
        excluded = sorted(set(KH3World.location_name_to_id) - {check, hub_check})
        for mode in ("keyblades", "party_members", "mixed"):
            with self.subTest(mode=mode):
                multiworld = setup_multiworld(
                    KH3World, steps=("generate_early", "create_regions", "create_items"), seed=103,
                    options={"portal_unlocks": mode, "exclude_locations": excluded,
                             "hundred_acre_wood_pool": "randomize"},
                )
                world = multiworld.worlds[1]
                self.assertIn(world.portal_unlock_items["Monstropolis"], world.kh3_starting_inventory_items)
                self.assertTrue(multiworld.get_location(check, 1).can_reach(multiworld.state))
                self.assertTrue(multiworld.get_location(hub_check, 1).can_reach(multiworld.state))

    def test_junk_checks_take_filler_without_granting_pool_items(self):
        multiworld = setup_multiworld(
            KH3World, steps=gen_steps[:-1], seed=20261124,
            options={"data_battle_rewards_pool": "junk", "battlegates_pool": "junk"},
        )
        pool = list(multiworld.itempool)
        starting = list(multiworld.precollected_items[1])
        call_all(multiworld, "pre_fill")
        self.assertEqual([id(item) for item in multiworld.itempool], [id(item) for item in pool])
        self.assertEqual(multiworld.precollected_items[1], starting)

        distribute_items_restrictive(multiworld)
        junk = [location for location in multiworld.get_locations(1) if location.filler_only]
        self.assertTrue(junk)
        for location in junk:
            self.assertEqual(location.progress_type, LocationProgressType.EXCLUDED)
            self.assertTrue(is_junk_item(location.item), location.name)
        self.assertTrue(multiworld.fulfills_accessibility())

    def test_all_junk_requires_space_in_each_slot(self):
        options = {
            name: "junk" for name, kind in KH3World.options_dataclass.type_hints.items()
            if issubclass(kind, KH3LocationPoolMode) and "junk" in kind.options
        }
        for worlds, settings in ((KH3World, options), ([KH3World, KH3World], [options, {}])):
            with self.assertRaisesRegex(OptionError, r"Tester1.*checks remain.*Free up at least \d+.*_pool"):
                setup_multiworld(worlds, seed=20261124, options=settings)

    def test_local_junk_never_enters_ap_even_with_all_traps(self):
        mw = setup_multiworld([KH3World, KH3World], seed=42, options=[
            {"olympus_pool": "junk", "trap_percentage": 100}, {},
        ])
        self.assertEqual(len(mw.get_unfilled_locations()), len(mw.itempool))
        distribute_items_restrictive(mw)
        self.assertTrue(mw.fulfills_accessibility())
        for player in mw.player_ids:
            local = [loc for loc in mw.get_locations(player) if loc.filler_only]
            self.assertTrue(local)
            for loc in local:
                self.assertTrue(loc.locked)
                self.assertIsNone(loc.address)
                self.assertIsNone(loc.item.code)
                self.assertFalse(loc.show_in_spoiler)
                self.assertEqual(loc.item.player, player)
                self.assertIn(loc.item.name, FILLER_ITEM_NAMES)
                self.assertNotIn(loc.item.name, MUNNY_POUCH_ITEM_NAMES)
                self.assertFalse(loc.item.trap)
            self.assertGreater(len({loc.item.name for loc in local}), 1)

    def test_only_fixed_ultima_weapon_is_exempt_from_unreality_junk(self):
        for mode in ("yozora", "shards"):
            with self.subTest(mode=mode):
                multiworld = setup_multiworld(
                    KH3World, seed=20261124,
                    options={"ultima_weapon_mode": mode, "unreality_pool": "junk"},
                )
                distribute_items_restrictive(multiworld)
                checks = [loc for loc in multiworld.get_locations(1) if loc.name.startswith("Unreality - ")]
                self.assertGreater(len(checks), 1)
                reward = multiworld.get_location("Unreality - EVENT_YOZORA_001 - RandomizedItem", 1)
                for check in checks:
                    if check is reward and mode == "yozora":
                        self.assertTrue(check.locked)
                        self.assertEqual(check.item.name, "Ultima Weapon")
                        self.assertFalse(check.filler_only)
                    else:
                        self.assertTrue(check.filler_only, check.name)
                        self.assertTrue(is_junk_item(check.item), check.name)

    def test_explicit_exclusion_of_fixed_yozora_reward_fails_early(self):
        with self.assertRaisesRegex(OptionError, "ultima_weapon_mode=yozora.*exclude_locations"):
            setup_multiworld(
                KH3World, steps=("generate_early",), seed=20261124,
                options={"ultima_weapon_mode": "yozora",
                         "exclude_locations": ["Unreality - EVENT_YOZORA_001 - RandomizedItem"]},
            )

    def test_excluding_fixed_character_reward_is_an_option_conflict(self):
        name = "Keyblade Graveyard - Unlock Roxas"
        mw = setup_multiworld(KH3World, steps=gen_steps[:-1], seed=42, options={
            "ally_characters": 1, "exclude_locations": [name],
        })
        exclusion_rules(mw, 1, {name})
        with self.assertRaisesRegex(OptionError, "Unlock Roxas.*exclude_locations"):
            call_all(mw, "pre_fill")
