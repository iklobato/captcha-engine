# Captcha test plan: complex cases with real URLs

Date: 2026-12-22. Status: planned, not implemented yet.

## Goal

Prove that every one of the 19 task types solves real captchas on real pages, end to end when the page exposes a success state, and cover different use cases, variations and failure paths. A run must produce a report with pass/fail, time and the page evidence for each case.

Constraints from the running stack:

- Gateway on `http://localhost:8000`, proxyless tasks only, 2 in flight, 10 queued.
- Vision models through OpenRouter, so every browser task costs tokens.
- Real URLs change; site keys are parsed from the page at run time when possible, and the values below are the ones seen on 2026-12-22.

## How the tests will be built

- New file `tests/test_live_hard.py` (marker `live_hard`), excluded from the default run by updating `addopts = -m "not live and not live_hard"`.
- `LiveHardHarness` extends the existing `LiveHarness` pattern in `tests/test_live.py` (createTask, poll, client key from `.env`).
- Page drivers, one class per page family, using Playwright inside the engine container (the gateway container has no browser): each driver opens the page, waits for the widget, and exposes `submit_token(token)` or `click_cells(indices)` plus `success()` that returns the visible result text. Success texts are recorded on the first live run and turned into constants.
- Result report: every case appends a line to `logs/live-hard-report.json` and the runner prints a markdown table (`type`, `url`, `use case`, `status`, `seconds`, `e2e`, `note`).
- Repetitions: browser categories run 3 times per URL in complete mode to measure success rate; classification and OCR run once per image.

## Matrix

### 1. reCAPTCHA v3

| Case | URL | Site key | What it proves |
|---|---|---|---|
| Official score demo | https://recaptcha-demo.appspot.com/recaptcha-v3-request-scores.php | `6LdKlZEpAAAAAAOQjzC2v_d36tWxCl6dWsozdSy9` (from page) | token accepted and score displayed; page has buttons for actions homepage, login, buy |
| 2captcha v3 demo | https://2captcha.com/demo/recaptcha-v3 | `6LfB5_IbAAAAAMCtsjEHEHKqcB9iQocwwxTiihJu` | token accepted by the Check button |
| Score detector | https://antcpt.com/score_detector/ | `6LcR_okUAAAAAPYrPe-HK_0RULO1aZM15ENyM-Mf` | real v3 scoring page; score text shown |
| Enterprise | https://2captcha.com/demo/recaptcha-v3-enterprise | `6Lel38UnAAAAAMRwKj9qLH2Ws4Tf2uTDQCyfgR6b` | `RecaptchaV3EnterpriseTask` and `...M1` |
| Aliases | official page | same | `RecaptchaV3TaskProxyless`, `...M1`, `...M1S7`, `...M1S9` each accepted |

E2E: open the page, put the token into `g-recaptcha-response`, click the page submit/check button, assert the success or score text. Variations: `pageAction` homepage, login, buy and missing (default); missing or wrong `websiteKey` must fail; unreachable `websiteURL` must fail.

### 2. reCAPTCHA v2

| Case | URL | Site key | What it proves |
|---|---|---|---|
| Google official demo | https://www.google.com/recaptcha/api2/demo | `6Le-wvkSAAAAAPBMRTvw0Q4Muexq9bi0DJwx_mJ-` | classic checkbox + grid, end to end form submit |
| Checkbox explicit | https://recaptcha-demo.appspot.com/recaptcha-v2-checkbox-explicit.php | parse from page | explicit render widget |
| Checkbox | https://recaptcha-demo.appspot.com/recaptcha-v2-checkbox.php | `6LfW6wATAAAAAHLqO2pb8bDBahxlMxNdo9g947u9` | checkbox widget |
| Invisible | https://recaptcha-demo.appspot.com/recaptcha-v2-invisible.php | `6LcmDCcUAAAAAL5QmnMvDFnfPTP4iCUYRk2MwC0-` | `isInvisible: true` flow |
| 2captcha v2 | https://2captcha.com/demo/recaptcha-v2 | `6LfD3PIbAAAAAJs_eEHvoOl75_83eXSqpPSRFJ_u` | real harder site key, Check button |
| 2captcha enterprise | https://2captcha.com/demo/recaptcha-v2-enterprise | `6Lf26sUnAAAAAIKLuWNYgRsFUfmI-3Lex3xT5N-s` | `RecaptchaV2EnterpriseTaskProxyless` |
| 2captcha invisible | https://2captcha.com/demo/recaptcha-v2-invisible | `6LdO5_IbAAAAAAeVBL9TClS19NUTt5wswEb3Q7C5` | invisible variant on a second page |
| Alias | 2captcha v2 | same | `NoCaptchaTaskProxyless` |

