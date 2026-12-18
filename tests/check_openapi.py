"""Standalone offline OpenAPI contract and backward-compatibility checker.

Checks structural validity (unique operationId, resolved $ref pointers,
required X-Hakai-CSRF=1 header on all write operations) and backward
compatibility against a baseline OpenAPI JSON snapshot:
  - removed operations (METHOD + path);
  - parameter removals, optional->required changes, new required parameters,
    and incompatible parameter schema narrowing;
  - request body removals, optional->required changes, removed media types,
    new required request fields, removed request properties, and type/enum narrowing;
  - 2xx response removals, removed media types, removed response properties,
    required->optional response field changes, and incompatible response type widening.

Documented limitations (not statically decidable from OpenAPI schema alone):
  - runtime semantic/business-rule changes not reflected in JSON Schema;
  - combinatorial equivalence of arbitrary nested oneOf/allOf expressions;
  - regex pattern or custom format compatibility nuances.

Usage:
    python tests/check_openapi.py --auto-baseline
    python tests/check_openapi.py --baseline docs/OPENAPI_BE-007_FINAL.json
    python tests/check_openapi.py --spec docs/OPENAPI_BE-007_FINAL.json --auto-baseline
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
from pathlib import Path
from typing import Any

HTTP_METHODS = {"get", "post", "put", "patch", "delete", "head", "options"}
WRITE_METHODS = {"post", "put", "patch", "delete"}
DR003_NULLABLE_DATE_FIELDS = frozenset({"deadline", "planned_start", "planned_end"})
BASELINE_PATTERN = re.compile(
    r"^OPENAPI_BE-(\d+)(?:\.(\d+))?([A-Za-z]*)(?:\.(\d+))?(_FINAL)?\.json$"
)


def resolve_baseline_path(docs_dir: Path = Path("docs")) -> Path | None:
    """Select the newest OPENAPI_BE-*.json snapshot in docs_dir."""
    if not docs_dir.is_dir():
        return None
    candidates: list[tuple[tuple[int, int, str, int, int], Path]] = []
    for path in docs_dir.iterdir():
        if not path.is_file():
            continue
        match = BASELINE_PATTERN.match(path.name)
        if not match:
            continue
        key = (
            int(match.group(1)),
            int(match.group(2) or 0),
            match.group(3),
            int(match.group(4) or 0),
            1 if match.group(5) else 0,
        )
        candidates.append((key, path))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0])
    return candidates[-1][1]


def _resolve_pointer(spec: dict[str, Any], ref: str) -> Any | None:
    if not ref.startswith("#/"):
        return None
    target: Any = spec
    for part in ref[2:].split("/"):
        decoded = part.replace("~1", "/").replace("~0", "~")
        if isinstance(target, dict) and decoded in target:
            target = target[decoded]
        else:
            return None
    return target


def _resolve_node(
    node: Any,
    spec: dict[str, Any],
    visited: frozenset[str] = frozenset(),
) -> tuple[dict[str, Any], frozenset[str]]:
    if not isinstance(node, dict):
        return {}, visited
    ref = node.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/"):
        if ref in visited:
            return {}, visited
        target = _resolve_pointer(spec, ref)
        if isinstance(target, dict):
            return _resolve_node(target, spec, visited | {ref})
        return {}, visited
    return node, visited


def _collect_broken_refs(spec: dict[str, Any]) -> list[str]:
    broken: list[str] = []

    def walk(node: object) -> None:
        if isinstance(node, dict):
            ref = node.get("$ref")
            if isinstance(ref, str) and ref.startswith("#/"):
                if _resolve_pointer(spec, ref) is None:
                    broken.append(ref)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(spec)
    return broken


def _operations(spec: dict[str, Any]) -> dict[tuple[str, str], dict[str, Any]]:
    result: dict[tuple[str, str], dict[str, Any]] = {}
    for path, methods in spec.get("paths", {}).items():
        if not isinstance(methods, dict):
            continue
        for method, operation in methods.items():
            lower = method.lower()
            if lower in HTTP_METHODS and isinstance(operation, dict):
                result[(method.upper(), path)] = operation
    return result


def _schema_types(
    schema: Any, spec: dict[str, Any], visited: frozenset[str] = frozenset()
) -> set[str]:
    resolved, seen = _resolve_node(schema, spec, visited)
    if not resolved:
        return set()
    types: set[str] = set()
    raw_type = resolved.get("type")
    if isinstance(raw_type, str):
        types.add(raw_type)
    elif isinstance(raw_type, list):
        types.update(item for item in raw_type if isinstance(item, str))
    for branch_key in ("anyOf", "oneOf"):
        branches = resolved.get(branch_key)
        if isinstance(branches, list):
            for branch in branches:
                types.update(_schema_types(branch, spec, seen))
    if not types and "properties" in resolved:
        types.add("object")
    if not types and "items" in resolved:
        types.add("array")
    return types


def _unwrap_non_null_object(
    schema: Any, spec: dict[str, Any], visited: frozenset[str] = frozenset()
) -> tuple[dict[str, Any] | None, frozenset[str]]:
    resolved, seen = _resolve_node(schema, spec, visited)
    if not resolved:
        return None, seen
    if "properties" in resolved or resolved.get("type") == "object":
        return resolved, seen
    for branch_key in ("anyOf", "oneOf"):
        branches = resolved.get(branch_key)
        if isinstance(branches, list):
            non_null = []
            for branch in branches:
                br, br_seen = _resolve_node(branch, spec, seen)
                if br and br.get("type") != "null":
                    non_null.append((br, br_seen))
            if len(non_null) == 1:
                return non_null[0]
    return resolved, seen


def _compare_schemas(
    base_schema: Any,
    curr_schema: Any,
    base_spec: dict[str, Any],
    curr_spec: dict[str, Any],
    *,
    direction: str,
    location: str,
    errors: list[str],
    base_seen: frozenset[str] = frozenset(),
    curr_seen: frozenset[str] = frozenset(),
    allow_dr003_nullable_dates: bool = False,
) -> None:
    base_types = _schema_types(base_schema, base_spec, base_seen)
    curr_types = _schema_types(curr_schema, curr_spec, curr_seen)
    if base_types and curr_types:
        if direction == "request" and not base_types.issubset(curr_types):
            errors.append(
                f"Breaking {location}: request type narrowed from "
                f"{sorted(base_types)} to {sorted(curr_types)}"
            )
            return
        if direction == "response" and not curr_types.issubset(base_types):
            leaf = location.rsplit(".", 1)[-1].rstrip("[]")
            if not (
                allow_dr003_nullable_dates
                and leaf in DR003_NULLABLE_DATE_FIELDS
                and base_types == {"string"}
                and curr_types == {"null", "string"}
            ):
                errors.append(
                    f"Breaking {location}: response type widened/changed from "
                    f"{sorted(base_types)} to {sorted(curr_types)}"
                )
                return

    base_obj, next_base_seen = _unwrap_non_null_object(base_schema, base_spec, base_seen)
    curr_obj, next_curr_seen = _unwrap_non_null_object(curr_schema, curr_spec, curr_seen)
    if not base_obj or not curr_obj:
        return

    base_enum = base_obj.get("enum")
    curr_enum = curr_obj.get("enum")
    if isinstance(base_enum, list) and isinstance(curr_enum, list):
        if direction == "request":
            removed_vals = [v for v in base_enum if v not in curr_enum]
            if removed_vals:
                errors.append(f"Breaking {location}: request enum values removed: {removed_vals}")
        else:
            added_vals = [v for v in curr_enum if v not in base_enum]
            if added_vals:
                errors.append(f"Breaking {location}: response enum values added: {added_vals}")

    base_props = base_obj.get("properties")
    curr_props = curr_obj.get("properties")
    if isinstance(base_props, dict) and isinstance(curr_props, dict):
        base_req = set(base_obj.get("required", []))
        curr_req = set(curr_obj.get("required", []))
        if direction == "request":
            for field in sorted(curr_req - base_req):
                errors.append(f"Breaking {location}: added required request field '{field}'")
            for field in sorted(set(base_props) - set(curr_props)):
                errors.append(f"Breaking {location}: removed request property '{field}'")
        else:
            for field in sorted(set(base_props) - set(curr_props)):
                errors.append(f"Breaking {location}: removed response property '{field}'")
            for field in sorted(base_req - curr_req):
                if field in curr_props:
                    errors.append(
                        f"Breaking {location}: required response field '{field}' became optional"
                    )
        for field in sorted(set(base_props) & set(curr_props)):
            _compare_schemas(
                base_props[field],
                curr_props[field],
                base_spec,
                curr_spec,
                direction=direction,
                location=f"{location}.{field}",
                errors=errors,
                base_seen=next_base_seen,
                curr_seen=next_curr_seen,
                allow_dr003_nullable_dates=allow_dr003_nullable_dates,
            )

    if "items" in base_obj and "items" in curr_obj:
        _compare_schemas(
            base_obj["items"],
            curr_obj["items"],
            base_spec,
            curr_spec,
            direction=direction,
            location=f"{location}[]",
            errors=errors,
            base_seen=next_base_seen,
            curr_seen=next_curr_seen,
            allow_dr003_nullable_dates=allow_dr003_nullable_dates,
        )


def _parameters_map(
    operation: dict[str, Any], path_item: dict[str, Any], spec: dict[str, Any]
) -> dict[tuple[str, str], dict[str, Any]]:
    params: dict[tuple[str, str], dict[str, Any]] = {}
    for source in (path_item.get("parameters", []), operation.get("parameters", [])):
        if not isinstance(source, list):
            continue
        for raw in source:
            resolved, _ = _resolve_node(raw, spec)
            loc = resolved.get("in")
            name = resolved.get("name")
            if isinstance(loc, str) and isinstance(name, str):
                params[(loc, name)] = resolved
    return params


def validate_openapi_structure(spec: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Validate structural integrity and CSRF contract of a single OpenAPI spec."""
    errors: list[str] = []
    paths = spec.get("paths", {})
    schemas = spec.get("components", {}).get("schemas", {})
    op_ids: list[str] = []
    csrf_writes = 0
    missing_csrf: list[str] = []
    operations = _operations(spec)

    for (method, path), operation in sorted(operations.items()):
        op_id = operation.get("operationId")
        if not op_id:
            errors.append(f"Missing operationId for {method} {path}")
        else:
            op_ids.append(op_id)
        if method.lower() in WRITE_METHODS:
            path_item = paths.get(path, {})
            params = _parameters_map(operation, path_item, spec)
            csrf_param = params.get(("header", "X-Hakai-CSRF"))
            has_csrf = (
                csrf_param is not None
                and csrf_param.get("required") is True
                and csrf_param.get("schema", {}).get("const") == "1"
            )
            if has_csrf:
                csrf_writes += 1
            else:
                missing_csrf.append(f"{method} {path}")

    if missing_csrf:
        errors.append(f"Write operations without required X-Hakai-CSRF=1: {missing_csrf}")

    duplicate_ids = len(op_ids) - len(set(op_ids))
    if duplicate_ids:
        errors.append(f"Duplicate operationId count: {duplicate_ids}")

    broken_refs = _collect_broken_refs(spec)
    if broken_refs:
        errors.append(f"Unresolved $ref pointers: {broken_refs[:10]}")

    summary = {
        "paths": len(paths),
        "operations": len(operations),
        "schemas": len(schemas),
        "csrf_writes": csrf_writes,
        "broken_refs": len(broken_refs),
        "duplicate_operation_ids": duplicate_ids,
    }
    return summary, errors


