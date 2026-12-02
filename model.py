"""Deadline-bounded Chat Completions with provider tool signatures kept intact."""

import asyncio
import os
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import httpx


class ContextFull(Exception):
    pass


class ModelError(Exception):
    pass


def retry_delay(header, fallback):
    try:
        return max(0, float(header))
    except (TypeError, ValueError):
        try:
            return max(
                0,
                (
                    parsedate_to_datetime(header) - datetime.now(timezone.utc)
                ).total_seconds(),
            )
        except (TypeError, ValueError, OverflowError):
            return fallback


class Model:
    def __init__(self, session, client):
        self.session = session
        self.client = client
        self.name = os.environ["MODEL_NAME"]
        base = os.environ.get("MODEL_BASE_URL") or os.environ["OPENAI_BASE_URL"]
        self.url = base.rstrip("/") + "/chat/completions"
        self.key = os.environ.get("MODEL_API_KEY") or os.environ["OPENAI_API_KEY"]
        self.claude = "claude" in self.name.lower()
        self.reasoning = (
            self.claude
            or "gemini" in self.name.lower()
            or "gpt-oss" in self.name.lower()
        )

    async def turn(self, messages, tools, deadline, effort):
        payload = {
            "model": self.name,
            "messages": messages,
            "tools": tools,
            "max_tokens": 24576,
            "stream": False,
        }
        if self.reasoning:
            payload["reasoning_effort"] = (
                "max" if self.claude and effort == "high" else effort
            )
        if self.claude:
            marked = list(messages)
            for i in (0, len(marked) - 1):
                body = marked[i]["content"]
                if isinstance(body, str) and body:
                    marked[i] = {
                        **marked[i],
                        "content": [
                            {
                                "type": "text",
                                "text": body,
                                "cache_control": {"type": "ephemeral"},
                            }
                        ],
                    }
            payload["messages"] = marked
        async with asyncio.timeout_at(deadline):
            for attempt in range(7):
                delay = min(45, 2**attempt)
                try:
                    response = await self.client.post(
                        self.url,
                        json=payload,
                        headers={"Authorization": "Bearer " + self.key},
                        timeout=min(1550, max(1, deadline - time.monotonic())),
                    )
                except httpx.TransportError:
                    if attempt == 6:
                        raise ModelError("model transport failed") from None
                else:
                    status = response.status_code
                    if status == 400 and any(
                        k in response.text.lower()
                        for k in (
                            "context length",
                            "context_length",
                            "context window",
                            "prompt is too long",
                            "input token count",
                        )
                    ):
                        raise ContextFull()
                    if (
                        status == 400
                        and "reasoning_effort" in payload
                        and "reasoning_effort" in response.text
                    ):
                        del payload["reasoning_effort"]
                        continue
                    if status == 200:
                        try:
                            data = response.json()
                            choice = data["choices"][0]
                            message = choice["message"]
                            finish = choice.get("finish_reason")
                            if not isinstance(message, dict) or not finish:
                                raise ValueError("incomplete generation")
                        except (ValueError, TypeError, KeyError, IndexError):
                            if attempt == 6:
                                raise ModelError("incomplete model response") from None
                        else:
                            usage = data.get("usage") or {}
                            await self.session.usage(
                                self.name,
                                usage.get("prompt_tokens"),
                                usage.get("completion_tokens"),
                                (usage.get("prompt_tokens_details") or {}).get(
                                    "cached_tokens"
                                ),
                            )
                            return message, finish, usage.get("prompt_tokens") or 0
                    elif status in {408, 429} or status >= 500:
                        delay = retry_delay(response.headers.get("Retry-After"), delay)
                    else:
                        raise ModelError(f"model HTTP {status}")
                if attempt < 6:
                    await asyncio.sleep(delay)
            raise ModelError("model retry limit reached")
