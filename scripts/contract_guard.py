"""result.json 输出契约校验（contract guard）。

契约来源优先级：
1. case.json 的 output_contract（支持两种写法：fields 列表 / JSON Schema 子集）
2. 无契约时使用内置默认 schema（任务书 3.5：分析结果、质量与复现证据、异常说明三块），
   并额外要求 result.json 自己声明 schema_declared 字段清单。

用法：
    python contract_guard.py --case <case.json> --result <result.json> [--log <path>]

退出码：0 通过；2 缺字段或类型不符；3 契约文件不可解析。
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

TYPE_MAP = {
    "string": str,
    "integer": int,
    "number": (int, float),
    "object": dict,
    "array": list,
    "boolean": bool,
}

DEFAULT_SCHEMA = {
    "type": "object",
    "required": ["case_id", "status", "outputs", "rows", "columns", "findings", "uncertainties", "schema_declared"],
    "properties": {
        "case_id": {"type": "string"},
        "status": {"type": "string", "enum": ["ok", "partial", "fail"]},
        "outputs": {"type": "object"},
        "rows": {"type": "object"},
        "columns": {"type": "array"},
        "findings": {"type": "array"},
        "uncertainties": {"type": "array"},
        "schema_declared": {"type": "array"},
    },
}


def _field_type(spec) -> str:
    if isinstance(spec, str):
        return spec
    if isinstance(spec, dict):
        return spec.get("type", "string")
    return "string"


def normalize_contract(contract: dict) -> list[dict]:
    """把两种契约写法归一化成 [{path, type, required, enum}]。"""
    rules: list[dict] = []

    if "fields" in contract:
        for item in contract["fields"]:
            rules.append(
                {
                    "path": item["name"],
                    "type": _field_type(item.get("type", "string")),
                    "required": bool(item.get("required", True)),
                    "enum": item.get("enum"),
                }
            )
            for sub, sub_spec in (item.get("properties") or {}).items():
                rules.append(
                    {
                        "path": f"{item['name']}.{sub}",
                        "type": _field_type(sub_spec),
                        "required": True,
                        "enum": None,
                    }
                )
        return rules

    def walk(node: dict, prefix: str, inherited_required: list[str]) -> None:
        props = node.get("properties") or {}
        required = node.get("required", inherited_required)
        for name, spec in props.items():
            path = f"{prefix}.{name}" if prefix else name
            rules.append(
                {
                    "path": path,
                    "type": _field_type(spec),
                    "required": name in required,
                    "enum": spec.get("enum") if isinstance(spec, dict) else None,
                }
            )
            if isinstance(spec, dict) and spec.get("type") == "object" and spec.get("properties"):
                walk(spec, path, spec.get("required", []))

    walk(contract, "", [])
    return rules


def get_path(obj, dotted: str):
    cursor = obj
    for part in dotted.split("."):
        if not isinstance(cursor, dict) or part not in cursor:
            return None, False
        cursor = cursor[part]
    return cursor, True


def check(result: dict, rules: list[dict]) -> dict:
    missing: list[str] = []
    type_errors: list[dict] = []
    enum_errors: list[dict] = []

    for rule in rules:
        value, present = get_path(result, rule["path"])
        if not present or value is None:
            if rule["required"]:
                missing.append(rule["path"])
            continue
        expected = TYPE_MAP.get(rule["type"])
        if expected is not None:
            if rule["type"] == "integer" and isinstance(value, bool):
                type_errors.append({"field": rule["path"], "expected": "integer", "actual": "boolean"})
                continue
            if rule["type"] == "number" and isinstance(value, bool):
                type_errors.append({"field": rule["path"], "expected": "number", "actual": "boolean"})
                continue
            if not isinstance(value, expected):
                type_errors.append(
                    {"field": rule["path"], "expected": rule["type"], "actual": type(value).__name__}
                )
                continue
        if rule.get("enum") and value not in rule["enum"]:
            enum_errors.append({"field": rule["path"], "allowed": rule["enum"], "actual": value})

    return {
        "status": "pass" if not (missing or type_errors or enum_errors) else "fail",
        "checked_fields": len(rules),
        "missing_fields": missing,
        "type_errors": type_errors,
        "enum_errors": enum_errors,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="校验 result.json 是否符合输出契约")
    parser.add_argument("--case", required=True, help="case.json 路径；可为不存在路径")
    parser.add_argument("--result", required=True, help="result.json 路径")
    parser.add_argument("--log", default=None, help="校验日志输出路径，默认与 result 同目录")
    args = parser.parse_args()

    case_path = Path(args.case)
    result_path = Path(args.result)
    log_path = Path(args.log) if args.log else result_path.parent / "contract_guard.log"

    if not result_path.exists():
        log_path.write_text("FAIL: result.json 不存在\n", encoding="utf-8")
        print(json.dumps({"status": "fail", "missing_fields": ["<result.json>"]}, ensure_ascii=False))
        return 2

    result = json.loads(result_path.read_text(encoding="utf-8"))
    contract = None
    source = "default_schema"

    if case_path.exists():
        try:
            case = json.loads(case_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            log_path.write_text(f"FAIL: case.json 解析失败 {exc}\n", encoding="utf-8")
            print(json.dumps({"status": "fail", "error": str(exc)}, ensure_ascii=False))
            return 3
        contract = case.get("output_contract")
        if contract:
            source = "case.output_contract"

    if not contract:
        contract = DEFAULT_SCHEMA

    rules = normalize_contract(contract)
    report = check(result, rules)
    report["contract_source"] = source

    lines = [
        f"contract_source={source}",
        f"checked_fields={report['checked_fields']}",
        f"status={report['status']}",
    ]
    if report["missing_fields"]:
        lines.append("missing_fields=" + ",".join(report["missing_fields"]))
    for item in report["type_errors"]:
        lines.append(f"type_error={item['field']}:{item['expected']}!={item['actual']}")
    for item in report["enum_errors"]:
        lines.append(f"enum_error={item['field']}:{item['actual']}")
    log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    (result_path.parent / "contract_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps({"status": report["status"], "missing": len(report["missing_fields"])}, ensure_ascii=False))
    return 0 if report["status"] == "pass" else 2


if __name__ == "__main__":
    raise SystemExit(main())