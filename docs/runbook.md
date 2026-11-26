# Support Agent Pilot Runbook

## Access and TLS prerequisites

- Keep `APP_ENV=production` and `AUTH_MODE=oidc`; disabled authentication is
  rejected outside development.
- Configure the selected OIDC issuer, client credentials, an HTTPS callback
  ending in `/auth/callback`, a random `OIDC_SIGNING_SECRET` of at least 32
  characters, and the exact manager email allowlist.
- Register the exact `OIDC_REDIRECT_URL` with the identity provider. Keep all
  credentials in the host's secret store, never in the image or repository.
- Terminate TLS at a maintained reverse proxy and expose the application only
  through that proxy. The proxy must preserve the configured public host and
  route HTTPS requests to the app.
- `/health` is a liveness check. Use `/ready` to verify the database connection.

## Build and run

Build from the repository root:

```powershell
docker build -t support-agent .
```

Provide settings as runtime environment variables or through a secret file
outside the repository and image. For SQLite, mount persistent storage at
`/app/data` and set `DATABASE_URL=sqlite:////app/data/support_agent.db`.
For a pilot, prefer a managed PostgreSQL database and set its URL through the
runtime secret configuration.

The image defaults to `APP_ENV=production` and `AUTH_MODE=oidc`. Supply the
complete OIDC configuration and manager allowlist at runtime; the app must fail
startup if those settings are missing. Do not override these defaults to
disable authentication in a deployed container.

Do not publish the app container directly to the internet. Place the TLS
reverse proxy in front of it and restrict access to the proxy/network boundary.

## External catalog and knowledge refresh

Do not add an in-process scheduler. Configure a host scheduler (for example,
cron, Windows Task Scheduler, or the hosting platform's job scheduler) to run:

```powershell
python -m app.ingest refresh
```

The job must use the same database and source configuration as the web service.
For a container deployment, run the image as a scheduled one-off job with the
same runtime secrets and database network/volume. Use a frequency appropriate
to the source owners' update cadence; verify the feed's actual freshness before
increasing it.

The command records one row per source and returns a non-zero exit code if
either refresh fails or the knowledge crawl is incomplete. Monitor scheduler
exit status/logs and inspect recent records with:

```sql
SELECT source, status, item_count, created_count, updated_count,
       deactivated_count, failed_count, checksum, error_summary,
       started_at, finished_at, duration_ms
FROM ingestion_runs
ORDER BY started_at DESC
LIMIT 20;
```

The catalog checksum is the source feed checksum; the knowledge checksum is
computed from the indexed page and chunk hashes. Error summaries redact URL
credentials and query strings.

Catalog imports commit atomically. Knowledge pages are committed individually;
a failed page keeps its last successful content while other successful pages
may still refresh. On failure, review `error_summary` and scheduler logs,
confirm source connectivity/configuration, then rerun the explicit refresh.
Do not clear imported tables to recover from a failed refresh.

## Backup and restore

- Back up the database on a schedule and before application/schema changes.
- For SQLite, pause writes or use SQLite's online backup command against the
  persistent database file:

  ```powershell
  sqlite3 support_agent.db ".backup 'support_agent-backup.db'"
  ```

- For PostgreSQL, use `pg_dump -Fc` and store the resulting backup outside the
  database host. Restore into a replacement database using `pg_restore`, then
  point the service at it and verify `/ready`.
- Practice restoration into an isolated database. Do not overwrite the live
  database during a routine restore test.

## Manager handoff

Managers must use an OIDC account whose verified email is listed in
`PILOT_MANAGER_EMAILS`. The customer chat remains available without manager
authentication. Customer quote confirmation only forwards a draft for manager
review; managers must verify pricing, availability, and customer details before
finalizing any commercial proposal.

## NetAngels items still to confirm

NetAngels is not yet a confirmed hosting target. Before deployment, verify
container/runtime support, persistent storage or managed PostgreSQL, TLS and
custom-domain setup, secret injection, outbound HTTPS access to the Softline
sources and OIDC provider, scheduled-job support, log retention, backup
retention, and restore procedures. Revisit this runbook after the provider,
plan, and deployment topology are selected.
