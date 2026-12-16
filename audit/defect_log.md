# 缺陷日志

级别定义：P0 会让结果错误或提交物不合规；P1 影响可信度与可审计性；P2 影响可读性与维护成本。全部 P0/P1 已清零。

| 编号 | 级别 | 现象 | 证据 | 修复 | 复测 |
|-|-|-|-|-|-|
| D01 | P0 | 编码探测把无 BOM 的 UTF-8 误判成 UTF-16，整表乱码或解析失败 | 首版 `io_probe` 在 case-01 上把列名读成乱码 | 改为"有 BOM 用 BOM，否则按候选顺序选，要求列数一致性 ≥0.6 且列数 ≥2"，并把 utf-16 移出常规候选 | case-01/02/03 三例编码均为 utf-8-sig，`test_report.json` 三例 coverage=1.0 |
| D02 | P0 | 值内嵌单位正则 `[^\d\s].*?` 把纯小数拆开：`8.087502` → 值 8 + 单位 `.087502`，整列 pH 判 `unit_unknown` | 首版 pH 全列 `unit_unknown` | 要求单位段以字母/µ/μ/°/％ 开头，纯数字跳过内嵌解析（`scripts/normalize.py:140` `resolve_unit`） | 最小示例 `0.0123 mg/L → 12.3 µg/L` 正确；pH 列 unit_unknown 归零 |
| D03 | P0 | 列头单位无条件套给同列所有指标，`value_raw (mg/L)` 把 pH 判成不兼容，case-03 错 48 行 | case-03 首轮 48 行 pH 被 excluded | 按 `unit_compatibility[kind]` 判兼容，不兼容回退并标 `header_unit_inapplicable`（`normalize.py:188`） | case-03 value_accuracy 由 <1 回到 1.0 |
| D04 | P0 | `row_accounting.input_rows` 记的是剔噪后行数，`input − structural − duplicate = output` 账目不平 | 首轮 `qc_report.json` 行数等式不成立 | 记录读取时原始行数，新增 `dropped_rows`（`clean_pipeline.py:194`） | 三例 9 次运行行数等式全部成立，`consistency_check` 45 项 0 失败 |
| D05 | P0 | 单位换算后 `unit` 仍写原始单位，与"标准单位"定义冲突 | case-03 `clean.csv` 中换算行 unit 为 mg/L 而值为 µg/L | 换算成功即写 canonical，`excluded_unit` 行保留原单位 | 最小示例 `0.0355 g/L → 35.5 mg/L` 且 unit=mg/L |
| D06 | P0 | 排序键 `replicate_norm` 在选列后丢失，`clean.csv` 构造时 KeyError | case-02 首轮崩溃 | 先排序再选列（`clean_pipeline.py:618`） | 三例 9 次运行全部退出码 0 |
| D07 | P1 | 缺 `lab_register.csv` 时 `step_read` 抛 StopIteration，整个案例失败 | 异常注入 `no_register` 首次运行 failed | 返回空登记表，跳过对齐并如实记"未对齐" | 异常注入 `no_register` 通过（status=ok，findings 记未对齐） |
| D08 | P1 | 顶层异常分支只写 `status=failed`，缺 `rows/columns/findings`，失败案例必然违反契约 | 异常注入 `corrupted_file` 首次运行契约不过 | 失败时也输出合法 `result.json`（`clean_pipeline.py:775`–`788`） | `corrupted_file` 通过：failed + 日志有 `pipeline_error` + 契约通过 |
| D09 | P1 | 空表（只有表头）以异常收场，没有降级路径 | 异常注入 `empty_table` 首次运行 failed | 新增 `empty_input_table` 降级分支：`partial` + 空 `clean.csv` | `empty_table` 通过 |
| D10 | P1 | 结构噪声行只查 `analyte` 列，注释写在 `sample_id` 列时漏判 | 最小示例第 9 行进 `clean.csv` 并标 `unmapped_analyte` | 同时检查两列 | 最小示例第 9 行进 `rejects.csv`，flag=`structural_note_row` |
| D11 | P1 | 单位表缺 `g/L`，`0.0355 g/L` 判 `unit_unknown` | 最小示例输入 | 补 `g/L` 别名、`g/L→mg/L ×1000` 与量纲兼容项 | 最小示例输出 `35.5 mg/L` |
| D12 | P1 | 夹具生成器自身有 bug：`take()` 消耗式抽样让格式类故障把正常行抽空；近似重复与空 replicate 撞键；金标准在 shuffle 之后计算导致保留行不一致 | 首轮自测 `level_accuracy` 达不到 1.0，且三次运行结果不稳定 | 改为"先给所有行填正常值再按互不重叠池覆盖故障"；`empty_replicate` 只清 R1；`add_duplicates` 只选日期可解析且 replicate 非空的行并稳定排序；金标准在 shuffle 前计算 | 三例 9 次运行 value/level/status/register accuracy 全 1.0，行序一致 |

## 清零结论

- P0：D01–D06，全部修复并有运行证据。
- P1：D07–D12，全部修复并有运行证据。D12 是测试基础设施的缺陷，同样按 P1 处理——它一旦错，后面所有"通过"都不可信。
- 无 P2 遗留。

证据落点：`selftest/test_report.json`（9 次运行逐次指标）、`selftest/fault_report.json`（7 场景）、`gain_report.json`（增益）、`compliance.json`（资源与前置检查）。

---

# 红队记录

以陌生评审视角提问，逐条闭环。答不上来的都改成了代码、规则或文档。

## Q1 你的"金标准"是自己生成的，这不就是自己判自己？

