"""数值 / 单位 / 日期归一化、缺失分级与输入规则吸收。

内置判据来自 rules.yaml；输入目录中的 data_dictionary / qc_rules / work_order / case.json
规则段可在运行时覆盖内置规则，并把 source 与 basis 写回。本模块同时提供通用单位目录，
用于常见 SI、质量浓度、摩尔浓度、电导、浊度与无量纲写法。

对外接口：
    parse_value(raw, analyte_cfg, missing_cfg)      -> ValueResult
    resolve_unit(raw_unit, value_raw, analyte_cfg, rules) -> UnitResult
    convert_unit(value, from_unit, to_unit, rules, matrix_hint="") -> (value, basis)
    parse_date(raw, rules)                          -> DateResult
    canonicalize_unit(raw, rules=None)              -> dict | None
    absorb_input_rules(input_dir, case, rules, case_path=None) -> (rules, summary)
"""

from __future__ import annotations

import ast
import copy
import datetime as dt
import json
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

import yaml

NUMERIC_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$")
# 值内嵌单位：单位部分必须以字母 / 微符号 / 百分号开头，
# 否则 "8.087502" 会被回溯拆成 "8" + ".087502"（把小数部分误当单位）。
NUM_WITH_UNIT_RE = re.compile(
    r"^\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*([A-Za-z\u00b5\u03bc\u00b0%][^\s]*)\s*$"
)
LESS_THAN_RE = re.compile(r"^\s*<\s*([0-9]*\.?[0-9]+(?:[eE][+-]?[0-9]+)?)\s*(.*)$")


@dataclass
class ValueResult:
    value: float | None = None
    level: str | None = None          # below_lod / not_measured / entry_missing / true_zero
    flags: list[str] = field(default_factory=list)
    detected_limit: float | None = None   # "<0.05" 里解析出的界限
    embedded_unit: str | None = None      # 值里夹带的单位，如 "12.3 mg/L"
    numeric_text: str | None = None
    unknown_token: str | None = None      # 词表未收录的哨兵/标记原文，禁止静默当缺失


def _to_float(text: str) -> float | None:
    text = text.strip()
    if not NUMERIC_RE.match(text):
        return None
    try:
        return float(text)
    except ValueError:
        return None


def parse_value(raw: str, analyte_cfg: dict, missing_cfg: dict) -> ValueResult:
    """把原始字串解析成数值 + 缺失级别。

    判定顺序按 missing_resolution_order：
    below_lod -> not_measured -> entry_missing -> true_zero。
    正的可解析数值（如 9999）不默认当缺失哨兵，而是先进入数值解析，
    再由 clean_pipeline 按 analyte.valid_range 判 invalid_range。
    """
    result = ValueResult()
    text = "" if raw is None else str(raw)
    stripped = text.strip()

    below_cfg = missing_cfg.get("below_lod", {})
    lower_tokens = {t.strip().lower() for t in below_cfg.get("tokens", []) if str(t).strip()}
    not_cfg = missing_cfg.get("not_measured", {})
    not_tokens = {t.strip().lower() for t in not_cfg.get("tokens", []) if str(t).strip()}
    entry_cfg = missing_cfg.get("entry_missing", {})
    entry_tokens = {t.strip().lower() for t in entry_cfg.get("tokens", []) if str(t).strip()}
    # 正的可解析数值默认不是缺失哨兵：必须先进入数值解析与量程判定。
    # 若某业务确实要用 9999 之类的正数当哨兵，必须在 rules.yaml 的
    # entry_missing.positive_numeric_tokens 里显式声明并写明依据。
    positive_numeric_tokens = {
        t.strip().lower() for t in entry_cfg.get("positive_numeric_tokens", []) if str(t).strip()
    }

    def is_entry_missing_token(token: str) -> bool:
        low = token.strip().lower()
        if not low or low not in entry_tokens:
            return False
        numeric = _to_float(low)
        if numeric is not None and numeric > 0 and low not in positive_numeric_tokens:
            return False
        return True

    # 0) 复合标记冲突：同一个格子里出现两套以上互斥标记（"ND/-999"、"<0.02;missing"）。
    # 单靠"先到先得"会让书写顺序决定判定结果，这里改成显式优先级：
    #   below_lod > not_measured > entry_missing
    # 被压下的标记写进 conflict_suppressed，仍可追溯。
    parts = [p.strip().lower() for p in re.split(r"[^0-9A-Za-z\u4e00-\u9fff<>.\-]+", stripped) if p.strip()]
    hits: set[str] = set()
    if stripped and LESS_THAN_RE.match(stripped):
        hits.add("below_lod")
    for part in parts:
        if part in lower_tokens:
            hits.add("below_lod")
        if part in not_tokens:
            hits.add("not_measured")
        if is_entry_missing_token(part):
            hits.add("entry_missing")
    if len(hits) > 1:
        order = {"below_lod": 0, "not_measured": 1, "entry_missing": 2}
        winner = sorted(hits, key=lambda x: order[x])[0]
        result.level = winner
        result.flags.append("missing_conflict_resolved")
        result.flags.append("conflict_sources:" + "+".join(sorted(hits)))
        result.flags.append("conflict_suppressed:" + "+".join(sorted(hits - {winner})))
        if winner == "below_lod":
            m0 = LESS_THAN_RE.match(stripped)
            if m0:
                result.detected_limit = _to_float(m0.group(1))
        return result

    # 1) 低于检出限：词表 + 正则（"<0.05"）
    if stripped.lower() in lower_tokens:
        result.level = "below_lod"
        result.flags.append("below_lod_token")
        return result
    m = LESS_THAN_RE.match(stripped)
    if m:
        limit = _to_float(m.group(1))
        if limit is not None:
            result.level = "below_lod"
            result.detected_limit = limit
            result.flags.append("below_lod_symbol")
            tail = m.group(2).strip()
            if tail:
                result.embedded_unit = tail
            return result

    # 2) 未检测
    not_cfg = missing_cfg.get("not_measured", {})
    if stripped.lower() in {t.strip().lower() for t in not_cfg.get("tokens", [])}:
        result.level = "not_measured"
        result.flags.append("not_measured_token")
        return result

    # 3) 录入缺失（负数哨兵 -999 / -9999 等；正数可解析值不默认当缺失）
    if stripped == "" or is_entry_missing_token(stripped):
        result.level = "entry_missing"
        result.flags.append("entry_missing_token")
        return result

    # 4) 数值（可能夹带单位）
    value = _to_float(stripped)
    if value is not None:
        result.numeric_text = stripped
    else:
        m2 = NUM_WITH_UNIT_RE.match(stripped)
        if m2:
            value = _to_float(m2.group(1))
            if value is not None:
                result.numeric_text = m2.group(1)
                result.embedded_unit = m2.group(2).strip()
                result.flags.append("unit_embedded_in_value")
        elif re.search(r"\d", stripped):
            # 有数字但解析不出：小数点错位、逗号千分位、全角数字等
            cleaned = stripped.replace("，", ",").replace(",", "").replace("．", ".")
            cleaned = cleaned.translate(str.maketrans("０１２３４５６７８９", "0123456789"))
            value = _to_float(cleaned)
            if value is not None:
                result.flags.append("numeric_cosmetic_fix")

    if value is None:
        # 词表里没有的标记（如 "n.d." "TRACE" "未检出*" "—" 被写成 "ND(b)"）
        # 不能静默归入漏录：那是把"未知语义"当成"没录"，会污染四态统计。
        # 有文字/字母/汉字的按"未测"处理并标 unmapped_token，
        # 纯数字残渣（如 "1.2.3"）才是真的录入错误。
        if stripped and re.search(r"[A-Za-z\u4e00-\u9fff+\-]", stripped) and not re.search(r"\d", stripped):
            result.level = "not_measured"
            result.flags.append("unmapped_token")
            result.unknown_token = stripped
            return result
        if stripped and re.search(r"[A-Za-z\u4e00-\u9fff]", stripped):
            result.level = "not_measured"
            result.flags.append("unmapped_token")
            result.unknown_token = stripped
            return result
        result.level = "entry_missing"
        result.flags.append("unparsable_value")
        return result

    # 5) 真值 0
    # 三态处理，不能把"没声明"当"不允许"：
    #   zero_is_valid=True  -> 真零
    #   zero_is_valid=False -> 按未检出（记 0 是"未检出"的另一种写法）
    #   key 缺失            -> ambiguous，无法区分真零与"未检出记 0"
    # 保守方向选"按真零"：真零会保留 0 参与统计，可能高估浓度、绝不可能掩盖高值；
    # 若按未检出处理（置 NULL / LOD/2），在高值担忧的达标判定里属于往有利方向猜。
    zero_policy = str(analyte_cfg.get("zero_policy") or "").strip().lower()
    zero_flag = analyte_cfg.get("zero_is_valid", None)
    if value == 0 and zero_policy == "entry_missing":
        result.level = "entry_missing"
        result.flags.append("zero_not_valid_marked_entry_missing")
        result.flags.append("zero_basis=input_rule_zero_not_valid")
        return result
    if value == 0 and (zero_policy == "below_lod" or (zero_flag is False and zero_policy != "true_zero")):
        result.level = "below_lod"
        result.detected_limit = analyte_cfg.get("lod")
        result.flags.append("zero_not_valid_for_analyte")
        result.flags.append("zero_basis=rule_zero_not_detected")
        return result

    if value == 0 and zero_flag is None:
        result.value = 0.0
        result.level = "true_zero"
        result.flags.append("zero_ambiguous_assumed_true_zero")
        result.flags.append("zero_basis=default_observed_zero")
        return result

    result.value = value
    if value == 0:
        result.level = "true_zero"
        result.flags.append(
            "zero_basis=rule_zero_valid" if zero_flag is True else "zero_basis=default_observed_zero"
        )
    return result


