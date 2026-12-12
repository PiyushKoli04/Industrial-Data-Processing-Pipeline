FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    DATA_DIR=/var/data \
    LITEPARSE_MODEL_DIR=/opt/liteparse-models \
    ORT_INTRA_OP_NUM_THREADS=1 \
    OCR_BACKEND=auto

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        tesseract-ocr \
        tesseract-ocr-eng \
        libglib2.0-0 \
        libgomp1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt ./
RUN pip install --upgrade pip && pip install -r requirements.txt

# Bake in OCRia-nano, the Hugging Face handwriting/table OCR model, so it works
# on Render. Weights are pinned and SHA-256 verified by liteparse. The model is
# installed read-only outside the app and shared by the non-root runtime user.
RUN python -c "from liteparse import models; models.pull('ocria-nano')" \
    && python -c "from liteparse import models; assert any(m.name == 'ocria-nano' and m.complete for m in models.list()), 'ocria-nano install failed'" \
    && chmod -R a+rX /opt/liteparse-models

# Runtime threading limits for Render's 0.1 CPU. Keep these after the model
# download so changing them does not invalidate the expensive cached layers.
ENV OMP_THREAD_LIMIT=1 \
    OMP_NUM_THREADS=1 \
    OPENBLAS_NUM_THREADS=1

COPY . .

RUN useradd --create-home --uid 10001 appuser \
    && mkdir -p /var/data \
    && chown -R appuser:appuser /app /var/data

USER appuser

EXPOSE 5000

CMD ["python", "serve.py"]
