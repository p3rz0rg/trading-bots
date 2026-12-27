# One image for every bot. docker-compose.yml starts each bot in its own
# container with its own command, so a crash in one never touches the others.
#
# Code lives in /app. Everything the bots write (state, journal, logs, heartbeats,
# reports) goes to /app/data, which docker-compose.yml maps to ./data on your
# machine, so rebuilding or updating the image never loses your history.
# Secrets come from .env at run time and are never copied into the image.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    TZ=UTC \
    HOME=/tmp \
    PYTHONPATH=/app

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY *.py ./
RUN mkdir -p /app/data && chmod 777 /app/data

# The bots write to the current folder, so run them from the data folder.
WORKDIR /app/data
CMD ["python", "/app/healthcheck.py", "--help"]
