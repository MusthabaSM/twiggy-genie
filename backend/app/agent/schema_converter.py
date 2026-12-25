"""Convert discovered MCP tool JSON Schemas into Gemini-compatible function declarations.

Keeps the MCP server's generated Pydantic JSON Schema as the single source of truth.
Zero google.genai imports live here so conversion stays provider-testable and isolated.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.agent.contracts import ToolSchemaSpec
from app.agent.errors import SchemaConversionError

# Keywords permitted inside Gemini FunctionDeclaration.parameters_json_schema.
_SUPPORTED_KEYWORDS: frozenset[str] = frozenset(
    {
        "type",
        "format",
        "description",
        "enum",
        "properties",
        "required",
        "items",
        "minimum",
        "maximum",
        "minItems",
        "maxItems",
        "minLength",
        "maxLength",
        "pattern",
    }
)
_METADATA_ONLY_KEYWORDS: frozenset[str] = frozenset(
    {
        "$defs",
        "$schema",
        "$id",
        "additionalProperties",
        "title",
        "default",
        "examples",
    }
)


@dataclass(frozen=True, slots=True)
class ConversionReport:
    """Converted Gemini function declaration plus explicit lossiness/drop transparency."""

    name: str
    description: str
    parameters_json_schema: dict[str, Any]
    dropped_keywords: tuple[str, ...] = field(default_factory=tuple)
    notes: tuple[str, ...] = field(default_factory=tuple)

    def as_declaration_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "parameters_json_schema": self.parameters_json_schema,
        }


def _resolve_ref(ref: str, defs: dict[str, Any]) -> dict[str, Any]:
    prefix = "#/$defs/"
    if not ref.startswith(prefix):
        raise SchemaConversionError(
            f"Unsupported JSON Schema reference '{ref}'.",
            details={"ref": ref},
        )
    key = ref[len(prefix) :]
    if key not in defs:
        raise SchemaConversionError(
            f"Unresolved JSON Schema definition '{key}'.",
            details={"ref": ref},
        )
    target = defs[key]
    if not isinstance(target, dict):
        raise SchemaConversionError(
            f"Definition '{key}' must be a JSON object.",
            details={"ref": ref},
        )
    return target


def _collapse_decimal_union(branches: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Detect Pydantic v2 Decimal JSON Schema (anyOf number | pattern string) cleanly."""
    types = {b.get("type") for b in branches}
    if types == {"number", "string"}:
        str_branch = next(b for b in branches if b.get("type") == "string")
        collapsed: dict[str, Any] = {"type": "string"}
        if "pattern" in str_branch:
            collapsed["pattern"] = str_branch["pattern"]
        return collapsed
    return None


def _apply_json_schema_nullability(schema: dict[str, Any]) -> dict[str, Any]:
    """Encode nullability using JSON Schema 2020-12 / OpenAPI 3.1 syntax."""
    out = dict(schema)
    raw_type = out.get("type")
    if isinstance(raw_type, str):
        if raw_type != "null":
            out["type"] = [raw_type, "null"]
    elif isinstance(raw_type, list):
        if "null" not in raw_type:
            out["type"] = [*raw_type, "null"]
    else:
        return {"anyOf": [out, {"type": "null"}]}
    if isinstance(out.get("enum"), list) and None not in out["enum"]:
        out["enum"] = [*out["enum"], None]
    return out


