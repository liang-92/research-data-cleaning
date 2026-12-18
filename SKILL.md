---
name: research-data-cleaning
description: 清洗带编码、单位、缺失、重复、跨表故障的科研汇总表，产出可复跑的 clean.csv、字段级 qc_report.json 与一致性校验结果；适用于实验室/论文附表转录数据的清洗与核对。
---

# research-data-cleaning

## 最小可执行路径（先跑这三行，跑通再读后面）

```
python scripts/clean_pipeline.py --input-dir /input --output-dir /app/output --rules rules/rules.yaml
# 参数：--input-dir 输入目录（csv/tsv/txt/xlsx 或 pdf/图片，自动探测）｜--output-dir 输出目录｜--rules 规则文件
# 产物：/app/output/{clean.csv, rejects.csv, decisions.csv, qc_report.json, schema.json, manifest.json, rules_snapshot.yaml, run.jsonl, result.json}（共 9 个）
```

依赖：`pandas>=2.2,<4`、`PyYAML>=6`（pandas 2.2.3 与 3.1.2 各跑过全量自测；3.x 的 str dtype 缺失值不再是 "nan" 字符串，文本统计与排序统一走 `text_series()`）。

跑完先看 `result.json` 的 `status` 与 `flags`：`status=ok` 且 `flags` 里只有 `do_not_impute:on`、`stat_lower:off` 属正常；出现 `schema_low_confidence`、`unmapped_tokens`、`quality_report_mismatch` 时按 `qc_report.json` 对应段落核对。`status=failed` 表示输入不是可读表格（PDF/图片抽取也没成功）或输出契约要求的失败出口，result.json 仍按 `case.json` 的 `output_contract` 补齐必填字段与合法枚举（ok/partial/failed）；

输入是 PDF 或扫描图时会自动走抽取（pdf-text-tool → pdftotext → pypdf/PyMuPDF，取不到文本层再走 OCR）。走了哪条路、抽到几行几列、置信度多少，全写在 `result.json` 的 `extraction` 段。

## 适用场景

实验室汇总表、论文附表转录版、监测数据台账这类"表结构已知但被存储与编码故障污染"的清洗任务。典型症状：编码非 UTF-8、分隔符不统一、单位写在列名或值里、缺失值有 -999/NA/`<LOD`/空白等多种写法、样品号大小写与空格不一致、表里混着脚注与合计行、主表与登记表主键对不齐。

## 不适用

- 原始仪器导出文件（色谱、质谱原始谱图、二进制专有格式）——本技能只处理表格。
- 没有数据字典或 QC 规则、也无法从上下文确定量纲与检出限的场合；此时只能输出"待人工确认"清单。
- 需要推断总体统计量、做插值重建时间序列、做机器学习填补的任务。

## 输入

平台约定：`/input` 输入，`/app/output` 输出。

必需：
- `measurements.csv|tsv|xlsx` 或 `measurements.pdf`（版面表格）：待清洗主表，含 sample_id / analyte / value_raw / unit_raw / measure_date / method / replicate / batch。
- `case.json`：含 `case_id`，可选 `output_contract`（决定 result.json 必须有哪些字段）。

强烈建议同时提供：
- `lab_register.csv`：样品登记表（batch / matrix / site / sampling_date / lab）。
- `quality_report.md`：质量报告汇总数字（analyte / metric / value），会与清洗表逐条对账。
- `task.md`、`data_dictionary.md`、`qc_rules.md`、`work_order.md`：字段含义、单位、检出限、允许的填补规则、验收要求。

## 处理步骤

