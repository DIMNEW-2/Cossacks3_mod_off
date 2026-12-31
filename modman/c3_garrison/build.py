#!/usr/bin/env python3
"""
Builds the ModMan (original Cossacks 3 Mod Manager) version of c3_garrison.

Unlike the modloader version (../mod/c3_garrison, Lua), a ModMan mod is just a
folder in <game>/mods/ whose files shadow the game's own files — there is no
Lua, no events and no balance API. So this generator takes the STOCK game
scripts from your own installed Cossacks 3 (2.2.3) and injects the garrison
logic into data/scripts/lib/unit.script and
data/scripts/units/building.inc/nothing.inc, then emits a ready mod folder.

Patches applied to unit.script:
  P1  _unit_InitBase body: tower/wall types get transport capacity
      (tower 10, stone segment 3, gate segment 2, palisade 2) + exitmaxdelay.
  P2  Helper functions _garr_CanEnter / _garr_Fire before _unit_CanGoInside.
  P3  _unit_CanGoInside body: shooters/archers may enter towers/walls.
  P4  _unit_BuildingTryAttack body (optional): garrison fire alongside the
      tower's own gun.
Patch applied to nothing.inc:
  P5  Building tick calls _garr_Fire (covers unarmed wall segments).

Function signatures are parsed from the stock headers (parameter names/types,
return type), so no exact line texts are needed. If a required anchor or
signature is not found, the build stops with an explanation instead of
producing a broken mod — send the function header from your unit.script.

Usage:
  python3 build.py [--game <path-to-Cossacks3>] [--install]

Game root resolution: --game, then $COSSACKS3_PATH, then common Steam/GOG
locations. Script files are treated as latin-1 byte-transparent text: the
inserted DWS code is pure ASCII and the original bytes are preserved exactly.
"""
import argparse
import os
import re
import shutil
import sys
from pathlib import Path

MOD_NAME = "c3_garrison"
MARKER = "c3_garrison"

HERE = Path(__file__).resolve().parent
BUILD_DIR = HERE / "build" / MOD_NAME

UNIT_SCRIPT_REL = Path("data/scripts/lib/unit.script")
NOTHING_CANDIDATES = [
    Path("data/scripts/units/building.inc/nothing.inc"),
    Path("data/scripts/units/building/nothing.inc"),
]

# sid -> transport capacity (must match mod/c3_garrison/shared.lua CONTAINER_SLOTS)
CAPACITY_GROUPS = [
    (("eurtow", "rustow", "turtow"), 10),                    # towers
    (("eurswa", "russwa", "turswa"), 3),                     # stone wall segments
    (("eursga", "russga", "tursga"), 2),                     # stone gate segments
    (("ukrwwa",), 2),                                        # palisade segments
    (("ukrwga",), 2),                                        # palisade gate segments
]


class PatchError(RuntimeError):
    pass


# --------------------------------------------------------------------------
# small DWS-source helpers (stock lib scripts: decl/begin/end; from line start)
# --------------------------------------------------------------------------

def find_decl(lines, name):
    """Index of the (non-forward) declaration line of function/procedure `name`."""
    lname = name.lower()
    for i, ln in enumerate(lines):
        s = ln.strip().lower()
        for kw in ("function ", "procedure "):
            if s.startswith(kw):
                rest = s[len(kw):].lstrip()
                if rest.startswith(lname) and (len(rest) == len(lname) or not (rest[len(lname)].isalnum() or rest[len(lname)] == "_")):
                    return i
    raise PatchError(f"declaration of {name} not found")


