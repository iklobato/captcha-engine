import asyncio
from pathlib import Path

import httpx
from fastapi import FastAPI

from gateway.app import CreateApp, GatewaySettings

HTTP_OK = 200
PUBLIC_KEY = "pub-demo"
SUPPORTED_TYPES = (
    "RecaptchaV3TaskProxyless",
    "RecaptchaV3TaskProxylessM1",
    "RecaptchaV3TaskProxylessM1S7",
    "RecaptchaV3TaskProxylessM1S9",
    "RecaptchaV3EnterpriseTask",
    "RecaptchaV3EnterpriseTaskM1",
    "NoCaptchaTaskProxyless",
    "RecaptchaV2TaskProxyless",
    "RecaptchaV2EnterpriseTaskProxyless",
    "HCaptchaTaskProxyless",
    "TurnstileTaskProxyless",
    "TurnstileTaskProxylessM1",
    "ImageToTextTask",
    "ImageToTextTaskMuggle",
    "ImageToTextTaskM1",
    "HCaptchaClassification",
    "ReCaptchaV2Classification",
    "FunCaptchaClassification",
    "AwsClassification",
)


class DemoHarness:
    @classmethod
    def app(cls, tmp_path: Path) -> FastAPI:
        settings = GatewaySettings(
            log_path=str(tmp_path / "tasks.jsonl"),
            public_client_key=PUBLIC_KEY,
        )
        return CreateApp(settings=settings)

    @classmethod
    async def get(cls, app: FastAPI, path: str) -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://gw") as client:
            return await client.get(path)


def test_demo_page_lists_all_types_and_injects_key(tmp_path: Path) -> None:
    app = DemoHarness.app(tmp_path)
    resp = asyncio.run(DemoHarness.get(app, "/demo"))
    assert resp.status_code == HTTP_OK
    assert "text/html" in resp.headers["content-type"]
    body = resp.text
    assert f'const PUBLIC_KEY = "{PUBLIC_KEY}"' in body
    for type_name in SUPPORTED_TYPES:
        assert type_name in body
