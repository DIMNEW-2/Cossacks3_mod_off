-- c3_garrison (shared) — правила мира для сетевой игры.
--
-- Что делает:
--   1. На старте партии задаёт типам башен и сегментов стен ёмкость `transport`
--      (поле TObjProp.transport — то же, что у паромов). После этого ванильный путь входа
--      (_unit_CanGoInside: не-здание сухопутный юнит -> объект с transport > 0,
--      приказ gototransport, _unit_DoHideInside) начинает работать и для башен/стен:
--      игрок просто кликает ПКМ по своей башне/стене выделенными стрелками.
--   2. Ограничивает вход в башни/стены только стрелками и лучниками (usage shooter/archer):
--      приказ gototransport остальным отменяется в unit.order, резерв insidereserved
--      возвращается (см. CONFIG.FIX_RESERVATION_ON_CANCEL и docs/GARRISON_DESIGN.md).
--   3. Стрельба гарнизона: скрытые inside-юниты сами не действуют, поэтому раз в несколько
--      тиков shared-скрипт находит им врага в радиусе их оружия и вызывает движковый
--      _unit_TryAttack(h, trg, False). Паузу/стоимость выстрела/дальность проверяет сама игра.
--      Башня при этом продолжает стрелять своим собственным орудием как в ваниле.
--   4. Выход по запросу клиента (F6): очередь выхода, по одному юниту каждые ~0.5 c
--      через _unit_GoOutside(h, False, True) — тот же вызов, что у ванильного TryExitUnits.
--
-- Всё ниже — клиентские запросы (net.on "garrison_exit") валидируются по владельцу: клиент
-- не может выгнать чужих юнитов. Номер игрока берётся из отправителя, а не из данных.

local CONFIG = {
    -- Режимы стрельбы гарнизона: "tryattack" | "none".
    FIRE_MODE = "tryattack",
    -- Отменять ли gototransport не-стрелкам в башню/стену (и возвращать ли insidereserved).
    RESTRICT_TO_SHOOTERS = true,
    FIX_RESERVATION_ON_CANCEL = true,
    -- Тики между обработками: контейнер обслуживается раз в FIRE_INTERVAL тиков (грубо ~0.5 c
    -- при 32 тиках/с; точный ритм задаёт сама игра через паузы оружия в TryAttack).
    FIRE_INTERVAL = 16,
    CONTAINERS_PER_TICK = 4,
    EXIT_INTERVAL = 16, -- тиков между выходами одного здания (~0.5 c)
}

-- Ёмкость (transport) по типам. sid: три башни и все сегменты стен из оригинальной игры.
-- Сегменты стен — отдельные объекты; ворота — тоже сегменты (полная ячейка ворот состоит
-- из трёх одинаковых сегментов, у каждого своя ёмкость).
local CONTAINER_SLOTS = {
    -- Башни (usage = gc_obj_usage_tower), стреляют сами + гарнизон.
    eurtow = 10,
    rustow = 10,
    turtow = 10,
    -- Каменные стены и ворота (usage = gc_obj_usage_hardwall).
    eurswa = 3,
    russwa = 3,
    turswa = 3,
    eursga = 2,
    russga = 2,
    tursga = 2,
    -- Деревянные стены и ворота (usage = gc_obj_usage_weakwall).
    ukrwwa = 2,
    ukrwga = 2,
}

local USAGE_SHOOTER = 21 -- gc_obj_usage_shooter
local USAGE_ARCHER = 30 -- gc_obj_usage_archer

local function sidOf(handle)
    handle = math.tointeger(tonumber(handle) or 0)
    if not handle or handle == 0 then return nil end
    local ok, sid = pcall(native.GetGameObjectBaseNameByHandle, handle)
    if ok and sid and sid ~= "" then return tostring(sid):lower() end
    return nil
end

local function isContainerSid(sid)
    return sid ~= nil and CONTAINER_SLOTS[sid] ~= nil
end

local function objGet(handle, field)
    local ok, v = pcall(objects.get, handle, field)
    if ok then return v end
    return nil
end

-- usage юнита по его sid (кэш; баланс читается один раз на тип).
local usageCache = {}
local function usageOfSid(sid)
    if not sid then return nil end
    if usageCache[sid] ~= nil then return usageCache[sid] end
    local ok, data = pcall(balance.get, sid)
    local usage = nil
    if ok and data and data.prop then usage = tonumber(data.prop.usage) end
    usageCache[sid] = usage or -1
    return usage
end

local function isShooterHandle(handle)
    local usage = usageOfSid(sidOf(handle))
    return usage == USAGE_SHOOTER or usage == USAGE_ARCHER
end

