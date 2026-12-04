"""Check KH3 chat commands against stock Archipelago's item lookup."""
from unittest import TestCase

from MultiServer import get_intended_text
from worlds.kh3 import KH3World
from worlds.kh3.Client import KH3Context


class HostAliasTests(TestCase):
    def test_client_sends_names_the_stock_server_can_resolve(self) -> None:
        client = KH3Context.__new__(KH3Context)
        for message, item_name in {
            "!hint wall run": "Unlock: Wall Run",
            "!hint FIRE": "Magic: Fire",
            "!hint style change": "Unlock: Style Change",
            "!getitem PC: Aqua": "Playable Character: Aqua",
            "!getitem Magic: Fire": "Magic: Fire",
        }.items():
            with self.subTest(message=message):
                command, _, name = client.on_user_say(message).partition(" ")
                self.assertEqual(command, message.split()[0])
                self.assertEqual(name, item_name)
                candidates = KH3World.all_item_and_group_names if command == "!hint" else KH3World.item_name_to_id
                resolved_name, usable, _response = get_intended_text(name, candidates)
                self.assertTrue(usable)
                self.assertEqual(resolved_name, item_name)
