"""提交包合规检查：文件数、体积、文本性、符号链接、凭证、SKILL.md frontmatter。

平台资源红线（任务书第 1 节第 5 条）：50 个 UTF-8 文本文件、单文件 <= 500KB、
总计 <= 2MB、无符号链接。这里逐条真实测量，不做估算。

生成物（selftest/fixtures、selftest/runs 等）默认排除：它们由脚本现场生成，
不随包提交；排除项会写进报告，避免"看起来合规其实把夹具也算进去了"。

用法：
    python compliance_check.py [--root <包根目录>] [--report compliance.json] [--include-generated]
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

MAX_FILES = 50
MAX_FILE_BYTES = 500 * 1024
MAX_TOTAL_BYTES = 2 * 1024 * 1024
MAX_SKILL_BYTES = 8 * 1024

TEXT_EXT = {
    ".md", ".py", ".yaml", ".yml", ".json", ".jsonl", ".csv", ".tsv", ".txt", ".cfg", ".ini", ".toml",
}
SKIP_DIRS = {"__pycache__", ".git", ".idea", ".pytest_cache", ".mypy_cache"}

GENERATED_DIRS = {
    Path("selftest/fixtures"),
    Path("selftest/runs"),
    Path("selftest/gain_runs"),
    Path("selftest/fault_runs"),
    Path("selftest/schema_runs"),
    Path("selftest/goldless_tmp"),
    Path("selftest/tmp"),
    Path("selftest/out"),
    Path("examples/case-minimal/output"),
}

SECRET_PATTERNS = [
    (re.compile(r"sk-[A-Za-z0-9]{20,}"), "openai-style key"),
    (re.compile(r"(?i)(api[_-]?key|secret|password|passwd|access[_-]?token)\s*[:=]\s*['\"]?[A-Za-z0-9_\-]{12,}"), "credential assignment"),
    (re.compile(r"AKIA[0-9A-Z]{16}"), "aws access key"),
]


def is_generated(rel: Path) -> bool:
    return any(str(rel).replace("\\", "/").startswith(str(g).replace("\\", "/")) for g in GENERATED_DIRS)


def collect(root: Path, include_generated: bool) -> tuple[list[Path], list[Path]]:
    included: list[Path] = []
    excluded: list[Path] = []
    for path in sorted(root.rglob("*")):
        if path.is_dir():
            continue
        rel = path.relative_to(root)
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        if not include_generated and is_generated(rel):
            excluded.append(rel)
            continue
        included.append(rel)
    return included, excluded


def check_frontmatter(root: Path) -> dict:
    skill = root / "SKILL.md"
    if not skill.exists():
        return {"exists": False, "valid": False, "reason": "SKILL.md 缺失"}
    raw = skill.read_bytes()
    text = raw.decode("utf-8", errors="replace")
    size = len(raw)
    result = {
        "exists": True,
        "bytes": size,
        "within_8kb": size <= MAX_SKILL_BYTES,
        "note_8kb": "8KB 是内部建议值，不是平台合规线；硬限为 500KB/文件、2MB/总量",
    }
    if not text.startswith("---"):
        result.update({"valid": False, "reason": "缺少 frontmatter"})
        return result
    parts = text.split("---")
    if len(parts) < 3:
        result.update({"valid": False, "reason": "frontmatter 未闭合"})
        return result
    body = parts[1]
    fields = {}
    for line in body.strip().splitlines():
        if ":" in line:
            key, _, value = line.partition(":")
            fields[key.strip()] = value.strip().strip('"').strip("'")
    name = fields.get("name", "")
    desc = fields.get("description", "")
    result["fields"] = sorted(fields.keys())
    result["name"] = name
    result["description_chars"] = len(desc)
    problems = []
    if not name:
        problems.append("缺 name")
    elif not re.match(r"^[a-z0-9]+(-[a-z0-9]+)*$", name):
        problems.append("name 必须是小写连字符形式")
    if not desc:
        problems.append("缺 description")
    if not result["within_8kb"]:
        result["warn"] = "SKILL.md 超过 8KB 建议值（不影响合规）"
    for key in fields:
        if key not in {"name", "description"}:
            problems.append(f"frontmatter 多余字段 {key}")
    result["valid"] = not problems
    result["problems"] = problems
    return result


def declaration_consistency(root: Path) -> dict:
    """把 SKILL.md 里的声明与代码实际分支对齐，防止文档事后补写。

    检查三类：
    1. 文中引用的 scripts/*.py、selftest/*.py 是否真实存在；
    2. 文中的输入格式（csv/tsv/xlsx/pdf）是否都在 input_probe 的常量里；
    3. 文中的检验/处理名（shapiro、dagostino、tukey、dunn、iqr、mad）是否在代码里出现。
    """
    import re as _re

    issues: list[dict] = []
    skill = root / "SKILL.md"
    if not skill.exists():
        return {"checked": 0, "issues": []}
    text = skill.read_text(encoding="utf-8", errors="replace")

    referenced = sorted(set(_re.findall(r"(?:scripts|selftest)/[A-Za-z0-9_]+\.py", text)))
    for rel in referenced:
        if not (root / rel).exists():
            issues.append({"kind": "missing_script", "detail": rel})

    probe = root / "scripts" / "input_probe.py"
    probe_text = probe.read_text(encoding="utf-8", errors="replace") if probe.exists() else ""
    fmt_map = {"csv": '".csv"', "tsv": '".tsv"', "xlsx": '".xlsx"', "pdf": '".pdf"', "txt": '".txt"'}
    for fmt, token in fmt_map.items():
        if fmt in text.lower() and token not in probe_text:
            issues.append({"kind": "format_not_implemented", "detail": fmt})

    body = ""
    for rel in ("scripts/clean_pipeline.py", "scripts/normalize.py", "scripts/schema_map.py"):
        p = root / rel
        if p.exists():
            body += p.read_text(encoding="utf-8", errors="replace").lower()
    for name in ("shapiro", "dagostino", "tukey", "dunn", "iqr", "mad_z", "epsilon"):
        if name in text.lower() and name.replace("_", "") not in body.replace("_", ""):
            issues.append({"kind": "method_not_found", "detail": name})

    return {"checked": len(referenced), "issues": issues}


def _package_version(root: Path) -> str | None:
    p = root / "CHANGELOG.md"
    if not p.exists():
        return None
    text = p.read_text(encoding="utf-8", errors="replace")
    versions = re.findall(r"^##\s+v?(\d+\.\d+\.\d+)", text, re.M)
    if not versions:
        return None
    return max(versions, key=lambda v: tuple(int(x) for x in v.split(".")))


def _assertions_summary(root: Path) -> dict:
    """把 assertions.json 的结果并入合规结论。

    文档与实现不符出现过三次，靠人读抓不住；这里让"SKILL 里每条绝对断言"的机检结果
    直接决定合规是否通过——断言清单失败，整包就不通过，没有"文档这么说但代码没做"的灰色地带。
    """
    p = root / "assertions.json"
    if not p.exists():
        return {"ok": False, "detail": "缺 assertions.json，先跑 python scripts/assertions_check.py"}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "detail": f"assertions.json 不可解析: {exc!r}"}
    failed = data.get("failed") or []
    return {
        "ok": not failed,
        "total": data.get("total"),
        "failed_ids": failed,
        "source": "assertions.json ← scripts/assertions_check.py",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="提交包合规检查")
    parser.add_argument("--root", default=str(Path(__file__).resolve().parent.parent))
    parser.add_argument("--report", default=None)
    parser.add_argument("--include-generated", action="store_true")
    args = parser.parse_args()

    root = Path(args.root)
    report_path = Path(args.report) if args.report else root / "compliance.json"
    included, excluded = collect(root, args.include_generated)

    # 自指问题：报告要写"包内 50 个文件、共 N 字节"，而报告本身就在包里，
    # 写完之后它自己那几个字节又变了。上一版因此出现"报 539653、实测 539646"
    # 这种 7 字节对不上。改法是把本报告从计数里摘出去，并显式记下摘了哪一个，
    # 让读者能自己加回来：包内总数 = 本报告计数 + 1 个 compliance.json。
    self_rel = None
    try:
        self_rel = report_path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        self_rel = report_path.name
    before = len(included)
    included = [
        p for p in included
        if Path(str(p)).as_posix() != self_rel and Path(str(p)).name != report_path.name
    ]
    if len(included) == before:
        # 兜底：路径写法不一致时按文件名摘，宁可少算一个也要避免"报的数与实测的数差几字节"
        included = [p for p in included if Path(str(p)).name != "compliance.json"]

    binary_files = []
    non_text_extension = []
    secrets = []
    total_bytes = 0
    oversize = []
    details = []

    for rel in included:
        path = root / rel
        size = path.stat().st_size
        total_bytes += size
        if size > MAX_FILE_BYTES:
            oversize.append({"file": str(rel), "bytes": size})
        head = path.read_bytes()[:8192]
        is_binary = b"\x00" in head
        if path.suffix.lower() not in TEXT_EXT:
            non_text_extension.append(str(rel))
        try:
            text = path.read_text(encoding="utf-8")
            utf8_ok = True
        except UnicodeDecodeError:
            utf8_ok = False
            text = path.read_bytes().decode("utf-8", errors="replace")
        if is_binary:
            binary_files.append(str(rel))
        for pattern, label in SECRET_PATTERNS:
            if pattern.search(text):
                secrets.append({"file": str(rel), "pattern": label})
        details.append({"file": str(rel), "bytes": size, "utf8": utf8_ok})

    link_files = [str(rel) for rel in included if (root / rel).is_symlink()]
    skill_info = check_frontmatter(root)
    doc_sync = declaration_consistency(root)

    checks = {
        "file_count": {"value": len(included), "limit": MAX_FILES, "ok": len(included) <= MAX_FILES},
        "largest_file": {
            "value": max((d["bytes"] for d in details), default=0),
            "limit": MAX_FILE_BYTES,
            "ok": not oversize,
        },
        "total_bytes": {"value": total_bytes, "limit": MAX_TOTAL_BYTES, "ok": total_bytes <= MAX_TOTAL_BYTES},
        "utf8_text_only": {"ok": not binary_files and not non_text_extension, "binary": binary_files, "unexpected_ext": non_text_extension},
        "no_symlink": {"ok": not link_files, "links": link_files},
        "no_credentials": {"ok": not secrets, "hits": secrets},
        "skill_frontmatter": {"ok": skill_info.get("valid", False), "detail": skill_info},
        "doc_matches_code": {"ok": not doc_sync["issues"], "checked_scripts": doc_sync["checked"], "issues": doc_sync["issues"]},
        "assertions": _assertions_summary(root),
    }

    report = {
        "root": ".",
        "package_version": _package_version(root),
        "include_generated": args.include_generated,
        "included_files": len(included),
        "self_report_excluded": self_rel,
        "self_report_note": "计数不含本报告自身；包内文件总数 = included_files + 1",
        "excluded_generated_files": len(excluded),
        "excluded_sample": [str(p) for p in excluded[:10]],
        "checks": checks,
        "status": "pass" if all(item.get("ok") for item in checks.values()) else "fail",
        "files": details,
    }

    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        json.dumps(
            {
                "status": report["status"],
                "files": len(included),
                "total_bytes": total_bytes,
                "failed": [k for k, v in checks.items() if not v.get("ok")],
            },
            ensure_ascii=False,
        )
    )
    return 0 if report["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())