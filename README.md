# BFV 32v32 Planes & Tanks — 战地五离线 32v32 纯空战 & 纯坦克战补丁套件

面向《战地风云 5》（Battlefield V）离线/局域网 **TONGA + Tonga-Bots** 生态的开源补丁与工具集，突破地图原版载具槽位与人机上限限制，实现：

- **菲耶尔 652 征服（Fjell 652 Conquest）— 32v32 纯空战**：每方基地 **35** + C 点 1 = **36 个空中出生点**，解除 `TotalCountSimultaneouslyOfType = 6` 封顶至 `36`，**移除原版「全占 5 点封禁基地飞机」逻辑**，即使 32v32 满编（31 AI + 1 真人）也始终保留 3–4 个热备槽位让玩家阵亡零等待秒部署；搭配 3 Hz 缓存版 `BanAA` 服务端插件禁用防空与 63 机高空射线/BFM 性能优化补丁。
- **战车风暴征服（Panzerstorm UK/GER & US/GER Conquest）— 32v32 纯坦克战**：每方基地 32 + 据点 2 = **34 个坦克出生点**，全部 52 个新增地面出生点均经游戏内 Frostbite `RaycastManager` 实测校准地面高程、避开建筑/工事/补给站且严格位于基地战斗区域内，实测可稳定刷出几十辆同屏坦克混战。
- **载具武器无限弹药与零冷却补丁（`bfv_vehicle_ammo_patcher.py`）**：面向全图载具主炮/机枪/机炮/航弹/火箭的可逆 EBX v2 原地补丁，实现无限弹夹、零过热与极速补给，同时**完整保留全部载具功能性装备冷却**（烟雾弹、快速维修、增压器、重生信标等）并兼顾 `Tonga-Bots` 轰炸机 AI 识别与开火节奏。
- **太平洋 4 图网络注册表防闪退补丁（`bfv_pacific_netreg_patcher.py`）**：根治搭配 Universal Vehicles MOD 游玩硫磺岛 / 太平洋风暴 / 威克岛 / 所罗门群岛时因 `Vehicle_Halftrack_Hanomag_AT`（Pakwagen）缺失 3 个 `NetworkRegistryAsset` 条目引发的中途黑屏断线或卡死闪退（`0xDEADBEEF` BitStream 错位）。
- **离线步兵自定义武器与真倍镜插件（`InfantryLoadout`）**：局内通过 `!w` 聊天指令热切换主/副武器、装备、手雷以及 **69 把主武器的 240 个真实倍镜 `UnlockAsset`**（1x/1.25x/2x/3x/6x/防空镜/机瞄），按玩家×兵种持久化保存并在重生时自动套用。

> **免责声明**：本项目仅用于 **离线 / 本地 TONGA 私人对局与技术研究**，不包含任何 EA/DICE 游戏原文件、Frosty、TONGA 或第三方 MOD 的二进制文件。**严禁**将任何修改用于 EA 官方联机服务器。

---

## 目录结构

```text
bfv-32v32-planes-and-tanks/
├── patcher/
│   ├── bfv_32v32_patcher.py             # 统一动态 Manifest/EBX 补丁器（支持菲耶尔 & 战车风暴英德/美德）
│   ├── bfv_vehicle_ammo_patcher.py      # 载具武器无限弹药/零过热/零装填可逆补丁（严格保留载具装备冷却）
│   ├── bfv_pacific_netreg_patcher.py    # 太平洋 4 图 NetworkRegistry 防闪退补丁（修复 Pakwagen 缺失注册）
│   └── panzerstorm_calibrated_pads.json # 引擎 Raycast 实测校准的 52 个战车风暴地面坐标
├── plugins/
│   ├── BanAA/                           # 独立禁防空服务端插件（3 Hz 缓存版：清除防空筒弹药 + 踢出防空载具）
│   ├── InfantryLoadout/                 # 独立离线步兵自定义武器 & 配件/专长切换服务端插件（!w 指令）
│   └── tonga-bots-patch/
│       ├── apply_bots_patch.py          # 面向 MarneBF/Tonga-Bots 的可逆补丁安装器（含 32v32 性能优化，已测 ece6e02）
│       └── test_bots_patch.py           # 补丁独立自检（--self-test）与安装后校验脚本
├── tools/
│   ├── extract_tonga_catalog.py         # 从 TongaLauncher.exe 提取地图/模式行号的工具
│   └── pre_launch_check.ps1             # 开局/开播前一键体检脚本（内存/Tonga 最小化自动还原/性能配置检查）
└── docs/
    ├── architecture.md                  # Frostbite EBX v2 / Manifest 双索引原理与「如何扩展到其他地图」
    ├── troubleshooting.md               # 启动排错指南（含 Tonga 最小化失效根因、高权限注入与卡顿调优）
    └── upstream-improvements.md         # 单独整理：给 TONGA / Tonga-Bots / 载具 MOD 等上游项目的优化建议
```

