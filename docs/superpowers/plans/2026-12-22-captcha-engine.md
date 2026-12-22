# captcha-engine Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ship a self-hosted YesCaptcha-compatible captcha-solving API: OhMyCaptcha pinned as the engine in Docker, with a thin FastAPI gateway in front.

**Architecture:** Two containers on one compose network. `engine` runs OhMyCaptcha (FastAPI + Playwright + OpenAI-compatible vision client) pointed at OpenRouter for both `LOCAL_*` and `CLOUD_*` backends. `gateway` exposes port 8000, swaps the public key for the engine key, rejects per-task proxies, caps in-flight tasks with a FIFO queue, logs one JSON line per task, and proxies everything else unchanged.

**Tech Stack:** Python 3.11, FastAPI, httpx, uvicorn, Docker Compose, pytest.

**Spec:** `docs/superpowers/specs/2026-12-22-captcha-engine-design.md`

## Global Constraints

- Engine pinned to commit `0b543d5436700fa3455e634583e2642a8a64159f` of `shenhao-stu/ohmycaptcha`, unmodified.
- Gateway is pure pass-through: response status and body from OhMyCaptcha are returned unchanged.
- Public key: empty `PUBLIC_CLIENT_KEY` accepts any key; set rejects mismatches with HTTP 200 `{"errorId": 1, "errorCode": "ERROR_KEY_DOES_NOT_EXIST", "errorDescription": "Invalid clientKey"}`.
- Task carrying non-empty `proxy` or `proxyType` -> HTTP 200 `{"errorId": 1, "errorCode": "ERROR_TASK_NOT_SUPPORTED", "errorDescription": "proxy not supported in v1"}`.
- Concurrency: max 2 tasks in flight, max 10 waiting in FIFO queue; overflow -> HTTP 200 `{"errorId": 1, "errorCode": "ERROR_TOO_MANY_TASKS", "errorDescription": "too many tasks in flight"}`. Slot frees when `getTaskResult` reports ready or an engine error, or after 600 s TTL.
- Engine unreachable -> HTTP 200 `{"errorId": 1, "errorCode": "ERROR_SERVICE_UNAVAILABLE", "errorDescription": "<short reason>"}`; the slot is released.
- Logs: `logs/tasks.jsonl`, one JSON object per line, `RotatingFileHandler(maxBytes=10*1024*1024, backupCount=5)`.
- Only gateway publishes `0.0.0.0:8000`; engine listens on internal port `8001`; LAN/Tailscale, no TLS.
- Vision: OpenRouter `https://openrouter.ai/api/v1`; default model `google/gemini-4-hydrogen` (verified image-capable via OpenRouter models API; swap via `VISION_MODEL` if live OCR fails).
- Engine memory limit 2 GB, gateway 256 MB (host: 30 GiB total, 7.7 GiB available, 8 CPU; re-check with `docker stats` after one browser task).
- No new dependencies outside: engine's own pins; gateway runtime `fastapi==0.119.0`, `uvicorn[standard]==0.32.1`, `httpx==0.28.1`; dev `pytest==8.3.5` only. Pillow is already installed in the engine image by OhMyCaptcha; the live OCR test runs inside the test venv, so add `pillow==11.1.0` to `requirements-dev.txt` for that test.
- Python rules: no `elif` chains where a guard works, `<=3` params, errors propagate to the HTTP border (catch at route handlers only, to produce YesCaptcha error shapes as specified).

## Review Focus

1. Engine unreachable or times out during `createTask` -> YesCaptcha-style error, slot released (not left occupied). Test in Task 2.
2. Duplicate `getTaskResult` polls after the task is already released -> no double-release, no crash. Test in Task 4.
3. `getTaskResult` for an unknown `taskId` (gateway restarted mid-task) -> passes through unchanged, no crash. Test in Task 4.
4. Malformed JSON body or missing `task` object -> clean FastAPI 422, no uncaught error. Test in Task 2.
5. Extra task fields (`userAgent`, `minScore`, `pageAction`, image payload) -> forwarded unchanged; gateway strips nothing except swapping `clientKey`. Test in Task 2.

