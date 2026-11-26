# Support Agent MVP

Demo support agent for Store Softline: customer chat, catalog/knowledge search,
bounded OpenRouter tool loop, quote drafts and manager takeover.

## Setup

```powershell
python -m pip install -r requirements.txt
Copy-Item .env.example .env
python -m uvicorn app.main:app --reload
```

Open `http://localhost:8000/chat`. The manager workspace is at
`http://localhost:8000/manager`; API endpoints use HTTP Basic authentication
with the password from `MANAGER_PASSWORD` (default: `demo`).

SQLite is the default local database. For PostgreSQL set `DATABASE_URL`, for
example `postgresql+psycopg2://app:app@localhost:5432/support_agent`.

## Data imports

Imports run explicitly and never replace a working catalog on normal startup:

```powershell
python -m app.ingest catalog
python -m app.ingest knowledge
python -m app.ingest examples
```

Set `FEED_URL`, comma-separated `KB_URLS`, and `DIALOG_EXAMPLES_DIR` in `.env`.

## OpenRouter

Set `OPENROUTER_API_KEY`, `OPENROUTER_MODEL`, and optional token rates:

```text
OPENROUTER_API_KEY=...
OPENROUTER_MODEL=provider/model
INPUT_TOKEN_RATE=0
OUTPUT_TOKEN_RATE=0
```

The application masks PII in model-bound history and only exposes validated
application tools to the model. Token usage and a configured estimate are stored
for each model call.

## Tests

```powershell
python -m pytest -q
```

