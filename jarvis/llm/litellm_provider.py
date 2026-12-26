"""LiteLLM-backed provider.

LiteLLM exposes a single OpenAI-format API across Claude, OpenAI, Gemini,
Ollama, and local models, and translates one tool schema into each provider's
native function-calling format. ``litellm`` is imported lazily so the package
(and the test suite) work without it installed.

**Gemini needs its tool schemas trimmed first.** Google's function-calling
Schema has no ``additionalProperties`` field and rejects an object type whose
``properties`` map is empty. Either one makes the API reject the *entire*
request rather than the offending tool, so a single no-argument skill would
break every turn. Some LiteLLM versions sanitise this and some do not, so it
is done here where it can be tested, and only for Gemini — Claude and OpenAI
receive their schemas untouched.
"""

from __future__ import annotations

import json
from typing import Any

from .base import LLMProvider, LLMResult, Message, ToolCall, ToolSpec


class LiteLLMProvider(LLMProvider):
    def __init__(self, model: str, temperature: float = 0.7) -> None:
        self.model = model
        self.temperature = temperature

    def complete(
        self, messages: list[Message], tools: list[ToolSpec] | None = None
    ) -> LLMResult:
        try:
            import litellm
        except ImportError as exc:  # pragma: no cover - depends on extras
            raise RuntimeError(
                "The 'litellm' package is required for the litellm provider. "
                "Install it with: pip install 'jarvis-assistant[llm]'"
            ) from exc

        kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": [_to_wire(m) for m in messages],
            "temperature": self.temperature,
        }
        if tools:
            gemini = is_gemini_model(self.model)
            kwargs["tools"] = [_tool_to_wire(t, gemini=gemini) for t in tools]
            kwargs["tool_choice"] = "auto"

        response = litellm.completion(**kwargs)
        return _from_wire(response)


def _to_wire(message: Message) -> dict[str, Any]:
    wire: dict[str, Any] = {"role": message.role}
    if message.content is not None:
        wire["content"] = message.content
    if message.role == "tool":
        wire["tool_call_id"] = message.tool_call_id
        wire["name"] = message.name
    if message.tool_calls:
        wire["content"] = message.content or ""
        wire["tool_calls"] = [
            {
                "id": tc.id,
                "type": "function",
                "function": {
                    "name": tc.name,
                    "arguments": json.dumps(tc.arguments),
                },
            }
            for tc in message.tool_calls
        ]
    return wire


#: Substrings that mark a model as served by Google's function-calling schema.
_GEMINI_MARKERS = ("gemini", "vertex_ai")

#: Keys Google's Schema has no field for. One of these anywhere in the payload
#: makes the API reject the whole request.
_UNSUPPORTED_BY_GEMINI = ("additionalProperties", "$schema", "$defs", "$ref")


def is_gemini_model(model: str) -> bool:
    return any(marker in (model or "").lower() for marker in _GEMINI_MARKERS)


def _without_unsupported(node: Any) -> Any:
    """Copy a JSON schema, dropping keys Gemini has no field for.

    Rebuilt rather than edited in place: these dicts belong to the registry
    and are reused on every turn, so mutating one would quietly corrupt the
    schema for every other provider too.
    """
    if isinstance(node, dict):
        return {
            key: _without_unsupported(value)
            for key, value in node.items()
            if key not in _UNSUPPORTED_BY_GEMINI
        }
    if isinstance(node, list):
        return [_without_unsupported(value) for value in node]
    return node


def gemini_safe_parameters(parameters: dict[str, Any] | None) -> dict[str, Any] | None:
    """Tool parameters Gemini will accept, or ``None`` to send none at all.

    A no-argument skill is declared in OpenAI format as an object with an
    empty ``properties`` map, which Gemini refuses. The right declaration
    there is a function with no parameters, so the key is dropped entirely
    rather than padded with an invented argument.
    """
    if not parameters:
        return None
    cleaned = _without_unsupported(parameters)
    if cleaned.get("type") == "object" and not cleaned.get("properties"):
        return None
    return cleaned


def _tool_to_wire(tool: ToolSpec, *, gemini: bool = False) -> dict[str, Any]:
    function: dict[str, Any] = {
        "name": tool.name,
        "description": tool.description,
    }
    parameters = (
        gemini_safe_parameters(tool.parameters) if gemini else tool.parameters
    )
    if parameters is not None:
        function["parameters"] = parameters
    return {"type": "function", "function": function}


def _from_wire(response: Any) -> LLMResult:
    choice = response.choices[0]
    msg = choice.message
    tool_calls: list[ToolCall] = []
    for tc in getattr(msg, "tool_calls", None) or []:
        raw_args = tc.function.arguments or "{}"
        try:
            args = json.loads(raw_args)
        except (json.JSONDecodeError, TypeError):
            args = {}
        tool_calls.append(ToolCall(id=tc.id, name=tc.function.name, arguments=args))
    return LLMResult(text=msg.content, tool_calls=tool_calls)
