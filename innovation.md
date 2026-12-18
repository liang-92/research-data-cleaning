# 创新点（每条三段式：基础 Agent 怎么做 / 我们怎么做 / 证据在哪）

## 一、缺失四级分治 + 可逆替代值，而不是"一个 NaN 填均值"

**基础 Agent 会怎么做。** 读进来 `pd.to_numeric(errors="coerce")`，`<LOD`、`ND`、`-999`、空白全部变成 NaN，然后 `fillna(df.mean())`。结果是把"没检出"填成一个中等浓度，系统性抬高该指标；报告里再写"平均值 X"，无法回溯这个 X 里有多少是估算。

**我们怎么做。** 按规则词表把缺失拆成 `below_lod` / `not_measured` / `entry_missing` / `true_zero` 四态，判定顺序固定，0 是否算"真值"由指标的测得原理决定（TSS 称重法可为 0，pH 不行）。非检出值不写 `value`，只写 `value_stat_lower = LOD/2`，谁要用于统计谁显式取。唯一允许的填补是电导率的批次中位数，且必须缺失占比 ≤10%，填补后标 `imputed_batch_median`，与观测值物理隔离。

**证据。**
- `rules/rules.yaml` 的 `missing_tokens` 段（词表 + `missing_resolution_order` 固定判定顺序）与 `below_lod_substitution` 段（`policy: half_lod_for_stats_only`）。
- `scripts/normalize.py:46` `parse_value`，四级判定顺序在函数体内逐步实现；`scripts/normalize.py:69` 是 `<数值` 型非检出的处理分支。
- `scripts/clean_pipeline.py:409` 写入 `half_lod_stat_only` 标记，只填 `value_stat_lower`。
- `scripts/consistency_check.py:166` 独立回读校验"below_lod 行 value 必须为空且 stat_lower 等于 LOD/2"。
- 运行证据：`selftest/test_report.json` 中三例 `level_accuracy = 1.0`。

## 二、字段级策略由数据字典推断，规则外置成可复用资产

**基础 Agent 会怎么做。** 把"单位换算""离群判据""去重键"写进提示词或写死在脚本里，换个案例就重写一遍；同一份数据两次跑，因为没定排序键，行序和四舍五入结果会漂。

**我们怎么做。** 所有判据落在 `rules/rules.yaml`：主键归一化（含 alias 正则）、每指标的量程/LOD/0 有效性/填补许可与**依据文本**、单位别名与换算因子、四级缺失词表、3×IQR 判据（组内 n≥8 才判）、去重优先级、结构噪声前缀、日期格式与歧义策略、输出浮点格式与排序键。代码只执行规则，不内置业务常数；换项目只换 yaml。同时保证确定性：固定排序键、`%.6g`、固定种子、时间戳只进 `run.jsonl`，因此同一输入可逐字节复跑。

**证据。**
- `rules/rules.yaml` 每个指标条目都带 `basis` 字段（例如 EC 的 `impute_max_share: 0.10` 与其"工单 QC 第 4 条 + 附表 B 变异系数 <5%"的依据），不是裸参数。
- `scripts/normalize.py:140` `resolve_unit`、`:199` `convert_unit`：换算只查表，表外单位返回 `incompatible_unit` 而不是猜。
- `scripts/clean_pipeline.py:522-558` 为去重段，去重顺序完全由 `rules.dedup.keep_order` 决定；输出排序在 `:618` 使用 `rules.output.sort_keys`。
- `selftest/run_selftest.py` 对同一夹具连跑三次，`test_report.json` 三例 `pass_rate=1.0`，行序与数值一致。

## 三、报告数字回读自检 + 契约守卫，把"看起来对"变成"证明对"

**基础 Agent 会怎么做。** 清洗完手写一段报告结论，数字凭印象或另算一遍；`result.json` 字段随心情增减。交付时没人核对报告与表是否一致，评审一问"这个缺失率怎么算的"就断链。

**我们怎么做。** 两条硬闸门。第一，`consistency_check.py` 只读 `clean.csv`，把报告里的每个数字（行数平衡、每指标缺失计数与缺失率、异常计数、主键唯一性、单位一致性、量程合规、非检出替代值、日期格式、有效位数）重新算一遍，与 `qc_report.json` 逐项比对，不一致立刻非零退出。第二，`contract_guard.py` 解析 `case.json` 的 `output_contract`（支持 fields 列表与 JSON Schema 子集两种写法，递归展开嵌套 required），缺字段/类型不符即退出码 2 并把 `missing_fields` 写进日志；没有契约时用内置默认 schema 并强制校验 `schema_declared`。此外空表、损坏文件、缺登记表都走显式降级，`status=partial/failed` 且 `result.json` 依然合法。

**证据。**
- `scripts/consistency_check.py` `check()`：基础比对 77 项，加质量报告声明重算 38–42 项与五类清洗决策检查 16 项，三例实测 113/109/109 项全过（见 `<运行目录>/consistency.json` 与 `selftest/quality_report.json → cleaning_audit.cases[].consistency`）。
- `scripts/contract_guard.py:53` `normalize_contract`（两种写法归一化）、`:107` `check`（类型/枚举/必填）。
- `selftest/fault_injection.py` 7 个异常场景全过，报告 `selftest/fault_report.json`：`empty_table` → `status=partial`、`corrupted_file` → `status=failed` 且日志有 `pipeline_error`、`no_register` 与 `no_contract` 均正常产出。
- 增益对照：`gain_report.json` 中 naive 基线在 1188 个键上值正确率 0.3785、需人工改 779 行；本包 1.0、0 行；基线无质量报告（`report_consistency: not_available`），本包 `pass`。