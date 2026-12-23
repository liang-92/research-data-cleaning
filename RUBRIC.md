# 质量覆盖与自测说明 — 科研数据清洗

当前版本 **v0.8.11**。本文件面向使用者说明本包具备哪些可复算证据、如何复现，以及适用边界。版本与发布信息以 `CHANGELOG.md` 和仓库 main 分支为准，公开仓库地址见 `GITHUB_URL.txt`。

## 一、能力覆盖矩阵

| 能力项 | 本机可复算证据 | 验证命令（干净解压包根目录） | 对应文件与字段 |
|-|-|-|-|
| 清洗正确性 | 三固定夹具 `case-01-normal`、`case-02-boundary`、`case-03-fault` 自测 9/9 通过，`value_accuracy/level_accuracy/field_completeness` 均 1.0；`decisions.csv` 覆盖五类清洗逐行 before/after；质量报告声明值 50/50 条完成独立重算，偏差被 flags 识别；边界输入 11/11；schema 可移植性 11/11；独立第二实现 3540 键 0 差异 | `python selftest/run_selftest.py`；`python selftest/quality_rating.py`；`python selftest/fault_injection.py`；`python selftest/input_shapes.py`；`python selftest/schema_portability.py`；`python selftest/independent_recompute.py` | `scripts/clean_pipeline.py`、`scripts/consistency_check.py`、`selftest/test_report.json`、`selftest/fault_report.json`、`selftest/quality_report.json`、`selftest/independent_report.json`；`result.json` 的 `status`、`rows`、`findings`、`flags`、`missing_level_counts`、`reconciliation`、`outputs`、`evidence` |
| 脚本基线对照 | 同一批 3 个夹具、1188 个键上，朴素脚本与完整脚本同输入运行：人工改表行数 779 → 0，值正确率 0.378514 → 1.0，字段覆盖 0.133333 → 1.0，人工步骤 6 → 2，返工修订 2 → 0；四项质量对照 1.83 → 4.75；耗时在本机单次测量中高于朴素脚本（本包脚本更慢，如实保留，具体以 `gain_report.json` 为准） | `python selftest/baseline_compare.py`；`python selftest/quality_rating.py` | `baseline/baseline_naive.py`、`selftest/baseline_compare.py`、`gain_report.json`、`selftest/quality_rating.py`、`selftest/quality_report.json` |
| 可核查设计 | 规则外置 `rules/rules.yaml`（11 指标量程/LOD/零有效性、单位换算、四级缺失词表、3×IQR/MAD、去重优先级、日期策略），并可动态吸收输入目录的 data_dictionary / qc_rules / work_order / case.json 规则段并记录来源；五类清洗逐行决策表与汇总账；质量报告声明与清洗表双向独立重算；5 类定向篡改负例 15/15 拦截 | `python scripts/consistency_check.py --output-dir <运行目录> --negative-test`；`python selftest/quality_rating.py` | `rules/rules.yaml`、`scripts/clean_pipeline.py`、`scripts/consistency_check.py`、`selftest/quality_rating.py`、`qc_report.json#cleaning_decisions`、`result.json#reconciliation` |
| 稳定性与兼容性 | 三夹具 × 3 次运行 9/9 全过、字段完整率 1.0；稳健性回归 8/8（data.csv 最小输入、嵌套无 case.json、字典外 Glucose 指标与零值、qc_rules 零值 LOD、data_dictionary 动态规则、JSON 别名数组与外部 LOD/范围、多规则文档字段级 provenance、文档同步与内置规则回退）；一致性每例 113/109/109 条通过、0 失败；13 类故障注入 13/13；输入形态 11/11；无金标准运行 2/2；无 BOM UTF-16、GB18030、损坏文件、只读输入均有覆盖；契约守卫三形态通过 | `python selftest/run_selftest.py`；`python selftest/fault_injection.py`；`python selftest/input_shapes.py`；`python selftest/goldless_run.py`；`python scripts/contract_guard.py --case <case.json> --result <result.json>` | `scripts/contract_guard.py`、`scripts/io_probe.py`、`selftest/fault_injection.py`、`selftest/input_shapes.py`、`selftest/goldless_run.py`、`LIMITS.md` |
| 文档与交付 | 入口 `SKILL.md` 固定结构；`README.md`、`USAGE.md`、`CHANGELOG.md`、`LIMITS.md`、`RUBRIC.md`、`SUBMISSION.md`、`SCHEMA_ASSUMPTIONS.md`、`references/`、`audit/` 说明与断言表齐全；`assertions_check.py` 7/7 将文档断言绑到可执行检查；50 个文本文件、单文件 < 500KB、总 < 2MB、无二进制/符号链接 | `python scripts/assertions_check.py`；`python scripts/compliance_check.py --root .` | `SKILL.md`、`README.md`、`USAGE.md`、`RUBRIC.md`、`SUBMISSION.md`、`compliance.json`、`assertions.json`、`scripts/assertions_check.py` |

