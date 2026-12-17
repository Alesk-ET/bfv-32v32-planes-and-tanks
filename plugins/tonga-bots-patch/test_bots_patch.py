"""
Post-patch verification & standalone self-test for apply_bots_patch.py.

Modes:
  1. Standalone self-test (no game files required; default when --tank-deploys-lua is omitted):
       python plugins/tonga-bots-patch/test_bots_patch.py
       python plugins/tonga-bots-patch/test_bots_patch.py --self-test
     Uses a minimal synthetic stub containing only the anchor skeletons expected by
     apply_bots_patch.py (no upstream Tonga-Bots source files).

  2. Post-patch installation check (against a patched TankDeploys.lua in your BFV directory):
       python plugins/tonga-bots-patch/test_bots_patch.py \
         --tank-deploys-lua "C:\\Path\\To\\Battlefield V\\plugins\\Tonga-Bots\\Server\\TankDeploys.lua" \
         --expect-planes 32 --expect-tanks 32
"""
import argparse
import pathlib
import re
import sys

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import apply_bots_patch


# Minimal synthetic anchor stubs (not upstream source) for offline self-testing.
SYNTHETIC_TANK_DEPLOYS_STUB = """\
local TANKS_PER_TEAM = 3
local function botPlaneCap(slots, humans)
    return slots
end

local NO_BOT = {
    "ChurchillCrocodile", "Sherman_Calliope" }
local CALL_INS = { "Sturmtiger", "ChurchillCrocodile", "Sherman_Calliope" }
local AA_TANKS_PER_TEAM = 1

function TankDeploys.Reset()
    planeSlotsByTeam = { [1] = 0, [2] = 0 }
    levelStart = Clock.now
end

local function botVehicles(team, isBot, kind)
    local count = 0
    for _, v in ipairs(Vehicles.List()) do
        local mine = kind == "plane" and isPlane(v.type) or (kind ~= "plane" and (v.armour or isHalftrack(v.type)))
    end
    return count
end

local function planesOpenFor(team, isBot)
    return false
end

local function rescan(deltaTime)
end

local function allowed(name)
    return true
end

function TankDeploys.Wanted(team, isBot)
    return #spawners > 0 and (pauseUntil[team] or 0) < Clock.now
        and (botTanks(team, isBot) < TANKS_PER_TEAM or planesOpenFor(team, isBot))
end

function TankDeploys.Begin(bot)
    return false
end

local function collect(team, kind, playerId)
    local options = {}
    local skipped = {} -- (why each spawner is out, for the no-option line)
    for _, spawner in ipairs(spawners) do
        if spawner.isValid then
            local asSpawn = SpawnEntity(spawner)
            local isRefused = (refused[key] or 0) >= Clock.now
            if not isRefused and not planeLost and not reservedOther and not alreadyClaimed
                and spawner.canGiveVehicle and not isDisabled and not isWalled and kind ~= "plane" then
                isOccupied = false
            end
            if not isRefused and not planeLost and not reservedOther and not alreadyClaimed
                and spawner.canGiveVehicle and not isOccupied and not isDisabled and not isWalled then
                table.insert(options, spawner)
            else
                table.insert(skipped, tostring(spawner.uniqueId) .. " " .. (isRefused and "refused" or "other"))
            end
        end
    end
    return options, skipped
end

local function start(bot, kind, options, skipped)
    pauseUntil[team] = Clock.now + 5
    Stats.Add("tankDeploysRefused")
    Log.Limited("tank refused", string.format("tank deploys: no spawner took team %d's selection - paused 5 s: %s", team,
        table.concat(turnedAwayWhy, "; ")))
    return false
end

local function continue(bot)
    if timedOut then
        pauseUntil[player.teamId] = Clock.now + 20
        finish(bot)
        return
    end
    local result, unlocks = player:SpawnInVehicle(deploy.spawner, deploy.bundle, planeWeapons(deploy.bundle))
    if not vehicle then
        finish(bot)
        Stats.Add("tankDeploysFailed")
        pauseUntil[player.teamId] = Clock.now + 20
    end
end

function TankDeploys.Forget(bot)
    if bot.tankDeploy then
        finish(bot)
    end
end
"""

SYNTHETIC_BOT_SPAWNER_STUB = """\
local function pickWeapon(slot, options)
        if #options > 0 then
            local pick = options[math.random(#options)]
            return pick
        end
end
"""


def extract_lua_func(text: str, sig: str, py_name: str, env: dict):
    start = text.index(sig)
    depth = 0
    body = []
    for i, line in enumerate(text[start:].splitlines()):
        stripped = line.strip()
        if i == 0:
            depth = 1
            continue
        if stripped.startswith(("if ", "for ", "while ", "function ")):
            depth += 1
        if stripped == "end":
            depth -= 1
            if depth == 0:
                break
            continue
        if stripped.startswith("--"):
            continue
        py_line = line.replace(" then", ":")
        py_line = re.sub(r"\blocal\s+", "", py_line)
        py_line = re.sub(r"(\w+)\s*~=\s*nil\s+and\s+(\w+)\s+or\s+(\w+)", r"\2 if \1 is not None else \3", py_line)
        body.append(py_line)
    args = sig[sig.index("(") + 1 : sig.index(")")]
    ns = dict(env)
    exec(f"def {py_name}({args}):\n" + "\n".join(body), ns)
    return ns[py_name]


