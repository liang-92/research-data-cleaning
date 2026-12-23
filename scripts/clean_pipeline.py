"""科研数据清洗主流程。

用法：
    python clean_pipeline.py --input-dir <目录> --output-dir <目录> [--rules rules.yaml]

输入目录须含 measurements.* 与 lab_register.*，可选 case.json / task.md。
输出：clean.csv / rejects.csv / qc_report.json / schema.json / manifest.json /
      run.jsonl / result.json / rules_snapshot.yaml

执行顺序固定，每步都写 run.jsonl；任一步异常不会中断后续可独立完成的步骤，
最终由 consistency_check 决定 result.json 的 status。
"""

from __future__ import annotations

import argparse
import datetime as dt
import os
import hashlib
import json
import platform
import re
import shutil
import sys
import traceback
from pathlib import Path

import pandas as pd
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))

from contract_guard import complete_result, validate_result  # noqa: E402
from io_probe import probe_file, read_table  # noqa: E402
from input_probe import probe_inputs  # noqa: E402
from normalize import (  # noqa: E402
    absorb_input_rules,
    canonicalize_unit,
    convert_unit,
    fmt_float,
    normalize_alias_token,
    parse_date,
    parse_value,
    resolve_unit,
)
from schema_map import apply_mapping, map_columns  # noqa: E402

STATUS_PRIORITY = [
    "excluded_unit",
    "unmapped_analyte",
    "invalid_range",
    "imputed_batch_median",
    "flagged_outlier",
    "key_unmatched_left",
    "ok",
]

HEADER_UNIT_RE = None  # 延迟编译，避免在模块导入期引入正则依赖

# pandas 对"同一列里数值和文本混着"的推断结果。mixed-integer 是 int+str，
# mixed-integer-float 是 int/float+str；三种都要按混合列处理。
_MIXED_KINDS = {"mixed", "mixed-integer", "mixed-integer-float"}


class ColumnTypeError(TypeError):
    """列内混有数值与文本、无法直接比较时抛的可读错误。

    原生报错是 "'<' not supported between instances of 'str' and 'float'"，不带列名，
    读者只能去翻 traceback。这里把列名、样例值和处置办法写进消息，顶层再落成
    finding.code = mixed_dtype_comparison，做到"报错可读、不静默跳过"。
    """

    def __init__(self, column: str, detail: str = "", samples: list | None = None) -> None:
        self.column = column
        self.samples = list(samples or [])
        msg = f"列 {column!r} 同时含数值与文本，无法直接比较"
        if detail:
            msg += f"（{detail}）"
        if self.samples:
            msg += f"；样例：{self.samples[:3]}"
        msg += "。处置：数值比较走 coerce_numeric()，文本比较走 astype(str)"
        super().__init__(msg)


def column_kind(series) -> str:
    """返回 pandas 对列内取值的种类推断；推断失败返回 unknown，本身不抛。"""
    try:
        return pd.api.types.infer_dtype(series, skipna=True)
    except Exception:  # noqa: BLE001 - 推断失败不该影响主流程
        return "unknown"


def is_mixed_column(series) -> bool:
    """列里同时出现数值与文本时为 True；缺失值不参与判定。"""
    return isinstance(series, pd.Series) and column_kind(series) in _MIXED_KINDS


def _numeric_text(value) -> str:
    """单元格归一成可解析的数值文本：去空白、全角数字转半角、去千分位逗号。"""
    if value is None:
        return ""
    if isinstance(value, float) and value != value:
        return ""
    text = str(value).strip()
    text = text.translate(str.maketrans("０１２３４５６７８９", "0123456789"))
    text = text.replace("，", ",").replace("．", ".")
    digits = text.replace(",", "").replace(".", "").replace("-", "").replace("+", "")
    if "," in text and digits.isdigit():
        text = text.replace(",", "")
    return text


def _is_blank_cell(value) -> bool:
    """空白格（None/NaN/空串/"nan"/"None"）不算"被转成缺失"，它们本来就没有值。"""
    if value is None:
        return True
    try:
        if pd.isna(value):
            return True
    except (TypeError, ValueError):
        pass
    return str(value).strip().lower() in {"", "nan", "none", "null", "nat"}


def coerce_numeric(series, column: str = "", *, context: str = "") -> tuple[pd.Series, int]:
    """把可能混杂 数值/文本/空值 的列转成 float64，并回报"有值但不是数字"的格数。

    混合列先按文本归一（全角数字、千分位逗号、首尾空白）再转；仍不是数字、且原本
    不是空白格的，计入 coerced。空白格不计——它们本来就没有值，不该算成类型问题。
    计数由调用方写进报告，说明"这几格没参与统计"，绝不静默当 0。
    """
    s = series if isinstance(series, pd.Series) else pd.Series(series)
    if is_mixed_column(s):
        text = s.map(_numeric_text).replace({"": None})
        numeric = pd.to_numeric(text, errors="coerce")
    else:
        numeric = pd.to_numeric(s, errors="coerce")
    coerced = 0
    try:
        for raw, num in zip(s.to_list(), numeric.to_list()):
            if pd.isna(num) and not _is_blank_cell(raw):
                coerced += 1
    except Exception:  # noqa: BLE001 - 统计失败只影响计数，不影响数值列本身
        coerced = 0
    return numeric.astype(float), coerced


def text_series(series) -> pd.Series:
    """把任意列归一成"纯文本、缺失为空串"的 Series。

    pandas 3 的 str dtype 列里，缺失值经 astype(str) 仍是 NaN（float），
    2.2 则会变成 "nan" 字符串。这类 NaN 混进 set()/sorted() 就会抛
    TypeError: '<' not supported between instances of 'float' and 'str'。
    统计"单位串有哪些""某列是否全空"之前必须先过这一层。
    """
    s = series if isinstance(series, pd.Series) else pd.Series(series)

    def _one(value) -> str:
        if value is None:
            return ""
        try:
            if pd.isna(value):
                return ""
        except (TypeError, ValueError):
            pass
        return str(value).strip()

    return s.map(_one)


def as_number(value, *, field: str, where: str, allow_none: bool = True) -> float | None:
    """规则文件里的数值字段统一转 float。

    YAML 里写成 "0.5"（带引号）时，字符串与 float 直接比较会抛
    TypeError: '<' not supported between instances of 'float' and 'str'。
    这里转不动就抛带分析物名与字段名的 ValueError，读者一眼知道该改哪一行。
    """
    if value is None:
        if allow_none:
            return None
        raise ValueError(f"规则 {where}.{field} 不能为空")
    if isinstance(value, bool):
        raise ValueError(f"规则 {where}.{field} 期望数值，实际是布尔值 {value!r}")
    try:
        return float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"规则 {where}.{field} 期望数值，实际是 {type(value).__name__}: {value!r}"
        ) from exc


def sort_by_keys(df: pd.DataFrame, keys: list[str], ascending: bool | list[bool] = True) -> pd.DataFrame:
    """按 keys 排序，键列先按 dtype 分支处理，避免混合列排序抛 TypeError。

    数值 / 布尔 / 时间列保持原样（缺失走 na_position），其余一律先转文本再比较：
    同一列里 float 与 str 混着时，排序内部的比较会抛
    "'<' not supported between instances of 'str' and 'float'"。
    """
    keys = [k for k in keys if k in df.columns]
    if not keys or df.empty:
        return df
    order_frame = pd.DataFrame({"__pos__": range(len(df))})
    for k in keys:
        col = df[k]
        if (
            pd.api.types.is_numeric_dtype(col)
            or pd.api.types.is_bool_dtype(col)
            or pd.api.types.is_datetime64_any_dtype(col)
        ):
            order_frame[k] = col.reset_index(drop=True)
        else:
            order_frame[k] = col.map(
                lambda v: "" if v is None or (isinstance(v, float) and v != v) else str(v)
            ).reset_index(drop=True)
    ordered = order_frame.sort_values(keys, ascending=ascending, kind="mergesort")
    return df.iloc[ordered["__pos__"].to_list()]


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


class RunLog:
    """JSONL 逐步日志；时间戳只写日志，不写 result.json。"""

    def __init__(self, path: Path):
        self.path = path
        self.rows: list[dict] = []

    def add(self, step: str, status: str, detail=None) -> None:
        row = {"ts": _now(), "step": step, "status": status, "detail": detail or {}}
        self.rows.append(row)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def split_header_unit(col: str) -> tuple[str, str | None]:
    """从列名里拆出单位，如 "COD (mg/L)" -> ("COD", "mg/L")。"""
    import re

    m = re.match(r"^\s*([^()\[\]]+?)\s*[\(\[]\s*([^\)\]]+?)\s*[\)\]]\s*$", str(col))
    if m:
        return m.group(1).strip(), m.group(2).strip()
    return str(col).strip(), None


def describe_case_keys(obj: dict) -> dict:
    """把 case.json 里的键原样回显成 {键名: 类型}，不做任何重命名。

    实际输入的键名可能一个都不认识。认不得也要列出来——这样使用者能看出
    "skill 确实读了输入、确实把看到的键摊开了"，而不是看起来像没读。
    """
    out = {}
    for k, v in obj.items():
        if isinstance(v, dict):
            out[str(k)] = "object"
        elif isinstance(v, list):
            out[str(k)] = f"array[{len(v)}]"
        elif isinstance(v, bool):
            out[str(k)] = "boolean"
        elif isinstance(v, (int, float)):
            out[str(k)] = "number"
        elif v is None:
            out[str(k)] = "null"
        else:
            out[str(k)] = "string"
    return out


