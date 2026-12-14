#!/usr/bin/env python
"""表头自适应与四态分支的实测脚本。

解决的问题（主控第 1、3 条必修）：
    真实案例表头与哨兵词表未知。如果解析层硬编码列名、未知标记静默按缺失处理，
    换一份输入就会输出 0 行或整列 NaN，而退出码仍是 0。

本脚本构造四类变体输入，跑完整管线，逐条断言：
    V1 同义英文表头        -> 四级匹配全部命中，输出行数不变
    V2 完全陌生表头        -> 语义兜底接住数值列，且 flags 里出现低置信告警
    V3 未知哨兵 + 四态分支 -> TRACE 落 unmapped_tokens；LOD 缺失、ambiguous zero、
                              复合冲突标记三种分支各自留痕
    V4 缺 zero_is_valid    -> ambiguous zero 分支被触发并按保守方向记录

最后一条全局断言：任何非检出行的 value 必须为 NULL，且不存在
"level 不是 true_zero 却带着 value=0" 的污染行。

用法：
    cd 01_research-data-cleaning
    python selftest\\schema_portability.py
"""

from __future__ import annotations

import copy
import json
import subprocess
import sys
import tempfile
from pathlib import Path

import pandas as pd
import yaml

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
RUNS = ROOT / "selftest" / "schema_runs"

PY = sys.executable
HEADER_STD = ["sample_id", "analyte", "value_raw", "unit_raw", "measure_date", "method", "replicate"]

ROWS_BASE = [
    ["S01", "NO3-N", "1.25", "mg/L", "2024-01-05", "GB", "1"],
    ["S02", "NO3-N", "2.40", "mg/L", "2024-01-05", "GB", "1"],
    ["S03", "TP", "0.08", "mg/L", "2024-01-05", "GB", "1"],
]

ROWS_BRANCH = [
    ["S01", "NO3-N", "ND", "mg/L", "2024-01-05", "GB", "1"],
    ["S02", "NO3-N", "TRACE", "mg/L", "2024-01-05", "GB", "1"],
    ["S03", "NO3-N", "0", "mg/L", "2024-01-05", "GB", "1"],
    ["S04", "NO3-N", "", "mg/L", "2024-01-05", "GB", "1"],
    ["S05", "NO3-N", "-999", "mg/L", "2024-01-05", "GB", "1"],
    ["S06", "PH", "ND", "", "2024-01-05", "GB", "1"],
    ["S07", "NO3-N", "ND/-999", "mg/L", "2024-01-05", "GB", "1"],
    ["S08", "NO3-N", "1.25", "mg/L", "2024-01-05", "GB", "1"],
]


def write_case(dir_path: Path, header: list[str], rows: list[list[str]], case_id: str) -> Path:
    input_dir = dir_path / "input"
    input_dir.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows, columns=header).to_csv(input_dir / "measurements.csv", index=False, encoding="utf-8")
    (input_dir / "case.json").write_text(
        json.dumps({"case_id": case_id, "output_contract": {"required": ["clean.csv", "qc_report.json"]}}, ensure_ascii=False),
        encoding="utf-8",
    )
    return input_dir


