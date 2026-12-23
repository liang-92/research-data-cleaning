"""无金标准运行验证。

输入约定 "There is no promised quality-gold.md runtime file"，运行结果不能让包外真值文件成为依赖；主链路兜底检查如下：
故障溯源。所以主链路绝不能依赖任何 gold/truth 文件：读不到就必须跳过，不能崩。

本脚本做两件事：
  1) 静态扫描 scripts/ 目录，确认没有任何一处读 _golden / gold / clean_truth；
  2) 把案例输入复制到临时目录（不含 _golden），实跑主链路，断言 result.json 与
     clean.csv 照常产出、行数大于 0。

用法（包根目录）：
    python selftest/goldless_run.py [--json-out selftest/goldless_report.json]
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
FIXTURES = ROOT.parent / "_evidence" / "fixtures_A"
TMP = HERE / "goldless_tmp"
PY = sys.executable
PIPELINE = ROOT / "scripts" / "clean_pipeline.py"
RULES = ROOT / "rules" / "rules.yaml"

GOLD_PATTERNS = [
    re.compile(r"_golden"),
    re.compile(r"clean_truth"),
    re.compile(r"quality-gold"),
    re.compile(r"golden"),
]


def scan_scripts() -> list[dict]:
    hits = []
    for path in sorted((ROOT / "scripts").glob("*.py")):
        text = path.read_text(encoding="utf-8")
        for lineno, line in enumerate(text.splitlines(), 1):
            if line.strip().startswith("#"):
                continue
            for pat in GOLD_PATTERNS:
                if pat.search(line):
                    hits.append({"file": path.name, "line": lineno, "text": line.strip()[:120]})
                    break
    return hits


def pick_case(base: Path | None = None) -> Path | None:
    base = base or FIXTURES
    if not base.exists():
        return None
    for candidate in sorted(base.iterdir()):
        if candidate.is_dir() and (candidate / "input").is_dir():
            return candidate
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--json-out", default=None)
    args = parser.parse_args(argv)

    hits = scan_scripts()
    case = pick_case()
    tmp_fixtures: Path | None = None
    if case is None:
        # 干净解压目录没有夹具时现场生成到临时目录，保证不依赖旧工作区路径。
        tmp_fixtures = Path(tempfile.mkdtemp(prefix="a_goldless_fixtures_"))
        subprocess.run(
            [PY, str(HERE / "build_mock_cases.py"), "--out", str(tmp_fixtures)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        case = pick_case(tmp_fixtures)

    run_info: dict = {"case": None, "status": None, "rows": None, "result_exists": False}
    if case is not None:
        if TMP.exists():
            shutil.rmtree(TMP)
        src = case / "input"
        dst = TMP / "input"
        shutil.copytree(src, dst)
        # 显式确认临时目录里没有任何金标准文件
        gold_left = [p.name for p in dst.rglob("*") if "gold" in p.name.lower() or "truth" in p.name.lower()]
        out = TMP / "out"
        proc = subprocess.run(
            [PY, str(PIPELINE), "--input-dir", str(dst), "--output-dir", str(out), "--rules", str(RULES)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        result_path = out / "result.json"
        result = json.loads(result_path.read_text(encoding="utf-8")) if result_path.exists() else {}
        clean_path = out / "clean.csv"
        rows = len(clean_path.read_text(encoding="utf-8").splitlines()) - 1 if clean_path.exists() else 0
        run_info = {
            "case": case.name,
            "gold_files_in_copy": gold_left,
            "returncode": proc.returncode,
            "status": result.get("status"),
            "rows": rows,
            "result_exists": result_path.exists(),
            "columns": len(result.get("columns", [])),
            "log_tail": proc.stdout.strip()[-200:],
        }

    checks = [
        {
            "id": "G1",
            "name": "主链路代码不引用任何 gold/truth 文件",
            "pass": len(hits) == 0,
            "evidence": hits[:10],
        },
        {
            "id": "G2",
            "name": "无金标准目录下实跑，result.json 与 clean.csv 照常产出",
            "pass": bool(run_info.get("result_exists"))
            and run_info.get("status") in {"ok", "partial"}
            and (run_info.get("rows") or 0) > 0,
            "evidence": run_info,
        },
    ]
    passed = sum(1 for c in checks if c["pass"])
    report = {"checks": checks, "passed": passed, "total": len(checks)}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if tmp_fixtures is not None:
        shutil.rmtree(tmp_fixtures, ignore_errors=True)
    return 0 if passed == len(checks) else 1


if __name__ == "__main__":
    sys.exit(main())