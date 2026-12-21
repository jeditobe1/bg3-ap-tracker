"""Render a multi-zone region map: two or more game-space areas under a
single apworld region, laid out grid-style on one canvas.

Goblin Camp is the canonical case -- the apworld bundles the open-air
camp courtyard and the Shattered Sanctum dungeon interior under one
`goblin_camp` region, but in-game they're separate loading zones with
characters at world positions ~400 units apart. The compositor:

  1. For each zone, selects its kill chars via a building-tag filter.
  2. Computes the zone's world bbox from those char positions + padding.
  3. Picks the exterior patches that overlap that bbox AND match the
     zone's building filter (so the exterior zone gets `building == ""`
     patches near the camp, and the Sanctum zone gets `building == "GoblinCamp"`
     patches across all floors).
  4. Renders each zone into its own sub-canvas with the standard hole-fill.
  5. Pastes the sub-canvases into a grid layout on the final canvas with
     a pixel separator and per-zone label bars.
  6. Records the per-zone world<->canvas transform into projections.json.

Outputs the composite PNG into the pack's images/maps/ folder and the
zone projection metadata into the pack's tools/projections.json. Pin
canvas-coords are NOT emitted here -- pack-time pin computation in
generate_pack.py consumes projections.json + pin_overrides.json +
bg3_npc_data.json.

Character overrides (synthetic chars, position overrides, building
overrides) live in tools/pin_overrides.json (not in this script).

See MAINTAINER_GUIDE.md for the full pipeline.
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import math
import re
from pathlib import Path

from PIL import Image, ImageDraw

from hole_fill import fill_interior_holes
import project as P

# BG3 backdrop mega-patches (e.g. CRE_Main_A floor-0 building="") are
# 500+ megapixel DDS textures. PIL's default decompression-bomb guard
# rejects them with DecompressionBombError, which our patch-loop's
# broad `except Exception` would silently swallow -- dropping the
# cliff-trail/Underdark backdrops from the render. Disable the guard;
# the source files are local, not user-supplied.
Image.MAX_IMAGE_PIXELS = None

TOOLS = Path(__file__).resolve().parent
PACK = TOOLS.parent

# PopTracker map canvas. 960x640 doubles our default per-region size --
# gives finer detail on the source texture under PopTracker's scaler at the
# cost of larger PNG file size (~5x). Pin coords are in canvas-pixel space,
# so the maps.json entry for this region needs `location_size` scaled to
# match (we double the global location_size for multi-zone maps).
CANVAS_W = 960
CANVAS_H = 640
ZONE_GAP_PX = 12               # pixel separator between side-by-side zones
ZONE_PAD_FRAC = 0.20           # world-bbox padding before projection (each side)
ZONE_LABEL_HEIGHT = 32         # px reserved for a zone title bar at top
# Bottom strip reserved for the quest panel; zones render above it.
QUEST_PANEL_FRAC = 0.20
# Per-region zone configuration. Each entry under `zones` is one game-space
# area to render. `building` is matched against character cache 'building'
# (use None to match exterior chars, list of strs to match any of them).
# `patch_building` is matched against patch 'building' the same way.
#
# Character-level fix-ups (synthetic chars, position overrides, building
# overrides) live in tools/pin_overrides.json and are applied via
# project.apply_overrides_to_cache(). Edit overrides there rather than
# adding python dicts here.
REGION_DEFINITIONS = {
    "goblin_camp": {
        "level": "WLD_Main_A",
        "zones": [
            {
                "title": "Camp",
                "char_building": [None, "GoblinWalkway"],
                "patch_building": [""],
            },
            # apworld v0.7.0 moved this zone's kills to the
            # `inside_goblin_camp` region, so no chars route here any more
            # and the bbox can't be derived from them. The override is the
            # bbox this zone rendered with before the split, keeping the
            # parent tab showing the sanctum as context.
            {
                "title": "Shattered Sanctum",
                "char_building": ["GoblinCamp", "GoblinCampPrison"],
                "patch_building": ["GoblinCamp", "GoblinCampPrison", ""],
                "world_bbox_override": (242.998, -87.559, 414.359, 66.898),
            },
        ],
    },
    # Grymforge apworld region spans two distinct WLD_Main_A clusters:
    # the Selunite Outpost / Ruined City area (Larian-tagged "KethericCity"
    # in the WorldMap data despite being Act 1) and the cave-and-forge
    # exterior leading to the Adamantine Forge. Zone order = in-game
    # encounter order: player enters the Forge Approach (ruined city
    # area with mind flayers + Nere) first, then proceeds to the forge.
    "grymforge": {
        "level": "WLD_Main_A",
        "zones": [
            {
                "title": "Forge Approach",
                "char_building": ["KethericCity"],
                # Exterior ("") art too: ~40 containers sit on open ground
                # around the ruined city and showed on a black background.
                "patch_building": ["KethericCity", ""],
            },
            {
                "title": "The Adamantine Forge",
                "char_building": [None],
                "patch_building": [""],
            },
        ],
    },
    # Blighted Village has two clearly-separated kill clusters in
    # WLD_Main_A: the village surface (goblin patrol + ettercaps) around
    # x[0..50], and the Well/Spider Queen lair ~500 world units SW. Both
    # are tagged with building="" (exterior) in the patch data, so we
    # split by world position rather than building tag.
    # Zone order follows in-game encounter order -- approach on the left,
    # the area behind the lockout on the right -- matching goblin_camp's
    # Camp -> Shattered Sanctum reading order.
    "blighted_village": {
        "level": "WLD_Main_A",
        "zones": [
            {
                "title": "Village Surface",
                "char_building": [None, "RuinedBuilding", "Smithy", "Apothercary"],
                "patch_building": ["", "RuinedBuilding", "Smithy", "Apothercary"],
                "world_bbox_filter": (-50, 300, 200, 500),
            },
            # Kills moved to the `underwell` region in apworld v0.7.0; the
            # override is the bbox this zone rendered with before the
            # split. See the goblin_camp note above.
            {
                "title": "The Well",
                "char_building": [None],
                "patch_building": [""],
                "world_bbox_filter": (-700, -500, -400, -250),  # x0,z0,x1,z1
                "world_bbox_override": (-582.407, -378.205, -491.817, -344.600),
            },
        ],
    },
    # apworld v0.7.0 split the area behind each Act 1 lockout into its own
    # region. These reuse the parent's zone definition verbatim so the
    # region tab gets the same rendered space on its own canvas; the parent
    # keeps both zones so its tab still shows the area in context.
    "underwell": {
        "level": "WLD_Main_A",
        "zones": [
            {
                "title": "Whispering Depths",
                "char_building": [None],
                "patch_building": [""],
                "world_bbox_filter": (-700, -500, -400, -250),
            },
        ],
    },
    "inside_goblin_camp": {
        "level": "WLD_Main_A",
        "zones": [
            {
                "title": "Shattered Sanctum",
                "char_building": ["GoblinCamp", "GoblinCampPrison"],
                "patch_building": ["GoblinCamp", "GoblinCampPrison"],
            },
        ],
    },
    # Druid Grove: three areas of one level. The planner used to append the
    # grove itself and the sanctum as a right-hand column beside a full-height
    # gate, so the 150-odd grove containers got a quarter of the canvas while
    # the gate, with all 8 kills and 6 containers, got half. Same frames and
    # routing boxes as that plan; only the titles and cells are new.
    #   - Left full:    Emerald Grove, the grove itself (tieflings, druids).
    #   - Top-right:    Grove Gate, the goblin raid at the gate (every kill).
    #     First, with no routing box, so kills keep landing in it.
    #   - Bottom-right: Druid Sanctum, the inner grove under the rock
    #     (WLD_DruidSubs_B), stored far from the surface.
    "grove": {
        "level": "WLD_Main_A",
        "zones": [
            {
                "title": "Grove Gate",
                "char_building": ["*"],
                "patch_building": ["*"],
                # South to z 345 for the containers on the road outside the gate.
                "world_bbox_override": (140.0, 345.0, 277.7, 457.5),
                "cell": (1, 0, 1, 1),
            },
            {
                "title": "Emerald Grove",
                "char_building": ["*"],
                "patch_building": ["*"],
                "world_bbox_override": (94.2, 422.0, 390.5, 640.1),
                "world_bbox_filter": (122.4, 441.2, 362.3, 621.0),
                "cell": (0, 0, 1, 2),
            },
            {
                "title": "Druid Sanctum",
                "char_building": ["*"],
                "patch_building": ["*"],
                "world_bbox_override": (-502.5, -39.6, -409.8, 55.5),
                "world_bbox_filter": (-493.5, -30.6, -418.8, 46.5),
                "cell": (1, 1, 1, 1),
            },
        ],
    },
    # The kill-framed Riverside frame stopped short of the wetlands around it,
    # so the planner put 45 surface containers on the Interiors map in a zone
    # that overlapped this one: the same ground on two maps, its checks split
    # between them. One frame takes in both.
    "hag": {
        "level": "WLD_Main_A",
        "zones": [
            {
                "title": "Riverside",
                "char_building": ["*"],
                "patch_building": ["*"],
                "world_bbox_override": (-98.4, 187.3, 116.5, 322.2),
            },
        ],
    },
    # All 5 Zhentarim Basement checks are questsanity, so this zone has no
    # kill chars to frame it -- the bbox comes from the two hideout patch
    # tags instead (Larian spells the basement one "Zhenatrim").
    "zhentarim_basement": {
        "level": "WLD_Main_A",
        "zones": [
            {
                "title": "Zhentarim Hideout",
                "char_building": ["ZhentarimLowerFloor", "ZhenatrimBasementLowerFloor"],
                # Exterior ("") art too, for the containers outside the two
                # tagged floors.
                "patch_building": ["ZhentarimLowerFloor", "ZhenatrimBasementLowerFloor", ""],
                "world_bbox_override": (227.0, -296.0, 414.0, -168.0),
            },
        ],
    },
    # Waukeen's Rest. The bbox is set explicitly rather than derived from
    # kill chars: all 20 kills are gnolls on the road and paladins at the
    # Tollhouse (x[-6,114]), while the caravan serai the region is named
    # after sits at x[-137,-34] -- entirely west of them. Framing on kills
    # alone clips the inn, which is where the quest checks are. The
    # override covers the kills, the serai and the Tollhouse. It also covers
    # the 4 Gith raiders at x ~-145, Rosymorn kills that pin here
    # (generate_pack.KILL_HOST_MAPS), and reaches x -190 for the Mountain Pass
    # entrance at x -178, so its lock pin sits on it rather than on the edge.
    # The Zhentarim Hideout used to be an inset on this map; since 0.9.1 it is
    # its own tab (zhentarim_basement above), because its containers
    # overlapped the inset.
    "waukeen": {
        "level": "WLD_Main_A",
        "zones": [
            {
                "title": "Waukeen's Rest",
                "char_building": ["*"],
                "patch_building": ["*"],
                "world_bbox_override": (-190.0, 495.0, 175.0, 665.0),
            },
        ],
    },
    # Monastery apworld region, two maps (generate_pack.MAP_SPLITS):
    #   - monastery: the Mountain Pass cliff trail (CRE_Main_A exterior,
    #     undead), the tab's first sub-tab because the player walks it first.
    #   - monastery_grounds: Rosymorn Monastery itself, the second sub-tab.
    # Same worldspace, no portal between them. Until 0.9.17 the monastery was
    # a small panel beside the cliffs, and the containers past its edge went
    # to a "Rosymorn Monastery Interiors" map that showed the same buildings
    # again, so its checks were split between two views of one place. The
    # frames now meet at x ~18 (the south gate): the road below the gate stays
    # on the cliffs, everything inside the walls goes on the monastery map.
    # The Mountain Trailhead (the Gith raiders on the Risen Road, WLD_Main_A)
    # was a third zone here until 0.9.10. Its 4 kills now pin on the Waukeen's
    # Rest map, among the Gith Patrol containers (generate_pack.KILL_HOST_MAPS).
    "monastery": {
        "level": "CRE_Main_A",
        "zones": [
            {
                "title": "Mountain Pass",
                "char_building": [None],
                "patch_building": [""],
                # Undead span ~40 world units; the frame takes the whole
                # trail so the mega-patch backdrop renders at a useful scale
                # (the crop-source-before-resize logic in render_zone makes
                # this possible without exploding to 20k+ px intermediate
                # images).
                "world_bbox_override": (-200.0, -250.0, 25.0, 5.0),
                "world_bbox_filter": (-200.0, -250.0, 18.0, 5.0),
            },
        ],
    },
    "monastery_grounds": {
        "level": "CRE_Main_A",
        "quest_panel": False,   # its quests stay on the tab's first map
        "zones": [
            {
                "title": "Rosymorn Monastery",
                "char_building": ["Monastary"],
                # Both the exterior backdrop ("") and the Monastary patches:
                # render_zone draws the exterior on TOP of same-floor
                # interior patches, so the view shows the natural worldmap
                # building (roofs + courtyard) rather than a cutaway.
                "patch_building": ["", "Monastary"],
                "world_bbox_override": (15.0, -35.0, 145.0, 95.0),
                "world_bbox_filter": (18.0, -35.0, 145.0, 95.0),
            },
        ],
    },
    # Nautiloid tutorial on TUT_Avernus_C. Two zones split by floor on
    # patches that all share building="Nautiloid":
    #   - Lower Deck (left): floor-0 Nautiloid patch (the 168x92 lower
    #     deck where the 3 First-Fight Imps spawn). Imps retagged to a
    #     synthetic "LowerDeck" building via overrides so they filter
    #     cleanly out of the Helm zone.
    #   - Helm (right): floor-1 Nautiloid patch (the 301x187 helm with
    #     the iconic mind-flayer symbol). 6 Helm Devil + BackUp chars.
    # The floor-0 building="" 485x198 backdrop is intentionally excluded
    # (out-of-date data per maintainer); patch_floors filter on each
    # zone restricts which floors render, since both target patches
    # share the "Nautiloid" tag and overlap spatially.
    "tutorial": {
        "level": "TUT_Avernus_C",
        "zones": [
            {
                "title": "Lower Deck",
                "char_building": ["LowerDeck"],
                "patch_building": ["Nautiloid"],
                "patch_floors": [0],
                # Imps cluster at x[-57,-38] z[-398,-393] (~20x5 world).
                # Bbox centered on the cluster with enough breathing
                # room to read the deck shape around them.
                "world_bbox_override": (-90.0, -415.0, -10.0, -375.0),
                "cell": (0, 0, 1, 1),
            },
            {
                "title": "Helm",
                "char_building": ["Nautiloid"],
                "patch_building": ["Nautiloid"],
                "patch_floors": [1],
                # Helm chars cluster at x[-76,-37] z[-394,-380] (~40x14
                # world). The frame runs east past the helm to the wake-up
                # area, where the prologue's chests are (x 34..61,
                # z -442..-360); a frame that stopped at the helm left
                # them in the bottom panel.
                "world_bbox_override": (-115.0, -455.0, 80.0, -345.0),
                "cell": (1, 0, 1, 1),
            },
        ],
    },
    # East Act 2 (Reithwin Cursed Forest) on SCL_Main_A, two maps
    # (generate_pack.MAP_SPLITS), split at z 78 where both the kills and the
    # containers have a gap:
    #   - east_act2 (first sub-tab): the south, with the mastiffs, meazels,
    #     the shambling-mound clearing and Kar'niss's caravan, and most of
    #     the containers.
    #   - east_act2_north: the shadow birds and needle blights to the north.
    # Until 0.9.18 the tab was one frame sized to the kills, and the
    # containers around it went to an Interiors map of four surface zones,
    # one of them drawn on the main map too. Every SCL_RuinsBattlefield_G
    # container is surface ground over SCL_Main_A, not an interior.
    # Kar'niss + caravan are a triggered patrol-fight in this same
    # forest area; their cached coords are at quest-trigger spawn
    # points elsewhere on SCL but they're overridden up via
    # char_position_overrides (pin_overrides.json) to project into the
    # main forest cluster.
    "east_act2": {
        "level": "SCL_Main_A",
        "zones": [
            {
                "title": "Cursed Lands South",
                "char_building": [None, "CursedForestTower", "WaterlocksKiln"],
                "patch_building": ["", "CursedForestTower", "WaterlocksKiln"],
                "world_bbox_override": (-72.0, -130.0, 178.0, 80.0),
                "world_bbox_filter": (-300.0, -300.0, 300.0, 78.0),
            },
        ],
    },
    "east_act2_north": {
        "level": "SCL_Main_A",
        "quest_panel": False,   # its quests stay on the tab's first map
        "zones": [
            {
                "title": "Cursed Lands North",
                "char_building": [None, "CursedForestTower", "WaterlocksKiln"],
                "patch_building": ["", "CursedForestTower", "WaterlocksKiln"],
                "world_bbox_override": (5.0, 72.0, 178.0, 198.0),
                "world_bbox_filter": (-300.0, 78.0, 300.0, 400.0),
            },
        ],
    },
    # West Act 2 (Reithwin Town + basements) on SCL_Main_A. Three
    # distinct worldspace cells:
    #   - Reithwin Town: main town (Tollhouse + Brewery + Hospital +
    #     Fishery + exterior).
    #   - Town Basement: separate cell at z~-750 with basement
    #     shadows + wraith.
    #   - HoH Morgue: House of Healing morgue + acid pit cell at z~-940.
    # 2-col x 2-row grid: town full-left, basement + morgue stacked right.
    # (apworld 0.4.5 reassigned the 39 LL-defense waves to last_light,
    # so they no longer need a sub-cell here.)
    "west_act2": {
        "level": "SCL_Main_A",
        "zones": [
            {
                "title": "Reithwin Town",
                "char_building": [None, "Tax", "Brewery", "Hospital", "Fishery"],
                "patch_building": ["", "Tax", "Brewery", "Hospital", "Fishery"],
                # Exclude basement + AcidPit outliers from the town bbox.
                "world_bbox_filter": (-300, -150, 200, 250),
                "cell": (0, 0, 1, 2),
            },
            {
                # Was "Town Basement". Every container in it is a "Mason's
                # Guild Basement" check, and apworld v0.7.1 moved its kills to
                # the Reithwin's Mason's Guild child region, so no chars route
                # here any more. Until 0.9.18 the frame was the bbox those
                # kills last rendered with, and the rooms north of it were a
                # "Mason's Guild Basement" zone on the Interiors map, overlapping
                # this panel. The frame now takes both.
                "title": "Mason's Guild Basement",
                "char_building": [None],
                "patch_building": [""],
                "world_bbox_filter": (60, -800, 200, -650),
                "world_bbox_override": (74.0, -775.0, 165.0, -662.0),
                "cell": (1, 0, 1, 1),
            },
            {
                # The frame takes the whole morgue: until 0.9.18 its south
                # rooms were a "House of Healing Morgue" zone on the Interiors
                # map, drawn on this panel too.
                "title": "HoH Morgue",
                "char_building": [None, "AcidPit"],
                "patch_building": ["", "AcidPit"],
                "world_bbox_filter": (0, -1000, 100, -900),
                "world_bbox_override": (-15.0, -1030.0, 110.0, -920.0),
                "cell": (1, 1, 1, 1),
            },
        ],
    },
    # Moonrise Towers on SCL_Main_A. Two zones:
    #   - Towers: Moonrise + Moonrise4 building cluster at z~-200 plus
    #     the courtyard exterior.
    #   - Dungeon: the prison / Z'rell quarters basement-style level at
    #     (~590, -650), placed in a separate worldmap cell on SCL even
    #     though it's in-game accessed from the Moonrise interior.
    "moonrise": {
        "level": "SCL_Main_A",
        "zones": [
            {
                "title": "Moonrise Towers",
                "char_building": [None, "Moonrise", "Moonrise4"],
                "patch_building": ["", "Moonrise", "Moonrise4"],
                "world_bbox_filter": (-300, -300, 0, -150),
                "cell": (0, 0, 1, 1),
            },
            {
                # The frame takes the prison dock to the north: until 0.9.18
                # it was a "Moonrise Towers Prison" zone on the Interiors map,
                # and the top of this panel drew it too.
                "title": "Towers Dungeon",
                "char_building": ["Dungeon"],
                "patch_building": ["Dungeon", ""],
                "world_bbox_filter": (500, -700, 700, -600),
                "world_bbox_override": (488.0, -716.0, 658.0, -548.0),
                "cell": (1, 0, 1, 1),
            },
        ],
    },
    # Gauntlet of Shar on SCL_Main_A. Single zone -- the gauntlet's
    # Silent Library, Soft Step trial, Self-Same trial, Yurgir fight,
    # and Balthazar's necromancer chamber are all one continuous
    # worldspace cluster on SCL. Cloaker + Displacer are mini-bosses on
    # the exterior approach (Shadow-Cursed Lands SE) and get pulled in
    # by the exterior bucket; Cursed Justiciar summons that the apworld
    # tags into shar_gauntlet but live at the Colony are overridden
    # back next to Balthazar via char_position_overrides (pin_overrides.json).
    "shar_gauntlet": {
        "level": "SCL_Main_A",
        "zones": [
            {
                "title": "Gauntlet of Shar",
                "char_building": [None, "Shar"],
                "patch_building": ["", "Shar"],
                # Restrict to the gauntlet cluster so the Cloaker /
                # Displacer exterior-tagged bosses don't drag the bbox
                # outward to their distant approach positions.
                "world_bbox_filter": (-900, -900, -600, -650),
                "cell": (0, 0, 1, 1),
            },
        ],
    },
    # Mindflayer Colony on SCL_Main_A. Single zone. Myrkul (S_MOO_Ketheric)
    # is cached at the Moonrise platform but the Colony Showdown goal
    # plays out at MFC_Arena; char_position_overrides (pin_overrides.json)
    # puts him there.
    "mindflayer": {
        "level": "SCL_Main_A",
        "zones": [
            {
                "title": "Mindflayer Colony",
                "char_building": [None, "MFC_Arena"],
                "patch_building": ["", "MFC_Arena"],
                "cell": (0, 0, 1, 1),
            },
        ],
    },
    # Last Light Inn apworld region: three zones on SCL_Main_A.
    #   - Last Light Inn (full left): the inn proper + Fist Marcus on
    #     the bridge approach (LastLightInn building + nearby exterior
    #     at z[100, 190]).
    #   - Defense (top right): 39 inn-assault wave chars that spawn on
    #     the beach north of the inn (z[190, 230]). apworld upstream
    #     reassigned these from west_act2 to last_light in 0.4.5.
    #   - Meenlock Cave (bottom right): hidden basement-style cavern
    #     at z~-700 with the 6 Meenlocks.
    "last_light": {
        "level": "SCL_Main_A",
        "zones": [
            {
                "title": "Last Light Inn",
                "char_building": [None, "LastLightInn"],
                "patch_building": ["", "LastLightInn"],
                "world_bbox_filter": (-200, 100, 100, 190),
                "cell": (0, 0, 1, 2),
            },
            {
                "title": "Defense",
                "char_building": [None],
                "patch_building": [""],
                "world_bbox_filter": (-100, 190, 0, 230),
                # apworld v0.7.1 moved this zone's kills to a child region, so no
                # chars route here any more; the override is the bbox it last
                # rendered with (as goblin_camp's Shattered Sanctum does).
                "world_bbox_override": (-90.5, 189.2, -28.1, 225.0),
                "cell": (1, 0, 1, 1),
            },
            {
                "title": "Meenlock Cave",
                "char_building": [None],
                "patch_building": [""],
                "world_bbox_filter": (-50, -720, 60, -670),
                # apworld v0.7.1 moved this zone's kills to a child region, so no
                # chars route here any more; the override is the bbox it last
                # rendered with (as goblin_camp's Shattered Sanctum does).
                "world_bbox_override": (3.2, -706.8, 40.7, -682.4),
                "cell": (1, 1, 1, 1),
            },
        ],
    },
    # Creche: 39 chars cluster at the Githyanki creche proper around
    # x~1340, z~-790. Two outlier chars at (~75, ~41) live at the monastery
    # entry trigger (Githyanki patrol that ambushes the player). We skip
    # those for the creche map -- they're not part of the creche worldspace.
    "creche": {
        "level": "CRE_Main_A",
        "zones": [
            {
                "title": "Creche Y'llek",
                "char_building": [None],
                "patch_building": [""],
                "world_bbox_filter": (1100, -1100, 1500, -500),
            },
        ],
    },
}

# BEGIN ACT3_REGION_DEFINITIONS (emitted from kill clusters; zone names are working names)
ACT3_REGION_DEFINITIONS = {
    "astral": {
        "level": "INT_Main_A",
        "zones": [
            {
                "title": 'Astral Plane',  # 6 kills
                "level": "INT_Main_A",
                "char_building": ["*"],
                "patch_building": ["*"],
                "world_bbox_override": (-204.8, -1207.6, -39.9, -1117.6),
                "world_bbox_filter": (-180.8, -1179.3, -63.8, -1145.8),
            },
        ],
    },
    "rivington": {
        "level": "BGO_Main_A",
        "zones": [
            {
                "title": 'Kidnapper Cave',  # 5 kills
                "level": "BGO_Main_A",
                "char_building": ["*"],
                "patch_building": ["*"],
                "world_bbox_override": (-268.3, 57.3, -178.3, 147.3),
                "world_bbox_filter": (-235.6, 89.7, -211.0, 115.0),
                "cell": (0, 0, 1, 2),
            },
            {
                "title": 'Circus',  # 4 kills
                "level": "BGO_Main_A",
                "char_building": ["*"],
                "patch_building": ["*"],
                "world_bbox_override": (-93.5, -78.1, -3.5, 11.9),
                "world_bbox_filter": (-67.9, -44.8, -29.0, -21.5),
                "cell": (1, 0, 1, 1),
            },
            {
                # Was "Outskirts". Its containers are all "Open Hand Temple"
                # checks; until 0.9.18 the temple's west rooms were a zone on
                # the Interiors map, drawn at the left of this panel too.
                "title": 'Open Hand Temple',  # 3 kills
                "level": "BGO_Main_A",
                "char_building": ["*"],
                "patch_building": ["*"],
                "world_bbox_override": (-20.0, -1075.0, 110.0, -965.0),
                "world_bbox_filter": (50.5, -1041.2, 75.7, -1015.7),
                "cell": (1, 1, 1, 1),
            },
        ],
    },
    "wyrms_crossing": {
        "level": "BGO_Main_A",
        "zones": [
            {
                "title": "Wyrm's Rock",  # 28 kills
                "level": "BGO_Main_A",
                "char_building": ["*"],
                "patch_building": ["*"],
                "world_bbox_override": (-55.1, 29.4, 47.1, 292.6),
                "world_bbox_filter": (-44.0, 73.6, 36.0, 248.4),
                "cell": (0, 0, 1, 2),
            },
            {
                "title": "Wyrm's Crossing",  # 5 kills
                "level": "BGO_Main_A",
                "char_building": ["*"],
                "patch_building": ["*"],
                "world_bbox_override": (12.2, -775.5, 102.2, -685.5),
                "world_bbox_filter": (39.8, -754.9, 74.5, -706.1),
                "cell": (1, 0, 1, 1),
            },
            {
                "title": 'Wyrmway',  # 3 kills
                "level": "BGO_Main_A",
                "char_building": ["*"],
                "patch_building": ["*"],
                "world_bbox_override": (586.0, -1034.4, 690.8, -944.4),
                "world_bbox_filter": (597.6, -999.9, 679.2, -979.0),
                "cell": (1, 1, 1, 1),
            },
        ],
    },
    "lower_city_east": {
        "level": "CTY_Main_A",
        "zones": [
            {
                "title": 'Lower City',  # 45 kills
                "level": "CTY_Main_A",
                "char_building": ["*"],
                "patch_building": ["*"],
                "world_bbox_override": (-334.1, -319.4, 172.5, 71.2),
                "world_bbox_filter": (-239.8, -249.0, 78.2, 0.8),
            },
        ],
    },
    # The outlying Lower City zones, shown as their own tab so the main
    # (Lower City Central's zone was dropped: it only framed the holding
    # spot of Figaro's doppelgangers, which pin_overrides.json now places.)
    # district above can fill its map. Pins here still belong to the
    # Lower City tab's checks (generate_pack.MAP_SPLITS).
    "lower_city_areas": {
        "level": "CTY_Main_A",
        "quest_panel": False,   # its quests stay on the Lower City map
        "zones": [
            {
                "title": 'Counting House Vault',  # 8 kills
                "level": "CTY_Main_A",
                "char_building": ["*"],
                "patch_building": ["*"],
                "world_bbox_override": (-757.4, 827.0, -667.4, 917.0),
                "world_bbox_filter": (-736.2, 844.5, -688.5, 899.5),
                "cell": (0, 0, 1, 1),
            },
            {
                "title": 'Murder Tribunal',  # 7 kills
                "level": "CTY_Main_A",
                "char_building": ["*"],
                "patch_building": ["*"],
                # Reaches west over the tribunal's west wing, which until
                # 0.9.18 was a second "Murder Tribunal" on the Interiors map.
                "world_bbox_override": (-1350.0, 435.0, -1226.0, 569.0),
                "world_bbox_filter": (-1304.0, 491.0, -1238.5, 516.2),
                "cell": (1, 0, 1, 1),
            },
            {
                "title": 'Lower City East',  # 4 kills
                "level": "CTY_Main_A",
                "char_building": ["*"],
                "patch_building": ["*"],
                "world_bbox_override": (1173.8, 751.4, 1263.8, 841.4),
                "world_bbox_filter": (1197.3, 781.7, 1240.3, 811.1),
                "cell": (0, 1, 2, 1),
            },
        ],
    },
    "lower_city_sewers": {
        "level": "CTY_Main_A",
        "zones": [
            {
                "title": 'Undercity Ruins',  # 35 kills
                "level": "CTY_Main_A",
                "char_building": ["*"],
                "patch_building": ["*"],
                "world_bbox_override": (-128.1, 1100.2, -38.1, 1190.2),
                "world_bbox_filter": (-101.0, 1125.2, -65.2, 1165.2),
                "cell": (0, 0, 1, 1),
            },
            {
                "title": 'Ancient Lair',  # 17 kills
                "level": "CTY_Main_A",
                "char_building": ["*"],
                "patch_building": ["*"],
                "world_bbox_override": (-1439.7, 14.3, -1349.7, 104.3),
                "world_bbox_filter": (-1415.9, 35.3, -1373.5, 83.3),
                "cell": (1, 0, 1, 1),
            },
            {
                "title": 'Sewers',  # 15 kills
                "level": "CTY_Main_A",
                "char_building": ["*"],
                "patch_building": ["*"],
                "world_bbox_override": (-354.8, 685.8, 64.2, 1074.7),
                "world_bbox_filter": (-278.6, 755.9, -12.1, 1004.6),
                "cell": (2, 0, 1, 1),
            },
            {
                "title": 'Mystic Carrion',  # 9 kills
                "level": "CTY_Main_A",
                "char_building": ["*"],
                "patch_building": ["*"],
                "world_bbox_override": (-38.7, -204.9, 51.3, -114.9),
                "world_bbox_filter": (-12.9, -177.5, 25.5, -142.3),
                "cell": (0, 1, 1, 1),
            },
            {
                "title": 'Temple of Bhaal',  # 8 kills
                "level": "CTY_Main_A",
                "char_building": ["*"],
                "patch_building": ["*"],
                "world_bbox_override": (12.3, 961.3, 102.3, 1051.3),
                "world_bbox_filter": (38.8, 987.3, 75.9, 1025.3),
                "cell": (1, 1, 1, 1),
            },
            {
                "title": "'Jaheira'",  # 1 kills
                "level": "CTY_Main_A",
                "char_building": ["*"],
                "patch_building": ["*"],
                "world_bbox_override": (-757.0, 823.0, -667.0, 913.0),
                "world_bbox_filter": (-722.0, 858.0, -702.0, 878.0),
                "cell": (2, 1, 1, 1),
            },
        ],
    },
    # Two pieces ~100 m apart (x -872..-852 and x -754..-721). One zone
    # framing both drew each at a fraction of the canvas, so each piece gets
    # its own zone.
    "elfsong_basement": {
        "level": "CTY_Main_A",
        "zones": [
            {
                "title": "Elfsong Basement (west)",
                "level": "CTY_Main_A",
                "char_building": ["*"],
                "patch_building": ["*"],
                "world_bbox_override": (-884.0, 503.0, -840.0, 560.0),
                "world_bbox_filter": (-877.0, 510.0, -847.0, 553.0),
                "cell": (0, 0, 1, 1),
            },
            {
                "title": "Elfsong Basement (east)",
                "level": "CTY_Main_A",
                "char_building": ["*"],
                "patch_building": ["*"],
                "world_bbox_override": (-766.0, 517.0, -709.0, 609.0),
                "world_bbox_filter": (-759.0, 524.0, -716.0, 602.0),
                "cell": (1, 0, 1, 1),
            },
        ],
    },
    "house_of_hope": {
        "level": "CTY_Main_A",
        "zones": [
            {
                "title": 'House of Hope',  # 40 kills
                "level": "CTY_Main_A",
                "char_building": ["*"],
                "patch_building": ["*"],
                "world_bbox_override": (-6544.0, 2838.0, -6418.5, 3033.6),
                "world_bbox_filter": (-6528.2, 2868.2, -6434.4, 3003.4),
            },
        ],
    },
    "sorcerous_sundries": {
        "level": "CTY_Main_A",
        "zones": [
            {
                "title": 'Sorcerous Sundries',  # 7 kills
                "level": "CTY_Main_A",
                "char_building": ["*"],
                "patch_building": ["*"],
                "world_bbox_override": (4920.0, 660.2, 5010.0, 750.2),
                "world_bbox_filter": (4950.0, 686.1, 4979.9, 724.3),
            },
        ],
    },
    "cazador": {
        "level": "CTY_Main_A",
        "zones": [
            {
                "title": 'Palace',  # 15 kills
                "level": "CTY_Main_A",
                "char_building": ["*"],
                "patch_building": ["*"],
                "world_bbox_override": (-1328.8, 951.9, -1238.8, 1041.9),
                "world_bbox_filter": (-1308.7, 973.2, -1258.9, 1020.6),
                "cell": (0, 0, 1, 1),
            },
            {
                "title": 'Ritual Room',  # 14 kills
                "level": "CTY_Main_A",
                "char_building": ["*"],
                "patch_building": ["*"],
                # Reaches south over the chapel, which until 0.9.18 was a
                # "UC Cazador Chapel" zone on the Interiors map.
                "world_bbox_override": (-2005.0, 820.0, -1880.0, 999.0),
                "world_bbox_filter": (-1953.1, 933.0, -1900.2, 971.9),
                "cell": (1, 0, 1, 1),
            },
        ],
    },
    "steel_watch_foundry": {
        "level": "CTY_Main_A",
        "zones": [
            {
                "title": 'Control Center',  # 13 kills
                "level": "CTY_Main_A",
                "char_building": ["*"],
                "patch_building": ["*"],
                "world_bbox_override": (-2000.3, 393.9, -1910.3, 483.9),
                "world_bbox_filter": (-1981.3, 410.3, -1929.3, 467.5),
                "cell": (0, 0, 1, 2),
            },
            {
                "title": 'Foundry',  # 9 kills
                "level": "CTY_Main_A",
                "char_building": ["*"],
                "patch_building": ["*"],
                "world_bbox_override": (-333.9, -193.5, -215.9, -103.5),
                "world_bbox_filter": (-319.6, -175.1, -230.2, -121.8),
                "cell": (1, 0, 1, 1),
            },
            {
                "title": 'Hellfire Watchers',  # 4 kills
                "level": "CTY_Main_A",
                "char_building": ["*"],
                "patch_building": ["*"],
                "world_bbox_override": (-1983.9, 161.2, -1893.9, 251.2),
                "world_bbox_filter": (-1953.2, 179.5, -1924.7, 232.9),
                "cell": (1, 1, 1, 1),
            },
        ],
    },
    "house_of_grief": {
        "level": "CTY_Main_A",
        "zones": [
            {
                "title": 'House of Grief',  # 20 kills
                "level": "CTY_Main_A",
                "char_building": ["*"],
                "patch_building": ["*"],
                # Takes the three Sharran grottos around the kills. Until
                # 0.9.18 they were zones on the Interiors map, while this map
                # drew the same rooms.
                "world_bbox_override": (-486.0, -1717.0, -278.0, -1572.0),
                "world_bbox_filter": (-431.0, -1672.7, -337.8, -1629.3),
            },
        ],
    },
    "iron_throne": {
        "level": "IRN_Main_A",
        "zones": [
            {
                "title": 'Iron Throne',  # 0 kills
                "level": "IRN_Main_A",
                "char_building": ["*"],
                "patch_building": ["*"],
                "world_bbox_override": (-80.0, -10.0, 65.0, 125.0),
                "world_bbox_filter": (-80.0, -10.0, 65.0, 125.0),
            },
        ],
    },
    "endgame": {
        "level": "END_Main",
        "zones": [
            {
                "title": 'High Hall',  # 38 kills
                "level": "END_Main",
                "char_building": ["*"],
                "patch_building": ["*"],
                "world_bbox_override": (197.9, 12.6, 367.5, 139.5),
                "world_bbox_filter": (222.8, 28.7, 342.6, 123.4),
                "cell": (0, 0, 1, 2),
            },
            {
                "title": 'Arcanists',  # 5 kills
                "level": "END_Main",
                "char_building": ["*"],
                "patch_building": ["*"],
                "world_bbox_override": (5514.0, 434.1, 5604.0, 524.1),
                "world_bbox_filter": (5538.9, 449.8, 5579.1, 508.3),
                "cell": (1, 0, 1, 1),
            },
            {
                "title": 'Lower City Invasion',  # 6 kills
                "level": "CTY_Main_A",
                "char_building": ["*"],
                "patch_building": ["*"],
                "world_bbox_override": (-314.0, -95.1, 241.1, 38.6),
                "world_bbox_filter": (-209.7, -77.6, 136.8, 21.1),
                "cell": (1, 1, 2, 1),
            },
            {
                "title": 'Netherbrain',  # 1 kills
                "level": "END_Main",
                "char_building": ["*"],
                "patch_building": ["*"],
                "world_bbox_override": (170.0, 4214.0, 260.0, 4304.0),
                "world_bbox_filter": (205.0, 4249.0, 225.0, 4269.0),
                "cell": (2, 0, 1, 1),
            },
        ],
    },
    # The Morphic Pool (BGO_MorphicPool_A containers, the intellect devourer
    # fight), the Endgame tab's second sub-tab (generate_pack.MAP_SPLITS).
    # Until 0.9.18 the devourers were a small panel on the Endgame map and the
    # pool around them two "Netherbrain" zones on its Interiors map, one of
    # them the same ground as the panel. Too tall for a panel: its own map.
    "endgame_morphic_pool": {
        "level": "END_Main",
        "quest_panel": False,   # its quests stay on the tab's first map
        "zones": [
            {
                "title": 'Morphic Pool',  # 22 kills
                "level": "END_Main",
                "char_building": ["*"],
                "patch_building": ["*"],
                "world_bbox_override": (-981.0, 3664.0, -873.0, 3844.0),
                "world_bbox_filter": (-949.6, 3741.6, -904.6, 3781.4),
            },
        ],
    },
}
REGION_DEFINITIONS.update(ACT3_REGION_DEFINITIONS)
# END ACT3_REGION_DEFINITIONS


# Most apworld kill entries are tagged `Kill-S_<level>_<creature>_<UUID>`
# (the S_ prefix is Larian's convention for spawned characters), but the
# Thaniel: Kill Mom / Kill Dad entries break the pattern -- they're
# `Kill-UNI_TWN_LiftingTheCurse_<Mom|Dad>Shadow_<UUID>`. Accept any prefix
# before the trailing UUID so future apworld additions in either style get
# picked up automatically.
KILL_RE = re.compile(r"^Kill-(.+?)_([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$")


# Containersanity zones. tools/plan_container_zones.py writes
# tools/container_zones.json from the apworld's container positions; it is
# applied here, at render time only, so the planner always reads the
# hand-maintained definitions above rather than its own output.
CONTAINER_ZONES_PATH = TOOLS / "container_zones.json"
# Interiors tabs: the canvas grows with the zone count so each cell stays
# at least this big (and the canvas at least the standard 960x640).
ANNEX_CELL_W, ANNEX_CELL_H = 240, 190


def apply_container_zones(defs: dict) -> dict:
    """Return a copy of `defs` with tools/container_zones.json applied."""
    import copy
    defs = copy.deepcopy(defs)
    if not CONTAINER_ZONES_PATH.is_file():
        return defs
    plan = json.loads(CONTAINER_ZONES_PATH.read_text(encoding="utf-8"))
    for slug, rd in plan.get("define", {}).items():
        defs.setdefault(slug, rd)
    for slug, by_title in plan.get("include", {}).items():
        for z in defs[slug]["zones"]:
            if z["title"] in by_title:
                z["world_bbox_include"] = tuple(by_title[z["title"]])
    for slug, extra in plan.get("extra_zones", {}).items():
        rd = defs[slug]
        grid = [z for z in rd["zones"] if z.get("inset") is None]
        cells = [tuple(z.get("cell") or (i, 0, 1, 1)) for i, z in enumerate(grid)]
        n_cols = max(c[0] + c[2] for c in cells)
        n_rows = max(c[1] + c[3] for c in cells)
        # New zones take a new right-hand column. Rows are subdivided so the
        # column splits evenly among them without moving existing zones.
        m = len(extra)
        for z, (c, r, cs, rs) in zip(grid, cells):
            z["cell"] = (c, r * m, cs, rs * m)
        for j, ez in enumerate(extra):
            z = {k: v for k, v in ez.items() if not k.startswith("_")}
            z["cell"] = (n_cols, j * n_rows, 1, n_rows)
            rd["zones"].append(z)
    for slug, ad in plan.get("annex", {}).items():
        rd = {k: v for k, v in ad.items() if k != "zones"}
        zones = [{k: v for k, v in z.items() if not k.startswith("_")} for z in ad["zones"]]
        n = len(zones)
        cols = max(1, math.ceil(math.sqrt(n * 1.5)))
        rows = math.ceil(n / cols)
        for i, z in enumerate(zones):
            z["cell"] = (i % cols, i // cols, 1, 1)
        w = max(CANVAS_W, cols * ANNEX_CELL_W)
        h = max(CANVAS_H, rows * ANNEX_CELL_H)
        rd["canvas"] = (w, h)
        rd["quest_panel"] = False
        rd["zones"] = zones
        defs[slug] = rd
    return defs


def load_apworld_indexes(apworld: Path) -> tuple[dict[str, str], dict[str, str]]:
    """Returns ({char_uuid: ap_location_name}, {ap_location_name: region_slug})."""
    src = (apworld / "bg3_locations.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    uuid_to_name: dict[str, str] = {}
    for n in ast.walk(tree):
        if not (isinstance(n, ast.Assign) and isinstance(n.value, ast.List)):
            continue
        for elt in n.value.elts:
            if not (isinstance(elt, ast.List) and len(elt.elts) >= 2):
                continue
            try:
                row = ast.literal_eval(elt)
            except Exception:
                continue
            if not (isinstance(row[0], str) and KILL_RE.match(row[0])):
                continue
            uid = KILL_RE.match(row[0]).group(2)
            rv = row[1]
            if isinstance(rv, list):
                if not rv:
                    continue
                name = rv[0]
            else:
                name = rv
            uuid_to_name.setdefault(uid, str(name))

    src2 = (apworld / "locationids.py").read_text(encoding="utf-8")
    tree2 = ast.parse(src2)
    name_to_region: dict[str, str] = {}
    for n in ast.walk(tree2):
        if isinstance(n, ast.Assign):
            for t in n.targets:
                if isinstance(t, ast.Name) and t.id == "LOCATION_NAME_ID_REGION":
                    # Index positionally: apworld v0.7.0 widened these rows
                    # to 4 fields (the trailing CharactersInLogic tag list).
                    for row in ast.literal_eval(n.value):
                        name_to_region[row[0]] = row[2]
    return uuid_to_name, name_to_region


def matches_building(value: str | None, want: list) -> bool:
    """Building-tag matcher. `want` is a list of accepted values where
    None matches a char/patch with empty/missing building, and strings
    match the literal building UUID. "*" matches anything -- use it for a
    zone framed by world_bbox_override, where the bbox already says what
    belongs and enumerating every interior tag would just be brittle."""
    norm = value if value else None
    for w in want:
        if w == "*":
            return True
        if w is None and norm is None:
            return True
        if isinstance(w, str) and w == "":
            if norm is None:
                return True
        elif isinstance(w, str) and norm == w:
            return True
    return False


def patch_bbox(p: dict) -> tuple[float, float, float, float]:
    return (p["world_x"] - p["world_w"] / 2,
            p["world_z"] - p["world_h"] / 2,
            p["world_x"] + p["world_w"] / 2,
            p["world_z"] + p["world_h"] / 2)


def render_zone(zone_world_bbox: tuple[float, float, float, float],
                patches: list[dict], vt_index: dict, dds_cache: Path,
                canvas_size: tuple[int, int]) -> Image.Image:
    """Render the patches into a single-zone canvas.

    Pipeline per patch:
      1. Optionally crop the source DDS to a generous padded bbox before
         resize, to keep intermediate images bounded (mega-patches are
         500+ megapixels; resizing the full thing is wasteful and
         hole-fill is gigabytes of RAM).
      2. Hole-fill the (possibly-cropped) source.
      3. Resize to its full canvas-pixel footprint.
      4. Clip the *resized* image to the canvas-visible rectangle and
         alpha_composite at a non-negative TL.

    Step 4 is the key bit. alpha_composite silently drops blits whose
    destination TL lands at large negative coords -- which happens any
    time a patch extends well outside the zone bbox (e.g. CRE_Main_A's
    1135x1172 floor-0 backdrop). By clipping the resized image to the
    on-canvas portion and pasting at non-negative coords we get the
    visible part of every patch, regardless of how far it overflows.

    Step 1 keeps the resize-then-clip math from blowing up for those
    same mega-patches. We crop with a padding factor so the resized
    image still contains pixels just outside the bbox -- needed so
    detail patches that sit on the edge (e.g. monastery building tiles
    extending slightly past the char-derived bbox) don't get sheared.
    """
    x0, z0, x1, z1 = zone_world_bbox
    cw, ch = canvas_size
    world_w = x1 - x0
    world_h = z1 - z0
    # Uniform scale that fits zone bbox into canvas while preserving aspect.
    scale = min(cw / world_w, ch / world_h)
    # Center within the canvas.
    used_w = world_w * scale
    used_h = world_h * scale
    off_x = (cw - used_w) / 2
    off_y = (ch - used_h) / 2

    # World-space crop window for source-DDS pre-crop. Padded outward
    # from the canvas-visible region so the resized image still has the
    # surrounding tile context (matters for patches whose chars sit near
    # the bbox edges -- without padding the building or terrain gets
    # sheared right at the pin). The padding is intentionally larger
    # than just the canvas-overhang area; large enough that small detail
    # patches are never source-cropped at all.
    crop_pad_world = max(world_w, world_h) * 0.5
    crop_x0 = x0 - crop_pad_world
    crop_z0 = z0 - crop_pad_world
    crop_x1 = x1 + crop_pad_world
    crop_z1 = z1 + crop_pad_world

    canvas = Image.new("RGBA", (cw, ch), (24, 24, 30, 255))
    # Draw order: lower floors first, then higher floors, with exterior
    # (building="") patches drawn LAST on top of any same-floor interior
    # tiles. The exterior tile shows the natural worldmap view (roofs,
    # courtyard, terrain); interior patches are vertical-cutaway slices
    # of the building used for floor pickers. For a top-down overworld
    # map we want the exterior on top so the player sees the same shape
    # they see in the game's worldmap, not the floor-N interior layout.
    def sort_key(pp):
        is_exterior = 1 if not pp.get("building") else 0
        return (pp["floor"], is_exterior, pp["world_w"] * pp["world_h"])
    for p in sorted(patches, key=sort_key):
        gtex = vt_index.get(p["texture_uuid"], {}).get("gtex")
        if not gtex:
            continue
        dds = dds_cache / f"{gtex}_0.dds"
        if not dds.is_file():
            continue
        try:
            with Image.open(dds) as im:
                img = im.convert("RGBA")
        except Exception:
            continue

        p_sw_x = p["world_x"] - p["world_w"] / 2
        p_sw_z = p["world_z"] - p["world_h"] / 2
        p_ne_x = p["world_x"] + p["world_w"] / 2
        p_ne_z = p["world_z"] + p["world_h"] / 2

        # Source-DDS pre-crop window: intersection of the patch's bbox
        # with the padded zone bbox. Skip the patch entirely if it
        # doesn't reach the visible area even with the padding.
        ix0 = max(p_sw_x, crop_x0)
        iz0 = max(p_sw_z, crop_z0)
        ix1 = min(p_ne_x, crop_x1)
        iz1 = min(p_ne_z, crop_z1)
        if ix1 <= ix0 or iz1 <= iz0:
            continue

        # When the source crop covers ~the whole patch, skip the crop step
        # to keep the code path equivalent to the old "resize the whole
        # patch" behavior for small detail patches.
        sw, sh = img.size
        small_patch = (ix0 <= p_sw_x + 0.001 and iz0 <= p_sw_z + 0.001
                       and ix1 >= p_ne_x - 0.001 and iz1 >= p_ne_z - 0.001)
        if small_patch:
            piece = img
            piece_world_w = p["world_w"]
            piece_world_h = p["world_h"]
            piece_sw_x = p_sw_x
            piece_ne_z = p_ne_z
        else:
            # Crop the DDS to the padded-bbox intersection. DDS pixel-Y is
            # top-down, world Z is bottom-up: image y=0 maps to world z=p_ne_z.
            src_left   = int((ix0 - p_sw_x) / p["world_w"] * sw)
            src_right  = int((ix1 - p_sw_x) / p["world_w"] * sw)
            src_top    = int((p_ne_z - iz1) / p["world_h"] * sh)
            src_bottom = int((p_ne_z - iz0) / p["world_h"] * sh)
            src_left   = max(0, min(sw - 1, src_left))
            src_right  = max(src_left + 1, min(sw, src_right))
            src_top    = max(0, min(sh - 1, src_top))
            src_bottom = max(src_top + 1, min(sh, src_bottom))
            piece = img.crop((src_left, src_top, src_right, src_bottom))
            piece_world_w = ix1 - ix0
            piece_world_h = iz1 - iz0
            piece_sw_x = ix0
            piece_ne_z = iz1

        piece = fill_interior_holes(piece)

        pw = max(1, int(round(piece_world_w * scale)))
        ph = max(1, int(round(piece_world_h * scale)))
        piece = piece.resize((pw, ph), Image.LANCZOS)

        # Place the resized piece on the canvas. tlx/tly are the SW-x +
        # NE-z corner of the piece in canvas pixel coords (Y-flipped).
        tlx = off_x + (piece_sw_x - x0) * scale
        tly = off_y + used_h - (piece_ne_z - z0) * scale

        # Clip the resized piece to the canvas-visible rectangle so the
        # final blit lands at non-negative coords. alpha_composite drops
        # blits silently when its dest is negative, so we MUST do this
        # clip ourselves rather than passing through a negative TL.
        vx0 = max(0, int(round(tlx)))
        vy0 = max(0, int(round(tly)))
        vx1 = min(cw, int(round(tlx)) + pw)
        vy1 = min(ch, int(round(tly)) + ph)
        if vx1 <= vx0 or vy1 <= vy0:
            continue
        sx0 = vx0 - int(round(tlx))
        sy0 = vy0 - int(round(tly))
        sx1 = sx0 + (vx1 - vx0)
        sy1 = sy0 + (vy1 - vy0)
        visible = piece.crop((sx0, sy0, sx1, sy1))
        canvas.alpha_composite(visible, (vx0, vy0))
    return canvas, (off_x, off_y, scale)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("region", help="apworld region slug, e.g. goblin_camp")
    p.add_argument("--apworld", type=Path, required=True,
                   help="Path to the BG3 apworld checkout's worlds/bg3 dir.")
    p.add_argument("--dds-cache", type=Path,
                   default=Path(os.environ.get("BG3_TEXTURE_CACHE", "")
                                 or (TOOLS / "_texture_work" / "extracted")),
                   help="Path to the extracted Granite VT DDS root "
                        "(contains <hash>_0.dds files). Defaults to "
                        "tools/_texture_work/extracted/ or $BG3_TEXTURE_CACHE.")
    args = p.parse_args(argv)

    dds_cache: Path = args.dds_cache

    defs = apply_container_zones(REGION_DEFINITIONS)
    if args.region not in defs:
        print(f"[err] no zone definition for region {args.region!r}")
        return 1
    rd = defs[args.region]
    canvas_w, canvas_h = rd.get("canvas", (CANVAS_W, CANVAS_H))
    level = rd["level"]

    cache = json.loads((TOOLS / "bg3_npc_data.json").read_text(encoding="utf-8"))
    overrides = P.load_overrides(PACK)
    # Inject synthetic chars + apply position/building overrides on the
    # loaded cache. Source: tools/pin_overrides.json. In-memory mutations
    # only -- never written back to bg3_npc_data.json.
    P.apply_overrides_to_cache(cache, overrides, verbose=True)
    vt_index = json.loads((TOOLS / "vt_index.json").read_text(encoding="utf-8"))
    uuid_to_name, name_to_region = load_apworld_indexes(args.apworld)

    # Set of levels referenced by any zone (default level + per-zone overrides).
    needed_levels = {level} | {z.get("level", level) for z in rd["zones"]}

    # Collect chars in this region across all levels referenced by zones.
    # Zone-level filtering happens in the per-zone loop below.
    region_chars: list[tuple[str, dict]] = []  # (ap_name, char)
    for uuid, c in cache["characters"].items():
        if c.get("level") not in needed_levels or not c.get("position"):
            continue
        name = uuid_to_name.get(uuid)
        if name is None or name_to_region.get(name) != args.region:
            continue
        region_chars.append((name, c))
    print(f"[info] {args.region}: {len(region_chars)} kill chars across {sorted(needed_levels)}")

    zones_runtime = []
    for z in rd["zones"]:
        z_level = z.get("level", level)
        chars = [(n, c) for (n, c) in region_chars
                 if c.get("level") == z_level
                    and matches_building(c.get("building"), z["char_building"])]
        # Optional spatial filter for zones whose chars share a building tag
        # (e.g. all <ext>) but live in distinct world areas. Two clusters
        # of <ext> chars need bbox-based separation; building tag alone
        # isn't enough.
        bbox_filter = z.get("world_bbox_filter")
        if bbox_filter is not None:
            fx0, fz0, fx1, fz1 = bbox_filter
            chars = [(n, c) for (n, c) in chars
                     if fx0 <= c["position"][0] <= fx1
                        and fz0 <= c["position"][2] <= fz1]
        xs = [c["position"][0] for _, c in chars]
        zs = [c["position"][2] for _, c in chars]
        bbox_override = z.get("world_bbox_override")
        # A zone with no kill chars is still renderable as long as it says
        # where it is. Quest-only areas (e.g. the Zhentarim Hideout, whose
        # apworld checks are all questsanity) have nothing to derive a bbox
        # from, so they must supply world_bbox_override explicitly.
        if not xs and bbox_override is None:
            print(f"[warn] zone {z['title']!r} has 0 chars and no "
                  f"world_bbox_override; skipping")
            continue
        if bbox_override is not None:
            zone_bbox = tuple(bbox_override)
        else:
            x0, x1 = min(xs), max(xs)
            z0, z1 = min(zs), max(zs)
            pad_w = max(1.0, x1 - x0) * ZONE_PAD_FRAC
            pad_h = max(1.0, z1 - z0) * ZONE_PAD_FRAC
            zone_bbox = (x0 - pad_w, z0 - pad_h, x1 + pad_w, z1 + pad_h)
        # The frame before Containersanity widening, recorded so the planner
        # can re-plan from it (see apply_container_zones).
        base_bbox = zone_bbox
        inc = z.get("world_bbox_include")
        if inc is not None:
            zone_bbox = (min(zone_bbox[0], inc[0]), min(zone_bbox[1], inc[1]),
                         max(zone_bbox[2], inc[2]), max(zone_bbox[3], inc[3]))

        patches = [pp for pp in cache["patches"][z_level]
                   if matches_building(pp["building"], z["patch_building"])]
        # Optional patch-floor filter. Use when two patches share the
        # same building tag and overlap spatially (e.g. Nautiloid's
        # floor-0 lower deck vs floor-1 helm, both tagged "Nautiloid"
        # and covering each other's xz area). Default = any floor.
        floor_filter = z.get("patch_floors")
        if floor_filter is not None:
            patches = [pp for pp in patches if pp["floor"] in floor_filter]
        # Optional explicit exclusion of specific patches by UUID -- for
        # patches that are out-of-date or otherwise should not render.
        skip_uuids = set(z.get("patch_skip_uuids", []) or [])
        if skip_uuids:
            patches = [pp for pp in patches if pp.get("uuid") not in skip_uuids]
        # Restrict to patches that overlap this zone's bbox.
        def overlaps(p, bb=zone_bbox):
            pbb = patch_bbox(p)
            return not (pbb[2] < bb[0] or pbb[0] > bb[2] or pbb[3] < bb[1] or pbb[1] > bb[3])
        patches = [pp for pp in patches if overlaps(pp)]
        print(f"  zone {z['title']:20s} {len(chars):>3d} chars, {len(patches):>3d} patches, "
              f"bbox x[{zone_bbox[0]:.0f},{zone_bbox[2]:.0f}] z[{zone_bbox[1]:.0f},{zone_bbox[3]:.0f}]")
        zones_runtime.append({"def": z, "chars": chars, "patches": patches, "bbox": zone_bbox,
                              "base_bbox": base_bbox})

    if not zones_runtime:
        print(f"[err] no zones with chars")
        return 1

    # Layout: zones placed in a grid above a bottom quest panel. If a zone
    # carries a `cell` tuple it's (col, row, colspan, rowspan); otherwise
    # it gets the default 1-zone-per-column row=0 layout (preserves the
    # behavior of goblin_camp / grymforge / blighted_village / creche
    # which haven't migrated to cells). Grid dimensions = max extent
    # across all zones' cells.
    # Interiors tabs hold no quests, so they skip the quest strip.
    quest_h = int(round(canvas_h * QUEST_PANEL_FRAC)) if rd.get("quest_panel", True) else 0
    zones_area_h = canvas_h - quest_h
    final = Image.new("RGBA", (canvas_w, canvas_h), (18, 18, 22, 255))
    final_draw = ImageDraw.Draw(final)

    # Zones carrying an `inset` are drawn as a cutout on top of the grid
    # rather than taking a grid cell of their own -- for a small area that
    # reads better as a corner callout than as an equal-sized panel (e.g.
    # the Zhentarim Hideout over Waukeen's Rest). They are excluded from
    # the grid sizing below and composited last so they land on top.
    grid_zones = [zr for zr in zones_runtime if zr["def"].get("inset") is None]
    inset_zones = [zr for zr in zones_runtime if zr["def"].get("inset") is not None]
    if not grid_zones:
        print("[err] every zone is an inset; need at least one grid zone")
        return 1

    # Resolve each zone's cell, then derive the grid dimensions.
    resolved_cells: list[tuple[int, int, int, int]] = []
    for i, zr in enumerate(grid_zones):
        cell = zr["def"].get("cell")
        if cell is None:
            cell = (i, 0, 1, 1)
        resolved_cells.append(tuple(cell))
    n_cols = max(c[0] + c[2] for c in resolved_cells)
    n_rows = max(c[1] + c[3] for c in resolved_cells)
    # Per-cell pixel sizes (equal split with gaps between cells).
    cell_w = (canvas_w - (n_cols - 1) * ZONE_GAP_PX) // n_cols
    cell_h = (zones_area_h - (n_rows - 1) * ZONE_GAP_PX) // n_rows

    # Per-zone projection metadata for projections.json. Each zone records
    # the world bbox actually rendered (post auto-compute / override) and
    # the canvas rect it occupies. Pack-time pin computation re-projects
    # chars through the same math.
    zone_projs: list[dict] = []

    for zr, (col, row, colspan, rowspan) in zip(grid_zones, resolved_cells):
        origin_x = col * (cell_w + ZONE_GAP_PX)
        origin_y = row * (cell_h + ZONE_GAP_PX) + ZONE_LABEL_HEIGHT
        zone_w_px = cell_w * colspan + (colspan - 1) * ZONE_GAP_PX
        zone_h_px = cell_h * rowspan + (rowspan - 1) * ZONE_GAP_PX - ZONE_LABEL_HEIGHT

        sub_canvas, _off_xy_scale = render_zone(
            zr["bbox"], zr["patches"], vt_index, dds_cache, (zone_w_px, zone_h_px),
        )
        final.alpha_composite(sub_canvas, (origin_x, origin_y))

        # Label bar sits at the cell's top edge.
        label_top = row * (cell_h + ZONE_GAP_PX)
        final_draw.rectangle(
            (origin_x, label_top, origin_x + zone_w_px - 1,
             label_top + ZONE_LABEL_HEIGHT - 1),
            fill=(40, 40, 50, 255),
        )
        final_draw.text((origin_x + 4, label_top + 1), zr["def"]["title"],
                        fill=(255, 255, 255, 255))

        zone_level = zr["def"].get("level", level)
        zone_proj: dict = {
            "title": zr["def"]["title"],
            "level": zone_level,
            "char_building": list(zr["def"]["char_building"]),
            "patch_building": list(zr["def"]["patch_building"]),
            "world_bbox": [float(v) for v in zr["bbox"]],
            "world_bbox_base": [float(v) for v in zr["base_bbox"]],
            "canvas_rect": [origin_x, origin_y, zone_w_px, zone_h_px],
        }
        if zr["def"].get("patch_floors") is not None:
            zone_proj["patch_floors"] = list(zr["def"]["patch_floors"])
        if zr["def"].get("source_tab"):
            zone_proj["source_tab"] = zr["def"]["source_tab"]
        # world_bbox_filter restricts which chars route to this zone when
        # multiple zones share the same (level, char_building) -- e.g.
        # last_light's three zones all accept building=null but live at
        # different z positions on SCL_Main_A. Pin computation needs this
        # to disambiguate, so persist it.
        if zr["def"].get("world_bbox_filter") is not None:
            zone_proj["world_bbox_filter"] = [
                float(v) for v in zr["def"]["world_bbox_filter"]
            ]
        zone_projs.append(zone_proj)

    # Inset zones: composited last so they sit above the grid. `inset` is
    # (x_frac, y_frac, w_frac, h_frac) of the zones area, measured from the
    # top-left of the canvas. A 2px border plus a label bar makes the
    # cutout read as a callout rather than as part of the map underneath.
    for zr in inset_zones:
        fx, fy, fw, fh = zr["def"]["inset"]
        ins_w = int(round(canvas_w * fw))
        ins_h = int(round(zones_area_h * fh))
        origin_x = int(round(canvas_w * fx))
        origin_y = int(round(zones_area_h * fy)) + ZONE_LABEL_HEIGHT
        body_h = ins_h - ZONE_LABEL_HEIGHT

        sub_canvas, _ = render_zone(
            zr["bbox"], zr["patches"], vt_index, dds_cache, (ins_w, body_h),
        )
        final.alpha_composite(sub_canvas, (origin_x, origin_y))

        label_top = origin_y - ZONE_LABEL_HEIGHT
        final_draw.rectangle(
            (origin_x, label_top, origin_x + ins_w - 1,
             label_top + ZONE_LABEL_HEIGHT - 1),
            fill=(40, 40, 50, 255),
        )
        final_draw.text((origin_x + 4, label_top + 1), zr["def"]["title"],
                        fill=(255, 255, 255, 255))
        # Outline the whole cutout (label bar + body).
        final_draw.rectangle(
            (origin_x, label_top, origin_x + ins_w - 1, origin_y + body_h - 1),
            outline=(255, 255, 255, 220), width=2,
        )

        zone_proj = {
            "title": zr["def"]["title"],
            "level": zr["def"].get("level", level),
            "char_building": list(zr["def"]["char_building"]),
            "patch_building": list(zr["def"]["patch_building"]),
            "world_bbox": [float(v) for v in zr["bbox"]],
            "world_bbox_base": [float(v) for v in zr["base_bbox"]],
            "canvas_rect": [origin_x, origin_y, ins_w, body_h],
        }
        if zr["def"].get("patch_floors") is not None:
            zone_proj["patch_floors"] = list(zr["def"]["patch_floors"])
        if zr["def"].get("world_bbox_filter") is not None:
            zone_proj["world_bbox_filter"] = [
                float(v) for v in zr["def"]["world_bbox_filter"]
            ]
        zone_projs.append(zone_proj)

    # Paint the quest panel strip at the bottom of the canvas.
    quest_top = canvas_h - quest_h
    if quest_h:
        final_draw.rectangle((0, quest_top, canvas_w - 1, canvas_h - 1),
                             fill=(28, 24, 24, 255))
        final_draw.line((0, quest_top, canvas_w - 1, quest_top),
                        fill=(255, 255, 255, 200), width=1)
        final_draw.text((10, quest_top + 6), "Quests",
                        fill=(255, 255, 255, 220))

    out_png = PACK / "images" / "maps" / f"{args.region}.png"
    final.save(out_png)
    print(f"[done] wrote {out_png}")

    region_proj = {
        "canvas": [canvas_w, canvas_h],
        "zones": zone_projs,
    }
    proj_path = P.upsert_region_projection(PACK, args.region, region_proj)
    print(f"[done] updated {proj_path} ({len(zone_projs)} zones in '{args.region}')")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
