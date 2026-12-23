# CHANGELOG

版本号按“行为是否改变”划分：规则或输出口径变了记为次版本，只修实现缺陷记为修订号。

## 0.8.11 — 2026-12-22

动态规则别名数组与字段级 provenance 修复，并同步未知单位文档口径
- 别名数组解析：`data_dictionary.json/yaml` 与 `case.json` 规则段的别名 list/tuple/set 直接展开为列表，兼容 JSON/Python 列表字符串与英文逗号、中文逗号、分号、竖线、空白等分隔写法；别名比较统一 NFKC、大小写、空白及连字符/下划线归一。`rules_snapshot.yaml` 中别名保持可展开列表，不再写入字符串 repr；外部 LOD、有效范围、零值语义与单位规则可命中的同一 canonical analyte 的全部别名。
- 字段级多来源 provenance：`input_rules.analytes[*].field_sources` 为每个实际参与字段按优先级保留多条来源记录，含来源文件、规则项、取值、优先级与 effective 标记；另给 `field_sources_effective`。保留冲突列表；多规则文档场景中零值/单位/LOD/别名可追溯到 data_dictionary、qc_rules、work_order 与 case.json；无输入规则文件时回退内置 `rules/rules.yaml` 并如实写 `fallback` 来源，不伪造来源。
- 未知单位与文档同步：未知单位行保留原值与原单位，补写 `unit_basis=observed_unconverted` 与 `unit_unknown_kept_raw`、`unit_converted=false`，并正确计入单位保留与字典外保留计数；SKILL、README、USAGE、SUBMISSION、LIMITS、references/notes 与 SCHEMA_ASSUMPTIONS 同步为 `status=ok`、`unit_status=ok`，低词表覆盖仅核心列缺失或数值无法恢复时降级为 partial。
- 回归测试：`selftest/run_selftest.py` 稳健性回归由 5 条扩为 8 条，新增别名数组与外部 LOD/范围、混合规则文档 provenance、文档同步与内置回退三项；既有 9/9 主自测、13 类故障注入、11 项输入形态、schema 移植、无金标准、独立复算与契约检查保持通过。
- 当前版本引用更新至 v0.8.11；`compliance.json` 与 `gain_report.json` 按最终文件重生成；清洗红线、数值口径与 50 个文本文件上限不变。

## 0.8.10 — 2026-12-21

输入鲁棒化与动态规则吸收（不改变既有清洗契约与四级缺失红线）
- 文件发现与读数：`find_input_multi` / `discover_input_tables` 支持嵌套子目录、大小写文件名与 case.json 表提示；找不到固定 measurements 文件名时，自动识别说明文件之外的表并按文件名线索、数值列数与行数选主测量表；登记表按显式参数、文件名或列集合识别，不抢占主表。`step_read` 不依赖文件名包含 measure；`--rules` 缺省使用包内 `rules/rules.yaml`。
- 动态规则吸收：新增输入规则解析与合并（`data_dictionary.md/json/yaml`、`qc_rules.md`、`work_order.md`、case.json 规则段），解析指标别名、单位、LOD、有效范围、零值语义与允许填补规则；输入规则与内置规则冲突时输入优先并写 `source`、`basis`、`merged_sources` 与冲突记录。
- 字典外指标与未知单位回退：字典外指标保留可解析数值到 `value`，不判物理量程与 LOD（输入规则给出时按输入规则判）；未知单位保留原单位与原值并写 `unit_converted=false`、`unit_unknown_kept_raw`，不排除该行；零值默认按 `true_zero` 并写 `zero_basis=default_observed_zero`，输入明确零为未检出/缺失时按 `below_lod` 或 `entry_missing` 处理。
- 通用单位换算：扩展 `UNIT_CATALOG` 覆盖常见质量浓度、摩尔浓度、ppm/ppb、电导与浊度等量纲及常见写法；同量纲按因子换算并写 basis；ppm/ppb 仅在水样密度假设下换算并在 basis 明示，非水样不自行假设。
- 保守模式口径：`input_confidence` 公式与参考信号保留，仅在核心列缺失（必需列命中率 < 0.6 或缺失 sample_id/analyte/value_raw 等关键列）时降级；字典外指标、未知单位与低词表覆盖不再仅凭词表覆盖把整单降为 partial，异常计数、flags 与 uncertainties 保留审计信息。
- 回归测试：`selftest/run_selftest.py` 新增 5 条稳健性回归（data.csv 最小输入、嵌套无 case.json 且缺省规则、Glucose 字典外指标与零值、qc_rules 零值与 LOD、data_dictionary 动态 LOD/量程/填补/别名）；故障注入更新未知单位场景并保持 13 类；置信度扫描改为核对参考信号不降级。
- 当前版本引用更新至 v0.8.10；`compliance.json` 与 `gain_report.json` 按最终文件重生成；50 个文本文件上限、SKILL.md 主流程与已有案例输出保持不回退。

