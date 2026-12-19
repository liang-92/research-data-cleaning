# SUBMISSION（research-data-cleaning）

## 好任务

科研汇总表的清洗是"看起来简单、实际最容易出错"的一类任务：数据本身不缺，缺的是判断依据。同一张表里，`<0.05` 是"测了但没测出来"，`-999` 是"记录丢了"，`0` 可能真是 0（称重法），也可能不是（pH）。三者混成一个空值再去填均值，结果表就再也无法证明自己是对的。

这题的真实难点不在算法，在可核验：每个字段的处理要有规则和依据，清洗结果要能直接支撑下游统计，整个过程要能按记录复跑并逐字段核对。这三点正是本包的全部设计目标。

## 好作品

一个规则外置的清洗管线，加四道交付前闸门。

**规则层**（`rules/rules.yaml`）：11 个指标的量程、LOD、0 有效性、填补许可与依据；单位别名与换算因子；四级缺失词表与固定判定顺序；3×IQR 组内离群判据；去重优先级；结构噪声前缀；日期格式与歧义策略；输出浮点格式与排序键。改规则不改代码。

**执行层**（`scripts/`）：编码/分隔符/BOM 探测 → 结构噪声剔除 → 主键归一化 → 值/单位/日期归一化 → 越界与离群标记 → 按优先级去重 → 跨表对齐 → 规则允许的填补 → 输出 9 个文件（clean.csv、rejects.csv、decisions.csv、qc_report.json、schema.json、manifest.json、rules_snapshot.yaml、run.jsonl、result.json）。

**闸门**：`consistency_check.py`（每例 109–113 项回读比对：基础 77 项 + 质量报告声明独立重算 38–42 项 + 五类清洗决策 16 项；含 `--negative-test` 5 类篡改注入）、`contract_guard.py`（两种契约写法）、`compliance_check.py`（50 文件/500KB/2MB/无符号链接/无凭证/frontmatter）、`selftest/`（三夹具 × 三次 + 11 类异常注入 + naive 基线对照 + 五类清洗审计 + 质量报告重算）。

**文档**：SKILL 按"适用/不适用/输入/步骤/输出/降级/自查"固定顺序；references 四篇分别解决"字段叫什么意思""字典怎么填""契约怎么写""为什么这样定"。所有失败模式写进 LIMITS，包括 ppm≈mg/L 的密度假设这种会真出偏差的地方。

## 好效果

以下数字全部来自本包在本机的真实运行，可按下表命令复现。

| 指标 | 结果 | 复现命令 | 证据文件 |
|-|-|-|-|
| 自测通过率 | 9/9（3 夹具 × 3 次） | `python selftest/run_selftest.py` | `selftest/test_report.json` |
| 值正确率 | 1.0 | 同上 | 同上（`value_accuracy`） |
| 缺失分级正确率 | 1.0 | 同上 | 同上（`level_accuracy`） |
| 字段完整率 | 1.0 | 同上 | 同上（`field_completeness`） |
| 异常场景通过率 | 11/11 | `python selftest/fault_injection.py` | `selftest/fault_report.json` |
| 代表用例 | 3/3（多表关联、脏数据+GB18030、空输入） | `python selftest/use_cases.py` | 命令输出 JSON（本报告第四节） |
| 字段覆盖（vs naive 基线） | 0.133 → 1.0 | `python selftest/baseline_compare.py` | `gain_report.json` |
| 人工步骤数 | 6 → 2 | 同上 | 同上（`manual_steps_*`） |
| 报告一致性 | 113/113、109/109、109/109 全过（每例含重算 42/38/38 条与决策检查 16 条） | `python scripts/consistency_check.py --output-dir <dir> --negative-test` | `<dir>/consistency.json` |
| 契约校验 | 通过（三种契约形态各覆盖一次） | `python scripts/contract_guard.py --case ... --result ...` | `<dir>/contract_report.json` |
| 需人工改表行数 | 779 → 0（同 1188 个键） | `python selftest/baseline_compare.py` | `gain_report.json` |
| 值正确率（vs naive 基线） | 0.3785 → 1.0 | 同上 | 同上 |
| 返工轮次 | 2 → 0 | 同上 | 同上 |
| 单例全链路耗时 | 2.2–5.0 秒（同机波动，取决于磁盘与启动开销） | 同上 | 同上（`seconds`） |
| 包体积 | 50 个文本文件（字节数见 `compliance.json` 与本轮交付回报，不含运行产物） | `python scripts/compliance_check.py --root .` | `compliance.json` |

