"""hCaptcha solver using Playwright browser automation and a vision model.

Replaces the upstream checkbox-only solver: when a challenge appears, the
canvas image is sent to a vision model that returns click points, which are
clicked on the page by mouse coordinates until a token is issued.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import os
import re
from dataclasses import dataclass
from typing import Any

import httpx
from PIL import Image
from playwright.async_api import Browser, Playwright, async_playwright
from playwright.async_api import Error as PlaywrightError

from ..core.config import Config

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
VIEWPORT_WIDTH = 1920
VIEWPORT_HEIGHT = 1080
MOUSE_START_X = 400
MOUSE_START_Y = 300
MOUSE_SETTLE_SECONDS = 1
MS_PER_SECOND = 1000
MIN_TOKEN_LENGTH = 20
RETRY_SLEEP_SECONDS = 2
CHECKBOX_TIMEOUT_MS = 15_000
INITIAL_WAIT_SECONDS = 4
MAX_CHALLENGE_ROUNDS = 10
POLL_SLEEP_SECONDS = 2
SUBMIT_WAIT_SECONDS = 3
CLICK_SETTLE_SECONDS = 0.4
SKIP_WAIT_SECONDS = 3
UPSCALE_FACTOR = 2
VISION_TIMEOUT_SECONDS = 90.0
MAX_OUTPUT_TOKENS = 1500
COORDINATE_MAX = 1000.0
DEFAULT_MODEL = "anthropic/claude-sonnet-5.5"
POINT_PROMPT_TEMPLATE = (
    "This picture has a question at the top: {prompt}. {guidance} "
    'Return ONLY JSON array of click points [{{"x":<0-1000>,"y":<0-1000>}}] '
    "at the center of each matching object. [] if none."
)
ICON_GUIDANCE = (
    "Click the center of each matching item. The challenge can be a grid of "
    "image cells, cutout icons or characters. Match the question or example shown."
)
POINT_PATTERN = re.compile(r"\[.*\]", re.DOTALL)
HCAPTCHA_URL_MARKER = "hcaptcha.html"
CHALLENGE_URL_MARKER = "frame=challenge"
DRAG_MARKER = "drag"
CHALLENGE_VIEW_SELECTOR = ".challenge-view"
SKIP_SELECTOR = 'div[title^="Skip Challenge"]'
PROMPT_SELECTOR = "#prompt-question"
CANVAS_SELECTOR = "canvas"
SUBMIT_SELECTOR = ".button-submit"
CHECKBOX_FRAME_SELECTOR = (
    'iframe[title="Widget containing checkbox for hCaptcha security challenge"]'
)
CHECKBOX_SELECTOR = "#checkbox"

_STEALTH_JS = """
Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
Object.defineProperty(navigator, 'languages', {get: () => ['en-US', 'en']});
Object.defineProperty(navigator, 'plugins', {get: () => [1, 2, 3, 4, 5]});
window.chrome = {runtime: {}, loadTimes: () => {}, csi: () => {}};
"""

_EXTRACT_HCAPTCHA_TOKEN_JS = """
() => {
    const textarea = document.querySelector('[name="h-captcha-response"]')
        || document.querySelector('[name="g-recaptcha-response"]');
    if (textarea && textarea.value && textarea.value.length > 20) {
        return textarea.value;
    }
    if (window.hcaptcha && typeof window.hcaptcha.getResponse === 'function') {
        const resp = window.hcaptcha.getResponse();
        if (resp && resp.length > 20) return resp;
    }
    return null;
}
"""


class HCaptchaSolveError(Exception):
    """Raised when the hCaptcha challenge does not yield a token."""


@dataclass(frozen=True)
class HCaptchaTarget:
    website_url: str


class PointDetector:
    """Asks a vision model for click points on an hCaptcha canvas image."""

    def __init__(self, config: Config) -> None:
        self._config = config

    async def locate_points(self, screenshot: bytes, prompt: str) -> list[tuple[float, float]]:
        payload = self._payload(prompt, self._encode_image(screenshot))
        async with httpx.AsyncClient(timeout=VISION_TIMEOUT_SECONDS) as client:
            response = await client.post(
                self._endpoint(), headers=self._headers(), json=payload
            )
        response.raise_for_status()
        return self._parse_points(self._message_text(response.json()))

    def _encode_image(self, screenshot: bytes) -> str:
        image = Image.open(io.BytesIO(screenshot))
        resized = image.resize(
            (image.width * UPSCALE_FACTOR, image.height * UPSCALE_FACTOR)
        )
        buffer = io.BytesIO()
        resized.save(buffer, format="PNG")
        return base64.b64encode(buffer.getvalue()).decode()

    def _payload(self, prompt: str, image_b64: str) -> dict[str, Any]:
        question = POINT_PROMPT_TEMPLATE.format(prompt=prompt, guidance=ICON_GUIDANCE)
        return {
            "model": self._model(),
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": question},
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:image/png;base64,{image_b64}"},
                        },
                    ],
                }
            ],
            "max_tokens": MAX_OUTPUT_TOKENS,
            "temperature": 0,
        }

    def _parse_points(self, text: str) -> list[tuple[float, float]]:
        match = POINT_PATTERN.search(text)
        if match is None:
            return []
        points: list[tuple[float, float]] = []
        for entry in self._decode_array(match.group(0)):
            if isinstance(entry, dict) and "x" in entry and "y" in entry:
                points.append((float(entry["x"]), float(entry["y"])))
        return points

    def _decode_array(self, raw_text: str) -> list[Any]:
        try:
            decoded = json.loads(raw_text)
        except json.JSONDecodeError:
            return []
        if isinstance(decoded, list):
            return decoded
        return []

    def _model(self) -> str:
        return os.environ.get("HCAPTCHA_MODEL") or self._config.captcha_model or DEFAULT_MODEL

    def _endpoint(self) -> str:
        return f"{self._config.captcha_base_url}/chat/completions"

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._config.captcha_api_key}"}

    def _message_text(self, response_body: dict[str, Any]) -> str:
        return response_body["choices"][0]["message"].get("content") or ""


class HCaptchaSolver:
    """Solves HCaptchaTaskProxyless tasks via headless Chromium."""

    def __init__(self, config: Config, browser: Browser | None = None) -> None:
        self._config = config
        self._playwright: Playwright | None = None
        self._browser: Browser | None = browser

    async def start(self) -> None:
        if self._browser is not None:
            return
        self._playwright = await async_playwright().start()
        self._browser = await self._playwright.chromium.launch(
            headless=self._config.browser_headless,
            args=[
                "--disable-blink-features=AutomationControlled",
                "--no-sandbox",
                "--disable-dev-shm-usage",
                "--disable-gpu",
            ],
        )
        logging.getLogger(__name__).info("HCaptchaSolver browser started")

    async def stop(self) -> None:
        if self._playwright is not None:
            if self._browser is not None:
                await self._browser.close()
            await self._playwright.stop()
        logging.getLogger(__name__).info("HCaptchaSolver stopped")

    async def solve(self, params: dict[str, Any]) -> dict[str, Any]:
        target = HCaptchaTarget(website_url=params["websiteURL"])
        for attempt in range(self._config.captcha_retries):
            token = await self._try_solve(target, attempt + 1)
            if token is not None:
                return {"gRecaptchaResponse": token}
            await asyncio.sleep(RETRY_SLEEP_SECONDS)
        raise HCaptchaSolveError(
            f"hCaptcha failed after {self._config.captcha_retries} attempts"
        )

    async def _try_solve(self, target: HCaptchaTarget, attempt: int) -> str | None:
        try:
            return await self._solve_once(target)
        except (HCaptchaSolveError, httpx.HTTPError, PlaywrightError, TimeoutError) as exc:
            logging.getLogger(__name__).warning(
                "hCaptcha attempt %d/%d failed: %s",
                attempt,
                self._config.captcha_retries,
                exc,
            )
            return None

    async def _solve_once(self, target: HCaptchaTarget) -> str:
        assert self._browser is not None
        context = await self._browser.new_context(
            user_agent=USER_AGENT,
            viewport={"width": VIEWPORT_WIDTH, "height": VIEWPORT_HEIGHT},
            locale="en-US",
        )
        page = await context.new_page()
        await page.add_init_script(_STEALTH_JS)
        try:
            timeout_ms = self._config.browser_timeout * MS_PER_SECOND
            await page.goto(target.website_url, wait_until="networkidle", timeout=timeout_ms)
            await page.mouse.move(MOUSE_START_X, MOUSE_START_Y)
            await asyncio.sleep(MOUSE_SETTLE_SECONDS)
            return self._require_token(await self._solve_challenge(page))
        finally:
            await context.close()

    def _require_token(self, token: str | None) -> str:
        if not self._valid_token(token):
            raise HCaptchaSolveError(f"Invalid hCaptcha token: {token!r}")
        assert token is not None
        logging.getLogger(__name__).info("Got hCaptcha token (len=%d)", len(token))
        return token

    def _valid_token(self, token: str | None) -> bool:
        return isinstance(token, str) and len(token) > MIN_TOKEN_LENGTH

    async def _solve_challenge(self, page: Any) -> str | None:
        checkbox_frame = page.frame_locator(CHECKBOX_FRAME_SELECTOR)
        await checkbox_frame.locator(CHECKBOX_SELECTOR).click(timeout=CHECKBOX_TIMEOUT_MS)
        await asyncio.sleep(INITIAL_WAIT_SECONDS)
        detector = PointDetector(self._config)
        for _ in range(MAX_CHALLENGE_ROUNDS):
            token = await self._extract_token(page)
            if self._valid_token(token):
                return token
            await self._challenge_round(page, detector)
        return await self._extract_token(page)

    async def _challenge_round(self, page: Any, detector: PointDetector) -> None:
        frame = self._challenge_frame(page)
        if frame is None:
            await asyncio.sleep(POLL_SLEEP_SECONDS)
            return
        prompt = await self._challenge_prompt(frame)
        if DRAG_MARKER in prompt.lower():
            await self._skip_drag_challenge(frame)
            return
        await self._solve_canvas(page, frame, detector)

    def _challenge_frame(self, page: Any) -> Any | None:
        return next(
            (
                frame
                for frame in page.frames
                if HCAPTCHA_URL_MARKER in frame.url and CHALLENGE_URL_MARKER in frame.url
            ),
            None,
        )

    async def _challenge_prompt(self, frame: Any) -> str:
        prompt = await frame.locator(PROMPT_SELECTOR).inner_text()
        return prompt.strip()

    async def _skip_drag_challenge(self, frame: Any) -> None:
        skip_buttons = frame.locator(SKIP_SELECTOR)
        for index in range(await skip_buttons.count()):
            button = skip_buttons.nth(index)
            bounds = await button.bounding_box()
            if bounds is not None and bounds["width"] > 0:
                await button.click()
                break
        await asyncio.sleep(SKIP_WAIT_SECONDS)

    async def _solve_canvas(self, page: Any, frame: Any, detector: PointDetector) -> None:
        challenge_view = frame.locator(CHALLENGE_VIEW_SELECTOR).first
        prompt = await self._challenge_prompt(frame)
        screenshot = await challenge_view.screenshot()
        points = await detector.locate_points(screenshot, prompt)
        bounds = await challenge_view.bounding_box()
        if bounds is None:
            return
        for point in points:
            await self._click_point(page, bounds, point)
        await self._submit(frame)

    async def _click_point(
        self, page: Any, bounds: dict[str, float], point: tuple[float, float]
    ) -> None:
        normalized_x = max(0, min(COORDINATE_MAX, point[0]))
        normalized_y = max(0, min(COORDINATE_MAX, point[1]))
        click_x = bounds["x"] + bounds["width"] * normalized_x / COORDINATE_MAX
        click_y = bounds["y"] + bounds["height"] * normalized_y / COORDINATE_MAX
        await page.mouse.click(click_x, click_y)
        await asyncio.sleep(CLICK_SETTLE_SECONDS)

    async def _submit(self, frame: Any) -> None:
        await frame.locator(SUBMIT_SELECTOR).first.click()
        await asyncio.sleep(SUBMIT_WAIT_SECONDS)

    async def _extract_token(self, page: Any) -> str | None:
        token = await page.evaluate(_EXTRACT_HCAPTCHA_TOKEN_JS)
        if isinstance(token, str) and len(token) > MIN_TOKEN_LENGTH:
            return token
        return None
