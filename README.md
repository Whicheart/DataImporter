# DataImporter

本仓库不附带数据文件；数据请从[上游仓库](https://github.com/DimbreathBot/AnimeGameData)获取，按下文结构放置。

## 目录结构

```text
.
├── ExcelBinOutput/
├── TextMap/
├── Readable/CHS/  
├── Raw/                             # 新版本数据（版本更新时）
│   ├── ExcelBinOutput/
│   ├── TextMap/
│   └── Readable/CHS/
├── importer/
│   ├── ExcelConfigDataImporter.py   # 配置数据入库脚本
│   ├── ReadableImporter.py          # 故事文本入库脚本
│   ├── TextMapImporter.py           # 哈希字典入库脚本
│   └── _common.py                   # 数据清洗、防护、记录构建、参数解析
├── tool/
│   ├── FieldMapUpdater.py           # 版本更新工具
│   ├── FieldAnalysis.py             # 字段分析工具（可能废弃）
│   └── FieldList.py                 # 字段列表工具（可能废弃）
├── FieldMap.json                    # 正式版本字段映射
├── FieldMap.new.json                # 新版字段映射草案，处理后可覆盖 FieldMap.json
├── mapping_report.md                # 版本更新工具生成的映射报告
├── AnalysisResult.txt               # 字段分析工具的分析输出（可能废弃）
└── README.md
```

## 环境

| 项       | 要求                     |
|---------|------------------------|
| Python  | 3.10+                  |
| pymongo | 4.x                    |
| MongoDB | 6.x / 7.x / 8.x        |
| 数据库     | 正式库 `GI`；测试库 `GI_Test` |

## 版本更新流程

1. 把新版数据放进 `Raw/`。
2. 在**仓库根目录**运行字段映射工具：

   ```bash
   py tool/FieldMapUpdater.py
   ```

   它对比根目录旧 `ExcelBinOutput` 和 `Raw/ExcelBinOutput`，读取旧 `FieldMap.json`，写出：
   - `FieldMap.new.json`
   - `mapping_report.md`

3. 处理 `FieldMap.new.json` 里的 `null`，并重新运行该工具。
4. 把新版数据导入试用库：

   ```bash
   cd importer
   py ExcelConfigDataImporter.py --all --test
   py TextMapImporter.py --test
   py ReadableImporter.py --test
   ```

5. 检查 `GI_Test` 的数据条数、缺表、字段、索引及实际查询/功能。试用库若留有上一轮残留集合，应先清空 `GI_Test` 再完整导入。
6. 确认无误后，备份正式库 `GI`，再用 `GI_Test` 完整覆盖 `GI`。正式库正常后，再把根目录数据换成新版、把 `FieldMap.new.json` 换为 `FieldMap.json`，清掉 `Raw/` 的已用数据，进入下一轮。

## 运行入库脚本

```bash
cd importer
```

**Excel 数据**

```bash
py ExcelConfigDataImporter.py
```

可选参数：

| 参数               | 效果                                                |
|------------------|---------------------------------------------------|
| `--list`         | 列出全部表、目标集合与主键                                     |
| `--all`          | 导入全部表                                             |
| `<name>`         | 导入指定表                                             |
| `--db <name>`    | 数据导入制定库中，不能和 `--test` 同时使用                        |
| `--test`         | 取 `Raw/` 数据并导入 `GI_Test` 库，不能和 `--db <name>` 同时使用 |
| `--dry-run`      | 预演测试                                              |
| `--check`        | 不连库预检                                             |
| `--skip-pending` | 跳过主键未确认的表                                         |

**文本表与故事文本**

```bash
py TextMapImporter.py
py ReadableImporter.py
```

可选参数：

| 参数            | 效果                                                |
|---------------|---------------------------------------------------|
| `--db <name>` | 数据导入制定库中，不能和 `--test` 同时使用                        |
| `--test`      | 取 `Raw/` 数据并导入 `GI_Test` 库，不能和 `--db <name>` 同时使用 |

**注意**：所有导入都是逐集合的 `drop + insert_many` 的。

## 字段映射

`FieldMap.json` 和 `FieldMap.new.json` 都是 `{混淆字段: 映射值}` 的扁平字典，映射值分四类：

| 映射值写法                                 | 含义            | 是否入库 |
|---------------------------------------|---------------|------|
| 真实明文名                                 | 明文            | 是    |
| 空字符串                                  | 舍弃，无用字段       | 否    |
| 键值相同                                  | 不变，含义未知       | 否    |
| `aaaaTextMapHash`、`aaaaType`、`isAaaa` | 占位，只知道类型，含义未知 | 否    |

## 预检

`ExcelConfigDataImporter.py` 在 `drop` 之前会先进行检查和文档构建：

1. 文件存在且能解析；
2. 混淆字典对混淆字段的覆盖率必须 100%；
3. 将入库的哈希字段必须被命名或登记；
4. 主键/分组键必须存在。

## 辅助工具

### `tool/FieldMapUpdater.py`

用于进行版本更新的主工具：

```bash
py tool/FieldMapUpdater.py
```

该工具会根据新旧字段对照进行评分，为具备高一致可信度的混淆字段进行预处理并产出 `FieldMap.new.json` 与 `mapping_report.md`。

### 其它

`tool/FieldAnalysis.py` 用来找出源数据里的混淆字段：

```bash
py tool/FieldAnalysis.py
```

`tool/FieldList.py` 用来列出单个来源的全部字段路径与类型：

```bash
py tool/FieldList.py
```

**两者预计废弃**

## 表清单

| 集合                      | 主键                   | 源文件                                     | 备注                          |
|-------------------------|----------------------|-----------------------------------------|-----------------------------|
| `avatar`                | `id`                 | AvatarExcelConfigData.json              |                             |
| `avatar_codex`          | `avatarId`           | AvatarCodexExcelConfigData.json         |                             |
| `avatar_costume`        | `skinId`             | AvatarCostumeExcelConfigData.json       |                             |
| `avatar_curve`          | `level`              | AvatarCurveExcelConfigData.json         | `curveInfos` 拍平成 `curves`   |
| `avatar_fetters_level`  | `fetterLevel`        | AvatarFettersLevelExcelConfigData.json  |                             |
| `avatar_level`          | `level`              | AvatarLevelExcelConfigData.json         |                             |
| `avatar_promote`        | 分组 `avatarPromoteId` | AvatarPromoteExcelConfigData.json       | 缺 `promoteLevel` 补 0        |
| `avatar_skill_depot`    | `id`                 | AvatarSkillDepotExcelConfigData.json    |                             |
| `avatar_skill`          | `id`                 | AvatarSkillExcelConfigData.json         |                             |
| `avatar_talent`         | `talentId`           | AvatarTalentExcelConfigData.json        |                             |
| `avatar_trace_effect`   | `avatarId`           | AvatarTraceEffectExcelConfigData.json   |                             |
| `avatar_flycloak`       | `id`                 | AvatarFlycloakExcelConfigData.json      | 源字段是混淆名，映射后即 `id`           |
| `reliquary`             | `id`                 | ReliquaryExcelConfigData.json           |                             |
| `reliquary_affix`       | `id`                 | ReliquaryAffixExcelConfigData.json      |                             |
| `reliquary_codex`       | `id`                 | ReliquaryCodexExcelConfigData.json      |                             |
| `reliquary_level`       | 分组 `rank`            | ReliquaryLevelExcelConfigData.json      | 缺 `rank` 补 0，组内按 `level` 排序 |
| `reliquary_main_prop`   | `id`                 | ReliquaryMainPropExcelConfigData.json   |                             |
| `reliquary_set`         | `setId`              | ReliquarySetExcelConfigData.json        |                             |
| `weapon`                | `id`                 | WeaponExcelConfigData.json              |                             |
| `weapon_codex`          | `id`                 | WeaponCodexExcelConfigData.json         |                             |
| `weapon_curve`          | `level`              | WeaponCurveExcelConfigData.json         | `curveInfos` 拍平成 `curves`   |
| `weapon_level`          | `level`              | WeaponLevelExcelConfigData.json         |                             |
| `weapon_promote`        | 分组 `weaponPromoteId` | WeaponPromoteExcelConfigData.json       | 缺 `promoteLevel` 补 0        |
| `equip_affix`           | 分组 `id`              | EquipAffixExcelConfigData.json          | 缺 `level` 补 0，各档放进 `levels` |
| `material`              | `id`                 | MaterialExcelConfigData.json            |                             |
| `material_codex`        | `id`                 | MaterialCodexExcelConfigData.json       |                             |
| `material_source_data`  | `id`                 | MaterialSourceDataExcelConfigData.json  |                             |
| `proud_skill`           | `proudSkillId`       | ProudSkillExcelConfigData.json          |                             |
| `fetter_info`           | `avatarId`           | FetterInfoExcelConfigData.json          |                             |
| `fetters`               | 不设 `_id`             | FettersExcelConfigData.json             |                             |
| `fetter_story`          | 不设 `_id`             | FetterStoryExcelConfigData.json         |                             |
| `fetter_character_card` | 不设 `_id`             | FetterCharacterCardExcelConfigData.json |                             |
| `monster`               | `id`                 | MonsterExcelConfigData.json             |                             |
| `monster_affix`         | `id`                 | MonsterAffixExcelConfigData.json        |                             |
| `monster_curve`         | `level`              | MonsterCurveExcelConfigData.json        | `curveInfos` 拍平成 `curves`   |
| `monster_describe`      | `id`                 | MonsterDescribeExcelConfigData.json     |                             |
| `monster_multi_player`  | `Id`                 | MonsterMultiPlayerExcelConfigData.json  |                             |
| `monster_relationship`  | `id`                 | MonsterRelationshipExcelConfigData.json |                             |
| `monster_special_name`  | `specialNameID`      | MonsterSpecialNameExcelConfigData.json  |                             |
| `monster_title`         | `titleID`            | MonsterTitleExcelConfigData.json        |                             |
| `animal_codex`          | `id`                 | AnimalCodexExcelConfigData.json         |                             |
