# 参考：字段约定、数据字典模板、输出契约、方法说明

四篇原文件合并为本篇，检索时代码块标题不变。

---

## 来源：field_conventions.md

# 字段约定（research-data-cleaning）

## clean.csv 列语义

| 列 | 类型 | 说明 |
|-|-|-|
| row_index | int | 原始文件中的行号（不含表头，从 1 起），用于回查源文件 |
| sample_id | string | 原始样品号，原样保留 |
| sample_id_norm | string | 归一化主键（去空格、大写、`S-001` 与 `s_1` 统一为 `S-1`） |
| analyte | string | 原始指标名 |
| analyte_norm | string | 归一化指标名（走 rules 的 alias 表） |
| replicate | string | 原始重复号 |
| replicate_norm | string | 归一化重复号，空值记 `R1` |
| value_raw | string | 原始值字串，永不改写 |
| unit_raw | string | 原始单位字串（列头单位会回填到这里便于核对） |
| value | float(6 位有效数字) | 换算到标准单位后的数值；缺失与非检出为空白 |
| unit | string | 标准单位；`excluded_unit` 行保留原始单位便于排查 |
| value_stat_lower | float | 非检出值的统计替代值（LOD/2），只给下游做区间估计用 |
| missing_level | enum | 见下节 |
| qc_flags | string | 以 `\|` 分隔的标记词表 |
| measure_date | string | ISO 日期（YYYY-MM-DD）；无法解析为空白 |
| measure_date_raw | string | 原始日期字串 |
| method | string | 原始方法 |
| status | enum | 行级处置结论 |
| batch / matrix / site / lab | string | 来自登记表；登记表缺失时整列不存在 |

## missing_level 五态

| 值 | 含义 | 判定依据 | value 列 |
|-|-|-|-|
| （空） | 有观测值 | 解析出数值且未触发缺失判定 | 有值 |
| below_lod | 低于检出限 | 命中 `<LOD`/`ND`/`<数值` 词表或正则；或数值 0 但该指标 `zero_is_valid=false` | 空，`value_stat_lower=LOD/2` |
| not_measured | 未检测 | 命中 `NM`/`未测`/`-` 词表 | 空 |
| entry_missing | 录入缺失 | 空、空格、`NA`、`N/A`、`NULL`、`-999`、`9999` 等哨兵 | 空 |
| true_zero | 真值 0 | 数值为 0 且该指标 `zero_is_valid=true`（TSS 称重法、浊度） | 0 |
| imputed_batch_median | 规则允许的批次中位数填补 | 指标 `impute_policy=batch_median` 且该批次缺失占比不超过 `impute_max_share` | 有值（填补值） |

四级缺失（below_lod / not_measured / entry_missing / true_zero）**不得合并**；`imputed_batch_median` 是"处理动作"而不是"数据状态"，必须单独可辨。

## status 取值

| status | 含义 |
|-|-|
| ok | 通过全部检查 |
| flagged_outlier | 指标×批次组内 3×IQR 判为离群，仅标记未删除 |
| invalid_range | 超出方法量程，判为录入错误（如小数点错位），value 保留供复核 |
| excluded_unit | 单位可识别但与指标基质量纲不兼容（如干重 mg/kg dw 对水样 mg/L），不参与统计；无法识别的未知单位保留原单位与原值并标 `unit_unknown_kept_raw`、`unit_basis=observed_unconverted`、`unit_converted=false` |
| unmapped_analyte | 指标名不在字典内，无法确定规则 |
| key_unmatched_left | 样品号在登记表中不存在（仍输出，不丢弃） |
| imputed_batch_median | 该行值来自规则允许的填补 |

多个标记同时成立时，status 按 `excluded_unit > unmapped_analyte > invalid_range > imputed_batch_median > flagged_outlier > key_unmatched_left > ok` 取第一个，其余全部保留在 qc_flags。

## qc_flags 词表（常用）

