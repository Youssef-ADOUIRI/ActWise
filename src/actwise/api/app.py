"""The API wired to the real pipelines: `make serve`, or uvicorn actwise.api.app:app.

Reads .env: the LLM providers (serving profile: fast failover), ACTWISE_API_KEY,
MAX_DAILY_REQUESTS, the Sheets register when GSHEETS_SA_JSON is set (step 11), and
LANGSMITH_TRACING (step 12, decision 012). Each request logs one JSON line to stderr.
Only the local profile exists so far: the cloud one needs the
ONNX embedder of step 9 and the Qdrant index of step 13.
"""

from __future__ import annotations

import logging
import os

from dotenv import load_dotenv

from actwise.agent.classifier import ClassifyOutcome, ai_act_articles, classify
from actwise.api.main import DAILY_CAP, create_app
from actwise.generation.context import MAX_REFERENCES, ParagraphContext
from actwise.generation.prompts import load_prompt
from actwise.generation.rag import RagPipeline
from actwise.generation.rewrite import REWRITE_PROMPT
from actwise.integrations.sheets import SheetsRegister
from actwise.llm.factory import SERVING, build_llm
from actwise.observability.events import events
from actwise.observability.tracing import (
    ask_outputs,
    classify_outputs,
    no_inputs,
    traceable,
    untraced,
)
from actwise.retrieval.passages import paragraph_passages
from actwise.retrieval.systems import SERVED, SYSTEMS

ANSWER_PROMPT = "answer.v3"  # v2 without the legal-advice sentence it copied (decision 010)

logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
logging.getLogger("actwise").setLevel(logging.INFO)
json_lines = logging.StreamHandler()  # the bare JSON, so Cloud Logging parses it
json_lines.setFormatter(logging.Formatter("%(message)s"))
events.addHandler(json_lines)
events.propagate = False
load_dotenv()  # .env fills in what the environment doesn't set
if (profile := os.environ.get("PROFILE") or "local") != "local":
    raise RuntimeError(f"PROFILE={profile} is not wired yet: use local (cloud: steps 9 and 13)")

llm = build_llm(os.environ, SERVING)
retriever = SYSTEMS[SERVED].build()
retriever.search("warm-up", 1)  # load the embedder now, not during the first request
paragraphs = paragraph_passages()
# Whole paragraphs and the units they name; a refusal is retried with rewritten queries
context = ParagraphContext(paragraphs, max_references=MAX_REFERENCES)  # decision 010
pipeline = RagPipeline(
    llm, retriever.search, load_prompt(ANSWER_PROMPT), context, load_prompt(REWRITE_PROMPT)
)
articles = ai_act_articles(paragraphs)

# Traced when LANGSMITH_TRACING=true: inputs and outputs redacted (decision 012)
ask = traceable("ask", os.environ, process_outputs=ask_outputs)(pipeline.ask)


@traceable("classify", os.environ, process_inputs=no_inputs, process_outputs=classify_outputs)
def classify_request(description: str, deadline: float) -> ClassifyOutcome:
    """The classifier, with no model call traced under it: the description is never sent."""
    with untraced():
        return classify(llm, retriever.search, articles, description, deadline=deadline)


app = create_app(
    ask=ask,
    classify=classify_request,
    search=retriever.search,
    register=SheetsRegister.from_env(os.environ),
    api_key=os.environ.get("ACTWISE_API_KEY") or None,
    daily_cap=int(os.environ.get("MAX_DAILY_REQUESTS") or DAILY_CAP),
)
