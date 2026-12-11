FROM python:3.10-slim

WORKDIR /app

# Install system dependencies needed for some ML libraries
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    libgomp1 \
    && rm -rf /var/lib/apt/lists/*

# Copy requirements and install
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy source code
COPY src/ src/
COPY app/ app/
COPY models/ models/

# Persistent data (registry, uploads, trained models). Mount a volume at /data in production.
ENV DATA_DIR=/data
RUN mkdir -p /data && chmod 777 /data

# Expose FastAPI port
EXPOSE 8000

# Run Uvicorn server (with dynamic port for Render)
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
