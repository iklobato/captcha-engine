import asyncio
import hashlib
import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI

from gateway.app import CreateApp, GatewaySettings

HTTP_OK = 200
HTTP_UNPROCESSABLE = 422
HTTP_DOWN = 503
HTTP_SERVER_ERROR = 500
BALANCE_AMOUNT = 42
MIN_SCORE = 0.7
KEY_ID_LENGTH = 8
ENGINE_TASK_ID = "t-1"
PUBLIC_KEY = "pub"
ENGINE_KEY = "engine-key"


class GatewayHarness:
    """Records engine calls and builds the gateway against a fake engine."""

    clock: Callable[[], float] = time.monotonic

    def __init__(
        self,
        log_dir: Path,
        engine_behavior: Callable[[httpx.Request, Any], Any],
        public_client_key: str = PUBLIC_KEY,
    ) -> None:
        self.log_dir = log_dir
        self.engine_behavior = engine_behavior
        self.public_client_key = public_client_key
        self.calls: list[dict[str, Any]] = []

    @classmethod
    def always_ok(cls, request: httpx.Request, body: Any) -> Any:
        return httpx.Response(HTTP_OK, json={"errorId": 0, "taskId": ENGINE_TASK_ID})

    @classmethod
    def engine_body(cls) -> dict[str, Any]:
        return {"errorId": 0, "taskId": ENGINE_TASK_ID}

    @classmethod
    def create_payload(cls, client_key: str, task: dict[str, Any]) -> dict[str, Any]:
        return {"clientKey": client_key, "task": task}

    async def _record(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        self.calls.append({"method": request.method, "path": request.url.path, "body": body})
        outcome = self.engine_behavior(request, body)
        if asyncio.iscoroutine(outcome):
            outcome = await outcome
        if isinstance(outcome, Exception):
            raise outcome
        outcome.request = request
        return outcome

    def build(self, max_in_flight: int | None = None, max_waiting: int | None = None) -> FastAPI:
        settings = GatewaySettings(
            engine_base_url="http://engine",
            engine_client_key=ENGINE_KEY,
            public_client_key=self.public_client_key,
            log_path=str(self.log_dir / "tasks.jsonl"),
            max_in_flight=max_in_flight,
            max_waiting=max_waiting,
        )
        transport = httpx.MockTransport(self._record)
        return CreateApp(settings=settings, engine_transport=transport, clock=self.clock)

    @classmethod
    async def post_json(cls, app: FastAPI, path: str, payload: dict[str, Any]) -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://gw") as client:
            return await client.post(path, json=payload)

    @classmethod
    async def post_raw(cls, app: FastAPI, path: str, raw_body: str) -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        headers = {"content-type": "application/json"}
        async with httpx.AsyncClient(transport=transport, base_url="http://gw") as client:
            return await client.post(path, content=raw_body, headers=headers)

    @classmethod
    async def get(cls, app: FastAPI, path: str) -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://gw") as client:
            return await client.get(path)


def test_wrong_public_key_rejected(tmp_path: Path) -> None:
    harness = GatewayHarness(tmp_path, GatewayHarness.always_ok)
    app = harness.build()
    payload = GatewayHarness.create_payload("bad", {"type": "ImageToTextTask"})
    resp = asyncio.run(GatewayHarness.post_json(app, "/createTask", payload))
    assert resp.status_code == HTTP_OK
    assert resp.json() == {
        "errorId": 1,
        "errorCode": "ERROR_KEY_DOES_NOT_EXIST",
        "errorDescription": "Invalid clientKey",
    }
    assert harness.calls == []


def test_any_key_accepted_when_public_key_unset(tmp_path: Path) -> None:
    harness = GatewayHarness(tmp_path, GatewayHarness.always_ok, "")
    app = harness.build()
    payload = GatewayHarness.create_payload("anything", {"type": "ImageToTextTask"})
    resp = asyncio.run(GatewayHarness.post_json(app, "/createTask", payload))
    assert resp.status_code == HTTP_OK
    assert resp.json() == GatewayHarness.engine_body()
    assert len(harness.calls) == 1


def test_proxy_field_rejected(tmp_path: Path) -> None:
    harness = GatewayHarness(tmp_path, GatewayHarness.always_ok)
    app = harness.build()
    tasks = [
        {"type": "ImageToTextTask", "proxy": "http://1.2.3.4:8080"},
        {"type": "ImageToTextTask", "proxyType": "http"},
    ]
    for task in tasks:
        payload = GatewayHarness.create_payload(PUBLIC_KEY, task)
        resp = asyncio.run(GatewayHarness.post_json(app, "/createTask", payload))
        assert resp.status_code == HTTP_OK
        assert resp.json() == {
            "errorId": 1,
            "errorCode": "ERROR_TASK_NOT_SUPPORTED",
            "errorDescription": "proxy not supported in v1",
        }
    assert harness.calls == []


def test_create_task_forwarded_with_engine_key_and_passthrough(tmp_path: Path) -> None:
    engine_reply = {"errorId": 0, "taskId": ENGINE_TASK_ID, "extra": "kept"}

    def engine_handler(request: httpx.Request, body: Any) -> Any:
        return httpx.Response(HTTP_OK, json=engine_reply)

    harness = GatewayHarness(tmp_path, engine_handler)
    app = harness.build()
    task = {"type": "RecaptchaV3TaskProxyless", "userAgent": "ua", "minScore": MIN_SCORE}
    payload = GatewayHarness.create_payload(PUBLIC_KEY, task)
    resp = asyncio.run(GatewayHarness.post_json(app, "/createTask", payload))
    assert resp.status_code == HTTP_OK
    assert resp.json() == engine_reply
    assert len(harness.calls) == 1
    assert harness.calls[0]["path"] == "/createTask"
    assert harness.calls[0]["body"]["clientKey"] == ENGINE_KEY
    assert harness.calls[0]["body"]["task"] == task


def test_engine_unreachable_returns_service_unavailable(tmp_path: Path) -> None:
    def engine_down(request: httpx.Request, body: Any) -> Any:
        return httpx.ConnectError("connection refused")

    harness = GatewayHarness(tmp_path, engine_down)
    app = harness.build()
    payload = GatewayHarness.create_payload(PUBLIC_KEY, {"type": "ImageToTextTask"})
    resp = asyncio.run(GatewayHarness.post_json(app, "/createTask", payload))
    assert resp.status_code == HTTP_OK
    error_body = resp.json()
    assert error_body["errorId"] == 1
    assert error_body["errorCode"] == "ERROR_SERVICE_UNAVAILABLE"
    assert error_body["errorDescription"]


def test_malformed_json_returns_422(tmp_path: Path) -> None:
    harness = GatewayHarness(tmp_path, GatewayHarness.always_ok)
    app = harness.build()
    resp = asyncio.run(GatewayHarness.post_raw(app, "/createTask", "{not json"))
    assert resp.status_code == HTTP_UNPROCESSABLE
    assert harness.calls == []


def test_missing_task_field_does_not_crash(tmp_path: Path) -> None:
    harness = GatewayHarness(tmp_path, GatewayHarness.always_ok)
    app = harness.build()
    resp = asyncio.run(GatewayHarness.post_json(app, "/createTask", {"clientKey": PUBLIC_KEY}))
    assert resp.status_code == HTTP_OK
    assert resp.json() == GatewayHarness.engine_body()
    assert len(harness.calls) == 1


def test_get_balance_and_health_passthrough(tmp_path: Path) -> None:
    def engine(request: httpx.Request, body: Any) -> Any:
        if request.url.path == "/getBalance":
            return httpx.Response(HTTP_OK, json={"errorId": 0, "balance": BALANCE_AMOUNT})
        return httpx.Response(HTTP_OK, json={"status": "ok", "local_model": "m"})

    harness = GatewayHarness(tmp_path, engine)
    app = harness.build()
    balance = asyncio.run(GatewayHarness.post_json(app, "/getBalance", {"clientKey": PUBLIC_KEY}))
    assert balance.status_code == HTTP_OK
    assert balance.json() == {"errorId": 0, "balance": BALANCE_AMOUNT}
    assert harness.calls[0]["body"]["clientKey"] == ENGINE_KEY
    health = asyncio.run(GatewayHarness.get(app, "/health"))
    assert health.status_code == HTTP_OK
    assert health.json() == {"status": "ok", "engine": {"status": "ok", "local_model": "m"}}


def test_health_degraded_when_engine_down(tmp_path: Path) -> None:
    def engine_down(request: httpx.Request, body: Any) -> Any:
        return httpx.ConnectError("down")

    harness = GatewayHarness(tmp_path, engine_down)
    app = harness.build()
    resp = asyncio.run(GatewayHarness.get(app, "/health"))
    assert resp.status_code == HTTP_DOWN
    assert resp.json()["status"] == "degraded"


def test_engine_non_json_poll_passes_through(tmp_path: Path) -> None:
    def engine(request: httpx.Request, body: Any) -> Any:
        return httpx.Response(HTTP_SERVER_ERROR, content=b"<html>bad gateway</html>")

    harness = GatewayHarness(tmp_path, engine)
    app = harness.build()
    payload = {"clientKey": PUBLIC_KEY, "taskId": ENGINE_TASK_ID}
    resp = asyncio.run(GatewayHarness.post_json(app, "/getTaskResult", payload))
    assert resp.status_code == HTTP_SERVER_ERROR
    assert resp.content == b"<html>bad gateway</html>"


def test_log_line_written(tmp_path: Path) -> None:
    harness = GatewayHarness(tmp_path, GatewayHarness.always_ok)
    app = harness.build()
    task = {"type": "ImageToTextTask", "websiteURL": "https://example.com/form", "websiteKey": "site-key", "image": "aGVsbG8="}
    created = GatewayHarness.create_payload(PUBLIC_KEY, task)
    resp = asyncio.run(GatewayHarness.post_json(app, "/createTask", created))
    assert resp.status_code == HTTP_OK
    lines = (tmp_path / "tasks.jsonl").read_text().splitlines()
    assert len(lines) == 1
    entry = json.loads(lines[0])
    assert set(entry) == {"ts", "taskId", "type", "websiteURL", "websiteKey", "key_id"}
    assert entry["taskId"] == ENGINE_TASK_ID
    assert entry["type"] == "ImageToTextTask"
    assert entry["websiteURL"] == "https://example.com/form"
    assert entry["websiteKey"] == "site-key"
    assert entry["key_id"] == hashlib.sha256(PUBLIC_KEY.encode()).hexdigest()[:KEY_ID_LENGTH]