@dataclass
class UnitResult:
    unit: str | None = None
    from_unit: str | None = None
    flags: list[str] = field(default_factory=list)
    dimension: str | None = None
    unknown_raw: bool = False


# 通用单位目录：factor 是相对该量纲基准单位的倍率。
# mass_per_volume 基准 ug/L；mass_per_mass 基准 ug/kg；molar 基准 umol/L；
# conductivity 基准 uS/cm；turbidity 基准 NTU；equivalent 基准 mEq/L；percent 基准 %。
UNIT_CATALOG = {
    "g/l": {"display": "g/L", "dimension": "mass_per_volume", "factor": 1e6, "basis": "SI 词头"},
    "mg/l": {"display": "mg/L", "dimension": "mass_per_volume", "factor": 1000.0, "basis": "SI 词头"},
    "ug/l": {"display": "ug/L", "dimension": "mass_per_volume", "factor": 1.0, "basis": "SI 词头"},
    "ng/ml": {"display": "ng/mL", "dimension": "mass_per_volume", "factor": 1.0, "basis": "1 ng/mL = 1 ug/L"},
    "ng/l": {"display": "ng/L", "dimension": "mass_per_volume", "factor": 0.001, "basis": "SI 词头"},
    "mg/dl": {"display": "mg/dL", "dimension": "mass_per_volume", "factor": 10000.0, "basis": "1 dL = 0.1 L"},
    "g/dl": {"display": "g/dL", "dimension": "mass_per_volume", "factor": 1e7, "basis": "1 g/dL = 10 g/L"},
    "mg/ml": {"display": "mg/mL", "dimension": "mass_per_volume", "factor": 1e6, "basis": "1 mg/mL = 1 g/L"},
    "ug/ml": {"display": "ug/mL", "dimension": "mass_per_volume", "factor": 1000.0, "basis": "1 ug/mL = 1 mg/L"},
    "ug/dl": {"display": "ug/dL", "dimension": "mass_per_volume", "factor": 10.0, "basis": "1 dL = 0.1 L"},
    "ng/dl": {"display": "ng/dL", "dimension": "mass_per_volume", "factor": 0.01, "basis": "1 dL = 0.1 L"},
    "mg/kg": {"display": "mg/kg", "dimension": "mass_per_mass", "factor": 1000.0, "basis": "1 mg/kg = 1000 ug/kg", "water_assumed": True},
    "ug/kg": {"display": "ug/kg", "dimension": "mass_per_mass", "factor": 1.0, "basis": "质量分数 SI 词头", "water_assumed": True},
    "ng/g": {"display": "ng/g", "dimension": "mass_per_mass", "factor": 1.0, "basis": "1 ng/g = 1 ug/kg", "water_assumed": True},
    "mg/g": {"display": "mg/g", "dimension": "mass_per_mass", "factor": 1e6, "basis": "1 mg/g = 1000 mg/kg", "water_assumed": True},
    "ng/kg": {"display": "ng/kg", "dimension": "mass_per_mass", "factor": 0.001, "basis": "SI 词头", "water_assumed": True},
    "ug/g": {"display": "ug/g", "dimension": "mass_per_mass", "factor": 1000.0, "basis": "1 ug/g = 1 mg/kg", "water_assumed": True},
    "ng/gdw": {"display": "ng/g dw", "dimension": "mass_per_mass_dry", "factor": 1.0, "basis": "干重基准"},
    "ug/kgdw": {"display": "ug/kg dw", "dimension": "mass_per_mass_dry", "factor": 1.0, "basis": "干重基准"},
    "mg/kgdw": {"display": "mg/kg dw", "dimension": "mass_per_mass_dry", "factor": 1000.0, "basis": "干重基准"},
    "mg/kg-dw": {"display": "mg/kg dw", "dimension": "mass_per_mass_dry", "factor": 1000.0, "basis": "干重基准"},
    "mg/kgdry": {"display": "mg/kg dw", "dimension": "mass_per_mass_dry", "factor": 1000.0, "basis": "干重基准"},
    "mg/kg dw": {"display": "mg/kg dw", "dimension": "mass_per_mass_dry", "factor": 1000.0, "basis": "干重基准"},
    "ppm": {"display": "ppm", "dimension": "mass_per_volume", "factor": 1000.0, "basis": "水样密度按 1.000 kg/L 假设：1 ppm ≈ 1 mg/L", "water_assumed": True},
    "ppb": {"display": "ppb", "dimension": "mass_per_volume", "factor": 1.0, "basis": "水样密度按 1.000 kg/L 假设：1 ppb ≈ 1 ug/L", "water_assumed": True},
    "mol/l": {"display": "mol/L", "dimension": "molar", "factor": 1e6, "basis": "SI 词头"},
    "mmol/l": {"display": "mmol/L", "dimension": "molar", "factor": 1000.0, "basis": "SI 词头"},
    "umol/l": {"display": "umol/L", "dimension": "molar", "factor": 1.0, "basis": "SI 词头"},
    "nmol/l": {"display": "nmol/L", "dimension": "molar", "factor": 0.001, "basis": "SI 词头"},
    "meq/l": {"display": "mEq/L", "dimension": "equivalent", "factor": 1.0, "basis": "当量浓度（mEq/L）"},
    "us/cm": {"display": "uS/cm", "dimension": "conductivity", "factor": 1.0, "basis": "电导率 SI 词头"},
    "ms/cm": {"display": "mS/cm", "dimension": "conductivity", "factor": 1000.0, "basis": "1 mS/cm = 1000 uS/cm"},
    "ntu": {"display": "NTU", "dimension": "turbidity", "factor": 1.0, "basis": "浊度单位"},
    "fnu": {"display": "FNU", "dimension": "turbidity", "factor": 1.0, "basis": "ISO 7027 浊度单位，与 NTU 等价"},
    "-": {"display": "-", "dimension": "dimensionless", "factor": 1.0, "basis": "无量纲"},
    "unitless": {"display": "-", "dimension": "dimensionless", "factor": 1.0, "basis": "无量纲"},
    "dimensionless": {"display": "-", "dimension": "dimensionless", "factor": 1.0, "basis": "无量纲"},
    "%": {"display": "%", "dimension": "percent", "factor": 1.0, "basis": "百分数"},
    "percent": {"display": "%", "dimension": "percent", "factor": 1.0, "basis": "百分数"},
    "pct": {"display": "%", "dimension": "percent", "factor": 1.0, "basis": "百分数"},
}

