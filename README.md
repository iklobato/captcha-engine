# captcha-engine

Self-hosted captcha solving API, YesCaptcha compatible. A thin FastAPI gateway owns the public key, caps concurrency and logs tasks. The solving engine is OhMyCaptcha, pinned to commit 0b543d5436700fa3455e634583e2642a8a64159f, driven by open source browsers (Playwright) and a vision model through OpenRouter.

## Requirements

- Docker + Docker Compose
- An OpenRouter API key with access to vision models. OCR and classification use `LOCAL_MODEL` from `IMAGE_MODEL` (default `anthropic/claude-sonnet-5.5`; gemma failed the hCaptcha drag captcha 4 times). reCAPTCHA v2 and hCaptcha use `RECAPTCHA_MODEL` (default `anthropic/claude-sonnet-5.6`) and `HCAPTCHA_MODEL` (default `anthropic/claude-sonnet-5.5`); the smaller defaults failed the image challenge live. `VISION_MODEL` (default `google/gemma-4-26b-a4b-it`) is the engine `CLOUD_MODEL`; reasoning-heavy models such as `google/gemini-4-hydrogen` spend the engine 1024-token budget on reasoning and return empty or truncated JSON.
- Host memory around 3 GB free for the stack (engine 2 GB, gateway 256 MB)

## Setup

```bash
cp .env.example .env
# edit .env: set OPENROUTER_API_KEY (the only required value, the keys and models have defaults)
docker compose up -d --build
curl http://localhost:8000/health
```

Healthy output looks like `{"status":"ok","engine":{...}}`. The gateway is published on `0.0.0.0:8000`, so other machines on the same LAN can call `http://<host-ip>:8000`; every request must send `clientKey` equal to `PUBLIC_CLIENT_KEY` from `.env`. To stop the stack run `docker compose down`.

## Supported captcha formats

The project covers 19 task types across 6 captcha formats. All are proxyless: the solver connects from the server IP.

| Format | Types | Solution field | Typical live time |
|---|---|---|---|
| reCAPTCHA v3 | 6 | `gRecaptchaResponse` | 14-18 s |
| reCAPTCHA v2 | 3 | `gRecaptchaResponse` | 86-183 s |
| hCaptcha | 1 | `gRecaptchaResponse` | 22 s |
| Cloudflare Turnstile | 2 | `token` | 14 s |
| Image OCR / annotation | 3 | `text` | 2 s |
| Image classification | 4 | `objects` or `answer` | 2 s |

### reCAPTCHA v3

![reCAPTCHA v3 example](docs/images/recaptcha-v3.png)

Invisible, score based captcha: no puzzle for the user. The engine opens a headless Chromium page and calls `grecaptcha.execute(sitekey, {action})`, using `grecaptcha.enterprise` when the page loads it.

- Fields: `websiteURL`, `websiteKey`, optional `pageAction` (default `verify`), optional `minScore` (accepted and passed through, not enforced by the solver).
- Solution: `{"gRecaptchaResponse": "<token>"}`.
- Types: `RecaptchaV3TaskProxyless` (standard), `RecaptchaV3TaskProxylessM1`, `RecaptchaV3TaskProxylessM1S7`, `RecaptchaV3TaskProxylessM1S9`, `RecaptchaV3EnterpriseTask`, `RecaptchaV3EnterpriseTaskM1`. The M1 and S suffixes are YesCaptcha naming aliases; all six go through the same solver.

### reCAPTCHA v2

![reCAPTCHA v2 example](docs/images/recaptcha-v2.png)

Checkbox widget followed by an image challenge (3x3 dynamic grid or 4x4 static grid), optionally an audio challenge. The engine clicks the checkbox, sends the whole grid to the vision model (`RECAPTCHA_MODEL`, default `anthropic/claude-sonnet-5.6`), clicks the tiles the model chooses, checks that only those tiles stay selected, and submits. Wrong sets are reset through the verify button and retried up to 30 rounds.

- Fields: `websiteURL`, `websiteKey`, optional `isInvisible`.
- Solution: `{"gRecaptchaResponse": "<token>"}`.
- Types: `RecaptchaV2TaskProxyless`, `NoCaptchaTaskProxyless` (alias), `RecaptchaV2EnterpriseTaskProxyless` (Enterprise widget, same solver).

### hCaptcha

![hCaptcha example](docs/images/hcaptcha.png)

Checkbox and image, drag or multi-select challenge. The engine opens the page, goes through the checkbox, and the vision model (`HCAPTCHA_MODEL`, default `anthropic/claude-sonnet-5.5`) solves the challenge.

- Fields: `websiteURL`, `websiteKey`.
- Solution: `{"gRecaptchaResponse": "<token>"}`.
- Type: `HCaptchaTaskProxyless`.

### Cloudflare Turnstile

![Turnstile example](docs/images/turnstile.png)

Managed or interactive widget. The engine opens the page, interacts with the widget, and extracts the token from `cf-turnstile-response` or `window.turnstile.getResponse()`.

- Fields: `websiteURL`, `websiteKey`.
- Solution: `{"token": "<token>"}`.
- Types: `TurnstileTaskProxyless`, `TurnstileTaskProxylessM1` (alias, same solver).

### Image OCR and annotation

![Image OCR example](docs/images/ocr.png)

A single base64 image sent in `body` (not `image`). The image is resized to 1440x900 and the vision model (`IMAGE_MODEL`, default `anthropic/claude-sonnet-5.5`) identifies the captcha kind and returns coordinates: `click` (list of `x`, `y`, `label`), `slide` (`gap`, `slider`, `drag_distance`) or `drag_match` (pairs of `from` and `to`).

