from test.bases import WorldTestBase

from .. import KH3World
from ..Bridge import BRIDGE_PROTOCOL_NAME, BRIDGE_PROTOCOL_VERSION
from ..SlotData import encode_slot_data


def empty_wire_slot_data() -> dict:
    protocol = {"protocol_name": BRIDGE_PROTOCOL_NAME, "protocol_version": BRIDGE_PROTOCOL_VERSION}
    return encode_slot_data({**protocol, "bridge": {**protocol, "locations": []}})


class KH3TestBase(WorldTestBase):
    # Pytest also discovers imported unittest classes. Only run the concrete cases.
    __test__ = False
    game = "Kingdom Hearts III"
    world: KH3World

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        cls.__test__ = True
        # WorldTestBase returns immediately for these checks without a constructed
        # world or custom options/setup. Re-evaluate for subclasses that add options.
        run_checks = cls.setUp is not WorldTestBase.setUp or (cls.auto_construct and cls().run_default_tests)
        for check in (WorldTestBase.test_all_state_can_reach_everything,
                      WorldTestBase.test_empty_state_can_reach_something,
                      WorldTestBase.test_fill):
            name = check.__name__
            if name not in vars(cls) and getattr(cls, name) in (None, check):
                setattr(cls, name, check if run_checks else None)

    def reset_reachability(self, state):
        """Recompute AP regions after a test changes the finished logic graph.

        Normal gameplay changes inventory through collect/remove, which AP
        already handles. Directly replacing a rule in a test also needs to
        discard the previous graph's cached reachable regions.
        """
        state.reachable_regions[self.player].clear()
        state.blocked_connections[self.player].clear()
        state.stale[self.player] = True

    def get_location_by_source(self, source_table: str, source_id: str):
        for location_data in self.world.active_locations:
            if (location_data["source_table"], location_data["source_id"]) == (source_table, source_id):
                return self.multiworld.get_location(location_data["name"], self.player)
        raise AssertionError(f"Missing KH3 location source {source_table}:{source_id}")
