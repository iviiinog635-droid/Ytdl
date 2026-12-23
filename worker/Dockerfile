FROM denoland/deno:bin AS deno

FROM python:3.13-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
COPY --from=deno /deno /usr/local/bin/deno
RUN useradd --create-home app && mkdir /app && chown app /app
USER app
WORKDIR /app
RUN python -m venv /home/app/venv
ENV PATH=/home/app/venv/bin:$PATH PYTHONUNBUFFERED=1
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY worker.py entrypoint.sh ./
CMD ["sh", "entrypoint.sh"]