- Fields: `body` with base64 image.
- Solution: `{"text": "<JSON string with captcha_type and coordinates>"}`.
- Types: `ImageToTextTask`, `ImageToTextTaskMuggle`, `ImageToTextTaskM1` (aliases).

### Image classification

![Image classification example](docs/images/classification.png)

One or more base64 images plus a question. The vision model returns the matching positions instead of a token.

- Fields: image in `image`, `images` (list), `body` or `queries` (hCaptcha style list); question in `question` or `queries`.
- Solution: `{"objects": [0, 4, 8]}` (0-based indices, left to right, top to bottom) or `{"answer": true}` / `{"answer": [0, 2]}` for `HCaptchaClassification`.
- Types: `HCaptchaClassification` (single image true/false or grid), `ReCaptchaV2Classification` (3x3 or 4x4 grid, returns `objects`), `FunCaptchaClassification` (2x3 grid, one correct cell in `objects`), `AwsClassification` (index of the matching image in `objects`).

A full live run of all 19 types on 2026-12-22 returned a correct answer for every type, using the vision patches in `engine/patches/`.

## Usage

The gateway exposes the YesCaptcha endpoints on port 8000:

- `POST /createTask`
- `POST /getTaskResult`
- `POST /getBalance`
- `GET /health` and `GET /api/v1/health`

The `clientKey` you send is `PUBLIC_CLIENT_KEY`. The gateway swaps it for `ENGINE_CLIENT_KEY` before calling the engine. A task flow is always the same: call `createTask`, poll `getTaskResult` until `status` is `ready` or `error`.

### Image OCR example

```bash
curl -s http://localhost:8000/createTask -H "Content-Type: application/json" -d '{"clientKey":"change-me-public-key","task":{"type":"ImageToTextTask","body":"<base64 of the captcha image>"}}'
curl -s http://localhost:8000/getTaskResult -H "Content-Type: application/json" -d '{"clientKey":"change-me-public-key","taskId":"<taskId from createTask>"}'
```

### reCAPTCHA v3 example

```bash
curl -s http://localhost:8000/createTask -H "Content-Type: application/json" -d '{"clientKey":"change-me-public-key","task":{"type":"RecaptchaV3TaskProxyless","websiteURL":"https://example.com","websiteKey":"<site key>","pageAction":"login","minScore":0.7}}'
curl -s http://localhost:8000/getTaskResult -H "Content-Type: application/json" -d '{"clientKey":"change-me-public-key","taskId":"<taskId from createTask>"}'
```

Supported task types are the ones reported by the engine health endpoint. v1 handles reCAPTCHA v2/v3, hCaptcha, Turnstile, image OCR and image classification.

### More examples

```bash
# reCAPTCHA v2 (also NoCaptchaTaskProxyless and RecaptchaV2EnterpriseTaskProxyless)
curl -s http://localhost:8000/createTask -H "Content-Type: application/json" -d '{"clientKey":"change-me-public-key","task":{"type":"RecaptchaV2TaskProxyless","websiteURL":"https://example.com","websiteKey":"<site key>"}}'

# hCaptcha
curl -s http://localhost:8000/createTask -H "Content-Type: application/json" -d '{"clientKey":"change-me-public-key","task":{"type":"HCaptchaTaskProxyless","websiteURL":"https://example.com","websiteKey":"<site key>"}}'

# Turnstile
curl -s http://localhost:8000/createTask -H "Content-Type: application/json" -d '{"clientKey":"change-me-public-key","task":{"type":"TurnstileTaskProxyless","websiteURL":"https://example.com","websiteKey":"<site key>"}}'

# image classification (one of HCaptchaClassification, ReCaptchaV2Classification, FunCaptchaClassification, AwsClassification)
curl -s http://localhost:8000/createTask -H "Content-Type: application/json" -d '{"clientKey":"change-me-public-key","task":{"type":"HCaptchaClassification","question":"select all cats","body":"<base64 of the image>"}}'

# poll every 2-5 s until status is ready
curl -s http://localhost:8000/getTaskResult -H "Content-Type: application/json" -d '{"clientKey":"change-me-public-key","taskId":"<taskId from createTask>"}'
```

A Python client is just the two calls in a loop:

```python
import time, requests

BASE = "http://localhost:8000"
KEY = "change-me-public-key"

def solve(task):
    task_id = requests.post(f"{BASE}/createTask", json={"clientKey": KEY, "task": task}).json()["taskId"]
    while True:
        result = requests.post(f"{BASE}/getTaskResult", json={"clientKey": KEY, "taskId": task_id}).json()
        if result.get("status") in ("ready", "error"):
            return result
        time.sleep(3)

print(solve({"type": "ImageToTextTask", "body": "<base64 image>"}))
```

## Limits

- Proxyless only. A task with `proxy` or `proxyType` is rejected with `ERROR_TASK_NOT_SUPPORTED`; solutions come from the server IP.
- 2 tasks in flight at once, up to 10 waiting in FIFO order, 120 s max wait. Overflow returns `ERROR_TOO_MANY_TASKS`.
- Each accepted task is written as one JSON line to `logs/tasks.jsonl` (10 MB per file, 5 backups).

## Phase 2

GeeTest, Lemin and slider captchas are not covered by the engine yet; the plan is to add them with PyPasser (MIT).