def compare_openapi_compatibility(
    baseline: dict[str, Any],
    current: dict[str, Any],
    *,
    allow_dr003_nullable_dates: bool = False,
) -> tuple[dict[str, Any], list[str]]:
    """Check backward compatibility of current OpenAPI spec against baseline."""
    errors: list[str] = []
    base_ops = _operations(baseline)
    curr_ops = _operations(current)

    removed_ops = sorted(f"{m} {p}" for m, p in (set(base_ops) - set(curr_ops)))
    added_ops = sorted(f"{m} {p}" for m, p in (set(curr_ops) - set(base_ops)))
    if removed_ops:
        errors.append(f"Backward-incompatible removed operations: {removed_ops}")

    for key in sorted(set(base_ops) & set(curr_ops)):
        method, path = key
        op_label = f"{method} {path}"
        base_op, curr_op = base_ops[key], curr_ops[key]
        base_path_item = baseline.get("paths", {}).get(path, {})
        curr_path_item = current.get("paths", {}).get(path, {})

        # 1. Parameters
        base_params = _parameters_map(base_op, base_path_item, baseline)
        curr_params = _parameters_map(curr_op, curr_path_item, current)
        for pkey, bparam in sorted(base_params.items()):
            if pkey not in curr_params:
                errors.append(f"Breaking {op_label}: removed parameter {pkey[0]}:{pkey[1]}")
                continue
            cparam = curr_params[pkey]
            if not bparam.get("required", False) and cparam.get("required", False):
                errors.append(f"Breaking {op_label}: parameter {pkey[0]}:{pkey[1]} became required")
            if "schema" in bparam and "schema" in cparam:
                _compare_schemas(
                    bparam["schema"],
                    cparam["schema"],
                    baseline,
                    current,
                    direction="request",
                    location=f"{op_label} param {pkey[0]}:{pkey[1]}",
                    errors=errors,
                )
        for pkey in sorted(set(curr_params) - set(base_params)):
            if curr_params[pkey].get("required", False):
                errors.append(f"Breaking {op_label}: added required parameter {pkey[0]}:{pkey[1]}")

        # 2. Request body
        base_body, _ = _resolve_node(base_op.get("requestBody"), baseline)
        curr_body, _ = _resolve_node(curr_op.get("requestBody"), current)
        if not base_body.get("required", False) and curr_body.get("required", False):
            errors.append(f"Breaking {op_label}: requestBody became required")
        base_req_content = base_body.get("content", {})
        curr_req_content = curr_body.get("content", {})
        if isinstance(base_req_content, dict):
            for media, bmedia in sorted(base_req_content.items()):
                if not isinstance(curr_req_content, dict) or media not in curr_req_content:
                    errors.append(f"Breaking {op_label}: removed request media type '{media}'")
                    continue
                if isinstance(bmedia, dict) and "schema" in bmedia:
                    cmedia = curr_req_content[media]
                    if isinstance(cmedia, dict) and "schema" in cmedia:
                        _compare_schemas(
                            bmedia["schema"],
                            cmedia["schema"],
                            baseline,
                            current,
                            direction="request",
                            location=f"{op_label} request({media})",
                            errors=errors,
                        )

        # 3. 2xx success responses
        base_resps = base_op.get("responses", {})
        curr_resps = curr_op.get("responses", {})
        if isinstance(base_resps, dict):
            for status, raw_bresp in sorted(base_resps.items()):
                if not str(status).startswith("2"):
                    continue
                if not isinstance(curr_resps, dict) or status not in curr_resps:
                    errors.append(f"Breaking {op_label}: removed {status} response")
                    continue
                bresp, _ = _resolve_node(raw_bresp, baseline)
                cresp, _ = _resolve_node(curr_resps[status], current)
                bcontent = bresp.get("content", {})
                ccontent = cresp.get("content", {})
                if isinstance(bcontent, dict):
                    for media, bmedia in sorted(bcontent.items()):
                        if not isinstance(ccontent, dict) or media not in ccontent:
                            errors.append(
                                f"Breaking {op_label}: removed response {status} media '{media}'"
                            )
                            continue
                        if isinstance(bmedia, dict) and "schema" in bmedia:
                            cmedia = ccontent[media]
                            if isinstance(cmedia, dict) and "schema" in cmedia:
                                _compare_schemas(
                                    bmedia["schema"],
                                    cmedia["schema"],
                                    baseline,
                                    current,
                                    direction="response",
                                    location=f"{op_label} response {status}({media})",
                                    errors=errors,
                                    allow_dr003_nullable_dates=allow_dr003_nullable_dates,
                                )

    summary = {
        "baseline_operations": len(base_ops),
        "current_operations": len(curr_ops),
        "removed": removed_ops,
        "added": added_ops,
        "breaking_changes": len(errors),
    }
    return summary, errors


