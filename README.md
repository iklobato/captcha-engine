# captcha-engine

Self-hosted captcha solving API, YesCaptcha compatible. A thin FastAPI gateway owns the public key, caps concurrency and logs tasks. The solving engine is OhMyCaptcha, pinned to commit 0b543d5436700fa3455e634583e2642a8a64159f, driven by open source browsers (Playwright) and a vision model through OpenRouter.

## Requirements

- Docker + Docker Compose
- An OpenRouter API key with access to vision models. OCR and classification use `LOCAL_MODEL` from `IMAGE_MODEL` (default `anthropic/claude-sonnet-5.5`; gemma failed the hCaptcha drag demo 4 times). reCAPTCHA v2 and hCaptcha use `RECAPTCHA_MODEL` (default `anthropic/claude-sonnet-5.6`) and `HCAPTCHA_MODEL` (default `anthropic/claude-sonnet-5.5`); the smaller defaults failed the image challenge live. `VISION_MODEL` (default `google/gemma-4-26b-a4b-it`) is the engine `CLOUD_MODEL`; reasoning-heavy models such as `google/gemini-4-hydrogen` spend the engine 1024-token budget on reasoning and return empty or truncated JSON.
- Host memory around 3 GB free for the stack (engine 2 GB, gateway 256 MB)

## Setup

```bash
cp .env.example .env
# edit .env: set OPENROUTER_API_KEY (the only required value, the keys and models have defaults)
docker compose up -d --build
curl http://localhost:8000/health
```

Healthy output looks like `{"status":"ok","engine":{...}}`. The demo page is at `http://localhost:8000/demo`. To stop the stack run `docker compose down`.

## Screenshots

Demo page listing all engine task types:

![demo page](docs/screenshots/demo-page.png)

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

## Demo page

The gateway listens on 127.0.0.1 only, because the demo page carries the client key. Open `http://localhost:8000/demo` (or `/`) in a browser on this machine. The page lists all 19 task types the engine reports, with the public key already filled in, and a button to test each one or all of them live. Add `?run=all` to auto-run the sequence.

Last full run (2026-12-22): 19 of 19 returned a correct answer. reCAPTCHA v3 (14-18 s), Turnstile (14 s), OCR (2 s) and classification (2 s) are fast; the three reCAPTCHA v2 types take 86-183 s and hCaptcha 22 s with the vision patches in `engine/patches/` and the default models above. Each browser task can stay pending for a few minutes, so the demo card timeout is 480 s.

## Limits

- Proxyless only. A task with `proxy` or `proxyType` is rejected with `ERROR_TASK_NOT_SUPPORTED`; solutions come from the server IP.
- 2 tasks in flight at once, up to 10 waiting in FIFO order, 120 s max wait. Overflow returns `ERROR_TOO_MANY_TASKS`.
- Each accepted task is written as one JSON line to `logs/tasks.jsonl` (10 MB per file, 5 backups).

## Phase 2

GeeTest, Lemin and slider captchas are not covered by the engine yet; the plan is to add them with PyPasser (MIT).
