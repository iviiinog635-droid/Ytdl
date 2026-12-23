import logging
import os
import re
import shutil
import signal
import socket
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

import boto3
import requests
import yt_dlp
from botocore.config import Config

log = logging.getLogger("ytdl")

VIDEO_URL = "https://www.youtube.com/watch?v={}"
ACTIVE = "in.(downloading,processing,uploading)"
AUDIO_FORMATS = {"mp3", "m4a"}
CONTENT_TYPES = {".mp4": "video/mp4", ".m4a": "audio/mp4", ".mp3": "audio/mpeg"}
ERROR_HINTS = [
    ("not a bot", "YouTube pidió verificar que no eres un bot y rechazó la descarga desde esta red."),
    ("private video", "El video es privado."),
    ("confirm your age", "El video tiene restricción de edad y requiere iniciar sesión."),
    ("members-only", "El video es solo para miembros del canal."),
    ("not available in your country", "El video no está disponible en el país del worker."),
    ("drm", "El video está protegido con DRM."),
    ("http error 429", "YouTube limitó las solicitudes desde esta red. Espera antes de reintentar."),
    ("http error 403", "YouTube rechazó la descarga (403). Reinicia el worker para actualizar yt-dlp."),
    ("unavailable", "El video no está disponible."),
]


class JobError(Exception):
    pass


class JobStopped(Exception):
    pass


def required(name):
    value = os.environ.get(name, "").strip()
    if not value:
        sys.exit(f"Falta la variable de entorno {name}")
    return value


def now():
    return datetime.now(timezone.utc)


def friendly_error(message):
    clean = re.sub(r"\x1b\[[0-9;]*m", "", str(message)).strip()
    lowered = clean.lower().replace("’", "'")
    for needle, hint in ERROR_HINTS:
        if needle in lowered:
            return hint
    clean = re.sub(r"^ERROR:\s*", "", clean)
    return clean[:400] or "Error desconocido."


def content_disposition(title, suffix):
    base = re.sub(r'[\x00-\x1f\x7f\\/:*?"<>|]+', " ", title or "video")
    base = re.sub(r"\s+", " ", base).strip(" .")[:120] or "video"
    ascii_name = base.encode("ascii", "ignore").decode().strip() or "video"
    return f"attachment; filename=\"{ascii_name}{suffix}\"; filename*=UTF-8''{quote(base + suffix, safe='')}"


def ydl_options(fmt, directory, hook, post_hook):
    options = {
        "outtmpl": str(Path(directory) / "media.%(ext)s"),
        "noplaylist": True,
        "quiet": True,
        "no_warnings": False,
        "noprogress": True,
        "retries": 5,
        "fragment_retries": 5,
        "socket_timeout": 30,
        "progress_hooks": [hook],
        "postprocessor_hooks": [post_hook],
    }
    if fmt in AUDIO_FORMATS:
        options["format"] = "ba[ext=m4a]/ba/b" if fmt == "m4a" else "ba/b"
        options["postprocessors"] = [
            {"key": "FFmpegExtractAudio", "preferredcodec": fmt, "preferredquality": "192"}
        ]
    else:
        height = fmt.split("_")[1]
        options["format"] = "bv*+ba/b"
        options["format_sort"] = [f"res:{height}", "vcodec:h264", "aext:m4a"]
        options["merge_output_format"] = "mp4"
        options["postprocessors"] = [{"key": "FFmpegVideoRemuxer", "preferedformat": "mp4"}]
    return options


