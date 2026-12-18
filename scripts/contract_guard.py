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

DEFAULT_STATUS_ENUM = ["ok", "partial", "failed"]

DEFAULT_SCHEMA = {
    "type": "object",
    "required": ["case_id", "status", "outputs", "rows", "columns", "findings", "uncertainties", "schema_declared"],
    "properties": {
        "case_id": {"type": "string"},
        "status": {"type": "string", "enum": list(DEFAULT_STATUS_ENUM)},
        "outputs": {"type": "object"},
        "rows": {"type": "object"},
        "columns": {"type": "array"},
        "findings": {"type": "array"},
        "uncertainties": {"type": "array"},
        "schema_declared": {"type": "array"},
    },
}

# case.json 里只有 required、没有 properties 时也能知道常用字段的类型。
DEFAULT_FIELD_TYPES = {
    "case_id": "string",
    "status": "string",
    "outputs": "object",
    "rows": "object",
    "columns": "array",
    "findings": "array",
    "missing_level_counts": "object",
    "uncertainties": "array",
    "schema_declared": "array",
    "errors": "array",
    "flags": "array",
    "extraction": "object",
}


def _field_type(spec) -> str | None:
    if isinstance(spec, str):
        return spec
    if isinstance(spec, dict):
        return spec.get("type")
    return None


def normalize_contract(contract: dict) -> list[dict]:
    """把两种契约写法归一化成 [{path, type, required, enum}]。

    - fields 列表：按 item.name/type/required/enum 解析；
    - JSON Schema 子集：按 properties/required 递归解析；
    - 即使只有 required 没有 properties，也保留必填约束，类型按字段名补默认。
    """
    rules: list[dict] = []
    if not isinstance(contract, dict):
        return rules

    fields = contract.get("fields")
    if isinstance(fields, list):
        for item in fields:
            if isinstance(item, str):
                name = item
                item = {"name": name, "type": DEFAULT_FIELD_TYPES.get(name), "required": True}
            if not isinstance(item, dict) or not item.get("name"):
                continue
            name = str(item["name"])
            rules.append(
                {
                    "path": name,
                    "type": _field_type(item.get("type")) or DEFAULT_FIELD_TYPES.get(name),
                    "required": bool(item.get("required", True)),
                    "enum": item.get("enum"),
                }
            )
            for sub, sub_spec in (item.get("properties") or {}).items():
                rules.append(
                    {
                        "path": f"{name}.{sub}",
                        "type": _field_type(sub_spec) or DEFAULT_FIELD_TYPES.get(str(sub)),
                        "required": True,
                        "enum": sub_spec.get("enum") if isinstance(sub_spec, dict) else None,
                    }
                )
        return rules

    if contract.get("required_fields") and not contract.get("required"):
        contract = dict(contract)
        contract["required"] = contract["required_fields"]

    def add_rule(node: dict, path: str, required: bool, spec) -> None:
        rules.append(
            {
                "path": path,
                "type": _field_type(spec) or DEFAULT_FIELD_TYPES.get(path.split(".")[-1]),
                "required": required,
                "enum": spec.get("enum") if isinstance(spec, dict) else None,
            }
        )

    def walk(node: dict, prefix: str, inherited_required: list[str] | None = None) -> None:
        props = node.get("properties") or {}
        raw_required = node.get("required", inherited_required or [])
        if not isinstance(raw_required, list):
            raw_required = []
        required = {str(x) for x in raw_required}
        for name in sorted(required - set(props.keys())):
            path = f"{prefix}.{name}" if prefix else name
            add_rule(node, path, True, {"type": DEFAULT_FIELD_TYPES.get(name)})
        for name, spec in props.items():
            path = f"{prefix}.{name}" if prefix else name
            add_rule(node, path, name in required, spec)
            if (
                isinstance(spec, dict)
                and (spec.get("type") == "object" or spec.get("properties") or spec.get("required"))
                and isinstance(spec.get("properties", {}), dict)
            ):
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


