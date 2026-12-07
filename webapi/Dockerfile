FROM python:3.13-slim

WORKDIR /src

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg libgomp1 \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .

RUN pip install --no-cache-dir -r requirements.txt

COPY . .

CMD ["sh", "-c", "exec fastapi run api/main.py --host 0.0.0.0 --port ${PORT:-8000}"]