class Database:
    def __init__(self, url, key):
        self.base = url.rstrip("/") + "/rest/v1"
        self.headers = {"apikey": key}
        if key.startswith("eyJ"):
            self.headers["Authorization"] = f"Bearer {key}"

    def call(self, method, path, **kwargs):
        headers = {**self.headers, **kwargs.pop("headers", {})}
        response = requests.request(method, self.base + path, headers=headers, timeout=20, **kwargs)
        if not response.ok:
            raise requests.HTTPError(f"Supabase {response.status_code}: {response.text[:300]}", response=response)
        return response.json() if response.content else None

    def claim(self, worker_id):
        rows = self.call("POST", "/rpc/ytdl_claim_job", json={"p_worker": worker_id})
        return rows[0] if rows else None

    def update(self, job, values):
        rows = self.call(
            "PATCH",
            "/ytdl_jobs",
            params={
                "id": f"eq.{job['id']}",
                "worker_id": f"eq.{job['worker_id']}",
                "attempts": f"eq.{job['attempts']}",
                "status": ACTIVE,
            },
            json={"heartbeat_at": now().isoformat(), **values},
            headers={"Prefer": "return=representation"},
        )
        return rows[0] if rows else None

    def update_with_retry(self, job, values, tries=5):
        for attempt in range(tries):
            try:
                return self.update(job, values)
            except requests.RequestException as exc:
                log.warning("No se pudo guardar el estado: %s", exc)
                if attempt == tries - 1:
                    raise
                time.sleep(2**attempt)

    def announce(self, worker_id):
        self.call(
            "POST",
            "/ytdl_workers",
            json={
                "id": worker_id,
                "last_seen": now().isoformat(),
                "ytdlp_version": yt_dlp.version.__version__,
            },
            headers={"Prefer": "resolution=merge-duplicates"},
        )

    def stored_bytes(self):
        total, offset = 0, 0
        while True:
            rows = self.call(
                "GET",
                "/ytdl_jobs",
                params={
                    "select": "size_bytes",
                    "status": "eq.done",
                    "order": "id",
                    "limit": 500,
                    "offset": offset,
                },
            )
            total += sum(row["size_bytes"] or 0 for row in rows)
            if not rows:
                return total
            offset += len(rows)

    def expired(self):
        return self.call(
            "GET",
            "/ytdl_jobs",
            params={
                "select": "id,object_key",
                "status": "eq.done",
                "expires_at": f"lt.{now().isoformat()}",
                "limit": 100,
            },
        )

    def mark_expired(self, job_id):
        self.call(
            "PATCH",
            "/ytdl_jobs",
            params={"id": f"eq.{job_id}", "status": "eq.done"},
            json={"status": "expired", "download_url": None, "object_key": None},
        )


