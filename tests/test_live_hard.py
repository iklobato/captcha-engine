"""Complex live tests on real captcha pages, end to end where the page allows.

Run with the compose stack up and the engine container reachable by docker:
  .venv/bin/python -m pytest tests/test_live_hard.py -m live_hard -v
Browser page interactions run through tests/page_driver.py inside the engine
container because the host venv has no Playwright.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import shlex
import tempfile
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from PIL import Image, ImageDraw

pytestmark = pytest.mark.live_hard

BASE_URL = "http://localhost:8000"
ENGINE_CONTAINER = "captcha-engine-engine-1"
DRIVER_SOURCE = Path(__file__).with_name("page_driver.py")
DRIVER_TARGET = "/tmp/page_driver.py"
REPORT_PATH = Path(__file__).resolve().parent.parent / "logs" / "live-hard-report.jsonl"
POLL_INTERVAL_SECONDS = 3.0
DEFAULT_TIMEOUT_SECONDS = 360.0
HTTP_TIMEOUT_SECONDS = 60.0
READY_STATUS = "ready"
ERROR_ID_OK = 0
ERROR_KEY_DOES_NOT_EXIST = "ERROR_KEY_DOES_NOT_EXIST"
ERROR_TASK_NOT_SUPPORTED = "ERROR_TASK_NOT_SUPPORTED"
ERROR_TASK_PROPERTY_EMPTY = "ERROR_TASK_PROPERTY_EMPTY"
ERROR_NO_SUCH_CAPCHA_ID = "ERROR_NO_SUCH_CAPCHA_ID"
SNIPPET_160 = 160
SNIPPET_200 = 200
SNIPPET_300 = 300
SNIPPET_400 = 400
GOOGLE_WAIT_MS = 2500
TEXT_IMAGE_WIDTH = 360
TEXT_IMAGE_HEIGHT = 130
TEXT_X = 16
TEXT_Y = 24
CELL_SIZE = 80
CIRCLE_INSET = 14
RECT_INSET = 18
SHAPE_SIZE = 160
SHAPE_MIN = 24
SHAPE_MAX = 136
COLOR_RED = "#dc2626"
COLOR_BLUE = "#1d4ed8"
COLOR_GRID_BG = "#e5e7eb"
COORD_MAX_X = 1440
COORD_MAX_Y = 900
DEFAULT_REPEAT = 3
REPEAT_ATTEMPTS = (1, 2, 3)

# reCAPTCHA v3
V3_OFFICIAL_URL = "https://recaptcha-demo.appspot.com/recaptcha-v3-request-scores.php"
V3_OFFICIAL_KEY = "6LdKlZEpAAAAAAOQjzC2v_d36tWxCl6dWsozdSy9"
V3_OFFICIAL_ACTION = "examples/v3scores"
V3_OFFICIAL_VERIFY = (
    "https://recaptcha-demo.appspot.com/recaptcha-v3-verify.php"
    "?action=examples%2Fv3scores&token={token}"
)
V3_2C_URL = "https://2captcha.com/demo/recaptcha-v3"
V3_2C_KEY = "6LfB5_IbAAAAAMCtsjEHEHKqcB9iQocwwxTiihJu"
V3_2C_ACTION = "demo_action"
V3_2C_ENTERPRISE_URL = "https://2captcha.com/demo/recaptcha-v3-enterprise"
V3_2C_ENTERPRISE_KEY = "6Lel38UnAAAAAMRwKj9qLH2Ws4Tf2uTDQCyfgR6b"
ANTCAPT_URL = "https://antcpt.com/score_detector/"
ANTCAPT_KEY = "6LcR_okUAAAAAPYrPe-HK_0RULO1aZM15ENyM-Mf"
ANTCAPT_ACTION = "homepage"

# reCAPTCHA v2
V2_CHECKBOX_URL = "https://recaptcha-demo.appspot.com/recaptcha-v2-checkbox.php"
V2_CHECKBOX_KEY = "6LfW6wATAAAAAHLqO2pb8bDBahxlMxNdo9g947u9"
V2_GOOGLE_URL = "https://www.google.com/recaptcha/api2/demo"
V2_GOOGLE_KEY = "6Le-wvkSAAAAAPBMRTvw0Q4Muexq9bi0DJwx_mJ-"
V2_2C_URL = "https://2captcha.com/demo/recaptcha-v2"
V2_2C_KEY = "6LfD3PIbAAAAAJs_eEHvoOl75_83eXSqpPSRFJ_u"
V2_2C_ENTERPRISE_URL = "https://2captcha.com/demo/recaptcha-v2-enterprise"
V2_2C_ENTERPRISE_KEY = "6Lf26sUnAAAAAIKLuWNYgRsFUfmI-3Lex3xT5N-s"
V2_2C_INVISIBLE_URL = "https://2captcha.com/demo/recaptcha-v2-invisible"
V2_2C_INVISIBLE_KEY = "6LdO5_IbAAAAAAeVBL9TClS19NUTt5wswEb3Q7C5"

# hCaptcha
HCAPTCHA_URL = "https://accounts.hcaptcha.com/demo"
HCAPTCHA_KEY = "a5f74b19-9e45-40e0-b45d-47ff91b7a6c2"
HCAPTCHA_TEST_KEY = "10000000-ffff-ffff-ffff-000000000001"
HCAPTCHA_TEST_SECRET = "10000000-ffff-ffff-ffff-000000000002"
HCAPTCHA_TEST_URL = f"{HCAPTCHA_URL}?sitekey={HCAPTCHA_TEST_KEY}&secret={HCAPTCHA_TEST_SECRET}"

# Turnstile
TURNSTILE_WORKERS_URL = "https://demo.turnstile.workers.dev"
TURNSTILE_PASS_KEY = "1x00000000000000000000AA"
TURNSTILE_2C_URL = "https://2captcha.com/demo/cloudflare-turnstile"
TURNSTILE_INTERACTIVE_KEY = "3x00000000000000000000FF"

# OCR and click captcha pages
OCR_2C_URL = "https://2captcha.com/demo/normal"
OCR_2C_SELECTOR = "img[alt='normal captcha example']"
CLICK_2C_URL = "https://2captcha.com/demo/clickcaptcha"
CLICK_2C_SELECTOR = "img[alt='clickcaptcha example']"

SUCCESS_2C = ("captcha is passed successfully",)
FAILURE_2C = ("incorrect", "solved incorrectly")
SUCCESS_VERIFY_2C = ("post data",)
FAILURE_VERIFY_2C = ("something went wrong", "failed")
SUCCESS_HCAPTCHA = ('"success": true', "verification success")
FAILURE_HCAPTCHA = ("verification failed",)


class DriverError(Exception):
    """Raised when the page driver returns no JSON."""


class DotEnvReader:
    path = Path(__file__).resolve().parent.parent / ".env"

    @classmethod
    def client_key(cls) -> str:
        from_env = os.environ.get("PUBLIC_CLIENT_KEY")
        if from_env:
            return from_env
        for line in cls.path.read_text().splitlines():
            if line.startswith("PUBLIC_CLIENT_KEY="):
                return line.split("=", 1)[1].strip()
        raise DriverError("PUBLIC_CLIENT_KEY missing from env and .env")


class HardHarness:
    @classmethod
    async def create(cls, client: httpx.AsyncClient, task: dict[str, Any]) -> dict[str, Any]:
        payload = {"clientKey": DotEnvReader.client_key(), "task": task}
        response = await client.post("/createTask", json=payload)
        return response.json()

    @classmethod
    async def poll(cls, client: httpx.AsyncClient, task_id: str) -> dict[str, Any]:
        deadline = time.monotonic() + DEFAULT_TIMEOUT_SECONDS
        payload = {"clientKey": DotEnvReader.client_key(), "taskId": task_id}
        while time.monotonic() < deadline:
            reply = (await client.post("/getTaskResult", json=payload)).json()
            if reply.get("status") == READY_STATUS or reply.get("errorId") != ERROR_ID_OK:
                return reply
            await asyncio.sleep(POLL_INTERVAL_SECONDS)
        return {"errorId": 1, "errorCode": "POLL_TIMEOUT"}

    @classmethod
    async def solve(cls, task: dict[str, Any]) -> dict[str, Any]:
        async with httpx.AsyncClient(
            base_url=BASE_URL, timeout=HTTP_TIMEOUT_SECONDS
        ) as client:
            created = await cls.create(client, task)
            if created.get("errorId") != ERROR_ID_OK:
                return created
            return await cls.poll(client, str(created.get("taskId")))

    @classmethod
    def solve_sync(cls, task: dict[str, Any]) -> dict[str, Any]:
        return asyncio.run(cls.solve(task))

    @classmethod
    def post_sync(cls, body: dict[str, str]) -> dict[str, Any]:
        response = httpx.post(
            f"{BASE_URL}{body['path']}", json=body["payload"], timeout=HTTP_TIMEOUT_SECONDS
        )
        return response.json()


class DriverClient:
    @classmethod
    def install(cls) -> None:
        code = os.system(
            f"docker cp {shlex.quote(str(DRIVER_SOURCE))} "
            f"{ENGINE_CONTAINER}:{DRIVER_TARGET} > /dev/null 2>&1"
        )
        if code != 0:
            raise DriverError("could not copy page_driver.py into engine container")

    @classmethod
    def send(cls, request: dict[str, Any]) -> dict[str, Any]:
        cls.install()
        request_path = cls._write_request(request)
        result_path = f"{request_path}.out"
        error_path = f"{request_path}.err"
        command = (
            f"docker exec -i {ENGINE_CONTAINER} python {DRIVER_TARGET} "
            f"< {shlex.quote(request_path)} > {shlex.quote(result_path)} "
            f"2> {shlex.quote(error_path)}"
        )
        os.system(command)
        raw = Path(result_path).read_text()
        if not raw.strip():
            raise DriverError(f"empty driver output: {Path(error_path).read_text()[:SNIPPET_400]}")
        return json.loads(raw)

    @classmethod
    def _write_request(cls, request: dict[str, Any]) -> str:
        handle, path = tempfile.mkstemp(prefix="hard_request_", suffix=".json")
        os.write(handle, json.dumps(request).encode())
        os.close(handle)
        return path

    @classmethod
    def submit_token(cls, spec: dict[str, Any], token: str) -> dict[str, Any]:
        return cls.send({"mode": "submit", **spec, "value": token})

    @classmethod
    def capture(cls, url: str, selector: str) -> dict[str, Any]:
        return cls.send({"mode": "capture", "url": url, "selector": selector})

    @classmethod
    def get_text(cls, url: str) -> dict[str, Any]:
        return cls.send({"mode": "text", "url": url})


class Report:
    @classmethod
    def path(cls) -> Path:
        return REPORT_PATH

    @classmethod
    def new_run(cls) -> None:
        cls.path().parent.mkdir(parents=True, exist_ok=True)
        cls.path().write_text("")

    @classmethod
    def add(cls, row: dict[str, Any]) -> None:
        with cls.path().open("a") as handle:
            handle.write(json.dumps(row) + "\n")


class Tokens:
    @classmethod
    def extract(cls, reply: dict[str, Any]) -> str:
        solution = reply.get("solution") or {}
        return str(solution.get("gRecaptchaResponse") or solution.get("token") or "")


class PageSpecs:
    @classmethod
    def verify_submit(cls) -> dict[str, Any]:
        return {
            "fields": ["g-recaptcha-response"],
            "action": "form_submit",
            "success": list(SUCCESS_VERIFY_2C),
            "failure": list(FAILURE_VERIFY_2C),
        }

    @classmethod
    def two_captcha(cls, field_button: tuple[str, str]) -> dict[str, Any]:
        field = field_button[0]
        button = field_button[1]
        return {
            "fields": [field],
            "action": "click",
            "click_text": button,
            "success": list(SUCCESS_2C),
            "failure": list(FAILURE_2C),
        }

    @classmethod
    def hcaptcha(cls) -> dict[str, Any]:
        return {
            "fields": ["h-captcha-response", "g-recaptcha-response"],
            "action": "form_submit",
            "success": list(SUCCESS_HCAPTCHA),
            "failure": list(FAILURE_HCAPTCHA),
        }


class OcrAnswer:
    @classmethod
    def extract(cls, solution_text: str) -> str:
        parsed = json.loads(solution_text)
        labels = [str(click.get("label", "")).strip() for click in parsed.get("clicks", [])]
        if labels:
            return "".join(label.split()[-1] for label in labels if label)
        return str(parsed.get("answer", "") or parsed.get("text", ""))

    @classmethod
    def matches(cls, solution_text: str, expected: str) -> bool:
        if expected.lower() in solution_text.lower():
            return True
        return cls.extract(solution_text).lower() == expected.lower()


class SyntheticImages:
    @classmethod
    def text_image(cls, text: str) -> str:
        image = Image.new("RGB", (TEXT_IMAGE_WIDTH, TEXT_IMAGE_HEIGHT), "white")
        draw = ImageDraw.Draw(image)
        draw.text((TEXT_X, TEXT_Y), text, fill="black")
        return cls.to_base64(image)

    @classmethod
    def to_base64(cls, image: Image.Image) -> str:
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        return base64.b64encode(buffer.getvalue()).decode()

    @classmethod
    def grid(cls, shape: tuple[int, int, list[int]]) -> str:
        rows, cols, targets = shape
        image = Image.new("RGB", (cols * CELL_SIZE, rows * CELL_SIZE), COLOR_GRID_BG)
        draw = ImageDraw.Draw(image)
        for index in range(rows * cols):
            row, col = divmod(index, cols)
            x0 = col * CELL_SIZE
            y0 = row * CELL_SIZE
            if index in targets:
                draw.ellipse(
                    (x0 + CIRCLE_INSET, y0 + CIRCLE_INSET, x0 + CELL_SIZE - CIRCLE_INSET, y0 + CELL_SIZE - CIRCLE_INSET),
                    fill=COLOR_RED,
                )
                continue
            draw.rectangle(
                (x0 + RECT_INSET, y0 + RECT_INSET, x0 + CELL_SIZE - RECT_INSET, y0 + CELL_SIZE - RECT_INSET),
                fill=COLOR_BLUE,
            )
        return cls.to_base64(image)

    @classmethod
    def single_shape(cls, color: str) -> str:
        image = Image.new("RGB", (SHAPE_SIZE, SHAPE_SIZE), "white")
        draw = ImageDraw.Draw(image)
        draw.ellipse((SHAPE_MIN, SHAPE_MIN, SHAPE_MAX, SHAPE_MAX), fill=color)
        return cls.to_base64(image)

    @classmethod
    def for_case(cls, case: dict[str, Any]) -> str:
        if case["grid"]:
            return cls.grid(case["grid"])
        return cls.single_shape(case["color"])


class FlowRunner:
    @classmethod
    def token_flow(cls, case: dict[str, Any]) -> tuple[bool, str]:
        started = time.monotonic()
        reply = HardHarness.solve_sync(case["task"])
        token = Tokens.extract(reply)
        if not token:
            note = str(reply)[:SNIPPET_200]
            Report.add({"case": case["case"], "url": case["task"]["websiteURL"], "seconds": round(time.monotonic() - started, 1), "e2e": "no", "status": "fail", "note": note})
            return False, note
        check = DriverClient.submit_token(case["driver"], token)
        ok = check["success"] is not False and not check["failure"]
        note = str(check["text"])[:SNIPPET_160]
        Report.add({"case": case["case"], "url": case["task"]["websiteURL"], "seconds": round(time.monotonic() - started, 1), "e2e": "yes", "status": "pass" if ok else "fail", "note": note})
        return ok, note

    @classmethod
    def v3_official(cls, task_type: str) -> tuple[bool, str]:
        started = time.monotonic()
        task = {"type": task_type, "websiteURL": V3_OFFICIAL_URL, "websiteKey": V3_OFFICIAL_KEY, "pageAction": V3_OFFICIAL_ACTION}
        token = Tokens.extract(HardHarness.solve_sync(task))
        if not token:
            note = "no token"
            Report.add({"case": task_type, "url": V3_OFFICIAL_URL, "seconds": round(time.monotonic() - started, 1), "e2e": "no", "status": "fail", "note": note})
            return False, note
        parsed = json.loads(DriverClient.get_text(V3_OFFICIAL_VERIFY.replace("{token}", token))["text"])
        ok = bool(parsed.get("success"))
        note = f"score={parsed.get('score')} action={parsed.get('action')}"
        Report.add({"case": task_type, "url": V3_OFFICIAL_URL, "seconds": round(time.monotonic() - started, 1), "e2e": "yes", "status": "pass" if ok else "fail", "note": note})
        return ok, note

    @classmethod
    def ocr_real(cls) -> tuple[bool, str]:
        started = time.monotonic()
        captured = DriverClient.capture(OCR_2C_URL, OCR_2C_SELECTOR)
        reply = HardHarness.solve_sync({"type": "ImageToTextTask", "body": captured["image"]})
        text = str((reply.get("solution") or {}).get("text", ""))
        answer = OcrAnswer.extract(text) if text else ""
        if not answer:
            note = str(reply)[:SNIPPET_200]
            Report.add({"case": "ImageToTextTask@2captcha-normal", "url": OCR_2C_URL, "seconds": round(time.monotonic() - started, 1), "e2e": "no", "status": "fail", "note": note})
            return False, note
        spec = {"url": OCR_2C_URL, "fields": [], "fill_selector": "#simple-captcha-field", "action": "click", "click_text": "Check", "success": list(SUCCESS_2C), "failure": list(FAILURE_2C)}
        check = DriverClient.submit_token(spec, answer)
        ok = bool(check["success"]) and not check["failure"]
        note = f"answer={answer} {str(check['text'])[:SNIPPET_160]}"
        Report.add({"case": "ImageToTextTask@2captcha-normal", "url": OCR_2C_URL, "seconds": round(time.monotonic() - started, 1), "e2e": "yes", "status": "pass" if ok else "fail", "note": note})
        return ok, note


class TestRecaptchaV3:
    def test_official_e2e(self) -> None:
        ok, note = FlowRunner.v3_official("RecaptchaV3TaskProxyless")
        assert ok, note

    @pytest.mark.parametrize("task_type", ["RecaptchaV3TaskProxylessM1", "RecaptchaV3TaskProxylessM1S7", "RecaptchaV3TaskProxylessM1S9", "RecaptchaV3EnterpriseTask", "RecaptchaV3EnterpriseTaskM1"])
    def test_aliases_e2e(self, task_type: str) -> None:
        ok, note = FlowRunner.v3_official(task_type)
        assert ok, note

    def test_2captcha_e2e(self) -> None:
        task = {"type": "RecaptchaV3TaskProxyless", "websiteURL": V3_2C_URL, "websiteKey": V3_2C_KEY, "pageAction": V3_2C_ACTION}
        spec = {"url": V3_2C_URL, **PageSpecs.two_captcha(("g-recaptcha-response", "Check"))}
        ok, note = FlowRunner.token_flow({"case": "RecaptchaV3TaskProxyless@2captcha", "task": task, "driver": spec})
        assert ok, note

    def test_enterprise_2captcha_e2e(self) -> None:
        task = {"type": "RecaptchaV3EnterpriseTask", "websiteURL": V3_2C_ENTERPRISE_URL, "websiteKey": V3_2C_ENTERPRISE_KEY, "pageAction": V3_2C_ACTION}
        spec = {"url": V3_2C_ENTERPRISE_URL, **PageSpecs.two_captcha(("g-recaptcha-response", "Check"))}
        ok, note = FlowRunner.token_flow({"case": "RecaptchaV3EnterpriseTask@2captcha", "task": task, "driver": spec})
        assert ok, note

    def test_antcpt_score(self) -> None:
        task = {"type": "RecaptchaV3TaskProxyless", "websiteURL": ANTCAPT_URL, "websiteKey": ANTCAPT_KEY, "pageAction": ANTCAPT_ACTION}
        reply = HardHarness.solve_sync(task)
        token = Tokens.extract(reply)
        note = f"token_len={len(token)}"
        Report.add({"case": "RecaptchaV3TaskProxyless@antcpt", "url": ANTCAPT_URL, "seconds": 0.0, "e2e": "no", "status": "pass" if token else "fail", "note": note})
        assert token, note


class TestRecaptchaV2:
    def test_checkbox_e2e(self) -> None:
        task = {"type": "RecaptchaV2TaskProxyless", "websiteURL": V2_CHECKBOX_URL, "websiteKey": V2_CHECKBOX_KEY}
        spec = {"url": V2_CHECKBOX_URL, **PageSpecs.verify_submit()}
        ok, note = FlowRunner.token_flow({"case": "RecaptchaV2TaskProxyless@appspot-checkbox", "task": task, "driver": spec})
        assert ok, note

    @pytest.mark.parametrize("attempt", REPEAT_ATTEMPTS)
    def test_google_demo_widget(self, attempt: int) -> None:
        task = {"type": "RecaptchaV2TaskProxyless", "websiteURL": V2_GOOGLE_URL, "websiteKey": V2_GOOGLE_KEY}
        token = Tokens.extract(HardHarness.solve_sync(task))
        assert token, "no token"
        spec = {"url": V2_GOOGLE_URL, "fields": ["g-recaptcha-response"], "action": "click_js", "click_js": f"onSuccess({json.dumps(token)})", "wait_ms": GOOGLE_WAIT_MS, "success": [], "failure": ["please verify that you are not a robot"]}
        ok, note = FlowRunner.token_flow({"case": f"RecaptchaV2TaskProxyless@google-demo-{attempt}", "task": task, "driver": spec})
        assert ok, note

    def test_2captcha_e2e(self) -> None:
        task = {"type": "RecaptchaV2TaskProxyless", "websiteURL": V2_2C_URL, "websiteKey": V2_2C_KEY}
        spec = {"url": V2_2C_URL, **PageSpecs.two_captcha(("g-recaptcha-response", "Check"))}
        ok, note = FlowRunner.token_flow({"case": "RecaptchaV2TaskProxyless@2captcha", "task": task, "driver": spec})
        assert ok, note

    def test_2captcha_enterprise_e2e(self) -> None:
        task = {"type": "RecaptchaV2EnterpriseTaskProxyless", "websiteURL": V2_2C_ENTERPRISE_URL, "websiteKey": V2_2C_ENTERPRISE_KEY}
        spec = {"url": V2_2C_ENTERPRISE_URL, **PageSpecs.two_captcha(("g-recaptcha-response", "Check"))}
        ok, note = FlowRunner.token_flow({"case": "RecaptchaV2EnterpriseTaskProxyless@2captcha", "task": task, "driver": spec})
        assert ok, note

    def test_2captcha_invisible_e2e(self) -> None:
        task = {"type": "RecaptchaV2TaskProxyless", "websiteURL": V2_2C_INVISIBLE_URL, "websiteKey": V2_2C_INVISIBLE_KEY, "isInvisible": True}
        spec = {"url": V2_2C_INVISIBLE_URL, **PageSpecs.two_captcha(("g-recaptcha-response", "Check"))}
        ok, note = FlowRunner.token_flow({"case": "RecaptchaV2TaskProxyless@2captcha-invisible", "task": task, "driver": spec})
        assert ok, note

    @pytest.mark.parametrize("attempt", REPEAT_ATTEMPTS)
    def test_repeat_no_captcha_alias(self, attempt: int) -> None:
        task = {"type": "NoCaptchaTaskProxyless", "websiteURL": V2_CHECKBOX_URL, "websiteKey": V2_CHECKBOX_KEY}
        spec = {"url": V2_CHECKBOX_URL, **PageSpecs.verify_submit()}
        ok, note = FlowRunner.token_flow({"case": f"NoCaptchaTaskProxyless@appspot-checkbox-{attempt}", "task": task, "driver": spec})
        assert ok, note


class TestHCaptcha:
    def test_official_e2e(self) -> None:
        task = {"type": "HCaptchaTaskProxyless", "websiteURL": HCAPTCHA_URL, "websiteKey": HCAPTCHA_KEY}
        spec = {"url": HCAPTCHA_URL, **PageSpecs.hcaptcha()}
        ok, note = FlowRunner.token_flow({"case": "HCaptchaTaskProxyless@official", "task": task, "driver": spec})
        assert ok, note

    def test_test_key_control_e2e(self) -> None:
        task = {"type": "HCaptchaTaskProxyless", "websiteURL": HCAPTCHA_TEST_URL, "websiteKey": HCAPTCHA_TEST_KEY}
        spec = {
            "url": HCAPTCHA_TEST_URL,
            "fields": ["h-captcha-response", "g-recaptcha-response"],
            "action": "click_js",
            "click_js": "onSuccess(document.querySelector('[name=\"h-captcha-response\"]').value)",
            "success": ["challenge success"],
            "failure": ["token expired"],
        }
        ok, note = FlowRunner.token_flow({"case": "HCaptchaTaskProxyless@test-key", "task": task, "driver": spec})
        assert ok, note


class TestTurnstile:
    def test_workers_pass_key_e2e(self) -> None:
        task = {"type": "TurnstileTaskProxyless", "websiteURL": TURNSTILE_WORKERS_URL, "websiteKey": TURNSTILE_PASS_KEY}
        spec = {"url": TURNSTILE_WORKERS_URL, "fields": ["cf-turnstile-response"], "action": "click", "click_text": "Sign in", "success": ["validated"], "failure": ["invalid", "failure"]}
        ok, note = FlowRunner.token_flow({"case": "TurnstileTaskProxyless@workers-pass", "task": task, "driver": spec})
        assert ok, note

    def test_2captcha_interactive_e2e(self) -> None:
        task = {"type": "TurnstileTaskProxyless", "websiteURL": TURNSTILE_2C_URL, "websiteKey": TURNSTILE_INTERACTIVE_KEY}
        spec = {"url": TURNSTILE_2C_URL, **PageSpecs.two_captcha(("cf-turnstile-response", "Check"))}
        ok, note = FlowRunner.token_flow({"case": "TurnstileTaskProxyless@2captcha-3x", "task": task, "driver": spec})
        assert ok, note

    def test_2captcha_alias_e2e(self) -> None:
        task = {"type": "TurnstileTaskProxylessM1", "websiteURL": TURNSTILE_2C_URL, "websiteKey": TURNSTILE_INTERACTIVE_KEY}
        spec = {"url": TURNSTILE_2C_URL, **PageSpecs.two_captcha(("cf-turnstile-response", "Check"))}
        ok, note = FlowRunner.token_flow({"case": "TurnstileTaskProxylessM1@2captcha-3x", "task": task, "driver": spec})
        assert ok, note


class TestImageOcr:
    @pytest.mark.parametrize("task_type", ["ImageToTextTask", "ImageToTextTaskMuggle", "ImageToTextTaskM1"])
    def test_synthetic_abcd(self, task_type: str) -> None:
        reply = HardHarness.solve_sync({"type": task_type, "body": SyntheticImages.text_image("ABCD")})
        text = str((reply.get("solution") or {}).get("text", ""))
        ok = bool(text) and OcrAnswer.matches(text, "ABCD")
        Report.add({"case": f"{task_type}@synthetic-ABCD", "url": "synthetic", "seconds": 0.0, "e2e": "no", "status": "pass" if ok else "fail", "note": text[:SNIPPET_160]})
        assert ok, reply

    def test_hard_synthetic(self) -> None:
        reply = HardHarness.solve_sync({"type": "ImageToTextTask", "body": SyntheticImages.text_image("K7M2QX")})
        text = str((reply.get("solution") or {}).get("text", ""))
        ok = bool(text) and OcrAnswer.matches(text, "K7M2QX")
        Report.add({"case": "ImageToTextTask@synthetic-hard", "url": "synthetic", "seconds": 0.0, "e2e": "no", "status": "pass" if ok else "fail", "note": text[:SNIPPET_160]})
        assert ok, reply

    def test_real_2captcha_e2e(self) -> None:
        ok, note = FlowRunner.ocr_real()
        assert ok, note

    def test_click_annotation_shape(self) -> None:
        captured = DriverClient.capture(CLICK_2C_URL, CLICK_2C_SELECTOR)
        reply = HardHarness.solve_sync({"type": "ImageToTextTask", "body": captured["image"]})
        solution_text = str((reply.get("solution") or {}).get("text", ""))
        parsed = json.loads(solution_text) if solution_text else {}
        clicks = parsed.get("clicks", [])
        in_bounds = all(0 <= click.get("x", -1) <= COORD_MAX_X and 0 <= click.get("y", -1) <= COORD_MAX_Y for click in clicks)
        ok = bool(clicks) and in_bounds and parsed.get("captcha_type") in ("click", "slide", "drag_match")
        Report.add({"case": "ImageToTextTask@2captcha-click-shape", "url": CLICK_2C_URL, "seconds": 0.0, "e2e": "no", "status": "pass" if ok else "fail", "note": solution_text[:SNIPPET_160]})
        assert ok, solution_text


class TestClassification:
    @pytest.mark.parametrize(
        "case",
        [
            {"name": "hcaptcha_single_true", "type": "HCaptchaClassification", "grid": None, "color": COLOR_RED, "question": "Is this a red circle?", "key": "answer", "expected": True},
            {"name": "hcaptcha_single_false", "type": "HCaptchaClassification", "grid": None, "color": COLOR_BLUE, "question": "Is this a red circle?", "key": "answer", "expected": False},
            {"name": "hcaptcha_grid", "type": "HCaptchaClassification", "grid": (3, 3, [0, 4, 8]), "color": COLOR_RED, "question": "Select all cells with a red circle", "key": "answer", "expected": [0, 4, 8]},
            {"name": "recaptcha_v2_grid_3x3", "type": "ReCaptchaV2Classification", "grid": (3, 3, [2, 5]), "color": COLOR_RED, "question": "Select all cells with a red circle", "key": "objects", "expected": [2, 5]},
            {"name": "recaptcha_v2_grid_4x4", "type": "ReCaptchaV2Classification", "grid": (4, 4, [1, 14]), "color": COLOR_RED, "question": "Select all cells with a red circle", "key": "objects", "expected": [1, 14]},
            {"name": "funcaptcha_grid", "type": "FunCaptchaClassification", "grid": (2, 3, [3]), "color": COLOR_RED, "question": "Which cell has the red circle?", "key": "objects", "expected": [3]},
            {"name": "aws_classification", "type": "AwsClassification", "grid": (1, 4, [1]), "color": COLOR_RED, "question": "Which image has the red circle?", "key": "objects", "expected": [1]},
        ],
    )
    def test_synthetic(self, case: dict[str, Any]) -> None:
        body = SyntheticImages.for_case(case)
        task = {"type": case["type"], "image": body, "question": case["question"]}
        reply = HardHarness.solve_sync(task)
        got = (reply.get("solution") or {}).get(case["key"])
        ok = reply.get("status") == READY_STATUS and got == case["expected"]
        Report.add({"case": case["name"], "url": "synthetic", "seconds": 0.0, "e2e": "no", "status": "pass" if ok else "fail", "note": f"got={got} expected={case['expected']}"})
        assert ok, reply

    def test_real_recaptcha_v2_grid_e2e(self) -> None:
        started = time.monotonic()
        request = {
            "mode": "grid_solve",
            "url": V2_CHECKBOX_URL,
            "gateway_url": "http://gateway:8000",
            "client_key": DotEnvReader.client_key(),
            "task_type": "ReCaptchaV2Classification",
        }
        outcome = DriverClient.send(request)
        ok = bool(outcome.get("success"))
        Report.add({"case": "ReCaptchaV2Classification@realdemo", "url": V2_CHECKBOX_URL, "seconds": round(time.monotonic() - started, 1), "e2e": "yes", "status": "pass" if ok else "fail", "note": str(outcome.get("text"))[:SNIPPET_160]})
        assert ok, str(outcome.get("text", ""))[:SNIPPET_400]


class ErrorChecks:
    @classmethod
    def collect_checks(cls) -> dict[str, bool]:
        replies = cls._send_probes()
        return {
            "bad_key": replies["bad_key"].get("errorCode") == ERROR_KEY_DOES_NOT_EXIST,
            "unknown_type": replies["unknown_type"].get("errorCode") == ERROR_TASK_NOT_SUPPORTED,
            "proxy": replies["proxy"].get("errorCode") == ERROR_TASK_NOT_SUPPORTED,
            "missing_body": replies["missing_body"].get("errorCode") == ERROR_TASK_PROPERTY_EMPTY,
            "missing_url": replies["missing_url"].get("errorCode") == ERROR_TASK_PROPERTY_EMPTY,
            "unknown_id": replies["unknown_id"].get("errorCode") == ERROR_NO_SUCH_CAPCHA_ID,
            "balance": replies["balance"].get("errorId") == 0 and replies["balance"].get("balance", 0) > 0,
        }

    @classmethod
    def _send_probes(cls) -> dict[str, Any]:
        key = DotEnvReader.client_key()
        v3 = {"type": "RecaptchaV3TaskProxyless", "websiteURL": V3_OFFICIAL_URL, "websiteKey": V3_OFFICIAL_KEY}
        calls = {
            "bad_key": {"path": "/createTask", "payload": {"clientKey": "wrong-key", "task": v3}},
            "unknown_type": {"path": "/createTask", "payload": {"clientKey": key, "task": {**v3, "type": "UnknownTask"}}},
            "proxy": {"path": "/createTask", "payload": {"clientKey": key, "task": {**v3, "proxy": "http://x:1"}}},
            "missing_body": {"path": "/createTask", "payload": {"clientKey": key, "task": {"type": "ImageToTextTask"}}},
            "missing_url": {"path": "/createTask", "payload": {"clientKey": key, "task": {"type": "RecaptchaV3TaskProxyless", "websiteKey": V3_OFFICIAL_KEY}}},
            "unknown_id": {"path": "/getTaskResult", "payload": {"clientKey": key, "taskId": "does-not-exist"}},
            "balance": {"path": "/getBalance", "payload": {"clientKey": key}},
        }
        return {name: HardHarness.post_sync(call) for name, call in calls.items()}


class TestCrossCutting:
    def test_api_errors(self) -> None:
        checks = ErrorChecks.collect_checks()
        ok = all(checks.values())
        Report.add({"case": "api_errors", "url": "gateway", "seconds": 0.0, "e2e": "yes", "status": "pass" if ok else "fail", "note": json.dumps(checks)})
        assert ok, checks

    def test_concurrency_two_browser_tasks(self) -> None:
        first = {"type": "RecaptchaV3TaskProxyless", "websiteURL": V3_OFFICIAL_URL, "websiteKey": V3_OFFICIAL_KEY, "pageAction": V3_OFFICIAL_ACTION}
        second = {"type": "TurnstileTaskProxyless", "websiteURL": TURNSTILE_WORKERS_URL, "websiteKey": TURNSTILE_PASS_KEY}

        async def run_both() -> tuple[dict[str, Any], ...]:
            return await asyncio.gather(HardHarness.solve(first), HardHarness.solve(second))

        replies = asyncio.run(run_both())
        ok = all(reply.get("status") == READY_STATUS and Tokens.extract(reply) for reply in replies)
        Report.add({"case": "concurrency_two_tasks", "url": "gateway", "seconds": 0.0, "e2e": "yes", "status": "pass" if ok else "fail", "note": str([reply.get("status") for reply in replies])})
        assert ok, replies


@pytest.fixture(scope="session", autouse=True)
def start_report() -> None:
    Report.new_run()