def run_pipeline(input_dir: Path, out_dir: Path, rules_path: Path) -> tuple[int, dict]:
    out_dir.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [
            PY,
            str(SCRIPTS / "clean_pipeline.py"),
            "--input-dir",
            str(input_dir),
            "--output-dir",
            str(out_dir),
            "--rules",
            str(rules_path),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    result_path = out_dir / "result.json"
    result = json.loads(result_path.read_text(encoding="utf-8")) if result_path.exists() else {}
    return proc.returncode, result


def main() -> int:
    RUNS.mkdir(parents=True, exist_ok=True)
    rules_path = ROOT / "rules" / "rules.yaml"
    rules = yaml.safe_load(rules_path.read_text(encoding="utf-8"))

    checks: list[dict] = []

    def check(name: str, ok: bool, detail) -> None:
        checks.append({"check": name, "ok": bool(ok), "detail": detail})
        print(f"[{'PASS' if ok else 'FAIL'}] {name} :: {detail}")

    # ---------- V1：同义英文表头 ----------
    v1 = RUNS / "V1_synonym_header"
    h1 = ["sample", "parameter", "result", "unit", "date", "method", "rep"]
    code1, res1 = run_pipeline(write_case(v1, h1, ROWS_BASE, "v1"), v1 / "out", rules_path)
    schema1 = json.loads((v1 / "out" / "schema.json").read_text(encoding="utf-8"))
    m1 = schema1["schema_map"][0]
    check(
        "V1 同义表头必需列全部命中",
        m1["required_hit_rate"] == 1.0 and code1 == 0,
        {"required_hit_rate": m1["required_hit_rate"], "total": m1["mapping_hit_rate"]},
    )
    clean1 = pd.read_csv(v1 / "out" / "clean.csv")
    check("V1 行数无损", len(clean1) == len(ROWS_BASE), len(clean1))
    check(
        "V1 行数不因表头改名掉成 0",
        len(clean1) > 0 and res1.get("status") == "ok",
        res1.get("status"),
    )

    # ---------- V2：完全陌生表头 ----------
    v2 = RUNS / "V2_opaque_header"
    h2 = ["C1", "C2", "C3", "C4", "C5", "C6", "C7"]
    code2, res2 = run_pipeline(write_case(v2, h2, ROWS_BASE, "v2"), v2 / "out", rules_path)
    schema2 = json.loads((v2 / "out" / "schema.json").read_text(encoding="utf-8"))
    m2 = schema2["schema_map"][0]
    how_value = (m2["mapping"].get("value_raw") or {}).get("how")
    check("V2 数值列被语义兜底接住", how_value in {"semantic", "semantic_fallback"}, how_value)
    check("V2 低置信被显式告警", any(f.startswith("schema_low_confidence") for f in res2.get("flags", [])), res2.get("flags"))

    # ---------- V3：未知哨兵 + 四态分支 ----------
    v3 = RUNS / "V3_unknown_tokens"
    code3, res3 = run_pipeline(write_case(v3, HEADER_STD, ROWS_BRANCH, "v3"), v3 / "out", rules_path)
    clean3 = pd.read_csv(v3 / "out" / "clean.csv", dtype={"value_raw": str})
    tokens = (res3.get("unmapped_tokens") or {}).get("tokens") or {}
    check("V3 未知标记 TRACE 进 unmapped_tokens", tokens.get("TRACE", 0) >= 1, tokens)
    trace_row = clean3[clean3["value_raw"] == "TRACE"]
    check(
        "V3 TRACE 判为 not_measured 且 value 为 NULL",
        len(trace_row) == 1
        and trace_row.iloc[0]["missing_level"] == "not_measured"
        and pd.isna(trace_row.iloc[0]["value"]),
        trace_row[["missing_level", "value"]].to_dict("records"),
    )
    lod_row = clean3[(clean3["analyte_norm"] == "PH") & (clean3["value_raw"] == "ND")]
    check(
        "V3 非检出但 LOD 缺失 -> 不写 0、不崩、留 censored 与 flag",
        len(lod_row) == 1
        and pd.isna(lod_row.iloc[0]["value"])
        and "value_stat_lower" not in clean3.columns
        and "censored_not_imputed" in str(lod_row.iloc[0]["qc_flags"])
        and "lod_missing_for_below_lod" in str(lod_row.iloc[0]["qc_flags"]),
        lod_row[["value", "qc_flags"]].to_dict("records"),
    )
    # 自带上限的 "<0.001" 必须走另一条路：默认同样只打 censored，不产出替代值
    hint_row = clean3[clean3["value_raw"] == "<0.001"] if "value_raw" in clean3 else clean3.iloc[0:0]
    if len(hint_row):
        check(
            "V3 自带检出限的 <x 默认不产出替代值",
            pd.isna(hint_row.iloc[0]["value"])
            and "value_stat_lower" not in clean3.columns
            and "censored_not_imputed" in str(hint_row.iloc[0]["qc_flags"]),
            hint_row[["value", "qc_flags"]].to_dict("records"),
        )
    conflict_row = clean3[clean3["value_raw"] == "ND/-999"]
    check(
        "V3 复合冲突标记按优先级裁决并留痕",
        len(conflict_row) == 1
        and "missing_conflict_resolved" in str(conflict_row.iloc[0]["qc_flags"])
        and conflict_row.iloc[0]["missing_level"] == "below_lod",
        conflict_row[["missing_level", "qc_flags"]].to_dict("records"),
    )

    # ---------- V4：缺 zero_is_valid -> ambiguous ----------
    v4 = RUNS / "V4_ambiguous_zero"
    rules_amb = copy.deepcopy(rules)
    rules_amb["analytes"]["NO3-N"].pop("zero_is_valid", None)
    amb_rules_path = v4 / "rules_no_zero_flag.yaml"
    v4.mkdir(parents=True, exist_ok=True)
    amb_rules_path.write_text(yaml.safe_dump(rules_amb, allow_unicode=True, sort_keys=False), encoding="utf-8")
    code4, res4 = run_pipeline(write_case(v4, HEADER_STD, ROWS_BRANCH, "v4"), v4 / "out", amb_rules_path)
    clean4 = pd.read_csv(v4 / "out" / "clean.csv", dtype={"value_raw": str})
    zero_row = clean4[(clean4["analyte_norm"] == "NO3-N") & (clean4["value_raw"] == "0")]
    check(
        "V4 未声明 zero_is_valid -> 记 ambiguous 并选保守方向(按真零)",
        len(zero_row) == 1
        and "zero_ambiguous_assumed_true_zero" in str(zero_row.iloc[0]["qc_flags"])
        and zero_row.iloc[0]["missing_level"] == "true_zero"
        and float(zero_row.iloc[0]["value"]) == 0.0,
        zero_row[["missing_level", "value", "qc_flags"]].to_dict("records"),
    )

    # ---------- 全局断言：value 列不被 0 污染 ----------
    violations = []
    for tag, frame in (("V3", clean3), ("V4", clean4)):
        non_detect = frame[frame["missing_level"].isin(["below_lod", "not_measured", "entry_missing"])]
        bad_null = non_detect[non_detect["value"].notna()]
        if len(bad_null):
            violations.append({"case": tag, "rule": "non_detect_has_value", "rows": bad_null.index.tolist()})
        zero_pollution = frame[(frame["value"] == 0) & (frame["missing_level"] != "true_zero")]
        if len(zero_pollution):
            violations.append({"case": tag, "rule": "zero_in_non_true_zero", "rows": zero_pollution.index.tolist()})
    check(
        "全局：非检出行的 value 一律 NULL，且无 0 污染",
        not violations,
        violations or {"checked_rows": int(len(clean3) + len(clean4))},
    )

    printed_assert = (
        "assert not ((clean['missing_level'].isin(['below_lod','not_measured','entry_missing'])) "
        "& clean['value'].notna()).any() and not ((clean['value'] == 0) & (clean['missing_level'] != 'true_zero')).any()"
    )
    report = {
        "report": "schema_portability",
        "status": "pass" if all(c["ok"] for c in checks) else "fail",
        "checks": checks,
        "assert_sql": printed_assert,
        "runs": {
            "V1": str((v1 / "out").relative_to(ROOT)),
            "V2": str((v2 / "out").relative_to(ROOT)),
            "V3": str((v3 / "out").relative_to(ROOT)),
            "V4": str((v4 / "out").relative_to(ROOT)),
        },
    }
    (ROOT / "selftest" / "schema_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps({"status": report["status"], "checks": len(checks)}, ensure_ascii=False))
    return 0 if report["status"] == "pass" else 1


if __name__ == "__main__":
    sys.exit(main())