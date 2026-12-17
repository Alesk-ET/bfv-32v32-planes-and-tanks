-- InfantryLoadout: TONGA server plugin for offline BFV infantry weapon & optic/attachment swapping.
-- Scans loaded VeniceSoldierCustomizationAsset kits on the current level, resolves real BFV weapon
-- optic UnlockAssets (1x Nydar, 1.25x Lattey, 2x Aperture, 3x Medium/ZF4, 6x Long/ZF39, AA, Iron),
-- exports a readable catalog to plugins\InfantryLoadout\data\catalog.txt, and applies custom weapons
-- + unlockAssets via ApplyCustomization.

local PREFIX = "!w"
local SAVE_FILE = "loadout.txt"
local CATALOG_FILE = "catalog.txt"
local PARTS_FILE = "parts.txt"

local okOpticsDb, OPTICS_DB = pcall(require, "optics_db")
if not okOpticsDb or type(OPTICS_DB) ~= "table" then
    OPTICS_DB = {}
end

local SCOPE_TAG_ALIASES = {
    ["iron"] = "iron", ["ironsight"] = "iron", ["frontsight"] = "iron", ["机瞄"] = "iron", ["铁瞄"] = "iron", ["原版"] = "iron",
    ["aa"] = "aa", ["aasight"] = "aa", ["防空"] = "aa", ["防空瞄具"] = "aa", ["防空镜"] = "aa",
    ["1x"] = "1x", ["1"] = nil, ["1倍"] = "1x", ["一倍"] = "1x", ["红点"] = "1x", ["尼达尔"] = "1x", ["nydar"] = "1x", ["reflex"] = "1x", ["reflector"] = "1x",
    ["1.25x"] = "1.25x", ["125x"] = "1.25x", ["1.25倍"] = "1.25x", ["拉泰"] = "1.25x", ["lattey"] = "1.25x", ["lense"] = "1.25x", ["lens"] = "1.25x",
    ["2x"] = "2x", ["2倍"] = "2x", ["二倍"] = "2x", ["孔式"] = "2x", ["aperture"] = "2x", ["diopter"] = "2x", ["zf41"] = "2x",
    ["3x"] = "3x", ["3倍"] = "3x", ["三倍"] = "3x", ["中倍"] = "3x", ["中距"] = "3x", ["medium"] = "3x", ["zf4"] = "3x", ["m84"] = "3x", ["zfg42"] = "3x",
    ["6x"] = "6x", ["6倍"] = "6x", ["六倍"] = "6x", ["高倍"] = "6x", ["狙击镜"] = "6x", ["long"] = "6x", ["zf39"] = "6x", ["unertl"] = "6x",
}

local CLASSES = { "Assault", "Medic", "Support", "Recon" }
local SLOT_LABELS = {
    [0] = "Primary",
    [1] = "Sidearm",
    [2] = "Gadget1",
    [3] = "Slot3",
    [4] = "Slot4",
    [5] = "Gadget2",
    [6] = "Grenade",
    [7] = "Melee",
}

local KIT_NAMES = {}
for _, side in ipairs({ { "Allied", "_US" }, { "Axis", "_JPN" } }) do
    for _, className in ipairs(CLASSES) do
        for _, variant in ipairs({ "", side[2], "_Dakar", "_CombatRole2", "_CombatRole2" .. side[2] }) do
            table.insert(KIT_NAMES, {
                side = side[1],
                class = className,
                name = "Gameplay/Kits/CombatRoles/" .. side[1] .. className .. "_Base" .. variant,
            })
        end
    end
end

-- Runtime catalog (rebuilt per level)
local catalogReady = false
local catalogKitsCount = 0
local weaponsBySlot = {}     -- slot -> array of weaponEntry (sorted by shortName)
local weaponsByFull = {}     -- fullName -> weaponEntry
local allWeapons = {}        -- flat array of all weaponEntry (sorted)

-- Player state & saved presets
-- presets[playerName][className][slot] = { weapon = fullName, atts = { [partIdx] = attFullName } }
local presets = {}
local autoApply = {}         -- playerName -> boolean (default true)
local tracked = {}           -- playerId -> { soldier = userdata, delay = number, applied = boolean }
local scanTickTimer = 0.0
local pendingAutoScan = false
local autoScanDelay = 0.0

local function logInfo(msg)
    print("info", msg)
end

local function logWarn(msg)
    print("warn", msg)
end

local function reply(player, msg)
    if player and player.isValid then
        pcall(function()
            player:SendMessage("[InfantryLoadout] " .. tostring(msg))
        end)
    end
end

local function shortNameOf(fullName)
    if not fullName or fullName == "" then
        return "?"
    end
    return fullName:match("[^/]+$") or fullName
end

local function normalizeKey(s)
    return (tostring(s or ""):lower():gsub("[%s_%-%./]+", ""))
end

local function castAssetName(obj)
    if not obj then
        return ""
    end
    local ok, name = pcall(function()
        return obj.Name
    end)
    if ok and name and tostring(name) ~= "" then
        return tostring(name)
    end
    if UnlockAssetBase then
        local ok2, name2 = pcall(function()
            return UnlockAssetBase(obj).Name
        end)
        if ok2 and name2 and tostring(name2) ~= "" then
            return tostring(name2)
        end
    end
    if UnlockAsset then
        local ok3, name3 = pcall(function()
            return UnlockAsset(obj).Name
        end)
        if ok3 and name3 and tostring(name3) ~= "" then
            return tostring(name3)
        end
    end
    if SoldierWeaponUnlockAsset then
        local ok4, name4 = pcall(function()
            return SoldierWeaponUnlockAsset(obj).Name
        end)
        if ok4 and name4 and tostring(name4) ~= "" then
            return tostring(name4)
        end
    end
    return ""
end

local function castDebugId(obj)
    if not obj then
        return ""
    end
    local ok, id = pcall(function()
        return obj.DebugUnlockId
    end)
    if ok and id and tostring(id) ~= "" then
        return tostring(id)
    end
    if UnlockAssetBase then
        local ok2, id2 = pcall(function()
            return UnlockAssetBase(obj).DebugUnlockId
        end)
        if ok2 and id2 and tostring(id2) ~= "" then
            return tostring(id2)
        end
    end
    return ""
