"""Тесты генератора ModMan-версии (modman/c3_garrison/build.py) на синтетике.

Запуск:  python3 tests/test_modman_gen.py

Собирает минимальные фейковые unit.script / nothing.inc с сигнатурами в стиле
игры и проверяет: распарсились имена параметров, вставки ёмкостей/входа/огня
на месте, баланс begin/end, повторный запуск отклоняется, чужие сигнатуры
дают понятную ошибку. Реальный unit.script здесь не нужен и не читается.
"""
import importlib.util
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location(
    "garrison_build", ROOT / "modman" / "c3_garrison" / "build.py")
build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build)

failures = []


def check(cond, message):
    print(("OK  " if cond else "FAIL") + " " + message)
    if not cond:
        failures.append(message)


FAKE_UNIT = """// fake stock unit.script (test fixture)
function _misc_GetObjectArgData(const hnd : Integer; const ind : Integer) : Pointer;
begin
   Result := nil;
end;

function _unit_GetTObj(const hnd : Integer) : Pointer;
begin
   Result := nil;
end;

function _unit_InitBase(pobjbase, pobjprop : Pointer; cid : Integer; id : Integer) : Pointer;
var dummy : Integer;
begin
   dummy := 0;
   Result := pobjprop;
end;

function _unit_TryAttack(const goHnd : Integer; const trgHnd : Integer; const bLock : Boolean) : Integer;
begin
   Result := 0;
end;

procedure _unit_BuildingTryAttack(const goHnd : Integer; const trgHnd : Integer);
begin
end;

function _unit_CanGoInside(const goHnd : Integer; const trgHnd : Integer) : Boolean;
begin
   Result := False;
end;
"""

FAKE_UNIT_TOBJPROP = FAKE_UNIT.replace(
    "function _unit_InitBase(pobjbase, pobjprop : Pointer; cid : Integer; id : Integer)",
    "function _unit_InitBase(pobjbase : Pointer; objprop : TObjProp; cid, id : Integer)")

FAKE_NOTHING = """begin
   // building idle tick
end;
"""


def run_case(src, label):
    out = build.patch_unit_script(src)
    check("_garr_CanEnter" in out and "_garr_Fire" in out, f"{label}: helpers present")
    check(out.index("function _garr_CanEnter") < out.index("function _unit_CanGoInside"),
          f"{label}: helpers before _unit_CanGoInside")
    # forward перед _unit_InitBase, тела — перед _unit_BuildingTryAttack:
    # иначе вызов из BuildingTryAttack (8489) ссылается на ещё не объявленные функции.
    fwd = out.index("function _garr_CanEnter(const h : Integer; const trg : Integer) : Boolean; forward;")
    check(fwd < out.index("function _unit_InitBase"), f"{label}: forward before _unit_InitBase")
    body = out.index("procedure _garr_Fire", fwd + 1)
    check(body < out.index("procedure _unit_BuildingTryAttack"),
          f"{label}: helper bodies before _unit_BuildingTryAttack")
    check(body < out.index("function _unit_CanGoInside"),
          f"{label}: helper bodies before _unit_CanGoInside")
    for sid in ("eurtow", "rustow", "turtow", "eurswa", "russwa", "turswa",
                "eursga", "russga", "tursga", "ukrwwa", "ukrwga"):
        check(f"'{sid}'" in out, f"{label}: sid {sid} in capacity block")
    check("exitmaxdelay := 0.5" in out, f"{label}: exitmaxdelay set")
    check("if _garr_CanEnter(goHnd, trgHnd) then begin Result := True; exit; end;" in out,
          f"{label}: entry check with parsed param names")
    check("_garr_Fire(goHnd);" in out, f"{label}: fire call in _unit_BuildingTryAttack")
    b, e = build.balance_counts(out.split("\n"))
    check(b == e, f"{label}: begin/end balance ({b} == {e})")
    return out


out1 = run_case(FAKE_UNIT, "Pointer objprop")
check("TObjProp(pobjprop).transport := 10;" in out1, "Pointer objprop: cast access .transport := 10")
check("TObjProp(pobjprop).transport := 3;" in out1, "Pointer objprop: stone segment 3")
check("TObjProp(pobjprop).transport := 2;" in out1, "Pointer objprop: gate/palisade 2")

out2 = run_case(FAKE_UNIT_TOBJPROP, "TObjProp objprop")
check("objprop.transport := 10;" in out2, "TObjProp objprop: direct access .transport := 10")
check("TObjProp(objprop).transport" not in out2, "TObjProp objprop: no cast")

