"""Optional LangSmith tracing (decision 012).

Nothing is sent unless the `langsmith` package is installed (the `tracing` extra) and
LANGSMITH_TRACING=true. Only the API turns it on: the serving profile wraps the SDK
clients, and app.py traces /ask and /classify. Evals, tests and the load test use other
code paths, so they never use up the free tier's 5,000 traces a month.

Every input and output goes through `redact_pii` before it leaves. A classification sends
no description at all: its run has no inputs and no model calls under it.
"""

from __future__ import annotations

import functools
import importlib
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from typing import Any, TypeVar

from actwise.generation.guardrails import redact_pii

# Imported by name, so mypy types them the same with the extra installed (locally) or not (CI)
langsmith: Any
wrappers: Any
try:
    langsmith = importlib.import_module("langsmith")
    wrappers = importlib.import_module("langsmith.wrappers")
except ImportError:  # the tracing extra is not installed: every helper is a no-op
    langsmith = wrappers = None

F = TypeVar("F", bound=Callable[..., Any])


def enabled(env: Mapping[str, str]) -> bool:
    """True when the package is installed and `env` sets LANGSMITH_TRACING=true."""
    return langsmith is not None and env.get("LANGSMITH_TRACING", "").strip().lower() == "true"


def redact(value: Any) -> Any:
    """`value` with `redact_pii` applied to every string inside it."""
    if isinstance(value, str):
        return redact_pii(value)
    if isinstance(value, Mapping):
        return {key: redact(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [redact(item) for item in value]
    return value


def no_inputs(inputs: Mapping[str, Any]) -> dict[str, Any]:
    """Send none of the inputs: for /classify, whose description may be confidential."""
    return {}


@functools.cache
def client() -> Any:
    """One LangSmith client for every run: it redacts inputs and outputs before sending them."""
    return langsmith.Client(hide_inputs=redact, hide_outputs=redact)


def traceable(
    name: str,
    env: Mapping[str, str],
    process_inputs: Callable[[Mapping[str, Any]], dict[str, Any]] | None = None,
    process_outputs: Callable[[Any], dict[str, Any]] | None = None,
) -> Callable[[F], F]:
    """LangSmith's @traceable, sent through `client()`; the function itself when tracing is off."""

    def decorate(function: F) -> F:
        """Wrap `function` only when tracing is on."""
        if not enabled(env):
            return function
        return langsmith.traceable(  # type: ignore[no-any-return]
            name=name,
            client=client(),
            process_inputs=process_inputs,
            process_outputs=process_outputs,
        )(function)

    return decorate


def wrap_sdk_client(sdk_client: Any, kind: str, env: Mapping[str, str]) -> Any:
    """The OpenAI or Anthropic SDK client, traced when tracing is on; else `sdk_client` itself."""
    if not enabled(env):
        return sdk_client
    wrap = {"openai": wrappers.wrap_openai, "anthropic": wrappers.wrap_anthropic}[kind]
    return wrap(sdk_client, tracing_extra={"client": client()})


@contextmanager
def untraced() -> Iterator[None]:
    """No run is recorded inside this block, model calls included."""
    if langsmith is None:
        yield
        return
    with langsmith.tracing_context(enabled=False):
        yield


def ask_outputs(result: Any) -> dict[str, Any]:
    """What an /ask run records: the answer, why it was refused, what it cited and read."""
    return {
        "answer": result.answer,
        "reason": result.reason,
        "citations": result.citations,
        "sources": [source["key"] for source in result.sources],
        "retried": result.retried,
        "model": result.reply.model if result.reply else None,
    }


def classify_outputs(outcome: Any) -> dict[str, Any]:
    """What a /classify run records: the tier and its citations, never the reasons.

    The reasons paraphrase the description, which is not sent.
    """
    result = outcome.result
    return {
        "tier": result.tier,
        "confidence": result.confidence,
        "citations": result.citations,
        "model": outcome.model,
        "steps": outcome.steps,
        "lookups": outcome.lookups,
    }
