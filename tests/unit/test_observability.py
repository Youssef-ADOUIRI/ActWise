import json
import logging
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from actwise.agent.classifier import ClassifyOutcome
from actwise.agent.schemas import Classification
from actwise.generation.rag import AskResult
from actwise.llm.base import LLMResponse
from actwise.llm.factory import OFFLINE, SERVING, build_llm
from actwise.observability import tracing
from actwise.observability.events import MeteredLLM, log_event, note, recording
from tests.unit.toys import ScriptedLLM

ON = {"LANGSMITH_TRACING": "true"}
REPLY = LLMResponse("Banned [AIA-Art5-1].", [], 10, 5, "gemini-test")
ENV = {"GEMINI_API_KEY": "k", "GEMINI_MODEL": "gemini-x", "GROQ_API_KEY": "k", "GROQ_MODEL": "g"}


def answer(*args, **kwargs):
    """The function under trace."""
    return "an answer"


class FakeLangSmith:
    """Records what the tracing module asks of langsmith; sends nothing."""

    def __init__(self):
        """Nothing recorded yet."""
        self.traced, self.clients, self.contexts = [], [], []
        self.wrappers = SimpleNamespace(
            wrap_openai=lambda client, **kw: ("openai-traced", client, kw),
            wrap_anthropic=lambda client, **kw: ("anthropic-traced", client, kw),
        )

    def Client(self, **options):
        """A client, under the name langsmith gives it: records its options."""
        self.clients.append(options)
        return SimpleNamespace(**options)

    def traceable(self, **options):
        """A decorator that records its options and marks the function as traced."""
        self.traced.append(options)
        return lambda function: ("traced", function)

    @contextmanager
    def tracing_context(self, **options):
        """Records the options of each block."""
        self.contexts.append(options)
        yield


@pytest.fixture
def fake(monkeypatch):
    """langsmith replaced by a recorder, and a fresh shared client."""
    langsmith = FakeLangSmith()
    monkeypatch.setattr(tracing, "langsmith", langsmith)
    monkeypatch.setattr(tracing, "wrappers", langsmith.wrappers)
    tracing.client.cache_clear()
    yield langsmith
    tracing.client.cache_clear()


def test_traceable_is_noop_without_langsmith(monkeypatch):
    """Without the package, even with LANGSMITH_TRACING=true, nothing is wrapped or sent."""
    monkeypatch.setattr(tracing, "langsmith", None)
    monkeypatch.setattr(tracing, "wrappers", None)
    sdk_client = object()

    assert tracing.traceable("ask", ON)(answer) is answer
    assert tracing.wrap_sdk_client(sdk_client, "openai", ON) is sdk_client
    with tracing.untraced():
        assert answer() == "an answer"


@pytest.mark.parametrize("env", [{}, {"LANGSMITH_TRACING": "false"}, {"LANGSMITH_TRACING": ""}])
def test_tracing_is_off_unless_the_flag_is_true(fake, env):
    """With the package installed, tracing still needs LANGSMITH_TRACING=true."""
    sdk_client = object()

    assert tracing.traceable("ask", env)(answer) is answer
    assert tracing.wrap_sdk_client(sdk_client, "anthropic", env) is sdk_client
    assert fake.traced == fake.clients == []


def test_runs_go_through_one_redacting_client(fake):
    """Decorated functions and SDK clients share one client that redacts what it sends."""
    traced = tracing.traceable("classify", ON, process_inputs=tracing.no_inputs)(answer)
    wrapped = tracing.wrap_sdk_client("sdk", "openai", ON)

    assert traced == ("traced", answer)
    [options] = fake.traced
    assert options["name"] == "classify" and options["process_inputs"] is tracing.no_inputs
    [client] = fake.clients
    assert client == {"hide_inputs": tracing.redact, "hide_outputs": tracing.redact}
    assert wrapped[:2] == ("openai-traced", "sdk")
    assert wrapped[2]["tracing_extra"]["client"] is options["client"]


