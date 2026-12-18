"""输入形态与三个真实考点的验证。

覆盖：
  S1 只有图片、无表格      -> status=fail，不出空表冒充结果
  S2 PDF 文本层可读         -> path=pdf_text，抽出行列数并回写 _extracted/measurements.csv
  S3 同一样品在三张表各出现一次、单位一处 mg/L 一处 ug/mL
                            -> 换算到同一标准单位后识别为同一条测量，不产生两行
  S4 两行数值几乎相同但批次不同 -> 按批次键保留两行，标 similar_row_diff_batch
  S5 质量报告最后一页的数字与清洗表不符 -> report_vs_clean.mismatches 逐条列出
  S6 xlsx 工作簿入参 -> 抽首张非空表 -> 正常清洗
  S7 异常处置三选一 -> retain / cap / exclude 三个分支都能真正执行（不是死代码）
  S8 分隔符识别错导致单列 -> 必须报 fail 而不是按单列静默清洗

用法（包根目录）：
    python selftest/input_shapes.py [--json-out selftest/input_shapes_report.json]
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pandas as pd
import yaml

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
RUNS = HERE / "shape_runs"
PY = sys.executable
PIPELINE = ROOT / "scripts" / "clean_pipeline.py"
RULES = ROOT / "rules" / "rules.yaml"


def run_pipeline(input_dir: Path, out_dir: Path, extra: list[str] | None = None) -> tuple[int, dict]:
    cmd = [PY, str(PIPELINE), "--input-dir", str(input_dir), "--output-dir", str(out_dir), "--rules", str(RULES)]
    cmd += extra or []
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
    result_path = out_dir / "result.json"
    result = json.loads(result_path.read_text(encoding="utf-8")) if result_path.exists() else {}
    return proc.returncode, result


def write_csv(path: Path, header: list[str], rows: list[list[str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        fh.write("\t".join(header) + "\n")
        for row in rows:
            fh.write("\t".join(row) + "\n")


def make_pdf(path: Path, header: list[str], rows: list[list[str]]) -> bool:
    """用 reportlab 画一张按列对齐的 PDF，供抽取层还原。"""
    try:
        from reportlab.lib.pagesizes import A4  # type: ignore
        from reportlab.pdfgen import canvas  # type: ignore
    except Exception:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    c = canvas.Canvas(str(path), pagesize=A4)
    x0, y0, step = 40, 800, 18
    col_x = [x0 + i * 110 for i in range(len(header))]
    for r_idx, row in enumerate([header] + rows):
        y = y0 - r_idx * step
        for c_idx, cell in enumerate(row):
            c.drawString(col_x[c_idx], y, str(cell))
    c.save()
    return True


def case_json(path: Path, case_id: str, extra: dict | None = None) -> None:
    payload = {"contract_version": "1.0", "case_id": case_id, **(extra or {})}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


HEADER = ["sample_id", "analyte", "replicate", "value_raw", "unit_raw", "measure_date", "method", "batch"]


def s1_blocked(checks: list[dict]) -> None:
    d = RUNS / "S1_image_only"
    if d.exists():
        shutil.rmtree(d)
    (d / "input").mkdir(parents=True)
    # 一个只有文件头、没有真实像素内容的占位图：探测层只看形态，不解释内容
    (d / "input" / "page1.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
    code, res = run_pipeline(d / "input", d / "out")
    checks.append(
        {
            "id": "S1",
            "name": "只有图片无法解析 -> fail 而不是 0 行冒充",
            "pass": res.get("status") in {"failed", "partial"}
            and res.get("extraction", {}).get("blocked") is True
            and any(f.get("code") == "input_format_unreadable" for f in res.get("findings", [])),
            "evidence": {"status": res.get("status"), "findings": res.get("findings"), "extraction": res.get("extraction")},
        }
    )


def s2_pdf(checks: list[dict]) -> None:
    d = RUNS / "S2_pdf_table"
    if d.exists():
        shutil.rmtree(d)
    inp = d / "input"
    rows = [
        ["S-001", "COD", "R1", "42.5", "mg/L", "2023-06-15", "重铬酸钾法", "B01"],
        ["S-002", "COD", "R1", "51.2", "mg/L", "2023-06-15", "重铬酸钾法", "B01"],
        ["S-003", "COD", "R1", "ND", "mg/L", "2023-06-15", "重铬酸钾法", "B01"],
        ["S-004", "NH4-N", "R1", "0.42", "mg/L", "2023-06-15", "纳氏试剂法", "B01"],
        ["S-005", "NH4-N", "R1", "1.05", "mg/L", "2023-06-15", "纳氏试剂法", "B01"],
    ]
    ok = make_pdf(inp / "table1.pdf", HEADER, rows)
    case_json(inp / "case.json", "S2-pdf")
    if not ok:
        checks.append({"id": "S2", "name": "PDF 抽取（跳过：本机无 reportlab）", "pass": None, "evidence": {}})
        return
    code, res = run_pipeline(inp, d / "out")
    clean_path = d / "out" / "clean.csv"
    clean = pd.read_csv(clean_path, dtype=str).fillna("") if clean_path.exists() else pd.DataFrame()
    checks.append(
        {
            "id": "S2",
            "name": "PDF 文本层 -> 抽表 -> 正常清洗",
            "pass": res.get("status") in {"ok", "partial"}
            and res.get("extraction", {}).get("path") in {"pdf_text", "pdf_ocr"}
            and res.get("extraction", {}).get("rows", 0) >= 5
            and len(clean) >= 4,
            "evidence": {
                "status": res.get("status"),
                "extraction": res.get("extraction"),
                "clean_rows": int(len(clean)),
                "columns": list(clean.columns)[:8],
            },
        }
    )


def s3_unit_across_tables(checks: list[dict]) -> None:
    d = RUNS / "S3_cross_table_unit"
    if d.exists():
        shutil.rmtree(d)
    inp = d / "input"
    # 同一测量被拆成两行：一处 mg/L=1.2，一处 ug/mL=1200（1 mg/L = 1000 ug/mL）
    # 换算到标准单位后应识别为同一条测量（同批同指标同重复），而不是两条不同值
    write_csv(
        inp / "measurements.csv",
        HEADER,
        [
            ["S-001", "COD", "R1", "1.2", "mg/L", "2023-06-15", "重铬酸钾法", "B01"],
            ["S-002", "COD", "R1", "8.0", "mg/L", "2023-06-15", "重铬酸钾法", "B01"],
        ],
    )
    write_csv(
        inp / "measurements_addendum.csv",
        HEADER,
        [
            ["S-001", "COD", "R1", "1200", "ug/mL", "2023-06-15", "重铬酸钾法", "B01"],
            ["S-003", "NH4-N", "R1", "0.5", "mg/L", "2023-06-15", "纳氏试剂法", "B01"],
        ],
    )
    case_json(inp / "case.json", "S3-unit")
    # 两张测量表都要读：把 addendum 并进主表，模拟"三个表各出现一次"
    main = pd.read_csv(inp / "measurements.csv", sep="\t", dtype=str)
    add = pd.read_csv(inp / "measurements_addendum.csv", sep="\t", dtype=str)
    pd.concat([main, add], ignore_index=True).to_csv(inp / "measurements.csv", sep="\t", index=False)
    (inp / "measurements_addendum.csv").unlink()

    code, res = run_pipeline(inp, d / "out")
    clean = pd.read_csv(d / "out" / "clean.csv", dtype=str).fillna("")
    cod = clean[clean["analyte_norm"] == "COD"]
    values = sorted(float(v) for v in cod["value"] if v not in ("", "nan"))
    checks.append(
        {
            "id": "S3",
            "name": "同一样品跨表重复、单位 mg/L 与 ug/mL 千倍关系 -> 换算后识别为同一测量",
            "pass": len(cod) == 2 and values == [1.2, 8.0] and cod["unit"].nunique() == 1,
            "evidence": {
                "cod_rows": cod[["sample_id", "value_raw", "unit_raw", "value", "unit"]].to_dict("records"),
                "unit_conversions": res.get("flags"),
                "dedup_groups": res.get("rows"),
            },
        }
    )


def s4_batch_key(checks: list[dict]) -> None:
    d = RUNS / "S4_similar_diff_batch"
    if d.exists():
        shutil.rmtree(d)
    inp = d / "input"
    write_csv(
        inp / "measurements.csv",
        HEADER,
        [
            ["S-001", "COD", "R1", "42.5", "mg/L", "2023-06-15", "重铬酸钾法", "B01"],
            ["S-001", "COD", "R1", "42.6", "mg/L", "2023-06-15", "重铬酸钾法", "B02"],
            ["S-002", "COD", "R1", "30.1", "mg/L", "2023-06-15", "重铬酸钾法", "B01"],
        ],
    )
    case_json(inp / "case.json", "S4-batch")
    code, res = run_pipeline(inp, d / "out")
    clean = pd.read_csv(d / "out" / "clean.csv", dtype=str).fillna("")
    s1 = clean[clean["sample_id_norm"] == "S-1"]
    checks.append(
        {
            "id": "S4",
            "name": "数值相近但批次不同 -> 两行都保留并标 similar_row_diff_batch",
            "pass": len(s1) == 2
            and all("similar_row_diff_batch" in str(f) for f in s1["qc_flags"])
            and any("similar_row_kept_by_batch" in str(f) for f in res.get("flags", [])),
            "evidence": {
                "rows": s1[[c for c in ["sample_id", "value", "batch", "qc_flags"] if c in s1.columns]].to_dict("records"),
                "flags": res.get("flags"),
            },
        }
    )


def s5_report_reconcile(checks: list[dict]) -> None:
    d = RUNS / "S5_report_vs_clean"
    if d.exists():
        shutil.rmtree(d)
    inp = d / "input"
    write_csv(
        inp / "measurements.csv",
        HEADER,
        [
            ["S-001", "COD", "R1", "42.5", "mg/L", "2023-06-15", "重铬酸钾法", "B01"],
            ["S-002", "COD", "R1", "ND", "mg/L", "2023-06-15", "重铬酸钾法", "B01"],
            ["S-003", "NH4-N", "R1", "0.5", "mg/L", "2023-06-15", "纳氏试剂法", "B01"],
        ],
    )
    # 质量报告：COD 行数写 3（对）、观测值写 3（实际 1，错）、NH4-N 行数写 1（对）
    (inp / "quality_report.md").write_text(
        "| analyte | metric | value |\n"
        "|---|---|---|\n"
        "| COD | rows | 2 |\n"
        "| COD | observed_rows | 3 |\n"
        "| NH4-N | rows | 1 |\n",
        encoding="utf-8",
    )
    case_json(inp / "case.json", "S5-recon")
    code, res = run_pipeline(inp, d / "out")
    rec = res.get("reconciliation", {})
    mism = rec.get("mismatches", [])
    checks.append(
        {
            "id": "S5",
            "name": "质量报告声明值与清洗表对账 -> 不一致逐条列出",
            "pass": rec.get("checked") == 3
            and rec.get("mismatch_count") == 1
            and mism
            and mism[0]["analyte"] == "COD"
            and mism[0]["metric"] == "observed_rows",
            "evidence": {"reconciliation": rec},
        }
    )


def s6_excel(checks: list[dict]) -> None:
    d = RUNS / "S6_excel_input"
    if d.exists():
        shutil.rmtree(d)
    inp = d / "input"
    inp.mkdir(parents=True, exist_ok=True)
    try:
        import openpyxl

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(HEADER)
        for row in [
            ["S-001", "COD", "R1", "42.5", "mg/L", "2023-06-15", "重铬酸钾法", "B01"],
            ["S-002", "COD", "R1", "ND", "mg/L", "2023-06-15", "重铬酸钾法", "B01"],
            ["S-003", "NH4-N", "R1", "1.5", "mg/L", "2023-06-15", "纳氏试剂法", "B01"],
        ]:
            ws.append(row)
        wb.save(inp / "measurements.xlsx")
    except Exception as exc:
        checks.append({"id": "S6", "name": "xlsx 工作簿入参（跳过：无 openpyxl）", "pass": None, "evidence": {"error": str(exc)}})
        return
    case_json(inp / "case.json", "S6-excel")
    code, res = run_pipeline(inp, d / "out")
    ext = res.get("extraction", {})
    tables = ext.get("tables") or []
    clean_path = d / "out" / "clean.csv"
    rows = len(pd.read_csv(clean_path, dtype=str)) if clean_path.exists() else 0
    checks.append(
        {
            "id": "S6",
            "name": "xlsx 工作簿 -> 抽首张非空表 -> 正常清洗",
            "pass": ext.get("path") == "excel"
            and bool(tables)
            and tables[0].get("rows") == 3
            and rows == 3
            and res.get("status") in {"ok", "partial"},
            "evidence": {"extraction": ext, "clean_rows": rows, "status": res.get("status")},
        }
    )


def s7_outlier_actions(checks: list[dict]) -> None:
    """直接驱动 detect_outliers，证明 retain / cap / exclude 三个分支都可执行。

    三个案例的实测全是 retain，单看结果无法判断另外两支是否死代码；
    这里构造同一份数据，只改 rules 里的 action，观察 value 是否被盖帽 / 清空。
    """
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    from clean_pipeline import detect_outliers  # noqa: PLC0415

    rows = []
    for i in range(10):
        rows.append(
            {
                "row_index": i + 1,
                "sample_id": f"S-{i + 1}",
                "analyte_norm": "COD",
                "batch": "B01",
                "value": 10.0 + i * 0.2,
                "value_raw": str(10.0 + i * 0.2),
                "missing_level": "observed",
                "qc_flags": "",
                "status": "ok",
            }
        )
    rows.append(
        {
            "row_index": 11,
            "sample_id": "S-11",
            "analyte_norm": "COD",
            "batch": "B01",
            "value": 500.0,
            "value_raw": "500",
            "missing_level": "observed",
            "qc_flags": "",
            "status": "ok",
        }
    )
    base_rules = {
        "outlier_detection": {
            "method": "range_and_distribution_dual",
            "iqr_k": 3.0,
            "mad_z_threshold": 3.5,
            "min_group_size": 8,
            "action": "retain",
            "actions_allowed": ["retain", "cap", "exclude"],
        }
    }
    result = {}
    for action in ("retain", "cap", "exclude"):
        rules = json.loads(json.dumps(base_rules))
        rules["outlier_detection"]["action"] = action
        df, info = detect_outliers(pd.DataFrame(rows), {"COD": {"valid_range": [0, 2000]}}, rules)
        hit = df[df["row_index"] == 11].iloc[0]
        result[action] = {
            "outlier_action": hit["outlier_action"],
            "value": None if pd.isna(hit["value"]) else float(hit["value"]),
            "flagged": info["flagged"],
        }
    checks.append(
        {
            "id": "S7",
            "name": "异常处置三选一 -> retain 保留原值 / cap 盖帽 / exclude 清空，三分支都可执行",
            "pass": result["retain"]["outlier_action"] == "retain"
            and result["retain"]["value"] == 500.0
            and result["cap"]["outlier_action"] == "cap"
            and result["cap"]["value"] is not None
            and result["cap"]["value"] < 500.0
            and result["exclude"]["outlier_action"] == "exclude"
            and result["exclude"]["value"] is None,
            "evidence": result,
        }
    )


def s8_delimiter_guard(checks: list[dict]) -> None:
    """分隔符识别错时不能按单列静默清洗：列数不足必须 fail/partial 并留痕。"""
    d = RUNS / "S8_bad_delimiter"
    if d.exists():
        shutil.rmtree(d)
    inp = d / "input"
    inp.mkdir(parents=True)
    # 全角分号分隔：csv/tsv 探测都识别不到，整行会被当成一列
    (inp / "measurements.csv").write_text(
        "sample_id；analyte；value_raw\nS-1；COD；12.5\nS-2；COD；13.1\n", encoding="utf-8"
    )
    case_json(inp / "case.json", "S8-delim")
    code, res = run_pipeline(inp, d / "out")
    ext = res.get("extraction", {})
    checks.append(
        {
            "id": "S8",
            "name": "分隔符错导致单列 -> 报 fail/partial 并留痕，不按单列静默清洗",
            "pass": res.get("status") in {"failed", "partial"}
            and (
                ext.get("blocked")
                or ext.get("confidence", 1.0) < 0.6
                or any("delimiter" in str(n) for n in ext.get("notes", []))
            ),
            "evidence": {"status": res.get("status"), "extraction": ext, "flags": res.get("flags")},
        }
    )


def s9_delimiter_recovery(checks: list[dict]) -> None:
    """分隔符守卫必须留人工越过口：--delimiter 与 --single-column-ok。

    只看"能不能拦住"不够，还要证明"拦住之后人有一键越过的路"，否则单列合法表被误伤。
    """
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    from input_probe import probe_inputs  # noqa: PLC0415

    semi_dir = RUNS / "S9_semicolon" / "input"
    one_dir = RUNS / "S9_onecol" / "input"
    for d in (semi_dir, one_dir):
        if d.parent.exists():
            shutil.rmtree(d.parent)
        d.mkdir(parents=True)
    (semi_dir / "measurements.csv").write_text(
        "sample_id；analyte；value_raw\nS-1；COD；12.5\nS-2；COD；13.1\n", encoding="utf-8"
    )
    (one_dir / "measurements.csv").write_text("note\nline one\nline two\n", encoding="utf-8")

    semi_default = probe_inputs(semi_dir)
    semi_override = probe_inputs(semi_dir, delimiter="；")
    semi_hex = probe_inputs(semi_dir, delimiter="FF1B")
    one_default = probe_inputs(one_dir)
    one_override = probe_inputs(one_dir, single_column_ok=True)
    rec = semi_default.get("recovery") or {}
    opts = rec.get("options", [])
    checks.append(
        {
            "id": "S9",
            "name": "守卫留人工口 -> 默认拦、首选给码位写法、三种写法都能越过、单列可放行",
            "pass": bool(semi_default.get("blocked"))
            and (semi_override.get("blocked") is False)
            and (semi_hex.get("blocked") is False)
            and bool(one_default.get("blocked"))
            and (one_override.get("blocked") is False)
            and len(opts) == 3
            and opts[0].get("suggest") == "FF1B"
            and "；" in str(opts[1].get("suggest", "")),
            "evidence": {
                "semicolon_default_blocked": semi_default.get("blocked"),
                "with_fullwidth_override": semi_override.get("blocked"),
                "with_hex_override": semi_hex.get("blocked"),
                "onecol_default_blocked": one_default.get("blocked"),
                "onecol_with_switch": one_override.get("blocked"),
                "options": [(o.get("flag"), o.get("suggest")) for o in opts],
            },
        }
    )


def s10_case_tolerance(checks: list[dict]) -> None:
    """case.json 键名全陌生、甚至不是合法 JSON 时，都不能崩，且必须回显看到的键。"""
    d = RUNS / "S10_case_tolerance"
    if d.exists():
        shutil.rmtree(d)
    inp = d / "input"
    inp.mkdir(parents=True)
    (inp / "measurements.csv").write_text(
        "sample_id,analyte,value_raw,unit_raw\nS-1,COD,12.5,mg/L\nS-2,COD,13.1,mg/L\n", encoding="utf-8"
    )

    weird = {"标题": "某课题", "任务": "清洗一遍", "合同": {"a": 1}, "清单": [1, 2, 3]}
    (inp / "case.json").write_text(json.dumps(weird, ensure_ascii=False), encoding="utf-8")
    _, res1 = run_pipeline(inp, d / "out1")
    keys1 = res1.get("input_keys") or {}
    ok1 = res1.get("status") in {"ok", "partial"} and keys1.get("标题") == "string" and keys1.get("清单") == "array[3]"

    (inp / "case.json").write_text("{这不是 json", encoding="utf-8")
    _, res2 = run_pipeline(inp, d / "out2")
    info2 = res2.get("case_file") or {}
    ok2 = res2.get("status") in {"ok", "partial"} and bool(info2.get("error"))

    checks.append(
        {
            "id": "S10",
            "name": "case.json 宽松读 -> 陌生键原样回显、非法 JSON 不崩、表格照常清洗",
            "pass": bool(ok1 and ok2),
            "evidence": {
                "weird_status": res1.get("status"),
                "input_keys": keys1,
                "broken_status": res2.get("status"),
                "broken_case_file": info2,
            },
        }
    )


def s11_utf16(checks: list[dict]) -> None:
    """Excel「Unicode 文本」导出的 UTF-16 CSV：有 BOM / 无 BOM 都要能洗干净。"""
    body = "sample_id,analyte,value_raw,unit_raw\nS-1,化学需氧量,12.5,mg/L\nS-2,化学需氧量,13.1,mg/L\n"
    variants = {
        "S11a_utf16le_bom": b"\xff\xfe" + body.encode("utf-16-le"),
        "S11b_utf16be_bom": b"\xfe\xff" + body.encode("utf-16-be"),
        "S11c_utf16le_nobom": body.encode("utf-16-le"),
    }
    observed: dict[str, object] = {}
    all_ok = True
    for name, payload in variants.items():
        d = RUNS / name
        if d.exists():
            shutil.rmtree(d)
        (d / "input").mkdir(parents=True)
        (d / "input" / "measurements.csv").write_bytes(payload)
        case_json(d / "input" / "case.json", name)
        _code, res = run_pipeline(d / "input", d / "out")
        n = (res.get("rows") or {}).get("output_rows", 0)
        ok = res.get("status") in {"ok", "partial"} and n == 2
        all_ok = all_ok and ok
        observed[name] = {"status": res.get("status"), "rows": n, "ok": ok}

    # 真二进制不能被这条放行规则顺带放过
    junk = RUNS / "S11d_binary_junk"
    if junk.exists():
        shutil.rmtree(junk)
    (junk / "input").mkdir(parents=True)
    (junk / "input" / "measurements.csv").write_bytes(bytes(range(256)) * 20)
    case_json(junk / "input" / "case.json", "S11d")
    _code, res_junk = run_pipeline(junk / "input", junk / "out")
    junk_ok = res_junk.get("status") == "failed"
    observed["S11d_binary_junk"] = {"status": res_junk.get("status"), "ok": junk_ok}

    checks.append(
        {
            "id": "S11",
            "name": "UTF-16 中文 CSV（含无 BOM）正常清洗，真二进制仍判 fail",
            "pass": bool(all_ok and junk_ok),
            "evidence": observed,
        }
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--json-out", default=None)
    parser.add_argument("--keep-runs", action="store_true", help="保留 shape_runs 产物便于人工看，默认跑完清掉不占文件位")
    args = parser.parse_args(argv)

    # 每次从零生成，避免旧产物混进判定
    if RUNS.exists():
        shutil.rmtree(RUNS)
    RUNS.mkdir(parents=True)

    checks: list[dict] = []
    s1_blocked(checks)
    s2_pdf(checks)
    s3_unit_across_tables(checks)
    s4_batch_key(checks)
    s5_report_reconcile(checks)
    s6_excel(checks)
    s7_outlier_actions(checks)
    s8_delimiter_guard(checks)
    s9_delimiter_recovery(checks)
    s10_case_tolerance(checks)
    s11_utf16(checks)

    hard = [c for c in checks if c["pass"] is not None]
    passed = sum(1 for c in hard if c["pass"])
    report = {"checks": checks, "passed": passed, "total": len(hard), "skipped": len(checks) - len(hard)}
    print(json.dumps(report, ensure_ascii=False, indent=2)[:4000])
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if not args.keep_runs and RUNS.exists():
        shutil.rmtree(RUNS, ignore_errors=True)
    return 0 if passed == len(hard) else 1


if __name__ == "__main__":
    sys.exit(main())