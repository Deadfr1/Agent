# Support Agent: Pilot Cost Estimate

**Estimate date:** 2026-11-26

**Currency:** USD for model inference; hosting and backup prices are not yet
quoted.

**Status:** planning estimate, not a measured production forecast.

## What is measured

`model_calls` stores one row per provider request attempt: model, status,
input/output tokens, returned tool-call count, measured latency, the configured
per-million-token rates and rate-version label, and the calculated inference
cost. Failed requests store the exception type only, with zero tokens and cost;
the existing `llm_usage` table remains intact for compatibility.

`model_calls.cost` is the configured inference estimate before any OpenRouter
credit-purchase fee. Review usage by model and rate version with:

```sql
SELECT model, rate_version, status, COUNT(*) AS requests,
       SUM(input_tokens) AS input_tokens,
       SUM(output_tokens) AS output_tokens,
       SUM(cost) AS estimated_inference_usd
FROM model_calls
GROUP BY model, rate_version, status
ORDER BY model, rate_version, status;
```

The repeatable evaluation suite uses synthetic catalog and policy fixtures and
a fake model client. It checks retrieval, citation persistence, abstention,
escalation, freshness metadata, and quote-draft state. It does **not** measure
live model answer quality or production token averages. No production model key,
selected model, or live usage sample is configured in this workspace.

## Model-price assumptions

The reference model is `openai/gpt-4o-mini` on OpenRouter, using the listed
standard-provider rates observed on 2026-11-26: **$0.15 per million input
tokens** and **$0.60 per million output tokens**. OpenRouter Standard adds a
5.5% fee when purchasing credits; it is applied to the inference estimate
below. Taxes, exchange-rate changes, retries, and any future price changes are
excluded.

Since there is no production telemetry, token volumes below are explicit
planning assumptions per customer conversation (all model-assisted turns
combined), not measured averages:

| Scenario | Input tokens / conversation | Output tokens / conversation |
|---|---:|---:|
| Low | 10,000 | 2,500 |
| Expected | 40,000 | 7,500 |
| High | 100,000 | 15,000 |

Formula:

```text
monthly inference = conversations ×
  (input_tokens × $0.15 + output_tokens × $0.60) / 1,000,000
monthly model budget = monthly inference × 1.055
```

| Conversations / month | Low | Expected | High |
|---:|---:|---:|---:|
| 100 | $0.32 | $1.11 | $2.53 |
| 1,000 | $3.17 | $11.08 | $25.32 |
| 10,000 | $31.65 | $110.78 | $253.20 |

These are model-only estimates. The configured output cap is 2,048 tokens per
request by default, with at most five model requests per customer turn. This
bounds generated output to 10,240 tokens per turn; input usage can still grow
with conversation history and retrieved evidence. Track actual totals in
`model_calls` and revise the assumptions after a representative pilot sample.

## Hosting and operations

| Cost area | Current estimate | What is needed to price it |
|---|---|---|
| Application and database hosting | **TBD; excluded from totals** | Confirm NetAngels or another host, VDS size, region, database topology, and monthly billing. |
| Backups | **TBD; excluded from totals** | Choose database backup frequency, retention, and storage location. |
| Catalog/knowledge ingestion | **TBD; no separate scheduler priced** | The refresh command runs as a scheduled job using the same app image and database; confirm host compute, network, and scheduler charges. |
| Inference | Shown in the scenario table | Confirm the production model and matching rates before setting `INPUT_TOKEN_RATE`, `OUTPUT_TOKEN_RATE`, and `MODEL_RATE_VERSION`. |

NetAngels' public VDS page describes resource-based billing but does not identify
a selected configuration or a fixed price for this workload. NetAngels is not
confirmed as the host. Therefore an honest all-in monthly total cannot be
calculated yet: add the selected host, database, backup, and scheduled-job
charges to the model-only figures above after obtaining the plan quote.

## Pilot budget guardrail

Proposed initial inference-only spend control: **$25/month**, with an operator
review at **$20/month**. This is a conservative pilot cap, not an approved
business budget; it excludes hosting, backups, taxes, and currency conversion.
Configure the OpenRouter account spend control and review usage before the cap
is reached. Standard-plan advanced notifications are not listed, so do not
assume an automatic alert will be delivered.

## Sources

- [OpenRouter model pricing: openai/gpt-4o-mini](https://openrouter.ai/openai/gpt-4o-mini)
- [OpenRouter plans, credit fees, and spend controls](https://openrouter.ai/pricing)
- [NetAngels VDS service and resource-based billing](https://www.netangels.ru/cloud/vps/)
