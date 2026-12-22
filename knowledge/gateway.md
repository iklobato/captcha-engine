# captcha-engine: gateway

Snapshot: `v1` @ `dd4160c` (2026-12-22). Verified by `pytest tests/ -v` → `21 passed, 4 deselected in 0.22s` and live tests.

## Files and shape
- `gateway/app.py`: `GatewayAppFactory.create_app` (module alias `CreateApp`, used by uvicorn `--factory`), `GatewaySettings`, route handlers, key swap, proxy rejection, health.
- `gateway/slots.py`: `SlotLimits` (queue_timeout 120 s, ttl 600 s, injectable clock) and `TaskSlots` (cap 2 in flight, 10 waiting, FIFO via list of `asyncio.Event`).
- `gateway/Dockerfile`: copies `app.py`, `__init__.py`, `slots.py`; runs `uvicorn gateway.app:CreateApp --factory --host 0.0.0.0 --port 8000`.
- Compose publishes `0.0.0.0:8000:8000` since 2026-12-22 so LAN machines can call the API; it was `127.0.0.1:8000:8000` for a while because the demo page embeds `PUBLIC_CLIENT_KEY`. Requests still need the matching `clientKey`.

## API contract the gateway adds
- Public key is `PUBLIC_CLIENT_KEY`; empty accepts any key; mismatch returns HTTP 200 `ERROR_KEY_DOES_NOT_EXIST` / `Invalid clientKey`. Gateway swaps the accepted key for `ENGINE_CLIENT_KEY` before calling the engine.
- Task with non-empty `proxy` or `proxyType` → HTTP 200 `ERROR_TASK_NOT_SUPPORTED` / `proxy not supported in v1`.
- More than 2 in flight and queue full (10) → HTTP 200 `ERROR_TOO_MANY_TASKS` / `too many tasks in flight`.
- Engine unreachable or times out → HTTP 200 `ERROR_SERVICE_UNAVAILABLE`; reservation is released.
- Everything else is pass-through: engine status and body returned unchanged; extra task fields are not stripped.
- `GET /health` returns `{"status":"ok","engine":<body>}` or 503 degraded when the engine is down.

## Slot lifecycle (easy to break)
- `TaskSlots.acquire` reserves a slot before forwarding `createTask`; `bind(taskId)` happens only when the engine returns `errorId == 0` and a string `taskId`.
- A failed `createTask` (engine error, HTTP exception, cancel, non-JSON body, `errorId == 0` without string `taskId`) must call `release_reservation`; non-JSON create replies return `ERROR_SERVICE_UNAVAILABLE` / `engine returned invalid JSON` with HTTP 200.
- Non-JSON `getTaskResult` replies are passed through unchanged and skip the release check.
- Slots are freed on any `getTaskResult` poll where `status == "ready"` OR `errorId != 0`, on duplicate finished polls (unknown taskId is a no-op) and after 600 s TTL via `prune()`.
- `GatewayAppFactory.build_slots` uses `is not None` checks for `max_in_flight` / `max_waiting`; `or DEFAULT` turned `max_waiting=0` into 10 and hung a test.

## Task log
- `LOG_PATH` defaults to `/app/logs/tasks.jsonl`, mounted from `./logs`. One JSON line per accepted task with keys `ts`, `taskId`, `type`, `websiteURL`, `websiteKey`, `key_id` (sha256 hexdigest first 8 chars of the request public key).
- Rotation: `RotatingFileHandler(10 MB, backupCount=5)` via logger name `gateway.tasks.<log_path>`.
- Live evidence in `logs/tasks.jsonl`:
  `{"ts": "2026-12-22T01:59:30.230238+00:00", "taskId": "f631eab2-...", "type": "RecaptchaV3TaskProxyless", "websiteURL": "https://antcpt.com/score_detector/", "websiteKey": "6LcR_okUAAAAAPYrPe-HK_0RULO1aZM15ENyM-Mf", "key_id": "4dcb5d64"}`.

## Demo page (2026-12-22)
- `gateway/demo.py` (`DemoPage`) registers `GET /` and `GET /demo`, reads `gateway/static/demo.html` and replaces `__PUBLIC_CLIENT_KEY__` with the JSON-quoted `PUBLIC_CLIENT_KEY`. Wired in `create_app`; Dockerfile copies `demo.py` and `static/`.
- `gateway/static/demo.html` is single file vanilla JS: canvas-generated inputs, 19 type cards, per-card button and "Testar todos" sequential runner; `?run=all` auto-runs and sets `window.__DEMO_DONE__ = true`, `#summary` holds the final counts.
- `gateway/static/` is ignored by global `~/.gitignore` line 74 (`static/`); add `gateway/static/demo.html` with `git add -f`.
- Test `tests/test_demo_page.py` asserts 200, key injection and all 19 type names in the HTML.
