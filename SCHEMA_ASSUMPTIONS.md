# Schema 假设清单

清洗层的全部字段假设由本文件显式列出，便于与实际输入目录中的 `task.md`、数据字典和表头逐条核对；任何一条不符，下方“若不符的后果”就是实际会发生的失效方式。

## 1. 表与文件名

| 角色 | 假设文件名 | 识别方式 | 若不符的后果 |
|-|-|-|-|
| 测量主表 | `measurements.csv` / `.tsv` / `.xlsx` | 按 `rules.tables.measurements.file_candidates` 顺序找；找不到即 `status=failed`，报 `measurements 表未找到` | 名字完全不同的直接失败（这是唯一一处仍按文件名硬匹配的地方） |
| 样品登记表 | `lab_register.csv` / `.tsv` | 同上；缺失不中断，按"无法对齐"分支继续 | 缺失时 `key_alignment` 两侧都为空，结果仍可用但失去批次/点位维度 |
| 案例描述 | `case.json` | 必需 `case_id`，可选 `output_contract` | 缺失时以目录名充当 case_id |

## 2. 列名（四级匹配，不硬编码）

解析层按 `exact → aliases → fuzzy → semantic` 匹配，命中率写入 `schema.json` 的 `mapping_hit_rate`，低于 0.8 时 `result.json` 的 `flags` 出现 `schema_low_confidence`。

| 规范列 | 已收录别名（节选） | 匹配级别 |
|-|-|-|
| `sample_id` | sample, sample_no, sample code, 样品编号, 样品号, 编号, 样本编号 | exact / alias / fuzzy |
| `analyte` | parameter, item, metric, 指标, 项目, 检测项目, 分析物, 监测因子 | exact / alias / fuzzy |
| `value_raw` | value, result, conc, concentration, 结果, 数值, 浓度, 测定值, 检测值, 含量 | exact / alias / fuzzy / semantic |
| `unit_raw` | unit, units, 单位 | exact / alias / fuzzy |
| `measure_date` | date, test_date, 日期, 检测日期, 测定日期 | exact / alias / fuzzy |
| `method` | method, method_name, 方法, 检测方法, 分析方法 | exact / alias / fuzzy |
| `replicate` | rep, repeat, run, 平行样, 重复, 次数 | exact / alias / fuzzy |

`value_raw` 多一级语义兜底：表头完全没有语义（如 `C1..C7`）时，取"抽样中可解析为数字的比例 ≥ 0.6 且最高"的那一列，并在 `schema.json` 标 `how=semantic_fallback`，同时在 flags 里告警。这一级只在实测 V2 变体（全陌生表头）里验证过，正确率依赖数据形态。

列头内嵌单位（`value_raw (mg/L)`）会被拆到 `header_units`，原列名归一为 `value_raw`。

## 3. 缺失哨兵词表（`rules.missing_tokens`）

| 级别 | 已收录取值 | 若实际输入出现词表外取值 |
|-|-|-|
| `below_lod` | `<LOD`、`<lod`、`<0.05`、`<0.01`、`<0.1`、`<0.02`、`ND`、`nd`、`N.D.`、`未检出`、`低于检出限`，以及任意 `<数值` | 落入 `unmapped_tokens`，按 `not_measured` 处理并在 flags 列出 |
| `not_measured` | `NM`、`nm`、`未测`、`未检测`、`-`、`--`、`not measured`、`NOT_MEASURED` | 同上 |
| `entry_missing` | 空串、空白、`NA`、`N/A`、`na`、`n/a`、`NULL`、`null`、`None`、`?`、`-999`、`-999.0`、`-9999`、`#N/A`（注：正的可解析数值 9999 不按缺失哨兵处理，先进入数值解析与量程判定，超出 `valid_range` 时标 `invalid_range` 并保留原值）、`nan`、`NaN` | 同上 |
| `true_zero` | 无词表；由 `zero_is_valid` 决定 | — |

**词表外取值不会被静默处理**：写进 `result.json` 的 `unmapped_tokens.tokens`（token → 出现次数）与 `flags` 的 `unmapped_tokens:N`，`qc_report.json` 里附前 50 条原始行样例。这是词表外取值的统一兜底处理。

## 4. 指标与量纲（`rules.analytes`，共 11 个）

| 指标 | 标准单位 | LOD | 有效范围 | `zero_is_valid` |
|-|-|-|-|-|
| PH | — | 未设（`null`） | 见 rules | false |
| NO3-N | mg-N/L | 0.05 | 见 rules | false |
| NH4-N | mg-N/L | 0.02 | 见 rules | false |
| TP | mg/L | 0.01 | 见 rules | false |
| COD | mg/L | 2.0 | 见 rules | false |
| TSS | mg/L | 1.0 | 见 rules | true |
| CU | ug/L | 0.1 | 见 rules | false |
| PB | ug/L | 0.05 | 见 rules | false |
| ZN | ug/L | 0.2 | 见 rules | false |
| EC | uS/cm | 未设（`null`） | 见 rules | false |
| TURB | NTU | 0.1 | 见 rules | true |

指标名同义词表（`key_normalization.analyte.alias`）已收录：硝酸盐氮/NO3、氨氮/NH4、总磷/TOTALP、化学需氧量/CODCr、悬浮物/SS、铜、铅、锌、电导率/COND、浊度/TURBIDITY、酸碱度。

**指标名不在表内**：`status=unmapped_analyte`，该行不进 clean 表直接进 rejects，不做任何猜测性换算。若实际输入的指标集与本表不同，这是最先失效的一环。

## 5. 单位换算

`rules.unit_aliases` 收录 mg/L、ug/L、μg/L、mg-N/L、ppm、ppb、NTU、uS/cm 等写法及倍率。无法识别的未知单位保留原值与原单位，`status=ok`、`unit_status=ok`，写 `qc_flags=unit_unknown_kept_raw|unit_basis=observed_unconverted|unit_converted=false`，`qc_report.anomalies.unit_unknown_kept_rows` 计数；单位可识别但基质量纲不兼容（如干重 `mg/kg dw` 对水样 mg/L）沿用 `excluded_unit`，该行不参与统计，`qc_report.unmapped_tokens` 不覆盖这一项，而是 `anomalies.excluded_unit_rows`。

## 6. 主键归一化

| 键 | 规则 |
|-|-|
| `sample_id` | 去空白、转大写、去内部空格；`^S[-_ ]?0*(\d+)$` → `S-\1` |
| `analyte` | 去空白、转大写、走别名表 |
| `replicate` | 去空白、转大写，空值默认 `R1` |

同一样品号映射到多个原始写法时记 `key_normalization_conflicts`，不静默取其一。

## 7. 已知的假设风险排序

如果实际输入与下列假设不符，按以下顺序失效：

1. **指标集合不同**（第 4 节）→ 全部行 `unmapped_analyte`，输出 0 行，`status=ok` 但 clean.csv 空；
2. **缺失词表缺项**（第 3 节）→ 不致命，落 `unmapped_tokens`，但四态统计会偏向 `not_measured`；
3. **LOD 与 `zero_is_valid` 不同**（第 4 节）→ 真零与未检出互相错判，`value` 列的 0 会被误当非检出；
4. **表名不同**（第 1 节）→ 直接 `status=failed`；
5. **列名不同**（第 2 节）→ 四级匹配多半能接住，接不住时低置信告警。

前 1、3 两项若与实际输入不符，清洗结果会明显受影响；对应风险记录见 `audit/scorecard.csv` 与 `SUBMISSION.md` 的已知边界说明。