def parse_header(lines, decl_idx, name):
    """Collect header text up to the first ';' after the parameter list.

    Returns (params, rettype, header_end_idx) where params is a list of
    (names:[...], type:str). Forward declarations are rejected by caller
    via the 'forward' check on the joined header.
    """
    parts = []
    i = decl_idx
    joined = ""
    while i < len(lines):
        parts.append(lines[i])
        joined += " " + lines[i].strip()
        low = joined.lower()
        if low.rstrip().endswith("forward;"):
            raise PatchError(f"{name}: only a forward declaration found at line {decl_idx + 1}")
        if ")" in lines[i] and ";" in lines[i]:
            break
        if lines[i].strip().lower() == "begin":
            break
        i += 1
    else:
        raise PatchError(f"{name}: header never terminates (line {decl_idx + 1})")

    header_end = i
    # parameters between first '(' and its matching ')'
    start = joined.find("(")
    if start < 0:
        raise PatchError(f"{name}: no parameter list in header: {joined.strip()!r}")
    depth = 0
    end = -1
    for pos in range(start, len(joined)):
        ch = joined[pos]
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                end = pos
                break
    if end < 0:
        raise PatchError(f"{name}: unbalanced '(' in header")
    params_text = joined[start + 1:end]
    tail = joined[end + 1:].strip()
    m = re.match(r":\s*([A-Za-z_][A-Za-z0-9_]*)", tail)
    rettype = m.group(1) if m else None

    params = []
    for group in params_text.split(";"):
        group = group.strip()
        if not group:
            continue
        if ":" not in group:
            raise PatchError(f"{name}: parameter group without type: {group!r}")
        names_part, type_part = group.split(":", 1)
        names = [n.strip() for n in names_part.split(",") if n.strip()]
        if names:
            # strip leading const/var/out modifier on the group's first name
            first = names[0]
            low = first.lower()
            for mod in ("const ", "var ", "out "):
                if low.startswith(mod):
                    names[0] = first[len(mod):].strip()
                    break
        params.append((names, type_part.strip()))
    flat = [n for names, _ in params for n in names]
    return flat, params, rettype, header_end


def param_type(params, index):
    """Type of the flat parameter #index (groups may carry several names)."""
    k = -1
    for names, typ in params:
        for _ in names:
            k += 1
            if k == index:
                return typ
    raise PatchError("parameter index out of range")


def find_begin(lines, start_idx, name):
    for i in range(start_idx, len(lines)):
        if lines[i].strip().lower() == "begin":
            return i
    raise PatchError(f"{name}: 'begin' not found after declaration")


def balance_counts(lines):
    """Count begin/end keywords outside strings and // comments.

    Counts all `end` (also the `end` before `else` in else-if chains, which
    has no semicolon). Records/cases make a whole-file balance imperfect, so
    callers compare the *delta* before/after patching instead of equality.
    """
    cleaned = []
    for ln in lines:
        ln = re.sub(r"'[^']*'", "''", ln)          # string literals
        cut = ln.find("//")
        if cut >= 0:
            ln = ln[:cut]                          # line comment
        cleaned.append(ln)
    text = "\n".join(cleaned)
    begins = len(re.findall(r"\bbegin\b", text, re.I))
    ends = len(re.findall(r"\bend\b", text, re.I))
    return begins, ends


# --------------------------------------------------------------------------
# DWS code fragments (ASCII only)
# --------------------------------------------------------------------------

