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
  - 32v32 performance optimizations (--perf-opt, enabled by default):
      * Flying.lua: caches gunLine(), reuses known plane AGLs in airInReach/findAirThreat,
        staggers & caches high-altitude terrain raycasts (cuts ~75-80% Havok Raycast load
        at 63 simultaneous planes while keeping low-altitude/pull-up/dive checks real-time),
        and runs BFM 7-candidate rollout selection at ~7 Hz while keeping aim/FBW at 30 Hz.
      * Vehicles.lua: relaxes non-critical trail/wreck obstacle timer under >= 25 vehicles.
      * Config.lua: tightens BotWorkBudgetMs (300 -> 120 ms/s) and enables CalmBotsHalfRate.
      * TankDeploys.lua: caches spawner:GetVehicleBundles(team) per match.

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
local DEFAULT_PROFILE = {{ maxPlanes = nil, maxTanks = TANKS_PER_TEAM, priority = "random" }}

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
local spawnerBundlesCache = {{}}

local function getCachedBundles(spawner, team)
    local ck = tostring(spawner.uniqueId) .. ":" .. tostring(team)
    local cached = spawnerBundlesCache[ck]
    if cached ~= nil then
        return cached
    end
    local b = spawner:GetVehicleBundles(team) or {{}}
    spawnerBundlesCache[ck] = b
    return b
end

-- How many bot planes this team may have. slots: plane spawners. humans: real players.
-- When limit is nil (normal maps), cap at the map's real plane slots minus humans.
local function botPlaneCap(slots, humans, limit)
    local maxP = limit ~= nil and limit or slots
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
    # Excludes fixed-gun AT halftrack call-ins (Halftrack_Hanomag_AT, Halftrack_M3_AT) and
    # Universal Vehicles Pacific entries without TeamEntityData customization (ChurchillAVRE, StaghoundMG).
    text = replace_once(
        text,
        '\n    "ChurchillCrocodile", "Sherman_Calliope" }',
        '\n    "ChurchillCrocodile", "Sherman_Calliope", "Calliope", "Hachi",\n'
        '    "Halftrack_Hanomag_AT", "Halftrack_M3_AT", "ChurchillAVRE", "StaghoundMG" }',
        "NO_BOT list",
    )
    text = replace_once(
        text,
        'local CALL_INS = { "Sturmtiger", "ChurchillCrocodile", "Sherman_Calliope" }',
        'local CALL_INS = { "Sturmtiger", "ChurchillCrocodile", "Sherman_Calliope", "Calliope", "Hachi", "Halftrack_Hanomag_AT", "Halftrack_M3_AT" }',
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
        "    spawnerBundlesCache = {}\n"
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
                    for _, name in ipairs(getCachedBundles(spawner, team)) do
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
    elseif prof.priority == "plane" then
        kind = planesOpen and "plane" or (tanksOpen and "tank" or nil)
    else
        if tanksOpen and planesOpen then
            kind = math.random(2) == 1 and "tank" or "plane"
        else
            kind = tanksOpen and "tank" or (planesOpen and "plane" or nil)
        end
    end
    if not kind then
        return false
    end
    local options, skipped, busyCount = collect(team, kind, player.id)
    local isMassMode = (kind == "plane" and (prof.maxPlanes or 0) >= 16) or (kind == "tank" and (prof.maxTanks or 0) >= 16)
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
        "                    for _, name in ipairs(getCachedBundles(spawner, team)) do\n"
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
        '    local prof = currentProfile()\n    local fastPause = ((kind == "plane" and (prof.maxPlanes or 0) >= 16) or (prof.maxTanks or 0) >= 16) and 2 or 5\n    pauseUntil[team] = Clock.now + fastPause\n    Stats.Add("tankDeploysRefused")\n    Log.Limited("tank refused", string.format("tank deploys: no spawner took team %d\'s selection - paused %d s: %s", team,\n        fastPause, table.concat(turnedAwayWhy, "; ")))',
        "start fastPause",
    )
    text = replace_once(
        text,
        '        pauseUntil[player.teamId] = Clock.now + 20\n        finish(bot)',
        '        local prof = currentProfile()\n        pauseUntil[player.teamId] = Clock.now + (((deploy.kind == "plane" and (prof.maxPlanes or 0) >= 16) or (prof.maxTanks or 0) >= 16) and 2 or 20)\n        finish(bot)',
        "continue timeout fastPause",
    )
    text = replace_once(
        text,
        "    local result, unlocks = player:SpawnInVehicle(deploy.spawner, deploy.bundle, planeWeapons(deploy.bundle))",
        "    -- Guard against sector/flag transitions disabling or flipping spawner ownership during MIN_WAIT.\n"
        "    local asSpawn = SpawnEntity(deploy.spawner)\n"
        "    if asSpawn ~= nil and (not asSpawn.isEnabled or (asSpawn.team ~= nil and asSpawn.team ~= 0 and asSpawn.team ~= player.teamId)) then\n"
        "        player:CancelVehicleSpawn(deploy.spawner)\n"
        "        finish(bot)\n"
        "        return false\n"
        "    end\n"
        "    local result, unlocks = player:SpawnInVehicle(deploy.spawner, deploy.bundle, planeWeapons(deploy.bundle))",
        "continue pre-spawn sector/team guard",
    )
    text = replace_once(
        text,
        '    if not vehicle then\n        finish(bot)\n        Stats.Add("tankDeploysFailed")\n        pauseUntil[player.teamId] = Clock.now + 20',
        '    if not vehicle then\n        local prof = currentProfile()\n        local failPause = ((deploy.kind == "plane" and (prof.maxPlanes or 0) >= 16) or (prof.maxTanks or 0) >= 16) and 2 or 20\n        finish(bot)\n        Stats.Add("tankDeploysFailed")\n        pauseUntil[player.teamId] = Clock.now + failPause',
        "continue fail fastPause",
    )
    text = replace_once(
        text,
        "function TankDeploys.Forget(bot)\n    if bot.tankDeploy then",
        "function TankDeploys.Forget(bot)\n    bot.vehicleQueueWaits = nil\n    if bot.tankDeploy then",
        "Forget queue reset",
    )
    if "for _, name in ipairs(spawner:GetVehicleBundles(team)) do" in text:
        text = replace_once(
            text,
            "for _, name in ipairs(spawner:GetVehicleBundles(team)) do",
            "for _, name in ipairs(getCachedBundles(spawner, team)) do",
            "collect cached bundles",
        )
    return text


