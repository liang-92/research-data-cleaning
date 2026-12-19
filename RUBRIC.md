# RUBRIC 五维覆盖矩阵与得分差距审计 — 科研数据清洗（`challenge-a0e888fa`）

口径：**覆盖** = 包内有可执行证据、评审能按命令复算；**部分** = 有真实证据但仍有明确缺口；**缺失** = 没有产物。只列本包真实具备的证据，不预测分数、不编造外部作品或文献。当前版本 **v0.8.7**（基于 v0.8.6；窄范围收尾：清理过期 GitHub 同步陈述、补 usage_gain 未验证字段并保持全部清洗语义与 50 文件上限不回退）；历史平台口径：v0.8.3 平台两轮 71.6667 → 73.0000（主控记录）。

## 一、五维得分差距审计（已有证据 / 缺失证据 / 对应文件与字段）

| 维度 | 分值 | 已有证据（可在干净解压包复跑） | 缺失证据（如实记录） | 对应文件与 `result.json` 字段 |
|-|-|-|-|-|
| 实际效果 | 40 | 三固定夹具 `case-01-normal`、`case-02-boundary`、`case-03-fault` 的 9/9 自测通过，`value_accuracy/level_accuracy/field_completeness` 均 1.0；五类清洗处理逐行决策表 `decisions.csv` 覆盖 536/137/540 条输入行（清洗后 528/132/528 行），每行含 before/after 与五类决策；质量报告声明值独立重算 50/50 条通过，其中 `case-03-fault` 的 1 处故意偏差被对账识别并写入 `flags`；边界注入 11/11（零字节空表、仅表头、GB18030、主键冲突、日期全不可解析等）；代表用例 3/3；`input_shapes.py` 11 项；`schema_portability.py` 11 条；`independent_recompute.py` 独立第二实现 3540 键 0 差异 | 平台私有真实案例本地不可获取，无法把夹具正确率等同平台得分；平台评分细则原文未随包提供 | `scripts/clean_pipeline.py`、`scripts/consistency_check.py`、`selftest/build_mock_cases.py`、`selftest/test_report.json`、`selftest/fault_report.json`、`selftest/quality_report.json`；`result.json` 字段 `status`、`rows`、`findings`、`flags`、`missing_level_counts`、`reconciliation`、`outputs`、`evidence`；新增 `qc_report.json#cleaning_decisions` 与 `decisions.csv` |
| 使用增益 | 25 | 加载 Skill（`scripts/clean_pipeline.py` + `scripts/consistency_check.py`）与不加载 Skill 的朴素基线（`baseline/baseline_naive.py`）在同一批 3 夹具 1188 个键上真实运行：需人工改表行数基线 779 → Skill 0，值正确率 0.378514 → 1.0，字段覆盖 0.133333 → 1.0，人工步骤 6 → 2，返工轮次 2 → 0；四项质量分基线 1.83 → Skill 4.75（真实评分脚本输出）；耗时 Skill 5.614 s 慢于基线 3.647 s（干净解压副本实测），如实保留不利项 | 基线由本包实现，虽全文交付可替换重跑，仍非独立第三方；平台私有输入上的增益未知 | `baseline/baseline_naive.py`、`selftest/baseline_compare.py`、`gain_report.json`（`manual_fix_rows_*`、`value_accuracy_*`、`field_coverage_*`、`manual_steps_*`、`seconds_*`）、`selftest/quality_rating.py`、`selftest/quality_report.json`（`average`、`cleaning_audit`）；`result.json#outputs`、`#reconciliation` |
| 创新增益 | 15 | 规则外置 `rules/rules.yaml`（11 指标量程/LOD/零有效性、单位换算、四级缺失词表、3×IQR/MAD、去重优先级、日期策略）；五类清洗处理逐行 before/after 决策与汇总账（编码结构、主键对齐、缺失分级禁填补、单位量程异常、日期去重）；质量报告声明与清洗表双向独立重算（管线一次 + `consistency_check` 与 `quality_rating` 各自重算）；`consistency_check.py --negative-test` 5 类篡改全部被拦（15/15 跨三例）；`selftest/input_shapes.py` 的 S7 异常值三选一、S5 报告对账、S11 UTF-16 等 | 未引入外部新颖算法；创新点属于工程化可核验流程，不是统计/清洗算法首创；无公开同类高分提交可对比（检索记录见本文第六节） | `rules/rules.yaml`、`scripts/clean_pipeline.py#build_cleaning_decisions`、`scripts/consistency_check.py#run_negative_tests`、`selftest/quality_rating.py#recompute_claims`、`qc_report.json#cleaning_decisions`、`#report_vs_clean`、`result.json#reconciliation`、`result.json#flags` |
| 可靠体验 | 10 | 三夹具 × 3 次运行 9/9 全过、字段完整率 1.0；一致性检查每例 113/109/109 条通过、0 失败（含质量报告重算 42/38/38 条与决策检查 16/16/16 条）；11 类故障注入 11/11，覆盖空表、仅表头、编码异常、主键冲突、日期解析失败、损坏文件、未知单位、缺登记表、缺契约、混合类型；契约守卫三形态；主命令 `status=ok`、rc=0 对三例稳定 | 平台大输入上的性能/超时边界未实测；PDF/OCR 扫描件只在 `input_shapes` 用合成样本验证，未在真实论文 PDF 上测 | `scripts/consistency_check.py`（`--negative-test`）、`selftest/fault_injection.py`、`selftest/fault_report.json`、`selftest/run_selftest.py`、`selftest/test_report.json`、`scripts/contract_guard.py`、`LIMITS.md`；`result.json#status`、`#flags`、`#findings`、`#uncertainties`、`qc_report.json#cleaning_decisions`、`consistency.json` |
| 生态贡献 | 10 | 入口 `SKILL.md` 固定结构（适用/不适用/输入/步骤/输出/降级/自查）；`README.md`、`USAGE.md`、`CHANGELOG.md`、`LIMITS.md`、`RUBRIC.md`、`SUBMISSION.md`、`audit/defect_log.md`、本文件第六节；`references/` 说明字段/字典/契约/设计理由；`assertions_check.py` 7/7 把文档断言绑到可执行检查；50 文件/单文件 <500KB/总 <2MB/全文本合规 | 没有面向外部用户的教程视频或独立社区案例；根目录 `GITHUB_URL.txt` 指向公开仓库且未登录可访问，上一轮 v0.8.6 已同步公开仓库并逐文件回读一致（HEAD 3b09177d5ab1）；本包 v0.8.7 收尾修订由主控统一发布 | `SKILL.md`、`README.md`、`USAGE.md`、`RUBRIC.md`、`SUBMISSION.md`、本文件第六节、`scripts/compliance_check.py`、`compliance.json`、`assertions.json`、`scripts/assertions_check.py` |
| GitHub 公开链接（另 5） | +5 | 包内 `SKILL.md` 为作品入口 | 根目录 `GITHUB_URL.txt` 已写有效公开仓库 URL 且未登录返回 HTTP 200；公开仓库已含上一轮 v0.8.6 并逐文件回读一致，本包 v0.8.7 收尾修订待主控统一发布 | `SKILL.md`、`GITHUB_URL.txt` |

