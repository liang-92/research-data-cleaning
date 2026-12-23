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
import shutil
import tempfile
from pathlib import Path

import pandas as pd
import yaml

ALLOWED_LEVELS = {
    "observed",
    "true_zero",
    "below_lod",
    "not_measured",
    "entry_missing",
    "invalid_range",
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
    # 约定要求"转换可逆或留映射表，不静默丢精度"。判据不用有效位数猜，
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

    # 12) result.json / rejects.csv / manifest 与结果表账目互相对得上
    result_path = output_dir / "result.json"
    result = json.loads(result_path.read_text(encoding="utf-8")) if result_path.exists() else {}
    rejects_path = output_dir / "rejects.csv"
    rejects = pd.read_csv(rejects_path, dtype=str, keep_default_na=False) if rejects_path.exists() else pd.DataFrame()
    manifest_path = output_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}
    is_empty = bool(qc.get("empty_input"))
    record("result.status_expected", result.get("status") == ("partial" if is_empty else "ok"),
           "partial" if is_empty else "ok", result.get("status"))
    record("result.rows_equal_qc_accounting", result.get("rows") == qc.get("row_accounting"),
           qc.get("row_accounting"), result.get("rows"))
    record("rejects.count_matches_dropped",
           len(rejects) == int(qc["row_accounting"]["dropped_rows"]),
           int(qc["row_accounting"]["dropped_rows"]), len(rejects))
    if len(rejects) and "reject_reason" in rejects.columns:
        rej_struct = int((rejects["reject_reason"] == "structural_note_row").sum() + (rejects["reject_reason"] == "empty_row").sum())
        rej_dup = int((rejects["reject_reason"] == "duplicate_secondary").sum())
        record("rejects.structural_count", rej_struct == int(qc["row_accounting"]["structural_rejected"]),
               int(qc["row_accounting"]["structural_rejected"]), rej_struct)
        record("rejects.duplicate_count", rej_dup == int(qc["row_accounting"]["duplicates_dropped"]),
               int(qc["row_accounting"]["duplicates_dropped"]), rej_dup)
    else:
        record("rejects.structural_count", int(qc["row_accounting"]["structural_rejected"]) == 0,
               int(qc["row_accounting"]["structural_rejected"]), 0)
        record("rejects.duplicate_count", int(qc["row_accounting"]["duplicates_dropped"]) == 0,
               int(qc["row_accounting"]["duplicates_dropped"]), 0)
    outputs = result.get("outputs") or {}
    missing_out = [name for name in outputs.values() if not (output_dir / name).exists()]
    record("result.outputs_all_exist", not missing_out, [], missing_out)
    record("manifest.outputs_match_result", manifest.get("outputs") == outputs, outputs, manifest.get("outputs"))

    # 13) 质量报告声明值独立重算对账（不引用 qc 里的 computed，自己从 clean.csv 重算）
    rec = qc.get("report_vs_clean") or {}
    rec_rows = rec.get("rows") or []
    claim_checks_before = len(checks)
    recomputed_mismatch = 0

    def recompute_metric(analyte: str, metric: str):
        grp = clean[clean["analyte_norm"].astype(str).str.upper() == str(analyte).upper()]
        if grp.empty:
            return None
        numeric = _numeric(grp["value"])
        level = grp["missing_level"].fillna("").replace("", "observed")
        table = {
            "rows": float(len(grp)),
            "observed_rows": float((level == "observed").sum()),
            "missing_rows": float(numeric.isna().sum()),
            "below_lod_rows": float((level == "below_lod").sum()),
            "not_measured_rows": float((level == "not_measured").sum()),
            "distinct_samples": float(grp["sample_id_norm"].nunique()),
            "mean": float(numeric.mean()) if numeric.notna().any() else None,
        }
        return table.get(metric)

    def same_number(a, b) -> bool:
        if a is None and b is None:
            return True
        if a is None or b is None:
            return False
        return abs(float(a) - float(b)) <= max(1e-9, abs(float(a)) * 1e-6)

    for idx, row in enumerate(rec_rows):
        expected = recompute_metric(row.get("analyte"), row.get("metric"))
        actual = row.get("computed")
        record(
            f"report_vs_clean.{idx}.{row.get('analyte')}.{row.get('metric')}.recomputed",
            same_number(expected, actual),
            expected,
            actual,
        )
        stated = row.get("stated")
        expected_match = False
        if expected is not None and stated is not None:
            try:
                expected_match = abs(float(expected) - float(stated)) <= max(1e-9, abs(float(stated)) * 1e-6)
            except (TypeError, ValueError):
                expected_match = False
        record(
            f"report_vs_clean.{idx}.{row.get('analyte')}.{row.get('metric')}.match_flag",
            bool(row.get("match")) == expected_match,
            expected_match,
            row.get("match"),
        )
        if not expected_match:
            recomputed_mismatch += 1
    record("report_vs_clean.checked_count", int(rec.get("checked", 0)) == len(rec_rows), len(rec_rows), rec.get("checked"))
    record("report_vs_clean.claims_found", int(rec.get("claims_found", 0)) >= len(rec_rows), len(rec_rows), rec.get("claims_found"))
    record("report_vs_clean.mismatch_count", int(rec.get("mismatch_count", 0)) == recomputed_mismatch,
           recomputed_mismatch, rec.get("mismatch_count"))
    result_rec = {"checked": 0, "mismatch_count": 0} if is_empty else (result.get("reconciliation") or {})
    record("result.reconciliation.checked_equal_qc", int(result_rec.get("checked", -1)) == int(rec.get("checked", 0)),
           rec.get("checked"), result_rec.get("checked"))
    record("result.reconciliation.mismatch_equal_qc",
           int(result_rec.get("mismatch_count", -1)) == int(rec.get("mismatch_count", 0)),
           rec.get("mismatch_count"), result_rec.get("mismatch_count"))
    flags = result.get("flags") or []
    mismatch_flags = [f for f in flags if str(f).startswith("quality_report_mismatch:")]
    expected_mismatch_flag = int(rec.get("mismatch_count", 0)) > 0
    flag_ok = (
        mismatch_flags == [f"quality_report_mismatch:{int(rec.get('mismatch_count', 0))}"]
        if expected_mismatch_flag
        else not mismatch_flags
    )
    record("report_vs_clean.flag_consistent", flag_ok, expected_mismatch_flag, mismatch_flags)
    claim_checks = len(checks) - claim_checks_before

    # 14) 五类清洗处理逐行决策表与汇总账
    cleaning_checks_before = len(checks)
    if not is_empty:
        cd = qc.get("cleaning_decisions") or {}
        classes = cd.get("classes") or []
        expected_ids = [
            "01_encoding_and_structure",
            "02_key_normalization_and_alignment",
            "03_missing_level_classification",
            "04_unit_range_and_outlier",
            "05_date_normalization_and_dedup",
        ]
        record("cleaning_decisions.five_classes", [c.get("class_id") for c in classes] == expected_ids,
               expected_ids, [c.get("class_id") for c in classes])
        record("cleaning_decisions.rows_total", int(cd.get("rows_total", -1)) == int(qc["row_accounting"]["input_rows"]),
               int(qc["row_accounting"]["input_rows"]), cd.get("rows_total"))
        record("cleaning_decisions.rows_clean", int(cd.get("rows_clean", -1)) == len(clean), len(clean), cd.get("rows_clean"))
        record("cleaning_decisions.rows_rejected", int(cd.get("rows_rejected", -1)) == len(rejects), len(rejects), cd.get("rows_rejected"))
        dec_path = output_dir / "decisions.csv"
        record("cleaning_decisions.scan_file_exists", dec_path.exists(), True, dec_path.exists())
        dec = pd.read_csv(dec_path, dtype=str, keep_default_na=False) if dec_path.exists() else pd.DataFrame()
        record("cleaning_decisions.scan_rows", len(dec) == int(qc["row_accounting"]["input_rows"]),
               int(qc["row_accounting"]["input_rows"]), len(dec))
        required_cols = [
            "row_index", "decision_id", "key_decision", "missing_decision", "missing_after", "unit_decision",
            "date_decision", "dedup_decision", "final_decision", "value_before", "value_after",
        ]
        missing_cols = [c for c in required_cols if c not in dec.columns]
        record("cleaning_decisions.required_columns", not missing_cols, [], missing_cols)
        if len(dec):
            record("cleaning_decisions.unique_decision_id", int(dec["decision_id"].nunique()) == len(dec), len(dec), int(dec["decision_id"].nunique()))
            final_counts = dec["final_decision"].value_counts().to_dict()
            record("cleaning_decisions.kept_count", int(final_counts.get("kept", 0)) == int(qc["row_accounting"]["output_rows"]),
                   int(qc["row_accounting"]["output_rows"]), int(final_counts.get("kept", 0)))
            record("cleaning_decisions.duplicate_dropped_count",
                   int(final_counts.get("duplicate_secondary", 0)) == int(qc["row_accounting"]["duplicates_dropped"]),
                   int(qc["row_accounting"]["duplicates_dropped"]), int(final_counts.get("duplicate_secondary", 0)))
            kept_dec = dec[dec["final_decision"] == "kept"].copy()
            clean_cmp = clean[["row_index", "missing_level"]].copy()
            if len(kept_dec) == len(clean_cmp):
                a = clean_cmp.assign(_ri=clean_cmp["row_index"].astype(str)).sort_values("_ri", kind="mergesort").reset_index(drop=True)
                b = kept_dec.assign(_ri=kept_dec["row_index"].astype(str)).sort_values("_ri", kind="mergesort").reset_index(drop=True)
                level_diff = int(((a["_ri"] != b["_ri"]) | (a["missing_level"] != b["missing_after"])).sum())
            else:
                level_diff = abs(len(kept_dec) - len(clean_cmp)) + 1
            record("cleaning_decisions.per_row_level_matches_clean", level_diff == 0, 0, level_diff)
        class_map = {c.get("class_id"): c for c in classes}
        c1 = class_map.get("01_encoding_and_structure", {})
        record("cleaning_decisions.class01_after",
               int(((c1.get("after") or {}).get("rows_after_structure", -1))) == int(qc["row_accounting"]["input_rows"]) - int(qc["row_accounting"]["structural_rejected"]),
               int(qc["row_accounting"]["input_rows"]) - int(qc["row_accounting"]["structural_rejected"]),
               (c1.get("after") or {}).get("rows_after_structure"))
        c2 = class_map.get("02_key_normalization_and_alignment", {})
        record("cleaning_decisions.class02_unique_keys",
               int(((c2.get("after") or {}).get("duplicate_primary_keys", -1))) == int(clean.duplicated(subset=pk).sum()),
               int(clean.duplicated(subset=pk).sum()),
               (c2.get("after") or {}).get("duplicate_primary_keys"))
        c3 = class_map.get("03_missing_level_classification", {})
        observed_actual = int((clean["missing_level"].fillna("").replace("", "observed") == "observed").sum())
        record("cleaning_decisions.class03_observed",
               int(((c3.get("after") or {}).get("observed_rows", -1))) == observed_actual,
               observed_actual, (c3.get("after") or {}).get("observed_rows"))
        c4 = class_map.get("04_unit_range_and_outlier", {})
        status_actual = {str(k): int(v) for k, v in clean["status"].value_counts().items()}
        record("cleaning_decisions.class04_status_counts",
               (c4.get("after") or {}).get("status_counts") == status_actual,
               status_actual, (c4.get("after") or {}).get("status_counts"))
        c5 = class_map.get("05_date_normalization_and_dedup", {})
        record("cleaning_decisions.class05_rows_final",
               int(((c5.get("after") or {}).get("rows_final", -1))) == len(clean),
               len(clean), (c5.get("after") or {}).get("rows_final"))
    cleaning_checks = len(checks) - cleaning_checks_before

    report = {
        "status": "pass" if not mismatches else "fail",
        "checked": len(checks),
        "failed": len(mismatches),
        "report_recompute_checked": claim_checks,
        "report_recompute_passed": claim_checks - len(
            [m for m in mismatches if m["check"].startswith("report_vs_clean.") or m["check"].startswith("result.reconciliation.")]
        ),
        "cleaning_decision_checks": cleaning_checks,
        "cleaning_decision_passed": cleaning_checks - len(
            [m for m in mismatches if m["check"].startswith("cleaning_decisions.")]
        ),
        "checks": checks,
        "mismatches": mismatches,
    }
    (output_dir / "consistency.json").write_text(
        json.dumps(_native(report), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return report


def run_negative_tests(output_dir: Path, rules_path: Path) -> list[dict]:
    """对已有正确产物逐项篡改，确认新增对账/决策检查真的能拦住。"""
    tests: list[dict] = []
    base = Path(tempfile.mkdtemp(prefix="consistency_neg_"))
    try:
        src = base / "case"
        shutil.copytree(output_dir, src)

        def mutate_json(name: str, fname: str, mutate) -> None:
            d = base / name
            shutil.copytree(output_dir, d)
            p = d / fname
            data = json.loads(p.read_text(encoding="utf-8"))
            mutate(data)
            p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            rep = check(d, rules_path)
            failed_checks = [m["check"] for m in rep["mismatches"]]
            tests.append({"name": name, "blocked": rep["status"] == "fail", "failed_count": len(failed_checks), "failed_checks": failed_checks[:5]})

        def tamper_rows(d):
            d["row_accounting"]["output_rows"] = int(d["row_accounting"]["output_rows"]) + 1

        mutate_json("tamper_row_accounting", "qc_report.json", tamper_rows)

        def tamper_claim(d):
            rows = (d.get("report_vs_clean") or {}).get("rows") or []
            if rows:
                rows[0]["computed"] = float(rows[0]["computed"] or 0) + 1.0
            else:
                d["report_vs_clean"] = d.get("report_vs_clean") or {}
                d["report_vs_clean"]["checked"] = int(d["report_vs_clean"].get("checked", 0)) + 1

        mutate_json("tamper_claim_recompute", "qc_report.json", tamper_claim)

        def tamper_decisions_summary(d):
            cd = d.get("cleaning_decisions") or {}
            classes = cd.get("classes") or []
            if classes:
                classes[0].setdefault("after", {})
                classes[0]["after"]["rows_after_structure"] = int(classes[0]["after"].get("rows_after_structure", 0)) - 1
            else:
                cd["rows_total"] = 0

        mutate_json("tamper_decisions_summary", "qc_report.json", tamper_decisions_summary)

        def tamper_result_rec(d):
            r = d.setdefault("reconciliation", {})
            r["mismatch_count"] = int(r.get("mismatch_count", 0)) + 1

        mutate_json("tamper_result_reconciliation", "result.json", tamper_result_rec)

        # 篡改 decisions.csv 的一行最终决策，逐行级检查必须失败
        d = base / "tamper_decision_row"
        shutil.copytree(output_dir, d)
        dec_path = d / "decisions.csv"
        dec = pd.read_csv(dec_path, dtype=str, keep_default_na=False)
        if len(dec):
            idx = dec.index[dec["final_decision"] == "kept"]
            if len(idx):
                dec.loc[idx[0], "final_decision"] = "tampered"
            else:
                dec.loc[0, "final_decision"] = "tampered"
            dec.to_csv(dec_path, index=False, encoding="utf-8")
            rep = check(d, rules_path)
            failed_checks = [m["check"] for m in rep["mismatches"]]
            tests.append({"name": "tamper_decision_row", "blocked": rep["status"] == "fail", "failed_count": len(failed_checks), "failed_checks": failed_checks[:5]})
    finally:
        shutil.rmtree(base, ignore_errors=True)
    return tests


def main() -> int:
    parser = argparse.ArgumentParser(description="清洗结果与报告一致性校验")
    parser.add_argument("--output-dir", default="/app/output")
    parser.add_argument("--rules", default=str(Path(__file__).resolve().parent.parent / "rules" / "rules.yaml"))
    parser.add_argument("--show", type=int, default=0, help="打印前 N 条不一致明细，便于定位")
    parser.add_argument("--negative-test", action="store_true", help="对正确产物逐项篡改，确认检查能拦住")
    args = parser.parse_args()
    report = check(Path(args.output_dir), Path(args.rules))
    negatives = run_negative_tests(Path(args.output_dir), Path(args.rules)) if args.negative_test else []
    if args.show:
        for m in report["mismatches"][: args.show]:
            print(json.dumps(m, ensure_ascii=False, default=str)[:600])
    summary = {
        "status": report["status"],
        "checked": report["checked"],
        "passed": report["checked"] - report["failed"],
        "failed": report["failed"],
        "report_recompute_checked": report["report_recompute_checked"],
        "report_recompute_passed": report["report_recompute_passed"],
        "cleaning_decision_checks": report["cleaning_decision_checks"],
        "cleaning_decision_passed": report["cleaning_decision_passed"],
    }
    if args.negative_test:
        summary["negative_tests"] = len(negatives)
        summary["negative_blocked"] = sum(1 for n in negatives if n["blocked"])
        summary["negative_all_blocked"] = all(n["blocked"] for n in negatives) if negatives else None
    print(json.dumps(summary, ensure_ascii=False))
    print(
        f"一致性检查通过 {report['checked'] - report['failed']} 条，失败 {report['failed']} 条；"
        f"质量报告重算通过 {report['report_recompute_passed']}/{report['report_recompute_checked']} 条；"
        f"清洗决策检查通过 {report['cleaning_decision_passed']}/{report['cleaning_decision_checks']} 条"
    )
    if args.negative_test:
        for n in negatives:
            print("NEG", n["name"], "blocked=", n["blocked"], n["failed_checks"][:2])
    ok = report["status"] == "pass" and (not args.negative_test or all(n["blocked"] for n in negatives))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())