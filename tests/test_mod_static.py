"""Статические проверки мода c3_garrison (без установленной игры).

Запуск:  python3 tests/test_mod_static.py
Проверяет: манифест, обе стороны Lua на месте, список sid контейнеров совпадает
с типами башен/стен оригинальной игры, обязательные хуки присутствуют.
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MOD = ROOT / "mod" / "c3_garrison"

EXPECTED_SIDS = {
    # башни
    "eurtow", "rustow", "turtow",
    # каменные стены и ворота
    "eurswa", "russwa", "turswa", "eursga", "russga", "tursga",
    # деревянные стены и ворота
    "ukrwwa", "ukrwga",
}

failures = []


def check(cond, message):
    print(("OK  " if cond else "FAIL") + " " + message)
    if not cond:
        failures.append(message)


def read(name):
    p = MOD / name
    check(p.is_file(), f"{name} exists")
    return p.read_text(encoding="utf-8") if p.is_file() else ""


manifest = read("manifest.lua")
shared = read("shared.lua")
client = read("client.lua")

check('id = "c3_garrison"' in manifest, "manifest id")
check('multiplayer = "required"' in manifest, "manifest multiplayer=required (правила мира)")
check('shared = "shared.lua"' in manifest, "manifest shared")
check('client = "client.lua"' in manifest, "manifest client")

# sid контейнеров из таблицы CONTAINER_SLOTS в shared.lua
m = re.search(r"CONTAINER_SLOTS\s*=\s*\{(.*?)\n\}", shared, re.S)
check(m is not None, "CONTAINER_SLOTS found in shared.lua")
sids = {}
if m:
    for sid, slots in re.findall(r"^\s*([a-z0-9]+)\s*=\s*(\d+)\s*,", m.group(1), re.M):
        sids[sid] = int(slots)
check(set(sids) == EXPECTED_SIDS, f"container sids == game towers/walls (got {sorted(sids)})")
check(all(v > 0 for v in sids.values()), "all slots > 0")

for needle, label in [
    ('balance.setProp(sid, "transport", slots)', "capacity via transport field"),
    ('events.on("game.start"', "apply at game.start"),
    ('events.on("unit.order"', "entry restriction hook"),
    ("_unit_TryAttack(h, best, False)", "garrison fire via _unit_TryAttack"),
    ("_misc_GetObjectArgData", "inside list via gc_argunit_inside arg"),
    ("gc_argunit_inside", "gc_argunit_inside constant"),
    ("_unit_GoOutside(h, False, True)", "exit via _unit_GoOutside"),
    ('net.on("garrison_exit"', "exit request handler (server side)"),
    ("game.playerIndexOf", "requester taken from sender, not payload"),
    ('events.on("game.tick"', "tick loop"),
]:
    check(needle in shared, f"shared.lua: {label}")

for needle, label in [
    ('input.bind("F6"', "F6 hotkey"),
    ('net.send("garrison_exit"', "exit request to server"),
    ("gSelectedObjects", "selection read on client"),
]:
    check(needle in client, f"client.lua: {label}")

print()
if failures:
    print(f"{len(failures)} FAILURES")
    sys.exit(1)
print("all static checks passed")
