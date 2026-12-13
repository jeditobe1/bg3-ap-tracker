"""Overworld pins, one per area: every zone of a tab's maps (its main map and its
sub-tab maps, such as Interiors) gets its own pin on the act's overworld.

An area's pin lists what its zone holds. To keep the popups short, a kind of
check with more than NAMED_MAX entries is folded into count lines, one per
distinct rule ("Kills 14", "Chests & bags (Goblin Camp) 120"). Containers are
always counted, never named. A folded line is a section with its own
item_count; the autotracker counts it down as its checks are cleared
(AP_LOCATION_ID_TO_AGGREGATE in scripts/autotracking_generated.lua). Checks
listed under another region (a hosted container, a hosted kill) keep their own
rules, so they are always named, as refs to their own section.

Where a pin goes:
  - A zone on the overworld's own level whose checks sit on the overworld art
    goes at the centre of those checks.
  - Anything else (a cellar or cave stored off the surface, a tab on another
    level) goes on a ring around the tab's primary area. For a tab with nothing
    on the surface that is the region pin generate_pack.compute_pin_outputs has
    always computed (kill centroid or tools/pin_overrides.json); when that pin is
    a hand-placed callout off the map, the areas sit in a row beside it.
The tab's quests (they sit in its bottom panel, not in a zone) join its
primary area: among the surface zones of its own map (else all its own
zones), the one named like the tab, else the one with the most checks.
An Interiors map with COLLAPSE_MIN or more underground areas gets one pin.
"""
from __future__ import annotations

import math
import re
from collections import defaultdict
from pathlib import Path

from PIL import Image

NAMED_MAX = 8       # more checks of one kind than this become count lines
RING_FACTOR = 1.25  # smallest ring radius, in pin sizes
COLLAPSE_MIN = 7    # an Interiors map with this many underground areas gets one pin
LANDMASS_FRAC = 0.2 # art regions at least this share of the largest count as surface
MASK_STEP = 4       # landmass mask resolution, in overworld pixels
KIND_LABEL = {"kill": "Kills", "quest": "Quests", "chest": "Chests & bags", "clutter": "Clutter"}
KIND_VIS = {
    "kill": "killsanity,show_kills",
    "quest": "questsanity,show_quests",
    "chest": "containersanity,show_containers",
    "clutter": "containersanity,show_containers,show_clutter",
}
KIND_IMG = {
    "quest": ("images/items/quest_marker_unopened.png", "images/items/quest_marker_opened.png"),
    "chest": ("images/items/container_chest.png", "images/items/container_chest_opened.png"),
    "clutter": ("images/items/container_chest.png", "images/items/container_chest_opened.png"),
}


def _kind(child: dict) -> str | None:
    vis = " ".join(child.get("visibility_rules", []))
    if "killsanity" in vis:
        return "kill"
    if "questsanity" in vis:
        return "quest"
    if "show_clutter" in vis:
        return "clutter"
    if "containersanity" in vis:
        return "chest"
    return None


def _zone_at(zones: list[dict], x: float, y: float) -> int | None:
    for i, z in enumerate(zones):
        cx, cy, cw, ch = z["canvas_rect"]
        if cx <= x <= cx + cw and cy <= y <= cy + ch:
            return i
    return None


def _canvas_to_world(px: float, py: float, zone: dict) -> tuple[float, float]:
    """Inverse of project.project_world_xz_in_zone (without its clamp)."""
    wx0, wz0, wx1, wz1 = zone["world_bbox"]
    cx0, cy0, cw, ch = zone["canvas_rect"]
    ww, wh = max(1e-6, wx1 - wx0), max(1e-6, wz1 - wz0)
    s = min(cw / ww, ch / wh)
    off_x, off_y = (cw - ww * s) / 2, (ch - wh * s) / 2
    return wx0 + (px - cx0 - off_x) / s, wz0 + (off_y + wh * s - (py - cy0)) / s


