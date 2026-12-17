# 给上游与社区项目的 Bug 报告及优化建议

在开发与实测本项目期间，我们通过反汇编、进程内存分析与 64 人满载具压力测试，定位了若干对上游项目极具价值的 Bug 根因与优化点。这里单独整理，欢迎直接用于向各上游仓库提交 Issue 或 PR。

---

## 一、致 TONGA（`TongaLauncher.exe`）

### [Bug / 严重] 窗口最小化导致 Frosty 模式注入完全失效且单核 CPU 空转 100%

- **影响版本**：`TongaLauncher.exe`（beta 1.0.0）
- **复现步骤**：
  1. 管理员启动 `TongaLauncher.exe` → 点 `START TONGA`，进入 Frosty 等待页。
  2. 将 Tonga 窗口最小化到任务栏（或由自动化脚本调用 `ShowWindow(hwnd, SW_MINIMIZE)`）。
  3. 通过 Frosty Mod Manager 点 Launch 启动 `bfv.exe`。
- **实测现象**：
  1. `Tonga.dll` 完全没有被注入，`bfv.exe` 走原生平台签名校验（`0x1420933c0` / `0x142093640`），弹出 `Please launch the game from your distribution platform` 并随后以 `0xBEEFCAFE` 心跳崩溃。
  2. 最小化期间 `TongaLauncher.exe` 持续吃满一整颗 CPU 核心。
- **逆向根因证据**：
  - Frosty 模式下轮询 `bfv.exe` / `Extension.Twinkle.Codec.dll` 并拉起注入线程（`0x1401e2ed0` → `0x1401e35e7` → `0x1401ed860`）的逻辑直接写在 UI 主渲染帧函数 `0x1401fa560` 内部。
  - 而 `0x1401fa560` 函数头部（`0x1401fa593..0x1401fa5a4`）调用了 `FindWindowW` + `IsIconic(hwnd)`：**只要窗口处于最小化状态就直接 `ret` 返回**——既跳过了注入扫描逻辑，又跳过了 DirectX Present / VSync 节流，导致主循环空转烧满单核。
- **修复建议**：
  1. 将 Frosty 模式的进程探测与 `Tonga.dll` 注入轮询从 UI 渲染循环抽离到独立的后台 `std::thread`（固定 50–100 ms 间隔轮询），确保窗口最小化或托盘化时仍能稳定注入。
  2. 在主渲染循环检测到 `IsIconic(hwnd)` 跳过绘制时，至少 `Sleep(16)`（或 `WaitMessage()`），避免空转吃满 CPU。

### [体验增强] 权限不匹配提示
- 当目标 `bfv.exe` 以管理员权限运行而 `TongaLauncher.exe` 为普通权限时，`OpenProcess` 会返回 `ERROR_ACCESS_DENIED`。建议在 UI 与日志中明确提示用户「游戏进程权限高于启动器，请以管理员身份运行 TongaLauncher」。

---

## 二、致 `MarneBF/Tonga-Bots`

### 1. [兼容性修复] 兼容在常规坦克点混装小队支援车的第三方 MOD（如 Universal Vehicles）
- **现状问题**：`Server/TankDeploys.lua` 目前只要检测到某出生点 `GetVehicleBundles()` 里包含 `Sturmtiger` / `ChurchillCrocodile` / `Sherman_Calliope` 中的任意一个，就会**整点跳过**。但社区流行的通用载具类 MOD 会把这些车塞进普通坦克出生点，导致整张图所有人机一辆坦克都不出。
- **建议改动**：区分「纯小队呼叫出生点」与「混装常规出生点」——仅当出生点包含 `CALL_INS` **且不包含任何常规 `/vehicle_tank_` 或 `/vehicle_airplane_`** 时才整点跳过；单车过滤继续由 `allowed(name)` 结合大小写不敏感的 `NO_BOT` 完成。

### 2. [功能增强] 将人机飞机/坦克上限暴露到 `Shared/Config.lua` 并支持分队精确统计
- **分队统计**：当前 `rescan()` 统计 `planeSlotsByTeam` 时未按 `SpawnEntity(spawner).team` 过滤，导致双队基地出生点被混在一起计数。建议按 `asSpawn.team` 精确分队，并同时暴露 `tankSlotsByTeam`。
- **可配置化**：在 `Shared/Config.lua` 增加 `MaxBotTanks`、`MaxBotPlanes`（支持 `"auto"` 或具体数值，方便玩家在 32v32 魔改图上按自己 CPU 性能设为 16/20/32，同时不破坏原版默认行为）以及 `!bots set` 热修改支持。
- **高并发载具部署优化**：当大量人机同时重生抢载具时，单次超时/拒绝就触发全队 20 秒 `pauseUntil` 会严重拖慢补位；建议改为仅在连续失败时退避，或对大载具上限场景采用短暂停（2 s）+ 短排队重试（`VEHICLE_QUEUE_MAX_WAITS`）。

