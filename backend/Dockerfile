# syntax=docker/dockerfile:1.7
# Keep builder and runtime on the same glibc and CPython ABI.
FROM cgr.dev/chainguard/wolfi-base@sha256:046a67617955321254c25dcffa15f1e0d237249e244286edebf0e3a4ea526a22 AS wolfi

# Snapshot of SQLite trunk containing both upstream FTS5 fixes:
# 89c3edfb3a (CVE-2026-154740), bbbd431a20 (CVE-2026-154739).
# Keep FTS5 enabled and expose the actual prerelease and source ID.
FROM wolfi AS sqlite-build
RUN apk upgrade --no-cache && apk add --no-cache build-base readline-dev
ADD https://github.com/sqlite/sqlite.git#8b7c885564b6c6730953413a3c7d396954f69038 /src/
WORKDIR /src
RUN <<'BUILD'
set -eu
test "$(cat VERSION)" = "3.56.0"
test "$(cat manifest.uuid)" = "0a16447a37e01285527c0d8bf5de927af130ec84e5b153e7200510cb84fb429e"
export CFLAGS="-O2 -fPIC -fstack-protector-strong -D_FORTIFY_SOURCE=2 \
 -DSQLITE_ENABLE_FTS4 -DSQLITE_ENABLE_FTS3_PARENTHESIS -DSQLITE_ENABLE_FTS3 \
 -DSQLITE_ENABLE_FTS5 -DSQLITE_ENABLE_COLUMN_METADATA -DSQLITE_SECURE_DELETE \
 -DSQLITE_ENABLE_UNLOCK_NOTIFY -DSQLITE_ENABLE_RTREE -DSQLITE_ENABLE_GEOPOLY \
 -DSQLITE_USE_URI -DSQLITE_ENABLE_DBSTAT_VTAB -DSQLITE_MAX_VARIABLE_NUMBER=250000 \
 -DSQLITE_ENABLE_SESSION -DSQLITE_ENABLE_PREUPDATE_HOOK"
export LDFLAGS="-Wl,-z,relro,-z,now"
./configure --prefix=/usr --soname=legacy --disable-tcl --enable-threadsafe \
    --enable-readline --enable-load-extension --enable-fts3 --enable-fts5
make -j2
make DESTDIR=/stage install
mkdir -p /pkg/sqlite-libs/usr/lib /pkg/sqlite/usr/bin /pkg/sqlite-dev/usr/lib
mv /stage/usr/lib/libsqlite3.so* /pkg/sqlite-libs/usr/lib/
mv /stage/usr/bin/sqlite3 /pkg/sqlite/usr/bin/
mv /stage/usr/include /pkg/sqlite-dev/usr/
mv /stage/usr/lib/pkgconfig /pkg/sqlite-dev/usr/lib/
test -f /pkg/sqlite-libs/usr/lib/libsqlite3.so.0
BUILD

# Package the Wolfi binaries as signed APKv2 files. The short-lived signing
# key lives only in tmpfs. The final image trusts only the normal Wolfi keys.
FROM alpine:3.22@sha256:49340b346798875b5592e5d420241f2f9cfba5f47e62ebb1446a1b34734e898f AS sqlite-pack
RUN apk add --no-cache abuild openssl tar gzip
COPY --from=sqlite-build /pkg /pkg
RUN --mount=type=tmpfs,target=/sign <<'PACK'
set -eu
set -o pipefail
mkdir /packages
openssl genrsa -out /sign/build.rsa 3072
openssl rsa -in /sign/build.rsa -pubout -out /packages/build.rsa.pub
version=3.56.0_pre20261228-r0
for name in sqlite-libs sqlite sqlite-dev; do
    cd "/pkg/$name"
    echo "Packing $name"
    tar --format=posix --pax-option=exthdr.name=%d/PaxHeaders/%f,atime:=0,ctime:=0 \
        --owner=0 --group=0 --numeric-owner -cf /tmp/files.tar usr
    abuild-tar --hash --cut < /tmp/files.tar > /tmp/hashed.tar
    dd if=/dev/zero bs=512 count=2 >> /tmp/hashed.tar
    gzip -n -c /tmp/hashed.tar > /tmp/data.tar.gz
    {
        echo "pkgname = $name"
        echo "pkgver = $version"
        echo "arch = $(apk --print-arch)"
        echo "size = $(du -sk usr | awk '{print $1*1024}')"
        echo "pkgdesc = SQLite upstream development build for Aqlyra"
        echo "url = https://sqlite.org/"
        echo "license = blessing"
        echo "origin = sqlite"
        echo "commit = 8b7c885564b6c6730953413a3c7d396954f69038"
        echo "depend = so:libc.so.6"
        case "$name" in
            sqlite-libs) echo "provides = so:libsqlite3.so.0=0" ;;
            sqlite) echo "depend = sqlite-libs=$version"; echo "depend = readline" ;;
            sqlite-dev) echo "depend = sqlite=$version"; echo "provides = pc:sqlite3=3.56.0" ;;
        esac
        echo "datahash = $(sha256sum /tmp/data.tar.gz | cut -d' ' -f1)"
    } > .PKGINFO
    tar --format=ustar --owner=0 --group=0 --numeric-owner -cf /tmp/meta.tar .PKGINFO
    abuild-tar --cut < /tmp/meta.tar | gzip -n > control.tar.gz
    openssl dgst -sha256 -sign /sign/build.rsa -out .SIGN.RSA256.build.rsa.pub control.tar.gz
    tar --format=ustar --owner=0 --group=0 --numeric-owner -cf /tmp/signature.tar .SIGN.RSA256.build.rsa.pub
    abuild-tar --cut < /tmp/signature.tar | gzip -n > signature.tar.gz
    cat signature.tar.gz control.tar.gz /tmp/data.tar.gz > "/packages/$name-$version.apk"