HELPERS = r"""
// ===== c3_garrison helpers =====
function _garr_CanEnter(const h : Integer; const trg : Integer) : Boolean;
var p1 : Pointer;
var p2 : Pointer;
begin
   Result := False;
   p1 := _unit_GetTObj(h);
   p2 := _unit_GetTObj(trg);
   if (p1 = nil) or (p2 = nil) then exit;
   if TObj(p1).bdead then exit;
   if TObj(p1).insideofuid <> 0 then exit;
   if (gObjProp[TObj(p1).cid][TObj(p1).id].usage <> gc_obj_usage_shooter)
      and (gObjProp[TObj(p1).cid][TObj(p1).id].usage <> gc_obj_usage_archer) then exit;
   if (gObjProp[TObj(p2).cid][TObj(p2).id].usage <> gc_obj_usage_tower)
      and (gObjProp[TObj(p2).cid][TObj(p2).id].usage <> gc_obj_usage_hardwall)
      and (gObjProp[TObj(p2).cid][TObj(p2).id].usage <> gc_obj_usage_weakwall) then exit;
   if (not TObj(p2).bbuilt) or TObj(p2).bdead then exit;
   if (gPlayer[TObj(p1).pl].myplmask and (1 shl TObj(p2).pl)) = 0 then exit;
   Result := True;
end;

procedure _garr_Fire(const contH : Integer);
var pcont : Pointer;
var insideList : Pointer;
var tpobj : Pointer;
var cpl : Integer;
var i : Integer;
var j : Integer;
var k : Integer;
var h : Integer;
var th : Integer;
var best : Integer;
var cid : Integer;
var id : Integer;
var pl : Integer;
var us : Integer;
var x : Float;
var z : Float;
var maxR : Float;
var bestD : Float;
var dx : Float;
var dz : Float;
var d2 : Float;
begin
   // throttle: every 8th progress tick, staggered per container
   if ((gProgress.progresstick + GetGameObjectUniqueIdByHandle(contH)) mod 8) <> 0 then exit;
   pcont := _unit_GetTObj(contH);
   if pcont = nil then exit;
   if gObjProp[TObj(pcont).cid][TObj(pcont).id].transport <= 0 then exit;
   insideList := _misc_GetObjectArgData(contH, gc_argunit_inside);
   if insideList = nil then exit;
   if TIntegerList(insideList).GetCount = 0 then exit;
   cpl := TObj(pcont).pl;
   x := GetGameObjectPositionXByHandle(contH);
   z := GetGameObjectPositionZByHandle(contH);
   for i := 0 to TIntegerList(insideList).GetCount - 1 do
   begin
      h := TIntegerList(insideList).Get(i);
      tpobj := _unit_GetTObj(h);
      if (tpobj <> nil) and (not TObj(tpobj).bdead) and (TObj(tpobj).insideofuid <> 0) then
      begin
         cid := TObj(tpobj).cid;
         id := TObj(tpobj).id;
         pl := TObj(tpobj).pl;
         us := gObjProp[cid][id].usage;
         if (us = gc_obj_usage_shooter) or (us = gc_obj_usage_archer) then
         begin
            maxR := 0;
            for k := 0 to 3 do
            if gObjProp[cid][id].weapon[k].enabled then
               maxR := MaxFloat(maxR, gPlayer[pl].objbase[cid][id].weapon[k].radiusmax);
            if maxR > 0 then
            begin
               best := 0;
               bestD := maxR * maxR;
               GetGameObjectsInRadius(x, z, maxR, False, False, 0, 0, 0, True, False, False, False, False, False);
               for j := 0 to GetGameObjectListCount - 1 do
               begin
                  th := GetGameObjectListByIndex(j);
                  tpobj := _unit_GetTObj(th);
                  if (tpobj <> nil) and (not TObj(tpobj).bdead) and (TObj(tpobj).insideofuid = 0) then
                  if (gPlayer[pl].enemyplmask and (1 shl TObj(tpobj).pl)) <> 0 then
                  begin
                     dx := GetGameObjectPositionXByHandle(th) - x;
                     dz := GetGameObjectPositionZByHandle(th) - z;
                     d2 := dx * dx + dz * dz;
                     if d2 < bestD then begin bestD := d2; best := th; end;
                  end;
               end;
               if best <> 0 then _unit_TryAttack(h, best, False);
            end;
         end;
      end;
   end;
end;
// ===== c3_garrison helpers end =====
""".strip("\n").split("\n")


def capacity_block(access, cid_name, id_name):
    """DWS block assigning transport capacities inside _unit_InitBase."""
    lines = [f"   // {MARKER}: garrison capacity for towers/walls"]
    first = True
    for sids, slots in CAPACITY_GROUPS:
        cond = " or ".join(
            f"(gObjProp[{cid_name}][{id_name}].sid = '{sid}')" for sid in sids
        )
        kw = "if" if first else "else if"
        first = False
        lines.append(f"   {kw} {cond} then")
        lines.append("   begin")
        lines.append(f"      {access}.transport := {slots};")
        lines.append(f"      {access}.peasantabsorber := 0;")
        lines.append(f"      {access}.exitmaxdelay := 0.5;")
        lines.append("   end")
    lines[-1] = lines[-1] + ";"
    return lines


# --------------------------------------------------------------------------
# patch steps
# --------------------------------------------------------------------------

