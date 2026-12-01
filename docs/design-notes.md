# Design notes

The reasoning behind the main choices in each milestone, as questions and answers.

## M0: Setup

**How do you keep secrets out of a public repository?**
Real values live in a git-ignored `local.settings.json`; only a blank example file is committed.
A gitleaks pre-commit hook scans staged changes and blocks the commit if it finds a secret or cannot
run. Hooks are local and can be skipped, so a scan in CI is a useful second check. If a key leaks, I
revoke it first, because deleting it from a later commit leaves it in the history.

**What does least privilege mean here?**
Each key gets only the permissions it needs. The HubSpot key has read and write access to contacts and
deals only. A leak could still affect those records, but no other parts of the account.

**Does a cloud budget stop you overspending?**
No. An Azure budget sends alerts, based on cost data that can lag. I also use free tiers, cap paid API
calls, and delete the resource group when finished.

## M1: Models and CI

**Why validate data with Pydantic when Python already has type hints?**
Python does not enforce type hints at run time. mypy checks our code before it runs, but data from Stripe
or Claude arrives at run time, so Pydantic checks it at the boundary and rejects bad input.

**Why store money as an integer?**
Floats cannot represent many decimal amounts exactly, so totals can drift. We store minor units such as
pence, with the currency alongside, as Stripe does.

**What does your CI pipeline protect against?**
It runs linting, formatting, type checks, tests and a secret scan on a clean machine for every pull
request, so it catches "works on my machine" problems and skipped local hooks. Actions are pinned to
commit hashes because tags can be moved. To block a bad merge, the checks must also be required in
GitHub's branch rules.

## M2: Stripe webhook

**How do you know a webhook really came from Stripe?**
Stripe signs the timestamp and raw body with a shared secret (HMAC-SHA256). We repeat the calculation on
the exact bytes received and compare. Parsing and rewriting the JSON first could change the bytes and
break the check. Signatures older than five minutes are refused, which limits replays.

**Why put the order on a queue instead of calling HubSpot in the request?**
Stripe needs a quick reply and HubSpot may be slow or down. The queue keeps the order safe until a worker
can process it. The trade-off is that it may be delivered more than once, so the worker must be
idempotent.

**What status code do you return in each case?**
200 when the order is queued or the event is not one we handle, so Stripe does not retry. 400 for a bad
signature or invalid event. A missing secret or queue failure gives a 500, so Stripe retries later.

## Early Azure deployment

**Why use a managed identity instead of a connection string?**
There is no stored password to leak or rotate. Azure issues short-lived tokens to the app, and roles limit
what it can do. Shared keys are disabled, so a storage key cannot be used at all.

**Tell me about a production problem you diagnosed.**
Every second request failed with a 503 after 60 seconds. Raising the instance limit from one to two changed
the pattern to every third request, so the limit was not the cause, but capacity per instance was a clue.
Raising HTTP concurrency stopped the failures, and I put the limit back to one. I could not confirm why
Azure treated instances as busy.

**What does Flex Consumption give you, and what is the catch?**
It scales to zero and bills on-demand use. The catch is cold starts: the first real order took about three
seconds, probably while the app was waking up.

## M3: Queue worker and duplicates

**What does idempotent mean, and how did you achieve it?**
Processing the same order twice has the same result as once. Finished order IDs are stored in Table Storage
and skipped. The HubSpot contact and deal are upserts with unique keys, so a repeat updates the same records.

**Isn't checking a table enough?**
No. Two copies arriving together can both pass the check before either is marked done. I saw this in a local
test. The unique `order_sync_id` property lets HubSpot settle it: four simultaneous writes made one deal.

**Why mark the order done last?**
If the worker crashes after the HubSpot write, the message is retried and the upsert repeats safely. Marking
it done first could lose the order if the HubSpot write then failed.

## M4: Resilience

**What is exponential backoff with jitter?**
Each wait is longer than the last (about 1s, then 2s), which gives a struggling service time to recover. A
small random extra stops many workers retrying at the same moment.

**Which errors do you retry?**
Temporary ones: lost connections, 429 and most 5xx. A 401 or 400 will not fix itself. Retrying is only safe
because the HubSpot calls are upserts.

**What happens if HubSpot is down for an hour?**
The order fails 5 tries and moves to a poison queue, where it waits. A script puts it back after the fix. I
tested this locally with HubSpot unreachable: the order was parked, then recovered.

## M5: Claude enrichment

**How do you make an LLM's output safe to use in code?**
Claude must return JSON matching a schema, and Pydantic checks it again, including the 20-word limit. If it
is refused, cut off, invalid or late, the order is synced without the AI fields and the reason is logged.

