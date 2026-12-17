.PHONY: install lint test ingest splits index index-cloud publish-model eval eval-retrieval eval-answers ablations llm-smoke \
	candidates label-sheet pairs compare eval-classifier serve ui slack mcp image push deploy smoke promote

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

# Step 9: the int8 MiniLM into Qdrant Cloud (QDRANT_URL, QDRANT_API_KEY in .env).
# The model comes from the Hub at MINILM_HUB.
index-cloud:
	uv run --extra local --extra train python -m actwise.retrieval.index --embedder ft-int8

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

# Step 13: the Cloud Run image (Dockerfile) and its deploy, the same by hand and in
# .github/workflows/deploy.yml. DEPLOY_FLAGS adds flags, such as --no-traffic --tag candidate.
PROJECT ?= actwise-517423
REGION ?= europe-west1
SERVICE ?= actwise-api
TAG ?= $(shell git rev-parse --short HEAD)
IMAGE ?= $(REGION)-docker.pkg.dev/$(PROJECT)/actwise/api:$(TAG)
SECRETS = GEMINI_API_KEY=gemini-api-key:latest,GROQ_API_KEY=groq-api-key:latest,QDRANT_API_KEY=qdrant-api-key:latest,REGISTER_KEY=register-key:latest,LANGSMITH_API_KEY=langsmith-api-key:latest,ACTWISE_API_KEY=actwise-api-key:latest

# The registry counts compressed layers: the image must stay under 450 MB
image:
	docker build --build-arg APP_VERSION=$(TAG) -t $(IMAGE) .
	@size=$$(docker save $(IMAGE) | gzip | wc -c); \
	echo "$(IMAGE): $$((size / 1000000)) MB compressed (limit 450)"; test $$size -lt 450000000

push:
	gcloud auth configure-docker $(REGION)-docker.pkg.dev --quiet
	docker push $(IMAGE)

# One instance, so the daily cap counts every request (decision 009); runs as the
# service account the register's sheet is shared with
deploy:
	gcloud run deploy $(SERVICE) --image $(IMAGE) --project $(PROJECT) --region $(REGION) \
	  --service-account actwise-register@$(PROJECT).iam.gserviceaccount.com \
	  --min-instances 0 --max-instances 1 --cpu 1 --memory 1Gi --concurrency 8 --timeout 60 \
	  --env-vars-file deploy/env.yaml --set-secrets $(SECRETS) $(DEPLOY_FLAGS)

# The revision tagged candidate: /health reports this commit, /search answers with the key
smoke:
	@url=$$(gcloud run services describe $(SERVICE) --project $(PROJECT) --region $(REGION) \
	  --format=json | jq -r '.status.traffic[] | select(.tag == "candidate") | .url'); \
	key=$$(gcloud secrets versions access latest --secret actwise-api-key --project $(PROJECT)); \
	curl -fsS --retry 3 "$$url/health" | grep -q '"version":"$(TAG)"' \
	&& curl -fsS -H "X-API-Key: $$key" \
	  "$$url/search?q=classification%20rules%20for%20high-risk%20AI%20systems" | grep -q AIA-Art6 \
	&& echo "smoke test passed: $$url"

# All the traffic to the revision the smoke test checked
promote:
	gcloud run services update-traffic $(SERVICE) --project $(PROJECT) --region $(REGION) \
	  --to-tags candidate=100

# Step 10: H rebuilt with LlamaIndex and the classifier as a LangGraph rule walk, on dev
# (frameworks/COMPARISON.md). The first run embeds the corpus and calls the model.
compare:
	uv run --extra local --extra frameworks python evals/run_eval.py --system llamaindex-ft --split dev
	uv run --extra local --extra frameworks python evals/run_classifier.py --agent langgraph --split dev