### 3. [性能优化建议] 高密度 32v32 空战 / 坦克战时的服务端 CPU 减负
在 6 核 12 线程 CPU 上实测 63 架飞机与 ~50 辆坦克高密度同屏时，除游戏引擎自身 Havok 物理开销外，Lua AI 层存在若干已实测见效的优化点（其中空战与缓存类优化已在本仓库 `apply_bots_patch.py --perf-opt` 中验证）：
- **`Movement/Flying.lua` 63 机高空射线与 BFM 减负**：
  - 按载具 `uniqueId` 缓存 `gunLine(vehicle)`，避免每帧重复遍历武器组件。
  - 飞行高度安全（如 AGL > 140 m 且非拉起/俯冲态）时对地形 `Raycast` 做分帧与短时缓存，在 63 架飞机同屏时可削减 ~75–80% 的 Havok 射线查询，同时在低空/俯冲/拉起时保持全实时检测。
  - 将 `airInReach` / `findAirThreat` 复用已算出的飞机高度，并把 7 候选 BFM 轨迹前向 rollout 选择降至 ~7 Hz（同时保持机炮瞄准与 3D 飞控维持 30 Hz）。
- **`TankDeploys.lua` 缓存 `spawner:GetVehicleBundles(team)`**：同一局内出生点提供的载具清单不变，按 `uniqueId:team` 缓存可消除高频跨边界表构造。
- **`Vehicles.lua` 残骸与扫描开销**：`MAX_WRECKS = 32` 与每 0.25 s 刷新全部载具列表在 64 辆坦克混战时会高频触发 `NavMesh:MarkObstacle`；实测在活跃载具 `>= 25` 时将非关键轨迹/残骸轮询间隔从 `2.0 s` 放宽至 `3.5 s` 可降低尖峰，进一步还可考虑合并近邻残骸标记。
- **`Driving.lua` 集群寻路限流**：当 30+ 辆坦克同时从基地出发容易互相挤碰并高频触发脱困/倒车重寻路，建议对同一帧内触发的车辆 NavMesh 寻路请求做分帧配额（per-tick cap），并让 `CalmBotsHalfRate` 在高载具密度时优先降低后排非交战坦克的思考频率。

---

## 三、致通用载具 MOD（Universal Vehicles）与 Frosty MOD 生态

1. **轻量人机兼容思路**：此前通用载具 V1.1.5 附带的独立兼容工具绑定了较早版本的 `Tonga-Bots`（`980b6c3`），导致玩家不敢更新新版 `Tonga-Bots`。采用本项目的 `isPureCallInSpawner` 局部规则即可无痛兼容最新版 `Tonga-Bots`，无需回退人机版本。
2. **BFV 离线地图改包开发者注意事项**：
   - Frosty 在 `ModData` 中使用符号链接映射未修改的 `cas_01.cas`，任何外部工具必须检测 `is_symlink()`，避免意外破坏原版 `Data\`。
   - BFV 运行期强依赖 `initialexperience\cas_XX.cas`（Manifest）与 `layout.toc` 同步更新，且 `cas.cat` 偏移 `572` 的条目数错误会触发 `0xDEADDEAD`。本仓库的 `patcher/bfv_32v32_patcher.py` 可作为纯 Python 动态解析 Manifest 与构造 EBX v2 的开源参考实现。
3. **[严重崩溃 Bug 报告] Universal Vehicles 在太平洋 4 张地图遗漏 Pakwagen 网络注册表条目**：
   - **受影响地图**：`mp_iwojima`、`mp_tropicislands`、`mp_wakeisland`、`mp_jungle`。
   - **缺失资产（3 个）**：
     - `gameplay/vehicles/common/unlocks/reinforcements/veh_hanomag_at_customization_asset`（`fg=8e18d69b7d88314080524c9d5bdcfb26`, `ig=b7c22581d2e3974c8ecf4f5ea82b9ad2`）
     - `gameplay/vehicles/common/unlocks/reinforcements/u_veh_halftrack_pakwagen`（`fg=878db81b17e9e24f858e2fbddfc6de03`, `ig=ec29eb6bbfe78543b599eb462b087649`）
     - `gameplay/vehicles/common/unlocks/ger/u_veh_halftrack_pakwagen_pa_pak40`（`fg=5e6e2c59aa161a46bfd2fedf7541fa26`, `ig=8b327b92d0f4c746a53f98a4de770e89`）
   - **机制说明**：由于寒霜引擎 `SvPlayer_SB0_bit5_writeUnlocks`（`0x1418584a0`）在过滤未注册 `UnlockAssetBase` 后仍按未过滤长度 `N` 写出比特流，只要任意真人或人机在这 4 张图生成 `Vehicle_Halftrack_Hanomag_AT`，就会向 Ghost 流注入 `0 + 0xDEADBEEF`，稳定引发越界闪退（`RDI=0x3dde, factoryId=0x16`）或静默踢回主菜单。
   - **建议修复**：将上述 3 个资产补充注册进 4 张太平洋地图的 `mp_*_networkregistry_win32`（详见本仓库 `patcher/bfv_pacific_netreg_patcher.py`），并同时在 `vehicles_tank_class_pacific` 中为 `ChurchillAVRE` / `StaghoundMG` 补全 `TeamEntityData` 定制资产或移出常规池。
