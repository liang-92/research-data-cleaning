"""数值 / 单位 / 日期归一化与缺失分级。

所有判据来自 rules.yaml，本模块不内置任何业务常数。
对外接口：
    parse_value(raw, analyte_cfg, missing_cfg)      -> ValueResult
    resolve_unit(raw_unit, value_raw, analyte_cfg, rules) -> UnitResult
    convert_unit(value, from_unit, to_unit, rules)  -> (value, basis) | (None, reason)
    parse_date(raw, rules)                          -> DateResult
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field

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
    zero_flag = analyte_cfg.get("zero_is_valid", None)
    if value == 0 and zero_flag is False:
        result.level = "below_lod"
        result.detected_limit = analyte_cfg.get("lod")
        result.flags.append("zero_not_valid_for_analyte")
        return result

    if value == 0 and zero_flag is None:
        result.value = 0.0
        result.level = "true_zero"
        result.flags.append("zero_ambiguous_assumed_true_zero")
        return result

    result.value = value
    if value == 0:
        result.level = "true_zero"
    return result


@dataclass
class UnitResult:
    unit: str | None = None
    from_unit: str | None = None
    flags: list[str] = field(default_factory=list)


def _canon_alias(raw: str, rules: dict) -> str | None:
    key = (raw or "").strip().lower().replace(" ", "")
    aliases = {str(k).lower().replace(" ", ""): v for k, v in rules.get("unit_aliases", {}).items()}
    return aliases.get(key)


def resolve_unit(
    raw_unit: str,
    value_raw: str,
    analyte_cfg: dict,
    rules: dict,
    col_unit: str | None = None,
) -> UnitResult:
    """解析单位：优先本列，其次值里夹带的单位，最后列头单位/指标默认单位。

    列头单位只在"与该指标量纲兼容"时才采用：长表把多个指标放进同一列时，
    列头写的 mg/L 不能套到 pH 上，否则会把有效 pH 判成单位不兼容而丢掉。
    """
    res = UnitResult()
    candidates = []
    if raw_unit is not None and str(raw_unit).strip() != "":
        candidates.append(str(raw_unit))
    embedded = None
    value_text = str(value_raw or "").strip()
    # 纯数字没有内嵌单位，避免把小数部分误解析成单位
    m = None if NUMERIC_RE.match(value_text) else NUM_WITH_UNIT_RE.match(value_text)
    if m:
        embedded = m.group(2).strip()
        candidates.append(embedded)
    m3 = LESS_THAN_RE.match(value_text)
    if m3 and m3.group(2).strip():
        embedded = m3.group(2).strip()
        candidates.append(embedded)

    for cand in candidates:
        canon = _canon_alias(cand, rules)
        if canon:
            res.unit = canon
            res.from_unit = cand
            return res

    if candidates:
        res.flags.append("unit_unknown")
        res.from_unit = candidates[0]
        return res

    if col_unit:
        canon_col = _canon_alias(col_unit, rules) or col_unit
        compatible = rules.get("unit_compatibility", {}).get(analyte_cfg.get("kind"), [])
        if canon_col in compatible:
            res.unit = canon_col
            res.from_unit = col_unit
            res.flags.append("unit_from_header")
            return res
        res.flags.append("header_unit_inapplicable")

    # 无量纲指标允许空单位
    if analyte_cfg.get("kind") == "dimensionless":
        res.unit = "-"
        return res
    res.flags.append("unit_missing_assume_canonical")
    res.unit = analyte_cfg.get("canonical_unit")
    return res


def convert_unit(value: float, from_unit: str | None, to_unit: str | None, rules: dict) -> tuple[float | None, str]:
    """按 rules.yaml 的 unit_conversions 换算；返回 (值, 依据)。不兼容返回 (None, 原因)。"""
    if value is None or from_unit is None or to_unit is None:
        return value, "no_conversion_needed"
    if from_unit == to_unit:
        return value, "same_unit"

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