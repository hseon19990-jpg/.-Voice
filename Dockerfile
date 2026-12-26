FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 ENGINE_NAME=chatterbox ENGINE_DEVICE=cpu HF_HOME=/models/huggingface

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg libsndfile1 libgomp1 git build-essential && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir torch==2.6.0 torchaudio==2.6.0 --index-url https://download.pytorch.org/whl/cpu

RUN pip install --no-cache-dir "chatterbox-tts @ git+https://github.com/resemble-ai/chatterbox.git@master" "fastapi==0.115.12" "uvicorn==0.34.2" "python-multipart==0.0.20"

COPY worker.py .

CMD ["python", "worker.py"]
