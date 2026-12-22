"""Playwright page driver used by live hard tests.

Runs inside the engine container (the gateway image has no browser).
Reads one JSON request from stdin and writes one JSON result to stdout.
"""

from __future__ import annotations

import asyncio
import base64
import json
import sys
from typing import Any

from playwright.async_api import Page

DEFAULT_WAIT_MS = 4000
DEFAULT_LOAD_WAIT_MS = 2500
ACTION_WAIT_MS = 1500
CLICK_TIMEOUT_MS = 15000
PAGE_TIMEOUT_MS = 45000
VIEWPORT_WIDTH = 1280
VIEWPORT_HEIGHT = 900
TEXT_LIMIT = 2400

FILL_JS = """
([names, value]) => {
  for (const name of names) {
    for (const el of document.querySelectorAll(`[name="${name}"]`)) {
      el.value = value;
      el.dispatchEvent(new Event('input', {bubbles: true}));
      el.dispatchEvent(new Event('change', {bubbles: true}));
    }
  }
}
"""

SUBMIT_JS = """
(selector) => {
  const form = selector ? document.querySelector(selector) : document.querySelector('form');
  if (!form) { return 'no-form'; }
  form.submit();
  return 'submitted';
}
"""


class PageDriver:
    """Dispatches one browser scenario request."""

    def __init__(self) -> None:
        self._request: dict[str, Any] = {}

    async def dispatch_request(self, request: dict[str, Any]) -> dict[str, Any]:
        self._request = request
        handlers = {
            "submit": self._submit,
            "capture": self._capture,
            "text": self._text,
        }
        mode = str(request.get("mode", "submit"))
        return await handlers[mode]()

    async def _submit(self) -> dict[str, Any]:
        browser, page = await self._open_browser()
        await self._goto(page, self._request["url"])
        await self._fill_fields(page)
        await self._run_action(page)
        await page.wait_for_timeout(int(self._request.get("wait_ms", DEFAULT_WAIT_MS)))
        page_result = await self._collect(page)
        await browser.close()
        return page_result

    async def _capture(self) -> dict[str, Any]:
        browser, page = await self._open_browser()
        await self._goto(page, self._request["url"])
        locator = page.locator(self._request["selector"]).first
        png = await locator.screenshot()
        page_text = (await page.inner_text("body"))[:TEXT_LIMIT]
        await browser.close()
        return {"ok": True, "image": base64.b64encode(png).decode(), "text": page_text}

    async def _text(self) -> dict[str, Any]:
        browser, page = await self._open_browser()
        response = await page.goto(
            self._request["url"],
            timeout=int(self._request.get("timeout_ms", PAGE_TIMEOUT_MS)),
        )
        page_text = await page.inner_text("body")
        status = response.status if response else 0
        await browser.close()
        return {"ok": True, "status": status, "text": page_text[:TEXT_LIMIT]}

    async def _open_browser(self) -> tuple[Any, Page]:
        from playwright.async_api import async_playwright as starter

        playwright = await starter().start()
        browser = await playwright.chromium.launch(
            headless=True,
            args=[
                "--disable-blink-features=AutomationControlled",
                "--no-sandbox",
                "--disable-dev-shm-usage",
            ],
        )
        viewport = {"width": VIEWPORT_WIDTH, "height": VIEWPORT_HEIGHT}
        return browser, await browser.new_page(viewport=viewport)

    async def _goto(self, page: Page, url: str) -> None:
        await page.goto(url, wait_until="domcontentloaded", timeout=PAGE_TIMEOUT_MS)
        await page.wait_for_timeout(DEFAULT_LOAD_WAIT_MS)

    async def _fill_fields(self, page: Page) -> None:
        names = self._request.get("fields", [])
        value = self._request.get("value", "")
        if names:
            await page.evaluate(FILL_JS, [names, value])
        selector = self._request.get("fill_selector")
        if selector:
            await page.fill(selector, value)

    async def _run_action(self, page: Page) -> None:
        action = str(self._request.get("action", "click"))
        if action == "form_submit":
            await self._form_submit(page)
        if action == "click":
            await self._click(page)
        if action == "click_js":
            await page.evaluate(self._request["click_js"])
            await page.wait_for_timeout(ACTION_WAIT_MS)

    async def _form_submit(self, page: Page) -> None:
        selector = self._request.get("form_selector")
        await page.evaluate(SUBMIT_JS, selector)
        await page.wait_for_timeout(ACTION_WAIT_MS)

    async def _click(self, page: Page) -> None:
        selector = self._request.get("click_selector")
        if selector:
            await page.locator(selector).first.click(timeout=CLICK_TIMEOUT_MS)
            return
        label = self._request.get("click_text")
        await page.get_by_role("button", name=label, exact=False).first.click(
            timeout=CLICK_TIMEOUT_MS
        )

    async def _collect(self, page: Page) -> dict[str, Any]:
        page_text = (await page.inner_text("body"))[:TEXT_LIMIT]
        lowered = page_text.lower()
        success_terms = [term.lower() for term in self._request.get("success", [])]
        failure_terms = [term.lower() for term in self._request.get("failure", [])]
        success = any(term in lowered for term in success_terms) if success_terms else None
        failure = any(term in lowered for term in failure_terms)
        return {
            "ok": True,
            "url": page.url,
            "text": page_text,
            "success": success,
            "failure": failure,
        }


class DriverCli:
    """Entry point reading stdin and writing one JSON line to stdout."""

    @classmethod
    def emit_response(cls) -> None:
        request = json.load(sys.stdin)
        response = asyncio.run(PageDriver().dispatch_request(request))
        sys.stdout.write(json.dumps(response) + "\n")


if __name__ == "__main__":
    DriverCli.emit_response()
