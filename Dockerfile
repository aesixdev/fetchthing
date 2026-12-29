FROM python:3.12-slim

# LibreOffice (no GUI) is optional: PowerPoint and Word files are drawn by the browser. Build with
# WITH_OFFICE=1 for exact previews of Excel and old .doc files too; it makes the image much larger.
# Carlito/Caladea/Liberation are free fonts with the same sizes as Calibri/Cambria/Arial/Times,
# so text lands where it does in Office. catdoc reads the text of old .doc files for search.
# Tesseract reads the text in scanned PDF pages (OCR). Add e.g. tesseract-ocr-deu for German.
# The rm at the end trims what file conversion never uses: clip art, help, manuals.
ARG WITH_OFFICE=0
RUN set -e; \
    office=""; \
    if [ "$WITH_OFFICE" = "1" ]; then \
        office="libreoffice-writer-nogui libreoffice-impress-nogui libreoffice-calc-nogui \
                fonts-crosextra-carlito fonts-crosextra-caladea fonts-liberation"; \
    fi; \
    apt-get update; \
    apt-get install -y --no-install-recommends $office fonts-dejavu-core catdoc tesseract-ocr tesseract-ocr-eng; \
    rm -rf /usr/lib/libreoffice/share/gallery /usr/lib/libreoffice/help \
           /usr/share/doc/* /usr/share/man/* /usr/share/info/* /var/lib/apt/lists/* /var/cache/apt/*

# pdf.js viewer: shows PDFs as-is, with search highlighting
ARG PDFJS_VERSION=4.10.38
RUN python -c "import io,urllib.request,zipfile; \
url='https://github.com/mozilla/pdf.js/releases/download/v${PDFJS_VERSION}/pdfjs-${PDFJS_VERSION}-dist.zip'; \
zipfile.ZipFile(io.BytesIO(urllib.request.urlopen(url).read())).extractall('/opt/pdfjs')" \
    && find /opt/pdfjs -name "*.map" -delete && rm -f /opt/pdfjs/web/compressed.tracemonkey-pldi-09.pdf

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .

ENV DOCS_DIR=/docs UPLOAD_DIR=/uploads INBOX_DIR=/inbox DB_PATH=/data/index.db PDFJS_DIR=/opt/pdfjs PORT=8080 REINDEX_MINUTES=60
VOLUME ["/data"]
EXPOSE 8080
CMD ["python", "app.py"]
