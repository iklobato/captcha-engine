FROM python:3.11-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py __init__.py slots.py /app/gateway/
RUN mkdir -p /app/logs
EXPOSE 8000
CMD ["uvicorn", "gateway.app:CreateApp", "--factory", "--host", "0.0.0.0", "--port", "8000"]
