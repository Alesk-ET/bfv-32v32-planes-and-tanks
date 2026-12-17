# 常见问题与实战排错指南

---

## 1. 必现报错：`Please launch the game from your distribution platform`

如果你通过 Frosty Launch 启动游戏时，弹出小窗 `Frostbite` 并提示：
> `Please launch the game from your distribution platform. If the issue persists, please repair your game and try again.`
（随后约 1–2 分钟进程以 `0xBEEFCAFE` 心跳异常退出），请按以下顺序检查：

### 原因 A（最隐蔽、最常见）：`TongaLauncher.exe` 窗口被最小化了！
- **实锤根因**：逆向 `TongaLauncher.exe`（beta 1.0.0）发现，Frosty 模式下扫描 `bfv.exe` 并注入 `Tonga.dll` 的代码写在 UI 主帧函数 `0x1401fa560` 中；该函数开头检查 `IsIconic(hwnd)`，**只要窗口处于最小化状态就直接 `ret` 跳过整帧**！
- **后果**：`Tonga.dll` 完全不会注入，游戏走原生 `bfv.exe` 签名校验（要求父进程证书部门为 `EA SPEAR AntiCheat Engineering`，而绕过反作弊后父进程是 `EASteamLauncher.exe`，部门为 `EAC`，必然弹窗失败）；同时跳过 VSync 后主循环空转，吃满一整颗 CPU 核心。
- **解决**：**启动前及整局游戏期间，严禁最小化 `TongaLauncher.exe`！** 可以把它拖到屏幕角落或让游戏窗口直接盖住，只要不点最小化「—」即可。

### 原因 B：权限不匹配（Steam/游戏是管理员，Tonga 是普通权限）
- 如果 Steam 或游戏以管理员权限运行，普通权限的 `TongaLauncher.exe` 无法打开高权限 `bfv.exe` 句柄完成 DLL 注入。
- **解决**：右键以**管理员身份运行** `TongaLauncher.exe`。

### 原因 C：误点了 `HOST SERVER` 或直接点 `START GAME`
- 使用 Frosty MOD 链路时，在 Tonga 中应点击 `START TONGA`，停留在 `TO PLAY WITH MODS, LAUNCH BATTLEFIELD V THROUGH THE FROSTY TOOLSUITE` 界面，然后**由 Frosty 点 Launch**（Steam 弹出自定义参数确认 `-dataPath "ModData/TONGA"` 时点蓝色「继续」）。进主菜单后再切回 Tonga 点 `HOST A GAME` → `START MAP`。

---

## 2. 进主菜单前无报错闪退（转储出现 `0xDEADDEAD`）

- **原因**：某个安装包的 `cas.cat` 头部偏移 `572` 处的条目数与文件实际长度不符（`596 + count * 36 != filesize`），`bfv.exe` 在 `0x1405e2d08` 主动触发 `0xDEADDEAD` 退出。
- **解决**：运行 `bfv_32v32_patcher.py --verify` 校验全部 `cas.cat`、`Manifest` 与 `layout.toc`；如受损可 `--restore` 或在 Frosty 中重新生成 `ModData` 后再 `--apply`。

---

## 3. 装了「通用载具 MOD」后，战车风暴人机一辆坦克都不开

- **原因**：通用载具 `03_Support_Repair_Respawn` 往普通坦克出生点里加入了突击虎（`Sturmtiger`）、丘吉尔鳄鱼（`ChurchillCrocodile`）、管风琴（`Sherman_Calliope`）等小队支援车；原版 `Tonga-Bots` 的 `TankDeploys.lua` 只要检测到出生点包含这些词就会**跳过整个出生点**。
- **解决**：使用本项目的 `plugins/tonga-bots-patch/apply_bots_patch.py`，已改为仅跳过「纯小队呼叫点（无任何常规坦克/飞机）」，常规坦克点正常放行，同时保留对固定炮塔/支援车的单车过滤。

---

## 4. 战车风暴加载几十辆坦克后帧率低、明显卡顿

- **现象原因**：同屏 50–64 辆地面坦克同时进行 Havok 履带地形物理碰撞、炮塔射线、AI 地面寻路与残骸避障，对 CPU 和内存带宽的压力远高于 64 架空中飞机（实测在 6 核 12 线程 CPU + 16 GB 内存环境下，61 架飞机流畅，但 50+ 辆坦克会明显卡顿）。
- **推荐调优方案**（按见效从大到小）：
  1. **降低每队坦克并发上限**（最直接有效，**无需改动地图补丁**）：
     ```powershell
     python plugins/tonga-bots-patch/apply_bots_patch.py `
       --bots-dir "<BFV>\plugins\Tonga-Bots" `
       --max-tanks 16 --apply
     ```
     推荐中端配置从 `16`（16v16 = 32 辆坦克）或 `20`（20v20 = 40 辆坦克）起步，既能体验宏大装甲集群又保持流畅。
  2. **按需减少总人数**：进局后在聊天框发 `!bots set amount 40`（或修改 `Tonga-Bots\Shared\Config.lua` 中的 `AutoBotCount`）。
  3. **降低人机 AI CPU 预算**：在 `Tonga-Bots\Shared\Config.lua` 中适当调小 `BotWorkBudgetMs`（默认 `300`，可尝试 `150`–`200`）并将 `CalmBotsHalfRate` 设为 `true`。
  4. **游戏画面设置**：降低「网格品质」「地形品质」「后期处理」与「阴影」，减轻 CPU Draw Call 与物理粒子负担。

