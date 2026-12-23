# USAGE

## 一、干净解压后先跑这两条

```
python scripts/clean_pipeline.py --input-dir examples/case-minimal/input --output-dir out
python selftest/use_cases.py
```

第一条跑包内最小用例（双表，8 行），stdout 一行 `{"status": "ok", ...}`，退出码 0；第二条现场生成三个代表用例（多表关联、脏数据+GB18030 编码、空输入）并逐条比对期望值，退出码 0 表示三个都过。

三条命令可复算主要自测与脚本基线数字：

```
python selftest/use_cases.py
python selftest/baseline_compare.py
python selftest/fault_injection.py
```

`baseline_compare.py` 默认把脚本基线对照报告写到包根 `gain_report.json`（`--report` 可改路径）；夹具目录 `selftest/fixtures` 不存在时会自动调用 `selftest/build_mock_cases.py` 现场生成，因此给命令即可复算，不依赖包外目录。运行中间产物在 `selftest/fixtures`、`selftest/gain_runs`，compliance 检查将其列为生成物目录，不计入包内文件清单。

## 二、准备输入目录

```
input/
  measurements.csv        必需，主表
  lab_register.csv        建议，登记表
  case.json               建议，含 case_id 与可选 output_contract
  task.md                 建议，验收口径
  data_dictionary.md      建议
  qc_rules.md             建议
  work_order.md           建议
```

## 三、把文档里的规则落到 rules.yaml

参考 `references/data_dictionary_template.md` 逐项填写，重点四块：指标量程与 LOD、单位换算、缺失写法、去重优先级。

## 四、运行

```
python scripts/clean_pipeline.py \
  --input-dir input \
  --output-dir output \
  --rules rules/rules.yaml
```

参数：

| 参数 | 默认 | 说明 |
|-|-|-|
| --input-dir | /input | 输入目录 |
| --output-dir | /app/output | 输出目录，已存在则覆盖同名文件（幂等） |
| --rules | 包内 rules/rules.yaml | 规则文件 |

返回：标准输出一行 `{"status": "...", "case_id": "..."}`，退出码 0（ok/partial）或 1（failed）。

## 五、校验

```
python scripts/consistency_check.py --output-dir output --rules rules/rules.yaml
python scripts/contract_guard.py --case input/case.json --result output/result.json
python scripts/compliance_check.py --root .
```

| 脚本 | 参数 | 返回 | 退出码 |
|-|-|-|-|
| consistency_check | --output-dir, --rules | `{status, checked, failed}` + consistency.json | 0 通过 / 1 不一致 |
| contract_guard | --case, --result, --log | `{status, missing}` + contract_report.json | 0 / 2 缺字段 / 3 契约不可解析 |
| compliance_check | --root, --report, --include-generated | `{status, files, total_bytes, failed}` | 0 / 1 |

## 六、最小示例

输入（`examples/case-minimal/input/measurements.csv`，8 行演示数据）：

```
sample_id,analyte,replicate,value_raw,unit_raw,measure_date,method
S-001,COD,R1,42.5,mg/L,2023-06-15,重铬酸钾法
S-002,COD,R1,<2,,2023-06-15,重铬酸钾法
S-003,COD,R1,-999,,2023/6/15,重铬酸钾法
S-004,COD,R1,0.0355,g/L,45092,重铬酸钾法
S-001,Cu,R1,0.0123,mg/L,2023年06月15日,ICP-MS
```

调用：

```
python scripts/clean_pipeline.py --input-dir examples/case-minimal/input --output-dir examples/case-minimal/output
```

真实输出（`examples/case-minimal/output/clean.csv`，此处为节选，完整文件在同目录）：

| sample_id | analyte | value_raw | unit_raw | value | unit | missing_level | status |
|-|-|-|-|-|-|-|-|
| S-001 | COD | 42.5 | mg/L | 42.5 | mg/L | | ok |
| S-001 | Cu | 0.0123 | mg/L | 12.3 | ug/L | | ok |
| S-002 | COD | `<2` | | | mg/L | below_lod | ok |
| S-003 | COD | -999 | | | mg/L | entry_missing | ok |
| S-004 | COD | 0.0355 | g/L | 35.5 | mg/L | | ok |
| S-004 | Cu | 0.0088 | mg/L | 8.8 | ug/L | | ok |

