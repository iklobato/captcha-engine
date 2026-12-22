import json
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import HTMLResponse

DEMO_PAGE_PATH = Path(__file__).with_name("static") / "demo.html"
DEMO_PATHS = ("/", "/demo")
KEY_PLACEHOLDER = "__PUBLIC_CLIENT_KEY__"


class DemoPage:
    def __init__(self, public_client_key: str) -> None:
        self.public_client_key = public_client_key

    def register(self, app: FastAPI) -> None:
        for path in DEMO_PATHS:
            app.add_api_route(path, self.page, methods=["GET"])

    async def page(self) -> HTMLResponse:
        html = DEMO_PAGE_PATH.read_text(encoding="utf-8")
        return HTMLResponse(html.replace(KEY_PLACEHOLDER, json.dumps(self.public_client_key)))
