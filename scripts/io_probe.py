"""编码 / 分隔符 / BOM 探测。

依据：任务书 4.4 第 1 条 —— 不得假设 "UTF-8 + 逗号"，必须探测后再读，
探测结果写入 schema.json 供复核。

对外接口：
    probe_file(path) -> dict
    read_table(path)  -> (pandas.DataFrame, dict)

所有读取均以 dtype=str 进行，保证 value_raw 保留原始字串，
数值化在 normalize.py 里显式完成。
"""

from __future__ import annotations

import csv
import io
import re
from pathlib import Path

import pandas as pd

# 按优先级排列；latin-1 永远能解码，放最后作为兜底但会被打分压低。
# 注意：utf-16 / utf-32 无法在无 BOM 时可靠猜测（会把单字节文本解成乱码），
# 因此只在检测到 BOM 时才使用，不进入常规候选。
ENCODING_CANDIDATES = ["utf-8-sig", "utf-8", "gb18030", "gbk", "big5", "latin-1"]

BOM_TABLE = [
    (b"\xef\xbb\xbf", "utf-8-sig"),
    (b"\xff\xfe\x00\x00", "utf-32"),
    (b"\x00\x00\xfe\xff", "utf-32"),
    (b"\xff\xfe", "utf-16"),
    (b"\xfe\xff", "utf-16"),
]

DELIMITER_CANDIDATES = [",", ";", "\t", "|"]

_PRINTABLE = re.compile(r"[\x09\x0a\x0d\x20-\x7e\u00a0-\uffff]")


def _bom_hint(raw: bytes) -> str | None:
    for bom, enc in BOM_TABLE:
        if raw.startswith(bom):
            return enc
    return None


def _decode_strict(raw: bytes, encoding: str) -> str | None:
    try:
        return raw.decode(encoding)
    except UnicodeDecodeError:
        return None
    except LookupError:
        return None


def _printable_ratio(text: str) -> float:
    if not text:
        return 0.0
    hits = len(_PRINTABLE.findall(text))
    return hits / len(text)


def _delimiter_score(text: str, delimiter: str) -> tuple[float, int]:
    """返回 (列数一致性, 众数列数)。

    一致性高说明该分隔符真的在分列，而不是偶然出现在文本里。
    """
    lines = [ln for ln in text.splitlines()[:50] if ln.strip()]
    if not lines:
        return 0.0, 0
    counts = [ln.count(delimiter) for ln in lines]
    if max(counts) == 0:
        return 0.0, 0
    mode = max(set(counts), key=counts.count)
    if mode == 0:
        return 0.0, 0
    consistency = counts.count(mode) / len(counts)
    return consistency, mode + 1


def _sniff_delimiter(text: str) -> tuple[str, float, int]:
    best = (",", 0.0, 0)
    for delim in DELIMITER_CANDIDATES:
        consistency, ncols = _delimiter_score(text, delim)
        # 先比一致性，再比列数，确保 "a;b" 不会被误判为逗号单列
        if (consistency, ncols) > (best[1], best[2]):
            best = (delim, consistency, ncols)
    return best