def load_rules(path: Path) -> dict:
    with path.open("r", encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def build_input_inventory(frame: pd.DataFrame, extraction: dict, value_col: str = "value_raw") -> dict:
    """把这次真正读到的输入形态全量落盘，不依赖任何推断。

    目的：即使清洗规则判错，也能从 result.json 看出"确实读了输入、确实把不认识的
    token 列出来了"，而不是一份看起来像没读输入的结果。
    """
    if frame is None or frame.empty:
        return {"headers": [], "rows": 0, "columns": 0, "notes": "输入为空"}
    headers = [str(c) for c in frame.columns]
    columns = []
    for col in frame.columns:
        series = text_series(frame[col])
        tokens: dict[str, int] = {}
        for raw in series:
            if raw in ("", "nan", "None"):
                continue
            try:
                float(raw)
                continue
            except ValueError:
                pass
            tokens[raw] = tokens.get(raw, 0) + 1
        entry = {
            "name": str(col),
            "non_numeric_tokens": dict(sorted(tokens.items(), key=lambda kv: -kv[1])[:12]),
            "distinct_tokens": len(tokens),
            "empty_cells": int((series == "").sum()),
        }
        columns.append(entry)
    unit_col = next((c for c in frame.columns if str(c).lower() in {"unit_raw", "unit", "units"}), None)
    # pandas 3 的 str 列里，缺测单元格是 NaN（float）而不是 "nan"，
    # 直接 sorted() 会拿 float 和 str 比大小 -> TypeError。先过 text_series。
    units = sorted({v for v in text_series(frame[unit_col]).unique() if v and v != "nan"}) if unit_col else []
    return {
        "headers": headers,
        "header_count": len(headers),
        "rows": int(len(frame)),
        "columns": int(frame.shape[1]),
        "unit_column": str(unit_col) if unit_col else None,
        "unit_strings": units,
        "columns_detail": columns,
        "delimiter_check": extraction.get("delimiter_check"),
        "delimiter_override": next(
            (d.get("override") for d in (extraction.get("delimiter_check") or []) if d.get("override")), None
        ),
        "extraction_path": extraction.get("path"),
        "extraction_confidence": extraction.get("confidence"),
        "note": "表头与非数值 token 按原始输入统计，未经任何归一化；用于核对输入是否被真正读到",
    }


def norm_key(value: str, spec: dict, aliases: dict | None = None) -> str:
    text = "" if value is None else str(value)
    if spec.get("strip_whitespace", True):
        text = text.strip()
    if spec.get("remove_inner_space"):
        text = text.replace(" ", "").replace("\u3000", "")
    if spec.get("uppercase"):
        text = text.upper()
    for pattern in spec.get("alias_patterns", []) or []:
        import re

        new = re.sub(pattern["regex"], pattern["replace"], text, flags=re.IGNORECASE)
        if new != text:
            text = new
            break
    if aliases:
        text_norm = normalize_alias_token(text)
        for canon, variants in aliases.items():
            if isinstance(variants, str):
                variants = [variants]
            if text_norm == normalize_alias_token(canon) or text_norm in {normalize_alias_token(v) for v in (variants or [])}:
                return canon
    return text


def reconcile_quality_report(input_dir: Path, case: dict, clean_out: pd.DataFrame) -> dict:
    """把"质量报告里写的数"与"清洗表算出来的数"并排比对。

    实际输入的数据质量报告最后一页常有汇总数字，与清洗后的表未必一致——
    这是需要核对的一类常见不一致。声明值来源两种：
      1) input/quality_report.md 里的 markdown 表（analyte | metric | value）
      2) case.json 的 quality_report_claims（同结构 JSON）
    对不上的逐条列出，不静默。
    """
    claims: list[dict] = []
    # 混合列（数值+文本）里被 coerce 成缺失的格数，按列累计；>0 时写进返回值
    mixed_dtype_coerced: dict[str, int] = {}
    md_path = input_dir / "quality_report.md"
    if md_path.exists():
        for line in md_path.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if not s.startswith("|"):
                continue
            cells = [c.strip() for c in s.strip("|").split("|")]
            if len(cells) < 3 or cells[0].lower() in {"analyte", "指标", "---"} or set(cells[0]) <= {"-"}:
                continue
            claims.append({"analyte": cells[0], "metric": cells[1], "value": cells[2], "source": md_path.name})
    for item in case.get("quality_report_claims", []) or []:
        claims.append({**item, "source": "case.json"})

    def metric_value(analyte: str, metric: str) -> float | None:
        grp = clean_out[clean_out["analyte_norm"].astype(str).str.upper() == analyte.upper()]
        if grp.empty:
            return None
        # value 列在这里可能已经是数值文本（clean_out 写过 value_display 之后），
        # 也可能被调用方塞进字符串；统一走 coerce_numeric，混合列不静默当 0。
        numeric, coerced = coerce_numeric(grp["value"], "value", context="reconcile_quality_report")
        if coerced:
            mixed_dtype_coerced["value"] = mixed_dtype_coerced.get("value", 0) + coerced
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

    rows = []
    mismatches = []
    for claim in claims:
        try:
            stated = float(str(claim["value"]).replace(",", ""))
        except (TypeError, ValueError):
            rows.append({**claim, "computed": None, "match": None, "note": "声明值不是数字，跳过"})
            continue
        computed = metric_value(str(claim["analyte"]), str(claim["metric"]))
        if computed is None:
            rows.append({**claim, "computed": None, "match": False, "note": "指标或口径无法计算"})
            mismatches.append({**claim, "computed": None, "note": "指标或口径无法计算"})
            continue
        match = abs(computed - stated) <= max(1e-9, abs(stated) * 1e-6)
        rec = {
            "analyte": claim["analyte"],
            "metric": claim["metric"],
            "stated": stated,
            "computed": round(computed, 6),
            "diff": round(computed - stated, 6),
            "match": match,
            "source": claim["source"],
        }
        rows.append(rec)
        if not match:
            mismatches.append(rec)
    result = {
        "claims_found": len(claims),
        "checked": len(rows),
        "mismatch_count": len(mismatches),
        "rows": rows,
        "mismatches": mismatches,
        "note": "声明值来自质量报告，computed 来自清洗表；不一致不代表清洗错，但必须逐条解释",
    }
    # 为 0 时不写这个键：字段常驻会让每一次 result/qc 都多出一条无意义的漂移
    if any(v for v in mixed_dtype_coerced.values()):
        result["mixed_dtype_coerced"] = mixed_dtype_coerced
    return result


def _decision_cell(value) -> str:
    if value is None:
        return ""
    try:
        if pd.isna(value):
            return ""
    except (TypeError, ValueError):
        pass
    return str(value)


def build_cleaning_decisions(
    clean_out: pd.DataFrame,
    rejects: list[dict],
    probes: list[dict],
    schema_maps: list[dict],
    header_units: dict,
    raw_input_rows: int,
    key_conflicts: dict,
    date_stats: dict,
    unit_conv_counts: dict,
    outliers: dict,
    dup_groups: list[dict],
    approx_duplicate_groups: dict,
    dedup_status: str,
    similar_diff_batch: int,
    dedup_key: list[str],
    unmapped_tokens: dict,
    level_counts: dict,
    imputations: list[dict],
    left_only: list[str],
    right_only: list[str],
    allow_impute: bool,
    register_present: bool,
    lod_missing_rows: int,
    ambiguous_zero_rows: int,
    missing_conflict_rows: int,
    outlier_method: str,
) -> tuple[dict, pd.DataFrame]:
    """构造五类清洗处理的逐行决策表与汇总账。

    五类与工单一一对应：
      01 编码/分隔符/表头单位/结构噪声（WO-01/WO-06）
      02 主键归一化、冲突留痕与跨表对齐（WO-04 前置）
      03 缺失分级、真零识别与禁填补（WO-02）
      04 单位归一、量程与异常值处置（WO-03）
      05 日期规范化与近似重复合并（WO-05）
    每一类都同时给 before / decisions / after 与本类引用的结果字段；逐行明细写 decisions.csv。
    """
    structural_reasons = {"structural_note_row", "empty_row"}
    structural_rejects = [r for r in rejects if r.get("reject_reason") in structural_reasons]
    dup_rejects = [r for r in rejects if r.get("reject_reason") == "duplicate_secondary"]
    kept_row_indexes = {int(g["kept_row_index"]) for g in dup_groups if g.get("kept_row_index") is not None}
    unmapped_set = {str(k) for k in (unmapped_tokens or {}).keys()}

    rows: list[dict] = []
    for rec in clean_out.to_dict("records"):
        rows.append({**rec, "_final": "kept"})
    for rec in rejects:
        reason = str(rec.get("reject_reason") or "rejected")
        rows.append({**rec, "_final": reason, "_reject_reason": reason})
    for rec in rows:
        try:
            rec["_row_index_int"] = int(float(_decision_cell(rec.get("row_index")) or 0))
        except ValueError:
            rec["_row_index_int"] = 0
    rows.sort(key=lambda r: r["_row_index_int"])

    decisions_rows: list[dict] = []
    key_norm_rows = 0
    for rec in rows:
        final = rec.get("_final", "kept")
        structural = final in structural_reasons
        raw_sid = _decision_cell(rec.get("sample_id"))
        norm_sid = _decision_cell(rec.get("sample_id_norm"))
        raw_ana = _decision_cell(rec.get("analyte"))
        norm_ana = _decision_cell(rec.get("analyte_norm"))
        raw_rep = _decision_cell(rec.get("replicate"))
        norm_rep = _decision_cell(rec.get("replicate_norm"))
        value_raw = _decision_cell(rec.get("value_raw"))
        value_after = _decision_cell(rec.get("value"))
        unit_raw = _decision_cell(rec.get("unit_raw"))
        unit_after = _decision_cell(rec.get("unit"))
        level = _decision_cell(rec.get("missing_level")) or ("observed" if final == "kept" else "")
        status = _decision_cell(rec.get("status"))
        unit_status = _decision_cell(rec.get("unit_status"))
        outlier_action = _decision_cell(rec.get("outlier_action"))
        date_raw = _decision_cell(rec.get("measure_date_raw"))
        date_after = _decision_cell(rec.get("measure_date"))

        if structural:
            key_decision = "rejected_structural_not_keyed"
            key_alignment = "not_applicable_rejected"
            missing_decision = "not_applicable_rejected"
            unit_decision = "not_applicable_rejected"
            date_decision = "not_applicable_rejected"
            dedup_decision = f"rejected_{final}"
        elif final == "duplicate_secondary":
            key_decision = "normalized_key_compared_for_dedup"
            key_alignment = "left_only_kept_unmatched" if norm_sid in left_only else (
                "matched_register" if register_present else "register_absent_kept"
            )
            missing_decision = "duplicate_secondary_dropped_after_level_classification"
            unit_decision = "duplicate_secondary_dropped_after_unit_normalization"
            date_decision = "duplicate_secondary_dropped_after_date_parsing"
            dedup_decision = "dropped_duplicate_secondary_lower_priority"
        else:
            changed = []
            if norm_sid and raw_sid != norm_sid:
                changed.append("sample_id")
            if norm_ana and raw_ana != norm_ana:
                changed.append("analyte")
            if norm_rep and raw_rep != norm_rep:
                changed.append("replicate")
            key_decision = "normalized:" + "+".join(changed) if changed else "normalized_key_unchanged"
            if changed:
                key_norm_rows += 1
            if register_present:
                key_alignment = "left_only_kept_unmatched" if norm_sid in left_only else "matched_register"
            else:
                key_alignment = "register_absent_kept"
            if status == "invalid_range":
                missing_decision = "observed_value_invalid_range_kept_flagged"
            elif status == "excluded_unit":
                missing_decision = "observed_value_unit_excluded_cleared"
            elif level == "observed":
                missing_decision = "observed_numeric_kept"
            elif level == "true_zero":
                missing_decision = "true_zero_recognized_by_rule"
            elif level == "below_lod":
                missing_decision = "below_lod_tagged_no_substitution"
            elif level == "not_measured":
                missing_decision = (
                    "not_measured_tagged_unmapped_token" if value_raw.strip() in unmapped_set else "not_measured_tagged"
                )
            elif level == "entry_missing":
                missing_decision = "entry_missing_tagged_no_impute"
            elif level == "imputed_batch_median":
                missing_decision = "entry_missing_imputed_by_explicit_rule"
            else:
                missing_decision = f"missing_level:{level or 'unknown'}"
            if status == "excluded_unit" or unit_status == "incompatible":
                unit_decision = "unit_incompatible_excluded"
            elif unit_status == "unresolved":
                unit_decision = "unit_unresolved_kept_raw_no_conversion"
            elif unit_raw and unit_after and unit_raw != unit_after:
                unit_decision = f"converted:{unit_raw}->{unit_after}"
            elif unit_raw and unit_after and unit_raw == unit_after:
                unit_decision = "already_canonical_no_conversion"
            elif unit_raw and not unit_after:
                unit_decision = "unit_unresolved_cleared"
            else:
                unit_decision = "unit_blank_by_rule" if unit_after == "" else f"unit_set:{unit_after}"
            if not date_raw:
                date_decision = "date_blank_kept_blank"
            elif not date_after:
                date_decision = "date_unparsed_or_ambiguous_left_blank"
            elif date_raw == date_after:
                date_decision = "date_already_iso"
            elif date_raw.isdigit():
                date_decision = "excel_serial_to_iso"
            else:
                date_decision = "format_table_to_iso"
            dedup_decision = (
                "kept_duplicate_primary_highest_priority"
                if int(rec.get("_row_index_int", 0)) in kept_row_indexes
                else "kept_unique_key"
            )
        decisions_rows.append(
            {
                "decision_id": len(decisions_rows),
                "row_index": rec.get("_row_index_int", 0),
                "sample_id_raw": raw_sid,
                "sample_id_norm": norm_sid,
                "analyte_raw": raw_ana,
                "analyte_norm": norm_ana,
                "replicate_raw": raw_rep,
                "replicate_norm": norm_rep,
                "key_decision": key_decision,
                "key_alignment": key_alignment,
                "value_before": value_raw,
                "value_after": value_after,
                "missing_before": value_raw,
                "missing_decision": missing_decision,
                "missing_after": level,
                "unit_before": unit_raw,
                "unit_after": unit_after,
                "unit_decision": unit_decision,
                "outlier_action": outlier_action,
                "date_before": date_raw,
                "date_after": date_after,
                "date_decision": date_decision,
                "dedup_decision": dedup_decision,
                "final_decision": final,
            }
        )

    decisions_df = pd.DataFrame(decisions_rows)
    level_totals: dict[str, int] = {}
    for counts in level_counts.values():
        for k, v in counts.items():
            level_totals[str(k)] = level_totals.get(str(k), 0) + int(v)
    status_counts = {str(k): int(v) for k, v in clean_out["status"].value_counts().items()} if len(clean_out) else {}
    unit_conversions = [
        {"from": k[0], "to": k[1], "rows": int(v)} for k, v in sorted(unit_conv_counts.items())
    ]
    unit_conversion_rows = sum(x["rows"] for x in unit_conversions)
    rows_after_structure = raw_input_rows - len(structural_rejects)
    data_rows = len(clean_out) + len(dup_rejects)
    iso_dates = int(
        clean_out["measure_date"].astype(str).str.match(r"^\d{4}-\d{2}-\d{2}$").sum()
    ) if len(clean_out) else 0
    duplicate_keys_after = int(
        clean_out.duplicated(subset=["sample_id_norm", "analyte_norm", "replicate_norm"]).sum()
    ) if len(clean_out) else 0
    key_conflict_rows = int(sum(int(v) for v in (key_conflicts or {}).values()))
    probe_summary = [
        {
            "file": p.get("file") or Path(str(p.get("path", ""))).name,
            "encoding": p.get("encoding"),
            "delimiter": p.get("delimiter"),
            "has_bom": p.get("has_bom"),
            "fallback_used": p.get("fallback_used"),
        }
        for p in probes
    ]
    classes = [
        {
            "class_id": "01_encoding_and_structure",
            "name": "编码/分隔符/表头单位与结构噪声",
            "before": {"raw_input_rows": raw_input_rows, "inputs": probe_summary},
            "decisions": {
                "encoding_selected": {x["file"]: x["encoding"] for x in probe_summary},
                "delimiter_selected": {x["file"]: x["delimiter"] for x in probe_summary},
                "header_units": dict(header_units),
                "schema_maps": [
                    {
                        "table_kind": m.get("table_kind"),
                        "mapping_hit_rate": m.get("mapping_hit_rate"),
                        "low_confidence": bool(m.get("low_confidence")),
                    }
                    for m in schema_maps
                ],
                "structural_rejected": len(structural_rejects),
                "structural_rejected_by_reason": {
                    reason: int(sum(1 for r in structural_rejects if r.get("reject_reason") == reason))
                    for reason in sorted(structural_reasons)
                },
            },
            "after": {"rows_after_structure": rows_after_structure},
            "evidence": ["schema.json#probes", "schema.json#header_units", "rejects.csv#reject_reason", "run.jsonl"],
            "rules": "WO-01 探测编码与分隔符；WO-06 结构噪声单列",
        },
        {
            "class_id": "02_key_normalization_and_alignment",
            "name": "主键归一化、冲突留痕与跨表对齐",
            "before": {
                "rows_after_structure": rows_after_structure,
                "key_fields": ["sample_id", "analyte", "replicate"],
                "key_conflict_groups": len(key_conflicts or {}),
                "key_conflict_rows": key_conflict_rows,
                "register_present": bool(register_present),
            },
            "decisions": {
                "rows_with_key_normalization": int(key_norm_rows),
                "normalization_examples": [
                    {
                        "raw": f"{r['sample_id_raw']}|{r['analyte_raw']}|{r['replicate_raw']}",
                        "norm": f"{r['sample_id_norm']}|{r['analyte_norm']}|{r['replicate_norm']}",
                        "decision": r["key_decision"],
                    }
                    for r in decisions_rows
                    if str(r["key_decision"]).startswith("normalized:") and r["key_decision"] != "normalized_key_unchanged"
                ][:8],
                "key_conflicts_logged": {str(k): int(v) for k, v in (key_conflicts or {}).items()},
                "left_only_samples": list(left_only),
                "right_only_samples": list(right_only),
                "unmatched_rows_kept": True,
                "dedup_key_fields": list(dedup_key),
            },
            "after": {
                "distinct_samples": int(clean_out["sample_id_norm"].nunique()) if len(clean_out) else 0,
                "distinct_analytes": int(clean_out["analyte_norm"].nunique()) if len(clean_out) else 0,
                "duplicate_primary_keys": duplicate_keys_after,
            },
            "evidence": ["clean.csv#sample_id_norm,analyte_norm,replicate_norm", "qc_report.json#key_alignment", "qc_report.json#key_normalization_conflicts"],
            "rules": "归一化后比对，未匹配不丢弃；主键唯一由 consistency_check 复核",
        },
        {
            "class_id": "03_missing_level_classification",
            "name": "缺失分级、真零识别与禁填补",
            "before": {"rows_after_structure": rows_after_structure},
            "decisions": {
                "level_counts_by_analyte": {str(k): {kk: int(vv) for kk, vv in v.items()} for k, v in level_counts.items()},
                "level_totals": dict(sorted(level_totals.items())),
                "unmapped_tokens": {
                    "count": int(sum(int(v) for v in (unmapped_tokens or {}).values())),
                    "distinct": len(unmapped_tokens or {}),
                    "policy": "unmapped -> not_measured + logged",
                },
                "lod_missing_for_below_lod_rows": int(lod_missing_rows),
                "ambiguous_zero_rows": int(ambiguous_zero_rows),
                "missing_conflict_rows": int(missing_conflict_rows),
                "imputation_entries": len(imputations),
                "allow_impute": bool(allow_impute),
            },
            "after": {
                "observed_rows": int(level_totals.get("observed", 0)),
                "true_zero_rows": int(level_totals.get("true_zero", 0)),
                "below_lod_rows": int(level_totals.get("below_lod", 0)),
                "not_measured_rows": int(level_totals.get("not_measured", 0)),
                "entry_missing_rows": int(level_totals.get("entry_missing", 0)),
                "missing_rows_total": int(
                    sum(level_totals.get(k, 0) for k in ("below_lod", "not_measured", "entry_missing"))
                ),
                "imputed_rows": int(level_totals.get("imputed_batch_median", 0)),
            },
            "evidence": ["clean.csv#missing_level,value", "qc_report.json#missing_by_level", "qc_report.json#imputation", "result.json#missing_level_counts"],
            "rules": "四级缺失不得混同；默认禁止任何插补",
        },
        {
            "class_id": "04_unit_range_and_outlier",
            "name": "单位归一、量程与异常值处置",
            "before": {"rows_after_structure": rows_after_structure},
            "decisions": {
                "unit_conversions": unit_conversions,
                "unit_conversion_rows": int(unit_conversion_rows),
                "excluded_unit_rows": int((clean_out["status"] == "excluded_unit").sum()) if len(clean_out) else 0,
                "invalid_range_rows": int((clean_out["status"] == "invalid_range").sum()) if len(clean_out) else 0,
                "unresolved_unit_rows": int((clean_out["unit_status"] == "unresolved").sum()) if len(clean_out) else 0,
                "outlier_flagged": int((outliers or {}).get("flagged", 0)),
                "outlier_counts": dict((outliers or {}).get("counts", {})),
                "outlier_method": str(outlier_method or ""),
            },
            "after": {
                "status_counts": status_counts,
                "outlier_action_counts": {
                    str(k): int(v)
                    for k, v in (clean_out["outlier_action"].fillna("").replace("", "na").value_counts().items() if len(clean_out) else [])
                },
                "nonzero_canonical_units": int(
                    ((clean_out["unit"] != "") & (clean_out["value"] != "")).sum()
                ) if len(clean_out) else 0,
            },
            "evidence": ["clean.csv#unit,unit_status,outlier_action,status", "qc_report.json#unit_conversions", "qc_report.json#anomalies", "qc_report.json#outliers"],
            "rules": "换算可逆并留痕；超量程保留原值标 invalid_range；异常值只标记不擅删",
        },
        {
            "class_id": "05_date_normalization_and_dedup",
            "name": "日期规范化与近似重复合并",
            "before": {
                "rows_after_structure": rows_after_structure,
                "date_raw_present": int(sum(1 for r in decisions_rows if r["date_before"] != "")),
                "duplicate_groups": len(dup_groups),
            },
            "decisions": {
                "date_conversions": dict(date_stats),
                "dedup_status": dedup_status,
                "duplicate_groups": len(dup_groups),
                "duplicates_dropped": len(dup_rejects),
                "duplicate_keep_rule": "value_present > method_match > earliest_date > smallest_row_index",
                "similar_rows_kept_by_batch": int(similar_diff_batch),
                "approx_duplicate_groups": approx_duplicate_groups,
                "batch_in_dedup_key": "batch" in dedup_key,
            },
            "after": {
                "rows_final": int(len(clean_out)),
                "valid_iso_date_rows": iso_dates,
                "duplicate_primary_keys": duplicate_keys_after,
            },
            "evidence": ["clean.csv#measure_date,row_index", "rejects.csv#reject_reason=duplicate_secondary", "qc_report.json#date_conversions", "qc_report.json#dup_groups"],
            "rules": "WO-05 近似重复合并并留依据；日期统一 ISO 或留空",
        },
    ]
    summary = {
        "classes": classes,
        "rows_total": len(decisions_rows),
        "rows_clean": int(len(clean_out)),
        "rows_rejected": int(len(rejects)),
        "row_decisions_csv": "decisions.csv",
        "row_columns": list(decisions_df.columns) if len(decisions_df.columns) else [],
        "five_class_ids": [c["class_id"] for c in classes],
    }
    return summary, decisions_df


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


INPUT_DOC_NAMES = {
    "task.md", "data_dictionary.md", "data_dictionary.json", "data_dictionary.yaml", "data_dictionary.yml",
    "qc_rules.md", "qc_rules.json", "qc_rules.yaml", "qc_rules.yml", "work_order.md", "quality_report.md",
    "contract.md", "readme.md", "schema.md", "notes.md", "limits.md", "usage.md", "submission.md", "rubric.md",
}


def _rel_to_input(path: Path, input_dir: Path) -> str:
    try:
        return path.resolve().relative_to(input_dir.resolve()).as_posix()
    except Exception:
        return path.name


def _is_excluded_input_file(path: Path, input_dir: Path) -> bool:
    try:
        parts = path.relative_to(input_dir).parts
    except ValueError:
        parts = path.parts
    if any(part in {"__pycache__", ".git", ".idea"} or part.startswith(".") for part in parts):
        return True
    name = path.name.lower()
    if name in INPUT_DOC_NAMES:
        return True
    if path.suffix.lower() in {".md", ".json", ".jsonl", ".yaml", ".yml", ".pdf", ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp"}:
        return True
    return False


def _iter_tabular(input_dir: Path) -> list[Path]:
    out: list[Path] = []
    search_roots = [input_dir]
    extracted = input_dir / "_extracted"
    if extracted.exists():
        search_roots.append(extracted)
    seen: set[Path] = set()
    for root in search_roots:
        if not root.exists():
            continue
        for p in sorted(root.rglob("*")):
            if not p.is_file() or p in seen:
                continue
            if _is_excluded_input_file(p, input_dir):
                continue
            if p.suffix.lower() not in {".csv", ".tsv", ".txt", ".xlsx"}:
                continue
            seen.add(p)
            out.append(p)
    return out


def find_input(input_dir: Path, names: list[str]) -> Path | None:
    lower = {n.lower(): n for n in names}
    # 顶层优先，随后递归；大小写不敏感。
    for name in names:
        candidate = input_dir / name
        if candidate.is_file():
            return candidate
    for p in sorted(input_dir.rglob("*")):
        if p.is_file() and p.name.lower() in lower and not _is_excluded_input_file(p, input_dir):
            return p
    return None


def find_input_multi(dirs: list[Path], names: list[str]) -> Path | None:
    for folder in dirs:
        found = find_input(folder, names)
        if found is not None:
            return found
    return None


def _extract_case_table_hints(input_dir: Path, case: dict) -> list[Path]:
    raw_hints: list[str] = []
    def _collect(val):
        if isinstance(val, str):
            raw_hints.append(val)
        elif isinstance(val, dict):
            for k in ("path", "file", "name", "measurements", "measurement", "data", "table"):
                if k in val:
                    _collect(val[k])
        elif isinstance(val, list):
            for item in val:
                _collect(item)
    for key in ("data", "data_file", "measurements", "measurement_file", "measurement_table", "file", "input_file", "tables", "inputs"):
        if key in case:
            _collect(case.get(key))
    out: list[Path] = []
    search_bases = [input_dir, input_dir / "input"]
    for hint in raw_hints:
        h = str(hint).strip()
        if not h:
            continue
        # 排除明显不是表格的配置写法
        if h.lower().endswith((".md", ".json", ".yaml", ".yml")):
            continue
        for base in search_bases:
            cand = Path(h) if Path(h).is_absolute() else base / h
            if cand.is_file():
                out.append(cand)
                break
        if not out and not Path(h).is_absolute():
            h_norm = h.replace("\\", "/").lower()
            for p in sorted(input_dir.rglob("*")):
                if not p.is_file() or _is_excluded_input_file(p, input_dir):
                    continue
                rel_norm = _rel_to_input(p, input_dir).lower()
                if p.name.lower() == Path(h).name.lower() or rel_norm.endswith(h_norm):
                    out.append(p)
                    break
        if out:
            break
    return out


def _table_profile(path: Path) -> dict:
    try:
        df, _ = read_table(path)
    except Exception:
        return {"rows": 0, "cols": 0, "numeric_cols": 0, "columns": [], "is_register": False}
    cols = [str(c) for c in df.columns]
    numeric_cols = 0
    for c in cols:
        series = df[c].astype(str).str.strip().replace({"nan": "", "None": ""})
        nonempty = [v for v in series.tolist() if v]
        if not nonempty:
            continue
        vals = []
        for v in nonempty[:50]:
            try:
                float(v.replace(",", ""))
                vals.append(v)
            except Exception:
                pass
        if len(vals) / len(nonempty[:50]) >= 0.6:
            numeric_cols += 1
    low_cols = [c.lower().replace(" ", "") for c in cols]
    has_sample = any(("sample" in c or "样品" in c or "编号" in c or c == "id") for c in low_cols)
    has_value = any(("value" in c or "result" in c or "conc" in c or "数值" in c or "结果" in c or "测定" in c) for c in low_cols)
    has_analyte = any(("analyte" in c or "parameter" in c or "指标" in c or "项目" in c or "分析物" in c) for c in low_cols)
    has_meta = any(("matrix" in c or "site" in c or "lab" in c or "batch" in c or "sampling" in c or "基质" in c or "点位" in c or "批次" in c or "实验室" in c) for c in low_cols)
    is_register = bool(has_sample and has_meta and not (has_value and has_analyte) and numeric_cols <= 1)
    return {"rows": int(len(df)), "cols": len(cols), "numeric_cols": numeric_cols, "columns": cols, "is_register": is_register}


def discover_input_tables(
    input_dir: Path,
    rules: dict,
    extraction: dict | None,
    case: dict | None = None,
) -> tuple[Path | None, Path | None, dict]:
    """按固定名 → case 提示 → 文件名语义 → 数值列/行数选择主表；登记表显式识别。"""
    candidates = _iter_tabular(input_dir)
    # 去重并优先 input_dir 顶层
    candidates = sorted(set(candidates), key=lambda p: (len(p.relative_to(input_dir).parts), str(p)))
    fixed_meas = find_input(input_dir, list((rules.get("tables") or {}).get("measurements", {}).get("file_candidates") or []))
    fixed_reg = find_input(input_dir, list((rules.get("tables") or {}).get("lab_register", {}).get("file_candidates") or []))
    hints = _extract_case_table_hints(input_dir, case or {})
    profiles = {p: _table_profile(p) for p in candidates}
    register_terms = ("register", "lab_register", "sampling", "site_meta", "metadata", "meta_register", "登记", "采样记录", "采样信息")
    register_like = set()
    for p in candidates:
        low = p.name.lower()
        if any(t in low for t in register_terms) or profiles[p].get("is_register"):
            register_like.add(p)

    meas_path: Path | None = None
    choice_basis = ""
    if fixed_meas is not None and fixed_meas not in register_like:
        meas_path, choice_basis = fixed_meas, "fixed_filename"
    if meas_path is None:
        for h in hints:
            if h in profiles and h not in register_like:
                meas_path, choice_basis = h, "case_path_hint"
                break
    pool = [p for p in candidates if p not in register_like]
    if meas_path is None and pool:
        def _name_priority(p: Path) -> int:
            low = p.name.lower()
            if "measure" in low:
                return 4
            if "data" in low:
                return 3
            if "observ" in low:
                return 2
            if "raw" in low:
                return 1
            return 0
        ranked = sorted(
            pool,
            key=lambda p: (
                -_name_priority(p),
                -int(profiles[p].get("numeric_cols", 0)),
                -int(profiles[p].get("rows", 0)),
                -int(profiles[p].get("cols", 0)),
                str(_rel_to_input(p, input_dir)),
            ),
        )
        meas_path = ranked[0]
        choice_basis = "filename_priority" if _name_priority(meas_path) > 0 else "numeric_columns_and_rows"
    if meas_path is None and candidates:
        # 极端情况：所有候选都长得像登记表，仍必须选一个主表避免误报未找到
        meas_path = sorted(candidates, key=lambda p: (-profiles[p].get("rows", 0), str(p)))[0]
        choice_basis = "fallback_only_candidate"

    reg_path: Path | None = None
    if fixed_reg is not None and fixed_reg != meas_path:
        reg_path = fixed_reg
    if reg_path is None:
        reg_pool = [p for p in candidates if p != meas_path and p in register_like]
        if reg_pool:
            # 优先名称明确的 register/lab_register
            reg_pool = sorted(
                reg_pool,
                key=lambda p: (
                    0 if "register" in p.name.lower() or "登记" in p.name else 1,
                    len(p.relative_to(input_dir).parts),
                    str(p),
                ),
            )
            reg_path = reg_pool[0]
    info = {
        "measurement_file": _rel_to_input(meas_path, input_dir) if meas_path else None,
        "register_file": _rel_to_input(reg_path, input_dir) if reg_path else None,
        "candidates": [
            {
                "file": _rel_to_input(p, input_dir),
                "bytes": p.stat().st_size,
                "rows": profiles[p].get("rows", 0),
                "cols": profiles[p].get("cols", 0),
                "numeric_cols": profiles[p].get("numeric_cols", 0),
                "looks_register": p in register_like,
            }
            for p in candidates
        ],
        "measurement_choice_basis": choice_basis,
        "register_present": reg_path is not None,
        "case_path_hints": [str(x) for x in hints],
    }
    return meas_path, reg_path, info


def step_read(
    input_dir: Path,
    inputs: list[Path],
    rules: dict,
    register_path: Path | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame, list[dict], list[dict]]:
    """读主表与可选登记表；主表由调用方按发现顺序传入，不依赖文件名含 measure。"""
    probes = [probe_file(p) for p in inputs]
    if not inputs:
        raise FileNotFoundError("measurements 表未找到")
    meas_path = inputs[0]
    meas_raw, _ = read_table(meas_path)
    reg_path = register_path
    if reg_path is None:
        for cand in inputs[1:]:
            if cand != meas_path:
                reg_path = cand
                break
    register_raw = read_table(reg_path)[0] if reg_path is not None else pd.DataFrame()

    mapping_log = []
    meas_map, meas_info = map_columns(meas_raw, "measurements", rules)
    meas_info["file"] = _rel_to_input(meas_path, input_dir)
    meas_info["file_columns"] = [str(c) for c in meas_raw.columns]
    mapping_log.append(meas_info)
    meas = apply_mapping(meas_raw, meas_map, "measurements")

    if len(register_raw):
        reg_map, reg_info = map_columns(register_raw, "lab_register", rules)
        reg_info["file"] = _rel_to_input(reg_path, input_dir)
        reg_info["file_columns"] = [str(c) for c in register_raw.columns]
        mapping_log.append(reg_info)
        register = apply_mapping(register_raw, reg_map, "lab_register")
    else:
        register = register_raw
    return meas, register, probes, mapping_log


def detect_outliers(
    df: pd.DataFrame,
    cfg_analytes: dict,
    rules: dict,
    force_retain: bool = False,
) -> tuple[pd.DataFrame, dict]:
    """异常判定：物理量程 + 分布诊断（IQR 与 MAD 稳健 z），命中后按配置三选一。

    返回 (处理后的 df, 明细)。df 上新增 outlier_action 列，取值：
    na（未参与判定）/ retain（保留原值只打标）/ cap（盖帽）/ exclude（移出 value）。
    invalid_range 行记 retain_range_violation，值保留在 value 与 value_raw，供人工复核。

    force_retain=True 时（保守模式）：只打标不处置，cap / exclude 一律降级为 retain，
    因为"改值"和"删值"都是把判断强加给读者，输入不可信时不该做。
    """
    cfg = rules.get("outlier_detection", {}) or {}
    # 规则文件里的数值字段统一走 as_number：YAML 写成 "3.0"（带引号）时，
    # float("3.0") 能转，但直接写 float 比较会在别处漏；这里先统一，缺值给默认。
    iqr_k = as_number(cfg.get("iqr_k", 3.0), field="iqr_k", where="outlier_detection")
    mad_z = as_number(cfg.get("mad_z_threshold", 3.5), field="mad_z_threshold", where="outlier_detection")
    min_n = int(as_number(cfg.get("min_group_size", 8), field="min_group_size", where="outlier_detection"))
    default_action = "retain" if force_retain else str(cfg.get("action", "retain"))
    allowed = set(cfg.get("actions_allowed") or ["retain", "cap", "exclude"])
    if default_action not in allowed:
        default_action = "retain"

    acts = ["na"] * len(df)
    groups: list[dict] = []
    counts: dict[str, int] = {"retain": 0, "cap": 0, "exclude": 0, "retain_range_violation": 0}

    if df.empty:
        df = df.copy()
        df["outlier_action"] = acts
        return df, {"groups": groups, "counts": counts, "flagged": 0}

    work = df.copy().reset_index(drop=True)
    has_batch = "batch" in work.columns and work["batch"].astype(str).str.strip().ne("").any()
    keys = ["analyte_norm"] + (["batch"] if has_batch else [])
    numeric, mixed_coerced = coerce_numeric(work["value"], "value", context="detect_outliers")
    mixed_dtype_coerced = {"value": mixed_coerced} if mixed_coerced else {}
    level = work.get("missing_level", pd.Series(["unknown"] * len(work))).astype(str)

    for key, idx in work.groupby(keys, dropna=False).groups.items():
        idx = list(idx)
        obs_idx = [i for i in idx if level.iloc[i] == "observed" and numeric.iloc[i] == numeric.iloc[i]]
        if len(obs_idx) < min_n:
            continue
        vals = numeric.iloc[obs_idx].astype(float)
        q1, q3 = float(vals.quantile(0.25)), float(vals.quantile(0.75))
        iqr = q3 - q1
        med = float(vals.median())
        mad = float((vals - med).abs().median())
        lo_iqr, hi_iqr = q1 - iqr_k * iqr, q3 + iqr_k * iqr
        cfg_a = cfg_analytes.get(key[0] if isinstance(key, tuple) else key, {}) or {}
        vr = cfg_a.get("valid_range") or [None, None]
        # valid_range 可能来自 YAML 的带引号数值（"0.0"）：统一转 float，
        # 让 "v < '0.0'" 这类 float/str 比较在入口就被挡成可读的规则错误。
        where = f"analytes.{(key[0] if isinstance(key, tuple) else key)}"
        vr_lo = as_number(vr[0] if len(vr) > 0 else None, field="valid_range[0]", where=where)
        vr_hi = as_number(vr[1] if len(vr) > 1 else None, field="valid_range[1]", where=where)
        hits: list[dict] = []
        for i in obs_idx:
            v = float(numeric.iloc[i])
            reasons = []
            try:
                if (vr_lo is not None and v < vr_lo) or (vr_hi is not None and v > vr_hi):
                    acts[i] = "retain_range_violation"
                    counts["retain_range_violation"] += 1
                    hits.append({"row_index": int(work["row_index"].iloc[i]) if "row_index" in work else i, "value": v, "reason": "invalid_range"})
                    continue
                if iqr > 0 and (v < lo_iqr or v > hi_iqr):
                    reasons.append(f"iqr_k{iqr_k:g}")
                if mad > 0:
                    rz = 0.6745 * (v - med) / mad
                    if abs(rz) > mad_z:
                        reasons.append(f"mad_z{abs(rz):.2f}")
            except TypeError as exc:
                # 走到这里说明数值列里混进了不可比较的对象（不是 NaN，也不是数字）。
                # 不允许静默跳过：带上列名、行号和该格原值抛可读错误。
                raise ColumnTypeError(
                    "value",
                    detail=f"detect_outliers 第 {i} 行比较失败: {exc}",
                    samples=[work["value"].iloc[i], v],
                ) from exc
            if not reasons:
                continue
            act = default_action
            if act == "cap":
                lo = lo_iqr if iqr > 0 else v
                hi = hi_iqr if iqr > 0 else v
                if vr_lo is not None:
                    lo = max(lo, vr_lo)
                if vr_hi is not None:
                    hi = min(hi, vr_hi)
                capped = min(max(v, lo), hi)
                numeric.iloc[i] = capped
                acts[i] = "cap"
            elif act == "exclude":
                numeric.iloc[i] = float("nan")
                acts[i] = "exclude"
            else:
                acts[i] = "retain"
            counts[acts[i]] += 1
            hits.append(
                {
                    "row_index": int(work["row_index"].iloc[i]) if "row_index" in work else i,
                    "value": v,
                    "reason": "+".join(reasons),
                    "action": acts[i],
                }
            )
        if hits:
            groups.append(
                {
                    "key": "|".join(str(k) for k in (key if isinstance(key, tuple) else (key,))),
                    "n": len(obs_idx),
                    "q1": q1,
                    "q3": q3,
                    "median": med,
                    "mad": mad,
                    "hits": hits[:20],
                    "hit_count": len(hits),
                }
            )

    if counts["cap"] or counts["exclude"]:
        work["value"] = numeric
    work["outlier_action"] = acts
    flagged = counts["retain"] + counts["cap"] + counts["exclude"] + counts["retain_range_violation"]
    detail = {
        "groups": groups,
        "counts": counts,
        "flagged": flagged,
    }
    # 只有在真的有格被转成缺失时才带这个键；为 0 不写，避免下游报告无谓漂移
    if mixed_dtype_coerced:
        detail["mixed_dtype_coerced"] = mixed_dtype_coerced
    return work, detail


WORK_ORDER_PATTERNS = [
    (r"汇总口径", "汇总口径"),
    (r"替代值|替代法|substitut", "替代值"),
    (r"检出限折算|检出限的一半|LOD\s*/\s*2|half[\s-]?lod|1/2\s*LOD", "检出限折算"),
    (r"左截断|left[\s-]?censor", "左截断"),
    (r"用于汇总|汇总统计需要", "用于汇总"),
]


def detect_work_order(input_dir: Path, fallback_text: str = "") -> dict:
    """从案例目录的 work_order.md / task.md 里判断是否明确要求产出左截断替代值。

    规则默认禁止插补，所以这条开关不能由包内默认值决定，必须由输入自带的工单明确要求。
    命中即开启 --emit-stat-lower，并把命中的原句写进 result.json 的 evidence。
    """
    import re as _re

    info = {"found": False, "file": "", "hits": [], "emit_stat_lower": False, "scanned_chars": 0}
    text, name = "", ""
    for cand in ("work_order.md", "work_order.txt", "task.md"):
        p = Path(input_dir) / cand
        if not p.exists():
            found = sorted(Path(input_dir).rglob(cand))
            p = found[0] if found else p
        if p.exists():
            text = p.read_text(encoding="utf-8", errors="replace")
            name = p.name if p.parent == Path(input_dir) else str(p.relative_to(input_dir))
            break
    if not text:
        text, name = fallback_text or "", "task.md(inline)"
    info["found"] = bool(text.strip())
    info["file"] = name
    info["scanned_chars"] = len(text)
    if not text:
        return info
    for pat, label in WORK_ORDER_PATTERNS:
        m = _re.search(pat, text, flags=_re.IGNORECASE)
        if m:
            start = max(0, m.start() - 60)
            snippet = text[start : m.end() + 60].replace("\n", " ").strip()
            info["hits"].append({"keyword": label, "snippet": snippet})
    info["emit_stat_lower"] = bool(info["hits"])
    return info


def find_case_file(input_dir: Path) -> tuple[Path | None, str]:
    """case.json 发现：顶层优先，其次 input/case.json，再次目录下唯一 case.json。"""
    p0 = input_dir / "case.json"
    if p0.is_file():
        return p0, "top_level"
    p1 = input_dir / "input" / "case.json"
    if p1.is_file():
        return p1, "input_subdir"
    cands = sorted([p for p in input_dir.rglob("case.json") if p.is_file()])
    if len(cands) == 1:
        return cands[0], "unique_nested"
    if cands:
        return cands[0], f"multiple_nested_first_of_{len(cands)}"
    return None, "missing"


def run(
    input_dir: Path,
    output_dir: Path,
    rules_path: Path,
    emit_stat_lower: bool = False,
    allow_impute: bool = False,
    delimiter: str | None = None,
    single_column_ok: bool = False,
    conservative: bool = True,
    conservative_threshold: float = 0.6,
) -> dict:
    output_dir.mkdir(parents=True, exist_ok=True)
    log = RunLog(output_dir / "run.jsonl")
    # 去重可见性的兜底初值：即使流程提前退出，result.json 也能读到明确状态而不是缺字段
    dedup_status = "not_run"
    approx_duplicate_groups: dict = {}
    log.path.write_text("", encoding="utf-8")

    result: dict = {"case_id": None, "status": "failed", "outputs": {}, "errors": []}
    # 在函数顶部先绑定：except 分支要用它决定 status，不能等中段才赋值，
    # 否则异常发生在赋值之前会 UnboundLocalError，连失败报告都写不出去。
    case: dict = {}
    requires_review: list[dict] = []
    extraction: dict = {
        "path": "none",
        "tool": "",
        "rows": 0,
        "cols": 0,
        "confidence": 0.0,
        "blocked": False,
        "notes": [],
    }
    try:
        rules = load_rules(rules_path)
        log.add("load_rules", "ok", {"rules_version": rules.get("rules_version"), "path": str(rules_path)})

        case = {}
        case_path, case_discovery = find_case_file(input_dir)
        case_file_info = {
            "exists": bool(case_path and case_path.exists()),
            "path": _rel_to_input(case_path, input_dir) if case_path else None,
            "discovery": case_discovery,
            "parsed": False,
            "error": None,
            "key_count": 0,
        }
        input_keys: dict = {}
        if case_path is not None and case_path.exists():
            # 宽松读：实际输入的 case.json 键名可能与合成样例不同。
            # 解析失败或不是对象都不能崩——崩了连"我读过输入"都证明不了。
            try:
                loaded = json.loads(case_path.read_text(encoding="utf-8-sig"))
                if isinstance(loaded, dict):
                    case = loaded
                    # 兼容把业务字段包在 case/data 对象里的写法
                    if isinstance(case.get("case"), dict):
                        merged_case = dict(case["case"])
                        merged_case.update({k: v for k, v in case.items() if k != "case"})
                        case = merged_case
                    case_file_info["parsed"] = True
                    input_keys = describe_case_keys(case)
                    case_file_info["key_count"] = len(case)
                else:
                    case_file_info["error"] = f"not_an_object:{type(loaded).__name__}"
            except Exception as exc:  # noqa: BLE001
                case_file_info["error"] = f"{type(exc).__name__}: {exc}"
            log.add("load_case", "ok" if case_file_info["parsed"] else "warn", case_file_info)
        case_id = case.get("case_id") or case.get("caseId") or case.get("id") or input_dir.name
        result["case_id"] = case_id
        if case_path is not None and not case_file_info["parsed"]:
            log.add(
                "case_json_degraded",
                "warn",
                {"reason": case_file_info["error"], "fallback": "内置默认 schema；表格本身仍按正常流程读"},
            )

        # 输入规则吸收：data_dictionary / qc_rules / work_order / case.json 规则段优先于内置规则
        rules, input_rules = absorb_input_rules(input_dir, case, rules, case_path=case_path)
        log.add(
            "load_input_rules",
            "ok" if input_rules.get("loaded") else "skipped",
            {
                "loaded": input_rules.get("loaded"),
                "sources": input_rules.get("sources", []),
                "analytes": sorted((input_rules.get("analytes") or {}).keys()),
                "conflicts": len(input_rules.get("conflicts") or []),
            },
        )

        task_text = ""
        task_path = input_dir / "task.md"
        if not task_path.exists():
            alt_task = (case_path.parent / "task.md") if case_path is not None else None
            if alt_task is not None and alt_task.exists():
                task_path = alt_task
        if task_path.exists():
            task_text = task_path.read_text(encoding="utf-8", errors="replace")
        log.add("load_task", "ok" if task_text else "skipped", {"chars": len(task_text)})

        # 工单口径：是否产出左截断替代值由案例自带的 work_order.md / task.md 决定
        work_order_info = detect_work_order(input_dir, task_text)
        if work_order_info["emit_stat_lower"] and not emit_stat_lower:
            emit_stat_lower = True
            log.add("work_order_enables_stat_lower", "on", work_order_info)
        else:
            log.add(
                "work_order_enables_stat_lower",
                "off",
                {"found": work_order_info["found"], "hits": len(work_order_info["hits"]), "cli": emit_stat_lower},
            )

        # ---------- 0. 形态探测（csv / pdf / 图片） ----------
        extraction = probe_inputs(input_dir, delimiter=delimiter, single_column_ok=single_column_ok)
        log.add(
            "probe_input_format",
            "blocked" if extraction["blocked"] else "ok",
            {
                "path": extraction["path"],
                "tool": extraction["tool"],
                "tables": extraction["tables"],
                "confidence": extraction["confidence"],
            },
        )
        if extraction["blocked"]:
            # 不能静默输出 0 行：显式声明状态，并把抽取尝试写进 result.json。
            # 区分两种：没有任何输入文件 -> invalid（结构不符，交合规失败报告）；
            # 有文件但读不出 -> blocked（抽取失败，换工具还有救）。
            is_invalid = bool(extraction.get("invalid"))
            final_status = "failed"  # 与 output_contract 三值枚举保持一致；空目录与抽取失败都归 failed，靠 findings 区分
            cols = list(rules["output"]["clean_columns"])
            pd.DataFrame(columns=cols).to_csv(output_dir / "clean.csv", index=False, encoding="utf-8")
            pd.DataFrame(columns=["row_index", "reject_reason"]).to_csv(
                output_dir / "rejects.csv", index=False, encoding="utf-8"
            )
            (output_dir / "schema.json").write_text(
                json.dumps(
                    {"case_id": case_id, "extraction": extraction, "note": "输入无法解析为表格"},
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            result.update(
                {
                    "status": final_status,
                    "outputs": {"clean_csv": "clean.csv", "rejects_csv": "rejects.csv", "schema": "schema.json"},
                    "rows": {"input_rows": 0, "output_rows": 0, "dropped_rows": 0},
                    "columns": cols,
                    "findings": [
                        {
                            "code": "no_input_files" if is_invalid else "input_format_unreadable",
                            "message": "输入目录没有任何文件，属无效输入；仍交出结构完整的失败报告"
                            if is_invalid
                            else "输入不是可读表格，且 PDF/图片抽取路径未取到结构化表；未输出空表冒充结果",
                            "affected_rows": None,
                            "evidence": "result.json#extraction",
                        }
                    ],
                    "missing_level_counts": {},
                    "uncertainties": [
                        "输入目录为空，未产出清洗结果；status=failed 表示结构不符而非抽取失败"
                        if is_invalid
                        else "输入形态无法解析，本案例无清洗结果"
                    ],
                    "schema_declared": [
                        "case_id",
                        "status",
                        "outputs",
                        "rows",
                        "columns",
                        "findings",
                        "missing_level_counts",
                        "uncertainties",
                    ],
                    "extraction": extraction,
                    "flags": ["failed:input_format"],
                }
            )
            complete_result(result, case=case, failure=True)
            (output_dir / "result.json").write_text(
                json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            return result
        search_dirs = [input_dir]
        if (input_dir / "_extracted").exists():
            search_dirs.append(input_dir / "_extracted")

        # ---------- 1. 读入 ----------
        # 主表发现：固定名 → case 路径提示 → 文件名语义 → 数值列/行数；登记表单独判定，不抢占主表。
        meas_path, reg_path, discovery_info = discover_input_tables(input_dir, rules, extraction, case)
        if meas_path is None:
            all_csv = sorted([p for p in input_dir.rglob("*") if p.is_file() and p.suffix.lower() in {".csv", ".tsv", ".txt", ".xlsx"}])
            detail = "；候选: " + ", ".join(_rel_to_input(p, input_dir) for p in all_csv[:12]) if all_csv else ""
            raise FileNotFoundError("measurements 表未找到" + detail)
        inputs = [meas_path] + ([reg_path] if reg_path else [])
        log.add(
            "discover_input_table",
            "ok",
            {
                "measurement_file": discovery_info.get("measurement_file"),
                "register_file": discovery_info.get("register_file"),
                "choice_basis": discovery_info.get("measurement_choice_basis"),
                "candidate_count": len(discovery_info.get("candidates") or []),
                "case_path_hints": discovery_info.get("case_path_hints"),
            },
        )
        meas, register, probes, schema_maps = step_read(input_dir, inputs, rules, register_path=reg_path)
        # 原始帧单独重读一次：step_read 内部已把列名归一，这里要的是"读者看到的样子"
        try:
            raw_frame, _raw_info = read_table(inputs[0]) if inputs else (pd.DataFrame(), {})
        except Exception:
            raw_frame = pd.DataFrame()
        raw_input_rows = int(len(meas))
        # 保守模式：先给输入打一个可解释的置信度，再决定要不要做有损动作。
        # 判据只用三条能算出来的事实，不猜：必需列命中率、单位可解析率、未收录 token 占比。
        _meas_info = next((m for m in schema_maps if m.get("table_kind") == "measurements"), {})
        # 置信度不是一个拍出来的数，三项权重写死并随结果落盘，使用者可按同一公式复算：
        #   input_confidence = 0.5 * 必需列命中率 + 0.3 * 单位可解析率 + 0.2 * (1 - 未收录指标占比)
        # 三项都只用"已经算出来的事实"，不做任何猜测。
        w_req, w_unit, w_unknown = 0.5, 0.3, 0.2
        req_rate = float(_meas_info.get("required_hit_rate", _meas_info.get("mapping_hit_rate", 0.0)) or 0.0)

        # 单位可解析率：unit_raw 非空的格里，能解析成已知单位的比例。
        # 没有 unit_raw 列或整列为空 -> 取 0.5 中性值：不是"信任满格"，而是"这项没有证据"。
        # 初版这里给 1.0，导致能跑通的最小表头下限锁在 0.575，0.6 阈值几乎贴着地板、
        # 实际输入几乎不可能落进中段，保守模式通常只有"全可信/全不可信"两档。
        unit_rate = 0.5
        unit_denom = 0
        try:
            if "unit_raw" in meas.columns:
                filled = [u for u in meas["unit_raw"].astype(str).str.strip() if u and u.lower() not in {"nan", "none"}]
                unit_denom = len(filled)
                if unit_denom:
                    ok_units = 0
                    for u in filled:
                        try:
                            if canonicalize_unit(u, rules) is not None:
                                ok_units += 1
                        except Exception:
                            pass
                    unit_rate = ok_units / unit_denom
        except Exception:
            unit_rate = 1.0

        # 未收录指标占比：analyte 列归一化后仍无法对上字典的比例。
        # 先把别名按 key_normalization.analyte.alias 归一，否则合法中文别名
        #（如 氨氮/总磷/悬浮物）会被误判为“陌生指标”，把整单错误降级为 partial。
        unknown_rate = 0.0
        unknown_denom = 0
        try:
            if "analyte" in meas.columns:
                key_cfg_probe = rules.get("key_normalization", {})
                alias_probe = key_cfg_probe.get("analyte", {}).get("alias", {})
                known = {str(_k).upper() for _k in (rules.get("analytes") or {}).keys()}
                vals = []
                for a in meas["analyte"].astype(str):
                    raw_a = a.strip()
                    if not raw_a or raw_a.lower() in {"nan", "none"}:
                        continue
                    vals.append(norm_key(a, key_cfg_probe.get("analyte", {}), alias_probe))
                unknown_denom = len(vals)
                if unknown_denom:
                    unknown_rate = sum(1 for a in vals if str(a).upper() not in known) / unknown_denom
        except Exception:
            unknown_rate = 0.0

        input_confidence = w_req * req_rate + w_unit * unit_rate + w_unknown * (1.0 - unknown_rate)
        confidence_components = {
            "weights": {"required_columns": w_req, "unit_parseable": w_unit, "unknown_analyte_inverse": w_unknown},
            "required_hit_rate": round(req_rate, 4),
            "unit_parseable_rate": round(unit_rate, 4),
            "unit_samples": unit_denom,
            "unknown_analyte_rate": round(unknown_rate, 4),
            "analyte_samples": unknown_denom,
            "formula": "0.5*required_hit_rate + 0.3*unit_parseable_rate + 0.2*(1-unknown_analyte_rate)",
            "neutral_note": "unit_parseable_rate 在无 unit_raw 列或整列为空时取 0.5（无证据，不是完全信任）",
            "result": round(input_confidence, 4),
        }
        # 单维下限：加权和会把单维塌陷稀释掉。
        # 全命中但单位全废 = 0.5*1 + 0.3*0 + 0.2*1 = 0.7，不触发；
        # 全命中但指标全陌生 = 0.5*1 + 0.3*1 + 0.2*0 = 0.8，也不触发。
        # 这两种都是"某一维已经没有证据"，按加权平均却看着正常，所以再取一次"或"。
        floor_triggers: list[str] = []
        if req_rate < 0.6:
            floor_triggers.append(f"required_hit_rate={req_rate:.3f}<0.6")
        if unit_rate < 0.5:
            floor_triggers.append(f"unit_parseable_rate={unit_rate:.3f}<0.5")
        if unknown_rate > 0.5:
            floor_triggers.append(f"unknown_analyte_rate={unknown_rate:.3f}>0.5")

        # 输入置信度保留为参考值；只有核心必需列缺失（数值/结构确实无法恢复）才进入保守降级。
        # 字典外指标、未知单位但数值完整不再一刀切降 partial。
        critical_unmapped = set(_meas_info.get("unmapped_standard") or []) & {"sample_id", "analyte", "value_raw"}
        core_missing = bool(req_rate < 0.6 or critical_unmapped)
        conservative_on = bool(conservative and core_missing)
        reference_signals = list(floor_triggers)
        if input_confidence < conservative_threshold:
            reference_signals.append(f"weighted_input_confidence={input_confidence:.3f}<{conservative_threshold}")
        triggered_by = [f"required_hit_rate={req_rate:.3f}<0.6"] if conservative_on else []
        if conservative_on:
            for col in _meas_info.get("unmapped_standard", []) or []:
                requires_review.append(
                    {
                        "target": "column",
                        "name": col,
                        "reason": "必需列未映射，判缺失态与去重都依赖它，保守模式下不改写",
                        "confidence": round(input_confidence, 3),
                        "source": f"required_hit_rate={req_rate:.3f}",
                    }
                )
            if req_rate < 0.6 and not (_meas_info.get("unmapped_standard") or []):
                requires_review.append(
                    {
                        "target": "table",
                        "name": "measurements",
                        "reason": f"必需列命中率 {req_rate:.3f} 低于 0.6，表结构只对上一部分",
                        "confidence": round(input_confidence, 3),
                        "source": f"required_hit_rate={req_rate:.3f}",
                    }
                )
            log.add(
                "conservative_mode",
                "on",
                {
                    "input_confidence": round(input_confidence, 3),
                    "threshold": conservative_threshold,
                    "triggered_by": triggered_by,
                    "reference_signals": reference_signals,
                    "skipped": ["dedup", "outlier_action", "unit_conversion_uncertain"],
                    "kept": ["encoding", "whitespace", "structure", "certain_unit_conversion"],
                },
            )
        elif conservative:
            log.add(
                "conservative_mode",
                "reference_only",
                {
                    "input_confidence": round(input_confidence, 3),
                    "recommended_threshold": conservative_threshold,
                    "reference_signals": reference_signals,
                    "note": "核心必需列齐全，字典外指标/未知单位保留数值与依据，不因参考置信度降级",
                },
            )
        for info in schema_maps:
            log.add(
                "schema_map",
                "warn" if info.get("low_confidence") else "ok",
                {
                    "table": info["table_kind"],
                    "file": info["file"],
                    "mapping_hit_rate": info["mapping_hit_rate"],
                    "unmapped_standard": info["unmapped_standard"],
                },
            )

        # ---------- 空表降级分支 ----------
        # 空表不是"跑完了"，必须显式给 partial 状态与 finding，不能伪装成正常结果。
        if raw_input_rows == 0:
            log.add("empty_input_table", "partial", {"file": meas_path.name})
            cols = list(rules["output"]["clean_columns"])
            pd.DataFrame(columns=cols).to_csv(output_dir / "clean.csv", index=False, encoding="utf-8")
            pd.DataFrame(columns=["row_index", "reject_reason"]).to_csv(
                output_dir / "rejects.csv", index=False, encoding="utf-8"
            )
            (output_dir / "schema.json").write_text(
                json.dumps(
                    {
                        "case_id": case_id,
                        "probes": probes,
                        "measurements_columns": list(meas.columns),
                        "note": "空表：仅有表头，无数据行",
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            empty_qc = {
                "case_id": case_id,
                "rules_version": rules.get("rules_version"),
                "inputs": [{"file": p.name, "encoding": None, "delimiter": None, "has_bom": None} for p in inputs],
                "row_accounting": {
                    "input_rows": 0,
                    "structural_rejected": 0,
                    "duplicates_dropped": 0,
                    "dropped_rows": 0,
                    "output_rows": 0,
                },
                "field_issues": [],
                "missing_by_level": {},
                "anomalies": {
                    "outlier_groups": {},
                    "invalid_range_rows": 0,
                    "excluded_unit_rows": 0,
                    "unmapped_analyte_rows": 0,
                },
                "dup_groups": [],
                "unit_conversions": [],
                "date_conversions": {"excel_serial": 0, "format_table": 0, "unparsed": 0, "ambiguous": 0},
                "key_alignment": {"left_only_sample_ids": [], "right_only_sample_ids": []},
                "imputation": [],
                "empty_input": True,
                "input_rules": input_rules,
            }
            (output_dir / "qc_report.json").write_text(
                json.dumps(empty_qc, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            if input_rules.get("loaded"):
                (output_dir / "rules_snapshot.yaml").write_text(
                    yaml.safe_dump(rules, allow_unicode=True, sort_keys=False), encoding="utf-8"
                )
            else:
                shutil.copyfile(rules_path, output_dir / "rules_snapshot.yaml")
            empty_manifest = {
                "package": "research-data-cleaning",
                "case_id": case_id,
                "python": platform.python_version(),
                "platform": platform.platform(),
                "deps": {"pandas": pd.__version__, "pyyaml": yaml.__version__},
                "random_seed": rules["output"].get("random_seed"),
                "rules_sha256": sha256_of(rules_path),
                "rules_snapshot_sha256": sha256_of(output_dir / "rules_snapshot.yaml"),
                "input_rules_sources": input_rules.get("sources", []),
                "inputs": [{"file": p.name, "sha256": sha256_of(p), "bytes": p.stat().st_size} for p in inputs],
                "outputs": {
                    "clean_csv": "clean.csv",
                    "rejects_csv": "rejects.csv",
                    "qc_report": "qc_report.json",
                    "schema": "schema.json",
                    "run_log": "run.jsonl",
                    "rules_snapshot": "rules_snapshot.yaml",
                },
                "steps": [r["step"] for r in log.rows],
                "float_format": rules["output"].get("float_format"),
                "degraded": "empty_input_table",
            }
            (output_dir / "manifest.json").write_text(
                json.dumps(empty_manifest, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            result.update(
                {
                    "status": "partial",
                    "outputs": empty_manifest["outputs"],
                    "rows": empty_qc["row_accounting"],
                    "columns": cols,
                    "findings": [
                        {
                            "code": "empty_input_table",
                            "message": "输入表只有表头没有数据行，已输出空结果与降级说明，等待补数据后重跑",
                            "affected_rows": 0,
                            "evidence": "qc_report.json#empty_input",
                        }
                    ],
                    "missing_level_counts": {},
                    "uncertainties": ["无数据行，所有统计与清洗结论不成立"],
                    "schema_declared": [
                        "case_id",
                        "status",
                        "outputs",
                        "rows",
                        "columns",
                        "findings",
                        "missing_level_counts",
                        "uncertainties",
                    ],
                }
            )
            complete_result(result, case=case, failure=False)
            (output_dir / "result.json").write_text(
                json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            log.add("write_empty_result", "partial", {})
            return result
        log.add(
            "read_inputs",
            "ok",
            {
                "files": [p.name for p in inputs],
                "shapes": {p.name: list(read_table(p)[0].shape) for p in inputs},
            },
        )

        schema = {
            "case_id": case_id,
            "probes": probes,
            "schema_map": schema_maps,
            "measurements_columns": list(meas.columns),
            "register_columns": list(register.columns) if register is not None else [],
        }

        # ---------- 2. 列头拆单位 ----------
        header_units: dict[str, str] = {}
        rename = {}
        for col in meas.columns:
            base, unit = split_header_unit(col)
            if unit:
                header_units[base] = unit
                rename[col] = base
        if rename:
            meas = meas.rename(columns=rename)
        schema["header_units"] = header_units
        log.add("split_header_units", "ok", {"columns": header_units})

        # ---------- 3. 结构噪声 ----------
        noise_cfg = rules.get("structural_noise", {})
        prefixes = tuple(p.upper() for p in noise_cfg.get("analyte_prefixes", []))
        analyte_col = "analyte"
        rejects: list[dict] = []
        keep_mask = []
        for idx, row in enumerate(meas.to_dict("records")):
            row_index = idx + 1
            # 注释/合计行可能落在 sample_id 或 analyte 任一列，两列都要看
            noise_text = f"{str(row.get('sample_id', '')).strip()} {str(row.get(analyte_col, '')).strip()}".strip()
            nonnull = sum(1 for v in row.values() if str(v).strip() != "")
            if prefixes and noise_text.upper().startswith(prefixes):
                rejects.append({**row, "row_index": row_index, "reject_reason": "structural_note_row"})
                keep_mask.append(False)
                continue
            if nonnull <= noise_cfg.get("empty_row_max_nonnull", 0):
                rejects.append({**row, "row_index": row_index, "reject_reason": "empty_row"})
                keep_mask.append(False)
                continue
            keep_mask.append(True)
        meas = meas.loc[keep_mask].reset_index(drop=True)
        log.add("drop_structural_noise", "ok", {"dropped": len(rejects), "kept": len(meas)})

        # ---------- 4. 主键归一化 ----------
        key_cfg = rules.get("key_normalization", {})
        sample_spec = key_cfg.get("sample_id", {})
        alias_map = key_cfg.get("analyte", {}).get("alias", {})
        meas["row_index"] = range(1, len(meas) + 1)
        meas["sample_id_norm"] = [norm_key(v, sample_spec) for v in meas["sample_id"]]
        meas["analyte_norm"] = [norm_key(v, key_cfg.get("analyte", {}), alias_map) for v in meas["analyte"]]
        meas["replicate_norm"] = [
            norm_key(v, key_cfg.get("replicate", {})) or "R1" for v in meas["replicate"].fillna("")
        ]

        key_conflicts = (
            meas.groupby("sample_id_norm")["sample_id"].nunique().loc[lambda s: s > 1].to_dict()
        )
        log.add("normalize_keys", "ok", {"key_conflicts": len(key_conflicts)})

        # ---------- 5. 值 / 单位 / 日期 ----------
        analytes = rules["analytes"]
        missing_cfg = rules["missing_tokens"]
        out_rows: list[dict] = []
        unit_conv_counts: dict[tuple[str, str], int] = {}
        date_stats = {"excel_serial": 0, "format_table": 0, "unparsed": 0, "ambiguous": 0}
        # 未知哨兵值台账：词表里没有的标记一律记账，禁止静默当缺失/真零
        unmapped_tokens: dict[str, int] = {}
        unmapped_token_rows: list[dict] = []
        lod_missing_rows = 0
        ambiguous_zero_rows = 0
        missing_conflict_rows = 0
        dictionary_outside_rows = 0
        dictionary_outside_kept_rows = 0
        unit_unknown_kept_rows = 0
        observed_unconverted_rows = 0
        numeric_rule_below_lod_rows = 0

        for rec in meas.to_dict("records"):
            analyte_norm = rec["analyte_norm"]
            cfg = analytes.get(analyte_norm)
            flags: list[str] = []
            value_out = None
            unit_out = None
            stat_lower = None
            # 五态显式枚举：observed / true_zero / below_lod / not_measured / entry_missing，
            # 另有 unknown 表示无法判定。空字符串不再作为取值，避免下游把"未判定"当"已观测"。
            level = "unknown"
            unit_status = "ok"
            status = "ok"
            conv_note = ""
            is_dictionary_outside = cfg is None
            if is_dictionary_outside:
                cfg = {
                    "display": str(rec.get("analyte", "") or analyte_norm or "unknown").strip(),
                    "canonical_unit": None,
                    "kind": "unknown",
                    "valid_range": [None, None],
                    "lod": None,
                    "zero_is_valid": None,
                    "zero_policy": None,
                    "impute_policy": "none",
                    "basis": "字典外指标默认保留原始数值，不判物理量程与 LOD",
                    "source": "dictionary_outside_default",
                    "_dictionary_outside": True,
                }
                flags.append("dictionary_outside_analyte")
                dictionary_outside_rows += 1

            vr = parse_value(rec.get("value_raw", ""), cfg, missing_cfg)
            flags.extend(vr.flags)
            level = vr.level or ("observed" if vr.value is not None else "unknown")
            if vr.unknown_token:
                token = str(vr.unknown_token)
                unmapped_tokens[token] = unmapped_tokens.get(token, 0) + 1
                if len(unmapped_token_rows) < 50:
                    unmapped_token_rows.append(
                        {
                            "row_index": rec["row_index"],
                            "analyte": rec["analyte"],
                            "value_raw": token,
                            "resolved_as": "not_measured",
                        }
                    )

            col_unit = header_units.get("value_raw") or header_units.get("value")
            ur = resolve_unit(
                rec.get("unit_raw", ""),
                rec.get("value_raw", ""),
                cfg,
                rules,
                col_unit=col_unit,
            )
            flags.extend(ur.flags)
            unit_out = ur.unit

            if ur.unknown_raw:
                # 单位无法归一：保留原单位与原数值，不排除该行，标记未换算。
                flags.append("unit_unknown_kept_raw")
                flags.append("unit_basis=observed_unconverted")
                flags.append("unit_converted=false")
                unit_unknown_kept_rows += 1
                unit_status = "ok"
                if vr.value is not None:
                    value_out = vr.value
                    if ur.unit is None:
                        unit_out = str(rec.get("unit_raw", "") or "").strip()
                    observed_unconverted_rows += 1
                    if is_dictionary_outside:
                        dictionary_outside_kept_rows += 1
                    conv_note = "observed_unconverted; unit_unknown_kept_raw; value_not_converted"
            elif is_dictionary_outside or cfg.get("canonical_unit") in (None, ""):
                # 字典外指标：数值原样保留，单位写规范化后的原单位或原单位，不判量程与 LOD。
                if vr.value is not None:
                    value_out = vr.value
                    if unit_out is None:
                        unit_out = str(rec.get("unit_raw", "") or "").strip()
                    flags.append("unit_basis=observed_unconverted")
                    flags.append("unit_converted=false")
                    observed_unconverted_rows += 1
                    dictionary_outside_kept_rows += 1
                    conv_note = f"observed_unconverted; unit={unit_out or ''}; basis={cfg.get('basis', '')}"
            elif ur.unit is None:
                # 已知指标的未知单位且无法保留时仍排除（保留旧口径）
                flags.append("unit_unresolved")
                status = "excluded_unit"
                unit_status = "unresolved"
            elif vr.value is not None:
                matrix_hint = str(rec.get("matrix", "") or "")
                converted, note = convert_unit(
                    vr.value, ur.unit, cfg["canonical_unit"], rules, matrix_hint=matrix_hint
                )
                conv_note = note
                if converted is None:
                    # 单位可识别但量纲不兼容（如干重 mg/kg dw 对水样 mg/L），沿用排除口径
                    flags.append("unit_incompatible")
                    status = "excluded_unit"
                    unit_status = "incompatible"
                else:
                    value_out = converted
                    unit_out = cfg["canonical_unit"]
                    if ur.unit != cfg["canonical_unit"]:
                        key = (str(ur.unit), cfg["canonical_unit"])
                        unit_conv_counts[key] = unit_conv_counts.get(key, 0) + 1

            # 输入规则给定 LOD 时，数值低于 LOD 记 below_lod；未知指标不判 LOD。
            if (
                value_out is not None
                and level == "observed"
                and cfg.get("_lod_from_input")
                and cfg.get("lod") is not None
                and not ur.unknown_raw
            ):
                lod_rule = as_number(cfg.get("lod"), field="lod", where=f"analytes.{analyte_norm}")
                if lod_rule is not None and value_out < lod_rule:
                    flags.append("below_lod_numeric_rule")
                    flags.append("censored_not_imputed")
                    level = "below_lod"
                    value_out = None
                    numeric_rule_below_lod_rows += 1

            # 范围校验：仅对规则提供有效范围的指标执行；字典外指标默认无范围。
            if value_out is not None:
                lo, hi = cfg.get("valid_range", [None, None])
                lo = as_number(lo, field="valid_range[0]", where=f"analytes.{analyte_norm}")
                hi = as_number(hi, field="valid_range[1]", where=f"analytes.{analyte_norm}")
                if (lo is not None and value_out < lo) or (hi is not None and value_out > hi):
                    flags.append("invalid_range")
                    flags.append("out_of_range")
                    status = "invalid_range"
                    # 超量程是可解析数值触发的量程失败，不是录入缺失哨兵；
                    # value 保留供复核（与既有边界行为一致），原始输入仍在 value_raw。
                    level = "invalid_range"

            # 低于检出限：默认只打 censored 标记，不产出任何替代值。
            # 规则约定 "Do not infer population statistics or impute missing/invalid
            # source values"，LOD/2 属统计替代，默认不做。
            if level == "below_lod":
                lod = vr.detected_limit if vr.detected_limit is not None else cfg.get("lod")
                flags.append("censored_not_imputed")
                if lod is None:
                    # LOD 取不到时仍要标记，让下游知道这行"存在但量级未知"
                    flags.append("lod_missing_for_below_lod")
                    lod_missing_rows += 1
                if emit_stat_lower and lod is not None:
                    # 仅在工单明确要求汇总口径时开启，列名带 derived_for_summary_only
                    stat_lower = lod / 2.0
                    flags.append("half_lod_derived_for_summary_only")

            dr = parse_date(rec.get("measure_date", ""), rules)
            flags.extend(dr.flags)
            if dr.source == "excel_serial":
                date_stats["excel_serial"] += 1
            elif dr.source == "format_table":
                date_stats["format_table"] += 1
            if "date_unparsed" in dr.flags:
                date_stats["unparsed"] += 1
            if "date_ambiguous" in dr.flags:
                date_stats["ambiguous"] += 1

            # 缺失标记冲突（复合标记，如 "ND/-999"）已在 parse_value 内按
            # below_lod > not_measured > entry_missing 的优先级裁决并留痕，
            # 这里只做行级统计，保证 conflicts 数量进 qc_report。
            if "missing_conflict_resolved" in flags:
                missing_conflict_rows += 1

            if "zero_ambiguous_assumed_true_zero" in flags:
                ambiguous_zero_rows += 1

            out_rows.append(
                {
                    "row_index": rec["row_index"],
                    "sample_id": rec["sample_id"],
                    "sample_id_norm": rec["sample_id_norm"],
                    "analyte": rec["analyte"],
                    "analyte_norm": rec["analyte_norm"],
                    "replicate": rec.get("replicate", ""),
                    "replicate_norm": rec["replicate_norm"],
                    "value_raw": rec.get("value_raw", ""),
                    "unit_raw": rec.get("unit_raw", "") or header_units.get("value_raw", ""),
                    "value": value_out,
                    "unit": unit_out,
                    "value_stat_lower": stat_lower,
                    "missing_level": level,
                    "unit_status": unit_status,
                    "outlier_action": "na",
                    "qc_flags": "|".join(dict.fromkeys(flags)),
                    "measure_date": dr.iso or "",
                    "measure_date_raw": rec.get("measure_date", ""),
                    "method": rec.get("method", ""),
                    "status": status,
                    "conversion_note": conv_note,
                    # 批次/基质/点位/实验室：测量表自带则沿用，没有则由登记表 join 补齐
                    "batch": str(rec.get("batch", "") or ""),
                    "matrix": str(rec.get("matrix", "") or ""),
                    "site": str(rec.get("site", "") or ""),
                    "lab": str(rec.get("lab", "") or ""),
                }
            )

        clean = pd.DataFrame(out_rows)
        log.add(
            "parse_values",
            "ok",
            {
                "rows": len(clean),
                "missing_levels": clean["missing_level"].value_counts().to_dict(),
                "unit_conversions": {f"{k[0]}->{k[1]}": v for k, v in unit_conv_counts.items()},
            },
        )

        # ---------- 6. 跨表对齐 ----------
        align_cfg = rules.get("key_alignment", {})
        left_only: list[str] = []
        right_only: list[str] = []
        if register is not None and len(register) > 0:
            register = register.copy()
            register["sample_id_norm"] = [norm_key(v, sample_spec) for v in register["sample_id"]]
            left_ids = set(clean["sample_id_norm"])
            right_ids = set(register["sample_id_norm"])
            left_only = sorted(left_ids - right_ids)
            right_only = sorted(right_ids - left_ids)
            clean.loc[clean["sample_id_norm"].isin(left_only), "status"] = clean.loc[
                clean["sample_id_norm"].isin(left_only), "status"
            ].where(
                lambda s: s != "ok", "key_unmatched_left"
            )
            clean.loc[clean["sample_id_norm"].isin(left_only), "qc_flags"] = (
                clean.loc[clean["sample_id_norm"].isin(left_only), "qc_flags"].fillna("") + "|key_unmatched_left"
            ).str.lstrip("|")
            clean = clean.merge(
                register[["sample_id_norm", "batch", "matrix", "site", "lab"]],
                on="sample_id_norm",
                how="left",
            )
        log.add(
            "align_keys",
            "ok",
            {"left_only": len(left_only), "right_only": len(right_only)},
        )

        # ---------- 7. 异常检测（指标×批次，3*IQR） ----------
        outlier_cfg = rules.get("outlier_detection", {})
        k = float(outlier_cfg.get("iqr_k", 3.0))
        min_size = int(outlier_cfg.get("min_group_size", 8))
        outlier_counts: dict[str, int] = {}
        if "batch" in clean.columns:
            group_keys = ["analyte_norm", "batch"]
        else:
            group_keys = ["analyte_norm"]
        for keys, grp in clean.groupby(group_keys, dropna=False):
            vals = pd.to_numeric(grp["value"], errors="coerce")
            vals = vals.dropna()
            if len(vals) < min_size:
                continue
            q1, q3 = vals.quantile(0.25), vals.quantile(0.75)
            iqr = q3 - q1
            if iqr == 0:
                continue
            lo, hi = q1 - k * iqr, q3 + k * iqr
            mask = (pd.to_numeric(grp["value"], errors="coerce") < lo) | (
                pd.to_numeric(grp["value"], errors="coerce") > hi
            )
            if mask.any():
                target = grp.index[mask]
                clean.loc[target, "qc_flags"] = (
                    clean.loc[target, "qc_flags"].fillna("") + "|outlier_iqr"
                ).str.lstrip("|")
                clean.loc[target, "status"] = clean.loc[target, "status"].where(
                    lambda s: s != "ok", "flagged_outlier"
                )
                label = keys if isinstance(keys, str) else "|".join(str(x) for x in keys)
                outlier_counts[label] = int(mask.sum())
        log.add("detect_outliers", "ok", {"groups_flagged": len(outlier_counts)})

        # ---------- 8. 去重 ----------
        dedup_cfg = rules.get("dedup", {})
        dedup_rows_before = len(clean)
        clean["_value_present"] = clean["value"].notna()
        clean["_method_match"] = True
        if register is not None and "method" in clean.columns:
            clean["_method_match"] = True
        sort_cols = ["_value_present"]
        ascending = [False]
        sort_cols.append("measure_date")
        ascending.append(True)
        sort_cols.append("row_index")
        ascending.append(True)
        clean = sort_by_keys(clean, sort_cols, ascending)

        dup_groups: list[dict] = []
        # 去重键必须带批次：同一样品同一指标在不同批次里各出现一次是正常记录，
        # 不能因为"看起来像重复"就合并。批次列存在时才纳入键。
        pk = ["sample_id_norm", "analyte_norm", "replicate_norm"]
        dedup_key = pk + (["batch"] if "batch" in clean.columns else [])
        # 键退化守卫：表头完全陌生时 sample_id / analyte 都解析不出来，
        # 去重键会变成同一个空键，把三个不同样品判成重复——这是静默丢行，必须挡住。
        key_unresolved = False
        dedup_status = "applied"
        approx_duplicate_groups: dict = {}
        if "sample_id_norm" in clean.columns and "analyte_norm" in clean.columns:
            sid = clean["sample_id_norm"].astype(str).str.strip()
            ana = clean["analyte_norm"].astype(str).str.strip().str.lower()
            sid_ok = bool((sid != "").any() and (sid.str.lower() != "nan").any())
            ana_ok = bool(((ana != "") & (ana != "unknown") & (ana != "nan")).any())
            key_unresolved = (not (sid_ok and ana_ok)) or conservative_on
            # 键不完整时要给量级：用"能用的那几列"拼个部分键，数出近似重复组。
            # 不删行（键不全，删就是错删），但必须让下游知道"可能有 N 组重复没处理"。
            if key_unresolved:
                partial = []
                if sid_ok:
                    partial.append("sample_id_norm")
                if ana_ok:
                    partial.append("analyte_norm")
                for col in ("replicate_norm", "unit_raw", "measure_date_raw"):
                    if col in clean.columns and clean[col].astype(str).str.strip().ne("").any():
                        partial.append(col)
                if not partial:
                    partial = ["value_raw"] if "value_raw" in clean.columns else []
                if partial:
                    dup_status = clean[partial].astype(str).duplicated(keep=False)
                    if dup_status.any():
                        sizes = clean[partial].astype(str)[dup_status].value_counts()
                        approx_duplicate_groups = {
                            "partial_key_fields": partial,
                            "candidate_groups": int(len(sizes)),
                            "candidate_rows": int(dup_status.sum()),
                            "max_group_size": int(sizes.max()) if len(sizes) else 0,
                            "note": "键不全，只做近似计数不删行；这个数表示可能有几组重复未处理，需人工核",
                        }
        similar_diff_batch = 0
        if key_unresolved:
            clean["qc_flags"] = (clean["qc_flags"].fillna("") + "|dedup_skipped_key_unresolved").str.lstrip("|")
            dedup_status = "skipped_key_unresolved"
            log.add(
                "deduplicate",
                "skipped",
                {
                    "reason": "key_unresolved",
                    "rows_kept": len(clean),
                    "dedup_status": dedup_status,
                    "approx_duplicate_groups": approx_duplicate_groups,
                    "detail": "sample_id 或 analyte 未能解析，去重键退化，已整体跳过去重以避免把不同样品判为重复；"
                    "近似重复组数只作量级提示，不据此删行",
                },
            )
        else:
            if "batch" in clean.columns:
                # 相似但不同批次：主键相同、批次不同，保留全部并标记，交给下游判断
                for keys, grp in clean.groupby(pk, dropna=False):
                    if grp["batch"].nunique(dropna=False) > 1:
                        similar_diff_batch += int(len(grp))
                        clean.loc[grp.index, "qc_flags"] = (
                            clean.loc[grp.index, "qc_flags"].fillna("") + "|similar_row_diff_batch"
                        ).str.lstrip("|")
            for keys, grp in clean.groupby(dedup_key, dropna=False):
                if len(grp) <= 1:
                    continue
                kept = grp.iloc[0]
                dropped = grp.iloc[1:]
                key_str = "|".join(str(x) for x in (keys if isinstance(keys, tuple) else (keys,)))
                dup_groups.append(
                    {
                        "key": key_str,
                        "key_fields": dedup_key,
                        "kept_row_index": int(kept["row_index"]),
                        "dropped_row_indexes": [int(v) for v in dropped["row_index"]],
                        "reason": "value_present > method_match > earliest_date > smallest_row_index",
                    }
                )
                for _, drop_row in dropped.iterrows():
                    rejects.append(
                        {**drop_row.to_dict(), "duplicate_key": key_str, "reject_reason": "duplicate_secondary"}
                    )
            clean = clean.drop_duplicates(subset=dedup_key, keep="first").reset_index(drop=True)
        clean = clean.drop(columns=["_value_present", "_method_match"], errors="ignore")
        log.add(
            "deduplicate",
            "ok",
            {
                "before": dedup_rows_before,
                "after": len(clean),
                "groups": len(dup_groups),
                "key_fields": dedup_key,
                "similar_rows_kept_by_batch": similar_diff_batch,
            },
        )

        # ---------- 9. 规则允许的填补（默认关闭） ----------
        # 规则约定：Do not infer population statistics or impute missing/invalid source values.
        # 因此任何填补都必须显式 --allow-impute 才执行，默认一个值都不造。
        imputations: list[dict] = []
        if not allow_impute:
            log.add(
                "impute_allowed",
                "skipped",
                {
                    "reason": "do_not_impute_by_task_rule",
                    "detail": "默认禁止对缺失/无效源值插补；如需按工单填补必须显式 --allow-impute",
                },
            )
        for analyte_norm, cfg in ([] if not allow_impute else analytes.items()):
            policy = cfg.get("impute_policy", "none")
            if policy == "none":
                continue
            mask_analyte = clean["analyte_norm"] == analyte_norm
            if not mask_analyte.any():
                continue
            max_share = float(cfg.get("impute_max_share", 0.0))
            group_key = "batch" if "batch" in clean.columns else None
            groups = clean[mask_analyte].groupby(group_key, dropna=False) if group_key else [
                (None, clean[mask_analyte])
            ]
            for gname, grp in groups:
                target = grp["missing_level"] == "entry_missing"
                share = float(target.sum()) / max(len(grp), 1)
                if target.sum() == 0 or share > max_share:
                    if target.sum() > 0:
                        imputations.append(
                            {
                                "analyte": analyte_norm,
                                "batch": None if gname is None else str(gname),
                                "rows": int(target.sum()),
                                "share": round(share, 4),
                                "action": "skipped_over_threshold",
                                "basis": cfg.get("basis", ""),
                                "source": cfg.get("source", ""),
                            }
                        )
                    continue
                ref = pd.to_numeric(grp.loc[~target, "value"], errors="coerce").dropna()
                if ref.empty:
                    continue
                median = float(ref.median())
                idx = grp.index[target]
                clean.loc[idx, "value"] = median
                clean.loc[idx, "missing_level"] = "imputed_batch_median"
                clean.loc[idx, "qc_flags"] = (
                    clean.loc[idx, "qc_flags"].fillna("") + "|imputed_batch_median"
                ).str.lstrip("|")
                clean.loc[idx, "status"] = "imputed_batch_median"
                imputations.append(
                    {
                        "analyte": analyte_norm,
                        "batch": None if gname is None else str(gname),
                        "rows": int(len(idx)),
                        "share": round(share, 4),
                        "action": "imputed_batch_median",
                        "value": float(fmt_float(median)),
                        "basis": cfg.get("basis", ""),
                        "source": cfg.get("source", ""),
                    }
                )
        log.add("impute_allowed", "ok", {"entries": len(imputations)}) if allow_impute else None

        # ---------- 10. 输出 clean.csv ----------
        # 没登记表就不该产出登记表字段：SKILL 写的是"跳过对齐、不产出 batch 列"。
        # 但删除必须按"确实全空"判，不能按列名——源表若本来就带一列有值的 batch，
        # 按列名删就是清掉实际数据，比留个空列严重得多。
        if register is None or register.empty:
            drop_cands = [
                c
                for c in ["batch", "matrix", "site", "lab"]
                if c in clean.columns
                and text_series(clean[c]).replace({"nan": "", "None": ""}).eq("").all()
            ]
            if drop_cands:
                clean = clean.drop(columns=drop_cands)
        cols = [c for c in rules["output"]["clean_columns"] if c in clean.columns]
        if emit_stat_lower and "value_stat_lower" in clean.columns:
            # 列名必须自解释：这是为汇总口径派生的替代值，不是观测值
            clean = clean.rename(columns={"value_stat_lower": "value_stat_lower_derived_for_summary_only"})
            cols.append("value_stat_lower_derived_for_summary_only")
        extra = [c for c in ["batch", "matrix", "site", "lab"] if c in clean.columns]
        ordered = sort_by_keys(clean, rules["output"]["sort_keys"]).reset_index(drop=True)

        # ---------- 10b. 异常判定（物理量程 + 分布诊断），在写盘前完成 ----------
        ordered, outliers = detect_outliers(
            ordered,
            cfg_analytes=analytes,
            rules=rules,
            force_retain=conservative_on,
        )
        ordered["qc_flags"] = [
            "|".join(dict.fromkeys([f for f in str(fl).split("|") if f] + (["outlier_flagged"] if act in {"retain", "cap", "exclude"} else [])))
            for fl, act in zip(ordered["qc_flags"], ordered["outlier_action"])
        ]

        clean_out = ordered[cols + extra].copy()

        # value 保留输入精度；value_display 承担展示格式化。
        # 规则明确"格式转换丢掉精度"属失败模式，因此这里不允许对 value 做有效位截断。
        repr_fmt = rules["output"].get("value_float_repr", "%.15g")
        display_fmt = rules["output"].get("display_format") or rules["output"].get("float_format") or "%.6g"

        def _repr_num(v):
            if v is None or v != v:
                return ""
            try:
                return repr_fmt % float(v)
            except Exception:
                return str(v)

        def _display_num(v):
            if v is None or v != v:
                return ""
            try:
                return display_fmt % float(v)
            except Exception:
                return str(v)

        if "value" in clean_out.columns:
            clean_out["value_display"] = clean_out["value"].map(_display_num)
            clean_out["value"] = clean_out["value"].map(_repr_num)

        # excluded_unit 行的 value 必须是空的：单位没识别，填原值会被下游当成"已换算到标准单位"，
        # 那是量纲错误。但"空着"不等于"没有观测"——原值得让人在 clean.csv 里直接看见，
        # 否则使用者看到的是"这几个观测没值"，而不是"这几个观测单位不认识"。
        # 所以 value 留空、value_display 回填原文，状态列说明原因。
        if {"status", "value_raw", "value_display"}.issubset(clean_out.columns):
            excl_mask = clean_out["status"].astype(str).str.strip().eq("excluded_unit") & clean_out[
                "value"
            ].astype(str).str.strip().eq("")
            if bool(excl_mask.any()):
                if "unit_raw" in clean_out.columns:
                    unit_txt = clean_out["unit_raw"].astype(str).str.strip().replace({"nan": "", "None": ""})
                else:
                    unit_txt = pd.Series([""] * len(clean_out), index=clean_out.index)
                clean_out.loc[excl_mask, "value_display"] = (
                    clean_out.loc[excl_mask, "value_raw"].astype(str).str.strip()
                    + " "
                    + unit_txt.loc[excl_mask]
                    + "（unit_unresolved，未换算）"
                )
        for col in ["value_stat_lower_derived_for_summary_only"]:
            if col in clean_out.columns:
                clean_out[col] = clean_out[col].map(_repr_num)

        clean_path = output_dir / "clean.csv"
        clean_out.to_csv(clean_path, index=False, encoding="utf-8")

        rejects_path = output_dir / "rejects.csv"
        if rejects:
            pd.DataFrame(rejects).to_csv(rejects_path, index=False, encoding="utf-8")
        else:
            pd.DataFrame(columns=["row_index", "reject_reason"]).to_csv(
                rejects_path, index=False, encoding="utf-8"
            )
        log.add("write_clean", "ok", {"path": str(clean_path), "rows": len(clean_out)})

        # ---------- 11. qc_report ----------
        level_counts = {a: {} for a in analytes}
        for analyte_norm, grp in clean_out.groupby("analyte_norm"):
            vc = grp["missing_level"].fillna("observed").replace("", "observed").value_counts()
            level_counts[analyte_norm] = {str(k): int(v) for k, v in vc.items()}

        field_issues = []
        for analyte_norm, grp in clean_out.groupby("analyte_norm"):
            n = len(grp)
            numeric = pd.to_numeric(grp["value"], errors="coerce")
            missing = int(numeric.isna().sum())
            field_issues.append(
                {
                    "field": "value",
                    "analyte": analyte_norm,
                    "rows": n,
                    "missing_rows": missing,
                    "missing_rate": round(missing / n, 4) if n else 0.0,
                    "action": "level_tagged_no_impute"
                    if analytes.get(analyte_norm, {}).get("impute_policy", "none") == "none"
                    else "tagged_then_rule_imputed",
                    "basis": analytes.get(analyte_norm, {}).get("basis", ""),
                }
            )

        probe_map = {Path(p["path"]).name: p for p in probes}
        reconciliation = reconcile_quality_report(input_dir, case, clean_out)

        cleaning_decisions, decisions_df = build_cleaning_decisions(
            clean_out=clean_out,
            rejects=rejects,
            probes=probes,
            schema_maps=schema_maps,
            header_units=header_units,
            raw_input_rows=raw_input_rows,
            key_conflicts=key_conflicts,
            date_stats=date_stats,
            unit_conv_counts=unit_conv_counts,
            outliers=outliers,
            dup_groups=dup_groups,
            approx_duplicate_groups=approx_duplicate_groups,
            dedup_status=dedup_status,
            similar_diff_batch=similar_diff_batch,
            dedup_key=dedup_key,
            unmapped_tokens=unmapped_tokens,
            level_counts=level_counts,
            imputations=imputations,
            left_only=left_only,
            right_only=right_only,
            allow_impute=allow_impute,
            register_present=register is not None and not register.empty,
            lod_missing_rows=lod_missing_rows,
            ambiguous_zero_rows=ambiguous_zero_rows,
            missing_conflict_rows=missing_conflict_rows,
            outlier_method=str((rules.get("outlier_detection") or {}).get("method") or ""),
        )
        decisions_path = output_dir / "decisions.csv"
        decisions_df.to_csv(decisions_path, index=False, encoding="utf-8")
        cleaning_decisions["row_decisions_csv_bytes"] = int(decisions_path.stat().st_size)
        log.add(
            "write_decisions",
            "ok",
            {"path": str(decisions_path), "rows": int(len(decisions_df)), "classes": len(cleaning_decisions["classes"])},
        )

        qc_report = {
            "case_id": case_id,
            "rules_version": rules.get("rules_version"),
            "inputs": [
                {
                    "file": p.name,
                    "encoding": probe_map[p.name]["encoding"],
                    "delimiter": probe_map[p.name]["delimiter"],
                    "has_bom": probe_map[p.name]["has_bom"],
                }
                for p in inputs
            ],
            "row_accounting": {
                "input_rows": raw_input_rows,
                "structural_rejected": int(
                    sum(1 for r in rejects if r.get("reject_reason") in {"structural_note_row", "empty_row"})
                ),
                "duplicates_dropped": int(sum(1 for r in rejects if r.get("reject_reason") == "duplicate_secondary")),
                "dropped_rows": int(
                    sum(1 for r in rejects if r.get("reject_reason") in {"structural_note_row", "empty_row", "duplicate_secondary"})
                ),
                "output_rows": int(len(clean_out)),
            },
            "field_issues": field_issues,
            "missing_by_level": level_counts,
            "anomalies": {
                "outlier_groups": outlier_counts,
                "invalid_range_rows": int((clean_out["status"] == "invalid_range").sum()),
                "excluded_unit_rows": int((clean_out["status"] == "excluded_unit").sum()),
                "unmapped_analyte_rows": int((clean_out["status"] == "unmapped_analyte").sum()),
                "lod_missing_for_below_lod_rows": lod_missing_rows,
                "ambiguous_zero_rows": ambiguous_zero_rows,
                "missing_conflict_rows": missing_conflict_rows,
                "dictionary_outside_rows": int(dictionary_outside_rows),
                "dictionary_outside_kept_rows": int(dictionary_outside_kept_rows),
                "unit_unknown_kept_rows": int(unit_unknown_kept_rows),
                "observed_unconverted_rows": int(observed_unconverted_rows),
                "numeric_rule_below_lod_rows": int(numeric_rule_below_lod_rows),
            },
            "input_rules": input_rules,
            "unit_policy": {
                "known_unit": "按量纲换算到指标规范单位并留 factor/basis",
                "unknown_unit": "保留原单位与原数值，unit_converted=false，不排除该行",
                "dictionary_outside_analyte": "保留可解析数值，unit_basis=observed_unconverted，不判物理量程与 LOD",
                "zero_policy": "未知指标默认 true_zero 并写 zero_basis=default_observed_zero；输入规则明确未检出/无效时按规则分级",
            },
            "outliers": {
                "method": (rules.get("outlier_detection") or {}).get("method"),
                "criteria": {
                    "range": "valid_range（每指标物理/方法量程）",
                    "iqr_k": (rules.get("outlier_detection") or {}).get("iqr_k"),
                    "mad_z_threshold": (rules.get("outlier_detection") or {}).get("mad_z_threshold"),
                    "min_group_size": (rules.get("outlier_detection") or {}).get("min_group_size"),
                },
                "action_policy": (rules.get("outlier_detection") or {}).get("action"),
                "counts": outliers.get("counts", {}),
                "flagged": int(outliers.get("flagged", 0)),
                "groups": outliers.get("groups", []),
                "basis": (rules.get("outlier_detection") or {}).get("basis"),
            },
            "value_precision": {
                "policy": "preserve_input_precision",
                "value_repr": (rules.get("output") or {}).get("value_float_repr"),
                "display_column": "value_display",
                "display_repr": (rules.get("output") or {}).get("display_format"),
                "note": "value 不四舍五入；如需按有效位规整只改 value_display，逐条依据记在 field_issues",
            },
            "work_order": work_order_info,
            "unmapped_tokens": {
                "count": int(sum(unmapped_tokens.values())),
                "distinct": len(unmapped_tokens),
                "tokens": dict(sorted(unmapped_tokens.items(), key=lambda kv: -kv[1])),
                "samples": unmapped_token_rows,
                "policy": "词表未收录的标记一律按 not_measured 处理并记账，不静默当漏录或真零",
            },
            "dup_groups": dup_groups,
            "dedup_status": dedup_status,
            "approx_duplicate_groups": approx_duplicate_groups,
            "unit_conversions": [
                {"from": k[0], "to": k[1], "rows": v} for k, v in sorted(unit_conv_counts.items())
            ],
            "date_conversions": date_stats,
            "key_alignment": {
                "left_only_sample_ids": left_only,
                "right_only_sample_ids": right_only,
            },
            "key_normalization_conflicts": {str(k): int(v) for k, v in key_conflicts.items()},
            "imputation": imputations,
            "impute_enabled": bool(allow_impute),
            "stat_lower_emitted": bool(emit_stat_lower),
            "dedup_key_fields": list(dedup_key),
            "similar_rows_kept_by_batch": int(similar_diff_batch),
            "report_vs_clean": reconciliation,
            "cleaning_decisions": cleaning_decisions,
        }
        # 混合类型计数只在 >0 时进 qc_report：正常输入不产生这个键，报告不漂移
        if outliers.get("mixed_dtype_coerced"):
            qc_report["outliers"]["mixed_dtype_coerced"] = outliers["mixed_dtype_coerced"]
        qc_path = output_dir / "qc_report.json"
        qc_path.write_text(json.dumps(qc_report, ensure_ascii=False, indent=2), encoding="utf-8")
        log.add("write_qc_report", "ok", {"path": str(qc_path)})

        schema_path = output_dir / "schema.json"
        schema_path.write_text(json.dumps(schema, ensure_ascii=False, indent=2), encoding="utf-8")

        if input_rules.get("loaded"):
            (output_dir / "rules_snapshot.yaml").write_text(
                yaml.safe_dump(rules, allow_unicode=True, sort_keys=False), encoding="utf-8"
            )
        else:
            shutil.copyfile(rules_path, output_dir / "rules_snapshot.yaml")

        # ---------- 12. manifest ----------
        # 汇总所有"不能静默"的情况，进 result.json 的 flags 字段
        result_flags: list[str] = []
        input_inventory = build_input_inventory(raw_frame, extraction)
        for info in schema_maps:
            if info.get("low_confidence"):
                result_flags.append(
                    f"schema_low_confidence:{info['table_kind']}={info.get('required_hit_rate', info['mapping_hit_rate'])}"
                )
            if info.get("unmapped_standard"):
                result_flags.append("schema_unmapped_columns:" + ",".join(info["unmapped_standard"]))
            if info.get("unmapped_columns"):
                result_flags.append("schema_ignored_columns:" + ",".join(info["unmapped_columns"][:5]))
        if unmapped_tokens:
            result_flags.append(f"unmapped_tokens:{sum(unmapped_tokens.values())}")
        if lod_missing_rows:
            result_flags.append(f"lod_missing_for_below_lod:{lod_missing_rows}")
        if ambiguous_zero_rows:
            result_flags.append(f"ambiguous_zero_assumed_true_zero:{ambiguous_zero_rows}")
        if missing_conflict_rows:
            result_flags.append(f"missing_marker_conflict_resolved:{missing_conflict_rows}")
        if similar_diff_batch:
            result_flags.append(f"similar_row_kept_by_batch:{similar_diff_batch}")
        if dictionary_outside_kept_rows:
            result_flags.append(f"dictionary_outside_analyte_kept:{dictionary_outside_kept_rows}")
        if unit_unknown_kept_rows:
            result_flags.append(f"unit_unknown_kept_raw:{unit_unknown_kept_rows}")
        if observed_unconverted_rows:
            result_flags.append(f"unit_basis_observed_unconverted:{observed_unconverted_rows}")
        if numeric_rule_below_lod_rows:
            result_flags.append(f"below_lod_numeric_rule:{numeric_rule_below_lod_rows}")
        # 去重被跳过必须进顶层 flags：下游看 result.json 就要知道 n 可能被抬高，
        # 不能只在 qc_report 深处留一条。
        if dedup_status == "skipped_key_unresolved":
            ad = approx_duplicate_groups or {}
            result_flags.append(
                f"dedup_skipped_key_unresolved:approx_duplicate_groups={ad.get('candidate_groups', 0)},"
                f"rows={ad.get('candidate_rows', 0)}"
            )
        if reconciliation["mismatch_count"]:
            result_flags.append(f"quality_report_mismatch:{reconciliation['mismatch_count']}")
        if outliers.get("flagged"):
            oc = outliers.get("counts", {})
            result_flags.append(
                f"outliers_flagged:{outliers['flagged']}"
                f"(retain={oc.get('retain', 0)},cap={oc.get('cap', 0)},"
                f"exclude={oc.get('exclude', 0)},range={oc.get('retain_range_violation', 0)})"
            )
        # 混合列被转成缺失的格数进顶层 flags：读者不必翻到 qc_report 深处才知道
        _mixed = dict(outliers.get("mixed_dtype_coerced", {}) or {})
        for _col, _n in (reconciliation.get("mixed_dtype_coerced", {}) or {}).items():
            _mixed[_col] = _mixed.get(_col, 0) + int(_n)
        if any(v for v in _mixed.values()):
            result_flags.append(
                "mixed_dtype_coerced:" + ",".join(f"{k}={v}" for k, v in sorted(_mixed.items()) if v)
            )
        if work_order_info.get("emit_stat_lower"):
            result_flags.append("stat_lower_requested_by_work_order")
        result_flags.append("do_not_impute:on" if not allow_impute else "impute_enabled_by_flag")
        result_flags.append(
            "stat_lower:off" if not emit_stat_lower else "stat_lower:derived_for_summary_only"
        )
        if not result_flags:
            result_flags.append("none")

        manifest = {
            "package": "research-data-cleaning",
            "case_id": case_id,
            "python": platform.python_version(),
            "platform": platform.platform(),
            "deps": {"pandas": pd.__version__, "pyyaml": yaml.__version__},
            "random_seed": rules["output"].get("random_seed"),
            "rules_sha256": sha256_of(rules_path),
            "rules_snapshot_sha256": sha256_of(output_dir / "rules_snapshot.yaml"),
            "input_rules_sources": input_rules.get("sources", []),
            "inputs": [
                {"file": p.name, "sha256": sha256_of(p), "bytes": p.stat().st_size} for p in inputs
            ],
            "outputs": {
                "clean_csv": "clean.csv",
                "rejects_csv": "rejects.csv",
                "qc_report": "qc_report.json",
                "schema": "schema.json",
                "decisions_csv": "decisions.csv",
                "run_log": "run.jsonl",
                "rules_snapshot": "rules_snapshot.yaml",
            },
            "steps": [r["step"] for r in log.rows],
            "float_format": rules["output"].get("float_format"),
        }
        (output_dir / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        log.add("write_manifest", "ok", {"rules_sha256": manifest["rules_sha256"]})

        result_findings: list[dict] = []
        if left_only or right_only:
            result_findings.append(
                {
                    "code": "key_alignment_gap",
                    "message": "measurements 与 lab_register 存在无法互相匹配的样品号，已保留并标记，未静默丢弃",
                    "affected_rows": len(left_only) + len(right_only),
                    "evidence": "qc_report.json#key_alignment",
                }
            )
        if dictionary_outside_kept_rows:
            result_findings.append(
                {
                    "code": "dictionary_outside_analyte_kept",
                    "message": "字典外指标保留可解析数值与观察单位，未按内置量程/LOD判定，已写入 uncertainties",
                    "affected_rows": int(dictionary_outside_kept_rows),
                    "evidence": "qc_report.json#anomalies.dictionary_outside_kept_rows",
                }
            )
        if unit_unknown_kept_rows:
            result_findings.append(
                {
                    "code": "unit_unknown_kept_raw",
                    "message": "未知单位行保留原单位与原值，unit_converted=false，不排除该行",
                    "affected_rows": int(unit_unknown_kept_rows),
                    "evidence": "qc_report.json#anomalies.unit_unknown_kept_rows",
                }
            )
        result_uncertainties = [
            "below_lod 行只打 censored 标记，未产出任何替代值：默认禁止对缺失/无效源值插补，LOD/2 亦不做",
            "若工单明确要求汇总口径的左截断替代，需显式 --emit-stat-lower，产出的列名为 "
            "value_stat_lower_derived_for_summary_only，不得当作观测值",
            "未做任何缺失值填补；imputed_batch_median 只有在显式 --allow-impute 时才可能出现",
        ]
        if dictionary_outside_kept_rows:
            result_uncertainties.append(
                f"字典外指标 {dictionary_outside_kept_rows} 行保留原始数值与观察单位（unit_basis=observed_unconverted），"
                "未按内置物理量程与 LOD 判定；如输入规则提供 LOD/量程则按输入规则执行"
            )
        if unit_unknown_kept_rows:
            result_uncertainties.append(
                f"未知单位 {unit_unknown_kept_rows} 行保留原单位与原数值，unit_converted=false，未做量纲换算"
            )
        if input_rules.get("loaded"):
            result_uncertainties.append(
                "输入规则已并入内置规则，冲突字段以输入规则优先；source/basis 见 input_rules 与 rules_snapshot.yaml"
            )
        result.update(
            {
                "status": "ok",
                "outputs": manifest["outputs"],
                "rows": qc_report["row_accounting"],
                "columns": list(clean_out.columns),
                "findings": result_findings,
                "missing_level_counts": level_counts,
                "flags": result_flags,
                "unmapped_tokens": {
                    "count": int(sum(unmapped_tokens.values())),
                    "distinct": len(unmapped_tokens),
                    "tokens": dict(sorted(unmapped_tokens.items(), key=lambda kv: -kv[1])),
                    "policy": "unknown tokens -> not_measured + logged, never silent null/zero",
                },
                "uncertainties": result_uncertainties,
                "input_rules": input_rules,
                "unit_policy": qc_report.get("unit_policy"),
                "schema_declared": [
                    "case_id",
                    "status",
                    "outputs",
                    "rows",
                    "columns",
                    "findings",
                    "missing_level_counts",
                    "uncertainties",
                ],
                "reconciliation": {
                    "checked": reconciliation["checked"],
                    "mismatch_count": reconciliation["mismatch_count"],
                    "mismatches": reconciliation["mismatches"][:20],
                },
                "extraction": extraction,
                "input_inventory": input_inventory,
                "input_keys": input_keys,
                "case_file": case_file_info,
                "conservative_mode": {
                    "enabled": bool(conservative),
                    "applied": bool(conservative_on),
                    "input_confidence": round(input_confidence, 3),
                    "input_confidence_formula": confidence_components,
                    "threshold": conservative_threshold,
                    "triggered_by": triggered_by,
                    "reference_signals": reference_signals,
                    "skipped_actions": ["dedup", "outlier_action", "uncertain_unit_conversion"] if conservative_on else [],
                    "kept_actions": ["encoding", "whitespace", "structure", "certain_unit_conversion"],
                    "requires_review": requires_review,
                    "principle": "输入置信度仅作参考；只有核心必需列缺失或数值确实无法恢复时才进入保守降级。字典外指标、未知单位但数值完整保留并写 uncertainties/flags",
                },
                "evidence": {
                    "work_order": work_order_info,
                    "outliers": {
                        "method": (rules.get("outlier_detection") or {}).get("method"),
                        "counts": outliers.get("counts", {}),
                        "detail": "qc_report.json#outliers",
                    },
                    "value_precision": {
                        "value_column": "preserve_input_precision",
                        "display_column": "value_display",
                        "detail": "qc_report.json#value_precision",
                    },
                },
            }
        )
    except Exception as exc:  # noqa: BLE001 - 顶层兜底必须记录完整堆栈
        log.add("pipeline_error", "failed", {"error": repr(exc), "trace": traceback.format_exc(limit=5)})
        result["errors"].append({"type": type(exc).__name__, "message": str(exc)})
        result["status"] = "failed"
        # 失败也必须交出合法 result.json：契约字段一个不能少，只是值取"空/未产出"
        result.setdefault("case_id", result.get("case_id") or input_dir.name)
        result.setdefault("outputs", {})
        result["rows"] = {"input_rows": 0, "output_rows": 0, "dropped_rows": 0}
        result["columns"] = []
        is_mixed_dtype = isinstance(exc, ColumnTypeError)
        result["findings"] = [
            {
                "code": "mixed_dtype_comparison" if is_mixed_dtype else "pipeline_failed",
                "message": str(exc) if is_mixed_dtype else f"{type(exc).__name__}: {exc}",
                "affected_rows": None,
                "evidence": "run.jsonl#pipeline_error",
            }
        ]
        result["missing_level_counts"] = {}
        result["uncertainties"] = (
            ["该列同时含数值与文本，比较已中止；请按 errors[0] 定位具体行，或在输入侧统一该列类型"]
            if is_mixed_dtype
            else ["流程中断，本案例无可用清洗结果，需按 run.jsonl 定位后重跑"]
        )
        # 失败报告也要 12 字段齐：使用者看的是"有没有产物"，不是"失败得漂不漂亮"
        result.setdefault("extraction", {"path": "none", "tool": "", "rows": 0, "cols": 0, "blocked": True})
        result.setdefault("flags", ["mixed_dtype_comparison" if is_mixed_dtype else "pipeline_failed"])
        result.setdefault("errors_detail", {"trace": traceback.format_exc(limit=20).splitlines()})
        result["schema_declared"] = [
            "case_id",
            "status",
            "outputs",
            "rows",
            "columns",
            "findings",
            "missing_level_counts",
            "uncertainties",
        ]

    # 有东西进了 requires_review，对外就不能报 ok——否则使用者看到的是"一切正常"
    # 外加一堆它不知道该不该信的东西。ok 只留给"该做的都做了且无保留"。
    if requires_review and result.get("status") == "ok":
        result["status"] = "partial"
        flags_list = result.get("flags") or []
        flags_list.append(f"status_partial_requires_review:{len(requires_review)}")
        result["flags"] = flags_list

    complete_result(
        result,
        case=case,
        failure=(result.get("status") == "failed"),
    )
    (output_dir / "result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description="科研数据清洗管线")
    parser.add_argument("--input-dir", default="/input")
    parser.add_argument("--output-dir", default="/app/output")
    parser.add_argument("--rules", default=str(Path(__file__).resolve().parent.parent / "rules" / "rules.yaml"))
    parser.add_argument(
        "--emit-stat-lower",
        action="store_true",
        help="产出低于检出限的统计替代值（LOD/2），列名带 derived_for_summary_only。"
        "默认关闭：默认禁止对缺失/无效源值做插补，只有工单明确要求汇总口径时才开",
    )
    parser.add_argument(
        "--allow-impute",
        action="store_true",
        help="允许按 rules 的 impute_policy 做批次中位数填补。默认关闭：默认禁止插补",
    )
    parser.add_argument(
        "--delimiter",
        default=None,
        help="显式指定分隔符（如 ';' 或 'U+FF1B'），越过分隔符守卫，用于全角标点或非常规分隔的表",
    )
    parser.add_argument(
        "--conservative-threshold",
        type=float,
        default=0.6,
        help="保守模式触发阈值（input_confidence 低于此值时只做无损动作）。默认 0.6；"
        "调此参数只影响触发点，不改判定逻辑，便于复算",
    )
    parser.add_argument(
        "--no-conservative",
        action="store_true",
        help="关闭保守模式。默认开：输入置信度低于 0.6 时只做无损动作，"
        "判缺失态/判异常/去重/不确定的单位换算一律不做，改列进 requires_review",
    )
    parser.add_argument(
        "--delimiter-hex",
        default=None,
        help="用码位指定分隔符（如 FF1B），与 --delimiter 等价但不受终端编码影响；LANG=C 下优先用这个",
    )
    parser.add_argument(
        "--single-column-ok",
        action="store_true",
        help="承认输入是合法单列形态（长表/键值对/逐行日志），不因切不出两列而 blocked",
    )
    args = parser.parse_args()
    try:
        if os.environ.get("CLEAN_FORCE_BOOT_FAIL") == "1":
            # 自证开关：让入口层真的抛一次，验证兜底不是写在纸上
            raise RuntimeError("forced boot failure (CLEAN_FORCE_BOOT_FAIL=1)")
        result = run(
            Path(args.input_dir),
            Path(args.output_dir),
            Path(args.rules),
            emit_stat_lower=args.emit_stat_lower,
            allow_impute=args.allow_impute,
            delimiter=args.delimiter_hex or args.delimiter,
            single_column_ok=args.single_column_ok,
            conservative=not args.no_conservative,
            conservative_threshold=args.conservative_threshold,
        )
    except BaseException as exc:  # noqa: BLE001
        # 结构保证：无论哪个函数、哪一行炸，都要留下一份最小合法 result.json。
        # 上一版的教训是初始化顺序错了就"一个字节都没写出来"——那是最坏的失败，
        # 因为上层连"失败"都看不到。兜底放在入口，不靠人记得每个函数都初始化。
        import traceback

        out = Path(args.output_dir)
        out.mkdir(parents=True, exist_ok=True)
        tb = traceback.format_exc(limit=20).splitlines()
        # 混合列比较失败要单独给码：使用者看到 mixed_dtype_comparison 就知道
        # 是"某一列里数值和文本混着"，而不是笼统的"管线炸了"。
        is_mixed_dtype = isinstance(exc, ColumnTypeError)
        case_for_contract: dict = {}
        try:
            raw_case = Path(args.input_dir) / "case.json"
            if raw_case.exists():
                loaded_case = json.loads(raw_case.read_text(encoding="utf-8"))
                if isinstance(loaded_case, dict):
                    case_for_contract = loaded_case
        except Exception:  # noqa: BLE001 - 兜底分支不能再因 case.json 解析失败而抛出
            case_for_contract = {}
        minimal = {
            "case_id": case_for_contract.get("case_id") or Path(args.input_dir).name or "unknown",
            "status": "failed",
            "outputs": {},
            "errors": [{"type": type(exc).__name__, "message": str(exc), "where": "main"}],
            "rows": {"input_rows": 0, "output_rows": 0, "dropped_rows": 0},
            "columns": [],
            "findings": [
                {
                    "code": "mixed_dtype_comparison" if is_mixed_dtype else "uncaught_exception",
                    "message": str(exc) if is_mixed_dtype else f"{type(exc).__name__}: {exc}",
                    "affected_rows": None,
                    "evidence": "result.json#errors",
                }
            ],
            "missing_level_counts": {},
            "uncertainties": ["流程在最外层中断，本案例无清洗结果；traceback 见 errors[0].trace"],
            "schema_declared": [
                "case_id", "status", "outputs", "errors", "rows",
                "columns", "findings", "missing_level_counts", "uncertainties", "schema_declared",
            ],
            "extraction": None,
            "flags": ["uncaught_exception"],
            "errors_detail": {"trace": tb[:20]},
        }
        complete_result(minimal, case=case_for_contract, failure=True)
        (out / "result.json").write_text(json.dumps(minimal, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({"status": minimal["status"], "case_id": minimal["case_id"], "uncaught": type(exc).__name__}, ensure_ascii=False))
        return 0
    print(json.dumps({"status": result["status"], "case_id": result.get("case_id")}, ensure_ascii=False))
    # 失败也要交出可交付报告（合法 result.json + 明确 findings），保持退出码 0；
    # 仅未预期状态返回 1，避免把契约化的失败报告误判为进程崩溃。
    return 0 if result["status"] in {"ok", "partial", "failed"} else 1


if __name__ == "__main__":
    raise SystemExit(main())