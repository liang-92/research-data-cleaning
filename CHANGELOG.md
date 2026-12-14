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
