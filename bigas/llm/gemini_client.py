from __future__ import annotations

import base64
import json
import logging
import warnings
from typing import Any, Dict, List, Optional, Tuple

# Suppress FutureWarnings from Google libs (e.g. Python 3.10 EOL) when using Gemini
warnings.filterwarnings("ignore", category=FutureWarning, module="google.api_core")
try:
    warnings.filterwarnings("ignore", category=FutureWarning, module="google.generativeai")
    import google.generativeai as genai  # type: ignore
    try:
        from google.generativeai.types import HarmCategory, HarmBlockThreshold  # type: ignore
        _SAFETY_BLOCK_NONE = [
            {"category": HarmCategory.HARM_CATEGORY_HARASSMENT, "threshold": HarmBlockThreshold.BLOCK_NONE},
            {"category": HarmCategory.HARM_CATEGORY_HATE_SPEECH, "threshold": HarmBlockThreshold.BLOCK_NONE},
            {"category": HarmCategory.HARM_CATEGORY_SEXUALLY_EXPLICIT, "threshold": HarmBlockThreshold.BLOCK_NONE},
            {"category": HarmCategory.HARM_CATEGORY_DANGEROUS_CONTENT, "threshold": HarmBlockThreshold.BLOCK_NONE},
        ]
    except (ImportError, AttributeError):
        _SAFETY_BLOCK_NONE = [
            {"category": "HARM_CATEGORY_HARASSMENT", "threshold": "BLOCK_NONE"},
            {"category": "HARM_CATEGORY_HATE_SPEECH", "threshold": "BLOCK_NONE"},
            {"category": "HARM_CATEGORY_SEXUALLY_EXPLICIT", "threshold": "BLOCK_NONE"},
            {"category": "HARM_CATEGORY_DANGEROUS_CONTENT", "threshold": "BLOCK_NONE"},
        ]
except ImportError:  # pragma: no cover - optional dependency
    genai = None  # type: ignore
    _SAFETY_BLOCK_NONE = []

from bigas.llm.client import LLMClient
from bigas.llm.completion import LLMCompletion, ToolCall
from bigas.llm.limits import supports_temperature, uses_gemini_thinking_level
from bigas.llm.usage import TokenUsage, usage_from_mapping

logger = logging.getLogger(__name__)


def _usage_from_gemini_response(response: Any) -> TokenUsage:
    meta = getattr(response, "usage_metadata", None)
    if meta is None:
        return TokenUsage()
    if isinstance(meta, dict):
        return usage_from_mapping(meta)
    # Collect both snake_case and camelCase attributes — usage_from_mapping handles key resolution.
    raw = {
        "prompt_token_count": getattr(meta, "prompt_token_count", None),
        "candidates_token_count": getattr(meta, "candidates_token_count", None),
        "thoughts_token_count": getattr(meta, "thoughts_token_count", None),
        "total_token_count": getattr(meta, "total_token_count", None),
        "promptTokenCount": getattr(meta, "promptTokenCount", None),
        "candidatesTokenCount": getattr(meta, "candidatesTokenCount", None),
        "thoughtsTokenCount": getattr(meta, "thoughtsTokenCount", None),
        "totalTokenCount": getattr(meta, "totalTokenCount", None),
        "cached_content_token_count": getattr(meta, "cached_content_token_count", None),
        "cachedContentTokenCount": getattr(meta, "cachedContentTokenCount", None),
    }
    return usage_from_mapping(raw)


def _as_plain(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dict):
        return {str(k): _as_plain(v) for k, v in value.items()}
    if (
        hasattr(value, "__iter__")
        and not isinstance(value, (dict, str))
        and not hasattr(value, "items")
    ):
        return [_as_plain(v) for v in value]
    try:
        return {str(k): _as_plain(v) for k, v in dict(value).items()}
    except Exception:
        return str(value)


_GEMINI_SCHEMA_KEEP = frozenset(
    {"type", "description", "properties", "required", "enum", "items"}
)


