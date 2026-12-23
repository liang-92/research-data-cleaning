"""异常分支注入测试：零字节空表、仅表头、GB18030 编码、无 BOM UTF-16、
只读输入、日期全不可解析、全列缺失、文件损坏、单位不明、主键冲突、缺登记表、
无契约、混合类型列。

每个场景都必须：进程不崩溃（无未捕获 traceback）、产出合法 result.json、
给出明确 status 与可追溯日志。任一条不满足即判定该场景失败。

用法：
    python fault_injection.py [--workdir <目录>] [--report <json>]
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
PKG = HERE.parent
SCRIPTS = PKG / "scripts"
BASE = HERE / "fixtures" / "case-01-normal" / "input"
AUTO_FIXTURES: Path | None = None
if not BASE.exists():
    BASE = HERE.parent.parent / "_evidence" / "fixtures_A" / "case-01-normal" / "input"
if not BASE.exists():
    # 干净解压目录里没有夹具：现场用 build_mock_cases.py 生成到临时目录，跑完清理
    import tempfile

    AUTO_FIXTURES = Path(tempfile.mkdtemp(prefix="a_fault_fixtures_"))
    proc = subprocess.run(
        [sys.executable, str(HERE / "build_mock_cases.py"), "--out", str(AUTO_FIXTURES)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    BASE = AUTO_FIXTURES / "case-01-normal" / "input"
    if proc.returncode != 0 or not BASE.exists():
        raise SystemExit(f"夹具生成失败 rc={proc.returncode}: {(proc.stdout or '') + (proc.stderr or '')}")


def prepare(workdir: Path, name: str) -> Path:
    dest = workdir / name / "input"
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True, exist_ok=True)
    for item in BASE.iterdir():
        shutil.copy(item, dest / item.name)
    return dest


def run_pipeline(input_dir: Path, output_dir: Path) -> dict:
    proc = subprocess.run(
        [
            sys.executable,
            str(SCRIPTS / "clean_pipeline.py"),
            "--input-dir",
            str(input_dir),
            "--output-dir",
            str(output_dir),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return {
        "rc": proc.returncode,
        "stderr_tail": (proc.stderr or "").strip()[-400:],
        "stdout_tail": (proc.stdout or "").strip()[-400:],
    }


def read_outputs(output_dir: Path) -> tuple[dict | None, dict | None]:
    result_path = output_dir / "result.json"
    qc_path = output_dir / "qc_report.json"
    result = json.loads(result_path.read_text(encoding="utf-8")) if result_path.exists() else None
    qc = json.loads(qc_path.read_text(encoding="utf-8")) if qc_path.exists() else None
    return result, qc


def scenario_empty_file(workdir: Path) -> dict:
    """零字节文件：文件存在但没有表头。应走空表分支，不能落成 pipeline_failed。"""
    inp = prepare(workdir, "empty-file")
    (inp / "measurements.csv").write_bytes(b"")
    out = workdir / "empty-file" / "out"
    proc = run_pipeline(inp, out)
    result, qc = read_outputs(out)
    codes = [f["code"] for f in (result or {}).get("findings", [])]
    clean_csv = out / "clean.csv"
    rows = len(pd.read_csv(clean_csv, dtype=str, keep_default_na=False)) if clean_csv.exists() else -1
    ok = (
        proc["rc"] == 0
        and result is not None
        and result["status"] == "partial"
        and "empty_input_table" in codes
        and (qc or {}).get("empty_input") is True
        and rows == 0
    )
    return {
        "scenario": "empty_file",
        "ok": ok,
        "status": (result or {}).get("status"),
        "findings": codes,
        "clean_rows": rows,
        "rc": proc["rc"],
    }


def scenario_header_only(workdir: Path) -> dict:
    inp = prepare(workdir, "header-only")
    df = pd.read_csv(inp / "measurements.csv", dtype=str, keep_default_na=False)
    df.head(0).to_csv(inp / "measurements.csv", index=False, encoding="utf-8")
    out = workdir / "header-only" / "out"
    proc = run_pipeline(inp, out)
    result, qc = read_outputs(out)
    codes = [f["code"] for f in (result or {}).get("findings", [])]
    ok = (
        proc["rc"] in (0, 1)
        and result is not None
        and result["status"] == "partial"
        and "empty_input_table" in codes
        and (qc or {}).get("empty_input") is True
    )
    return {"scenario": "header_only", "ok": ok, "status": (result or {}).get("status"), "findings": codes, "rc": proc["rc"]}


def scenario_encoding_gbk(workdir: Path) -> dict:
    """GB18030 编码的中文表：应被探测出来并按原编码读入，而不是当乱码或二进制。

    断言三件事：探测结果确实是 gb18030、行数与 UTF-8 版一致、清洗后没有替换字符。
    """
    inp = prepare(workdir, "encoding-gb18030")
    df = pd.read_csv(inp / "measurements.csv", dtype=str, keep_default_na=False)
    expected_rows = len(df)
    df.to_csv(inp / "measurements.csv", index=False, encoding="gb18030")
    out = workdir / "encoding-gb18030" / "out"
    proc = run_pipeline(inp, out)
    result, qc = read_outputs(out)
    probed = ((qc or {}).get("inputs") or [{}])[0].get("encoding")
    clean_csv = out / "clean.csv"
    rows = len(pd.read_csv(clean_csv, dtype=str, keep_default_na=False)) if clean_csv.exists() else -1
    mojibake = 0
    if clean_csv.exists():
        clean = pd.read_csv(clean_csv, dtype=str, keep_default_na=False)
        joined = " ".join(clean["analyte_raw"].astype(str).tolist()) if "analyte_raw" in clean.columns else ""
        mojibake = joined.count("\ufffd")
    ok = (
        proc["rc"] == 0
        and (result or {}).get("status") == "ok"
        and probed == "gb18030"
        and rows > 0
        and rows <= expected_rows
        and mojibake == 0
    )
    return {
        "scenario": "encoding_gb18030",
        "ok": ok,
        "status": (result or {}).get("status"),
        "probed_encoding": probed,
        "clean_rows": rows,
        "input_rows": expected_rows,
        "replacement_chars": mojibake,
        "rc": proc["rc"],
    }


def scenario_encoding_utf16_nobom(workdir: Path) -> dict:
    """无 BOM 的 UTF-16-LE 表：应按 NUL 分布识别为 utf-16-le 并正确读出中文，不得当乱码。"""
    inp = prepare(workdir, "encoding-utf16-nobom")
    df = pd.read_csv(inp / "measurements.csv", dtype=str, keep_default_na=False)
    expected_rows = len(df)
    import io

    buf = io.StringIO()
    df.to_csv(buf, index=False)
    (inp / "measurements.csv").write_bytes(buf.getvalue().encode("utf-16-le"))
    out = workdir / "encoding-utf16-nobom" / "out"
    proc = run_pipeline(inp, out)
    result, qc = read_outputs(out)
    schema = json.loads((out / "schema.json").read_text(encoding="utf-8")) if (out / "schema.json").exists() else {}
    probe = (schema.get("probes") or [{}])[0]
    clean_csv = out / "clean.csv"
    rows = len(pd.read_csv(clean_csv, dtype=str, keep_default_na=False)) if clean_csv.exists() else -1
    mojibake = 0
    if clean_csv.exists():
        clean = pd.read_csv(clean_csv, dtype=str, keep_default_na=False)
        joined = " ".join(clean["analyte"].astype(str).tolist()) if "analyte" in clean.columns else ""
        mojibake = joined.count("\ufffd") + joined.count("\x00")
    ok = (
        proc["rc"] == 0
        and (result or {}).get("status") == "ok"
        and probe.get("encoding") == "utf-16-le"
        and probe.get("utf16_without_bom") is True
        and 0 < rows <= expected_rows
        and mojibake == 0
    )
    return {
        "scenario": "encoding_utf16_nobom",
        "ok": ok,
        "status": (result or {}).get("status"),
        "probed_encoding": probe.get("encoding"),
        "utf16_without_bom": probe.get("utf16_without_bom"),
        "clean_rows": rows,
        "input_rows": expected_rows,
        "mojibake_chars": mojibake,
        "rc": proc["rc"],
    }


def scenario_readonly_input(workdir: Path) -> dict:
    """只读输入目录与文件：管线只读输入，不得在输入目录写文件，且运行结果正常。"""
    inp = prepare(workdir, "readonly-input")
    before = sorted(p.name for p in inp.iterdir())
    out = workdir / "readonly-input" / "out"
    try:
        for p in inp.iterdir():
            p.chmod(0o444)
        inp.chmod(0o555)
        proc = run_pipeline(inp, out)
    finally:
        inp.chmod(0o755)
        for p in inp.iterdir():
            p.chmod(0o644)
    result, _qc = read_outputs(out)
    after = sorted(p.name for p in inp.iterdir())
    ok = (
        proc["rc"] == 0
        and (result or {}).get("status") == "ok"
        and before == after
        and "Traceback (most recent call last)" not in proc["stderr_tail"]
    )
    return {
        "scenario": "readonly_input",
        "ok": ok,
        "status": (result or {}).get("status"),
        "input_unchanged": before == after,
        "rc": proc["rc"],
    }


def scenario_date_unparsable(workdir: Path) -> dict:
    """measure_date 全部不可解析：应逐行留痕到 date_conversions.unparsed，不崩、不静默。"""
    inp = prepare(workdir, "date-unparsable")
    df = pd.read_csv(inp / "measurements.csv", dtype=str, keep_default_na=False)
    df["measure_date"] = ["not-a-date" if i % 2 == 0 else "2023-13-45" for i in range(len(df))]
    df.to_csv(inp / "measurements.csv", index=False, encoding="utf-8")
    out = workdir / "date-unparsable" / "out"
    proc = run_pipeline(inp, out)
    result, qc = read_outputs(out)
    date_stats = (qc or {}).get("date_conversions") or {}
    ok = (
        proc["rc"] == 0
        and (result or {}).get("status") in {"ok", "partial"}
        and int(date_stats.get("unparsed", 0)) > 0
        and "Traceback (most recent call last)" not in proc["stderr_tail"]
    )
    return {
        "scenario": "date_unparsable",
        "ok": ok,
        "status": (result or {}).get("status"),
        "date_conversions": date_stats,
        "rc": proc["rc"],
    }


def scenario_all_missing(workdir: Path) -> dict:
    inp = prepare(workdir, "all-missing-column")
    df = pd.read_csv(inp / "measurements.csv", dtype=str, keep_default_na=False)
    # 覆盖 TSS 的全部写法（TSS / SS / 悬浮物），否则会漏掉变体行
    tss_mask = df["analyte"].str.strip().str.upper().isin(["TSS", "SS", "悬浮物", "悬浮物（SS）"])
    df.loc[tss_mask, "value_raw"] = "NA"
    df.loc[tss_mask, "unit_raw"] = ""
    df.to_csv(inp / "measurements.csv", index=False, encoding="utf-8")
    out = workdir / "all-missing-column" / "out"
    proc = run_pipeline(inp, out)
    result, qc = read_outputs(out)
    tss_levels = ((qc or {}).get("missing_by_level", {}) or {}).get("TSS", {})
    clean_csv = out / "clean.csv"
    remaining_values = 0
    if clean_csv.exists():
        clean = pd.read_csv(clean_csv, dtype=str, keep_default_na=False)
        remaining_values = int((clean[(clean["analyte_norm"] == "TSS") & (clean["value"] != "")]).shape[0])
    ok = (
        proc["rc"] == 0
        and (result or {}).get("status") == "ok"
        and tss_levels.get("entry_missing", 0) > 0
        and remaining_values == 0
    )
    return {
        "scenario": "all_missing_column",
        "ok": ok,
        "status": (result or {}).get("status"),
        "tss_levels": tss_levels,
        "remaining_tss_values": remaining_values,
        "rc": proc["rc"],
    }


def scenario_corrupted(workdir: Path) -> dict:
    inp = prepare(workdir, "corrupted-file")
    (inp / "measurements.csv").write_bytes(bytes(range(256)) * 20)
    out = workdir / "corrupted-file" / "out"
    proc = run_pipeline(inp, out)
    result, _ = read_outputs(out)
    log = out / "run.jsonl"
    has_error_step = log.exists() and "pipeline_error" in log.read_text(encoding="utf-8", errors="replace")
    ok = (
        result is not None
        and result["status"] in {"failed", "partial"}
        and (has_error_step or result["status"] == "partial")
        and "Traceback (most recent call last)" not in proc["stderr_tail"]
    )
    return {
        "scenario": "corrupted_file",
        "ok": ok,
        "status": (result or {}).get("status"),
        "error_step_logged": has_error_step,
        "rc": proc["rc"],
    }


def scenario_unit_unknown(workdir: Path) -> dict:
    inp = prepare(workdir, "unit-unknown")
    df = pd.read_csv(inp / "measurements.csv", dtype=str, keep_default_na=False)
    # 真正不可归一的单位串：数值完整时应保留原单位与原值并可交付，不再整单降 partial。
    ph_mask = df["analyte"].str.strip().str.upper().isin(["PH", "酸碱度"])
    df.loc[~ph_mask, "unit_raw"] = "ZZQ/UL"
    df.to_csv(inp / "measurements.csv", index=False, encoding="utf-8")
    out = workdir / "unit-unknown" / "out"
    proc = run_pipeline(inp, out)
    result, qc = read_outputs(out)
    clean = pd.read_csv(out / "clean.csv", dtype=str, keep_default_na=False)
    flagged = clean[clean["qc_flags"].str.contains("unit_unknown_kept_raw", regex=True)]
    preserved = flagged[flagged["value"].astype(str).str.strip() != ""]
    ph_flagged = int((flagged["analyte_norm"] == "PH").sum())
    anomalies = (qc or {}).get("anomalies", {})
    uncert = " ".join((result or {}).get("uncertainties") or [])
    ok = (
        proc["rc"] == 0
        and (result or {}).get("status") == "ok"
        and int(anomalies.get("unit_unknown_kept_rows", 0)) > 0
        and int(anomalies.get("excluded_unit_rows", 0)) == 0
        and len(preserved) > 0
        and ph_flagged == 0
        and "unit_converted=false" in " ".join(clean["qc_flags"].tolist())
        and "未知单位" in uncert
    )
    return {
        "scenario": "unit_unknown",
        "ok": ok,
        "status": (result or {}).get("status"),
        "unit_unknown_kept_rows": anomalies.get("unit_unknown_kept_rows"),
        "excluded_unit_rows": anomalies.get("excluded_unit_rows"),
        "preserved_value_rows": int(len(preserved)),
        "ph_marked_as_unknown": ph_flagged,
        "rc": proc["rc"],
    }


def scenario_key_conflict(workdir: Path) -> dict:
    inp = prepare(workdir, "key-conflict")
    df = pd.read_csv(inp / "measurements.csv", dtype=str, keep_default_na=False)
    extra = df.head(30).copy()
    extra["sample_id"] = [f"S_{i % 7 + 1}" for i in range(len(extra))]
    extra["value_raw"] = "1.23"
    extra["measure_date"] = "2023/12/30"
    pd.concat([df, extra], ignore_index=True).to_csv(inp / "measurements.csv", index=False, encoding="utf-8")
    out = workdir / "key-conflict" / "out"
    proc = run_pipeline(inp, out)
    result, qc = read_outputs(out)
    conflicts = (qc or {}).get("key_normalization_conflicts", {}) or {}
    clean = pd.read_csv(out / "clean.csv", dtype=str, keep_default_na=False)
    dup = int(clean.duplicated(subset=["sample_id_norm", "analyte_norm", "replicate_norm"]).sum())
    ok = proc["rc"] == 0 and (result or {}).get("status") == "ok" and dup == 0 and len(conflicts) > 0
    return {
        "scenario": "key_conflict",
        "ok": ok,
        "status": (result or {}).get("status"),
        "conflict_groups": len(conflicts),
        "duplicate_keys_after": dup,
        "rc": proc["rc"],
    }


def scenario_no_register(workdir: Path) -> dict:
    inp = prepare(workdir, "no-register")
    (inp / "lab_register.csv").unlink()
    out = workdir / "no-register" / "out"
    proc = run_pipeline(inp, out)
    result, qc = read_outputs(out)
    ok = proc["rc"] == 0 and (result or {}).get("status") == "ok" and "batch" not in pd.read_csv(
        out / "clean.csv", dtype=str, keep_default_na=False
    ).columns
    return {"scenario": "no_register", "ok": ok, "status": (result or {}).get("status"), "rc": proc["rc"]}


def scenario_no_contract(workdir: Path) -> dict:
    inp = prepare(workdir, "no-contract")
    (inp / "case.json").unlink()
    out = workdir / "no-contract" / "out"
    proc = run_pipeline(inp, out)
    guard = subprocess.run(
        [
            sys.executable,
            str(SCRIPTS / "contract_guard.py"),
            "--case",
            str(inp / "case.json"),
            "--result",
            str(out / "result.json"),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    report_path = out / "contract_report.json"
    report = json.loads(report_path.read_text(encoding="utf-8")) if report_path.exists() else {}
    ok = (
        proc["rc"] == 0
        and guard.returncode == 0
        and report.get("contract_source") == "default_schema"
        and report.get("status") == "pass"
    )
    return {
        "scenario": "no_contract",
        "ok": ok,
        "status": (read_outputs(out)[0] or {}).get("status"),
        "contract_source": report.get("contract_source"),
        "rc": proc["rc"],
    }


def scenario_mixed_dtype_cells(workdir: Path) -> dict:
    """混合类型列：同一列里 数值 + 文本 + 空单元格，另加一行字段不足。

    字段不足的行会被 pandas 补成 NaN（float），与同列的字符串混在一起；
    pandas 3 的 str 列经 astype(str) 仍是 NaN 而不是 "nan"，一旦进 sorted()
    就抛 TypeError: '<' not supported between instances of 'float' and 'str'。
    要求：进程不崩、状态正常、文本原值保留、单位串全为字符串。
    """
    inp = prepare(workdir, "mixed-dtype-cells")
    lines = [
        "sample_id,analyte,replicate,value_raw,unit_raw,measure_date,method",
        "S-001,COD,R1,42.5,mg/L,2023-06-15,重铬酸钾法",
        "S-002,COD,R1,约41,mg/L,2023-06-15,重铬酸钾法",
        "S-003,COD,R1,,,2023-06-15,重铬酸钾法",
        "S-004,COD,R1,40.1,mg/L,2023-06-16,重铬酸钾法",
        "S-005,COD",  # 字段不足：unit_raw / measure_date 等被补成 NaN(float)
    ]
    (inp / "measurements.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
    out = workdir / "mixed-dtype-cells" / "out"
    proc = run_pipeline(inp, out)
    result, _qc = read_outputs(out)
    clean_csv = out / "clean.csv"
    clean = pd.read_csv(clean_csv, dtype=str, keep_default_na=False) if clean_csv.exists() else pd.DataFrame()
    codes = [f.get("code") for f in (result or {}).get("findings", [])]
    units = ((result or {}).get("input_inventory") or {}).get("unit_strings", [])
    row = clean[clean["sample_id"] == "S-002"]
    s002 = row.iloc[0].to_dict() if len(row) else {}
    ok = (
        proc["rc"] == 0
        and "pipeline_failed" not in codes
        and "mixed_dtype_comparison" not in codes
        and (result or {}).get("status") in {"ok", "partial"}
        and all(isinstance(u, str) for u in units)
        and s002.get("value_raw") == "约41"
        and s002.get("missing_level") == "not_measured"
    )
    return {
        "scenario": "mixed_dtype_cells",
        "ok": ok,
        "status": (result or {}).get("status"),
        "rc": proc["rc"],
        "findings": codes,
        "unit_strings": units,
        "s002": {"value_raw": s002.get("value_raw"), "missing_level": s002.get("missing_level")},
    }


SCENARIOS = [
    ("empty_file", scenario_empty_file),
    ("header_only", scenario_header_only),
    ("encoding_gb18030", scenario_encoding_gbk),
    ("encoding_utf16_nobom", scenario_encoding_utf16_nobom),
    ("readonly_input", scenario_readonly_input),
    ("date_unparsable", scenario_date_unparsable),
    ("all_missing_column", scenario_all_missing),
    ("corrupted_file", scenario_corrupted),
    ("unit_unknown", scenario_unit_unknown),
    ("key_conflict", scenario_key_conflict),
    ("no_register", scenario_no_register),
    ("no_contract", scenario_no_contract),
    ("mixed_dtype_cells", scenario_mixed_dtype_cells),
]


def main() -> int:
    parser = argparse.ArgumentParser(description="异常分支注入测试")
    parser.add_argument("--workdir", default=str(HERE / "fault_runs"))
    parser.add_argument("--report", default=str(HERE / "fault_report.json"))
    args = parser.parse_args()

    workdir = Path(args.workdir)
    workdir.mkdir(parents=True, exist_ok=True)

    results = []
    for name, fn in SCENARIOS:
        try:
            results.append(fn(workdir))
        except Exception as exc:  # noqa: BLE001 - 场景本身失败要记录，不能中断整轮
            results.append({"scenario": name, "ok": False, "error": f"{type(exc).__name__}: {exc}"})

    passed = sum(1 for r in results if r["ok"])
    report = {
        "scenarios": len(results),
        "passed": passed,
        "pass_rate": round(passed / len(results), 4) if results else 0.0,
        "results": results,
        "all_passed": passed == len(results),
    }
    Path(args.report).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"passed": passed, "total": len(results), "pass_rate": report["pass_rate"]}, ensure_ascii=False))
    for item in results:
        print(json.dumps(item, ensure_ascii=False))
    if AUTO_FIXTURES is not None:
        shutil.rmtree(AUTO_FIXTURES, ignore_errors=True)
    return 0 if report["all_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())