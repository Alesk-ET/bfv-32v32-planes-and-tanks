# 底层技术架构与多地图扩展指南

本文总结我们在实现《战地风云 5》32v32 飞机/坦克对局过程中完整逆向验证的 Frostbite 3 底层机制，供想将 32v32 扩展到其他地图或模式（如哈马达、艾尔舒丹、威克岛、硫磺岛等）的开发者参考。

---

## 一、限制同屏载具数量的三层机制

要让离线对局真正同时刷出 32 vs 32 架飞机或坦克，必须同时打通以下三层：

### 1. 地图模式根 EBX 的同类型并发上限（部分地图存在）
每个地图×模式是一个独立 Bundle（例如 `levels/mp/mp_arcticfjell/conquest0`、`season1/levels/mp/mp_hannut/conquest0`）。

- 模式根 EBX 的 `InterfaceDescriptorData` 中可能定义了常数字符串（如菲耶尔征服的 `"Int32 6"`），通过 `PropertyConnections` 连向载具出生点的：
  - `TotalCountSimultaneouslyOfTypeTeam1`（DJB2 Hash `0x2f6cbdb5` / `795655605`）
  - `TotalCountSimultaneouslyOfTypeTeam2`（DJB2 Hash `0x2f6cbdb6` / `795655606`）
- 出生点内部的 `SelectionMappingEntityData` 读取该值作为队伍同类型并发封顶。
- 菲耶尔 652 征服该值为 `6`（必须改为 `"Int32 36"`，为 32v32 满编预留 3–4 个热备槽位让玩家阵亡零等待秒部署）；战车风暴征服未连线覆盖，默认走预制体 `-1`（不封顶）；而突破模式（如硫磺岛突破）通常**按阶段（Sector）**分别连线不同上限。
- **菲耶尔 652 特有的「全占 5 点封禁基地飞机」逻辑**：原版 `conquest0` 把全部基地飞机出生点的 `Enabled`（Hash `0x0028a000`）连向 `NOT(All5FlagsOwnedByTeam)`，导致一方占满 A–E 五点时己方基地飞机全部不可部署。`bfv_32v32_patcher.py` 在打菲耶尔补丁时通过 `strip_base_enabled_gate=True` 自动移除基地飞机出生点（含 2 条 HQ `LinkConnections`）的 `Enabled` `PropertyConnection`，使其回退到预制体默认值 `true`，同时完整保留 C 点飞机出生点的占点归属门控与开局倒计时锁。

### 2. 物理出生点实体数量（核心瓶颈）
所有载具出生点底层都引用 `gameplay/vehiclespawnerprefabs/spawnerprefab`，其中 `VehicleSpawnReferenceObjectData.MaxCountSimultaneously = 1`。

- **原版行为**：1 个出生点实体同一时刻只管 1 辆/架在场载具；一旦刷出，该 `ServerBFSoldierSpawnEntity` 的 `isEnabled` 变为 `false`，直到载具被毁才重新启用。
- **为什么不能直接全局改 `spawnerprefab`？** 因为固定机枪、防空炮、防御工事、运输车也共用这份 `spawnerprefab`（且很多开了 `AutoSpawn = True`），全局改大可能导致固定武器叠刷。
- **最稳妥的已验证方案**：直接在对应地图的图层 EBX（如菲耶尔的 `layer0_conquest0_layer` 扩充至每队 35 基地 + 1 C 点 = 36 个，或战车风暴的 `layer1_conquest0_team1` / `layer2_conquest0_team2` 扩充至每队 32 基地 + 2 据点 = 34 个）中扩充 `SpatialPrefabReferenceObjectData` 实体数量，并在模式根 EBX（`conquest0`）与 `conquest0_networkregistry_win32` 中完成全部接线与注册。

### 3. 服务端人机 Lua 层（`Tonga-Bots`）
即使地图已经有 66/68 个出生点，原版 `Tonga-Bots` 仍会受限于：
- `TANKS_PER_TEAM = 3`；
- `botPlaneCap` 在有人类玩家时保守留位；
- `CALL_INS` 过滤会整点跳过混装了小队支援车的第三方载具 MOD 出生点；
- 单次部署超时/拒绝会让全队暂停 20 秒。

`plugins/tonga-bots-patch/apply_bots_patch.py` 一次性解决了上述全部问题。

---

## 二、BFV 运行期双索引机制（极易踩坑）

在战地五（使用 Frosty 生成的 `ModData\<Pack>\Data`）中，**仅修改某个安装包的 `.cas` 与 `cas.cat` 不会让游戏加载你的新 EBX**！游戏真正按以下链路寻址：

