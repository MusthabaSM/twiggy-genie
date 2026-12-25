"""Verify MCP -> Gemini JSON Schema conversion across all 8 actual MCP tool schemas."""

from __future__ import annotations

import asyncio

import pytest
from google.genai import types as genai_types
from mcp import types as mcp_types

from app.agent.contracts import ALL_MANDATORY_MCP_TOOLS, ToolSchemaSpec
from app.agent.errors import SchemaConversionError
from app.agent.schema_converter import mcp_tool_to_gemini_schema
from app.mcp_server.server import build_server


def _discover_real_tools() -> list[ToolSchemaSpec]:
    server = build_server()
    handler = server.request_handlers[mcp_types.ListToolsRequest]

    async def _run():
        res = await handler(mcp_types.ListToolsRequest())
        return res.root.tools

    tools = asyncio.run(_run())
    return [
        ToolSchemaSpec(
            name=t.name,
            description=t.description or "",
            input_schema=dict(t.inputSchema),
            output_schema=dict(t.outputSchema) if t.outputSchema else None,
        )
        for t in tools
    ]


def test_all_eight_actual_mcp_schemas_convert_and_build_gemini_declarations() -> None:
    specs = _discover_real_tools()
    assert [s.name for s in specs] == list(ALL_MANDATORY_MCP_TOOLS)

    by_name = {}
    for spec in specs:
        report = mcp_tool_to_gemini_schema(spec)
        # Every converted declaration must satisfy google-genai FunctionDeclaration validation.
        decl = genai_types.FunctionDeclaration(**report.as_declaration_dict())
        assert decl.name == spec.name
        assert decl.parameters_json_schema["type"] == "object"
        # Unsupported keywords must be stripped cleanly.
        assert "$defs" not in decl.parameters_json_schema
        assert "additionalProperties" not in decl.parameters_json_schema
        by_name[spec.name] = report

    # place_order must preserve required confirmation_id + uuid format.
    place_schema = by_name["place_order"].parameters_json_schema
    assert place_schema["required"] == ["confirmation_id"]
    assert place_schema["properties"]["confirmation_id"]["type"] == "string"
    assert place_schema["properties"]["confirmation_id"]["format"] == "uuid"
    assert place_schema["properties"]["extra_approval_confirmed"]["type"] == "boolean"
    assert place_schema["properties"]["extra_approval_token"]["type"] == ["string", "null"]

    # add_to_cart preserves mode enum and strict integer quantity bounds.
    cart_props = by_name["add_to_cart"].parameters_json_schema["properties"]
    assert set(cart_props["mode"]["enum"]) == {
        "increment",
        "set",
        "replace",
        "remove",
        "clear",
        "set_constraints",
    }
    assert cart_props["quantity"]["type"] == "integer"
    assert cart_props["quantity"]["minimum"] == 0

    # search_restaurants converts Decimal budget to string + records note transparently.
    search_report = by_name["search_restaurants"]
    search_props = search_report.parameters_json_schema["properties"]
    assert search_props["budget"]["type"] == ["string", "null"]
    assert "diet" in search_props and "enum" in search_props["diet"]
    assert None in search_props["diet"]["enum"]
    assert search_props["exclude_allergens"]["type"] == "array"
    assert any("Decimal" in note for note in search_report.notes)


def test_schema_converter_handles_nested_refs_unsupported_keywords_and_cycles() -> None:
    spec = ToolSchemaSpec(
        name="custom_nested",
        description="Nested schema test.",
        input_schema={
            "$defs": {
                "Item": {
                    "type": "object",
                    "properties": {"id": {"type": "string", "minLength": 1}},
                    "required": ["id"],
                    "x-vendor-flag": True,
                }
            },
            "type": "object",
            "properties": {
                "items": {"type": "array", "items": {"$ref": "#/$defs/Item"}},
                "tag": {"anyOf": [{"type": "string"}, {"type": "null"}]},
            },
            "required": ["items", "nonexistent"],
            "additionalProperties": False,
        },
    )
    report = mcp_tool_to_gemini_schema(spec)
    schema = report.parameters_json_schema
    assert schema["required"] == ["items"]
    assert schema["properties"]["items"]["items"]["properties"]["id"]["minLength"] == 1
    assert schema["properties"]["tag"]["type"] == ["string", "null"]
    assert "x-vendor-flag" in report.dropped_keywords
    assert "additionalProperties" in report.dropped_keywords

    cyclic = ToolSchemaSpec(
        name="cyclic",
        description="Cycle check.",
        input_schema={
            "$defs": {"A": {"$ref": "#/$defs/B"}, "B": {"$ref": "#/$defs/A"}},
            "type": "object",
            "properties": {"root": {"$ref": "#/$defs/A"}},
        },
    )
    with pytest.raises(SchemaConversionError, match="Cyclic"):
        mcp_tool_to_gemini_schema(cyclic)

    bad_ref = ToolSchemaSpec(
        name="bad_ref",
        description="Bad ref.",
        input_schema={
            "type": "object",
            "properties": {"x": {"$ref": "https://evil.example/schema.json"}},
        },
    )
    with pytest.raises(SchemaConversionError, match="Unsupported"):
        mcp_tool_to_gemini_schema(bad_ref)
