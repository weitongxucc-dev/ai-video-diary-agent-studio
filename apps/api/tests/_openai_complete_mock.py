from __future__ import annotations

import asyncio
import inspect
import json
from typing import Any

import httpx

from app.assistant.pi_model_catalog import PiCompletionError


def openai_complete_mock(handler):
    """Adapt a legacy OpenAI-compatible MockTransport handler into a fake
    ``pi_complete`` callable.

    Provider tests inject this fake ``complete`` so they keep asserting on the
    OpenAI-compatible request contract (model, messages, tools, sampling params
    and headers) while production providers go through ``pi_complete``. The
    request is rebuilt from the same logical inputs the provider passes to
    ``pi_complete`` and replayed through ``handler``.
    """
    async_handler = inspect.iscoroutinefunction(handler)

    def complete(
        *,
        provider: str,
        base_url: str,
        model: str,
        api_key: str | None = None,
        anonymous_local: bool = False,
        system_prompt: str = "",
        messages: tuple[dict[str, object], ...] = (),
        tools: tuple[dict[str, object], ...] = (),
        tool_choice: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        sampling_params: dict[str, object] | None = None,
        timeout: float = 60.0,
        **_: Any,
    ) -> dict | None:
        payload: dict[str, object] = {
            "model": model,
            "messages": [{"role": "system", "content": system_prompt}, *messages],
        }
        if temperature is not None:
            payload["temperature"] = temperature
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        if tool_choice is not None:
            payload["tool_choice"] = tool_choice
        if tools:
            payload["tools"] = [{"type": "function", "function": {
                "name": tool["name"], "description": tool.get("description", ""),
                "parameters": tool.get("parameters", {}),
            }} for tool in tools]
        if sampling_params:
            payload.update(sampling_params)
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        request = httpx.Request(
            "POST", f"{base_url.rstrip('/')}/chat/completions", headers=headers,
            content=json.dumps(payload, ensure_ascii=False),
            extensions={"timeout": {key: timeout for key in ("connect", "read", "write", "pool")}},
        )
        if async_handler:
            async def send() -> httpx.Response:
                async with asyncio.timeout(timeout):
                    return await handler(request)

            try:
                response = asyncio.run(send())
            except TimeoutError:
                raise PiCompletionError(message="文字模型连接失败。") from None
            except httpx.HTTPError:
                raise PiCompletionError(message="文字模型连接失败。") from None
        else:
            try:
                response = handler(request)
            except httpx.HTTPError:
                raise PiCompletionError(message="文字模型连接失败。") from None
        if response.status_code >= 400:
            raise PiCompletionError(message="文字模型服务拒绝了请求。", http_status=response.status_code)
        try:
            return response.json()
        except ValueError:
            return None

    return complete