_UNIT_EXTRA_ALIASES = {
    "mcg/l": "ug/l",
    "mcg/ml": "ug/ml",
    "microg/l": "ug/l",
    "μg/l": "ug/l",
    "µg/l": "ug/l",
    "μg/kg": "ug/kg",
    "µg/kg": "ug/kg",
    "μg/ml": "ug/ml",
    "µg/ml": "ug/ml",
    "μg/dl": "ug/dl",
    "µg/dl": "ug/dl",
    "ug/dl": "ug/dl",
    "mg/liter": "mg/l",
    "mgperl": "mg/l",
    "mgperliter": "mg/l",
    "gperliter": "g/l",
    "ugperl": "ug/l",
    "mgperliter": "mg/l",
    "μmol/l": "umol/l",
    "µmol/l": "umol/l",
    "μm": "um",
    "无量纲": "-",
    "无单位": "-",
    "unitless1": "-",
    "--": "-",
    "干重mg/kg": "mg/kg dw",
    "mg/kg干重": "mg/kg dw",
    "mg/kg-dw": "mg/kg dw",
    "mg/kg(dw)": "mg/kg dw",
    "mg/kg dry": "mg/kg dw",
    "mg/kg dry weight": "mg/kg dw",
    "mg/kg干": "mg/kg dw",
    "百分比": "%",
}


def _normalize_unit_text(raw) -> str:
    text = unicodedata.normalize("NFKC", "" if raw is None else str(raw)).strip()
    text = text.replace("\ufeff", "")
    text = text.replace("µ", "u").replace("μ", "u").replace("·", "").replace("•", "").replace("⋅", "")
    text = text.replace("⁻¹", "-1").replace("⁻", "-")
    text = text.translate(str.maketrans({"¹": "1", "²": "2", "³": "3", "⁰": "0", "⁴": "4", "⁵": "5", "⁶": "6", "⁷": "7", "⁸": "8", "⁹": "9"}))
    text = text.replace("／", "/").replace(" 每升", "").replace("每升", "/l").replace("每 l", "/l").replace("per liter", "/l").replace("per litre", "/l").replace("per l", "/l")
    text = text.replace("微摩尔", "umol").replace("纳摩尔", "nmol").replace("毫摩尔", "mmol").replace("摩尔", "mol")
    text = text.replace("毫克", "mg").replace("纳克", "ng").replace("微克", "ug").replace("毫升", "ml").replace("分升", "dl")
    text = text.replace("每", "/").replace("克", "g").replace("升", "l")
    text = text.replace("^", "").replace(" ", "").replace("\u3000", "").lower()
    text = re.sub(r"(?:/l)+$", "/l", text)
    text = text.strip().strip("()[]{}")
    text = text.replace("l-1", "/l")
    text = re.sub(r"^([a-z]+)l-?1$", r"\1/l", text)
    text = text.replace("/-1", "/")
    if text in _UNIT_EXTRA_ALIASES:
        return _UNIT_EXTRA_ALIASES[text]
    return text


def canonicalize_unit(raw, rules: dict | None = None) -> dict | None:
    """把常见单位写法归一到通用目录条目；不认识的单位返回 None。"""
    if raw is None:
        return None
    original = str(raw).strip()
    if original == "":
        return None
    key = _normalize_unit_text(original)
    if key in UNIT_CATALOG:
        item = dict(UNIT_CATALOG[key])
        item["canonical_key"] = key
        item["input"] = original
        return item
    # rules.yaml 的别名可能映射到我们目录里的规范单位名称
    if isinstance(rules, dict):
        aliases = {str(k).lower().replace(" ", ""): v for k, v in (rules.get("unit_aliases") or {}).items()}
        mapped = aliases.get(key) or aliases.get(original.lower().replace(" ", ""))
        if mapped:
            mapped_key = _normalize_unit_text(mapped)
            if mapped_key in UNIT_CATALOG:
                item = dict(UNIT_CATALOG[mapped_key])
                item["canonical_key"] = mapped_key
                item["input"] = original
                return item
    return None


def _canon_alias(raw: str, rules: dict) -> str | None:
    hit = canonicalize_unit(raw, rules)
    return hit["display"] if hit else None


def _matrix_is_non_water(matrix_hint: str) -> bool:
    text = str(matrix_hint or "").strip().lower()
    if not text:
        return False
    water_tokens = ("water", "aqua", "aqueous", "wastewater", "sewage", "surface water", "groundwater", "drinking", "水", "污水", "废水", "地表水", "地下水", "饮用水")
    if any(t in text for t in water_tokens):
        return False
    non_water = ("soil", "sediment", "sludge", "solid", "dry", "dw", "air", "gas", "plant", "tissue", "soil", "sed", "土", "泥", "固", "干重", "气", "生物", "组织", "沉积")
    return any(t in text for t in non_water)


