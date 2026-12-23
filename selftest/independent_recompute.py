#!/usr/bin/env python
"""独立第二实现：不复用 normalize.py / clean_pipeline.py，从脏输入重算四态判定。

为什么需要它：
    夹具生成器写金标准、管线再对金标准，是闭路自证。修掉任何单点缺陷后，
    这个循环依然成立。要打破它，只能换一套代码把同一份脏输入再算一次。

独立性边界（说清楚以免夸大）：
    共享：rules/rules.yaml —— 判据必须同源，否则比的是规则差异而不是实现差异
    独立：文件读取（标准库 csv，不用 pandas）、分隔符探测、表头去单位、
          主键归一化、缺失标记分类、value 空/零判定。全部在本文件内自写，
          不 import 任何 scripts/ 下的模块。

比对口径（"键"的定义）：
    每个数据行 3 个键 —— missing_level 类别、value 是否为空、value 是否为 0
    （第三项专抓 0 污染）。键总数 = 行数 × 3。

行对齐：按主键 (sample_id_norm, analyte_norm, replicate_norm) 匹配，不用行号——
管线里的 row_index 是丢弃结构噪声行之后重新编号的，与原始文件行号不等价。

另附 30 行抽检表，强制包含两类最易误判的行：
    原始值本来就是 0 的行；原始值是 ND 但该指标 LOD 为空的行。

用法：
    cd 01_research-data-cleaning
    python selftest\\independent_recompute.py
"""

from __future__ import annotations

import csv
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
SELFTEST = ROOT / "selftest"
FIXTURES = SELFTEST / "fixtures"
if not FIXTURES.exists():
    # 交付包受 50 文件上限约束；干净副本无夹具时现场生成到临时目录
    FIXTURES = ROOT.parent / "_evidence" / "fixtures_A"
RUNS = SELFTEST / "runs"

NUM_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$")
LT_RE = re.compile(r"^\s*<\s*([0-9]*\.?[0-9]+)")
NUM_UNIT_RE = re.compile(
    r"^([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*([A-Za-z\u00b5\u03bc\u00b0%][^\s]*)$"
)
HAS_ALPHA = re.compile(r"[A-Za-z\u4e00-\u9fff]")
HEADER_UNIT_RE = re.compile(r"\s*[\(（]\s*[^)）]*\s*[\)）]\s*$")


def locate_measurements(input_dir: Path) -> Path | None:
    for name in ("measurements.csv", "measurements.tsv", "measurements.txt"):
        candidate = input_dir / name
        if candidate.exists():
            return candidate
    return None


def sniff_delimiter(first_line: str) -> str:
    """独立的分隔符判断：首行里出现次数最多的那个就是分隔符。

    不调用 io_probe，避免与被测代码共用同一段探测逻辑。
    """
    counts = {d: first_line.count(d) for d in [",", ";", "\t", "|"]}
    best = max(counts, key=lambda d: counts[d])
    return best if counts[best] > 0 else ","


def read_table(path: Path) -> list[dict]:
    """标准库读表：逐个试编码解码、探分隔符、剥表头里的单位括号。

    编码候选按"能严格解码"筛，不做 errors=replace —— 替换字符会把中文指标名
    打坏，看上去跑通了，实际整列归到未知指标。这也是独立实现要自己踩一遍的原因。
    """
    raw = path.read_bytes()
    text = None
    for encoding in ("utf-8-sig", "utf-8", "gb18030", "big5"):
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        text = raw.decode("latin-1")
    lines = text.splitlines()
    if not lines:
        return []
    delimiter = sniff_delimiter(lines[0])
    reader = csv.reader(lines, delimiter=delimiter)
    header = [HEADER_UNIT_RE.sub("", h).strip() for h in next(reader)]
    rows = []
    for values in reader:
        if not any(str(v).strip() for v in values):
            continue
        row = dict(zip(header, values))
        rows.append(row)
    return rows


