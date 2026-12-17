"""Unit tests for native LLM tool-calling helpers (no network)."""

from __future__ import annotations

from types import SimpleNamespace

from bigas.llm.completion import LLMCompletion, ToolCall
from bigas.llm.gemini_client import (
    gemini_contents_from_messages,
    tool_calls_from_gemini_parts,
)
from bigas.llm.openai_client import _tool_calls_from_openai_message


def test_openai_parses_tool_calls():
    message = SimpleNamespace(
        tool_calls=[
            SimpleNamespace(
                id="call_1",
                function=SimpleNamespace(
                    name="search_jira",
                    arguments='{"jql":"type = Bug"}',
                ),
            )
        ]
    )
    calls = _tool_calls_from_openai_message(message)
    assert len(calls) == 1
    assert calls[0].name == "search_jira"
    assert calls[0].arguments == {"jql": "type = Bug"}


def test_gemini_contents_roundtrip_tool_turns():
    system, contents = gemini_contents_from_messages(
        [
            {"role": "system", "content": "You are Chief."},
            {"role": "user", "content": "open VFA bugs"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "call_0_search_jira",
                        "type": "function",
                        "function": {
                            "name": "search_jira",
                            "arguments": '{"jql":"project = VFA AND type = Bug"}',
                        },
                    }
                ],
            },
            {
                "role": "tool",
                "tool_call_id": "call_0_search_jira",
                "name": "search_jira",
                "content": "VFA-1 Stripe webhook",
            },
        ]
    )
    assert system == "You are Chief."
    assert contents[0]["role"] == "user"
    assert contents[1]["role"] == "model"
    assert contents[1]["parts"][0]["function_call"]["name"] == "search_jira"
    assert contents[2]["role"] == "user"
    assert contents[2]["parts"][0]["function_response"]["name"] == "search_jira"


def test_gemini_contents_preserves_thought_signature():
    _, contents = gemini_contents_from_messages(
        [
            {"role": "user", "content": "evaluate goal"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "call_1_get_goal",
                        "type": "function",
                        "function": {
                            "name": "get_goal",
                            "arguments": "{}",
                        },
                        "thought_signature": "sig_abc",
                    }
                ],
            },
            {
                "role": "tool",
                "tool_call_id": "call_1_get_goal",
                "name": "get_goal",
                "content": '{"title":"Ship OKR"}',
            },
        ]
    )
    model_part = contents[1]["parts"][0]
    assert model_part["function_call"]["name"] == "get_goal"
    assert model_part["thought_signature"] == "sig_abc"


def test_gemini_parses_function_call_parts():
    text, calls = tool_calls_from_gemini_parts(
        [
            {"text": "Checking Jira."},
            {"function_call": {"name": "search_jira", "args": {"jql": "type = Bug"}}},
        ]
    )
    assert text == "Checking Jira."
    assert len(calls) == 1
    assert calls[0].name == "search_jira"
    assert calls[0].arguments["jql"] == "type = Bug"
    assert calls[0].thought_signature is None


def test_gemini_parses_thought_signature_on_function_call_parts():
    text, calls = tool_calls_from_gemini_parts(
        [
            {
                "functionCall": {"name": "get_goal", "args": {}},
                "thoughtSignature": "sig_from_api",
            },
            {
                "function_call": {"name": "get_evidence", "args": {"limit": 3}},
                "thought_signature": "sig_second",
            },
        ]
    )
    assert text == ""
    assert calls[0].name == "get_goal"
    assert calls[0].thought_signature == "sig_from_api"
    assert calls[1].name == "get_evidence"
    assert calls[1].thought_signature == "sig_second"


def test_gemini_thought_signature_bytes_roundtrip():
    import base64

    raw = b"\x00\x01thought-sig\xff"
    part = SimpleNamespace(
        function_call=SimpleNamespace(name="get_goal", args={"id": "g1"}),
        thought_signature=raw,
    )
    _, calls = tool_calls_from_gemini_parts([part])
    assert len(calls) == 1
    assert calls[0].name == "get_goal"
    assert calls[0].thought_signature == base64.b64encode(raw).decode("ascii")

    _, contents = gemini_contents_from_messages(
        [
            {"role": "user", "content": "evaluate goal"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": calls[0].id,
                        "type": "function",
                        "function": {
                            "name": calls[0].name,
                            "arguments": '{"id": "g1"}',
                        },
                        "thought_signature": calls[0].thought_signature,
                    }
                ],
            },
        ]
    )
    echoed = contents[1]["parts"][0]["thought_signature"]
    assert isinstance(echoed, bytes)
    assert echoed == raw
    assert echoed != calls[0].thought_signature.encode("utf-8")


