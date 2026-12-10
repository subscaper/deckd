FROM python:3.12-slim

# fonts for key labels, pactl for volume keys, curl/jq for shell-command keys
RUN apt-get update \
 && apt-get install -y --no-install-recommends fonts-dejavu-core pulseaudio-utils curl jq \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY deck.py render.py actions.py server.py ./
COPY static ./static
# Defaults baked in; docker-compose mounts your own copies over these.
COPY scripts ./scripts
COPY plugins ./plugins

ENV DECKD_HOST=0.0.0.0 DECKD_PORT=9320 PYTHONUNBUFFERED=1
EXPOSE 9320
HEALTHCHECK --interval=30s --timeout=3s \
  CMD python -c "import os,urllib.request as u,urllib.error as e;\
exec('try: u.urlopen(f\"http://127.0.0.1:{os.environ.get(\'DECKD_PORT\',9320)}/api/state\", timeout=2)\\nexcept e.HTTPError as x: assert x.code==401')"
CMD ["python", "server.py"]
