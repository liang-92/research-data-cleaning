# research-data-cleaning

科研汇总表清洗技能包：把带编码、单位、缺失、重复、跨表故障的表格，变成可复核的清洗结果 + 字段级质量报告 + 可复跑清单。公开仓库地址见根目录 `GITHUB_URL.txt`；当前包版本 v0.8.11，版本与发布信息以 `CHANGELOG.md` 和仓库 main 分支为准。

## 装什么

Python 3.10+，两个依赖：

```
pip install "pandas>=2.2,<4" "pyyaml>=6.0"
```

pandas 不锁主版本：2.2.3 与 3.1.2 各跑过一遍全量自测（命令与输出见 `selftest/fault_report.json`
与仓库证据目录）。3.x 的 `str` dtype 会把缺失值保留成 NaN 而不是 `"nan"`，本包所有
"把列当文本统计/排序"的地方统一走 `text_series()`，不再让 float 与 str 直接比较。

无其他运行时依赖（不需要 numpy/scipy，异常判据用纯 pandas 实现）。

## 怎么跑

```
python scripts/clean_pipeline.py --input-dir /input --output-dir /app/output --rules rules/rules.yaml
python scripts/consistency_check.py --output-dir /app/output --rules rules/rules.yaml
python scripts/contract_guard.py --case /input/case.json --result /app/output/result.json
python scripts/compliance_check.py --root .
```

四步全过，`result.json` 的 `status` 才可以当 `ok`。

## 输出什么

| 文件 | 一句话 |
|-|-|
| clean.csv | 清洗后数据，含原值、标准值、缺失级别、行级状态 |
| rejects.csv | 被剔除的行与原因 |
| qc_report.json | 字段级缺失率、四级缺失计数、异常与重复明细、单位换算、跨表未匹配；`cleaning_decisions` 五类清洗 before/after 汇总 |
| decisions.csv | 逐行清洗决策明细（22 列，含 before/after、决策原因与 final_decision） |
| consistency.json | 报告数字与结果表逐项比对 + 质量报告声明独立重算 + 五类决策核对的结果 |
| schema.json | 编码、分隔符、BOM、列头单位的探测记录 |
| manifest.json | 输入与规则的 sha256、依赖版本、种子、输出清单 |
| run.jsonl | 每步一行日志（时间戳只在这里） |
| rules_snapshot.yaml | 本次生效的规则副本 |
| result.json | 交付结论：状态、行数变化、异常与不确定性；未知单位保留原值并写 `unit_unknown_kept_raw`、`unit_basis=observed_unconverted`、`unit_converted=false` |

## 规则在哪

内置规则在 `rules/rules.yaml`：主键归一化、指标字典（量程/LOD/0 是否有效/是否允许填补）、单位与换算、缺失词表、异常判据、去重优先级、结构噪声前缀、日期格式、输出格式。

运行时会读取输入目录的 `data_dictionary.md/json/yaml`、`qc_rules.md`、`work_order.md` 与 `case.json` 规则段，动态吸收指标别名（支持 JSON 数组与分组字符串，按大小写、空白、连字符/下划线归一匹配）、单位、LOD、有效范围、零值语义与允许填补规则；与内置规则冲突时输入规则优先并记录 `source`、`basis`、字段级多来源 `field_sources`（注明规则项与优先级）及冲突列表。无输入规则文件时回退内置 `rules/rules.yaml` 并如实记录 `fallback` 来源，不伪造输入来源。改内置规则不需要改代码；改代码必须先改规则。

## 自测

```
python selftest/build_mock_cases.py     # 生成三套夹具（合成数据）+ 金标准
python selftest/run_selftest.py         # 3 夹具 × 3 次 = 9 次
python selftest/fault_injection.py      # 13 类故障场景
python selftest/run_selftest.py         # 含 8 条稳健性回归（data.csv、嵌套目录、字典外指标、动态规则、别名数组、多来源 provenance、文档同步与内置回退）
python selftest/baseline_compare.py     # 与朴素脚本基线对照
python selftest/quality_rating.py       # 加载/不加载 Skill 质量对照 + 五类清洗审计 + 负例
python scripts/consistency_check.py --output-dir <运行目录> --negative-test
```

当前结果：自测 9/9 通过、稳健性回归 8/8 通过、故障场景 13/13 通过、值正确率 1.0、缺失分级正确率 1.0；质量报告声明 50/50 条完成重算且偏差被 flags 识别、一致性每例 113/109/109 条通过、负例 15/15 拦截。
详见 `selftest/test_report.json`、`selftest/fault_report.json`、`selftest/quality_report.json`、`gain_report.json`。

## 目录

```
SKILL.md              技能入口（适用/不适用/步骤/输出/降级/自查）
rules/rules.yaml      字段级规则（唯一事实来源）
scripts/              管线与四项检查
selftest/             夹具生成、自测、故障注入、脚本基线对照
examples/case-minimal 最小可运行示例（输入 + 真实运行输出）
references/           字段约定、数据字典模板、契约写法、方法依据
audit/                自检表、缺陷记录与常见问题说明
GITHUB_URL.txt        公开仓库 URL（单行）
```