**追问点。** 夹具与金标准同源，天然自洽。

**回答。** 同源，但不同时：生成器先按规则确定"这行应该是什么"（金标准），再把同一批行注入故障、打乱顺序、写成 CSV，管线再从 CSV 反向推断。管线拿不到金标准，只拿得到被打乱的输入。所以它证明的是"从坏输入能否还原到已知真值"，这正是清洗任务要证明的事。但它不能证明"真值定义本身符合某个实验室的实际口径"——那一层只能靠真实案例，本地拿不到。

**结论。** 已在 `SUBMISSION.md` 与 `audit_rounds.md` 写明这条边界，不把合成夹具的成绩当平台得分。

## Q2 `<LOD` 你填 LOD/2，为什么不填 0，也不做最大似然估计？

**追问点。** LOD/2 是粗糙惯例。

**回答。** LOD/2 是常用且保守的折衷，且本包不把它写进 `value`，只写 `value_stat_lower`——谁要用谁显式取，报告里不会被当成观测值。填 0 会系统性低估（尤其是右偏的浓度分布），最大似然/K-M 需要分布假设且实现复杂，收益在这个场景（环境监测汇总表）不如透明重要。若指标 0 是物理真值（TSS 称重、浊度），规则里 `zero_is_valid: true`，0 就走 `true_zero` 而不是当非检出。

**结论。** 保留 LOD/2 + 物理隔离，口径写在 `rules/rules.yaml` 的 `below_lod_substitution` 段。

## Q3 你说去重有四级优先级，凭什么"有值"优先于"方法与登记一致"？

**追问点。** 优先级顺序是价值判断，不是事实。

**回答。** 是本项目场景下的取舍：汇总表的首要用途是统计浓度，缺值的重复行无法参与统计，所以有值优先。若场景是合规审计（要求实验方法与登记严格一致），应把"与登记一致"提到第一。顺序写在 `rules.yaml` 的 `dedup.keep_order`，改一行即可，代码不改。而且每一条去重决策都记在 `qc_report.json` 的冲突组里，可回溯"这行为什么被删"。

**结论。** 顺序可配、决策留痕，已在 `references/method_notes.md` 说明取舍理由。

## Q4 3×IQR 只标不删，那离群值最后还是进了统计，有什么意义？

**追问点。** 标了不处理等于没做。

**回答。** 有意义，且这是故意的。清洗环节删离群值会污染下游统计（题 B 的统计包会因此算出偏低的方差与偏窄的区间）。本包的做法是标记 + 保留，把决策权交给分析环节，并在 `qc_report.json` 里给出每指标离群计数。另外判据本身有门槛：组内 n≥8 才判，因为 n 小时 IQR 本身不稳。

**结论。** 保留标记策略，理由在 `LIMITS.md` 与 `references/method_notes.md`。

## Q5 `05/07/2023` 这种日期你不猜，直接标 `date_ambiguous`，可用性会不会太差？

**追问点。** 标了歧义，下游还是得人工处理。

**回答。** 会，但猜错的代价更大：美式与欧式解析相差 5 个月，会让整批数据的季节归属错位，而且错了看不出来。所以策略是"能确定就确定（ISO、`YYYY/MM/DD`、明确月份英文），不能确定就标"，`date_ambiguous` 行保留原字符串在 `date_raw`，人工一眼能定。

**结论。** 保留"只标不猜"，写进 `LIMITS.md`。

## Q6 平台真实案例的字段名、单位、缺失写法和你假设的不一样怎么办？

**追问点。** 规则表是围绕 11 个指标写的。

**回答。** 三处可调：`rules.yaml` 的 `analytes` 段加指标（含 canonical 单位、量程、LOD、0 有效性、填补许可与 `basis` 依据）；`units` 段加别名与换算；`missing_tokens` 段加词表。代码里没有业务常数。字段名靠 `field_conventions.md` 的映射规则 + alias 正则，不完全匹配时该行进 `rejects.csv` 并给明确 flag（如 `unmapped_analyte`），不会静默丢。

**结论。** 扩展路径写在 `references/field_conventions.md` 与 `USAGE.md`。

## Q7 只有 7 个异常场景，覆盖够吗？

**追问点。** 测试永远不够。

**回答。** 不够，但覆盖的是"会让结论错或契约破"的高危形态。已知未覆盖：同一列混两种单位、多字节编码错乱（GBK 文件）、表头重复列名、超宽表（列数 >100）。前两类会在编码探测或单位解析处显性失败（不会静默错），后两类目前会走默认分支且没有专门断言，属真实缺口。

**结论。** 缺口如实列出，不假装覆盖。

## Q8 你的 `result.json` 有 12 个字段，平台只要几个，多出来的会不会被判不符？

**追问点。** 契约校验可能禁止额外字段。

**回答。** `contract_guard` 只校验"required 是否齐全、类型枚举是否匹配"，不禁止额外字段——这是 JSON Schema 的默认语义（`additionalProperties` 未限制即为允许）。若平台明确禁止额外字段，把 `additionalProperties: false` 加进契约即可，守卫会随之报错，那时再裁剪。

**结论。** 当前按允许额外字段处理，语义写进 `references/output_contract_schema.md`。

## 闭环汇总

八问里，Q1、Q4、Q5、Q7 暴露的是"有意保留的取舍或已知缺口"，均已文档化并给出改法；Q2、Q3、Q6、Q8 通过说明口径或指明配置点闭环。没有一条以"设计如此"打发。

---

# 附：三轮审计记录（原 audit/audit_rounds.md，内容一字未删，为腾文件位并入）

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