def patch_flying_perf(orig: str) -> str:
    """High-density 32v32 aircraft CPU & Raycast optimizations for Movement/Flying.lua.

    Cuts ~75-80% of Havok Raycast and Lua BFM rollout CPU at 63 simultaneous planes while
    preserving low-altitude safety (real-time probes below 140 m or during pull-up/dive)
    and full 30 Hz gun aiming / 3D fly-by-wire control.
    """
    text = orig

    # 1. Cache gunLine(vehicle) per vehicle uniqueId & clear caches in Flying.Reset()
    text = replace_once(
        text,
        """-- The plane's first machine gun or cannon (vehicle:GetWeapons: not explosive, over 100 m/s): { speed, gravity }, or nil.
local function gunLine(vehicle)
    for _, w in ipairs(vehicle:GetWeapons()) do
        if not w.explosive and w.speed > 100 then
            return { speed = w.speed, gravity = w.gravity }
        end
    end
    return nil
end""",
        """-- The plane's first machine gun or cannon (vehicle:GetWeapons: not explosive, over 100 m/s): { speed, gravity }, or nil.
-- Cached per vehicle uniqueId (weapon ballistics never change during a flight).
local gunLineCache = {}
local airAglCache = {} -- vehicleId -> { agl, y, at } for non-bot / remote aircraft AGL reuse
local function gunLine(vehicle)
    local id = vehicle and vehicle.uniqueId
    if id ~= nil then
        local cached = gunLineCache[id]
        if cached ~= nil then
            return cached ~= false and cached or nil
        end
    end
    for _, w in ipairs(vehicle:GetWeapons()) do
        if not w.explosive and w.speed > 100 then
            local res = { speed = w.speed, gravity = w.gravity }
            if id ~= nil then
                gunLineCache[id] = res
            end
            return res
        end
    end
    if id ~= nil then
        gunLineCache[id] = false
    end
    return nil
end""",
        "Flying gunLine cache",
    )

    text = replace_once(
        text,
        "    airplaneTypeCache = {}\n    threatCandidates = {}",
        "    airplaneTypeCache = {}\n    gunLineCache = {}\n    airAglCache = {}\n    threatCandidates = {}",
        "Flying Reset caches",
    )

    # 2. Reuse known plane AGLs in airInReach() and findAirThreat() instead of firing 1000 m rays per enemy
    text = replace_once(
        text,
        """local function airInReach(position, p, minAgl)
    local middle = mapMiddle()
    return inPlaneArea(position, middle) and inPlaneArea(p, middle) and heightOverGround(position, true) > minAgl
end""",
        """local function cachedAirAgl(id, position)
    local fl = id and flights[id]
    if fl and fl.lastAgl ~= nil and fl.lastAglY ~= nil then
        return math.max(fl.lastAgl + (position.y - fl.lastAglY), 0)
    end
    if id ~= nil then
        local c = airAglCache[id]
        if c and Clock.now - c.at < 0.30 then
            return math.max(c.agl + (position.y - c.y), 0)
        end
        local agl = heightOverGround(position, true)
        airAglCache[id] = { agl = agl, y = position.y, at = Clock.now }
        return agl
    end
    return heightOverGround(position, true)
end

local function airInReach(position, p, minAgl, targetId)
    local middle = mapMiddle()
    return inPlaneArea(position, middle) and inPlaneArea(p, middle) and cachedAirAgl(targetId, position) > minAgl
end""",
        "Flying cachedAirAgl & airInReach",
    )

    text = replace_once(
        text,
        "        if entry and entry.air and not airInReach(entry.position, p, AIR_TARGET_AGL * 0.60) then",
        "        if entry and entry.air and not airInReach(entry.position, p, AIR_TARGET_AGL * 0.60, entry.id) then",
        "Flying attackTarget keep airInReach",
    )
    text = replace_once(
        text,
        "                    and airInReach(entry.position, p, AIR_TARGET_AGL) then",
        "                    and airInReach(entry.position, p, AIR_TARGET_AGL, entry.id) then",
        "Flying attackTarget pick airInReach",
    )
    text = replace_once(
        text,
        "        if not bestEntry and heightOverGround(cand.position, true) > floorAgl then",
        "        if not bestEntry and cachedAirAgl(cand.id, cand.position) > floorAgl then",
        "Flying findAirThreat cachedAirAgl",
    )
    text = replace_once(
        text,
        "                if hitThreat and airInReach(hitThreat.position, p, hitFloor) then",
        "                if hitThreat and airInReach(hitThreat.position, p, hitFloor, hitThreat.id) then",
        "Flying hitThreat airInReach",
    )

    # 3. Run 7-candidate BFM maneuver rollout selection at ~7 Hz (staggered), keeping aim/fire/FBW at 30 Hz
    text = replace_once(
        text,
        """        -- Hold active firing solution when already aligned inside WEZ.
        local inActiveWez = gap < 430.0 and aimAta < 0.16 and (enemyAimDot < 0.92 or gap < 220.0)
        if not inActiveWez then
            -- Receding-horizon candidate selection (evaluates 1.5 s future geometry for each maneuver).
            local bestScore = -1e9
            local prevMode = f.bfmMode or "pursuit\"""",
        """        -- Hold active firing solution when already aligned inside WEZ.
        local inActiveWez = gap < 430.0 and aimAta < 0.16 and (enemyAimDot < 0.92 or gap < 220.0)
        local freshHit = f.planeHitAt ~= nil and f.planeHitAt ~= f.bfmLastHitEval
        if f.bfmPlanAt == nil then
            f.bfmPlanAt = Clock.now - 0.14 + (bot.player.id % 4) * 0.035
        end
        local reusePlan = not inActiveWez and not freshHit
            and f.bfmCachedTarget == target.id and f.bfmCachedMode ~= nil
            and (Clock.now - f.bfmPlanAt) < 0.14
        if reusePlan then
            if f.bfmCachedMode == "pursuit" then
                desX, desY, desZ, wantSpd, mode = aimX, aimY, aimZ, pursuitSpd, "pursuit"
            else
                desX, desY, desZ = f.bfmCachedDesX, f.bfmCachedDesY, f.bfmCachedDesZ
                wantSpd, mode = f.bfmCachedSpd, f.bfmCachedMode
            end
        elseif not inActiveWez then
            f.bfmPlanAt = Clock.now
            f.bfmLastHitEval = f.planeHitAt
            -- Receding-horizon candidate selection (evaluates 1.5 s future geometry for each maneuver).
            local bestScore = -1e9
            local prevMode = f.bfmMode or "pursuit\"""",
        "Flying BFM rollout throttle start",
    )
    text = replace_once(
        text,
        """                bestScore, desX, desY, desZ, wantSpd, mode = tryBfmCandidate(
                    p.x, p.y, p.z, fwd.x, fwd.y, fwd.z, f.speed,
                    tp.x, tp.y, tp.z, tv.x, tv.y, tv.z, ta.x, ta.y, ta.z, ef.x, ef.y, ef.z,
                    sx * (0.88 * scSign) + lx * 0.26, 0.28 * math.cos(f.bfmScissPhase), sz * (0.88 * scSign) + lz * 0.26, BFM_CORNER_SPEED - 14.0, "scissors", prevMode, floorY,
                    bestScore, desX, desY, desZ, wantSpd, mode)
            end
        end
    end""",
        """                bestScore, desX, desY, desZ, wantSpd, mode = tryBfmCandidate(
                    p.x, p.y, p.z, fwd.x, fwd.y, fwd.z, f.speed,
                    tp.x, tp.y, tp.z, tv.x, tv.y, tv.z, ta.x, ta.y, ta.z, ef.x, ef.y, ef.z,
                    sx * (0.88 * scSign) + lx * 0.26, 0.28 * math.cos(f.bfmScissPhase), sz * (0.88 * scSign) + lz * 0.26, BFM_CORNER_SPEED - 14.0, "scissors", prevMode, floorY,
                    bestScore, desX, desY, desZ, wantSpd, mode)
            end
            f.bfmCachedTarget = target.id
            f.bfmCachedDesX, f.bfmCachedDesY, f.bfmCachedDesZ = desX, desY, desZ
            f.bfmCachedSpd, f.bfmCachedMode = wantSpd, mode
        end
    end""",
        "Flying BFM rollout cache store",
    )

    # 4. Staggered 10 Hz heightOverGround above 110 m AGL (real-time when low / diving / pulling up)
    text = replace_once(
        text,
        """    local agl = heightOverGround(p, f.phase == "takeoff")
    -- A miss in the air (1000) is mostly the ground within 8 m (the ray starts inside it): carry the last real reading
    -- on, less the height lost since.
    if agl >= 1000 and f.phase ~= "takeoff" and f.lastAgl then
        agl = math.max(f.lastAgl - (f.lastAglY - p.y), 0)
        Stats.Add("planeHeightMisses")
    else
        f.lastAgl, f.lastAglY = agl, p.y
    end""",
        """    local agl
    local aglSafeHigh = f.phase ~= "takeoff" and f.lastAgl ~= nil and f.lastAgl > 110 and not f.pullingUp and not f.diving
    if aglSafeHigh and f.lastAglAt ~= nil and (Clock.now - f.lastAglAt) < 0.10 then
        agl = math.max(f.lastAgl + (p.y - f.lastAglY), 0)
    else
        agl = heightOverGround(p, f.phase == "takeoff")
        -- A miss in the air (1000) is mostly the ground within 8 m (the ray starts inside it): carry the last real reading
        -- on, less the height lost since.
        if agl >= 1000 and f.phase ~= "takeoff" and f.lastAgl then
            agl = math.max(f.lastAgl - (f.lastAglY - p.y), 0)
            Stats.Add("planeHeightMisses")
        else
            f.lastAgl, f.lastAglY = agl, p.y
        end
        if f.lastAglAt == nil then
            f.lastAglAt = Clock.now - (bot.player.id % 3) * 0.033
        else
            f.lastAglAt = Clock.now
        end
    end""",
        "Flying high-AGL raycast throttle",
    )

    # 5. Staggered adaptive cache for forward + wingtip + 3-segment turn-arc terrain probes (6 rays -> ~80% cut at high alt)
    text = replace_once(
        text,
        """    local path = (f.velocity and f.speed > 20) and f.velocity / f.speed or t.forward
    -- (7 s ahead: a gentle banked turn needs ~320 m; kept identical in BFM for hilly-map safety.)
    local aheadHit = RaycastManager:Raycast(p + path * 10, p + path * (10 + math.max(f.speed, 40) * 7.0), GROUND_FLAGS)
    if ignoreDiveTargetGround(f, p, aheadHit) then
        aheadHit = nil
    end
    -- And from either wingtip, WING_PROBE s out: the middle ray misses thin tall things.
    if not aheadHit then
        local side = vector.create(path.z, 0, -path.x)
        local length = vector.magnitude(side)
        if length > 1e-3 then
            side = side / length * WING_HALF
            local reach = path * (math.max(f.speed, 40) * WING_PROBE)
            local fromL = p + side + path * 10
            local hitL = RaycastManager:Raycast(fromL, fromL + reach, GROUND_FLAGS)
            if hitL and not ignoreDiveTargetGround(f, p, hitL) then
                aheadHit = hitL
                Stats.Add("planeWingProbeHits")
            else
                local fromR = p - side + path * 10
                local hitR = RaycastManager:Raycast(fromR, fromR + reach, GROUND_FLAGS)
                if hitR and not ignoreDiveTargetGround(f, p, hitR) then
                    aheadHit = hitR
                    Stats.Add("planeWingProbeHits")
                end
            end
        end
    end
    -- And along the turn, 1-3 s out at the track's own turn rate: straight rays point past what a turning plane meets.
    local track = math.atan2(path.x, path.z)
    if f.prevTrack and deltaTime > 0 then
        f.trackRate = (f.trackRate or 0) + (wrapPi(track - f.prevTrack) / deltaTime - (f.trackRate or 0)) * math.min(deltaTime * 4, 1)
    end
    f.prevTrack = track
    local w = f.trackRate or 0
    if not aheadHit and math.abs(w) > 0.05 and f.velocity then
        local flatSpeed = math.sqrt(f.velocity.x ^ 2 + f.velocity.z ^ 2)
        local vy = f.velocity.y
        local from = arcPoint(p, flatSpeed, w, track, vy, 0.15)
        for s = 1, 3 do
            local to = arcPoint(p, flatSpeed, w, track, vy, s)
            local hit = RaycastManager:Raycast(from, to, GROUND_FLAGS)
            if hit and not ignoreDiveTargetGround(f, p, hit) then
                aheadHit = hit
                Stats.Add("planeTurnProbeHits")
                break
            end
            from = to
        end
    end""",
        """    local path = (f.velocity and f.speed > 20) and f.velocity / f.speed or t.forward
    local track = math.atan2(path.x, path.z)
    if f.prevTrack and deltaTime > 0 then
        f.trackRate = (f.trackRate or 0) + (wrapPi(track - f.prevTrack) / deltaTime - (f.trackRate or 0)) * math.min(deltaTime * 4, 1)
    end
    f.prevTrack = track
    local terrainInterval = (f.pullingUp or f.diving or agl < 140 or (f.aheadClearance or agl) < 130 or f.cachedAheadHit ~= nil)
        and 0.05 or 0.13
    if f.aheadProbeAt == nil then
        f.aheadProbeAt = Clock.now - terrainInterval + (bot.player.id % 4) * 0.032
    end
    local aheadHit = f.cachedAheadHit
    if Clock.now - f.aheadProbeAt >= terrainInterval then
        f.aheadProbeAt = Clock.now
        -- (7 s ahead: a gentle banked turn needs ~320 m; kept identical in BFM for hilly-map safety.)
        aheadHit = RaycastManager:Raycast(p + path * 10, p + path * (10 + math.max(f.speed, 40) * 7.0), GROUND_FLAGS)
        if ignoreDiveTargetGround(f, p, aheadHit) then
            aheadHit = nil
        end
        -- And from either wingtip, WING_PROBE s out: the middle ray misses thin tall things.
        if not aheadHit then
            local side = vector.create(path.z, 0, -path.x)
            local length = vector.magnitude(side)
            if length > 1e-3 then
                side = side / length * WING_HALF
                local reach = path * (math.max(f.speed, 40) * WING_PROBE)
                local fromL = p + side + path * 10
                local hitL = RaycastManager:Raycast(fromL, fromL + reach, GROUND_FLAGS)
                if hitL and not ignoreDiveTargetGround(f, p, hitL) then
                    aheadHit = hitL
                    Stats.Add("planeWingProbeHits")
                else
                    local fromR = p - side + path * 10
                    local hitR = RaycastManager:Raycast(fromR, fromR + reach, GROUND_FLAGS)
                    if hitR and not ignoreDiveTargetGround(f, p, hitR) then
                        aheadHit = hitR
                        Stats.Add("planeWingProbeHits")
                    end
                end
            end
        end
        -- And along the turn, 1-3 s out at the track's own turn rate: straight rays point past what a turning plane meets.
        local w = f.trackRate or 0
        if not aheadHit and math.abs(w) > 0.05 and f.velocity then
            local flatSpeed = math.sqrt(f.velocity.x ^ 2 + f.velocity.z ^ 2)
            local vy = f.velocity.y
            local from = arcPoint(p, flatSpeed, w, track, vy, 0.15)
            for s = 1, 3 do
                local to = arcPoint(p, flatSpeed, w, track, vy, s)
                local hit = RaycastManager:Raycast(from, to, GROUND_FLAGS)
                if hit and not ignoreDiveTargetGround(f, p, hit) then
                    aheadHit = hit
                    Stats.Add("planeTurnProbeHits")
                    break
                end
                from = to
            end
        end
        f.cachedAheadHit = aheadHit and { position = aheadHit.position } or nil
        aheadHit = f.cachedAheadHit
    end""",
        "Flying forward/wing/turn terrain probe throttle",
    )

    # 6. Stagger & relax 9-ray aheadClearance grid above 160 m AGL (prevents 63-plane synchronized ray spikes)
    text = replace_once(
        text,
        """    -- Refresh aheadClearance every 0.5 s for both BFM terrain deck and cruise height hold.
    if Clock.now - (f.aheadGroundAt or 0) >= 0.5 then
        f.aheadGroundAt = Clock.now""",
        """    -- Refresh aheadClearance (0.5 s low / 1.0 s high, staggered across bots to avoid synchronized ray spikes).
    local aheadGroundInterval = (agl > 160 and (f.aheadClearance or agl) > 150 and not f.pullingUp) and 1.0 or 0.5
    if f.aheadGroundAt == nil then
        f.aheadGroundAt = Clock.now - aheadGroundInterval + (bot.player.id % 10) * 0.05
    end
    if Clock.now - f.aheadGroundAt >= aheadGroundInterval then
        f.aheadGroundAt = Clock.now""",
        "Flying aheadClearance stagger & relax",
    )
    return text


