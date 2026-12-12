.PHONY: install lint test ingest splits index index-cloud publish-model eval eval-retrieval eval-answers ablations llm-smoke \
	candidates label-sheet pairs compare eval-classifier serve ui slack mcp deploy

SYSTEM ?= baseline
SPLIT ?= dev
PROMPT ?= answer.v1

install:
	uv sync --extra local
	uv run pre-commit install

lint:
	uv run ruff check .
	uv run ruff format --check .
	uv run mypy src evals frameworks

test:
	uv run pytest --cov=src --cov-fail-under=80

ingest:
	uv run python -m actwise.ingest.build_chunks

splits:
	uv run python -m actwise.evaluation.splits

# BGE-M3 and BM25 into the local Qdrant: docker compose up -d qdrant first (decision 015).
# Vectors come from the embedding cache.
index:
	uv run --extra local python -m actwise.retrieval.index

# Step 9: the int8 MiniLM into Qdrant Cloud (QDRANT_URL, QDRANT_API_KEY in .env), plus
# data/processed/index.npz for the image. The model comes from the Hub at MINILM_HUB.
index-cloud:
	uv run --extra local --extra train python -m actwise.retrieval.index --embedder ft-int8 --npz

# Step 9: the int8 MiniLM and docs/embedder_card.md to the HF Hub (HF_TOKEN with write access).
publish-model:
	uv run --extra local --extra train python evals/publish_model.py

# Retrieval metrics on the golden set. First run downloads the embedder;
# vectors are cached in .cache/embeddings, so an interrupted run resumes.
eval-retrieval:
	uv run --extra local python evals/run_eval.py --system $(SYSTEM) --split $(SPLIT)

# Every row of docs/ablations.md; the reranked run takes minutes on a laptop CPU.
ablations:
	for system in baseline dense bm25 hybrid hybrid-rerank hybrid-binding hybrid-rerank-binding; do \
		uv run --extra local python evals/run_eval.py --system $$system --split $(SPLIT) || exit 1; \
	done

# Retrieval metrics plus an answer per question (PROMPT=plain|answer.v1|answer.v2), scored by
# the judge. Every LLM call is cached in .cache/llm, so a re-run makes no API call.
eval-answers:
	uv run --extra local python evals/run_eval.py --system $(SYSTEM) --split $(SPLIT) --prompt $(PROMPT) --judge

# Risk classifier on the scenarios of SPLIT (agent calls cached in .cache/llm).
eval-classifier:
	uv run --extra local python evals/run_classifier.py --split $(SPLIT)

# Step 6 review files: golden-set candidates, and 60 answers to score by hand.
candidates:
	uv run python evals/make_synthetic.py

label-sheet:
	uv run python evals/make_calibration.py

# Step 9 training pairs from train paragraphs (LLM calls cached in .cache/llm).
pairs:
	uv run python evals/make_pairs.py

eval: eval-retrieval

# One prompt through each LLM provider configured in .env, then through the cached chain.
llm-smoke:
	uv run python -m actwise.llm.smoke

# The API on http://localhost:8000 (try it at /docs). BGE-M3 takes about 2 GB of RAM.
serve:
	uv run --extra local uvicorn actwise.api.app:app --port 8000

# The Streamlit UI; it calls the API at ACTWISE_API_URL, so start `make serve` first.
# Uploads stop at 2 MB, the API's limit, before they are sent.
ui:
	uv run --extra ui streamlit run ui/app.py --server.maxUploadSize 2

# Step 11: the /actwise Slack command (Socket Mode) and the MCP server (stdio; VS Code
# starts it from .vscode/mcp.json). Both call the API, so start `make serve` first.
slack:
	uv run --extra integrations python -m actwise.integrations.slack_bot

mcp:
	uv run --extra integrations python -m actwise.integrations.mcp_server

deploy:
	@echo "TODO step 13: deploy to Cloud Run"

# Step 10: H rebuilt with LlamaIndex and the classifier as a LangGraph rule walk, on dev
# (frameworks/COMPARISON.md). The first run embeds the corpus and calls the model.
compare:
	uv run --extra local --extra frameworks python evals/run_eval.py --system llamaindex-ft --split dev
	uv run --extra local --extra frameworks python evals/run_classifier.py --agent langgraph --split dev
