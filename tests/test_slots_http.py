import asyncio
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from test_gateway import PUBLIC_KEY, GatewayHarness

HTTP_OK = 200
HTTP_SERVER_ERROR = 500
STATUS_READY = "ready"
OVERFLOW_CODE = "ERROR_TOO_MANY_TASKS"
UNSOLVABLE_CODE = "ERROR_CAPTCHA_UNSOLVABLE"
UNAVAILABLE_CODE = "ERROR_SERVICE_UNAVAILABLE"
START_TIME = 0.0
TTL_ADVANCE = 601.0
QUEUE_SETTLE_SECONDS = 0.05


class FakeClock:
    def __init__(self) -> None:
        self.now = START_TIME

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class FlakyEngine:
    """Fails the first createTask with the given outcome, then succeeds."""

    def __init__(self, failure: Any) -> None:
        self.failure = failure
        self.attempts = 0

    def __call__(self, request: httpx.Request, body: Any) -> Any:
        self.attempts += 1
        if request.url.path == "/createTask" and self.attempts == 1:
            return self.failure
        if request.url.path == "/createTask":
            return httpx.Response(HTTP_OK, json={"errorId": 0, "taskId": "t-ok"})
        return httpx.Response(HTTP_OK, json={"errorId": 0, "status": STATUS_READY})


class CancellingEngine:
    def __init__(self) -> None:
        self.attempts = 0

    async def __call__(self, request: httpx.Request, body: Any) -> Any:
        self.attempts += 1
        if self.attempts == 1:
            raise asyncio.CancelledError
        return httpx.Response(HTTP_OK, json={"errorId": 0, "taskId": "t-ok"})


class SlotsHarness:
    @classmethod
    def payload(cls, name: str) -> dict[str, Any]:
        task = {"type": "ImageToTextTask", "websiteURL": name}
        return {"clientKey": PUBLIC_KEY, "task": task}

    @classmethod
    def poll(cls, task_id: str) -> dict[str, Any]:
        return {"clientKey": PUBLIC_KEY, "taskId": task_id}

    @classmethod
    def queue_engine(cls, request: httpx.Request, body: Any) -> Any:
        if request.url.path == "/createTask":
            task = body["task"]
            task_id = f"t-{task['websiteURL']}"
            return httpx.Response(HTTP_OK, json={"errorId": 0, "taskId": task_id})
        if request.url.path == "/getTaskResult":
            return httpx.Response(HTTP_OK, json={"errorId": 0, "status": STATUS_READY})
        return httpx.Response(HTTP_OK, json={"errorId": 0})

    @classmethod
    def mixed_engine(cls, request: httpx.Request, body: Any) -> Any:
        if request.url.path != "/createTask":
            return httpx.Response(HTTP_OK, json={"errorId": 0, "status": STATUS_READY})
        if body["task"]["websiteURL"] == "fail":
            error_body = {"errorId": 1, "errorCode": UNSOLVABLE_CODE}
            return httpx.Response(HTTP_OK, json=error_body)
        task_id = f"t-{body['task']['websiteURL']}"
        return httpx.Response(HTTP_OK, json={"errorId": 0, "taskId": task_id})

    @classmethod
    async def third_task_scenario(cls, app: FastAPI) -> tuple[str, str, str]:
        first = await GatewayHarness.post_json(app, "/createTask", cls.payload("a"))
        second = asyncio.create_task(
            GatewayHarness.post_json(app, "/createTask", cls.payload("b"))
        )
        await asyncio.sleep(QUEUE_SETTLE_SECONDS)
        third = await GatewayHarness.post_json(app, "/createTask", cls.payload("c"))
        await GatewayHarness.post_json(app, "/getTaskResult", cls.poll("t-a"))
        second_reply = await second
        return (
            first.json()["taskId"],
            third.json()["errorCode"],
            second_reply.json()["taskId"],
        )


def test_third_task_queued_and_proceeds_after_release(tmp_path: Path) -> None:
    harness = GatewayHarness(tmp_path, SlotsHarness.queue_engine)
    app = harness.build(max_in_flight=1, max_waiting=1)
    outcome = asyncio.run(SlotsHarness.third_task_scenario(app))
    assert outcome == ("t-a", OVERFLOW_CODE, "t-b")


def test_create_error_releases_slot(tmp_path: Path) -> None:
    harness = GatewayHarness(tmp_path, SlotsHarness.mixed_engine)
    app = harness.build(max_in_flight=1, max_waiting=0)
    failed = asyncio.run(
        GatewayHarness.post_json(app, "/createTask", SlotsHarness.payload("fail"))
    )
    created = asyncio.run(
        GatewayHarness.post_json(app, "/createTask", SlotsHarness.payload("ok"))
    )
    assert failed.json()["errorId"] == 1
    assert created.json() == {"errorId": 0, "taskId": "t-ok"}