E2E: put token into `g-recaptcha-response`, submit the form, assert the success text. Variations: repeat the hardest page 3 times for success rate; record whether the challenge was 3x3 dynamic, 4x4 static or audio; a bad site key must fail with `ERROR_CAPTCHA_UNSOLVABLE`.

### 3. hCaptcha

| Case | URL | Site key | What it proves |
|---|---|---|---|
| Official demo | https://accounts.hcaptcha.com/demo | `a5f74b19-9e45-40e0-b45d-47ff91b7a6c2` | real interactive challenge, e2e submit |
| Always-pass test key | https://accounts.hcaptcha.com/demo | `10000000-ffff-ffff-ffff-000000000001` | control case, checkbox only |
| nopecha demo | https://nopecha.com/demo/hcaptcha | parse from page | real third-party page, only if Cloudflare stops blocking headless |

E2E: put token into `h-captcha-response` and `g-recaptcha-response`, submit, assert success. Variations: record challenge type (image grid, multi-select, drag); repeat the interactive key 3 times.

### 4. Cloudflare Turnstile

| Case | URL | Site key | What it proves |
|---|---|---|---|
| Workers demo, pass key | https://demo.turnstile.workers.dev | `1x00000000000000000000AA` | control, always passes |
| Workers demo, interactive | https://demo.turnstile.workers.dev/explicit.html or 2captcha page | `3x00000000000000000000FF` | forced interactive challenge |
| Workers demo, block key | https://demo.turnstile.workers.dev | `2x00000000000000000000AB` | negative case, must end as engine error |
| 2captcha turnstile | https://2captcha.com/demo/cloudflare-turnstile | `3x00000000000000000000FF` | real demo with Check button |
| Alias | 2captcha turnstile | same | `TurnstileTaskProxylessM1` |

E2E: wait for `cf-turnstile-response`, click Sign in / Check, assert the pass text; for the block key assert failure. Repeat interactive 3 times.

### 5. Image OCR and annotation

No widget page; the input is an image, so ground truth comes from generated images plus images fetched from real pages.

| Case | Source | What it proves |
|---|---|---|
| Plain OCR | generated ABCD image | regression, exact or click-label answer |
| Hard OCR | generated alphanumeric, rotated, noisy, colored background, low resolution | accuracy on variations |
| Real OCR page | https://2captcha.com/demo/normal (capture the captcha image and the expected field) | solve image, type answer into `simpleCaptcha`, click Check, assert success |
| Click annotation | https://2captcha.com/demo/clickcaptcha screenshot | JSON has `captcha_type: click` and clicks inside 0..1440 x 0..900; then click returned points on the page and submit |
| Slide annotation | generated slider image with known gap and slider positions | `drag_distance` within tolerance of ground truth |
| Drag match | synthetic pairs image and the hCaptcha drag demo used earlier | pairs map from object to matching shadow |
| Aliases | generated ABCD | `ImageToTextTaskMuggle` and `ImageToTextTaskM1` |

### 6. Image classification

| Type | Input | What it proves |
|---|---|---|
| `HCaptchaClassification` | synthetic single image with known answer plus one true and one false case | `answer` boolean correctness |
| `HCaptchaClassification` | synthetic 3x3 grid with target in known cells | `answer` index list |
| `ReCaptchaV2Classification` | synthetic 3x3 and 4x4 grids with known cells | `objects` exact |
| `FunCaptchaClassification` | synthetic 2x3 grid with one known correct cell | `objects` exact |
| `AwsClassification` | synthetic 4-image strip with one matching index | `objects` exact |
| Real grid pages | reCAPTCHA v2 challenge from https://www.google.com/recaptcha/api2/demo and hCaptcha grid from https://accounts.hcaptcha.com/demo | screenshot grid, ask the page question, click returned cells on the page, submit, assert success |
| Real FunCaptcha / AWS | https://nopecha.com/demo/funcaptcha and https://nopecha.com/demo/aws if Cloudflare allows; otherwise screenshot from a public demo found at run time | shape and e2e click when reachable |

E2E for real grids: the driver clicks the indices returned by the classification task on the live challenge (iframe frame) and presses verify; success text must appear.

## Cross-cutting cases

