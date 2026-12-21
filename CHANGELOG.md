# CHANGELOG

版本号按"行为是否改变"划分：规则或输出口径变了记为次版本，只修实现缺陷记为修订号。

## 0.2.3 — 2026-12-14

修复
- 结构噪声行判定只看 `analyte` 列，导致注释写在 `sample_id` 列时漏判（最小示例的第 9 行被当数据行，标成 `unmapped_analyte`）。改为同时检查 `sample_id` 与 `analyte` 两列。
- 单位表缺 `g/L`，导致 `0.0355 g/L` 被误判 `unit_unknown`。补 `g/L` 别名、`g/L→mg/L ×1000` 换算与量纲兼容项。

## 0.2.2 — 2026-12-14

修复
- 缺 `lab_register.csv` 时 `step_read` 抛 `StopIteration`，整个案例失败。改为返回空登记表，跳过对齐并如实记录"未对齐"。

## 0.2.1 — 2026-12-14

新增
- 空表降级分支：只有表头时输出 `status=partial`、`findings=[empty_input_table]`、空 `clean.csv`，不再以异常收场。

修复
- 顶层异常分支原本只写 `status=failed`，缺少 `rows/columns/findings` 等契约字段，导致"失败案例"必然违反契约。改为失败时也输出合法 result.json。

## 0.2.0 — 2026-12-14

修复
- 列头单位被无条件套给同列所有指标，`value_raw (mg/L)` 把 pH 判成单位不兼容，整列 pH 被丢（case-03 上 48 行错误）。改为按指标量纲类别判断兼容性，不兼容则回退默认单位并标 `header_unit_inapplicable`。
- `row_accounting.input_rows` 记的是剔除结构噪声后的行数，导致 `input - structural - duplicate = output` 对不上。改为记录读取时的原始行数。
- `clean.csv` 换算后 `unit` 仍保留原始单位，与"标准单位"定义冲突。改为换算成功即写标准单位；`excluded_unit` 行保留原单位便于排查。
- 排序键 `replicate_norm` 在选列后丢失，导致 `KeyError`。改为先排序再选列。

## 0.1.2 — 2026-12-14

修复
- 值内嵌单位的正则会把纯小数拆开（`8.087502` → 值 8 + 单位 `.087502`），把整列 pH 判成 `unit_unknown`。收紧正则要求单位以字母/微符号/百分号开头，并在 `resolve_unit` 里对纯数字跳过内嵌单位解析。

## 0.1.1 — 2026-12-14

修复
- 编码探测会把无 BOM 的 UTF-8 误判为 UTF-16（可打印字符比例把换行算作不可打印，导致 UTF-8 落选）。改为"有 BOM 用 BOM，否则按候选顺序 + 列数一致性达标即选"，并把 utf-16 从常规候选中移除。

## 0.1.0 — 2026-12-14

首版
- `rules/rules.yaml`：11 个指标的量程/LOD/0 有效性/填补许可，单位换算表，四级缺失词表，3×IQR 判据，去重优先级，日期格式。
- `scripts/`：io_probe、normalize、clean_pipeline、consistency_check、contract_guard、compliance_check。
- `selftest/`：夹具生成器（含金标准）、自测执行器、异常注入（7 场景）、基线对比。
- 文档：SKILL / README / USAGE / LIMITS / references 四篇。
## 0.3.0 — 2026-12-14（按验收意见整改）