end

local function kitClassOf(kit)
    if not kit then
        return "Default"
    end
    local ok, name = pcall(function()
        if kit:Is("VeniceSoldierCustomizationAsset") then
            return tostring(VeniceSoldierCustomizationAsset(kit).Name or "")
        end
        return tostring(kit.Name or "")
    end)
    if not ok or not name then
        return "Default"
    end
    for _, className in ipairs(CLASSES) do
        if name:find(className, 1, true) then
            return className
        end
    end
    return "Default"
end

local function isSkippedWeaponName(fullName)
    if not fullName or fullName == "" then
        return true
    end
    if fullName:find("Z_Obsolete", 1, true) or fullName:find("/BF1_", 1, true) then
        return true
    end
    local base = shortNameOf(fullName)
    if base:find("^No") then
        return true
    end
    return false
end

local function weaponFolderOf(fullName)
    if not fullName or fullName == "" then
        return ""
    end
    local dir = fullName:match("^(.+/)[^/]+$")
    return dir and dir:lower() or ""
end

local function isDummyPlaceholderOption(optName)
    local base = shortNameOf(optName)
    return base == "NoPackage" or base == "NoSkin" or base == "NoOptics"
        or base == "NoBayonet" or base == "NoBarrel" or base == "NoRecoil"
end

