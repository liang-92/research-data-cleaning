# 设计要点

以下三点均可在包内找到实现与验证位置。

## 一、缺失分治与不插补，而不是“一个 NaN 填均值”

**常见做法。** 读入后统一用 `pd.to_numeric(errors="coerce")`，把 `<LOD`、`ND`、`-999`、空白全部变成 NaN，再用均值填充；这样会把“未检出”抬成中等浓度，报告数字无法回溯其中有多少推断值。

**本包做法。** 按规则词表把缺失拆成 `below_lod` / `not_measured` / `entry_missing` / `true_zero` 四态，并固定冲突优先级；0 是否算真值由指标测得原理决定。默认不对缺失或无效源值插补：`below_lod` 只写 `censored_not_imputed`，`value` 留空；`value_stat_lower` 默认不产出，仅在工单显式要求时加 `--emit-stat-lower`，列名为 `value_stat_lower_derived_for_summary_only`。批次中位数填补默认关闭，仅 `--allow-impute` 启用并留痕。

**证据。** `rules/rules.yaml` 的 `missing_tokens` 与 `below_lod_substitution`；`scripts/normalize.py` 的 `parse_value`；`scripts/clean_pipeline.py` 的缺失分级与 `half_lod_stat_only` 标记；`scripts/consistency_check.py` 独立回读校验；`selftest/test_report.json` 三例 `level_accuracy=1.0`，`selftest/independent_report.json` 3540 键 0 差异。

## 二、字段级策略由数据字典推断，规则外置成可复用资产

**常见做法。** 把单位换算、离群判据、去重键写死在脚本或提示词里，换一个项目就重写；缺少固定排序键时输出行序可能漂移。

**本包做法。** 所有判据落在 `rules/rules.yaml`：主键归一化、每指标量程/LOD/0 有效性/填补许可与依据、单位别名与换算因子、四级缺失词表、3×IQR 与 MAD 判据、去重优先级、结构噪声前缀、日期策略、输出格式与排序键。代码只执行规则；同一输入固定排序键与浮点格式，可稳定复跑。

**证据。** `rules/rules.yaml` 每个指标带 `basis` 字段；`scripts/normalize.py` 的 `resolve_unit`/`convert_unit` 只查表，表外单位返回不兼容；`scripts/clean_pipeline.py` 的去重顺序由 `rules.dedup.keep_order` 决定；`selftest/test_report.json` 三夹具 × 3 次通过率 1.0。

## 三、报告数字回读自检与契约守卫，把“看起来对”变成“可复核”

**常见做法。** 清洗完另写报告结论，数字与结果表可能不一致；`result.json` 字段随实现增减，缺少统一失败出口。

**本包做法。** `consistency_check.py` 只读 `clean.csv`，重算行数平衡、每指标缺失计数与缺失率、异常计数、主键唯一性、单位一致性、量程合规、非检出替代值与日期格式，并与 `qc_report.json` 比对；同时独立重算质量报告声明值并核对 `decisions.csv`。`contract_guard.py` 解析 `case.json#output_contract`（支持 fields 列表与 JSON Schema 子集），缺字段/类型不符返回非零；失败出口也输出合法 `result.json`。

**证据。** `scripts/consistency_check.py` 的三例一致性检查 113/109/109 条通过；`consistency_check.py --negative-test` 5 类定向篡改 15/15 拦截；`scripts/contract_guard.py` 覆盖必填、类型与状态枚举；`selftest/fault_injection.py` 13/13 通过；`gain_report.json` 记录同输入脚本基线对照数值，`report_consistency_skill=pass`。