def test_gemini_thought_signature_rejects_unexpected_types():
    import base64
    from unittest.mock import MagicMock

    from bigas.llm.gemini_client import _normalize_thought_signature

    assert _normalize_thought_signature(None) is None
    assert _normalize_thought_signature(b"") is None
    assert _normalize_thought_signature("  ") is None
    assert _normalize_thought_signature({"oops": True}) is None
    assert _normalize_thought_signature(MagicMock()) is None
    assert _normalize_thought_signature(bytearray(b"ab")) == base64.b64encode(b"ab").decode("ascii")

    _, calls = tool_calls_from_gemini_parts(
        [
            SimpleNamespace(
                function_call=SimpleNamespace(name="get_goal", args={}),
                thought_signature=MagicMock(),
            ),
            {
                "function_call": {"name": "get_evidence", "args": {}},
                "thought_signature": {"not": "a signature"},
            },
        ]
    )
    assert calls[0].thought_signature is None
    assert calls[1].thought_signature is None

    _, contents = gemini_contents_from_messages(
        [
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "function": {"name": "get_goal", "arguments": "{}"},
                        "thought_signature": bytearray(b"ab"),
                    }
                ],
            }
        ]
    )
    assert contents[0]["parts"][0]["thought_signature"] == b"ab"


def test_native_tool_loop_runs_then_answers():
    from bigas.agents.chief_of_staff import _run_native_tool_loop

    calls = []

    class FakeLLM:
        def __init__(self):
            self.turns = 0

        def complete_detailed(self, messages, **kwargs):
            self.turns += 1
            if self.turns == 1:
                return LLMCompletion(
                    text="",
                    tool_calls=(
                        ToolCall(id="c1", name="search_jira", arguments={"jql": "type = Bug"}),
                    ),
                )
            return LLMCompletion(text="One open bug: VFA-1.")

    result = _run_native_tool_loop(
        FakeLLM(),
        [{"role": "user", "content": "open bugs?"}],
        [{"type": "function", "function": {"name": "search_jira", "parameters": {}}}],
        run_tool=lambda name, args: calls.append((name, args)) or "VFA-1 Stripe",
    )
    assert result == "One open bug: VFA-1."
    assert calls == [("search_jira", {"jql": "type = Bug"})]


def test_native_tool_loop_passes_generation_kwargs():
    from bigas.agents.chief_of_staff import _run_native_tool_loop

    seen = []

    class CaptureLLM:
        def complete_detailed(self, messages, **kwargs):
            seen.append(kwargs)
            return LLMCompletion(text="Baseline is 120 sessions.")

    result = _run_native_tool_loop(
        CaptureLLM(),
        [{"role": "user", "content": "how do we get to 1000 sessions?"}],
        [],
        run_tool=lambda name, args: "unused",
        generation_kwargs={"temperature": 0.4, "max_tokens": 16384, "thinking_budget": 8192},
    )
    assert result == "Baseline is 120 sessions."
    assert seen[0]["temperature"] == 0.4
    assert seen[0]["max_tokens"] == 16384
    assert seen[0]["thinking_budget"] == 8192


def test_json_agent_loop_passes_generation_kwargs(monkeypatch):
    from bigas.agents.chief_of_staff import _run_json_agent_loop

    seen = []

    def fake_select(
        agent_id,
        agent_config,
        user_message,
        tools,
        history,
        *,
        user_id=None,
        generation_kwargs=None,
    ):
        seen.append(generation_kwargs)
        return "Strategy complete.", None, None

    monkeypatch.setattr(
        "bigas.agents.chief_of_staff._select_tool_via_llm",
        fake_select,
    )

    result = _run_json_agent_loop(
        agent_id="marketing",
        agent_config={"agent_id": "marketing", "system_prompt_goals": ""},
        user_message="how do we get to 1000 sessions?",
        tools=[],
        history=[],
        run_tool=lambda name, args: "unused",
        generation_kwargs={
            "temperature": 0.4,
            "max_tokens": 16384,
            "thinking_budget": 8192,
        },
    )
    assert result == "Strategy complete."
    assert seen[0]["temperature"] == 0.4
    assert seen[0]["max_tokens"] == 16384
    assert seen[0]["thinking_budget"] == 8192


