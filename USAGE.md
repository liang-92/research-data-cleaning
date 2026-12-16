# USAGE

## 一、干净解压后先跑这两条

```
python scripts/clean_pipeline.py --input-dir examples/case-minimal/input --output-dir out
python selftest/use_cases.py
```

第一条跑包内最小用例（双表，8 行），stdout 一行 `{"status": "ok", ...}`，退出码 0；第二条现场生成三个代表用例（多表关联、脏数据+GB18030 编码、空输入）并逐条比对期望值，退出码 0 表示三个都过。

三条命令可复算全部对外数字：

```
python selftest/use_cases.py
python selftest/baseline_compare.py
python selftest/fault_injection.py
```

`baseline_compare.py` 默认把规范增益报告写到包根 `gain_report.json`（`--report` 可改路径）；夹具目录 `selftest/fixtures` 不存在时会自动调用 `selftest/build_mock_cases.py` 现场生成，因此给命令即可复算，不依赖任何外部残留目录。运行中间产物在 `selftest/fixtures`、`selftest/gain_runs`，compliance 检查将其列为生成物目录，不计入包内文件清单。

## 二、准备输入目录

```
input/
  measurements.csv        必需，主表
  lab_register.csv        建议，登记表
  case.json               建议，含 case_id 与可选 output_contract
  task.md                 建议，验收口径
  data_dictionary.md      建议
  qc_rules.md             建议
  work_order.md           建议
```

## 三、把文档里的规则落到 rules.yaml

参考 `references/data_dictionary_template.md` 逐项填写，重点四块：指标量程与 LOD、单位换算、缺失写法、去重优先级。

## 四、运行

```
python scripts/clean_pipeline.py \
  --input-dir input \
  --output-dir output \
  --rules rules/rules.yaml
```

参数：

| 参数 | 默认 | 说明 |
|-|-|-|
| --input-dir | /input | 输入目录 |
| --output-dir | /app/output | 输出目录，已存在则覆盖同名文件（幂等） |
| --rules | 包内 rules/rules.yaml | 规则文件 |

返回：标准输出一行 `{"status": "...", "case_id": "..."}`，退出码 0（ok/partial）或 1（failed）。

## 五、校验

```
python scripts/consistency_check.py --output-dir output --rules rules/rules.yaml
python scripts/contract_guard.py --case input/case.json --result output/result.json
python scripts/compliance_check.py --root .
```

| 脚本 | 参数 | 返回 | 退出码 |
|-|-|-|-|
| consistency_check | --output-dir, --rules | `{status, checked, failed}` + consistency.json | 0 通过 / 1 不一致 |
| contract_guard | --case, --result, --log | `{status, missing}` + contract_report.json | 0 / 2 缺字段 / 3 契约不可解析 |
| compliance_check | --root, --report, --include-generated | `{status, files, total_bytes, failed}` | 0 / 1 |

## 六、最小示例

输入（`examples/case-minimal/input/measurements.csv`，8 行演示数据）：

```
sample_id,analyte,replicate,value_raw,unit_raw,measure_date,method
S-001,COD,R1,42.5,mg/L,2023-06-15,重铬酸钾法
S-002,COD,R1,<2,,2023-06-15,重铬酸钾法
S-003,COD,R1,-999,,2023/6/15,重铬酸钾法
S-004,COD,R1,0.0355,g/L,45092,重铬酸钾法
S-001,Cu,R1,0.0123,mg/L,2023年06月15日,ICP-MS
```

调用：

```
python scripts/clean_pipeline.py --input-dir examples/case-minimal/input --output-dir examples/case-minimal/output
```

真实输出（`examples/case-minimal/output/clean.csv`，此处为节选，完整文件在同目录）：

| sample_id | analyte | value_raw | unit_raw | value | unit | missing_level | status |
|-|-|-|-|-|-|-|-|
| S-001 | COD | 42.5 | mg/L | 42.5 | mg/L | | ok |
| S-001 | Cu | 0.0123 | mg/L | 12.3 | ug/L | | ok |
| S-002 | COD | `<2` | | | mg/L | below_lod | ok |
| S-003 | COD | -999 | | | mg/L | entry_missing | ok |
| S-004 | COD | 0.0355 | g/L | 35.5 | mg/L | | ok |
| S-004 | Cu | 0.0088 | mg/L | 8.8 | ug/L | | ok |

这一组输出说明四件事：0.0123 mg/L 被换算成 12.3 ug/L；`<2` 判为低于检出限、值留空、统计替代值 1；`-999` 判为录入缺失；0.0355 g/L 被换算成 35.5 mg/L。示例中的"注：…"行进了 `rejects.csv`（reason=structural_note_row）。

> 上述输出由本包真实运行产生，不是手写示意图；同目录下 `result.json`、`qc_report.json`、`consistency.json`、`contract_report.json` 均可对照。

## 七、接平台

平台约定：输入挂 `/input`，输出写 `/app/output`，入口 `/app/submission/SKILL.md`。
把包放在 `/app/submission`，直接：

```
python /app/submission/scripts/clean_pipeline.py
python /app/submission/scripts/consistency_check.py --output-dir /app/output
python /app/submission/scripts/contract_guard.py --case /input/case.json --result /app/output/result.json
```

默认参数已指向 `/input` 与 `/app/output`，不用额外传参。

## 八、只看某一步

```
python scripts/io_probe.py --path input/measurements.csv     # 只看编码与分隔符探测
python selftest/evaluate.py --case-dir <夹具目录> --output-dir <产物目录>   # 只看与金标准的差距
```