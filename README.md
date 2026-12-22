# captcha-engine

Self-hosted captcha solving API, YesCaptcha compatible. A thin FastAPI gateway owns the public key, caps concurrency and logs tasks. The solving engine is OhMyCaptcha, pinned to commit 0b543d5436700fa3455e634583e2642a8a64159f, driven by open source browsers (Playwright) and a vision model through OpenRouter.

## Requirements

- Docker + Docker Compose
- An OpenRouter API key with access to a vision model (default `google/gemini-4-hydrogen`, override with `VISION_MODEL`)
- Host memory around 3 GB free for the stack (engine 2 GB, gateway 256 MB)

## Setup

```bash
cp .env.example .env
# edit .env: set OPENROUTER_API_KEY, ENGINE_CLIENT_KEY and PUBLIC_CLIENT_KEY
docker compose up -d --build
curl http://localhost:8000/health
```

Healthy output looks like `{"status":"ok","engine":{...}}`.

## API

The gateway exposes the YesCaptcha endpoints on port 8000:

- `POST /createTask`
- `POST /getTaskResult`
- `POST /getBalance`
- `GET /health` and `GET /api/v1/health`

The `clientKey` you send is `PUBLIC_CLIENT_KEY`. The gateway swaps it for `ENGINE_CLIENT_KEY` before calling the engine.

### Image OCR example

```bash
curl -s http://localhost:8000/createTask -H "Content-Type: application/json" -d '{"clientKey":"change-me-public-key","task":{"type":"ImageToTextTask","image":"aGVsbG8="}}'
curl -s http://localhost:8000/getTaskResult -H "Content-Type: application/json" -d '{"clientKey":"change-me-public-key","taskId":"<taskId from createTask>"}'
```

### reCAPTCHA v3 example

```bash
curl -s http://localhost:8000/createTask -H "Content-Type: application/json" -d '{"clientKey":"change-me-public-key","task":{"type":"RecaptchaV3TaskProxyless","websiteURL":"https://example.com","websiteKey":"<site key>","pageAction":"login","minScore":0.7}}'
curl -s http://localhost:8000/getTaskResult -H "Content-Type: application/json" -d '{"clientKey":"change-me-public-key","taskId":"<taskId from createTask>"}'
```

Supported task types are the ones reported by the engine health endpoint. v1 handles reCAPTCHA v2/v3, hCaptcha, Turnstile, image OCR and image classification.

## Limits

- Proxyless only. A task with `proxy` or `proxyType` is rejected with `ERROR_TASK_NOT_SUPPORTED`; solutions come from the server IP.
- 2 tasks in flight at once, up to 10 waiting in FIFO order, 120 s max wait. Overflow returns `ERROR_TOO_MANY_TASKS`.
- Each accepted task is written as one JSON line to `logs/tasks.jsonl` (10 MB per file, 5 backups).

## Phase 2

GeeTest, Lemin and slider captchas are not covered by the engine yet; the plan is to add them with PyPasser (MIT).