def resolve_unit(
    raw_unit: str,
    value_raw: str,
    analyte_cfg: dict,
    rules: dict,
    col_unit: str | None = None,
) -> UnitResult:
    """解析单位：优先本列，其次值里夹带的单位，最后列头单位/指标默认单位。

    能归一到通用目录的单位写规范写法；未知单位保留原写法并标注 unknown_raw，
    由上层保留数值与 unit_converted=false，而不是直接排除。
    已知指标若给出可识别但量纲不兼容的单位，仍交给 convert_unit 判 incompatible。
    """
    res = UnitResult()
    candidates = []
    if raw_unit is not None and str(raw_unit).strip() != "":
        candidates.append(str(raw_unit))
    embedded = None
    value_text = str(value_raw or "").strip()
    m = None if NUMERIC_RE.match(value_text) else NUM_WITH_UNIT_RE.match(value_text)
    if m:
        embedded = m.group(2).strip()
        candidates.append(embedded)
    m3 = LESS_THAN_RE.match(value_text)
    if m3 and m3.group(2).strip():
        embedded = m3.group(2).strip()
        candidates.append(embedded)

    for cand in candidates:
        hit = canonicalize_unit(cand, rules)
        if hit:
            res.unit = hit["display"]
            res.from_unit = cand
            res.dimension = hit["dimension"]
            return res
        # 原生 rules.yaml 别名兜底
        canon = _canon_alias(cand, rules)
        if canon:
            hit = canonicalize_unit(canon, rules)
            res.unit = canon
            res.from_unit = cand
            res.dimension = hit["dimension"] if hit else None
            return res

    if candidates:
        raw = candidates[0].strip()
        res.unit = raw
        res.from_unit = raw
        res.unknown_raw = True
        res.flags.append("unit_unknown_kept_raw")
        res.flags.append("unit_converted=false")
        return res

    if col_unit:
        hit = canonicalize_unit(col_unit, rules)
        canon_col = hit["display"] if hit else col_unit
        compatible = rules.get("unit_compatibility", {}).get(analyte_cfg.get("kind"), [])
        expected = analyte_cfg.get("canonical_unit")
        if hit is not None and (expected in (None, "") or canon_col == expected or canon_col in compatible):
            res.unit = canon_col
            res.from_unit = col_unit
            res.dimension = hit["dimension"]
            res.flags.append("unit_from_header")
            return res
        if hit is None:
            res.unit = str(col_unit).strip()
            res.from_unit = str(col_unit).strip()
            res.unknown_raw = True
            res.flags.append("unit_unknown_kept_raw")
            res.flags.append("unit_converted=false")
            return res
        res.flags.append("header_unit_inapplicable")

    # 无量纲指标允许空单位
    if analyte_cfg.get("kind") == "dimensionless":
        res.unit = "-"
        res.dimension = "dimensionless"
        return res
    if analyte_cfg.get("canonical_unit") in (None, "") or analyte_cfg.get("kind") == "unknown":
        res.unit = ""
        res.flags.append("unit_missing_observed_unconverted")
        res.flags.append("unit_converted=false")
        return res
    res.flags.append("unit_missing_assume_canonical")
    res.unit = analyte_cfg.get("canonical_unit")
    hit = canonicalize_unit(res.unit, rules)
    res.dimension = hit["dimension"] if hit else None
    return res


def convert_unit(
    value: float,
    from_unit: str | None,
    to_unit: str | None,
    rules: dict,
    matrix_hint: str = "",
) -> tuple[float | None, str]:
    """按通用单位目录与 rules.yaml 换算；返回 (值, 依据)。不兼容返回 (None, 原因)。"""
    if value is None or from_unit is None or to_unit is None:
        return value, "no_conversion_needed"
    if _normalize_unit_text(from_unit) == _normalize_unit_text(to_unit):
        return value, "same_unit"
    if from_unit == to_unit:
        return value, "same_unit"

    f = canonicalize_unit(from_unit, rules)
    t = canonicalize_unit(to_unit, rules)
    if f and t:
        if f["display"] == t["display"]:
            return value, "same_unit"
        same_dim = f["dimension"] == t["dimension"]
        cross_water = {f["dimension"], t["dimension"]} in (
            {"mass_per_volume", "mass_per_mass"},
            {"mass_per_volume", "molar"},
        )
        if same_dim:
            needs_water = (
                f["dimension"] == "mass_per_volume"
                and t["dimension"] == "mass_per_volume"
                and bool(f.get("water_assumed") or t.get("water_assumed"))
            )
            if needs_water and _matrix_is_non_water(matrix_hint):
                return None, f"non_water_matrix_no_density_assumption:{f['display']}->{t['display']}"
            factor = float(f["factor"]) / float(t["factor"])
            basis = f"1 {f['display']} = {factor:g} {t['display']}（{f.get('basis') or t.get('basis') or f['dimension']}）"
            if needs_water:
                basis += "；水样密度按 1.000 kg/L 假设"
            return value * factor, basis
        if cross_water and f["dimension"] != "molar" and t["dimension"] != "molar":
            if _matrix_is_non_water(matrix_hint):
                return None, f"non_water_matrix_no_density_assumption:{f['display']}->{t['display']}"
            factor = float(f["factor"]) / float(t["factor"])
            basis = f"1 {f['display']} = {factor:g} {t['display']}（水样密度按 1.000 kg/L 假设）"
            return value * factor, basis
        return None, f"incompatible_unit:{f['display']}->{t['display']}"

    for item in rules.get("unit_conversions", []):
        if item["from"] == from_unit and item["to"] == to_unit:
            return value * float(item["factor"]), item.get("basis", "")
        if item["from"] == to_unit and item["to"] == from_unit:
            factor = float(item["factor"])
            if factor == 0:
                return None, "zero_factor"
            return value / factor, item.get("basis", "") + " (reverse)"

    compat = rules.get("unit_compatibility", {})
    allowed = [u for units in compat.values() for u in units]
    if from_unit in allowed and to_unit in allowed:
        return None, f"no_conversion_rule:{from_unit}->{to_unit}"
    return None, f"incompatible_unit:{from_unit}->{to_unit}"


@dataclass
class DateResult:
    iso: str | None = None
    flags: list[str] = field(default_factory=list)
    source: str | None = None


def parse_date(raw: str, rules: dict) -> DateResult:
    """解析日期：Excel 序列号、多格式、歧义标记。原值始终保留在 *_raw 列。"""
    res = DateResult()
    text = "" if raw is None else str(raw).strip()
    if text == "":
        return res

    cfg = rules.get("date_parsing", {})
    lo, hi = cfg.get("excel_serial_range", [20000, 60000])

    # Excel 序列号
    if NUMERIC_RE.match(text):
        num = float(text)
        if lo <= num <= hi:
            epoch = dt.date(1899, 12, 30)
            try:
                res.iso = (epoch + dt.timedelta(days=int(num))).isoformat()
                res.source = "excel_serial"
                res.flags.append("date_from_excel_serial")
                return res
            except OverflowError:
                res.flags.append("date_serial_overflow")
                return res

    parsed: dict[str, dt.date] = {}
    for fmt in cfg.get("formats", []):
        try:
            parsed[fmt] = dt.datetime.strptime(text, fmt).date()
        except ValueError:
            continue

    if not parsed:
        res.flags.append("date_unparsed")
        return res

    distinct = {d.isoformat() for d in parsed.values()}
    if len(distinct) > 1 and cfg.get("ambiguity_policy", "").startswith("if both"):
        # 只对 d/m/Y 与 m/d/Y 这类真歧义做拦截；其余格式互斥不会同时候选
        amb = {parsed.get("%d/%m/%Y"), parsed.get("%m/%d/%Y")}
        amb.discard(None)
        if len(amb) == 2:
            res.flags.append("date_ambiguous")
            return res

    chosen = parsed.get(cfg.get("formats", [""])[0])
    if chosen is None:
        chosen = max(parsed.values())
    res.iso = chosen.isoformat()
    res.source = "format_table"
    return res


def fmt_float(value: float | None, sig: int = 6) -> str:
    """统一浮点输出格式，保证确定性（6 位有效数字）。"""
    if value is None:
        return ""
    if value == 0:
        return "0"
    return f"%.{sig}g" % value

