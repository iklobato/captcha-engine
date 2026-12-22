import asyncio
import hashlib
import json
import logging
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Annotated, Any

import httpx
from fastapi import Body, FastAPI, Request, Response
from fastapi.responses import JSONResponse

from gateway.demo import DemoPage
from gateway.slots import SlotLimits, TaskSlots

HTTP_OK = 200
HTTP_SERVICE_UNAVAILABLE = 503
ENGINE_TIMEOUT_SECONDS = 60.0
HEALTH_TIMEOUT_SECONDS = 5.0
LOG_MAX_BYTES = 10 * 1024 * 1024
LOG_BACKUP_COUNT = 5
KEY_ID_LENGTH = 8
DEFAULT_MAX_IN_FLIGHT = 2
DEFAULT_MAX_WAITING = 10
DEFAULT_ENGINE_BASE_URL = "http://engine:8001"
DEFAULT_LOG_PATH = "logs/tasks.jsonl"
KEY_ERROR_CODE = "ERROR_KEY_DOES_NOT_EXIST"
KEY_ERROR_DESCRIPTION = "Invalid clientKey"
PROXY_ERROR_CODE = "ERROR_TASK_NOT_SUPPORTED"
PROXY_ERROR_DESCRIPTION = "proxy not supported in v1"
OVERFLOW_CODE = "ERROR_TOO_MANY_TASKS"
OVERFLOW_DESCRIPTION = "too many tasks in flight"
UNAVAILABLE_CODE = "ERROR_SERVICE_UNAVAILABLE"
INVALID_REPLY_DESCRIPTION = "engine returned invalid JSON"
ENGINE_ERROR_DESCRIPTION = "engine request failed"
PayloadBody = Annotated[dict[str, Any], Body()]


@dataclass(frozen=True)
class GatewaySettings:
    engine_base_url: str = DEFAULT_ENGINE_BASE_URL
    engine_client_key: str = ""
    public_client_key: str = ""
    log_path: str = DEFAULT_LOG_PATH
    max_in_flight: int | None = None
    max_waiting: int | None = None

    @classmethod
    def from_env(cls) -> "GatewaySettings":
        return cls(
            engine_base_url=os.environ.get("ENGINE_BASE_URL", DEFAULT_ENGINE_BASE_URL),
            engine_client_key=os.environ.get("ENGINE_CLIENT_KEY", ""),
            public_client_key=os.environ.get("PUBLIC_CLIENT_KEY", ""),
            log_path=os.environ.get("LOG_PATH", DEFAULT_LOG_PATH),
            max_in_flight=cls.env_int("MAX_IN_FLIGHT"),
            max_waiting=cls.env_int("MAX_WAITING"),
        )

    @classmethod
    def env_int(cls, name: str) -> int | None:
        raw = os.environ.get(name)
        if raw is None:
            return None
        return int(raw)


class TaskLogger:
    @classmethod
    def build(cls, log_path: str) -> logging.Logger:
        Path(log_path).parent.mkdir(parents=True, exist_ok=True)
        logger = logging.getLogger(f"gateway.tasks.{log_path}")
        logger.propagate = False
        logger.setLevel(logging.INFO)
        logger.handlers.clear()
        handler = RotatingFileHandler(
            log_path, maxBytes=LOG_MAX_BYTES, backupCount=LOG_BACKUP_COUNT
        )
        handler.setFormatter(logging.Formatter("%(message)s"))
        logger.addHandler(handler)
        return logger