`below_lod_token` `below_lod_symbol` `zero_not_valid_for_analyte` `not_measured_token` `entry_missing_token` `unparsable_value` `numeric_cosmetic_fix` `unit_embedded_in_value` `unit_unknown` `unit_unresolved` `unit_incompatible` `unit_missing_assume_canonical` `unit_from_header` `header_unit_inapplicable` `invalid_range` `outlier_iqr` `date_from_excel_serial` `date_ambiguous` `date_unparsed` `half_lod_stat_only` `imputed_batch_median` `key_unmatched_left` `unknown_analyte`

## 数值与格式约定

- 浮点统一 6 位有效数字（`%.6g`），不使用科学计数法以外的特殊格式。
- 排序键固定为 `sample_id_norm, analyte_norm, replicate_norm`，保证两次运行行序一致。
- 结果文件不含时间戳；时间戳只出现在 `run.jsonl`，保证 result.json 可逐字节比对。
- 原始值一律保留：`value_raw`、`unit_raw`、`measure_date_raw` 三列永不改写，换算只发生在 `value`/`unit`。
---

## 来源：data_dictionary_template.md

# 数据字典模板

把下表填完，就是 `rules/rules.yaml` 的输入依据。凡标"必填"的空着，就不要开始清洗。

## 1. 表与主键

| 项 | 填写 | 说明 |
|-|-|-|
| 主表文件名 | 必填 | measurements.csv / .tsv / .xlsx |
| 主键 | 必填 | 如 sample_id + analyte + replicate |
| 登记表文件名 | 可空 | 没有就写"无"，流程会跳过对齐 |
| 登记表主键 | 可空 | 通常是 sample_id |
| 行号是否需要保留 | 必填 | 需要则下游一律用 row_index 回溯 |

## 2. 字段字典

| 列名 | 中文名 | 类型 | 允许值 / 量纲 | 是否可空 | 备注 |
|-|-|-|-|-|-|
| sample_id | 样品编号 | string | 见命名规则 | 否 | 与登记表关联 |
| analyte | 指标名 | string | 见指标表 | 否 | 可能有中文/缩写变体 |
| replicate | 重复号 | string | R1/R2/… | 是 | 空视为 R1 |
| value_raw | 原始值 | string | 数值 / 哨兵 / `<LOD` | 是 | 可能夹带单位 |
| unit_raw | 原始单位 | string | 见单位表 | 是 | 大小写不一致很常见 |
| measure_date | 测定日期 | string | 序列号 / 多格式 | 是 | 可能有 05/07 型歧义 |
| method | 方法 | string | 枚举 | 是 | 用于判断方法一致性 |

## 3. 指标表（每个指标一行，必填）

| 指标 | 标准单位 | 量纲类别 | 方法量程下限 | 方法量程上限 | LOD | 0 是否为有效观测 | 允许填补策略 | 依据 |
|-|-|-|-|-|-|-|-|-|
| 例：COD | mg/L | concentration | 2 | 2000 | 2 | 否 | none | 方法空白 2 mg/L |
| 例：TSS | mg/L | concentration | 0 | 5000 | 1 | 是（称重法） | none | 滤膜增重可为 0 |
| 例：电导率 | uS/cm | conductivity | 1 | 200000 | — | 否 | batch_median（缺失≤10%） | 工单 QC 第 4 条 |

"依据"列不能空：没有依据的规则，等于没有规则。

## 4. 单位表

| 原始写法（全部列出） | 标准单位 | 换算系数 | 依据 |
|-|-|-|-|
| mg/L, mg/l, ppm | mg/L | 1 | 稀水溶液 1 ppm ≈ 1 mg/L |
| ug/L, µg/L, μg/L, ppb | ug/L | 1 | 1 ppb ≈ 1 ug/L |
| g/L | g/L | 1 | 再经 g/L→mg/L ×1000 |
| mS/cm | uS/cm | 1000 | SI 词头 |

对每个指标，还要写明"哪些单位与它量纲兼容"。可识别但不兼容的单位一律 `excluded_unit`；无法识别的未知单位保留原值与原单位并写 `unit_unknown_kept_raw`、`unit_basis=observed_unconverted`、`unit_converted=false`，绝不猜测换算。

## 5. 缺失写法清单

