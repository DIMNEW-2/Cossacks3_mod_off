"""Сценарный тест shared.lua на стабах API модлоадера (нужен lupa: pip install lupa).

Запуск:  python3 tests/run_lua_tests.py
Если lupa нет — тест пропускается (exit 0 с пометкой), синтаксис Lua при этом
проверяется хотя бы статическим тестом tests/test_mod_static.py.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SHARED = ROOT / "mod" / "c3_garrison" / "shared.lua"

try:
    from lupa import LuaRuntime
except ImportError:
    print("SKIP: lupa not installed (pip install lupa)")
    sys.exit(0)

STUBS = r"""
handlers = {}
execLog = {}
props = {}
sidByHandle = {}
objFields = {}
usageBySid = { musketeer18 = 21, pikeman = 20, archertur = 30 }
masks = { ["gPlayer[0].myplmask"] = 1 }  -- игрок 0: только сам себе союзник

log = { info = function(...) end, warn = function(...) end, error = function(...) end }
events = { on = function(name, fn) handlers[name] = fn end }
net = { on = function(name, fn) handlers["net:" .. name] = fn end }
balance = {
    refresh = function() end,
    setProp = function(sid, field, value) props[sid .. ":" .. field] = value end,
    get = function(sid) return { prop = { usage = usageBySid[sid] } } end,
}
native = { GetGameObjectBaseNameByHandle = function(h) return sidByHandle[h] end }
objects = {
    get = function(h, f) local t = objFields[h]; return t and t[f] end,
    list = function() return { 500 } end,
}
game = {
    exec = function(code)
        execLog[#execLog + 1] = code
        if code:find("_unit_TryAttack", 1, true) then return "101,202,0;" end
        if code:find("_unit_GoOutside", 1, true) then return "" end
        if code:find("gc_argunit_inside", 1, true) then return "101,102," end
        return ""
    end,
    evalInt = function(expr) return masks[expr] or 0 end,
    playerIndexOf = function(from) return from end,
}
"""

lua = LuaRuntime(unpack_returned_tuples=True)
lua.execute(STUBS)
lua.execute(SHARED.read_text(encoding="utf-8"))

failures = []


def check(cond, message):
    print(("OK  " if cond else "FAIL") + " " + message)
    if not cond:
        failures.append(message)


def call(body):
    lua.execute(body)


# 1) game.start: ёмкости всем типам
call("handlers['game.start']()")
props = lua.eval("_G.props")
for sid, slots in [("eurtow", 10), ("rustow", 10), ("turtow", 10),
                   ("eurswa", 3), ("russwa", 3), ("turswa", 3),
                   ("eursga", 2), ("russga", 2), ("tursga", 2),
                   ("ukrwwa", 2), ("ukrwga", 2)]:
    check(props[sid + ":transport"] == slots, f"{sid}:transport == {slots}")
    check(props[sid + ":exitmaxdelay"] == 0.5, f"{sid}:exitmaxdelay == 0.5")

# 2) unit.order: пикинёр в свою башню — приказ отменён, слот возвращён;
#    мушкетёр — разрешён; мушкетёр в чужую башню — отменён.
call("""
sidByHandle[1] = "musketeer18"; objFields[1] = { pl = 0, bdead = false, insideofuid = 0 }
sidByHandle[2] = "pikeman";      objFields[2] = { pl = 0, bdead = false, insideofuid = 0 }
sidByHandle[500] = "eurtow";     objFields[500] = { pl = 0, bdead = false, bbuilt = true, insidereserved = 3 }
""")
def exec_values():
    return [str(c) for c in lua.eval("_G.execLog").values()]


r_pike = lua.eval("handlers['unit.order']('unit.order', 2, 'gototransport', 500, 0, 0)")
check(r_pike is True, "pikeman -> tower: order cancelled")
execs = exec_values()
check(any("insidereserved" in str(c) for c in execs), "insidereserved returned on cancel")
r_musk = lua.eval("handlers['unit.order']('unit.order', 1, 'gototransport', 500, 0, 0)")
check(r_musk is None or r_musk == lua.eval("nil"), "musketeer -> own tower: order allowed")
call("objFields[500].pl = 3")
r_enemy = lua.eval("handlers['unit.order']('unit.order', 1, 'gototransport', 500, 0, 0)")
check(r_enemy is True, "musketeer -> enemy tower: order cancelled")
call("objFields[500].pl = 0")

# 3) net garrison_exit от владельца -> очередь; чужая башня игнорируется.
call("objFields[501] = { pl = 1, bdead = false } sidByHandle[501] = 'eurtow'")
call("handlers['net:garrison_exit']({ handles = { 500, 501 } }, 0)")
call("for i = 1, 40 do handlers['game.tick']('game.tick') end")
execs = exec_values()
go = [c for c in execs if "_unit_GoOutside" in c]
check(len(go) == 2, f"exit queue drained both insiders (got {len(go)} GoOutside calls)")
check(any("= 101" in c for c in go) and any("= 102" in c for c in go),
      "GoOutside called for units 101 and 102 only (not from foreign tower 501)")

# 4) огонь по тикам: TryAttack вызван для контейнера 500.
check(any("_unit_TryAttack" in c and "contH : Integer = 500" in c for c in execs),
      "fire step ran _unit_TryAttack for container 500")

print()
if failures:
    print(f"{len(failures)} FAILURES")
    sys.exit(1)
print("all lua logic tests passed")
