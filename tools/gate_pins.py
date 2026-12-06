"""Lock pins: the objects the mod blocks until a BlockEntrances gate item arrives.

tools/gate_objects.json (from tools/build_gate_data.py) lists every door, hatch,
teleporter and panel in the mod's gate table with its level position. This
module routes each one onto a region map and builds a pin for it:

  - shown only when the slot has BlockEntrances on (and Show Locks is on);
  - red while the gate is missing, hidden once it arrives;
  - its popup hosts the gate item, so clicking it toggles the gate by hand.

The Moonlight Towers gate is one progressive item whose three tiers unlock
different doors. A hosted item only knows "have / don't have", so tiers 2 and
3 host helper toggles (gate_moonlight_tier2/3) that scripts/locks.lua keeps in
step with the counter. Hiding uses the counter directly ("code:n").
"""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path

SHAPE = "triangle"      # PopTracker 0.36+; older versions draw the map default
PIN_FRAC = 0.9

MOONLIGHT = "gate_progressive_moonlight_towers"
MOONLIGHT_HOSTED = {1: MOONLIGHT, 2: "gate_moonlight_tier2", 3: "gate_moonlight_tier3"}

# Tabs a gate's objects are expected on. Breaks ties when an object sits inside
# zones of several tabs, and supplies the tab when it sits outside every zone
# (the pin is then clamped to the nearest of that tab's zones).
GATE_TABS = {
    "Gate-ExitNautiloid": ("tutorial",),
    "Gate-WithersCrypt": ("beach", "crypt", "act1_interiors"),
    "Gate-RuinedVillageWell": ("blighted_village",),
    "Gate-GoblinCamp": ("goblin_camp",),
    "Gate-Underdark": ("blighted_village", "goblin_camp"),
    "Gate-HagsFireplace": ("hag", "act1_interiors"),
    "Gate-ZhentarimBasement": ("waukeen",),
    "Gate-Grymforge": ("underdark",),
    "Gate-MountainPass": ("goblin_camp", "monastery", "waukeen"),
    "Gate-Creche": ("monastery", "creche"),
    "Gate-Act2": ("grymforge", "monastery"),
    "Gate-LastLightBasement": ("last_light",),
    "Gate-ReithwinsMasonsGuild": ("west_act2",),
    "Gate-SharTrials": ("west_act2", "shar_gauntlet"),
    "Gate-ProgressiveMoonlightTowers-0": ("moonrise",),
    "Gate-ProgressiveMoonlightTowers-1": ("moonrise",),
    "Gate-ProgressiveMoonlightTowers-2": ("moonrise", "mindflayer"),
    "Gate-Act3": ("mindflayer", "west_act2"),
    "Gate-LowerCityEast": ("wyrms_crossing",),
    "Gate-CazadorPalace": ("cazador", "lower_city_east"),
    "Gate-Endgame": ("lower_city_sewers",),
}
# Tabs never used for a lock: the Endgame tab redraws Lower City for the
# invasion, so a Lower City door would otherwise land there too.
EXCLUDED_TABS = {"endgame"}
# (tab, zone title) for objects the zone boxes can't place: zones on different
# floors overlap in plan, and the helm panel is on the Helm's deck.
ZONE_OVERRIDES = {
    "S_TUT_Helm_ControlPanel": ("tutorial", "Helm"),
}


def load_gate_objects(pack_root: Path) -> list[dict]:
    p = pack_root / "tools" / "gate_objects.json"
    if not p.is_file():
        return []
    return json.loads(p.read_text(encoding="utf-8"))["objects"]


def gate_item_names(apworld: Path) -> dict[str, str]:
    """{"Gate-ExitNautiloid": "Nautiloid Control Panel", ...} from the apworld's items.py."""
    src = (apworld / "items.py").read_text(encoding="utf-8")
    out = {}
    for m in re.finditer(r'\[\s*("(?:[^"\\]|\\.)*")\s*,\s*"(Gate-[A-Za-z0-9]+)"', src):
        out[m.group(2)] = ast.literal_eval(m.group(1))
    return out


def tracker_code(item_name: str) -> str:
    """The pack's toggle code for a gate item: "Reithwin's Mason's Guild" ->
    gate_reithwins_masons_guild, "Act 2" -> gate_act2 (the pack's spelling)."""
    slug = re.sub(r"[^a-z0-9]+", "_", item_name.lower().replace("'", "")).strip("_")
    return "gate_" + re.sub(r"^act_(\d)$", r"act\1", slug)


def _root(level: str) -> str:
    """The root level whose world space a level's map zones are drawn in."""
    if level.startswith(("CTY_", "BGH_", "BGO_UC_", "BGO_Elfsong")):
        return "CTY_Main_A"
    for pre, root in (("BGO_", "BGO_Main_A"), ("SCL_", "SCL_Main_A"), ("WLD_", "WLD_Main_A")):
        if level.startswith(pre):
            return root
    return level


def _gate_rule(gate: str, base_code: str) -> tuple[str, str]:
    """(hosted item, rule that is true once the gate is open) for one gate key."""
    m = re.match(r"Gate-ProgressiveMoonlightTowers-(\d+)$", gate)
    if m:
        tier = int(m.group(1)) + 1
        return MOONLIGHT_HOSTED[tier], f"{MOONLIGHT}:{tier}"
    return base_code, base_code