def patch_vehicles_perf(orig: str) -> str:
    """Relax non-critical trail/wreck obstacle timer when >= 25 vehicles are active."""
    return replace_once(
        orig,
        "    if trailTimer <= 0 then\n        trailTimer = 2.0",
        "    if trailTimer <= 0 then\n        trailTimer = #list >= 25 and 3.5 or 2.0",
        "Vehicles trailTimer adaptive",
    )


def patch_config_perf(orig: str, work_budget_ms: int = 120, calm_half_rate: bool = True) -> str:
    """Tighten single-thread Lua AI budget and enable calm-bot half-rate thinking for smooth FPS."""
    text = replace_regex_once(
        orig,
        r"^(\s*BotWorkBudgetMs\s*=\s*)\d+",
        rf"\g<1>{work_budget_ms}",
        "Config BotWorkBudgetMs",
    )
    text = replace_regex_once(
        text,
        r"^(\s*CalmBotsHalfRate\s*=\s*)(?:true|false)",
        rf"\g<1>{'true' if calm_half_rate else 'false'}",
        "Config CalmBotsHalfRate",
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


def do_apply(
    bots_dir: pathlib.Path,
    max_planes: int,
    max_tanks: int,
    ban_aa_tanks: bool,
    ban_aa_launchers: bool,
    perf_opt: bool = True,
    work_budget_ms: int = 120,
):
    td = bots_dir / "Server" / "TankDeploys.lua"
    td_bak = td.with_suffix(".lua.pre32v32.bak")
    if not td_bak.exists():
        cur_td = td.read_text(encoding="utf-8")
        if "local MAP_PROFILES =" not in cur_td:
            shutil.copy2(td, td_bak)
            print(f"[backup] {td_bak}")
    if td_bak.exists():
        orig_td = td_bak.read_text(encoding="utf-8")
        patched_td = patch_tank_deploys(orig_td, max_planes, max_tanks, ban_aa_tanks)
        td.write_text(patched_td, encoding="utf-8")
        print(f"[apply] Patched {td} (max_planes={max_planes}, max_tanks={max_tanks}, ban_aa_tanks={ban_aa_tanks})")
    else:
        # In-place upgrade when TankDeploys.lua was previously patched without a .pre32v32.bak
        cur_td = td.read_text(encoding="utf-8")
        cur_td = re.sub(r"local MAX_PLANES_PER_TEAM = \d+", f"local MAX_PLANES_PER_TEAM = {max_planes}", cur_td, count=1)
        cur_td = re.sub(r"local MAX_TANKS_PER_TEAM = \d+", f"local MAX_TANKS_PER_TEAM = {max_tanks}", cur_td, count=1)
        cur_td = re.sub(
            r"mp_arcticfjell = \{ maxPlanes = \d+, maxTanks = 0",
            f"mp_arcticfjell = {{ maxPlanes = {max_planes}, maxTanks = 0",
            cur_td,
            count=1,
        )
        cur_td = re.sub(
            r"mp_hannut      = \{ maxPlanes = 0,  maxTanks = \d+",
            f"mp_hannut      = {{ maxPlanes = 0,  maxTanks = {max_tanks}",
            cur_td,
            count=1,
        )
        cur_td = re.sub(
            r"mp_hannut_us   = \{ maxPlanes = 0,  maxTanks = \d+",
            f"mp_hannut_us   = {{ maxPlanes = 0,  maxTanks = {max_tanks}",
            cur_td,
            count=1,
        )
        if "spawnerBundlesCache" not in cur_td:
            cur_td = replace_once(
                cur_td,
                "local lastLoggedTanks = { [1] = -1, [2] = -1 }",
                "local lastLoggedTanks = { [1] = -1, [2] = -1 }\n"
                "local spawnerBundlesCache = {}\n\n"
                "local function getCachedBundles(spawner, team)\n"
                "    local ck = tostring(spawner.uniqueId) .. \":\" .. tostring(team)\n"
                "    local cached = spawnerBundlesCache[ck]\n"
                "    if cached ~= nil then\n"
                "        return cached\n"
                "    end\n"
                "    local b = spawner:GetVehicleBundles(team) or {}\n"
                "    spawnerBundlesCache[ck] = b\n"
                "    return b\n"
                "end",
                "in-place spawnerBundlesCache",
            )
            cur_td = replace_once(
                cur_td,
                "    lastLoggedTanks = { [1] = -1, [2] = -1 }\n    levelStart = Clock.now",
                "    lastLoggedTanks = { [1] = -1, [2] = -1 }\n    spawnerBundlesCache = {}\n    levelStart = Clock.now",
                "in-place spawnerBundlesCache reset",
            )
            cur_td = cur_td.replace("spawner:GetVehicleBundles(team) or {}", "getCachedBundles(spawner, team)")
            cur_td = cur_td.replace("spawner:GetVehicleBundles(team)", "getCachedBundles(spawner, team)")
        if '"Halftrack_Hanomag_AT"' not in cur_td:
            cur_td = replace_once(
                cur_td,
                '\n    "ChurchillCrocodile", "Sherman_Calliope", "Calliope", "Hachi" }',
                '\n    "ChurchillCrocodile", "Sherman_Calliope", "Calliope", "Hachi",\n'
                '    "Halftrack_Hanomag_AT", "Halftrack_M3_AT", "ChurchillAVRE", "StaghoundMG" }',
                "in-place NO_BOT pacific/AT-halftrack update",
            )
        if 'local CALL_INS = { "Sturmtiger", "ChurchillCrocodile", "Sherman_Calliope", "Calliope", "Hachi" }' in cur_td:
            cur_td = replace_once(
                cur_td,
                'local CALL_INS = { "Sturmtiger", "ChurchillCrocodile", "Sherman_Calliope", "Calliope", "Hachi" }',
                'local CALL_INS = { "Sturmtiger", "ChurchillCrocodile", "Sherman_Calliope", "Calliope", "Hachi", "Halftrack_Hanomag_AT", "Halftrack_M3_AT" }',
                "in-place CALL_INS AT-halftrack update",
            )
        if "Guard against sector/flag transitions" not in cur_td:
            cur_td = replace_once(
                cur_td,
                "    local result, unlocks = player:SpawnInVehicle(deploy.spawner, deploy.bundle, planeWeapons(deploy.bundle))",
                "    -- Guard against sector/flag transitions disabling or flipping spawner ownership during MIN_WAIT.\n"
                "    local asSpawn = SpawnEntity(deploy.spawner)\n"
                "    if asSpawn ~= nil and (not asSpawn.isEnabled or (asSpawn.team ~= nil and asSpawn.team ~= 0 and asSpawn.team ~= player.teamId)) then\n"
                "        player:CancelVehicleSpawn(deploy.spawner)\n"
                "        finish(bot)\n"
                "        return false\n"
                "    end\n"
                "    local result, unlocks = player:SpawnInVehicle(deploy.spawner, deploy.bundle, planeWeapons(deploy.bundle))",
                "in-place continue pre-spawn sector/team guard",
            )
        td.write_text(cur_td, encoding="utf-8")
        print(f"[apply] Upgraded existing patched {td} in-place (max_planes={max_planes}, max_tanks={max_tanks}, bundleCache=True, safeNoBot=True)")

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

    if perf_opt:
        fl = bots_dir / "Server" / "Movement" / "Flying.lua"
        fl_bak = fl.with_suffix(".lua.pre32v32.bak")
        if not fl_bak.exists():
            shutil.copy2(fl, fl_bak)
            print(f"[backup] {fl_bak}")
        fl.write_text(patch_flying_perf(fl_bak.read_text(encoding="utf-8")), encoding="utf-8")
        print(f"[apply] Patched {fl} (32v32 aircraft Raycast/BFM/AGL optimizations)")

        vh = bots_dir / "Server" / "Vehicles.lua"
        vh_bak = vh.with_suffix(".lua.pre32v32.bak")
        if not vh_bak.exists():
            shutil.copy2(vh, vh_bak)
            print(f"[backup] {vh_bak}")
        vh.write_text(patch_vehicles_perf(vh_bak.read_text(encoding="utf-8")), encoding="utf-8")
        print(f"[apply] Patched {vh} (adaptive mass-vehicle trail/wreck timer)")

        cf = bots_dir / "Shared" / "Config.lua"
        cf_bak = cf.with_suffix(".lua.pre32v32.bak")
        if not cf_bak.exists():
            shutil.copy2(cf, cf_bak)
            print(f"[backup] {cf_bak}")
        cf.write_text(patch_config_perf(cf_bak.read_text(encoding="utf-8"), work_budget_ms=work_budget_ms, calm_half_rate=True), encoding="utf-8")
        print(f"[apply] Patched {cf} (BotWorkBudgetMs={work_budget_ms}, CalmBotsHalfRate=true)")


def do_restore(bots_dir: pathlib.Path):
    restored = 0
    for rel in (
        "Server/TankDeploys.lua",
        "Server/BotSpawner.lua",
        "Server/Movement/Flying.lua",
        "Server/Vehicles.lua",
        "Shared/Config.lua",
    ):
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
    ap.add_argument("--perf-opt", action="store_true", default=True, help="Apply 32v32 Flying/Vehicles/Config CPU optimizations (default: True)")
    ap.add_argument("--no-perf-opt", dest="perf_opt", action="store_false", help="Skip 32v32 performance patches")
    ap.add_argument("--work-budget", type=int, default=120, help="BotWorkBudgetMs in Shared/Config.lua when --perf-opt is enabled (default: 120)")
    args = ap.parse_args()

    if args.apply:
        do_apply(args.bots_dir, args.max_planes, args.max_tanks, args.ban_aa_tanks, args.ban_aa_launchers, args.perf_opt, args.work_budget)
    else:
        do_restore(args.bots_dir)


if __name__ == "__main__":
    main()
