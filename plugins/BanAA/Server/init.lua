-- Strips infantry anti-air launchers and pulls anyone out of an anti-air vehicle.
-- Throttled to ~3 Hz with cached weapon/vehicle lookups (zero per-tick closures or allocations).

local SCAN_INTERVAL = 0.35
local scanTimer = 0.0
local aaVehCache = {}   -- controllableType -> bool
local aaDataCache = {}  -- weapon.data -> bool

local function isAAVehicle(typeName)
    if not typeName or typeName == "" or typeName == "?" then
        return false
    end
    local cached = aaVehCache[typeName]
    if cached ~= nil then
        return cached
    end
    local l = typeName:lower()
    local res = l:find("_aa_", 1, true) ~= nil or l:find("bofors", 1, true) ~= nil
        or l:find("flak", 1, true) ~= nil or l:find("type10", 1, true) ~= nil
        or l:find("wirbelwind", 1, true) ~= nil or l:find("ostwind", 1, true) ~= nil
        or l:find("valentineaa", 1, true) ~= nil or l:find("coastal", 1, true) ~= nil
    aaVehCache[typeName] = res
    return res
end

local function isAALauncherName(name)
    local l = (name or ""):lower()
    return l:find("flieger", 1, true) ~= nil or l:find("antiair", 1, true) ~= nil
        or l:find("anti_air", 1, true) ~= nil
end

local function readDataName(data)
    return tostring(data.name or data.Name or "")
end

local function isAALauncherWeapon(weapon)
    local data = weapon and weapon.data
    if not data then
        return false
    end
    local cached = aaDataCache[data]
    if cached ~= nil then
        return cached
    end
    local ok, name = pcall(readDataName, data)
    local label = (ok and name ~= "" and name ~= "nil") and name or tostring(data)
    local res = isAALauncherName(label)
    aaDataCache[data] = res
    return res
end

local function zeroWeaponAmmo(weapon)
    weapon.primaryAmmo = 0
    weapon.secondaryAmmo = 0
end

local function switchToPrimary(weapons)
    weapons.currentWeaponSlot = 0
end

local function stripLaunchers(player)
    local soldier = player.soldier
    if not soldier or not soldier.isValid then
        return
    end
    local weapons = soldier.weaponsComponent
    local list = weapons and weapons.weapons
    if not list then
        return
    end
    for slot = 1, 8 do
        local weapon = list[slot]
        if weapon and isAALauncherWeapon(weapon) then
            pcall(zeroWeaponAmmo, weapon)
            if weapons.currentWeaponSlot == slot - 1 then
                pcall(switchToPrimary, weapons)
            end
        end
    end
end

local function exitVehicleForce(player)
    player:ExitVehicle(true)
end

local function ejectAA(player)
    local vehicle = player.vehicle
    local typeName = vehicle and vehicle.controllableType
    if isAAVehicle(typeName) then
        pcall(exitVehicleForce, player)
    end
end

Events:Subscribe("Level:Loaded", function()
    scanTimer = 0.0
    aaVehCache = {}
    aaDataCache = {}
end)

Events:Subscribe("UpdateManager:Update", function(deltaTime, pass)
    if pass ~= UpdatePass.UpdatePass_PreSim then
        return
    end
    scanTimer = scanTimer - (deltaTime or 0)
    if scanTimer > 0 then
        return
    end
    scanTimer = SCAN_INTERVAL
    for _, player in ipairs(PlayerManager:GetPlayers()) do
        if player and player.isValid then
            if player.inVehicle then
                ejectAA(player)
            else
                stripLaunchers(player)
            end
        end
    end
end)

print("info", "BanAA loaded: fliegerfaust ammo cleared, AA vehicles ejected (3 Hz cached)")
