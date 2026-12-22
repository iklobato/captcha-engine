# Pinned to bookworm: trixie removed ttf-unifont, breaking playwright --with-deps
FROM python:3.11-slim-bookworm

ARG OMC_REPO=https://github.com/shenhao-stu/ohmycaptcha.git
ARG OMC_REF=0b543d5436700fa3455e634583e2642a8a64159f

RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
RUN git clone "$OMC_REPO" . && git checkout "$OMC_REF"
RUN pip install --no-cache-dir -r requirements.txt
RUN playwright install --with-deps chromium
COPY patches/ /app/src/services/
RUN sed -i 's/wait_until="networkidle"/wait_until="domcontentloaded"/' \
    /app/src/services/recaptcha_v3.py /app/src/services/turnstile.py

EXPOSE 8001
CMD ["python", "main.py"]
