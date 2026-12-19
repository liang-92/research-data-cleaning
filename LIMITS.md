# LIMITS

## 适用边界

- 表格形态：CSV / TSV / XLSX 的**长表**（一行一个样品×指标×重复）或结构相近的宽表。宽表按列名拆单位后可处理，但一列混多个指标时不要指望单位自动判定。
- 数据规模：实测 500 行级秒级完成；线性扫描实现，万行级仍在秒级。没有做分块读写，百万行不建议直接用。
- 单位体系：只处理 `rules.yaml` 里列出的单位与换算。别的单位一律 `excluded_unit`，不会猜。
- 编码：UTF-8（含 BOM）、GB18030/GBK、Big5、latin-1 兜底。UTF-16 支持有 BOM 以及无 BOM 但 NUL 在奇/偶位呈规律分布（`utf-16-le` / `utf-16-be`），探测结果写 `schema.json#probes[].utf16_without_bom`；NUL 分布不规则的二进制文件按 `binary_content` 显式失败，不静默读成乱码。
- 日期：Excel 序列号（20000–60000）与前导格式表内的写法。两位年份、农历、时区信息不处理。

## 明确不适用

1. 从原始仪器文件（色谱、质谱、流式、测序）直接提取数据 —— 本包不解析二进制专有格式。
2. 没有数据字典与 QC 规则、也无法确定量纲和检出限的场合 —— 只能产出"待确认清单"，不能清洗。
3. 需要估计总体统计量、需要多重插补/MICE/机器学习填补的任务 —— 本包只做"标注 + 规则允许的轻填补"。
4. 时间序列插值、缺失段重建 —— 不实现。
5. 临床个体化诊断、用药决策 —— 不承担医学判断，即使数据形态匹配也不做。
6. 需要写回原始业务系统（LIMS/数据库）的场景 —— 本包只产出文件。

## 已知失败模式

| 失败模式 | 触发条件 | 现行行为 | 影响 |
|-|-|-|-|
| ppm ↔ mg/L 的密度假设 | 高盐/含油/密度偏离 1.0 的基质 | 按 1 ppm ≈ 1 mg/L 换算 | 可达 20% 系统偏差；已在 rules 的 basis 与 method_notes 写明 |
| 无 BOM 的 UTF-16（NUL 规律） | 老版本 Excel 导出 | 按 NUL 奇偶分布识别为 `utf-16-le/be` 并正确读出 | 已在 `schema.json` 写明 `utf16_without_bom=true`；NUL 不规律的真二进制仍显式失败 |
| 列头单位套错 | 一列混多指标且列头写单位 | 仅量纲兼容时采用，否则回退并标记 `header_unit_inapplicable` | 不会误判，但可能"没换算"而只标记 |
| 全表单位都不识别 | 例如全部写成 `mg/kg dw` | 全部 `excluded_unit`，`value` 为空 | 结果表没有可用数值，需人工确认口径后补 rules |
| 近似重复但主键不同 | 样品号被彻底改写（如 `S-001` 与 `样品1`） | 无法识别为同一主键 | 两条都保留，需人工合并 |
| IQR 组内样本不足 | 组内少于 8 例 | 不判离群 | 小样本组内异常不会被发现 |
| 日期真歧义 | `05/07/2023` 且规则未指定顺序 | 标 `date_ambiguous`，不猜 | 该行日期为空，需人工补 |
| 指标名不在字典 | 新指标或写法未收录 | `unmapped_analyte`，值不换算 | 该指标整体不可用，需扩 alias |

## 资源与平台约束

- 50 个 UTF-8 文本文件（含 `GITHUB_URL.txt` 与 compliance.json 自身；不含运行生成物）、单文件 ≤ 500KB、总计 ≤ 2MB、无符号链接。
- `selftest/fixtures` 与各 `*_runs` 目录是**生成物**，不进提交包；`compliance_check.py` 默认排除它们，并在报告里写明排除数量。
- 单次脚本执行在本机实测约 2–3 秒（含 3 个夹具的完整链路），平台 900 秒预算内余量充足。

## 维护

- 规则变更只改 `rules/rules.yaml`，并在 `CHANGELOG.md` 记版本。
- 新增单位/指标必须同时补：`analytes`、`unit_aliases`（如涉及）、`unit_conversions`（如涉及）、`selftest` 夹具的一行样例。
- 任何一次改动都要重跑 `run_selftest.py` 与 `fault_injection.py`，两者未全绿不得发布。
9. **默认不产出任何替代值**：题面禁止对缺失/无效源值插补，LOD/2 也属统计替代，因此 `value_stat_lower` 默认整列不产出，`below_lod` 只打 `censored_not_imputed`。工单明确要求汇总口径时才加 `--emit-stat-lower`，列名为 `value_stat_lower_derived_for_summary_only`。下游若假定"非检出必有一个替代值"会踩空，这是刻意的。
10. **词表外的缺失标记只能记账、不能正确分类**：`unmapped_tokens` 里出现 `TRACE`、`0*`、`BDL(<0.01)` 这类写法时，一律按 `not_measured` 处理并记账。真实案例若大量使用这类标记，四态统计会偏向"未测"，需先补 `rules.yaml` 的词表。

11. **PDF 抽取依赖外部工具或库**：优先调平台给的 pdf-text-tool，其次 pdftotext、pypdf/PyMuPDF，最后才试 OCR。本机实测走的是 pdftotext；容器里若一个都没有，会返回 `status=failed` 并列出尝试过的路径，不会输出空表。扫描件没有文本层时，OCR 质量决定一切，此时 `extraction.confidence < 0.6` 要人工核对 `_extracted/` 下的中间文件。
12. **运行期不依赖金标准**：`selftest/goldless_run.py` 会静态扫描 `scripts/` 并实跑一遍不带 `_golden` 的输入，确认主链路读不到金标准也照常产出。题面写明没有 quality-gold.md 运行文件，所以任何"先读 gold 再对齐"的写法都会在平台上空转。

## 第四轮补充（3 条）

**去重键退化会丢有效观测。** 表头完全无法识别时 `sample_id` 与 `analyte` 都解析不出，去重键退化成同一个空键，不同样品会被判成重复。已修：键不可用时整体跳过去重，保留全部行并标 `dedup_skipped_key_unresolved`；`rejects.csv` 的 `duplicate_secondary` 必带 `duplicate_key`，无键值不许写该理由。修复前 V2 全陌生表头 3 行进 1 行出，修复后 3 进 3 出。仍存在的限制：key 列本身是空的，若下游要求按 sample_id 对齐登记表，这些行仍无法对齐。

**单列合法表会被分隔符守卫误伤。** 长表、键值对表、逐行日志本来就是单列。守卫默认拦，`--single-column-ok` 显式放行；blocked 时 `result.json` 的 `extraction.recovery` 给出两个开关与建议值（按原字符建议，全角 `；` 就建议 `；`，不指成半角）。不加开关时确实会被拦，这是有意的保守选择。

**分隔符建议值只是建议。** `_suggest_delimiter` 按首行字符频次猜，全角/半角混排的表可能猜不到；猜不到时返回"未发现可辨分隔符"，不自动改表。
