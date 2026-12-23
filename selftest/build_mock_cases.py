"""生成科研数据清洗的自测夹具与金标准。

所有夹具均为**合成数据**（case.json 里 provenance=synthetic），用于自测与演示，
仅用于本机自测，不代表外部实际输入；夹具与金标准均由本生成器同步产生。

用法：
    python build_mock_cases.py --out <fixtures 目录>

产物（每例）：
    input/measurements.*  input/lab_register.csv  input/case.json
    input/task.md  input/data_dictionary.md  input/qc_rules.md  input/work_order.md
    _golden/clean_truth.csv  _golden/expectations.json
"""

from __future__ import annotations

import argparse

# 基础种子：夹具与金标准都由它派生，改它即可换一套同规格数据。
BASE_SEED = 1101
import json
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

HERE = Path(__file__).resolve().parent
RULES_PATH = HERE.parent / "rules" / "rules.yaml"

ANALYTES = ["PH", "NO3-N", "NH4-N", "TP", "COD", "TSS", "CU", "PB", "ZN", "EC", "TURB"]

DRAW = {
    "PH": ("uniform", 6.4, 8.3),
    "NO3-N": ("lognormal", 1.2, 1.1),
    "NH4-N": ("lognormal", 0.6, 1.2),
    "TP": ("lognormal", 0.35, 1.1),
    "COD": ("lognormal", 60.0, 0.9),
    "TSS": ("lognormal", 30.0, 1.2),
    "CU": ("lognormal", 12.0, 1.1),
    "PB": ("lognormal", 2.0, 1.3),
    "ZN": ("lognormal", 55.0, 1.2),
    "EC": ("lognormal", 420.0, 0.8),
    "TURB": ("lognormal", 9.0, 1.3),
}

# 展示单位：canonical -> [(展示单位, 换算系数 factor 使 value_display = value_canonical * factor)]
DISPLAY_UNITS = {
    "NO3-N": [("mg/L", 1.0), ("ug/L", 1000.0)],
    "NH4-N": [("mg/L", 1.0), ("ug/L", 1000.0)],
    "TP": [("mg/L", 1.0), ("ug/L", 1000.0)],
    "COD": [("mg/L", 1.0), ("ppm", 1.0)],
    "TSS": [("mg/L", 1.0), ("ppm", 1.0)],
    "CU": [("ug/L", 1.0), ("mg/L", 0.001), ("ppb", 1.0)],
    "PB": [("ug/L", 1.0), ("mg/L", 0.001)],
    "ZN": [("ug/L", 1.0), ("mg/L", 0.001)],
    "EC": [("uS/cm", 1.0), ("mS/cm", 0.001)],
    "TURB": [("NTU", 1.0), ("FNU", 1.0)],
    "PH": [("-", 1.0), ("", 1.0)],
}

ANALYTE_RAW_VARIANTS = {
    "PH": ["pH", "PH", "酸碱度"],
    "NO3-N": ["NO3-N", "no3n", "硝酸盐氮"],
    "NH4-N": ["NH4-N", "NH4N", "氨氮"],
    "TP": ["TP", "总磷"],
    "COD": ["COD", "CODCr", "化学需氧量"],
    "TSS": ["TSS", "SS", "悬浮物"],
    "CU": ["Cu", "CU", "铜"],
    "PB": ["Pb", "PB"],
    "ZN": ["Zn", "ZN"],
    "EC": ["EC", "电导率"],
    "TURB": ["TURB", "浊度"],
}

METHODS = ["ICP-MS", "IC", "SP", "重量法", "电极法", "浊度法"]


def sample_id_norm(raw: str) -> str:
    import re

    text = str(raw).strip().replace(" ", "").replace("\u3000", "").upper()
    return re.sub(r"^S[-_ ]?0*(\d+)$", r"S-\1", text, flags=re.IGNORECASE)


