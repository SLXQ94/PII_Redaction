# PII Redactor — two-stage architecture, one Dockerfile, two build targets.
#
# The OCR stack (paddlex pins PyYAML==6.0.2) and the NLP stack (presidio
# requires pyyaml>=6.0.3) have incompatible dependency worlds. They are
# isolated in separate images along the pipeline's natural boundary:
#
#   pii-redactor:ocr   -> ingest      (PDF/image -> DocumentIR JSON)
#   pii-redactor:nlp   -> analyze/apply/verify (IR -> mapping -> outputs)
#
# Build:  docker build --target ocr -t pii-redactor:ocr .
#         docker build --target nlp -t pii-redactor:nlp .

# ── shared base: native libs for OpenCV/Paddle/PyMuPDF ──────────────────
FROM python:3.10-slim AS base
RUN apt-get update && apt-get install -y --no-install-recommends \
        libgl1 libglib2.0-0 libgomp1 ca-certificates \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
ENV PYTHONUNBUFFERED=1

# ── OCR stage ────────────────────────────────────────────────────────────
FROM base AS ocr
# Paddle engine MUST come from PaddlePaddle's CPU wheel index (plain-PyPI
# wheels are frequently stale/mismatched — researched gotcha #1).
# Retries: the index CDN (bcebos.com) is occasionally flaky.
RUN python -m pip install --no-cache-dir --retries 10 --timeout 120 \
        paddlepaddle==3.0.0 \
        -i https://www.paddlepaddle.org.cn/packages/stable/cpu/
COPY requirements-ocr.txt /tmp/
RUN python -m pip install --no-cache-dir -r /tmp/requirements-ocr.txt
# Model weights download on first run into /root/.paddlex — mount a volume:
#   -v paddlex-cache:/root/.paddlex
CMD ["python", "-m", "pii_redactor", "--help"]

# ── NLP/redaction stage ──────────────────────────────────────────────────
FROM base AS nlp
COPY requirements-nlp.txt /tmp/
RUN python -m pip install --no-cache-dir -r /tmp/requirements-nlp.txt
# spaCy model for tokens/lemmas (GLiNER does the heavy NER; spaCy unions in)
RUN python -m spacy download en_core_web_sm
# GLiNER weights download on first run into HF cache — mount a volume:
#   -v hf-cache:/root/.cache/huggingface
ENV HF_HOME=/root/.cache/huggingface
CMD ["python", "-m", "pii_redactor", "--help"]
