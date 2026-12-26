"""Tool schemas that Gemini will actually accept.

Google's function-calling Schema has no `additionalProperties` field, and it
refuses an object type whose `properties` map is empty. Either one makes the
API reject the *whole* request, so one no-argument skill would break every
turn. These tests pin the trimming — and pin that Claude and OpenAI keep
receiving their schemas untouched.
"""

from __future__ import annotations

import copy

import pytest

from jarvis.config.settings import Settings
from jarvis.llm.base import ToolSpec
from jarvis.llm.litellm_provider import (
    _tool_to_wire,
    gemini_safe_parameters,
    is_gemini_model,
)
from jarvis.skills.base import no_params
from jarvis.skills.registry import build_registry


@pytest.mark.parametrize(
    "model",
    ["gemini/gemini-flash-latest", "gemini-2.0-flash", "vertex_ai/gemini-pro", "GEMINI/x"],
)
def test_gemini_models_are_recognised(model):
    assert is_gemini_model(model)


@pytest.mark.parametrize(
    "model", ["claude-sonnet-4-5", "gpt-4o", "ollama/llama3.1", "", None]
)
def test_other_models_are_left_alone(model):
    assert not is_gemini_model(model)


def test_a_no_argument_skill_sends_no_parameters_at_all():
    """`no_params()` is both things Gemini rejects at once."""
    schema = no_params()
    assert schema == {"type": "object", "properties": {}, "additionalProperties": False}
    assert gemini_safe_parameters(schema) is None

    wire = _tool_to_wire(ToolSpec("get_time", "the time", schema), gemini=True)
    assert "parameters" not in wire["function"]
    assert wire["function"]["name"] == "get_time"


def test_additional_properties_is_stripped_but_the_arguments_survive():
    schema = {
        "type": "object",
        "properties": {"city": {"type": "string", "description": "Where"}},
        "required": ["city"],
        "additionalProperties": False,
    }
    safe = gemini_safe_parameters(schema)
    assert "additionalProperties" not in safe
    assert safe["properties"] == {"city": {"type": "string", "description": "Where"}}
    assert safe["required"] == ["city"]


def test_unsupported_keys_are_stripped_at_every_depth():
    schema = {
        "type": "object",
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "properties": {
            "nested": {
                "type": "object",
                "additionalProperties": False,
                "properties": {"deep": {"type": "string"}},
            },
            "items": {"type": "array", "items": {"type": "object", "$ref": "#/x"}},
        },
    }
    safe = gemini_safe_parameters(schema)
    rendered = repr(safe)
    for banned in ("additionalProperties", "$schema", "$ref"):
        assert banned not in rendered
    # The structure itself is intact.
    assert safe["properties"]["nested"]["properties"]["deep"] == {"type": "string"}


def test_trimming_never_mutates_the_registry_copy():
    """These dicts are reused every turn; editing one in place would corrupt
    the schema for Claude and OpenAI too."""
    schema = {
        "type": "object",
        "properties": {"a": {"type": "string"}},
        "additionalProperties": False,
    }
    before = copy.deepcopy(schema)
    gemini_safe_parameters(schema)
    assert schema == before


def test_non_gemini_models_get_their_schema_verbatim():
    schema = no_params()
    wire = _tool_to_wire(ToolSpec("get_time", "the time", schema), gemini=False)
    assert wire["function"]["parameters"] == schema
    assert wire["function"]["parameters"]["additionalProperties"] is False


def test_every_shipped_tool_is_acceptable_to_gemini():
    """The real check: all 18 skills, as the registry builds them."""
    specs = build_registry(Settings()).tool_specs()
    assert len(specs) >= 15

    for spec in specs:
        wire = _tool_to_wire(spec, gemini=True)["function"]
        parameters = wire.get("parameters")
        if parameters is None:
            continue
        rendered = repr(parameters)
        assert "additionalProperties" not in rendered, spec.name
        assert not (
            parameters.get("type") == "object" and not parameters.get("properties")
        ), spec.name

    # And the no-argument ones really do lose their parameters.
    bare = [
        s.name for s in specs if _tool_to_wire(s, gemini=True)["function"].get("parameters") is None
    ]
    assert "get_time" in bare and "list_notes" in bare
