FROM python:3.10-slim

WORKDIR /app

# Install system dependencies needed for some ML libraries
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    libgomp1 \
    libgl1 \
    libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

# Copy requirements and install
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy source code
COPY src/ src/
COPY app/ app/
COPY models/ models/

# Fail the build, not a customer's upload, if OCR cannot run here (missing system library or model file).
RUN python -c "import numpy as np; from rapidocr_onnxruntime import RapidOCR; RapidOCR()(np.full((64, 256, 3), 255, np.uint8))"

# Persistent data (registry, uploads, trained models). Mount a volume at /data in production.
ENV DATA_DIR=/data
RUN mkdir -p /data && chmod 777 /data

# Expose FastAPI port
EXPOSE 8000

# Run Uvicorn server (with dynamic port for Render)
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