---

### Task 1: Repo scaffold + pinned engine container

**Files:**
- Create: `.gitignore`, `.env.example`, `engine/Dockerfile`, `docker-compose.yml` (engine service only for now)
- Already present: `docs/superpowers/specs/2026-12-22-captcha-engine-design.md`

**Interfaces:**
- Consumes: nothing.
- Produces: compose service `engine` on internal port 8001; env contract `ENGINE_CLIENT_KEY`, `OPENROUTER_API_KEY`, `VISION_MODEL` (default `google/gemini-4-hydrogen`), `PUBLIC_CLIENT_KEY`.

- [ ] **Step 1: Init git repo and `.gitignore`**

`git init` in `/home/iklo/captcha-engine`. `.gitignore` contents: `.env`, `logs/`, `__pycache__/`, `.pytest_cache/`, `*.pyc`.

- [ ] **Step 2: Write `.env.example`**

Every variable, no real values:
```
ENGINE_CLIENT_KEY=change-me-engine-key
PUBLIC_CLIENT_KEY=change-me-public-key
OPENROUTER_API_KEY=sk-or-...
VISION_MODEL=google/gemini-4-hydrogen
```

- [ ] **Step 3: Write `engine/Dockerfile`**

```dockerfile
FROM python:3.11-slim

ARG OMC_REPO=https://github.com/shenhao-stu/ohmycaptcha.git
ARG OMC_REF=0b543d5436700fa3455e634583e2642a8a64159f

RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
RUN git clone "$OMC_REPO" . && git checkout "$OMC_REF"
RUN pip install --no-cache-dir -r requirements.txt
RUN playwright install --with-deps chromium

EXPOSE 8001
CMD ["python", "main.py"]
```

- [ ] **Step 4: Write `docker-compose.yml` with the engine service**

```yaml
services:
  engine:
    build: ./engine
    restart: unless-stopped
    mem_limit: 2g
    environment:
      SERVER_PORT: "8001"
      CLIENT_KEY: ${ENGINE_CLIENT_KEY}
      CLOUD_BASE_URL: https://openrouter.ai/api/v1
      CLOUD_API_KEY: ${OPENROUTER_API_KEY}
      CLOUD_MODEL: ${VISION_MODEL:-google/gemini-4-hydrogen}
      LOCAL_BASE_URL: https://openrouter.ai/api/v1
      LOCAL_API_KEY: ${OPENROUTER_API_KEY}
      LOCAL_MODEL: ${VISION_MODEL:-google/gemini-4-hydrogen}
      BROWSER_HEADLESS: "true"
      CAPTCHA_TIMEOUT: "30"
      CAPTCHA_RETRIES: "3"
      BROWSER_TIMEOUT: "30"
```

- [ ] **Step 5: Build and verify the engine boots**

Run: `cp .env.example .env` (fill a real `OPENROUTER_API_KEY`), `docker compose up -d --build engine`, then:
`docker compose exec engine python -c "import urllib.request; print(urllib.request.urlopen('http://localhost:8001/api/v1/health').read().decode())"`
Expected: JSON with `"status": "ok"`, `"cloud_model": "google/gemini-4-hydrogen"`, `"local_model": "google/gemini-4-hydrogen"`, `supported_task_types` listing the 19 types.
If the build fails: patch only the failing pin in `engine/Dockerfile` after the clone (e.g. `pip install -r requirements.txt` pin bump) and record why in a comment.

- [ ] **Step 6: Commit**

```bash
git add .gitignore .env.example engine/Dockerfile docker-compose.yml docs/
git commit -m "chore: scaffold repo and pinned OhMyCaptcha engine container"
```

---

### Task 2: Gateway pass-through, auth, proxy rejection, health

**Files:**
- Create: `gateway/__init__.py`, `gateway/app.py`, `gateway/requirements.txt`, `gateway/Dockerfile`, `requirements-dev.txt`, `tests/test_gateway.py`