def _landmass(img: Image.Image) -> tuple[set, int]:
    """Cells (at MASK_STEP resolution) of the overworld's main landmasses. An
    overworld image also carries the art of sub-levels stored around the
    surface (Act 3's basements); those small islands are not the surface."""
    bg = img.getpixel((2, 2))
    w, h = img.width // MASK_STEP, img.height // MASK_STEP
    small = img.resize((w, h), Image.NEAREST)
    px = small.load()
    art = {(x, y) for y in range(h) for x in range(w)
           if sum(abs(a - b) for a, b in zip(px[x, y], bg)) > 30}
    comps, seen = [], set()
    for start in art:
        if start in seen:
            continue
        comp, stack = [], [start]
        seen.add(start)
        while stack:
            x, y = stack.pop()
            comp.append((x, y))
            for nb in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
                if nb in art and nb not in seen:
                    seen.add(nb)
                    stack.append(nb)
        comps.append(comp)
    biggest = max((len(c) for c in comps), default=0)
    keep = set()
    for c in comps:
        if len(c) >= LANDMASS_FRAC * biggest:
            keep.update(c)
    return keep, MASK_STEP


def _rule_label(rule: str | None, gate_names: dict[str, str]) -> str:
    """'level_fragment:8,gate_goblin_camp' -> 'Goblin Camp'."""
    if not rule:
        return ""
    names, level = [], None
    for term in rule.split(","):
        term = term.strip()
        m = re.fullmatch(r"level_fragment:(\d+)", term)
        if m:
            level = int(m.group(1))
        elif term:
            names.append(gate_names.get(term.split(":")[0], term))
    return ", ".join(names) if names else (f"level {level}" if level is not None else "")


