# 三轮审计记录

三轮分别查结构、查数值、查破坏。所有发现都进了 `defect_log.md`。

## 第一轮：契约结构

**对象。** 三套夹具的 `result.json` 是否满足 `output_contract`，且 `outputs` 指向的文件真实存在。

**手段。** 每次运行后跑 `python scripts\contract_guard.py --case <case.json> --result <result.json>`；另用三种契约形态各覆盖一次：case-01 用 `fields` 写法、case-02 用 JSON Schema 写法、case-03 无契约走 `default_schema`。

**结果。**

| 夹具 | 契约形态 | 检查结果 | 退出码 |
|-|-|-|-|
| case-01-normal | fields 列表 | missing=0 | 0 |
| case-02-boundary | JSON Schema | missing=0 | 0 |
| case-03-fault | 无契约 → default_schema，校验 `schema_declared` | missing=0 | 0 |

**发现。** 首轮暴露 D08：顶层异常分支只写 `status=failed`，缺 `rows/columns/findings`，等于"失败的案例必然违反契约"。修复后 `corrupted_file` 场景既 failed 也合规。

**结论。** 三种契约形态全部覆盖且通过，失败路径同样合规。

## 第二轮：正确性数值

**对象。** `clean.csv` 的每行每列、`qc_report.json` 的每个计数、`result.json` 的每个汇总。

**手段。** 三层：

1. **金标准逐键比对**。夹具生成器在 shuffle 之前就把"这一行应该是什么"写进 `_golden/clean_truth.csv` 与 `expectations.json`，评测器按 `sample_id|analyte|replicate` 归一化后逐键比。三例共 1188 个键，9 次运行全部 matched（case-01 528/528、case-02 132/132、case-03 528/528），value_accuracy、level_accuracy、status_accuracy、register_accuracy 全 1.0。
2. **报告回读**。`consistency_check.py` 只读 `clean.csv`，把报告里的 11 类数字（行数平衡、每指标缺失计数与缺失率、异常计数、主键唯一、单位一致、量程合规、非检出替代值、日期格式、有效位数等）重算一遍，与 `qc_report.json` 逐项比。45 项 × 9 次运行，失败 0。
3. **最小示例人工核对**。`examples/case-minimal` 的 8 行输入逐条手算：`0.0123 mg/L → 12.3 µg/L`、`<2 → below_lod 且 stat_lower=1`、`-999 → entry_missing`、`0.0355 g/L → 35.5 mg/L`、注释行进 `rejects`（flag=`structural_note_row`）。

**发现。**

- D01–D06 全部在这一轮被数值差异暴露（编码乱码、pH 整列 unit_unknown、case-03 48 行错、行数账目不平、单位写错、排序 KeyError）。
- D12 是这一轮最关键的发现：`level_accuracy` 一度上不去，追下去发现是夹具生成器自己的问题（消耗式抽样把正常行抽空、近似重复与空 replicate 撞键、金标准在 shuffle 后计算）。修的是生成器，不是被测管线——如果不追到底，后面所有"通过"都是假的。

**结论。** 1188 键逐键一致，45 项 × 9 次回读一致，最小示例手算一致。

## 第三轮：破坏性测试

**对象。** 7 类坏输入下的行为。

**手段。** `python selftest\fault_injection.py`，每类都检查"状态对不对、留痕有没有、契约过不过"。

| 场景 | 注入 | 期望 | 实测 |
|-|-|-|-|
| `empty_table` | 只留表头 | partial + `empty_input_table` + 空 clean.csv | 通过 |
| `all_missing_column` | TSS 整列空 | 该指标全 `entry_missing`（48 行） | 通过 |
| `corrupted_file` | 文件字节损坏 | failed + 日志含 `pipeline_error` | 通过 |
| `unit_unknown` | 单位不在表内 | 462 行 excluded，且 pH 0 行误伤 | 通过 |
| `key_conflict` | 同键不同值 | 19 组冲突、去重后 0 重复键 | 通过 |
| `no_register` | 删登记表 | ok，记"未对齐" | 通过 |
| `no_contract` | 删契约 | ok，`contract_source=default_schema` | 通过 |

**发现。** D07（缺登记表抛 StopIteration）、D09（空表无降级）、D10（注释行漏判）、D11（缺 g/L）在这一轮暴露。

**结论。** 当时 7/7 通过（第七轮起扩到 10 类，现为 10/10），`pass_rate=1.0`。

## 三轮后的总判断

结构三种形态全覆盖、1188 键数值一致、7 类坏输入全部显式降级。剩余边界见 `LIMITS.md`（8 条），主要是 3×IQR 只在组内 n≥8 时判且只标不删、日期歧义只标不猜、单位表外的单位一律 excluded。这些是有意选择，不是缺陷。

需要特别说明的口径：夹具是合成数据（`provenance=synthetic`），它证明的是"管线在已知真值下的行为正确"，不等于平台得分。平台真实案例本地拿不到，这一点在 `SUBMISSION.md` 与 `LIMITS.md` 都写明了。