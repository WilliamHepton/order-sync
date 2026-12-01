# Azure deployment

Merges to `main` deploy automatically from GitHub Actions (see below). The first setup was by hand. Replace names in `<...>` with your own.
Set a budget alert before creating anything: it warns you, but does not stop spending.

## What was created (UK South)

| Resource | Settings |
| --- | --- |
| Storage account | Standard LRS, no public blobs, shared keys disabled, TLS 1.2 |
| User-assigned managed identity | Used by the app for storage, deployment package and logs |
| Second user-assigned identity (deploy) | Used only by GitHub Actions to deploy code |
| Log Analytics and Application Insights | 0.1 GB daily cap, 30 days kept |
| Function App (Flex Consumption) | Python 3.13, 512 MB, at most 1 instance, none always ready |
| Action group `ag-order-sync` | Emails the subscription Owner role, so no address is stored |
| Log alert rule `alert-order-sync-failures` | Every 15 minutes, severity 1, about $0.50 a month |

The identity's roles on the storage account: Storage Blob Data Owner, Storage Queue Data Contributor,
Storage Queue Data Message Sender, Storage Table Data Contributor. On Application Insights: Monitoring
Metrics Publisher.

## App settings

| Name | Value |
| --- | --- |
| `AzureWebJobsStorage__accountName` | `<storage account>` |
| `AzureWebJobsStorage__credential` | `managedidentity` |
| `AzureWebJobsStorage__clientId` | `<identity client id>` |
| `APPLICATIONINSIGHTS_AUTHENTICATION_STRING` | `ClientId=<identity client id>;Authorization=AAD` |
| `APPLICATIONINSIGHTS_CONNECTION_STRING` | Added by Azure |
| `STRIPE_WEBHOOK_SECRET` | From the Stripe sandbox endpoint, entered in the portal |
| `STRIPE_API_KEY` | Restricted test key that can only read Checkout Sessions, entered in the portal |
| `HUBSPOT_SERVICE_KEY` | HubSpot service key (contacts and deals), entered in the portal |
| `ANTHROPIC_API_KEY` | From a workspace with a spend limit, entered in the portal. Leave it out to switch enrichment off |
| `CRM_BACKEND` | `hubspot` |
| `CLAUDE_DAILY_CAP` | `20` while this is a demo (the default is 100) |

Delete the `AzureWebJobsStorage` setting that Azure adds, because shared keys are disabled.

## Automatic deployment (GitHub Actions with OIDC)

The `deploy` job in `.github/workflows/ci.yml` runs on pushes to `main` after the test and secret scan
jobs pass. It copies only the app files, signs in to Azure and deploys with a remote build, then checks
that an unsigned webhook request is refused (400).

No Azure password is stored in GitHub. GitHub gives the job a short-lived token, and Azure accepts it
because the deploy identity has a federated credential that trusts only this subject:

    repo:<owner>@<owner id>/<repo>@<repo id>:environment:azure-dev

GitHub now puts the owner and repo IDs in the subject. The first run failed (`AADSTS700213`, no matching
federated identity record) because the credential had names only; the error shows the exact subject to use.
The IDs mean a deleted and recreated repo with the same name would not be trusted.

The `azure-dev` GitHub environment may only be used from `main`, so pull requests cannot deploy. Its
variables (not secrets, as they are only identifiers) are `AZURE_CLIENT_ID` (the deploy identity),
`AZURE_TENANT_ID`, `AZURE_SUBSCRIPTION_ID` and `AZURE_FUNCTIONAPP_NAME`.

The deploy identity's only role is Website Contributor on the Function App. It has no direct access to
storage or other resources. That role can still read the app's settings, including its API keys, and
deployed code runs as the app, so `main` must stay protected. A custom role limited to publishing would
be tighter. Set it up with:

    az identity create -g <group> -n <deploy identity>
    az identity federated-credential create -g <group> --identity-name <deploy identity> -n github-azure-dev --issuer https://token.actions.githubusercontent.com --subject 'repo:<owner>@<owner id>/<repo>@<repo id>:environment:azure-dev' --audiences api://AzureADTokenExchange
    az role assignment create --assignee-object-id <principal id> --assignee-principal-type ServicePrincipal --role "Website Contributor" --scope <function app resource id>

## Deploy by hand

Copy `function_app.py`, `host.json`, `requirements.txt` and `order_sync/*.py` to an empty folder, then
run this there with a Python 3.13 environment active:

    func azure functionapp publish <function app> --python --build remote

The clean folder is deliberate: with Core Tools 4.17.0, `--list-included-files` listed files that
`.funcignore` excludes, so the list could not be used to check what would be uploaded.

## Problem: every second request returned 503

With one instance, requests alternated between a fast reply and a 503 after 60 seconds. A restart did
not help. With two instances, every third request failed, so successes matched the instance count.
Setting HTTP concurrency to 10 stopped the failures, with the limit back at one instance:

    az functionapp scale config set -g <group> -n <function app> --maximum-instance-count 1 --trigger-type http --trigger-settings perInstanceConcurrency=10

Why Azure kept treating an instance as busy is not known.

## Checked

- A Stripe sandbox checkout was accepted (200) and one message appeared on the `orders` queue.
- The order ID in the logs matched Stripe's. Unsigned requests were rejected (400).
- Open question: the logs had two "request stream was aborted" exceptions, cause unknown. None have
  appeared since the worker was deployed.
- Worker (1 December 2026): the sandbox order that had waited on the queue was processed on the first
  try. The HubSpot deal had the Stripe line items and Claude's fields.
- CSV import: a 3-row file queued 2 orders, which reached HubSpot, and rejected the bad row with its line
  number. The same request without the function key was refused (401).

## Alert rule query

    traces
    | where message startswith "Gave up order_id=" or message startswith "Failed order_id="
    | summarize gave_up = countif(message startswith "Gave up"), failed = countif(message startswith "Failed")
    | where gave_up > 0 or failed >= 10

It fires when the query returns a row.

Tested on 1 December 2026: a broken message put on `orders` failed 5 times a minute apart, logged `Gave up`
at 14:37 and moved to `orders-poison`. The alert fired at 14:42 (severity 1). The test message was then
deleted. Putting or reading queue messages yourself needs the Storage Queue Data Contributor role on the
storage account; being subscription Owner is not enough.

A 5-minute uptime test on `/api/health` was left out: at about £4 a month it would use most of the budget.

## Remove everything

1. Delete the resource group. This removes the Function App, storage, both identities and their roles, logs,
   the alert rule and the action group. It takes a few minutes and cannot be undone:

       az group delete --name <group>

2. Check nothing is left: `az resource list --resource-group <group>` should say the group was not found.
3. In the Stripe sandbox, delete the webhook endpoint, and delete the restricted key.
4. On GitHub, delete the `azure-dev` environment (Settings, Environments). The deploy job will then fail on the
   next merge, so remove or disable it too.
5. Revoke the HubSpot service key and the Anthropic key if you made them only for this project.
6. Optional: delete the test contacts and deals in HubSpot.

The budget alert is on the billing account, not the resource group, so it stays until you delete it.