1. 读 `case.json` 与 `task.md`：确认 case_id、输出契约、验收口径；没有 case.json 时按内置默认 schema 走并在 result.json 声明字段清单。
2. 读 `data_dictionary.md` 与 `qc_rules.md`：把字段语义、单位、检出限、量程落到 `rules/rules.yaml`。**不允许跳过这一步直接写通用脚本**——规则没落盘，后面所有判断都无依据。
3. 探测：单文件用 `python scripts/io_probe.py --path <file>`（编码/分隔符/BOM/列数，不假设 UTF-8+逗号）；目录级形态（csv/pdf/xlsx）由 `scripts/input_probe.py` 在主管线内自动完成。
4. 跑主管线（形态探测与抽取也在这一步内部完成）：`python scripts/clean_pipeline.py --input-dir /input --output-dir /app/output --rules rules/rules.yaml`。
5. 一致性回读：`python scripts/consistency_check.py --output-dir /app/output --rules rules/rules.yaml`。把报告里的每个数字从 clean.csv 重算一遍，逐行核对 `decisions.csv` 与 `qc_report.cleaning_decisions`，并对质量报告声明值独立重算；不一致返回非零。负例自证可加 `--negative-test`（5 类定向篡改应全部被拦）。
6. 契约校验：`python scripts/contract_guard.py --case /input/case.json --result /app/output/result.json`。缺字段或类型不符返回 2。
7. 包合规：`python scripts/compliance_check.py --root <包根>`。文件数、体积、文本性、凭证、frontmatter。
8. 4/5/6 全过才把 status 当 `ok`，否则按"失败与降级"处理。

## 输出

| 文件 | 内容 |
|-|-|
| clean.csv | 清洗后数据，保留 `row_index` 原始行号、`value_raw` 原值、`value` 标准单位值、`missing_level`、`qc_flags`、`status` |
| rejects.csv | 被剔除的行及原因（structural_note_row / empty_row / duplicate_secondary） |
| qc_report.json | 字段级缺失率、四级缺失计数、异常组、重复组与去重键、单位换算行数、日期转换计数、跨表未匹配两侧清单、`report_vs_clean` 对账、`unmapped_tokens` 台账；`cleaning_decisions` 按五类清洗处理给出 before/after 汇总账 |
| decisions.csv | 逐行清洗决策表（唯一 `decision_id`，22 列）：主键归一前后、值 before/after、缺失分级、单位换算、异常处置、日期归一、去重与 `final_decision`，并给出决策原因 |
| schema.json | 编码/分隔符/BOM 探测结果、列名映射命中率、表头拆出的单位 |
| manifest.json 等 4 个 | 输入与规则 sha256、依赖版本、逐步日志、规则快照、契约化汇总 result.json |

`result.json` 另有 `input_inventory` 段：表头原文与列数、每列出现过的非数值 token 及频次、单位字符串集合、分隔符判定结果、行列数。这一段不做任何归一化，用途是让读者核对"系统确实读到了这些输入"，即使清洗规则判错也能看出输入形态没被漏读。

`missing_level` 显式枚举，**只表达缺失程度，不混其他维度**：`observed`（有观测值）/ `true_zero`（真零）/ `below_lod`（低于检出限）/ `not_measured`（未测）/ `entry_missing`（录入缺失）/ `unknown`（无法判定）/ `invalid_range`（可解析数值但超出量程，保留原值并标 `qc_flags=invalid_range|out_of_range` 供复核，不当作缺失哨兵）。除 `unknown` 外各态必须非空；`unknown` 只用于判不出来的行，不允许用空串顶替。**各态不得合并**。

另有两列记录性质而非缺失程度：`unit_status`（`ok`/`unresolved`/`incompatible`）表达单位能否换算，`outlier_action`（`retain`/`cap`/`exclude`/空）表达异常值的处置。单位无法识别时 `missing_level` 保持 `observed`，只在 `unit_status=unresolved` 与 `qc_flags` 里体现——不要把它写成 `unknown`，否则下游按缺失过滤会把"单位问题"当"缺失"处理。

异常值按双轨判定，两条都留依据：物理上下限（`rules.yaml` 里每个指标的 `valid_range`）命中说明超量程；组内分布用 IQR（k=3）与 MAD 稳健 z 分数（阈值 3.5）双指标，标出偏离但不直接判错。命中后按 `rules.yaml` 的 `outlier_detection.action` 三选一：`retain`（判为有效观测，保留原值）/ `cap`（盖帽到量程边界）/ `exclude`（判为设备故障，`value` 置空并入 `rejects.csv`）。处置与依据写进 `outlier_action` 列与 `qc_report.json` 的 `outliers` 段。三分支不是纸面约定：`selftest/input_shapes.py` 的 S7 用同一份数据只改 `action`，逐支验证 retain 留原值、cap 压低、exclude 清空。