# ---------------------------------------------------------------------------
# 输入规则吸收：data_dictionary / qc_rules / work_order / case.json 规则段
# ---------------------------------------------------------------------------

_FIELD_KEYS = {
    "unit", "lod", "valid_range", "range_min", "range_max", "zero", "zero_policy",
    "impute", "impute_max_share", "aliases", "kind", "canonical_unit",
}

_ANALYTE_NAME_KEYS = {
    "analyte", "name", "indicator", "parameter", "item", "variable", "指标", "分析物", "项目", "名称", "参数", "组分",
}

_GENERIC_HEADINGS = {
    "data dictionary", "dictionary", "数据字典", "指标字典", "字段说明", "qc rules", "qc规则", "质控规则",
    "work order", "工单", "rules", "规则", "notes", "说明", "readme", "目录",
}


def _field_key(raw) -> str | None:
    t = unicodedata.normalize("NFKC", str(raw or "")).strip().lower()
    t = re.sub(r"[\s_\-./\\()\[\]{}:：、，,]+", "", t)
    if not t:
        return None
    if "imputemaxshare" in t or "maxmissing" in t or "缺失率阈值" in t or "最大缺失" in t or t in {"maxshare", "threshold", "阈值"}:
        return "impute_max_share"
    if "imputepolicy" in t or "imputation" in t or "impute" in t or "填补" in t or "插补" in t or "补缺" in t or "fill" in t:
        return "impute"
    if t in {"unit", "units", "uom", "canonicalunit", "单位", "计量单位"} or "单位" in t:
        return "unit"
    if t in {"lod", "loq", "detectionlimit", "limitofdetection", "lodvalue", "检出限", "检测限", "定量限", "最低检出"} or "检出限" in t or "检测限" in t:
        return "lod"
    if t in {"validrange", "range", "limits", "measurementrange", "linearrange", "有效范围", "量程", "线性范围", "范围"} or "有效范围" in t or "量程" in t or "线性范围" in t:
        return "valid_range"
    if t in {"min", "minimum", "low", "lower", "下限", "最小值"}:
        return "range_min"
    if t in {"max", "maximum", "high", "upper", "上限", "最大值"}:
        return "range_max"
    if t in {"zeropolicy", "zerorule", "zero", "零值规则", "零值语义", "零规则"} or ("零" in t and ("规则" in t or "策略" in t or "语义" in t)):
        return "zero_policy"
    if t in {"zeroisvalid", "zerovalid", "zero有效", "零是否有效", "零有效"} or ("零" in t and ("有效" in t or "valid" in t)):
        return "zero"
    if t in {"aliases", "alias", "synonyms", "synonym", "别名", "同义词"} or "别名" in t:
        return "aliases"
    if t in {"kind", "type", "dimension", "类型", "量纲"}:
        return "kind"
    return None


