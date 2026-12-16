"""
Reversible patcher for upstream MarneBF/Tonga-Bots to enable 32v32 vehicle battles:
  - Tested against upstream MarneBF/Tonga-Bots commit:
      ece6e02ff8c7a2faa332a97dc561de3604e2d0b4 (plugin.json v0.1.0)
  - Per-map automatic presets:
      * mp_arcticfjell          -> pure aircraft (up to --max-planes per team, default 32)
      * mp_hannut / mp_hannut_us -> pure tanks    (up to --max-tanks per team, default 32;
                                   lower to 16 or 20 on mid-range CPUs for smoother FPS)
  - Universal Vehicles MOD compatibility: skips only pure squad call-in spawners while
    allowing regular tank spawners that also list Sturmtiger / Crocodile / Calliope.
  - Per-team slot & active vehicle counting, short deploy queueing, and fast 2 s retry pause.
  - Optional anti-air bans (--ban-aa-tanks and --ban-aa-launchers).

Always saves clean `.pre32v32.bak` backups before editing so `--restore` cleanly reverts.

Usage:
  python apply_bots_patch.py --bots-dir "C:\\Games\\Battlefield V\\plugins\\Tonga-Bots" --apply
  python apply_bots_patch.py --bots-dir "C:\\Games\\Battlefield V\\plugins\\Tonga-Bots" --apply --max-tanks 20
  python apply_bots_patch.py --bots-dir "C:\\Games\\Battlefield V\\plugins\\Tonga-Bots" --restore
"""

import argparse
import pathlib
import re
import shutil


TESTED_UPSTREAM_COMMIT = "ece6e02ff8c7a2faa332a97dc561de3604e2d0b4"


def replace_once(text: str, old: str, new: str, label: str) -> str:
    cnt = text.count(old)
    if cnt != 1:
        raise RuntimeError(
            f"Patch anchor '{label}' expected 1 match, found {cnt}. "
            f"(Tested against MarneBF/Tonga-Bots commit {TESTED_UPSTREAM_COMMIT[:7]}; "
            "upstream files may have changed or .pre32v32.bak may be out of sync.)"
        )
    return text.replace(old, new, 1)


def replace_regex_once(text: str, pattern: str, repl: str, label: str) -> str:
    new_text, cnt = re.subn(pattern, repl, text, count=0, flags=re.MULTILINE | re.DOTALL)
    if cnt != 1:
        raise RuntimeError(
            f"Regex anchor '{label}' expected 1 match, found {cnt}. "
            f"(Tested against MarneBF/Tonga-Bots commit {TESTED_UPSTREAM_COMMIT[:7]}; "
            "upstream files may have changed or .pre32v32.bak may be out of sync.)"
        )
    return new_text


