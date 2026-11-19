FROM python:3.12-slim
WORKDIR /app
COPY shop/requirements.txt /app/shop/requirements.txt
RUN pip install --no-cache-dir -r /app/shop/requirements.txt
COPY shop /app/shop
ENV PYTHONUNBUFFERED=1
EXPOSE 8080
# Agent first: newrelic-admin starts the agent before gunicorn imports the app.
CMD ["newrelic-admin", "run-program", "gunicorn", "--bind", "0.0.0.0:8080", \
     "--workers", "1", "--threads", "16", "--timeout", "30", "--access-logfile", "-", "shop.app:app"]