def inspect_openapi_specs(
    current_spec: dict[str, Any],
    baseline_spec: dict[str, Any] | None = None,
    *,
    baseline_label: str | None = None,
    allow_dr003_nullable_dates: bool = False,
) -> tuple[dict[str, Any], list[str]]:
    """Run structural and optional backward-compatibility checks on OpenAPI dicts."""
    summary, errors = validate_openapi_structure(current_spec)
    baseline_summary: dict[str, Any] | None = None
    if baseline_spec is not None:
        baseline_summary, compat_errors = compare_openapi_compatibility(
            baseline_spec,
            current_spec,
            allow_dr003_nullable_dates=allow_dr003_nullable_dates,
        )
        if baseline_label:
            baseline_summary["baseline_file"] = baseline_label
        errors.extend(compat_errors)
    summary["baseline"] = baseline_summary
    return summary, errors


def load_runtime_openapi() -> dict[str, Any]:
    """Load OpenAPI JSON from the FastAPI app in strictly offline mode."""
    import dotenv
    from fastapi.testclient import TestClient

    from backend.config import Settings
    from backend.main import create_app

    dotenv.load_dotenv = lambda *a, **k: False
    with tempfile.TemporaryDirectory() as tmpdir:
        settings = Settings(
            database_path=str(Path(tmpdir) / "openapi-check.sqlite3"),
            ai_disabled=True,
            hako_enabled=False,
            gigachat_free_quota_confirmed=False,
        )
        app = create_app(settings)
        with TestClient(app, base_url="https://testserver") as client:
            response = client.get("/openapi.json")
            if response.status_code != 200:
                raise RuntimeError(f"GET /openapi.json returned HTTP {response.status_code}")
            return response.json()


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate OpenAPI contract and compatibility.")
    parser.add_argument(
        "--spec",
        type=Path,
        default=None,
        help="Optional static OpenAPI JSON file to inspect instead of booting the runtime app.",
    )
    parser.add_argument(
        "--baseline",
        type=Path,
        default=None,
        help="Explicit baseline OpenAPI JSON file for backward-compatibility comparison.",
    )
    parser.add_argument(
        "--auto-baseline",
        action="store_true",
        help="Automatically select the newest docs/OPENAPI_BE-*_FINAL.json baseline.",
    )
    parser.add_argument(
        "--allow-dr003-nullable-dates",
        action="store_true",
        help="Allow DR-003 nullable calendar fields (deadline/planned_start/planned_end).",
    )
    parser.add_argument(
        "--baseline-dir",
        type=Path,
        default=Path("docs"),
        help="Directory searched by --auto-baseline (default: docs).",
    )
    args = parser.parse_args()

    if args.spec is not None:
        current_spec = json.loads(args.spec.read_text(encoding="utf-8"))
    else:
        current_spec = load_runtime_openapi()

    baseline_path = args.baseline
    if baseline_path is None and args.auto_baseline:
        baseline_path = resolve_baseline_path(args.baseline_dir)
        if baseline_path is None:
            print(
                f"ERROR: No OPENAPI_BE-*_FINAL.json found in {args.baseline_dir}", file=sys.stderr
            )
            return 1

    baseline_spec = None
    baseline_label = None
    if baseline_path is not None:
        if not baseline_path.is_file():
            print(f"ERROR: Baseline OpenAPI file not found: {baseline_path}", file=sys.stderr)
            return 1
        baseline_spec = json.loads(baseline_path.read_text(encoding="utf-8"))
        baseline_label = str(baseline_path)

    summary, errors = inspect_openapi_specs(
        current_spec,
        baseline_spec,
        baseline_label=baseline_label,
        allow_dr003_nullable_dates=args.allow_dr003_nullable_dates,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if errors:
        for err in errors:
            print(f"ERROR: {err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
