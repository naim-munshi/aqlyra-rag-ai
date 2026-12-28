FROM python:3.13-slim AS builder

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ENV PIP_DISABLE_PIP_VERSION_CHECK=1
ENV VIRTUAL_ENV=/opt/venv
ENV PATH="/opt/venv/bin:$PATH"

# Pillow is the only source build. Avoid pulling in dpkg-dev, full Perl
# and the C++ toolchain via build-essential.
RUN apt-get update \
    && apt-get upgrade --yes --no-install-recommends \
    && apt-get install --yes --no-install-recommends \
        gcc \
        libc6-dev \
        libjpeg62-turbo-dev \
        zlib1g-dev \
        libfreetype6-dev \
    && rm -rf /var/lib/apt/lists/*

RUN python -m venv "$VIRTUAL_ENV"

WORKDIR /build

COPY requirements.txt ./requirements.txt

RUN python -m pip install \
        --no-cache-dir \
        --upgrade pip setuptools wheel \
    && python -m pip install \
        --no-cache-dir \
        -r requirements.txt \
    && python -m pip check \
    && python -c "import importlib.util as u, importlib.metadata as m, sys; sys.exit('Unpatched orjson must not be installed') if u.find_spec('orjson') is not None or any(d.metadata.get('Name', '').lower() == 'orjson' for d in m.distributions()) else None"


FROM python:3.13-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ENV PIP_DISABLE_PIP_VERSION_CHECK=1
ENV VIRTUAL_ENV=/opt/venv
ENV PATH="/opt/venv/bin:$PATH"

RUN apt-get update \
    && apt-get upgrade --yes --no-install-recommends \
    && apt-get install --yes --no-install-recommends \
        libgomp1 \
        libjpeg62-turbo \
        zlib1g \
        libfreetype6 \
        fonts-dejavu-core \
        tesseract-ocr \
        tesseract-ocr-eng \
        tesseract-ocr-jpn \
        tesseract-ocr-ben \
        poppler-utils \
    && rm -rf /var/lib/apt/lists/*

ARG UID=10001

RUN adduser \
    --disabled-password \
    --gecos "" \
    --home /home/appuser \
    --shell /usr/sbin/nologin \
    --uid "${UID}" \
    appuser

WORKDIR /app

COPY --from=builder /opt/venv /opt/venv

COPY alembic.ini ./alembic.ini
COPY alembic ./alembic
COPY app ./app
COPY docker-entrypoint.sh ./docker-entrypoint.sh

RUN chmod +x ./docker-entrypoint.sh \
    && mkdir -p /app/uploads \
    && chown -R appuser:appuser /app

USER appuser

RUN python -c "from PIL import features; import sys; missing = [f for f in ('jpg', 'zlib', 'freetype2') if not features.check(f)]; sys.exit('Missing Pillow features: ' + str(missing)) if missing else None"

EXPOSE 8000

HEALTHCHECK \
    --interval=30s \
    --timeout=5s \
    --start-period=30s \
    --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health', timeout=3)"

ENTRYPOINT ["./docker-entrypoint.sh"]

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
