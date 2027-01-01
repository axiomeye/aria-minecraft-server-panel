FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# The list of worlds lives in aria-minecraft-server-iac, the repo that creates
# them. Baked in at build time, so each image is pinned to the worlds it was
# built against; rebuild the panel after adding a world.
ADD https://axiomeye.github.io/aria-minecraft-server-iac/worlds.json /app/worlds.json

ENV PYTHONUNBUFFERED=1

# One worker keeps the GitHub token cache shared; threads cover concurrent
# status polls, which are I/O-bound.
CMD exec gunicorn --bind ":${PORT:-8080}" --workers 1 --threads 8 --timeout 60 app:app