**How do you handle prompt injection in a customer's note?**
The note is sent as data in the user message and never joins the system prompt. Claude has no tools, and can
only fill four fixed fields. An attack could still skew a field, so nothing important depends on them alone.
In a live test, a note telling Claude to mark a £3.99 pen order as high-priority business was ignored: it
came back low priority, with a summary saying the note's instructions were ignored.

**How do you control the cost?**
A small model at low effort, a daily cap stored in a table, and one request per counted call. The counter
uses an ETag so workers cannot overwrite each other. If the counter is unavailable, no call is made.

## M6: CSV import

**How do you handle a file where some rows are bad?**
Each row is checked on its own. Good rows are queued and bad ones are returned with a line number and reason,
so one mistake does not block the rest. Problems with the whole file, such as missing columns, are a 400.

**Why reuse the same queue?**
CSV and Stripe orders become the same `Order` model, so they share duplicate protection, retries and enrichment.
Importing the same file twice is safe.

**Give an example of a bug unit tests missed.**
The Functions host refused to load `Out[list[str]]`, which would have taken down the whole app, though every
unit test passed. Running the real host found it. `typing.List` works.

## M7: Azure deployment

**Where do the secrets live in Azure, and who can see them?**
In the Function App's settings, entered in the portal, so they never pass through the repo or a script. Azure
encrypts them at rest. Anyone with access to the app can read them, so the next step up is Key Vault references.
Each key is limited: the Stripe one is a test key that can only read Checkout Sessions.

**How does the app reach storage without a connection string?**
A user-assigned managed identity with only the roles it needs: queue data, table data and blob data for the
deployment package. Shared keys are switched off on the storage account, so a leaked connection string would
not work anyway.

**How did you check the deployment, beyond "it started"?**
An order that had waited on the queue since M2 was processed on the first try, and I checked the HubSpot deal
had its line items and AI fields. A CSV upload queued good rows and rejected a bad one, and the same call
without a function key got a 401. Then I checked the logs for warnings and exceptions.

## M8: Deployment with OIDC

**Why OIDC instead of a stored Azure secret?**
There is nothing long-lived to leak or rotate. For each run GitHub issues a signed token saying which repo
and environment it is for, and Azure exchanges it for a short-lived Azure token only if it matches the
trusted subject exactly.

**What stops a pull request from deploying?**
The deploy job only runs on pushes to `main`, needs the test and secret scan jobs to pass, and uses the
`azure-dev` environment, which GitHub only allows from `main`. Azure trusts only tokens for that environment,
so even a changed workflow on another branch cannot get in.

**Why a separate identity for deployment?**
Least privilege. The app's identity can read queues and tables, which hold order data. The deploy identity
has one role on one Function App and no direct storage access. It is not a complete wall: that role can read
the app's settings, and deployed code runs as the app. So the real control is who can push to `main`, and a
custom role limited to publishing would be the next step.

**What went wrong the first time?**
Azure refused the login because GitHub's token subject now includes the owner and repo IDs, and the trust
had names only. The error showed the subject GitHub actually sent, so the fix was to copy it exactly. It is
also safer: a recreated repo with the same name gets new IDs.

## M9: Monitoring

**How do you know an order has failed for good?**
The worker logs `Gave up order_id=...` on the last of its 5 tries, just before the host moves the message to the
poison queue. A log alert searches for that line every 15 minutes and emails me. A test checks the retry limit in
code matches `host.json`, so the two cannot drift apart.

**Why alert on logs, not on the poison queue length?**
Azure's queue metrics are for the whole storage account, not one queue, and update slowly. The log line names the
order, so the email leads straight to the runbook. It also catches a spike of failures before anything is given up.

**What does the health endpoint check, and why is it public?**
It reads from the queue and the table the app depends on, with short timeouts and no retries, and returns 503 if
either fails. It is anonymous so a monitor can call it, so it only says "ok" or "fail" for each check and never the
error text.

**How did you test the alert?**
I put a deliberately broken message on the live queue. It failed 5 times a minute apart, was given up and
moved to the poison queue, and the alert fired 5 minutes later. Testing the alert end to end matters: an alert
that has never fired might not work.

## M10: Write-up

**How fast is it end to end?**
In Azure, 24 seconds from Stripe's event to the HubSpot deal, from a cold start. The webhook replied in about
4 seconds while the app woke up, and about 13 seconds went on the worker picking up the queue message. The Claude
and HubSpot calls took about 3 seconds. A warm app, or an always-ready instance, would cut most of the wait.

**How do you prove duplicates are handled, not just claim it?**
Unit tests, then four simultaneous local writes making one deal, then in Azure I had Stripe resend the same event:
the worker logged `Skipped, already processed` and HubSpot still had one deal.

**What would you do differently next time?**
Write the alert and health check earlier, so every later milestone was monitored. Define the infrastructure in
Bicep from the start rather than documenting manual steps. And check what a cloud role really allows before
relying on its name.