两条硬约束，来自题面的 "Do not infer population statistics or impute missing/invalid source values"：

1. **不做任何替代或填补**。`below_lod` 只打 `censored_not_imputed` 标记，`value` 留空；`value_stat_lower` 这一列默认不产出。只有清洗工单明确要求"汇总口径需要左截断替代"时才加 `--emit-stat-lower`，此时列名为 `value_stat_lower_derived_for_summary_only`，名字里就写明它不是观测值。
2. **批次中位数填补默认关闭**。`--allow-impute` 才会执行；不加时 `run.jsonl` 记 `impute_allowed=skipped`，原因写 `do_not_impute_by_task_rule`。

## 失败与降级

| 情形 | 处置 |
|-|-|
| 空表（只有表头） | status=`partial`，findings 加 `empty_input_table`，输出空表与说明，等待补数据 |
| 输入是 PDF/图片且抽取失败 | status=`failed`，findings 加 `input_format_unreadable`，`extraction` 段列出尝试过的工具；不输出空表冒充结果；失败出口同样按 output_contract 补齐必填字段与合法枚举 |
| 抽取成功但置信度 < 0.6 | 照常产出，`extraction.notes` 提示表头与列切分可能不准，需人工核对 `_extracted/` |
| 单指标全列缺失 | 不中断；该指标全部标 `entry_missing`，缺失率反映真实值 |
| 编码乱码 / 二进制污染 | io_probe 尝试 BOM 与候选编码；仍不可解析则 status=`failed`，run.jsonl 记 `pipeline_error`，result.json 仍保持合法 |
| UTF-16 文本（Excel 导出「Unicode 文本」） | 先看 BOM（`FF FE`/`FE FF`）按 UTF-16 解；无 BOM 但 NUL 在奇位或偶位呈规律分布，同样按 UTF-16 处理。只有真二进制才判 `binary_content`，不因为"含 NUL"就误杀最该洗的一类输入 |
| 单位无法识别（如 mg/kg dw） | 该行 `status=excluded_unit`、`qc_flags=unit_unknown\|unit_unresolved`，`missing_level` 保持 `observed`，`unit_status=unresolved`，不参与统计，不做猜测换算。`value` 必须留空（填原值会被下游当成已换算值，是量纲错误），但 `value_display` 回填原文与单位，形如 `47.199164 mg/kg dw（unit_unresolved，未换算）`——行在、原值在、原因在，"没值"和"单位不认识"不能看起来一样 |
| 表头完全无法识别 | 不猜 key，全部行保留并标 `unknown_analyte\|dedup_skipped_key_unresolved`；`result.json.flags` 出现 `dedup_skipped_key_unresolved:approx_duplicate_groups=N,rows=M`，`qc_report.dedup_status=skipped_key_unresolved`，近似重复组只报量级不删行 |
| 分隔符识别不出（全角标点等） | `status=failed`，`extraction.recovery` 给三个口子：首选 `--delimiter-hex FF1B`（码位，不受终端编码影响）、其次 `--delimiter '；'`、或 `--single-column-ok`（表本来就是单列时） |
| 合法单列表（长表/键值对/日志） | 加 `--single-column-ok` 放行；不加会被守卫拦住，这是有意的保守选择 |
| 单位写在列名里 | 拆列名得到列级单位；只有与指标量纲兼容时才采用，否则回退默认单位并标 `header_unit_inapplicable`（避免把 pH 判成单位不兼容） |
| 主键冲突 / 日期歧义 | 冲突记入 `qc_report.key_normalization_conflicts` 并按去重优先级保留一条；日期歧义保留原值、标 `date_ambiguous`、不猜 |
| 登记表缺失 | 跳过对齐；batch/matrix/site/lab 只在"该列非空率为零"时才不产出，源表本来有值就保留，其余照常，不中断 |
| 缺 case.json | 用内置默认 schema，contract_guard 以 `default_schema` 通过 |
| 大量未匹配主键 | 两侧清单进 qc_report，行保留并标 `key_unmatched_left`，绝不静默丢弃 |

