"""reCAPTCHA v2 solver using Playwright browser automation and a vision model.

Replaces the upstream audio challenge transcriptor: Google blocks the audio
download from headless browsers, so the image grid challenge is solved by a
vision model that receives the whole grid and returns the matching tiles.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import re
from dataclasses import dataclass
from math import isqrt
from typing import Any

import httpx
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
MOUSE_SETTLE_SECONDS = 0.5
MS_PER_SECOND = 1000
MIN_TOKEN_LENGTH = 20
RETRY_SLEEP_SECONDS = 2
CHECKBOX_TIMEOUT_MS = 15_000
BOX_WAIT_SECONDS = 4.0
ROUND_IDLE_SECONDS = 1.0
MAX_GRID_ROUNDS = 30
CLICK_SETTLE_SECONDS = 0.3
VERIFY_WAIT_SECONDS = 4.0
SETTLE_SECONDS = 0.8
STATIC_GRID_SIZE = 4
RESET_CHECK_SECONDS = 1.0
LOAD_POLL_ATTEMPTS = 30
LOAD_POLL_SECONDS = 0.3
VISION_TIMEOUT_SECONDS = 90.0
MAX_OUTPUT_TOKENS = 2000
DEFAULT_MODEL = "anthropic/claude-sonnet-5.6"
QUESTION_TEMPLATE = (
    "This image is a {grid}x{grid} grid of photos (rows top to bottom, columns "
    "left to right). Tile numbers are 0 to {last}, row-major: top-left is 0, "
    "top-right is {right}. Which tiles contain: {prompt}? Include small or "
    "partial objects. Reply ONLY with a JSON array of tile numbers, [] if none."
)
TILE_ARRAY_PATTERN = re.compile(r"\[.*?\]", re.DOTALL)
REPLY_PREVIEW_LENGTH = 80
BFRAME_MARKER = "bframe"
TILE_SELECTOR = "td.rc-imageselect-tile"
GRID_TARGET_SELECTOR = "#rc-imageselect-target"
PROMPT_SELECTOR = "strong"
VERIFY_SELECTOR = "#recaptcha-verify-button"

_STEALTH_JS = """
Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
Object.defineProperty(navigator, 'languages', {get: () => ['en-US', 'en']});
Object.defineProperty(navigator, 'plugins', {get: () => [1, 2, 3, 4, 5]});
window.chrome = {runtime: {}, loadTimes: () => {}, csi: () => {}};
"""

_EXTRACT_TOKEN_JS = """
() => {
    const textarea = document.querySelector('#g-recaptcha-response')
        || document.querySelector('[name="g-recaptcha-response"]');
    if (textarea && textarea.value && textarea.value.length > 20) {
        return textarea.value;
    }
    const gr = window.grecaptcha?.enterprise || window.grecaptcha;
    if (gr && typeof gr.getResponse === 'function') {
        const resp = gr.getResponse();
        if (resp && resp.length > 20) return resp;
    }
    return null;
}
"""

_EXECUTE_INVISIBLE_JS = """
([key]) => new Promise((resolve, reject) => {
    const gr = window.grecaptcha?.enterprise || window.grecaptcha;
    if (!gr) { reject(new Error('grecaptcha not found')); return; }
    gr.ready(() => {
        gr.execute(key).then(resolve).catch(reject);
    });
});
"""

_SELECTED_STATE_JS = """
(ids) => {
    const states = {};
    for (const id of ids) {
        const tile = document.querySelector('td[id="' + id + '"]');
        states[id] = tile ? /selected/.test(tile.className) : false;
    }
    return states;
}
"""

_LOADED_STATE_JS = """
(ids) => {
    const states = {};
    for (const id of ids) {
        const image = document.querySelector('td[id="' + id + '"] img');
        states[id] = image ? image.complete && image.naturalWidth > 0 : true;
    }
    return states;
}
"""


class RecaptchaSolveError(Exception):
    """Raised when the grid challenge does not yield a token."""


@dataclass(frozen=True)
class RecaptchaTarget:
    website_url: str
    website_key: str
    invisible: bool


class TileClassifier:
    """Asks a vision model which grid tiles contain the requested object."""

    def __init__(self, config: Config) -> None:
        self._config = config

    async def select_tiles(self, screenshot: bytes, prompt: str, grid: int) -> set[int]:
        payload = self._payload(prompt, self._encode_b64(screenshot), grid)
        async with httpx.AsyncClient(timeout=VISION_TIMEOUT_SECONDS) as client:
            response = await client.post(self._endpoint(), headers=self._headers(), json=payload)
            response.raise_for_status()
            reply_text = self._message_text(response.json())
        return self._parse_tiles(reply_text, grid)

    def _parse_tiles(self, reply_text: str, grid: int) -> set[int]:
        match = TILE_ARRAY_PATTERN.search(reply_text)
        if match is None:
            raise RecaptchaSolveError(f"Vision model returned no tile array: {reply_text[:REPLY_PREVIEW_LENGTH]!r}")
        tile_list = self._decode_array(match.group(0), reply_text)
        limit = grid * grid
        return {tile for tile in tile_list if isinstance(tile, int) and 0 <= tile < limit}

    def _decode_array(self, array_text: str, reply_text: str) -> list[Any]:
        try:
            decoded = json.loads(array_text)
        except json.JSONDecodeError as exc:
            raise RecaptchaSolveError(
                f"Vision model returned invalid JSON: {reply_text[:REPLY_PREVIEW_LENGTH]!r}"
            ) from exc
        if not isinstance(decoded, list):
            raise RecaptchaSolveError(
                f"Vision model returned non-list: {reply_text[:REPLY_PREVIEW_LENGTH]!r}"
            )
        return decoded

    def _encode_b64(self, raw_bytes: bytes) -> str:
        return base64.b64encode(raw_bytes).decode()

    def _payload(self, prompt: str, image_b64: str, grid: int) -> dict[str, Any]:
        question = QUESTION_TEMPLATE.format(
            grid=grid, last=grid * grid - 1, right=grid - 1, prompt=prompt
        )
        return {
            "model": self._model(),
            "messages": self._messages(question, image_b64),
            "max_tokens": MAX_OUTPUT_TOKENS,
            "temperature": 0,
        }

    def _messages(self, question: str, image_b64: str) -> list[dict[str, Any]]:
        return [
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
        ]

    def _model(self) -> str:
        return os.environ.get("RECAPTCHA_MODEL") or self._config.captcha_model or DEFAULT_MODEL

    def _endpoint(self) -> str:
        return f"{self._config.captcha_base_url}/chat/completions"

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._config.captcha_api_key}"}

    def _message_text(self, response_body: dict[str, Any]) -> str:
        return response_body["choices"][0]["message"].get("content") or ""


class RecaptchaV2Solver:
    """Solves reCAPTCHA v2 tasks via headless Chromium and the image grid."""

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
        logging.getLogger(__name__).info("RecaptchaV2Solver browser started")

    async def stop(self) -> None:
        if self._playwright is not None:
            if self._browser is not None:
                await self._browser.close()
            await self._playwright.stop()
        logging.getLogger(__name__).info("RecaptchaV2Solver stopped")

    async def solve(self, params: dict[str, Any]) -> dict[str, Any]:
        target = RecaptchaTarget(
            website_url=params["websiteURL"],
            website_key=params["websiteKey"],
            invisible=params.get("isInvisible", False),
        )
        for attempt in range(self._config.captcha_retries):
            token = await self._try_solve(target, attempt + 1)
            if token is not None:
                return {"gRecaptchaResponse": token}
            await asyncio.sleep(RETRY_SLEEP_SECONDS)
        raise RecaptchaSolveError(
            f"reCAPTCHA v2 failed after {self._config.captcha_retries} attempts"
        )

    async def _try_solve(self, target: RecaptchaTarget, attempt: int) -> str | None:
        try:
            return await self._solve_once(target)
        except (RecaptchaSolveError, httpx.HTTPError, PlaywrightError, TimeoutError) as exc:
            logging.getLogger(__name__).warning(
                "reCAPTCHA v2 attempt %d/%d failed: %s",
                attempt,
                self._config.captcha_retries,
                exc,
            )
            return None

    async def _solve_once(self, target: RecaptchaTarget) -> str:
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
            token = await self._obtain_token(page, target)
            return self._require_token(token)
        finally:
            await context.close()

    async def _obtain_token(self, page: Any, target: RecaptchaTarget) -> str | None:
        if target.invisible:
            return await page.evaluate(_EXECUTE_INVISIBLE_JS, [target.website_key])
        return await self._solve_checkbox(page)

    def _require_token(self, token: str | None) -> str:
        if not self._valid_token(token):
            raise RecaptchaSolveError(f"Invalid reCAPTCHA v2 token: {token!r}")
        assert token is not None
        logging.getLogger(__name__).info("Got reCAPTCHA v2 token (len=%d)", len(token))
        return token

    def _valid_token(self, token: str | None) -> bool:
        return isinstance(token, str) and len(token) > MIN_TOKEN_LENGTH

    async def _solve_checkbox(self, page: Any) -> str | None:
        checkbox_frame = page.frame_locator('iframe[title="reCAPTCHA"]').first
        await checkbox_frame.locator("#recaptcha-anchor").click(timeout=CHECKBOX_TIMEOUT_MS)
        await asyncio.sleep(BOX_WAIT_SECONDS)
        token = await self._extract_token(page)
        if self._valid_token(token):
            return token
        logging.getLogger(__name__).info("reCAPTCHA challenge detected, solving image grid")
        return await self._solve_grid_challenge(page, TileClassifier(self._config))

    async def _solve_grid_challenge(self, page: Any, classifier: TileClassifier) -> str | None:
        for _ in range(MAX_GRID_ROUNDS):
            token = await self._extract_token(page)
            if self._valid_token(token):
                return token
            await self._grid_round(page, classifier)
        return await self._extract_token(page)

    async def _grid_round(self, page: Any, classifier: TileClassifier) -> None:
        frame = self._challenge_frame(page)
        tile_count = await self._tile_count(frame)
        if tile_count == 0:
            await asyncio.sleep(ROUND_IDLE_SECONDS)
            return
        grid = isqrt(tile_count)
        prompt = await self._challenge_prompt(frame)
        screenshot = await frame.locator(GRID_TARGET_SELECTOR).screenshot()
        selected = await classifier.select_tiles(screenshot, prompt, grid)
        if not selected:
            await self._submit(frame)
            return
        indices = sorted(selected)
        await self._click_tiles(frame, indices)
        await self._after_clicks(frame, grid, indices)

    async def _tile_count(self, frame: Any | None) -> int:
        if frame is None:
            return 0
        return await frame.locator(TILE_SELECTOR).count()

    async def _after_clicks(self, frame: Any, grid: int, indices: list[int]) -> None:
        if grid == STATIC_GRID_SIZE:
            await self._submit(frame)
            return
        await asyncio.sleep(RESET_CHECK_SECONDS)
        identifiers = [str(index) for index in indices]
        states = await frame.evaluate(_SELECTED_STATE_JS, identifiers)
        if any(states.values()):
            await self._submit(frame)
            return
        await self._wait_tiles_loaded(frame, identifiers)
        await asyncio.sleep(SETTLE_SECONDS)

    def _challenge_frame(self, page: Any) -> Any | None:
        return next((frame for frame in page.frames if BFRAME_MARKER in frame.url), None)

    async def _challenge_prompt(self, frame: Any) -> str:
        prompt = await frame.locator(PROMPT_SELECTOR).first.inner_text()
        return prompt.strip()

    async def _click_tiles(self, frame: Any, indices: list[int]) -> None:
        for index in indices:
            tile = frame.locator(f'td[id="{index}"]')
            await tile.scroll_into_view_if_needed()
            await tile.click()
            await asyncio.sleep(CLICK_SETTLE_SECONDS)

    async def _submit(self, frame: Any) -> None:
        await frame.locator(VERIFY_SELECTOR).click()
        await asyncio.sleep(VERIFY_WAIT_SECONDS)

    async def _wait_tiles_loaded(self, frame: Any, identifiers: list[str]) -> None:
        for _ in range(LOAD_POLL_ATTEMPTS):
            states = await frame.evaluate(_LOADED_STATE_JS, identifiers)
            if all(states.values()):
                return
            await asyncio.sleep(LOAD_POLL_SECONDS)

    async def _extract_token(self, page: Any) -> str | None:
        token = await page.evaluate(_EXTRACT_TOKEN_JS)
        return token if isinstance(token, str) else None