def load_rules() -> dict:
    with RULES_PATH.open("r", encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def draw_value(analyte: str, rng: np.random.Generator) -> float:
    kind, a, b = DRAW[analyte]
    if kind == "uniform":
        return float(rng.uniform(a, b))
    return float(rng.lognormal(mean=np.log(a), sigma=b))


def make_truth(samples: list[str], rng: np.random.Generator, zero_variance: bool = False) -> pd.DataFrame:
    rows = []
    for sample in samples:
        for analyte in ANALYTES:
            for rep in ["R1", "R2"]:
                if zero_variance and analyte in {"PH", "TURB"}:
                    value = 7.00 if analyte == "PH" else 5.00
                else:
                    value = draw_value(analyte, rng)
                rows.append(
                    {
                        "sample_id": sample,
                        "sample_id_norm": sample_id_norm(sample),
                        "analyte_norm": analyte,
                        "replicate_norm": rep,
                        "value_true": round(value, 6),
                        "level_true": "observed",
                        "status_expect": "ok",
                        "date_true": "2023-06-15",
                    }
                )
    return pd.DataFrame(rows)


def inject(truth: pd.DataFrame, rng: np.random.Generator, faults: dict) -> tuple[pd.DataFrame, list[dict]]:
    """把真值表变成带故障的原始转录表，同时改写金标准期望。

    关键顺序：先给**所有行**填正常值与正常单位，再用互不重叠的抽样池覆盖故障，
    避免"抽出用于格式扰动的行反而丢掉正常值"这类夹具自身错误。
    """
    df = truth.copy()
    n = len(df)
    df["value_raw"] = ""
    df["unit_raw"] = ""
    df["measure_date_raw"] = ""
    df["sample_id_raw"] = df["sample_id"]
    df["analyte_raw"] = df["analyte_norm"]
    df["replicate_raw"] = df["replicate_norm"]
    df["method"] = [METHODS[i % len(METHODS)] for i in range(n)]

    rules = load_rules()

    # ---------- 1) 全部行先填正常值 ----------
    for i in range(n):
        analyte = df.at[i, "analyte_norm"]
        units = DISPLAY_UNITS.get(analyte, [("mg/L", 1.0)])
        unit, factor = units[int(rng.integers(0, len(units)))]
        shown = df.at[i, "value_true"] * factor
        text = f"{shown:.8g}"
        if analyte == "PH":
            df.at[i, "value_raw"] = text
            df.at[i, "unit_raw"] = ""
            continue
        df.at[i, "value_raw"] = text
        df.at[i, "unit_raw"] = unit
        if rng.random() < 0.06:
            df.at[i, "unit_raw"] = unit.lower()
        if rng.random() < 0.05:
            df.at[i, "value_raw"] = f"{text} {unit}"
            df.at[i, "unit_raw"] = ""

    # ---------- 2) 值类故障：用互不重叠的抽样池 ----------
    pool = list(range(n))
    rng.shuffle(pool)

    def take(count: int, predicate=None) -> list[int]:
        picked = []
        for idx in list(pool):
            if predicate is not None and not predicate(idx):
                continue
            picked.append(idx)
            pool.remove(idx)
            if len(picked) >= count:
                break
        return picked

    # 超量程（小数点位错）
    for i in take(faults.get("invalid_range", 0)):
        analyte = df.at[i, "analyte_norm"]
        hi = rules["analytes"][analyte]["valid_range"][1]
        df.at[i, "value_raw"] = f"{hi * 10:.6g}"
        df.at[i, "unit_raw"] = rules["analytes"][analyte]["canonical_unit"]
        df.at[i, "level_true"] = "observed"
        df.at[i, "value_true"] = np.nan
        df.at[i, "status_expect"] = "invalid_range"

    # 单位不兼容（干重单位，无法换算到水样浓度）
    for i in take(faults.get("unit_incompatible", 0), predicate=lambda i: df.at[i, "analyte_norm"] != "PH"):
        df.at[i, "unit_raw"] = "mg/kg dw"
        df.at[i, "status_expect"] = "excluded_unit"
        df.at[i, "level_true"] = "observed"
        df.at[i, "value_true"] = np.nan

    # 低于检出限
    for i in take(faults.get("below_lod", 0), predicate=lambda i: rules["analytes"][df.at[i, "analyte_norm"]].get("lod") is not None):
        analyte = df.at[i, "analyte_norm"]
        lod = rules["analytes"][analyte]["lod"]
        style = int(rng.integers(0, 3))
        if style == 0:
            df.at[i, "value_raw"] = "<LOD"
        elif style == 1:
            df.at[i, "value_raw"] = "ND"
        else:
            df.at[i, "value_raw"] = f"<{lod:.3g}"
        df.at[i, "unit_raw"] = ""
        df.at[i, "level_true"] = "below_lod"
        df.at[i, "value_true"] = np.nan

    # 未检测
    for i in take(faults.get("not_measured", 0)):
        df.at[i, "value_raw"] = ["NM", "未测", "-"][int(rng.integers(0, 3))]
        df.at[i, "unit_raw"] = ""
        df.at[i, "level_true"] = "not_measured"
        df.at[i, "value_true"] = np.nan

    # 录入缺失（哨兵值）
    sentinels = ["", "NA", "N/A", "-999", "-999.0", " ", "NULL"]
    for i in take(faults.get("entry_missing", 0)):
        df.at[i, "value_raw"] = sentinels[int(rng.integers(0, len(sentinels)))]
        df.at[i, "unit_raw"] = ""
        df.at[i, "level_true"] = "entry_missing"
        df.at[i, "value_true"] = np.nan

    # 真值 0（仅 zero_is_valid 指标）
    for i in take(faults.get("true_zero", 0), predicate=lambda i: df.at[i, "analyte_norm"] in {"TSS", "TURB"}):
        analyte = df.at[i, "analyte_norm"]
        df.at[i, "value_raw"] = "0"
        df.at[i, "unit_raw"] = "mg/L" if analyte == "TSS" else "NTU"
        df.at[i, "level_true"] = "true_zero"
        df.at[i, "value_true"] = 0.0

    # ---------- 3) 格式类故障：可以落在任意行，不影响值的期望 ----------
    format_pool = list(range(n))
    rng.shuffle(format_pool)

    for i in format_pool[: faults.get("key_variants", 0)]:
        num = int(str(df.at[i, "sample_id_raw"]).split("-")[-1])
        style = int(rng.integers(0, 4))
        df.at[i, "sample_id_raw"] = [f"s-{num:03d}", f" S-{num:03d} ", f"S_{num}", f"S-{num:03d}"][style]

    for i in format_pool[: faults.get("analyte_variants", 0)]:
        analyte = df.at[i, "analyte_norm"]
        variants = ANALYTE_RAW_VARIANTS.get(analyte, [analyte])
        df.at[i, "analyte_raw"] = variants[int(rng.integers(0, len(variants)))]

    for i in format_pool[: faults.get("empty_replicate", 0)]:
        # 只把 R1 的写法清空：清空 R2 会让它归一成 R1 并与真实 R1 撞键，
        # 那是"两种不同重复号被混同"，不属于本夹具要考的点
        if df.at[i, "replicate_raw"] == "R1":
            df.at[i, "replicate_raw"] = ""

    # ---------- 4) 日期呈现 ----------
    for i in range(n):
        style = int(rng.integers(0, 4))
        base = df.at[i, "date_true"]
        if base == "":
            continue
        if style == 0:
            serial = (pd.Timestamp(base) - pd.Timestamp("1899-12-30")).days
            df.at[i, "measure_date_raw"] = str(serial)
        elif style == 1:
            df.at[i, "measure_date_raw"] = pd.Timestamp(base).strftime("%Y/%m/%d")
        elif style == 2:
            df.at[i, "measure_date_raw"] = pd.Timestamp(base).strftime("%Y年%m月%d日")
        else:
            df.at[i, "measure_date_raw"] = base

    amb_pool = [i for i in format_pool if df.at[i, "date_true"] != ""]
    for i in amb_pool[: faults.get("date_ambiguous", 0)]:
        df.at[i, "measure_date_raw"] = "05/07/2023"
        df.at[i, "date_true"] = ""

    return df, []


def add_duplicates(df: pd.DataFrame, rng: np.random.Generator, count: int) -> pd.DataFrame:
    """近似重复：同主键、单位写法不同、值不同、日期更晚 —— 期望保留原行。

    只从"日期可解析"的行里挑，避免歧义日期让保留规则落到另一行。
    """
    if count == 0 or df.empty:
        return df.assign(_is_dup=False)

    candidates = df.index[
        (df["date_true"] != "")
        & (df["level_true"] == "observed")
        & (df["replicate_raw"].astype(str).str.strip() != "")
    ].to_numpy()
    if len(candidates) == 0:
        return df.assign(_is_dup=False)

    picks = rng.choice(candidates, size=min(count, len(candidates)), replace=False)
    dups = df.loc[picks].copy()

    messy_values = []
    for value in dups["value_raw"]:
        try:
            messy_values.append(f"{float(value) * 1.7:.6g}")
        except ValueError:
            messy_values.append(f"{value} ")
    dups["value_raw"] = messy_values
    dups["unit_raw"] = [u.upper() for u in dups["unit_raw"]]
    dups["measure_date_raw"] = "2023/12/31"
    dups["_is_dup"] = True

    base = df.assign(_is_dup=False)
    combined = pd.concat([base, dups], ignore_index=True)
    combined["_is_dup_sort"] = combined["_is_dup"].astype(int)
    combined = combined.sort_values("_is_dup_sort", kind="mergesort").drop(columns=["_is_dup_sort"])
    return combined.reset_index(drop=True)


def make_register(samples: list[str], batches: list[str], rng: np.random.Generator, drop: list[str], extra: list[str]):
    rows = []
    for i, s in enumerate(samples):
        rows.append(
            {
                "sample_id": s,
                "matrix": ["地表水", "废水", "地下水"][i % 3],
                "site": f"点位{i % 4 + 1}",
                "sampling_date": "2023-06-10",
                "batch": batches[i % len(batches)],
                "lab": "中心实验室",
            }
        )
    reg = pd.DataFrame(rows)
    reg = reg[~reg["sample_id"].isin(drop)]
    for s in extra:
        reg = pd.concat(
            [
                reg,
                pd.DataFrame(
                    [
                        {
                            "sample_id": s,
                            "matrix": "废水",
                            "site": "点位9",
                            "sampling_date": "2023-06-10",
                            "batch": batches[0],
                            "lab": "中心实验室",
                        }
                    ]
                ),
            ],
            ignore_index=True,
        )
    return reg


CASE_JSON_BASE = {
    "contract_version": "1.0",
    "task": "research-data-cleaning",
}

CONTRACT_FIELDS_STYLE = {
    "fields": [
        {"name": "case_id", "type": "string", "required": True},
        {"name": "status", "type": "string", "required": True, "enum": ["ok", "partial", "failed"]},
        {"name": "outputs", "type": "object", "required": True},
        {
            "name": "rows",
            "type": "object",
            "required": True,
            "properties": {
                "input_rows": "integer",
                "output_rows": "integer",
                "dropped_rows": "integer",
            },
        },
        {"name": "columns", "type": "array", "required": True},
        {"name": "missing_level_counts", "type": "object", "required": True},
    ]
}

CONTRACT_SCHEMA_STYLE = {
    "type": "object",
    "required": ["case_id", "status", "outputs", "rows", "columns", "findings"],
    "properties": {
        "case_id": {"type": "string"},
        "status": {"type": "string", "enum": ["ok", "partial", "failed"]},
        "outputs": {"type": "object"},
        "rows": {
            "type": "object",
            "required": ["input_rows", "output_rows", "dropped_rows"],
            "properties": {
                "input_rows": {"type": "integer"},
                "output_rows": {"type": "integer"},
                "dropped_rows": {"type": "integer"},
            },
        },
        "columns": {"type": "array"},
        "findings": {"type": "array"},
    },
}


def write_case(
    dest: Path,
    spec: dict,
    contract_style: str | None,
    provenance: str = "synthetic",
) -> dict:
    rng = np.random.default_rng(spec["seed"])  # BASE_SEED 默认 1101，与旧夹具同源
    input_dir = dest / "input"
    golden_dir = dest / "_golden"
    input_dir.mkdir(parents=True, exist_ok=True)
    golden_dir.mkdir(parents=True, exist_ok=True)

    samples = [f"S-{i:03d}" for i in range(1, spec["n_samples"] + 1)]
    truth = make_truth(samples, rng, zero_variance=spec.get("zero_variance", False))
    raw, _ = inject(truth, rng, spec.get("faults", {}))
    raw = add_duplicates(raw, rng, spec.get("faults", {}).get("near_duplicate", 0))

    noise_rows = [
        {
            "sample_id_raw": "",
            "analyte_raw": "注：本表为论文附表 3 的转录版本，仅供复核",
            "replicate_raw": "",
            "value_raw": "",
            "unit_raw": "",
            "measure_date_raw": "",
            "method": "",
            "sample_id_norm": "",
            "analyte_norm": "",
            "replicate_norm": "",
            "value_true": np.nan,
            "level_true": "",
            "status_expect": "",
            "date_true": "",
            "_is_dup": False,
        },
        {
            "sample_id_raw": "",
            "analyte_raw": "合计",
            "replicate_raw": "",
            "value_raw": "—",
            "unit_raw": "",
            "measure_date_raw": "",
            "method": "",
            "sample_id_norm": "",
            "analyte_norm": "",
            "replicate_norm": "",
            "value_true": np.nan,
            "level_true": "",
            "status_expect": "",
            "date_true": "",
            "_is_dup": False,
        },
    ]
    raw_all = pd.concat([raw, pd.DataFrame(noise_rows)], ignore_index=True)

    # ---------- 金标准：先于 shuffle 计算，保证"保留行"与生成时一致 ----------
    golden = raw[raw["analyte_norm"] != ""].copy()
    golden = golden.sort_values("_is_dup", kind="mergesort")
    golden = golden.drop_duplicates(subset=["sample_id_norm", "analyte_norm", "replicate_norm"], keep="first")
    # v0.8.5：超量程是可解析数值触发的量程失败，missing_level 统一记 invalid_range
    # （旧金标准沿用 observed，会与新口径不一致）。
    golden.loc[golden["status_expect"] == "invalid_range", "level_true"] = "invalid_range"

    raw_all = raw_all.sample(frac=1.0, random_state=spec["seed"] + 1).reset_index(drop=True)

    value_col = "value_raw"
    out = pd.DataFrame(
        {
            "sample_id": raw_all["sample_id_raw"],
            "analyte": raw_all["analyte_raw"],
            "replicate": raw_all["replicate_raw"],
            "value_raw": raw_all["value_raw"],
            "unit_raw": raw_all["unit_raw"],
            "measure_date": raw_all["measure_date_raw"],
            "method": raw_all["method"],
        }
    )
    if spec.get("header_unit"):
        # 单位压进列名：value_raw (mg/L)
        out = out.rename(columns={"value_raw": f"value_raw ({spec['header_unit']})"})

    encoding = spec.get("encoding", "utf-8")
    delimiter = spec.get("delimiter", ",")
    ext = spec.get("ext", "csv")
    meas_path = input_dir / f"measurements.{ext}"
    out.to_csv(meas_path, index=False, encoding=encoding, sep=delimiter)

    register = make_register(
        samples,
        spec.get("batches", ["B01", "B02", "B03"]),
        rng,
        spec.get("register_drop", []),
        spec.get("register_extra", []),
    )
    reg_path = input_dir / "lab_register.csv"
    register.to_csv(reg_path, index=False, encoding="utf-8")

    case_json = dict(CASE_JSON_BASE)
    case_json["case_id"] = spec["case_id"]
    case_json["provenance"] = provenance
    case_json["note"] = "合成夹具，用于自测；不含任何真实发表数据"
    if contract_style == "fields":
        case_json["output_contract"] = CONTRACT_FIELDS_STYLE
    elif contract_style == "schema":
        case_json["output_contract"] = CONTRACT_SCHEMA_STYLE
    (input_dir / "case.json").write_text(json.dumps(case_json, ensure_ascii=False, indent=2), encoding="utf-8")

    (input_dir / "task.md").write_text(spec["task_md"], encoding="utf-8")
    (input_dir / "data_dictionary.md").write_text(spec["dictionary_md"], encoding="utf-8")
    (input_dir / "qc_rules.md").write_text(spec["qc_md"], encoding="utf-8")
    (input_dir / "work_order.md").write_text(spec["work_order_md"], encoding="utf-8")
    if spec.get("quality_report_md"):
        (input_dir / "quality_report.md").write_text(spec["quality_report_md"], encoding="utf-8")

    # ---------- 金标准落盘 ----------
    register_norm_ids = {sample_id_norm(v) for v in register["sample_id"]}
    golden_out = pd.DataFrame(
        {
            "sample_id_norm": golden["sample_id_norm"],
            "analyte_norm": golden["analyte_norm"],
            "replicate_norm": golden["replicate_norm"],
            "expected_value": ["" if pd.isna(v) else f"{v:.6g}" for v in golden["value_true"]],
            "expected_level": golden["level_true"].replace("observed", ""),
            "expected_status": golden["status_expect"],
            "expected_date": golden["date_true"],
            "in_register": golden["sample_id_norm"].isin(register_norm_ids),
        }
    )
    golden_out.to_csv(golden_dir / "clean_truth.csv", index=False, encoding="utf-8")

    expectations = {
        "case_id": spec["case_id"],
        "provenance": provenance,
        "n_samples": spec["n_samples"],
        "input_rows_written": int(len(out)),
        "structural_noise_rows": 2,
        "expected_dedup_drops": int(spec.get("faults", {}).get("near_duplicate", 0)),
        "expected_register_left_only": spec.get("register_drop", []),
        "expected_register_right_only": spec.get("register_extra", []),
        "encoding": encoding,
        "delimiter": delimiter,
        "header_unit": spec.get("header_unit"),
        "min_excel_serial_dates": 1,
        "level_expectations": {
            "below_lod": int((golden["level_true"] == "below_lod").sum()),
            "not_measured": int((golden["level_true"] == "not_measured").sum()),
            "entry_missing": int((golden["level_true"] == "entry_missing").sum()),
            "true_zero": int((golden["level_true"] == "true_zero").sum()),
        },
        "value_tolerance": {"rel": 1e-4, "abs": 1e-9},
    }
    (golden_dir / "expectations.json").write_text(
        json.dumps(expectations, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return expectations


TASK_MD = """# 任务：科研数据清洗

## 输入
- measurements 表：实验室汇总表转录版本（含存储与编码故障）
- lab_register 表：样品登记表，提供批次、基质、点位
- 本目录 data_dictionary.md / qc_rules.md / work_order.md

## 要求
1. 按数据字典与 QC 规则对每个字段做处理，标注依据。
2. 缺失分四级：未检测、低于检出限、录入缺失、真值 0，不得混同。
3. 不得推断总体统计量，不得对缺失做无依据填补。
4. 输出 clean.csv、qc_report.json、rules.yaml、manifest.json、run.jsonl、result.json。
5. 报告数字必须与清洗结果表逐项一致。

## 验收关注
字段级规则与依据、结果正确性、可复跑、报告一致性。
"""

DICTIONARY_MD = """# 数据字典（合成夹具）

| 列名 | 含义 | 类型 | 允许值 | 备注 |
|-|-|-|-|-|
| sample_id | 样品编号 | string | S-### 及写法变体 | 与 lab_register.sample_id 关联 |
| analyte | 指标名 | string | 见 qc_rules.md | 可能为中文或缩写 |
| replicate | 重复编号 | string | R1/R2 | 空视为 R1 |
| value_raw | 原始值 | string | 数值 / 哨兵 / "<LOD" | 可能夹带单位 |
| unit_raw | 原始单位 | string | 见 qc_rules.md | 大小写不统一 |
| measure_date | 测定日期 | string | 序列号 / 多格式 | 可能歧义 |
| method | 方法 | string | ICP-MS/IC/SP/重量法/电极法/浊度法 | |

## 关联
measurements.sample_id -> lab_register.sample_id（归一化后比对，未匹配不得丢弃）
"""

QC_MD = """# QC 规则（合成夹具，节选）

1. 指标与标准单位：pH(-)、NO3-N(mg/L)、NH4-N(mg/L)、TP(mg/L)、COD(mg/L)、TSS(mg/L)、
   Cu(ug/L)、Pb(ug/L)、Zn(ug/L)、电导率(uS/cm)、浊度(NTU)。
2. 单位换算：1 mg/L = 1000 ug/L；1 mS/cm = 1000 uS/cm；1 ppm ≈ 1 mg/L；1 ppb ≈ 1 ug/L；NTU ≡ FNU。
3. LOD：NO3-N 0.05、NH4-N 0.02、TP 0.01、COD 2、TSS 1、Cu 0.1、Pb 0.05、Zn 0.2、浊度 0.1（均为标准单位）。
4. 填补许可：仅电导率允许同批次中位数填补，且该批次该指标缺失占比 ≤10%；其余指标一律只标记不填补。
5. 量程：见 rules.yaml；超量程判为录入错误，保留原值并标记。
6. 真值 0 仅允许用于 TSS（称重法）与浊度（超纯水）。
7. 去重：同 (样品, 指标, 重复) 多条时，依次按"有值 > 方法与登记一致 > 日期最早 > 行号最小"保留。
"""

WORK_ORDER_MD = """# 清洗工单

| 工单号 | 内容 | 验收 |
|-|-|-|
| WO-01 | 探测编码与分隔符，不假设 UTF-8+逗号 | schema.json 记录 encoding/delimiter |
| WO-02 | 四级缺失分级标注 | qc_report.missing_by_level 四类齐全 |
| WO-03 | 单位归一，换算可逆并记录 | qc_report.unit_conversions 有行数 |
| WO-04 | 跨表主键对齐，未匹配不丢弃 | qc_report.key_alignment 两侧列表 |
| WO-05 | 近似重复按主键合并并留依据 | qc_report.dup_groups |
| WO-06 | 结构噪声行（注释/合计）单列 | rejects.csv 有 reject_reason |
| WO-07 | 报告数字与 clean.csv 一致 | consistency 校验通过 |
"""


QUALITY_REPORT_CASE01 = """# 数据质量报告（case-01-normal，合成夹具）

| analyte | metric | value |
|-|-|-|
| TSS | rows | 48 |
| TSS | observed_rows | 40 |
| TSS | missing_rows | 5 |
| TSS | below_lod_rows | 2 |
| TSS | not_measured_rows | 1 |
| TSS | distinct_samples | 24 |
| TSS | mean | 1202.428897 |
| COD | rows | 48 |
| COD | observed_rows | 41 |
| COD | missing_rows | 7 |
| COD | below_lod_rows | 3 |
| COD | not_measured_rows | 2 |
| COD | mean | 98.008249 |
| PB | observed_rows | 39 |
| PB | missing_rows | 9 |
| PB | below_lod_rows | 6 |
| PB | distinct_samples | 24 |
| PB | mean | 516.115331 |
"""

QUALITY_REPORT_CASE02 = """# 数据质量报告（case-02-boundary，合成夹具）

| analyte | metric | value |
|-|-|-|
| TSS | rows | 12 |
| TSS | observed_rows | 9 |
| TSS | missing_rows | 1 |
| TSS | below_lod_rows | 1 |
| TSS | not_measured_rows | 0 |
| TSS | distinct_samples | 6 |
| TSS | mean | 72.726969 |
| COD | rows | 12 |
| COD | observed_rows | 11 |
| COD | missing_rows | 1 |
| COD | below_lod_rows | 0 |
| COD | mean | 1890.664987 |
| EC | observed_rows | 9 |
| EC | missing_rows | 3 |
| EC | not_measured_rows | 3 |
| EC | mean | 684.22169 |
"""

# case-03-fault 故意把 TSS observed_rows 写成 41（清洗表重算为 40）：
# 用于在三固定案例里同时验证"对得上"与"对不上必须逐条列出并进 flags"两条路径。
QUALITY_REPORT_CASE03 = """# 数据质量报告（case-03-fault，合成夹具，含 1 处声明值偏差）

| analyte | metric | value |
|-|-|-|
| TSS | rows | 48 |
| TSS | observed_rows | 41 |
| TSS | missing_rows | 5 |
| TSS | below_lod_rows | 2 |
| TSS | not_measured_rows | 1 |
| TSS | distinct_samples | 24 |
| TSS | mean | 1200.349021 |
| COD | rows | 48 |
| COD | observed_rows | 34 |
| COD | missing_rows | 14 |
| COD | below_lod_rows | 8 |
| COD | mean | 83.77969 |
| EC | observed_rows | 39 |
| EC | missing_rows | 9 |
| EC | not_measured_rows | 4 |
| EC | mean | 542.389427 |
"""


def build_suite(out_dir: Path) -> list[dict]:
    specs = [
        {
            "case_id": "case-01-normal",
            "seed": BASE_SEED + 0,
            "n_samples": 24,
            "encoding": "utf-8",
            "delimiter": ",",
            "ext": "csv",
            "header_unit": None,
            "faults": {
                "below_lod": 18,
                "entry_missing": 22,
                "not_measured": 10,
                "true_zero": 6,
                "invalid_range": 3,
                "unit_incompatible": 2,
                "key_variants": 30,
                "analyte_variants": 40,
                "empty_replicate": 8,
                "date_ambiguous": 3,
                "near_duplicate": 6,
            },
            "register_drop": ["S-020", "S-021"],
            "register_extra": ["S-099"],
            "task_md": TASK_MD,
            "dictionary_md": DICTIONARY_MD,
            "qc_md": QC_MD,
            "work_order_md": WORK_ORDER_MD,
            "quality_report_md": QUALITY_REPORT_CASE01,
        },
        {
            "case_id": "case-02-boundary",
            "seed": BASE_SEED + 1101,
            "n_samples": 6,
            "encoding": "gb18030",
            "delimiter": ",",
            "ext": "csv",
            "header_unit": None,
            "zero_variance": True,
            "batches": ["B01", "B02", "B03"],
            "faults": {
                "below_lod": 4,
                "entry_missing": 6,
                "not_measured": 3,
                "true_zero": 2,
                "invalid_range": 1,
                "unit_incompatible": 1,
                "key_variants": 5,
                "analyte_variants": 8,
                "empty_replicate": 4,
                "date_ambiguous": 1,
                "near_duplicate": 3,
            },
            "register_drop": [],
            "register_extra": [],
            "task_md": TASK_MD,
            "dictionary_md": DICTIONARY_MD,
            "qc_md": QC_MD,
            "work_order_md": WORK_ORDER_MD,
            "quality_report_md": QUALITY_REPORT_CASE02,
        },
        {
            "case_id": "case-03-fault",
            "seed": BASE_SEED + 2202,
            "n_samples": 24,
            "encoding": "utf-8-sig",
            "delimiter": ";",
            "ext": "tsv",
            "header_unit": "mg/L",
            "faults": {
                "below_lod": 30,
                "entry_missing": 36,
                "not_measured": 18,
                "true_zero": 8,
                "invalid_range": 6,
                "unit_incompatible": 5,
                "key_variants": 45,
                "analyte_variants": 60,
                "empty_replicate": 14,
                "date_ambiguous": 6,
                "near_duplicate": 10,
            },
            "register_drop": ["S-003", "S-017", "S-018"],
            "register_extra": ["S-098", "S-097"],
            "task_md": TASK_MD,
            "dictionary_md": DICTIONARY_MD,
            "qc_md": QC_MD,
            "work_order_md": WORK_ORDER_MD,
            "quality_report_md": QUALITY_REPORT_CASE03,
        },
    ]

    results = []
    for spec, contract in zip(specs, ["fields", "schema", None]):
        dest = out_dir / spec["case_id"]
        results.append(write_case(dest, spec, contract))
        print(f"built {spec['case_id']} -> {dest}")
    return results


def main() -> int:
    global BASE_SEED
    parser = argparse.ArgumentParser(description="生成科研数据清洗自测夹具与金标准")
    parser.add_argument("--out", default=str(HERE / "fixtures"))
    parser.add_argument(
        "--seed",
        type=int,
        default=1101,
        help="基础种子。默认 1101 与既有夹具同源；换一个种子可验证管线是否只对这一套数据成立",
    )
    args = parser.parse_args()
    BASE_SEED = args.seed
    build_suite(Path(args.out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())