class Worker:
    def __init__(self):
        self.db = Database(required("SUPABASE_URL"), required("SUPABASE_SECRET_KEY"))
        self.bucket = required("R2_BUCKET")
        endpoint = os.environ.get("R2_ENDPOINT") or f"https://{required('R2_ACCOUNT_ID')}.r2.cloudflarestorage.com"
        self.s3 = boto3.client(
            "s3",
            endpoint_url=endpoint,
            aws_access_key_id=required("R2_ACCESS_KEY_ID"),
            aws_secret_access_key=required("R2_SECRET_ACCESS_KEY"),
            region_name="auto",
            config=Config(
                signature_version="s3v4",
                request_checksum_calculation="when_required",
                response_checksum_validation="when_required",
            ),
        )
        self.worker_id = os.environ.get("WORKER_ID") or socket.gethostname()
        self.max_seconds = int(os.environ.get("MAX_DURATION_MIN", "180")) * 60
        self.max_bytes = int(os.environ.get("MAX_FILE_MB", "2000")) * 1024**2
        self.budget_bytes = int(os.environ.get("R2_BUDGET_MB", "9000")) * 1024**2
        self.link_seconds = min(int(os.environ.get("LINK_HOURS", "24")), 168) * 3600
        self.poll_seconds = float(os.environ.get("POLL_SECONDS", "4"))
        self.beat_seconds = float(os.environ.get("BEAT_SECONDS", "2"))
        self.stopping = threading.Event()

    def announce_loop(self):
        while not self.stopping.is_set():
            try:
                self.db.announce(self.worker_id)
            except requests.RequestException as exc:
                log.warning("Sin conexión con Supabase: %s", exc)
            self.stopping.wait(30)

    def cleanup(self):
        for row in self.db.expired():
            if row["object_key"]:
                self.s3.delete_object(Bucket=self.bucket, Key=row["object_key"])
            self.db.mark_expired(row["id"])
            log.info("Expirado %s", row["id"])

    def run(self):
        threading.Thread(target=self.announce_loop, daemon=True).start()
        log.info("Worker %s listo, yt-dlp %s", self.worker_id, yt_dlp.version.__version__)
        next_cleanup = 0
        while not self.stopping.is_set():
            job = None
            try:
                if time.monotonic() >= next_cleanup:
                    next_cleanup = time.monotonic() + 300
                    self.cleanup()
                job = self.db.claim(self.worker_id)
            except Exception as exc:
                log.warning("Fallo al consultar la cola: %s", exc)
            if job:
                self.handle(job)
            else:
                self.stopping.wait(self.poll_seconds)

    def handle(self, job):
        log.info("Trabajo %s: %s %s", job["id"], job["video_id"], job["format"])
        directory = tempfile.mkdtemp(prefix="ytdl-")
        try:
            final = self.process(job, directory)
        except JobStopped as stop:
            log.info("Trabajo %s detenido: %s", job["id"], stop)
            final = {"canceled": {"status": "canceled"}, "shutdown": {"status": "queued", "progress": 0}}.get(str(stop))
        except Exception as exc:
            log.error("Trabajo %s falló: %s", job["id"], exc)
            final = {"status": "error", "error": friendly_error(exc)}
        finally:
            shutil.rmtree(directory, ignore_errors=True)
        if not final:
            return
        try:
            saved = self.db.update_with_retry(job, final)
        except requests.RequestException:
            saved = None
        if final["status"] == "done" and not saved:
            self.s3.delete_object(Bucket=self.bucket, Key=final["object_key"])
            log.error("Trabajo %s: no se guardó el resultado, archivo borrado de R2", job["id"])
        else:
            log.info("Trabajo %s: %s", job["id"], final["status"])

    def process(self, job, directory):
        state = {"status": "downloading", "progress": 0}
        stop = {"reason": None}
        finished = threading.Event()

        def check():
            if self.stopping.is_set():
                raise JobStopped("shutdown")
            if stop["reason"]:
                raise JobStopped(stop["reason"])

        def beat():
            while not finished.wait(self.beat_seconds):
                try:
                    row = self.db.update(job, dict(state))
                except requests.RequestException as exc:
                    log.warning("Latido fallido: %s", exc)
                    continue
                if row is None:
                    stop["reason"] = "lost"
                    return
                if row["cancel_requested"]:
                    stop["reason"] = "canceled"
                    return

        sizes = {}

        def on_progress(data):
            check()
            done = data.get("downloaded_bytes") or 0
            total = data.get("total_bytes") or data.get("total_bytes_estimate") or 0
            sizes[data.get("filename")] = done
            if sum(sizes.values()) > self.max_bytes:
                raise JobError(f"El archivo supera el límite de {self.max_bytes // 1024**2} MB.")
            if total:
                state["progress"] = max(0, min(99, int(done * 100 / total)))

        def on_postprocess(data):
            check()
            state["status"] = "processing"

        thread = threading.Thread(target=beat, daemon=True)
        thread.start()
        try:
            url = VIDEO_URL.format(job["video_id"])
            with yt_dlp.YoutubeDL(ydl_options(job["format"], directory, on_progress, on_postprocess)) as ydl:
                info = ydl.extract_info(url, download=False)
                if info.get("live_status") in ("is_live", "is_upcoming", "post_live"):
                    raise JobError("Las transmisiones en vivo no se pueden descargar.")
                duration = int(info.get("duration") or 0)
                if duration > self.max_seconds:
                    raise JobError(f"El video dura más de {self.max_seconds // 60} minutos.")
                state["title"] = (info.get("title") or job["video_id"])[:300]
                state["duration_seconds"] = duration or None
                check()
                ydl.process_ie_result(info, download=True)
            check()

            suffix = ".mp4" if job["format"].startswith("mp4") else "." + job["format"]
            path = Path(directory) / f"media{suffix}"
            if not path.exists():
                raise JobError("yt-dlp terminó sin generar el archivo esperado.")
            size = path.stat().st_size
            if size > self.max_bytes:
                raise JobError(f"El archivo supera el límite de {self.max_bytes // 1024**2} MB.")
            if self.db.stored_bytes() + size > self.budget_bytes:
                raise JobError("No hay espacio en R2. Espera a que expiren archivos anteriores.")

            state.update(status="uploading", progress=0)
            sent = {"bytes": 0}

            def on_upload(count):
                check()
                sent["bytes"] += count
                state["progress"] = min(99, int(sent["bytes"] * 100 / max(size, 1)))

            key = f"ytdl/{job['id']}-{job['attempts']}{suffix}"
            self.s3.upload_file(
                str(path), self.bucket, key,
                ExtraArgs={"ContentType": CONTENT_TYPES[suffix]}, Callback=on_upload,
            )
            download_url = self.s3.generate_presigned_url(
                "get_object",
                Params={
                    "Bucket": self.bucket,
                    "Key": key,
                    "ResponseContentDisposition": content_disposition(state["title"], suffix),
                },
                ExpiresIn=self.link_seconds,
            )
            return {
                "status": "done",
                "progress": 100,
                "title": state["title"],
                "duration_seconds": state["duration_seconds"],
                "size_bytes": size,
                "object_key": key,
                "download_url": download_url,
                "expires_at": (now() + timedelta(seconds=self.link_seconds)).isoformat(),
            }
        finally:
            finished.set()
            thread.join(timeout=25)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    worker = Worker()
    for name in (signal.SIGTERM, signal.SIGINT):
        signal.signal(name, lambda *_: worker.stopping.set())
    worker.run()


if __name__ == "__main__":
    main()