# nothing.inc
nout = build.patch_nothing(FAKE_NOTHING)
check("_garr_Fire(GetGameObjectMyHandle);" in nout, "nothing.inc: fire call inserted")
check(nout.split("\n").index("begin") < nout.index("_garr_Fire(GetGameObjectMyHandle);"),
      "nothing.inc: fire call after begin")

# идемпотентность: повторный прогон по уже пропатченному файлу — ошибка
try:
    build.patch_unit_script(out1)
    check(False, "idempotency: second run must raise")
except build.PatchError as exc:
    check("already contains" in str(exc), f"idempotency: second run rejected ({exc})")

# негатив: CanGoInside возвращает не Boolean
bad = FAKE_UNIT.replace(
    "function _unit_CanGoInside(const goHnd : Integer; const trgHnd : Integer) : Boolean;",
    "function _unit_CanGoInside(const goHnd : Integer; const trgHnd : Integer) : Integer;")
try:
    build.patch_unit_script(bad)
    check(False, "negative: non-Boolean CanGoInside must raise")
except build.PatchError as exc:
    check("Boolean" in str(exc), f"negative: non-Boolean CanGoInside rejected ({exc})")

# негатив: нет _unit_InitBase
bad2 = FAKE_UNIT.replace("_unit_InitBase", "_unit_InitSomethingElse")
try:
    build.patch_unit_script(bad2)
    check(False, "negative: missing InitBase must raise")
except build.PatchError as exc:
    check("not found" in str(exc), f"negative: missing InitBase rejected ({exc})")

# синтаксис хелперов: ключевые конструкции DWS на месте
for needle in ("gc_obj_usage_shooter", "gc_obj_usage_archer", "gc_obj_usage_tower",
               "gc_obj_usage_hardwall", "gc_obj_usage_weakwall", "gc_argunit_inside",
               "GetGameObjectsInRadius(x, z, maxR, False, False, 0, 0, 0, True,",
               "_unit_TryAttack(h, best, False)", "gProgress.progresstick",
               "GetGameObjectUniqueIdByHandle(contH)"):
    check(needle in "\n".join(build.HELPERS), f"helpers: contains {needle!r}")

# ёмкости генератора == ёмкостям Lua-версии
lua = (ROOT / "mod" / "c3_garrison" / "shared.lua").read_text(encoding="utf-8")
m = re.search(r"CONTAINER_SLOTS\s*=\s*\{(.*?)\n\}", lua, re.S)
lua_slots = {sid: int(v) for sid, v in re.findall(r"^\s*([a-z0-9]+)\s*=\s*(\d+)\s*,", m.group(1), re.M)}
gen_slots = {}
for sids, slots in build.CAPACITY_GROUPS:
    for sid in sids:
        gen_slots[sid] = slots
check(gen_slots == lua_slots, f"capacities match Lua version ({gen_slots} вс {lua_slots})")

# nothing.inc без begin, но с var-блоком в начале: вызов после var-секции
FAKE_NOTHING_VAR = """var i : Integer;
var h : Integer;
// building idle tick
DoSomething(i);
"""
vout = build.patch_nothing(FAKE_NOTHING_VAR)
vlines = vout.split("\n")
call_idx = next(i for i, ln in enumerate(vlines) if "_garr_Fire(GetGameObjectMyHandle);" in ln)
var_idx = next(i for i, ln in enumerate(vlines) if ln.strip() == "var h : Integer;")
check(var_idx < call_idx, "nothing.inc var: fire call after var section")
check(vlines.index("DoSomething(i);") > call_idx, "nothing.inc var: fire call before first statement")

# install без mods.ini: создаёт минимальный mods.ini и копирует мод
import tempfile
with tempfile.TemporaryDirectory() as td:
    td = Path(td)
    fake_build = td / "build_src"
    (fake_build / "data").mkdir(parents=True)
    (fake_build / "data" / "unit.txt").write_text("x", encoding="utf-8")
    fake_game = td / "game"
    (fake_game / "mods").mkdir(parents=True)
    old_build_dir = build.BUILD_DIR
    build.BUILD_DIR = fake_build
    try:
        build.install(fake_game)
    finally:
        build.BUILD_DIR = old_build_dir
    check((fake_game / "mods" / "c3_garrison" / "data" / "unit.txt").is_file(),
          "install (no mods.ini): mod copied")
    mods_ini_text = (fake_game / "mods" / "mods.ini").read_text(encoding="latin-1")
    check("dir = ..\\c3_garrison" in mods_ini_text, "install (no mods.ini): entry registered")
    check("mods : struct.begin" in mods_ini_text and "section.end" in mods_ini_text,
          "install (no mods.ini): minimal structure created")