**Interfaces:**
- Consumes: engine HTTP API on `engine_base_url` (`/createTask`, `/getTaskResult`, `/getBalance`, `/api/v1/health`).
- Produces: `gateway.app.create_app(*, engine_base_url=None, engine_client_key=None, public_client_key=None, log_path=None, max_in_flight=None, max_waiting=None, engine_transport=None, clock=time.monotonic) -> FastAPI`. Defaults read env: `ENGINE_BASE_URL` (`http://engine:8001`), `ENGINE_CLIENT_KEY`, `PUBLIC_CLIENT_KEY`, `LOG_PATH` (`logs/tasks.jsonl`), `MAX_IN_FLIGHT` (2), `MAX_WAITING` (10). Routes: `POST /createTask`, `POST /getTaskResult`, `POST /getBalance`, `GET /api/v1/health`, `GET /health`. App state: `app.state.engine_client` (httpx.AsyncClient), `app.state.slots` (created in Task 4), `app.state.task_logger`.

- [ ] **Step 1: Write failing tests in `tests/test_gateway.py`**

Helpers: a `MockTransport` handler that records requests; a `make_app(...)` calling `create_app(engine_base_url="http://engine", engine_client_key="engine-key", public_client_key="pub", log_path=str(tmp_path / "tasks.jsonl"), engine_transport=MockTransport(handler))`. Tests use `httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gw")` inside `asyncio.run(...)` (no pytest-asyncio).

Tests to write:
- `test_wrong_public_key_rejected`: POST `/createTask` with `clientKey: "bad"` -> status 200, JSON `{"errorId": 1, "errorCode": "ERROR_KEY_DOES_NOT_EXIST", "errorDescription": "Invalid clientKey"}`; engine never called.
- `test_any_key_accepted_when_public_key_unset`: app with `public_client_key=""`, `clientKey: "anything"` -> forwarded.
- `test_proxy_field_rejected`: task with `"proxy": "http://1.2.3.4:8080"` (and separately `"proxyType": "http"`) -> `ERROR_TASK_NOT_SUPPORTED`; engine never called.
- `test_create_task_forwarded_with_engine_key_and_passthrough`: fake engine returns status 200 body `{"errorId": 0, "taskId": "t-1"}`, and also returns an extra field; assert gateway returns that exact body and status, engine saw `clientKey == "engine-key"`, and extra task fields (`userAgent`, `minScore`) were untouched.
- `test_engine_unreachable_returns_service_unavailable`: MockTransport raises `httpx.ConnectError` -> status 200, `errorId: 1`, `errorCode: "ERROR_SERVICE_UNAVAILABLE"`.
- `test_malformed_json_returns_422`: POST raw `"{not json"` with `content-type: application/json` -> status 422, no exception.
- `test_missing_task_field_does_not_crash`: body `{"clientKey": "pub"}` -> forwarded (engine decides), status 200.
- `test_get_balance_and_health_passthrough`: `/getBalance` forwards with engine key; `/health` with engine health JSON returns `{"status": "ok", "engine": {...}}`; when engine health raises, `/health` returns status 503 with `{"status": "degraded", ...}`.
- `test_log_line_written`: after one successful `createTask`, `log_path` has one JSON line with keys `ts`, `taskId`, `type`, `websiteURL`, `websiteKey`, `key_id` (8-char sha256 prefix of the public key), and no image payload even when task had `image`.

- [ ] **Step 2: Run tests to verify they fail**

Run: `python3 -m pytest tests/test_gateway.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'gateway'`).

- [ ] **Step 3: Implement `gateway/app.py`**