class GatewayRoutes:
    def __init__(self, settings: GatewaySettings) -> None:
        self.settings = settings

    def register(self, app: FastAPI) -> None:
        app.add_api_route("/createTask", self.create_task, methods=["POST"])
        app.add_api_route("/getTaskResult", self.get_task_result, methods=["POST"])
        app.add_api_route("/getBalance", self.get_balance, methods=["POST"])
        app.add_api_route("/api/v1/health", self.api_health, methods=["GET"])
        app.add_api_route("/health", self.health, methods=["GET"])

    async def create_task(self, request: Request, payload: PayloadBody) -> Response:
        rejected = self.rejected(payload)
        if rejected is not None:
            return rejected
        slots = request.app.state.slots
        if not await slots.acquire():
            return self.error_response(OVERFLOW_CODE, OVERFLOW_DESCRIPTION)
        response = await self.post_create(request, payload)
        if response is None:
            return self.error_response(UNAVAILABLE_CODE, ENGINE_ERROR_DESCRIPTION)
        return self.accept_response(request, payload, response)

    async def post_create(self, request: Request, payload: dict[str, Any]) -> httpx.Response | None:
        client = request.app.state.engine_client
        try:
            return await client.post("/createTask", json=self.with_engine_key(payload))
        except httpx.HTTPError:
            request.app.state.slots.release_reservation()
            return None
        except asyncio.CancelledError:
            request.app.state.slots.release_reservation()
            raise

    def rejected(self, payload: dict[str, Any]) -> JSONResponse | None:
        if self.key_rejected(payload):
            return self.error_response(KEY_ERROR_CODE, KEY_ERROR_DESCRIPTION)
        if self.proxy_rejected(payload):
            return self.error_response(PROXY_ERROR_CODE, PROXY_ERROR_DESCRIPTION)
        return None

    async def get_task_result(
        self, request: Request, payload: PayloadBody
    ) -> Response:
        if self.key_rejected(payload):
            return self.error_response(KEY_ERROR_CODE, KEY_ERROR_DESCRIPTION)
        client = request.app.state.engine_client
        try:
            response = await client.post(
                "/getTaskResult", json=self.with_engine_key(payload)
            )
        except httpx.HTTPError as error:
            return self.error_response(UNAVAILABLE_CODE, type(error).__name__)
        self.release_if_done(request, payload, response)
        return self.pass_through(response)

    async def get_balance(
        self, request: Request, payload: PayloadBody
    ) -> Response:
        if self.key_rejected(payload):
            return self.error_response(KEY_ERROR_CODE, KEY_ERROR_DESCRIPTION)
        return await self.forward(request, "/getBalance", payload)

    async def api_health(self, request: Request) -> Response:
        client = request.app.state.engine_client
        try:
            response = await client.get("/api/v1/health")
        except httpx.HTTPError as error:
            return self.degraded(type(error).__name__)
        return self.pass_through(response)

    async def health(self, request: Request) -> Response:
        client = request.app.state.engine_client
        try:
            response = await client.get(
                "/api/v1/health", timeout=HEALTH_TIMEOUT_SECONDS
            )
        except httpx.HTTPError as error:
            return self.degraded(type(error).__name__)
        return JSONResponse(
            status_code=HTTP_OK,
            content={"status": "ok", "engine": response.json()},
        )

    async def forward(
        self, request: Request, path: str, payload: dict[str, Any]
    ) -> Response:
        client = request.app.state.engine_client
        try:
            response = await client.post(
                path, json=self.with_engine_key(payload)
            )
        except httpx.HTTPError as error:
            return self.error_response(UNAVAILABLE_CODE, type(error).__name__)
        return self.pass_through(response)

    def accept_response(self, request: Request, payload: dict[str, Any], response: httpx.Response) -> Response:
        reply = self.parse_reply(response)
        if reply is None:
            request.app.state.slots.release_reservation()
            return self.error_response(UNAVAILABLE_CODE, INVALID_REPLY_DESCRIPTION)
        if reply.get("errorId") != 0:
            request.app.state.slots.release_reservation()
            return self.pass_through(response)
        task_id = reply.get("taskId")
        if isinstance(task_id, str):
            request.app.state.slots.bind(task_id)
        else:
            request.app.state.slots.release_reservation()
        self.log_accepted(request, payload, reply)
        return self.pass_through(response)

    def log_accepted(self, request: Request, payload: dict[str, Any], reply: dict[str, Any]) -> None:
        entry = {
            "ts": datetime.now(UTC).isoformat(),
            "taskId": reply.get("taskId"),
            "type": self.task_field(payload, "type"),
            "websiteURL": self.task_field(payload, "websiteURL"),
            "websiteKey": self.task_field(payload, "websiteKey"),
            "key_id": self.key_id(payload.get("clientKey", "")),
        }
        request.app.state.task_logger.info(json.dumps(entry))

    def release_if_done(self, request: Request, payload: dict[str, Any], response: httpx.Response) -> None:
        reply = self.parse_reply(response)
        if reply is None:
            return
        if reply.get("status") != "ready" and reply.get("errorId") == 0:
            return
        task_id = payload.get("taskId")
        if isinstance(task_id, str):
            request.app.state.slots.release_task(task_id)

    @classmethod
    def parse_reply(cls, response: httpx.Response) -> dict[str, Any] | None:
        try:
            reply = json.loads(response.content)
        except json.JSONDecodeError:
            return None
        if not isinstance(reply, dict):
            return None
        return reply

    def key_rejected(self, payload: dict[str, Any]) -> bool:
        expected = self.settings.public_client_key
        if not expected:
            return False
        return payload.get("clientKey") != expected

    @classmethod
    def proxy_rejected(cls, payload: dict[str, Any]) -> bool:
        task = payload.get("task")
        if not isinstance(task, dict):
            return False
        return bool(task.get("proxy") or task.get("proxyType"))

    @classmethod
    def task_field(cls, payload: dict[str, Any], name: str) -> Any | None:
        task = payload.get("task")
        if not isinstance(task, dict):
            return None
        return task.get(name)

    @classmethod
    def key_id(cls, client_key: str) -> str:
        digest = hashlib.sha256(client_key.encode()).hexdigest()
        return digest[:KEY_ID_LENGTH]

    def with_engine_key(self, payload: dict[str, Any]) -> dict[str, Any]:
        return {**payload, "clientKey": self.settings.engine_client_key}

    @classmethod
    def pass_through(cls, response: httpx.Response) -> Response:
        return Response(
            content=response.content,
            status_code=response.status_code,
            media_type="application/json",
        )

    @classmethod
    def error_response(cls, code: str, description: str) -> JSONResponse:
        return JSONResponse(
            status_code=HTTP_OK,
            content={
                "errorId": 1,
                "errorCode": code,
                "errorDescription": description,
            },
        )

    @classmethod
    def degraded(cls, reason: str) -> JSONResponse:
        return JSONResponse(
            status_code=HTTP_SERVICE_UNAVAILABLE,
            content={"status": "degraded", "error": reason},
        )