---

## 前置依赖

1. 正版 PC 端 **Battlefield V** 与 **Python 3.10+**（纯标准库，无需 `pip install` 任何第三方包）。
2. **TONGA**（`TongaLauncher.exe` + `Tonga.dll`）与 **Frosty Mod Manager**（需要用到其自带的 `ThirdParty\libzstd.1.3.4.dll`）。
3. **MarneBF/Tonga-Bots** 服务端人机插件（已安装在 `<BFV>\plugins\Tonga-Bots`）。
   - 补丁脚本已在上游提交 **`ece6e02`**（完整哈希 `ece6e02ff8c7a2faa332a97dc561de3604e2d0b4`，`plugin.json` v0.1.0）上实测通过。因补丁锚点匹配上游 Lua 原文，若上游版本变动导致锚点不匹配，请核对提交号。
4. 在 Frosty Mod Manager 中至少执行过一次 Launch，已生成 `<BFV>\ModData\<Pack>\Data` 目录（默认 Pack 名为 `TONGA`；无论是否安装通用载具等其他 Frosty MOD 均可兼容）。

---

## 快速上手（三步）

### 第 1 步：应用地图 32v32 补丁（支持一键校验与还原）

先完全退出游戏与 Frosty，再执行：

```powershell
python patcher/bfv_32v32_patcher.py `
  --game-dir "C:\Path\To\Battlefield V" `
  --mod-pack TONGA `
  --frosty-dir "C:\Path\To\FrostyModManager" `
  --map all `
  --apply
```

- `--map` 可选 `fjell`、`panzerstorm`、`panzerstorm-us` 或 `all`。
- 脚本会在 `ModData\<Pack>\_32v32_backups\` 下按安装包保存洁净 `cas.cat` 基准，并为每张地图分配独占的新 `cas_XX.cas`（不修改任何原有 CAS），每次 `--apply` / `--restore` 自动按当前激活地图重新合并 `cas.cat` 并执行完整的 SHA1 / EBX / NetworkRegistry / Manifest 校验。即使后续扩展到同一安装包内的多张地图，单独重打或还原某一张也不会误伤其他图。
- 如需单独还原某张图（不影响其他图）：
  ```powershell
  python patcher/bfv_32v32_patcher.py --game-dir "C:\Path\To\Battlefield V" --map panzerstorm --restore
  ```
- **注意**：每次在 Frosty 中增删 MOD 导致 `ModData` 重建后，重新运行一次 `--apply` 即可（无需手工删备份，若重建了新 `ModData` 请先删掉旧的 `_32v32_backups` 再重新 `--apply`）。

#### （可选）应用载具无限弹药补丁 & 太平洋 4 图防闪退补丁

以下两个补丁与 `bfv_32v32_patcher.py` 均为**零 bundle 重叠、独立专用 CAS、随时可 `--verify` / `--restore` 互不干扰**：

```powershell
# 1. 载具武器无限弹夹 / 零冷却 / 零过热（自动排除烟雾/快修等载具装备）
python patcher/bfv_vehicle_ammo_patcher.py `
  --game-dir "C:\Path\To\Battlefield V" `
  --mod-pack TONGA `
  --frosty-dir "C:\Path\To\FrostyModManager" `
  --apply

# 2. 太平洋 4 图（硫磺岛/太平洋风暴/威克岛/所罗门）Pakwagen 网络注册表防闪退修复
python patcher/bfv_pacific_netreg_patcher.py `
  --game-dir "C:\Path\To\Battlefield V" `
  --mod-pack TONGA `
  --frosty-dir "C:\Path\To\FrostyModManager" `
  --apply