修复
- 列名硬编码：解析层直接 `df["analyte"]`，真实案例表头一变就 KeyError 或静默输出空列。新增 `scripts/schema_map.py` 做四级匹配（精确 → 别名 → 模糊 → 语义），命中率写入 `schema.json`，低置信时 `result.json` 的 `flags` 告警。
- 未知哨兵值被静默当漏录：`TRACE` 这类词表外标记原先进 `entry_missing`。改为进 `unmapped_tokens` 台账（token → 次数 + 前 50 条样例），判 `not_measured`，绝不静默按 NaN 或真零处理。
- 非检出但 LOD 缺失时 `value_stat_lower` 算不出来：原先静默留空无标记。改为留 NULL 并置 `lod_missing_for_below_lod`。
- 原始值 0 且指标未声明 `zero_is_valid` 时无法区分真零与"未检出记 0"：改为记 `zero_ambiguous_assumed_true_zero`，按保守方向（真零，不掩盖高值）处理并写理由。
- 同一格出现两套互斥标记（如 `ND/-999`）时判定依赖书写顺序：改为显式优先级 `below_lod > not_measured > entry_missing`，被压下的标记写进 `conflict_suppressed`。

新增
- `selftest/independent_recompute.py`：不复用 `scripts/` 的独立第二实现（标准库 csv、自探分隔符与编码、自写四态分类），3531 键与主管线 0 差异，附 30 行抽检表（含 14 行原始值 0、1 行 ND 且 LOD 为空）。
- `selftest/schema_portability.py`：4 类表头/哨兵变体 11 条断言，含"非检出行的 value 一律 NULL、无 0 污染"的全局断言。
- `selftest/quality_rating.py`：四项质量评分替代功能计数作为增益主证据（均分 1.83→4.75）。
- `SCHEMA_ASSUMPTIONS.md`：表/列/哨兵/量纲/主键五组假设全列，附不符时的失效顺序。

变更
- `SKILL.md` 首屏改为"最小可执行路径"三行。
- 夹具移出交付包到 `_evidence/fixtures_A`，包内文件数降至 43。
- 自评 96 → 87，并给出下界 68。依据见 `audit/scorecard.csv` 的 TOTAL 行。

## 0.4.0 — 2026-12-14（按第二轮验收意见整改）

修复
- **违反题面禁令的插补**：`--allow-impute` 之前默认开着，会对 `entry_missing` 做批次中位数填补。题面写死 "Do not infer population statistics or impute missing/invalid source values"，已改默认关闭，只有显式加参数才执行，`run.jsonl` 记 `do_not_impute_by_task_rule`。
- **LOD/2 与 Do not impute 冲突**：`value_stat_lower` 之前默认产出 LOD/2。已改为默认不产出该列，`below_lod` 只打 `censored_not_imputed`；需要时用 `--emit-stat-lower`，列名改为 `value_stat_lower_derived_for_summary_only`。
- **入口只吃 CSV**：题面给了 pdf-text-tool / pdf-render-tool / ocr-tool，案例是"已发表汇总表的转录"，很可能是版面表格。新增 `scripts/input_probe.py`，按 csv → PDF 文本层 → OCR 的顺序抽取，抽不到就 `status=blocked`，不再静默输出 0 行。
- **去重没带批次**：同一主键在不同批次各出现一次是正常记录，原去重键不含 batch 会误删。改为 `sample_id_norm + analyte_norm + replicate_norm + batch`，并把"主键相同、批次不同"的行标 `similar_row_diff_batch` 保留。
- **质量报告没有对账**：新增 `report_vs_clean` 段，把质量报告声明的数与清洗表算出的数并排比对，不一致逐条进 `mismatches` 与 `flags`。

新增
- `selftest/input_shapes.py`：5 个场景（图片 blocked、PDF 抽表、跨表单位千倍、相似不同批、报告对账），5/5 通过。
- `selftest/goldless_run.py`：静态扫描 + 实跑证明主链路不依赖任何 gold/truth 文件，删掉金标准后照常产出 528 行。

变更
- `schema_map` 的命中率改为按必需列计算（`required_hit_rate`），batch/matrix 这类可选列不再拉低置信度导致误报。
- 测量表新增 batch 列映射；批次可由测量表自带，或由登记表 join 补齐。

## 0.8.0 — 2026-12-15（平台实测后打磨）

实测 71.67 / 榜首 75.00，差距不大，本轮只补证据组织，不动主链路判定。

