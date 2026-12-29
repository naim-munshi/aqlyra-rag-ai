# syntax=docker/dockerfile:1.7
# Keep builder and runtime on the same glibc and CPython ABI.
FROM cgr.dev/chainguard/wolfi-base@sha256:046a67617955321254c25dcffa15f1e0d237249e244286edebf0e3a4ea526a22 AS base
RUN apk upgrade --no-cache && apk add --no-cache python-3.13 ca-certificates-bundle \
    libstdc++ libgomp libjpeg-turbo zlib freetype libpng tiff giflib libwebp openjpeg
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ENV PIP_DISABLE_PIP_VERSION_CHECK=1
ENV VIRTUAL_ENV=/opt/venv
ENV PATH="/opt/venv/bin:$PATH"

FROM base AS builder
RUN apk add --no-cache build-base cmake pkgconf python-3.13-dev py3-pip-wheel \
    libjpeg-turbo-dev zlib-dev freetype-dev libpng-dev tiff-dev giflib-dev \
    libwebp-dev openjpeg-dev openjpeg-static openjpeg-tools
RUN python3.13 -m venv "$VIRTUAL_ENV"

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

# Build the native OCR tools without network document loading. The app
# supplies local files. Keep TIFF, PDF rasterization and OpenMP support.
WORKDIR /build/ocr
# Includes the upstream l_byteaInitFromStream bounds check (CVE-2026-137063).
ADD https://github.com/DanBloomberg/leptonica.git#c5ecad20354c07fc1c7e6f7b33a211217051da5c leptonica/
ADD --checksum=sha256:0344a7f4dee60cb59aa3898537db71e704657e7ed5d1ab3d4abf21f15c8a6cdd https://github.com/tesseract-ocr/tesseract/archive/refs/tags/5.5.6.tar.gz tess.tar.gz
ENV PKG_CONFIG_PATH=/opt/ocr/lib/pkgconfig
RUN grep -Fq 'if (nbytes > MaxArraySize)' leptonica/src/bytearray.c \
    && cmake -S leptonica -B lept-out -DCMAKE_BUILD_TYPE=Release \
        -DCMAKE_INSTALL_PREFIX=/opt/ocr -DCMAKE_INSTALL_LIBDIR=lib \
        -DBUILD_SHARED_LIBS=ON -DSTRICT_CONF=ON -DBUILD_PROG=OFF \
    && cmake --build lept-out --parallel 2 && cmake --install lept-out --strip \
    && tar -xzf tess.tar.gz \
    && cmake -S tesseract-5.5.6 -DCMAKE_PREFIX_PATH=/opt/ocr -B out -DCMAKE_BUILD_TYPE=Release \
        -DCMAKE_INSTALL_PREFIX=/opt/ocr -DCMAKE_INSTALL_LIBDIR=lib \
        -DCMAKE_INSTALL_RPATH=/opt/ocr/lib -DBUILD_SHARED_LIBS=ON \
        -DBUILD_TRAINING_TOOLS=OFF -DDISABLE_CURL=ON -DDISABLE_ARCHIVE=ON \
        -DENABLE_NATIVE=OFF -DOPENMP_BUILD=ON -DENABLE_UNITY_BUILD=ON \
    && cmake --build out --parallel 2 && cmake --install out --strip \
    && cp leptonica/leptonica-license.txt /opt/ocr/ \
    && cp tesseract-5.5.6/LICENSE /opt/ocr/tesseract-license.txt
ADD --checksum=sha256:7d4322bd2a7749724879683fc3912cb542f19906c83bcc1a52132556427170b2 https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/4.1.0/eng.traineddata /opt/ocr/share/tessdata/eng.traineddata
ADD --checksum=sha256:1f5de9236d2e85f5fdf4b3c500f2d4926f8d9449f28f5394472d9e8d83b91b4d https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/4.1.0/jpn.traineddata /opt/ocr/share/tessdata/jpn.traineddata
ADD --checksum=sha256:31163084c279aaebd376216f0c3d5c17ad4b5fee8db49dae79c20000b5de5964 https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/4.1.0/ben.traineddata /opt/ocr/share/tessdata/ben.traineddata
ADD --checksum=sha256:9cf5d576fcc47564f11265841e5ca839001e7e6f38ff7f7aacf46d15a96b00ff https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/4.1.0/osd.traineddata /opt/ocr/share/tessdata/osd.traineddata
RUN chmod 644 /opt/ocr/share/tessdata/*.traineddata && /opt/ocr/bin/tesseract --version

FROM base AS runtime
RUN apk add --no-cache poppler-utils ttf-dejavu \
    && mkdir -p /usr/share/fonts/truetype \
    && ln -s /usr/share/fonts/ttf-dejavu /usr/share/fonts/truetype/dejavu \
    && test -r /usr/share/fonts/truetype/dejavu/DejaVuSans.ttf
ARG UID=10001
RUN adduser -D -h /home/appuser -s /sbin/nologin -u "${UID}" appuser
COPY --from=builder /opt/ocr /opt/ocr
ENV PATH="/opt/ocr/bin:$PATH"
ENV TESSDATA_PREFIX=/opt/ocr/share/tessdata
WORKDIR /app

COPY --from=builder /opt/venv /opt/venv

COPY alembic.ini ./alembic.ini
COPY alembic ./alembic
COPY app ./app
COPY docker-entrypoint.sh ./docker-entrypoint.sh

RUN chmod +x ./docker-entrypoint.sh \
    && mkdir -p /app/uploads \
    && chown appuser:appuser /app/uploads

USER appuser

RUN tesseract --version && pdftoppm -v && python -m pip check \
    && python -c "import sqlite3, ssl, pytesseract, sys; assert sys.version_info[:2] == (3, 13); assert {'eng', 'ben', 'jpn', 'osd'} <= set(pytesseract.get_languages())" \
    && python -c "from PIL import features; import sys; missing = [f for f in ('jpg', 'zlib', 'freetype2') if not features.check(f)]; sys.exit('Missing Pillow features: ' + str(missing)) if missing else None"

EXPOSE 8000

HEALTHCHECK \
    --interval=30s \
    --timeout=5s \
    --start-period=30s \
    --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health', timeout=3)"

ENTRYPOINT ["./docker-entrypoint.sh"]

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]

