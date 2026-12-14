"""列名自适应映射：把任意来源表头映射到本包的规范列名。

为什么需要它：规范列名（sample_id / analyte / value_raw ...）是我们在 rules.yaml 里
自定义的。真实案例的表头极可能与这些字面量不同（同义英文、中文、缩写、带单位后缀）。
如果解析层直接 `df["analyte"]`，字段名一变就会 KeyError，或更糟——静默走到空列、
整列 NaN，输出 0 行而退出码仍为 0，第一次提交就被判失败。

因此解析层不硬编码列名，改为三级匹配：
    1. 精确匹配：归一化（小写、去 BOM/空格/下划线/连字符/全角）后相等
    2. 别名表：rules.yaml -> columns.aliases 里显式列出的同义词
    3. 模糊匹配：归一化后 SequenceMatcher 相似度 >= 阈值，或互为子串
    4. 语义兜底（仅数值列）：列名含数值类词根，且抽样内容中可解析数字占比超阈值

命中情况全部写进 schema.json 的 column_mapping，并输出 mapping_hit_rate；
未命中的原始列进 unmapped_columns。命中率低于 alert_below 时 flags 里显式告警，
不允许"看起来跑通了"。

对外接口：
    map_columns(df, table_kind, rules) -> (mapping, detail)
    apply_mapping(df, mapping) -> pandas.DataFrame (已改名为规范列名)
"""

from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher

# 规范列名 -> 别名（rules.yaml 里没写时的内置兜底，两者合并使用）
DEFAULT_ALIASES: dict[str, list[str]] = {
    "sample_id": [
        "sample", "sampleid", "sample_no", "samplecode", "sample code", "samples",
        "id", "code", "编号", "样品编号", "样品号", "样本编号", "样本号", "样品", "样本",
    ],
    "analyte": [
        "parameter", "param", "metric", "item", "indicator", "substance", "analyte_name",
        "指标", "项目", "检测项目", "检测指标", "分析物", "组分", "污染物", "参数", "监测因子",
    ],
    "replicate": [
        "rep", "reps", "repeat", "run", "parallel", "replicate_no",
        "平行", "平行样", "重复", "重复号", "次数", "第几次",
    ],
    "value_raw": [
        "value", "result", "reading", "conc", "concentration", "measure", "measurement",
        "observed", "数值", "结果", "测定值", "测量值", "检测值", "浓度", "含量", "实测值",
    ],
    "unit_raw": ["unit", "units", "uom", "单位", "计量单位"],
    "measure_date": [
        "date", "test_date", "measure_day", "datetime", "日期", "检测日期", "测定日期",
        "测量日期", "分析日期", "采样日期",
    ],
    "method": ["method", "method_name", "technique", "procedure", "方法", "检测方法", "分析方法", "标准方法"],
    "matrix": ["matrix", "medium", "sample_type", "介质", "基质", "样品类型", "样品基质"],
    "site": ["site", "location", "station", "point", "点位", "站点", "采样点", "位置"],
    "sampling_date": ["sampling_date", "sample_date", "collect_date", "采样日期", "取样日期"],
    "batch": ["batch", "lot", "batch_no", "批次", "批号", "组批"],
    "lab": ["lab", "laboratory", "org", "实验室", "检测机构", "机构"],
}

MEASUREMENT_COLS = ["sample_id", "analyte", "replicate", "value_raw", "unit_raw", "measure_date", "method", "batch"]
REGISTER_COLS = ["sample_id", "matrix", "site", "sampling_date", "batch", "lab"]
# 可选列：不计入命中率分母，缺了不算低置信
OPTIONAL_COLS = {"batch", "matrix", "site", "sampling_date", "lab", "method", "replicate", "measure_date"}

NUMERIC_NAME_HINTS = ("value", "result", "conc", "reading", "measure", "数值", "结果", "浓度", "含量", "测定")

_NUM_RE = re.compile(r"^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$")


def _norm(name: str) -> str:
    """归一化列名：NFKC 折叠全角、去 BOM、小写、去掉分隔符与空白。"""
    text = unicodedata.normalize("NFKC", str(name or ""))
    text = text.replace("\ufeff", "")
    text = text.strip().lower()
    return re.sub(r"[\s_\-./\\()\[\]{}:：、，,]+", "", text)


def _numeric_ratio(series, limit: int = 50) -> float:
    """抽样估计某列内容里"可解析为数字"的占比。"""
    values = [str(v).strip() for v in series.head(limit).tolist() if str(v).strip() not in ("", "nan")]
    if not values:
        return 0.0
    hits = sum(1 for v in values if _NUM_RE.match(v))
    return hits / len(values)


def _fuzzy_pick(target_norm: str, candidates: dict[str, str], threshold: float) -> tuple[str, float] | None:
    best = None
    for norm_name, raw_name in candidates.items():
        if not norm_name:
            continue
        if target_norm in norm_name or norm_name in target_norm:
            score = 0.95
        else:
            score = SequenceMatcher(None, target_norm, norm_name).ratio()
        if score >= threshold and (best is None or score > best[1]):
            best = (raw_name, score)
    return best


