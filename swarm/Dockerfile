FROM python:3.12-slim
WORKDIR /app
COPY swarm/requirements.txt /app/swarm/requirements.txt
RUN pip install --no-cache-dir -r /app/swarm/requirements.txt
COPY swarm /app/swarm
ENV PYTHONUNBUFFERED=1
CMD ["python", "-m", "swarm.swarm"]
