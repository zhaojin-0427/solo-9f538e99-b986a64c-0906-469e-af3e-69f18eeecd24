FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    CUE_DB_PATH=/data/stage.db

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

RUN mkdir -p /data
VOLUME ["/data"]

EXPOSE 8000

# 容器内跑 uvicorn；--workers 固定 1 以配合单文件 SQLite 写入
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