@pytest.mark.parametrize(
    "failure",
    [httpx.ConnectError("refused"), httpx.ReadTimeout("timed out")],
)
def test_engine_failure_releases_slot(tmp_path: Path, failure: Exception) -> None:
    harness = GatewayHarness(tmp_path, FlakyEngine(failure))
    app = harness.build(max_in_flight=1, max_waiting=0)
    failed = asyncio.run(
        GatewayHarness.post_json(app, "/createTask", SlotsHarness.payload("a"))
    )
    created = asyncio.run(
        GatewayHarness.post_json(app, "/createTask", SlotsHarness.payload("b"))
    )
    assert failed.json()["errorCode"] == UNAVAILABLE_CODE
    assert created.json() == {"errorId": 0, "taskId": "t-ok"}


def test_non_json_create_reply_releases_slot(tmp_path: Path) -> None:
    failure = httpx.Response(HTTP_SERVER_ERROR, content=b"<html>oops</html>")
    harness = GatewayHarness(tmp_path, FlakyEngine(failure))
    app = harness.build(max_in_flight=1, max_waiting=0)
    failed = asyncio.run(
        GatewayHarness.post_json(app, "/createTask", SlotsHarness.payload("a"))
    )
    created = asyncio.run(
        GatewayHarness.post_json(app, "/createTask", SlotsHarness.payload("b"))
    )
    assert failed.status_code == HTTP_OK
    assert failed.json()["errorCode"] == UNAVAILABLE_CODE
    assert created.json() == {"errorId": 0, "taskId": "t-ok"}


def test_create_without_task_id_releases_slot(tmp_path: Path) -> None:
    failure = httpx.Response(HTTP_OK, json={"errorId": 0})
    harness = GatewayHarness(tmp_path, FlakyEngine(failure))
    app = harness.build(max_in_flight=1, max_waiting=0)
    first = asyncio.run(
        GatewayHarness.post_json(app, "/createTask", SlotsHarness.payload("a"))
    )
    second = asyncio.run(
        GatewayHarness.post_json(app, "/createTask", SlotsHarness.payload("b"))
    )
    assert first.json() == {"errorId": 0}
    assert second.json() == {"errorId": 0, "taskId": "t-ok"}


def test_cancelled_create_releases_slot(tmp_path: Path) -> None:
    harness = GatewayHarness(tmp_path, CancellingEngine())
    app = harness.build(max_in_flight=1, max_waiting=0)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(
            GatewayHarness.post_json(app, "/createTask", SlotsHarness.payload("a"))
        )
    created = asyncio.run(
        GatewayHarness.post_json(app, "/createTask", SlotsHarness.payload("b"))
    )
    assert created.json() == {"errorId": 0, "taskId": "t-ok"}


def test_duplicate_finished_poll_does_not_double_release(tmp_path: Path) -> None:
    harness = GatewayHarness(tmp_path, SlotsHarness.queue_engine)
    app = harness.build(max_in_flight=1, max_waiting=0)
    asyncio.run(GatewayHarness.post_json(app, "/createTask", SlotsHarness.payload("a")))
    first_poll = asyncio.run(
        GatewayHarness.post_json(app, "/getTaskResult", SlotsHarness.poll("t-a"))
    )
    second_poll = asyncio.run(
        GatewayHarness.post_json(app, "/getTaskResult", SlotsHarness.poll("t-a"))
    )
    second = asyncio.run(
        GatewayHarness.post_json(app, "/createTask", SlotsHarness.payload("b"))
    )
    third = asyncio.run(
        GatewayHarness.post_json(app, "/createTask", SlotsHarness.payload("c"))
    )
    assert first_poll.status_code == second_poll.status_code == HTTP_OK
    assert second.json()["taskId"] == "t-b"
    assert third.json()["errorCode"] == OVERFLOW_CODE


def test_unknown_task_id_poll_passes_through(tmp_path: Path) -> None:
    harness = GatewayHarness(tmp_path, SlotsHarness.queue_engine)
    app = harness.build(max_in_flight=1)
    reply = asyncio.run(
        GatewayHarness.post_json(app, "/getTaskResult", SlotsHarness.poll("t-unknown"))
    )
    assert reply.status_code == HTTP_OK
    assert reply.json() == {"errorId": 0, "status": STATUS_READY}


def test_stale_task_slot_expires_after_ttl(tmp_path: Path) -> None:
    clock = FakeClock()
    harness = GatewayHarness(tmp_path, SlotsHarness.queue_engine)
    harness.clock = clock
    app = harness.build(max_in_flight=1, max_waiting=0)
    asyncio.run(GatewayHarness.post_json(app, "/createTask", SlotsHarness.payload("a")))
    blocked = asyncio.run(
        GatewayHarness.post_json(app, "/createTask", SlotsHarness.payload("b"))
    )
    clock.advance(TTL_ADVANCE)
    fresh = asyncio.run(
        GatewayHarness.post_json(app, "/createTask", SlotsHarness.payload("c"))
    )
    assert blocked.json()["errorCode"] == OVERFLOW_CODE
    assert fresh.json()["taskId"] == "t-c"