```

- 两者均支持 `--dry-run`（预检改动）、`--verify`（校验完整性）与 `--restore`（洁净还原），也支持通过环境变量 `BFV_GAME_DIR` / `FROSTY_DIR` 省略路径参数。

### 第 2 步：安装人机补丁与可选禁防空插件

1. **给 `Tonga-Bots` 打上分图 32v32 补丁与 63 机性能优化**（自动保存 `.pre32v32.bak` 备份，随时 `--restore` 还原）：

   ```powershell
   python plugins/tonga-bots-patch/apply_bots_patch.py `
     --bots-dir "C:\Path\To\Battlefield V\plugins\Tonga-Bots" `
     --max-planes 32 `
     --max-tanks 32 `
     --ban-aa-launchers `
     --apply
   ```

   - 默认开启 `--perf-opt` 与 `--work-budget 120`：自动对 `Movement/Flying.lua`（缓存 `gunLine()`、高空地形射线分帧缓存、BFM 7 候选轨迹 7 Hz 决策 + 30 Hz 瞄准飞控）、`Vehicles.lua`（≥25 载具自适应延长非关键轮询）、`TankDeploys.lua`（按局缓存 `GetVehicleBundles`）及 `Shared/Config.lua`（`BotWorkBudgetMs = 120`、`CalmBotsHalfRate = true`）打上性能优化补丁；如需跳过可加 `--no-perf-opt`。
   > **中低配电脑流畅度提示**：同屏 64 辆地面坦克对 CPU 物理碰撞与 AI 寻路的压力远大于 64 架飞机。如果你在战车风暴感到明显掉帧/卡顿，把 `--max-tanks` 改为 `16` 或 `20`（例如 `--max-tanks 16` 实现 16v16 坦克大战），再重新运行一次上述命令即可，无需改动地图补丁！

   装好后可运行校验脚本核对已打补丁的 `TankDeploys.lua`（不依赖游戏文件的克隆后自检直接不带参数或加 `--self-test` 运行即可）：
   ```powershell
   # 克隆仓库后的独立自检（使用内置极简合成桩，无需游戏文件）
   python plugins/tonga-bots-patch/test_bots_patch.py --self-test

   # 安装完成后的实机检查（校验游戏目录中已打补丁的 TankDeploys.lua）
   python plugins/tonga-bots-patch/test_bots_patch.py `
     --tank-deploys-lua "C:\Path\To\Battlefield V\plugins\Tonga-Bots\Server\TankDeploys.lua" `
     --expect-planes 32 --expect-tanks 32
   ```

2. **（可选，纯空战推荐）安装 `BanAA` 插件**：
   - 将 `plugins/BanAA` 整个文件夹复制到 `<BFV>\plugins\BanAA`。
   - 在 `<BFV>\plugins\modlist.txt` 末尾新增一行 `BanAA`。

3. **（可选，步兵换枪/配真倍镜推荐）安装 `InfantryLoadout` 插件**：
   - 将 `plugins/InfantryLoadout` 整个文件夹复制到 `<BFV>\plugins\InfantryLoadout`。
   - 在 `<BFV>\plugins\modlist.txt` 末尾新增一行 `InfantryLoadout`。
   - 进局后会自动扫描当前关卡全部兵种武器，并从全局资源包解析 **69 把主武器的 240 个真实倍镜 `UnlockAsset`**（1x 尼达尔红点 / 1.25x 拉泰 / 2x 孔式 / 3x 中距镜 / 6x 狙击镜 / 防空瞄具 / 机瞄，通过引擎原生 `UnlockRemappings` 自动加载模型与对应倍率），在聊天框即可热切换并持久化保存（重生自动套用）：
     - `!w scope [3x|6x|2x|1.25x|1x|aa|iron|list|none]`（简写 `!w s 3x`）：给当前主武器直接换真倍镜（未提前 `!w gun` 时会自动识别手里正在拿的主武器）
     - `!w help`：查看全部命令
     - `!w list [关键词|0/1/2/5/6]`：按槽位或关键词查本图可用武器（如 `!w list stg`）
     - `!w gun <武器名或编号>` / `!w slot <槽位> <武器名>`：替换主武器或副武器/装备/手雷
     - `!w parts [槽位]`：查看当前武器全部真倍镜与配件组并导出 `data\parts.txt`
     - `!w att <组号> <选项号或关键词>` / `!w att <关键词>`：配置倍镜、刺刀或专长配件
     - `!w show` / `!w apply` / `!w auto on|off` / `!w reset [all]`：查看、立即重套、开关自动套用或恢复原版

