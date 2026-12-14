# SPDX-License-Identifier: GPL-3.0-only
"""Creator placements through the real Archipelago options and fill paths."""

import random
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import yaml

from BaseClasses import PlandoOptions
from Fill import distribute_planned_blocks, parse_planned_blocks, resolve_early_locations_for_planned
from Generate import roll_settings
from ..yaml_options import GAME, PlayerOptions, SettingsValidationError
from ..yaml_presets import PresetStore
from ..yaml_preview import estimate_pool, preview_world


TARGET = "Olympus - EVENT_KEYBLADE_001 - RandomizedItem"
SECOND = "Twilight Town - EVENT_KEYBLADE_002 - RandomizedItem"


def placement(item="Potion", location=TARGET, from_pool=True):
    return dict(item=item, location=location, from_pool=from_pool, force=True)


def test_round_trip_and_placement(tmp_path):
    model = PlayerOptions()
    assert "requires" not in yaml.safe_load(model.export_text())
    base = estimate_pool(model.values)
    model.values["plando_items"] = [placement("Heart Piece"), placement("Potion", SECOND, False)]
    state = random.getstate()
    text = model.export_text()
    assert PlayerOptions.from_text(text).values == model.values
    presets = PresetStore(tmp_path)
    presets.save("Fixed", model)
    assert presets.load("Fixed").values == model.values
    estimate = estimate_pool(model.values)
    assert random.getstate() == state
    assert estimate.checks == base.checks
    assert estimate.planned == 2 and estimate.shuffled == base.shuffled - 2
    assert estimate.progression == base.progression - 1 and estimate.filler == base.filler - 1
    document = yaml.safe_load(text)
    assert document["requires"] == {"plando": "items"}
    with pytest.raises(Exception, match="required plando module"):
        roll_settings(document)
    rolled = roll_settings(document, PlandoOptions.items)
    world, _ = preview_world(model.values)
    world.options.plando_items = rolled.plando_items
    multiworld = world.multiworld
    multiworld.plando_item_blocks = parse_planned_blocks(multiworld)
    resolve_early_locations_for_planned(multiworld)
    distribute_planned_blocks(multiworld, multiworld.plando_item_blocks[1])
    for entry in model.values["plando_items"]:
        loc = multiworld.get_location(entry["location"], 1)
        assert loc.locked and loc.item.name == entry["item"]
    assert len(multiworld.itempool) == base.shuffled - 1


@pytest.mark.parametrize("entries, message", [
    ([placement(), placement()], "Already planned"),
    ([placement(location="Re Mind - Unlock Kairi")], "already awards"),
    ([placement(location="Nonexistent")], "Unavailable check"),
    ([placement("Unknown")], "not in this preview"),
    ([placement("Hero's Origin")], "progression lock"),
    ([placement() | {"world": "Other"}], "one exact"),
    ([placement() | {"percentage": 50}], "one exact"),
    ([placement() | {"force": False}], "one exact"),
    ([placement("Kingdom Key"), placement("Kingdom Key", SECOND)], "No copies"),
])
def test_reject_invalid_plan(entries, message):
    model = PlayerOptions()
    model.values["plando_items"] = entries
    with pytest.raises(SettingsValidationError, match=message):
        model.export_text()


def test_recheck_changed_settings():
    model = PlayerOptions()
    model.values["plando_items"] = [placement("Heart Piece")]
    model.export_text()
    for change in ({"olympus_pool": "junk"}, {"exclude_locations": [TARGET]},
                   {"non_local_items": ["Heart Piece"]}):
        candidate = PlayerOptions()
        candidate.values.update(model.values | change)
        with pytest.raises(SettingsValidationError):
            candidate.export_text()


def test_local_plando_flag_only_affects_requested_generation(tmp_path):
    from .. import yaml_generation
    settings = SimpleNamespace(generator=SimpleNamespace(plando_options="bosses, texts"))
    with patch.object(yaml_generation, "_command", side_effect=lambda _: ["Generate"]), \
            patch.object(yaml_generation.Utils, "output_path", return_value=str(tmp_path)), \
            patch.object(yaml_generation.Utils, "get_settings", return_value=settings), \
            patch.object(yaml_generation.subprocess, "run", side_effect=InterruptedError) as run:
        for enabled in (True, False):
            with pytest.raises(InterruptedError):
                yaml_generation.generate_archive("name: Test", [], enable_item_plando=enabled)
            args = run.call_args.args[0]
            assert ("--plando" in args) == enabled
            if enabled:
                assert args[args.index("--plando") + 1] == "bosses, texts,items"
    assert settings.generator.plando_options == "bosses, texts"


@pytest.mark.skipif(sys.platform != "win32", reason="Requires a desktop")
def test_plando_dialog(tmp_path):
    from ..gui.yaml_creator import YamlCreator
    from ..gui.yaml_plando import PlandoDialog

    app = YamlCreator(tmp_path)
    errors = []
    app.root.report_callback_exception = lambda *args: errors.append(args)
    try:
        app.show_group("Plando")
        dialog = PlandoDialog(app)
        app.root.update()
        assert len(dialog.fixed) == 3
        dialog.table.selection_set(dialog.table.get_children()[0])
        app.root.update()
        assert dialog.edit_button["state"] == dialog.remove_button["state"] == "disabled"
        for field, name in ((dialog.locations, TARGET), (dialog.items, "Potion")):
            assert field.box.cget("activestyle") == "none"
            field.query.set(name)
            field.box.selection_set(field.visible.index(name))
        dialog.add.invoke()
        assert dialog.entries == [placement()], dialog.status.get()
        assert TARGET not in dialog.locations.visible
        app.root.update()
        dialog.edit_button.invoke()
        dialog.extra.set(True)
        dialog.add.invoke()
        dialog.apply_button.invoke()
        assert app.model.values["plando_items"] == [placement(from_pool=False)]
        assert TARGET in app.rows["plando_items"]["placements"].cget("text")
        assert yaml.safe_load(app._export_text())[GAME]["plando_items"] == [placement(from_pool=False)]
        from ..gui.yaml_generation import GenerationDialog
        generation = GenerationDialog(app, app._export_text(), "Player")
        with patch.object(generation, "run_task") as run:
            generation.plando_toggle.invoke()
            generation.generate.invoke()
            run.assert_not_called()
            generation.plando_toggle.invoke()
            generation.generate.invoke()
            assert run.call_args.args[1][-1] is True
        generation.window.destroy()
        dialog = PlandoDialog(app)
        dialog.table.selection_set("0")
        app.root.update()
        dialog.remove_button.invoke()
        dialog.apply_button.invoke()
        assert not app.model.values["plando_items"]
        assert not errors, errors
    finally:
        app.close()