def patch_unit_script(text):
    lines = text.split("\n")
    if MARKER in text:
        raise PatchError("unit.script already contains c3_garrison patches "
                         "(build from a clean copy of the stock file)")
    b0, e0 = balance_counts(lines)

    # --- P1+P2: capacity in _unit_InitBase (parse signature for names) ---
    decl = find_decl(lines, "_unit_InitBase")
    flat, params, _ret, hend = parse_header(lines, decl, "_unit_InitBase")
    if len(flat) < 4:
        raise PatchError(f"_unit_InitBase: expected >=4 parameters (objbase, objprop, cid, id), got {flat}")
    objprop_name = flat[1]
    cid_name, id_name = flat[2], flat[3]
    otype = param_type(params, 1).lower()
    if otype == "pointer":
        access = f"TObjProp({objprop_name})"
    elif otype.startswith("tobjprop"):
        access = objprop_name
    else:
        raise PatchError(f"_unit_InitBase: objprop parameter type {otype!r} not understood "
                         "(expected Pointer or TObjProp) — report the header line")
    begin_idx = find_begin(lines, hend, "_unit_InitBase")
    block = capacity_block(access, cid_name, id_name)
    lines[begin_idx + 1:begin_idx + 1] = block
    print(f"  + P1 capacity block in _unit_InitBase (line {begin_idx + 2}), "
          f"objprop={objprop_name} ({otype}), cid={cid_name}, id={id_name}")

    # --- P0: forward declarations (helpers are used above their bodies) ---
    decl = find_decl(lines, "_unit_InitBase")
    fwd = [
        f"// {MARKER}: forward declarations (bodies inserted later)",
        "function _garr_CanEnter(const h : Integer; const trg : Integer) : Boolean; forward;",
        "procedure _garr_Fire(const contH : Integer); forward;",
        "",
    ]
    lines[decl:decl] = fwd
    print(f"  + P0 forward declarations before _unit_InitBase (line {decl + 1})")

    # --- P3: helpers before _unit_CanGoInside ---
    decl = find_decl(lines, "_unit_CanGoInside")
    flat, params, rettype, hend = parse_header(lines, decl, "_unit_CanGoInside")
    if rettype is None or rettype.lower() != "boolean":
        raise PatchError(f"_unit_CanGoInside: return type {rettype!r} != Boolean — "
                         "report the header line from your unit.script")
    if len(flat) < 2:
        raise PatchError(f"_unit_CanGoInside: expected >=2 parameters (unit, target), got {flat}")
    unit_name, trg_name = flat[0], flat[1]
    # Bodies must precede every call site in this file: _unit_BuildingTryAttack
    # (~8456) sits above _unit_CanGoInside (~10048), so anchor on it when present.
    anchor_decl = decl
    anchor_name = "_unit_CanGoInside"
    try:
        anchor_decl = find_decl(lines, "_unit_BuildingTryAttack")
        anchor_name = "_unit_BuildingTryAttack"
    except PatchError:
        pass
    lines[anchor_decl:anchor_decl] = HELPERS + [""]
    print(f"  + P3 helpers _garr_CanEnter/_garr_Fire before {anchor_name} (line {anchor_decl + 1})")

    # --- P2: entry permission at the top of _unit_CanGoInside body ---
    decl = find_decl(lines, "_unit_CanGoInside")
    flat, params, _ret, hend = parse_header(lines, decl, "_unit_CanGoInside")
    begin_idx = find_begin(lines, hend, "_unit_CanGoInside")
    entry = [
        f"   // {MARKER}: shooters/archers may enter towers/walls",
        f"   if _garr_CanEnter({flat[0]}, {flat[1]}) then begin Result := True; exit; end;",
    ]
    lines[begin_idx + 1:begin_idx + 1] = entry
    print(f"  + P2 entry check in _unit_CanGoInside body (line {begin_idx + 2})")

    # --- P4 (optional): garrison fire inside _unit_BuildingTryAttack ---
    try:
        decl = find_decl(lines, "_unit_BuildingTryAttack")
        flat, _params, _ret, hend = parse_header(lines, decl, "_unit_BuildingTryAttack")
        begin_idx = find_begin(lines, hend, "_unit_BuildingTryAttack")
        fire = [
            f"   // {MARKER}: garrison fire alongside the building weapon",
            f"   _garr_Fire({flat[0]});",
        ]
        lines[begin_idx + 1:begin_idx + 1] = fire
        print(f"  + P4 garrison fire in _unit_BuildingTryAttack body (line {begin_idx + 2})")
    except PatchError as exc:
        print(f"  ! P4 skipped ({exc}); towers will still fire via building tick (P5)")

    b1, e1 = balance_counts(lines)
    if (b1 - e1) != (b0 - e0):
        raise PatchError(f"begin/end imbalance changed after patching unit.script "
                         f"(before {b0}/{e0}, after {b1}/{e1})")
    print(f"  ok unit.script begin/end balance unchanged: {b1} begin / {e1} end")
    return "\n".join(lines)