done
PACK

FROM wolfi AS base
RUN --mount=from=sqlite-pack,source=/packages,target=/packages \
    apk upgrade --no-cache && cp /packages/build.rsa.pub /etc/apk/keys/ \
    && apk add --no-cache /packages/sqlite-libs-*.apk \
    && rm /etc/apk/keys/build.rsa.pub \
    && apk add --no-cache python-3.13 ca-certificates-bundle \
    libstdc++ libgomp libjpeg-turbo zlib freetype libpng tiff giflib libwebp openjpeg
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ENV PIP_DISABLE_PIP_VERSION_CHECK=1
ENV VIRTUAL_ENV=/opt/venv
ENV PATH="/opt/venv/bin:$PATH"

FROM base AS builder
RUN --mount=from=sqlite-pack,source=/packages,target=/packages \
    cp /packages/build.rsa.pub /etc/apk/keys/ \
    && apk add --no-cache /packages/sqlite-3*.apk /packages/sqlite-dev-*.apk \
    && rm /etc/apk/keys/build.rsa.pub \
    && apk add --no-cache build-base cmake pkgconf python-3.13-dev py3-pip-wheel \
    libjpeg-turbo-dev zlib-dev freetype-dev libpng-dev tiff-dev giflib-dev \
    libwebp-dev openjpeg-dev openjpeg-static openjpeg-tools
RUN sqlite3 --version | grep -F '0a16447a37e01285527c0d8bf5de927af130ec84e5b153e7200510cb84fb429e'
RUN python3.13 -m venv "$VIRTUAL_ENV"

WORKDIR /build

COPY requirements.txt ./requirements.txt

RUN python -m pip install \
        --no-cache-dir \
        pip==26.3.1 setuptools==84.2.1 wheel==0.48.0 packaging==26.2 \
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

# Check the library actually loaded by Python, not only the APK version.
RUN python - <<'PY'
import sqlite3
db = sqlite3.connect(":memory:")
source = db.execute("select sqlite_source_id()").fetchone()[0]
if not source.endswith("0a16447a37e01285527c0d8bf5de927af130ec84e5b153e7200510cb84fb429e"):
    raise RuntimeError(source)
db.execute("CREATE VIRTUAL TABLE docs USING fts5(body, prefix='2 3')")
db.executemany("INSERT INTO docs VALUES (?)", [("testing search",), ("tester",), ("other",)])
db.execute("INSERT INTO docs(docs) VALUES ('optimize')")
if db.execute("SELECT count(*) FROM docs WHERE docs MATCH 'tes*'").fetchone() != (2,):
    raise RuntimeError("FTS5 prefix search failed")
db.execute("INSERT INTO docs(docs) VALUES ('integrity-check')")
print("SQLite FTS5 verified", source)
PY

EXPOSE 8000

HEALTHCHECK \
    --interval=30s \
    --timeout=5s \
    --start-period=30s \
    --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health', timeout=3)"

ENTRYPOINT ["./docker-entrypoint.sh"]

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]