def route(objects: list[dict], projections: dict, world_xz, map_splits: dict[str, tuple[str, str]],
          known_tabs: set[str]) -> tuple[list[dict], list[str]]:
    """Place each object in one zone. Returns (placed, unplaced descriptions).

    placed: {"obj", "x", "z", "tab", "zone"}, tab being the location tab that
    owns the pin (a split's secondary map belongs to its parent tab)."""
    secondary = {sec: parent for parent, (sec, _n) in map_splits.items()}
    regions = projections.get("regions", {})
    placed, unplaced = [], []
    for o in objects:
        x, z = world_xz([0, o["uuid"], o["inst"], o["level"], "", "", "", "", o["x"], o["y"], o["z"]])
        root = _root(o["level"])
        prefer = GATE_TABS.get(o["gate"], ())
        pick = None
        if o["inst"] in ZONE_OVERRIDES:
            tab, title = ZONE_OVERRIDES[o["inst"]]
            pick = (tab, next(zn for zn in regions[tab]["zones"] if zn["title"] == title))
        else:
            cands = []
            for tab, rd in regions.items():
                if tab in EXCLUDED_TABS and o["gate"] != "Gate-Endgame":
                    continue
                for zn in rd.get("zones", []):
                    if zn.get("level", rd.get("level")) != root:
                        continue
                    b, f = zn["world_bbox"], zn.get("world_bbox_filter")
                    if b[0] <= x <= b[2] and b[1] <= z <= b[3]:
                        owner = secondary.get(tab, tab)
                        in_filter = bool(f) and f[0] <= x <= f[2] and f[1] <= z <= f[3]
                        cands.append(((owner not in prefer, not in_filter,
                                       (b[2] - b[0]) * (b[3] - b[1])), tab, zn))
            if cands:
                cands.sort(key=lambda c: c[0])
                pick = (cands[0][1], cands[0][2])
            else:
                # Outside every zone: clamp to the nearest zone of a tab the gate belongs on.
                best = None
                for tab in prefer:
                    for zn in regions.get(tab, {}).get("zones", []):
                        if zn.get("level", regions[tab].get("level")) != root:
                            continue
                        b = zn["world_bbox"]
                        dx = max(b[0] - x, 0.0, x - b[2])
                        dz = max(b[1] - z, 0.0, z - b[3])
                        d = dx * dx + dz * dz
                        if best is None or d < best[0]:
                            best = (d, tab, zn)
                if best is not None and best[0] <= 120.0 ** 2:
                    pick = (best[1], best[2])
        if pick is None:
            unplaced.append(f"{o['gate']} {o['inst']} ({o['level']} {x:.0f},{z:.0f})")
            continue
        tab, zn = pick
        owner = secondary.get(tab, tab)
        if owner not in known_tabs:
            unplaced.append(f"{o['gate']} {o['inst']}: tab {owner!r} unknown")
            continue
        placed.append({"obj": o, "x": x, "z": z, "map": tab, "tab": owner, "zone": zn})
    return placed, unplaced


def build_lock_children(placed: list[dict], gate_names: dict[str, str], valid_codes: set[str],
                        project, free_pixel, map_dims_for, map_size_for, used_xy: dict[str, set],
                        sanitize) -> dict[str, list[dict]]:
    """{tab: [location child, ...]}. One pin per physical object: an object two
    gates lock (the village well) gets one pin that either gate opens."""
    by_obj: dict[tuple, dict] = {}
    for p in placed:
        o = p["obj"]
        key = (p["tab"], p["map"], round(p["x"]), round(p["z"]), o["label"])
        ent = by_obj.setdefault(key, {**p, "gates": []})
        if o["gate"] not in ent["gates"]:
            ent["gates"].append(o["gate"])

    out: dict[str, list[dict]] = {}
    names: dict[str, dict[str, int]] = {}
    for key in sorted(by_obj, key=lambda k: (k[0], k[4], k[2], k[3])):
        ent = by_obj[key]
        hosted, opened, titles = [], [], []
        for g in ent["gates"]:
            base = re.sub(r"-\d+$", "", g)
            code = tracker_code(gate_names[base])
            h, rule = _gate_rule(g, code)
            for c in (h, rule.split(":")[0]):
                if c not in valid_codes:
                    raise SystemExit(f"[FAIL] lock pin {ent['obj']['inst']}: no tracker item {c!r}")
            hosted.append(h)
            opened.append(rule)
            m = re.match(r"Gate-ProgressiveMoonlightTowers-(\d+)$", g)
            titles.append(f"Moonlight Towers {int(m.group(1)) + 1}" if m else gate_names[base])
        mp = ent["map"]
        w, h = map_dims_for(mp)
        x, y = project(ent["x"], ent["z"], ent["zone"])
        x, y = int(round(max(1, min(w - 2, x)))), int(round(max(1, min(h - 2, y))))
        used = used_xy.setdefault(mp, set())
        x, y = free_pixel(x, y, used, w, h)
        used.add((x, y))
        label = sanitize(ent["obj"]["label"])
        base_name = f"Locked: {' / '.join(titles)} — {label}"
        n = names.setdefault(ent["tab"], {}).get(base_name, 0) + 1
        names[ent["tab"]][base_name] = n
        child = {
            "name": base_name if n == 1 else f"{base_name} #{n}",
            "sections": [{"name": label, "hosted_item": ",".join(dict.fromkeys(hosted)), "item_count": 0}],
            "visibility_rules": ["block_entrances,show_locks"],
            # Red while locked: every rule here is false until a gate opens,
            # and the pin hides at that moment.
            "access_rules": list(dict.fromkeys(opened)),
            "map_locations": [{
                "map": mp, "x": x, "y": y,
                "size": max(8, int(round(map_size_for(mp) * PIN_FRAC))),
                "shape": SHAPE,
                "force_invisibility_rules": list(dict.fromkeys(opened)),
            }],
        }
        out.setdefault(ent["tab"], []).append(child)
    return out