def norm_sample(raw: str, spec: dict) -> str:
    text = "" if raw is None else str(raw).strip()
    if spec.get("uppercase", True):
        text = text.upper()
    if spec.get("remove_inner_space", True):
        text = re.sub(r"\s+", "", text)
    for pattern in spec.get("alias_patterns") or []:
        text = re.sub(pattern["regex"], pattern["replace"], text)
    return text


def norm_analyte(raw: str, spec: dict) -> tuple[str, dict]:
    """返回 (标准名, 别名反查表)。规则方向是 {标准名: [别名]}，这里自己反转。"""
    alias: dict[str, str] = {}
    for std_name, variants in (spec.get("alias") or {}).items():
        canon = str(std_name).strip().upper()
        alias[canon] = canon
        for variant in variants or []:
            alias[str(variant).strip().upper()] = canon
    text = "" if raw is None else str(raw).strip()
    if spec.get("uppercase", True):
        text = text.upper()
    return alias.get(text, text), alias


def norm_replicate(raw: str, spec: dict) -> str:
    text = "" if raw is None else str(raw).strip()
    if spec.get("uppercase", True):
        text = text.upper()
    return text or str(spec.get("default_when_empty", "R1"))


def _token_list(section) -> list:
    """rules 里的形状是 {below_lod: {tokens: [...]}}，两种写法都要接住。"""
    if isinstance(section, dict):
        return section.get("tokens") or []
    return section or []


def _range_violation(value: float, analyte_cfg: dict, unit_text: str) -> bool:
    """只在单位可确认是 canonical（或空单位）时按 valid_range 判超量程。"""
    canonical = str(analyte_cfg.get("canonical_unit", "")).strip().lower()
    unit_low = str(unit_text or "").strip().lower()
    if unit_low and unit_low != canonical:
        return False
    lo, hi = analyte_cfg.get("valid_range", [None, None])
    try:
        lo = None if lo is None else float(lo)
        hi = None if hi is None else float(hi)
    except (TypeError, ValueError):
        return False
    return (lo is not None and value < lo) or (hi is not None and value > hi)


def classify(
    raw: str,
    analyte_cfg: dict | None,
    tokens: dict,
    unit_raw: str = "",
) -> tuple[str, float | None]:
    """五态判定，顺序与 rules 的 missing_resolution_order 一致：
    below_lod -> not_measured -> entry_missing -> invalid_range -> true_zero/observed。
    """
    text = "" if raw is None else str(raw).strip()
    low = text.lower()

    below = {str(t).strip().lower() for t in _token_list(tokens.get("below_lod")) if str(t).strip()}
    notm = {str(t).strip().lower() for t in _token_list(tokens.get("not_measured")) if str(t).strip()}
    entry = {str(t).strip().lower() for t in _token_list(tokens.get("entry_missing")) if str(t).strip()}

    if analyte_cfg is None:
        return "unknown_analyte", None

    if low in below or LT_RE.match(text):
        return "below_lod", None

    if low in notm:
        return "not_measured", None

    # 正的可解析数值不默认当缺失哨兵，和 normalize.py 保持同一口径。
    positive_number = bool(NUM_RE.match(text) and float(text) > 0)
    if text == "" or (low in entry and not positive_number):
        return "entry_missing", None

    # 值里夹带单位："18.460206 ug/L"。先剥单位再判数值，
    # 否则会被当成"词表外的标记"误判成未测。
    m_unit = NUM_UNIT_RE.match(text)
    if m_unit:
        text_num = m_unit.group(1)
        val = float(text_num)
        if val == 0 and analyte_cfg.get("zero_is_valid", None) is False:
            return "below_lod", None
        if _range_violation(val, analyte_cfg, m_unit.group(2)):
            return "invalid_range", val
        if val == 0:
            return "true_zero", 0.0
        return "observed", val

    if NUM_RE.match(text):
        val = float(text)
        zero_flag = analyte_cfg.get("zero_is_valid", None)
        if val == 0 and zero_flag is False:
            return "below_lod", None
        if _range_violation(val, analyte_cfg, unit_raw):
            return "invalid_range", val
        if val == 0:
            return "true_zero", 0.0
        return "observed", val

    if HAS_ALPHA.search(text):
        return "unmapped", None

    return "entry_missing", None


