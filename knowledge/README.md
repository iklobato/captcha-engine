# captcha-engine: knowledge index

Snapshot: `v1` @ `dd4160c` (2026-12-22). Verified by unit suite, live smoke tests against the running compose stack and `curl http://localhost:8000/health`. Not read: OhMyCaptcha source beyond the files named here, second-browser memory measurement.

## Status at a glance
- **Repo:** public at https://github.com/iklobato/captcha-engine, default branch `main`, branch `v1` tracks the same work.
- **Done:** self-hosted YesCaptcha-compatible API in Docker Compose: pinned OhMyCaptcha engine plus thin FastAPI gateway with key swap, proxy rejection, 2-in-flight cap with FIFO queue, TTL, JSONL task log and README. Live tests pass for health, image OCR and reCAPTCHA v3.
- **Discovered:** engine OCR path ignores `image` and needs `body` (base64); the default OpenRouter vision model `google/gemini-4-hydrogen` spends the engine 1024-token budget on reasoning and returns empty or truncated JSON; `google/gemma-4-26b-a4b-it` works in under 1 s; `pytest.ini` is ignored by `~/.gitignore` line 128, so it was force-added.
- **Next steps:** Phase 2 with PyPasser for GeeTest, Lemin and slider. Re-measure memory with two concurrent browser tasks.
- **What's left:** `test_live_extra_captchas` (hCaptcha/Turnstile demos) skips unless `LIVE_EXTRA=1` and was never run; reCAPTCHA v2 solve time is slow (86-183 s per task) and costs more OpenRouter tokens with Sonnet.
- **Monitor:** docker compose stack at `/home/iklo/captcha-engine` is running (`captcha-engine-engine-1`, `captcha-engine-gateway-1`).

## Topics
- `engine.md`: pinned OhMyCaptcha container, env contract, vision model gotcha, health check.
- `gateway.md`: gateway routes, error codes, slots queue, task log.
- `live-tests.md`: pytest markers, live stack tests, how to rerun.

## Session log
- 2026-12-22 later: gateway bound to 127.0.0.1, LOCAL_MODEL moved to sonnet-5.5 via IMAGE_MODEL, repo published public on GitHub (main + v1), compose defaults for the client keys and requires only OPENROUTER_API_KEY.