新增
- `RUBRIC.md`：五维加 GitHub 链接逐行对到具体文件与 `result.json` 字段，未覆盖项单独列原因，不写自评分。
- 零字节输入分支：`io_probe.read_table` 遇 0 字节文本表返回空表，走空表降级，`status=partial` 且 `findings=[empty_input_table]`。此前会抛 `EmptyDataError` 落成 `pipeline_failed`，语义上把"表是空的"说成"管线坏了"。
- `fault_injection.py` 增加零字节空表、仅表头、GB18030 编码、日期全不可解析四个场景，总类数 7 → 10。

变更
- `consistency_check.py` 输出增加 `passed` 字段与一行中文通过条数，便于评审直接读"通过多少条"。
- `audit/redteam.md` 并入 `audit/defect_log.md`，内容一字未删，为 `RUBRIC.md` 腾出文件位（包内仍为 50 个文件）。

## 0.8.1 — 2026-12-15（pandas 3 兼容性修复）

根因
- `build_input_inventory()` 统计单位串时用 `sorted({... frame[col].astype(str).str.strip().unique() ...})`。字段不足的行被 pandas 补成 NaN（float）：pandas 2.2 的 `astype(str)` 把 NaN 变成 `"nan"` 字符串，集合里全是 str；pandas 3 的 `str` dtype 保留 NaN，float 与 str 混进同一个 `sorted()`，抛 `TypeError: '<' not supported between instances of 'float' and 'str'`。最小示例自带一行字段不足的注释行，所以在 3.x 上 `status=fail`，在 2.2.3 上 `status=ok`。

修复
- 新增 `text_series()`：任意列先归一成"纯文本、缺失为空串"再进 `set()/sorted()`；`build_input_inventory` 的逐列统计、单位串清单、batch/matrix/site/lab 判空都改走它。
- 新增 `coerce_numeric()`：数值比较统一 `pd.to_numeric(errors="coerce")`，混合列先做全角数字与千分位归一；"有值但不是数字"的格数作为 `mixed_dtype_coerced` 回报，空白格不计。计数为 0 时不输出该键，正常报告零漂移。
- 新增 `sort_by_keys()`：排序键按 dtype 分支，数值/布尔/时间保持原样，其余转文本；替代去重与输出两处 `sort_values`。
- 新增 `as_number()`：`valid_range`、`iqr_k`、`mad_z_threshold`、`min_group_size` 统一转 float，YAML 里带引号的数值不再与 float 直接比较。
- 新增 `ColumnTypeError`：比较处捕获 `TypeError` 后带列名、行号、该格原值，顶层落 `finding.code=mixed_dtype_comparison`，不是笼统的 `pipeline_failed`。

兼容
- `result.json` 字段集与类型不变：三案例逐键比对（全递归键集合），result.json 220/197/223 个键、qc_report.json 198/165/204 个键，旧键集合与新键集合完全相同，删除 0、新增 0、类型变化 0；case-01 的 6 个契约字段全部在、类型一致。
- `mixed_dtype_coerced` 只在 >0 时进 `qc_report.json#outliers` 与顶层 `flags`；文件输入路径下 `value` 恒为 float/None，正常案例不会出现该键。

自测
- `fault_injection.py` 增加 `mixed_dtype_cells`（数值 + 文本 + 空单元格 + 字段不足行），场景 10 → 11。
- pandas 3.1.2 与 2.2.3 各跑一遍：11/11；全量自测 9/9、input_shapes 11/11、schema 11 项 pass、independent 3540 格 0 差异、goldless 2/2、assertions 7/7、confidence all_pass。
- 三案例 `clean.csv` 与 v0.8.0 逐字节相同（SHA256 相等），排序改写没有改变任何输出行序。

改动文件（8）
- `scripts/clean_pipeline.py`、`selftest/fault_injection.py`、`selftest/fault_report.json`、`selftest/test_report.json`、`gain_report.json`、`README.md`、`SKILL.md`、`compliance.json`（另有本 `CHANGELOG.md`）。
## 0.8.2 — 2026-12-16（代表用例与基线口径补强）

