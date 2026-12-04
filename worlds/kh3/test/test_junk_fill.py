from unittest import TestCase

from BaseClasses import LocationProgressType
from Fill import distribute_items_restrictive
from Options import OptionError
from test.general import gen_steps, setup_multiworld
from worlds.AutoWorld import call_all

from .. import KH3World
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

    def test_starting_portal_opens_the_only_eligible_progression_check(self):
        check = "Chest 1 (Large Chest, Monsters, Inc.: Lobby & Offices, Before Save Point)"
        excluded = sorted(set(KH3World.location_name_to_id) - {check})
        for mode in ("keyblades", "party_members", "mixed"):
            with self.subTest(mode=mode):
                multiworld = setup_multiworld(
                    KH3World, steps=("generate_early", "create_regions", "create_items"), seed=103,
                    options={"portal_unlocks": mode, "exclude_locations": excluded},
                )
                world = multiworld.worlds[1]
                self.assertIn(world.portal_unlock_items["Monstropolis"], world.kh3_starting_inventory_items)
                self.assertTrue(multiworld.get_location(check, 1).can_reach(multiworld.state))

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

    def test_all_junk_needs_enough_eligible_checks_in_the_room(self):
        options = {
            name: "junk" for name, kind in KH3World.options_dataclass.type_hints.items()
            if issubclass(kind, KH3LocationPoolMode) and "junk" in kind.options
        }
        multiworld = setup_multiworld(KH3World, seed=20261124, options=options)
        with self.assertRaisesRegex(OptionError, r"room has \d+ unfilled junk-only checks.*Free up at least \d+.*_pool"):
            distribute_items_restrictive(multiworld, panic_method="swap")

        multiworld = setup_multiworld([KH3World, KH3World], seed=20261124, options=[options, {}])
        distribute_items_restrictive(multiworld, panic_method="swap")
        self.assertTrue(multiworld.fulfills_accessibility())
        self.assertTrue(any(
            location.item.player == 1 and not is_junk_item(location.item)
            for location in multiworld.get_filled_locations(2)
        ))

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