---

## 5. 63 架飞机满编或边玩边录屏/直播时卡顿、掉帧怎么调优？

1. **启用内置 32v32 AI 性能优化补丁**（`apply_bots_patch.py` 默认已开启 `--perf-opt --work-budget 120`）：
   - 对 `Movement/Flying.lua` 做高空地形射线分帧缓存（低空 <140 m / 俯冲 / 拉起保持实时安全检测，高空削减约 75–80% Havok Raycast 负载）与 BFM 7 候选轨迹 7 Hz 节流（保持 30 Hz 机炮瞄准与飞控），并将 `BanAA` 升级为 3 Hz 缓存扫描。
   - 进局后可在聊天框发 `!bots perf` 查看实时 AI 耗时（健康值通常 `< 3 ms/tick`）。
2. **开局/开播前运行体检脚本**：
   ```powershell
   powershell -ExecutionPolicy Bypass -File tools/pre_launch_check.ps1
   ```
   - 16 GB 内存环境下建议开局前保留 **10 GB+ 可用物理内存**，避免触发硬盘换页大卡顿。
   - 若 `TongaLauncher.exe` 被误最小化，脚本会自动将其还原，立刻消除单核 100% 空转。
3. **可选 `user.cfg`（放在 `<BFV>\user.cfg`）**：边玩边录屏/直播时适当锁帧（如 `GameTime.MaxVariableFps 90`）并预留 1–2 个 CPU 线程（`Thread.MinFreeProcessorCount 2`），配合游戏设置开启 `FutureFrameRendering`、调低阴影品质，可显著提升帧时间稳定性。

---

## 6. 开局第一分钟为什么人机都在走路，没有立刻满编上载具？

- 这是战地五引擎的固有行为：`ServerBFSoldierSpawnEntity` 会固定拒绝人机**进入关卡后的第一条命**直接部署进载具（返回 `result 2`）。
- `Tonga-Bots` 因此保留了 `bot.spawnedOnLevel` 机制：人机第一条命先以步兵出生，阵亡一次后的每一次重生都会优先直接刷入飞机或坦克（菲耶尔约 1–2 分钟铺满 60+ 架飞机；战车风暴约 2–4 分钟大规模成群）。

---

## 7. 装了「通用载具 MOD」后，在硫磺岛等太平洋地图打到一半突然黑屏回主菜单或卡死闪退

- **典型特征**：只在太平洋 4 张地图（`MP_IwoJima`、`MP_TropicIslands`、`MP_WakeIsland`、`MP_Jungle`）出现；开局 4–40 分钟内随机触发，可能表现为突然黑屏回到主菜单，或画面定格 1 秒后直接闪退（崩溃转储中寄存器恒定为 `RDI = R12 = R14 = 0x3dde`，`R8 = 0x2c` / `factoryId = 0x16`）。
- **实锤根因**：
  - 全游戏 44 辆载具中，唯独 `Vehicle_Halftrack_Hanomag_AT`（德军 Pakwagen）的 3 个定制/解锁资产（`veh_hanomag_at_customization_asset`、`u_veh_halftrack_pakwagen`、`u_veh_halftrack_pakwagen_pa_pak40`）**不在**载具自身 BlueprintBundle 的 `NetworkRegistryAsset` 中，原版仅把它们注册在 18 张欧洲/北非地图的 `mp_*_networkregistry_win32` 里。
  - `01_Universal_Vehicles_V1.1` 把 Pakwagen 放进了太平洋 4 张地图的坦克出生点，却未把这 3 个 GUID 写入 4 张太平洋地图的 `mp_*_networkregistry_win32`。
  - 任何真人或人机在太平洋地图开出 Pakwagen 时，引擎 `SvPlayer_SB0_bit5_writeUnlocks`（`0x1418584a0`）会把未注册的 2 个解锁项过滤掉（`M = N - 2`），但循环写比特流时却仍按未过滤计数 `N` 越界写出，导致 `0 + 0xDEADBEEF` 污染紧随其后的 Ghost 帧头，直接引发越界崩溃或断线。
- **双层解决方案**：
  1. **底层数据根治（真人+人机全面免疫）**：运行 `patcher/bfv_pacific_netreg_patcher.py --game-dir "<BFV>" --frosty-dir "<Frosty>" --apply`，自动将缺失的 3 个 Pakwagen 资产补注册到 4 张太平洋地图的 `NetworkRegistryAsset` 中。
  2. **人机补丁加固**：重新运行最新版 `plugins/tonga-bots-patch/apply_bots_patch.py --bots-dir "<BFV>\plugins\Tonga-Bots" --apply`，自动排除 `Halftrack_Hanomag_AT`、`Halftrack_M3_AT`、`ChurchillAVRE`、`StaghoundMG` 并增加突破模式切区重生保护。