-- Resolves real BFV optic UnlockAssets (from optics_db.lua) + any non-placeholder legacy UnlockParts.
local function scanWeaponParts(weaponAsset, weaponFullName)
    local result = {}
    local opticOptions = {}

    -- 1. Real BFV weapon optics (UnlockAsset in global bundle[8], wired via SoldierWeaponUnlockAsset.UnlockRemappings)
    local dbList = weaponFullName and OPTICS_DB[weaponFullName:lower()] or nil
    if dbList and #dbList > 0 then
        for _, item in ipairs(dbList) do
            local container = ResourceManager:SearchForDataContainer(item.full)
            if not container then
                container = ResourceManager:SearchForDataContainer(item.full:lower())
            end
            if container then
                table.insert(opticOptions, {
                    asset = container,
                    fullName = item.full,
                    shortName = item.short,
                    debugId = item.tag,
                    tag = item.tag,
                })
            end
        end
        if #opticOptions > 0 then
            table.insert(result, {
                index = 1,
                rawIndex = 0,
                category = "BFV_OPTIC",
                defaultIndex = 0,
                options = opticOptions,
            })
        end
    end

    -- 2. Legacy Customization.Customization.UnlockParts (keep only real customizable parts, skip 1-opt No* placeholders)
    local ok, err = pcall(function()
        local wCust = weaponAsset.Customization
        if not wCust then
            return
        end
        if SoldierWeaponCustomizationAsset and wCust.Is and wCust:Is("SoldierWeaponCustomizationAsset") then
            wCust = SoldierWeaponCustomizationAsset(wCust)
        end
        local cTable = wCust.Customization
        if not cTable then
            return
        end
        if CustomizationTable and cTable.Is and cTable:Is("CustomizationTable") then
            cTable = CustomizationTable(cTable)
        end
        local uParts = cTable.UnlockParts
        if not uParts then
            return
        end
        for pIdx, rawPart in ipairs(uParts) do
            local uPart = rawPart
            if CustomizationUnlockParts and uPart and uPart.Is and uPart:Is("CustomizationUnlockParts") then
                uPart = CustomizationUnlockParts(uPart)
            end
            local sid = tostring((uPart and uPart.UICategorySid) or "")
            local defIdx = tonumber(uPart and uPart.DefaultSelectionIndex) or 0
            local options = {}
            local selectable = (uPart and uPart.SelectableUnlocks) or {}
            for _, rawOpt in ipairs(selectable) do
                local optName = castAssetName(rawOpt)
                local debugId = castDebugId(rawOpt)
                if optName ~= "" then
                    table.insert(options, {
                        asset = rawOpt,
                        fullName = optName,
                        shortName = shortNameOf(optName),
                        debugId = debugId,
                    })
                end
            end
            local isPlaceholderOnly = (#options == 1 and isDummyPlaceholderOption(options[1].fullName))
            if #options > 0 and not isPlaceholderOnly then
                table.insert(result, {
                    index = #result + 1,
                    rawIndex = pIdx,
                    category = sid ~= "" and sid or ("Part" .. tostring(pIdx)),
                    defaultIndex = defIdx,
                    options = options,
                })
            end
        end
    end)
    if not ok then
        logWarn("scanWeaponParts error: " .. tostring(err))
    end
    return result, opticOptions
end

local function registerKit(kitAsset, classHint)
    local ok, err = pcall(function()
        local kit = kitAsset
        if kit.Is and kit:Is("VeniceSoldierCustomizationAsset") then
            kit = VeniceSoldierCustomizationAsset(kit)
        end
        local className = classHint or kitClassOf(kit)
        local weaponTable = kit.WeaponTable
        local parts = weaponTable and weaponTable.UnlockParts or {}
        for index, part in ipairs(parts) do
            local slot = index - 1
            local selectable = part and part.SelectableUnlocks or {}
            for _, unlock in ipairs(selectable) do
                if unlock and unlock.Is and unlock:Is("SoldierWeaponUnlockAsset") then
                    local weapon = SoldierWeaponUnlockAsset(unlock)
                    local fullName = tostring(weapon.Name or "")
                    if not isSkippedWeaponName(fullName) then
                        local entry = weaponsByFull[fullName]
                        if not entry then
                            local scannedParts, scannedOptics = scanWeaponParts(weapon, fullName)
                            entry = {
                                fullName = fullName,
                                shortName = shortNameOf(fullName),
                                norm = normalizeKey(shortNameOf(fullName)),
                                folder = weaponFolderOf(fullName),
                                slot = slot,
                                slots = { [slot] = true },
                                classes = { [className] = true },
                                asset = weapon,
                                parts = scannedParts,
                                optics = scannedOptics,
                            }
                            weaponsByFull[fullName] = entry
                            table.insert(allWeapons, entry)
                        else
                            entry.slots[slot] = true
                            entry.classes[className] = true
                        end
                    end
                end
            end
        end
    end)
    if not ok then
        logWarn("registerKit error: " .. tostring(err))
    end
end

local function formatClasses(classMap)
    local list = {}
    for _, c in ipairs(CLASSES) do
        if classMap[c] then
            table.insert(list, c)
        end
    end
    if #list == 0 then
        return "Any"
    end
    return table.concat(list, "/")
end

local function exportCatalog()
    local mapName = tostring((Game and Game.GetMapName and Game:GetMapName()) or "unknown")
    local modeName = tostring((Game and Game.GetGameMode and Game:GetGameMode()) or "unknown")
    local lines = {
        "InfantryLoadout Catalog",
        string.format("Map: %s | Mode: %s", mapName, modeName),
        string.format("Kits scanned: %d | Unique weapons: %d", catalogKitsCount, #allWeapons),
        "",
        "=== WEAPONS BY SLOT ===",
    }
    local slotKeys = {}
    for slot in pairs(weaponsBySlot) do
        table.insert(slotKeys, slot)
    end
    table.sort(slotKeys)
    local withPartsCount = 0
    for _, slot in ipairs(slotKeys) do
        local list = weaponsBySlot[slot]
        table.insert(lines, string.format("\n[Slot %d - %s] (%d items)", slot, SLOT_LABELS[slot] or ("Slot" .. slot), #list))
        for i, w in ipairs(list) do
            if #w.parts > 0 then
                withPartsCount += 1
            end
            table.insert(lines, string.format("  %3d. %-36s | class=%-22s | parts=%d | %s",
                i, w.shortName, formatClasses(w.classes), #w.parts, w.fullName))
        end
    end

    table.insert(lines, "")
    table.insert(lines, string.format("=== ATTACHMENTS / SPECIALIZATIONS (weapons with parts: %d) ===", withPartsCount))
    local charBudget = 1200000
    local writtenChars = 0
    for _, slot in ipairs(slotKeys) do
        for _, w in ipairs(weaponsBySlot[slot]) do
            if #w.parts > 0 then
                local header = string.format("\n[Slot %d] %s (%s)", slot, w.shortName, w.fullName)
                table.insert(lines, header)
                writtenChars += #header
                for _, p in ipairs(w.parts) do
                    local pLine = string.format("  Part %d (%s, default=%d, %d opts):", p.index, p.category, p.defaultIndex, #p.options)
                    table.insert(lines, pLine)
                    writtenChars += #pLine
                    for oIdx, o in ipairs(p.options) do
                        local oLine = string.format("    %2d. %-40s | id=%-24s | %s", oIdx, o.shortName, o.debugId, o.fullName)
                        table.insert(lines, oLine)
                        writtenChars += #oLine
                    end
                end
                if writtenChars >= charBudget then
                    table.insert(lines, "\n... (truncated for size safety; use !w parts for full details of a specific weapon)")
                    break
                end
            end
        end
        if writtenChars >= charBudget then
            break
        end
    end

    local ok, err = pcall(function()
        File:Write(CATALOG_FILE, table.concat(lines, "\n") .. "\n")
    end)
    if not ok then
        logWarn("Failed to write " .. CATALOG_FILE .. ": " .. tostring(err))
    end
    return withPartsCount
end

local function scanCatalog()
    weaponsBySlot = {}
    weaponsByFull = {}
    allWeapons = {}
    catalogKitsCount = 0

    local seenKits = {}
    for _, entry in ipairs(KIT_NAMES) do
        local container = ResourceManager:SearchForDataContainer(entry.name)
        if container and not seenKits[entry.name] then
            seenKits[entry.name] = true
            catalogKitsCount += 1
            registerKit(container, entry.class)
        end
    end

    -- Also inspect any currently connected player's active kit in case the level uses a special kit asset.
    local okPlayers, players = pcall(function()
        return PlayerManager:GetPlayers()
    end)
    if okPlayers and players then
        for _, p in ipairs(players) do
            if p and p.isValid and p.selectedKit then
                local kName = castAssetName(p.selectedKit)
                if kName ~= "" and not seenKits[kName] then
                    seenKits[kName] = true
                    catalogKitsCount += 1
                    registerKit(p.selectedKit, nil)
                end
            end
        end
    end

    table.sort(allWeapons, function(a, b)
        return a.shortName:lower() < b.shortName:lower()
    end)

    for _, w in ipairs(allWeapons) do
        for slot in pairs(w.slots) do
            weaponsBySlot[slot] = weaponsBySlot[slot] or {}
            table.insert(weaponsBySlot[slot], w)
        end
    end
    for _, list in pairs(weaponsBySlot) do
        table.sort(list, function(a, b)
            return a.shortName:lower() < b.shortName:lower()
        end)
    end

    catalogReady = #allWeapons > 0
    local withParts = exportCatalog()
    local withOptics = 0
    for _, w in ipairs(weaponsBySlot[0] or {}) do
        if w.optics and #w.optics > 0 then
            withOptics += 1
        end
    end
    logInfo(string.format("catalog scanned: %d kits, %d weapons (%d primary, %d with real optics, %d with parts) -> data\\%s",
        catalogKitsCount, #allWeapons, #(weaponsBySlot[0] or {}), withOptics, withParts, CATALOG_FILE))
    return withParts, withOptics
end

local function ensureCatalog()
    if not catalogReady or #allWeapons == 0 then
        scanCatalog()
    end
end

-- Persistence
local function savePresets()
    local lines = {}
    for pName, enabled in pairs(autoApply) do
        if enabled == false then
            table.insert(lines, "AUTO|" .. pName .. "|off")
        end
    end
    for pName, byClass in pairs(presets) do
        for cName, bySlot in pairs(byClass) do
            local slots = {}
            for slot in pairs(bySlot) do
                table.insert(slots, slot)
            end
            table.sort(slots)
            for _, slot in ipairs(slots) do
                local cfg = bySlot[slot]
                if cfg and cfg.weapon then
                    table.insert(lines, string.format("SLOT|%s|%s|%d|%s", pName, cName, slot, cfg.weapon))
                    if cfg.atts then
                        local pIdxs = {}
                        for pIdx in pairs(cfg.atts) do
                            table.insert(pIdxs, pIdx)
                        end
                        table.sort(pIdxs)
                        for _, pIdx in ipairs(pIdxs) do
                            table.insert(lines, string.format("ATT|%s|%s|%d|%d|%s", pName, cName, slot, pIdx, cfg.atts[pIdx]))
                        end
                    end
                end
            end
        end
    end
    pcall(function()
        if #lines == 0 then
            File:Delete(SAVE_FILE)
        else
            File:Write(SAVE_FILE, table.concat(lines, "\n") .. "\n")
        end
    end)
end

local function loadPresets()
    presets = {}
    autoApply = {}
    local ok, text = pcall(function()
        return File:Read(SAVE_FILE)
    end)
    if not ok or not text or text == "" then
        return
    end
    for line in text:gmatch("[^\r\n]+") do
        local kind = line:match("^([^|]+)|")
        if kind == "AUTO" then
            local pName, val = line:match("^AUTO|([^|]+)|([^|]+)$")
            if pName then
                autoApply[pName] = (val ~= "off")
            end
        elseif kind == "SLOT" then
            local pName, cName, slotStr, wFull = line:match("^SLOT|([^|]+)|([^|]+)|(%d+)|(.+)$")
            local slot = tonumber(slotStr)
            if pName and cName and slot and wFull then
                presets[pName] = presets[pName] or {}
                presets[pName][cName] = presets[pName][cName] or {}
                presets[pName][cName][slot] = presets[pName][cName][slot] or { weapon = wFull, atts = {} }
                presets[pName][cName][slot].weapon = wFull
            end
        elseif kind == "ATT" then
            local pName, cName, slotStr, pIdxStr, aFull = line:match("^ATT|([^|]+)|([^|]+)|(%d+)|(%d+)|(.+)$")
            local slot, pIdx = tonumber(slotStr), tonumber(pIdxStr)
            if pName and cName and slot and pIdx and aFull then
                presets[pName] = presets[pName] or {}
                presets[pName][cName] = presets[pName][cName] or {}
                presets[pName][cName][slot] = presets[pName][cName][slot] or { weapon = nil, atts = {} }
                presets[pName][cName][slot].atts = presets[pName][cName][slot].atts or {}
                presets[pName][cName][slot].atts[pIdx] = aFull
            end
        end
    end
    logInfo("loaded saved presets from data\\" .. SAVE_FILE)
end

local function getPlayerClass(player)
    return kitClassOf(player and player.selectedKit)
end

local function getOrCreateSlotConfig(playerName, className, slot)
    presets[playerName] = presets[playerName] or {}
    presets[playerName][className] = presets[playerName][className] or {}
    local cfg = presets[playerName][className][slot]
    if not cfg then
        cfg = { weapon = nil, atts = {} }
        presets[playerName][className][slot] = cfg
    end
    return cfg
end

local function getActiveClassPresets(playerName, className)
    local byClass = presets[playerName]
    if not byClass then
        return nil
    end
    if byClass[className] and next(byClass[className]) ~= nil then
        return byClass[className], className
    end
    if byClass["ALL"] and next(byClass["ALL"]) ~= nil then
        return byClass["ALL"], "ALL"
    end
    return nil, className
end

local function findWeapon(slot, query)
    ensureCatalog()
    local list = weaponsBySlot[slot] or {}
    local idx = tonumber(query)
    if idx and idx >= 1 and idx <= #list then
        return list[math.floor(idx)], {}
    end
    local qLower = tostring(query or ""):lower()
    local qNorm = normalizeKey(query)
    if qNorm == "" then
        return nil, {}
    end

    -- Exact match first (prefer requested slot, then any slot)
    for _, w in ipairs(list) do
        if w.shortName:lower() == qLower or w.fullName:lower() == qLower or w.norm == qNorm then
            return w, {}
        end
    end

    -- Substring matches in requested slot
    local matches = {}
    for _, w in ipairs(list) do
        if w.norm:find(qNorm, 1, true) or w.fullName:lower():find(qLower, 1, true) then
            table.insert(matches, w)
        end
    end
    -- If none in that slot and slot == 0, allow cross-slot search across all weapons
    if #matches == 0 then
        for _, w in ipairs(allWeapons) do
            if w.norm:find(qNorm, 1, true) or w.fullName:lower():find(qLower, 1, true) then
                table.insert(matches, w)
            end
        end
    end
    if #matches == 0 then
        return nil, {}
    end
    table.sort(matches, function(a, b)
        if #a.shortName ~= #b.shortName then
            return #a.shortName < #b.shortName
        end
        return a.shortName < b.shortName
    end)
    return matches[1], matches
end

local function resolveWeaponAsset(fullName)
    local entry = weaponsByFull[fullName]
    if entry and entry.asset then
        return entry.asset, entry
    end
    local container = ResourceManager:SearchForDataContainer(fullName)
    if container and container.Is and container:Is("SoldierWeaponUnlockAsset") then
        return SoldierWeaponUnlockAsset(container), entry
    end
    return nil, entry
end

local function resolveAttachmentAsset(weaponEntry, attFullName)
    if weaponEntry and weaponEntry.parts then
        for _, p in ipairs(weaponEntry.parts) do
            for _, o in ipairs(p.options) do
                if o.fullName == attFullName then
                    return o.asset
                end
            end
        end
    end
    local container = ResourceManager:SearchForDataContainer(attFullName)
    return container
end

local function addUnlockAssetSafe(entry, asset)
    local ok, err = pcall(function()
        entry.unlockAssets:add(asset)
    end)
    if ok then
        return true, nil
    end
    if UnlockAsset then
        local ok2, err2 = pcall(function()
            entry.unlockAssets:add(UnlockAsset(asset))
        end)
        if ok2 then
            return true, nil
        end
        err = err2
    end
    if UnlockAssetBase then
        local ok3, err3 = pcall(function()
            entry.unlockAssets:add(UnlockAssetBase(asset))
        end)
        if ok3 then
            return true, nil
        end
        err = err3
    end
    return false, tostring(err)
end

local function livingSoldierOf(player)
    if not (player and player.isValid) or player.inVehicle then
        return nil
    end
    local soldier = player.soldier
    if soldier and soldier.isValid and soldier.isAlive and not soldier.isInteractiveManDown then
        return soldier
    end
    return nil
end

local function detectHeldPrimary(soldier)
    ensureCatalog()
    if not soldier then
        return nil
    end
    local ok, dataName = pcall(function()
        local wc = soldier.weaponsComponent
        local list = wc and wc.weapons
        local w = list and list[1]
        local d = w and w.data
        if not d then
            return nil
        end
        local nm = d.name or d.Name
        if nm and tostring(nm) ~= "" then
            return tostring(nm)
        end
        return tostring(d)
    end)
    if not ok or not dataName or dataName == "" then
        return nil
    end
    local low = dataName:lower()
    local primaries = weaponsBySlot[0] or {}
    -- 1. Exact weapon folder match (most reliable: Gameplay/Weapons/<Cat>/<Gun>/)
    for _, entry in ipairs(primaries) do
        if entry.folder ~= "" and low:find(entry.folder, 1, true) then
            return entry
        end
    end
    -- 2. Basename normalized match (strip leading U_ from unlock shortName)
    local dNorm = normalizeKey(shortNameOf(dataName))
    for _, entry in ipairs(primaries) do
        local wBase = normalizeKey(entry.shortName:gsub("^[Uu]_", ""))
        if wBase ~= "" and (dNorm == wBase or dNorm:find(wBase, 1, true) or wBase:find(dNorm, 1, true)) then
            return entry
        end
    end
    return nil
end

local function findOpticPart(weaponEntry)
    if not (weaponEntry and weaponEntry.parts) then
        return nil
    end
    for _, p in ipairs(weaponEntry.parts) do
        if p.category == "BFV_OPTIC" then
            return p
        end
    end
    return nil
end

local function resolvePartOption(part, query)
    if not part or not part.options then
        return nil
    end
    local optNum = tonumber(query)
    if optNum and optNum >= 1 and optNum <= #part.options then
        return part.options[math.floor(optNum)]
    end
    local qTrim = tostring(query or ""):match("^%s*(.-)%s*$") or ""
    local qLow = qTrim:lower()
    local qNorm = normalizeKey(qTrim)
    local mappedTag = SCOPE_TAG_ALIASES[qLow] or SCOPE_TAG_ALIASES[qTrim]
    if mappedTag then
        for _, o in ipairs(part.options) do
            if o.tag == mappedTag or (o.debugId and o.debugId:lower() == mappedTag) then
                return o
            end
        end
    end
    for _, o in ipairs(part.options) do
        if (o.tag and o.tag:lower() == qLow)
            or normalizeKey(o.shortName):find(qNorm, 1, true)
            or o.fullName:lower():find(qLow, 1, true)
            or normalizeKey(o.debugId):find(qNorm, 1, true) then
            return o
        end
    end
    return nil
end

local function applyLoadout(player, soldier, verbose)
    ensureCatalog()
    local pName = tostring(player.name)
    local className = getPlayerClass(player)
    local classPreset, usedClass = getActiveClassPresets(pName, className)
    if not classPreset then
        if verbose then
            reply(player, string.format("[%s] 暂无保存的步兵配装，请先用 !w gun <武器名>", className))
        end
        return false
    end

    local slots = {}
    for slot, cfg in pairs(classPreset) do
        if cfg and cfg.weapon then
            table.insert(slots, slot)
        end
    end
    if #slots == 0 then
        return false
    end
    table.sort(slots)

    local customization = CustomizeSoldierData()
    customization.activeSlot = WeaponSlot.WeaponSlot_0
    pcall(function()
        customization.removeAllExistingWeapons = false
    end)

    local appliedSummary = {}
    local attAdded, attFailed = 0, 0
    for _, slot in ipairs(slots) do
        local cfg = classPreset[slot]
        local weaponAsset, weaponEntry = resolveWeaponAsset(cfg.weapon)
        if weaponAsset then
            local entry = UnlockWeaponAndSlot()
            entry.slot = slot
            entry.weapon = weaponAsset
            local attNames = {}
            if cfg.atts then
                local pIdxs = {}
                for pIdx in pairs(cfg.atts) do
                    table.insert(pIdxs, pIdx)
                end
                table.sort(pIdxs)
                for _, pIdx in ipairs(pIdxs) do
                    local attFull = cfg.atts[pIdx]
                    local attAsset = resolveAttachmentAsset(weaponEntry, attFull)
                    if attAsset then
                        local okAdd, errAdd = addUnlockAssetSafe(entry, attAsset)
                        if okAdd then
                            attAdded += 1
                            table.insert(attNames, shortNameOf(attFull))
                        else
                            attFailed += 1
                            logWarn(string.format("unlockAssets:add failed for %s: %s", attFull, tostring(errAdd)))
                        end
                    else
                        attFailed += 1
                        logWarn("attachment asset not loaded on this map: " .. tostring(attFull))
                    end
                end
            end
            customization.weapons:add(entry)
            local tag = string.format("S%d:%s", slot, shortNameOf(cfg.weapon))
            if #attNames > 0 then
                tag = tag .. "(" .. table.concat(attNames, ",") .. ")"
            end
            table.insert(appliedSummary, tag)
        else
            logWarn("weapon not loaded on this map: " .. tostring(cfg.weapon))
        end
    end

    if #appliedSummary == 0 then
        if verbose then
            reply(player, "预设里的武器在当前地图未加载，请用 !w list 查看本图可用武器")
        end
        return false
    end

    local okApply, errApply = pcall(function()
        soldier:ApplyCustomization(customization)
    end)
    if not okApply then
        logWarn(string.format("ApplyCustomization failed for %s: %s", pName, tostring(errApply)))
        if verbose then
            reply(player, "应用配装失败: " .. tostring(errApply))
        end
        return false
    end

    local msg = string.format("已应用 [%s]: %s%s", usedClass, table.concat(appliedSummary, " "),
        attFailed > 0 and string.format(" (配件成功%d/失败%d)", attAdded, attFailed) or "")
    logInfo(string.format("%s -> %s", pName, msg))
    if verbose then
        reply(player, msg)
    end
    return true
end

local function writePartsFile(weaponEntry)
    local lines = {
        string.format("Weapon: %s (%s)", weaponEntry.shortName, weaponEntry.fullName),
        string.format("Customization parts: %d", #weaponEntry.parts),
        "",
    }
    for _, p in ipairs(weaponEntry.parts) do
        table.insert(lines, string.format("[Part %d] category=%s default=%d (%d options)",
            p.index, p.category, p.defaultIndex, #p.options))
        for oIdx, o in ipairs(p.options) do
            table.insert(lines, string.format("  %2d. %-40s | id=%-24s | %s", oIdx, o.shortName, o.debugId, o.fullName))
        end
        table.insert(lines, "")
    end
    pcall(function()
        File:Write(PARTS_FILE, table.concat(lines, "\n"))
    end)
end

-- Chat commands (!w ...)
local function handleCommand(player, text)
    local cmd, sub, rest = text:match("^%s*(%S+)%s*(%S*)%s*(.-)%s*$")
    if not cmd or cmd:lower() ~= PREFIX then
        return nil
    end

    local pName = tostring(player.name)
    local className = getPlayerClass(player)
    sub = (sub or ""):lower()
    rest = rest or ""

    if sub == "" or sub == "help" then
        reply(player, "!w scope [3x|6x|2x|1.25x|1x|aa|iron|list|none] (给当前主武器换真倍镜，无需先选枪)")
        reply(player, "!w list [关键词|槽位0/1/2/5/6] | !w gun <武器名或编号> | !w slot <槽位> <武器名>")
        reply(player, "!w parts [槽位] | !w att <组号 选项|关键词> | !w attclear | !w show | !w reset | !w dump")
        return false
    end

    if sub == "dump" then
        local withParts, withOptics = scanCatalog()
        reply(player, string.format("扫描完成: %d 个兵种包, %d 把武器 (%d 把含真倍镜, %d 把含配件), 已导出 data\\%s",
            catalogKitsCount, #allWeapons, withOptics or 0, withParts, CATALOG_FILE))
        return false
    end

    if sub == "scope" or sub == "s" or sub == "optic" then
        ensureCatalog()
        local soldier = livingSoldierOf(player)
        local classPreset = getActiveClassPresets(pName, className)
        local cfg = classPreset and classPreset[0]
        local weaponEntry = (cfg and cfg.weapon) and weaponsByFull[cfg.weapon] or nil

        -- If player hasn't set a custom gun for this class yet, auto-detect the primary weapon they are holding.
        local autoDetected = false
        if not weaponEntry and soldier then
            weaponEntry = detectHeldPrimary(soldier)
            autoDetected = (weaponEntry ~= nil)
        end

        if not weaponEntry then
            reply(player, string.format("[%s] 请先作为步兵部署，或先用 !w gun <武器名> 指定主武器", className))
            return false
        end

        local opticPart = findOpticPart(weaponEntry)
        if not opticPart or #opticPart.options == 0 then
            reply(player, string.format("%s 在本关未加载可切换的倍镜资产", weaponEntry.shortName))
            return false
        end

        local qLow = rest:lower()
        if rest == "" or qLow == "list" then
            local opts = {}
            local curFull = cfg and cfg.atts and cfg.atts[opticPart.index]
            for i, o in ipairs(opticPart.options) do
                local mark = (curFull == o.fullName) and "*" or ""
                table.insert(opts, string.format("%d:[%s]%s%s", i, o.tag or "?", o.shortName, mark))
            end
            reply(player, string.format("%s 可用倍镜 (%d 项): %s", weaponEntry.shortName, #opts, table.concat(opts, " | ")))
            reply(player, "用法: !w scope 3x / 6x / 2x / 1.25x / 1x / aa / iron / 编号 / none")
            return false
        end

        cfg = getOrCreateSlotConfig(pName, className, 0)
        if not cfg.weapon then
            cfg.weapon = weaponEntry.fullName
            cfg.atts = cfg.atts or {}
        end
        cfg.atts = cfg.atts or {}

        if qLow == "none" or qLow == "clear" or rest == "0" then
            cfg.atts[opticPart.index] = nil
            savePresets()
            reply(player, string.format("[%s] 已清除 %s 的自定义倍镜", className, weaponEntry.shortName))
        else
            local chosenOpt = resolvePartOption(opticPart, rest)
            if not chosenOpt then
                local avail = {}
                for _, o in ipairs(opticPart.options) do
                    table.insert(avail, o.tag or o.shortName)
                end
                reply(player, string.format("%s 不支持倍镜 '%s' (本枪可用: %s)", weaponEntry.shortName, rest, table.concat(avail, ", ")))
                return false
            end
            cfg.atts[opticPart.index] = chosenOpt.fullName
            savePresets()
            local note = autoDetected and " (已自动识别当前主武器)" or ""
            reply(player, string.format("[%s] %s 已装配 [%s] %s%s",
                className, weaponEntry.shortName, chosenOpt.tag or "optic", chosenOpt.shortName, note))
        end

        if soldier then
            applyLoadout(player, soldier, true)
        else
            reply(player, "你当前未存活或在载具内，下次步兵重生时自动套用倍镜")
        end
        return false
    end

    if sub == "list" then
        ensureCatalog()
        local slot = 0
        local filter = rest
        local maybeSlot, tail = rest:match("^(%d+)%s*(.*)$")
        if maybeSlot then
            slot = tonumber(maybeSlot) or 0
            filter = tail or ""
        elseif rest:lower():find("^sidearm") then
            slot = 1
            filter = rest:sub(8):match("^%s*(.*)$") or ""
        elseif rest:lower():find("^gadget1") then
            slot = 2
            filter = rest:sub(8):match("^%s*(.*)$") or ""
        elseif rest:lower():find("^gadget2") then
            slot = 5
            filter = rest:sub(8):match("^%s*(.*)$") or ""
        elseif rest:lower():find("^grenade") then
            slot = 6
            filter = rest:sub(8):match("^%s*(.*)$") or ""
        end

        local list = weaponsBySlot[slot] or {}
        local qNorm = normalizeKey(filter)
        local items = {}
        for i, w in ipairs(list) do
            if qNorm == "" or w.norm:find(qNorm, 1, true) or w.fullName:lower():find(filter:lower(), 1, true) then
                table.insert(items, string.format("%d:%s", i, w.shortName))
            end
        end
        if #items == 0 then
            reply(player, string.format("槽位 %d 没有匹配 '%s' 的武器 (完整表见 data\\%s)", slot, filter, CATALOG_FILE))
            return false
        end
        reply(player, string.format("槽位 %d (%s) 共 %d 项 (完整表见 data\\%s):",
            slot, SLOT_LABELS[slot] or ("Slot" .. slot), #items, CATALOG_FILE))
        local shown = math.min(#items, 24)
        local buf = {}
        for i = 1, shown do
            table.insert(buf, items[i])
            if #buf == 6 or i == shown then
                reply(player, table.concat(buf, " | "))
                buf = {}
            end
        end
        if #items > shown then
            reply(player, string.format("... 还有 %d 项，可加关键词过滤如 !w list stg，或查看 data\\%s", #items - shown, CATALOG_FILE))
        end
        return false
    end

    if sub == "gun" or sub == "slot" then
        local slot = 0
        local query = rest
        if sub == "slot" then
            local sStr, qStr = rest:match("^(%d+)%s+(.+)$")
            if not sStr or not qStr then
                reply(player, "用法: !w slot <0|1|2|5|6> <武器名或编号>")
                return false
            end
            slot = tonumber(sStr) or 0
            query = qStr
        elseif query == "" then
            reply(player, "用法: !w gun <武器名或编号> (先用 !w list 查看)")
            return false
        end

        local chosen, matches = findWeapon(slot, query)
        if not chosen then
            reply(player, string.format("未找到武器 '%s'，请用 !w list %d 查询", query, slot))
            return false
        end
        local cfg = getOrCreateSlotConfig(pName, className, slot)
        if cfg.weapon ~= chosen.fullName then
            cfg.weapon = chosen.fullName
            cfg.atts = {} -- reset attachments when switching weapon
        end
        savePresets()

        if #matches > 1 then
            local alt = {}
            for i = 1, math.min(#matches, 5) do
                table.insert(alt, matches[i].shortName)
            end
            reply(player, "匹配到多个候选: " .. table.concat(alt, ", ") .. " -> 已选 " .. chosen.shortName)
        end
        reply(player, string.format("[%s] 槽位%d已设为 %s (含%d组配件，可用 !w parts 查看)",
            className, slot, chosen.shortName, #chosen.parts))

        local soldier = livingSoldierOf(player)
        if soldier then
            applyLoadout(player, soldier, true)
        else
            reply(player, "你当前未存活或在载具内，下次步兵重生时自动生效")
        end
        return false
    end

    if sub == "parts" then
        ensureCatalog()
        local slot = tonumber(rest) or 0
        local classPreset = getActiveClassPresets(pName, className)
        local cfg = classPreset and classPreset[slot]
        if not (cfg and cfg.weapon) then
            reply(player, string.format("[%s] 槽位 %d 尚未用 !w gun 指定武器，请先 !w gun <武器名>", className, slot))
            return false
        end
        local weaponEntry = weaponsByFull[cfg.weapon]
        if not weaponEntry then
            reply(player, "当前武器未在关卡目录中: " .. shortNameOf(cfg.weapon))
            return false
        end
        writePartsFile(weaponEntry)
        if #weaponEntry.parts == 0 then
            reply(player, string.format("%s 在本关未读到自定义配件分类 (CustomizationTable 为空)", weaponEntry.shortName))
            return false
        end
        reply(player, string.format("%s 共 %d 组配件/专长 (完整列表已导出 data\\%s):",
            weaponEntry.shortName, #weaponEntry.parts, PARTS_FILE))
        for i = 1, math.min(#weaponEntry.parts, 8) do
            local p = weaponEntry.parts[i]
            local samples = {}
            for j = 1, math.min(#p.options, 5) do
                table.insert(samples, string.format("%d:%s", j, p.options[j].shortName))
            end
            local cur = cfg.atts and cfg.atts[p.index] and (" [当前:" .. shortNameOf(cfg.atts[p.index]) .. "]") or ""
            reply(player, string.format("组%d(%s,%d项)%s: %s%s",
                p.index, p.category, #p.options, cur, table.concat(samples, ", "), #p.options > 5 and " ..." or ""))
        end
        if #weaponEntry.parts > 8 then
            reply(player, string.format("... 共 %d 组，请查看 data\\%s", #weaponEntry.parts, PARTS_FILE))
        end
        return false
    end

    if sub == "att" then
        ensureCatalog()
        local slot = 0
        local classPreset = getActiveClassPresets(pName, className)
        local cfg = classPreset and classPreset[slot]
        if not (cfg and cfg.weapon) then
            reply(player, string.format("[%s] 请先用 !w gun <武器名> 选择主武器，再配配件", className))
            return false
        end
        local weaponEntry = weaponsByFull[cfg.weapon]
        if not (weaponEntry and #weaponEntry.parts > 0) then
            reply(player, "当前武器没有可配置的配件分类")
            return false
        end
        if rest == "" then
            reply(player, "用法: !w att <组号> <选项号或关键词> 或 !w att <关键词> 或 !w att <组号> none")
            return false
        end

        cfg.atts = cfg.atts or {}
        local pIdxStr, optQuery = rest:match("^(%d+)%s+(.+)$")
        if pIdxStr and optQuery then
            local pIdx = tonumber(pIdxStr)
            local part = pIdx and weaponEntry.parts[pIdx]
            if not part then
                reply(player, string.format("组号 %s 超出范围 (1..%d)，用 !w parts 查看", tostring(pIdxStr), #weaponEntry.parts))
                return false
            end
            if optQuery:lower() == "none" or optQuery:lower() == "clear" or optQuery == "0" then
                cfg.atts[pIdx] = nil
                savePresets()
                reply(player, string.format("已清除组%d配件", pIdx))
            else
                local chosenOpt = resolvePartOption(part, optQuery)
                if not chosenOpt then
                    reply(player, string.format("组%d未找到 '%s'，请看 !w parts 或 data\\%s", pIdx, optQuery, PARTS_FILE))
                    return false
                end
                cfg.atts[pIdx] = chosenOpt.fullName
                savePresets()
                reply(player, string.format("已为 %s 组%d配置 %s", weaponEntry.shortName, pIdx, chosenOpt.shortName))
            end
        else
            -- Single keyword/tag search across all parts
            local foundPart, foundOpt = nil, nil
            for _, p in ipairs(weaponEntry.parts) do
                local opt = resolvePartOption(p, rest)
                if opt then
                    foundPart, foundOpt = p, opt
                    break
                end
            end
            if not foundOpt then
                reply(player, string.format("未在 %s 中找到配件 '%s'，请用 !w parts 查看", weaponEntry.shortName, rest))
                return false
            end
            cfg.atts[foundPart.index] = foundOpt.fullName
            savePresets()
            reply(player, string.format("已为 %s 组%d配置 %s", weaponEntry.shortName, foundPart.index, foundOpt.shortName))
        end

        local soldier = livingSoldierOf(player)
        if soldier then
            applyLoadout(player, soldier, true)
        end
        return false
    end

    if sub == "attclear" then
        local classPreset = getActiveClassPresets(pName, className)
        local cfg = classPreset and classPreset[0]
        if cfg then
            cfg.atts = {}
            savePresets()
            reply(player, string.format("[%s] 已清空主武器自定义配件", className))
            local soldier = livingSoldierOf(player)
            if soldier then
                applyLoadout(player, soldier, true)
            end
        else
            reply(player, "当前兵种没有自定义主武器")
        end
        return false
    end

    if sub == "show" then
        local classPreset, usedClass = getActiveClassPresets(pName, className)
        local autoText = (autoApply[pName] == false) and "off" or "on"
        if not classPreset then
            reply(player, string.format("[%s] 无自定义配装 (自动套用: %s)", className, autoText))
            return false
        end
        local parts = {}
        local slots = {}
        for slot in pairs(classPreset) do
            table.insert(slots, slot)
        end
        table.sort(slots)
        for _, slot in ipairs(slots) do
            local cfg = classPreset[slot]
            if cfg and cfg.weapon then
                local attCount = 0
                for _ in pairs(cfg.atts or {}) do
                    attCount += 1
                end
                table.insert(parts, string.format("S%d:%s(%d配件)", slot, shortNameOf(cfg.weapon), attCount))
            end
        end
        reply(player, string.format("[%s] 自动=%s | %s", usedClass, autoText, table.concat(parts, " | ")))
        return false
    end

    if sub == "auto" then
        local v = rest:lower()
        if v == "on" or v == "true" or v == "1" then
            autoApply[pName] = true
        elseif v == "off" or v == "false" or v == "0" then
            autoApply[pName] = false
        else
            reply(player, "用法: !w auto on | off")
            return false
        end
        savePresets()
        reply(player, "重生自动套用配装: " .. (autoApply[pName] and "on" or "off"))
        return false
    end

    if sub == "apply" then
        local soldier = livingSoldierOf(player)
        if not soldier then
            reply(player, "请先作为步兵部署后再执行 !w apply")
            return false
        end
        applyLoadout(player, soldier, true)
        return false
    end

    if sub == "reset" then
        if rest:lower() == "all" then
            presets[pName] = nil
            savePresets()
            reply(player, "已清空全部兵种的自定义配装（下次重生恢复原版）")
        else
            if presets[pName] then
                presets[pName][className] = nil
            end
            savePresets()
            reply(player, string.format("已清空 [%s] 的自定义配装（下次重生恢复原版）", className))
        end
        return false
    end

    reply(player, "未知子命令 '" .. sub .. "'，输入 !w help 查看用法")
    return false
end

-- Events
Events:Subscribe("Level:Loaded", function()
    catalogReady = false
    tracked = {}
    pendingAutoScan = true
    autoScanDelay = 3.0
end)

Events:Subscribe("Player:Left", function(player)
    if player then
        tracked[player.id] = nil
    end
end)

Events:Subscribe("Player:Chat", function(player, channel, text)
    return handleCommand(player, text)
end)

Events:Subscribe("UpdateManager:Update", function(deltaTime, pass)
    if pass ~= UpdatePass.UpdatePass_PreSim then
        return
    end
    local dt = deltaTime or 0

    if pendingAutoScan then
        autoScanDelay -= dt
        if autoScanDelay <= 0 then
            pendingAutoScan = false
            scanCatalog()
        end
    end

    scanTickTimer -= dt
    if scanTickTimer > 0 then
        return
    end
    scanTickTimer = 0.15

    local ok, players = pcall(function()
        return PlayerManager:GetPlayers()
    end)
    if not ok or not players then
        return
    end

    for _, player in ipairs(players) do
        if player and player.isValid and player.onlineId ~= 0 then
            local pName = tostring(player.name)
            local soldier = livingSoldierOf(player)
            local state = tracked[player.id]
            if not soldier then
                if state then
                    state.soldier = nil
                    state.applied = false
                end
            else
                if not state or state.soldier ~= soldier then
                    state = { soldier = soldier, delay = 0.35, applied = false }
                    tracked[player.id] = state
                elseif not state.applied then
                    state.delay -= 0.15
                    if state.delay <= 0 then
                        state.applied = true
                        if autoApply[pName] ~= false then
                            applyLoadout(player, soldier, false)
                        end
                    end
                end
            end
        end
    end
end)

loadPresets()
logInfo("InfantryLoadout v0.2.0 loaded (chat commands: !w scope / !w help)")
