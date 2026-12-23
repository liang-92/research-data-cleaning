"""input_confidence 三点实跑（0.55 / 0.60 / 0.65）与单维参考信号。

验证三件事：
1) 三点加权参考值按公式复算命中（默认阈值 0.6）；
2) 无论参考值高低，核心必需列齐全且数值完整时保持 status=ok，不因词表覆盖低降级；
3) requires_review 非空时对外 status 必须是 partial；参考信号写入 reference_signals。

用法：python selftest/confidence_sweep.py [--json-out selftest/confidence_report.json]
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable
WORK = ROOT / "selftest" / "_confidence_runs"

# 表头命中 3/4 个必需列（缺 unit_raw）-> required_hit_rate = 0.75
# unit_parseable_rate 取中性 0.5；剩下只用一个旋钮：未收录指标占比。
# conf = 0.5*0.75 + 0.3*0.5 + 0.2*(1-unk) = 0.525 + 0.2*(1-unk)
TARGETS = [
    (0.55, 7, 8),
    (0.60, 5, 8),
    (0.65, 3, 8),
]
CONTRACT_FIELDS = [
    "case_id",
    "status",
    "outputs",
    "errors",
    "rows",
    "columns",
    "findings",
    "missing_level_counts",
    "uncertainties",
    "schema_declared",
    "extraction",
    "flags",
]


def build(dir_: Path, unknown_rows: int, total_rows: int, threshold: float | None) -> None:
    if dir_.exists():
        shutil.rmtree(dir_)
    (dir_ / "input").mkdir(parents=True)
    lines = ["sample_id,analyte,value_raw"]
    for i in range(1, total_rows + 1):
        analyte = "COD" if i <= total_rows - unknown_rows else f"UNKNOWNX{i}"
        lines.append(f"S-{i},{analyte},12.5")
    (dir_ / "input" / "measurements.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (dir_ / "input" / "case.json").write_text('{"case_id": "conf-sweep"}', encoding="utf-8")


def run(dir_: Path, threshold: float | None) -> dict:
    out = dir_ / "out"
    if out.exists():
        shutil.rmtree(out)
    cmd = [
        PY,
        str(ROOT / "scripts" / "clean_pipeline.py"),
        "--input-dir", str(dir_ / "input"),
        "--output-dir", str(out),
        "--rules", str(ROOT / "rules" / "rules.yaml"),
    ]
    if threshold is not None:
        cmd += ["--conservative-threshold", str(threshold)]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    res = json.loads((out / "result.json").read_text(encoding="utf-8"))
    cm = res.get("conservative_mode") or {}
    review = cm.get("requires_review") or []
    missing = [f for f in CONTRACT_FIELDS if f not in res]
    return {
        "status": res.get("status"),
        "rc": proc.returncode,
        "confidence": cm.get("input_confidence"),
        "threshold": cm.get("threshold"),
        "applied": cm.get("applied"),
        "requires_review_n": len(review),
        "requires_review_targets": [r.get("name") for r in review][:6],
        "contract_missing": missing,
        "field_count": len(res),
        "formula": cm.get("input_confidence_formula"),
        "triggered_by": cm.get("triggered_by") or [],
        "reference_signals": cm.get("reference_signals") or [],
    }


def build_floor(dir_: Path, mode: str, rows: int = 8) -> None:
    """两例单维塌陷：列全命中，但只有某一维没有证据。"""
    if dir_.exists():
        shutil.rmtree(dir_)
    (dir_ / "input").mkdir(parents=True)
    lines = ["sample_id,analyte,value_raw,unit_raw"]
    for i in range(1, rows + 1):
        if mode == "unit_dead":
            # 指标全认得（COD），单位全是字典里没有的串
            lines.append(f"S-{i},COD,12.5,ZZ{i}Q")
        else:
            # 单位全可解析（mg/L），指标名全陌生
            lines.append(f"S-{i},UNKNOWNY{i},12.5,mg/L")
    (dir_ / "input" / "measurements.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (dir_ / "input" / "case.json").write_text('{"case_id": "floor"}', encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json-out", default=None)
    args = ap.parse_args(argv)

    if WORK.exists():
        shutil.rmtree(WORK)
    WORK.mkdir(parents=True)

    rows: list[dict] = []
    checks: list[dict] = []
    for target, unknown, total in TARGETS:
        d = WORK / f"conf_{target:.2f}"
        build(d, unknown, total, None)
        r = run(d, None)
        conf = r["confidence"] or 0.0
        f = r.get("formula") or {}
        req = float(f.get("required_hit_rate") or 0.0)
        unit = float(f.get("unit_parseable_rate") if f.get("unit_parseable_rate") is not None else 1.0)
        unk = float(f.get("unknown_analyte_rate") or 0.0)
        # 新口径：input_confidence 仅作参考，核心必需列齐全时不因词表覆盖低而降级。
        floor_hit = req < 0.6 or unit < 0.5 or unk > 0.5
        reference_signal_expected = conf < (r["threshold"] or 0.6) or floor_hit
        refs = " ".join(r.get("reference_signals") or [])
        trigger_ok = (
            bool(r["applied"]) is False
            and r["status"] == "ok"
            and r["requires_review_n"] == 0
            and (not reference_signal_expected or bool(refs))
        )
        fields_ok = not r["contract_missing"]
        status_rule_ok = (r["requires_review_n"] == 0) or (r["status"] == "partial")
        rows.append(
            {
                "target": target,
                "actual_confidence": conf,
                "unknown_analyte_ratio": round(unknown / total, 3),
                **{k: v for k, v in r.items() if k not in {"formula"}},
            }
        )
        checks.append(
            {
                "target": target,
                "confidence_hit": abs(conf - target) < 0.005,
                "trigger_matches_design": trigger_ok,
                "contract_12_fields": fields_ok,
                "review_implies_partial": status_rule_ok,
                "status": r["status"],
                "applied": r["applied"],
            }
        )

    report = {
        "scenario": "input_confidence 三点实跑 + 两例单维塌陷",
        "threshold_default": 0.6,
        "formula": (rows[0].get("formula") if rows else None),
        "rows": rows,
        "checks": checks,
        "all_pass": all(
            c["confidence_hit"] and c["trigger_matches_design"] and c["contract_12_fields"] and c["review_implies_partial"]
            for c in checks
        ),
    }
    if args.json_out:
        (ROOT / args.json_out).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    for r, c in zip(rows, checks):
        print(
            f"target={c['target']:.2f} conf={r['actual_confidence']} applied={r['applied']} "
            f"status={r['status']} review={r['requires_review_n']} "
            f"| hit={c['confidence_hit']} trigger={c['trigger_matches_design']} "
            f"fields={c['contract_12_fields']} partial={c['review_implies_partial']}"
        )

    # 两例单维塌陷：加权参考值保留且写入 reference_signals，但核心列齐全、数值完整时保持可交付 ok。
    floor_rows: list[dict] = []
    for mode, expect_dim in (("unit_dead", "unit_parseable_rate"), ("analyte_dead", "unknown_analyte_rate")):
        d = WORK / f"floor_{mode}"
        build_floor(d, mode)
        r = run(d, None)
        refs = [t for t in r["reference_signals"] if t.startswith(expect_dim)]
        ok = bool(refs) and not bool(r["applied"]) and r["requires_review_n"] == 0 and r["status"] == "ok"
        floor_rows.append(
            {
                "mode": mode,
                "confidence": r["confidence"],
                "applied": r["applied"],
                "triggered_by": r["triggered_by"],
                "reference_signals": r["reference_signals"],
                "requires_review_n": r["requires_review_n"],
                "status": r["status"],
                "expect_dim": expect_dim,
                "ok": ok,
            }
        )
        print(
            f"floor={mode:12s} conf={r['confidence']} applied={r['applied']} "
            f"reference={r['reference_signals']} review={r['requires_review_n']} status={r['status']} ok={ok}"
        )

    report["floor_cases"] = floor_rows
    report["all_pass"] = bool(report["all_pass"]) and all(x["ok"] for x in floor_rows)
    if args.json_out:
        (ROOT / args.json_out).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("all_pass =", report["all_pass"])
    shutil.rmtree(WORK, ignore_errors=True)
    return 0 if report["all_pass"] else 1


if __name__ == "__main__":
    sys.exit(main())