这一组输出说明四件事：0.0123 mg/L 被换算成 12.3 ug/L；`<2` 判为低于检出限、值留空、统计替代值 1；`-999` 判为录入缺失；0.0355 g/L 被换算成 35.5 mg/L。示例中的"注：…"行进了 `rejects.csv`（reason=structural_note_row）。

> 上述输出由本包真实运行产生，不是手写示意图；同目录下 `result.json`、`qc_report.json`、`consistency.json`、`contract_report.json` 均可对照。

## 七、运行时目录约定

默认输入目录为 `/input`、输出目录为 `/app/output`，技能入口说明为 `/app/submission/SKILL.md`。
把包放在 `/app/submission`，直接：

```
python /app/submission/scripts/clean_pipeline.py
python /app/submission/scripts/consistency_check.py --output-dir /app/output
python /app/submission/scripts/contract_guard.py --case /input/case.json --result /app/output/result.json
```

默认参数已指向 `/input` 与 `/app/output`，不用额外传参。

## 八、只看某一步

```
python scripts/io_probe.py --path input/measurements.csv     # 只看编码与分隔符探测
python selftest/evaluate.py --case-dir <夹具目录> --output-dir <产物目录>   # 只看与金标准的差距
```

## 九、完整边界表、清洗语义与保守模式细则

### 9.1 边界处置表

| 情形 | 处置 |
|-|-|
| 空表（只有表头/零字节） | `status=partial`，`findings` 加 `empty_input_table`，输出空表与说明 |
| 输入是 PDF/图片且抽取失败 | `status=failed`，`findings` 加 `input_format_unreadable`，`extraction` 列出尝试工具；不输出空表冒充结果 |
| 抽取成功但置信度 < 0.6 | 照常产出，`extraction.notes` 提示表头与列切分可能不准，需人工核对 `_extracted/` |
| 单指标全列缺失（全部值标记缺失） | 不中断；该指标全部标 `entry_missing`，缺失率反映真实值 |
| 全 TEXT / 损坏 CSV / 二进制污染 | 无法解析则 `status=failed`，`run.jsonl` 记 `pipeline_error`，`result.json` 仍按契约保持合法 |
| UTF-16 文本（Excel 导出「Unicode 文本」） | 有 BOM 按 UTF-16 解；无 BOM 但 NUL 在奇位/偶位规律分布时按 `utf-16-le`/`utf-16-be` 解，schema 记 `utf16_without_bom=true` 与 `encoding_source=nul_pattern`；不规则 NUL 判 `binary_content` |
| 单位无法识别（如 `mystery_unit`） | 行保留，`status=ok`、`unit_status=ok`、`qc_flags=unit_unknown_kept_raw\|unit_basis=observed_unconverted\|unit_converted=false`、`missing_level=observed/true_zero`，`value` 与原单位保留，不猜测换算 |
| 单位可识别但基质量纲不兼容（如干重 mg/kg dw 对水样 mg/L） | 沿用旧口径 `status=excluded_unit`、`unit_status=incompatible`、`qc_flags=unit_incompatible`，`value` 留空并保留原文与原因 |
| 表头完全无法识别 | 不猜 key，保留全部行并标 `unknown_analyte\|dedup_skipped_key_unresolved`；`qc_report.dedup_status=skipped_key_unresolved` |
| 分隔符识别不出（全角标点等） | `status=failed`，`extraction.recovery` 给出 `--delimiter-hex FF1B`、`--delimiter '；'`、`--single-column-ok` 三个口子 |
| 合法单列表（长表/键值对/日志） | 加 `--single-column-ok` 放行；不加被守卫拦住是有意的保守选择 |
| 单位写在列名里 | 拆列名得到单位；仅量纲兼容时采用，否则回退默认单位并标 `header_unit_inapplicable` |
| 主键冲突 / 日期歧义 | 冲突记入 `qc_report.key_normalization_conflicts` 并按去重优先级保留一条；日期歧义保留原值、标 `date_ambiguous`、不猜 |
| 登记表缺失 | 跳过对齐；batch/matrix/site/lab 只在该列非空率为零时不产出，源表有值就保留 |
| 缺 case.json | 用内置默认 schema，contract_guard 以 `default_schema` 通过 |
| 只读输入 | 管线只读输入；不得在输入目录写文件，输出写到独立 output 目录 |
| 大量未匹配主键 | 两侧清单进 qc_report，行保留并标 `key_unmatched_left`，不静默丢弃 |
| 超出 `valid_range` 数值（如 TP=9999） | 可解析数值先做量程判定：`missing_level=invalid_range`，`qc_flags` 含 `invalid_range\|out_of_range`，保留 `value_raw` 与 `value` 供复核 |