- `create_app(...)` as in Interfaces; build `httpx.AsyncClient(base_url=engine_base_url, transport=engine_transport, timeout=60.0)` stored on `app.state.engine_client`; close it in a lifespan shutdown.
- Key check + proxy check as Global Constraints (HTTP 200 JSON bodies).
- `POST /createTask`: parse body as `dict` (FastAPI `Body(...)`; malformed JSON -> 422 automatically). On key/proxy errors return `JSONResponse(status_code=200, content=...)`. Acquire a slot (Task 4; in this task stub `slots` via a simple placeholder that always grants — Task 4 replaces it). Forward `POST /createTask` with `clientKey` replaced by `engine_client_key` and body otherwise identical; on `httpx.HTTPError` return `ERROR_SERVICE_UNAVAILABLE` and release slot; on success return engine status/body verbatim; record task id if `errorId == 0`.
- `POST /getTaskResult`: replace `clientKey`, forward, return verbatim; release slot when body has `status == "ready"` or `errorId != 0` (Task 4 wiring).
- `POST /getBalance`: replace `clientKey`, forward, return verbatim; on `httpx.HTTPError` return `ERROR_SERVICE_UNAVAILABLE`.
- `GET /api/v1/health`: forward engine `/api/v1/health`, return verbatim; `httpx.HTTPError` -> 503 `{"status": "degraded", "error": "<short>"}`.
- `GET /health`: call engine `/api/v1/health` with `timeout=5.0`; ok -> `{"status": "ok", "engine": <body>}`; error -> 503 `{"status": "degraded", "error": "<short>"}`.
- Task log: in `create_app`, configure logger name `f"gateway.tasks.{log_path}"`, `propagate=False`, `RotatingFileHandler(log_path, maxBytes=10*1024*1024, backupCount=5)` (create parent dir), formatter `"%(message)s"`; message is `json.dumps({...})`. Log only after an accepted `createTask` (not on rejects).

- [ ] **Step 4: Write `gateway/requirements.txt`, `gateway/Dockerfile`, `requirements-dev.txt`**

`gateway/requirements.txt`: `fastapi==0.119.0`, `uvicorn[standard]==0.32.1`, `httpx==0.28.1`.
`requirements-dev.txt`: `pytest==8.3.5`, `fastapi==0.119.0`, `uvicorn[standard]==0.32.1`, `httpx==0.28.1`.
`gateway/Dockerfile`:
```dockerfile
FROM python:3.11-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py __init__.py /app/gateway/
RUN mkdir -p /app/logs
EXPOSE 8000
CMD ["uvicorn", "gateway.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
```
Note: `COPY app.py __init__.py /app/gateway/` requires the Docker build context to be `./gateway`; the file paths resolve inside `/app/gateway/`. Verify build works.

- [ ] **Step 5: Run tests to verify they pass**

Run: `python3 -m pytest tests/test_gateway.py -v`
Expected: PASS. Fix anything failing.

- [ ] **Step 6: Commit**

```bash
git add gateway requirements-dev.txt tests/test_gateway.py
git commit -m "feat: add gateway with key swap, proxy rejection, health and task log"
```

---

### Task 3: Concurrency cap, FIFO queue, TTL, duplicate/unknown task handling

**Files:**
- Create: `gateway/slots.py`, `tests/test_slots_http.py`
- Modify: `gateway/app.py` (wire real slots, `getTaskResult` release, create failure release)

**Interfaces:**
- Consumes: gateway routes from Task 2.
- Produces: `gateway.slots.TaskSlots(max_in_flight: int, max_waiting: int, queue_timeout: float = 120.0, ttl: float = 600.0, clock: Callable[[], float] = time.monotonic)` with async `acquire() -> bool`, `bind(task_id: str) -> None`, `release_reservation() -> None`, `release_task(task_id: str) -> None`, `prune() -> None`. `acquire()` returns `False` when queue is full or wait times out.

- [ ] **Step 1: Write failing tests in `tests/test_slots_http.py`**

Tests (through HTTP, `asyncio.run`):
- `test_third_task_queued_and_proceeds_after_release`: app with `max_in_flight=1`, `max_waiting=1`; fake engine holds createTask and getTaskResult responses. Start createTask A (returns taskId `t-a`), start createTask B concurrently (should block), then createTask C -> returns `ERROR_TOO_MANY_TASKS`. Complete A via getTaskResult (`status: "ready"`) -> B proceeds and gets its own taskId.
- `test_create_error_releases_slot`: first createTask engine returns `{"errorId": 1, ...}`; second createTask still succeeds (slot not leaked).
- `test_duplicate_finished_poll_does_not_double_release`: getTaskResult ready twice for same taskId then a new createTask still works; no 500.
- `test_unknown_task_id_poll_passes_through`: getTaskResult for `t-unknown` -> engine response returned unchanged.
- `test_stale_task_slot_expires_after_ttl`: inject `clock`; createTask gets taskId, advance clock by 601 s (monkeypatched callable), then a new createTask succeeds even though slot was occupied.

