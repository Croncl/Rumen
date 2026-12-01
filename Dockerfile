# ─── Estágio 1: builder ─────────────────────────────────────
# Rumen
FROM python:3.11-slim AS builder

WORKDIR /build

RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt requirements-formulas.txt ./
RUN pip install --upgrade pip \
    && pip install --prefix=/install -r requirements.txt

# Fórmulas → LaTeX (pix2tex + torch CPU, ~1 GB). Para uma imagem mais leve:
#   docker compose build --build-arg COM_FORMULAS=false
ARG COM_FORMULAS=true
RUN if [ "$COM_FORMULAS" = "true" ]; then \
        pip install --prefix=/install -r requirements-formulas.txt; \
    fi


# ─── Estágio 2: runtime ──────────────────────────────────────
FROM python:3.11-slim AS runtime

LABEL maintainer="rumen"
LABEL description="Rumen — ingestão de documentos para LLMs e RAG"

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    poppler-utils \
    tesseract-ocr \
    tesseract-ocr-por \
    tesseract-ocr-eng \
    libjpeg-dev \
    libpng-dev \
    && rm -rf /var/lib/apt/lists/*

COPY --from=builder /install /usr/local

# Baixa o vocabulário do tiktoken no build (em runtime o container pode estar
# sem internet). Se falhar, o Rumen usa a estimativa chars/4 como fallback.
ENV TIKTOKEN_CACHE_DIR=/opt/tiktoken
RUN python -c "import tiktoken; tiktoken.get_encoding('cl100k_base')" \
    || echo "AVISO: tiktoken indisponivel no build; usando fallback chars/4"

# Baixa os pesos do pix2tex no build (em runtime o container pode estar sem
# internet e o usuário appuser não escreve em site-packages).
RUN NO_ALBUMENTATIONS_UPDATE=1 python -W ignore -c "import importlib.util as u; \
u.find_spec('pix2tex') and __import__('pix2tex.cli', fromlist=['LatexOCR']).LatexOCR()"

# Copia o pacote app/ inteiro
COPY app/ ./app/

RUN useradd -m -u 1001 appuser && mkdir -p /data && chown -R appuser /app /data
USER appuser

ENV PYTHONUNBUFFERED=1 \
    NO_ALBUMENTATIONS_UPDATE=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    TESSDATA_PREFIX=/usr/share/tesseract-ocr/5/tessdata

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=10s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health')"

# Aponta para app/main.py → objeto `app`
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "2"]
