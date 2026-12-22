"""Image classification solver for hCaptcha, reCAPTCHA v2, FunCaptcha and AWS.

Patched copy of the upstream solver with tolerant JSON extraction: strong
vision models often add prose before the JSON object despite the prompt.
"""

from __future__ import annotations

import base64
import binascii
import io
import json
import logging
import re
from dataclasses import dataclass
from typing import Any

import httpx
from openai import APIError, AsyncOpenAI
from PIL import Image

from ..core.config import Config

MAX_OUTPUT_TOKENS = 512
TEMPERATURE = 0.05
TEXT_ANSWER_KEYS = ("objects", "answer")
OBJECT_PATTERN = re.compile(r"\{.*\}", re.DOTALL)
FENCE_PATTERN = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL)

HCAPTCHA_SYSTEM_PROMPT = """\
You are an image classification assistant for HCaptcha challenges.
Given a question and one or more base64-encoded images, determine which images match the question.

Return STRICT JSON only. No markdown, no extra text.

For single-image questions (is this image X?):
{"answer": true}  or  {"answer": false}

For multi-image grid questions (select all images containing X):
{"answer": [0, 2, 5]}
where numbers are 0-indexed positions of matching images.

Rules:
- Return ONLY the JSON object, nothing else.
- Be precise with your classification.
"""

RECAPTCHA_V2_SYSTEM_PROMPT = """\
You are an image classification assistant for reCAPTCHA v2 challenges.
Given a question and a grid image (3x3 or 4x4), identify which cells match the question.

The image cells are numbered 0-8 (3x3) or 0-15 (4x4), left-to-right, top-to-bottom.

Return STRICT JSON only:
{"objects": [0, 3, 6]}
where numbers are 0-indexed positions of matching cells.

Rules:
- Return ONLY the JSON object, nothing else.
- If no cells match, return {"objects": []}.
"""

FUNCAPTCHA_SYSTEM_PROMPT = """\
You are an image classification assistant for FunCaptcha challenges.
Given a question and a grid image (typically 2x3 = 6 cells), identify which cell
is the correct answer.

Cells are numbered 0-5, left-to-right, top-to-bottom.

Return STRICT JSON only:
{"objects": [3]}
where the number is the 0-indexed position of the correct cell.

Rules:
- Return ONLY the JSON object, nothing else.
- Usually only one cell is correct.
"""

AWS_SYSTEM_PROMPT = """\
You are an image classification assistant for AWS CAPTCHA challenges.
Given a question and one or more images, identify the correct answer.

Return STRICT JSON only:
{"objects": [1]}
where the number is the 0-indexed position of the matching image.

Rules:
- Return ONLY the JSON object, nothing else.
"""


class ClassificationError(Exception):
    """Raised when the model answer cannot be parsed as a JSON object."""


@dataclass(frozen=True)
class ClassificationRequest:
    system_prompt: str
    question: str
    images: list[str]


class ClassificationSolver:
    """Solves image classification captchas using a vision model."""

    def __init__(self, config: Config) -> None:
        self._config = config

    async def solve(self, params: dict[str, Any]) -> dict[str, Any]:
        images = self._extract_images(params)
        if not images:
            raise ClassificationError("No image data provided")
        request = ClassificationRequest(
            system_prompt=self._prompt_for(str(params.get("type", ""))),
            question=self._question_for(params),
            images=images,
        )
        return await self._classify(request)

    def _prompt_for(self, task_type: str) -> str:
        prompts = {
            "HCaptchaClassification": HCAPTCHA_SYSTEM_PROMPT,
            "ReCaptchaV2Classification": RECAPTCHA_V2_SYSTEM_PROMPT,
            "FunCaptchaClassification": FUNCAPTCHA_SYSTEM_PROMPT,
            "AwsClassification": AWS_SYSTEM_PROMPT,
        }
        return prompts.get(task_type, RECAPTCHA_V2_SYSTEM_PROMPT)

    def _question_for(self, params: dict[str, Any]) -> str:
        return str(params.get("question", "") or params.get("queries", ""))

    def _extract_images(self, params: dict[str, Any]) -> list[str]:
        images: list[str] = []
        if params.get("image"):
            images.append(str(params["image"]))
        images.extend(self._list_images(params.get("images")))
        if not images and params.get("body"):
            images.append(str(params["body"]))
        queries = params.get("queries")
        if isinstance(queries, list):
            images.extend(str(item) for item in queries)
        return images

    def _list_images(self, value: Any) -> list[str]:
        if isinstance(value, list):
            return [str(item) for item in value]
        if isinstance(value, str):
            return [value]
        return []

    async def _classify(self, request: ClassificationRequest) -> dict[str, Any]:
        content = self._content(request)
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": request.system_prompt},
            {"role": "user", "content": content},
        ]
        last_error: Exception | None = None
        for attempt in range(self._config.captcha_retries):
            try:
                raw = await self._ask(messages)
                return self._parse_json(raw)
            except (APIError, ClassificationError, json.JSONDecodeError, httpx.HTTPError) as exc:
                last_error = exc
                logging.getLogger(__name__).warning(
                    "Classification attempt %d failed: %s", attempt + 1, exc
                )
        raise ClassificationError(
            f"Classification failed after {self._config.captcha_retries} attempts: {last_error}"
        )

    def _content(self, request: ClassificationRequest) -> list[dict[str, Any]]:
        content: list[dict[str, Any]] = []
        for image_b64 in request.images:
            content.append(
                {
                    "type": "image_url",
                    "image_url": {"url": self._prepare_image(image_b64), "detail": "high"},
                }
            )
        user_text = request.question if request.question else "Classify this captcha image."
        content.append({"type": "text", "text": user_text})
        return content

    async def _ask(self, messages: list[dict[str, Any]]) -> str:
        client = AsyncOpenAI(
            base_url=self._config.local_base_url,
            api_key=self._config.local_api_key,
        )
        response = await client.chat.completions.create(
            model=self._config.captcha_multimodal_model,
            temperature=TEMPERATURE,
            max_tokens=MAX_OUTPUT_TOKENS,
            messages=messages,
        )
        return response.choices[0].message.content or ""

    def _prepare_image(self, b64_data: str) -> str:
        if b64_data.startswith("data:image"):
            return b64_data
        try:
            img_bytes = base64.b64decode(b64_data)
            img = Image.open(io.BytesIO(img_bytes))
            fmt = img.format or "PNG"
            return f"data:image/{fmt.lower()};base64,{b64_data}"
        except (binascii.Error, OSError, ValueError):
            return f"data:image/png;base64,{b64_data}"

    def _parse_json(self, text: str) -> dict[str, Any]:
        cleaned = self._strip_fence(text)
        try:
            return self._require_object(json.loads(cleaned))
        except json.JSONDecodeError:
            return self._require_object(self._extract_object(cleaned))

    def _strip_fence(self, text: str) -> str:
        match = FENCE_PATTERN.search(text)
        return match.group(1) if match else text.strip()

    def _extract_object(self, text: str) -> Any:
        match = OBJECT_PATTERN.search(text)
        if match is None:
            raise ClassificationError("no JSON object in model reply")
        return json.loads(match.group(0))

    def _require_object(self, parsed: Any) -> dict[str, Any]:
        if not isinstance(parsed, dict):
            raise ClassificationError(f"Expected JSON object, got {type(parsed).__name__}")
        return parsed
