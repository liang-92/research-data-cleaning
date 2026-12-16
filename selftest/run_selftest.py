"""题 A 自测执行器：三个夹具 × 三次，输出 test_report.json。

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


def main() -> int:
    parser = argparse.ArgumentParser(description="题 A 自测")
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

    report = {"summary": summary, "details": results}
    Path(args.report).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary["overall"], ensure_ascii=False))
    for item in summary["cases"]:
        print(json.dumps(item, ensure_ascii=False))
    if auto_fixtures is not None:
        shutil.rmtree(auto_fixtures, ignore_errors=True)
    return 0 if summary["overall"]["pass_rate"] == 1.0 else 1


if __name__ == "__main__":
    raise SystemExit(main())