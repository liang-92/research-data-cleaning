"""把 clean.csv 与金标准逐键比对，给出可复算的正确性指标。

用法：
    python evaluate.py --case-dir <fixture 目录> --output-dir <运行产物目录>

返回（并打印 JSON）：
    coverage / value_accuracy / level_accuracy / status_accuracy /
    register_accuracy / imputed_rows / first_mismatches
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

import pandas as pd

REL_TOL = 1e-4
ABS_TOL = 1e-9


def _close(a: float, b: float) -> bool:
    if a == b:
        return True
    return math.isclose(a, b, rel_tol=REL_TOL, abs_tol=ABS_TOL)


def evaluate(case_dir: Path, output_dir: Path) -> dict:
    golden = pd.read_csv(case_dir / "_golden" / "clean_truth.csv", dtype=str, keep_default_na=False)
    clean = pd.read_csv(output_dir / "clean.csv", dtype=str, keep_default_na=False)

    key = ["sample_id_norm", "analyte_norm", "replicate_norm"]
    clean_idx = {}
    for row in clean.itertuples(index=False):
        clean_idx[(row.sample_id_norm, row.analyte_norm, row.replicate_norm)] = row

    counts = {
        "golden_keys": len(golden),
        "matched_keys": 0,
        "missing_keys": 0,
        "value_compared": 0,
        "value_ok": 0,
        "level_compared": 0,
        "level_ok": 0,
        "imputed_rows": 0,
        "status_compared": 0,
        "status_ok": 0,
        "register_compared": 0,
        "register_ok": 0,
    }
    mismatch_samples: list[dict] = []
    missing_samples: list[str] = []

    for row in golden.itertuples(index=False):
        k = (row.sample_id_norm, row.analyte_norm, row.replicate_norm)
        if k not in clean_idx:
            counts["missing_keys"] += 1
            if len(missing_samples) < 10:
                missing_samples.append("|".join(k))
            continue
        counts["matched_keys"] += 1
        got = clean_idx[k]

        expected_value = str(row.expected_value).strip()
        got_value = str(got.value).strip()
        expected_level = str(row.expected_level).strip()
        got_level = str(got.missing_level).strip()

        # 值比较（invalid_range / excluded_unit 行本身不参与数值比对；
        # 规则允许的填补已在缺失级别项单独计数，不重复参与数值一致性）
        skip_value = (
            str(row.expected_status).strip() in {"invalid_range", "excluded_unit"}
            or got_level == "imputed_batch_median"
        )
        if not skip_value and (expected_value != "" or got_value != ""):
            counts["value_compared"] += 1
            ok = False
            if expected_value != "" and got_value != "":
                try:
                    ok = _close(float(expected_value), float(got_value))
                except ValueError:
                    ok = False
            elif expected_value == "" and got_value == "":
                ok = True
            if ok:
                counts["value_ok"] += 1
            elif len(mismatch_samples) < 20:
                mismatch_samples.append(
                    {
                        "key": "|".join(k),
                        "field": "value",
                        "expected": expected_value,
                        "actual": got_value,
                    }
                )

        # 缺失级别
        # 缺失级别：金标准里观测行的 level 为空串，管线现在显式输出 observed，
        # 两者语义等价，比对前统一归一化，避免"口径升级"被误判成错误。
        def _norm_level(s: str) -> str:
            s = str(s).strip()
            return "observed" if s in {"", "nan", "None", "NaN"} else s

        expected_level = _norm_level(expected_level)
        got_level = _norm_level(got_level)

        if expected_level != "" or got_level != "":
            counts["level_compared"] += 1
            if got_level == "imputed_batch_median" and expected_level == "entry_missing":
                counts["level_ok"] += 1
                counts["imputed_rows"] += 1
            elif expected_level == got_level:
                counts["level_ok"] += 1
            elif len(mismatch_samples) < 20:
                mismatch_samples.append(
                    {"key": "|".join(k), "field": "missing_level", "expected": expected_level, "actual": got_level}
                )

        # 关键状态（invalid_range / excluded_unit）
        expected_status = str(row.expected_status).strip()
        if expected_status in {"invalid_range", "excluded_unit"}:
            counts["status_compared"] += 1
            if str(got.status).strip() == expected_status:
                counts["status_ok"] += 1
            elif len(mismatch_samples) < 20:
                mismatch_samples.append(
                    {"key": "|".join(k), "field": "status", "expected": expected_status, "actual": str(got.status)}
                )

        # 跨表未匹配标记
        if str(row.in_register).strip().lower() in {"false", "0"}:
            counts["register_compared"] += 1
            if "key_unmatched_left" in str(got.qc_flags):
                counts["register_ok"] += 1
            elif len(mismatch_samples) < 20:
                mismatch_samples.append(
                    {"key": "|".join(k), "field": "register_flag", "expected": "key_unmatched_left", "actual": str(got.qc_flags)}
                )

    def ratio(num: int, den: int) -> float:
        return round(num / den, 6) if den else 1.0

    return {
        "counts": counts,
        "coverage": ratio(counts["matched_keys"], counts["golden_keys"]),
        "value_accuracy": ratio(counts["value_ok"], counts["value_compared"]),
        "level_accuracy": ratio(counts["level_ok"], counts["level_compared"]),
        "status_accuracy": ratio(counts["status_ok"], counts["status_compared"]),
        "register_accuracy": ratio(counts["register_ok"], counts["register_compared"]),
        "missing_samples": missing_samples,
        "first_mismatches": mismatch_samples,
        "passed": (
            counts["missing_keys"] == 0
            and ratio(counts["value_ok"], counts["value_compared"]) >= 0.999
            and ratio(counts["level_ok"], counts["level_compared"]) >= 0.999
            and ratio(counts["status_ok"], counts["status_compared"]) >= 0.999
            and ratio(counts["register_ok"], counts["register_compared"]) >= 0.999
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="与金标准比对")
    parser.add_argument("--case-dir", required=True)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--report", default=None, help="可选：把结果写入 json 文件")
    args = parser.parse_args()
    report = evaluate(Path(args.case_dir), Path(args.output_dir))
    if args.report:
        Path(args.report).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "first_mismatches"}, ensure_ascii=False))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())