# install с существующим mods.ini: запись добавляется в конец блока, файл не затирается
with tempfile.TemporaryDirectory() as td:
    td = Path(td)
    fake_build = td / "build_src"
    fake_build.mkdir(parents=True)
    (fake_build / "f.txt").write_text("x", encoding="utf-8")
    fake_game = td / "game"
    (fake_game / "mods").mkdir(parents=True)
    (fake_game / "mods" / "mods.ini").write_text(
        "section.begin\n   mods : struct.begin\n      [*] : struct.begin\n"
        "         dir = ..\\other_mod\n         dis = False\n      struct.end\n"
        "   struct.end\nsection.end\n", encoding="latin-1")
    old_build_dir = build.BUILD_DIR
    build.BUILD_DIR = fake_build
    try:
        build.install(fake_game)
    finally:
        build.BUILD_DIR = old_build_dir
    text = (fake_game / "mods" / "mods.ini").read_text(encoding="latin-1")
    check("dir = ..\\c3_garrison" in text and "dir = ..\\other_mod" in text,
          "install (existing mods.ini): entry appended, other mods kept")

# build(nothing=False): nothing.inc не патчится и не попадает в сборку (бисект ошибок компиляции)
with tempfile.TemporaryDirectory() as td:
    td = Path(td)
    game = td / "game"
    (game / "data" / "scripts" / "lib").mkdir(parents=True)
    (game / "data" / "scripts" / "units" / "building.inc").mkdir(parents=True)
    (game / "data" / "scripts" / "lib" / "unit.script").write_text(FAKE_UNIT, encoding="latin-1")
    (game / "data" / "scripts" / "units" / "building.inc" / "nothing.inc").write_text(FAKE_NOTHING, encoding="latin-1")
    out_dir = td / "out"
    old_build_dir = build.BUILD_DIR
    build.BUILD_DIR = out_dir
    try:
        build.build(game, nothing=False)
        check((out_dir / "data" / "scripts" / "lib" / "unit.script").is_file(),
              "build --no-nothing: unit.script built")
        check(not (out_dir / "data" / "scripts" / "units" / "building.inc" / "nothing.inc").exists(),
              "build --no-nothing: nothing.inc excluded")
        build.build(game, nothing=True)
        check((out_dir / "data" / "scripts" / "units" / "building.inc" / "nothing.inc").is_file(),
              "build default: nothing.inc included")
    finally:
        build.BUILD_DIR = old_build_dir

# nothing.inc начинается с метаданных состояния (section.begin): P5 пропускается, файл не трогаем
FAKE_NOTHING_SECTION = """section.begin
Name = Nothing
UsedFileName =
Code : struct.begin
   [*] = ;
   DoSomething;
   struct.end
section.end
"""
sout = build.patch_nothing(FAKE_NOTHING_SECTION)
check(sout == FAKE_NOTHING_SECTION, "nothing.inc section header: left unchanged")
check("c3_garrison" not in sout, "nothing.inc section header: no marker inserted")

# реальный формат nothing.inc (state description): якорь — блок поиска жертвы в Code struct
FAKE_NOTHING_STATE = """section.begin
   Name = Nothing
   UsedFileName =
   Code : struct.begin
      [*] = ;args arg_obj : TObj;
      [*] = ;var myHnd : Integer = GetGameObjectMyHandle;
      [*] = ;if (TObjProp(pobjprop).searchradius>0) and (arg_obj.bsearchenemy) then
      [*] = ;   _unit_DoSearchVictim(myHnd, false);
   struct.end
section.end
"""
stout = build.patch_nothing(FAKE_NOTHING_STATE)
slines = stout.split("\n")
fire_idx = next((i for i, ln in enumerate(slines) if "_garr_Fire(myHnd);" in ln), None)
anchor_idx = next(i for i, ln in enumerate(slines) if "searchradius>0" in ln)
check(fire_idx is not None, "nothing.inc state: fire call inserted")
check(fire_idx is not None and fire_idx < anchor_idx, "nothing.inc state: inserted before victim-search block")
check(fire_idx is not None and slines[fire_idx].strip().startswith("[*] = ;"),
      "nothing.inc state: line in [*] = ; struct format")
check(fire_idx is not None and "section.begin" in slines[0], "nothing.inc state: header untouched")

print()
if failures:
    print(f"{len(failures)} FAILURES")
    sys.exit(1)
print("all modman generator tests passed")