def patch_tank_deploys(orig: str, max_planes: int, max_tanks: int, ban_aa_tanks: bool) -> str:
    text = orig

    # 1. Replace planeSlotsByTeam + botPlaneCap header with per-map profiles & tank/plane caps
    header_repl = f"""local TANKS_PER_TEAM = 3
-- Target simultaneous vehicles per team on 32v32 maps.
-- Enabled spawners still gate whether that vehicle class exists on the map (slots > 0),
-- while humans on a team keep their own slots reserved.
local MAX_PLANES_PER_TEAM = {max_planes}
local MAX_TANKS_PER_TEAM = {max_tanks}
local VEHICLE_QUEUE_MAX_WAITS = 12 -- max ~12 s waiting for a busy spawner before falling back to infantry

-- Per-map presets (matched against lowercase map basename from Game:GetMapName()).
local MAP_PROFILES = {{
    mp_arcticfjell = {{ maxPlanes = {max_planes}, maxTanks = 0, priority = "plane" }},
    mp_hannut      = {{ maxPlanes = 0, maxTanks = {max_tanks}, priority = "tank" }},
    mp_hannut_us   = {{ maxPlanes = 0, maxTanks = {max_tanks}, priority = "tank" }},
}}
local DEFAULT_PROFILE = {{ maxPlanes = MAX_PLANES_PER_TEAM, maxTanks = TANKS_PER_TEAM, priority = "plane" }}

local function currentProfile()
    local raw = (Game and Game.GetMapName and Game:GetMapName()) or ""
    local name = (raw:match("([^/]+)$") or raw):lower()
    return MAP_PROFILES[name] or DEFAULT_PROFILE, name
end

local planeSlotsByTeam = {{ [1] = 0, [2] = 0 }}
local planeTotalByTeam = {{ [1] = 0, [2] = 0 }}
local tankSlotsByTeam = {{ [1] = 0, [2] = 0 }}
local tankTotalByTeam = {{ [1] = 0, [2] = 0 }}
local lastLoggedPlanes = {{ [1] = -1, [2] = -1 }}
local lastLoggedTanks = {{ [1] = -1, [2] = -1 }}

-- How many bot planes this team may have. slots: plane spawners. humans: real players.
local function botPlaneCap(slots, humans, limit)
    local maxP = limit ~= nil and limit or MAX_PLANES_PER_TEAM
    if slots <= 0 or maxP <= 0 then
        return 0
    end
    local cap = maxP - humans
    if cap < 0 then
        return 0
    end
    return cap
end

-- How many bot tanks this team may have. slots: tank spawners. humans: real players.
local function botTankCap(slots, humans, limit)
    local maxT = limit ~= nil and limit or MAX_TANKS_PER_TEAM
    if slots <= 0 or maxT <= 0 then
        return 0
    end
    local cap = maxT - humans
    if cap < 0 then
        return 0
    end
    return cap
end"""

    text = replace_regex_once(
        text,
        r"local TANKS_PER_TEAM = \d+.*?local function botPlaneCap\(slots, humans\).*?^end",
        header_repl,
        "TankDeploys header & botPlaneCap",
    )

    # 2. Extend NO_BOT / CALL_INS (for Universal Vehicles compatibility) and optional AA tank ban
    text = replace_once(
        text,
        '\n    "ChurchillCrocodile", "Sherman_Calliope" }',
        '\n    "ChurchillCrocodile", "Sherman_Calliope", "Calliope", "Hachi" }',
        "NO_BOT list",
    )
    text = replace_once(
        text,
        'local CALL_INS = { "Sturmtiger", "ChurchillCrocodile", "Sherman_Calliope" }',
        'local CALL_INS = { "Sturmtiger", "ChurchillCrocodile", "Sherman_Calliope", "Calliope", "Hachi" }',
        "CALL_INS list",
    )
    if ban_aa_tanks:
        text = replace_regex_once(
            text,
            r"local AA_TANKS_PER_TEAM = \d+[^\n]*",
            "local AA_TANKS_PER_TEAM = 0 -- disabled for pure air/tank mode; set to 1 to allow mobile AA",
            "AA_TANKS_PER_TEAM",
        )

    # 3. Reset new state tables
    text = replace_once(
        text,
        "    planeSlotsByTeam = { [1] = 0, [2] = 0 }\n    levelStart = Clock.now",
        "    planeSlotsByTeam = { [1] = 0, [2] = 0 }\n"
        "    planeTotalByTeam = { [1] = 0, [2] = 0 }\n"
        "    tankSlotsByTeam = { [1] = 0, [2] = 0 }\n"
        "    tankTotalByTeam = { [1] = 0, [2] = 0 }\n"
        "    lastLoggedPlanes = { [1] = -1, [2] = -1 }\n"
        "    lastLoggedTanks = { [1] = -1, [2] = -1 }\n"
        "    levelStart = Clock.now",
        "TankDeploys.Reset",
    )

    # 4. Update botVehicles to count pure armour in mass tank mode
    text = replace_once(
        text,
        'local function botVehicles(team, isBot, kind)\n    local count = 0\n    for _, v in ipairs(Vehicles.List()) do\n        local mine = kind == "plane" and isPlane(v.type) or (kind ~= "plane" and (v.armour or isHalftrack(v.type)))',
        'local function botVehicles(team, isBot, kind)\n    local prof = currentProfile()\n    local tankOnly = prof.maxTanks >= 16\n    local count = 0\n    for _, v in ipairs(Vehicles.List()) do\n        local mine = kind == "plane" and isPlane(v.type)\n            or (kind ~= "plane" and (tankOnly and v.armour or (v.armour or isHalftrack(v.type))))',
        "botVehicles",
    )

    # 5. Replace planesOpenFor + rescan with full tank/plane per-team scan & Universal Vehicles fix
    rescan_repl = """local function activePlanes(team)
    local count = 0
    for _, v in ipairs(Vehicles.List()) do
        if isPlane(v.type) and v.entity.isValid then
            local driver = v.entity:GetPlayerInEntry(0)
            if driver and driver.teamId == team then
                count = count + 1
            end
        end
    end
    return count
end

local function activeTanks(team)
    local prof = currentProfile()
    local tankOnly = prof.maxTanks >= 16
    local count = 0
    for _, v in ipairs(Vehicles.List()) do
        local isMine = tankOnly and v.armour or (v.armour or isHalftrack(v.type))
        if isMine and v.entity.isValid then
            local driver = v.entity:GetPlayerInEntry(0)
            if driver and driver.teamId == team then
                count = count + 1
            end
        end
    end
    return count
end

local function planesOpenFor(team, isBot)
    if isBot == nil then
        return false
    end
    local prof = currentProfile()
    local slots = planeTotalByTeam[team] or 0
    if slots <= 0 then
        slots = planeSlotsByTeam[team] or 0
    end
    return botVehicles(team, isBot, "plane") < botPlaneCap(slots, humansOnTeam(team), prof.maxPlanes)
end

local function tanksOpenFor(team, isBot)
    if isBot == nil then
        return false
    end
    local prof = currentProfile()
    local slots = tankTotalByTeam[team] or 0
    if slots <= 0 then
        slots = tankSlotsByTeam[team] or 0
    end
    return botVehicles(team, isBot, "tank") < botTankCap(slots, humansOnTeam(team), prof.maxTanks)
end

local function isPureCallInSpawner(allBundles)
    local hasCallIn, hasRegularTankOrPlane = false, false
    for _, name in ipairs(allBundles or {}) do
        local low = name:lower()
        local isCI = false
        for _, mark in ipairs(CALL_INS) do
            if low:find(mark:lower(), 1, true) ~= nil then
                isCI = true
                break
            end
        end
        if isCI then
            hasCallIn = true
        elseif allowedPlane(name) or low:find("/vehicle_tank_", 1, true) ~= nil then
            hasRegularTankOrPlane = true
        end
    end
    return hasCallIn and not hasRegularTankOrPlane
end

local allowed

local function rescan(deltaTime)
    scanTimer -= deltaTime
    if scanTimer > 0 then
        return
    end
    scanTimer = SCAN
    spawners = {}
    local iterator = EntityManager:GetIterator("ServerBFSoldierSpawnEntity")
    local entity = iterator:Next()
    while entity do
        local spawner = VehicleSpawnerEntity(entity)
        if spawner and spawner.offersVehicles then
            -- Skip pure squad call-in spawners, but keep normal tank spawners even when a mod adds
            -- Sturmtiger/Crocodile/Calliope alongside regular tanks (filtered per-bundle by allowed()).
            local all = spawner:GetVehicleBundles()
            local pureCallIn = isPureCallInSpawner(all)
            if not pureCallIn then
                table.insert(spawners, spawner)
            end
            if not seenSpawners[spawner.uniqueId] then
                seenSpawners[spawner.uniqueId] = true
                local short = {}
                for _, name in ipairs(all) do
                    table.insert(short, name:match("[^/]+$") or name)
                end
                Log.Limited("vehicle spawner", string.format("tank deploys: spawner %s%s offers %d: %s", tostring(spawner.uniqueId),
                    pureCallIn and " (squad call-in, skipped)" or "", #all, table.concat(short, ", ")))
            end
        end
        entity = iterator:Next()
    end
    local pCount = { [1] = 0, [2] = 0 }
    local pTotal = { [1] = 0, [2] = 0 }
    local tCount = { [1] = 0, [2] = 0 }
    local tTotal = { [1] = 0, [2] = 0 }
    for _, spawner in ipairs(spawners) do
        if spawner.isValid then
            local asSpawn = SpawnEntity(spawner)
            local enabled = asSpawn == nil or asSpawn.isEnabled
            for team = 1, 2 do
                local teamOk = asSpawn == nil or asSpawn.team == nil or asSpawn.team == 0 or asSpawn.team == team
                if teamOk then
                    local hasPlane, hasTank = false, false
                    for _, name in ipairs(spawner:GetVehicleBundles(team) or {}) do
                        if not hasPlane and allowedPlane(name) then
                            hasPlane = true
                        end
                        if not hasTank and allowed(name) then
                            hasTank = true
                        end
                    end
                    if hasPlane then
                        pTotal[team] = pTotal[team] + 1
                        if enabled then
                            pCount[team] = pCount[team] + 1
                        end
                    end
                    if hasTank then
                        tTotal[team] = tTotal[team] + 1
                        if enabled then
                            tCount[team] = tCount[team] + 1
                        end
                    end
                end
            end
        end
    end
    if pCount[1] ~= planeSlotsByTeam[1] or pCount[2] ~= planeSlotsByTeam[2]
        or pTotal[1] ~= planeTotalByTeam[1] or pTotal[2] ~= planeTotalByTeam[2] then
        Log.Notice(string.format("plane slots: team 1 has %d/%d, team 2 has %d/%d", pCount[1], pTotal[1], pCount[2], pTotal[2]))
    end
    if tCount[1] ~= tankSlotsByTeam[1] or tCount[2] ~= tankSlotsByTeam[2]
        or tTotal[1] ~= tankTotalByTeam[1] or tTotal[2] ~= tankTotalByTeam[2] then
        Log.Notice(string.format("tank slots: team 1 has %d/%d, team 2 has %d/%d", tCount[1], tTotal[1], tCount[2], tTotal[2]))
    end
    planeSlotsByTeam = pCount
    planeTotalByTeam = pTotal
    tankSlotsByTeam = tCount
    tankTotalByTeam = tTotal
    local prof = currentProfile()
    local p1, p2 = activePlanes(1), activePlanes(2)
    if (p1 > 0 or p2 > 0 or lastLoggedPlanes[1] > 0 or lastLoggedPlanes[2] > 0)
        and (p1 ~= lastLoggedPlanes[1] or p2 ~= lastLoggedPlanes[2]) then
        lastLoggedPlanes[1], lastLoggedPlanes[2] = p1, p2
        Log.Notice(string.format("active planes: team 1 has %d (bot cap %d), team 2 has %d (bot cap %d)",
            p1, botPlaneCap(pTotal[1], humansOnTeam(1), prof.maxPlanes), p2, botPlaneCap(pTotal[2], humansOnTeam(2), prof.maxPlanes)))
    end
    local t1, t2 = activeTanks(1), activeTanks(2)
    if (t1 > 0 or t2 > 0 or lastLoggedTanks[1] > 0 or lastLoggedTanks[2] > 0)
        and (t1 ~= lastLoggedTanks[1] or t2 ~= lastLoggedTanks[2]) then
        lastLoggedTanks[1], lastLoggedTanks[2] = t1, t2
        Log.Notice(string.format("active tanks: team 1 has %d (bot cap %d), team 2 has %d (bot cap %d)",
            t1, botTankCap(tTotal[1], humansOnTeam(1), prof.maxTanks), t2, botTankCap(tTotal[2], humansOnTeam(2), prof.maxTanks)))
    end
    if #spawners ~= lastSpawners then
        lastSpawners = #spawners
        Log.Limited("vehicle spawners", string.format("tank deploys: %d spawner(s) offer vehicles", #spawners))
    end
end"""

    text = replace_regex_once(
        text,
        r"local function planesOpenFor\(team, isBot\).*?local function rescan\(deltaTime\).*?^end",
        rescan_repl,
        "planesOpenFor & rescan",
    )

    # 6. Update allowed(name) for case-insensitive NO_BOT & tank-only mode
    allowed_repl = """function allowed(name)
    local lower = name:lower()
    local prof = currentProfile()
    local tankOnly = prof.maxTanks >= 16
    if tankOnly then
        if not lower:find("/vehicle_tank_", 1, true) then
            return false
        end
    else
        if not (lower:find("/vehicle_tank_", 1, true) or lower:find("/vehicle_halftrack_", 1, true)) then
            return false
        end
    end
    if isAATankBundle(name) then
        return false
    end
    for _, no in ipairs(NO_BOT) do
        if lower:find(no:lower(), 1, true) then
            return false
        end
    end
    return true
end"""
    text = replace_regex_once(
        text,
        r"local function allowed\(name\).*?^end",
        allowed_repl,
        "allowed(name)",
    )

    # 7. Update TankDeploys.Wanted & TankDeploys.Begin
    text = replace_once(
        text,
        "    return #spawners > 0 and (pauseUntil[team] or 0) < Clock.now\n        and (botTanks(team, isBot) < TANKS_PER_TEAM or planesOpenFor(team, isBot))",
        "    return #spawners > 0 and (pauseUntil[team] or 0) < Clock.now\n        and (tanksOpenFor(team, isBot) or planesOpenFor(team, isBot))",
        "TankDeploys.Wanted",
    )

    begin_repl = """function TankDeploys.Begin(bot)
    local player = bot.player
    local team = player.teamId
    local isBot = isBotFn
    local prof = currentProfile()
    local tanksOpen = tanksOpenFor(team, isBot)
    local planesOpen = planesOpenFor(team, isBot)
    local kind
    if prof.priority == "tank" then
        kind = tanksOpen and "tank" or (planesOpen and "plane" or nil)
    else
        kind = planesOpen and "plane" or (tanksOpen and "tank" or nil)
    end
    if not kind then
        return false
    end
    local options, skipped, busyCount = collect(team, kind, player.id)
    local isMassMode = (kind == "plane" and prof.maxPlanes >= 16) or (kind == "tank" and prof.maxTanks >= 16)
    if #options == 0 and isMassMode then
        -- Wait briefly when a usable spawner is only busy with another bot's 4 s deploy,
        -- so respawning bots fill vehicles instead of dropping onto foot.
        if busyCount > 0 and (bot.vehicleQueueWaits or 0) < VEHICLE_QUEUE_MAX_WAITS then
            bot.vehicleQueueWaits = (bot.vehicleQueueWaits or 0) + 1
            Stats.Add(kind == "plane" and "planeDeployQueued" or "tankDeployQueued")
            return true
        end
        bot.vehicleQueueWaits = 0
        if kind == "plane" and tanksOpen then
            kind = "tank"
            options, skipped = collect(team, kind, player.id)
        elseif kind == "tank" and planesOpen then
            kind = "plane"
            options, skipped = collect(team, kind, player.id)
        end
    elseif #options == 0 then
        if kind == "tank" and planesOpen then
            kind = "plane"
            options, skipped = collect(team, kind, player.id)
        elseif kind == "plane" and tanksOpen then
            kind = "tank"
            options, skipped = collect(team, kind, player.id)
        end
    end
    if start(bot, kind, options, skipped) then
        bot.vehicleQueueWaits = 0
        return true
    end
    return false
end"""
    text = replace_regex_once(
        text,
        r"function TankDeploys\.Begin\(bot\).*?^end",
        begin_repl,
        "TankDeploys.Begin",
    )

    # 8. Update collect() with wrongTeam filter + busyCount queueing
    text = replace_once(
        text,
        "    local options = {}\n    local skipped = {} -- (why each spawner is out, for the no-option line)",
        "    local options = {}\n    local skipped = {} -- (why each spawner is out, for the no-option line)\n    local busyCount = 0",
        "collect busyCount",
    )
    text = replace_once(
        text,
        "            local asSpawn = SpawnEntity(spawner)\n            local isRefused = (refused[key] or 0) >= Clock.now",
        "            local asSpawn = SpawnEntity(spawner)\n            local wrongTeam = asSpawn ~= nil and asSpawn.team ~= nil and asSpawn.team ~= 0 and asSpawn.team ~= team\n            local isRefused = (refused[key] or 0) >= Clock.now",
        "collect wrongTeam",
    )
    text = replace_once(
        text,
        "            if not isRefused and not planeLost and not reservedOther and not alreadyClaimed\n                and spawner.canGiveVehicle and not isDisabled and not isWalled and kind ~= \"plane\" then",
        "            if not wrongTeam and not isRefused and not planeLost and not reservedOther and not alreadyClaimed\n                and spawner.canGiveVehicle and not isDisabled and not isWalled and kind ~= \"plane\" then",
        "collect occupied guard",
    )
    text = replace_once(
        text,
        "            if not isRefused and not planeLost and not reservedOther and not alreadyClaimed\n                and spawner.canGiveVehicle and not isOccupied and not isDisabled and not isWalled then",
        "            if not wrongTeam and not isRefused and not planeLost and not reservedOther and not alreadyClaimed\n                and spawner.canGiveVehicle and not isOccupied and not isDisabled and not isWalled then",
        "collect open guard",
    )
    text = replace_once(
        text,
        "            else\n                table.insert(skipped, tostring(spawner.uniqueId) .. \" \" .. (isRefused and \"refused\"",
        "            elseif not wrongTeam then\n"
        "                if not isRefused and not planeLost and spawner.canGiveVehicle\n"
        "                    and not isDisabled and not isWalled and not isOccupied and (reservedOther or alreadyClaimed) then\n"
        "                    for _, name in ipairs(spawner:GetVehicleBundles(team) or {}) do\n"
        "                        if fits(name) then\n"
        "                            busyCount = busyCount + 1\n"
        "                            break\n"
        "                        end\n"
        "                    end\n"
        "                end\n"
        "                table.insert(skipped, tostring(spawner.uniqueId) .. \" \" .. (isRefused and \"refused\"",
        "collect busyCount tracking",
    )
    text = replace_once(text, "    return options, skipped\nend", "    return options, skipped, busyCount\nend", "collect return")

    # 9. Shorten retry pauses in mass plane/tank modes (20 s -> 2 s)
    text = replace_once(
        text,
        '    pauseUntil[team] = Clock.now + 5\n    Stats.Add("tankDeploysRefused")\n    Log.Limited("tank refused", string.format("tank deploys: no spawner took team %d\'s selection - paused 5 s: %s", team,\n        table.concat(turnedAwayWhy, "; ")))',
        '    local prof = currentProfile()\n    local fastPause = (kind == "plane" or prof.maxTanks >= 16) and 2 or 5\n    pauseUntil[team] = Clock.now + fastPause\n    Stats.Add("tankDeploysRefused")\n    Log.Limited("tank refused", string.format("tank deploys: no spawner took team %d\'s selection - paused %d s: %s", team,\n        fastPause, table.concat(turnedAwayWhy, "; ")))',
        "start fastPause",
    )
    text = replace_once(
        text,
        '        pauseUntil[player.teamId] = Clock.now + 20\n        finish(bot)',
        '        local prof = currentProfile()\n        pauseUntil[player.teamId] = Clock.now + ((deploy.kind == "plane" or prof.maxTanks >= 16) and 2 or 20)\n        finish(bot)',
        "continue timeout fastPause",
    )
    text = replace_once(
        text,
        '    if not vehicle then\n        finish(bot)\n        Stats.Add("tankDeploysFailed")\n        pauseUntil[player.teamId] = Clock.now + 20',
        '    if not vehicle then\n        local prof = currentProfile()\n        local failPause = (deploy.kind == "plane" or prof.maxTanks >= 16) and 2 or 20\n        finish(bot)\n        Stats.Add("tankDeploysFailed")\n        pauseUntil[player.teamId] = Clock.now + failPause',
        "continue fail fastPause",
    )
    text = replace_once(
        text,
        "function TankDeploys.Forget(bot)\n    if bot.tankDeploy then",
        "function TankDeploys.Forget(bot)\n    bot.vehicleQueueWaits = nil\n    if bot.tankDeploy then",
        "Forget queue reset",
    )
    return text


