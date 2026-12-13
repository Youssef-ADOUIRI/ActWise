# ActWise

![ci](https://github.com/Youssef-ADOUIRI/actwise/actions/workflows/ci.yml/badge.svg)

A demonstration project: ask the EU AI Act and GDPR in English or French and get answers that cite their articles, or classify an AI system into its AI Act risk tier.

## How it works

- **Search:** dense (BGE-M3) and BM25 search, fused in Qdrant; binding articles rank before recitals.
- **Answers:** an LLM answers from the retrieved paragraphs only. Every citation is checked against them, and questions the sources don't cover are refused.
- **Classifier:** an agent assigns the AI Act risk tier and cites the articles behind it.
- **Clients:** a REST API, a Streamlit UI, a Slack command, an MCP server and a Google Sheets register.

## Run it

```bash
cp .env.example .env                       # add at least one LLM key (Gemini or Groq)
make install
docker compose up -d qdrant && make index  # the first run embeds the chunks (~30 min on a CPU)
make serve                                 # the API on http://localhost:8000, try it at /docs
make ui                                    # the UI, in another terminal
```

```bash
curl "localhost:8000/search?q=social+scoring&top_k=3"
curl -X POST localhost:8000/ask -H "Content-Type: application/json" \
  -d '{"question": "Which AI practices are prohibited?", "lang": "en"}'
curl -X POST localhost:8000/classify -H "Content-Type: application/json" \
  -d '{"description": "A bank scores the creditworthiness of people who apply for a loan."}'
```

With `ACTWISE_API_KEY` set, send it in the `X-API-Key` header.

## Tests

```bash
make lint && make test
```

Legal texts from [EUR-Lex](https://eur-lex.europa.eu). Information only, not legal advice.
