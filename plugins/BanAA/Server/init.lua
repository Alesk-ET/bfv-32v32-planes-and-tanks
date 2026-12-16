-- BanAA: Server-side TONGA plugin that disables anti-air weapons and vehicles for pure air battles.
-- Strips Fliegerfaust / anti-air launcher ammo from soldiers and ejects anyone entering AA guns or AA tanks.

local function isAAVehicle(typeName)
    if not typeName or typeName == "" or typeName == "?" then
        return false
    end
    local l = typeName:lower()
    return l:find("_aa_", 1, true) ~= nil
        or l:find("bofors", 1, true) ~= nil
        or l:find("flak", 1, true) ~= nil
        or l:find("type10", 1, true) ~= nil
        or l:find("wirbelwind", 1, true) ~= nil
        or l:find("ostwind", 1, true) ~= nil
        or l:find("valentineaa", 1, true) ~= nil
        or l:find("coastal", 1, true) ~= nil
end

local function isAALauncher(name)
    local l = (name or ""):lower()
    return l:find("flieger", 1, true) ~= nil
        or l:find("antiair", 1, true) ~= nil
        or l:find("anti_air", 1, true) ~= nil
end

local function weaponLabel(weapon)
    local data = weapon and weapon.data
    if not data then
        return ""
    end
    local ok, name = pcall(function()
        return tostring(data.name or data.Name or "")
    end)
    if ok and name ~= "" and name ~= "nil" then
        return name
    end
    return tostring(data)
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
        if weapon and isAALauncher(weaponLabel(weapon)) then
            pcall(function()
                weapon.primaryAmmo = 0
                weapon.secondaryAmmo = 0
            end)
            if weapons.currentWeaponSlot == slot - 1 then
                pcall(function()
                    weapons.currentWeaponSlot = 0
                end)
            end
        end
    end
end

local function ejectAA(player)
    if not player.inVehicle then
        return
    end
    local vehicle = player.vehicle
    local typeName = vehicle and vehicle.controllableType
    if isAAVehicle(typeName) then
        pcall(function()
            player:ExitVehicle(true)
        end)
    end
end

Events:Subscribe("UpdateManager:Update", function(deltaTime, pass)
    if pass ~= UpdatePass.UpdatePass_PreSim then
        return
    end
    for _, player in ipairs(PlayerManager:GetPlayers()) do
        if player and player.isValid then
            ejectAA(player)
            stripLaunchers(player)
        end
    end
end)

print("info", "BanAA loaded: fliegerfaust ammo cleared, AA vehicles ejected")
