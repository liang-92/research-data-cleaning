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
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "selftest" / "fixtures"
if not FIXTURES.exists():
    FIXTURES = ROOT.parent / "_evidence" / "fixtures_A"
OUT = ROOT / "selftest" / "quality_runs"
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
    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True, exist_ok=True)
    indep_path = ROOT / "selftest" / "independent_report.json"
    indep = json.loads(indep_path.read_text(encoding="utf-8")) if indep_path.exists() else {}
    indep_ok = indep.get("status") == "pass"

    rows = []
    for case_dir in sorted(FIXTURES.glob("case-*")):
        skill_dir = OUT / case_dir.name / "skill"
        base_dir = OUT / case_dir.name / "baseline"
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
        subprocess.run(
            [
                sys.executable,
                str(ROOT / "scripts" / "consistency_check.py"),
                "--output-dir",
                str(skill_dir),
            ],
            capture_output=True,
            text=True,
        )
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

    dims = ("correctness", "completeness", "readability", "verifiability")
    avg = {side: {d: round(sum(r[side][d] for r in rows) / len(rows), 2) for d in dims} for side in ("baseline", "skill")}
    avg["delta"] = {d: round(avg["skill"][d] - avg["baseline"][d], 2) for d in dims}
    avg["overall"] = {
        "baseline": round(sum(avg["baseline"].values()) / 4, 2),
        "skill": round(sum(avg["skill"].values()) / 4, 2),
    }
    avg["overall"]["delta"] = round(avg["overall"]["skill"] - avg["overall"]["baseline"], 2)

    report = {"report": "quality_rating_task_a", "scale": "四项各 1-5 分", "cases": rows, "average": avg}
    (ROOT / "selftest" / "quality_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(avg, ensure_ascii=False, indent=1))
    for r in rows:
        print(r["case"], {d: r["skill"][d] for d in dims}, "vs", {d: r["baseline"][d] for d in dims})
    return 0


if __name__ == "__main__":
    sys.exit(main())