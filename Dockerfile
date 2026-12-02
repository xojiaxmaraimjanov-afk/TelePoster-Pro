FROM python:3.11-slim

# Tizim paketlari, shriftlar va FFmpeg o'rnatish
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    fontconfig \
    fonts-dejavu-core \
    curl \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Talab qilinadigan kutubxonalar
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Loyiha kodlarini nusxalash
COPY . .

# Muhit o'zgaruvchilari
ENV PYTHONUNBUFFERED=1
ENV TZ=Asia/Tashkent

CMD ["python", "main.py"]