def probe_file(path: str | Path) -> dict:
    """探测文件编码、BOM、分隔符、行数。

    选择策略（确定性，不依赖 locale）：
    1. 有 BOM 时以 BOM 指定编码为准；
    2. 其余按候选顺序 strict 解码，解码成功且"能分列"（列数一致性 >= 0.6 且列数 >= 2）者胜；
    3. 所有候选都分不出列时，取可打印字符比例最高者；
    4. 全失败才用 errors=replace 兜底并标记 fallback_used。

    返回 dict：path / encoding / has_bom / bom_encoding / delimiter /
    n_data_lines / n_columns / candidates_tried / fallback_used
    """
    path = Path(path)
    raw = path.read_bytes()
    bom_encoding = _bom_hint(raw)
    tried: list[dict] = []

    # 无 BOM 的 UTF-16：ASCII 区每个字符夹一个 NUL，偶/奇位 NUL 分布高度规律。
    # 仅在无 BOM 时尝试，避免把普通二进制文件误认成 UTF-16；read_table 仍会拦不规则 NUL。
    utf16_nobom = None
    if bom_encoding is None and b"\x00" in raw[:8192]:
        head = raw[:8192]
        half = max(1, len(head) // 2)
        even_nul = head[0::2].count(b"\x00") / half
        odd_nul = head[1::2].count(b"\x00") / half
        if odd_nul > 0.3 and even_nul < 0.05:
            utf16_nobom = "utf-16-le"
        elif even_nul > 0.3 and odd_nul < 0.05:
            utf16_nobom = "utf-16-be"
    if utf16_nobom:
        text = _decode_strict(raw, utf16_nobom)
        if text is not None:
            delimiter, consistency, n_columns = _sniff_delimiter(text)
            n_data_lines = max(len([ln for ln in text.splitlines() if ln.strip()]) - 1, 0)
            return {
                "path": str(path),
                "size_bytes": len(raw),
                "encoding": utf16_nobom,
                "has_bom": False,
                "bom_encoding": None,
                "utf16_without_bom": True,
                "encoding_source": "nul_pattern",
                "delimiter": delimiter,
                "delimiter_name": {",": "comma", ";": "semicolon", "\t": "tab", "|": "pipe"}[delimiter],
                "delimiter_consistency": round(consistency, 4),
                "n_columns": n_columns,
                "n_data_lines": n_data_lines,
                "candidates_tried": [
                    {"encoding": utf16_nobom, "decoded": True, "source": "nul_pattern"}
                ],
                "fallback_used": False,
            }

    order = list(ENCODING_CANDIDATES)
    if bom_encoding in {"utf-16", "utf-32"}:
        order = [bom_encoding] + order
    elif bom_encoding == "utf-8-sig":
        order = ["utf-8-sig"] + [e for e in order if e != "utf-8-sig"]

    decoded: list[tuple[str, str, float, float, int]] = []
    for enc in order:
        if enc == "utf-8" and bom_encoding == "utf-8-sig":
            continue
        text = _decode_strict(raw, enc)
        if text is None:
            tried.append({"encoding": enc, "decoded": False})
            continue
        best_delim = _sniff_delimiter(text)[0]
        consistency, n_columns = _delimiter_score(text, best_delim)
        ratio = _printable_ratio(text)
        tried.append(
            {
                "encoding": enc,
                "decoded": True,
                "printable_ratio": round(ratio, 4),
                "delimiter_consistency": round(consistency, 4),
                "n_columns": n_columns,
            }
        )
        decoded.append((enc, text, consistency, ratio, n_columns))

    chosen = None
    if bom_encoding and decoded and decoded[0][0] == bom_encoding:
        chosen = decoded[0]
    else:
        for item in decoded:
            if item[2] >= 0.6 and item[4] >= 2:
                chosen = item
                break
        if chosen is None and decoded:
            chosen = max(decoded, key=lambda x: (x[3], -order.index(x[0])))

    if chosen is None:
        text = raw.decode("utf-8", errors="replace")
        encoding = "utf-8"
        tried.append({"encoding": "utf-8", "decoded": True, "fallback": "errors=replace"})
    else:
        encoding, text = chosen[0], chosen[1]

    delimiter, consistency, n_columns = _sniff_delimiter(text)
    n_data_lines = max(len([ln for ln in text.splitlines() if ln.strip()]) - 1, 0)

    return {
        "path": str(path),
        "size_bytes": len(raw),
        "encoding": encoding,
        "has_bom": bom_encoding is not None,
        "bom_encoding": bom_encoding,
        "delimiter": delimiter,
        "delimiter_name": {",": "comma", ";": "semicolon", "\t": "tab", "|": "pipe"}[delimiter],
        "delimiter_consistency": round(consistency, 4),
        "n_columns": n_columns,
        "n_data_lines": n_data_lines,
        "candidates_tried": tried,
        "fallback_used": any(t.get("fallback") for t in tried),
    }


def read_table(path: str | Path) -> tuple[pd.DataFrame, dict]:
    """按探测结果读入表，全部列保持字符串原始值。

    读之前先判二进制污染：文本表不该出现大量 NUL 字节。若不拦，编码探测会把
    二进制块当 latin-1 文本读成乱码表，清洗后 status 还是 ok——那是把"文件坏了"
    伪装成"清洗成功"，比直接报错更糟。
    """
    path = Path(path)
    # 零字节文件是"没有数据的表"，不是"读不了的表"。
    # 交给上面的空表分支按 partial + empty_input_table 处理，比让它在这里抛
    # EmptyDataError、最后落成笼统的 pipeline_failed 更准确：后者把"表是空的"
    # 说成"管线坏了"，读者会去查代码而不是查输入。
    if path.suffix.lower() not in {".xlsx", ".xls"} and path.stat().st_size == 0:
        empty = pd.DataFrame()
        return empty, {"path": str(path), "encoding": None, "delimiter": None, "has_bom": False,
                       "empty_file": True, "reader": "csv", "n_data_lines": 0, "columns": []}
    # NUL 守卫只针对文本表：xlsx/xls 本来就是二进制，走下面的 excel 分支。
    # 但"含 NUL"不等于"二进制"——Excel 导出的"Unicode 文本"就是 UTF-16，
    # 每隔一个字节一个 NUL，直接判二进制会把最该洗干净的一类输入打死。
    utf16_guess: str | None = None
    if path.suffix.lower() not in {".xlsx", ".xls"}:
        head = path.read_bytes()[:8192]
        if head[:2] in (b"\xff\xfe", b"\xfe\xff"):
            pass  # 有 BOM，交给 probe_file 按 utf-16 解
        elif b"\x00" in head:
            half = max(1, len(head) // 2)
            even_nul = head[0::2].count(b"\x00") / half
            odd_nul = head[1::2].count(b"\x00") / half
            # 无 BOM 的 UTF-16：ASCII 部分每隔一字节一个 NUL，分布极有规律
            if odd_nul > 0.3 and even_nul < 0.05:
                utf16_guess = "utf-16-le"
            elif even_nul > 0.3 and odd_nul < 0.05:
                utf16_guess = "utf-16-be"
            else:
                raise ValueError(f"binary_content:{path.name} 文件含 NUL 字节，不是可读文本表")
    info = probe_file(path)

    if path.suffix.lower() in {".xlsx", ".xls"}:
        df = pd.read_excel(path, dtype=str, keep_default_na=False)
        info["reader"] = "excel"
        info["n_data_lines"] = len(df)
        return df, info

    df = pd.read_csv(
        path,
        dtype=str,
        keep_default_na=False,
        encoding=utf16_guess or info["encoding"],
        sep=info["delimiter"],
        engine="python",
        skip_blank_lines=True,
    )
    if utf16_guess:
        info["encoding"] = utf16_guess
        info["utf16_without_bom"] = True
        info["encoding_source"] = "nul_pattern"
    df.columns = [str(c).lstrip("\ufeff").strip() for c in df.columns]
    info["reader"] = "csv"
    info["n_data_lines"] = len(df)
    info["columns"] = list(df.columns)
    return df, info


def _cli() -> int:
    import argparse
    import json

    parser = argparse.ArgumentParser(description="探测文本表文件编码与分隔符")
    parser.add_argument("--path", required=True, help="待探测文件路径")
    args = parser.parse_args()
    print(json.dumps(probe_file(args.path), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())