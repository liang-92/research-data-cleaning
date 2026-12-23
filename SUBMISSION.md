# research-data-cleaning 交付说明

当前版本 **v0.8.11**。本包把带编码、单位、缺失、重复、跨表故障的科研汇总表，转换为可复核的清洗结果、字段级质量报告与一致性校验产物。公开仓库地址见 `GITHUB_URL.txt`，版本与发布信息以 `CHANGELOG.md` 和仓库 main 分支为准。

## 一、交付内容

| 路径 | 作用 |
|-|-|
| `SKILL.md` | 技能入口：最小可执行路径、输入要求、主流程、输出契约、降级出口与自查 |
| `rules/rules.yaml` | 字段级规则：指标量程/LOD/零有效性、单位换算、缺失词表、离群判据、去重、日期策略 |
| `scripts/clean_pipeline.py` | 清洗主管线，产出 clean.csv、rejects.csv、decisions.csv、qc_report.json、schema.json、manifest.json、result.json 等 |
| `scripts/consistency_check.py` | 结果/报告/账目一致性检查与 `--negative-test` 定向篡改验证 |
| `scripts/contract_guard.py` | 按 `case.json#output_contract` 校验结果契约，失败出口也补齐必填字段 |
| `selftest/` | 夹具生成、自测、故障注入、输入形态、质量对照、脚本基线对照等 |
| `baseline/baseline_naive.py` | 朴素脚本基线，用于同输入对照 |
| `references/`、`LIMITS.md`、`SCHEMA_ASSUMPTIONS.md` | 字段约定、设计说明、适用边界与字段假设 |
| `audit/` | 自检表与缺陷记录 |
| `GITHUB_URL.txt` | 单行公开仓库 URL |

## 二、运行方式

```bash
python scripts/clean_pipeline.py --input-dir /input --output-dir /app/output --rules rules/rules.yaml
python scripts/consistency_check.py --output-dir /app/output --rules rules/rules.yaml
python scripts/contract_guard.py --case /input/case.json --result /app/output/result.json
python scripts/compliance_check.py --root .
```

四条命令退出码为 0 且 `result.json` 的 `status` 合法，产物才可交付。`status` 仅取 `ok / partial / failed`；失败、空表、损坏文件、无法识别的分隔符都通过契约化 `result.json` 报告，不输出空表冒充成功。

## 三、核心语义

1. **缺失分级**：`missing_level` 取 `observed / true_zero / below_lod / not_measured / entry_missing / unknown / invalid_range`；除 `unknown` 外各态必须非空。`invalid_range` 表示可解析数值超量程，保留原值与复核标记。
2. **默认不插补**：`below_lod` 只标 `censored_not_imputed`，`value_stat_lower` 默认不产出；仅工单明确要求时用 `--emit-stat-lower` 产出 `value_stat_lower_derived_for_summary_only`。批次中位数填补默认关闭，仅 `--allow-impute` 启用；若输入规则明确允许按批次填补，仅在给定缺失率阈值内执行并记录来源。
3. **规则外置与动态吸收**：列名四级匹配、指标字典、单位换算、四级缺失词表、3×IQR/MAD 异常判据、主键归一化、日期策略与输出排序内置在 `rules/rules.yaml`；运行时同时读取输入目录的 `data_dictionary.md/json/yaml`、`qc_rules.md`、`work_order.md` 与 `case.json` 规则段，吸收指标别名（别名数组直接展开为列表，兼容分隔字符串与 JSON/Python 列表写法）、单位、LOD、有效范围、零值语义与允许填补规则，冲突时输入规则优先并写 `source`/`basis`/字段级多来源 `field_sources`（含规则项、优先级与生效标记）。
4. **可核查产物**：`decisions.csv` 记录五类清洗逐行决策，`qc_report.json` 保存汇总账与质量报告声明对账，`consistency_check.py` 从 clean 表独立重算并比对，`manifest.json` 记录输入/规则哈希与输出清单。
5. **输入形态与回退**：支持 CSV/TSV/XLSX 长表与结构相近宽表，支持嵌套子目录、大小写文件名与缺省测量表发现（如 `data.csv`）；不依赖文件名包含 measure，登记表按显式参数、文件名或列集合识别。字典外指标保留可解析数值并写 `unit_basis=observed_unconverted`，未知单位保留原单位与原值并写 `unit_unknown_kept_raw`、`unit_basis=observed_unconverted`、`unit_converted=false`，字典外但数值完整保持 status=ok 并写 flags，仅在核心列缺失/数值无法恢复时降为 partial；零值默认 `true_zero` 并写 `zero_basis=default_observed_zero`，输入规则明确零为未检出/缺失时按规则处理。边界详见 `LIMITS.md` 与 `SCHEMA_ASSUMPTIONS.md`。

