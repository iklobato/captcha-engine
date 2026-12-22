# captcha-engine: engine

Snapshot: `v1` @ `e0bbe70` plus uncommitted patch work (2026-12-22). Verified via compose health and live OCR. Upstream read only in `/tmp/omc/ohmycaptcha-0b543d5436700fa3455e634583e2642a8a64159f` (`src/services/recognition.py`, `src/api/routes.py`).

## Pin and layout
- Engine is OhMyCaptcha pinned to commit `0b543d5436700fa3455e634583e2642a8a64159f` of `shenhao-stu/ohmycaptcha`, unmodified, in `engine/Dockerfile` (base `python:3.11-slim-bookworm`; Trixie dropped `ttf-unifont` and broke Playwright deps).
- Internal port `8001`; only the gateway publishes a port. `BROWSER_HEADLESS=true`, `CAPTCHA_TIMEOUT=30`, `CAPTCHA_RETRIES=3`, `BROWSER_TIMEOUT=30`.
- Both `LOCAL_*` and `CLOUD_*` point at OpenRouter `https://openrouter.ai/api/v1` with the same key (`OPENROUTER_API_KEY`) and model (`VISION_MODEL`).

## Vision model gotcha (2026-12-22)
- `ImageToTextTask` routes to `CaptchaRecognizer`, which requires the image in `body` (base64), resizes to 1440x900, calls the `LOCAL_*` model with a coordinate-JSON system prompt and `max_tokens=1024`, then `json.loads` the content after stripping markdown fences. Result is `{"text": "<json string>"}`.
- `google/gemini-4-hydrogen` burned the whole 1024 tokens on reasoning:
  `google/gemini-4-hydrogen http=200 fin=length comp=1024 reas=1024 parse=False ... content=''`
  and live OCR failed with `ERROR_CAPTCHA_UNSOLVABLE ... Recognition failed after 3 attempts: Expecting value: line 1 column 1 (char 0)`.
- `google/gemma-4-26b-a4b-it` answered in 0.9 s with 167 completion tokens, 0 reasoning, valid JSON:
  `google/gemma-4-26b-a4b-it http=200 fin=stop comp=167 reas=0 parse=True abcd=True 0.9s`
- `openai/gpt-5-nano` also parsed (832 reasoning tokens of 930, close to the cap). `qwen/qwen3.7-flash` and `amazon/nova-lite-v1` were not good enough or did not mention ABCD.
- Current default is `google/gemma-4-26b-a4b-it` in `docker-compose.yml` fallback, `.env.example`, `.env` and README. To change the model edit `VISION_MODEL` in `.env` and run `docker compose up -d engine`.
- 2026-12-22 later: `LOCAL_MODEL` moved to `IMAGE_MODEL` default `anthropic/claude-sonnet-5.5` because gemma-4-26b failed the hCaptcha drag demo 4 pages while sonnet-5.5 passed on page 1. `CLOUD_MODEL` still `VISION_MODEL` gemma. Env inside container confirmed: `LOCAL_MODEL=anthropic/claude-sonnet-5.5`, `CLOUD_MODEL=google/gemma-4-26b-a4b-it`, `RECAPTCHA_MODEL=anthropic/claude-sonnet-5.6`, `HCAPTCHA_MODEL=anthropic/claude-sonnet-5.5`.
- gemma 4 sometimes labels letters separately (`character A` ... `character D`) instead of one `ABCD` token, which the OCR test accepts via click labels.

## Vision patches (2026-12-22)
- The engine image now copies `engine/patches/` over `/app/src/services/` after pip and Playwright install, so model swaps need no upstream fork. Files: `recaptcha_v2.py`, `hcaptcha.py`, `classification.py`; the Dockerfile also runs `sed` to change `wait_until="networkidle"` to `"domcontentloaded"` in `recaptcha_v3.py` and `turnstile.py` because 2captcha pages never reach network idle.
- `classification.py`: upstream parser failed when the model added prose before the JSON (sonnet 5.5 did this on every grid), so the patch extracts the first `{...}` object after trying strict JSON.
- `hcaptcha.py`: hCaptcha now renders grid challenges as divs (`.task-grid`/`.task-image`), not a canvas, so the solver screenshots `.challenge-view` and clicks by its bounding box; the vision prompt was generalized to grid cells, icons and characters. Official interactive page passed in the full matrix run; earlier runs failed depending on the challenge type.
- reCAPTCHA v2 algorithm: whole-grid vision prompt asking for tile indices plus prompt text, clean-state click invariant (`_SELECTED_STATE_JS` checked after 1 s, any selected tile means wrong set and triggers verify reset), up to 30 grid rounds, dynamic 3x3 and static 4x4. Default model `anthropic/claude-sonnet-5.6` via `RECAPTCHA_MODEL`.
- hCaptcha patch uses `HCAPTCHA_MODEL` default `anthropic/claude-sonnet-5.5`; first live solve took 22.3 s.
- Models tried live: `anthropic/claude-sonnet-5.6` solved v2 in 16 rounds (144 s single probe; engine tasks 86-183 s). `google/gemini-4-carbon` was slow (no token by round 10), `openai/gpt-6.1-terra` stuck, `anthropic/claude-haiku-5.5` failed.
- `MAX_GRID_ROUNDS=30`; `CAPTCHA_TIMEOUT=30` was not enough for v2, real solve time 86-183 s per task (task stays pending while solver runs, engine TTL is 10 min).

## Health
- `curl http://localhost:8000/health` → `{"status":"ok","engine":{"status":"ok","supported_task_types":[...19 types...],"browser_headless":true,"cloud_model":"google/gemma-4-26b-a4b-it","local_model":"google/gemma-4-26b-a4b-it"}}`.
- Engine lists 19 task types including `RecaptchaV3TaskProxyless`, `RecaptchaV2TaskProxyless`, `HCaptchaTaskProxyless`, `TurnstileTaskProxyless`, `ImageToTextTask`, `HCaptchaClassification`.
- No GeeTest, Lemin or slider types; Phase 2 is PyPasser (MIT).
- Memory measured 2026-12-22 with one reCAPTCHA v3 browser task: engine 397 MiB / 2 GiB, gateway 38 MiB / 256 MiB. Not re-measured with two concurrent browsers.
