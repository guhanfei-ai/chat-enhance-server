FROM python:3.11-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY main.py reset_key.py .env.example setting.example.json ./
RUN mkdir -p /app/data /app/logs

ENV HOST=0.0.0.0
ENV PORT=9090
ENV DATA_DIR=/app/data
ENV LOGS_DIR=/app/logs
ENV SETTINGS_FILE=/app/data/setting.json

EXPOSE 9090

CMD ["python", "main.py"]
