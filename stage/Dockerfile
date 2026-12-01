FROM python:3.12-slim
WORKDIR /app
COPY stage/requirements.txt /app/stage/requirements.txt
RUN pip install --no-cache-dir -r /app/stage/requirements.txt
COPY stage /app/stage
COPY shop/__init__.py shop/failure.py shop/logging_setup.py /app/shop/
ENV PYTHONUNBUFFERED=1
EXPOSE 8000
# Caddy terminates TLS. Trust its forwarded headers so cookies are marked Secure over HTTPS.
CMD ["uvicorn", "stage.app:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log", \
     "--proxy-headers", "--forwarded-allow-ips", "*"]