def is_malformed_function_call(value: Any) -> bool:
    """True when Gemini failed to emit a valid function call (SDK or finish_reason)."""
    text = str(value or "")
    return "MALFORMED_FUNCTION_CALL" in text.upper()


def _gemini_tool_config(tool_choice: Any) -> Optional[Dict[str, Any]]:
    """Map OpenAI-style tool_choice to Gemini function_calling_config."""
    if tool_choice in (None, "auto"):
        return None
    if tool_choice in ("required", "any"):
        return {"function_calling_config": {"mode": "ANY"}}
    if tool_choice == "none":
        return {"function_calling_config": {"mode": "NONE"}}
    name = ""
    if isinstance(tool_choice, dict):
        fn = tool_choice.get("function") if isinstance(tool_choice.get("function"), dict) else {}
        name = str((fn or {}).get("name") or tool_choice.get("name") or "").strip()
    if not name:
        return None
    return {
        "function_calling_config": {
            "mode": "ANY",
            "allowed_function_names": [name],
        }
    }


def _gemini_safe_schema(params: Any) -> Dict[str, Any]:
    """Strip JSON Schema keywords Gemini function calling cannot parse."""
    if not isinstance(params, dict):
        return {"type": "object", "properties": {}}
    if "$ref" in params:
        return {"type": "object", "properties": {}}
    if "properties" not in params:
        for alt_key in ("anyOf", "oneOf", "allOf"):
            alts = params.get(alt_key)
            if isinstance(alts, list):
                for alt in alts:
                    if isinstance(alt, dict) and (alt.get("type") == "object" or "properties" in alt):
                        return _gemini_safe_schema(alt)
                if alts and isinstance(alts[0], dict):
                    return _gemini_safe_schema(alts[0])
    out: Dict[str, Any] = {}
    raw_type = params.get("type")
    if isinstance(raw_type, list):
        non_null = [t for t in raw_type if t != "null"]
        raw_type = non_null[0] if non_null else "string"
    if isinstance(raw_type, str) and raw_type:
        out["type"] = raw_type
    elif "properties" in params:
        out["type"] = "object"
    desc = params.get("description")
    if isinstance(desc, str) and desc.strip():
        out["description"] = desc.strip()[:1024]
    if "enum" in params and isinstance(params["enum"], list):
        out["enum"] = params["enum"]
    if isinstance(params.get("properties"), dict):
        out["type"] = out.get("type") or "object"
        out["properties"] = {
            str(key): _gemini_safe_schema(value)
            for key, value in params["properties"].items()
        }
    if isinstance(params.get("required"), list):
        names = [str(n) for n in params["required"] if n]
        if names:
            out["required"] = names
    items = params.get("items")
    if isinstance(items, dict):
        out["type"] = out.get("type") or "array"
        out["items"] = _gemini_safe_schema(items)
    if not out:
        return {"type": "object", "properties": {}}
    return {k: v for k, v in out.items() if k in _GEMINI_SCHEMA_KEEP or k == "enum"}


