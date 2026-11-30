# jbig2enc (JBIG2 compression for scanned monochrome pages in the PDF Optimizer) is built from
# source: Debian does not package the encoder.
FROM python:3.12-slim-bookworm AS jbig2

RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential autoconf automake libtool pkg-config git ca-certificates \
        libleptonica-dev zlib1g-dev \
    && git clone --depth 1 --branch 0.30 https://github.com/agl/jbig2enc /src/jbig2enc \
    && cd /src/jbig2enc && ./autogen.sh && ./configure --prefix=/opt/jbig2 && make -j"$(nproc)" && make install

FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    FOLIO_DATA_DIR=/data \
    FOLIO_JBIG2_BIN=/usr/local/bin/jbig2 \
    DEBIAN_FRONTEND=noninteractive

# LibreOffice (Office <-> PDF), Tesseract (OCR), Ghostscript/qpdf (ocrmypdf, colour conversion,
# overprint simulation), Leptonica (jbig2enc's runtime), fonts, and WeasyPrint's native deps (HTML -> PDF).
RUN apt-get update && apt-get install -y --no-install-recommends \
        libreoffice-writer libreoffice-calc libreoffice-impress \
        tesseract-ocr tesseract-ocr-eng tesseract-ocr-ara tesseract-ocr-deu \
        tesseract-ocr-fra tesseract-ocr-spa tesseract-ocr-ita tesseract-ocr-por \
        tesseract-ocr-rus tesseract-ocr-chi-sim tesseract-ocr-jpn \
        ghostscript qpdf unpaper pngquant liblept5 \
        libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 libffi8 \
        fonts-dejavu fonts-liberation fonts-noto-core fonts-noto-cjk \
        libmagic1 \
    && rm -rf /var/lib/apt/lists/*

COPY --from=jbig2 /opt/jbig2/bin/jbig2 /usr/local/bin/jbig2
COPY --from=jbig2 /opt/jbig2/lib/ /usr/local/lib/
RUN ldconfig && jbig2 --version 2>&1 | head -n 1 || true

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

VOLUME ["/data"]
EXPOSE 8000
# Print a line before Python starts (so an early kill is still visible in the host's logs), report
# fatal crashes with a traceback (faulthandler), and listen on $PORT when the host sets one.
CMD ["sh", "-c", "echo \"AM PDF Editor API: starting on port ${PORT:-8000}\" && exec python -X faulthandler -m uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --log-level info"]