def patch_nothing(text):
    lines = text.split("\n")
    if MARKER in text:
        raise PatchError("nothing.inc already contains c3_garrison patches")
    # diagnostics: show the first meaningful lines so the insert point is visible in the build log
    first_lines = [ln.strip() for ln in lines if ln.strip() and not ln.strip().startswith("//")][:3]
    print(f"  ! nothing.inc first lines: {first_lines}")
    # Stock 2.2.3 nothing.inc is a state description: section.begin metadata,
    # then `Code : struct.begin` whose entries `[*] = ;<code line>` form the
    # state body. Insert the fire call right before the victim-search block
    # (searchradius/bsearchenemy) in the authoritative branch; never guess.
    if first_lines and first_lines[0].lower() == "section.begin":
        code_idx = next((i for i, ln in enumerate(lines)
                         if "struct.begin" in ln and "code" in ln.lower()), None)
        anchor_idx = next((i for i, ln in enumerate(lines)
                           if "searchradius" in ln and "bsearchenemy" in ln), None)
        if code_idx is None or anchor_idx is None or anchor_idx < code_idx:
            print("  ! P5 skipped: state body anchor (Code struct / victim-search block) not found in nothing.inc.")
            print("    Send the first ~40 lines of this file to anchor the fire call.")
            return text
        m = re.match(r"^(\s*\[\*\]\s*=\s*;?\s*)", lines[anchor_idx])
        prefix = m.group(1) if m else "      [*] = ;         "
        hnd_name = "myHnd" if "var myHnd" in text else "GetGameObjectMyHandle"
        lines[anchor_idx:anchor_idx] = [
            f"{prefix}_garr_Fire({hnd_name}); // {MARKER}: garrison fire tick"
        ]
        print(f"  + P5 garrison fire call in nothing.inc before victim-search block (line {anchor_idx + 1})")
        return "\n".join(lines)
    call = f"   _garr_Fire(GetGameObjectMyHandle); // {MARKER}: garrison fire tick"
    for i, ln in enumerate(lines):
        if ln.strip().lower() == "begin":
            lines[i + 1:i + 1] = [f"   // {MARKER}: garrison fire tick", call]
            print(f"  + P5 garrison fire call in nothing.inc after 'begin' (line {i + 2})")
            return "\n".join(lines)
    # No standalone 'begin': the state body is bare statements. If the file
    # starts with a var section, insert after it (a call before 'var' would
    # not compile); otherwise prepend as the first statement.
    j = 0
    seen_var = False
    while j < len(lines):
        s = lines[j].strip()
        ls = s.lower()
        if s == "" or ls.startswith("//"):
            j += 1
            continue
        if ls.startswith("var") and (len(ls) == 3 or not (ls[3].isalnum() or ls[3] == "_")):
            seen_var = True
            j += 1
            continue
        if seen_var and ls.endswith(";") and ":" in s:
            j += 1  # continuation line of the var block
            continue
        break
    insert_at = j if seen_var else 0
    where = "after var section" if seen_var else "at file start"
    lines[insert_at:insert_at] = [f"// {MARKER}: garrison fire tick", call]
    print(f"  + P5 garrison fire call in nothing.inc {where} (no 'begin' found, line {insert_at + 1})")
    return "\n".join(lines)


# --------------------------------------------------------------------------
# game discovery / build / install
# --------------------------------------------------------------------------

