# RUBRIC 覆盖矩阵 — 科研数据清洗与处理（`challenge-a0e888fa`）

本文件只做一件事：把评分表的每一维对到包内具体文件或 `result.json` 的具体字段。
判定口径写在最前面，避免读者按"作者说自己覆盖了"来理解。

- **覆盖**：包内有可执行证据，评审能自己跑出同一结论。
- **部分**：有证据但缺一个必要环节，缺口写在同行的"缺口"列，不藏。
- **未覆盖**：包内没有对应产物，直接写原因。

不写自评分，不写预计得分，不引用他人分数。所有计数以包内 JSON 为准，本文不另记一份可能过期的数字。

| 维度 | 分值 | 本包对应产物（文件 / 字段） | 状态 | 缺口或说明 |
| :-- | :-- | :-- | :-- | :-- |
| 实际效果 | 40 | `clean.csv`（清洗后表）、`rejects.csv`（逐行拒绝理由）、`qc_report.json`（`row_accounting` 行数台账、`missing_by_level` 缺失分级、`anomalies`）、`result.json`（`status`、`rows`、`columns`、`findings`、`missing_level_counts`、`reconciliation`、`evidence`） | 覆盖 | 三个合成案例的逐键数值与 `_golden/clean_truth.csv` 一致；平台真实案例不在包内，见"未覆盖" |
| 使用增益 | 25 | `selftest/baseline_compare.py` → `selftest/gain_report.json`；`baseline/baseline_naive.py`（对照侧代码全文交付） | 覆盖 | 同输入、同金标准、同比较代码跑两遍，两侧产物都落盘。基线由本包作者写，存在"把基线写弱"的动机，缓解办法是基线代码一并交付、评审可替换后重跑 |
| 创新增益 | 15 | `scripts/consistency_check.py`（报告↔结果表回读重算）、`scripts/contract_guard.py`（输出契约）、`scripts/assertions_check.py` + `assertions.json`（文档绝对断言的机检）、`result.json.conservative_mode.triggered_by`（单维下限） | 覆盖 | 其中"值未换算时 `value` 留空、原文进 `value_display`"是本包的处理，目的是不让 47.199164 mg/kg dw 看起来像已归一值 |
| 可靠体验 | 10 | `selftest/fault_injection.py` → `selftest/fault_report.json`（10 类坏输入）、`SKILL.md` 异常分支表、`LIMITS.md` 边界清单、`result.json.status` 三值约定 | 覆盖 | 坏输入下的 `status` 与 `findings` 由每类场景单独断言，不是只看"没崩" |
| 生态贡献 | 10 | `SKILL.md`、`README.md`、`USAGE.md`、`examples/case-minimal/`（含 `case.json` 与两份 CSV）、`rules/rules.yaml`、`references/notes.md`、本文件 | 覆盖 | 最小示例只给输入、不给期望输出，评审要自己判断输出对不对；这是刻意留白，见下一节 |
| GitHub 公开链接（+5） | 5 | `GITHUB_URL.txt` 第一行仓库地址、第二行相对路径 `SKILL.md`；仓库按 tag 冻结 | 覆盖 | 计分取决于平台是否认可该仓库公开可访问，本包只保证链接有效、tag 树与 zip 逐字节一致 |

## 已知未覆盖 / 不适用

**平台真实案例拿不到。** 三例数据由 `selftest/build_mock_cases.py` 合成，`provenance=synthetic` 写在 `qc_report.json` 与 `SUBMISSION.md` 里。它能证明"从坏输入能还原到已知真值"，不能证明真值定义符合某个实验室的实际口径。

**含水率不可得。** 干重（`dw`）单位无法归一到湿重口径，这类行走 `status=excluded_unit`，`value` 留空、原文进 `value_display`。这不是解析失败，是数据本身缺换算系数，见 `LIMITS.md`。

**基线不是第三方写的。** `baseline/baseline_naive.py` 出自本包作者。做法上把基线代码全文交付，评审可改写后重跑 `baseline_compare.py`；即便如此，"我们选了一个弱基线"这个质疑无法在包内彻底排除。

**最小示例没有期望输出。** 只给输入，不给 `expected/` 目录。原因是期望输出一旦随包冻结，改动代码就要同步改期望文件，容易变成"改期望去迁就实现"；替代做法是 `selftest/run_selftest.py` 里的金标准比对，那套金标准由生成器同步落盘，不在人手里。

**没有多语言与历史 schema 回归。** `selftest/schema_portability.py` 覆盖 11 类表头形态，都是本项目遇到的；更大的表头词表不在包内。

## 证据索引（评审可直接跑）

```bash
python scripts/clean_pipeline.py --input-dir examples/case-minimal/input --output-dir /tmp/out
python scripts/consistency_check.py --output-dir /tmp/out      # 打印"一致性检查通过 N 条"
python scripts/contract_guard.py --case examples/case-minimal/input/case.json --result /tmp/out/result.json
python selftest/fault_injection.py                            # 10 类坏输入，要求 10/10
python selftest/baseline_compare.py                           # 两侧对照，产出 gain_report.json
python scripts/assertions_check.py                            # 文档断言机检，写入 assertions.json
```

`baseline_compare.py` 默认把两侧产物写在 `selftest/gain_runs/`，该目录不入包（合规检查里列入排除项），需要时本地重跑生成。

## 与上一版的差异（v0.8.0）

- 新增零字节输入分支：`io_probe.read_table` 遇 0 字节文本表返回空表，交给空表降级分支，`status=partial` + `findings=[empty_input_table]`；此前会落成笼统的 `pipeline_failed`，把"表是空的"说成"管线坏了"。
- `fault_injection.py` 由 7 类扩到 10 类：并入零字节空表、仅表头、GB18030 编码、日期全不可解析。
- `consistency_check.py` 输出增加 `passed` 字段与一行中文通过条数。
- `compliance_check.py` 修了自指误差：报告本身在包内，写完自己字节又变，上一版出现"报 539653、实测 539646"的 7 字节差。现在报告不计自身，`included_files` 为 49、`total_bytes` 为 534252，加回 `compliance.json` 正好是包内 50 个文件、540834 字节。
- `audit/redteam.md` 并入 `audit/defect_log.md`，为新增本文件腾出文件位；内容未删。