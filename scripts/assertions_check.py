"""把 SKILL.md 里的绝对断言逐条落成可执行检查。

背景：文档与实现不符已经出现过三次（xlsx 分支、n>5000 跳过、无 register 仍产 batch 列），
每次都是人肉读出来的。三次同类问题之后还靠人眼抓，第四次一定还会有，而且会出现在提交之后。
所以这里把"不产出 / 仅 / 必须 / 一律"这类断言抽成机器可查的条目：
每条断言绑定一个检查函数，任一为假即视为文档说谎。

用法：python scripts/assertions_check.py [--json-out assertions.json]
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
TMP = ROOT / "selftest" / "_assert_runs"

SIX_LEVELS = {"observed", "true_zero", "below_lod", "not_measured", "entry_missing", "unknown", "invalid_range"}


def _run(csv_text: str, extra: dict[str, str] | None = None, flags: list[str] | None = None) -> dict:
    d = TMP / f"c{len(list(TMP.glob('c*'))) if TMP.exists() else 0}"
    if d.exists():
        shutil.rmtree(d)
    (d / "input").mkdir(parents=True)
    (d / "input" / "measurements.csv").write_text(csv_text, encoding="utf-8")
    for fn, txt in (extra or {}).items():
        (d / "input" / fn).write_text(txt, encoding="utf-8")
    out = d / "out"
    cmd = [
        PY,
        str(ROOT / "scripts" / "clean_pipeline.py"),
        "--input-dir", str(d / "input"),
        "--output-dir", str(out),
        "--rules", str(ROOT / "rules" / "rules.yaml"),
        *(flags or []),
    ]
    subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    res_p = out / "result.json"
    res = json.loads(res_p.read_text(encoding="utf-8")) if res_p.exists() else {}
    clean_p = out / "clean.csv"
    header = clean_p.read_text(encoding="utf-8").splitlines()[0].split(",") if clean_p.exists() else []
    body = clean_p.read_text(encoding="utf-8").splitlines()[1:] if clean_p.exists() else []
    return {"result": res, "header": [h.strip() for h in header], "rows": body, "out": out}


def check_no_batch_without_register() -> dict:
    r = _run(
        "sample_id,analyte,value_raw,unit_raw,batch,matrix,site,lab\n"
        "S-1,COD,12.5,mg/L,,,, \nS-2,COD,13.1,mg/L,,,,\n"
    )
    absent = [c for c in ("batch", "matrix", "site", "lab") if c in r["header"]]
    return {"ok": not absent, "detail": f"空登记列仍在 clean.csv: {absent}" if absent else "四列均未产出"}


def check_keep_batch_when_has_value() -> dict:
    r = _run(
        "sample_id,analyte,value_raw,unit_raw,batch\n"
        "S-1,COD,12.5,mg/L,B03\nS-2,COD,13.1,mg/L,B03\n"
    )
    kept = "batch" in r["header"]
    return {"ok": kept, "detail": "源表 batch 有值，已保留" if kept else "源表 batch 有值却被按列名删除"}


def check_no_stat_lower_by_default() -> dict:
    r = _run("sample_id,analyte,value_raw,unit_raw\nS-1,COD,<0.5,mg/L\nS-2,COD,12.5,mg/L\n")
    bad = [c for c in r["header"] if c.startswith("value_stat_lower")]
    return {"ok": not bad, "detail": f"默认产出左截断替代列: {bad}" if bad else "默认不产出"}


def check_missing_level_enum() -> dict:
    r = _run("sample_id,analyte,value_raw,unit_raw\nS-1,COD,<0.5,mg/L\nS-2,COD,NA,mg/L\nS-3,COD,0,mg/L\n")
    idx = r["header"].index("missing_level") if "missing_level" in r["header"] else -1
    if idx < 0:
        return {"ok": False, "detail": "clean.csv 无 missing_level 列"}
    seen = set()
    for line in r["rows"]:
        cells = line.split(",")
        if idx < len(cells):
            seen.add(cells[idx].strip())
    bad = seen - SIX_LEVELS
    return {"ok": not bad, "detail": f"越界取值: {sorted(bad)}" if bad else f"取值 {sorted(seen)} 均在七态内"}


def check_status_enum() -> dict:
    r = _run("sample_id,analyte,value_raw,unit_raw\nS-1,COD,12.5,mg/L\n")
    st = r["result"].get("status")
    return {"ok": st in {"ok", "partial", "failed"}, "detail": f"status={st}"}


def check_utf16_readable() -> dict:
    body = "sample_id,analyte,value_raw,unit_raw\nS-1,COD,12.5,mg/L\nS-2,COD,13.1,mg/L\n"
    details = {}
    ok_all = True
    for label, payload in (
        ("bom", b"\xff\xfe" + body.encode("utf-16-le")),
        ("nobom", body.encode("utf-16-le")),
    ):
        d = TMP / f"utf16_{label}"
        if d.exists():
            shutil.rmtree(d)
        (d / "input").mkdir(parents=True)
        (d / "input" / "measurements.csv").write_bytes(payload)
        out = d / "out"
        subprocess.run(
            [PY, str(ROOT / "scripts" / "clean_pipeline.py"), "--input-dir", str(d / "input"), "--output-dir", str(out), "--rules", str(ROOT / "rules" / "rules.yaml")],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        res = json.loads((out / "result.json").read_text(encoding="utf-8"))
        n = (res.get("rows") or {}).get("output_rows", 0)
        ok = res.get("status") in {"ok", "partial"} and n == 2
        ok_all = ok_all and ok
        details[label] = f"status={res.get('status')} rows={n}"
    return {"ok": ok_all, "detail": details}


def check_conservative_default_on() -> dict:
    r = _run("sample_id,analyte,value_raw,unit_raw\nS-1,COD,12.5,mg/L\n")
    cm = r["result"].get("conservative_mode") or {}
    return {"ok": cm.get("enabled") is True, "detail": f"enabled={cm.get('enabled')}"}


def check_review_implies_partial() -> dict:
    rep = ROOT / "selftest" / "confidence_report.json"
    if not rep.exists():
        return {"ok": False, "detail": "缺 selftest/confidence_report.json，先跑 selftest/confidence_sweep.py"}
    data = json.loads(rep.read_text(encoding="utf-8"))
    bad = [c for c in data.get("checks", []) if not c.get("review_implies_partial")]
    return {"ok": not bad, "detail": "三点均满足" if not bad else f"违反: {bad}"}


CHECKS = {
    "no_batch_without_register": check_no_batch_without_register,
    "keep_batch_when_has_value": check_keep_batch_when_has_value,
    "no_stat_lower_by_default": check_no_stat_lower_by_default,
    "missing_level_enum": check_missing_level_enum,
    "status_enum": check_status_enum,
    "utf16_readable": check_utf16_readable,
    "conservative_default_on": check_conservative_default_on,
    "review_implies_partial": check_review_implies_partial,
}

# 断言清单：claim 必须与 SKILL.md 的字面表述对得上，id 稳定，便于使用者逐条核。
ASSERTIONS = [
    {"id": "AS-1", "claim": "登记表缺失时跳过对齐、不产出 batch 列（且不得按列名删有值列）", "checks": ["no_batch_without_register", "keep_batch_when_has_value"]},
    {"id": "AS-2", "claim": "value_stat_lower 默认不产出，只有 --emit-stat-lower 才产出", "checks": ["no_stat_lower_by_default"]},
    {"id": "AS-3", "claim": "missing_level 只取七态（含 invalid_range），不得用空串顶替", "checks": ["missing_level_enum"]},
    {"id": "AS-4", "claim": "对外 status 只用 ok / partial / failed 三值", "checks": ["status_enum"]},
    {"id": "AS-5", "claim": "UTF-16 文本表（含/不含 BOM）可正常清洗，不被 NUL 守卫误杀", "checks": ["utf16_readable"]},
    {"id": "AS-6", "claim": "保守模式默认开启", "checks": ["conservative_default_on"]},
    {"id": "AS-7", "claim": "requires_review 非空时 status 必须为 partial", "checks": ["review_implies_partial"]},
]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json-out", default=None)
    args = ap.parse_args(argv)

    if TMP.exists():
        shutil.rmtree(TMP)
    TMP.mkdir(parents=True)

    results: list[dict] = []
    for a in ASSERTIONS:
        detail = {}
        ok = True
        for name in a["checks"]:
            fn = CHECKS.get(name)
            if fn is None:
                detail[name] = {"ok": False, "detail": "未实现的检查器"}
                ok = False
                continue
            r = fn()
            detail[name] = r
            ok = ok and bool(r.get("ok"))
        results.append({"id": a["id"], "claim": a["claim"], "ok": ok, "detail": detail})

    failed = [r["id"] for r in results if not r["ok"]]
    report = {
        "report": "assertions",
        "what": "SKILL.md 的绝对断言与实现逐条对账",
        "total": len(results),
        "failed": failed,
        "status": "pass" if not failed else "fail",
        "assertions": results,
    }
    if args.json_out:
        (ROOT / args.json_out).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    for r in results:
        print(f"[{'PASS' if r['ok'] else 'FAIL'}] {r['id']} {r['claim']}")
    print(json.dumps({"status": report["status"], "total": report["total"], "failed": failed}, ensure_ascii=False))
    shutil.rmtree(TMP, ignore_errors=True)
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())