```text
ModData\<Pack>\Data\layout.toc
  └─ manifest.sha1 ──▶ initialexperience\cas.cat ──▶ initialexperience\cas_XX.cas (Manifest)
                                                         ├─ Bundle[bi] header (file_id, offset, size)
                                                         └─ Bundle[bi] EBX[idx] (file_id, offset, size)
                                                               └─▶ <pkg>\cas_YY.cas (ZSTD/ZLIB 压缩流)
                                                                     ▲ 同时需在 <pkg>\cas.cat 登记 SHA1 与准确条目数
```

必须牢记的 4 条红线：
1. **同步更新 Manifest**：修改任何 EBX 后，除了写回目标包的 `cas_YY.cas`、Bundle Header SHA1/`orig_size` 与 `<pkg>\cas.cat`，还必须同步更新 `Manifest` 中对应的 `(file_id, offset, size)`，再把新的 Manifest SHA1 回写到 `initialexperience\cas.cat` 与 `layout.toc`。
2. **`cas.cat` 条目数必须严格精确**：偏移 `572` 处（`NyanNyanNyan` 魔数之后）的 `uint32` 条目数 `N` 必须严格满足 `596 + N * 36 == len(cas.cat)`，差 1 都会导致 `bfv.exe` 在 `0x1405e2d08` 主动写入 `0xDEADDEAD` 闪退。
3. **绝对不要覆盖已有 CAS，按包维护洁净 `cas.cat` 基准**：Frosty 在 `ModData` 里会把未修改的 `cas_01.cas` 做成指向原版 `Data\` 的符号链接（symlink），而修改过的包内又可能把多张地图打进同一个 `cas_XX.cas`。因此 `bfv_32v32_patcher.py` 始终为每张补丁地图新建独立的 `cas_YY.cas`，并在 `_32v32_backups/_packages/<pkg>/cas.cat` 保存该安装包的洁净基准；每次 `--apply` 或 `--restore` 都会按当前同包内所有激活地图的条目重新生成 `cas.cat`，确保同一安装包内多张地图（例如同在 `installation/mp_installpkg` 下的菲耶尔 652 与哈马达）可以任意独立重打或还原而互不误伤。
4. **EBX v2 导出 GUID 排序与 `DataBusPeer.Flags`**：
   - 图层中导出的实例 GUID 按 `bytes_le[0]` 升序排列，新增实例的 GUID 必须严格大于图层内现有最大 `bytes_le[0]`（例如菲耶尔用 `0xFA`/`0xFB`，战车风暴用 `0xFE`/`0xFF`）。
   - 每个 `SpatialPrefabReferenceObjectData` 的 `Flags` 字段必须与 GUID 匹配且唯一：`Flags = (uint32_le(guid[0:4]) & 0x01FFFFFF) | 0x1E000000`。
   - 新增的所有实例 GUID 必须全部加入 `*_networkregistry_win32` 的 `imports` 与 `Objects` 数组，否则客户端联机/同步会出错。

---

## 三、如何把 32v32 扩展到其他地图或模式？

借助 `patcher/bfv_32v32_patcher.py` 已封装好的动态引擎，扩展一张新地图只需要 4 步：

1. **定位目标 Bundle 名称**：扫描 Manifest 找到目标模式根 EBX（例如哈马达征服 `levels/mp/mp_halfaya/conquest0`、艾尔舒丹征服 `live/sandandsea/levels/mp_sandandsea/conquest0`、硫磺岛突破 `live/pacific/levels/mp/mp_iwojima/breakthrough0`）。
2. **确认图层与模板蓝图**：
   - 空中出生飞机通常使用 `spawnerprefab_pilot_flyingstart`（或太平洋版的 `spawnerprefab_pilot_flyingstart_pacific`），在空中按现有航线弧度分层排布即可，无需担心地形碰撞。
   - 地面坦克通常使用 `spawnerprefab_tanker` / `spawnerprefab_tanker_pacific`（若装了通用载具 03，则可能是 `gameplay/tonga33/tanker` 或 `gameplay/tonga29/iwotanker`）。
3. **采集安全地面坐标（坦克图必备）**：
   - 从基地图层的 `VolumeVectorShapeData` 读出基地战斗区域多边形，排除所有建筑、工事、补给站、原版出生点（建议间距 ≥ 18 m）。
   - 进局后用 TONGA 服务端 Lua 的 `RaycastManager:Raycast(from, to, flags, 0.99)` 从上往下打射线测出每个候选点的真实 `groundY`，以及 `Game:IsOutsideCombatArea(pos, team)` 核验是否在战斗区内，导出为类似 `panzerstorm_calibrated_pads.json` 的 JSON 文件（建议取 `groundY + 0.05`）。
4. **注册到补丁器与人机配置**：
   - 在 `bfv_32v32_patcher.py` 的 `TARGET_BUNDLES` 添加新条目，检查该图是否存在 `TotalCountSimultaneouslyOfTypeTeam1/2` 封顶（若存在则传入 `lift_total_cap_to=32`）。
   - 在 `TankDeploys.lua` 的 `MAP_PROFILES` 中加入该地图名对应的飞机/坦克上限与优先级即可。