## 0.8.9 — 2026-12-21

文档净化与版本同步（不改变清洗规则、输出契约与核心脚本行为）
- 全包清理与技能功能无关的外部流程描述、自我免责声明和对照过程术语；README、RUBRIC、SUBMISSION、USAGE、LIMITS、SCHEMA_ASSUMPTIONS、audit、innovation 改为面向使用者的中性说明。
- `RUBRIC.md` 改为“质量覆盖与自测说明”；`audit/scorecard.csv` 改为自检表，`audit/defect_log.md` 改为缺陷与常见问题记录；统一为面向使用者的中性说明。
- `selftest/baseline_compare.py` 与 `gain_report.json` 改为 `comparison_scope=local_script_baseline`、`assistant_run_measured=false`、`usage_gain=0`、`usage_gain_status=unverified` 与中性 `scope_note`；关键指标数值与计算口径不变，耗时按本次运行重新实测写入。
- `selftest/quality_report.json` 与 `quality_rating.py` 的文案改为中性“质量对照（1–5 级）”；数值不变。
- `selftest/independent_recompute.py` 在夹具缺失时自动临时重建夹具并清理，使干净解压副本不依赖包外目录即可完成独立复算，断言口径不变。
- 当前版本引用更新至 v0.8.9；`compliance.json` 按最终文件重生成；核心脚本、规则、边界夹具、`SKILL.md` 主流程与 50 文件上限保持零回退。

## 0.8.8 — 2026-12-20

- 文档发布口径中性化：清理会随发布时点过期的仓库与流程状态描述，统一为“版本与发布信息以 `CHANGELOG.md` 和仓库 main 分支为准”，保留 `GITHUB_URL.txt` 与公开仓库地址。
- `scripts/compliance_check.py` 与 `selftest/baseline_compare.py` 生成的报告增加 `package_version` 字段，`compliance.json` 与 `gain_report.json` 同步更新。
- 清洗语义、契约、夹具与 50 文件上限零回退。

## 0.8.7 — 2026-12-19

- 统一文档中的公开仓库入口表述，保留根目录 `GITHUB_URL.txt`。
- `gain_report.json` 增加脚本基线边界字段 `usage_gain=0`、`usage_gain_status=unverified`；清洗脚本、契约与故障注入零回退。

## 0.8.6 — 2026-12-19

- 新增根目录 `GITHUB_URL.txt`（第 50 个文件）；压缩 `SKILL.md` 并保持 frontmatter 合法。
- 支持无 BOM 且 NUL 奇偶分布规律的 UTF-16-LE/BE，记录 `utf16_without_bom=true` 与 `encoding_source=nul_pattern`；不规则 NUL 仍判 `binary_content`。
- 未知指标名先走别名归一，再判断字典未收录比例，减少保守模式误降级。
- `fault_injection.py` 扩为 13 类（新增无 BOM UTF-16 与只读输入）；`assertions_check.py` 覆盖三状态枚举、UTF-16 与 `invalid_range`。

## 0.8.5 — 2026-12-18

- `contract_guard.py` 动态读取契约状态枚举并补齐失败出口必填字段；失败统一输出 `failed`，所有出口调用 `complete_result()`。
- 量程超限使用 `missing_level="invalid_range"`，追加 `invalid_range` 与 `out_of_range` flags，保留原值供复核；`9999` 不再作为默认缺失哨兵。
- `consistency_check.py` 接受 `invalid_range`；独立重算支持单位感知量程判定；自测全部更新并通过。

## 0.8.4 — 2026-12-17

