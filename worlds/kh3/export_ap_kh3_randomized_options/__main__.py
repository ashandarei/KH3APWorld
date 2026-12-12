"""Export one KH3 player's rewards from a generated AP room archive."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from ..ap_archive import (
    ArchiveValidationError,
    get_slot_game,
    get_slot_name,
    load_multidata,
    require_kh3_slot_data,
    resolve_kh3_slot,
)
from . import ExportResult, build_game_item_id_to_name, export_randomized_options_from_bridge_data

KH3_WORLD_ROOT = Path(__file__).resolve().parents[1]
ARCHIPELAGO_RUNTIME_ROOT = KH3_WORLD_ROOT.parents[1]
EXTRACTED_DATA_PATH = KH3_WORLD_ROOT / "data" / "extracted_locations.json"


def first_existing_path(candidates: list[Path]) -> Path:
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return candidates[0]


DEFAULT_KH3_PATH = first_existing_path(
    [
        KH3_WORLD_ROOT / "randomizer" / "wwwroot" / "DefaultKH3.json",
        Path.home()
        / "Documents"
        / "projects"
        / "Arch"
        / "KH3Rando"
        / "Source Files"
        / "KH3RandomizerClient"
        / "KH3Randomizer"
        / "wwwroot"
        / "DefaultKH3.json",
    ]
)
DEFAULT_KH3_OVERRIDE_PATH = DEFAULT_KH3_PATH.with_name("DefaultKH3.ArchipelagoOverrides.json")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Export an AP archive into exact KH3Rando randomized-options JSON."
    )
    parser.add_argument("ap_zip", type=Path, help="Path to AP_<seed>.zip")
    parser.add_argument(
        "--output",
        type=Path,
        required=True,
        help="Path to write randomized-options JSON.",
    )
    parser.add_argument(
        "--foreign-item-manifest",
        type=Path,
        default=None,
        help="Optional path to write foreign-item placeholder metadata JSON.",
    )
    parser.add_argument(
        "--placement-summary",
        type=Path,
        default=None,
        help="Optional path to write KH3 placement summary JSON.",
    )
    parser.add_argument(
        "--slot",
        type=int,
        default=None,
        help="Numeric AP slot id. If omitted, uses the only KH3 slot in the archive.",
    )
    parser.add_argument(
        "--runtime-root",
        type=Path,
        default=ARCHIPELAGO_RUNTIME_ROOT,
        help="Archipelago runtime root containing Utils.py and Options.py",
    )
    parser.add_argument(
        "--default-kh3",
        type=Path,
        default=DEFAULT_KH3_PATH,
        help="Path to KH3Rando DefaultKH3.json",
    )
    parser.add_argument(
        "--default-kh3-overrides",
        type=Path,
        default=DEFAULT_KH3_OVERRIDE_PATH,
        help="Optional path to KH3Rando local override JSON.",
    )
    parser.add_argument(
        "--extracted-data",
        type=Path,
        default=EXTRACTED_DATA_PATH,
        help="Path to Archipelago KH3 extracted_locations.json",
    )
    parser.add_argument(
        "--chrinit-sora-have-ability",
        action="append",
        default=[],
        help=(
            "Compatibility hook for Sora ChrInit HaveAbility. New seeds always use "
            "Zero EXP here; any other requested ability is rejected."
        ),
    )
    parser.add_argument(
        "--event-reward-override",
        action="append",
        default=[],
        help=(
            "Experimental exact-seed patch: override an Event reward row with "
            "EVENT_ID=Item Name or EVENT_ID:FieldName=Item Name. Defaults to "
            "RandomizedItem for normal events."
        ),
    )
    return parser.parse_args()


def build_game_location_id_to_name(multidata: dict[str, Any]) -> dict[str, dict[int, str]]:
    mappings: dict[str, dict[int, str]] = {}
    for game_name, package in multidata.get("datapackage", {}).items():
        location_name_to_id = package.get("location_name_to_id", {})
        mappings[game_name] = {
            location_id: location_name
            for location_name, location_id in location_name_to_id.items()
            if location_id is not None
        }
    return mappings


def build_remote_hint_placements_from_multidata(
    multidata: dict[str, Any],
    kh3_slot: int,
    kh3_item_id_to_name: dict[int, str],
) -> list[dict[str, Any]]:
    """Describe KH3 items placed in another player's world for Secret Reports."""
    game_location_id_to_name = build_game_location_id_to_name(multidata)
    remote_placements: list[dict[str, Any]] = []

    for raw_location_slot, raw_assignments in multidata.get("locations", {}).items():
        location_slot = int(raw_location_slot)
        if location_slot == kh3_slot:
            continue

        location_game = get_slot_game(multidata, location_slot) or "Unknown Game"
        location_player_name = get_slot_name(multidata, location_slot)
        location_id_to_name = game_location_id_to_name.get(location_game, {})
        assignments = (
            dict(raw_assignments.items())
            if hasattr(raw_assignments, "items")
            else dict(raw_assignments)
        )

        for raw_location_id, assignment in assignments.items():
            item_id, recipient_slot, _flags = assignment
            if int(recipient_slot) != kh3_slot:
                continue

            if item_id is None:
                continue
            item_id = int(item_id)
            item_name = kh3_item_id_to_name.get(item_id)
            if not item_name:
                continue

            location_id = int(raw_location_id)
            location_name = location_id_to_name.get(location_id, f"Location {location_id}")
            remote_placements.append(
                {
                    "ap_location_id": location_id,
                    "ap_location_name": location_name,
                    "location_type": "archipelago",
                    "source_table": "Archipelago",
                    "source_id": str(location_id),
                    "world": location_game,
                    "location_description": location_name,
                    "location_game": location_game,
                    "location_player_slot": location_slot,
                    "location_player_name": location_player_name,
                    "is_remote_location": True,
                    "item_id": item_id,
                    "item_name": item_name,
                    "item_display_name": item_name,
                    "item_game": "Kingdom Hearts III",
                    "recipient_slot": kh3_slot,
                    "recipient_name": get_slot_name(multidata, kh3_slot),
                    "is_foreign_item": False,
                }
            )

    return sorted(
        remote_placements,
        key=lambda placement: (
            int(placement["location_player_slot"]),
            int(placement["ap_location_id"]),
        ),
    )


