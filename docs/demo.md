# Demo script (about 2 minutes)

Record the screen with sound, for example with the Xbox Game Bar (Windows + G) or OBS. Use test data only, and
check nothing private is visible: close other tabs, hide bookmarks and notifications, and never show a key,
`local.settings.json` or the app settings page in Azure.

## Before recording

- Have these open in tabs: the GitHub repo, the Stripe sandbox, HubSpot deals (sorted by newest), and the
  Function App in the Azure portal.
- Have a terminal open in the project folder, with the Stripe CLI signed in to the sandbox.
- Do one practice run, so the app is warm and the first order is quick.

## Script

| Time | Show | Say |
| --- | --- | --- |
| 0:00 | README, diagram | "Order Sync keeps a shop's Stripe orders and its HubSpot CRM in sync, on Azure, in Python. Each paid order becomes one contact and one deal, even when an API fails." |
| 0:15 | Terminal: `stripe trigger checkout.session.completed` | "This creates a test checkout. Stripe sends a signed webhook to my Azure Function, which checks the signature, queues the order and replies straight away." |
| 0:30 | HubSpot deals, refresh | "A few seconds later the worker has picked it up, fetched the line items from Stripe and asked Claude to classify it. Here is the deal, with the AI segment, priority and summary." |
| 0:50 | Terminal: `stripe events resend <event id>` then HubSpot again | "Stripe can send the same event twice. The worker records finished orders and HubSpot writes are upserts, so there is still one deal." |
| 1:05 | Design notes, M5 injection example | "Customer notes go to Claude as data, never instructions. A note trying to force 'high priority' was ignored." |
| 1:15 | Runbook and the alert email | "If HubSpot is down, the worker retries with backoff. After 5 tries the order is parked in a poison queue, an alert emails me, and a script replays it after the fix." |
| 1:35 | GitHub Actions run on `main` | "Every pull request runs lint, type checks, 175 tests and a secret scan. Merging deploys to Azure with OIDC, so there is no Azure password in GitHub." |
| 1:50 | Browser: `/api/health` | "A health endpoint checks the queue and the table. The whole thing costs almost nothing to run. Thanks for watching." |

Find the event ID for the resend step in the Stripe CLI output, or in the Stripe sandbox under Developers,
Events.

## Afterwards

Each demo run creates one test deal in HubSpot and makes one Claude call (a fraction of a penny). Delete the
test deals in HubSpot if you want a clean list for the next take.