需要说明的口径：

- 夹具是**合成数据**（`case.json` 里 `provenance=synthetic`），金标准由生成器同步落盘，不是事后补写。平台下发的真实案例本地不可获取，因此这里的"正确率"证明的是**管线在已知真值下的行为正确**，不等于平台三个案例的得分。
- "需人工改表行数 0"是在"规则允许的填补不计错、非检出不算错"的口径下；本包在 1188 个键里做了 2 处电导率批次中位数填补，已在 `gain_report.json` 的 `rule_allowed_imputations_skill` 字段单列。
- 修复过的缺陷全部留在 `audit/defect_log.md` 与 `CHANGELOG.md`，包括本次开发中真实踩到的 12 类问题（编码误判 UTF-16、小数被当单位、列头单位误伤 pH、行数账目不平、空表崩溃、缺登记表崩溃、夹具生成器自污染等），逐条带现象/修复/复测。


## 0.8.2 补强（代表用例与基线口径）

本轮只补证据与可复算数字，不动判定逻辑。

**三个代表用例**（`python selftest/use_cases.py`，现场生成输入，逐条比对期望）：

| 用例 | 输入 | 期望 | 实际 |
|-|-|-|-|
| 多表关联 | 测量表 5 行 + 台账 4 个样品（台账多 S-4） | status=ok、clean 5 行、finding `key_alignment_gap`、affected_rows=1 | 全部吻合 |
| 脏数据+编码异常 | GB18030、缺 replicate/date 列、1 组重复键、千分位、无法解析值、空值 | status∈{ok,partial}、clean≥3 行、去重≥1、不崩 | status=ok、clean 5 行、去重 1 |
| 空输入 | 只有 case.json，无表格 | status=failed、0 行、不崩、findings 非空 | status=failed、0 行、`input_format_unreadable` |

**基线对照**（`python selftest/baseline_compare.py`，三夹具 1188 个键，真实运行）：

| 指标 | naive 基线 | 本包 |
|-|-|-|
| 需人工改的键 | 779 | 0 |
| 值正确率 | 0.3785 | 1.0 |
| 字段覆盖 | 0.133 | 1.0 |
| 人工步骤数 | 6 | 2 |
| 返工轮次 | 2 | 0 |
| 三例总耗时 | 约 2–5 秒 | 约 3–6 秒（本次实测见 `gain_report.json`） |

耗时是本包更慢（同机单次有波动，精确值见 `gain_report.json`）：多做的是编码探测、单位换算、去重与一致性自检。这项不粉饰，增量换的是上面四项。

## 按验收意见整改（0.3.0）

原自评 96 已作废，重算 87，下界 68。下调原因是真实案例未跑：E1–E3 的"逐键一致/四态正确/单位换算"都依赖"在题目真实输入上成立"，而本机没有 Playground CLI，取不到真实案例。

本轮补齐的四项硬证据：

- `selftest/independent_recompute.py`：不复用 `scripts/` 的独立第二实现，3540 键与主管线 0 差异，附 30 行抽检表。原"1188 键准确率 1.0"是夹具生成器自己写金标准的自证，现在有第二套代码路径兜底。
- `selftest/schema_portability.py`：4 类表头/哨兵变体 11 条断言，证明"字段名变了不会静默输出 0 行"，以及"非检出行的 value 一律 NULL、无 0 污染"。
- `SCHEMA_ASSUMPTIONS.md`：把表名、列名别名、哨兵词表、11 个指标的量纲/LOD/零有效性全部摊开，供对照题面。请优先核对第 3、4 节。
- `selftest/quality_rating.py`：增益主证据从功能计数改为四项质量评分（baseline 1.83 → skill 4.75）。

Linux 实跑通过（Python 3.12.11）：selftest 9/9、独立重算 3540 键 0 差异、schema 变体 11/11、compliance pass。包内 43 个文件（当时版本；当前为 50 个），全部文本，无 BOM、无 CRLF、无绝对路径、无缓存。

## 第二轮整改（0.4.0）

这一轮修的是与题面硬冲突的地方，不是打磨：

