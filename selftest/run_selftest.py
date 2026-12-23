"""科研数据清洗自测执行器：三个夹具 × 三次，输出 test_report.json。

用法：
    python run_selftest.py [--fixtures <目录>] [--workdir <目录>] [--repeat 3]

每例每次执行顺序固定：
    clean_pipeline -> consistency_check -> contract_guard -> evaluate
记录：通过率、耗时、字段完整率、失败原因。任一环节失败都会写进报告，不掩盖。
"""

from __future__ import annotations

import argparse
import json
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
PKG = HERE.parent
SCRIPTS = PKG / "scripts"
CASES = ["case-01-normal", "case-02-boundary", "case-03-fault"]


def run_step(args: list[str]) -> tuple[int, str, float]:
    started = time.perf_counter()
    proc = subprocess.run(
        [sys.executable] + args,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    elapsed = time.perf_counter() - started
    out = (proc.stdout or "").strip().splitlines()
    tail = out[-1] if out else (proc.stderr or "").strip().splitlines()[-1:] or [""]
    return proc.returncode, str(tail), elapsed


def run_robustness_regressions() -> list[dict]:
    """新增回归：非标准文件名/嵌套/缺 case、字典外指标零值、输入规则吸收与 LOD。"""
    sys.path.insert(0, str(SCRIPTS))
    import pandas as pd  # noqa: PLC0415

    base = Path(tempfile.mkdtemp(prefix="a_robust_reg_"))
    checks: list[dict] = []

    def _run(indir: Path, outdir: Path, extra: list[str] | None = None) -> tuple[int, dict]:
        cmd = [
            sys.executable,
            str(SCRIPTS / "clean_pipeline.py"),
            "--input-dir",
            str(indir),
            "--output-dir",
            str(outdir),
        ] + (extra or [])
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        rpath = outdir / "result.json"
        result = json.loads(rpath.read_text(encoding="utf-8")) if rpath.exists() else {}
        return proc.returncode, result

    try:
        # R1 data.csv 两行，case.json 仅 case_id
        d1 = base / "r1_data_csv"
        d1.mkdir()
        (d1 / "case.json").write_text('{"case_id": "r1-data"}', encoding="utf-8")
        (d1 / "data.csv").write_text(
            "sample_id,analyte,value,unit,measure_date,method,replicate,batch\n"
            "S1,COD,7.2,mg/L,2026-01-02,mA,R1,B1\n"
            "S2,COD,7.4,mg/L,2026-01-02,mA,R1,B1\n",
            encoding="utf-8",
        )
        o1 = d1 / "out"
        rc1, res1 = _run(d1, o1)
        c1 = pd.read_csv(o1 / "clean.csv") if (o1 / "clean.csv").exists() else pd.DataFrame()
        vals1 = [round(float(v), 6) for v in c1.get("value", [])]
        ok1 = rc1 == 0 and res1.get("status") == "ok" and len(c1) == 2 and vals1 == [7.2, 7.4]
        checks.append({"name": "nonstandard_data_csv", "ok": ok1,
                       "details": {"status": res1.get("status"), "rows": len(c1), "values": vals1, "rc": rc1}})

        # R2 嵌套子目录 + 大写文件名 + 无 case.json + 缺省 rules
        d2 = base / "r2_nested"
        (d2 / "tables" / "deep").mkdir(parents=True)
        (d2 / "tables" / "deep" / "DATA.CSV").write_text(
            "sample_id,analyte,value,unit,measure_date,method,replicate,batch\n"
            "N1,COD,7.2,mg/L,2026-01-02,mA,R1,B1\n"
            "N2,COD,7.4,mg/L,2026-01-02,mA,R1,B1\n",
            encoding="utf-8",
        )
        o2 = d2 / "out"
        rc2, res2 = _run(d2, o2)
        c2 = pd.read_csv(o2 / "clean.csv") if (o2 / "clean.csv").exists() else pd.DataFrame()
        vals2 = [round(float(v), 6) for v in c2.get("value", [])]
        ok2 = rc2 == 0 and res2.get("status") == "ok" and len(c2) == 2 and vals2 == [7.2, 7.4]
        checks.append({"name": "nested_uppercase_no_case_default_rules", "ok": ok2,
                       "details": {"status": res2.get("status"), "rows": len(c2), "values": vals2, "rc": rc2,
                                   "case_file": res2.get("case_file")}})

        # R3 Glucose mmol/L 5.2 与 0 -> 字典外保留，第二行 true_zero
        d3 = base / "r3_glucose"
        d3.mkdir()
        (d3 / "case.json").write_text('{"case_id": "r3-glucose"}', encoding="utf-8")
        (d3 / "measurements.csv").write_text(
            "sample_id,analyte,value,unit,measure_date,method,replicate,batch\n"
            "S1,Glucose,5.2,mmol/L,2026-01-02,mA,R1,B1\n"
            "S2,Glucose,0,mmol/L,2026-01-02,mA,R1,B1\n",
            encoding="utf-8",
        )
        o3 = d3 / "out"
        rc3, res3 = _run(d3, o3)
        c3 = pd.read_csv(o3 / "clean.csv", keep_default_na=False, dtype=str) if (o3 / "clean.csv").exists() else pd.DataFrame()
        vals3 = [float(v) for v in c3["value"].tolist()] if len(c3) else []
        lv3 = c3["missing_level"].tolist() if len(c3) else []
        fl3 = "|".join(c3["qc_flags"].tolist()) if len(c3) else ""
        qc3 = json.loads((o3 / "qc_report.json").read_text(encoding="utf-8")) if (o3 / "qc_report.json").exists() else {}
        ok3 = (
            rc3 == 0 and res3.get("status") == "ok" and len(c3) == 2
            and [round(x, 6) for x in vals3] == [5.2, 0.0]
            and lv3 == ["observed", "true_zero"]
            and "zero_basis=default_observed_zero" in fl3
            and "unit_basis=observed_unconverted" in fl3
            and "unit_converted=false" in fl3
            and int(((qc3.get("anomalies") or {}).get("dictionary_outside_kept_rows") or 0)) >= 2
            and any("字典外指标" in u for u in (res3.get("uncertainties") or []))
        )
        checks.append({"name": "glucose_outside_dictionary_true_zero", "ok": ok3,
                       "details": {"status": res3.get("status"), "values": vals3, "levels": lv3,
                                   "flags": fl3.split("|")[:8], "rc": rc3}})

        # R4 qc_rules 明示 0 为未检出 -> 第二行 below_lod，规则 source 留痕
        d4 = base / "r4_zero_rule"
        d4.mkdir()
        (d4 / "case.json").write_text('{"case_id": "r4-zero"}', encoding="utf-8")
        (d4 / "measurements.csv").write_text(
            "sample_id,analyte,value,unit,measure_date,method,replicate,batch\n"
            "S1,Glucose,5.2,mmol/L,2026-01-02,mA,R1,B1\n"
            "S2,Glucose,0,mmol/L,2026-01-02,mA,R1,B1\n",
            encoding="utf-8",
        )
        (d4 / "qc_rules.md").write_text("Glucose: 0 表示未检出; LOD=0.1 mmol/L\n", encoding="utf-8")
        o4 = d4 / "out"
        rc4, res4 = _run(d4, o4)
        c4 = pd.read_csv(o4 / "clean.csv", keep_default_na=False, dtype=str) if (o4 / "clean.csv").exists() else pd.DataFrame()
        lv4 = c4["missing_level"].tolist() if len(c4) else []
        ok4 = (
            rc4 == 0 and res4.get("status") == "ok" and len(c4) == 2
            and lv4 == ["observed", "below_lod"]
            and (res4.get("input_rules") or {}).get("loaded") is True
            and "qc_rules.md" in str(((res4.get("input_rules") or {}).get("analytes") or {}).get("GLUCOSE", {}).get("source", ""))
        )
        checks.append({"name": "qc_rules_zero_not_detected_source", "ok": ok4,
                       "details": {"status": res4.get("status"), "levels": lv4, "rc": rc4}})

        # R5 data_dictionary.md 新 LOD、量程、允许填补与 source 在 qc_report/result/rules_snapshot 留痕
        d5 = base / "r5_dict_lod"
        d5.mkdir()
        (d5 / "case.json").write_text('{"case_id": "r5-dict"}', encoding="utf-8")
        (d5 / "measurements.csv").write_text(
            "sample_id,analyte,value,unit,measure_date,method,replicate,batch\n"
            "S1,Glucose,0.05,mmol/L,2026-01-02,mA,R1,B1\n"
            "S2,Glucose,5.2,mmol/L,2026-01-02,mA,R1,B1\n",
            encoding="utf-8",
        )
        (d5 / "data_dictionary.md").write_text(
            "# Data dictionary\n\n"
            "| 指标 | 单位 | 检出限 | 有效范围 | 零是否有效 | 是否允许填补 | 最大缺失率 | 别名 |\n"
            "|---|---|---|---|---|---|---|---|\n"
            "| Glucose | mmol/L | 0.1 | 0-30 | 是 | 是 | 10% | Glu, 血糖 |\n",
            encoding="utf-8",
        )
        o5 = d5 / "out"
        rc5, res5 = _run(d5, o5)
        c5 = pd.read_csv(o5 / "clean.csv", keep_default_na=False, dtype=str) if (o5 / "clean.csv").exists() else pd.DataFrame()
        qc5 = json.loads((o5 / "qc_report.json").read_text(encoding="utf-8")) if (o5 / "qc_report.json").exists() else {}
        info5 = ((res5.get("input_rules") or {}).get("analytes") or {}).get("GLUCOSE", {})
        info5_qc = ((qc5.get("input_rules") or {}).get("analytes") or {}).get("GLUCOSE", {})
        snapshot = (o5 / "rules_snapshot.yaml").read_text(encoding="utf-8") if (o5 / "rules_snapshot.yaml").exists() else ""
        lv5 = c5["missing_level"].tolist() if len(c5) else []
        ok5 = (
            rc5 == 0 and res5.get("status") == "ok" and len(c5) == 2
            and lv5 == ["below_lod", "observed"]
            and info5.get("lod") == 0.1 and info5.get("impute_policy") == "batch_median"
            and info5.get("impute_max_share") == 0.1 and info5.get("valid_range") == [0.0, 30.0]
            and "data_dictionary.md" in str(info5.get("source", ""))
            and info5_qc.get("source") == info5.get("source")
            and "data_dictionary.md" in snapshot and "input_rules" in snapshot
        )
        checks.append({"name": "data_dictionary_lod_impute_source", "ok": ok5,
                       "details": {"status": res5.get("status"), "levels": lv5, "rules": info5, "rc": rc5}})

        # R6 JSON 别名数组与 JSON/Python 列表字符串解析：ammonium 归到 NH4-N 并使用外部 LOD/范围/零值规则
        d6 = base / "r6_alias_array"
        d6.mkdir()
        (d6 / "case.json").write_text('{"case_id": "r6-alias"}', encoding="utf-8")
        (d6 / "data_dictionary.json").write_text(
            json.dumps(
                {
                    "analytes": {
                        "NH4-N": {
                            "aliases": ["ammonium", "NH4_N"],
                            "unit": "mg/L",
                            "lod": 0.1,
                            "valid_range": [0, 5],
                            "zero_policy": "below_lod",
                        }
                    }
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        (d6 / "measurements.csv").write_text(
            "sample_id,analyte,value_raw,unit_raw,measure_date,method,replicate,batch\n"
            "S1,ammonium,0,mg/L,2026-01-03,M1,1,B2\n"
            "S2,ammonium,0.05,mg/L,2026-01-03,M1,2,B2\n"
            "S3,NH4-N,0,mg/L,2026-01-03,M1,3,B2\n"
            "S4,NH4-N,0.05,mg/L,2026-01-03,M1,4,B2\n"
            "S5,NH4-N,1.0,mg/L,2026-01-03,M1,5,B2\n"
            "S6,NH4-N,6.0,mg/L,2026-01-03,M1,6,B2\n"
            "S7,nh4-n,1.2,mg/L,2026-01-03,M1,7,B2\n",
            encoding="utf-8",
        )
        o6 = d6 / "out"
        rc6, res6 = _run(d6, o6)
        c6 = pd.read_csv(o6 / "clean.csv", keep_default_na=False, dtype=str) if (o6 / "clean.csv").exists() else pd.DataFrame()
        import yaml  # noqa: PLC0415

        snap6 = yaml.safe_load((o6 / "rules_snapshot.yaml").read_text(encoding="utf-8")) if (o6 / "rules_snapshot.yaml").exists() else {}
        info6 = ((res6.get("input_rules") or {}).get("analytes") or {}).get("NH4-N", {})
        alias_src6 = (info6.get("field_sources") or {}).get("aliases") or []
        snap_alias6 = (((snap6.get("key_normalization") or {}).get("analyte") or {}).get("alias") or {}).get("NH4-N")
        norms6 = c6["analyte_norm"].tolist() if len(c6) else []
        levels6 = c6["missing_level"].tolist() if len(c6) else []
        vals6 = c6["value"].tolist() if len(c6) else []
        statuses6 = c6["status"].tolist() if len(c6) else []
        ok6 = (
            rc6 == 0 and res6.get("status") == "ok" and len(c6) == 7
            and norms6 == ["NH4-N"] * 7
            and levels6[:4] == ["below_lod"] * 4
            and levels6[4:5] == ["observed"] and vals6[4] == "1"
            and levels6[5:6] == ["invalid_range"] and vals6[5] == "6" and statuses6[5] == "invalid_range"
            and levels6[6:7] == ["observed"]
            and isinstance(snap_alias6, list) and "ammonium" in snap_alias6 and "NH4_N" in snap_alias6
            and info6.get("aliases") == ["NH4_N", "ammonium"]
            and bool(alias_src6) and all(x.get("source", "").startswith("data_dictionary.json") for x in alias_src6)
            and "['ammonium']" not in str(snap_alias6)
        )
        checks.append({"name": "dynamic_rule_alias_array_and_external_lod_range", "ok": ok6,
                       "details": {"status": res6.get("status"), "norms": norms6, "levels": levels6,
                                   "values": vals6, "snapshot_alias": snap_alias6, "rc": rc6}})

        # R7 多规则文档字段级 provenance：零值/单位/LOD/别名记录每个实际来源，冲突保留
        d7 = base / "r7_mixed_docs"
        d7.mkdir()
        (d7 / "case.json").write_text(
            json.dumps(
                {"case_id": "r7-p3", "rules": {"analytes": [{"name": "CODCr", "unit": "mg/L", "lod": "1",
                 "loq": "2", "zero_policy": "entry_missing", "aliases": ["COD_C"]}]}},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        (d7 / "data_dictionary.md").write_text(
            "# data_dictionary\n| 指标 | 单位 | LOD | LOQ | 零值规则 | 别名 |\n|---|---|---|---|---|---|\n"
            "| CODCr | mg/L | 1 | 5 | true_zero | COD_cr; COD_K |\n",
            encoding="utf-8",
        )
        (d7 / "qc_rules.md").write_text(
            "# qc_rules\nCODCr: unit=mg/L; LOD=1; LOQ=2; zero_policy=below_lod; aliases=COD_K\n",
            encoding="utf-8",
        )
        (d7 / "work_order.md").write_text(
            "# work_order\nCODCr 0 为未检出，不得按真零处理。\n",
            encoding="utf-8",
        )
        (d7 / "measurements.csv").write_text(
            "sample_id,analyte,value_raw,unit_raw,measure_date,method,replicate\n"
            "S1,CODcr,<LOD,mg/L,2026-01-02,重铬酸钾法,R1\n"
            "S2,CODcr,<0.05,mg/L,2026-01-02,重铬酸钾法,R1\n"
            "S3,CODcr,0,mg/L,2026-01-02,重铬酸钾法,R1\n"
            "S4,CODcr,12.5,mg/L,2026-01-02,重铬酸钾法,R1\n",
            encoding="utf-8",
        )
        o7 = d7 / "out"
        rc7, res7 = _run(d7, o7)
        ir7 = res7.get("input_rules") or {}
        cod7 = ((ir7.get("analytes") or {}).get("COD") or {})
        fs7 = cod7.get("field_sources") or {}
        zero_srcs7 = [x.get("file") or x.get("source", "") for x in (fs7.get("zero_policy") or [])]
        zero_files7 = {s.split("#", 1)[0] for s in zero_srcs7}
        eff7 = cod7.get("field_sources_effective") or {}
        snap7 = yaml.safe_load((o7 / "rules_snapshot.yaml").read_text(encoding="utf-8")) if (o7 / "rules_snapshot.yaml").exists() else {}
        snap_alias7 = (((snap7.get("key_normalization") or {}).get("analyte") or {}).get("alias") or {}).get("COD") or []
        ok7 = (
            rc7 == 0 and res7.get("status") == "ok" and len((ir7.get("analytes") or {})) == 1
            and "WORK_ORDER" not in (ir7.get("analytes") or {})
            and {"data_dictionary.md", "qc_rules.md", "work_order.md", "case.json"} <= zero_files7
            and all(any(x.get("effective") for x in recs) for recs in fs7.values())
            and eff7.get("zero_policy", "").startswith("case.json")
            and all(any(x.get("file") == f for x in fs7.get(k, [])) for f in ("data_dictionary.md", "case.json") for k in ("canonical_unit", "lod", "aliases"))
            and all(any(x.get("file") == "qc_rules.md" for x in fs7.get(k, [])) for k in ("lod", "zero_policy", "aliases"))
            and all(any(x.get("file") == "work_order.md" for x in fs7.get(k, [])) for k in ("zero_policy", "zero_is_valid"))
            and bool(cod7.get("conflicts"))
            and isinstance(snap_alias7, list) and "COD_C" in snap_alias7 and "COD_cr" in snap_alias7
        )
        checks.append({"name": "mixed_rule_docs_field_provenance", "ok": ok7,
                       "details": {"status": res7.get("status"), "analytes": list((ir7.get("analytes") or {}).keys()),
                                   "zero_policy_sources": zero_srcs7, "effective": eff7,
                                   "conflicts": len(cod7.get("conflicts") or []), "rc": rc7}})

        # R8 文档与实现口径同步 + 无输入规则文件时回退内置 rules.yaml 且如实写来源
        skill_txt = (PKG / "SKILL.md").read_text(encoding="utf-8")
        usage_txt = (PKG / "USAGE.md").read_text(encoding="utf-8")
        docs_ok8 = (
            "status=excluded_unit" not in skill_txt.split("| 单位无法识别", 1)[-1].split("\n", 1)[0]
            and "unit_unknown_kept_raw" in skill_txt and "unit_basis=observed_unconverted" in skill_txt
            and "status=excluded_unit" not in usage_txt.split("| 单位无法识别", 1)[-1].split("\n", 1)[0]
            and "unit_unknown_kept_raw" in usage_txt and "unit_basis=observed_unconverted" in usage_txt
            and "仅当核心列缺失" in skill_txt and ("仅当核心列缺失" in usage_txt or "仅在核心列缺失" in usage_txt)
        )
        fb = res6.get("input_rules") or {}
        fallback_ok8 = (
            fb.get("loaded") is True
            and ((res6.get("input_rules") or {}).get("builtin_rules_source") == "rules/rules.yaml")
        )
        # 无输入规则文件场景使用 R1 的结果
        fb1 = res1.get("input_rules") or {}
        fallback_ok8 = fallback_ok8 and fb1.get("loaded") is False and (fb1.get("fallback") or {}).get("used") is True \
            and (fb1.get("fallback") or {}).get("source") == "rules/rules.yaml" \
            and fb1.get("effective_rules_source") == "rules/rules.yaml" and fb1.get("sources") == []
        ok8 = rc6 == 0 and rc7 == 0 and docs_ok8 and fallback_ok8
        checks.append({"name": "docs_unknown_unit_status_sync_and_builtin_fallback", "ok": ok8,
                       "details": {"docs_ok": docs_ok8, "fallback_ok": fallback_ok8, "fallback": fb1.get("fallback")}})
    finally:
        shutil.rmtree(base, ignore_errors=True)
    return checks


def main() -> int:
    parser = argparse.ArgumentParser(description="科研数据清洗自测")
    parser.add_argument("--fixtures", default=str(HERE / "fixtures"))
    parser.add_argument("--workdir", default=str(HERE / "runs"))
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--report", default=str(HERE / "test_report.json"))
    args = parser.parse_args()

    fixtures = Path(args.fixtures)
    auto_fixtures: Path | None = None
    if not fixtures.exists():
        alt = HERE.parent.parent / "_evidence" / "fixtures_A"
        if alt.exists():
            fixtures = alt
    if not fixtures.exists():
        # 干净解压目录里没有夹具：现场生成到临时目录，跑完清理
        auto_fixtures = Path(tempfile.mkdtemp(prefix="a_selftest_fixtures_"))
        proc = subprocess.run(
            [sys.executable, str(HERE / "build_mock_cases.py"), "--out", str(auto_fixtures)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if proc.returncode != 0:
            raise SystemExit(f"夹具生成失败 rc={proc.returncode}: {(proc.stdout or '') + (proc.stderr or '')}")
        fixtures = auto_fixtures
    workdir = Path(args.workdir)
    workdir.mkdir(parents=True, exist_ok=True)

    results = []
    for case in CASES:
        case_dir = fixtures / case
        if not case_dir.exists():
            results.append({"case": case, "runs": [], "error": "fixture 不存在"})
            continue
        runs = []
        for i in range(args.repeat):
            out_dir = workdir / case / f"run{i + 1}"
            out_dir.mkdir(parents=True, exist_ok=True)
            record = {"run": i + 1, "steps": {}}

            rc, note, dt1 = run_step(
                [
                    str(SCRIPTS / "clean_pipeline.py"),
                    "--input-dir",
                    str(case_dir / "input"),
                    "--output-dir",
                    str(out_dir),
                ]
            )
            record["steps"]["pipeline"] = {"rc": rc, "note": note, "seconds": round(dt1, 3)}

            rc2, note2, dt2 = run_step(
                [str(SCRIPTS / "consistency_check.py"), "--output-dir", str(out_dir)]
            )
            record["steps"]["consistency"] = {"rc": rc2, "note": note2, "seconds": round(dt2, 3)}

            rc3, note3, dt3 = run_step(
                [
                    str(SCRIPTS / "contract_guard.py"),
                    "--case",
                    str(case_dir / "input" / "case.json"),
                    "--result",
                    str(out_dir / "result.json"),
                ]
            )
            record["steps"]["contract"] = {"rc": rc3, "note": note3, "seconds": round(dt3, 3)}

            rc4, note4, dt4 = run_step(
                [
                    str(HERE / "evaluate.py"),
                    "--case-dir",
                    str(case_dir),
                    "--output-dir",
                    str(out_dir),
                    "--report",
                    str(out_dir / "eval.json"),
                ]
            )
            record["steps"]["evaluate"] = {"rc": rc4, "note": note4, "seconds": round(dt4, 3)}

            eval_path = out_dir / "eval.json"
            if eval_path.exists():
                record["metrics"] = json.loads(eval_path.read_text(encoding="utf-8"))
            record["seconds_total"] = round(dt1 + dt2 + dt3 + dt4, 3)
            record["ok"] = all(v["rc"] == 0 for v in record["steps"].values())
            runs.append(record)

        results.append({"case": case, "runs": runs})

    # ---------- 汇总 ----------
    summary = {"cases": [], "overall": {}}
    total_runs = 0
    passed_runs = 0
    durations = []
    coverage_values = []

    for item in results:
        if "runs" not in item or not item["runs"]:
            summary["cases"].append({"case": item["case"], "pass_rate": 0.0, "error": item.get("error")})
            continue
        ok = sum(1 for r in item["runs"] if r["ok"])
        total_runs += len(item["runs"])
        passed_runs += ok
        durations.extend(r["seconds_total"] for r in item["runs"])
        for r in item["runs"]:
            if r.get("metrics"):
                coverage_values.append(r["metrics"]["coverage"])
        metrics = [r.get("metrics", {}) for r in item["runs"]]
        summary["cases"].append(
            {
                "case": item["case"],
                "runs": len(item["runs"]),
                "passed": ok,
                "pass_rate": round(ok / len(item["runs"]), 4),
                "value_accuracy": round(statistics.mean([m.get("value_accuracy", 0) for m in metrics]), 6)
                if metrics
                else None,
                "level_accuracy": round(statistics.mean([m.get("level_accuracy", 0) for m in metrics]), 6)
                if metrics
                else None,
                "field_completeness": round(
                    statistics.mean([m.get("coverage", 0) for m in metrics]), 6
                )
                if metrics
                else None,
                "avg_seconds": round(statistics.mean([r["seconds_total"] for r in item["runs"]]), 3),
            }
        )

    summary["overall"] = {
        "total_runs": total_runs,
        "passed_runs": passed_runs,
        "pass_rate": round(passed_runs / total_runs, 4) if total_runs else 0.0,
        "mean_seconds": round(statistics.mean(durations), 3) if durations else None,
        "max_seconds": round(max(durations), 3) if durations else None,
        "field_completeness": round(statistics.mean(coverage_values), 6) if coverage_values else None,
        "failures": [
            {
                "case": item["case"],
                "run": r["run"],
                "failed_steps": [k for k, v in r["steps"].items() if v["rc"] != 0],
                "notes": {k: v["note"] for k, v in r["steps"].items() if v["rc"] != 0},
            }
            for item in results
            if item.get("runs")
            for r in item["runs"]
            if not r["ok"]
        ],
    }

    robustness = run_robustness_regressions()
    summary["overall"]["robustness_total"] = len(robustness)
    summary["overall"]["robustness_passed"] = sum(1 for r in robustness if r["ok"])
    summary["overall"]["robustness_failures"] = [r["name"] for r in robustness if not r["ok"]]
    report = {"summary": summary, "details": results, "robustness_regressions": robustness}
    Path(args.report).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary["overall"], ensure_ascii=False))
    for item in summary["cases"]:
        print(json.dumps(item, ensure_ascii=False))
    print(json.dumps({"robustness_passed": summary["overall"]["robustness_passed"],
                      "robustness_total": summary["overall"]["robustness_total"],
                      "robustness_failures": summary["overall"]["robustness_failures"]}, ensure_ascii=False))
    if auto_fixtures is not None:
        shutil.rmtree(auto_fixtures, ignore_errors=True)
    return 0 if summary["overall"]["pass_rate"] == 1.0 and not summary["overall"]["robustness_failures"] else 1


if __name__ == "__main__":
    raise SystemExit(main())