def _resolve_archive_rewards(
    multidata: dict[str, Any], slot: int, bridge_locations: list[dict[str, Any]],
    item_names: dict[str, dict[int, str]],
) -> list[dict[str, Any]]:
    from ..SlotData import seed_reward_assignment

    assignments = multidata["locations"].get(slot)
    if assignments is None:
        raise ArchiveValidationError(f"Archive locations mapping is missing KH3 slot {slot}.")
    assignments = dict(assignments.items() if hasattr(assignments, "items") else assignments)
    resolved = []
    errors = []
    for location in bridge_locations:
        address = location["ap_location_id"]
        if address not in assignments:
            raise KeyError(f"AP location id {address} missing from archive assignments.")
        item_id, player, classification = assignments[address]
        game = "Kingdom Hearts III" if player == slot else get_slot_game(multidata, player)
        if game is None or (name := item_names.get(game, {}).get(item_id)) is None:
            location_name = location["ap_location_name"]
            if player == slot:
                errors.append(f"{location_name} uses item id {item_id} not found in KH3 datapackage.")
            else:
                errors.append(f"{location_name} assigned item id {item_id} for slot {player} "
                              f"({game or 'unknown game'}); could not resolve item name.")
            continue
        reward = seed_reward_assignment(item_id, player, classification, slot, get_slot_name(multidata, player),
                                        game, name)
        resolved.append({**location, **reward})
    if errors:
        raise RuntimeError(
            "Archive contains assignments that could not be resolved into KH3 local items or foreign-item placeholders.\n"
            + "\n".join(errors[:20])
        )
    return resolved


def export_randomized_options(args: argparse.Namespace) -> ExportResult:
    multidata = load_multidata(args.ap_zip, args.runtime_root)
    slot = resolve_kh3_slot(multidata, args.slot)
    slot_data = require_kh3_slot_data(multidata, slot)
    race = bool(multidata.get("race_mode") or slot_data.get("race_mode"))
    if race:
        from ..RaceMode import race_slot_data
        slot_data = race_slot_data({**slot_data, "race_mode": True})
    locations = slot_data["bridge"]["locations"]
    include_hint_locations = not race and not slot_data.get("kh3_seed", {}).get("secret_reports")
    remote_hints = []
    if not race:
        item_names = build_game_item_id_to_name(multidata)
        if "Kingdom Hearts III" not in item_names:
            raise ArchiveValidationError("Archive datapackage is missing Kingdom Hearts III item metadata.")
        locations = _resolve_archive_rewards(multidata, slot, locations, item_names)
        if include_hint_locations:
            remote_hints = build_remote_hint_placements_from_multidata(multidata, slot, item_names["Kingdom Hearts III"])

    return export_randomized_options_from_bridge_data(
        default_kh3=args.default_kh3,
        default_kh3_overrides=args.default_kh3_overrides,
        extracted_data_path=args.extracted_data,
        bridge_locations=locations,
        slot=slot,
        slot_name=get_slot_name(multidata, slot),
        archive_name=args.ap_zip.name,
        randomizer_config=slot_data.get("kh3_randomizer"),
        chrinit_sora_have_ability=args.chrinit_sora_have_ability,
        event_reward_override=args.event_reward_override,
        race_mode=race,
        include_hint_locations=include_hint_locations,
        remote_hint_placements=remote_hints,
    )


def main() -> int:
    args = parse_args()
    result = export_randomized_options(args)
    foreign_item_manifest_path = args.foreign_item_manifest
    if foreign_item_manifest_path is None:
        foreign_item_manifest_path = args.output.with_name(f"{args.output.stem}.foreign-items.json")
    placement_summary_path = args.placement_summary
    if placement_summary_path is None:
        placement_summary_path = args.output.with_name(f"{args.output.stem}.placement-summary.json")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result.randomized_options, indent=2), encoding="utf-8")
    foreign_item_manifest_path.parent.mkdir(parents=True, exist_ok=True)
    foreign_item_manifest_path.write_text(json.dumps(result.foreign_item_manifest, indent=2), encoding="utf-8")
    placement_summary_path.parent.mkdir(parents=True, exist_ok=True)
    placement_summary_path.write_text(json.dumps(result.placement_summary, indent=2), encoding="utf-8")
    print(f"Wrote randomized options to {args.output}")
    print(f"Wrote foreign-item manifest to {foreign_item_manifest_path}")
    print(f"Wrote placement summary to {placement_summary_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
