# ---- build the React frontend
FROM node:22-slim AS web
WORKDIR /web
COPY frontend/package.json ./
RUN npm install
COPY frontend/ ./
RUN npm run build

# ---- Python API + Tesseract, serving the built UI
FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends \
      tesseract-ocr tesseract-ocr-eng poppler-utils libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app/backend
COPY backend/requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
# Optional OCR engines, e.g.  docker build --build-arg OCR_EXTRAS="rapidocr-onnxruntime" .
ARG OCR_EXTRAS=""
RUN if [ -n "$OCR_EXTRAS" ]; then pip install --no-cache-dir $OCR_EXTRAS; fi
COPY backend/ ./
COPY --from=web /web/dist /app/frontend/dist
ENV DATA_DIR=/data
VOLUME /data
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