4. **（可选）开局/开播前一键自检**：
   ```powershell
   powershell -ExecutionPolicy Bypass -File tools/pre_launch_check.ps1
   ```
   自动检查剩余物理内存、检测并还原被误最小化的 `TongaLauncher.exe` 窗口，以及核对 `user.cfg` 与 `PROFSAVE_profile` 性能设置。

### 第 3 步：启动对局

1. 以**管理员权限**打开 `TongaLauncher.exe`，点 `START TONGA` 停留在 Frosty 等待页。
   - **切记：全程绝对不要最小化 Tonga 窗口！**（否则 `TongaLauncher.exe` 会因 `IsIconic` 跳过注入，导致弹出 `Please launch the game from your distribution platform` 且吃满单核 CPU，详见 [docs/troubleshooting.md](docs/troubleshooting.md)）。
2. 在 Frosty 中选中对应 Pack 点 `Launch`（确认 Steam 弹出的自定义参数为 `-dataPath "ModData/TONGA"` 并点击继续）。
3. 进入游戏主菜单后切回 Tonga，点击 `HOST A GAME`：
   - **32v32 纯空战**：地图选 `FJELL 652`，模式选 `CONQUEST`。
   - **32v32 纯坦克战**：地图选 `PANZERSTORM`（英德）或 `PANZERSTORM US`（美德），模式选 `CONQUEST`。
4. 进局后，人机第一条命按引擎限制会先以步兵部署，阵亡重生后会自动按地图策略全部刷入飞机或坦克。

---

## 对其他开源/社区项目的优化建议（单独汇总）

在逆向排查与实战验证过程中，我们发现了一些对上游工具和社区 MOD 本身非常有价值的 Bug 根因与优化方向，已全部整理在 **[docs/upstream-improvements.md](docs/upstream-improvements.md)** 中，方便大家直接向上游提 Issue / PR：

1. **致 TONGA（`TongaLauncher.exe`）**：定位到主帧函数 `0x1401fa560` 在最小化时因 `IsIconic` 直接 `ret`，导致 Frosty 模式**跳过注入**与**主循环无 VSync 空转吃满单核 CPU** 的根因与多线程修复方案。
2. **致 `MarneBF/Tonga-Bots`**：
   - 修复第三方载具 MOD 在普通坦克出生点混入小队支援车时被整点跳过导致「人机零坦克」的兼容问题；
   - 建议 `rescan()` 按阵营分队统计、暴露 `MaxBotPlanes` / `MaxBotTanks` 配置项、缩短大载具局超时暂停（20 s → 2 s）以及大数量坦克下的 CPU 减负策略。
3. **致通用载具类 Frosty MOD 社区**：无需绑定旧版人机或破坏式覆写的兼容思路、BFV `Manifest` + `cas.cat` 双索引避坑要点，以及太平洋 4 图 `NetworkRegistryAsset` 遗漏 Pakwagen 3 个资产导致全队随机闪退的根因与修复清单。

---

## 想把 32v32 扩展到其他地图？

我们有意只精做了最适合纯空战（菲耶尔 652）与纯坦克战（战车风暴）的两张标杆地图，把其余地图留给社区中同样有热爱的玩家继续扩展。请阅读 **[docs/architecture.md](docs/architecture.md)**，里面完整记录了：

- Frostbite 3 / BFV 载具并发上限的两道底层机制；
- 动态读取 `layout.toc` + `Manifest` + EBX v2 构造规则；
- 如何在游戏内用 `RaycastManager` 批量采集安全地面坐标并接入本补丁器。

---

## 致谢与许可

- 感谢 **TONGA** 团队、[MarneBF/Tonga-Bots](https://github.com/MarneBF/Tonga-Bots) 与 **Frosty Toolsuite** 开源社区为战地五离线 MOD 生态打下的基础。
- **许可范围说明**：本仓库的 **MIT License**（见 [LICENSE](LICENSE)）**仅覆盖本仓库内的补丁脚本、自研插件（`BanAA`、`InfantryLoadout`）与文档**，不覆盖上游 `MarneBF/Tonga-Bots`（上游仓库目前未附带开源许可证）、TONGA、Frosty 或任何 EA/DICE 游戏原文件，也不包含任何上游完整 Lua 源码。