## 自查方法

    python selftest/build_mock_cases.py --out ../_evidence/fixtures_A  # 首次运行先造夹具：一条命令、种子固定、可复现，不依赖任何外部数据
    python selftest/run_selftest.py        # 3 夹具 × 3 次，要求 9/9、值准确率与四态准确率 1.0
    python selftest/fault_injection.py     # 11 类故障，要求 11/11（空表、仅表头、编码、主键冲突、日期不可解析等）
    python selftest/input_shapes.py        # 11 项：图片 fail / PDF 抽表 / xlsx 抽表 / 跨表单位千倍 / 相似不同批 / 报告对账 / 异常三选一 / 分隔符单列必须拦 / 分隔符三种写法 / case.json 宽松读 / UTF-16 中文明清
    python selftest/schema_portability.py  # 四类表头与哨兵变体 11 条断言，含"非检出 value 全 NULL、无 0 污染"
    python selftest/independent_recompute.py  # 不复用主代码的第二实现，逐键比对四态（3540 键 0 差异）
    python selftest/quality_rating.py      # 加载/不加载 Skill 质量对照 + 五类清洗审计 + 质量报告重算与负例
    python selftest/goldless_run.py        # 确认主链路不依赖 gold/truth，删掉金标准也照常产出
    python selftest/confidence_sweep.py    # 置信度三点实跑（0.55/0.60/0.65），验证触发、字段、status 联动
    python scripts/assertions_check.py      # 把本文所有"不产出/仅/必须/一律"逐条对账，7/7

全部返回 0 才算这一版可用。`baseline_compare.py` 用于和 naive 基线对照，`quality_rating.py` 给四项质量分并输出 `cleaning_audit`（五类 before/after、50/50 声明值重算、15/15 负例拦截）。完整五维差距审计与公开来源调研记录见 `RUBRIC.md`。数值口径见 `references/`，脚本明细见 `USAGE.md`。

## 保守模式与置信度

`input_confidence` 不是一个拍出来的数，三项权重写死并随结果落在 `result.json.conservative_mode.input_confidence_formula`，评审可按同一公式复算：

    input_confidence = 0.5 * 必需列命中率 + 0.3 * 单位可解析率 + 0.2 * (1 - 未收录指标占比)

单位可解析率在"没有 unit_raw 列或整列为空"时取 **0.5 中性值**——这项没有证据，既不算满分信任也不算零。`--conservative-threshold` 只挪触发点，不改判定逻辑。

**单维下限与加权和取或。** 加权平均会稀释单维塌陷：全命中但单位全废算出来是 0.7，全命中但指标全陌生算出来是 0.8，两者都不会触发，于是它会在一个单位全废的表上照常做单位换算。所以再加三条下限，任一成立即进保守模式：

    必需列命中率 < 0.6 ｜ 单位可解析率 < 0.5 ｜ 未收录指标占比 > 0.5

哪一维触发写进 `conservative_mode.triggered_by[]`（例如 `unit_parseable_rate=0.000<0.5`），不靠猜。加权和低于阈值时该字段写 `weighted_input_confidence=0.55<0.6`。

**review 与置信度同源。** 拉低 conf 的那几项，就是 `requires_review` 里出现的那几项，每条带 `source` 写明是哪一维。早先 review 只收"未映射列"，于是 conf=0.55 的例子里 review 只有 1 条，读的人会以为 0.55 只对应一个问题——两套逻辑各说各话比不写更误导。

**入口兜底。** `main` 外层有 try/except：任何未捕获异常都落一份最小 `result.json`（`status=failed`、`findings.code=uncaught_exception`、`errors_detail.trace` 前 20 行），退出码 0。"崩了也要留证"是结构保证，不靠人记得每个函数都初始化——上一版就是初始化顺序错了导致一个字节都没写出来。自证方式：设 `CLEAN_FORCE_BOOT_FAIL=1` 跑一次，能看到兜底产物。

`requires_review` 非空时对外 `status` 一律是 `partial`，不会报 `ok`。`ok` 只留给"该做的都做了且无保留"。

## 断言清单

本文里"不产出 / 仅 / 必须 / 一律"这类断言全部登记在 `assertions.json`，每条绑定一个可执行检查（`scripts/assertions_check.py`），任一为假即判该版不可用。文档与实现不符不是靠人眼发现的，是靠这张表挡住的。