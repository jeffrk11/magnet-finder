FROM python:3.11-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1
RUN pip install fastapi uvicorn httpx
COPY . .
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8888"]
