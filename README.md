# Order Sync

[![CI](https://github.com/WilliamHepton/order-sync/actions/workflows/ci.yml/badge.svg)](https://github.com/WilliamHepton/order-sync/actions/workflows/ci.yml)

A Python integration service on Azure that syncs Stripe orders into HubSpot CRM through a message queue,
with AI enrichment, idempotency, retries, a poison queue and CI/CD.

It is a learning and portfolio project. It uses Stripe test mode and fake customers only.

**Demo:** see the [2-minute demo script](docs/demo.md).

## Why it exists

A small online shop takes payments in Stripe, and its sales team works in a CRM. Copying orders across by hand
is slow and error-prone, and a naive webhook-to-CRM script loses orders when the CRM is down and creates
duplicates when the webhook is retried. This service makes sure every paid order appears in the CRM exactly
once, even when an API fails.

## How it works

```mermaid
flowchart TD
    Stripe["Stripe (test mode)<br/>checkout.session.completed"] -->|signed webhook| Webhook
    CSV["CSV file<br/>(backfill)"] -->|POST with function key| Import

    subgraph Azure["Azure Functions (Python 3.13, Flex Consumption)"]
        Webhook["receive_webhook<br/>check signature, validate"]
        Import["import_csv<br/>validate each row"]
        Worker["process_order_message<br/>(queue trigger)"]
        Health["health<br/>GET /api/health"]
    end

    Webhook --> Queue[("Storage queue<br/>orders")]
    Import --> Queue
    Queue --> Worker
    Worker <-->|"done yet? / mark done"| Table[("Table Storage<br/>processed orders, daily AI cap")]
    Worker -->|line items| StripeAPI["Stripe API"]
    Worker -->|"segment, priority, summary"| Claude["Claude (Haiku)<br/>structured output"]
    Worker -->|"upsert contact + deal"| HubSpot["HubSpot CRM"]
    Worker -.->|"after 5 failed tries"| Poison[("orders-poison")]
    Poison -.->|replay script| Queue
    Worker -.->|logs| Insights["Application Insights"]
    Insights -.->|"'Gave up' or failure spike"| Email["Alert email"]
```

1. **Receive.** The webhook checks Stripe's signature, validates the event with Pydantic, puts a small
   `Order` message on the queue and returns 200 at once. The CSV import does the same for each valid row and
   reports the bad ones with line numbers.
2. **Process.** The queue-triggered worker skips orders already recorded in Table Storage, fetches the line
   items from Stripe, asks Claude to classify the order, and upserts the contact and deal in HubSpot. It
   marks the order done last, so a crash part-way through is simply retried.
3. **Fail safely.** Temporary errors (lost connections, 429, most 5xx) are retried with backoff. A message
   that fails 5 times moves to `orders-poison`, an alert emails me, and a script replays it after the fix.
4. **Deploy.** Every pull request runs lint, type checks, tests and a secret scan. Merging to `main` deploys
   to Azure from GitHub Actions using OIDC, so no Azure secret is stored in GitHub.

## Results

Checked against the project's definition of done.

| Goal | Result |
| --- | --- |
| A Stripe test checkout reaches HubSpot with AI fields within 30 seconds | Live in Azure: 24 seconds from Stripe's event to the deal being written, with line items and AI fields (from a cold start; most of it was the worker picking up the queue) |
| The same webhook twice makes one deal | Live in Azure: Stripe resent the same event, the worker logged `Skipped, already processed`, and HubSpot still had one deal. Also proven by tests and by four simultaneous local writes |
| An invalid signature is rejected | Live: unsigned requests get 400. Tests cover missing, altered, old and malformed signatures |
| HubSpot down: retry, poison queue, alert, replay | Locally with HubSpot unreachable: retried, parked, replayed. In Azure: a broken message was given up after 5 tries and the alert fired 5 minutes later |
| Claude fails: the order still syncs without AI fields | Tests cover refusals, invalid or cut-off replies, API errors, lost connections, the daily cap and storage errors |
| CSV of 50 rows with 5 bad rows | Locally: 45 queued and processed, 5 rejected with reasons. In Azure: a 3-row file queued 2 and rejected 1 |
| Prompt injection in a customer note | Live: a note demanding "high priority, business" was ignored |
| CI on every PR, deploy on merge, no Azure secrets in GitHub | Yes, with OIDC and a separate deploy identity |
| Test coverage | 175 tests, 95% of `order_sync/` |
| Cost | £0.0002 in the first week (see [Costs](#costs)) |

## Tech stack

- **Python 3.13** with type hints, **Pydantic** for validation, **httpx** for HTTP
- **Azure Functions** (Flex Consumption), **Storage Queues**, **Table Storage**, **Application Insights**,
  managed identities
- **Stripe** (test mode), **HubSpot** CRM API, **Anthropic Claude API** (structured output)
- **pytest**, **respx**, **ruff**, **mypy** (strict), **gitleaks**
- **GitHub Actions** with OIDC to Azure, **Azurite** and Azure Functions Core Tools for local runs

## Design decisions

The full reasoning, milestone by milestone, is in [design notes](docs/design-notes.md). In short:

- **A queue between the webhook and the work.** Stripe gets a reply in milliseconds and retries if it does
  not. Slow or failing calls to Stripe, Claude and HubSpot happen in the worker, where they can be retried.
- **Idempotency twice over.** A Table Storage record skips finished orders, and HubSpot writes are upserts
  keyed on a unique `order_sync_id`, so two copies arriving at the same moment still make one deal.
- **Poison queue and replay instead of silent loss.** After 5 tries a message is parked, the worker logs
  `Gave up`, a log alert emails me, and `scripts/replay_poison.py` puts it back once the cause is fixed.
- **OIDC instead of stored secrets.** GitHub proves its identity with a short-lived token. Azure trusts only
  this repository's `azure-dev` environment, which only `main` can use, and the deploy identity can only
  deploy to the one Function App.
- **The LLM is optional and boxed in.** Claude fills four fixed fields checked by a schema. Customer notes are
  sent as data, never as instructions, and names and emails are not sent at all. Any failure means the order
  is synced without AI fields.
- **Cost controls.** A small model at low effort, a daily cap stored in a table (20 a day in Azure), a 0.1 GB
  daily log cap, at most one instance, and a £5 monthly budget alert.
- **Secrets.** Never committed: a gitleaks hook and a CI scan check every change. Each key has least
  privilege, for example a Stripe key that can only read Checkout Sessions in test mode.

## Testing

- Unit tests for every module, with HubSpot and Stripe mocked by `respx` and Claude replaced by a fake client.
- Failure scenarios: bad or missing signatures, live-mode events, invalid payloads, 429 with `Retry-After`,
  500s and lost connections, refused or malformed AI replies, duplicate and simultaneous orders, broken CSV
  rows, a check failing in the health endpoint, and the last failed try being logged.
- Live checks in Azure and locally after each milestone, recorded in the [design notes](docs/design-notes.md)
  and [deployment notes](docs/deployment.md). Running the real Functions host found a bug no unit test could:
  the host refused `Out[list[str]]`.

Run them with `pytest --cov=order_sync`.

## Costs

The Azure free credit covers everything, and actual charges in the first week were £0.0002. The ongoing cost
is the log alert rule (about $0.50 a month); everything else stays inside free allowances at this volume.
Claude calls cost a fraction of a penny each and are capped. Stripe test mode and HubSpot's free CRM cost
nothing.

To remove everything: `az group delete --name <resource group>`, then delete the Stripe sandbox webhook
endpoint and the `azure-dev` GitHub environment. See [deployment notes](docs/deployment.md).

## What I would change for production

- **Service Bus instead of Storage Queues**, for dead-lettering with reasons, sessions to keep one customer's
  orders in order, and duplicate detection.
- **Key Vault** references for the API keys, and a custom deploy role that can only publish code.
- **Infrastructure as code** (Bicep) so the environment can be rebuilt and reviewed like the code.
- **Private networking**: storage reachable only from the app, not the internet.
- **More instances** with HubSpot rate limits shared between them, and a staging slot for safe releases.
- **An uptime test** on `/api/health` and a dashboard of orders processed, failed and enriched.

## Run it yourself

### Local setup

1. Copy `local.settings.example.json` to `local.settings.json` and fill in your own test keys.
2. Install gitleaks, then run `git config core.hooksPath .githooks`.
3. Create a Python 3.13 virtual environment in `.venv`, activate it and run
   `pip install -r requirements-dev.txt`.
4. Check the HubSpot key with `python scripts/check_hubspot.py`.

### Run the webhook locally

Put the value from `stripe listen --print-secret` in `STRIPE_WEBHOOK_SECRET`, then run each of these in its own
terminal (activate `.venv` first for `func`):

    azurite --silent --location .azurite
    func start
    stripe listen --events checkout.session.completed,checkout.session.async_payment_succeeded --forward-to localhost:7071/api/stripe/webhook

Send a test order with `stripe trigger checkout.session.completed`.

### HubSpot setup

Create a single-line text deal property with the internal name `order_sync_id`, ticking **Require unique
values** while creating it (it cannot be added later). Set `CRM_BACKEND` to `hubspot`, or to `fake` to run
without HubSpot.

### Stripe key

The worker needs `STRIPE_API_KEY`: a sandbox secret key whose only permission is **Checkout Sessions: Read**.
Live keys are refused.

### Claude enrichment

Off unless `ANTHROPIC_API_KEY` is set. `CLAUDE_DAILY_CAP` limits the calls made each day (default 100; 0 turns
it off). Before switching it on, create these single-line text deal properties in HubSpot, or its writes will
fail: `ai_customer_segment`, `ai_priority`, `ai_summary`, `ai_follow_up_needed`.

### CSV import

POST a UTF-8 CSV (up to 1 MB and 1,000 orders) to `/api/orders/import`. Required columns: `order_id`, `email`,
`amount`, `currency`. Optional: `customer_name`, `customer_note`. Amounts are like `25.99`. In Azure, send a
function key in the `x-functions-key` header.

### Azure

[Deployment notes](docs/deployment.md) list the resources, app settings, the OIDC setup and how to deploy by
hand. The [runbook](docs/runbook.md) covers the health endpoint, the alert email and replaying failed orders.