- API errors: invalid `clientKey` (`ERROR_KEY_DOES_NOT_EXIST`), unknown type (`ERROR_TASK_NOT_SUPPORTED`), `proxy` field present (`ERROR_TASK_NOT_SUPPORTED`), missing `websiteURL` or `websiteKey` or `body` (`ERROR_TASK_PROPERTY_EMPTY`), bad base64 image (`ERROR_CAPTCHA_UNSOLVABLE`), unknown `taskId`, `getBalance`.
- Queue and concurrency: start 2 browser tasks at once (v3 + Turnstile), both must reach ready; a 3rd task must wait and finish; fill 2 in flight plus 10 waiting and the next one must return `ERROR_TOO_MANY_TASKS`.
- Repeatability: every browser category runs 3 times per real page and the report shows success rate and time spread.
- Model sensitivity: repeat one hard reCAPTCHA v2 page and one hCaptcha page with an alternate model through `RECAPTCHA_MODEL` / `HCAPTCHA_MODEL` and compare success and time.
- Log check: every accepted task appears once in `logs/tasks.jsonl`.
- Health check: `GET /health` lists 19 types and models match the compose defaults.

## Execution order

1. Build harness, page drivers and report writer, validate one page per family (v3 official, v2 Google demo, hCaptcha official, Turnstile workers, OCR real, classification synthetic).
2. Run the full matrix per category, saving the report.
3. Run cross-cutting cases last, because they change compose env for model sensitivity.

Estimated wall time for the full run: 30 to 45 minutes, dominated by reCAPTCHA v2 tasks (86 to 183 s each) and by 3x repetitions. Cost is OpenRouter usage per vision call; v2 with Sonnet is the largest part.

## Results of the first full run

Run on 2026-12-22, wall time 30 min 10 s: 39 tests, 34 passed, 5 failed. 21 cases verified end to end on the page. Raw rows are in `logs/live-hard-report.jsonl`.

Passed highlights:

- reCAPTCHA v3: official score demo and all 5 alias types verified by the verify endpoint (score 0.9), 2captcha enterprise page, antcpt token.
- reCAPTCHA v2: Google demo widget 3 of 3, appspot checkbox, `NoCaptchaTaskProxyless` alias 3 of 3, 2captcha enterprise page.
- hCaptcha: official interactive page and test key page, both end to end.
- Turnstile: workers demo pass key end to end.
- OCR: synthetic ABCD and hard text, real 2captcha normal captcha solved and accepted by the page.
- Classification: all 7 synthetic cases exact; click annotation shape and bounds.
- Error cases and two concurrent browser tasks.

Follow-up after the matrix:

- Added `test_real_recaptcha_v2_grid_e2e` (classification API drives the live appspot reCAPTCHA v2 challenge). First run failed after 8 rounds: the classification endpoint answered each grid (only one returned no JSON), but the page never issued a token. Left as a failing test to track the gap.
- Real click annotation e2e on 2captcha clickcaptcha still needs a clicking driver; only the shape and bounds check exists.

Failed cases:

- `RecaptchaV3TaskProxyless@2captcha`: flaky, the 2captcha page navigates during `grecaptcha.execute`; it passed in an earlier run with the same code.
- `RecaptchaV2TaskProxyless@2captcha` and `@2captcha-invisible`: engine returned `ERROR_CAPTCHA_UNSOLVABLE` after 3 attempts; the same 2captcha v2 page passed in another run, so treat as flaky or heavy challenge.
- `TurnstileTaskProxyless@2captcha-3x` and `TurnstileTaskProxylessM1@2captcha-3x`: engine never obtained a token on the forced interactive 3x key (timeout after 3 attempts).

Fixes made while testing:

- `engine/patches/classification.py`: parse the JSON object even when the model adds prose before it; sonnet 5.5 returned `The image is...` before the JSON and every grid failed.
- `engine/patches/hcaptcha.py`: screenshot `.challenge-view` instead of `canvas`; new hCaptcha challenges render a grid of divs, not a canvas.
- `engine/Dockerfile`: change `wait_until` from `networkidle` to `domcontentloaded` in reCAPTCHA v3 and Turnstile; 2captcha pages never reach network idle.

## Open risks

- nopecha pages show a Cloudflare interstitial to headless Chromium; they may need a headed browser or stealth flags, otherwise mark as skipped with reason.
- Success text and selectors are unknown until the first live submission; the first implementation run records them per page.
- 2captcha demo pages can add a quota or change keys; parse keys from the page and fail with a clear message when missing.
- reCAPTCHA v2 enterprise flow can differ from standard; verify the first enterprise run carefully.
- Real tokens are single use; each e2e case must create a fresh task.
