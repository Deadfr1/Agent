# Support Agent MVP

Demo support agent for Store Softline: customer chat, catalog/knowledge search,
bounded OpenRouter tool loop, quote drafts and manager takeover.

## Setup

```powershell
python -m pip install -r requirements.txt
Copy-Item .env.example .env
python -m uvicorn app.main:app --reload
```

Open `http://localhost:8000/workspace` to choose between the customer chat at
`http://localhost:8000/chat` and the manager workspace at
`http://localhost:8000/manager`. The default passwordless mode is for local
development only. Do not expose it publicly.

The local database defaults to `sqlite:///./real-data-ui-live.sqlite`, which
contains the full imported product catalog. For PostgreSQL set `DATABASE_URL`,
for example `postgresql+psycopg2://app:app@localhost:5432/support_agent`.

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
The catalog availability flag is not a stock guarantee. Product links and
recommendations are shown only after the official Store page is refreshed and
confirms fresh in-stock evidence, compatibility with the stated device, and
purchase eligibility for the stated buyer type.
`refresh` records the result for each source and exits non-zero if an import
fails or the knowledge crawl is incomplete. `/health` is liveness; `/ready`
checks database readiness.

For the real-data QA workflow, run the app and catalog scheduler in separate
PowerShell terminals with the same database URL. The scheduler imports the
catalog immediately, then repeats every six hours by default:

```powershell
$env:DATABASE_URL = "sqlite:///./real-data-ui-live.sqlite"
python -m uvicorn app.main:app --host 127.0.0.1 --port 8006
```

```powershell
$env:DATABASE_URL = "sqlite:///./real-data-ui-live.sqlite"
$env:CATALOG_REFRESH_INTERVAL_HOURS = "6"
python -m app.ingest schedule
```

See [docs/runbook.md](docs/runbook.md) for container operation, external
scheduling, backup/restore, and pilot deployment prerequisites.

## OpenRouter

Set `OPENROUTER_API_KEY`, `OPENROUTER_MODEL`, and optional token rates. When
OpenRouter requires a proxy, set `OPENROUTER_PROXY` to a SOCKS5 or HTTP proxy
URL in the ignored local `.env` file. Keep its credentials out of source control:

```text
OPENROUTER_API_KEY=...
OPENROUTER_MODEL=qwen/qwen3.8-flash
OPENROUTER_PROXY=socks5://user:password@proxy.example:1080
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