- [ ] **Step 2: Run tests to verify they fail**

Run: `python3 -m pytest tests/test_slots_http.py -v`
Expected: FAIL (queue/errors missing).

- [ ] **Step 3: Implement `gateway/slots.py` and wire it**

Algorithm: `_active = 0` (reservations + bound tasks), `_tasks: dict[str, float]` bound task id -> clock at bind, `_waiters: deque[asyncio.Event]`, `_reserved_unbound = 0`. `prune()` drops `_tasks` entries older than `ttl` and decrements `_active`. `acquire()`: prune; if `_active < max_in_flight` and `_waiters` empty: `_active += 1; _reserved_unbound += 1; return True`; if `len(_waiters) >= max_waiting`: return False; else create event, append, `await asyncio.wait_for(event.wait(), queue_timeout)`; on timeout remove event from deque and return False; when woken, capacity has already been transferred (`_active` and `_reserved_unbound` incremented by the releaser) so return True. `bind(task_id)`: `_reserved_unbound -= 1; _tasks[task_id] = clock()`. `release_reservation()`: `_reserved_unbound -= 1; _free_one()`. `release_task(task_id)`: pop `_tasks` if present (ignore if absent); if popped: `_free_one()`. `_free_one()`: `_active -= 1`; if `_waiters`: pop left, `_active += 1`, `_reserved_unbound += 1`, `event.set()`.

Wire in `gateway/app.py`:
- createTask: acquire slot before forwarding (if False return `ERROR_TOO_MANY_TASKS`); bind on `taskId`; `release_reservation()` on engine error/exception; log line after success.
- getTaskResult: on `status == "ready"` or `errorId != 0`, call `release_task(taskId)`; always forward unchanged.

- [ ] **Step 4: Run all tests**

Run: `python3 -m pytest tests/ -v`
Expected: PASS (all Task 2 and Task 3 tests).

- [ ] **Step 5: Commit**

```bash
git add gateway/slots.py gateway/app.py tests/test_slots_http.py
git commit -m "feat: add in-flight task cap with FIFO queue and TTL"
```

---

### Task 4: Compose wiring + README

**Files:**
- Modify: `docker-compose.yml` (add gateway service, ports, volume), `README.md` (create)

**Interfaces:**
- Consumes: `gateway/Dockerfile`, env contract from Tasks 1-3.
- Produces: full stack up via `docker compose up -d --build`.

- [ ] **Step 1: Add gateway service to `docker-compose.yml`**

```yaml
  gateway:
    build: ./gateway
    restart: unless-stopped
    mem_limit: 256m
    ports:
      - "0.0.0.0:8000:8000"
    environment:
      ENGINE_BASE_URL: http://engine:8001
      ENGINE_CLIENT_KEY: ${ENGINE_CLIENT_KEY}
      PUBLIC_CLIENT_KEY: ${PUBLIC_CLIENT_KEY:-}
      LOG_PATH: /app/logs/tasks.jsonl
      MAX_IN_FLIGHT: "2"
      MAX_WAITING: "10"
    volumes:
      - ./logs:/app/logs
    depends_on:
      - engine
```

- [ ] **Step 2: Write `README.md`**

Short: what it is, requirements, `cp .env.example .env` + fill `OPENROUTER_API_KEY`, `docker compose up -d --build`, `curl http://localhost:8000/health`, one `createTask` + `getTaskResult` curl example (image and reCAPTCHA v3), note: Proxyless only, 2 concurrent / 10 queued, logs in `logs/tasks.jsonl`, phase 2 (PyPasser).

- [ ] **Step 3: Start full stack and verify health**

Run: `docker compose up -d --build` then `curl -s http://localhost:8000/health`
Expected: `{"status":"ok","engine":{...}}`.

- [ ] **Step 4: Measure memory and adjust limit if needed**

