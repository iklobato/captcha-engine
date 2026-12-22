# captcha-engine — Design

Date: 2026-12-22. Status: approved pending final review.

## Intent

A self-hosted HTTP API that solves CAPTCHAs with AI. Bots and scrapers call one
endpoint instead of paying a captcha service. The solving logic is reused from
OhMyCaptcha (MIT), pinned and wrapped thin, configured to use a vision model
through OpenRouter.

## Goals

- One self-hosted HTTP API on Docker, YesCaptcha / AntiCaptcha compatible
  (`POST /createTask`, `POST /getTaskResult`, `POST /getBalance`).
- Solve everything OhMyCaptcha supports: reCAPTCHA v2/v3 (and v3 Enterprise),
  hCaptcha, Cloudflare Turnstile, image-to-text OCR, image classification
  (hCaptcha, reCAPTCHA v2, FunCaptcha, AWS grids). Its recognition prompt
  also handles click / slide / drag_match challenges.
- Vision model through OpenRouter (`/v1/chat/completions`, OpenAI-compatible).
  No local GPU model required.
- A thin gateway in front: public API key, per-task log line, concurrency cap
  with a small queue, and the place where engines OhMyCaptcha lacks will be
  added later.
- Reproducible: the engine is pinned to commit `0b543d543670` of
  `shenhao-stu/ohmycaptcha`.
- Reachable on LAN / Tailscale at port 8000, no TLS in v1.

## Non-goals (v1)

- GeeTest v4, Lemin, ARCaptcha, and a dedicated slider/puzzle backend.
  Phase 2: PyPasser (MIT) as a second backend behind the gateway.
- Per-task proxy support. v1 uses the Proxyless task types only; solutions
  leave from this server's IP.
- Persistent task storage or a database (OhMyCaptcha stores tasks in memory,
  10-minute TTL).
- Response translation for non-YesCaptcha clients (pure pass-through).
- Multi-node scaling, billing/credits, dashboard UI, browser extension, SDKs,
  public internet / TLS / reverse proxy.

## Anti-goals

- Calling a paid solver API (2captcha, Capsolver) as the engine.
- Requiring a GPU or a local model server.
- Forking OhMyCaptcha before we find a proven bug in it.

## Constraints

- OhMyCaptcha is FastAPI + Playwright (headless Chromium) + an OpenAI-compatible
  client. It has two model backends, `LOCAL_*` and `CLOUD_*`. Image recognition
  and classification use `LOCAL_*` (`src/services/recognition.py`,
  `src/services/classification.py`); reCAPTCHA v2 audio uses `CLOUD_*`. We point
  both sets at OpenRouter.
- OhMyCaptcha has no published container image, no releases, last commit
  2026-03-09. Its dependency pins are old (playwright 1.49.1, openai 1.82.0,
  fastapi 0.119.0). Risk: a small fix may be needed on first boot.
- Licenses: OhMyCaptcha MIT, PyPasser MIT. Avoid GPL-3.0 hcaptcha-challenger
  in v1.
- Host: this Linux home server (ThinkPad), Docker Compose, services in
  containers rather than host processes.
- Response shapes stay exactly as OhMyCaptcha returns them: HTTP 200 with
  `errorId` / `errorCode` for its own errors, FastAPI 422 for malformed JSON,
  fixed `getBalance` value. No adapter layer.

## Approaches considered

1. **Thin wrapper + pinned OhMyCaptcha container (chosen).** Smallest code,
   ships fastest. Inherits OhMyCaptcha limits: in-memory tasks, no puzzles.
2. **Fork OhMyCaptcha and own it.** Full control, full maintenance. Premature
   while upstream works.
3. **Rewrite from scratch** (FastAPI + Playwright + VLM). Cleanest design,
   most work.

## Design

### Repo layout

Path: `/home/iklo/captcha-engine`.

```
captcha-engine/
  docker-compose.yml
  .env.example
  README.md
  engine/                  # OhMyCaptcha pinned at 0b543d543670
  gateway/
    app.py                 # FastAPI proxy, public port 8000
    Dockerfile
  tests/
    test_gateway.py        # unit: fake engine via httpx MockTransport
    test_live.py           # live smoke tests, marked live
  logs/                    # gitignored, gateway JSONL output
  docs/superpowers/specs/2026-12-22-captcha-engine-design.md
```

### Components

**engine** (container, internal port 8001): OhMyCaptcha, unmodified.

- `CLIENT_KEY` = internal key shared with gateway.
- `CLOUD_BASE_URL=https://openrouter.ai/api/v1`
- `CLOUD_API_KEY=<OpenRouter key>`
- `CLOUD_MODEL=<OpenRouter vision model>`
- `LOCAL_BASE_URL`, `LOCAL_API_KEY`, `LOCAL_MODEL` = same OpenRouter values,
  so image OCR and image classification need no local server.