def _openai_tools_to_gemini_decls(tools: Optional[List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    decls: List[Dict[str, Any]] = []
    for tool in tools or []:
        fn = tool.get("function") if isinstance(tool.get("function"), dict) else tool
        name = str((fn or {}).get("name") or "").strip()
        if not name:
            continue
        params = (fn or {}).get("parameters") or {"type": "object", "properties": {}}
        if not isinstance(params, dict):
            params = {"type": "object", "properties": {}}
        decls.append(
            {
                "name": name,
                "description": str((fn or {}).get("description") or "")[:1024],
                "parameters": _gemini_safe_schema(params),
            }
        )
    return decls


def _normalize_thought_signature(value: Any) -> Optional[str]:
    """Opaque Gemini thought signature as a non-empty string (base64 if bytes).

    Only bytes, bytearray, and str are accepted. Other types (dicts, mocks)
    would stringify into garbage and get echoed to the API.
    """
    if isinstance(value, (bytes, bytearray)):
        encoded = base64.b64encode(bytes(value)).decode("ascii")
        return encoded or None
    if isinstance(value, str):
        text = value.strip()
        return text or None
    return None


def _thought_signature_for_sdk(signature: str) -> Any:
    """Bytes for an SDK Part, or the original string when it is not base64.

    ``Part.thought_signature`` is ``bytes``. google-genai's pydantic model
    UTF-8-encodes ``str`` in ``validate_python`` (base64 applies only to JSON),
    which double-encodes a signature and Gemini 3+ rejects it. proto-plus
    accepts raw bytes as-is. Strings that are not standard base64 stay strings.
    """
    padded = signature + "=" * (-len(signature) % 4)
    try:
        decoded = base64.b64decode(padded, validate=True)
    except ValueError:
        return signature
    return decoded or signature


def gemini_contents_from_messages(
    messages: List[Dict[str, Any]],
) -> Tuple[Optional[str], List[Dict[str, Any]]]:
    """Split system text and convert chat+tool turns into Gemini contents."""
    system_parts: List[str] = []
    contents: List[Dict[str, Any]] = []
    for message in messages:
        role = (message.get("role") or "user").lower()
        content = message.get("content")
        text = content.strip() if isinstance(content, str) else (str(content).strip() if content else "")
        if role == "system":
            if text:
                system_parts.append(text)
            continue
        if role == "assistant":
            parts: List[Dict[str, Any]] = []
            if text:
                parts.append({"text": text})
            for raw_call in message.get("tool_calls") or []:
                fn = raw_call.get("function") if isinstance(raw_call.get("function"), dict) else raw_call
                name = str((fn or {}).get("name") or raw_call.get("name") or "").strip()
                args = (fn or {}).get("arguments") if isinstance(fn, dict) else raw_call.get("arguments")
                if isinstance(args, str):
                    try:
                        args = json.loads(args or "{}")
                    except json.JSONDecodeError:
                        args = {}
                if not isinstance(args, dict):
                    args = {}
                if name:
                    part: Dict[str, Any] = {"function_call": {"name": name, "args": args}}
                    # Gemini 3+ requires the Part-level thought_signature on echoed
                    # functionCall turns; omitting it returns HTTP 400.
                    signature = _normalize_thought_signature(
                        raw_call.get("thought_signature")
                        if isinstance(raw_call, dict)
                        else None
                    )
                    if signature:
                        part["thought_signature"] = _thought_signature_for_sdk(signature)
                    parts.append(part)
            if parts:
                contents.append({"role": "model", "parts": parts})
            continue
        if role == "tool":
            name = str(message.get("name") or "tool").strip() or "tool"
            function_response = {
                "function_response": {
                    "name": name,
                    "response": {"result": text},
                }
            }
            if (
                contents
                and contents[-1].get("role") == "user"
                and any(
                    isinstance(part, dict) and "function_response" in part
                    for part in contents[-1].get("parts") or []
                )
            ):
                contents[-1]["parts"].append(function_response)
            else:
                contents.append({"role": "user", "parts": [function_response]})
            continue
        if text:
            contents.append({"role": "user", "parts": [{"text": text}]})
    system_instruction = "\n\n".join(system_parts) if system_parts else None
    return system_instruction, contents


def _send_payload(content: Dict[str, Any]) -> Any:
    parts = content.get("parts") or []
    if (
        len(parts) == 1
        and isinstance(parts[0], dict)
        and set(parts[0].keys()) == {"text"}
        and isinstance(parts[0].get("text"), str)
    ):
        return parts[0]["text"]
    return parts


def _part_function_call(part: Any) -> Optional[Any]:
    try:
        if isinstance(part, dict):
            return part.get("function_call") or part.get("functionCall")
        return getattr(part, "function_call", None) or getattr(part, "functionCall", None)
    except Exception:
        return None


def _part_text(part: Any) -> Optional[str]:
    try:
        if isinstance(part, dict):
            text = part.get("text")
        else:
            text = getattr(part, "text", None)
    except Exception:
        return None
    if isinstance(text, str) and text.strip():
        return text.strip()
    return None


def _part_thought_signature(part: Any) -> Optional[str]:
    """Read thought_signature from a Gemini Part (snake or camel case)."""
    try:
        if isinstance(part, dict):
            raw = part.get("thought_signature")
            if raw is None:
                raw = part.get("thoughtSignature")
        else:
            raw = getattr(part, "thought_signature", None)
            if raw is None:
                raw = getattr(part, "thoughtSignature", None)
    except Exception:
        return None
    return _normalize_thought_signature(raw)


def tool_calls_from_gemini_parts(parts: Any) -> Tuple[str, Tuple[ToolCall, ...]]:
    text_parts: List[str] = []
    calls: List[ToolCall] = []
    for index, part in enumerate(parts or []):
        text = _part_text(part)
        if text:
            text_parts.append(text)
        raw = _part_function_call(part)
        if not raw:
            continue
        name = str(
            raw.get("name") if isinstance(raw, dict) else getattr(raw, "name", "") or ""
        ).strip()
        if not name:
            continue
        args = raw.get("args") if isinstance(raw, dict) else getattr(raw, "args", None)
        plain = _as_plain(args)
        if not isinstance(plain, dict):
            plain = {}
        calls.append(
            ToolCall(
                id=f"call_{index}_{name}",
                name=name,
                arguments=plain,
                thought_signature=_part_thought_signature(part),
            )
        )
    return "\n".join(text_parts), tuple(calls)


def _finish_reason_str(finish_reason: Any) -> Optional[str]:
    if finish_reason is None:
        return None
    name = getattr(finish_reason, "name", None)
    if isinstance(name, str) and name:
        return name
    return str(finish_reason)


class GeminiLLMClient(LLMClient):
    """
    LLMClient implementation backed by Google's Gemini API.

    This uses the `google-generativeai` package and assumes an API key
    is provided explicitly (no implicit ADC in this helper).
    """

    def __init__(self, *, api_key: str, model: str) -> None:
        if genai is None:
            raise RuntimeError(
                "google-generativeai is not installed. "
                "Add it to requirements to use Gemini."
            )
        genai.configure(api_key=api_key)
        self._model_name = model
        self._model = genai.GenerativeModel(model)

    @property
    def model_name(self) -> str:
        return self._model_name

    def complete(
        self,
        messages: List[Dict[str, str]],
        *,
        max_tokens: Optional[int] = None,
        temperature: Optional[float] = None,
        **kwargs: Any,
    ) -> str:
        return self.complete_detailed(
            messages,
            max_tokens=max_tokens,
            temperature=temperature,
            **kwargs,
        ).text

    def complete_detailed(
        self,
        messages: List[Dict[str, str]],
        *,
        max_tokens: Optional[int] = None,
        temperature: Optional[float] = None,
        **kwargs: Any,
    ) -> LLMCompletion:
        tools = kwargs.pop("tools", None)
        tool_choice = kwargs.pop("tool_choice", None)
        function_decls = _openai_tools_to_gemini_decls(tools if isinstance(tools, list) else None)
        gemini_tools = [{"function_declarations": function_decls}] if function_decls else None
        tool_config = _gemini_tool_config(tool_choice)

        system_instruction, rest = gemini_contents_from_messages(messages)
        if not rest:
            return LLMCompletion(text="", finish_reason=None)

        generation_config: Dict[str, Any] = {}
        if max_tokens is not None:
            generation_config["max_output_tokens"] = max_tokens
        if temperature is not None and supports_temperature(self._model_name):
            generation_config["temperature"] = temperature
        # Cap thinking so long reviews keep budget for visible text. Gemini thinking
        # models share max_output_tokens between thinking + answer.
        # Gemini 4 uses thinking_level (LOW/MEDIUM/HIGH/XHIGH); thinking_budget
        # returns HTTP 400 on those models.
        thinking_level = kwargs.pop("thinking_level", None)
        thinking_budget = kwargs.pop("thinking_budget", None)
        level = str(thinking_level or "").strip().upper()
        if level and uses_gemini_thinking_level(self._model_name):
            generation_config["thinking_config"] = {"thinking_level": level}
        elif thinking_budget is not None:
            try:
                generation_config["thinking_config"] = {
                    "thinking_budget": int(thinking_budget),
                }
            except (TypeError, ValueError):
                logger.warning("Ignoring invalid thinking_budget=%r", thinking_budget)
        extra_cfg = kwargs.pop("generation_config", None)
        if isinstance(extra_cfg, dict):
            generation_config.update(extra_cfg)
        gen_cfg = generation_config if generation_config else None

        # OpenAI-style timeout= is not a generate_content() kwarg. Gemini takes
        # request_options={"timeout": seconds} instead.
        timeout = kwargs.pop("timeout", None)
        request_options = kwargs.pop("request_options", None)
        if timeout is not None:
            if not isinstance(request_options, dict):
                request_options = {}
            else:
                request_options = dict(request_options)
            request_options["timeout"] = timeout

        model_kwargs: Dict[str, Any] = {}
        if system_instruction:
            model_kwargs["system_instruction"] = system_instruction
        if gemini_tools:
            model_kwargs["tools"] = gemini_tools
        if model_kwargs:
            model = genai.GenerativeModel(self._model_name, **model_kwargs)
        else:
            model = self._model

        def _call(active_model: Any, active_cfg: Any) -> Any:
            call_kwargs = dict(kwargs)
            if request_options is not None:
                call_kwargs["request_options"] = request_options
            if tool_config is not None:
                call_kwargs["tool_config"] = tool_config
            if len(rest) == 1 and rest[0]["role"] == "user":
                return active_model.generate_content(
                    _send_payload(rest[0]),
                    generation_config=active_cfg,
                    safety_settings=_SAFETY_BLOCK_NONE if _SAFETY_BLOCK_NONE else None,
                    **call_kwargs,
                )
            history = rest[:-1]
            chat = active_model.start_chat(history=history)
            return chat.send_message(
                _send_payload(rest[-1]),
                generation_config=active_cfg,
                safety_settings=_SAFETY_BLOCK_NONE if _SAFETY_BLOCK_NONE else None,
                **call_kwargs,
            )

        try:
            response = _call(model, gen_cfg)
        except Exception as exc:
            if is_malformed_function_call(exc):
                logger.warning("Gemini returned MALFORMED_FUNCTION_CALL; treating as empty turn.")
                return LLMCompletion(text="", finish_reason="MALFORMED_FUNCTION_CALL")
            # Retry once without thinking_config if the SDK/model rejects it.
            if "thinking_config" in (generation_config or {}):
                logger.warning(
                    "Gemini call failed with thinking_config; retrying without it.",
                    exc_info=True,
                )
                generation_config.pop("thinking_config", None)
                gen_cfg = generation_config if generation_config else None
                try:
                    response = _call(model, gen_cfg)
                except Exception as retry_exc:
                    if is_malformed_function_call(retry_exc):
                        logger.warning(
                            "Gemini returned MALFORMED_FUNCTION_CALL; treating as empty turn."
                        )
                        return LLMCompletion(text="", finish_reason="MALFORMED_FUNCTION_CALL")
                    logger.error("Gemini API call failed in complete_detailed()", exc_info=True)
                    raise
            else:
                logger.error("Gemini API call failed in complete_detailed()", exc_info=True)
                raise

        try:
            usage = _usage_from_gemini_response(response)
        except Exception:
            usage = TokenUsage()
        try:
            candidates = getattr(response, "candidates", None) or []
            if not candidates:
                return LLMCompletion(text="", finish_reason=None, usage=usage)
            candidate = candidates[0]
            finish_reason = _finish_reason_str(getattr(candidate, "finish_reason", None))
            if is_malformed_function_call(finish_reason):
                logger.warning(
                    "Gemini finish_reason=MALFORMED_FUNCTION_CALL; treating as empty turn."
                )
                return LLMCompletion(
                    text="",
                    finish_reason="MALFORMED_FUNCTION_CALL",
                    usage=usage,
                )

            content = getattr(candidate, "content", None)
            parts = getattr(content, "parts", None) if content else None or []

            text, tool_calls = tool_calls_from_gemini_parts(parts)
            if text or tool_calls:
                return LLMCompletion(
                    text=text,
                    finish_reason=finish_reason,
                    usage=usage,
                    tool_calls=tool_calls,
                )
        except Exception as exc:
            if is_malformed_function_call(exc) or is_malformed_function_call(finish_reason if "finish_reason" in locals() else ""):
                logger.warning(
                    "Gemini MALFORMED_FUNCTION_CALL while reading candidate; treating as empty turn."
                )
                return LLMCompletion(
                    text="",
                    finish_reason="MALFORMED_FUNCTION_CALL",
                    usage=usage,
                )
            raise

        # Fallback: do NOT use response.text / candidate.text — those SDK "quick
        # accessors" raise ValueError when no valid Part exists (e.g. MAX_TOKENS
        # with empty parts). Use to_dict() and collect nested "text" strings only.
        try:
            to_dict = getattr(response, "to_dict", None)
            if callable(to_dict):
                raw = to_dict() or {}

                found: List[str] = []
                stack: List[Any] = [raw]
                while stack and len(found) < 5:
                    cur = stack.pop()
                    if isinstance(cur, dict):
                        for k, v in cur.items():
                            if k == "text" and isinstance(v, str) and v.strip():
                                found.append(v.strip())
                            elif isinstance(v, (dict, list)):
                                stack.append(v)
                    elif isinstance(cur, list):
                        stack.extend(cur)

                if found:
                    logger.warning(
                        "Gemini fallback extracted %d text string(s) from response.to_dict().",
                        len(found),
                    )
                    return LLMCompletion(
                        text="\n".join(found),
                        finish_reason=finish_reason,
                        usage=usage,
                    )
        except Exception:
            pass

        safety_ratings = getattr(candidate, "safety_ratings", None)
        logger.warning(
            "Gemini response had no text parts (finish_reason=%s, safety_ratings=%s).",
            finish_reason,
            safety_ratings,
        )
        return LLMCompletion(text="", finish_reason=finish_reason, usage=usage)

    def complete_multimodal(
        self,
        parts: List[Any],
        *,
        max_tokens: Optional[int] = None,
        temperature: Optional[float] = None,
        **kwargs: Any,
    ) -> LLMCompletion:
        """Vision / mixed-media completion with usage metadata for cost logging."""
        generation_config: Dict[str, Any] = {}
        if max_tokens is not None:
            generation_config["max_output_tokens"] = max_tokens
        if temperature is not None and supports_temperature(self._model_name):
            generation_config["temperature"] = temperature
        gen_cfg = generation_config if generation_config else None
        response = self._model.generate_content(
            parts,
            generation_config=gen_cfg,
            safety_settings=_SAFETY_BLOCK_NONE if _SAFETY_BLOCK_NONE else None,
            **kwargs,
        )
        usage = _usage_from_gemini_response(response)
        try:
            # response.text raises ValueError when the candidate is blocked or
            # has no text parts. getattr only suppresses AttributeError.
            text = (getattr(response, "text", None) or "").strip()
        except (ValueError, AttributeError):
            text = ""
        finish_reason = None
        try:
            cands = getattr(response, "candidates", None) or []
            if cands:
                finish_reason = _finish_reason_str(getattr(cands[0], "finish_reason", None))
        except Exception:
            pass
        return LLMCompletion(text=text, finish_reason=finish_reason, usage=usage)
