"""Extract the world positions of the objects the BG3 mod locks behind BlockEntrances gates.

The mod's server script holds `locationsToGates`: for each gate item ("Gate-ExitNautiloid",
"Gate-ProgressiveMoonlightTowers-1", ...) the level objects it makes non-interactable
until that item arrives. This script reads that table, finds each object in the extracted
level files, and writes tools/gate_objects.json, which generate_pack.py turns into lock
pins on the region maps.

Inputs:
  --mod-lua      the mod's ScriptExtender/Lua/Server/Archipelago_<uuid>.lua
  --levels-root  a folder holding extracted game levels: Mods/<mod>/Levels/<level>/Items/_merged.lsf
                 (and Triggers/). An extract of Gustav.pak's Mods/ tree works.
  --divine       LSLib's Divine.exe, used to convert the matching .lsf files to .lsx
  --work-dir     scratch folder for the converted .lsx files

Re-run when the mod's gate table changes, then regenerate the pack.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parent

UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"

# Display labels for objects the mod's table doesn't comment. A commented
# object uses its comment instead (trimmed of the "(n)" tier notes).
LABELS = {
    "S_TUT_Helm_ControlPanel": "Helm control panel",
    "S_CHA_OUTSIDE_Entrance_Door_000": "Chapel entrance door",
    "S_CHA_OUTSIDE_CryptHatch": "Chapel crypt hatch",
    "S_CHA_OUTSIDE_Crypt_Door": "Chapel crypt door",
    "S_CHA_OUTSIDE_Fissure_GrapplingVines_001": "Fissure vines",
    "S_CHA_OUTSIDE_Fissure_Boulder": "Fissure boulder",
    "BLD_GEN_Platform_SpiderWeb_A_4D_H0n5_4W_A_Dynamic_000": "Spider web over the well",
    "S_FOR_VillageWell": "Village well",
    "S_FOR_MasterworkOutsideDoor": "Masterwork forge door",
    "S_GOB_ThroneRoom_Door_Entrance": "Shattered Sanctum front door",
    "S_GOB_Festivities_SecretEntrance_Door": "Shattered Sanctum secret door",
    "TOOL_Goblins_Ladder_10n5H_A": "Goblin camp ladder",
    "S_HAG_HagLair_PortalToLair": "Teahouse fireplace",
    "S_PLA_EscapingZhentarim_Hatch": "Zhentarim hideout hatch",
    "S_UND_EbonLake_RaftAtCave_FullRaft": "Raft to Grymforge",
    "S_PLA_TeleporterToCrecheFromPlains": "Mountain pass (Risen Road)",
    "S_GOB_TeleporterToCrecheFromGoblinCamp": "Mountain pass (goblin camp)",
    "S_TELEPORT_CrecheDungonEntrance": "Creche entrance",
    "S_UND_Elevator_Fort_ToShadowlands": "Grymforge elevator to Act 2",
    "S_CRE_TeleporterToSCL02": "Mountain pass road to Act 2",
    "S_Door_HavenCellarEntry": "Last Light Inn cellar door",
    "S_TWN_MasonsGuild_HatchToBasement": "Mason's Guild basement hatch",
    "S_TELEPORTDOOR_Invisible_A_MausoleumEntry": "Grand Mausoleum entrance",
    "S_SHA_NightsongPrison_ShadowfellEntranceHelper": "Shadowfell entrance",
    "S_MOO_MainTowerEntrance": "Moonrise front door",
    "DOOR_Single_Dungeon_Abbey_B_028": "Moonrise side door",
    "DOOR_Single_Dungeon_Abbey_B_027": "Moonrise back door A",
    "DOOR_Single_Dungeon_Abbey_B_019": "Moonrise back door B",
    "DOOR_Single_Dungeon_Abbey_B_029": "Moonrise back door C",
    "S_MOO_DockDoor": "Moonrise prison dock door",
    "S_MOO_StairsToPrison": "Moonrise prison stairs",
    "S_MOO_RoofAccessDoor": "Moonrise roof door",
    "S_MOO_TentaclelessTeleporter": "Teleporter to the colony",
    "S_COL_Elevator_Controller": "Colony elevator to Ketheric",
    "S_COL_KethericShowdown_Door": "Door to Ketheric",
    "S_TWN_ActExit": "Act 3 exit",
    "S_LOW_MurderTribunal_Bookcase_Button": "Bookcase button to the Tribunal cellar",
}


def parse_gate_table(lua: str) -> dict[str, list[dict]]:
    """{gate key: [{"inst", "uuid", "note"}, ...]} from the mod's locationsToGates."""
    body = lua.split("locationsToGates = {", 1)[1].split("\n}\n", 1)[0]
    gates: dict[str, list[dict]] = {}
    cur = None
    for line in body.splitlines():
        if line.strip().startswith("--"):
            continue          # a commented-out object is not locked
        m = re.match(r'\s*\["(Gate-[^"]+)"\]', line)
        if m:
            cur = m.group(1)
            gates[cur] = []
        for om in re.finditer(r'\{"([A-Za-z0-9_]+)_(' + UUID + r')",\s*GATE_BLOCK\.\w+\},?\s*(?:--\s*(.*))?', line):
            gates[cur].append({"inst": om.group(1), "uuid": om.group(2),
                               "note": (om.group(3) or "").strip()})
    return gates


