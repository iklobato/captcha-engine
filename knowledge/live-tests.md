# captcha-engine: live-tests

Snapshot: `v1` @ `dd4160c` (2026-12-22). Verified by running both suites in this session.

## How to run
- Unit suite (live tests deselected by `pytest.ini` `addopts = -m "not live"`): `.venv/bin/python -m pytest tests/ -v` → `21 passed, 4 deselected in 0.22s`.
- Live suite needs the compose stack up on `localhost:8000`: `docker compose up -d --build` then `.venv/bin/python -m pytest tests/test_live.py -v -m live`.
- Latest live result: `3 passed, 1 skipped in 18.23s` (`test_live_health`, `test_live_image_ocr`, `test_live_recaptcha_v3` passed; `test_live_extra_captchas` skipped unless `LIVE_EXTRA=1`).
- `tests/test_live.py` reads `PUBLIC_CLIENT_KEY` from env or the repo `.env`; helpers live in `LiveHarness` (immutable-rules hook bans module-level helper functions).
- Dev dependency `pillow==13.0.0` in `requirements-dev.txt` (11.1.0 has no wheel for Python 3.14; installed `.venv` is 3.14.4).

## Test notes
- OCR test generates a white PNG with black `ABCD` in Pillow, sends `{"type":"ImageToTextTask","body":<base64>}`, and asserts `ABCD` appears in `solution.text` OR that concatenated click labels spell it (gemma 4 often returns `character A`, `character B`, ...).
- reCAPTCHA v3 uses `https://antcpt.com/score_detector/` with site key `6LcR_okUAAAAAPYrPe-HK_0RULO1aZM15ENyM-Mf` and `pageAction: homepage`; asserts `status == ready` and non-empty `gRecaptchaResponse`.
- `pytest.ini` is ignored by global `~/.gitignore` line 128 (confirmed with `git check-ignore -v pytest.ini`), so it was added with `git add -f`; keep it tracked.
- `LIVE_EXTRA=1` test posts hCaptcha demo (`https://accounts.hcaptcha.com/demo`, key `10000000-ffff-ffff-ffff-000000000001`) and Turnstile demo (`https://demo.turnstile.workers.dev`, key `1x00000000000000000000AA`) and only asserts ready or engine error; never executed.
- Unverified: reCAPTCHA v2, hCaptcha and Turnstile live solving, and two concurrent browser tasks (cap behavior was only tested via fake engine in unit tests).

## Hard live matrix (2026-12-22)
- `tests/test_live_hard.py` (marker `live_hard`, excluded by default in `pytest.ini`) drives real pages through `tests/page_driver.py` copied into the engine container (host venv has no Playwright) and `docker exec`, using `os.system`.
- Run: `.venv/bin/python -m pytest tests/test_live_hard.py -o addopts="" -m live_hard -v`.
- Result: 39 tests, 34 passed, 5 failed, 30 min 10 s; 21 end to end on the page. Rows in `logs/live-hard-report.jsonl`.
- Failures: 2captcha v3 standard flaky navigation; 2captcha v2 standard and invisible failed after 3 attempts; Turnstile 2captcha interactive 3x failed (token timeout) for both types.
- Real URLs and keys are constants at the top of `tests/test_live_hard.py` (Google demo, recaptcha-demo.appspot.com, 2captcha demos, accounts.hcaptcha.com/demo with and without `?sitekey=...&secret=...`, demo.turnstile.workers.dev).

## Full demo run after fixes (2026-12-22)
- Ran `/demo?run=all` headless via Playwright inside `captcha-engine-engine-1` against `http://gateway:8000`; output kept at `/tmp/demo_page_run_final.json`.
- Result: 19 tipos · 19 com resposta certa · 0 prontos divergentes · 0 falharam.
- Passed: 6 reCAPTCHA v3 (14-18 s), 3 reCAPTCHA v2 (86.4 s, 182.8 s, 154.6 s), hCaptcha 22.1 s, 2 Turnstile (14.1 s), 3 OCR (2.1-2.2 s), 4 classification (2.0 s).
- Demo card timeout raised to 480 s (`gateway/static/demo.html`) because the 240 s timeout cut v2 tasks that were still solving (engine TTL is 10 min).

## Earlier full demo run (before fixes)
- Result: 19 tipos · 15 com resposta certa · 0 prontos divergentes · 4 falharam.
- Failed with `ERROR_CAPTCHA_UNSOLVABLE`: reCAPTCHA v2 (3) and hCaptcha (1) with haiku and the old selection logic. Cause: weak model plus toggling old tiles instead of clean-state clicks.
