-- c3_garrison (client) — только ввод: клавиша F6 просит сервер выгнать гарнизон
-- из выделенных башен/стен. Сам клиент ничего в мире не меняет (net.send -> shared net.on).
--
-- Управление:
--   ПКМ по своей башне/сегменту стены выделенными стрелками — заход внутрь (ванильный приказ).
--   F6 при выделенной башне/стене — все внутри выходят по одному (exitmaxdelay между юнитами,
--   первый выходит сразу). Ванильная панель здания также показывает юнитов внутри и их выход.

local function selectedHandles()
    local out = {}
    local ok, count = pcall(game.evalInt, "gSelectedObjects.GetCount")
    if not ok or not count then return out end
    for i = 0, math.floor(count) - 1 do
        local okOne, h = pcall(game.evalInt, string.format("gSelectedObjects.Get(%d)", i))
        if okOne and h and math.floor(h) ~= 0 then
            out[#out + 1] = math.floor(h)
        end
    end
    return out
end

events.on("game.start", function()
    log.info("garrison: ПКМ по башне/стене — стрелки внутрь; F6 — выгнать гарнизон выделенного здания")
end)

input.bind("F6", function()
    if not game.isInGame() then return end
    local handles = selectedHandles()
    if #handles == 0 then
        log.info("garrison: F6 — ничего не выделено")
        return
    end
    net.send("garrison_exit", { handles = handles })
    log.info(string.format("garrison: F6 — запрос выхода для выделенных объектов: %d", #handles))
end)
