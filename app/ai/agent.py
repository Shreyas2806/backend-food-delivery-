import asyncio
import json
import re

from app.ai.prompts import SYSTEM_PROMPT
from app.ai.tool_registry import ToolError
from app.core.config import settings
from app.services.grounding_service import validate_plan


async def choose_plan(client, intent, registry, usage):
    messages = [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": intent.value}]
    seen = set()
    # The deadline covers SDK retries and every turn, including the final completion.
    async with asyncio.timeout(settings.llm_timeout_seconds):
        for turn in range(settings.llm_max_tool_rounds + 1):
            options = {}
            if "nemotron-3" in settings.llm_model.lower():
                options["extra_body"] = {"chat_template_kwargs": {"enable_thinking": False}}
            if turn:
                # All mandatory tools have already run. Ask for a layout only.
                options["response_format"] = {"type": "json_object"}
            else:
                options.update(tools=registry.definitions(), tool_choice="required")
            response = await client.chat.completions.create(
                model=settings.llm_model, messages=messages, **options,
                temperature=settings.llm_temperature, max_tokens=settings.llm_max_output_tokens,
            )
            if getattr(response, "model", None) and response.model.lower() != settings.llm_model.lower():
                raise ToolError("MODEL_MISMATCH")
            if response.usage:
                usage["tokens"] = usage.get("tokens", 0) + response.usage.total_tokens
            if not response.choices:
                raise ToolError("LLM_RESPONSE_INVALID")
            choice = response.choices[0]
            message = choice.message
            if not message.tool_calls:
                if not seen or choice.finish_reason != "stop":
                    raise ToolError("LLM_RESPONSE_INVALID")
                return validate_plan(message.content, intent, registry.complete())
            if turn == settings.llm_max_tool_rounds or len(message.tool_calls) > 10:
                raise ToolError("TOOL_LIMIT")
            registry.call("get_order_status")
            calls, results = [], []
            for call in message.tool_calls:
                if (call.type != "function" or call.id in seen
                        or not re.fullmatch(r"[\w.-]{1,128}", call.id)):
                    raise ToolError("LLM_RESPONSE_INVALID")
                seen.add(call.id)
                name = call.function.name
                registry.call(name, call.function.arguments)
                calls.append({"id": call.id, "type": "function", "function": {"name": name, "arguments": "{}"}})
                results.append({"role": "tool", "tool_call_id": call.id,
                                "content": json.dumps(registry.sanitized(name))})
            messages.append({"role": "assistant", "tool_calls": calls})
            messages.extend(results)
            if turn == 0:
                registry.complete()
                requested = {call["function"]["name"] for call in calls}
                extra = {k: registry.sanitized(k) for k in registry.names if k not in requested}
                messages.append({"role": "user", "content": "Remaining verified tool results: " + json.dumps(extra)
                                 + ". Return only JSON with intent " + intent.value
                                 + ", status " + registry.facts.status.status.value
                                 + ', style STATUS_FIRST or ANSWER_FIRST, and include_distance false.'})