背景：评分反馈"只有最小双表用例、没有可复算的 baseline 增益数字"。本轮只补证据，不动清洗判定。

改动文件（相对 v0.8.1，共 10 个）：`CHANGELOG.md`、`SUBMISSION.md`、`USAGE.md`、`audit/defect_log.md`、`selftest/baseline_compare.py`、`selftest/fault_injection.py`、`selftest/run_selftest.py`、`gain_report.json`、`selftest/test_report.json`、`compliance.json`；新增 `selftest/use_cases.py`，删除 `audit/audit_rounds.md`（正文并入 defect_log.md）。

新增
- `selftest/use_cases.py`：现场生成三个代表用例并逐条比对期望——多表关联（测量 5 行 + 台账多一个样品，期望 `key_alignment_gap`，affected_rows=1）、脏数据+GB18030 编码（缺列、重复键、千分位、无法解析、空值）、空输入（只有 case.json）。输出 JSON 含输入、期望、实际、通过与否。
- 基线指标扩到六项：`field_coverage`（契约列覆盖率）、`error_rows_identified`、`seconds`、`manual_steps`、`rework_rounds`、`wrong_rows`。`baseline_compare.py` 在夹具缺失时自动调用 `build_mock_cases.py` 现场生成，命令即可复算。

变更
- `audit/audit_rounds.md` 正文并入 `audit/defect_log.md`（内容一字未删），为 `use_cases.py` 腾出文件位，包内仍为 50 个文件。
- `selftest/fault_injection.py` 与 `selftest/run_selftest.py` 在夹具目录不存在时用 `build_mock_cases.py` 现场生成到临时目录（跑完清理），干净解压目录不再依赖外部 `_evidence`：前者 11/11、后者 9/9 均可直接复现。
- `USAGE.md` 新增"干净解压后先跑这两条"与三条复算命令，章节重编号；`SUBMISSION.md` 增 0.8.2 节，补用例表与基线表，异常场景数改 11/11。

实测（本机真实运行）
- `selftest/use_cases.py`：3/3，多表 ok/5 行/`key_alignment_gap`、脏数据 ok/5 行/去重 1、空输入 fail/0 行。
- `selftest/baseline_compare.py`：1188 键，人工改键 779 → 0；值正确率 0.3785 → 1.0；字段覆盖 0.133 → 1.0；人工步骤 6 → 2；返工 2 → 0；三例总耗时约 2–5 s → 3–6 s（同机单次、逐次有波动，精确值见 `gain_report.json` 的 `seconds_*` 字段；本包更慢，换的是覆盖与自检）。
- `selftest/fault_injection.py` 11/11；`selftest/run_selftest.py` 9/9。

## 0.8.3 — 2026-12-16（规范增益报告：根目录 gain_report.json）

背景：第二轮评分反馈包根目录缺规范 `gain_report.json`（"使用增益"与"增益报告/效率与轮次"计分项）。本轮只迁位置、同步引用与版本号，不动清洗判定、对比口径与任何实测数字。

变更
- 将真实运行产物 `selftest/gain_report.json` 迁到包根 `gain_report.json`（`baseline_compare.py` 在干净副本中的真实输出，秒数等不利项原样保留，不手改数字）。
- `selftest/baseline_compare.py` 的 `--report` 默认值从 `selftest/gain_report.json` 改为 `<包根>/gain_report.json`，文档字符串同步；干净解压后直接跑 `python selftest/baseline_compare.py` 即写根目录规范报告，夹具缺失时仍自动调用 `build_mock_cases.py` 现场生成。
- 同步路径引用：`README.md`、`USAGE.md`、`RUBRIC.md`、`SUBMISSION.md`、`innovation.md`、`audit/defect_log.md`、`audit/scorecard.csv`、`CHANGELOG.md`。`selftest/run_selftest.py` 全文不引用 gain_report，无需改动。
- `USAGE.md` 的复算命令改为包内自洽：`python selftest/baseline_compare.py`（默认写根 `gain_report.json`）与 `python selftest/fault_injection.py`（默认工作目录 `selftest/fault_runs`，属 compliance 排除的生成物目录）。
- `README.md` 异常场景口径改为与实测一致的 11/11（原文写的 7 个场景/10/10 是旧稿残留）。