def build(payload: list, proj: dict, overworld_pins: dict, pack_root: Path, *,
          display_names: dict[str, str], region_order: list[str],
          sub_map_parent: dict[str, str], region_to_overworld: dict[str, str],
          code_to_lid: dict[str, int], gate_names: dict[str, str],
          pin_size_for, sanitize, sub_map_title: dict[str, str]) -> dict[int, str]:
    """Insert the area pins into `payload` (each tab's region entry gets one
    child per area, first). Returns {location id: count-line section code} for
    the checks folded into count lines."""
    import project as P

    regions = proj.get("regions", {})
    by_display = {e["name"]: e for e in payload}
    slug_of = {d: s for s, d in display_names.items()}

    # (owner tab, map, zone index or None) -> [(kind, child, section, owner?)]
    members: dict[tuple, list] = defaultdict(list)
    pin_xy: dict[tuple, list] = defaultdict(list)
    for entry in payload:
        home = slug_of.get(entry["name"])
        for child in entry.get("children", []):
            kind = _kind(child)
            ml = child.get("map_locations") or []
            if kind is None or not ml:
                continue
            mp = ml[0]["map"]
            owner = sub_map_parent.get(mp, mp)
            zones = regions.get(mp, {}).get("zones", [])
            zi = _zone_at(zones, ml[0]["x"], ml[0]["y"])
            key = (owner, mp, zi)
            for sec in child["sections"]:
                members[key].append((kind, entry["name"], child, sec, home == owner))
            if zi is not None:
                pin_xy[key].append((ml[0]["x"], ml[0]["y"], len(child["sections"])))

    aggregate: dict[int, str] = {}
    images: dict[str, Image.Image] = {}
    masks: dict[str, tuple[set, int]] = {}
    on_map: dict[str, list] = defaultdict(list)
    for owner in region_order:
        entry = by_display.get(display_names.get(owner, ""))
        ov = region_to_overworld.get(owner)
        if entry is None or ov is None or ov not in proj.get("overworlds", {}):
            continue
        ovp = proj["overworlds"][ov]
        anchor = (overworld_pins.get(ov, {}).get("regions", {}) or {}).get(owner)
        if ov not in images:
            images[ov] = Image.open(pack_root / "images" / "maps" / f"{ov}.png").convert("RGB")
            masks[ov] = _landmass(images[ov])
        img = images[ov]
        land, step = masks[ov]

        def on_art(px: int, py: int) -> bool:
            hits = sum((px // step + dx, py // step + dy) in land
                       for dx in (-1, 0, 1) for dy in (-1, 0, 1))
            return hits >= 5

        own_maps = [owner] + [m for m, p in sub_map_parent.items() if p == owner]
        areas = []   # (key, zone, surface xy or None)
        for mp in own_maps:
            rd = regions.get(mp, {})
            for zi, zone in enumerate(rd.get("zones", [])):
                key = (owner, mp, zi)
                if not members.get(key):
                    continue
                spot = None
                pts = pin_xy.get(key)
                if pts and zone.get("level", rd.get("level")) == ovp["level"]:
                    n = sum(w for _, _, w in pts)
                    cx = sum(x * w for x, _, w in pts) / n
                    cy = sum(y * w for _, y, w in pts) / n
                    # The check pin nearest the weighted centre, so the area pin
                    # sits on its checks rather than in a gap between them.
                    mx, my, _w = min(pts, key=lambda q: (q[0] - cx) ** 2 + (q[1] - cy) ** 2)
                    wx, wz = _canvas_to_world(mx, my, zone)
                    px, py, off = P.project_overworld_world(ovp, wx, wz)
                    if not off and on_art(px, py):
                        spot = (px, py)
                areas.append((key, zone, spot))
        # A big Interiors map (Lower City's 28 basements): its underground
        # areas share one pin, named for the sub-tab.
        for mp in own_maps[1:]:
            under = [a for a in areas if a[0][1] == mp and not a[2]]
            if len(under) >= COLLAPSE_MIN:
                key = (owner, mp, "all")
                for a in under:
                    members[key].extend(members.pop(a[0], []))
                    areas.remove(a)
                areas.append((key, {"title": sub_map_title.get(mp, mp)}, None))
        if members.get((owner, owner, None)) and not any(a[0][1] == owner for a in areas):
            # Only panel checks on the tab's own map: they get its first zone.
            zones = regions.get(owner, {}).get("zones", [])
            if zones:
                areas.insert(0, ((owner, owner, 0), zones[0], None))
        if not areas:
            continue
        ax, ay = (anchor["x"], anchor["y"]) if anchor else next(
            (s for _k, _z, s in areas if s), (None, None))
        if ax is None:
            continue
        own = [a for a in areas if a[0][1] == owner]
        surf = [a for a in own if a[2]]
        primary = max(surf or own or areas,
                      key=lambda a: (a[1].get("title") == entry["name"], len(members.get(a[0], []))))
        # Panel checks (quests, unplaced containers) join the primary area.
        members[primary[0]].extend(members.pop((owner, owner, None), []))

        size = pin_size_for(ov)
        ring = [a for a in areas if a is not primary and not a[2]]
        placed = {}
        for a in areas:
            if a is primary and not a[2]:
                placed[a[0]] = (ax, ay)
            elif a[2]:
                placed[a[0]] = a[2]
        # Underground areas gather round the primary area's pin.
        ax, ay = placed[primary[0]]
        off_map = not any(a[2] for a in areas) and (anchor or {}).get("source") == "override"
        if off_map:
            # A region the overview doesn't show (its pin is a hand-placed
            # callout, e.g. Act 3's right-hand column): its areas in a row
            # beside it, away from the nearer canvas edge.
            gap = size * 1.3
            sign = -1 if ax > img.width / 2 else 1
            for i, a in enumerate(ring, start=1):
                placed[a[0]] = (int(max(size, min(img.width - size, ax + sign * i * gap))), int(ay))
        else:
            r = max(size * RING_FACTOR, len(ring) * size * 1.25 / (2 * math.pi))
            for i, a in enumerate(ring):
                t = -math.pi / 2 + 2 * math.pi * i / max(1, len(ring))
                placed[a[0]] = (int(max(size, min(img.width - size, ax + r * math.cos(t)))),
                                int(max(size, min(img.height - size, ay + r * math.sin(t)))))

        kids, used = [], set(c["name"] for c in entry["children"])
        for key, zone, _spot in sorted(areas, key=lambda a: (a is not primary, areas.index(a))):
            title = zone["title"]
            if title != entry["name"]:
                title = f"{entry['name']}: {title}"
            elif key[1] != owner:
                title = f"{title} (interior)"
            name = sanitize(f"{title} (Overview)")
            if name in used and key[1] != owner:
                # An Interiors island named like a main-map zone.
                title = f"{title} (interior)"
                name = sanitize(f"{title} (Overview)")
            n = 2
            while name in used:
                name = sanitize(f"{title} #{n} (Overview)")
                n += 1
            used.add(name)
            sections = _sections(members[key], entry["name"], name, gate_names, aggregate,
                                 code_to_lid)
            if not sections:
                continue
            x, y = placed[key]
            kid = {"name": name, "sections": sections,
                   "map_locations": [{"map": ov, "x": int(x), "y": int(y)}]}
            kids.append(kid)
            on_map[ov].append(kid)
        entry["children"][0:0] = kids

    # Pins of neighbouring areas (and rings) can overlap: push them apart.
    from declutter import declutter_pins
    for ov, kids in on_map.items():
        size = pin_size_for(ov)
        w, h = images[ov].size
        pins = {str(i): {"x": k["map_locations"][0]["x"], "y": k["map_locations"][0]["y"]}
                for i, k in enumerate(kids)}
        moved = declutter_pins(pins, min_dist=int(size * 1.15), max_iters=300,
                               canvas_w=w - size, canvas_h=h - size)
        for i, k in enumerate(kids):
            k["map_locations"][0]["x"] = max(size // 2, moved[str(i)]["x"])
            k["map_locations"][0]["y"] = max(size // 2, moved[str(i)]["y"])
    return aggregate


def _sections(mem: list, display: str, loc_name: str, gate_names: dict[str, str],
              aggregate: dict[int, str], code_to_lid: dict[str, int]) -> list[dict]:
    out, names = [], set()
    by_kind = defaultdict(list)
    for m in mem:
        by_kind[m[0]].append(m)
    for kind in ("kill", "quest", "chest", "clutter"):
        group = by_kind.get(kind, [])
        if not group:
            continue
        fold = kind in ("chest", "clutter") or len(group) > NAMED_MAX
        counted = defaultdict(list)
        for _k, home_display, child, sec, same_region in group:
            path = f"{home_display}/{child['name']}/{sec['name']}"
            if fold and same_region:
                rule = (child.get("access_rules") or [None])[0]
                counted[rule].append(path)
            else:
                out.append({"ref": path, "name": sec["name"]})
        for rule, paths in sorted(counted.items(), key=lambda kv: (kv[0] is not None, kv[0] or "")):
            label = KIND_LABEL[kind]
            extra = _rule_label(rule, gate_names)
            sname = f"{label} ({extra})" if extra else label
            n = 2
            while sname in names:
                sname = f"{label} ({extra}) #{n}" if extra else f"{label} #{n}"
                n += 1
            names.add(sname)
            sec = {"name": sname, "item_count": len(paths), "visibility_rules": [KIND_VIS[kind]]}
            if rule:
                sec["access_rules"] = [rule]
            if kind in KIND_IMG:
                sec["chest_unopened_img"], sec["chest_opened_img"] = KIND_IMG[kind]
            code = f"@{display}/{loc_name}/{sname}"
            for p in paths:
                lid = code_to_lid.get("@" + p)
                if lid is not None:
                    aggregate[lid] = code
            out.append(sec)
    return out
