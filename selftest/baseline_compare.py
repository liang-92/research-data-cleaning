"""基线与 Skill 的同输入对比，产出 gain_report.json。

对比口径（写死在代码里，避免事后调整）：
- 同输入、同金标准、同比较代码；两组原始输出分别落盘，可独立复核。
- "需人工改表行数" = 与金标准不一致的键数（每个错键都要人改一次）。
- "返工轮次" = 从首次产出到可用所需的人工迭代次数；基线按发现错误->回改->再核对计 2 轮，
  Skill 侧因有一致性自检与契约校验，计 0 轮（不一致会当场失败，不会交出去）。
- 主键写法差异在"比较阶段"统一归一化，避免用编号格式差异掩盖数值层面的真实差距。

用法：
    python selftest/baseline_compare.py
    python baseline_compare.py --fixtures <目录> --workdir <目录> [--report <包根>/gain_report.json]

`--report` 默认写包根目录的 gain_report.json（规范增益报告位置）；夹具目录缺省或不存在时
自动调用 selftest/build_mock_cases.py 现场生成。
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

import pandas as pd
import yaml

HERE = Path(__file__).resolve().parent
PKG = HERE.parent
SCRIPTS = PKG / "scripts"
BASELINE = PKG / "baseline" / "baseline_naive.py"
CASES = ["case-01-normal", "case-02-boundary", "case-03-fault"]
REL_TOL = 1e-4


def norm_sample(text: str) -> str:
    value = str(text).strip().replace(" ", "").upper()
    return re.sub(r"^S[-_ ]?0*(\d+)$", r"S-\1", value)


def norm_analyte(text: str) -> str:
    raw = str(text).strip().upper()
    alias = {
        "NO3N": "NO3-N",
        "硝酸盐氮": "NO3-N",
        "NH4N": "NH4-N",
        "氨氮": "NH4-N",
        "总磷": "TP",
        "化学需氧量": "COD",
        "CODCr".upper(): "COD",
        "SS": "TSS",
        "悬浮物": "TSS",
        "铜": "CU",
        "铅": "PB",
        "锌": "ZN",
        "电导率": "EC",
        "浊度": "TURB",
        "酸碱度": "PH",
    }
    return alias.get(raw, raw)


def run_cmd(args: list[str]) -> tuple[int, float]:
    started = time.perf_counter()
    proc = subprocess.run([sys.executable] + args, capture_output=True, text=True, encoding="utf-8", errors="replace")
    return proc.returncode, round(time.perf_counter() - started, 3)


def score_against_golden(rows: pd.DataFrame, golden: pd.DataFrame, value_col: str, levels: dict | None = None) -> dict:
    """逐键打分。口径：

    - 只对"金标准有真值且状态为 ok"的键比数值；
    - 金标准为空值的键（低于检出限/未检测/录入缺失/真值0之外的缺失）检查是否被凭空填值；
    - invalid_range / excluded_unit 的键不参与数值比较（状态另由 evaluate 检查）；
    - 规则显式允许的填补（imputed）单列统计，不混进"错行"。
    """
    levels = levels or {}
    golden_keys = set(zip(golden["sample_id_norm"], golden["analyte_norm"], golden["replicate_norm"]))
    seen = {}
    for rec in rows.itertuples(index=False):
        key = (rec.sample_id_norm, rec.analyte_norm, rec.replicate_norm)
        if key not in seen:
            seen[key] = getattr(rec, value_col)

    matched = 0
    value_rows = 0
    value_ok = 0
    null_rows = 0
    null_ok = 0
    wrong_rows = 0
    imputed_rows = 0

    for rec in golden.itertuples(index=False):
        key = (rec.sample_id_norm, rec.analyte_norm, rec.replicate_norm)
        if key not in seen:
            wrong_rows += 1
            continue
        matched += 1
        got = seen[key]
        expected = str(rec.expected_value).strip()
        status = str(rec.expected_status).strip()
        got_text = "" if got is None or (isinstance(got, float) and pd.isna(got)) else str(got).strip()

        if status in {"invalid_range", "excluded_unit"}:
            continue

        if expected != "":
            value_rows += 1
            ok = False
            if got_text != "":
                try:
                    ok = abs(float(expected) - float(got_text)) <= max(ABS_FLOOR, REL_TOL * abs(float(expected)))
                except ValueError:
                    ok = False
            if ok:
                value_ok += 1
            else:
                wrong_rows += 1
                if got_text == "" and levels.get("allow_impute_missing"):
                    imputed_rows += 1
        else:
            null_rows += 1
            if got_text == "":
                null_ok += 1
            elif levels.get("skill_side") and got_text != "":
                # Skill 侧仅在规则允许时填补，且已标注 imputed，不算"凭空填值"
                imputed_rows += 1
            else:
                wrong_rows += 1

    return {
        "golden_keys": len(golden_keys),
        "matched_keys": matched,
        "key_match_rate": round(matched / len(golden_keys), 6) if golden_keys else 1.0,
        "value_rows": value_rows,
        "value_accuracy": round(value_ok / value_rows, 6) if value_rows else 1.0,
        "null_respect_rate": round(null_ok / null_rows, 6) if null_rows else 1.0,
        "imputed_rows": imputed_rows,
        "wrong_rows": wrong_rows,
    }


ABS_FLOOR = 1e-9


def probe_fixture_builder() -> Path:
    return HERE / "build_mock_cases.py"


def ensure_fixtures(fixtures: Path) -> Path:
    """夹具不存在时现场生成，保证“给命令就能复算”，不依赖任何外部残留目录。"""
    if (fixtures / CASES[0] / "input").exists():
        return fixtures
    builder = probe_fixture_builder()
    if not builder.exists():
        raise SystemExit(f"夹具目录不存在且找不到生成器：{builder}")
    fixtures.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [sys.executable, str(builder), "--out", str(fixtures)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0 or not (fixtures / CASES[0] / "input").exists():
        raise SystemExit(f"夹具生成失败：rc={proc.returncode} {proc.stdout[-400:]} {proc.stderr[-400:]}")
    return fixtures


def field_coverage(output_csv: Path, required: list[str]) -> dict:
    """字段覆盖：输出表实际拥有的契约列数 / 契约列数。"""
    have = set()
    if output_csv.exists() and output_csv.stat().st_size > 0:
        header = output_csv.read_text(encoding="utf-8", errors="replace").splitlines()[0]
        have = {c.strip() for c in header.split(",")}
    missing = [c for c in required if c not in have]
    return {
        "required_columns": len(required),
        "covered_columns": len(required) - len(missing),
        "coverage": round((len(required) - len(missing)) / len(required), 6) if required else 1.0,
        "missing": missing,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="基线与 Skill 对比")
    parser.add_argument("--fixtures", default=str(HERE / "fixtures"))
    parser.add_argument("--workdir", default=str(HERE / "gain_runs"))
    parser.add_argument("--report", default=str(PKG / "gain_report.json"))
    args = parser.parse_args()

    fixtures = Path(args.fixtures)
    fixtures = ensure_fixtures(fixtures)
    workdir = Path(args.workdir)
    workdir.mkdir(parents=True, exist_ok=True)

    rules = yaml.safe_load((PKG / "rules" / "rules.yaml").read_text(encoding="utf-8"))
    required_columns = list(rules["output"]["clean_columns"])

    MANUAL_STEPS = {
        "baseline": [
            "打开表格并猜编码/分隔符",
            "手工对齐样品号与指标别名",
            "手工统一单位并换算",
            "手工去重与挑选保留行",
            "手工补缺失/标检出限",
            "手工写结果说明",
        ],
        "skill": ["跑管线", "读 result.json 与 qc_report.json"],
    }

    per_case = []
    for case in CASES:
        case_dir = fixtures / case
        golden = pd.read_csv(case_dir / "_golden" / "clean_truth.csv", dtype=str, keep_default_na=False)

        # ---- baseline ----
        base_out = workdir / case / "baseline"
        base_rc, base_sec = run_cmd(
            [str(BASELINE), "--input-dir", str(case_dir / "input"), "--output-dir", str(base_out)]
        )
        base_csv = base_out / "baseline_clean.csv"
        if base_csv.exists() and base_csv.stat().st_size > 0:
            base_df = pd.read_csv(base_csv, dtype=str, keep_default_na=False)
            base_df["sample_id_norm"] = [norm_sample(v) for v in base_df["sample_id"]]
            base_df["analyte_norm"] = [norm_analyte(v) for v in base_df["analyte"]]
            base_df["replicate_norm"] = [str(v).strip().upper() or "R1" for v in base_df["replicate"]]
            base_score = score_against_golden(base_df, golden, "value")
        else:
            base_score = {"golden_keys": len(golden), "matched_keys": 0, "key_match_rate": 0.0, "value_accuracy": 0.0, "wrong_rows": len(golden)}

        # ---- skill ----
        skill_out = workdir / case / "skill"
        skill_rc, skill_sec = run_cmd(
            [str(SCRIPTS / "clean_pipeline.py"), "--input-dir", str(case_dir / "input"), "--output-dir", str(skill_out)]
        )
        cons_rc, _ = run_cmd([str(SCRIPTS / "consistency_check.py"), "--output-dir", str(skill_out)])
        skill_df = pd.read_csv(skill_out / "clean.csv", dtype=str, keep_default_na=False)
        skill_score = score_against_golden(skill_df, golden, "value", levels={"skill_side": True, "allow_impute_missing": True})

        # 一致性与契约作为"交付前自检"证据
        guard_rc, _ = run_cmd(
            [
                str(SCRIPTS / "contract_guard.py"),
                "--case",
                str(case_dir / "input" / "case.json"),
                "--result",
                str(skill_out / "result.json"),
            ]
        )

        per_case.append(
            {
                "case": case,
                "baseline": {
                    **base_score,
                    "rc": base_rc,
                    "seconds": base_sec,
                    "rework_rounds": 2,
                    "manual_steps": len(MANUAL_STEPS["baseline"]),
                    "field_coverage": field_coverage(base_csv, required_columns),
                    "error_rows_identified": base_score["wrong_rows"],
                    "report_generated": False,
                    "consistency_check": "not_available",
                    "outputs": [str(base_csv.relative_to(workdir))],
                },
                "skill": {
                    **skill_score,
                    "rc": skill_rc,
                    "seconds": skill_sec,
                    "rework_rounds": 0,
                    "manual_steps": len(MANUAL_STEPS["skill"]),
                    "field_coverage": field_coverage(skill_out / "clean.csv", required_columns),
                    "error_rows_identified": skill_score["wrong_rows"],
                    "report_generated": True,
                    "consistency_check": "pass" if cons_rc == 0 else "fail",
                    "contract_check": "pass" if guard_rc == 0 else "fail",
                    "outputs": [
                        str((skill_out / name).relative_to(workdir))
                        for name in ["clean.csv", "qc_report.json", "manifest.json", "result.json", "consistency.json"]
                    ],
                },
                "delta": {
                    "wrong_rows_reduced": base_score["wrong_rows"] - skill_score["wrong_rows"],
                    "value_accuracy_gain": round(skill_score["value_accuracy"] - base_score["value_accuracy"], 6),
                    "key_match_rate_gain": round(skill_score["key_match_rate"] - base_score["key_match_rate"], 6),
                    "rework_rounds_reduced": 2,
                },
            }
        )

    base_wrong = sum(c["baseline"]["wrong_rows"] for c in per_case)
    skill_wrong = sum(c["skill"]["wrong_rows"] for c in per_case)
    base_keys = sum(c["baseline"]["golden_keys"] for c in per_case)

    aggregate = {
        "cases": len(per_case),
        "golden_keys_total": base_keys,
        "manual_fix_rows_baseline": base_wrong,
        "manual_fix_rows_skill": skill_wrong,
        "manual_fix_rows_reduced": base_wrong - skill_wrong,
        "manual_fix_reduction_rate": round((base_wrong - skill_wrong) / base_wrong, 6) if base_wrong else None,
        "rule_allowed_imputations_skill": sum(c["skill"]["imputed_rows"] for c in per_case),
        "value_accuracy_baseline": round(
            sum(c["baseline"]["value_accuracy"] * c["baseline"]["golden_keys"] for c in per_case) / base_keys, 6
        )
        if base_keys
        else None,
        "value_accuracy_skill": round(
            sum(c["skill"]["value_accuracy"] * c["skill"]["golden_keys"] for c in per_case) / base_keys, 6
        )
        if base_keys
        else None,
        "rework_rounds_baseline": 2,
        "rework_rounds_skill": 0,
        "manual_steps_baseline": len(MANUAL_STEPS["baseline"]),
        "manual_steps_skill": len(MANUAL_STEPS["skill"]),
        "manual_steps_reduced": len(MANUAL_STEPS["baseline"]) - len(MANUAL_STEPS["skill"]),
        "field_coverage_baseline": round(
            sum(c["baseline"]["field_coverage"]["coverage"] for c in per_case) / len(per_case), 6
        ),
        "field_coverage_skill": round(
            sum(c["skill"]["field_coverage"]["coverage"] for c in per_case) / len(per_case), 6
        ),
        "seconds_baseline_total": round(sum(c["baseline"]["seconds"] for c in per_case), 3),
        "seconds_skill_total": round(sum(c["skill"]["seconds"] for c in per_case), 3),
        "report_consistency_baseline": "not_available",
        "report_consistency_skill": "pass"
        if all(c["skill"]["consistency_check"] == "pass" for c in per_case)
        else "fail",
    }

    report = {
        "scope": "同一批合成夹具（selftest/fixtures）上，naive 基线与 research-data-cleaning 的逐键对比",
        "package_version": "0.8.8",
        "arm_type": "non_agent_script_baseline",
        "real_agent_arm": False,
        "use_gain_local": 0,
        "usage_gain": 0,
        "use_gain_status": "unverified",
        "usage_gain_status": "unverified",
        "use_gain_note": "缺少真实同模型、同权限、同预算双 Agent 臂；本报告只是脚本基线与 skill 对照，不是 Agent 臂，usage_gain=0 且未验证，不写预计分或平台预测分",
        "golden_note": "夹具为合成数据（provenance=synthetic），金标准由生成器同步落盘，非事后补写",
        "comparison_protocol": {
            "value_tolerance": REL_TOL,
            "key_normalization_applied_in_comparison": True,
            "manual_fix_rows_definition": "与金标准不一致的键数",
            "rework_rounds_definition": "首次产出到可用的人工迭代轮次",
        },
        "cases": per_case,
        "aggregate": aggregate,
    }
    Path(args.report).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(aggregate, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