Run one browser task (via live test below), then `docker stats --no-stream`. If engine RSS + headroom needs more/less than 2 GB, adjust `mem_limit` and note the measured number in a compose comment.

- [ ] **Step 5: Commit**

```bash
git add docker-compose.yml README.md
git commit -m "feat: wire gateway in compose and document usage"
```

---

### Task 5: Live smoke tests (OCR, reCAPTCHA v3, hCaptcha/Turnstile best effort)

**Files:**
- Create: `tests/test_live.py`, `pytest.ini`, `tests/assets/ocr.png` (or generated in test)

**Interfaces:**
- Consumes: running stack at `http://localhost:8000`, env `PUBLIC_CLIENT_KEY` (read from `.env` or env).
- Produces: acceptance proof for the spec.

- [ ] **Step 1: `pytest.ini` with marker**

```ini
[pytest]
markers =
    live: requires the docker compose stack running on localhost:8000
addopts = -m "not live"
```

- [ ] **Step 2: Write `tests/test_live.py`**

Helpers: `create_task(client, task)` and `poll(client, task_id, timeout=120)` posting to `http://localhost:8000` with `clientKey` from `PUBLIC_CLIENT_KEY` env (or read `.env`).
- `test_live_health`: GET `/health` -> 200, `status == "ok"`.
- `test_live_image_ocr`: generate a PNG with Pillow in the test (white background, black text `ABCD` at ~64 px, save to `tmp_path`, base64 it); POST `ImageToTextTask` with `body: <base64>`; poll; assert `solution.text` (stringified) contains `ABCD` case-insensitively. (If the engine expects a different field name, check OhMyCaptcha `src/models/task.py` for `ImageToTextTask` requirements before writing; adjust, not the engine.)
- `test_live_recaptcha_v3`: POST `RecaptchaV3TaskProxyless` with `websiteURL: "https://antcpt.com/score_detector/"`, `websiteKey: "6LcR_okUAAAAAPYrPe-HK_0RULO1aZM15ENyM-Mf"`, `pageAction: "homepage"`; poll; assert `status == "ready"` and non-empty `gRecaptchaResponse`.
- `test_live_extra_captchas` (skipped unless `LIVE_EXTRA=1`): hCaptcha and Turnstile demo task creation, best effort.

- [ ] **Step 3: Run live tests**

Run: `python3 -m pytest tests/test_live.py -v -m live`
Expected: health, OCR, and reCAPTCHA v3 PASS. If OCR fails because the OpenRouter model id is not accepted, change `VISION_MODEL` in `.env` to another image-capable model from `https://openrouter.ai/api/v1/models` and re-run; document the chosen model in README.
If reCAPTCHA v3 fails because of site/DNS/IP, note the actual error from `getTaskResult` in the commit message and keep the test.

- [ ] **Step 4: Verify log line and run full suite**

Run: `tail -n 3 logs/tasks.jsonl` (expect JSON lines from the live runs) and `python3 -m pytest tests/ -v` (unit tests only).
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add pytest.ini tests/test_live.py
git commit -m "test: add live smoke tests for health, image OCR and reCAPTCHA v3"
```

---

## Self-Review

- Spec coverage: engine pin + compose (Task 1), key swap / proxy rejection / pass-through / health / log + rotation (Task 2), cap 2 + FIFO 10 + TTL 600 + slot free on ready/error (Task 3), compose memory limits + README (Task 4), live OCR + reCAPTCHA v3 + best-effort hCaptcha/Turnstile + acceptance log check (Task 5). Phase 2 (PyPasser) is out of v1 by design.
- Step scan: test names and assertions are explicit; `gateway/app.py` behaviors pinned; slot algorithm spelled out because signatures and tests do not determine it.
- Type consistency: `create_app` kwargs match both tasks; `TaskSlots` method names match wiring; `ERROR_*` codes identical across sections.
- Review Focus: each of the 5 lines has a test in Task 2 (unreachable, malformed, extra fields) or Task 3 (duplicate poll, unknown taskId).
- Proportion: plan keeps code blocks to Dockerfile, compose, pytest.ini and the slot algorithm; bodies left to implementer.