## 二、RUBRIC 五维覆盖矩阵（产物 → 证据 → 判定）

| 维度 | 产物与可执行证据 | 状态 | 复现命令（干净解压包根目录） |
|-|-|-|-|
| 实际效果 40 | 三固定案例清洗主链路；五类逐行决策；质量报告对账；11 类边界 | 覆盖（私有案例不可得） | `python selftest/run_selftest.py --workdir <临时目录>`；`python selftest/quality_rating.py`；`python selftest/fault_injection.py --workdir <临时目录>` |
| 使用增益 25 | 基线 vs Skill 同输入对照；四项质量分 | 覆盖 | `python selftest/baseline_compare.py --fixtures <夹具目录> --workdir <临时目录>`；`python selftest/quality_rating.py` |
| 创新增益 15 | 规则外置 + 五类决策账 + 双向重算 + 负例 | 覆盖 | `python scripts/consistency_check.py --output-dir <运行目录> --negative-test` |
| 可靠体验 10 | 9/9 自测、一致性 113/109/109 条、11/11 故障注入、正反例 | 覆盖 | 同第一行；`python selftest/input_shapes.py`；`python scripts/assertions_check.py` |
| 生态贡献 10 | 入口文档、references、断言表、合规脚本 | 覆盖 | `python scripts/compliance_check.py --root .`；`python scripts/assertions_check.py` |
| GitHub 公开链接 +5 | 作品入口 | 部分（GITHUB_URL.txt 已写有效公开 URL；上一轮 v0.8.6 已同步并回读一致，本包 v0.8.7 待主控统一发布） | 无（入口为 `SKILL.md`、`GITHUB_URL.txt`） |