**题面禁令优先。** "Do not infer population statistics or impute missing/invalid source values" 是硬约束。此前 `--allow-impute` 默认开着，会对缺失行做批次中位数填补；`value_stat_lower` 也默认输出 LOD/2。两者都属于对缺失源值的替代，已全部改为默认关闭。现在默认产出里一个造出来的数都没有：`below_lod` 只打 `censored_not_imputed`，`value` 留空；需要替代值时用 `--emit-stat-lower`，列名自带 `derived_for_summary_only`，工单没要求就别开。

**入口不再只吃 CSV。** 题面同时给了 pdf-text-tool、pdf-render-tool、ocr-tool，案例又被描述成"已发表汇总表的转录"，这意味着表格可能是版面形式。新增形态探测：csv 直接读；PDF 先取文本层，取不到再 OCR；三条都不通时 `status=failed` 并写清尝试过什么，绝不输出 0 行表冒充结果。走了哪条路、抽到几行几列、置信度多少，都进 `result.json` 的 `extraction`。

**三个考点各补一条实现与用例。** 跨表重复且单位一处 mg/L 一处 ug/mL：换算到标准单位后识别为同一条测量。相似但不同批次：去重键加上 batch，主键相同批次不同的行保留并标 `similar_row_diff_batch`。质量报告对账：`quality_report.md` 声明的数与清洗表算出的数并排比对，不一致逐条列出。

**主链路不碰金标准。** `selftest/goldless_run.py` 先静态扫描 `scripts/` 确认没有 `_golden` / `clean_truth` / `golden` 引用，再把输入复制到没有金标准的目录实跑，528 行照常产出。

证据：`selftest/input_shapes_report.json`（5/5）、`selftest/goldless_report.json`（2/2）。

## 0.8.3 补强（规范增益报告置于包根）

评分反馈"包根目录缺 `gain_report.json`"。本轮只迁位置与同步引用，不动清洗判定、对比口径与实测数字：

- 真实运行产物迁到包根 `gain_report.json`（由 `selftest/baseline_compare.py` 在干净副本中现场跑出，含不利项：三例总耗时 2.551 s → 3.993 s，本包更慢）。
- `selftest/baseline_compare.py` 的 `--report` 默认值改为 `<包根>/gain_report.json`；干净解压后 `python selftest/baseline_compare.py` 一条命令即重算并写回根目录（夹具缺失时自动现场生成到 `selftest/fixtures`，中间产物在 `selftest/gain_runs`，均为 compliance 排除的生成物目录）。
- 包内仍为 50 个文本文件；`USAGE.md`、`README.md`、`RUBRIC.md`、`innovation.md`、`audit/defect_log.md`、`audit/scorecard.csv` 的引用路径全部同步为根 `gain_report.json`。

## 提交字段

- 作品入口：包根 `SKILL.md`
- 外部仓库链接：根目录 `GITHUB_URL.txt` 首行为公开仓库 `https://github.com/liang-92/research-data-cleaning`（未登录可打开）；上一轮 v0.8.6 已同步公开仓库并逐文件回读一致（HEAD 3b09177d5ab1），本包 v0.8.7 收尾修订由主控统一发布
- 版本：本包为 v0.8.7（基于 v0.8.6 清理过期 GitHub 同步陈述、补 usage_gain 未验证字段并保持清洗语义与 50 文件上限不回退；包内 50 个文本文件，含 compliance.json）
- 评分维度与产物的逐行对应见 `RUBRIC.md`，本文不重复自述

## 0.8.4 — 2026-12-17（提升轮：五类清洗证据与独立重算）

本轮只补真实效果证据与附加审计字段，**不改主命令 `status` 判定、不改 `ok/partial/fail` 口径、不回退 v0.8.3**；未提交平台、未填表，GitHub 发布状态以统一同步清单为准。

