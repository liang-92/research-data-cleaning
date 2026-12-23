"""输入形态探测与表格抽取。

输入常为"已发表汇总表的转录"，可用工具包括 PDF 文本抽取、渲染与 OCR；
ocr-tool，说明表格很可能是版面形式（PDF 或扫描图），不是现成 CSV。
只吃 CSV 的入口遇到 PDF 案例会静默输出 0 行——这是最贵的一类失败。

本模块按顺序判定并留痕：
  1) 目录里有 csv/tsv/txt  → 直接读，path=tabular
  2) 只有 pdf             → 先取文本层（pdf-text-tool / pdftotext / pypdf），path=pdf_text
  3) 文本层为空            → 再走 OCR（ocr-tool / tesseract），path=pdf_ocr
  4) 都没有                → path=none，blocked=True，由调用方落 result.json 并报 finding

每次返回 rows / cols / confidence（可解析行占比），写进 result.json 的 extraction 段。

用法：
    python input_probe.py --input-dir <dir> [--json-out report.json]
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

TABULAR = {".csv", ".tsv", ".txt"}
EXCEL = {".xlsx", ".xlsm", ".xls"}
PDF = {".pdf"}
IMAGE = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp"}

EXTERNAL_TEXT_TOOLS = [["pdf-text-tool"], ["pdftotext", "-layout"]]
EXTERNAL_OCR_TOOLS = [["ocr-tool"], ["tesseract"]]


def _which(cmd: str) -> str | None:
    return shutil.which(cmd)


def _run(cmd: list[str], timeout: int = 120) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return proc.returncode, (proc.stdout or "") + (proc.stderr or "")
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        return 127, f"{type(exc).__name__}: {exc}"


def _pypdf_text(path: Path) -> str:
    """库兜底：pypdf 优先，其次 PyMuPDF。两条都没有时返回空串。"""
    try:
        from pypdf import PdfReader  # type: ignore

        reader = PdfReader(str(path))
        text = "\n".join((page.extract_text() or "") for page in reader.pages)
        if text.strip():
            return text
    except Exception:
        pass
    try:
        import fitz  # type: ignore

        doc = fitz.open(str(path))
        try:
            return "\n".join(page.get_text("text") for page in doc)
        finally:
            doc.close()
    except Exception:
        return ""


def extract_pdf_text(path: Path) -> tuple[str, str]:
    """返回 (文本, 使用的工具名)；失败返回 ("", "")。"""
    for tmpl in EXTERNAL_TEXT_TOOLS:
        name = tmpl[0]
        if _which(name) is None:
            continue
        cmd = tmpl + ["-", str(path)] if name == "pdftotext" else tmpl + [str(path), "-"]
        if name == "pdftotext":
            cmd = ["pdftotext", "-layout", str(path), "-"]
        code, out = _run(cmd)
        if code == 0 and out.strip():
            return out, name
    text = _pypdf_text(path)
    if text.strip():
        return text, "pypdf"
    return "", ""


def extract_pdf_ocr(path: Path) -> tuple[str, str]:
    for tmpl in EXTERNAL_OCR_TOOLS:
        name = tmpl[0]
        if _which(name) is None:
            continue
        cmd = tmpl + [str(path), "stdout"] if name == "tesseract" else tmpl + [str(path)]
        code, out = _run(cmd, timeout=300)
        if code == 0 and out.strip():
            return out, name
    return "", ""


def lines_to_table(lines: list[str]) -> tuple[list[list[str]], float]:
    """从文本行里猜表格：优先按制表/多空格切分，返回 (rows, confidence)。

    confidence = 非空单元格占比，用于判断"抽到了表"还是"抽到了一堆段落"。
    """
    rows: list[list[str]] = []
    for raw in lines:
        line = raw.rstrip("\n")
        if not line.strip():
            continue
        if "\t" in line:
            cells = [c.strip() for c in line.split("\t")]
        elif re.search(r"\s{2,}", line):
            cells = [c.strip() for c in re.split(r"\s{2,}", line.strip())]
        else:
            cells = [c.strip() for c in re.split(r"\s+", line.strip())]
        cells = [c for c in cells if c != ""]
        if len(cells) >= 2:
            rows.append(cells)
    if not rows:
        return [], 0.0
    filled = sum(1 for r in rows for c in r if c)
    total = sum(len(r) for r in rows) or 1
    width = max(len(r) for r in rows)
    rectangular = sum(1 for r in rows if len(r) == width)
    confidence = round((filled / total) * (rectangular / len(rows)), 4)
    return rows, confidence


def write_csv(rows: list[list[str]], dest: Path) -> tuple[int, int]:
    width = max(len(r) for r in rows)
    header = rows[0] + [f"col{i}" for i in range(len(rows[0]), width)]
    body = [r + [""] * (width - len(r)) for r in rows[1:]]
    dest.parent.mkdir(parents=True, exist_ok=True)
    with dest.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(header)
        writer.writerows(body)
    return len(body), width


def excel_to_csv(path: Path, dest: Path) -> tuple[int, int, str]:
    """把工作簿第一张非空工作表转成 csv，返回 (rows, cols, engine)。"""
    try:
        import pandas as pd
    except Exception as exc:  # pragma: no cover
        return 0, 0, f"no_pandas:{exc.__class__.__name__}"
    engine = "openpyxl"
    if path.suffix.lower() == ".xls":
        engine = "xlrd"
    try:
        frames = pd.read_excel(path, sheet_name=None, header=None, dtype=str, engine=engine)
    except Exception:
        try:
            frames = pd.read_excel(path, sheet_name=None, header=None, dtype=str)
            engine = "auto"
        except Exception as exc:
            return 0, 0, f"excel_unreadable:{exc.__class__.__name__}"
    rows: list[list[str]] = []
    for name, frame in frames.items():
        table = [[("" if v is None or (isinstance(v, float) and v != v) else str(v)) for v in row] for row in frame.values.tolist()]
        table = [r for r in table if any(c.strip() for c in r)]
        if table:
            rows = table
            break
    if not rows:
        return 0, 0, f"{engine}:empty"
    n_rows, n_cols = write_csv(rows, dest)
    return n_rows, n_cols, engine


def _resolve_delimiter(spec: str | None) -> str | None:
    """把分隔符写法统一成单字符。

    支持三种：字面字符（`；`）、码位（`U+FF1B`）、十六进制（`0xFF1B` / `FF1B`）。
    码位写法的意义：LANG=C 的容器里直接传全角字符可能被吞成问号，写码位就不会。
    """
    if not spec:
        return None
    text = str(spec).strip()
    upper = text.upper()
    for prefix in ("U+", "0X"):
        if upper.startswith(prefix):
            try:
                return chr(int(upper[len(prefix):], 16))
            except ValueError:
                return text
    if len(text) in (2, 4) and all(c in "0123456789abcdefABCDEF" for c in text):
        try:
            return chr(int(text, 16))
        except ValueError:
            return text
    return text


def _delimiter_hex(ch: str) -> str:
    return "".join(f"{ord(c):04X}" for c in ch)


def _suggest_delimiter(head: str) -> tuple[str, str]:
    """给 blocked 的表猜一个候选分隔符，只做建议不自动采用。

    全角标点要按原字符建议（表里是 `；` 就建议 `；`），
    给成半角 `;` 会让人按建议改完还是切不开。
    """
    cands = ["；", "，", "、", "　", ";", ",", "\t", "|"]
    best, best_n = None, 0
    for ch in cands:
        n = head.count(ch)
        if n > best_n:
            best, best_n = ch, n
    if best is None:
        return "", "首行未发现可辨分隔符，建议改用 --single-column-ok，或先做全角转半角"
    return best, f"'{best}'（首行命中 {best_n} 处）"


def _collect_input_files(input_dir: Path) -> list[Path]:
    """递归收集输入文件，优先非 _extracted 的原生文件；跳过隐藏目录与缓存。"""
    all_files = []
    for p in sorted(input_dir.rglob("*")):
        if not p.is_file():
            continue
        rel_parts = p.relative_to(input_dir).parts
        if any(part in {"__pycache__", ".git"} or part.startswith(".") for part in rel_parts):
            continue
        all_files.append(p)
    primary = [p for p in all_files if "_extracted" not in p.relative_to(input_dir).parts]
    return primary if primary else all_files


def _rel_name(path: Path, input_dir: Path) -> str:
    try:
        return path.relative_to(input_dir).as_posix()
    except ValueError:
        return path.name


def probe_inputs(input_dir: Path, delimiter: str | None = None, single_column_ok: bool = False) -> dict:
    input_dir = Path(input_dir)
    # 允许把 `U+FF1B` / `0xFF1B` / `FF1B` 也当分隔符传进来，避免全角字符被终端吃掉
    delimiter = _resolve_delimiter(delimiter)
    files = _collect_input_files(input_dir)
    tabular = [p for p in files if p.suffix.lower() in TABULAR]
    excels = [p for p in files if p.suffix.lower() in EXCEL]
    pdfs = [p for p in files if p.suffix.lower() in PDF]
    images = [p for p in files if p.suffix.lower() in IMAGE]

    report: dict = {
        "input_dir": ".",
        "files": [{"name": _rel_name(p, input_dir), "suffix": p.suffix.lower(), "bytes": p.stat().st_size} for p in files],
        "formats": {
            "tabular": [_rel_name(p, input_dir) for p in tabular],
            "excel": [_rel_name(p, input_dir) for p in excels],
            "pdf": [_rel_name(p, input_dir) for p in pdfs],
            "image": [_rel_name(p, input_dir) for p in images],
        },
        "path": "none",
        "tool": "",
        "tables": [],
        "rows": 0,
        "cols": 0,
        "confidence": 0.0,
        "blocked": False,
        "notes": [],
    }

    if not files:
        # 一个文件都没有：这是"输入结构不符"，不是"抽取失败"。
        # 用 invalid 区分，让上层交一份合规的失败报告而不是让调用方以为还能换工具救。
        report["invalid"] = True
        report["blocked"] = True
        report["reason"] = "no_input_files"
        report["notes"].append("输入目录为空：没有任何文件，按无效输入处理")
        return report

    if tabular:
        report["path"] = "tabular"
        report["tool"] = "none"
        report["notes"].append("目录里已有可读表格，跳过抽取")
        # 分隔符守卫：识别错会让整行变成一列，后续按单列清洗会静默产出垃圾。
        # 这里先量一下首行能切出几列，切不出两列就要求人工指定分隔符，不硬着头皮跑。
        # 单列是合法形态（长表、键值对、逐行日志），由 --single-column-ok 显式放行。
        cands = [",", "\t", ";", "|"] if not delimiter else [delimiter]
        unresolved = []
        resolved_any = False
        for path in tabular:
            try:
                head = path.read_text(encoding="utf-8", errors="replace").splitlines()[0]
            except Exception:
                continue
            width = max(head.count(ch) for ch in cands) + 1
            report.setdefault("delimiter_check", []).append(
                {"file": _rel_name(path, input_dir), "columns": width, "candidates": cands, "override": delimiter}
            )
            if width >= 2 or single_column_ok:
                resolved_any = True
                continue
            unresolved.append((path, head))
        if unresolved and not resolved_any:
            path, head = unresolved[0]
            report["blocked"] = True
            report["confidence"] = 0.0
            report["notes"].append(
                f"delimiter_not_resolved:{_rel_name(path, input_dir)} 首行切不出两列（疑似全角标点或异常分隔符），"
                "拒绝按单列清洗"
            )
            delim_char, delim_hint = _suggest_delimiter(head)
            report["recovery"] = {
                "reason": "delimiter_not_resolved",
                "file": _rel_name(path, input_dir),
                "first_line": head[:200],
                "options": [
                    {
                        "flag": "--delimiter-hex",
                        "suggest": _delimiter_hex(delim_char) if delim_char else "",
                        "usage": "首选：用码位指定，不受终端编码影响，例如 --delimiter-hex "
                        + (_delimiter_hex(delim_char) if delim_char else "FF1B"),
                    },
                    {
                        "flag": "--delimiter",
                        "suggest": delim_hint,
                        "usage": "与上一条等价；LANG=C 的容器里直接传全角字符可能被吞成问号，优先用 --delimiter-hex",
                    },
                    {
                        "flag": "--single-column-ok",
                        "suggest": "若这张表本来就是单列（长表/键值对/逐行日志），加此开关放行",
                    },
                ],
            }
        elif unresolved:
            report["notes"].append(
                "部分候选表首行切不出多列，但已有可读主表，未阻断流程：" + ", ".join(_rel_name(p, input_dir) for p, _ in unresolved)
            )
        return report

    if excels:
        extracted_dir = input_dir / "_extracted"
        extracted_dir.mkdir(parents=True, exist_ok=True)
        tables = []
        for idx, book in enumerate(excels):
            dest = extracted_dir / ("measurements.csv" if idx == 0 else f"table{idx + 1}.csv")
            n_rows, n_cols, engine = excel_to_csv(book, dest)
            tables.append({"source": _rel_name(book, input_dir), "dest": dest.name, "rows": n_rows, "cols": n_cols, "engine": engine})
        report["path"] = "excel"
        report["tool"] = tables[0]["engine"] if tables else ""
        report["tables"] = tables
        report["rows"] = tables[0]["rows"] if tables else 0
        report["cols"] = tables[0]["cols"] if tables else 0
        report["confidence"] = 1.0 if report["rows"] else 0.0
        if not report["rows"]:
            report["blocked"] = True
            report["notes"].append("工作簿非空表读取失败，无可用表格")
        else:
            report["notes"].append("从工作簿抽出首张非空表并落 _extracted/")
        return report

    if not pdfs:
        report["blocked"] = True
        report["notes"].append("既没有 csv/tsv/txt/xlsx，也没有 pdf；无可读输入")
        return report

    extracted_dir = input_dir / "_extracted"
    for idx, pdf in enumerate(pdfs):
        text, tool = extract_pdf_text(pdf)
        path_kind = "pdf_text"
        if not text.strip():
            text, tool = extract_pdf_ocr(pdf)
            path_kind = "pdf_ocr"
        if not text.strip():
            report["notes"].append(f"{pdf.name}: 文本层与 OCR 均未取到内容")
            continue
        rows, confidence = lines_to_table(text.splitlines())
        if len(rows) < 2:
            report["notes"].append(f"{pdf.name}: 抽到文本但没有可识别的表格结构（{tool}）")
            continue
        name = "measurements.csv" if idx == 0 else f"table{idx + 1}.csv"
        n_rows, n_cols = write_csv(rows, extracted_dir / name)
        report["tables"].append(
            {
                "source": _rel_name(pdf, input_dir),
                "out": f"_extracted/{name}",
                "tool": tool,
                "rows": n_rows,
                "cols": n_cols,
                "confidence": confidence,
            }
        )
        report["path"] = path_kind
        report["tool"] = tool
        report["rows"] += n_rows
        report["cols"] = max(report["cols"], n_cols)
        report["confidence"] = max(report["confidence"], confidence)

    if not report["tables"]:
        report["blocked"] = True
        report["notes"].append(
            "PDF 存在但没有任何一条抽取路径成功；不输出空表，交给 result.json 报 blocked"
        )
    elif report["confidence"] < 0.6:
        report["notes"].append(
            f"抽取置信度偏低（{report['confidence']}），表头与列切分可能不准，需人工核对 _extracted 下的文件"
        )
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="输入形态探测与表格抽取")
    parser.add_argument("--input-dir", required=True)
    parser.add_argument("--json-out", default=None)
    args = parser.parse_args(argv)
    report = probe_inputs(Path(args.input_dir))
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.json_out:
        Path(args.json_out).write_text(text, encoding="utf-8")
    print(text)
    return 0 if not report["blocked"] else 2


if __name__ == "__main__":
    sys.exit(main())