"""Model adapter. Everything provider-specific lives here, so the rest of the harness
only sees: add_user_text / step / add_tool_results / generate_json.

This implementation uses Google's Gemini API through the `google-genai` SDK
(generate_content with manual function calling). To support another provider,
write a class with the same methods.
"""

import json
import os
from dataclasses import dataclass, field

from google import genai
from google.genai import types

DEFAULT_MODEL = os.environ.get("SYSDESIGN_MODEL", "gemini-4-carbon")


@dataclass
class ToolCall:
    id: str | None
    name: str
    args: dict


@dataclass
class Turn:
    text: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    finish_reason: str = ""
    blocked: bool = False  # safety block / empty response: nothing to continue from


def make_client() -> genai.Client:
    """Reads GEMINI_API_KEY or GOOGLE_API_KEY. Raises ValueError if neither is set."""
    return genai.Client()


class GeminiChat:
    """One conversation with manual function calling.

    Thought signatures: Gemini 3+ attaches signatures to function-call parts and rejects the next
    request if they're missing. We append the model's `content` to history UNCHANGED, which keeps them.
    """

    def __init__(self, client: genai.Client, model: str, system: str, tools: list[dict]):
        self.client = client
        self.model = model
        self.history: list[types.Content] = []
        self.usage = {"input_tokens": 0, "output_tokens": 0, "cached_tokens": 0, "calls": 0}
        self.config = types.GenerateContentConfig(
            system_instruction=system,
            tools=[types.Tool(function_declarations=[
                types.FunctionDeclaration(name=t["name"], description=t["description"],
                                          parameters_json_schema=t["parameters"])
                for t in tools
            ])],
            # We run the tools ourselves (approval gates, logging, gating rules).
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        )

    # -- history --

    def add_user_text(self, text: str) -> None:
        last = self.history[-1] if self.history else None
        if last is not None and last.role == "user":
            # e.g. the loop stopped right after tool results: extend that turn rather than
            # sending two user turns in a row.
            last.parts.append(types.Part(text=text))
        else:
            self.history.append(types.Content(role="user", parts=[types.Part(text=text)]))

    def add_tool_results(self, results: list[tuple[ToolCall, str, bool]]) -> None:
        # All responses for one model turn go in ONE user turn, in the same order as the calls.
        parts = [
            types.Part(function_response=types.FunctionResponse(
                id=call.id, name=call.name,
                response={"error": output} if is_error else {"output": output},
            ))
            for call, output, is_error in results
        ]
        self.history.append(types.Content(role="user", parts=parts))

    def snapshot(self) -> int:
        return len(self.history)

    def restore(self, n: int) -> None:
        del self.history[n:]

    # -- calls --

    def step(self) -> Turn:
        resp = self.client.models.generate_content(model=self.model, contents=self.history, config=self.config)
        _add_usage(self.usage, resp)
        if not resp.candidates:
            reason = getattr(resp.prompt_feedback, "block_reason", None)
            return Turn(text="", finish_reason=str(reason or "NO_CANDIDATES"), blocked=True)

        cand = resp.candidates[0]
        finish = cand.finish_reason.name if cand.finish_reason else ""
        if cand.content is None or not cand.content.parts:
            return Turn(text="", finish_reason=finish or "EMPTY", blocked=True)

        self.history.append(cand.content)  # unchanged: preserves thought signatures
        text = "".join(p.text for p in cand.content.parts if p.text and not p.thought)
        calls = [ToolCall(id=p.function_call.id, name=p.function_call.name, args=dict(p.function_call.args or {}))
                 for p in cand.content.parts if p.function_call]
        return Turn(text=text, tool_calls=calls, finish_reason=finish)


def _add_usage(usage: dict, resp) -> None:
    meta = getattr(resp, "usage_metadata", None)
    usage["calls"] += 1
    if meta is None:
        return
    usage["input_tokens"] += meta.prompt_token_count or 0
    usage["output_tokens"] += (meta.candidates_token_count or 0) + (getattr(meta, "thoughts_token_count", 0) or 0)
    usage["cached_tokens"] += getattr(meta, "cached_content_token_count", 0) or 0


def generate_json(client: genai.Client, model: str, system: str, prompt: str, schema: dict,
                  usage: dict | None = None) -> dict:
    """One-shot structured output: the response is JSON matching `schema`."""
    resp = client.models.generate_content(
        model=model,
        contents=prompt,
        config=types.GenerateContentConfig(
            system_instruction=system,
            response_mime_type="application/json",
            response_json_schema=schema,
        ),
    )
    if usage is not None:
        _add_usage(usage, resp)
    return json.loads(resp.text)