def _convert_node(
    node: dict[str, Any],
    *,
    defs: dict[str, Any],
    seen_refs: frozenset[str],
    dropped: set[str],
    notes: list[str],
    path: str,
) -> dict[str, Any]:
    if not isinstance(node, dict):
        raise SchemaConversionError(f"Schema node at '{path}' must be an object.")

    # Resolve $ref first while preserving sibling annotations (description, default, etc.).
    working = dict(node)
    ref = working.pop("$ref", None)
    if ref is not None:
        if ref in seen_refs:
            raise SchemaConversionError(
                f"Cyclic JSON Schema reference detected at '{path}'.",
                details={"ref": ref},
            )
        target = _resolve_ref(ref, defs)
        merged = dict(target)
        merged.update(working)
        return _convert_node(
            merged,
            defs=defs,
            seen_refs=seen_refs | {ref},
            dropped=dropped,
            notes=notes,
            path=path,
        )

    result: dict[str, Any] = {}
    description = working.get("description")
    if isinstance(description, str) and description:
        result["description"] = description

    # Handle nullable and union (anyOf / oneOf) constructs produced by Pydantic v2.
    union_key = "anyOf" if "anyOf" in working else ("oneOf" if "oneOf" in working else None)
    if union_key is not None:
        raw_branches = working.pop(union_key)
        if not isinstance(raw_branches, list) or not raw_branches:
            raise SchemaConversionError(f"Invalid '{union_key}' at '{path}'.")
        non_null = [
            b for b in raw_branches if not (isinstance(b, dict) and b.get("type") == "null")
        ]
        is_nullable = len(non_null) < len(raw_branches)
        if len(non_null) == 1:
            inner = _convert_node(
                non_null[0],
                defs=defs,
                seen_refs=seen_refs,
                dropped=dropped,
                notes=notes,
                path=path,
            )
            inner.update({k: v for k, v in result.items() if k not in inner})
            result = inner
        else:
            decimal_branch = _collapse_decimal_union(non_null)
            if decimal_branch is not None:
                result.update(decimal_branch)
                notes.append(f"{path}: Decimal union normalized to exact string format.")
            else:
                # Choose first concrete branch conservatively while recording lossiness.
                chosen = _convert_node(
                    non_null[0],
                    defs=defs,
                    seen_refs=seen_refs,
                    dropped=dropped,
                    notes=notes,
                    path=path,
                )
                chosen.update({k: v for k, v in result.items() if k not in chosen})
                result = chosen
                dropped.add(union_key)
                notes.append(f"{path}: multi-branch {union_key} narrowed to first branch.")
        if is_nullable:
            result = _apply_json_schema_nullability(result)

    for key, val in working.items():
        if key in {"description"}:
            continue
        if key in _METADATA_ONLY_KEYWORDS:
            if key not in {"$defs", "$schema", "$id", "title"}:
                dropped.add(key)
            continue
        if key == "properties":
            if not isinstance(val, dict):
                raise SchemaConversionError(f"'properties' must be an object at '{path}'.")
            result["properties"] = {
                prop_name: _convert_node(
                    prop_schema,
                    defs=defs,
                    seen_refs=seen_refs,
                    dropped=dropped,
                    notes=notes,
                    path=f"{path}.{prop_name}",
                )
                for prop_name, prop_schema in val.items()
            }
        elif key == "items":
            if isinstance(val, dict):
                result["items"] = _convert_node(
                    val,
                    defs=defs,
                    seen_refs=seen_refs,
                    dropped=dropped,
                    notes=notes,
                    path=f"{path}[]",
                )
            else:
                dropped.add("items")
                notes.append(f"{path}: non-object items schema dropped.")
        elif key == "required":
            if isinstance(val, list):
                result["required"] = [str(item) for item in val]
        elif key == "type":
            if isinstance(val, str):
                result["type"] = val
            elif isinstance(val, list):
                non_null_types = [t for t in val if t != "null"]
                if non_null_types:
                    result["type"] = (
                        [*non_null_types, "null"] if "null" in val else non_null_types[0]
                    )
                    if len(non_null_types) > 1:
                        notes.append(f"{path}: union type list narrowed to {non_null_types[0]}.")
                        result["type"] = (
                            [non_null_types[0], "null"] if "null" in val else non_null_types[0]
                        )
                elif "null" in val:
                    result["type"] = "null"
        elif key in _SUPPORTED_KEYWORDS:
            result[key] = val
        else:
            dropped.add(key)
            notes.append(
                f"{path}: unsupported keyword '{key}' dropped (MCP validates server-side)."
            )

    # Enforce object default when properties are present without an explicit type.
    if "properties" in result and "type" not in result:
        result["type"] = "object"
    return result


def mcp_tool_to_gemini_schema(tool: ToolSchemaSpec) -> ConversionReport:
    """Convert one MCP ToolSchemaSpec into a Gemini FunctionDeclaration schema report."""
    raw = tool.input_schema
    if not isinstance(raw, dict):
        raise SchemaConversionError(f"Tool '{tool.name}' has non-object input_schema.")
    defs = raw.get("$defs") if isinstance(raw.get("$defs"), dict) else {}
    dropped: set[str] = set()
    notes: list[str] = []
    converted = _convert_node(
        raw,
        defs=defs,
        seen_refs=frozenset(),
        dropped=dropped,
        notes=notes,
        path=tool.name,
    )
    if converted.get("type") != "object":
        converted["type"] = "object"
    if "properties" not in converted:
        converted["properties"] = {}
    # Filter required to keys that exist in properties to avoid invalid declarations.
    if "required" in converted:
        props = converted["properties"]
        converted["required"] = [k for k in converted["required"] if k in props]
        if not converted["required"]:
            converted.pop("required", None)

    return ConversionReport(
        name=tool.name,
        description=tool.description,
        parameters_json_schema=converted,
        dropped_keywords=tuple(sorted(dropped)),
        notes=tuple(notes),
    )
