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
`http://localhost:8000/manager`. The default passwordless mode is for local
development only. Do not expose it publicly.

SQLite is the default local database. For PostgreSQL set `DATABASE_URL`, for
example `postgresql+psycopg2://app:app@localhost:5432/support_agent`.

## Manager access

Local development uses `APP_ENV=development` and `AUTH_MODE=disabled`. Disabled
authentication is rejected in every other environment. For a private pilot,
configure `APP_ENV=production`, `AUTH_MODE=oidc`, and all of the following
values:

```text
OIDC_ISSUER=https://your-identity-provider.example
OIDC_CLIENT_ID=your-client-id
OIDC_CLIENT_SECRET=your-client-secret
OIDC_REDIRECT_URL=https://your-app.example/auth/callback
OIDC_SIGNING_SECRET=<random secret of at least 32 characters>
PILOT_MANAGER_EMAILS=manager1@example.com,manager2@example.com
```

Register the exact redirect URL with the identity provider and set
`PILOT_MANAGER_EMAILS` to the approved manager accounts. The OIDC integration
is provider-agnostic; the pilot is not ready for deployment until a provider
and callback URL have been configured and verified. Keep secrets in the host's
secret store, not in source control.

## Data imports

Imports run explicitly and never replace a working catalog on normal startup:

```powershell
python -m app.ingest catalog
python -m app.ingest knowledge
python -m app.ingest examples
python -m app.ingest refresh
```

Set `FEED_URL`, comma-separated `KB_URLS`, and `DIALOG_EXAMPLES_DIR` in `.env`.
The default catalog feed is `https://store.softline.ru/feeds/Softline.yml.gz`;
default knowledge roots are the Softline Docs root and Store delivery page.
`refresh` records the result for each source and exits non-zero if an import
fails or the knowledge crawl is incomplete. `/health` is liveness; `/ready`
checks database readiness.

See [docs/runbook.md](docs/runbook.md) for container operation, external
scheduling, backup/restore, and pilot deployment prerequisites.

## OpenRouter

Set `OPENROUTER_API_KEY`, `OPENROUTER_MODEL`, and optional token rates:

```text
OPENROUTER_API_KEY=...
OPENROUTER_MODEL=provider/model
OPENROUTER_MAX_OUTPUT_TOKENS=2048
INPUT_TOKEN_RATE=0
OUTPUT_TOKEN_RATE=0
MODEL_RATE_VERSION=unconfigured
```

The application masks PII in model-bound history and only exposes validated
application tools to the model. Token usage and a configured estimate are stored
for each model call. Set the token rates in USD per million tokens and give them
a version label; zero rates are recorded as `unconfigured`, not as free usage.
Each turn allows at most five model requests and caps each completion at the
configured output-token limit.

See [docs/cost-estimate.md](docs/cost-estimate.md) for scenario assumptions and
the current pilot cost estimate.

## Tests

```powershell
python -m pytest -q
```

## Pilot acceptance evidence

| Criterion | Evidence |
|---|---|
| Partner-task fit | The configured catalog and approved support sources are listed above and in [docs/runbook.md](docs/runbook.md). |
| Technical correctness | Import, retrieval, quote, auth, and operational regressions are covered by `tests/test_catalog_import.py`, `tests/test_knowledge_import.py`, `tests/test_search_evidence.py`, `tests/test_quotes.py`, `tests/test_auth.py`, and `tests/test_operations.py`. |
| Pilot readiness | [Dockerfile](Dockerfile), [docs/runbook.md](docs/runbook.md), `/ready`, and the protected manager flow cover deployment operations. |
| Product maturity | [tests/test_chat_routes.py](tests/test_chat_routes.py), [tests/test_manager_routes.py](tests/test_manager_routes.py), and [tests/test_grounded_evaluation.py](tests/test_grounded_evaluation.py) cover citations, safe responses, and handoff behavior. |
| Agent autonomy | [tests/test_agent.py](tests/test_agent.py) and [tests/test_grounded_evaluation.py](tests/test_grounded_evaluation.py) cover bounded tool use, evidence, escalation, and safe quote drafting. |
| Economics | [docs/cost-estimate.md](docs/cost-estimate.md) lists measured telemetry fields, dated model rates, assumptions, and the proposed spend guardrail. |