def verify_tank_deploys_text(text: str, label: str, expect_planes: int = 32, expect_tanks: int = 32):
    mp = int(re.search(r"local\s+MAX_PLANES_PER_TEAM\s*=\s*(\d+)", text).group(1))
    mt = int(re.search(r"local\s+MAX_TANKS_PER_TEAM\s*=\s*(\d+)", text).group(1))
    assert mp == expect_planes and mt == expect_tanks, f"Expected {expect_planes}/{expect_tanks}, got {mp}/{mt}"
    assert "mp_arcticfjell" in text and "mp_hannut" in text and "mp_hannut_us" in text
    assert "isPureCallInSpawner" in text
    assert "spawnerBundlesCache" in text and "getCachedBundles" in text
    for bad_veh in ("Halftrack_Hanomag_AT", "Halftrack_M3_AT", "ChurchillAVRE", "StaghoundMG"):
        assert f'"{bad_veh}"' in text, f"Missing {bad_veh} in NO_BOT"
    assert "Guard against sector/flag transitions" in text, "Missing pre-SpawnInVehicle sector/team guard"

    plane_cap = extract_lua_func(
        text, "local function botPlaneCap(slots, humans, limit)", "bot_plane_cap", {"MAX_PLANES_PER_TEAM": mp}
    )
    tank_cap = extract_lua_func(
        text, "local function botTankCap(slots, humans, limit)", "bot_tank_cap", {"MAX_TANKS_PER_TEAM": mt}
    )

    assert plane_cap(33, 1, mp) == max(0, mp - 1)
    assert plane_cap(33, 0, mp) == mp
    assert plane_cap(2, 1, 0) == 0
    assert plane_cap(0, 0, mp) == 0
    assert plane_cap(3, 1, None) == 2
    assert plane_cap(3, 0, None) == 3
    assert 'priority = "random"' in text

    assert tank_cap(34, 1, mt) == max(0, mt - 1)
    assert tank_cap(34, 0, mt) == mt
    assert tank_cap(6, 1, 0) == 0
    assert tank_cap(0, 0, mt) == 0
    assert tank_cap(6, 2, 3) == 1

    print(
        f"OK {label}: max_planes={mp}, max_tanks={mt}, "
        f"Fjell T1/T2={plane_cap(33, 1, mp)}/{plane_cap(33, 0, mp)}, "
        f"Panzerstorm T1/T2={tank_cap(34, 1, mt)}/{tank_cap(34, 0, mt)}"
    )


def verify_tank_deploys(path: pathlib.Path, expect_planes: int = 32, expect_tanks: int = 32):
    verify_tank_deploys_text(path.read_text(encoding="utf-8"), path.name, expect_planes, expect_tanks)


def run_self_test():
    # 1. Default 32v32 patch
    patched_32 = apply_bots_patch.patch_tank_deploys(SYNTHETIC_TANK_DEPLOYS_STUB, 32, 32, ban_aa_tanks=True)
    assert "local AA_TANKS_PER_TEAM = 0" in patched_32
    verify_tank_deploys_text(patched_32, "self-test(32/32)", expect_planes=32, expect_tanks=32)

    # 2. Custom mid-range CPU profile (e.g. 24 planes / 16 tanks, keep AA tanks)
    patched_16 = apply_bots_patch.patch_tank_deploys(SYNTHETIC_TANK_DEPLOYS_STUB, 24, 16, ban_aa_tanks=False)
    assert "local AA_TANKS_PER_TEAM = 1" in patched_16
    verify_tank_deploys_text(patched_16, "self-test(24/16)", expect_planes=24, expect_tanks=16)

    # 3. BotSpawner anti-air launcher filter + idempotency
    bs_once = apply_bots_patch.patch_bot_spawner(SYNTHETIC_BOT_SPAWNER_STUB)
    assert "Flieger" in bs_once and "AntiAir" in bs_once
    bs_twice = apply_bots_patch.patch_bot_spawner(bs_once)
    assert bs_twice == bs_once
    print("OK self-test(BotSpawner): anti-air launcher filter applied and idempotent")

    # 4. Vehicles.lua & Config.lua perf patch self-tests
    vh_stub = "    if trailTimer <= 0 then\n        trailTimer = 2.0\n    end\n"
    vh_patched = apply_bots_patch.patch_vehicles_perf(vh_stub)
    assert "#list >= 25 and 3.5 or 2.0" in vh_patched
    cf_stub = "    BotWorkBudgetMs = 300,\n    CalmBotsHalfRate = false,\n"
    cf_patched = apply_bots_patch.patch_config_perf(cf_stub, work_budget_ms=120, calm_half_rate=True)
    assert "BotWorkBudgetMs = 120," in cf_patched and "CalmBotsHalfRate = true," in cf_patched
    print("OK self-test(Perf): Vehicles adaptive timer & Config budget/calm-rate patches verified")


def main():
    ap = argparse.ArgumentParser(
        description="Post-patch verification & standalone self-test for Tonga-Bots 32v32 patch."
    )
    ap.add_argument(
        "--tank-deploys-lua",
        type=pathlib.Path,
        default=None,
        help="Path to a patched TankDeploys.lua for post-install verification. Omit to run standalone --self-test.",
    )
    ap.add_argument("--self-test", action="store_true", help="Run standalone self-test using minimal synthetic stubs.")
    ap.add_argument("--expect-planes", type=int, default=32)
    ap.add_argument("--expect-tanks", type=int, default=32)
    args = ap.parse_args()

    if args.self_test or args.tank_deploys_lua is None:
        run_self_test()
    if args.tank_deploys_lua is not None:
        verify_tank_deploys(args.tank_deploys_lua, args.expect_planes, args.expect_tanks)


if __name__ == "__main__":
    main()
