FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY app.py billing.py index.html ./
ENV RADIO_HOST=0.0.0.0 PORT=10000 RADIO_DATA=/app/storage RADIO_HTTPS=1 PYTHONUNBUFFERED=1
EXPOSE 10000
CMD ["python", "app.py"]