def test_untraced_turns_tracing_off(fake):
    """Inside `untraced`, langsmith records nothing, model calls included."""
    with tracing.untraced():
        pass

    assert fake.contexts == [{"enabled": False}]


def test_redact_reaches_nested_strings():
    """Emails and phone numbers are replaced at any depth, other values kept."""
    inputs = {
        "question": "Mail jane.doe@example.com",
        "messages": [{"role": "user", "content": "Call +33 6 12 34 56 78"}],
        "deadline": 12.5,
    }

    assert tracing.redact(inputs) == {
        "question": "Mail [email]",
        "messages": [{"role": "user", "content": "Call [phone]"}],
        "deadline": 12.5,
    }


def test_a_classification_run_sends_no_description():
    """No inputs at all, and outputs without the reasons that paraphrase the description."""
    description = "Our HR tool ranks candidates for Jane Doe's team."
    result = Classification(
        tier="high_risk", reasons=[description], citations=["AIA-Annex3-4"], confidence=0.8
    )
    outcome = ClassifyOutcome(result, steps=3, lookups=2, model="gemini-test")

    outputs = tracing.classify_outputs(outcome)

    assert tracing.no_inputs({"description": description, "deadline": 1.0}) == {}
    assert description not in json.dumps(outputs)
    assert outputs == {
        "tier": "high_risk",
        "confidence": 0.8,
        "citations": ["AIA-Annex3-4"],
        "model": "gemini-test",
        "steps": 3,
        "lookups": 2,
    }


def test_an_ask_run_records_what_it_read():
    """The answer, the refusal reason, the citations, the passage keys and the model."""
    sources = [{"key": "AIA-Art5-1#2@en", "id": "AIA-Art5-1", "label": "x", "text": "y"}]
    result = AskResult("Banned [AIA-Art5-1].", "", ["AIA-Art5-1"], [], sources, REPLY)

    assert tracing.ask_outputs(result) == {
        "answer": "Banned [AIA-Art5-1].",
        "reason": "",
        "citations": ["AIA-Art5-1"],
        "sources": ["AIA-Art5-1#2@en"],
        "retried": False,
        "model": "gemini-test",
    }


def test_serving_traces_the_sdk_clients_and_evals_never_do(fake):
    """With tracing on, the serving profile wraps each SDK client; the offline one doesn't."""
    serving = build_llm(ENV | ON, SERVING).inner.inner.providers
    offline = build_llm(ENV | ON, OFFLINE).inner.inner.providers

    assert [provider.inner.client[0] for provider in serving] == ["openai-traced"] * 2
    assert not isinstance(offline[0].inner.client, tuple)


def test_log_event_is_valid_json(caplog):
    """One JSON object per line, whatever the values: a set or a date becomes text."""
    caplog.set_level(logging.INFO, logger="actwise.events")

    line = log_event("request", path="/ask", status=200, odd={"set"}, note="l'été\nsuivant")

    [record] = caplog.records
    assert record.getMessage() == line and "\n" not in line
    assert json.loads(line) == {
        "severity": "INFO",
        "event": "request",
        "path": "/ask",
        "status": 200,
        "odd": "{'set'}",
        "note": "l'été\nsuivant",
    }


def test_metered_llm_counts_only_inside_a_request():
    """Tokens of each call add up in the request's record; outside a request, nothing breaks."""
    llm = MeteredLLM(ScriptedLLM(REPLY))

    llm.chat([{"role": "user", "content": "outside"}])
    note(ignored=True)
    with recording() as record:
        llm.chat([{"role": "user", "content": "one"}])
        llm.chat([{"role": "user", "content": "two"}])
        note(model="gemini-test")

    assert llm.config == {"provider": "fake", "model": "scripted"}  # the cache key is unchanged
    assert record == {
        "llm_calls": 2,
        "input_tokens": 20,
        "output_tokens": 10,
        "model": "gemini-test",
    }
