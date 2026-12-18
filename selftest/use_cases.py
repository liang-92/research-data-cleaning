#!/usr/bin/env python
"""三个代表用例的端到端验收：多表关联、脏数据+编码异常、空输入。

用法：
    cd 01_research-data-cleaning
    python selftest/use_cases.py [--workdir <目录>]

每个用例现场生成输入（临时目录），跑主管线，然后把 result.json / clean.csv 的
实际值与用例声明的期望逐条比对；不通过返回 1。输出 JSON 含输入文件、期望、实际，
可直接作为验收证据，不需要人工誊写。
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PKG = Path(__file__).resolve().parents[1]
PIPELINE = PKG / "scripts" / "clean_pipeline.py"
RULES = PKG / "rules" / "rules.yaml"

MEASURE_HEADER = "sample_id,analyte,replicate,value,date"
MULTI_ROWS = [
    "S-1,COD,R1,41.0,2026-03-01",
    "S-1,COD,R2,42.5,2026-03-01",
    "S-2,COD,R1,38.0,2026-03-02",
    "S-2,NH4-N,R1,2.1,2026-03-02",
    "S-3,COD,R1,45.0,2026-03-03",
]
REGISTER_HEADER = "sample_id,batch,site,lab"
REGISTER_ROWS = [
    "S-1,B1,A,LAB1",
    "S-2,B1,A,LAB1",
    "S-3,B2,B,LAB2",
    "S-4,B2,B,LAB2",
]


def write_json(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def base_case(case_id: str, plan: list | None = None) -> dict:
    return {
        "case_id": case_id,
        "task": "research-data-cleaning",
        "provenance": "synthetic",
        "analysis_plan": plan or [],
    }


def make_multi_table(root: Path) -> dict:
    """多表：测量表 5 行 + 台账 4 个样品，台账多一个 S-4（对齐缺口）。"""
    inp = root / "multi-table"
    inp.mkdir(parents=True)
    (inp / "measurements.csv").write_text("\n".join([MEASURE_HEADER] + MULTI_ROWS) + "\n", encoding="utf-8")
    (inp / "lab_register.csv").write_text("\n".join([REGISTER_HEADER] + REGISTER_ROWS) + "\n", encoding="utf-8")
    write_json(inp / "case.json", base_case("use-multi-table"))
    return {
        "case": "multi-table",
        "input_files": ["measurements.csv (5 行)", "lab_register.csv (4 行)"],
        "expected": {
            "status": ["ok"],
            "output_rows": 5,
            "min_duplicates_dropped": 0,
            "required_findings": ["key_alignment_gap"],
            "finding_affected_rows": 1,
        },
    }


def make_dirty_encoding(root: Path) -> dict:
    """脏数据 + 编码异常：GB18030 编码、缺 replicate/date 列、带引号与千分位的数值、重复键。"""
    inp = root / "dirty-encoding"
    inp.mkdir(parents=True)
    lines = [
        "sample_id,analyte,value",
        "S-1,COD,41.0",
        "S-1,COD,41.0",          # 重复键，应被去重
        "S-2,COD,\"1,234.5\"",   # 千分位
        "S-3,NH4-N,\"约 2.1\"",   # 带中文前缀，应记入无法解析
        "S-4,COD,",              # 空值
        "S-5,COD,48.0",
    ]
    (inp / "measurements.csv").write_bytes(("\n".join(lines) + "\n").encode("gb18030"))
    write_json(inp / "case.json", base_case("use-dirty-encoding"))
    (inp / "data_dictionary.md").write_text(
        "| 列名 | 含义 | 单位 |\n|-|-|-|\n| sample_id | 编号 | - |\n| analyte | 指标 | - |\n| value | 浓度 | mg/L |\n",
        encoding="utf-8",
    )
    return {
        "case": "dirty-encoding",
        "input_files": ["measurements.csv (6 行, GB18030, 去重 1 组, 1 个千分位, 1 个无法解析, 1 个空值)"],
        "expected": {
            "status": ["ok", "partial"],
            "min_output_rows": 3,
            "min_duplicates_dropped": 1,
            "no_crash": True,
        },
    }


def make_empty(root: Path) -> dict:
    """空输入：目录里只有 case.json，没有任何表格文件。"""
    inp = root / "empty-input"
    inp.mkdir(parents=True)
    write_json(inp / "case.json", base_case("use-empty-input"))
    return {
        "case": "empty-input",
        "input_files": ["case.json（无任何表格文件）"],
        "expected": {
            "status": ["failed"],
            "output_rows": 0,
            "no_crash": True,
            "findings_nonempty": True,
        },
    }


def run_case(case_dir: Path, out_dir: Path) -> tuple[int, dict, int]:
    cmd = [
        sys.executable,
        str(PIPELINE),
        "--input-dir", str(case_dir),
        "--output-dir", str(out_dir),
        "--rules", str(RULES),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    result_path = out_dir / "result.json"
    result = json.loads(result_path.read_text(encoding="utf-8")) if result_path.exists() else {}
    clean_path = out_dir / "clean.csv"
    rows = 0
    if clean_path.exists():
        text = clean_path.read_text(encoding="utf-8", errors="replace").strip()
        rows = max(0, len(text.splitlines()) - 1) if text else 0
    return proc.returncode, result, rows


def judge(expected: dict, result: dict, rows: int, rc: int) -> tuple[bool, list[str]]:
    problems: list[str] = []
    status = result.get("status")
    if status not in expected.get("status", [status]):
        problems.append(f"status={status} 不在 {expected['status']}")
    if "output_rows" in expected and rows != expected["output_rows"]:
        problems.append(f"clean_rows={rows} 期望 {expected['output_rows']}")
    if "min_output_rows" in expected and rows < expected["min_output_rows"]:
        problems.append(f"clean_rows={rows} 少于 {expected['min_output_rows']}")
    dropped = (result.get("rows") or {}).get("duplicates_dropped", 0)
    if dropped < expected.get("min_duplicates_dropped", 0):
        problems.append(f"duplicates_dropped={dropped} 少于 {expected['min_duplicates_dropped']}")
    codes = [f.get("code") for f in (result.get("findings") or [])]
    for code in expected.get("required_findings", []):
        if code not in codes:
            problems.append(f"缺 finding {code}")
    if "finding_affected_rows" in expected:
        hit = [f for f in (result.get("findings") or []) if f.get("code") in expected.get("required_findings", [])]
        if hit and hit[0].get("affected_rows") != expected["finding_affected_rows"]:
            problems.append(f"finding affected_rows={hit[0].get('affected_rows')} 期望 {expected['finding_affected_rows']}")
    if expected.get("findings_nonempty") and not codes:
        problems.append("findings 为空，失败原因没写清")
    if expected.get("no_crash") and not (result.get("case_id")):
        problems.append("没有产出 result.json")
    return (not problems), problems


def main() -> int:
    parser = argparse.ArgumentParser(description="三个代表用例验收")
    parser.add_argument("--workdir", default=None)
    args = parser.parse_args()

    work = Path(args.workdir) if args.workdir else Path(tempfile.mkdtemp(prefix="a_use_cases_"))
    work.mkdir(parents=True, exist_ok=True)
    report = []
    try:
        for maker in (make_multi_table, make_dirty_encoding, make_empty):
            spec = maker(work)
            case_dir = work / spec["case"]
            out_dir = work / f"{spec['case']}-out"
            rc, result, rows = run_case(case_dir, out_dir)
            ok, problems = judge(spec["expected"], result, rows, rc)
            report.append(
                {
                    "case": spec["case"],
                    "input_files": spec["input_files"],
                    "expected": spec["expected"],
                    "actual": {
                        "status": result.get("status"),
                        "rc": rc,
                        "clean_rows": rows,
                        "duplicates_dropped": (result.get("rows") or {}).get("duplicates_dropped"),
                        "findings": [f.get("code") for f in (result.get("findings") or [])],
                    },
                    "pass": ok,
                    "problems": problems,
                }
            )
    finally:
        if not args.workdir:
            shutil.rmtree(work, ignore_errors=True)

    passed = sum(1 for r in report if r["pass"])
    print(json.dumps({"cases": len(report), "passed": passed, "results": report}, ensure_ascii=False, indent=2))
    return 0 if passed == len(report) else 1


if __name__ == "__main__":
    raise SystemExit(main())