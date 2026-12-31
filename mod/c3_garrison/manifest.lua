-- c3_garrison — гарнизон стрелков в башнях и на стенах для официальной Cossacks 3 (2.2.3).
-- Механизм: ванильный inside-контейнер (тот же, что шахты и транспорты), ёмкость — поле
-- TObjProp.transport на типах башен/стен. Подробнее: docs/GARRISON_DESIGN.md в репозитории мода.
return {
    id = "c3_garrison",
    name = "Garrison Towers & Walls",
    version = "0.1.0",
    author = "Cossacks3_mod_off",
    description = "Стрелки и лучники могут заходить внутрь башен и на стены (ПКМ по башне/сегменту стены), "
        .. "стрелять изнутри (TryAttack), выходить по F6. Экспериментальная версия для модлоадера OverlordDev.",
    enabled = true,

    -- client: клавиша F6 (выход гарнизона выделенного здания), запрос серверу по net.send.
    client = "client.lua",
    -- shared: правила мира одинаковые на всех машинах — ёмкости типов, ограничение входа,
    -- стрельба гарнизона по тикам, очередь выхода. В сети нужен у всех игроков.
    shared = "shared.lua",

    multiplayer = "required",
    priority = 0,
}
