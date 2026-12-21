"""Generate the BG3 PopTracker pack from the apworld source of truth.

Reads `LOCATION_NAME_ID_REGION` from the apworld's locationids.py and
`UserDefinedFights.valid_keys` from options.py via AST (no apworld imports
needed) and emits the JSON, Lua, and PNG artifacts the pack consumes. The
hand-authored files (manifest.json, layouts/standard.json, scripts/init.lua,
scripts/autotracking.lua, items/items.json, the item icons) are left untouched;
the generator owns everything under:

  - locations/locations.json
  - maps/maps.json
  - layouts/regions.json
  - scripts/autotracking_generated.lua
  - images/maps/*.png

CLI:
    python tools/generate_pack.py --apworld <path-to-apworld>/worlds/bg3 [--check]

The --check flag validates the apworld data and emits nothing.
"""

from __future__ import annotations

import argparse
import ast
import json
import math
import re
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

# Slug -> human-readable display name. Slugs come from the apworld's
# LOCATION_NAME_ID_REGION. Display names are first-pass; P6 will replace with
# maintainer-confirmed canonical names.
REGION_DISPLAY_NAMES: dict[str, str] = {
    "tutorial":         "Nautiloid",
    "beach":            "Ravaged Beach",
    "crypt":            "Dank Crypt",
    "grove":            "Druid Grove",
    "blighted_village": "Blighted Village",
    "underwell":        "Whispering Depths",
    "goblin_camp":      "Goblin Camp",
    "inside_goblin_camp": "Shattered Sanctum",
    "waukeen":          "Waukeen's Rest",
    "zhentarim_basement": "Zhentarim Hideout",
    "hag":              "Riverside",
    "underdark":        "Underdark",
    "grymforge":        "Grymforge",
    "monastery":        "Rosymorn Monastery",
    "creche":           "Creche Y'llek",
    "east_act2":        "Shadow-Cursed Lands (East)",
    "west_act2":        "Shadow-Cursed Lands (West)",
    "masons_guild":     "Reithwin's Mason's Guild",
    "last_light":       "Last Light Inn",
    "last_light_basement": "Last Light Basement",
    "moonrise":         "Moonrise Towers",
    "moonrise_rooftop": "Moonrise Rooftop",
    "shar_gauntlet":    "Gauntlet of Shar",
    "mindflayer":       "Mindflayer Colony",
    # Act 3 (apworld v0.8.0). Tab names first; regions folded into a tab (see
    # MERGED_INTO) keep a display name for zone labels and docs.
    "astral":           "Astral Plane",
    "rivington":        "Rivington",
    "wyrms_crossing":   "Wyrm's Crossing",
    "lower_city_east":  "Lower City",
    "lower_city_central": "Lower City Central",
    "lower_city_west":  "Lower City West",
    "blushing_mermaid": "Blushing Mermaid",
    "murder_tribunal":  "Murder Tribunal",
    "counting_house":   "Counting House",
    "lower_city_sewers": "Sewers & Undercity",
    "undercity_ruins":  "Undercity Ruins",
    "ancient_lair":     "Ancient Lair",
    "elfsong_basement": "Elfsong Basement",
    "house_of_hope":    "House of Hope",
    "sorcerous_sundries": "Sorcerous Sundries",
    "cazador":          "Cazador's Palace",
    "steel_watch_foundry": "Steel Watch Foundry",
    "house_of_grief":   "House of Grief",
    "iron_throne":      "Iron Throne",
    "endgame":          "Endgame",
}

# Region tab groupings by act. The outer regions_block tabbed layout uses
# these as its top-level tabs ("Prologue", "Act 1", ...), with the slugs
# of each act becoming the inner per-region tabs. Order within each list
# is the inner tab order.
#
# Act 3 (apworld v0.8.0) has 20 regions. They map onto 13 tabs, one per
# physical area: the big interiors get their own tab, as the Underdark and
# Grymforge do in Act 1, and the rest fold into the area they open off (see
# MERGED_INTO).
ACT_GROUPS: dict[str, list[str]] = {
    "Prologue": ["tutorial"],
    "Act 1": [
        "beach", "crypt", "grove", "blighted_village",
        "waukeen", "zhentarim_basement", "goblin_camp",
        "hag", "underdark", "grymforge", "monastery", "creche",
    ],
    "Act 2": [
        "east_act2", "west_act2", "last_light", "moonrise",
        "shar_gauntlet", "mindflayer",
    ],
    "Act 3": [
        "astral", "rivington", "wyrms_crossing", "lower_city_east",
        "lower_city_sewers", "elfsong_basement", "house_of_hope",
        "sorcerous_sundries", "cazador", "steel_watch_foundry",
        "house_of_grief", "iron_throne", "endgame",
    ],
}

# Tabs drawn over more than one map. The tab's own map keeps its main area at
# full size; each secondary map is a sub-tab beside it (emit_regions_layout).
# Every check stays in the parent tab's location group (same rules, same
# visibility); only its pin moves to whichever map its zone is on.
#
# MAP_SPLITS: outlying zones framed by hand in render_multi_zone_map.py; kills
# and containers both go on them.
MAP_SPLITS: dict[str, tuple[str, str]] = {
    "lower_city_east": ("lower_city_areas", "Lower City Areas"),
    # The cliffs come first on the way in, so they keep the tab's own map and
    # the monastery is the second sub-tab (render_multi_zone_map.py).
    "monastery": ("monastery_grounds", "Rosymorn Monastery Grounds"),
    # Too tall for one map at a readable scale: split north and south.
    "east_act2": ("east_act2_north", "Cursed Lands North"),
    "endgame": ("endgame_morphic_pool", "Morphic Pool"),
}
# Sub-tab titles that differ from the map's display name. The monastery's
# second sub-tab shares the area's title, so the follow-tab option's
# ActivateTab(<area>) brings it forward along with the area.
SPLIT_TAB_TITLES: dict[str, str] = {"monastery_grounds": "Rosymorn Monastery"}
# A tab whose first sub-tab shows only part of the area gets its own title.
# Checks pinned on that map then name it as their sub-tab, so follow-tab
# opens it after the area (which would otherwise bring the split map forward:
# see SPLIT_TAB_TITLES).
FIRST_SUBTAB_TITLES: dict[str, str] = {"monastery": "Mountain Pass",
                                      "east_act2": "Cursed Lands South"}
# KILL_HOST_MAPS: kills that sit outside every zone of their own tab are drawn
# on this other tab's map. They stay in their own region's location group (same
# rules, same visibility); follow-tab opens the host tab. The Gith raiders on the
# Risen Road are Rosymorn checks standing among Waukeen's Rest's Gith Patrol
# containers, so they pin there rather than on a zone of their own.
KILL_HOST_MAPS: dict[str, str] = {
    "monastery": "waukeen",
}
# INTERIOR_MAPS: the cellars, basements and sub-levels whose containers sit far
# from every zone of their own tab. tools/plan_container_zones.py frames them
# as "<tab>_interiors" in tools/container_zones.json; only container pins go on
# them, each keeping its own tab's rule.
#
# Sub-tab titles must be unique across the layout: PopTracker's ActivateTab
# switches every tab widget that has a tab of that title, so 18 tabs all named
# "Interiors" would all flip at once when follow-tab opens one of them.
INTERIORS_TITLE = "Interiors"
# Areas whose Interiors map holds no interior: its sub-tab is named for what
# it does hold. The Dank Crypt map is the crypt itself; its far island is the
# surface around the entrance.
INTERIOR_TAB_TITLES: dict[str, str] = {"crypt": "Entrance"}


def _load_interior_maps() -> dict[str, tuple[str, str]]:
    plan = Path(__file__).resolve().parent / "container_zones.json"
    if not plan.is_file():
        return {}
    out = {}
    for slug, ad in json.loads(plan.read_text(encoding="utf-8")).get("annex", {}).items():
        parents = {z["source_tab"] for z in ad["zones"]}
        parent = parents.pop() if len(parents) == 1 else None
        if slug != f"{parent}_interiors":
            # A plan from before per-tab Interiors maps; the planner itself
            # imports this module, so skip it rather than fail.
            print(f"[warn] {slug}: not a per-tab Interiors map; re-run "
                  f"tools/plan_container_zones.py", file=sys.stderr)
            continue
        out[parent] = (slug, f"{REGION_DISPLAY_NAMES[parent]} "
                             f"{INTERIOR_TAB_TITLES.get(parent, INTERIORS_TITLE)}")
    return out


INTERIOR_MAPS: dict[str, tuple[str, str]] = _load_interior_maps()
# Every secondary map, per parent tab: (map slug, display name, sub-tab title).
SUB_MAPS: dict[str, list[tuple[str, str, str]]] = {}
for _parent, (_slug, _name) in MAP_SPLITS.items():
    SUB_MAPS.setdefault(_parent, []).append((_slug, _name, SPLIT_TAB_TITLES.get(_slug, _name)))
for _parent, (_slug, _name) in INTERIOR_MAPS.items():
    SUB_MAPS.setdefault(_parent, []).append((_slug, _name, _name))
for _parent, _subs in SUB_MAPS.items():
    _group = next(v for v in ACT_GROUPS.values() if _parent in v)
    for _i, (_slug, _name, _title) in enumerate(_subs):
        _group.insert(_group.index(_parent) + 1 + _i, _slug)
        REGION_DISPLAY_NAMES[_slug] = _name
SUB_MAP_PARENT: dict[str, str] = {s: p for p, subs in SUB_MAPS.items() for s, _n, _t in subs}
SUB_MAP_TITLE: dict[str, str] = {s: t for subs in SUB_MAPS.values() for s, _n, t in subs}
# The sub-tab each map is shown on, for follow-tab: secondary maps, plus a
# tab's own map where FIRST_SUBTAB_TITLES names its sub-tab.
MAP_SUBTAB: dict[str, str] = {**SUB_MAP_TITLE, **FIRST_SUBTAB_TITLES}
# Tabs with no apworld region of their own.
MAP_ONLY_TABS: set[str] = set(SUB_MAP_PARENT)
# Interiors maps grow past 960px to fit their zones; their pins keep the
# standard multi-zone size rather than scaling up with the canvas.
PIN_SIZE_OVERRIDES: dict[str, int] = {slug: 16 for slug, _n in INTERIOR_MAPS.values()}

