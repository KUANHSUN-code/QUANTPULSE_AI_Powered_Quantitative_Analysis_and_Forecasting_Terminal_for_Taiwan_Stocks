FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# 雲端模式預設關閉覆寫專案預設釘選，改由每位使用者瀏覽器各自存檔
ENV HOST=0.0.0.0
ENV PORT=10000
ENV ALLOW_LOCAL_PIN_SYNC=false

EXPOSE 10000

CMD ["python", "run.py"]
