"""Checks the storage the app depends on. Reports which check failed, never the error text."""

import logging
import os
from collections.abc import Callable
from functools import lru_cache
from typing import Any

from azure.data.tables import TableClient, TableServiceClient
from azure.identity import ManagedIdentityCredential
from azure.storage.queue import QueueClient

from order_sync.idempotency import TABLE
from order_sync.settings import required

QUEUE = "orders"
LOCAL_QUEUE_API_VERSION = "2025-05-05"  # Azurite does not support the newest version yet
# Fail fast: a health check that hangs is worse than one that says "fail".
FAST: dict[str, Any] = {"retry_total": 0, "connection_timeout": 5, "read_timeout": 5}


@lru_cache
def queue_client() -> QueueClient:
    account = os.environ.get("AzureWebJobsStorage__accountName")
    if account:  # in Azure: managed identity
        credential = ManagedIdentityCredential(client_id=required("AzureWebJobsStorage__clientId"))
        return QueueClient(
            f"https://{account}.queue.core.windows.net", QUEUE, credential=credential, **FAST
        )
    return QueueClient.from_connection_string(
        required("AzureWebJobsStorage"), QUEUE, api_version=LOCAL_QUEUE_API_VERSION, **FAST
    )


@lru_cache
def table_client() -> TableClient:
    account = os.environ.get("AzureWebJobsStorage__accountName")
    if account:
        credential = ManagedIdentityCredential(client_id=required("AzureWebJobsStorage__clientId"))
        service = TableServiceClient(
            f"https://{account}.table.core.windows.net", credential=credential, **FAST
        )
    else:
        service = TableServiceClient.from_connection_string(required("AzureWebJobsStorage"), **FAST)
    return service.get_table_client(TABLE)


def check_queue() -> None:
    queue_client().get_queue_properties()


def check_table() -> None:
    # Read-only: a filter that matches nothing still fails if the table cannot be reached.
    list(table_client().query_entities("PartitionKey eq 'health-check'", results_per_page=1))


CHECKS: dict[str, Callable[[], None]] = {"queue": check_queue, "table": check_table}


def run_checks(checks: dict[str, Callable[[], None]] = CHECKS) -> dict[str, str]:
    results = {}
    for name, check in checks.items():
        try:
            check()
            results[name] = "ok"
        except Exception as error:  # any failure means unhealthy, whatever its type
            logging.warning("Health check failed check=%s error=%s", name, type(error).__name__)
            results[name] = "fail"
    return results