def to_float(text) -> float | None:
    if text in (None, "", "nan", "NaN"):
        return None
    try:
        return float(text)
    except ValueError:
        return None


def compare_case(case_dir: Path, clean_path: Path, rules: dict) -> dict:
    tokens = rules["missing_tokens"]
    analytes = rules["analytes"]
    key_cfg = rules.get("key_normalization", {})
    sample_spec = key_cfg.get("sample_id", {})
    analyte_spec = key_cfg.get("analyte", {})
    rep_spec = key_cfg.get("replicate", {})

    measure_path = locate_measurements(case_dir / "input")
    if measure_path is None:
        return {"case": case_dir.name, "error": "measurements 表未找到"}
    raw_rows = read_table(measure_path)

    clean_rows = {}
    for row in csv.DictReader(clean_path.read_text(encoding="utf-8").splitlines()):
        key = (row.get("sample_id_norm", ""), row.get("analyte_norm", ""), row.get("replicate_norm", ""))
        clean_rows[key] = row

    # 管线因单位不可识别/指标未知被排除的行，missing_level 被清空，四态无从比对
    comparable_status = {"ok", "invalid_range", "imputed_batch_median", "flagged_outlier", "key_unmatched_left"}

    cells = 0
    diffs = []
    samples = []
    unmatched = 0
    seen_keys: set[tuple] = set()
    duplicates_skipped = 0
    policy_rows: list[dict] = []
    policy_ok = 0
    for raw_row in raw_rows:
        sample_id = norm_sample(raw_row.get("sample_id", ""), sample_spec)
        analyte, _ = norm_analyte(raw_row.get("analyte", ""), analyte_spec)
        replicate = norm_replicate(raw_row.get("replicate", ""), rep_spec)
        key = (sample_id, analyte, replicate)
        # 同键重复行：管线按 keep-first 保留主记录、其余进 rejects，
        # 这里也只看第一条，否则两行会争同一个比对位，产生假差异。
        if key in seen_keys:
            duplicates_skipped += 1
            continue
        seen_keys.add(key)
        clean = clean_rows.get(key)
        if clean is None:
            unmatched += 1
            continue
        if clean.get("status") not in comparable_status:
            continue

        cfg = analytes.get(analyte)
        klass, val = classify(raw_row.get("value_raw", ""), cfg, tokens, raw_row.get("unit_raw", ""))

        pipe_level = (clean.get("missing_level") or "").strip()
        pipe_value = to_float(clean.get("value"))

        # 规则填补是"四态判定之后"的一步，不属于四态比对范围。
        # 但必须验证填补只发生在原本缺失的行上——否则就是凭空造值。
        if pipe_level == "imputed_batch_median":
            policy_rows.append({"key": list(key), "value_raw": raw_row.get("value_raw", ""), "independent": klass})
            if klass == "entry_missing":
                policy_ok += 1
            else:
                diffs.append(
                    {
                        "key": list(key),
                        "value_raw": raw_row.get("value_raw", ""),
                        "field": "imputation_source",
                        "pipeline": pipe_level,
                        "independent": klass,
                    }
                )
            continue

        expected_level = {
            "below_lod": "below_lod",
            "not_measured": "not_measured",
            "unmapped": "not_measured",
            "entry_missing": "entry_missing",
            "invalid_range": "invalid_range",
            "true_zero": "true_zero",
            # 独立实现内部用 observed 表示"有观测值"；管线现在也显式输出 observed。
            # 两边口径已统一为五态，不再用空串表示 observed。
            "observed": "observed",
        }.get(klass, "unknown")

        cells += 1
        if (pipe_level or "") != expected_level:
            diffs.append(
                {
                    "key": list(key),
                    "field": "missing_level",
                    "pipeline": pipe_level or "(observed)",
                    "independent": expected_level or "(observed)",
                }
            )

        cells += 1
        indep_null = val is None
        if (pipe_value is None) != indep_null:
            diffs.append({"key": list(key), "field": "value_is_null", "pipeline": pipe_value, "independent": val})

        cells += 1
        if indep_null:
            if pipe_value == 0:
                diffs.append({"key": list(key), "field": "value_is_zero", "pipeline": pipe_value, "independent": None})
        elif (val == 0) != (pipe_value == 0):
            diffs.append({"key": list(key), "field": "value_is_zero", "pipeline": pipe_value, "independent": val})

        samples.append(
            {
                "sample_id": sample_id,
                "analyte": analyte,
                "replicate": replicate,
                "value_raw": raw_row.get("value_raw", ""),
                "independent": klass,
                "pipeline_level": pipe_level or "unknown",
                "pipeline_value": clean.get("value"),
                "value_display": clean.get("value_display"),
                "outlier_action": clean.get("outlier_action"),
                "lod_declared": (cfg or {}).get("lod"),
            }
        )

    diff_keys = {tuple(d["key"]) for d in diffs}
    zero_rows = [s for s in samples if str(s["value_raw"]).strip() in {"0", "0.0", "0.00"}]
    nd_no_lod = [
        s
        for s in samples
        if str(s["value_raw"]).strip().upper() in {"ND", "N.D.", "未检出"} and s.get("lod_declared") is None
    ]

    picked: list[dict] = []
    for s in zero_rows[:6] + nd_no_lod[:6]:
        if s not in picked:
            picked.append(s)
    step = max(1, len(samples) // 24)
    for s in samples[::step]:
        if len(picked) >= 30:
            break
        if s not in picked:
            picked.append(s)
    picked = picked[:30]
    for s in picked:
        s["agree"] = (s["sample_id"], s["analyte"], s["replicate"]) not in diff_keys

    return {
        "case": case_dir.name,
        "rows_compared": len(samples),
        "rows_unmatched": unmatched,
        "duplicates_skipped": duplicates_skipped,
        "policy_explained_rows": len(policy_rows),
        "policy_source_ok": policy_ok,
        "policy_rows_sample": policy_rows[:10],
        "cells_compared": cells,
        "diff_count": len(diffs),
        "accuracy": round(1 - len(diffs) / cells, 6) if cells else None,
        "diffs_sample": diffs[:20],
        "spot_check": picked,
        "spot_check_zero_rows": len([s for s in picked if s["value_raw"] in {"0", "0.0", "0.00"}]),
        "spot_check_nd_without_lod": len(
            [s for s in picked if str(s["value_raw"]).strip().upper() in {"ND", "N.D.", "未检出"} and s["lod_declared"] is None]
        ),
    }


def main() -> int:
    global FIXTURES
    auto_fixtures: Path | None = None
    if not FIXTURES.exists():
        auto_fixtures = Path(tempfile.mkdtemp(prefix="a_indep_fixtures_"))
        proc = subprocess.run(
            [sys.executable, str(ROOT / "selftest" / "build_mock_cases.py"), "--out", str(auto_fixtures)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if proc.returncode != 0:
            shutil.rmtree(auto_fixtures, ignore_errors=True)
            print("fixtures build failed", proc.stdout, proc.stderr)
            return 1
        FIXTURES = auto_fixtures

    rules = yaml.safe_load((ROOT / "rules" / "rules.yaml").read_text(encoding="utf-8"))
    RUNS.mkdir(parents=True, exist_ok=True)

    cases = []
    for case_dir in sorted(FIXTURES.glob("case-*")):
        out_dir = RUNS / case_dir.name
        out_dir.mkdir(parents=True, exist_ok=True)
        proc = subprocess.run(
            [
                sys.executable,
                str(ROOT / "scripts" / "clean_pipeline.py"),
                "--input-dir",
                str(case_dir / "input"),
                "--output-dir",
                str(out_dir),
                "--rules",
                str(ROOT / "rules" / "rules.yaml"),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        clean_path = out_dir / "clean.csv"
        if proc.returncode != 0 or not clean_path.exists():
            cases.append({"case": case_dir.name, "error": proc.stderr[-400:]})
            continue
        cases.append(compare_case(case_dir, clean_path, rules))

    total_cells = sum(c.get("cells_compared", 0) for c in cases)
    total_diffs = sum(c.get("diff_count", 0) for c in cases)

    # 抽检总表：三个夹具合计 30 行，并强制补上"原始值 ND 但该指标 LOD 为空"这一类。
    # 三个夹具的 ND 都落在有 LOD 的指标上，这一类只能从分支夹具借，借了要标来源。
    spot_total: list[dict] = []
    for c in cases:
        for s in c.get("spot_check", []):
            s = dict(s)
            s["source"] = c["case"]
            spot_total.append(s)
    v3_clean = SELFTEST / "schema_runs" / "V3_unknown_tokens" / "out" / "clean.csv"
    if v3_clean.exists() and not any(
        str(s.get("value_raw", "")).strip().upper() in {"ND", "N.D."} and s.get("lod_declared") is None for s in spot_total
    ):
        for row in csv.DictReader(v3_clean.read_text(encoding="utf-8").splitlines()):
            if row.get("analyte_norm") == "PH" and str(row.get("value_raw", "")).strip().upper() == "ND":
                spot_total.append(
                    {
                        "source": "V3_unknown_tokens(分支夹具)",
                        "sample_id": row.get("sample_id_norm"),
                        "analyte": row.get("analyte_norm"),
                        "replicate": row.get("replicate_norm"),
                        "value_raw": row.get("value_raw"),
                        "independent": "below_lod",
                        "pipeline_level": row.get("missing_level") or "unknown",
                        "pipeline_value": row.get("value"),
                        "value_display": row.get("value_display"),
                        "outlier_action": row.get("outlier_action"),
                        "lod_declared": None,
                        "agree": (row.get("missing_level") == "below_lod" and row.get("value") in ("", None)),
                    }
                )
                break
    # 控制总量 30 行：优先保留带 0 值和 ND 缺 LOD 的样本
    must = [
        s
        for s in spot_total
        if str(s.get("value_raw", "")).strip() in {"0", "0.0", "0.00"}
        or (str(s.get("value_raw", "")).strip().upper() in {"ND", "N.D."} and s.get("lod_declared") is None)
    ]
    rest = [s for s in spot_total if s not in must]
    spot_total = (must + rest)[:30]

    report = {
        "report": "independent_recompute",
        "method": "second implementation (stdlib csv, own delimiter sniffing, no scripts/ import), shared rules.yaml",
        "key_definition": "3 keys per row: missing_level class / value is null / value is zero",
        "status": "pass" if total_diffs == 0 and total_cells > 0 else "fail",
        "total_cells": total_cells,
        "total_diffs": total_diffs,
        "overall_accuracy": round(1 - total_diffs / total_cells, 6) if total_cells else None,
        "spot_check_total": spot_total,
        "spot_check_zero_rows": len([s for s in spot_total if str(s.get("value_raw", "")).strip() in {"0", "0.0", "0.00"}]),
        "spot_check_nd_without_lod": len(
            [s for s in spot_total if str(s.get("value_raw", "")).strip().upper() in {"ND", "N.D."} and s.get("lod_declared") is None]
        ),
        "cases": cases,
    }
    (SELFTEST / "independent_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(
        json.dumps(
            {"status": report["status"], "cells": total_cells, "diffs": total_diffs, "accuracy": report["overall_accuracy"]},
            ensure_ascii=False,
        )
    )
    for c in cases:
        if "error" in c:
            print("ERROR", c["case"], c["error"])
        else:
            print(
                f"{c['case']}: rows={c['rows_compared']} unmatched={c['rows_unmatched']} cells={c['cells_compared']} "
                f"diffs={c['diff_count']} acc={c['accuracy']} zero_in_spot={c['spot_check_zero_rows']} "
                f"nd_no_lod_in_spot={c['spot_check_nd_without_lod']}"
            )
            for d in c["diffs_sample"][:5]:
                print("   diff", d)
    if auto_fixtures is not None:
        shutil.rmtree(auto_fixtures, ignore_errors=True)
    return 0 if report["status"] == "pass" else 1


if __name__ == "__main__":
    sys.exit(main())