def patch_bot_spawner(orig: str) -> str:
    repl = (
        "            if slot == 2 then\n"
        "                local notAir = {}\n"
        "                for _, weapon in ipairs(options) do\n"
        "                    local wname = tostring(weapon.Name)\n"
        '                    if not wname:find("AntiAir", 1, true) and not wname:find("Flieger", 1, true) then\n'
        "                        table.insert(notAir, weapon)\n"
        "                    end\n"
        "                end\n"
        "                if #notAir > 0 then\n"
        "                    options = notAir\n"
        "                end\n"
        "            end"
    )
    if "if slot == 2 then" in orig:
        return replace_regex_once(
            orig,
            r"^            if slot == 2 then.*?^            end$",
            repl,
            "BotSpawner slot 2 Fliegerfaust filter",
        )
    anchor = "        if #options > 0 then\n            local pick = options[math.random(#options)]"
    return replace_once(
        orig,
        anchor,
        "        if #options > 0 then\n" + repl + "\n            local pick = options[math.random(#options)]",
        "BotSpawner slot 2 Fliegerfaust insert",
    )


def do_apply(bots_dir: pathlib.Path, max_planes: int, max_tanks: int, ban_aa_tanks: bool, ban_aa_launchers: bool):
    td = bots_dir / "Server" / "TankDeploys.lua"
    td_bak = td.with_suffix(".lua.pre32v32.bak")
    if not td_bak.exists():
        shutil.copy2(td, td_bak)
        print(f"[backup] {td_bak}")
    orig_td = td_bak.read_text(encoding="utf-8")
    patched_td = patch_tank_deploys(orig_td, max_planes, max_tanks, ban_aa_tanks)
    td.write_text(patched_td, encoding="utf-8")
    print(f"[apply] Patched {td} (max_planes={max_planes}, max_tanks={max_tanks}, ban_aa_tanks={ban_aa_tanks})")

    if ban_aa_launchers:
        bs = bots_dir / "Server" / "BotSpawner.lua"
        bs_bak = bs.with_suffix(".lua.pre32v32.bak")
        if not bs_bak.exists():
            shutil.copy2(bs, bs_bak)
            print(f"[backup] {bs_bak}")
        orig_bs = bs_bak.read_text(encoding="utf-8")
        patched_bs = patch_bot_spawner(orig_bs)
        bs.write_text(patched_bs, encoding="utf-8")
        print(f"[apply] Patched {bs} (bot anti-air launchers filtered out)")