| 类别 | 本项目的写法 | 归类 |
|-|-|-|
| 低于检出限 | `<LOD`、`ND`、`<0.05` | below_lod |
| 未检测 | `NM`、`未测`、`-` | not_measured |
| 录入缺失 | 空、空格、`NA`、`N/A`、`NULL`、`-999`、`9999` | entry_missing |
| 真值 0 | `0`（仅限 0 有效的指标） | true_zero |

## 6. 去重与对齐

| 项 | 填写 |
|-|-|
| 主键归一化规则 | 去空格、大写、`S-001`→`S-1` 等 |
| 保留优先级 | 有值 > 方法与登记一致 > 日期最早 > 行号最小 |
| 未匹配主键如何处理 | 保留 + 标记 + 双侧清单（默认，不允许静默丢弃） |

## 7. 交付口径

| 项 | 填写 |
|-|-|
| 输出浮点格式 | 6 位有效数字 |
| 排序键 | sample_id_norm, analyte_norm, replicate_norm |
| 是否需要 qc_report | 默认需要 |
| 验收人 | 必填 |
---

## 来源：output_contract_schema.md

# output_contract 支持的两种写法

`contract_guard.py` 会先看 `case.json` 里有没有 `output_contract`；没有就用内置默认 schema。
两种写法都会归一化成 `[{path, type, required, enum}]` 再逐条校验，校验结果是 `contract_report.json`。

## 写法一：fields 列表（推荐，扁平好写）

```json
{
  "output_contract": {
    "fields": [
      {"name": "case_id", "type": "string", "required": true},
      {"name": "status", "type": "string", "required": true, "enum": ["ok", "partial", "failed"]},
      {"name": "rows", "type": "object", "required": true,
       "properties": {"input_rows": "integer", "output_rows": "integer", "dropped_rows": "integer"}}
    ]
  }
}
```

`properties` 里的值可以直接写类型名（字符串），也可以写 `{"type": "integer"}`。
写法一里 `properties` 下的子字段一律视为必填。

## 写法二：JSON Schema 子集

```json
{
  "output_contract": {
    "type": "object",
    "required": ["case_id", "status", "rows"],
    "properties": {
      "case_id": {"type": "string"},
      "status": {"type": "string", "enum": ["ok", "partial", "failed"]},
      "rows": {
        "type": "object",
        "required": ["input_rows", "output_rows"],
        "properties": {"input_rows": {"type": "integer"}, "output_rows": {"type": "integer"}}
      }
    }
  }
}
```

嵌套 `properties` 会递归展开，子层 `required` 独立生效。

## 类型判定口径

| 声明 | 接受的实际类型 | 拒绝 |
|-|-|-|
| string | str | 数字、None |
| integer | int | float（即使 3.0）、bool |
| number | int / float | bool |
| object | dict | list |
| array | list | str |
| boolean | bool | 0/1 |

显式的 `null` 一律按"字段缺失"处理：`required=true` 时计入 missing_fields。

## 无契约时的默认 schema

任务书允许案例不下发 `output_contract`，此时按"分析结果、质量与复现证据、异常说明"三块自建：

```
case_id, status, outputs, rows, columns, findings, uncertainties, schema_declared
```

`schema_declared` 必须是数组，用于声明本次实际产出的字段清单，便于使用者对照。
`contract_guard.py` 会把 `contract_source` 记为 `default_schema`，可在报告里直接读到。

## 退出码

| 码 | 含义 |
|-|-|
| 0 | 通过 |
| 2 | 缺字段或类型不符（缺的字段写进 `contract_guard.log` 的 `missing_fields=`） |
| 3 | `case.json` 解析失败 |
---

## 来源：method_notes.md

# 方法依据（为什么这样定）

清洗里每个判断都会影响结果对不对，所以每条规则都要能说出出处。下面是被问得最多的几条。

## 1. 为什么缺失分四级，而不是一个 NaN

`below_lod`、`not_measured`、`entry_missing`、`true_zero` 的统计含义完全不同：