### 9.2 异常值与缺失语义

`missing_level` 只取 `observed / true_zero / below_lod / not_measured / entry_missing / unknown / invalid_range`，除 `unknown` 外各态必须非空，不允许用空串顶替。`unit_status`（`ok/unresolved/incompatible`）与 `outlier_action`（`retain/cap/exclude/空`）是性质列，不混入缺失程度。

异常值双轨判定：物理上下限量程命中说明超量程；组内分布用 IQR（k=3）与 MAD 稳健 z 值（阈值 3.5）双指标。命中后按 `rules.yaml` 的 `outlier_detection.action`：`retain` 保留原值 / `cap` 盖帽到边界 / `exclude` 置空并入 `rejects.csv`；依据写入 `outlier_action` 与 `qc_report.outliers`。

### 9.3 保守模式与置信度

```
input_confidence = 0.5 * 必需列命中率 + 0.3 * 单位可解析率 + 0.2 * (1 - 未收录指标占比)
```

单位无证据（没有 `unit_raw` 或整列为空）取 0.5 中性值。公式结果与单维参考信号（unit_parseable_rate、unknown_analyte_rate 等）写入 `reference_signals` 供复核；仅在核心列缺失（必需列命中率 < 0.6 或缺失 sample_id/analyte/value_raw 等关键列）或数值无法恢复时进入保守模式并写 `requires_review`、对外降级为 `partial`。字典外指标保留可解析数值并写 `unit_basis=observed_unconverted`、`unit_converted=false`，未知单位保留原单位与原值并写 `unit_unknown_kept_raw`、`unit_basis=observed_unconverted`、`unit_converted=false`，不判物理量程与 LOD（输入规则给出时按输入规则判）；字典外但数值完整时 `status=ok` 并写入 `dictionary_outside_analyte`、`unit_basis=observed_unconverted` 等 flags、findings 与 uncertainties，不因词表覆盖低把整单降为 partial。

入口 try/except 兜底：任何未捕获异常都落最小 `result.json`（`status=failed`、`findings.code=uncaught_exception`、`errors_detail.trace` 前 20 行），保证失败也有合法产物。

## 十、版本补充说明

- 无 BOM UTF-16-LE/BE 在 NUL 奇偶分布规律时按 `encoding_source=nul_pattern` 识别，`schema.json#probes[].utf16_without_bom=true`；NUL 分布不规律的二进制仍显式失败。`LIMITS.md` 与 `SKILL.md` 表述一致。
- 未收录指标占比先用 `key_normalization.analyte.alias` 归一，再对照 `analytes` 字典，合法中文别名不再触发保守模式误降级；在保留 LOD/不插补说明的前提下，可正常清洗的输入恢复 `status=ok`。
- `selftest/fault_injection.py` 扩为 13 类故障（含无 BOM UTF-16 与只读输入）；`GITHUB_URL.txt` 为第 50 个文本文件，首行指向公开仓库；版本与发布信息以 `CHANGELOG.md` 和仓库 main 分支为准。
- v0.8.9 统一了文档与自测文案口径，并更新版本引用与脚本基线报告字段；不涉及清洗脚本、规则、输出契约或阈值。
- v0.8.11 修复 JSON 别名数组与列表字符串解析、字段级多来源 field_sources 记录（含规则项与优先级）、未知单位 unit_basis 留痕，并同步边界文档；原有稳健性回归扩为 8 条。
- v0.8.10 增加输入表自动发现与动态规则吸收（data_dictionary / qc_rules / work_order / case.json 规则段）、字典外指标与未知单位保留回退、通用单位换算表及 5 条稳健性回归；既有四级缺失、不插补、去重与日期不猜测规则保持不变。