兼容
- 包内仍为 50 个文本文件（迁移不是新增）；清洗代码、规则、输出契约与 v0.8.2 相同；`result.json` 字段不变。

实测（本机干净副本真实运行）
- `selftest/baseline_compare.py` rc=0：1188 键，人工改键 779 → 0；值正确率 0.3785 → 1.0；字段覆盖 0.133 → 1.0；人工步骤 6 → 2；返工 2 → 0；三例总耗时约 2–5 s → 3–6 s（本包更慢，如实保留，精确值见根 `gain_report.json`）。


## 0.8.4 — 2026-12-17（提升轮：五类清洗逐行决策、质量报告独立重算、五维提升审计）

- `clean_pipeline.py` 新增 `build_cleaning_decisions()`：在最终 clean_out/rejects 之后生成五类清洗处理（编码与结构、主键归一与对齐、缺失分级、单位量程与异常、日期归一与去重）的 before/after 汇总 `qc_report.json["cleaning_decisions"]` 与逐行明细 `decisions.csv`（22 列、唯一 `decision_id`），并登记到 `manifest.outputs` 与 `result.outputs`；主状态 `ok/partial/fail` 判定不变。
- `consistency_check.py` 新增 result/rejects/manifest 账目互证、质量报告声明值从 clean.csv 独立重算（逐条 `.recomputed/.match_flag`、与 `result.reconciliation/flags` 一致）、五类决策汇总与 decisions.csv 逐行核对；基础 77 项 + 重算 38–42 项 + 决策 16 项 = 每例 109–113 项；新增 `--negative-test` 5 类定向篡改全部拦截（15/15）。
- `selftest/build_mock_cases.py` 为三夹具生成 `input/quality_report.md`（case-01 18 条、case-02 16 条全匹配；case-03 16 条含 1 处故意偏差 TSS observed_rows 41 vs 40）；`selftest/quality_rating.py` 改临时目录运行并写 `cleaning_audit`（baseline 1.83 → skill 4.75，claims 50/50，consistency 331/331，negative 15/15）。
- 报告刷新：`selftest/test_report.json` 9/9、`selftest/fault_report.json` 11/11、`selftest/quality_report.json`、根 `gain_report.json`；`RUBRIC.md` 补五维得分差距审计、覆盖矩阵、三案 before/after 与公开来源调研记录；`SKILL.md`/`SUBMISSION.md`/`README.md` 同步 9 产物与命令。
- 包内仍 50 个文本文件。

## 0.8.5 — 2026-12-18（最终复核 P0/P1 修复）

- `scripts/contract_guard.py`：`DEFAULT_STATUS_ENUM=["ok","partial","failed"]`；`normalize_contract()` 兼容 fields 列表/JSON Schema/仅 required；新增 `status_enum()`、`complete_result()`、`validate_result()`；失败统一输出 `failed`，按 `case.json#output_contract` 动态枚举补齐必填字段和类型，失败也写合法 `result.json`。
- `scripts/clean_pipeline.py`：blocked 分支 `final_status="failed"`，所有成功/失败/兜底出口调用 `complete_result()`；量程超限追加 `invalid_range` 与 `out_of_range` flags，`missing_level="invalid_range"`，保留 `value_raw`/`value`。
- `scripts/normalize.py` + `rules/rules.yaml`：`entry_missing` 移除 `"9999"`，正的可解析数值先走量程判定，新增 `positive_numeric_tokens: []` 与依据；`-999` 等负数哨兵保持 `entry_missing`。
- `scripts/consistency_check.py`：`ALLOWED_LEVELS` 增加 `invalid_range`，缺失级别自洽检查同步适配。
- `selftest/*`：契约 status 期望统一 `failed`；独立重算新增单位感知量程判定；goldless 在干净副本无夹具时临时生成夹具并在用后清理；包内自测全部通过。
- 包内 49 个文本文件。