- `below_lod` 说明"测了，但低于能分辨的下限"，它提供的是**区间信息**（真值落在 0 到 LOD 之间），可以用 LOD/2 做左截断近似，也可以按生存分析处理；
- `not_measured` 说明"这瓶样根本没测这个指标"，任何数值都无从谈起；
- `entry_missing` 说明"测了、记录丢了"，理论上可以补测或从原始记录找回；
- `true_zero` 是**真实观测**，例如滤膜增重为 0 的 TSS。

把四者混成一个空值，最常见的后果是用"列均值"把非检出填成一个中等浓度，系统性抬高该指标。所以本管线只分级、只标注，不做统一填补。

## 2. 为什么 LOD/2 只写进 value_stat_lower

LOD/2 是统计上的替代值惯例，不是观测值。如果写进 `value` 列，下游任何"取平均""画箱线图"都会把它当真实测量，报告里就会出现"平均浓度 0.025 mg/L"这类无法自证的数。因此 `value` 保持空白，`value_stat_lower` 单独给出，谁要用谁显式取。

## 3. 为什么离群判据用 3×IQR 而不是 1.5×IQR

1.5×IQR 是箱线图"须"的标准，用于探索性展示；用于"标记待复核"时召回过高，环境监测数据本身右偏，会把大量真实高值标成异常。本管线取 3×IQR 作为"远离群"，并且：

- 只在"指标 × 批次"组内判定（跨批次浓度差异是真实差异，不该被当成异常）；
- 组内样本少于 8 例不判（四分位数在小组上不稳）；
- 只标记不删除，`status=flagged_outlier`，原值保留。

## 4. 为什么去重优先级是"有值 > 方法与登记一致 > 日期最早 > 行号最小"

同一主键出现多条，通常是重复录入或补录。判断顺序的理由：

1. 有值的记录信息量更大，优先保留；
2. 方法与登记表一致，说明这条挂在正确批次上；
3. 日期最早：原始记录先于后续补录，补录常带修正值，但修正是否可信需要人判断，所以默认保留原始并让差异可见；
4. 行号最小：兜底，保证同样输入两次运行结果一致（确定性要求）。

被丢掉的行不是删除，而是进 `rejects.csv` 并写 `duplicate_secondary`，随时可回查。

## 5. 为什么 ppm ≈ mg/L 要写进 LIMITS

1 ppm = 1 mg/kg（质量比），只有在"溶液密度≈1.000 kg/L"时才等于 1 mg/L。地表水、废水基本成立；高盐卤水、含油废水、密度 1.2 以上的样品就不成立，误差可达 20%。所以这条换算在 `rules.yaml` 里有 `basis`，同时在 `LIMITS.md` 里列为适用边界。若案例基质是污泥、沉积物干重，`mg/kg dw` 会被判 `excluded_unit`，不做换算。

## 6. 为什么列头单位要判"量纲兼容"才用

长表把 COD（mg/L）和 pH（无量纲）放在同一列 `value_raw`，列头写 `value_raw (mg/L)`。如果无条件把列头单位套给每一行，pH 就会被判成"mg/L 与无量纲不兼容"，整列 pH 被丢。这是夹具 case-03 真实暴露过的问题（见 `defect_log.md` D-04），修法是：列头单位仅在该指标的量纲类别允许它时才采用，否则回退指标默认单位并标 `header_unit_inapplicable`。

## 7. 为什么报告数字要回读

`qc_report.json` 由与 `clean.csv` 同一份 DataFrame 算出，但"同一份"不等于"一定一致"——中间任何一次列筛选、类型转换、四舍五入都可能让报告与表脱节。`consistency_check.py` 的做法是：只读 `clean.csv`，把每个数字重新算一遍，与报告逐项比对，不一致就非零退出。这样"报告写错了"在交付前一定被发现。

## 8. 为什么确定性要求这么严

同一输入两次运行必须给出同一份结果，否则"可复跑"无从验证。具体做法：固定排序键、固定浮点格式、固定随机种子、时间戳只进日志、去掉 `DataFrame` 的隐式顺序依赖（所有 groupby 后都显式排序）。