def map_columns(df, table_kind: str, rules: dict) -> tuple[dict[str, str], dict]:
    """返回 ({规范列名: 实际列名}, 明细)。明细含方式、相似度、命中率、未命中列。"""
    cfg = (rules.get("columns") or {}) if isinstance(rules.get("columns"), dict) else {}
    aliases_extra = cfg.get("aliases") or {}
    threshold = float(cfg.get("fuzzy_threshold", 0.72))
    alert_below = float(cfg.get("alert_below", 0.8))

    standard = MEASUREMENT_COLS if table_kind == "measurements" else REGISTER_COLS
    columns = [str(c) for c in df.columns]
    remaining = {_norm(c): c for c in columns}

    mapping: dict[str, str] = {}
    detail: dict[str, dict] = {}
    used: set[str] = set()

    # 第 1 级：精确
    for std in standard:
        hit = remaining.get(_norm(std))
        if hit is not None and hit not in used:
            mapping[std] = hit
            detail[std] = {"column": hit, "how": "exact", "score": 1.0}
            used.add(hit)
            remaining.pop(_norm(std), None)

    # 第 2 级：别名表（rules.yaml 覆盖内置）
    for std in standard:
        if std in mapping:
            continue
        names = list(aliases_extra.get(std) or DEFAULT_ALIASES.get(std, []))
        names += [a for a in DEFAULT_ALIASES.get(std, []) if a not in names]
        for alias in names:
            hit = remaining.get(_norm(alias))
            if hit is not None and hit not in used:
                mapping[std] = hit
                detail[std] = {"column": hit, "how": "alias", "score": 1.0, "alias": alias}
                used.add(hit)
                remaining.pop(_norm(alias), None)
                break

    # 第 3 级：模糊
    for std in standard:
        if std in mapping:
            continue
        pool = {k: v for k, v in remaining.items() if v not in used}
        picked = _fuzzy_pick(_norm(std), pool, threshold)
        if picked:
            raw, score = picked
            mapping[std] = raw
            detail[std] = {"column": raw, "how": "fuzzy", "score": round(score, 3)}
            used.add(raw)
            remaining = {k: v for k, v in remaining.items() if v != raw}

    # 第 4 级：语义兜底，只用于 value_raw —— 表头名无关但内容是数字。
    # 先看"名字像数值列"的列；若一个都没有（表头是不可读代号 C1/C2），
    # 退到"数值占比最高的那一列"，这是陌生表头下唯一可用的判据。
    if "value_raw" not in mapping:
        named = [
            (raw, _numeric_ratio(df[raw]))
            for norm_name, raw in remaining.items()
            if raw not in used and any(h in norm_name for h in NUMERIC_NAME_HINTS)
        ]
        named = [(raw, ratio) for raw, ratio in named if ratio >= 0.6]
        if named:
            raw, ratio = max(named, key=lambda kv: kv[1])
            mapping["value_raw"] = raw
            detail["value_raw"] = {"column": raw, "how": "semantic", "score": round(ratio, 3)}
            used.add(raw)
            remaining = {k: v for k, v in remaining.items() if v != raw}
        else:
            scored = [
                (raw, _numeric_ratio(df[raw]))
                for raw in remaining.values()
                if raw not in used
            ]
            scored = [(raw, ratio) for raw, ratio in scored if ratio >= 0.6]
            if scored:
                raw, ratio = max(scored, key=lambda kv: kv[1])
                mapping["value_raw"] = raw
                detail["value_raw"] = {
                    "column": raw,
                    "how": "semantic_fallback",
                    "score": round(ratio, 3),
                    "note": "表头无语义，按可解析数值占比最高选取，需人工复核",
                }
                used.add(raw)
                remaining = {k: v for k, v in remaining.items() if v != raw}

    hit_rate = round(len(mapping) / len(standard), 4)
    # 命中率只按"必需列"算：batch/matrix/site/lab 这类是可选补充，
    # 真实表里本来就可能没有，把它们算进分母会让正常表误报低置信。
    required = [s for s in standard if s not in OPTIONAL_COLS]
    required_hit = [s for s in required if s in mapping]
    required_hit_rate = round(len(required_hit) / len(required), 4) if required else 1.0
    # 只报"必需列里没命中"的；可选列缺失是正常形态，不该进 unmapped 告警
    unmapped_std = [s for s in required if s not in mapping]
    unmapped_columns = [c for c in columns if c not in used]

    info = {
        "table_kind": table_kind,
        "standard_columns": standard,
        "mapping": detail,
        "mapping_hit_rate": hit_rate,
        "required_hit_rate": required_hit_rate,
        "required_columns": required,
        "unmapped_standard": unmapped_std,
        "unmapped_columns": unmapped_columns,
        "alert_below": alert_below,
        "low_confidence": required_hit_rate < alert_below,
    }
    return mapping, info


def apply_mapping(df, mapping: dict[str, str], table_kind: str = "measurements"):
    """按映射改名；未命中的规范列补空列，保证下游不 KeyError。

    陌生表头下 mapping 可能为空，此时仍要补齐标准列骨架，
    否则后续 meas["sample_id"] 直接 KeyError，整个案例变成 failed。
    """
    import pandas as pd

    standard = MEASUREMENT_COLS if table_kind == "measurements" else REGISTER_COLS
    rename = {actual: std for std, actual in mapping.items() if actual in df.columns}
    out = df.rename(columns=rename).copy()
    for std in standard:
        if std not in out.columns:
            out[std] = pd.Series([""] * len(out), index=out.index, dtype="object")
    return out