# apworld v0.7.0 split three Act 1 regions so the checks reachable before a
# lockout separate from the ones behind it. Geographically each child is part
# of its parent, and the parent's map already renders it as a labelled zone,
# so the pack keeps one tab per physical area and folds the child's checks
# into it. Giving each child its own tab would show the same space twice --
# once with pins and once without.
#
# The child keeps its own gating: its checks are emitted with their own
# access_rules, so pins behind a lockout still colour independently. A
# child's rule is its own region's requirements combined with the tab's,
# because the child is only reachable through the tab's area. That matters
# for Lower City, whose tab region (Lower City East) is itself gated while
# Central and West, which open off it, are not.
#
# apworld v0.7.1 applied the same split to three Act 2 areas. Each again
# matches a zone the parent map already draws: the Mason's Guild is West Act
# 2's "Town Basement", the Last Light Basement is Last Light Inn's "Meenlock
# Cave", and the rooftop (Ketheric, the Necromites, the Squire) is part of
# Moonrise Towers.
MERGED_INTO: dict[str, str] = {
    "underwell": "blighted_village",
    "inside_goblin_camp": "goblin_camp",
    "masons_guild": "west_act2",
    "last_light_basement": "last_light",
    "moonrise_rooftop": "moonrise",
    # Act 3: Lower City's three districts are one contiguous surface, and the
    # smaller interiors open off it.
    "lower_city_central": "lower_city_east",
    "lower_city_west": "lower_city_east",
    "blushing_mermaid": "lower_city_east",
    "murder_tribunal": "lower_city_east",
    "counting_house": "lower_city_east",
    # The underground cluster beneath Lower City.
    "undercity_ruins": "lower_city_sewers",
    "ancient_lair": "lower_city_sewers",
}

# Containers pinned on another tab's map than their own region's, keyed by
# location name. The apworld region still decides the rules; the pin goes on
# the map that draws the spot, and follow-tab goes there too. For a lone
# container whose region's map doesn't reach it.
CONTAINER_HOSTS: dict[str, str] = {
    # Beach region, but up the path to the grove beside the Druid Grove panel,
    # 77 units north of the beach map.
    "Beach: Buried Chest (202, 387)": "grove",
    # Grove region in the apworld, but it lies in the blighted village.
    "Emerald Grove: Backpack 8 (65, 399)": "blighted_village",
}

# Region slugs present in the apworld's location table that this pack
# deliberately does not display. Locations in these regions are dropped
# before validation, so `validate()` won't flag them as unmapped. Empty since
# Act 3 support; `endgame` was listed here while it held a single check.
EXCLUDED_REGIONS: set[str] = set()

# Overworld maps -- pre-composited from BG3 WorldMap patches and shipped
# as image assets under images/maps/. Pin-less backdrop maps that go at
# the front of each act's tab list to give the player an "where am I in
# the world" anchor before drilling into a specific region.
# Each entry is (act_name, map_slug, display_name).
ACT_OVERWORLDS: list[tuple[str, str, str]] = [
    ("Act 1", "act1_overworld", "Overview"),
    ("Act 2", "act2_overworld", "Overview"),
    # Act 3's overview is drawn from CTY_Main_A, so only regions whose kills
    # are on that level get a callout pin there.
    ("Act 3", "act3_overworld", "Overview"),
]

# Flattened in act order for data-emitting passes (locations.json, maps.json,
# autotracker section codes) that don't care about the act hierarchy. Kept
# derived rather than hand-maintained so adding a region only requires one
# edit (in ACT_GROUPS).
REGION_ORDER: list[str] = [slug for slugs in ACT_GROUPS.values() for slug in slugs]

# Cumulative Level Fragment count required to enter each region, derived from
# regions.py:98-157 by taking the minimum count over all paths into the region.
# Goal-conditional gates from regions.py are NOT encoded here -- pool-membership
# filtering in Lua handles those (Act 2 region IDs aren't in a Halsin slot's pool).
# Statsanity gates on Hag are ignored (option unsupported, treated as off).
# Which Goal stage codes (from items.json Goal progressive) allow this region
# to be visible. Tutorial + Act 1 base regions are always visible (any goal);
# omitting a region from this map means "no goal restriction".
# Apworld reference: locations.py:115-187 region inclusion by goal.
# Act 3 goals (netherbrain, act3udf) reach every Act 1 and Act 2 region, so
# they appear in every list here.
_NON_HALSIN_GOALS = ["goal_wwargaz", "goal_act1udf", "goal_myrkul", "goal_act2udf",
                     "goal_netherbrain", "goal_act3udf"]
_ACT2_PLUS_GOALS = ["goal_myrkul", "goal_act2udf", "goal_netherbrain", "goal_act3udf"]
_ACT3_GOALS = ["goal_netherbrain", "goal_act3udf"]

REGION_GOAL_VISIBILITY: dict[str, list[str]] = {
    # Act 1 underdark/mountain cluster: visible for goals other than Halsin.
    "underdark":     _NON_HALSIN_GOALS,
    "grymforge":     _NON_HALSIN_GOALS,
    "monastery":     _NON_HALSIN_GOALS,
    "creche":        _NON_HALSIN_GOALS,
    # Act 2: visible only for Act 2-tier goals and later.
    "east_act2":     _ACT2_PLUS_GOALS,
    "west_act2":     _ACT2_PLUS_GOALS,
    "last_light":    _ACT2_PLUS_GOALS,
    "moonrise":      _ACT2_PLUS_GOALS,
    "shar_gauntlet": _ACT2_PLUS_GOALS,
    "mindflayer":    _ACT2_PLUS_GOALS,
    # underwell / inside_goblin_camp / zhentarim_basement are reached by
    # entrances outside the goal conditionals in regions.py, so they carry no
    # goal restriction -- same as their parent regions.
    # Act 3: only the netherbrain / act3udf goals reach it.
    **{slug: _ACT3_GOALS for slug in (
        "astral", "rivington", "wyrms_crossing", "lower_city_east",
        "lower_city_sewers", "elfsong_basement", "house_of_hope",
        "sorcerous_sundries", "cazador", "steel_watch_foundry",
        "house_of_grief", "iron_throne", "endgame")},
}

REGION_ACCESS_GATE: dict[str, int] = {
    "tutorial":          0,
    "beach":             1,
    "crypt":             1,
    "grove":             3,
    "blighted_village":  3,
    # apworld v0.8.0 raised Blighted Village -> Underwell from 3 to 6.
    "underwell":         6,
    "waukeen":           6,
    "zhentarim_basement": 6,
    "goblin_camp":       8,
    "inside_goblin_camp": 8,
    "hag":              10,
    "underdark":        10,
    "grymforge":        14,
    "monastery":        18,
    "creche":           18,
    "east_act2":        22,
    "west_act2":        26,
    "masons_guild":     26,
    "last_light":       26,
    "last_light_basement": 26,
    "moonrise":         26,
    # Reached from the Gauntlet of Shar; the edge has no level of its own,
    # so it inherits the Gauntlet's cumulative threshold.
    "moonrise_rooftop": 26,
    "shar_gauntlet":    26,
    "mindflayer":       30,
    # Act 3. Mindflayer Colony -> Astral Plane needs 34 and Wyrm's Crossing ->
    # Lower City East needs 38; no other Act 3 edge has a level of its own, so
    # everything past Lower City inherits 38.
    "astral":           34,
    "rivington":        34,
    "wyrms_crossing":   34,
    **{slug: 38 for slug in (
        "lower_city_east", "lower_city_central", "lower_city_west",
        "blushing_mermaid", "murder_tribunal", "counting_house",
        "lower_city_sewers", "undercity_ruins", "ancient_lair",
        "elfsong_basement", "house_of_hope", "sorcerous_sundries", "cazador",
        "steel_watch_foundry", "house_of_grief", "iron_throne", "endgame")},
}

# Per-region gate items required when the slot has BlockEntrances enabled
# (apworld v0.6.0+, regions.py _connect block_items kwarg). Each list is
# AND'd: a region's pins gate green only when the player has received every
# listed gate item plus the level-fragment threshold above. Values are
# tracker item codes (matching items.json), with one count-bearing entry
# `gate_progressive_moonlight_towers:N` for the Moonlight Towers progressive.
# apworld v0.7.1 cut that item from 5 copies to 3, one per gate: 1 opens
# Moonrise Towers, 2 the rooftop, 3 the Mindflayer Colony. (It was 4 and 5
# for Moonrise and the colony before, with no rooftop gate.)
#
# `gate_blighted_village_well` is only in the pool on Rescue-Halsin slots;
# `gate_underdark` is the equivalent gate for non-Halsin slots. The Lua
# autotracker auto-enables whichever one isn't in the slot's pool so the
# Blighted Village access_rule passes regardless of goal.
#
# When BlockEntrances is OFF, all gate items are auto-enabled on connect so
# these access_rules pass trivially -- the level-fragment threshold is the
# only effective constraint.
# apworld v0.7.0 moved three Act 1 gates off their parent region and onto a
# new child region, so the checks reachable before the lockout separate from
# the ones behind it. The parent is now ungated and the gate sits on the
# child: Blighted Village -> Underwell, Goblin Camp -> Inside Goblin Camp,
# Waukeen -> Zhentarim Basement. apworld v0.7.1 did the same in Act 2:
# West Act 2 -> Mason's Guild, Last Light Inn -> Last Light Basement, and a
# new Moonrise Rooftop between the Gauntlet of Shar and the colony.
REGION_BLOCK_ITEMS: dict[str, list[str]] = {
    "beach":            ["gate_nautiloid_control_panel"],
    "crypt":            ["gate_withers_crypt"],
    # blighted_village / goblin_camp / waukeen are ungated as of v0.7.0.
    "underwell":        ["gate_blighted_village_well", "gate_underdark"],
    "inside_goblin_camp": ["gate_goblin_camp"],
    "zhentarim_basement": ["gate_zhentarim_basement"],
    "hag":              ["gate_hags_fireplace"],
    "underdark":        ["gate_underdark"],
    "grymforge":        ["gate_grymforge"],
    "monastery":        ["gate_goblin_camp", "gate_mountain_pass"],
    "creche":           ["gate_creche"],
    "east_act2":        ["gate_act2"],
    # west_act2 / last_light are ungated as of v0.7.1.
    "masons_guild":     ["gate_reithwins_masons_guild"],
    "last_light_basement": ["gate_last_light_basement"],
    "moonrise":         ["gate_progressive_moonlight_towers:1"],
    "shar_gauntlet":    ["gate_underdark", "gate_grymforge", "gate_shar_trials"],
    "moonrise_rooftop": ["gate_progressive_moonlight_towers:2"],
    "mindflayer":       ["gate_progressive_moonlight_towers:3"],
    # Act 3 (apworld v0.8.0). Rivington, Wyrm's Crossing, Lower City Central
    # and West, and the Iron Throne are ungated: their block_items are still
    # commented out upstream.
    "astral":           ["gate_act3"],
    "lower_city_east":  ["gate_lower_city_east"],
    "lower_city_sewers": ["gate_lower_city_sewers"],
    "elfsong_basement": ["gate_elfsong_basement"],
    "sorcerous_sundries": ["gate_sorcerous_sundries"],
    "house_of_hope":    ["gate_house_of_hope"],
    "murder_tribunal":  ["gate_murder_tribunal"],
    "blushing_mermaid": ["gate_blushing_mermaid"],
    "cazador":          ["gate_cazadors_palace"],
    "counting_house":   ["gate_counting_house"],
    "steel_watch_foundry": ["gate_steel_watch_foundry"],
    "house_of_grief":   ["gate_house_of_grief"],
    # The only two-gate edge in Act 3: Sewers -> Undercity Ruins also needs
    # the Murder Tribunal.
    "undercity_ruins":  ["gate_murder_tribunal", "gate_undercity_ruins"],
    "ancient_lair":     ["gate_ancient_lair"],
    "endgame":          ["gate_endgame"],
}