## 三、v0.8.4 本轮新增：五类清洗处理在三固定案例上的真实数字

来源：`selftest/quality_report.json → cleaning_audit.cases[]`（由 `selftest/quality_rating.py` 现场跑出，非手填）。

| 案例 | 输入行 → 输出行 | 结构剔除 | 主键规范化行 / 冲突涉及样品数 / 左独有 / 右独有 | 缺失分级（observed / true_zero / below_lod / not_measured / entry_missing / imputed） | 单位换算行 / invalid_range / excluded_unit / 异常标记 | 日期有效 ISO 行 / 去重组 / 丢弃重复 | 质量报告声明 检查/通过/偏差 | 一致性通过条数（含重算/决策） |
|-|-|-|-|-|-|-|-|-|
| case-01-normal | 536 → 528 | 2 | 528 / 16 / 2 / 1 | 472 / 6 / 18 / 10 / 22 / 0 | 135 / 3 / 2 / 35 | 525 / 6 / 6 | 18 / 18 / 0 | 113（42 + 16） |
| case-02-boundary | 137 → 132 | 2 | 132 / 3 / 0 / 0 | 117 / 2 / 4 / 3 / 6 / 0 | 35 / 1 / 1 / 11 | 131 / 3 / 3 | 16 / 16 / 0 | 109（38 + 16） |
| case-03-fault | 540 → 528 | 2 | 528 / 17 / 3 / 2 | 436 / 8 / 30 / 18 / 36 / 0 | 131 / 6 / 5 / 42 | 522 / 10 / 10 | 16 / 16 / 1（TSS.observed_rows 声明 41，重算 40，已进 `flags`） | 109（38 + 16） |

每条逐行决策（含 `sample_id_raw→sample_id_norm`、`value_before→value_after`、`missing_before→missing_after`、`unit_before→unit_after`、`date_before→date_after`、`dedup_decision`、`final_decision`）写入每次运行的 `decisions.csv`；对应汇总账写入 `qc_report.json#cleaning_decisions`。五类固定为：`01_encoding_and_structure`、`02_key_normalization_and_alignment`、`03_missing_level_classification`、`04_unit_range_and_outlier`、`05_date_normalization_and_dedup`。

## 四、新检查的正反例实测口径

- 正例：三固定案例 `consistency_check.py --negative-test` 输出 `"status": "pass"`、`"negative_all_blocked": true`；`negative` 子项逐个列出 5 类篡改（改行数账、改声明值 computed、改决策汇总、改 result 对账、改 decisions.csv 行决策）均 `blocked=True`。
- 反例：`case-03-fault` 故意把质量报告 `TSS.observed_rows` 声明为 41（清洗表重算 40），`report_vs_clean.mismatch_count=1`，`result.json.flags` 出现 `quality_report_mismatch:1`；`consistency_check` 不把“偏差已识别”当失败，而是检查“识别结果与重算一致”。
- 新边界处置沿用且不削弱：`selftest/fault_injection.py` 11/11（`empty_file`、`header_only` 均 `partial` 且 findings 为 `empty_input_table`；`encoding_gb18030` `ok` 且 0 替换字符；`key_conflict` `ok` 且冲突 19 组、清洗后重复主键 0；`date_unparsable` `ok` 且 534 个未解析日期留空不猜）。

## 五、证据索引

```bash
python selftest/run_selftest.py             # 9/9，三夹具×三次，写 selftest/test_report.json
python selftest/quality_rating.py           # 质量分 + 五类清洗审计 + 负例，写 selftest/quality_report.json
python selftest/fault_injection.py          # 11/11 故障注入，写 selftest/fault_report.json
python selftest/input_shapes.py             # 11 项输入形态/对账/异常三选一
python selftest/baseline_compare.py         # 真实基线对照，写根 gain_report.json
python scripts/consistency_check.py --output-dir <dir> --negative-test
python scripts/compliance_check.py --root .
```

`selftest/fixtures/`、`selftest/runs/`、`selftest/gain_runs/` 为生成物目录，已由 compliance 排除；本轮最终 zip 从干净源包打包，不从跑过的副本回包。

