import os
import time
import uuid
import shutil
import threading
from pathlib import Path
from typing import Dict

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles

from sync_engine import render_from_zip

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("DATA_DIR", "/tmp/sync_jobs"))
DATA_DIR.mkdir(parents=True, exist_ok=True)
STATIC_DIR = BASE_DIR / "static"

app = FastAPI(title="Hindi SRT + MP3 Video Sync Studio")
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

JOBS: Dict[str, dict] = {}
JOBS_LOCK = threading.Lock()
JOB_TTL_SECONDS = 3600 * 3  # Auto-clean jobs older than 3 hours


def cleanup_old_jobs():
    now = time.time()
    stale = []
    with JOBS_LOCK:
        for jid, info in list(JOBS.items()):
            if now - info.get("created_at", now) > JOB_TTL_SECONDS:
                stale.append(jid)
        for jid in stale:
            jdir = DATA_DIR / jid
            if jdir.exists():
                shutil.rmtree(jdir, ignore_errors=True)
            JOBS.pop(jid, None)


def save_upload(upload: UploadFile, dest: Path):
    dest.parent.mkdir(parents=True, exist_ok=True)
    with dest.open("wb") as f:
        shutil.copyfileobj(upload.file, f)


def run_job_worker(
    job_id: str,
    video_path: str,
    srt_path: str,
    zip_path: str,
    output_path: str,
    work_dir: str,
    max_slow: float,
    max_fast: float,
    keep_gaps: bool,
    orig_volume: float,
):
    def on_progress(pct: int, msg: str):
        with JOBS_LOCK:
            if job_id in JOBS:
                JOBS[job_id]["progress"] = pct
                JOBS[job_id]["message"] = msg

    try:
        out_file, report = render_from_zip(
            video_path=video_path,
            srt_path=srt_path,
            zip_path=zip_path,
            output_path=output_path,
            work_dir=work_dir,
            max_slow_factor=max_slow,
            max_fast_factor=max_fast,
            keep_gaps=keep_gaps,
            orig_audio_volume=orig_volume,
            on_progress=on_progress,
        )
        size_mb = round(Path(out_file).stat().st_size / (1024 * 1024), 2)
        with JOBS_LOCK:
            JOBS[job_id].update({
                "status": "done",
                "progress": 100,
                "message": f"Video ready ({size_mb} MB)",
                "output_size_mb": size_mb,
                "report": report,
            })
        # Free raw intermediate clips immediately after successful render
        shutil.rmtree(work_dir, ignore_errors=True)
    except Exception as exc:
        with JOBS_LOCK:
            JOBS[job_id].update({
                "status": "error",
                "message": str(exc),
            })
        shutil.rmtree(work_dir, ignore_errors=True)


@app.get("/", response_class=HTMLResponse)
def index():
    return FileResponse(str(STATIC_DIR / "index.html"))


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/api/jobs")
def create_job(
    video: UploadFile = File(...),
    srt: UploadFile = File(...),
    audio_zip: UploadFile = File(...),
    max_slow: float = Form(4.0),
    max_fast: float = Form(3.0),
    keep_gaps: bool = Form(False),
    orig_volume: float = Form(0.0),
):
    cleanup_old_jobs()
    job_id = uuid.uuid4().hex[:12]
    jdir = DATA_DIR / job_id
    jdir.mkdir(parents=True, exist_ok=True)

    v_ext = Path(video.filename or "input.mp4").suffix or ".mp4"
    video_path = jdir / f"input{v_ext}"
    srt_path = jdir / "hindi.srt"
    zip_path = jdir / "audio_clips.zip"
    output_path = jdir / "output_hindi_synced.mp4"
    work_dir = jdir / "work"

    save_upload(video, video_path)
    save_upload(srt, srt_path)
    save_upload(audio_zip, zip_path)

    with JOBS_LOCK:
        JOBS[job_id] = {
            "job_id": job_id,
            "status": "running",
            "progress": 2,
            "message": "Files uploaded. Starting sync engine...",
            "created_at": time.time(),
            "output_path": str(output_path),
            "report": [],
        }

    t = threading.Thread(
        target=run_job_worker,
        args=(
            job_id,
            str(video_path),
            str(srt_path),
            str(zip_path),
            str(output_path),
            str(work_dir),
            float(max_slow),
            float(max_fast),
            bool(keep_gaps),
            float(orig_volume),
        ),
        daemon=True,
    )
    t.start()
    return {"job_id": job_id}


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str):
    with JOBS_LOCK:
        info = JOBS.get(job_id)
        if not info:
            raise HTTPException(status_code=404, detail="Job not found")
        return {
            "job_id": info["job_id"],
            "status": info["status"],
            "progress": info["progress"],
            "message": info["message"],
            "output_size_mb": info.get("output_size_mb"),
            "report": info.get("report", []),
        }


@app.get("/api/jobs/{job_id}/download")
def download_job(job_id: str):
    with JOBS_LOCK:
        info = JOBS.get(job_id)
        if not info:
            raise HTTPException(status_code=404, detail="Job not found")
        if info["status"] != "done":
            raise HTTPException(status_code=400, detail="Video is not ready yet")
        out_path = Path(info["output_path"])
    if not out_path.exists():
        raise HTTPException(status_code=404, detail="Output file missing")
    return FileResponse(
        str(out_path),
        media_type="video/mp4",
        filename="hindi_synced_video.mp4",
    )
