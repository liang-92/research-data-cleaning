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

证据落点：`selftest/test_report.json`（9 次运行逐次指标）、`selftest/fault_report.json`（7 场景）、`selftest/gain_report.json`（增益）、`compliance.json`（资源与前置检查）。