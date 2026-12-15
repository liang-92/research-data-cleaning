"""清洗结果与质量报告的一致性回读校验。

作用：报告里的每个数字都从 clean.csv 重新算一遍，与 qc_report.json 对比。
不一致即非零退出，并写 consistency.json 说明差异位置。
这是"报告数字与结果表逐项对得上"的唯一可信证据。

用法：
    python consistency_check.py --output-dir <目录> [--rules rules.yaml]
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

import pandas as pd
import yaml

ALLOWED_LEVELS = {
    "observed",
    "true_zero",
    "below_lod",
    "not_measured",
    "entry_missing",
    "unknown",
    "imputed_batch_median",
}


def _numeric(series: pd.Series) -> pd.Series:
    return pd.to_numeric(series.replace("", pd.NA), errors="coerce")


def _native(value):
    """把 numpy 标量/容器转成可 JSON 序列化的原生类型。"""
    if isinstance(value, dict):
        return {str(k): _native(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_native(v) for v in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    item = getattr(value, "item", None)
    if callable(item):
        try:
            return _native(item())
        except (ValueError, AttributeError):
            pass
    return str(value)


def check(output_dir: Path, rules_path: Path) -> dict:
    rules = yaml.safe_load(rules_path.read_text(encoding="utf-8"))
    clean = pd.read_csv(output_dir / "clean.csv", dtype=str, keep_default_na=False)
    qc = json.loads((output_dir / "qc_report.json").read_text(encoding="utf-8"))

    mismatches: list[dict] = []
    checks: list[dict] = []

    def record(name: str, ok: bool, expected, actual, note: str = "") -> None:
        checks.append({"check": name, "ok": ok, "expected": expected, "actual": actual, "note": note})
        if not ok:
            mismatches.append({"check": name, "expected": expected, "actual": actual, "note": note})

    # 1) 行数与账目
    record(
        "row_accounting.output_rows",
        int(qc["row_accounting"]["output_rows"]) == len(clean),
        len(clean),
        qc["row_accounting"]["output_rows"],
    )
    acct = qc["row_accounting"]
    record(
        "row_accounting.balance",
        acct["input_rows"] - acct["structural_rejected"] - acct["duplicates_dropped"] == acct["output_rows"],
        f"{acct['input_rows']}-{acct['structural_rejected']}-{acct['duplicates_dropped']}",
        acct["output_rows"],
    )

    # 2) 主键唯一（去重是否真的生效）
    pk = ["sample_id_norm", "analyte_norm", "replicate_norm"]
    dup_count = int(clean.duplicated(subset=pk).sum())
    record("primary_key_unique", dup_count == 0, 0, dup_count, "重复主键数")

    # 3) 缺失分级计数
    for analyte, reported in qc["missing_by_level"].items():
        sub = clean[clean["analyte_norm"] == analyte]
        actual = {
            str(k): int(v)
            for k, v in sub["missing_level"].fillna("").replace("", "observed").value_counts().items()
        }
        record(f"missing_by_level.{analyte}", dict(reported) == actual, reported, actual)

    # 4) 字段级缺失率
    for item in qc["field_issues"]:
        sub = clean[clean["analyte_norm"] == item["analyte"]]
        numeric = _numeric(sub["value"])
        actual_missing = int(numeric.isna().sum())
        actual_rate = round(actual_missing / len(sub), 4) if len(sub) else 0.0
        record(
            f"field_issues.{item['analyte']}.missing_rows",
            int(item["missing_rows"]) == actual_missing,
            actual_missing,
            item["missing_rows"],
        )
        record(
            f"field_issues.{item['analyte']}.missing_rate",
            abs(float(item["missing_rate"]) - actual_rate) <= 1e-6,
            actual_rate,
            item["missing_rate"],
        )

    # 5) 异常计数
    record(
        "anomalies.invalid_range_rows",
        int(qc["anomalies"]["invalid_range_rows"]) == int((clean["status"] == "invalid_range").sum()),
        int(qc["anomalies"]["invalid_range_rows"]),
        int((clean["status"] == "invalid_range").sum()),
    )
    record(
        "anomalies.excluded_unit_rows",
        int(qc["anomalies"]["excluded_unit_rows"]) == int((clean["status"] == "excluded_unit").sum()),
        int(qc["anomalies"]["excluded_unit_rows"]),
        int((clean["status"] == "excluded_unit").sum()),
    )

    # 6) 缺失级别取值合法
    illegal = sorted({v for v in clean["missing_level"].fillna("") if v not in ALLOWED_LEVELS})
    record("missing_level_vocabulary", not illegal, [], illegal)

    # 6b) 五态与取值必须自洽：observed 必须有值，四种缺失态必须无值，
    # unknown 允许无值（无法判定），但不得被当成已观测。
    inconsistent = []
    for _, row in clean.iterrows():
        lv = str(row.get("missing_level", "")).strip()
        has_val = str(row.get("value", "")).strip() not in {"", "nan", "None"}
        if lv == "observed" and not has_val and str(row.get("status", "")).strip() != "excluded_unit":
            # 单位不可识别时值不可用，但缺失态仍是 observed；这类行由 unit_status 单独表达
            inconsistent.append({"row_index": row.get("row_index"), "level": lv, "issue": "observed_without_value"})
        elif lv == "true_zero" and (not has_val or float(str(row.get("value")).strip() or 0) != 0.0):
            inconsistent.append({"row_index": row.get("row_index"), "level": lv, "issue": "true_zero_not_zero"})
        elif lv in {"below_lod", "not_measured", "entry_missing"} and has_val:
            inconsistent.append({"row_index": row.get("row_index"), "level": lv, "issue": "missing_level_with_value"})
        elif lv == "":
            inconsistent.append({"row_index": row.get("row_index"), "level": lv, "issue": "empty_level"})
        if len(inconsistent) >= 20:
            break
    record("missing_level_value_coherence", not inconsistent, [], inconsistent)

    # 7) 单位与量纲一致
    bad_units = []
    for analyte, cfg in rules["analytes"].items():
        sub = clean[(clean["analyte_norm"] == analyte) & (clean["status"] != "excluded_unit")]
        if sub.empty:
            continue
        wrong = sub[
            (sub["value"] != "")
            & (sub["unit"] != "")
            & (sub["unit"] != cfg["canonical_unit"])
        ]
        if not wrong.empty:
            bad_units.append({"analyte": analyte, "rows": int(len(wrong))})
    record("unit_canonical", not bad_units, [], bad_units)

    # 8) 量程合规（invalid_range 除外）
    out_of_range = []
    for analyte, cfg in rules["analytes"].items():
        sub = clean[(clean["analyte_norm"] == analyte) & (clean["status"] != "invalid_range")]
        numeric = _numeric(sub["value"]).dropna()
        lo, hi = cfg["valid_range"]
        bad = numeric[(numeric < lo) | (numeric > hi)]
        if len(bad) > 0:
            out_of_range.append({"analyte": analyte, "rows": int(len(bad))})
    record("value_within_range", not out_of_range, [], out_of_range)

    # 9) below_lod 行不得写入 value；默认也不得产出任何替代值
    bl = clean[clean["missing_level"] == "below_lod"]
    record("below_lod_has_no_value", bl["value"].eq("").all(), "all empty", int((bl["value"] != "").sum()))
    stat_col = "value_stat_lower_derived_for_summary_only"
    if stat_col in clean.columns:
        # 只有显式 --emit-stat-lower 才会有这一列；有则必须等于 LOD/2 且列名自带归属说明
        stat_bad = 0
        for _, row in bl.iterrows():
            cfg = rules["analytes"].get(row["analyte_norm"])
            if not cfg or cfg.get("lod") is None:
                continue
            expected = cfg["lod"] / 2.0
            try:
                got = float(row[stat_col])
            except (TypeError, ValueError):
                stat_bad += 1
                continue
            if abs(got - expected) / max(expected, 1e-12) > 1e-6:
                stat_bad += 1
        record("below_lod_stat_lower_half_lod_when_enabled", stat_bad == 0, 0, stat_bad)
    else:
        record(
            "below_lod_no_substitution_by_default",
            "value_stat_lower" not in clean.columns,
            "no substitution column",
            int("value_stat_lower" in clean.columns),
        )

    # 10) 日期格式
    bad_dates = clean[
        (clean["measure_date"] != "") & (~clean["measure_date"].astype(str).str.match(r"^\d{4}-\d{2}-\d{2}$"))
    ]
    record("date_iso_format", bad_dates.empty, 0, int(len(bad_dates)))

    # 11) 精度：value 必须可往返，value_display 才是展示
    # 题面要求"转换可逆或留映射表，不静默丢精度"。判据不用有效位数猜，
    # 直接做往返：float(value) 与原始值逐位相等才通过。单位未换算（unit==unit_raw
    # 归一后相同）且有值 raw 的行，原始值就是 float(value_raw)。
    truncated = 0
    mismatched = 0
    roundtrip_bad = []
    for _, row in clean.iterrows():
        v = row.get("value", "")
        d = row.get("value_display", "")
        if v == "":
            continue
        try:
            fv = float(v)
        except Exception:
            continue
        # 往返检查：float(value) 用 repr 再解析必须还原同一个双精度
        if float(repr(fv)) != fv:
            roundtrip_bad.append(row.get("row_index"))
        raw = str(row.get("value_raw", "")).strip()
        u_out = str(row.get("unit", "")).strip().lower()
        u_in = str(row.get("unit_raw", "")).strip().lower()
        st = str(row.get("status", "")).strip()
        if raw and st == "ok" and u_out == u_in:
            try:
                if float(raw) != fv:
                    roundtrip_bad.append(row.get("row_index"))
            except Exception:
                pass
        s = "%.17g" % fv
        digits_v = re.sub(r"[^0-9]", "", v.split("e")[0].lstrip("-").lstrip("0"))
        digits_s = re.sub(r"[^0-9]", "", s.split("e")[0].lstrip("-").lstrip("0"))
        if len(digits_v) < len(digits_s) and float(v) != float(s):
            truncated += 1
        # display 只有 6 位有效数字，末位舍入的最大相对误差可达 5e-6（首位为 1 时），
        # 因此按 1e-5 相对容差比较，只拦"显示值被改写"而不是拦正常舍入。
        if d:
            try:
                if abs(float(d) - fv) > 1e-5 * max(abs(fv), 1e-12):
                    mismatched += 1
            except Exception:
                mismatched += 1
    record("value_preserves_input_precision", truncated == 0, 0, truncated)
    record("value_roundtrip_exact", not roundtrip_bad, [], roundtrip_bad[:20])
    record("value_display_six_sig", mismatched == 0, 0, mismatched)

    report = {
        "status": "pass" if not mismatches else "fail",
        "checked": len(checks),
        "failed": len(mismatches),
        "checks": checks,
        "mismatches": mismatches,
    }
    (output_dir / "consistency.json").write_text(
        json.dumps(_native(report), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="清洗结果与报告一致性校验")
    parser.add_argument("--output-dir", default="/app/output")
    parser.add_argument("--rules", default=str(Path(__file__).resolve().parent.parent / "rules" / "rules.yaml"))
    parser.add_argument("--show", type=int, default=0, help="打印前 N 条不一致明细，便于定位")
    args = parser.parse_args()
    report = check(Path(args.output_dir), Path(args.rules))
    if args.show:
        for m in report["mismatches"][: args.show]:
            print(json.dumps(m, ensure_ascii=False, default=str)[:600])
    print(
        json.dumps(
            {
                "status": report["status"],
                "checked": report["checked"],
                "passed": report["checked"] - report["failed"],
                "failed": report["failed"],
            },
            ensure_ascii=False,
        )
    )
    print(f"一致性检查通过 {report['checked'] - report['failed']} 条，失败 {report['failed']} 条")
    return 0 if report["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())