- **五类清洗处理逐行/汇总双账**：`clean_pipeline.py` 新增 `build_cleaning_decisions()`，在最终 `clean_out/rejects` 生成后写出 `qc_report.json["cleaning_decisions"]`（五类固定 `01_encoding_and_structure`、`02_key_normalization_and_alignment`、`03_missing_level_classification`、`04_unit_range_and_outlier`、`05_date_normalization_and_dedup` 的 before/after 汇总）与逐行明细 `decisions.csv`（22 列，唯一 `decision_id`，含主键/值/缺失/单位/异常/日期/去重 before/after 与 `final_decision`）；两者加入 `manifest.outputs` 与 `result.outputs`。三固定夹具行数：536→528、137→132、540→528，输入结构剔除均为 2。
- **质量报告独立重算对账**：三夹具 `input/quality_report.md` 共写入 50 条声明值；`consistency_check.py` 与 `quality_rating.py` 各自从 `clean.csv` 独立重算并逐条打 `.recomputed` 与 `.match_flag`。case-01 18/18、case-02 16/16 全匹配；case-03 16 条中 1 处故意偏差（`TSS.observed_rows` 声明 41、重算 40）被识别写入 `flags`，不改变 `result.status=ok`。
- **新检查正反例**：`consistency_check.py --negative-test` 对行数账、声明值重算、决策汇总、`result.reconciliation`、`decisions.csv` 行决策 5 类定向篡改全部拦截（三例合计 15/15，输出 `negative_all_blocked=true`）。
- **真实质量对照**：`selftest/quality_rating.py` 在临时目录运行，不污染包；不加载 Skill 基线四项均值 1.83 → 加载 Skill 4.75（`correctness 4.0/5.0/5.0/5.0`），`cleaning_audit` 记录三案 `five_class_cases_ok=3`、`reconciliation_claims_checked/passed=50/50`、`mismatches_detected=1`、`consistency_checks_total/passed=331/331`、`negative_tests_total/blocked=15/15`。
- **边界不削弱**：`fault_injection.py` 11/11（空文件 partial、仅表头 partial、GB18030 ok 0 替换、主键冲突 ok 且重复主键 0、日期全不可解析 ok 且保留未解析计数）；`input_shapes.py` 11 项、`schema_portability.py` 11 条、`independent_recompute.py` 3540 键 0 差异、`use_cases.py` 3/3 全部在干净解压包复跑（命令原文见本轮交付回报）。
- **文档同步**：`SKILL.md` 产物表补 `decisions.csv` 与 `cleaning_decisions`；`RUBRIC.md` 补五维得分差距审计、覆盖矩阵、三案 before/after 表、正反例口径与公开来源调研记录；`compliance.json` 按最终 50 文件重生成。

## 0.8.5 — 2026-12-18（最终复核 P0/P1 修复）

- **P0：契约枚举与失败出口**。`scripts/contract_guard.py` 的默认状态枚举改为 `["ok","partial","failed"]`；`normalize_contract()` 同时解析 fields 列表、JSON Schema 与仅含 `required` 的契约；新增 `status_enum()`/`complete_result()`/`validate_result()`，从 `case.json#output_contract` 动态读取枚举，成功与失败出口都补齐必填字段及类型，失败统一写 `status="failed"` 并落合法 `result.json`。`clean_pipeline.py` 的 blocked、空表、正常返回、顶层异常与 `main()` 兜底均调用 `complete_result()`；`a0_h2_badcols_b5d2` 返回 `{"status":"failed"}` 且严格契约校验通过。
- **P1：正数可解析值先量程判定**。`scripts/normalize.py` 新增 `is_entry_missing_token()`：正的可解析数值不默认命中 `entry_missing`，负数哨兵（`-999/-999.0/-9999`）仍按缺失；`rules/rules.yaml` 移除 `entry_missing.tokens` 中的 `"9999"`，增加 `positive_numeric_tokens: []` 与依据说明；`clean_pipeline.py` 超限时写入 `invalid_range`、`out_of_range` 两个 qc flag、`missing_level="invalid_range"`、`status="invalid_range"`，保留原值供复核；`consistency_check.py` 的 `ALLOWED_LEVELS` 与自洽检查同步支持 `invalid_range`。`a0-b2-units-conflict` 的 X-2 TP=9999 已改为 `invalid_range`，`a0-p1-river` 的 -999 保持 `entry_missing`。
- **回归**：三夹具自测 9/9、独立重算 3540 键 0 差异、11 类故障注入 11/11、输入形态 11/11、schema 变体 11/11、goldless 2/2、use_cases 3/3 均通过；最终以干净解压副本及独立回归证据目录为准。
- **文档**：`SKILL.md` 失败状态统一为 `failed` 并补充 `invalid_range` 说明；`SCHEMA_ASSUMPTIONS.md` 去除 `9999` 哨兵条目；包内 49 个文本文件，无 `__pycache__`/临时日志/二进制证据；未提交平台、未填表，GitHub 发布状态以统一同步清单为准。