def test_gemini_safe_schema_strips_unsupported_keywords():
    from bigas.llm.gemini_client import _gemini_safe_schema, _openai_tools_to_gemini_decls

    cleaned = _gemini_safe_schema(
        {
            "$schema": "https://json-schema.org/draft/07/schema",
            "type": "object",
            "additionalProperties": True,
            "properties": {
                "jql": {"type": ["string", "null"], "description": "JQL query"},
            },
            "anyOf": [{"type": "object"}],
        }
    )
    assert "$schema" not in cleaned
    assert "additionalProperties" not in cleaned
    assert cleaned["properties"]["jql"]["type"] == "string"

    decls = _openai_tools_to_gemini_decls(
        [
            {
                "type": "function",
                "function": {
                    "name": "search_jira",
                    "parameters": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {"jql": {"type": "string"}},
                    },
                },
            }
        ]
    )
    assert decls[0]["parameters"]["properties"]["jql"]["type"] == "string"
    assert "additionalProperties" not in decls[0]["parameters"]


def test_is_malformed_function_call():
    from bigas.llm.gemini_client import is_malformed_function_call

    err = 'Error: index: 0 content { parts { text: "" } role: "model" } finish_reason: MALFORMED_FUNCTION_CALL'
    assert is_malformed_function_call(err)
    assert is_malformed_function_call("MALFORMED_FUNCTION_CALL")
    assert not is_malformed_function_call("STOP")


def test_native_tool_loop_falls_back_on_empty_first_turn():
    from bigas.agents.chief_of_staff import _run_native_tool_loop
    from bigas.llm.completion import LLMCompletion

    class EmptyLLM:
        def complete_detailed(self, messages, **kwargs):
            return LLMCompletion(text="", finish_reason="MALFORMED_FUNCTION_CALL")

    assert (
        _run_native_tool_loop(
            EmptyLLM(),
            [{"role": "user", "content": "hi"}],
            [{"type": "function", "function": {"name": "lookup_jira", "parameters": {}}}],
            run_tool=lambda name, args: "nope",
        )
        is None
    )


def test_run_agent_with_tools_swallows_malformed_function_call():
    from unittest.mock import patch

    from bigas.agents.chief_of_staff import _run_agent_with_tools

    class BoomLLM:
        def complete_detailed(self, messages, **kwargs):
            raise ValueError(
                'Error: index: 0 content { parts { text: "" } role: "model" } '
                "finish_reason: MALFORMED_FUNCTION_CALL"
            )

        def complete(self, messages, **kwargs):
            raise ValueError(
                'Error: index: 0 content { parts { text: "" } role: "model" } '
                "finish_reason: MALFORMED_FUNCTION_CALL"
            )

    with patch(
        "bigas.agents.chief_of_staff.get_llm_client",
        lambda feature="chat": (BoomLLM(), "gemini-test"),
    ):
        text = _run_agent_with_tools(
            agent_id="chief",
            agent_config={"system_prompt_goals": ""},
            user_message="Let's discuss ticket GPWW-17",
            tools=[],
            history=[],
            run_tool=lambda name, args: "nope",
        )
    assert "model error" in text.lower()
    assert "MALFORMED_FUNCTION_CALL" not in text


def test_native_tool_loop_falls_back_when_first_turn_fails():
    from bigas.agents.chief_of_staff import _run_native_tool_loop

    class BoomLLM:
        def complete_detailed(self, messages, **kwargs):
            raise RuntimeError("no tools")

    assert (
        _run_native_tool_loop(
            BoomLLM(),
            [{"role": "user", "content": "hi"}],
            [],
            run_tool=lambda name, args: "nope",
        )
        is None
    )


def _fake_gemini_text_response(text: str = "ok"):
    part = SimpleNamespace(text=text, function_call=None)
    candidate = SimpleNamespace(
        finish_reason="STOP",
        content=SimpleNamespace(parts=[part]),
        safety_ratings=None,
    )
    return SimpleNamespace(candidates=[candidate], usage_metadata=None)


def test_complete_multimodal_blocked_text_returns_empty():
    from unittest.mock import MagicMock, patch

    from bigas.llm.gemini_client import GeminiLLMClient

    class _Blocked:
        usage_metadata = None
        candidates = [SimpleNamespace(finish_reason="SAFETY")]

        @property
        def text(self):
            raise ValueError("The Candidate was blocked due to SAFETY")

    model = MagicMock()
    model.generate_content.return_value = _Blocked()

    with patch("bigas.llm.gemini_client.genai") as genai:
        genai.GenerativeModel.return_value = model
        client = GeminiLLMClient(api_key="test-key", model="gemini-test")

    result = client.complete_multimodal(
        ["describe", {"mime_type": "image/png", "data": b"png"}],
        max_tokens=200,
    )
    assert result.text == ""
    assert result.finish_reason == "SAFETY"