# Hand-curated item ID -> tracker code mapping for toggle-type items.
# Consumables (Level Fragment, stat boosts, equipment, filler, traps) are resolved
# at handler time via integer-range logic in autotracking.lua; only toggles need
# explicit entries here.
AP_ITEM_TOGGLE_IDS: dict[int, str] = {
    2: "boots_of_speed",
    3: "shadow_lantern",
    4: "spear_of_night",
    # Region-locking gate items (apworld v0.6.0+, items.py:69-83). Only land
    # in the slot's pool when the BlockEntrances option is on; the Lua
    # autotracker auto-enables the ones outside the slot's goal-pool so
    # access_rules still pass on non-block-entrances slots.
    100: "gate_nautiloid_control_panel",
    101: "gate_withers_crypt",
    102: "gate_blighted_village_well",
    103: "gate_goblin_camp",
    104: "gate_underdark",
    105: "gate_hags_fireplace",
    106: "gate_zhentarim_basement",
    107: "gate_grymforge",
    108: "gate_mountain_pass",
    109: "gate_creche",
    110: "gate_act2",
    111: "gate_last_light_basement",
    112: "gate_reithwins_masons_guild",
    113: "gate_shar_trials",
    # 114 ("Progressive Moonlight Towers") is a consumable counter (max 5)
    # handled by integer-range logic in autotracking.lua, not this toggle map.
    # 115 ("Act 3", apworld v0.7.0) gates Mindflayer Colony -> Astral Plane.
    115: "gate_act3",
    # 116-129: Act 3 region gates (apworld v0.8.0).
    116: "gate_lower_city_east",
    117: "gate_lower_city_sewers",
    118: "gate_elfsong_basement",
    119: "gate_sorcerous_sundries",
    120: "gate_house_of_hope",
    121: "gate_murder_tribunal",
    122: "gate_blushing_mermaid",
    123: "gate_cazadors_palace",
    124: "gate_counting_house",
    125: "gate_steel_watch_foundry",
    126: "gate_house_of_grief",
    127: "gate_undercity_ruins",
    128: "gate_ancient_lair",
    129: "gate_endgame",
}

# Regions that belong to Act 1 vs Act 2 for the UDF goal-progress block.
# Apworld semantics: Act 1 UDF requires only the Act 1 fights; Act 2 UDF
# requires all 16 fights (Act 1 + Act 2).
ACT1_REGIONS: set[str] = {
    "tutorial", "beach", "crypt", "grove", "blighted_village", "goblin_camp",
    "waukeen", "zhentarim_basement", "hag", "underdark", "grymforge", "monastery", "creche",
}
ACT2_REGIONS: set[str] = {
    "east_act2", "west_act2", "last_light", "moonrise", "shar_gauntlet", "mindflayer",
}
ACT3_REGIONS: set[str] = set(ACT_GROUPS["Act 3"])

# Map dimensions for the per-region placeholder PNGs. Fixed across regions so
# kill pins projected from BG3 world coordinates (via tools/npc_pins.json) and
# quest pins on the fallback grid share a consistent canvas.
MAP_WIDTH = 480
MAP_HEIGHT = 320
LABEL_HEIGHT = 28       # px reserved at the top for the region name
PADDING = 16            # px border around grid pins
PIN_SLOT = 28           # px per pin in the fallback grid

# Quest pins (id < 10000) lack BG3 character UUIDs so they can't be projected;
# they pack into a strip across the bottom of the map ("quest panel" area).
# Kill pins (id >= 10000) with a projection take precedence; un-projected
# kills fall back to a grid in the top-left corner.
QUEST_GRID_COLS = 8
QUEST_PANEL_HEIGHT_FRAC = 0.20   # bottom 20% of the map is the quest panel

# Per-map pixel dimensions, used ONLY to draw a placeholder for a region that
# has no rendered map yet. Once images/maps/<slug>.png exists, map_dims_for()
# reads its real size instead, so a rendered map can never disagree with
# where its quest pins and pin sizes are computed. (Act 3's maps once did: 13
# tabs rendered at 960x640 were laid out as 480x320, which put every quest
# pin outside the quest gutter.)
MAP_DIMS_OVERRIDES: dict[str, tuple[int, int]] = {
    "tutorial": (960, 640),
    "goblin_camp": (960, 640),
    "blighted_village": (960, 640),
    "grymforge": (960, 640),
    "monastery": (960, 640),
    "creche": (960, 640),
    # Act 2 regions all use the 960x640 multi-zone canvas, even the
    # single-zone ones, for visual consistency across the act.
    "last_light": (960, 640),
    "east_act2": (960, 640),
    "mindflayer": (960, 640),
    "shar_gauntlet": (960, 640),
    "moonrise": (960, 640),
    "west_act2": (960, 640),
    # apworld v0.7.0 Act 1 splits. waukeen moved onto the multi-zone canvas
    # when it gained the Zhentarim Hideout inset -- it was 480x320 before,
    # so this entry is load-bearing for pin placement, not cosmetic.
    "waukeen": (960, 640),
}

PACK_ROOT = Path(__file__).resolve().parent.parent


def map_dims_for(slug: str) -> tuple[int, int]:
    """Pixel size of a region's map: the rendered PNG's own size if it exists,
    otherwise the placeholder size it will be drawn at."""
    png = PACK_ROOT / "images" / "maps" / f"{slug}.png"
    if png.is_file():
        with Image.open(png) as im:
            return im.size
    return MAP_DIMS_OVERRIDES.get(slug, (MAP_WIDTH, MAP_HEIGHT))


def map_size_for(slug: str) -> int:
    """Pin size for a region map, scaled with its width so pins look the same
    on screen at any resolution: 8 at the 480px default, 16 at 960px."""
    if slug in PIN_SIZE_OVERRIDES:
        return PIN_SIZE_OVERRIDES[slug]
    return max(8, int(round(8 * map_dims_for(slug)[0] / MAP_WIDTH)))

# Distinct-ish background colors per region. Cycled deterministically through
# REGION_ORDER so neighboring tabs look different. Tones lean dark so white text
# is readable.
REGION_PALETTE: list[tuple[int, int, int]] = [
    (58,  42,  32),   # tutorial      - dark brown
    (40,  62,  78),   # beach         - dusk blue
    (45,  34,  52),   # crypt         - violet
    (44,  72,  46),   # grove         - moss
    (84,  64,  44),   # blighted_v    - warm tan
    (72,  44,  40),   # goblin_camp   - dried blood
    (60,  58,  44),   # waukeen       - olive
    (52,  64,  72),   # hag           - swamp slate
    (32,  44,  56),   # underdark     - deep navy
    (56,  48,  44),   # grymforge     - forge stone
    (66,  62,  56),   # monastery     - sandstone
    (44,  56,  68),   # creche        - cool steel
    (38,  48,  44),   # east_act2     - shadow green
    (44,  38,  48),   # west_act2     - shadow purple
    (60,  56,  72),   # last_light    - lantern violet
    (54,  44,  60),   # moonrise      - bruised purple
    (40,  42,  52),   # shar_gauntlet - night
    (62,  46,  56),   # mindflayer    - eldritch mauve
]


