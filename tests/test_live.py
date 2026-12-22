import asyncio
import base64
import json
import os
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from PIL import Image, ImageDraw, ImageFont

BASE_URL = "http://localhost:8000"
OCR_TEXT = "ABCD"
OCR_FONT_SIZE = 64
OCR_WIDTH = 320
OCR_HEIGHT = 120
OCR_OFFSET = 10
POLL_INTERVAL_SECONDS = 2.0
REQUEST_TIMEOUT_SECONDS = 120.0
HTTP_OK = 200
READY_STATUS = "ready"
ERROR_ID_OK = 0
RECAPTCHA_DEMO_URL = "https://antcpt.com/score_detector/"
RECAPTCHA_DEMO_KEY = "6LcR_okUAAAAAPYrPe-HK_0RULO1aZM15ENyM-Mf"
RECAPTCHA_ACTION = "homepage"
HCAPTCHA_DEMO_URL = "https://accounts.hcaptcha.com/demo"
HCAPTCHA_DEMO_KEY = "10000000-ffff-ffff-ffff-000000000001"
TURNSTILE_DEMO_URL = "https://demo.turnstile.workers.dev"
TURNSTILE_DEMO_KEY = "1x00000000000000000000AA"


class MissingClientKeyError(Exception):
    pass


class LiveHarness:
    dotenv_path = Path(__file__).resolve().parent.parent / ".env"

    @classmethod
    def client_key(cls) -> str:
        from_env = os.environ.get("PUBLIC_CLIENT_KEY")
        if from_env:
            return from_env
        for line in cls.dotenv_path.read_text().splitlines():
            if line.startswith("PUBLIC_CLIENT_KEY="):
                return line.split("=", 1)[1].strip()
        raise MissingClientKeyError("PUBLIC_CLIENT_KEY missing from env and .env")

    @classmethod
    def ocr_body(cls, image_path: Path) -> str:
        image = Image.new("RGB", (OCR_WIDTH, OCR_HEIGHT), "white")
        draw = ImageDraw.Draw(image)
        font = ImageFont.load_default(size=OCR_FONT_SIZE)
        draw.text((OCR_OFFSET, OCR_OFFSET), OCR_TEXT, fill="black", font=font)
        image.save(image_path)
        return base64.b64encode(image_path.read_bytes()).decode()

    @classmethod
    def reads_labels(cls, solution_text: str) -> bool:
        parsed = json.loads(solution_text)
        labels = [click.get("label", "") for click in parsed.get("clicks", [])]
        spelled = "".join(label.split()[-1] for label in labels if label)
        return spelled.lower() == OCR_TEXT.lower()

    @classmethod
    async def create_task(
        cls, client: httpx.AsyncClient, task: dict[str, Any]
    ) -> dict[str, Any]:
        payload = {"clientKey": cls.client_key(), "task": task}
        response = await client.post("/createTask", json=payload)
        return response.json()

    @classmethod
    async def poll(
        cls,
        client: httpx.AsyncClient,
        task_id: str,
        timeout: float = REQUEST_TIMEOUT_SECONDS,
    ) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        payload = {"clientKey": cls.client_key(), "taskId": task_id}
        while time.monotonic() < deadline:
            response = await client.post("/getTaskResult", json=payload)
            reply = response.json()
            if reply.get("status") == READY_STATUS or reply.get("errorId") != ERROR_ID_OK:
                return reply
            await asyncio.sleep(POLL_INTERVAL_SECONDS)
        return {"errorId": 1, "errorCode": "POLL_TIMEOUT"}

    @classmethod
    async def solve(cls, task: dict[str, Any]) -> dict[str, Any]:
        async with httpx.AsyncClient(
            base_url=BASE_URL, timeout=REQUEST_TIMEOUT_SECONDS
        ) as client:
            created = await cls.create_task(client, task)
            if created.get("errorId") != ERROR_ID_OK:
                return created
            return await cls.poll(client, str(created.get("taskId")))


@pytest.mark.live
def test_live_health() -> None:
    response = httpx.get(f"{BASE_URL}/health", timeout=REQUEST_TIMEOUT_SECONDS)
    assert response.status_code == HTTP_OK
    assert response.json()["status"] == "ok"


@pytest.mark.live
def test_live_image_ocr(tmp_path: Path) -> None:
    body = LiveHarness.ocr_body(tmp_path / "ocr.png")
    task = {"type": "ImageToTextTask", "body": body}
    reply = asyncio.run(LiveHarness.solve(task))
    assert reply.get("status") == READY_STATUS
    solution_text = str((reply.get("solution") or {}).get("text")).lower()
    assert OCR_TEXT.lower() in solution_text or LiveHarness.reads_labels(solution_text)


@pytest.mark.live
def test_live_recaptcha_v3() -> None:
    task = {
        "type": "RecaptchaV3TaskProxyless",
        "websiteURL": RECAPTCHA_DEMO_URL,
        "websiteKey": RECAPTCHA_DEMO_KEY,
        "pageAction": RECAPTCHA_ACTION,
    }
    reply = asyncio.run(LiveHarness.solve(task))
    assert reply.get("status") == READY_STATUS
    solution = reply.get("solution") or {}
    assert solution.get("gRecaptchaResponse")


@pytest.mark.live
@pytest.mark.skipif(os.environ.get("LIVE_EXTRA") != "1", reason="set LIVE_EXTRA=1")
def test_live_extra_captchas() -> None:
    tasks = [
        {
            "type": "HCaptchaTaskProxyless",
            "websiteURL": HCAPTCHA_DEMO_URL,
            "websiteKey": HCAPTCHA_DEMO_KEY,
        },
        {
            "type": "TurnstileTaskProxyless",
            "websiteURL": TURNSTILE_DEMO_URL,
            "websiteKey": TURNSTILE_DEMO_KEY,
        },
    ]
    for task in tasks:
        reply = asyncio.run(LiveHarness.solve(task))
        assert reply.get("status") == READY_STATUS or reply.get("errorId") != ERROR_ID_OK