-- ---------------------------------------------------------------------------
-- 1. Ёмкости типов в начале партии (и при загрузке сохранения).
events.on("game.start", function()
    if balance.refresh then pcall(balance.refresh) end
    usageCache = {}
    for sid, slots in pairs(CONTAINER_SLOTS) do
        local ok, err = pcall(function()
            balance.setProp(sid, "transport", slots)
            balance.setProp(sid, "peasantabsorber", 0) -- вход только как в транспорт, не как в шахту
            balance.setProp(sid, "exitmaxdelay", 0.5) -- ритм выхода для ванильных exitunits
        end)
        if ok then
            log.info(string.format("garrison: %s transport=%d", sid, slots))
        else
            log.warn(string.format("garrison: не удалось задать ёмкость типу %s: %s", sid, tostring(err)))
        end
    end
end)

-- ---------------------------------------------------------------------------
-- 2. Ограничение входа: только стрелки/лучники, только свои (или союзные) объекты.
events.on("unit.order", function(_, handle, orderType, target)
    if orderType ~= "gototransport" then return nil end
    if not isContainerSid(sidOf(target)) then return nil end

    handle = math.tointeger(tonumber(handle) or 0)
    target = math.tointeger(tonumber(target) or 0)
    if not handle or not target or handle == 0 or target == 0 then return true end

    local reason = nil
    if objGet(handle, "bdead") then
        reason = "unit dead"
    elseif (objGet(handle, "insideofuid") or 0) ~= 0 then
        reason = "unit already inside something"
    elseif CONFIG.RESTRICT_TO_SHOOTERS and not isShooterHandle(handle) then
        reason = "not a shooter/archer"
    end

    if not reason then
        -- Цель должна быть своей или союзной для этого юнита.
        local up = objGet(handle, "pl")
        local tp = objGet(target, "pl")
        if up ~= nil and tp ~= nil and up ~= tp then
            local ok, mask = pcall(game.evalInt, string.format("gPlayer[%d].myplmask", math.floor(up)))
            if ok and mask and (math.floor(mask) & (1 << math.floor(tp))) == 0 then
                reason = "target not friendly"
            end
        end
    end

    if reason then
        if CONFIG.FIX_RESERVATION_ON_CANCEL then
            -- _unit_OrderGoInside мог уже увеличить insidereserved цели; возвращаем слот.
            pcall(game.exec, string.format(
                "if TObj(_unit_GetTObj(%d)).insidereserved > 0 then "
                .. "TObj(_unit_GetTObj(%d)).insidereserved := TObj(_unit_GetTObj(%d)).insidereserved - 1;",
                target, target, target))
        end
        log.info(string.format("garrison: order gototransport cancelled (%s): unit #%s -> #%s",
            reason, tostring(handle), tostring(target)))
        return true
    end
    return nil
end)

-- ---------------------------------------------------------------------------
-- 3. Стрельба гарнизона.
-- Один Pascal-вызов на контейнер: для каждого inside-стрелка ищем ближайшего врага
-- в радиусе его оружия и зовём _unit_TryAttack. Возвращает "h,trg,res;..." для лога.
local FIRE_CODE = [[
var contH : Integer = %d;
var s : String = '';
var insideList : Pointer = _misc_GetObjectArgData(contH, gc_argunit_inside);
if insideList <> nil then
for i1 := 0 to TIntegerList(insideList).GetCount - 1 do
begin
   var h : Integer = TIntegerList(insideList).Get(i1);
   var pobj : Pointer = _unit_GetTObj(h);
   if (pobj <> nil) and (not TObj(pobj).bdead) and (TObj(pobj).insideofuid <> 0) then
   begin
      var cid : Integer = TObj(pobj).cid;
      var id : Integer = TObj(pobj).id;
      var pl : Integer = TObj(pobj).pl;
      var us : Integer = gObjProp[cid][id].usage;
      if (us = gc_obj_usage_shooter) or (us = gc_obj_usage_archer) then
      begin
         var maxR : Float = 0;
         var k : Integer;
         for k := 0 to 3 do
         if gObjProp[cid][id].weapon[k].enabled then
            maxR := MaxFloat(maxR, gPlayer[pl].objbase[cid][id].weapon[k].radiusmax);
         if maxR > 0 then
         begin
            var x : Float = GetGameObjectPositionXByHandle(h);
            var z : Float = GetGameObjectPositionZByHandle(h);
            var best : Integer = 0;
            var bestD : Float = maxR * maxR;
            GetGameObjectsInRadius(x, z, maxR, False, False, 0, '', 0, True, False, False, False, False, False);
            for j := 0 to GetGameObjectListCount - 1 do
            begin
               var th : Integer = GetGameObjectListByIndex(j);
               var tpobj : Pointer = _unit_GetTObj(th);
               if (tpobj <> nil) and (not TObj(tpobj).bdead) and (TObj(tpobj).insideofuid = 0) then
               begin
                  var tpl : Integer = TObj(tpobj).pl;
                  if (tpl >= 0) and ((gPlayer[pl].enemyplmask and (1 shl tpl)) <> 0) then
                  begin
                     var dx : Float = GetGameObjectPositionXByHandle(th) - x;
                     var dz : Float = GetGameObjectPositionZByHandle(th) - z;
                     var d2 : Float = dx * dx + dz * dz;
                     if d2 < bestD then begin bestD := d2; best := th; end;
                  end;
               end;
            end;
            if best <> 0 then
            begin
               var res : Integer = _unit_TryAttack(h, best, False);
               s := s + IntToStr(h) + ',' + IntToStr(best) + ',' + IntToStr(res) + ';';
            end;
         end;
      end;
   end;
end;
ML_RET(s);
]]