- `BROWSER_HEADLESS=true`, `CAPTCHA_TIMEOUT=30`, `CAPTCHA_RETRIES=3`,
  `BROWSER_TIMEOUT=30`.

**gateway** (container, public port 8000): small FastAPI app, ~150 lines.

- Forwards `/createTask`, `/getTaskResult`, `/getBalance` and
  `/api/v1/health` to the engine, swapping the public `clientKey` for the
  engine's internal `CLIENT_KEY`.
- If `PUBLIC_CLIENT_KEY` is empty, accepts any key; when set, rejects a
  mismatch with YesCaptcha-style `errorId: 1`,
  `errorCode: ERROR_KEY_DOES_NOT_EXIST`.
- Rejects a task carrying a non-empty `proxy` or `proxyType` field with
  `ERROR_TASK_NOT_SUPPORTED` (v1 is Proxyless only), so a proxy is never
  silently ignored.
- Concurrency cap: at most 2 tasks in flight (created and not yet finished).
  A `createTask` arriving when 2 are running waits in a small FIFO queue
  (max 10 waiting; beyond that returns `ERROR_TOO_MANY_TASKS`). A slot frees
  when the task's `getTaskResult` reports ready or error, or after the
  engine's 10-minute TTL.
- Appends one JSON line per `createTask` to `logs/tasks.jsonl`: timestamp,
  task type, target URL / site key, task id, public key id. No image payload.
  Uses stdlib `RotatingFileHandler` (10 MB, 5 files) as the writer's call.
- `GET /health`: checks engine health, returns combined status.
- Phase 2 home for extra task types (GeeTest, slider).

**docker-compose.yml**

- `engine` and `gateway` on one internal network; only gateway publishes
  `0.0.0.0:8000` (LAN / Tailscale reachable, no TLS).
- `restart: unless-stopped`.
- Bind mount `./logs:/app/logs`.
- Memory limit on the engine service, sized from the host's real RAM at
  implementation time (placeholder 2 GB until measured).
- Secrets come from `.env` (gitignored); `.env.example` lists every variable.

### Data flow

Client `POST /createTask` (YesCaptcha JSON) -> gateway validates public key,
takes a concurrency slot, logs the line, forwards with engine key ->
OhMyCaptcha TaskManager creates an in-memory task -> Playwright solver or
OpenRouter vision call -> client polls `POST /getTaskResult` -> gateway
forwards and releases the slot on ready/error -> solution returned unchanged.

### Testing

Unit (no network):

- Gateway rejects a wrong public key with a YesCaptcha-style error.
- Gateway rejects a task carrying `proxy` / `proxyType`.
- Gateway forwards a createTask to a fake engine (httpx `MockTransport`)
  with the engine key and writes one log line.
- Concurrency cap: with 2 in-flight tasks, a third waits; when one finishes
  the third proceeds; overflow past the queue returns `ERROR_TOO_MANY_TASKS`.
- Health endpoint reflects engine failure.

Live smoke (explicitly marked, run manually or by a `-m live` flag):

1. `GET /health` through gateway returns ok.
2. Image OCR: one small committed text-captcha image, `ImageToTextTask`,
   assert the returned text matches. Proves the OpenRouter vision wiring.
3. reCAPTCHA v3 on `https://antcpt.com/score_detector/` with site key
   `6LcR_okUAAAAAPYrPe-HK_0RULO1aZM15ENyM-Mf` (the target OhMyCaptcha
   documents). Assert a token comes back.
4. hCaptcha and Turnstile on public demo pages, best effort (depends on site
   and IP reputation).

Acceptance for v1: unit tests pass, image OCR live test passes, reCAPTCHA v3
live test returns a token, a task line appears in `logs/tasks.jsonl`.

### Phase 2 (after v1 works)

Add PyPasser (MIT) as a second backend in the gateway for GeeTest v4, Lemin,
ARCaptcha and slider/puzzle types. Gateway routes by task type.

## Left to the builder

- Pick the default OpenRouter vision model. Must accept images through
  OpenAI-compatible chat completions; verify with the image OCR test.
- Choose how the engine is pulled: git submodule or `git clone && git checkout`
  in a Dockerfile build stage. Pick the simpler one for compose.
- Confirm OhMyCaptcha's Dockerfile runs as-is on this host; patch only what
  fails (for example a pin bump).
- Size the engine memory limit from the host's real RAM (`free -h`) and a
  measured browser task, not a guess.

## Calls made without asking

- Log rotation: stdlib `RotatingFileHandler` (10 MB, 5 files), so
  `tasks.jsonl` does not grow forever.
- Proxy field handling: reject with an explicit error instead of letting
  OhMyCaptcha ignore it.
- Queue behavior: small FIFO queue of 10, then `ERROR_TOO_MANY_TASKS`.