## 0.8.6 — 2026-12-19（回归加固：GitHub 入口、SKILL 压缩、无 BOM UTF-16 与过度 partial 修正）

- 根目录新增 `GITHUB_URL.txt`（第 50 个文件），首行为公开仓库 URL。
- `scripts/io_probe.py`/`read_table()`：无 BOM 且字节流符合 NUL 奇偶规律时识别 UTF-16-LE/BE，记录 `utf16_without_bom=true`、`encoding_source=nul_pattern`；不规则 NUL 仍显式 `binary_content` 失败；`LIMITS.md`/`SKILL.md`/`USAGE.md` 统一表述。
- `scripts/clean_pipeline.py`：未知分析物比例先按 `key_normalization.analyte.alias` 归一后与标准字典比对；`a0-p2-effluent`（本可对齐并保留质量提示）与 `a0-p3-lake` 不再过度降级，`status=ok`，LOD/不插补 uncertainties 原样保留。
- `scripts/assertions_check.py`：AS-4 三状态枚举、AS-5 声明并实测无 BOM UTF-16、七态缺失等级含 `invalid_range`；`selftest/fault_injection.py` 扩为 13 类（新增无 BOM UTF-16、只读输入）。
- `selftest/baseline_compare.py`：`gain_report.json` 明确 `arm_type=non_agent_script_baseline`、`real_agent_arm=false`、`use_gain_local=0`、`use_gain_status=unverified`；无真实双 Agent 臂时不计增益。
- `SKILL.md` 压缩：长表、边界说明与自测矩阵迁到 `USAGE.md`/`LIMITS.md`，保留主流程、命令、输入输出契约与失败出口，控制 ≤7500 B。
- 外部新增 7 边界夹具（无 BOM UTF-16、GB18030、全列缺失、未知单位、主键冲突、损坏 CSV、只读输入）并独立重复回归；包内 50 个文本文件。

## 0.8.7 — 2026-12-19（窄范围收尾：文档现状清理与增益标注）

- 统一 `SUBMISSION.md`、`RUBRIC.md`、`USAGE.md`、`CHANGELOG.md` 的公开仓库入口表述，保留根目录 `GITHUB_URL.txt`。
- `selftest/baseline_compare.py` 与根 `gain_report.json` 新增 `usage_gain=0`、`usage_gain_status=unverified`，保持 `arm_type=non_agent_script_baseline`、`real_agent_arm=false`、`use_gain_local=0`、`use_gain_status=unverified`；真实同模型同权限同预算双 Agent 臂仍缺失，不把脚本基线写成 Agent 增益。
- 清洗脚本、p2/p3 契约、`fault_injection`、无 BOM UTF-16、SKILL frontmatter 与 50 文件上限保持零回退；`compliance.json` 按最终文件重生成。

## 0.8.8 — 2026-12-20（文档发布口径中性化）

- 全包文档清理会随发布时点过期的仓库与流程状态描述，移除远端状态断言与 commit 记录；统一为“版本与发布信息以 `CHANGELOG.md` 和仓库 main 分支为准”，保留 `GITHUB_URL.txt` 与公开仓库地址，不写入无法核实的 commit。
- 当前版本引用更新至 v0.8.8；`scripts/compliance_check.py` 与 `selftest/baseline_compare.py` 生成的报告增加 `package_version` 字段，`compliance.json` 与 `gain_report.json` 同步更新。
- `gain_report.json` 继续标注 `arm_type=non_agent_script_baseline`、`real_agent_arm=false`、`usage_gain=0`、`usage_gain_status=unverified`；真实同模型同权限同预算双 Agent 臂仍未验证。
- 清洗脚本、规则、契约、边界夹具、`SKILL.md` 主流程与 50 文件上限保持零回退。