def find_game(explicit):
    candidates = []
    if explicit:
        candidates.append(Path(explicit))
    env = os.environ.get("COSSACKS3_PATH")
    if env:
        candidates.append(Path(env))
    steam = Path.home() / ".steam" / "steam" / "steamapps" / "common" / "Cossacks 3"
    candidates.append(steam)
    candidates.append(Path("C:/Program Files (x86)/Steam/steamapps/common/Cossacks 3"))
    candidates.append(Path("C:/Program Files/Steam/steamapps/common/Cossacks 3"))
    candidates.append(Path("/home/user/.local/share/Steam/steamapps/common/Cossacks 3"))
    for c in candidates:
        if (c / UNIT_SCRIPT_REL).is_file():
            return c
    tried = ", ".join(str(c) for c in candidates)
    sys.exit(f"ERROR: Cossacks 3 install not found (looked in: {tried}). "
             "Pass --game <path-to-Cossacks 3> or set COSSACKS3_PATH.")


def read_latin1(path):
    return path.read_bytes().decode("latin-1")


def write_latin1(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    eol = "\r\n" if "\r\n" in text else "\n"
    normalized = text.replace("\r\n", "\n")
    path.write_bytes(normalized.replace("\n", eol).encode("latin-1"))


MOD_INI = """section.begin
   publishedfileid = 0
   creatorappid = 0
   consumerappid = 0
   contentfolder = mods\\c3_garrison
   ownersteamid = 0
   timecreated = 0
   timeupdated = 0
   visibility = 0
   banned = False
   title = Cossacks 3 Garrison (ModMan)
   description : struct.begin
      [*] = ;Shooters and archers can enter towers and wall segments, fire from inside and leave from the building panel.
      [*] = ;Built by modman/c3_garrison/build.py from stock 2.2.3 scripts.
   struct.end
   tags = Gameplay
   filename =
   filesize = 0
   previewfilesize = 0
   url =
   filetype = 0
   acceptedforuse = False
   changenote : struct.begin
      [*] = ;v0.1.0 ModMan build: transport capacity on towers/walls, _garr_CanEnter entry permission, _garr_Fire via _unit_TryAttack.
   struct.end
section.end
"""

README_TXT = """Cossacks 3 Garrison (ModMan version) - v0.1.0
=============================================

WHAT IT DOES
  Right-click your own tower or wall segment with shooters/archers
  selected: they walk in and hide inside (the vanilla "inside"
  container, same as mines and ferries). Capacities: tower 10,
  stone wall segment 3, gate segment 2, palisade 2.
  The garrison fires their own weapons from inside; the tower's own
  gun keeps working as in vanilla. Only shooters/archers may enter,
  and only into friendly structures.
  To release the garrison: select the tower/wall and click a unit
  icon in the building panel (vanilla inside list, like ferries).

INSTALL (ModMan / Mod Manager)
  1. Copy this whole folder to  <Cossacks 3>/mods/c3_garrison
     (alongside data/ and mod.ini - do not copy just the data folder).
  2. Register it in <Cossacks 3>/mods/mods.ini inside the
     "mods : struct.begin" block:
        [*] : struct.begin
           dir = ..\\c3_garrison
           dis = False
        struct.end
  3. Run modman.exe (or restart the game) and enable the mod.

MULTIPLAYER
  This mod changes game scripts, so every player must have the same
  build installed and enabled for the checksums to match.

NOTES
  Built from stock Cossacks 3 2.2.3 scripts by build.py. If the
  garrison does not fire from inside, see docs/TESTING.md in the
  source repository (collect modloader/game log lines).
"""


def build(game_root, nothing=True):
    print(f"Source game: {game_root}")
    src_unit = game_root / UNIT_SCRIPT_REL
    print(f"Patching {UNIT_SCRIPT_REL} ({src_unit.stat().st_size:,} bytes)...")
    try:
        patched_unit = patch_unit_script(read_latin1(src_unit))
    except PatchError as exc:
        sys.exit(f"ERROR: {exc}")

    if not nothing:
        print("  ! P5 skipped (--no-nothing): nothing.inc is untouched; "
              "towers still fire via _unit_BuildingTryAttack, wall segments will not")
    patched_nothing = None
    nothing_rel = None
    for cand in NOTHING_CANDIDATES if nothing else []:
        p = game_root / cand
        if p.is_file():
            nothing_rel = cand
            print(f"Patching {cand} ({p.stat().st_size:,} bytes)...")
            try:
                patched_nothing = patch_nothing(read_latin1(p))
            except PatchError as exc:
                sys.exit(f"ERROR: {exc}")
            break
    if patched_nothing is None:
        print("  ! nothing.inc not found in the usual locations; wall-segment "
              "garrisons will not fire automatically (towers still fire via "
              "their own weapon path). Check data/scripts/units/building.inc/.")

    if BUILD_DIR.exists():
        shutil.rmtree(BUILD_DIR)
    BUILD_DIR.mkdir(parents=True)

    write_latin1(BUILD_DIR / UNIT_SCRIPT_REL, patched_unit)
    print(f"  -> {BUILD_DIR / UNIT_SCRIPT_REL}")
    if patched_nothing is not None and MARKER in patched_nothing and nothing_rel is not None:
        write_latin1(BUILD_DIR / nothing_rel, patched_nothing)
        print(f"  -> {BUILD_DIR / nothing_rel}")
    elif patched_nothing is not None:
        print("  ! nothing.inc left unchanged in the build (P5 skipped, see above)")
    (BUILD_DIR / "mod.ini").write_text(MOD_INI, encoding="utf-8")
    (BUILD_DIR / "README.txt").write_text(README_TXT, encoding="utf-8")

    print()
    print(f"Mod built at: {BUILD_DIR}")
    return BUILD_DIR


def install(game_root):
    src = BUILD_DIR
    dst = game_root / "mods" / MOD_NAME
    mods_ini = game_root / "mods" / "mods.ini"

    if dst.exists():
        print(f"Removing existing mod at {dst}")
        shutil.rmtree(dst)
    print(f"Copying {src} -> {dst}")
    shutil.copytree(src, dst)

    entry = ("      [*] : struct.begin\n"
             f"         dir = ..\\{MOD_NAME}\n"
             "         dis = False\n"
             "      struct.end\n")
    entry_marker = f"dir = ..\\{MOD_NAME}"

    if not mods_ini.is_file():
        # Mod Manager has never run in this install (no mods.ini yet) --
        # create a minimal one with the known block layout.
        minimal = ("section.begin\n"
                   "   mods : struct.begin\n"
                   + entry +
                   "   struct.end\n"
                   "section.end\n")
        write_latin1(mods_ini, minimal)
        print(f"Created {mods_ini} (was missing) and registered the mod.")
        print("  If Mod Manager does not list the mod, start modman.exe once")
        print("  and compare its mods.ini format with the created file.")
    else:
        text = read_latin1(mods_ini)
        if entry_marker in text:
            print(f"Mod already registered in {mods_ini}, skipping mods.ini edit.")
        else:
            anchor = "   struct.end\nsection.end"
            if anchor not in text:
                print(f"WARNING: end anchor not found in {mods_ini}; "
                      f"the mod was copied to {dst} but NOT registered.")
                print("  Register it manually inside the 'mods : struct.begin' block:")
                print(entry)
            else:
                text = text.replace(anchor, entry + anchor, 1)
                write_latin1(mods_ini, text)
                print(f"Registered mod in {mods_ini}.")
    print("Restart Cossacks 3 (or run modman.exe) to activate.")


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--game", help="path to the Cossacks 3 install root")
    ap.add_argument("--install", action="store_true",
                    help="copy the built mod into <game>/mods and register it in mods.ini")
    ap.add_argument("--no-nothing", action="store_true",
                    help="do not patch building.inc/nothing.inc (bisect compile errors; "
                         "wall garrisons will not fire)")
    args = ap.parse_args()

    game_root = find_game(args.game)
    build(game_root, nothing=not args.no_nothing)
    if args.install:
        print()
        install(game_root)
    else:
        print()
        print("To install manually:")
        print(f"  1. Copy {BUILD_DIR} -> <Cossacks 3>/mods/{MOD_NAME}")
        print("  2. In <Cossacks 3>/mods/mods.ini add (inside 'mods : struct.begin'):")
        print("        [*] : struct.begin")
        print(f"           dir = ..\\{MOD_NAME}")
        print("           dis = False")
        print("        struct.end")
        print("  3. Run modman.exe or restart the game.")
        print("Or re-run with --install.")


if __name__ == "__main__":
    main()