## 四、本机自测与脚本基线对照

| 项目 | 实测结果 | 证据 |
|-|-|-|
| 主自测 | 3 固定夹具 × 3 次 = 9/9，通过率 1.0，字段完整率 1.0；稳健性回归 8/8 | `selftest/test_report.json` |
| 故障注入 | 13/13 通过（空表、仅表头、GB18030、主键冲突、日期不可解析、损坏文件、未知单位、缺登记表、缺契约、混合类型、零字节、无 BOM UTF-16、只读输入） | `selftest/fault_report.json` |
| 输入形态 | 11/11 | `selftest/input_shapes_report.json` |
| 质量报告对账 | 50/50 条声明完成独立重算，偏差被 `flags` 识别 | `selftest/quality_report.json` |
| 一致性检查 | 三例 113/109/109 条通过，0 失败；定向篡改 5 类共 15/15 拦截 | `selftest/quality_report.json` |
| 质量对照（四项 1–5 级） | 朴素脚本 1.83 → 本包 4.75 | `selftest/quality_report.json` |
| 脚本基线对照 | 1188 个键：人工改表行数 779 → 0；值正确率 0.378514 → 1.0；字段覆盖 0.133333 → 1.0；人工步骤 6 → 2；返工修订 2 → 0；耗时在本机单次测量中高于朴素脚本（具体以 `gain_report.json` 为准） | `gain_report.json` |

以上脚本基线对照仅比较本机脚本输出，不含端到端助手实测；`gain_report.json` 中 `comparison_scope=local_script_baseline`、`assistant_run_measured=false`、`usage_gain=0`、`usage_gain_status=unverified`，未将脚本结果表述为助手端到端增益。耗时是本机单次测量，随机器负载波动，本包脚本慢于朴素脚本这一结果如实保留。

## 五、已知边界

- 不解析色谱/质谱/流式/测序等二进制仪器格式；无法确定量纲与检出限时只输出待确认清单。
- 不进行总体统计推断、MICE/机器学习填补、时间序列插值、临床诊断或写回业务系统。
- 单位换算覆盖常见质量浓度、摩尔浓度、ppm/ppb、电导与浊度等量纲；未知单位保留原单位与原值并标 `unit_unknown_kept_raw`、`unit_basis=observed_unconverted`、`unit_converted=false`，无法确定量纲时不排除该行。ppm/ppb 仅在稀水样密度假设下换算并在 basis 明示，非水样不自行假设；干重 mg/kg dw 等不兼容量纲仍按原口径排除并留痕。
- 近似重复但主键完全改写的样品无法自动合并；小样本组内离群不判；日期真歧义标 `date_ambiguous` 不猜。
- 详细失败模式、保守模式与资源约束见 `LIMITS.md` 和 `SCHEMA_ASSUMPTIONS.md`。

## 六、版本与维护

版本变更见 `CHANGELOG.md`。修改规则先改 `rules/rules.yaml` 并补测试；任何改动至少重跑 `selftest/run_selftest.py`、`selftest/fault_injection.py`、`selftest/input_shapes.py`、`scripts/assertions_check.py` 与 `scripts/compliance_check.py --root .`，全部通过后再冻结发布包。
