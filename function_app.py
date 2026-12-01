"""Azure Functions entry point."""

import json
import logging
from collections.abc import Mapping
from typing import List  # noqa: UP035 - the Functions loader refuses list[str] in Out[...]

import azure.functions as func

from order_sync.crm import get_crm
from order_sync.csv_import import InvalidFile, read_csv
from order_sync.health import run_checks
from order_sync.idempotency import get_store
from order_sync.settings import required
from order_sync.stripe_webhook import InvalidEvent, InvalidSignature, read_order, verify_signature
from order_sync.worker import parse_order, process_order

# These libraries log every request at INFO, which would use up the daily log cap.
logging.getLogger("azure.core").setLevel(logging.WARNING)
logging.getLogger("httpx2").setLevel(logging.WARNING)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("azure.identity").setLevel(logging.WARNING)
logging.getLogger("stripe").setLevel(logging.WARNING)

app = func.FunctionApp()


# Anonymous because Stripe cannot send a function key. The signature check protects it instead.
@app.route(route="stripe/webhook", methods=["POST"], auth_level=func.AuthLevel.ANONYMOUS)
@app.queue_output(arg_name="message", queue_name="orders", connection="AzureWebJobsStorage")
def receive_webhook(req: func.HttpRequest, message: func.Out[str]) -> func.HttpResponse:
    payload = req.get_body()
    secret = required("STRIPE_WEBHOOK_SECRET")
    try:
        verify_signature(payload, req.headers.get("Stripe-Signature"), secret)
        order = read_order(payload)
    except InvalidSignature:
        logging.warning("Webhook rejected: invalid signature")
        return func.HttpResponse("Invalid signature", status_code=400)
    except InvalidEvent:
        logging.warning("Webhook rejected: invalid event")
        return func.HttpResponse("Invalid event", status_code=400)

    if order is None:
        return func.HttpResponse("Ignored", status_code=200)

    message.set(order.model_dump_json())
    logging.info("Queuing order order_id=%s", order.order_id)
    return func.HttpResponse("Queued", status_code=200)


MAX_TRIES = 5  # must match maxDequeueCount in host.json


# An exception here puts the message back on the queue. After 5 tries it goes to orders-poison.
@app.queue_trigger(arg_name="msg", queue_name="orders", connection="AzureWebJobsStorage")
def process_order_message(msg: func.QueueMessage) -> None:
    order_id = "unknown"
    try:
        order = parse_order(msg.get_body())
        order_id = order.order_id
        process_order(order, get_store(), get_crm())
    except Exception as error:
        tries = msg.dequeue_count or 0
        # The type only: an error's text might contain customer details.
        logging.warning("Failed order_id=%s try=%s error=%s", order_id, tries, type(error).__name__)
        if tries >= MAX_TRIES:
            # The alert rule searches for this line.
            logging.error("Gave up order_id=%s tries=%s, moving to orders-poison", order_id, tries)
        raise


# Needs a function key, because unlike Stripe the caller has no signature to check.
@app.route(route="orders/import", methods=["POST"], auth_level=func.AuthLevel.FUNCTION)
@app.queue_output(arg_name="messages", queue_name="orders", connection="AzureWebJobsStorage")
def import_csv(
    req: func.HttpRequest,
    messages: func.Out[List[str]],  # noqa: UP006
) -> func.HttpResponse:
    try:
        result = read_csv(req.get_body())
    except InvalidFile as error:
        return json_response({"error": str(error)}, 400)
    if result.orders:
        messages.set([order.model_dump_json() for order in result.orders])
    logging.info("CSV import queued=%s rejected=%s", len(result.orders), len(result.rejected))
    return json_response(result.report(), 200)


# Anonymous so a monitor can call it. It only says ok or fail for each check.
@app.route(route="health", methods=["GET"], auth_level=func.AuthLevel.ANONYMOUS)
def health(req: func.HttpRequest) -> func.HttpResponse:
    checks = run_checks()
    healthy = all(result == "ok" for result in checks.values())
    body = {"status": "ok" if healthy else "fail", "checks": checks}
    return json_response(body, 200 if healthy else 503)


def json_response(body: Mapping[str, object], status: int) -> func.HttpResponse:
    return func.HttpResponse(json.dumps(body), status_code=status, mimetype="application/json")