def convert(divine: Path, lsf: Path, out: Path) -> bool:
    if out.exists():
        return True
    r = subprocess.run([str(divine), "--action", "convert-resource", "--source", str(lsf),
                        "--destination", str(out), "--game", "bg3"], capture_output=True, text=True)
    return r.returncode == 0 and out.exists()


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--mod-lua", type=Path, required=True)
    p.add_argument("--levels-root", type=Path, required=True)
    p.add_argument("--divine", type=Path, required=True)
    p.add_argument("--work-dir", type=Path, required=True)
    p.add_argument("--out", type=Path, default=TOOLS / "gate_objects.json")
    args = p.parse_args(argv)

    gates = parse_gate_table(args.mod_lua.read_text(encoding="utf-8"))
    uuids = {o["uuid"] for objs in gates.values() for o in objs}
    files = [f for f in args.levels_root.rglob("_merged.lsf") if f.parent.name in ("Items", "Triggers")]
    print(f"[info] {len(gates)} gates, {len(uuids)} objects; scanning {len(files)} level files")

    holders: dict[Path, set[str]] = {}
    for f in files:
        b = f.read_bytes()
        hit = {u for u in uuids if u.encode() in b}
        if hit:
            holders[f] = hit

    args.work_dir.mkdir(parents=True, exist_ok=True)
    found: dict[str, dict] = {}
    for f in sorted(holders, key=lambda f: (f.parent.name != "Items", str(f))):
        rel = f.relative_to(args.levels_root).as_posix()
        out = args.work_dir / (rel.replace("/", "__") + ".lsx")
        if not convert(args.divine, f, out):
            print(f"[warn] could not convert {rel}")
            continue
        level = rel.split("/Levels/")[1].split("/")[0] if "/Levels/" in rel else None
        src = out.read_text(encoding="utf-8")
        for chunk in src.split('<node id="GameObjects">')[1:]:
            m = re.search(r'id="MapKey" type="FixedString" value="(' + UUID + ')"', chunk)
            if not m or m.group(1) not in holders[f] or m.group(1) in found:
                continue
            pos = re.search(r'id="Position" type="fvec3" value="([^"]+)"', chunk)
            if not pos:
                continue
            lv = re.search(r'id="LevelName" type="FixedString" value="([^"]+)"', chunk)
            x, y, z = (float(v) for v in pos.group(1).split())
            found[m.group(1)] = {"level": lv.group(1) if lv else level,
                                 "x": round(x, 2), "y": round(y, 2), "z": round(z, 2)}

    rows, missing = [], []
    for gate, objs in gates.items():
        for o in objs:
            note = re.sub(r"\s*\(\d+\)\s*$", "", o["note"]).strip()
            # Comments may name an apworld region slug, "(iron_throne)"; drop it.
            note = re.sub(r"\s*\([a-z0-9]+(?:_[a-z0-9]+)+\)", "", note)
            label = LABELS.get(o["inst"]) or note or o["inst"]
            label = label[:1].upper() + label[1:]
            pos = found.get(o["uuid"])
            if pos is None:
                missing.append(f"{gate} {o['inst']}")
                continue
            rows.append({"gate": gate, "inst": o["inst"], "uuid": o["uuid"], "label": label, **pos})
    args.out.write_text(json.dumps({"objects": rows}, indent=1) + "\n", encoding="utf-8")
    print(f"[done] wrote {args.out.name}: {len(rows)} objects placed, {len(missing)} not found")
    for m in missing:
        print(f"  not found (no placed instance): {m}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