def status_enum(rules: list[dict]) -> list[str]:
    """从契约规则里取 status 的合法枚举；缺省回退到统一三值枚举。"""
    for rule in rules:
        if rule.get("path") == "status" and isinstance(rule.get("enum"), list) and rule["enum"]:
            return list(rule["enum"])
    return list(DEFAULT_STATUS_ENUM)


def _placeholder(rule: dict, allowed_status: list[str], failure: bool):
    field = rule.get("path", "").split(".")[-1]
    if field == "status":
        if failure and "failed" in allowed_status:
            return "failed"
        return "failed" if "failed" in allowed_status else (allowed_status[0] if allowed_status else "failed")
    if field == "case_id":
        return ""
    if rule.get("enum"):
        if failure and "failed" in rule["enum"]:
            return "failed"
        return rule["enum"][0]
    kind = rule.get("type")
    if kind == "string":
        return ""
    if kind == "integer":
        return 0
    if kind == "number":
        return 0.0
    if kind == "boolean":
        return False
    if kind == "object":
        return {}
    if kind == "array":
        return []
    return ""


def set_path(obj: dict, dotted: str, value) -> None:
    parts = dotted.split(".")
    cursor = obj
    for part in parts[:-1]:
        nxt = cursor.get(part)
        if not isinstance(nxt, dict):
            nxt = {}
            cursor[part] = nxt
        cursor = nxt
    cursor[parts[-1]] = value


def _type_ok(kind: str | None, value) -> bool:
    expected = TYPE_MAP.get(kind)
    if expected is None:
        return True
    if kind in {"integer", "number"} and isinstance(value, bool):
        return False
    return isinstance(value, expected)


def complete_result(
    result: dict,
    case: dict | None = None,
    contract: dict | None = None,
    failure: bool = False,
) -> dict:
    """按 output_contract 补齐必填字段并统一 status 枚举。

    成功和失败出口都走同一个函数：失败时强制输出契约允许的 failed（从 case.json
    动态读取枚举，不再硬编码），随后按 required/type 填默认值，保证失败也留下
    合法 result.json。新增字段只作为附加信息，不改变主状态语义。
    """
    if not isinstance(result, dict):
        result = {}
    case = case if isinstance(case, dict) else {}
    if contract is None:
        contract = case.get("output_contract") if isinstance(case.get("output_contract"), dict) else None
    if not contract:
        contract = DEFAULT_SCHEMA
    rules = normalize_contract(contract)
    allowed = status_enum(rules)

    if not result.get("case_id"):
        result["case_id"] = str(case.get("case_id") or result.get("case_id") or "unknown")
    current_status = result.get("status")
    if failure:
        result["status"] = "failed" if "failed" in allowed else (
            "fail" if "fail" in allowed else (allowed[0] if allowed else "failed")
        )
    elif current_status not in allowed:
        if current_status in {"fail", "failure", "error"} and "failed" in allowed:
            result["status"] = "failed"
        elif "failed" in allowed:
            result["status"] = "failed"
        elif allowed:
            result["status"] = allowed[0]
        else:
            result["status"] = current_status or "failed"

    for rule in rules:
        if not rule.get("required"):
            continue
        value, present = get_path(result, rule["path"])
        if not present or value is None or not _type_ok(rule.get("type"), value):
            set_path(result, rule["path"], _placeholder(rule, allowed, result.get("status") == "failed"))
    return result


def validate_result(result: dict, case: dict | None = None) -> dict:
    """按 case.output_contract（缺省默认 schema）校验 result.json。"""
    case = case if isinstance(case, dict) else {}
    contract = case.get("output_contract") if isinstance(case.get("output_contract"), dict) else DEFAULT_SCHEMA
    rules = normalize_contract(contract or DEFAULT_SCHEMA)
    report = check(result, rules)
    report["status_enum"] = status_enum(rules)
    return report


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