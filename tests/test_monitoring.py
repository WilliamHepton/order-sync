import json
import logging
from pathlib import Path

import azure.functions as func
import pytest

import function_app
from order_sync.health import run_checks

SECRET_DETAIL = "AccountKey=should-not-appear"


def ok() -> None:
    pass


def broken() -> None:
    raise ConnectionError(SECRET_DETAIL)


def call_health(monkeypatch: pytest.MonkeyPatch, results: dict[str, str]) -> func.HttpResponse:
    monkeypatch.setattr(function_app, "run_checks", lambda: results)
    request = func.HttpRequest(method="GET", url="/api/health", body=b"")
    response: func.HttpResponse = function_app.health(request)
    return response


def test_all_checks_pass() -> None:
    assert run_checks({"queue": ok, "table": ok}) == {"queue": "ok", "table": "ok"}


def test_a_failed_check_is_named_without_its_error(caplog: pytest.LogCaptureFixture) -> None:
    assert run_checks({"queue": broken, "table": ok}) == {"queue": "fail", "table": "ok"}
    assert "check=queue error=ConnectionError" in caplog.text
    assert SECRET_DETAIL not in caplog.text


def test_health_returns_200_when_healthy(monkeypatch: pytest.MonkeyPatch) -> None:
    response = call_health(monkeypatch, {"queue": "ok", "table": "ok"})
    assert response.status_code == 200
    assert json.loads(response.get_body()) == {
        "status": "ok",
        "checks": {"queue": "ok", "table": "ok"},
    }


def test_health_returns_503_when_a_check_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    response = call_health(monkeypatch, {"queue": "ok", "table": "fail"})
    assert response.status_code == 503
    assert json.loads(response.get_body())["status"] == "fail"


class Message(func.QueueMessage):
    """A queue message with a chosen try number."""

    def __init__(self, body: bytes, tries: int) -> None:
        super().__init__(id="message-1", body=body)
        self._tries = tries

    @property
    def dequeue_count(self) -> int:
        return self._tries


@pytest.mark.parametrize(("tries", "gave_up"), [(1, False), (4, False), (5, True)])
def test_last_failed_try_logs_gave_up(
    caplog: pytest.LogCaptureFixture, tries: int, gave_up: bool
) -> None:
    with pytest.raises(Exception):  # noqa: B017 - any failure must be re-raised
        function_app.process_order_message(Message(b"not json", tries))
    assert f"Failed order_id=unknown try={tries}" in caplog.text
    assert ("Gave up order_id=unknown" in caplog.text) == gave_up


def test_max_tries_matches_host_json() -> None:
    host = json.loads(Path(__file__).parent.parent.joinpath("host.json").read_text())
    assert host["extensions"]["queues"]["maxDequeueCount"] == function_app.MAX_TRIES


@pytest.mark.parametrize("name", ["azure.core", "azure.identity", "httpx", "httpx2", "stripe"])
def test_chatty_libraries_only_log_warnings(name: str) -> None:
    # They log every request at INFO, which would use up the daily log cap.
    assert logging.getLogger(name).level == logging.WARNING
