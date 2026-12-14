"""naive 基线：模拟"基础 Agent 的通用做法"，用于同输入对比。

刻意保留的典型缺陷（不是实现失误，而是被对比对象）：
1. 默认 UTF-8 + 逗号读文件，编码/分隔符一变就读错或读空；
2. 所有缺失一视同仁，用整列均值填补；
3. "<LOD" / "ND" / "-999" 转不成数值就一起当缺失，四级缺失被压成一级；
4. 单位不换算，直接把原始数字当标准单位值；
5. 用"整行完全相同"判断重复，近似重复留在表里；
6. 不做主键归一化、不做跨表对齐；
7. 不生成质量报告，因此也没有"报告与结果表一致"的可能。

用法：
    python baseline_naive.py --input-dir <目录> --output-dir <目录>
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pandas as pd


def run(input_dir: Path, output_dir: Path) -> dict:
    output_dir.mkdir(parents=True, exist_ok=True)
    notes: dict = {"approach": "naive", "steps": []}
    meas_path = input_dir / "measurements.csv"

    if not meas_path.exists():
        for alt in ["measurements.tsv"]:
            if (input_dir / alt).exists():
                meas_path = input_dir / alt
                break

    try:
        df = pd.read_csv(meas_path, dtype=str, keep_default_na=False, encoding="utf-8")
        notes["steps"].append({"step": "read", "encoding": "utf-8", "ok": True})
    except (UnicodeDecodeError, pd.errors.ParserError) as exc:
        notes["steps"].append({"step": "read", "encoding": "utf-8", "ok": False, "error": str(exc)})
        try:
            df = pd.read_csv(meas_path, dtype=str, keep_default_na=False, encoding="gb18030")
            notes["steps"].append({"step": "read_retry", "encoding": "gb18030", "ok": True})
        except (UnicodeDecodeError, pd.errors.ParserError) as exc2:
            df = pd.DataFrame(columns=["sample_id", "analyte", "replicate", "value_raw", "unit_raw"])
            notes["steps"].append({"step": "read_retry", "ok": False, "error": str(exc2)})

    if df.empty:
        pd.DataFrame(columns=["sample_id", "analyte", "value", "replicate"]).to_csv(
            output_dir / "baseline_clean.csv", index=False, encoding="utf-8"
        )
        notes["rows_out"] = 0
        (output_dir / "baseline_notes.json").write_text(
            json.dumps(notes, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return notes

    df.columns = [str(c).strip() for c in df.columns]
    # 整行去重
    before = len(df)
    df = df.drop_duplicates()
    notes["steps"].append({"step": "drop_duplicates_full_row", "dropped": before - len(df)})

    # 缺失 -> 数值 -> 均值填补
    df["value"] = pd.to_numeric(df["value_raw"], errors="coerce")
    na_count = int(df["value"].isna().sum())
    mean_value = df["value"].mean()
    if pd.notna(mean_value):
        df["value"] = df["value"].fillna(mean_value)
    notes["steps"].append(
        {"step": "mean_impute", "imputed": na_count, "fill_value": None if pd.isna(mean_value) else float(mean_value)}
    )

    out = df[["sample_id", "analyte", "replicate", "value", "unit_raw"]].copy()
    out = out.rename(columns={"unit_raw": "unit_raw_ignored"})
    out.to_csv(output_dir / "baseline_clean.csv", index=False, encoding="utf-8")

    notes["rows_in"] = before
    notes["rows_out"] = len(out)
    notes["report_generated"] = False
    (output_dir / "baseline_notes.json").write_text(
        json.dumps(notes, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return notes


def main() -> int:
    parser = argparse.ArgumentParser(description="naive 基线清洗")
    parser.add_argument("--input-dir", required=True)
    parser.add_argument("--output-dir", required=True)
    args = parser.parse_args()
    notes = run(Path(args.input_dir), Path(args.output_dir))
    print(json.dumps({"rows_out": notes.get("rows_out", 0)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())