## 六、公开来源调研记录（仅学结构，未复制代码或文字，未放进包）

检索时间：2026-12-17。GitHub 仓库搜索 `challenge-a0e888fa OR challenge-c0e1e220` 返回 29 个仓库，均无 stars（0），未公开平台得分；未找到可核验的“平台高分提交”，以下只记录公开可核验事实与可借鉴结构，不把它们称作高分作品。

| 来源（公开链接） | 可核验事实 | 可借鉴结构 | 本包是否采用 |
|-|-|-|-|
| https://github.com/gelandema/challenge-a0e888fa-data-cleaning | 仓库目录含 `SKILL.md`、`README.md`、`SUBMISSION.md`、`examples/`、`resources/`、`tests/`；README 声明的产出包含 `cleaned.csv`、`raw_snapshot.*`、`changes.csv`、`issues.csv`、`duplicates.csv`、`quality.json/md`、`reproduce.py`、`result.json`；强调规则引用须带 `reason/source` 并可逆重放、独立核验器重算质量数字 | 逐动作可逆账目 + 原快照 + 独立核验器 + 明确规则溯源字段；把 QC 与主表分开 | 部分采用：本包已有逐行 `decisions.csv` 与 `cleaning_decisions` 汇总账，`consistency_check.py` 独立从 clean 表重算；未加原字节快照/重放脚本，避免超 50 文件与引入不必要复杂度 |
| https://github.com/Larry-Fr/buct-research-data-cleaning-skill | 仓库含 `FORMAT.md`（13,195 B）、`SKILL.md`（6,274 B）、`SUBMISSION.md`、`references/`、`scripts/`、`tests/`；`SUBMISSION.md` 用“好任务/好作品/好效果”三段，并列出“无 Skill / 初版 / 上一修复版 / 本版”对照表与“检出 32/32”的篡改注入审计 | 对保留题做“旧版/本版”回归对照、以注入篡改验证审计器检出能力、明确披露样本有限与不代表官方得分 | 采用：本包 `consistency_check.py --negative-test` 做 5 类篡改注入并逐案记录 15/15 拦截；不引用其任何数字或文本 |
| https://github.com/QwQ2777/scientific-data-cleaning-skill | 仓库含 `SKILL.md`（18,480 B）、`SUBMISSION.md`、`references/cleaning_taxonomy_and_rules.md`、`scripts/`、`templates/`、`examples/`；README 声明零第三方依赖的 Python 清洗/一致性审计/自测套件；SUBMISSION 说明其审计器用“原值列+台账行号”成对核对并披露无法覆盖的盲区 | 把“能查什么/查不到什么”的审计盲区写进公开文档；把故障分类与决策树单列 reference | 部分采用：本包在 RUBRIC/LIMITS 明确私有真实案例与平台细则不可得；故障分类遵循本包既有规则表，未复制其模板或分类文字 |

## 七、v0.8.5 最终复核缺陷修复（P0/P1）

- **P0 契约枚举**：`scripts/contract_guard.py` 从 `case.json#output_contract` 动态读取 `status` 枚举（缺省 `["ok","partial","failed"]`）；`complete_result()` 在正常与失败出口统一补齐必填字段、类型与合法 `status`，失败统一输出 `failed`。隐藏案例 `a0_h2_badcols_b5d2` 从旧 `status="fail"` 修正为合法枚举内的 `failed`，严格契约校验 `ok=true`、无 `ENUM_VIOLATION`/`MISSING_REQUIRED`。
- **P1 量程判定**：`scripts/normalize.py` 对正的可解析数值不默认按 `entry_missing` 处理；`rules/rules.yaml` 的 `entry_missing.tokens` 移除 `"9999"`，新增显式 `positive_numeric_tokens: []` 与依据；`clean_pipeline.py` 超量程行写 `missing_level="invalid_range"`、`qc_flags` 含 `invalid_range` 与 `out_of_range`，保留 `value_raw`/`value` 供复核。`a0-b2-units-conflict` X-2 已命中 `invalid_range`；`-999` 等负数哨兵仍为 `entry_missing`。
- **验收证据**：见主控交付的独立回归证据目录（每案例至少 3 次 stdout/stderr/run_meta/result/产物哈希）以及 `fix_report.md`；不以包内 selftest 单独作为验收证据。
