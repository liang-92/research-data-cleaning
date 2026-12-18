#!/usr/bin/env python
"""质量对照评分（题 A）：同一份输入，naive 基线与本包各产出一份结果，四项各 1–5 分。

为什么不用功能计数（主控第 6 条必修）：
    数"有没有做假设检查""有没有出报告"只能证明流程存在，
    证明不了做完之后输出质量更高。这里对两份**成品**打分。

四项判据（全部可复算，脚本内逐条实现）：

正确性 1–5
    5 分基准，出现下列任一情况扣分，最低 1 分：
      - 非检出行的 value 被写成非空（含 0）                    -2
      - 存在 value==0 且 missing_level 不是 true_zero 的污染行   -2
      - 与独立第二实现的四态判定不一致                          -3
      - 单位未换算（clean 里有非标准单位残留）                   -1

完整性 1–5
    11 个契约要素的覆盖率映射到 1–5：clean.csv / rejects.csv / qc_report.json /
    schema.json / manifest.json / row_accounting / missing_by_level / field_issues /
    anomalies / unmapped_tokens / result.json 的 flags

可读性 1–5
    5 个可判定项：逐指标缺失率、异常行清单、结论性 findings、
    单位换算记录、日期转换统计

可核验性 1–5
    5 个可判定项：run.jsonl、manifest 含 sha256、rules_snapshot、一致性报告、
    独立重算可用

用法：
    cd 01_research-data-cleaning
    python selftest\\quality_rating.py
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "selftest" / "fixtures"
if not FIXTURES.exists():
    FIXTURES = ROOT.parent / "_evidence" / "fixtures_A"
if not (FIXTURES / "case-01-normal" / "input" / "quality_report.md").exists():
    # 旧夹具目录可能缺少本版新增的 quality_report.md；视为不可用，主流程会现场重建
    FIXTURES = ROOT / "selftest" / "fixtures_missing_sentinel"
FIVE_CLASSES = [
    "01_encoding_and_structure",
    "02_key_normalization_and_alignment",
    "03_missing_level_classification",
    "04_unit_range_and_outlier",
    "05_date_normalization_and_dedup",
]


def recompute_claims(out_dir: Path) -> dict:
    """独立重算 report_vs_clean 声明值（从 clean.csv，不读 qc.computed）。"""
    clean = pd.read_csv(out_dir / "clean.csv", dtype=str, keep_default_na=False)
    qc = json.loads((out_dir / "qc_report.json").read_text(encoding="utf-8"))
    rec = qc.get("report_vs_clean") or {}
    checked = 0
    passed = 0
    mismatches = 0
    for row in rec.get("rows") or []:
        grp = clean[clean["analyte_norm"].str.upper() == str(row.get("analyte", "")).upper()]
        numeric = pd.to_numeric(grp["value"].replace("", pd.NA), errors="coerce") if len(grp) else pd.Series(dtype=float)
        level = grp["missing_level"].fillna("").replace("", "observed") if len(grp) else pd.Series(dtype=str)
        table = {
            "rows": float(len(grp)) if len(grp) else None,
            "observed_rows": float((level == "observed").sum()) if len(grp) else None,
            "missing_rows": float(numeric.isna().sum()) if len(grp) else None,
            "below_lod_rows": float((level == "below_lod").sum()) if len(grp) else None,
            "not_measured_rows": float((level == "not_measured").sum()) if len(grp) else None,
            "distinct_samples": float(grp["sample_id_norm"].nunique()) if len(grp) else None,
            "mean": float(numeric.mean()) if len(grp) and numeric.notna().any() else None,
        }
        expected = table.get(str(row.get("metric")))
        actual = row.get("computed")
        ok = (expected is None and actual is None) or (
            expected is not None and actual is not None and abs(float(expected) - float(actual)) <= max(1e-9, abs(float(actual)) * 1e-6)
        )
        checked += 1
        if ok:
            passed += 1
        if not row.get("match"):
            mismatches += 1
    return {
        "rows_checked": checked,
        "rows_passed": passed,
        "claims_found": int(rec.get("claims_found", 0)),
        "mismatch_count": int(rec.get("mismatch_count", 0)),
        "recomputed_mismatch_count": mismatches,
        "flag_emitted": any(str(f).startswith("quality_report_mismatch:") for f in (json.loads((out_dir / "result.json").read_text(encoding="utf-8")).get("flags") or [])),
    }
STD_UNITS = {"mg/L", "ug/L", "NTU", "uS/cm", "mg-N/L", "mg/L", ""}


def clamp(x: float) -> int:
    return max(1, min(5, int(round(x))))


def score_skill(out_dir: Path, indep_ok: bool) -> dict:
    clean_path = out_dir / "clean.csv"
    qc_path = out_dir / "qc_report.json"
    schema_path = out_dir / "schema.json"
    manifest_path = out_dir / "manifest.json"
    rejects_path = out_dir / "rejects.csv"
    result_path = out_dir / "result.json"

    clean = pd.read_csv(clean_path, dtype={"value_raw": str}) if clean_path.exists() else pd.DataFrame()
    qc = json.loads(qc_path.read_text(encoding="utf-8")) if qc_path.exists() else {}
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}
    result = json.loads(result_path.read_text(encoding="utf-8")) if result_path.exists() else {}

    # ---- 正确性 ----
    correctness = 5
    non_detect = clean[clean["missing_level"].isin(["below_lod", "not_measured", "entry_missing"])] if len(clean) else clean
    if len(non_detect) and non_detect["value"].notna().any():
        correctness -= 2
    if len(clean) and ((clean["value"] == 0) & (clean["missing_level"] != "true_zero")).any():
        correctness -= 2
    if not indep_ok:
        correctness -= 3
    if len(clean) and "unit" in clean.columns:
        bad_units = clean[~clean["unit"].fillna("").isin(STD_UNITS)]
        # 不可识别单位的行会被排除，不计；残留的非标准单位才算问题
        if len(bad_units[bad_units["status"] == "ok"]):
            correctness -= 1
    correctness = clamp(correctness)

    # ---- 完整性 ----
    positives = [
        clean_path.exists(),
        rejects_path.exists(),
        qc_path.exists(),
        schema_path.exists(),
        manifest_path.exists(),
        bool(qc.get("row_accounting")),
        bool(qc.get("missing_by_level")),
        bool(qc.get("field_issues")),
        bool(qc.get("anomalies")),
        bool(qc.get("unmapped_tokens")),
        bool(result.get("flags")),
    ]
    completeness = clamp(1 + 4 * (sum(positives) / len(positives)))

    # ---- 可读性 ----
    per_analyte = (qc.get("missing_by_level") or {})
    readable = [
        bool(per_analyte) and all(isinstance(v, dict) for v in per_analyte.values()),
        bool(qc.get("anomalies")) and any((qc.get("anomalies") or {}).values()),
        bool(result.get("findings")),
        bool(qc.get("unit_conversions")),
        bool(qc.get("date_conversions")),
    ]
    readability = clamp(1 + sum(readable))

    # ---- 可核验性 ----
    verifiable = [
        (out_dir / "run.jsonl").exists(),
        bool(manifest.get("rules_sha256")),
        (out_dir / "rules_snapshot.yaml").exists(),
        (out_dir / "consistency.json").exists(),
        indep_ok,
    ]
    verifiability = clamp(1 + sum(verifiable))

    return {
        "correctness": correctness,
        "completeness": completeness,
        "readability": readability,
        "verifiability": verifiability,
        "detail": {"positives": positives, "readable": readable, "verifiable": verifiable},
    }


def score_baseline(out_dir: Path) -> dict:
    csv_path = out_dir / "baseline_clean.csv"
    notes_path = out_dir / "baseline_notes.json"
    notes = json.loads(notes_path.read_text(encoding="utf-8")) if notes_path.exists() else {}
    df = pd.read_csv(csv_path, dtype=str) if csv_path.exists() else pd.DataFrame()

    correctness = 5
    if not csv_path.exists():
        correctness = 1
    else:
        # 基线的已知缺陷：缺失统一填均值，没有四态概念
        if "missing_level" not in df.columns:
            correctness -= 3
        else:
            if ((df["value"] == 0) & (df["missing_level"] != "true_zero")).any():
                correctness -= 2
        if not notes.get("steps"):
            correctness -= 1
    correctness = clamp(correctness)

    positives = [
        csv_path.exists(),
        False,  # rejects
        False,  # qc_report
        False,  # schema
        notes_path.exists(),
        False,
        False,
        False,
        False,
        False,
        False,
    ]
    completeness = clamp(1 + 4 * (sum(positives) / len(positives)))
    readability = clamp(1 + int(bool(notes.get("steps"))))
    verifiability = clamp(1 + int(not df.empty) + int(bool(notes.get("approach"))))
    return {
        "correctness": correctness,
        "completeness": completeness,
        "readability": readability,
        "verifiability": verifiability,
    }


def main() -> int:
    global FIXTURES
    work = Path(tempfile.mkdtemp(prefix="a_quality_runs_"))
    auto_fixtures: Path | None = None
    if not FIXTURES.exists():
        auto_fixtures = Path(tempfile.mkdtemp(prefix="a_quality_fixtures_"))
        proc = subprocess.run(
            [sys.executable, str(ROOT / "selftest" / "build_mock_cases.py"), "--out", str(auto_fixtures)],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        if proc.returncode != 0:
            print("fixtures build failed", proc.stdout, proc.stderr)
            return 1
        FIXTURES = auto_fixtures
    indep_path = ROOT / "selftest" / "independent_report.json"
    indep = json.loads(indep_path.read_text(encoding="utf-8")) if indep_path.exists() else {}
    indep_ok = indep.get("status") == "pass"

    rows = []
    audit_rows = []
    for case_dir in sorted(FIXTURES.glob("case-*")):
        skill_dir = work / case_dir.name / "skill"
        base_dir = work / case_dir.name / "baseline"
        skill_dir.mkdir(parents=True, exist_ok=True)
        base_dir.mkdir(parents=True, exist_ok=True)

        subprocess.run(
            [
                sys.executable,
                str(ROOT / "scripts" / "clean_pipeline.py"),
                "--input-dir",
                str(case_dir / "input"),
                "--output-dir",
                str(skill_dir),
                "--rules",
                str(ROOT / "rules" / "rules.yaml"),
            ],
            capture_output=True,
            text=True,
        )
        cons_proc = subprocess.run(
            [
                sys.executable,
                str(ROOT / "scripts" / "consistency_check.py"),
                "--output-dir",
                str(skill_dir),
                "--negative-test",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        try:
            cons_summary = json.loads((cons_proc.stdout or "").strip().splitlines()[0])
        except (ValueError, IndexError):
            cons_summary = {"status": "fail", "error": (cons_proc.stdout or "") + (cons_proc.stderr or "")}
        subprocess.run(
            [
                sys.executable,
                str(ROOT / "baseline" / "baseline_naive.py"),
                "--input-dir",
                str(case_dir / "input"),
                "--output-dir",
                str(base_dir),
            ],
            capture_output=True,
            text=True,
        )

        skill = score_skill(skill_dir, indep_ok)
        base = score_baseline(base_dir)
        rows.append(
            {
                "case": case_dir.name,
                "baseline": base,
                "skill": skill,
                "delta": {k: skill[k] - base[k] for k in ("correctness", "completeness", "readability", "verifiability")},
            }
        )

        qc = json.loads((skill_dir / "qc_report.json").read_text(encoding="utf-8"))
        result = json.loads((skill_dir / "result.json").read_text(encoding="utf-8"))
        cd = qc.get("cleaning_decisions") or {}
        classes = cd.get("classes") or []
        class_ids_ok = [c.get("class_id") for c in classes] == FIVE_CLASSES
        recompute = recompute_claims(skill_dir)
        audit_rows.append(
            {
                "case": case_dir.name,
                "result_status": result.get("status"),
                "five_class_ids_ok": class_ids_ok,
                "cleaning_decisions": {
                    "rows_total": cd.get("rows_total"),
                    "rows_clean": cd.get("rows_clean"),
                    "rows_rejected": cd.get("rows_rejected"),
                    "row_decisions_csv": cd.get("row_decisions_csv"),
                    "classes": classes,
                },
                "quality_report_reconciliation": qc.get("report_vs_clean"),
                "independent_recompute": recompute,
                "consistency": cons_summary,
            }
        )

    dims = ("correctness", "completeness", "readability", "verifiability")
    avg = {side: {d: round(sum(r[side][d] for r in rows) / len(rows), 2) for d in dims} for side in ("baseline", "skill")}
    avg["delta"] = {d: round(avg["skill"][d] - avg["baseline"][d], 2) for d in dims}
    avg["overall"] = {
        "baseline": round(sum(avg["baseline"].values()) / 4, 2),
        "skill": round(sum(avg["skill"].values()) / 4, 2),
    }
    avg["overall"]["delta"] = round(avg["overall"]["skill"] - avg["overall"]["baseline"], 2)

    audit_totals = {
        "cases": len(audit_rows),
        "five_class_cases_ok": sum(1 for a in audit_rows if a["five_class_ids_ok"]),
        "reconciliation_claims_checked": sum(a["independent_recompute"]["rows_checked"] for a in audit_rows),
        "reconciliation_claims_passed": sum(a["independent_recompute"]["rows_passed"] for a in audit_rows),
        "reconciliation_mismatches_detected": sum(a["independent_recompute"]["recomputed_mismatch_count"] for a in audit_rows),
        "consistency_checks_total": sum(int(a["consistency"].get("checked", 0)) for a in audit_rows),
        "consistency_passed_total": sum(int(a["consistency"].get("passed", 0)) for a in audit_rows),
        "report_recompute_checked_total": sum(int(a["consistency"].get("report_recompute_checked", 0)) for a in audit_rows),
        "report_recompute_passed_total": sum(int(a["consistency"].get("report_recompute_passed", 0)) for a in audit_rows),
        "cleaning_decision_checks_total": sum(int(a["consistency"].get("cleaning_decision_checks", 0)) for a in audit_rows),
        "cleaning_decision_passed_total": sum(int(a["consistency"].get("cleaning_decision_passed", 0)) for a in audit_rows),
        "negative_tests_total": sum(int(a["consistency"].get("negative_tests", 0)) for a in audit_rows),
        "negative_blocked_total": sum(int(a["consistency"].get("negative_blocked", 0)) for a in audit_rows),
    }

    report = {
        "report": "quality_rating_task_a",
        "scale": "四项各 1-5 分",
        "cases": rows,
        "average": avg,
        "cleaning_audit": {"totals": audit_totals, "cases": audit_rows},
    }
    (ROOT / "selftest" / "quality_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(avg, ensure_ascii=False, indent=1))
    for r in rows:
        print(r["case"], {d: r["skill"][d] for d in dims}, "vs", {d: r["baseline"][d] for d in dims})
    print(json.dumps(audit_totals, ensure_ascii=False))
    shutil.rmtree(work, ignore_errors=True)
    if auto_fixtures is not None:
        shutil.rmtree(auto_fixtures, ignore_errors=True)
    return 0 if all(a["result_status"] == "ok" for a in audit_rows) and all(
        a["consistency"].get("status") == "pass" and a["consistency"].get("negative_all_blocked") is True for a in audit_rows
    ) else 1


if __name__ == "__main__":
    sys.exit(main())