def _parse_number(raw) -> float | None:
    if raw is None:
        return None
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return float(raw)
    text = str(raw).strip()
    if not text:
        return None
    m = re.search(r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?", text)
    if not m:
        return None
    try:
        return float(m.group(0))
    except ValueError:
        return None


def _parse_range(raw) -> list | None:
    if raw is None:
        return None
    if isinstance(raw, (list, tuple)) and len(raw) >= 2:
        lo, hi = _parse_number(raw[0]), _parse_number(raw[1])
        return [lo, hi] if lo is not None or hi is not None else None
    if isinstance(raw, dict):
        lo = _parse_number(raw.get("min", raw.get("lo", raw.get("low", raw.get("lower")))))
        hi = _parse_number(raw.get("max", raw.get("hi", raw.get("high", raw.get("upper")))))
        return [lo, hi] if lo is not None or hi is not None else None
    text = str(raw).strip()
    low = text.lower()
    if not text:
        return None
    norm = re.sub(r"(?<=\d)\s*[-–—~〜至到]\s*(?=\d)", " ", text)
    norm = norm.replace("to", " ")
    nums = re.findall(r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?", norm)
    if len(nums) >= 2:
        return [float(nums[0]), float(nums[1])]
    if len(nums) == 1:
        val = float(nums[0])
        if any(tok in low for tok in ("<", "≤", "max", "上限", "以内", "以下")):
            return [None, val]
        if any(tok in low for tok in (">", "≥", "min", "下限", "以上")):
            return [val, None]
    return None


def _parse_share(raw) -> float | None:
    if raw is None:
        return None
    if isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        val = float(raw)
        return val / 100.0 if val > 1.0 else val
    text = str(raw).strip()
    if not text:
        return None
    m = re.search(r"(\d+(?:\.\d+)?)\s*%", text)
    if m:
        return float(m.group(1)) / 100.0
    num = _parse_number(text)
    if num is None:
        return None
    if num > 1.0:
        return num / 100.0
    return num


def _parse_bool(raw) -> bool | None:
    if isinstance(raw, bool):
        return raw
    if raw is None:
        return None
    text = str(raw).strip().lower()
    if text in {"1", "true", "yes", "y", "允许", "是", "有效", "可", "enable", "enabled"}:
        return True
    if text in {"0", "false", "no", "n", "不允许", "否", "无效", "不可", "disable", "disabled", "none"}:
        return False
    if any(t in text for t in ("允许", "可以", "true", "yes", "有效")):
        return True
    if any(t in text for t in ("不允许", "否", "false", "无效", "禁止", "none")):
        return False
    return None


def _parse_zero(raw) -> tuple[bool | None, str | None]:
    if isinstance(raw, bool):
        return raw, ("true_zero" if raw else "below_lod")
    text = str(raw or "").strip()
    low = text.lower()
    if not text:
        return None, None
    if any(t in text for t in ("不作为有效", "视为无效", "无效值", "entry_missing")) or "not valid" in low:
        return False, "entry_missing"
    if any(t in text for t in ("未检出", "低于检出", "not detected", "below")) or "nd" == low:
        return False, "below_lod"
    if any(t in text for t in ("真零", "true_zero", "有效", "valid")):
        return True, "true_zero"
    b = _parse_bool(raw)
    if b is False:
        return False, "below_lod"
    if b is True:
        return True, "true_zero"
    return None, low or None


def _unit_kind(unit_display: str | None, unit_dimension: str | None = None) -> str:
    if unit_dimension:
        return {
            "mass_per_volume": "concentration",
            "mass_per_mass": "mass_fraction",
            "mass_per_mass_dry": "mass_fraction_dry",
            "molar": "molar_concentration",
            "equivalent": "equivalent_concentration",
            "conductivity": "conductivity",
            "turbidity": "turbidity",
            "dimensionless": "dimensionless",
            "percent": "percent",
        }.get(unit_dimension, "unknown")
    if not unit_display:
        return "unknown"
    if unit_display == "-":
        return "dimensionless"
    return "unknown"


def normalize_alias_token(value) -> str:
    """别名比较键：NFKC、小写、去空白，并抹平连字符/下划线差异。"""
    text = unicodedata.normalize("NFKC", str(value or "")).strip().lower()
    text = re.sub(r"[\s\u3000]+", "", text)
    text = re.sub(r"[-_\u2010-\u2015]+", "", text)
    return text


def _split_alias_text(text: str) -> list[str]:
    parts = re.split(r"[,，;；|、/\s]+", str(text or ""))
    out = []
    for part in parts:
        item = part.strip().strip("'\"[](){}")
        if item:
            out.append(item)
    return out


def _parse_aliases(raw_val) -> list[str]:
    """把 list/tuple/set、JSON/Python 列表字符串或分隔字符串统一解析为别名列表。"""
    if raw_val is None:
        return []
    if isinstance(raw_val, (list, tuple, set)):
        out: list[str] = []
        for item in raw_val:
            out.extend(_parse_aliases(item))
        return out
    text = str(raw_val).strip()
    if not text:
        return []
    parsed = None
    looks_structured = (
        (text[0] in "[({" and text[-1] in "]})")
        or (len(text) >= 2 and text[0] == text[-1] and text[0] in "'\"")
    )
    if looks_structured:
        try:
            parsed = json.loads(text)
        except Exception:
            try:
                parsed = ast.literal_eval(text)
            except Exception:
                parsed = None
    if isinstance(parsed, (list, tuple, set)):
        out = []
        for item in parsed:
            out.extend(_parse_aliases(item))
        return out
    if isinstance(parsed, str):
        return _split_alias_text(parsed)
    return _split_alias_text(text)


def _build_patch(fields_raw: dict) -> dict:
    patch: dict = {}
    supplied: list[str] = []
    aliases: list[str] = []
    for key, raw_val in (fields_raw or {}).items():
        fk = _field_key(key)
        if fk is None or raw_val is None:
            continue
        text = str(raw_val).strip()
        if text == "":
            continue
        if fk == "unit":
            hit = canonicalize_unit(text)
            display = hit["display"] if hit else text
            patch["canonical_unit"] = display
            patch["kind"] = _unit_kind(display, hit["dimension"] if hit else None)
            supplied.append("canonical_unit")
            supplied.append("kind")
        elif fk == "lod":
            num = _parse_number(text)
            if num is not None:
                patch["lod"] = num
                patch["_lod_from_input"] = True
                supplied.append("lod")
        elif fk == "valid_range":
            rng = _parse_range(text)
            if rng:
                patch["valid_range"] = rng
                patch["_range_from_input"] = True
                supplied.append("valid_range")
        elif fk == "range_min":
            rng = list(patch.get("valid_range") or [None, None])
            rng[0] = _parse_number(text)
            patch["valid_range"] = rng
            patch["_range_from_input"] = True
            supplied.append("range_min")
        elif fk == "range_max":
            rng = list(patch.get("valid_range") or [None, None])
            rng[1] = _parse_number(text)
            patch["valid_range"] = rng
            patch["_range_from_input"] = True
            supplied.append("range_max")
        elif fk == "zero" or fk == "zero_policy":
            zvalid, zpolicy = _parse_zero(raw_val)
            if zvalid is not None:
                patch["zero_is_valid"] = zvalid
                supplied.append("zero_is_valid")
            if zpolicy:
                patch["zero_policy"] = zpolicy
                supplied.append("zero_policy")
        elif fk == "impute":
            b = _parse_bool(raw_val)
            if b is not None:
                patch["impute_policy"] = "batch_median" if b else "none"
                supplied.append("impute_policy")
            share_inline = _parse_share(raw_val) if ("%" in text or "缺失" in text) else None
            if share_inline is not None:
                patch["impute_max_share"] = max(0.0, min(1.0, share_inline))
                supplied.append("impute_max_share")
        elif fk == "impute_max_share":
            share = _parse_share(raw_val)
            if share is not None:
                patch["impute_max_share"] = max(0.0, min(1.0, share))
                supplied.append("impute_max_share")
        elif fk == "aliases":
            aliases.extend(_parse_aliases(raw_val))
        elif fk == "kind":
            patch["kind"] = text
            supplied.append("kind")
    if patch.get("impute_policy") == "batch_median" and "impute_max_share" not in patch:
        patch["impute_max_share"] = 0.10
        supplied.append("impute_max_share")
    if aliases:
        patch["aliases"] = sorted(set(aliases))
        supplied.append("aliases")
    patch["_provided_fields"] = sorted(set(supplied))
    return patch


def _split_md_row(line: str) -> list[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [c.strip() for c in s.split("|")]


def _is_md_separator(cells: list[str]) -> bool:
    return bool(cells) and all(re.fullmatch(r":?-{2,}:?", c.strip()) for c in cells if c.strip() != "") and any(c.strip() for c in cells)


def _extract_field_pairs(text: str) -> dict:
    pattern = re.compile(
        r"(canonical[_\s-]*unit|unit|单位|LOD|LOQ|检出限|检测限|定量限|valid[_\s-]*range|有效范围|量程|线性范围|range|"
        r"impute[_\s-]*max[_\s-]*share|max[_\s-]*share|缺失率阈值|最大缺失率|impute[_\s-]*policy|impute|填补|插补|"
        r"zero[_\s-]*is[_\s-]*valid|零是否有效|zero[_\s-]*policy|零值规则|zero|零值|aliases|别名|min|max)"
        r"\s*(?:[:=：]|为|\s)\s*([^,，;；|]+)",
        re.IGNORECASE,
    )
    out: dict = {}
    for m in pattern.finditer(text or ""):
        key, val = m.group(1), m.group(2).strip().strip("。；;")
        if key and val:
            out[key] = val
    return out


def _parse_md_rules(text: str, source: str, entries: list[dict]) -> None:
    lines = text.splitlines()
    idx = 0
    table_spans: set[int] = set()
    while idx < len(lines) - 1:
        if "|" in lines[idx] and "|" in lines[idx + 1]:
            header = _split_md_row(lines[idx])
            sep = _split_md_row(lines[idx + 1])
            if _is_md_separator(sep):
                mapped = [(_field_key(h) or ("_name" if h.strip().lower() in _ANALYTE_NAME_KEYS or any(k in h for k in ("name", "指标", "分析物", "项目", "参数", "列名", "字段", "variable", "column")) else None), h) for h in header]
                name_idx = next((i for i, (k, _) in enumerate(mapped) if k == "_name"), None)
                field_cols = {i: k for i, (k, _) in enumerate(mapped) if k and k != "_name"}
                if name_idx is None and field_cols:
                    # 没有显式指标列头时，首列视为指标名
                    if 0 not in field_cols:
                        name_idx = 0
                if name_idx is not None and field_cols:
                    j = idx + 2
                    while j < len(lines) and "|" in lines[j] and lines[j].strip():
                        cells = _split_md_row(lines[j])
                        if _is_md_separator(cells):
                            j += 1
                            continue
                        if name_idx < len(cells) and cells[name_idx].strip():
                            name = cells[name_idx].strip()
                            fields = {}
                            for ci, fk in field_cols.items():
                                if ci < len(cells) and cells[ci].strip():
                                    fields[fk] = cells[ci].strip()
                            if fields:
                                entries.append({"display": name, "fields": fields, "source": f"{source}#L{j + 1}"})
                        j += 1
                    table_spans.update(range(idx, j))
                    idx = j
                    continue
        idx += 1

    current: str | None = None
    for li, raw_line in enumerate(lines, start=1):
        if li - 1 in table_spans:
            continue
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("#"):
            head = line.lstrip("#").strip().strip("*")
            low = re.sub(r"[_\-]+", " ", head.lower())
            low = re.sub(r"\s+", " ", low).strip()
            if head and len(head) <= 80 and not any(g in low or g == low for g in _GENERIC_HEADINGS):
                current = head
            else:
                current = None
            continue
        # 行内分号/逗号形式：Glucose: unit=mmol/L; LOD=0.1 ...
        pairs = _extract_field_pairs(line)
        if pairs:
            prefix = line[: line.find(next(iter(pairs.values())))] if pairs else ""
            m_first = re.search(
                r"(canonical[_\s-]*unit|unit|单位|LOD|LOQ|检出限|检测限|定量限|valid[_\s-]*range|有效范围|量程|线性范围|range|"
                r"impute|填补|插补|zero|零值|aliases|别名|min|max)",
                line,
                re.IGNORECASE,
            )
            left = line[: m_first.start()].strip() if m_first else ""
            left = re.sub(r"^[\-*•\s]+", "", left).strip(" :-：,，;；|")
            analyte_name = current
            if left and _field_key(left) is None:
                analyte_name = left.split(":")[0].split("：")[0].strip() if (":" in left or "：" in left) else left
            if analyte_name and _field_key(analyte_name) is None:
                entries.append({"display": analyte_name, "fields": pairs, "source": f"{source}#L{li}"})
        # 零值语义句：Glucose 0 为未检出 / 0 不作为有效值
        zline = None
        if re.search(r"(^|[^0-9])0(?![0-9])", line) or "零值" in line or "零" in line:
            if any(t in line for t in ("未检出", "not detected", "below detection", "ND")):
                zline = ("below_lod", "未检出")
            elif any(t in line for t in ("不作为有效", "无效值", "not valid", "entry_missing")):
                zline = ("entry_missing", "0 不作为有效值")
            elif any(t in line for t in ("真零", "true_zero")):
                zline = ("true_zero", "真零")
        if zline:
            name = current
            pre = line.lstrip("-*• ").split(":")[0].split("：")[0].strip()
            pre = re.split(r"\s+0|\s+零|[，,（(]", pre)[0].strip()
            if (not name or "_" in str(name) or " " in str(name)) and pre and len(pre) <= 40 and _field_key(pre) is None:
                name = pre
            if name:
                fields = {"zero_policy": zline[0], "zero": "false" if zline[0] != "true_zero" else "true"}
                entries.append({"display": name, "fields": fields, "source": f"{source}#L{li}"})
        # 行首字段（处于当前指标小节内）：unit: mmol/L
        if current and ":" in line or (current and "：" in line):
            k, _, v = re.split(r"([:：])", line, maxsplit=1)[0], None, re.split(r"[:：]", line, maxsplit=1)[-1]
            if _field_key(k):
                entries.append({"display": current, "fields": {k: v.strip()}, "source": f"{source}#L{li}"})


def _parse_json_rules(obj, source: str, entries: list[dict], locator: str = "") -> None:
    containers = {"analytes", "dictionary", "rules", "qc_rules", "parameters", "indicators", "variables", "unit_rules", "data_dictionary"}
    if isinstance(obj, list):
        for i, item in enumerate(obj):
            loc = f"{locator}[{i}]" if locator else f"[{i}]"
            if isinstance(item, dict):
                name = next((item.get(k) for k in _ANALYTE_NAME_KEYS if isinstance(item.get(k), str) and item.get(k).strip()), None)
                if name:
                    entries.append({"display": str(name), "fields": item, "source": f"{source}#{loc}"})
                else:
                    _parse_json_rules(item, source, entries, loc)
            elif isinstance(item, str) and locator == "aliases":
                pass
        return
    if not isinstance(obj, dict):
        return
    single_name = next((obj.get(k) for k in _ANALYTE_NAME_KEYS if isinstance(obj.get(k), str) and obj.get(k).strip()), None)
    if single_name and any(_field_key(k) for k in obj.keys()):
        entries.append({"display": str(single_name), "fields": obj, "source": f"{source}#{locator or 'root'}"})
        return
    for key, val in obj.items():
        loc = f"{locator}.{key}" if locator else str(key)
        if key in containers and isinstance(val, (dict, list)):
            _parse_json_rules(val, source, entries, loc)
            continue
        if key in containers and isinstance(val, str):
            continue
        if isinstance(val, dict):
            fields = {k: v for k, v in val.items() if _field_key(k)}
            if fields or any(k in val for k in ("before", "after", "impute", "zero_is_valid")):
                entries.append({"display": str(key), "fields": val, "source": f"{source}#{loc}"})
            else:
                _parse_json_rules(val, source, entries, loc)
        elif isinstance(val, list) and val and all(isinstance(x, dict) for x in val):
            _parse_json_rules(val, source, entries, loc)
        elif isinstance(val, str) and _field_key(key):
            continue
        elif isinstance(val, str) and key not in containers and len(str(val)) < 80:
            # 允许 {Glucose: mmol/L} 这种简写
            hit = canonicalize_unit(val)
            if hit:
                entries.append({"display": str(key), "fields": {"unit": val}, "source": f"{source}#{loc}"})


def _norm_analyte_name(raw, rules: dict) -> str:
    text = unicodedata.normalize("NFKC", str(raw or "")).strip()
    if not text:
        return ""
    spec = (rules.get("key_normalization") or {}).get("analyte", {}) or {}
    if spec.get("remove_inner_space", False):
        text = text.replace(" ", "").replace("\u3000", "")
    if spec.get("uppercase", True):
        text = text.upper()
    aliases = spec.get("alias") or {}
    text_norm = normalize_alias_token(text)
    for canon, variants in aliases.items():
        if isinstance(variants, str):
            variants = [variants]
        names = {normalize_alias_token(canon)} | {normalize_alias_token(v) for v in (variants or [])}
        if text_norm in names:
            return str(canon)
    return text


def absorb_input_rules(
    input_dir: Path,
    case: dict | None,
    rules: dict,
    case_path: Path | None = None,
) -> tuple[dict, dict]:
    """读取输入侧规则与内置 rules.yaml 合并；输入规则优先并记录 source/basis。"""
    input_dir = Path(input_dir)
    entries: list[dict] = []
    sources: list[str] = []
    seen_files: set[Path] = set()
    wanted_names = {
        "data_dictionary.md", "data_dictionary.json", "data_dictionary.yaml", "data_dictionary.yml",
        "qc_rules.md", "qc_rules.json", "qc_rules.yaml", "qc_rules.yml",
        "work_order.md",
    }
    candidates: list[Path] = []
    for name in sorted(wanted_names):
        for cand in sorted(input_dir.rglob(name)):
            if cand.is_file() and cand not in seen_files:
                seen_files.add(cand)
                candidates.append(cand)
    for path in candidates:
        rel = path.relative_to(input_dir).as_posix()
        try:
            text = path.read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            continue
        sources.append(rel)
        suffix = path.suffix.lower()
        if suffix == ".md":
            _parse_md_rules(text, rel, entries)
        elif suffix == ".json":
            try:
                obj = json.loads(text)
                _parse_json_rules(obj, rel, entries)
            except Exception:
                continue
        else:
            try:
                obj = yaml.safe_load(text)
                _parse_json_rules(obj, rel, entries)
            except Exception:
                continue

    if isinstance(case, dict):
        for key in ("dictionary", "data_dictionary", "rules", "qc_rules", "analytes", "parameters", "indicators", "input_rules"):
            if key in case and isinstance(case.get(key), (dict, list)):
                _parse_json_rules(case.get(key), (case_path.name if case_path else "case.json"), entries, key)
        if not sources and any(k in case for k in ("dictionary", "rules", "qc_rules", "analytes")):
            sources.append(case_path.name if case_path else "case.json")

    merged: dict[str, dict] = {}
    conflicts: list[dict] = []
    raw_names: dict[str, str] = {}
    for ent_idx, ent in enumerate(entries, start=1):
        display = str(ent.get("display") or "").strip()
        if not display:
            continue
        key = _norm_analyte_name(display, rules)
        if not key:
            continue
        patch = _build_patch(ent.get("fields") or {})
        if not patch.get("_provided_fields"):
            # 仍保留 display 与 source，供纯说明型字典使用
            patch = {"_provided_fields": [], "display": display}
        if key not in merged:
            merged[key] = {
                "display": display,
                "patch": {},
                "field_source_records": {},
                "sources": [],
                "fields": [],
                "aliases": set(),
            }
            raw_names[key] = display
        item = merged[key]
        source_ref = ent.get("source", "")
        if source_ref and source_ref not in item["sources"]:
            item["sources"].append(source_ref)
        for field in patch.get("_provided_fields", []):
            val = patch.get(field)
            if field in item["patch"] and item["patch"][field] != val:
                conflicts.append({"analyte": key, "field": field, "previous": item["patch"][field], "new": val, "source": source_ref})
            item["patch"][field] = val
            records = item["field_source_records"].setdefault(field, [])
            record = {
                "source": source_ref,
                "file": str(source_ref).split("#", 1)[0] if source_ref else "",
                "rule": field,
                "value": val,
                "priority": ent_idx,
            }
            if not any(
                r.get("source") == record["source"] and r.get("rule") == record["rule"] and r.get("value") == record["value"]
                for r in records
            ):
                records.append(record)
            if field not in item["fields"]:
                item["fields"].append(field)
        for meta_key in ("_lod_from_input", "_range_from_input"):
            if patch.get(meta_key):
                item["patch"][meta_key] = True
        if patch.get("aliases"):
            item["aliases"].update(patch["aliases"])
        if patch.get("display"):
            item["display"] = display

    summary_analytes: dict[str, dict] = {}
    if merged:
        rules = copy.deepcopy(rules)
        rules.setdefault("analytes", {})
        rules.setdefault("key_normalization", {}).setdefault("analyte", {}).setdefault("alias", {})
        for key, item in merged.items():
            patch = {k: v for k, v in item["patch"].items() if not k.startswith("_")}
            meta_fields = {k: v for k, v in item["patch"].items() if k in {"_lod_from_input", "_range_from_input"}}
            source = "; ".join(item["sources"])
            existing = rules["analytes"].get(key)
            override_fields = []
            if existing is None:
                cfg = {
                    "display": item.get("display") or raw_names.get(key, key),
                    "canonical_unit": patch.get("canonical_unit") or "-",
                    "kind": patch.get("kind") or _unit_kind(patch.get("canonical_unit")),
                    "valid_range": patch.get("valid_range", [None, None]),
                    "lod": patch.get("lod"),
                    "zero_is_valid": patch.get("zero_is_valid"),
                    "zero_policy": patch.get("zero_policy"),
                    "impute_policy": patch.get("impute_policy", "none"),
                    "impute_max_share": patch.get("impute_max_share", 0.0),
                    "basis": f"输入规则 source={source}",
                    "source": source,
                    "input_defined": True,
                }
                cfg.update(meta_fields)
                rules["analytes"][key] = cfg
                override_fields = list(item["patch"].keys())
            else:
                for f, val in patch.items():
                    old = existing.get(f)
                    if old != val:
                        override_fields.append(f)
                    existing[f] = val
                for f, val in meta_fields.items():
                    existing[f] = val
                existing["input_defined"] = True
                existing["source"] = source
                existing["merged_sources"] = sorted(set((existing.get("merged_sources") or []) + item["sources"]))
                detail = ", ".join(sorted(set(override_fields))) or "display_source"
                base = existing.get("basis") or ""
                existing["basis"] = (base + "; " if base else "") + f"输入规则覆盖({detail}; source={source})"
            # 别名写入 key_normalization，便于 norm_key 将原始写法归到规范键
            aliases = sorted(set([item.get("display") or raw_names.get(key, key), key] + list(item.get("aliases") or [])))
            existing_aliases = list(rules["key_normalization"]["analyte"]["alias"].get(key) or [])
            rules["key_normalization"]["analyte"]["alias"][key] = list(dict.fromkeys(existing_aliases + aliases))
            cfg_now = rules["analytes"][key]
            field_sources: dict[str, list[dict]] = {}
            field_sources_effective: dict[str, str] = {}
            for field, recs in item["field_source_records"].items():
                ordered = sorted(recs, key=lambda r: int(r.get("priority", 0)))
                normalized: list[dict] = []
                for ridx, rec in enumerate(ordered):
                    normalized.append(
                        {
                            "source": rec.get("source", ""),
                            "file": rec.get("file", ""),
                            "rule": rec.get("rule") or field,
                            "value": rec.get("value"),
                            "priority": rec.get("priority"),
                            "effective": ridx == len(ordered) - 1,
                        }
                    )
                field_sources[field] = normalized
                if normalized:
                    field_sources_effective[field] = normalized[-1]["source"]
            summary_analytes[key] = {
                "display": cfg_now.get("display", key),
                "source": cfg_now.get("source", source),
                "basis": cfg_now.get("basis", ""),
                "fields": sorted(set(item["fields"])),
                "field_sources": field_sources,
                "field_sources_effective": field_sources_effective,
                "aliases": sorted(set(item.get("aliases") or [])),
                "conflicts": [c for c in conflicts if c["analyte"] == key],
                "canonical_unit": cfg_now.get("canonical_unit"),
                "lod": cfg_now.get("lod"),
                "valid_range": cfg_now.get("valid_range"),
                "zero_is_valid": cfg_now.get("zero_is_valid"),
                "zero_policy": cfg_now.get("zero_policy"),
                "impute_policy": cfg_now.get("impute_policy"),
                "impute_max_share": cfg_now.get("impute_max_share"),
                "lod_from_input": bool(cfg_now.get("_lod_from_input")),
                "range_from_input": bool(cfg_now.get("_range_from_input")),
            }
    summary = {
        "loaded": bool(merged),
        "sources": sources,
        "builtin_rules_source": "rules/rules.yaml",
        "effective_rules_source": "input_rules_merged_with_builtin_rules.yaml" if merged else "rules/rules.yaml",
        "fallback": {
            "used": not bool(merged),
            "source": "rules/rules.yaml" if not merged else None,
            "note": "无输入规则文件或输入规则无可解析条目时回退内置 rules.yaml；未伪造输入来源" if not merged else "输入规则与内置 rules.yaml 合并，字段冲突时输入规则优先",
        },
        "analytes": summary_analytes,
        "conflicts": conflicts,
        "note": "输入规则与内置 rules.yaml 合并，字段冲突时输入规则优先；field_sources 按优先级保留每条规则来源，source 与 basis 写入 qc_report/result/rules_snapshot",
    }
    rules["input_rules"] = summary
    return rules, summary