local tickCount = 0
local containers = {} -- {handle=...} актуальный список каждые 64 тика
local containerCursor = 1
local lastFireLogTick = 0

local function refreshContainers()
    containers = {}
    local ok, list = pcall(objects.list)
    if not ok or not list then return end
    for _, h in ipairs(list) do
        if isContainerSid(sidOf(h)) and objGet(h, "bbuilt") and not objGet(h, "bdead") then
            containers[#containers + 1] = h
        end
    end
end

-- ---------------------------------------------------------------------------
-- 4. Очередь выхода (запрос клиента F6 обрабатывается в net.on ниже).
local exitQueues = {} -- containerHandle -> { units = {h,...}, nextTick = n }

local function enqueueExit(containerHandle, unitHandle)
    local q = exitQueues[containerHandle]
    if not q then
        q = { units = {}, nextTick = tickCount }
        exitQueues[containerHandle] = q
    end
    q.units[#q.units + 1] = unitHandle
end

local function insideHandles(containerHandle)
    local out = {}
    local ok, text = pcall(game.exec, string.format([[
var insideList : Pointer = _misc_GetObjectArgData(%d, gc_argunit_inside);
var s : String = '';
var i : Integer;
if insideList <> nil then
for i := 0 to TIntegerList(insideList).GetCount - 1 do
   s := s + IntToStr(TIntegerList(insideList).Get(i)) + ',';
ML_RET(s);
]], containerHandle))
    if ok and text then
        for num in tostring(text):gmatch("(%d+)") do
            out[#out + 1] = tonumber(num)
        end
    end
    return out
end

net.on("garrison_exit", function(data, from)
    local who = nil
    local okWho, idx = pcall(game.playerIndexOf, from)
    if okWho then who = idx end
    if who == nil and data then who = tonumber(data.player) end
    if who == nil or not data or not data.handles then return end

    local queued = 0
    for _, raw in ipairs(data.handles) do
        local h = math.tointeger(tonumber(raw) or 0)
        if h and h ~= 0 and isContainerSid(sidOf(h)) then
            local owner = objGet(h, "pl")
            if owner ~= nil and math.floor(owner) == math.floor(who) and not objGet(h, "bdead") then
                for _, uh in ipairs(insideHandles(h)) do
                    enqueueExit(h, uh)
                    queued = queued + 1
                end
            end
        end
    end
    if queued > 0 then
        log.info(string.format("garrison: выход запрошен игроком %s, юнитов в очереди: %d",
            tostring(who), queued))
    end
end)

local function processExitQueues()
    for containerHandle, q in pairs(exitQueues) do
        if #q.units == 0 then
            exitQueues[containerHandle] = nil
        elseif tickCount >= (q.nextTick or 0) then
            local uh = table.remove(q.units, 1)
            q.nextTick = tickCount + CONFIG.EXIT_INTERVAL
            -- Тот же вызов, что внутри ванильного _unit_TryExitUnits -> _unit_GoOutside.
            local ok, err = pcall(game.exec, string.format(
                "var h : Integer = %d; _unit_GoOutside(h, False, True);", uh))
            if not ok then
                log.warn(string.format("garrison: _unit_GoOutside(#%s) failed: %s (см. docs/GARRISON_DESIGN.md)",
                    tostring(uh), tostring(err)))
                exitQueues[containerHandle] = nil
            end
        end
    end
end

-- ---------------------------------------------------------------------------
events.on("game.tick", function()
    tickCount = tickCount + 1

    if tickCount % 64 == 1 then
        refreshContainers()
    end

    processExitQueues()

    if CONFIG.FIRE_MODE ~= "tryattack" then return end
    if #containers == 0 then return end
    if tickCount % CONFIG.FIRE_INTERVAL ~= 0 then return end

    local processed = 0
    local logParts = {}
    while processed < CONFIG.CONTAINERS_PER_TICK do
        if containerCursor > #containers then containerCursor = 1 end
        local h = containers[containerCursor]
        containerCursor = containerCursor + 1
        processed = processed + 1

        local ok, text = pcall(game.exec, string.format(FIRE_CODE, h))
        if not ok then
            log.warn(string.format("garrison: fire step failed for #%s: %s", tostring(h), tostring(text)))
        elseif text and text ~= "" then
            logParts[#logParts + 1] = string.format("#%s: %s", tostring(h), tostring(text))
        end
        if containerCursor > #containers then break end
    end

    -- Коды _unit_TryAttack в лог — не чаще раза в ~10 c, чтобы диагностировать стрельбу изнутри.
    if #logParts > 0 and tickCount - lastFireLogTick >= 320 then
        lastFireLogTick = tickCount
        log.info("garrison fire (unit,target,tryattack_res): " .. table.concat(logParts, " | "))
    end
end)
