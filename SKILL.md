---
name: research-data-cleaning
description: 清洗带编码、单位、缺失、重复、跨表故障的科研汇总表，产出可复跑的 clean.csv、字段级 qc_report.json 与一致性校验结果；适用于实验室/论文附表转录数据的清洗与核对。
---

# research-data-cleaning

## 最小可执行路径

```
python scripts/clean_pipeline.py --input-dir /input --output-dir /app/output --rules rules/rules.yaml
```

参数：`--input-dir`（csv/tsv/txt/xlsx 或 pdf/图片，自动探测）｜`--output-dir`｜`--rules`。产物 9 个：`clean.csv, rejects.csv, decisions.csv, qc_report.json, schema.json, manifest.json, rules_snapshot.yaml, run.jsonl, result.json`。依赖 `pandas>=2.2,<4`、`PyYAML>=6`。仓库地址见根目录 `GITHUB_URL.txt`。

先看 `result.json`：`status` 只允许 `ok / partial / failed`，失败出口也按 `case.json` 的 `output_contract` 补齐必填字段与类型；`flags` 含 `quality_report_mismatch`、`unmapped_tokens` 等时到 `qc_report.json` 对应段核对。PDF/图片抽取路径、行数、置信度写在 `extraction`。

## 输入

必需：`measurements.csv|tsv|xlsx` 或 `measurements.pdf`（含 sample_id / analyte / value_raw / unit_raw / measure_date / method / replicate / batch）与 `case.json`（`case_id`，可选 `output_contract`）。

建议同时提供：`lab_register.csv`、`quality_report.md`、`task.md`、`data_dictionary.md`、`qc_rules.md`、`work_order.md`。缺 `case.json` 时用内置默认 schema 并在 result.json 声明字段清单。

## 主流程

1. 读 `case.json` 与任务说明，确认输出契约与验收口径。
2. 将字段语义、单位、检出限、量程落进 `rules/rules.yaml`，不略过规则落盘。
3. 探测：`python scripts/io_probe.py --path <file>`（编码/分隔符/BOM/列数）；目录级形态由主管线自动完成。
4. 跑主管线：`python scripts/clean_pipeline.py --input-dir /input --output-dir /app/output --rules rules/rules.yaml`。
5. 一致性回读：`python scripts/consistency_check.py --output-dir /app/output --rules rules/rules.yaml`；`--negative-test` 做定向篡改拦截验证。
6. 契约校验：`python scripts/contract_guard.py --case /input/case.json --result /app/output/result.json`；缺字段或类型不符返回非零。
7. 合规检查：`python scripts/compliance_check.py --root <包根>`。
8. 以上全过才把 `status=ok` 当作可交付。

## 输出

| 文件 | 内容 |
|-|-|
| `clean.csv` | 清洗表：保留 `row_index`、`value_raw`、标准单位 `value`、`missing_level`、`qc_flags`、`status` |
| `rejects.csv` | 剔除行与原因：`structural_note_row / empty_row / duplicate_secondary` |
| `qc_report.json` | 字段缺失率、缺失分级、异常组、重复组与去重键、单位换算、日期转换、跨表未匹配、质量报告对账、`cleaning_decisions` 五类 before/after |
| `decisions.csv` | 逐行 22 列决策表：主键/值/缺失/单位/异常/日期/去重/最终决策与原因 |
| `schema.json` | 编码、分隔符、BOM、列名映射、表头单位 |
| `manifest.json` 等 | 输入/规则 sha256、依赖版本、日志、规则快照、`result.json` |
| `result.json` | 契约化汇总；另含 `input_inventory` 原始输入清点 |

`missing_level` 只取：`observed / true_zero / below_lod / not_measured / entry_missing / unknown / invalid_range`；`invalid_range` 表示可解析数值超量程，保留原值并标 `qc_flags=invalid_range|out_of_range`。`unit_status`（`ok/unresolved/incompatible`）与 `outlier_action`（`retain/cap/exclude`）不混入缺失程度。

两条硬约束：不做缺失/无效源值插补（`below_lod` 只标 `censored_not_imputed`，`value_stat_lower` 默认不产出；仅工单显式要求时 `--emit-stat-lower` 产出 `value_stat_lower_derived_for_summary_only`）；批次中位数填补默认关闭，仅 `--allow-impute` 启用。

## 失败与降级要点

| 情形 | 处置 |
|-|-|
| 空表/仅表头 | `status=partial`，`findings` 含 `empty_input_table`，输出空表与说明 |
| PDF/图片抽取失败或分隔符识别失败 | `status=failed`，`findings` 写 `input_format_unreadable`/恢复开关；`result.json` 仍契约合法 |
| 损坏 CSV / 二进制污染 / 非法 NUL | `status=failed`，`run.jsonl` 记错误，不输出空表冒充成功 |
| UTF-16 文本 | 含 BOM 或 NUL 分布规律的无 BOM UTF-16-LE/BE 均可读；不规则 NUL 判 `binary_content` |
| 单位无法识别 | 行保留且 `status=ok`、`unit_status=ok`、`value` 保留原数值、`unit` 保留原单位，写 `qc_flags=unit_unknown_kept_raw\|unit_basis=observed_unconverted\|unit_converted=false`；不猜测换算 |
| 单指标全列缺失 | 不中断，该指标标 `entry_missing` |
| 主键冲突/日期歧义 | 冲突记 `qc_report.key_normalization_conflicts` 并按优先级去重；日期歧义标 `date_ambiguous` 不猜 |
| 表头完全无法识别 | 不猜 key，保留全部行并标 `unknown_analyte|dedup_skipped_key_unresolved` |
| 登记表缺失/大量未匹配 | 跳过对齐或保留行并标 `key_unmatched_left`，不静默丢弃 |
| 只读输入 | 仅读输入、不写输入目录，正常产出 |

保守模式公式：`input_confidence = 0.5*必需列命中率 + 0.3*单位可解析率 + 0.2*(1-未收录指标占比)`；单位无证据取 0.5 中性值；参考信号写入 `reference_signals` 供复核；仅当核心列缺失（必需列<0.6 或缺失 sample_id/analyte/value_raw 等关键列）或数值无法恢复时触发 `requires_review`、对外 `status=partial`。字典外指标、未知单位但数值完整保持 `status=ok`，写 `dictionary_outside_analyte`、`unit_basis=observed_unconverted`、`unit_unknown_kept_raw`、`unit_converted=false` 等 flags 与 uncertainties，不因词表覆盖低降级。完整边界表、保守模式细则与审计说明见 `USAGE.md`、`references/notes.md` 与 `LIMITS.md`。

## 自查方法

```
python selftest/run_selftest.py
python selftest/fault_injection.py     # 13 类故障，含无 BOM UTF-16 与只读输入
python selftest/input_shapes.py
python selftest/quality_rating.py
python selftest/baseline_compare.py
python selftest/goldless_run.py
python scripts/assertions_check.py     # 7/7
python scripts/compliance_check.py --root .
```

干净解压副本可直接运行；夹具缺失时由 `build_mock_cases.py` 自动重建到临时目录，不依赖包外目录。全部返回 0 且无生成物残留才算可用。质量覆盖与自测说明见 `RUBRIC.md`；数值口径见 `references/`，脚本与完整边界表见 `USAGE.md`。