## 二、五类清洗处理在三固定夹具上的实测

来源：`selftest/quality_report.json → cleaning_audit.cases[]`，由 `selftest/quality_rating.py` 在临时目录现场运行生成。

| 案例 | 输入行 → 输出行 | 结构剔除 | 主键规范化行 / 冲突涉及样品数 / 左独有 / 右独有 | 缺失分级（observed / true_zero / below_lod / not_measured / entry_missing / imputed） | 单位换算行 / invalid_range / excluded_unit / 异常标记 | 日期有效 ISO 行 / 去重组 / 丢弃重复 | 质量报告声明检查 / 通过 / 偏差 | 一致性通过条数（含重算/决策） |
|-|-|-|-|-|-|-|-|-|
| case-01-normal | 536 → 528 | 2 | 528 / 16 / 2 / 1 | 472 / 6 / 18 / 10 / 22 / 0 | 135 / 3 / 2 / 35 | 525 / 6 / 6 | 18 / 18 / 0 | 113（42 + 16） |
| case-02-boundary | 137 → 132 | 2 | 132 / 3 / 0 / 0 | 117 / 2 / 4 / 3 / 6 / 0 | 35 / 1 / 1 / 11 | 131 / 3 / 3 | 16 / 16 / 0 | 109（38 + 16） |
| case-03-fault | 540 → 528 | 2 | 528 / 17 / 3 / 2 | 436 / 8 / 30 / 18 / 36 / 0 | 131 / 6 / 5 / 42 | 522 / 10 / 10 | 16 / 16 / 0（单独声明偏差被 flags 识别） | 109（38 + 16） |

每条逐行决策（含 `sample_id_raw→sample_id_norm`、`value_before→value_after`、`missing_before→missing_after`、`unit_before→unit_after`、`date_before→date_after`、`dedup_decision`、`final_decision`）写入每次运行的 `decisions.csv`；对应汇总账写入 `qc_report.json#cleaning_decisions`。

## 三、检查正反例口径

- 正例：三固定夹具 `consistency_check.py --negative-test` 输出 `"status": "pass"`、`"negative_all_blocked": true`；负例子项列出 5 类定向篡改（改行数账、改声明值 computed、改决策汇总、改 result 对账、改 decisions.csv 行决策）均 `blocked=True`。
- 偏差识别：`case-03-fault` 的一处质量报告声明与清洗表重算不一致被写入 `result.json.flags` 的 `quality_report_mismatch`；`consistency_check` 不把“偏差已识别”当失败，而是检查“识别结果与重算一致”。
- 故障注入：`selftest/fault_injection.py` 13/13（`empty_file`、`header_only` 均为 `partial` 且 findings 为 `empty_input_table`；`encoding_gb18030` 为 `ok` 且 0 替换字符；`key_conflict` 为 `ok` 且清洗后重复主键 0；`date_unparsable` 为 `ok` 且未解析日期留空不猜；另含无 BOM UTF-16 与只读输入）。

## 四、证据索引

```bash
python selftest/run_selftest.py             # 9/9，三夹具×三次，写 selftest/test_report.json
python selftest/quality_rating.py           # 质量对照 + 五类清洗审计 + 负例，写 selftest/quality_report.json
python selftest/fault_injection.py          # 13/13 故障注入，写 selftest/fault_report.json
# run_selftest.py 同时执行 8/8 稳健性回归并写入 selftest/test_report.json
python selftest/input_shapes.py             # 11 项输入形态/对账/异常三选一
python selftest/baseline_compare.py         # 脚本基线对照，写根 gain_report.json
python scripts/consistency_check.py --output-dir <dir> --negative-test
python scripts/compliance_check.py --root .
```

`selftest/fixtures/`、`selftest/runs/`、`selftest/gain_runs/` 为生成物目录，已由 compliance 排除；最终 zip 从干净源包打包，不从运行过的副本回包。
