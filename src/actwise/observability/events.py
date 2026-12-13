"""One JSON line per API request: route, status, latency, model and the tokens it cost.

The line holds no question and no description, so it can go to any log store as is.
The tokens are those of real provider calls: a reply from the disk cache costs nothing.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from actwise.llm.base import LLM, MAX_TOKENS, LLMResponse, Message, Tool

events = logging.getLogger("actwise.events")

_record: ContextVar[dict[str, Any] | None] = ContextVar("request_record", default=None)


def log_event(event: str, **fields: Any) -> str:
    """Log `event` and `fields` as one JSON object on one line, and return that line.

    `severity` is the field Cloud Logging reads a JSON line's level from (step 13).
    """
    line = json.dumps(
        {"severity": "INFO", "event": event, **fields}, ensure_ascii=False, default=str
    )
    events.info(line)
    return line


@contextmanager
def recording() -> Iterator[dict[str, Any]]:
    """The record of the current request: `note` and `MeteredLLM` add to it.

    The dict is shared, not copied, so it fills in from the worker thread that runs the
    route as well.
    """
    record: dict[str, Any] = {"llm_calls": 0, "input_tokens": 0, "output_tokens": 0}
    token = _record.set(record)
    try:
        yield record
    finally:
        _record.reset(token)


def note(**fields: Any) -> None:
    """Add `fields` to the current request's record; nothing happens outside a request."""
    if (record := _record.get()) is not None:
        record.update(fields)


class MeteredLLM:
    """Adds each reply's tokens to the current request's record."""

    def __init__(self, inner: LLM):
        """Wrap `inner`; its config, and so the cache key, is unchanged."""
        self.inner, self.config = inner, inner.config

    def chat(
        self,
        messages: list[Message],
        tools: list[Tool] | None = None,
        temperature: float | None = None,
        max_tokens: int = MAX_TOKENS,
        deadline: float | None = None,
    ) -> LLMResponse:
        """Ask `inner`, then count the reply against the request being served, if any."""
        response = self.inner.chat(messages, tools, temperature, max_tokens, deadline=deadline)
        if (record := _record.get()) is not None:
            record["llm_calls"] += 1
            record["input_tokens"] += response.input_tokens
            record["output_tokens"] += response.output_tokens
        return response