def do_restore(bots_dir: pathlib.Path):
    restored = 0
    for rel in ("Server/TankDeploys.lua", "Server/BotSpawner.lua"):
        p = bots_dir / rel
        bak = p.with_suffix(".lua.pre32v32.bak")
        if bak.exists():
            shutil.copy2(bak, p)
            print(f"[restore] Restored {p} from {bak}")
            restored += 1
    if restored == 0:
        print("[restore] No .pre32v32.bak files found.")


def main():
    ap = argparse.ArgumentParser(description="Patch MarneBF/Tonga-Bots for 32v32 planes/tanks.")
    act = ap.add_mutually_exclusive_group(required=True)
    act.add_argument("--apply", action="store_true")
    act.add_argument("--restore", action="store_true")
    ap.add_argument("--bots-dir", type=pathlib.Path, required=True, help="Path to <BFV>/plugins/Tonga-Bots")
    ap.add_argument("--max-planes", type=int, default=32, help="Max simultaneous planes per team on Fjell (default: 32)")
    ap.add_argument("--max-tanks", type=int, default=32, help="Max simultaneous tanks per team on Panzerstorm (default: 32; try 16-20 on mid-range CPUs)")
    ap.add_argument("--ban-aa-tanks", action="store_true", default=True, help="Disable bot mobile AA tanks (default: True)")
    ap.add_argument("--allow-aa-tanks", dest="ban_aa_tanks", action="store_false", help="Keep bot mobile AA tanks enabled")
    ap.add_argument("--ban-aa-launchers", action="store_true", help="Filter Fliegerfaust/AntiAir launchers from bot loadouts")
    args = ap.parse_args()

    if args.apply:
        do_apply(args.bots_dir, args.max_planes, args.max_tanks, args.ban_aa_tanks, args.ban_aa_launchers)
    else:
        do_restore(args.bots_dir)


if __name__ == "__main__":
    main()