- `clean_pipeline.py` 新增五类清洗处理 before/after 汇总 `qc_report.json#cleaning_decisions` 与逐行明细 `decisions.csv`，并登记到 `manifest.outputs` 与 `result.outputs`；主状态判定不变。
- `consistency_check.py` 新增 result/rejects/manifest 账目互证、质量报告声明独立重算与五类决策逐行核对；新增 `--negative-test` 5 类定向篡改验证。
- 夹具增加 `input/quality_report.md`；`quality_rating.py` 在临时目录运行并写入 `cleaning_audit`。

## 0.8.3 — 2026-12-16

- `baseline_compare.py` 默认将脚本基线对照报告写到包根 `gain_report.json`，夹具缺失时自动生成；同步文档与版本引用，不改变清洗判定与实测口径。

## 0.8.2 — 2026-12-16

- 新增 `selftest/use_cases.py`：现场生成三个代表用例（多表关联、脏数据+GB18030、空输入）并比对期望。
- 基线指标扩展为字段覆盖、错误行识别、耗时、人工步骤、返工修订与错误行数；`fault_injection.py` 与 `run_selftest.py` 支持现场重建夹具。

## 0.8.1 — 2026-12-15

- pandas 3 兼容性修复：新增 `text_series()`、`coerce_numeric()`、`sort_by_keys()`、`as_number()` 与 `ColumnTypeError`，避免缺失值 float/str 混排及混合列比较报错。
- `result.json` 与 `qc_report.json` 字段集和类型保持不变；三案例 `clean.csv` 与 v0.8.0 逐字节相同。
- 故障注入增加混合类型场景；pandas 3.1.2 与 2.2.3 均通过全套自测。

## 0.8.0 — 2026-12-15

- 零字节文本表返回空表降级：`status=partial`、`findings=[empty_input_table]`，不再落成管线异常。
- `fault_injection.py` 增加零字节空表、仅表头、GB18030、日期全不可解析等场景。
- `consistency_check.py` 输出增加 `passed` 字段与中文通过条数；`RUBRIC.md` 改为证据与字段对应说明。

## 0.4.0 — 2026-12-14

- 默认关闭 `--allow-impute` 与 `value_stat_lower`（LOD/2）；`below_lod` 只打 `censored_not_imputed`，仅在显式参数下输出替代值。
- 新增 `input_probe.py`，支持 CSV→PDF 文本层→OCR 的输入探测与显式降级。
- 去重键加入 batch，保留“主键相同、批次不同”的 `similar_row_diff_batch`；新增质量报告声明对账 `report_vs_clean`。
- 新增 `input_shapes.py` 与 `goldless_run.py`；`schema_map` 命中率按必需列计算。

## 0.3.0 — 2026-12-14

- 新增 `schema_map.py` 四级列名匹配（exact→alias→fuzzy→semantic）与低置信告警；未知缺失标记进入 `unmapped_tokens` 台账，不静默当 NaN 或真零。
- 缺失标记冲突按 `below_lod > not_measured > entry_missing` 固定优先级；LOD 缺失时显式标记 `lod_missing_for_below_lod`。
- 新增独立第二实现 `independent_recompute.py`、`schema_portability.py`、`SCHEMA_ASSUMPTIONS.md`。

## 0.2.3 — 2026-12-14

- 结构噪声行同时检查 `sample_id` 与 `analyte` 两列，修复注释写在样品号列时漏判。
- 单位表补 `g/L` 别名与换算因子。

## 0.2.2 — 2026-12-14

- 缺 `lab_register.csv` 时返回空登记表并跳过对齐，不再抛 `StopIteration`。

## 0.2.1 — 2026-12-14

- 只有表头的空表走 `status=partial` 与 `empty_input_table` 降级；失败出口也输出合法 `result.json`。

## 0.2.0 — 2026-12-14

- 列头单位按指标量纲类别判断兼容性，不兼容时回退并标 `header_unit_inapplicable`。
- 行数账目改为记录读取时原始行数；换算成功写标准单位；修复排序键丢失导致的 KeyError。

## 0.1.2 — 2026-12-14

- 收紧值内嵌单位正则，纯数字不再被拆成“值 + 伪单位”。

## 0.1.1 — 2026-12-14

- 编码探测改为“有 BOM 用 BOM，否则按候选顺序与列数一致性选择”，避免 UTF-8 被误判为 UTF-16。

## 0.1.0 — 2026-12-14

- 首版：规则表、清洗主管线、一致性检查、契约守卫、合规检查、夹具生成器、自测与故障注入、基础文档。