class GatewayAppFactory:
    @classmethod
    def create_app(
        cls,
        settings: GatewaySettings | None = None,
        engine_transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> FastAPI:
        config = settings or GatewaySettings.from_env()
        app = FastAPI()
        app.state.settings = config
        app.state.engine_client = httpx.AsyncClient(
            base_url=config.engine_base_url,
            transport=engine_transport,
            timeout=ENGINE_TIMEOUT_SECONDS,
        )
        app.state.task_logger = TaskLogger.build(config.log_path)
        app.state.slots = cls.build_slots(config, clock)
        app.add_event_handler("shutdown", app.state.engine_client.aclose)
        GatewayRoutes(config).register(app)
        DemoPage(config.public_client_key).register(app)
        return app

    @classmethod
    def build_slots(cls, settings: GatewaySettings, clock: Callable[[], float]) -> TaskSlots:
        max_in_flight = DEFAULT_MAX_IN_FLIGHT
        if settings.max_in_flight is not None:
            max_in_flight = settings.max_in_flight
        max_waiting = DEFAULT_MAX_WAITING
        if settings.max_waiting is not None:
            max_waiting = settings.max_waiting
        return TaskSlots(
            max_in_flight=max_in_flight,
            max_waiting=max_waiting,
            limits=SlotLimits(clock=clock),
        )


CreateApp = GatewayAppFactory.create_app