def parse_location_name_id_region(apworld_path: Path) -> list[tuple[str, int, str]]:
    """AST-parse LOCATION_NAME_ID_REGION from locationids.py. Returns list of (name, id, slug).

    Rows are indexed positionally, so the 4th field added in apworld v0.7.0
    (the CharactersInLogic tag list) is read past harmlessly.

    Containersanity locations are not in this table -- the apworld keeps them
    in containers.py / container_locations.py and merges them at runtime in
    locations.py, so they are excluded here for free.

    Returns every row, including EXCLUDED_REGIONS ones. Those are filtered at
    the region-emission stage instead, so a location in an undisplayed region
    can still back a goal-progress item -- "Endgame: Kill the Netherbrain" is
    the Netherbrain user-defined fight, which needs to resolve here even
    though the `endgame` region gets no tab or map.
    """
    src = (apworld_path / "locationids.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name) and tgt.id == "LOCATION_NAME_ID_REGION":
                    raw = ast.literal_eval(node.value)
                    return [(entry[0], int(entry[1]),
                             MERGED_INTO.get(entry[2], entry[2]))
                            for entry in raw]
    raise RuntimeError("LOCATION_NAME_ID_REGION not found in locationids.py")


def merged_origin_by_id(apworld_path: Path) -> dict[int, str]:
    """AP location id -> the MERGED_INTO child slug it came from.

    parse_location_name_id_region rewrites merged children to their parent so
    everything downstream (tabs, zone routing, pin projection) treats them as
    the parent, exactly as it did before the apworld split them out. This
    keeps the original slug for the one thing that must NOT be inherited:
    the child's own access_rules.
    """
    src = (apworld_path / "locationids.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name) and tgt.id == "LOCATION_NAME_ID_REGION":
                    return {int(e[1]): e[2] for e in ast.literal_eval(node.value)
                            if e[2] in MERGED_INTO}
    raise RuntimeError("LOCATION_NAME_ID_REGION not found in locationids.py")


def _rule_terms(slug: str) -> tuple[int, list[str]]:
    """(level-fragment threshold, gate item codes) for a region slug."""
    return REGION_ACCESS_GATE.get(slug, 0), list(REGION_BLOCK_ITEMS.get(slug, []))


def _join_rule(level: int, gates: list[str]) -> str | None:
    """AND-join a level threshold and gate codes into one access_rule.

    A counted code ("code:N") appearing more than once keeps only its
    highest count, since the stricter one subsumes the rest -- e.g.
    Moonrise Towers' Moonlight Towers x1 folded together with the rooftop's
    x2 yields just x2.
    """
    parts: list[str] = []
    if level > 0:
        parts.append(f"level_fragment:{level}")
    best: dict[str, int] = {}
    order: list[str] = []
    for g in gates:
        code, _, n = g.partition(":")
        count = int(n) if n else 0
        if code not in best:
            order.append(code)
            best[code] = count
        else:
            best[code] = max(best[code], count)
    for code in order:
        parts.append(f"{code}:{best[code]}" if best[code] else code)
    return ",".join(parts) if parts else None


def access_rule_for(slug: str, *, also: tuple[str, ...] = ()) -> str | None:
    """The AND-joined access_rule string for a region slug, or None.

    `also` names further region slugs whose requirements must ALSO hold --
    the apworld's LOCATION_EXTRA_REGIONS layers a second reachable-region
    check onto individual locations. Level thresholds combine by taking the
    max (the stricter one subsumes the other); gate items union.
    """
    level, gates = _rule_terms(slug)
    for extra in also:
        e_level, e_gates = _rule_terms(extra)
        level = max(level, e_level)
        gates.extend(e_gates)
    return _join_rule(level, gates)


# apworld Region() name -> pack slug, for LOCATION_EXTRA_REGIONS lookups.
APWORLD_REGION_TO_SLUG: dict[str, str] = {
    "Creche": "creche",
    "Counting House": "counting_house",
    "Monastery": "monastery",
    "Underdark": "underdark",
    "Grymforge": "grymforge",
    "Goblin Camp": "goblin_camp",
}


def parse_location_extra_regions(apworld_path: Path) -> dict[str, tuple[str, ...]]:
    """AST-parse LOCATION_EXTRA_REGIONS: AP location name -> extra pack slugs.

    apworld v0.7.0 added this to layer a second required region onto
    individual checks (rules.py set_all_location_rules). Currently the five
    Reithwin gith-patrol kills, which also need the Creche reachable.
    """
    src = (apworld_path / "locationids.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        target = None
        if isinstance(node, ast.Assign):
            target, value = getattr(node.targets[0], "id", None), node.value
        elif isinstance(node, ast.AnnAssign):
            target, value = getattr(node.target, "id", None), node.value
        if target != "LOCATION_EXTRA_REGIONS":
            continue
        out: dict[str, tuple[str, ...]] = {}
        for name, regions in ast.literal_eval(value).items():
            slugs = []
            for r in regions:
                slug = APWORLD_REGION_TO_SLUG.get(r)
                if slug is None:
                    raise RuntimeError(
                        f"LOCATION_EXTRA_REGIONS names region {r!r} with no "
                        f"entry in APWORLD_REGION_TO_SLUG")
                slugs.append(slug)
            out[name] = tuple(slugs)
        return out
    return {}


def parse_equipment_act_gates(apworld_path: Path) -> dict[int, int]:
    """AST-parse the EQUIPMENT list from equipment.py and return AP item id -> act-gate tier.

    The apworld assigns AP IDs to equipment via items.py:70 as
    `index + 1000` over the EQUIPMENT list, so AP id 1000 = EQUIPMENT[0],
    1001 = EQUIPMENT[1], and so on. Each EQUIPMENT entry is
    [name, uuid, act_gate]; the act-gate tier (0..3) maps to the apworld's
    filter-level convention documented in items.py:36
    (0 = pre-Halsin, 1 = Act 1, 2 = Act 2, 3 = Act 3).
    """
    src = (apworld_path / "equipment.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name) and tgt.id == "EQUIPMENT":
                    raw = ast.literal_eval(node.value)
                    return {1000 + idx: int(entry[2]) for idx, entry in enumerate(raw)}
    raise RuntimeError("EQUIPMENT not found in equipment.py")


def parse_user_defined_fights(apworld_path: Path) -> list[str]:
    """AST-parse UserDefinedFights.valid_keys from options.py.
    Returns the ordered list of fight names."""
    src = (apworld_path / "options.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == "UserDefinedFights":
            for stmt in node.body:
                if isinstance(stmt, ast.Assign):
                    for tgt in stmt.targets:
                        if isinstance(tgt, ast.Name) and tgt.id == "valid_keys":
                            return list(ast.literal_eval(stmt.value))
    raise RuntimeError("UserDefinedFights.valid_keys not found in options.py")


def parse_bossmap(apworld_path: Path) -> dict[str, str] | None:
    """AST-parse `bossmap` from bg3_client.py: UDF fight key -> AP location name.

    This is the client's own record of which check each user-defined fight
    is, so it is authoritative. Returns None for apworlds that predate it.
    """
    path = apworld_path / "bg3_client.py"
    if not path.exists():
        return None
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Assign):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name) and tgt.id == "bossmap":
                    return ast.literal_eval(node.value)
    return None


def resolve_udf_to_locations(
    fights: list[str],
    locations: list[tuple[str, int, str]],
    bossmap: dict[str, str] | None = None,
) -> list[tuple[str, str, int, str]]:
    """Match each UDF fight name to its AP kill-location entry.

    Returns list of (fight_name, ap_location_name, ap_location_id, region_slug),
    in the same order as `fights`.

    With `bossmap` (the apworld client's fight -> location table), each fight
    resolves to the exact location it names. A fight missing from bossmap, or
    a bossmap location missing from the table, is a hard error, so the
    apworld and the tracker can't silently drift apart.

    Without it, falls back to matching by name: a kill-range location (id >=
    10000) whose name ends with the fight name after "Kill " (e.g. "Village:
    Kill Well Spider Queen" for "Spider Queen"), exactly one match required.
    That stopped being unambiguous in apworld v0.8.0, which added a second
    Spectator in the Endgame High Hall.
    """
    if bossmap is not None:
        by_name = {name: (lid, slug) for name, lid, slug in locations}
        resolved_exact: list[tuple[str, str, int, str]] = []
        for fight in fights:
            if fight not in bossmap:
                raise RuntimeError(f"UDF fight {fight!r}: not in the apworld client's bossmap")
            name = bossmap[fight]
            if name not in by_name:
                raise RuntimeError(f"UDF fight {fight!r}: bossmap location {name!r} not in the location table")
            lid, slug = by_name[name]
            resolved_exact.append((fight, name, lid, slug))
        return resolved_exact
    resolved: list[tuple[str, str, int, str]] = []
    for fight in fights:
        pattern = re.compile(
            r":\s*(?:Kill|Defeat)\s+(?:.* )?" + re.escape(fight) + r"\s*$"
        )
        matches = [
            (name, lid, slug)
            for name, lid, slug in locations
            if lid >= 10000 and pattern.search(name)
        ]
        if len(matches) == 0:
            raise RuntimeError(f"UDF fight {fight!r}: no matching AP kill location")
        if len(matches) > 1:
            raise RuntimeError(
                f"UDF fight {fight!r}: ambiguous matches "
                + ", ".join(f"{n!r} (id={i})" for n, i, _ in matches)
            )
        name, lid, slug = matches[0]
        resolved.append((fight, name, lid, slug))
    return resolved


def validate(locations: list[tuple[str, int, str]]) -> list[str]:
    """Returns a list of error strings. Empty list = OK.

    Note: name collisions within a region are NOT errors — the apworld legitimately
    has duplicate names (e.g. a boss kill that is both a quest-step check <10000 and
    a kill check >=10000). The generator disambiguates them via #2/#3 suffixes when
    emitting section codes.
    """
    errors: list[str] = []
    seen_ids: dict[int, str] = {}

    for name, lid, slug in locations:
        if not name:
            errors.append(f"empty location name for id {lid}")
        if slug not in REGION_DISPLAY_NAMES and slug not in EXCLUDED_REGIONS:
            errors.append(f"unmapped region slug {slug!r} (location {name!r} id={lid}). "
                          f"Add to REGION_DISPLAY_NAMES or update REGION_ORDER.")
        if lid in seen_ids:
            errors.append(f"duplicate ID {lid}: {seen_ids[lid]!r} vs {name!r}")
        seen_ids[lid] = name
        if lid <= 0:
            errors.append(f"non-positive ID {lid} for {name!r}")

    # Every region we order must have data (else the empty tab is confusing).
    by_region: dict[str, int] = {}
    for _, _, slug in locations:
        by_region[slug] = by_region.get(slug, 0) + 1
    for slug in REGION_ORDER:
        if slug not in by_region:
            if slug not in MAP_ONLY_TABS:
                errors.append(f"region {slug!r} is in REGION_ORDER but has no locations")
    # Slugs that exist in the data but aren't in REGION_ORDER are warnings, not errors.
    for slug in by_region:
        if slug not in REGION_ORDER and slug not in EXCLUDED_REGIONS:
            errors.append(f"region {slug!r} has data but isn't in REGION_ORDER (would not display)")
    return errors


def group_by_region(locations: list[tuple[str, int, str]]) -> dict[str, list[tuple[str, int]]]:
    """Group locations by region slug, preserving input order. Disambiguates
    duplicate names within a region by appending ' #2'/'#3'/... to repeats."""
    by_region: dict[str, list[tuple[str, int]]] = {slug: [] for slug in REGION_ORDER}
    seen_per_region: dict[str, dict[str, int]] = {}
    for name, lid, slug in locations:
        counts = seen_per_region.setdefault(slug, {})
        counts[name] = counts.get(name, 0) + 1
        display = name if counts[name] == 1 else f"{name} #{counts[name]}"
        by_region.setdefault(slug, []).append((display, lid))
    return by_region


def grid_pin_position(idx: int) -> tuple[int, int]:
    """Top-left grid coord for an un-projected kill fallback."""
    col = idx % QUEST_GRID_COLS
    row = idx // QUEST_GRID_COLS
    x = PADDING + col * PIN_SLOT + PIN_SLOT // 2
    y = PADDING + LABEL_HEIGHT + row * PIN_SLOT + PIN_SLOT // 2
    return (x, y)


def quest_grid_pin_position(idx: int, map_dims: tuple[int, int],
                            location_size: int) -> tuple[int, int]:
    """Pin coord for a quest, placed in the bottom strip ("quest panel") of
    the map. Slot size = 2 * location_size so pins sit just-not-touching;
    grid is sized to fit a few rows max within QUEST_PANEL_HEIGHT_FRAC of
    the canvas height (we don't auto-grow the panel per region so densest
    region's worth of pins is the budget every region gets).

    Pins flow row-major across the panel. Wider maps get more columns
    automatically; pin density looks consistent across resolutions because
    slot scales with the pin size.
    """
    w, h = map_dims
    panel_h = int(round(h * QUEST_PANEL_HEIGHT_FRAC))
    panel_top = h - panel_h
    slot = max(12, location_size * 2)
    pad = max(6, slot // 2)
    cols = max(4, (w - 2 * pad) // slot)
    col = idx % cols
    row = idx // cols
    x = pad + col * slot + slot // 2
    y = panel_top + pad // 2 + row * slot + slot // 2
    return (x, y)


_KILL_RE = re.compile(
    r"^Kill-(.+?)_([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$"
)


def parse_kill_uuid_to_apname(apworld_path: Path) -> dict[str, str]:
    """AST-parse apworld bg3_locations.py: returns {char_uuid: ap_location_name}
    for every Kill-* entry. Accepts both the standard Kill-S_<level>_<creature>_<uuid>
    pattern and the Thaniel-style Kill-UNI_TWN_<...>_<uuid> shape."""
    src = (apworld_path / "bg3_locations.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    out: dict[str, str] = {}
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Assign) and isinstance(node.value, ast.List)):
            continue
        for elt in node.value.elts:
            if not (isinstance(elt, ast.List) and len(elt.elts) >= 2):
                continue
            try:
                row = ast.literal_eval(elt)
            except Exception:
                continue
            if not (isinstance(row[0], str) and _KILL_RE.match(row[0])):
                continue
            uid = _KILL_RE.match(row[0]).group(2)
            rv = row[1]
            if isinstance(rv, list):
                if not rv:
                    continue
                name = rv[0]
            else:
                name = rv
            out.setdefault(uid, str(name))
    return out


def compute_pin_outputs(pack_root: Path, apworld_path: Path
                        ) -> tuple[dict[str, dict[str, dict]],
                                   dict[str, dict]]:
    """Build (npc_pins, overworld_pins) from projections.json + pin_overrides.json
    + bg3_npc_data.json + the apworld's bg3_locations.py + locationids.py.

    npc_pins matches the legacy `{slug: {ap_name: {x, y, level}}}` shape that
    emit_locations_json expects. overworld_pins matches the legacy
    `{overworld_slug: {map_dims, world_bbox, regions: {slug: {x, y, ...}}}}`
    shape. Both are derived; running the renderers refreshes the projections
    and per-uuid override files but pins are always re-computed here.
    """
    import project as P  # local import: tools/project.py
    npc_pins: dict[str, dict[str, dict]] = {}
    overworld_pins: dict[str, dict] = {}

    proj = P.load_projections(pack_root)
    if not proj["regions"] and not proj["overworlds"]:
        return npc_pins, overworld_pins  # nothing rendered yet

    overrides = P.load_overrides(pack_root)
    cache_path = pack_root / "tools" / "bg3_npc_data.json"
    if not cache_path.exists():
        print(f"[warn] {cache_path.name} missing; skipping pin computation")
        return npc_pins, overworld_pins
    cache = json.loads(cache_path.read_text(encoding="utf-8"))
    P.apply_overrides_to_cache(cache, overrides, verbose=False)

    uuid_to_ap = parse_kill_uuid_to_apname(apworld_path)
    ap_to_region = {ap: slug for ap, _lid, slug in
                    parse_location_name_id_region(apworld_path)}

    # --- npc_pins: per-AP-location pin coords -----------------------------
    chars_by_region: dict[str, dict[str, dict]] = {}
    for uuid, char in cache.get("characters", {}).items():
        ap_name = uuid_to_ap.get(uuid)
        if not ap_name:
            continue
        slug = ap_to_region.get(ap_name)
        if not slug:
            continue
        chars_by_region.setdefault(slug, {})[ap_name] = char

    for slug, region_proj in proj["regions"].items():
        chars = chars_by_region.get(slug)
        if not chars:
            continue
        # Match the legacy renderer's per-canvas declutter ratio:
        # min_dist = max(12, round(canvas_w / 480 * 12 * 1.2)). Yields 12 at
        # the default 480px single-zone canvas and 29 at the 960px multi-zone
        # canvas, so adjacent pin circles (location_size 8 / 16 respectively)
        # share at most a 1-px visual gap.
        cw = region_proj.get("canvas", [MAP_WIDTH, MAP_HEIGHT])[0]
        declutter_min = max(12, int(round(cw / MAP_WIDTH * 12 * 1.2)))
        pins = P.compute_region_pins(slug, region_proj, chars,
                                     overrides=overrides,
                                     declutter_min_dist=declutter_min)
        split = MAP_SPLITS.get(slug)
        if split and split[0] in proj["regions"]:
            rest = {n: c for n, c in chars.items() if n not in pins}
            for n, pin in P.compute_region_pins(split[0], proj["regions"][split[0]], rest,
                                                overrides=overrides,
                                                declutter_min_dist=declutter_min).items():
                pins[n] = {**pin, "map": split[0]}
        host = KILL_HOST_MAPS.get(slug)
        if host and host in proj["regions"]:
            rest = {n: c for n, c in chars.items() if n not in pins}
            for n, pin in P.compute_region_pins(host, proj["regions"][host], rest,
                                                overrides=overrides,
                                                declutter_min_dist=declutter_min).items():
                pins[n] = {**pin, "map": host}
        if pins:
            npc_pins[slug] = pins

    # --- overworld_pins: per-region centroid pins on each overworld -------
    centroid_filters = overrides.get("overworld_centroid_filters") or {}
    overworld_overrides_all = overrides.get("overworld_pin_overrides") or {}

    for ov_slug, ov_proj in proj["overworlds"].items():
        ov_level = ov_proj["level"]
        cw, ch = ov_proj["canvas"]
        ov_overrides = overworld_overrides_all.get(ov_slug, {})

        # Collect per-region chars on this overworld's level.
        region_chars_xz: dict[str, list[tuple[float, float, str | None]]] = {}
        for uuid, char in cache.get("characters", {}).items():
            if char.get("level") != ov_level or not char.get("position"):
                continue
            ap_name = uuid_to_ap.get(uuid)
            if not ap_name:
                continue
            slug = ap_to_region.get(ap_name)
            if not slug:
                continue
            region_chars_xz.setdefault(slug, []).append(
                (char["position"][0], char["position"][2], char.get("building"))
            )
        # Seed regions named in overrides so override-only callouts surface.
        for slug in ov_overrides:
            region_chars_xz.setdefault(slug, [])

        regions_out: dict[str, dict] = {}
        for slug, char_tuples in region_chars_xz.items():
            # Per-region centroid filter (multi-zone primary-zone restriction).
            filt = centroid_filters.get(slug) or {}
            filtered = char_tuples
            if filt.get("buildings"):
                filtered = [t for t in filtered
                            if P.matches_building(t[2], filt["buildings"])]
            if filt.get("world_bbox"):
                fx0, fz0, fx1, fz1 = filt["world_bbox"]
                filtered = [t for t in filtered
                            if fx0 <= t[0] <= fx1 and fz0 <= t[1] <= fz1]
            if filt and not filtered:
                # Filter eliminated everything; fall back to all chars so the
                # pin still appears (matches legacy build_overworld behavior).
                filtered = char_tuples

            ovr_entry = ov_overrides.get(slug)
            if ovr_entry is not None:
                cx_px, cy_px = ovr_entry["position"]
                offscreen = False
                source = "override"
                count = len(filtered)
            elif filtered:
                avg_x = sum(t[0] for t in filtered) / len(filtered)
                avg_z = sum(t[1] for t in filtered) / len(filtered)
                cx_px, cy_px, offscreen = P.project_overworld_world(
                    ov_proj, avg_x, avg_z,
                )
                source = "filtered" if filt else "centroid"
                count = len(filtered)
            else:
                continue  # no chars and no override
            regions_out[slug] = {
                "x": int(cx_px), "y": int(cy_px),
                "offscreen": bool(offscreen),
                "count": int(count),
                "source": source,
            }

        overworld_pins[ov_slug] = {
            "map_dims": [int(cw), int(ch)],
            "world_bbox": list(ov_proj["world_bbox"]),
            "regions": regions_out,
        }

    return npc_pins, overworld_pins


# Reverse-map ACT_OVERWORLDS so we can look up "act1_overworld" for a given
# region without iterating. {region_slug: overworld_slug}.
def _act_overworld_for_region() -> dict[str, str]:
    out = {}
    for act_name, slugs in ACT_GROUPS.items():
        ov = next((o for a, o, _ in ACT_OVERWORLDS if a == act_name), None)
        if ov:
            for s in slugs:
                out[s] = ov
    return out


def render_map_png(slug: str, color: tuple[int, int, int], out: Path,
                   force: bool = False) -> None:
    """Write a placeholder PNG: solid colored background with the region name
    in the top label band and a darker quest-panel strip at the bottom so
    the quest pins have a visible separator. Pins are rendered by PopTracker
    itself from map_locations -- this image is just the backdrop.

    Leaves existing PNGs alone by default (composited textures shouldn't be
    overwritten on regen). Pass force=True to redraw all placeholders.
    """
    if out.is_file() and not force:
        return
    w, h = MAP_DIMS_OVERRIDES.get(slug, (MAP_WIDTH, MAP_HEIGHT))
    img = Image.new("RGBA", (w, h), color + (255,))
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("arial.ttf", 16)
        font_panel = ImageFont.truetype("arial.ttf", 14)
    except OSError:
        font = ImageFont.load_default()
        font_panel = font
    # Region name in the top label band.
    label = REGION_DISPLAY_NAMES[slug]
    bbox = draw.textbbox((0, 0), label, font=font)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]
    draw.text(((w - tw) // 2, (LABEL_HEIGHT - th) // 2), label,
              fill=(255, 255, 255, 255), font=font)
    # Quest panel: darker strip across the bottom with a "Quests" caption.
    panel_h = int(round(h * QUEST_PANEL_HEIGHT_FRAC))
    panel_top = h - panel_h
    panel_color = tuple(max(0, c - 30) for c in color) + (255,)
    draw.rectangle((0, panel_top, w - 1, h - 1), fill=panel_color)
    draw.line((0, panel_top, w - 1, panel_top),
              fill=(255, 255, 255, 200), width=1)
    draw.text((6, panel_top + 4), "Quests",
              fill=(255, 255, 255, 220), font=font_panel)
    img.save(out)


def sanitize_for_code_path(name: str) -> str:
    """PopTracker uses '/' as the separator in section codes (@location/section).
    Replace any literal '/' in AP location names with ' - ' so the code path
    stays unambiguous. Other characters are fine."""
    return name.replace("/", " - ")


def _container_rule(logic: str, tab: str, shown_on: str) -> str | None:
    """A container's own rule: its logic region's terms plus its own tab's,
    exactly like a folded check. None when the pin's tab already says it all
    (logic region == tab, and the pin is on that tab rather than an Interiors
    tab, which carries no rule of its own)."""
    if logic == tab and shown_on == tab:
        return None
    return access_rule_for(logic, also=(tab,))


def _container_children(slug, display, rows, used_xy, quest_slots, out, kill_xy=None):
    import container_pins as CP  # local import: tools/container_pins.py
    import project as P
    proj = P.load_projections(PACK_ROOT)
    extra = {}
    for sub, _name, _title in SUB_MAPS.get(slug, []):
        extra.setdefault(slug, []).extend(
            {**z, "_map": sub} for z in proj["regions"].get(sub, {}).get("zones", []))
    kids, id_map, stats = CP.build_container_children(
        {slug: rows}, proj, map_dims_for, map_size_for,
        lambda logic, tab: _container_rule(logic, tab, slug),
        quest_grid_pin_position, {slug: quest_slots}, used_xy,
        sanitize_for_code_path, extra, kill_xy)
    # A CONTAINER_HOSTS pin is placed on this tab's map but listed under its
    # own region's entry: PopTracker ANDs a parent's access_rules into its
    # children, so under this tab it would also need this tab's rule. Its
    # name gains the host, as its own region may have a pin of that name.
    rule_of = {r["id"]: r.get("rule_tab", slug) for r in rows}
    owner = {name: rule_of[lid] for lid, _t, name, _s in id_map}
    hosted = {n for n, t in owner.items() if t != slug}
    renamed = {n: f"{n} (on {display})" for n in hosted}
    mine = []
    for k in kids[slug]:
        if k["name"] in hosted:
            tab = owner[k["name"]]
            k["name"] = renamed[k["name"]]
            if out is not None:
                out.setdefault("foreign", {}).setdefault(tab, []).append(k)
        else:
            mine.append(k)
    if out is not None:
        kid_map = {k["name"]: k["map_locations"][0]["map"] for k in kids[slug]}
        for lid, _tab, child_name, sname in id_map:
            code_name = renamed.get(child_name, child_name)
            code_region = REGION_DISPLAY_NAMES[owner[child_name]]
            out.setdefault("pairs", []).append((lid, f"@{code_region}/{code_name}/{sname}"))
            if child_name in hosted:
                out.setdefault("host", {})[lid] = display
            if kid_map[code_name] in MAP_SUBTAB:
                out.setdefault("subtab", {})[lid] = MAP_SUBTAB[kid_map[code_name]]
        agg = out.setdefault("stats", {})
        for k, v in stats.items():
            agg[k] = max(agg.get(k, 0), v) if k == "max" else agg.get(k, 0) + v
        agg.setdefault("per_tab", {})[slug] = stats
    return mine


def emit_locations_json(
    by_region: dict[str, list[tuple[str, int]]],
    npc_pins: dict[str, dict[str, dict]],
    overworld_pins: dict[str, dict] | None = None,
    merged_origin: dict[int, str] | None = None,
    extra_regions: dict[str, tuple[str, ...]] | None = None,
    container_rows: dict[str, list[dict]] | None = None,
    container_out: dict | None = None,
    locks: dict | None = None,
) -> list:
    """Return the locations.json payload as a Python list.

    Structure: one top-level entry per region (grouping only). Each region has
    `children`, one per AP location. Each child carries the `map_locations`
    pin and a SINGLE section whose name equals the AP location name. The
    duplicate-name pattern (location name == section name) matches what ALttP
    and other AP packs do, and gives UT the exact-match leaf section name it
    needs to auto-route checks without a `poptracker_name_mapping` dict.

    Why not `item_count: 1` directly on the child: PopTracker requires the
    `sections` array to render any checkable items; `item_count` is a section
    attribute, not a location attribute. Putting it on the location silently
    produces zero checks on the map -- spent an evening rediscovering that.

    Section codes resolved at runtime: `@<region-display>/<ap-name>/<ap-name>`.

    Pin coordinates:
    - Kill locations (id >= 10000) use real BG3 NPC positions computed
      at pack-build time from tools/projections.json (per-region zone
      transforms) + tools/pin_overrides.json (manual fix-ups) +
      tools/bg3_npc_data.json (the NPC cache). See compute_pin_outputs
      above and the tools/project.py helper.
    - Quest locations (id < 10000) project into the bottom quest-panel
      strip on the same per-region map.
    - Un-projected kills fall back to a grid layout (rare in practice).

    Container locations (`container_rows`, by tab) are clustered pins built by
    tools/container_pins.py after a tab's kills and quests are placed, so they
    can avoid those pixels and continue the quest panel. They are appended
    after the Overview child and deliberately left out of its refs: a Lower
    City overview popup listing ~2,700 containers would be unusable.
    `container_out` receives the (ap_id, section code) pairs and stats.
    """
    overworld_pins = overworld_pins or {}
    merged_origin = merged_origin or {}
    extra_regions = extra_regions or {}
    region_to_overworld = _act_overworld_for_region()
    # Kill pins another tab draws on a map (KILL_HOST_MAPS), so that map's own
    # container pins steer clear of them.
    hosted_xy: dict[str, set] = {}
    # Every kill pin by map, so container pins keep out from under them.
    kill_xy: dict[str, list] = {}
    for tab, pins in npc_pins.items():
        for pin in pins.values():
            kill_xy.setdefault(pin.get("map", tab), []).append((pin["x"], pin["y"]))
    for tab, pins in npc_pins.items():
        for pin in pins.values():
            if pin.get("map", tab) == KILL_HOST_MAPS.get(tab):
                hosted_xy.setdefault(pin["map"], set()).add((pin["x"], pin["y"]))
    payload = []
    for slug in REGION_ORDER:
        entries = by_region.get(slug, [])
        display = REGION_DISPLAY_NAMES[slug]
        region_pins = npc_pins.get(slug, {})
        map_dims = map_dims_for(slug)
        map_size = map_size_for(slug)
        children = []
        kill_grid_idx = 0
        quest_grid_idx = 0
        used_xy: dict[str, set] = {m: set(v) for m, v in hosted_xy.items()}
        for name, lid in entries:
            safe_name = sanitize_for_code_path(name)
            # Toggle-driven visibility: each AP location's ID range determines
            # which sanity toggle controls its visibility.
            #  - IDs < 10000 are quest checkpoints; gated by the Questsanity toggle.
            #  - IDs >= 10000 are creature kill checks; gated by the Killsanity toggle.
            sanity_code = "questsanity" if lid < 10000 else "killsanity"
            # Show Kills / Show Quests (main display) hide a whole check type
            # from the maps without touching the slot's sanity settings.
            show = "show_quests" if lid < 10000 else "show_kills"
            section: dict = {"name": safe_name}
            child: dict = {
                "name": safe_name,
                "sections": [section],
                "visibility_rules": [f"{sanity_code},{show}"],
            }
            # Per-check access rules, needed when a check is stricter than
            # its tab's region rule:
            #  - folded in from a MERGED_INTO child region, so it carries
            #    that child's gating rather than inheriting the parent's;
            #  - listed in the apworld's LOCATION_EXTRA_REGIONS, which
            #    layers a second required region onto the check.
            # group_by_region suffixes duplicate display names with
            # ' #2'/'#3', so match LOCATION_EXTRA_REGIONS on the base name.
            # A folded check also needs the tab's own area to be reachable,
            # so its rule combines its origin region with the tab region.
            origin = merged_origin.get(lid)
            extra = extra_regions.get(re.sub(r" #\d+$", "", name), ())
            if origin is not None or extra:
                tab = (slug,) if origin is not None else ()
                child_rule = access_rule_for(origin or slug, also=tab + extra)
                if child_rule:
                    child["access_rules"] = [child_rule]
            if lid >= 10000:
                # Kill -> area map at the NPC's real position (or fallback grid).
                # group_by_region appends ' #2'/'#3' to disambiguate duplicate
                # display names within a region; the npc_pins.json is keyed by
                # the base AP name, so strip the suffix before lookup.
                base_name = re.sub(r" #\d+$", "", name)
                projection = region_pins.get(name) or region_pins.get(base_name)
                pin_map = slug
                if projection is not None:
                    x, y = projection["x"], projection["y"]
                    pin_map = projection.get("map", slug)
                    if container_out is not None and pin_map == KILL_HOST_MAPS.get(slug):
                        container_out.setdefault("host", {})[lid] = REGION_DISPLAY_NAMES[pin_map]
                else:
                    x, y = grid_pin_position(kill_grid_idx)
                    kill_grid_idx += 1
            else:
                # Quest -> same map, gridded into the bottom "quest panel"
                # strip so quests live next to the area view without
                # crowding the texture.
                x, y = quest_grid_pin_position(quest_grid_idx, map_dims, map_size)
                quest_grid_idx += 1
                section["chest_unopened_img"] = "images/items/quest_marker_unopened.png"
                section["chest_opened_img"] = "images/items/quest_marker_opened.png"
            child["map_locations"] = [{"map": slug if lid < 10000 else pin_map, "x": x, "y": y}]
            if lid < 10000:
                # One pin shape per check type: kills keep the map's default
                # rect, quests are trapezoids, containers diamonds (see
                # tools/container_pins.py). PopTracker has no circle.
                child["map_locations"][0]["shape"] = "trapezoid"
            used_xy.setdefault(child["map_locations"][0]["map"], set()).add((x, y))
            if container_out is not None and child["map_locations"][0]["map"] in MAP_SUBTAB:
                container_out.setdefault("subtab", {})[lid] = MAP_SUBTAB[child["map_locations"][0]["map"]]
            children.append(child)
        region_entry: dict = {
            "name": display,
            "children": children,
        }
        # Overworld pins are added after every region is built, one per area
        # (tools/overworld_areas.py). Each is a synthetic "<area> (Overview)"
        # child, never map_locations on this grouping node: Universal Tracker's
        # location walker (TrackerClient.py load_pack) skips the children of a
        # node that has both, so the region map would lose every pin.
        if container_rows and container_rows.get(slug):
            children.extend(_container_children(
                slug, display, container_rows[slug], used_xy, quest_grid_idx, container_out,
                kill_xy))
        if locks:
            import container_pins as CP
            import gate_pins as GP
            mine = [p for p in locks["placed"] if p["tab"] == slug]
            if mine:
                kids = GP.build_lock_children(
                    mine, locks["names"], locks["codes"], CP._project, CP._free_pixel,
                    map_dims_for, map_size_for, used_xy, sanitize_for_code_path).get(slug, [])
                children.extend(kids)
                locks["count"] = locks.get("count", 0) + len(kids)
        region_rule = access_rule_for(slug)
        if region_rule:
            # PopTracker access_rules entries are AND-joined within a single
            # string and OR-joined across the list. We emit one string so
            # all conditions must hold for the region's pins to color green.
            # Children inherit parent access_rules; PopTracker auto-recomputes
            # reachability when any of the underlying item counts/toggles
            # changes. The Lua autotracker auto-enables block-items that
            # aren't in the slot's pool so non-BlockEntrances and goal-pruned
            # gates still pass.
            region_entry["access_rules"] = [region_rule]
        goals = REGION_GOAL_VISIBILITY.get(slug)
        if goals:
            # OR-list: visible if any of these Goal stage codes is currently
            # provided (i.e. the Goal item is at one of those stages).
            region_entry["visibility_rules"] = list(goals)
        payload.append(region_entry)
    # Hosted container pins (CONTAINER_HOSTS) join their own region's entry.
    by_name = {e["name"]: e for e in payload}
    for tab, kids in ((container_out or {}).get("foreign") or {}).items():
        by_name[REGION_DISPLAY_NAMES[tab]].setdefault("children", []).extend(kids)
    # Overworld pins, one per area. Each lists its kills and quests by name, or
    # as count lines when there are many, and its containers as count lines.
    import overworld_areas as OA
    import project as P
    pack_root = Path(__file__).resolve().parent.parent
    code_to_lid = {code: lid for lid, code in (container_out or {}).get("pairs", [])}
    for slug in REGION_ORDER:
        for name, lid in by_region.get(slug, []):
            safe = sanitize_for_code_path(name)
            code_to_lid[f"@{REGION_DISPLAY_NAMES[slug]}/{safe}/{safe}"] = lid
    aggregate = OA.build(
        payload, P.load_projections(pack_root), overworld_pins, pack_root,
        display_names=REGION_DISPLAY_NAMES, region_order=REGION_ORDER,
        sub_map_parent=SUB_MAP_PARENT, region_to_overworld=region_to_overworld,
        code_to_lid=code_to_lid, gate_names=_gate_display_names(pack_root),
        pin_size_for=_overworld_pin_size, sanitize=sanitize_for_code_path,
        sub_map_title=SUB_MAP_TITLE)
    if container_out is not None:
        container_out["aggregate"] = aggregate
    return payload


def _gate_display_names(pack_root: Path) -> dict[str, str]:
    """Tracker code -> item name, without the 'Entrance: ' prefix."""
    items = json.loads((pack_root / "items" / "items.json").read_text(encoding="utf-8"))
    out = {}
    for it in items:
        for code in str(it.get("codes", "")).split(","):
            if code.strip() and it.get("name"):
                out[code.strip()] = re.sub(r"^Entrance:\s*", "", it["name"])
    return out


def _overworld_pin_size(slug: str) -> int:
    """The location_size emit_maps_json gives an overworld map (1/40 of its height)."""
    png = Path(__file__).resolve().parent.parent / "images" / "maps" / f"{slug}.png"
    with Image.open(png) as im:
        return max(8, int(round(im.height / 40.0)))


def emit_maps_json(pack_root: Path) -> list:
    """Both per-region maps, per-region quest maps, and act-level overworld
    maps live in maps.json. Overworld maps have no checks of their own;
    they're navigation backdrops. Quest maps host the gridded quest pins
    so the area maps stay uncluttered.
    """
    # PopTracker renders pins at `location_size` pixels in canvas-pixel
    # space, then scales the canvas to fit the viewport. A bigger canvas
    # shrinks more on-screen, making same-`location_size` pins look
    # smaller. Derive location_size from the actual PNG height so pins
    # stay visually consistent across maps: ref = multi-zone submap
    # height 640 px -> location_size 16 (1/40 of height). Apply same
    # ratio to overworlds.
    SIZE_PER_PX = 1.0 / 40.0
    def derive_size(slug: str, fallback: int) -> int:
        png = pack_root / "images" / "maps" / f"{slug}.png"
        if not png.is_file():
            return fallback
        try:
            with Image.open(png) as im:
                h = im.size[1]
            return max(8, int(round(h * SIZE_PER_PX)))
        except Exception:
            return fallback

    region_maps = [
        {
            "name": slug,
            "location_size": map_size_for(slug),
            "location_border_thickness": 2,
            "img": f"images/maps/{slug}.png",
        }
        for slug in REGION_ORDER
    ]
    # Border thickness scales with location_size so the visible border
    # ratio stays roughly consistent across maps. Reference: submaps
    # with size=16 get border=2 (12.5%); overworlds at size=50/73 need
    # border=6/9 to keep the same ratio after PopTracker fits the
    # bigger canvas to the viewport.
    overworld_maps = []
    for _, slug, _ in ACT_OVERWORLDS:
        size = derive_size(slug, 32)
        overworld_maps.append({
            "name": slug,
            "location_size": size,
            "location_border_thickness": max(2, size // 8),
            "img": f"images/maps/{slug}.png",
        })
    return region_maps + overworld_maps


def udf_toggle_code(fight: str) -> str:
    """Stable tracker code for a UDF fight toggle item.
    Lowercase, alphanumerics + underscore only, prefixed with 'udf_'."""
    slug = re.sub(r"[^a-z0-9]+", "_", fight.lower()).strip("_")
    return f"udf_{slug}"


def emit_regions_layout() -> dict:
    """Nested tabbed layout: outer tabs = acts, inner tabs = regions in that act.

    Empty acts (no apworld regions yet, e.g. Act 3) get a `group` stub with
    a header. PopTracker has no plain text widget, so an empty-content group
    is the simplest way to communicate "tab exists but nothing in it yet".
    """
    # Pre-index overworld slug per act so we can prepend the Overview tab.
    overworld_by_act = {act: (slug, title) for act, slug, title in ACT_OVERWORLDS}

    outer_tabs = []
    for act_name, slugs in ACT_GROUPS.items():
        if slugs:
            inner_tabs = []
            ov = overworld_by_act.get(act_name)
            if ov is not None:
                ov_slug, ov_title = ov
                inner_tabs.append({
                    "title": ov_title,
                    "content": {"type": "map", "maps": [ov_slug]},
                })
            # Per region: a single map widget. The map PNG is composited
            # with an area section (kill pins on real texture) PLUS a
            # quest panel section (quest pins on a labeled grid) baked
            # into one image -- single map keeps it compatible with UT
            # (which only renders one map per tab).
            #
            # A tab with secondary maps (SUB_MAPS) nests them as sub-tabs:
            # Druid Grove -> [Druid Grove | Druid Grove Interiors]. The first sub-tab
            # repeats the area's title so the follow-tab option's
            # ActivateTab(<area>) also brings its main map forward.
            for slug in slugs:
                if slug in SUB_MAP_PARENT:
                    continue
                content = {"type": "map", "maps": [slug]}
                if slug in SUB_MAPS:
                    content = {"type": "tabbed", "tabs": [
                        {"title": FIRST_SUBTAB_TITLES.get(slug, REGION_DISPLAY_NAMES[slug]),
                         "content": content},
                        *({"title": title, "content": {"type": "map", "maps": [sub]}}
                          for sub, _name, title in SUB_MAPS[slug]),
                    ]}
                inner_tabs.append({
                    "title": REGION_DISPLAY_NAMES[slug],
                    "content": content,
                })
            content = {"type": "tabbed", "tabs": inner_tabs}
        else:
            content = {
                "type": "group",
                "header": f"{act_name} regions are not yet supported by the BG3 apworld.",
            }
        outer_tabs.append({"title": act_name, "content": content})
    return {
        "regions_block": {
            "type": "tabbed",
            "tabs": outer_tabs,
        }
    }


ACT_GATE_CODES = {
    0: "equipment_pre_halsin",
    1: "equipment_act1",
    2: "equipment_act2",
    3: "equipment_act3",
}


def emit_autotracking_generated(
    by_region: dict[str, list[tuple[str, int]]],
    udf_resolved: list[tuple[str, str, int, str]],
    equipment_act_gates: dict[int, int],
    container_pairs: list[tuple[int, str]] | None = None,
    subtabs: dict[int, str] | None = None,
    hosts: dict[int, str] | None = None,
    aggregates: dict[int, str] | None = None,
) -> str:
    """Return the contents of scripts/autotracking_generated.lua as a string."""
    lines: list[str] = [
        "-- AUTO-GENERATED by tools/generate_pack.py",
        "-- DO NOT EDIT BY HAND",
        "",
        "AP_ITEM_ID_TO_CODE = {",
    ]
    for lid in sorted(AP_ITEM_TOGGLE_IDS):
        lines.append(f"    [{lid}] = {AP_ITEM_TOGGLE_IDS[lid]!r},")
    lines.append("}")
    lines.append("")
    lines.append("AP_LOCATION_ID_TO_SECTION = {")
    pairs: list[tuple[int, str]] = []
    region_codes: list[str] = []
    for slug in REGION_ORDER:
        region_display = REGION_DISPLAY_NAMES[slug]
        for name, lid in by_region.get(slug, []):
            # Section code path: @<region-display>/<ap-name>/<ap-name>.
            # The location name and its single section name are intentionally
            # identical (matches ALttP/SM/Banjo-Tooie convention). UT keys off
            # the section leaf, which equals the AP location name, so no
            # `poptracker_name_mapping` table is needed on the apworld side.
            safe_name = sanitize_for_code_path(name)
            code = f"@{region_display}/{safe_name}/{safe_name}"
            pairs.append((lid, code))
            region_codes.append(code)
    # Containersanity checks: their section code is the cluster pin's path, so
    # they're added from container_pins.py's output rather than by_region.
    pairs.extend(container_pairs or [])
    for lid, code in sorted(pairs):
        lines.append(f"    [{lid}] = {code!r},")
    lines.append("}")
    lines.append("")
    # Checks whose pin is on a sub-tab's map (an area's Interiors, Lower City
    # Areas): the follow-tab option opens that sub-tab after the area.
    lines.append("AP_LOCATION_ID_TO_SUBTAB = {")
    for lid, title in sorted((subtabs or {}).items()):
        lines.append(f"    [{lid}] = {title!r},")
    lines.append("}")
    lines.append("")
    # Containers listed under their own region but pinned on another area's
    # map (CONTAINER_HOSTS): follow-tab opens that area.
    lines.append("AP_LOCATION_ID_TO_HOST_TAB = {")
    for lid, title in sorted((hosts or {}).items()):
        lines.append(f"    [{lid}] = {title!r},")
    lines.append("}")
    lines.append("")
    # Checks folded into an overworld pin's count line (tools/overworld_areas.py):
    # the autotracker counts that line down as each one is cleared.
    lines.append("AP_LOCATION_ID_TO_AGGREGATE = {")
    for lid, code in sorted((aggregates or {}).items()):
        lines.append(f"    [{lid}] = {code!r},")
    lines.append("}")
    lines.append("")
    # UDF kill-location id -> toggle item code. The Lua autotracker flips the
    # toggle on whenever the matching AP location id is checked, so the
    # progression row in the items grid mirrors goal-progress completion.
    lines.append("AP_UDF_LOCATION_ID_TO_TOGGLE = {")
    for _fight, _ap_name, lid, _slug in udf_resolved:
        lines.append(f"    [{lid}] = {udf_toggle_code(_fight)!r},")
    # Halsin rescue: not in UserDefinedFights.valid_keys (it's a quest event,
    # not a kill), but it is one of the primary goal targets (option=0) and
    # bg3_client.act1bosses tracks it as Victory_Halsin. The Victory_Halsin
    # event has no AP location id of its own; per bg3_locations.py:131 it
    # fires alongside "Gobs-Halsin: Tell Halsin about Victory" (id 114),
    # which we use as the autotracker proxy.
    lines.append("    [114] = 'udf_rescue_halsin',")
    lines.append("}")
    lines.append("")
    # Equipment AP id -> per-act-gate counter code. The apworld assigns IDs
    # 1000+index over EQUIPMENT in equipment.py, where each entry carries an
    # act-gate tier 0..3 (pre-Halsin / Act 1 / Act 2 / Act 3 per items.py:36).
    # Lua's code_for_item routes equipment-range IDs into the right bucket
    # via this table.
    lines.append("AP_EQUIPMENT_ID_TO_ACT_GATE_CODE = {")
    for ap_id in sorted(equipment_act_gates):
        tier = equipment_act_gates[ap_id]
        lines.append(f"    [{ap_id}] = {ACT_GATE_CODES[tier]!r},")
    lines.append("}")
    lines.append("")
    # Region display name -> parent act tab title. The "Follow Player Location"
    # option fires ActivateTab for the act first, then the region, because the
    # regions_block layout nests region tabs inside per-act tabs and each tab
    # widget only reacts to ActivateTab if it owns a tab of that name (see
    # PopTracker tabs.cpp setActiveTab). Activating only the leaf would switch
    # the (possibly hidden) act's inner tabs without bringing the act forward.
    lines.append("AP_REGION_TO_ACT_TAB = {")
    for act_name, slugs in ACT_GROUPS.items():
        for slug in slugs:
            lines.append(f"    [{REGION_DISPLAY_NAMES[slug]!r}] = {act_name!r},")
    lines.append("}")
    lines.append("")
    lines.append("REGION_SECTION_CODES = {")
    for code in region_codes:
        lines.append(f"    {code!r},")
    lines.append("}")
    lines.append("")
    # End with a newline.
    return "\n".join(lines) + "\n"


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, indent=4, ensure_ascii=False)
        f.write("\n")


def parse_args(argv: list[str]) -> argparse.Namespace:
    here = Path(__file__).resolve().parent
    pack_root = here.parent
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--apworld", type=Path, required=True,
                   help="Path to the BG3 apworld directory (containing locationids.py, items.py, ...).")
    p.add_argument("--pack-root", type=Path, default=pack_root,
                   help=f"Pack root to write into (default: {pack_root}).")
    p.add_argument("--check", action="store_true",
                   help="Validate apworld data only; do not write any files.")
    p.add_argument("--force-maps", action="store_true",
                   help="Overwrite existing region map PNGs with fresh placeholders. "
                        "Default behavior preserves textured/hand-built maps.")
    p.add_argument("--no-containers", action="store_true",
                   help="Leave Containersanity locations out of the pack.")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)

    locations = parse_location_name_id_region(args.apworld)
    errors = validate(locations)
    if errors:
        print("[FAIL] Validation errors:")
        for e in errors:
            print(f"  - {e}")
        return 1
    print(f"[OK] Parsed {len(locations)} locations across {len({s for _, _, s in locations})} regions.")

    by_region = group_by_region(locations)
    for slug in REGION_ORDER:
        n = len(by_region.get(slug, []))
        print(f"     {slug:18s} {n:4d} locations")

    udf_fights = parse_user_defined_fights(args.apworld)
    udf_resolved = resolve_udf_to_locations(udf_fights, locations, parse_bossmap(args.apworld))
    n_act1 = sum(1 for _, _, _, slug in udf_resolved if slug in ACT1_REGIONS)
    n_act2 = sum(1 for _, _, _, slug in udf_resolved if slug in ACT2_REGIONS)
    n_act3 = sum(1 for _, _, _, slug in udf_resolved if slug in ACT3_REGIONS)
    print(f"[OK] UDF: {len(udf_resolved)} fights resolved "
          f"({n_act1} Act 1 + {n_act2} Act 2 + {n_act3} Act 3).")
    for fight, name, lid, slug in udf_resolved:
        print(f"     {fight:24s} -> {name} (id={lid}, {slug})")

    equipment_act_gates = parse_equipment_act_gates(args.apworld)
    gate_counts = {tier: 0 for tier in ACT_GATE_CODES}
    for tier in equipment_act_gates.values():
        gate_counts[tier] += 1
    print(f"[OK] Equipment: {len(equipment_act_gates)} items, "
          + ", ".join(f"{gate_counts[t]} {ACT_GATE_CODES[t]}" for t in ACT_GATE_CODES))

    container_by_tab: dict[str, list[dict]] = {}
    if not args.no_containers:
        import container_pins as CP  # local import: tools/container_pins.py
        rows = CP.container_rows(args.apworld)
        unknown = sorted({r["region"] for r in rows
                          if MERGED_INTO.get(r["region"], r["region"]) not in REGION_DISPLAY_NAMES})
        if unknown:
            print(f"[FAIL] Container rows in unknown regions: {unknown}")
            return 1
        import project as P
        proj_regions = P.load_projections(args.pack_root)["regions"]
        stale = sorted(set(CONTAINER_HOSTS) - {r["name"] for r in rows})
        if stale:
            print(f"[FAIL] CONTAINER_HOSTS names not in the container table: {stale}")
            return 1
        inside = 0
        for r in rows:
            tab = MERGED_INTO.get(r["region"], r["region"])
            r["rule_tab"] = tab
            host = CONTAINER_HOSTS.get(r["name"], tab)
            if host in INTERIOR_MAPS:
                zones = proj_regions.get(INTERIOR_MAPS[host][0], {}).get("zones", [])
                inside += CP.zone_for_row(zones, r, host) is not None
            container_by_tab.setdefault(host, []).append(r)
        print(f"[OK] Containers: {len(rows)} selected rows across {len(container_by_tab)} tabs "
              f"({inside} on Interiors maps, {len(INTERIOR_MAPS)} of them).")
        missing = [s for s, _n in INTERIOR_MAPS.values() if s not in proj_regions]
        if missing:
            print(f"[FAIL] Interiors maps not rendered yet (render_multi_zone_map.py): {missing}")
            return 1

    # Lock pins (tools/gate_pins.py): the objects BlockEntrances gates lock.
    import gate_pins as GP
    import container_pins as CP
    import project as P
    locks = None
    gate_objs = GP.load_gate_objects(args.pack_root)
    if gate_objs:
        items_json = json.loads((args.pack_root / "items" / "items.json").read_text(encoding="utf-8"))
        codes = set()
        for it in items_json:
            for c in [it.get("codes", "")] + [s.get("codes", "") for s in it.get("stages", [])]:
                codes.update(x.strip() for x in c.split(",") if x.strip())
        world_xz = CP.load_container_module(args.apworld).world_xz
        placed, unplaced = GP.route(gate_objs, P.load_projections(args.pack_root), world_xz,
                                    SUB_MAP_PARENT, set(REGION_ORDER))
        locks = {"placed": placed, "names": GP.gate_item_names(args.apworld), "codes": codes}
        print(f"[OK] Locks: {len(placed)} of {len(gate_objs)} gate objects placed on a map.")
        for u in unplaced:
            print(f"     not placed: {u}")

    if args.check:
        print("[OK] --check passed; no files written.")
        return 0

    pack_root: Path = args.pack_root

    npc_pins, overworld_pins = compute_pin_outputs(pack_root, args.apworld)
    projected_total = sum(len(p) for p in npc_pins.values())
    print(f"[OK] Pins computed: {projected_total} kill projections across "
          f"{len(npc_pins)} regions; {len(overworld_pins)} overworld(s)"
          if npc_pins or overworld_pins
          else "[OK] No projections.json yet -- all pins use grid layout")
    # Dump derived pin coords for debugging. Files are gitignored. Inspect
    # to see what coordinates a given AP location landed at without having
    # to spelunk locations.json. NOT consumed by anything -- generate_pack
    # always recomputes from projections.json + pin_overrides.json.
    write_json(pack_root / "tools" / "_debug_pins.json",
               {"pins": npc_pins, "stats": {
                   "regions_with_pins": len(npc_pins),
                   "total_pins_emitted": projected_total,
               }})
    write_json(pack_root / "tools" / "_debug_overworld_pins.json",
               {"overworlds": overworld_pins})

    # 1. locations/locations.json
    container_out: dict = {}
    write_json(pack_root / "locations" / "locations.json",
               emit_locations_json(by_region, npc_pins, overworld_pins,
                                   merged_origin_by_id(args.apworld),
                                   parse_location_extra_regions(args.apworld),
                                   container_by_tab, container_out, locks))
    if locks:
        print(f"[OK] Lock pins: {locks.get('count', 0)}")
    n_cont = len(container_out.get("pairs", []))
    print(f"[OK] Wrote locations/locations.json ({len(locations)} sections + {n_cont} container sections)")
    if n_cont:
        st = container_out["stats"]
        print(f"     containers: {st['placed']} on the map, {st['panel']} in bottom panels; "
              f"{st['pins']} pins ({st['panel_pins']} panel), largest {st['max']}")

    # 2. maps/maps.json
    write_json(pack_root / "maps" / "maps.json", emit_maps_json(pack_root))
    print(f"[OK] Wrote maps/maps.json ({len(REGION_ORDER)} region + "
          f"{len(ACT_OVERWORLDS)} overworld maps)")

    # 3. layouts/regions.json
    write_json(pack_root / "layouts" / "regions.json", emit_regions_layout())
    print(f"[OK] Wrote layouts/regions.json")

    # 4. scripts/autotracking_generated.lua
    lua = emit_autotracking_generated(by_region, udf_resolved, equipment_act_gates,
                                      container_out.get("pairs"), container_out.get("subtab"),
                                      container_out.get("host"), container_out.get("aggregate"))
    out_lua = pack_root / "scripts" / "autotracking_generated.lua"
    out_lua.parent.mkdir(parents=True, exist_ok=True)
    out_lua.write_text(lua, encoding="utf-8", newline="\n")
    print(f"[OK] Wrote scripts/autotracking_generated.lua")

    # 5. images/maps/<slug>.png -- placeholders only for regions that don't
    #    already have a real texture. Hand-built / texture-composited PNGs
    #    are preserved across regen unless --force-maps is set.
    maps_dir = pack_root / "images" / "maps"
    maps_dir.mkdir(parents=True, exist_ok=True)
    written = 0
    kept = 0
    for idx, slug in enumerate(REGION_ORDER):
        color = REGION_PALETTE[idx % len(REGION_PALETTE)]
        path = maps_dir / f"{slug}.png"
        existed = path.is_file()
        render_map_png(slug, color, path, force=args.force_maps)
        if existed and not args.force_maps:
            kept += 1
        else:
            written += 1
    # Drop now-stale <slug>_quests.png files from a previous layout iteration.
    for slug in REGION_ORDER:
        stale = maps_dir / f"{slug}_quests.png"
        if stale.exists():
            stale.unlink()
    print(f"[OK] Map PNGs: wrote {written} placeholder(s), preserved {kept} existing")

    # Clean up leftover P4-interim UDF artifacts if they exist from a prior run.
    for stale in [
        pack_root / "layouts" / "udf.json",
        pack_root / "images" / "maps" / "udf.png",
    ]:
        if stale.exists():
            stale.unlink()
            print(f"[OK] Removed stale {stale.relative_to(pack_root)}")

    print("[DONE] Pack files regenerated.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