def test_gemini_maps_timeout_to_request_options():
    from unittest.mock import MagicMock, patch

    from bigas.llm.gemini_client import GeminiLLMClient

    model = MagicMock()
    model.generate_content.return_value = _fake_gemini_text_response("done")

    with patch("bigas.llm.gemini_client.genai") as genai:
        genai.GenerativeModel.return_value = model
        client = GeminiLLMClient(api_key="test-key", model="gemini-test")

    result = client.complete_detailed(
        [{"role": "user", "content": "analyze this page"}],
        max_tokens=800,
        temperature=0.7,
        timeout=30,
    )

    assert result.text == "done"
    kwargs = model.generate_content.call_args.kwargs
    assert "timeout" not in kwargs
    assert kwargs["request_options"] == {"timeout": 30}
    assert kwargs["generation_config"]["temperature"] == 0.7


def test_gemini_blank_thinking_level_uses_budget_and_gemini_4_keeps_level():
    from unittest.mock import MagicMock, patch

    from bigas.llm.gemini_client import GeminiLLMClient

    def _run(model_name, **extra):
        model = MagicMock()
        model.generate_content.return_value = _fake_gemini_text_response("done")
        with patch("bigas.llm.gemini_client.genai") as genai:
            genai.GenerativeModel.return_value = model
            client = GeminiLLMClient(api_key="test-key", model=model_name)
            client.complete_detailed([{"role": "user", "content": "think"}], **extra)
        return model.generate_content.call_args.kwargs["generation_config"]

    blank = _run("gemini-3.1-pro-preview", thinking_level="  ", thinking_budget=1024)
    assert blank["thinking_config"] == {"thinking_budget": 1024}

    older = _run("gemini-3.1-pro-preview", thinking_level="HIGH", thinking_budget=512)
    assert older["thinking_config"] == {"thinking_budget": 512}

    carbon = _run("gemini-4-carbon", thinking_level="high", thinking_budget=512)
    assert carbon["thinking_config"] == {"thinking_level": "HIGH"}


def test_gemini_4_carbon_omits_temperature():
    from unittest.mock import MagicMock, patch

    from bigas.llm.gemini_client import GeminiLLMClient

    model = MagicMock()
    model.generate_content.return_value = _fake_gemini_text_response("done")

    with patch("bigas.llm.gemini_client.genai") as genai:
        genai.GenerativeModel.return_value = model
        client = GeminiLLMClient(api_key="test-key", model="gemini-4-carbon")

    client.complete_detailed(
        [{"role": "user", "content": "analyze this page"}],
        max_tokens=800,
        temperature=0.2,
    )

    kwargs = model.generate_content.call_args.kwargs
    assert "temperature" not in kwargs["generation_config"]
    assert kwargs["generation_config"]["max_output_tokens"] == 800


def test_gemini_4_argon_omits_temperature():
    from unittest.mock import MagicMock, patch

    from bigas.llm.gemini_client import GeminiLLMClient

    model = MagicMock()
    model.generate_content.return_value = _fake_gemini_text_response("done")

    with patch("bigas.llm.gemini_client.genai") as genai:
        genai.GenerativeModel.return_value = model
        client = GeminiLLMClient(api_key="test-key", model="gemini-4-argon")

    client.complete_detailed(
        [{"role": "user", "content": "analyze this page"}],
        max_tokens=800,
        temperature=0.2,
    )

    kwargs = model.generate_content.call_args.kwargs
    assert "temperature" not in kwargs["generation_config"]
    assert kwargs["generation_config"]["max_output_tokens"] == 800


def test_gemini_maps_tool_choice_to_function_calling_config():
    from unittest.mock import MagicMock, patch

    from bigas.llm.gemini_client import GeminiLLMClient

    model = MagicMock()
    model.generate_content.return_value = _fake_gemini_text_response("done")

    with patch("bigas.llm.gemini_client.genai") as genai:
        genai.GenerativeModel.return_value = model
        client = GeminiLLMClient(api_key="test-key", model="gemini-test")
        client.complete_detailed(
            [{"role": "user", "content": "propose now"}],
            tools=[
                {
                    "type": "function",
                    "function": {
                        "name": "propose_key_results",
                        "description": "Write KRs",
                        "parameters": {"type": "object", "properties": {}},
                    },
                }
            ],
            tool_choice={"type": "function", "function": {"name": "propose_key_results"}},
        )

    kwargs = model.generate_content.call_args.kwargs
    assert kwargs["tool_config"] == {
        "function_calling_config": {
            "mode": "ANY",
            "allowed_function_names": ["propose_key_results"],
        }
    }
