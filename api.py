"""REST API for the face attendance system (runs on Railway; the static frontend on Netlify calls it).

Environment variables:
  ADMIN_KEY          required. Every /api request must send  Authorization: Bearer <ADMIN_KEY>
  FRONTEND_ORIGINS   comma-separated allowed browser origins (CORS), e.g. https://my-site.netlify.app
  DATA_DIR           where the database and face crops live (mount a persistent volume, e.g. /data)
"""
import csv
import hmac
import io
import itertools
import logging
import os
import shutil
import tempfile
import threading
import time
import uuid
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path

import cv2
import numpy as np
from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response

import base64

from core import (FACES_DIR, FaceEngine, Store, annotate, download_models, models_present, process_group, slug,
                  train_person, video_frames)

log = logging.getLogger("api")
ADMIN_KEY = os.environ.get("ADMIN_KEY", "")
ORIGINS = [o.strip().rstrip("/") for o in os.environ.get(
    "FRONTEND_ORIGINS", "http://localhost:8080,http://127.0.0.1:8080").split(",") if o.strip()]

MB = 1024 * 1024
MAX_REQUEST = 400 * MB      # whole request body
MAX_VIDEO = 300 * MB
MAX_PHOTO = 15 * MB
MAX_PHOTOS = 40
VIDEO_EXT = {".mp4", ".mov", ".avi", ".mkv", ".webm"}


@asynccontextmanager
async def lifespan(_: FastAPI):
    if not models_present():
        download_models()
    if not ADMIN_KEY:
        log.warning("ADMIN_KEY is not set: every /api request will be refused until it is.")
    yield


app = FastAPI(title="Face attendance API", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=ORIGINS, allow_methods=["GET", "POST", "DELETE"],
                   allow_headers=["Authorization", "Content-Type"], max_age=600)


@app.middleware("http")
async def limit_body(request: Request, call_next):
    if request.method == "POST":
        try:
            size = int(request.headers.get("content-length", "0"))
        except ValueError:
            size = 0
        if size > MAX_REQUEST:
            return JSONResponse({"detail": "Upload too large"}, status_code=413)
    return await call_next(request)


def require_key(request: Request) -> None:
    if not ADMIN_KEY:
        raise HTTPException(503, "Server is not configured: set ADMIN_KEY")
    auth = request.headers.get("authorization", "")
    token = auth[7:] if auth.lower().startswith("bearer ") else ""
    if not hmac.compare_digest(token.encode(), ADMIN_KEY.encode()):
        time.sleep(0.5)  # slow down key guessing
        raise HTTPException(401, "Invalid key")


def get_store():
    store = Store()
    try:
        yield store
    finally:
        store.con.close()


_engines: dict[str, FaceEngine] = {}
_engine_lock = threading.Lock()   # cv2 detectors are not thread-safe: one request at a time
_create_lock = threading.Lock()


def engine_for(kind: str) -> FaceEngine:
    with _create_lock:
        if kind not in _engines:
            _engines[kind] = FaceEngine(score_threshold=0.7 if kind == "train" else 0.8)
        return _engines[kind]


def read_capped(upload: UploadFile, limit: int) -> bytes:
    data = upload.file.read(limit + 1)
    if len(data) > limit:
        raise HTTPException(413, f"{upload.filename or 'file'} is larger than {limit // MB} MB")
    return data


def status_of(store: Store) -> dict:
    today = date.today().isoformat()
    people = store.people()
    present = sorted({r[2] for r in store.records(today, today)})
    return dict(date=today, registered=len(people), samples=sum(p[4] for p in people),
                present=present, absent=[p[1] for p in people if p[1] not in present])


def parse_day(value: str | None) -> str | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        raise HTTPException(400, "Dates must look like 2026-12-31")


# ---------------------------------------------------------------- public
@app.get("/health")
def health():
    return {"ok": True, "models": models_present(), "configured": bool(ADMIN_KEY)}


# ---------------------------------------------------------------- authenticated
@app.get("/api/summary", dependencies=[Depends(require_key)])
def summary(store: Store = Depends(get_store)):
    return status_of(store)


@app.get("/api/people", dependencies=[Depends(require_key)])
def people(store: Store = Depends(get_store)):
    return [dict(id=p[0], name=p[1], code=p[2], created=p[3], samples=p[4]) for p in store.people()]


def _folder(row) -> Path:
    return FACES_DIR / slug(row[2] or row[1])


@app.get("/api/people/{pid}/photo", dependencies=[Depends(require_key)])
def person_photo(pid: int, store: Store = Depends(get_store)):
    row = next((p for p in store.people() if p[0] == pid), None)
    first = next(iter(sorted(_folder(row).glob("*.jpg"))), None) if row else None
    if not first:
        raise HTTPException(404, "No photo")
    return FileResponse(first, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=300"})


@app.delete("/api/people/{pid}", dependencies=[Depends(require_key)])
def delete_person(pid: int, store: Store = Depends(get_store)):
    row = next((p for p in store.people() if p[0] == pid), None)
    if not row:
        raise HTTPException(404, "Person not found")
    store.delete_person(pid)
    folder = _folder(row)
    if folder.parent == FACES_DIR and folder.exists():   # also remove their saved face crops
        shutil.rmtree(folder, ignore_errors=True)
    return {"deleted": pid}


@app.post("/api/attendance", dependencies=[Depends(require_key)])
def attendance(file: UploadFile = File(...), store: Store = Depends(get_store)):
    data = read_capped(file, 30 * MB)
    bgr = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    if bgr is None:
        raise HTTPException(400, "That file is not a readable image")
    if not store.people():
        raise HTTPException(409, "Nobody is registered yet. Train at least one person first.")
    with _engine_lock:
        used, results, newly, already = process_group(engine_for("recognize"), store, bgr)
    shown = annotate(used, results)
    if shown.shape[1] > 1600:
        k = 1600 / shown.shape[1]
        shown = cv2.resize(shown, None, fx=k, fy=k, interpolation=cv2.INTER_AREA)
    ok, jpg = cv2.imencode(".jpg", shown, [cv2.IMWRITE_JPEG_QUALITY, 85])
    count = lambda s: sum(r["status"] == s for r in results)
    return dict(
        faces=len(results), newly=newly, already=already, unknown=count("unknown"), small=count("small"),
        duplicate=count("duplicate"), absent=status_of(store)["absent"],
        image="data:image/jpeg;base64," + base64.b64encode(jpg.tobytes()).decode() if ok else None,
    )


@app.get("/api/records", dependencies=[Depends(require_key)])
def records(start: str | None = None, end: str | None = None, store: Store = Depends(get_store)):
    rows = store.records(parse_day(start), parse_day(end))
    return [dict(date=r[0], time=r[1], name=r[2], code=r[3]) for r in rows]


def _csv_safe(value) -> str:
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text  # block spreadsheet formulas


@app.get("/api/records.csv", dependencies=[Depends(require_key)])
def records_csv(start: str | None = None, end: str | None = None, store: Store = Depends(get_store)):
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["Date", "Time", "Name", "ID"])
    for r in store.records(parse_day(start), parse_day(end)):
        writer.writerow([_csv_safe(v) for v in r])
    return Response(out.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="attendance.csv"'})


# ---------------------------------------------------------------- training (background job)
JOBS: dict[str, dict] = {}
_jobs_lock = threading.Lock()


def _run_job(jid: str, name: str, code: str, target: int, augment: bool,
             video: Path | None, photos: list[Path], tmpdir: Path) -> None:
    job = JOBS[jid]
    store = Store()
    try:
        sources = []
        if video:
            sources.append(video_frames(str(video)))
        sources.append(img for img in (cv2.imread(str(p)) for p in photos) if img is not None)
        stats = train_person(engine_for("train"), store, name, code or None, itertools.chain(*sources),
                             target=target, augment=augment,
                             progress=lambda frac, msg: job.update(progress=round(min(1.0, frac), 3), message=msg))
        stats.pop("folder", None)
        job.update(status="done", progress=1.0, message="Done", stats=stats)
    except ValueError as e:                       # user-facing problems (no face, bad video, ...)
        job.update(status="error", error=str(e))
    except Exception:
        log.exception("training failed")
        job.update(status="error", error="Training failed on the server. Try a different video or photos.")
    finally:
        store.con.close()
        shutil.rmtree(tmpdir, ignore_errors=True)


@app.post("/api/train", dependencies=[Depends(require_key)])
def train(name: str = Form(...), code: str = Form(""), target: int = Form(500), augment: bool = Form(True),
          video: UploadFile | None = File(None), photos: list[UploadFile] = File(default=[])):
    name, code = name.strip(), code.strip()
    if not 1 <= len(name) <= 100 or len(code) > 50:
        raise HTTPException(400, "Name must be 1-100 characters and ID at most 50")
    if not 50 <= target <= 1000:
        raise HTTPException(400, "Samples must be between 50 and 1000")
    photos = [p for p in photos if p.filename]
    has_video = bool(video and video.filename)
    if not has_video and not photos:
        raise HTTPException(400, "Provide a video or at least one photo")
    if len(photos) > MAX_PHOTOS:
        raise HTTPException(400, f"At most {MAX_PHOTOS} photos")

    with _jobs_lock:
        if any(j["status"] == "running" for j in JOBS.values()):
            raise HTTPException(409, "Another training job is running. Wait for it to finish.")
        jid = uuid.uuid4().hex[:12]
        JOBS[jid] = dict(id=jid, status="running", progress=0.0, message="Starting...", created=time.time())
        for old in sorted(JOBS, key=lambda k: JOBS[k]["created"])[:-20]:   # keep the last 20
            JOBS.pop(old, None)

    tmpdir = Path(tempfile.mkdtemp(prefix="train_"))
    try:
        video_path = None
        if has_video:
            ext = Path(video.filename).suffix.lower()
            if ext not in VIDEO_EXT:
                raise HTTPException(400, f"Video must be one of {', '.join(sorted(VIDEO_EXT))}")
            video_path = tmpdir / f"video{ext}"
            written = 0
            with open(video_path, "wb") as out:
                while chunk := video.file.read(1 * MB):
                    written += len(chunk)
                    if written > MAX_VIDEO:
                        raise HTTPException(413, f"Video is larger than {MAX_VIDEO // MB} MB")
                    out.write(chunk)
        photo_paths = []
        for i, p in enumerate(photos):
            path = tmpdir / f"photo{i}.img"
            path.write_bytes(read_capped(p, MAX_PHOTO))
            photo_paths.append(path)
    except Exception:
        shutil.rmtree(tmpdir, ignore_errors=True)
        with _jobs_lock:
            JOBS.pop(jid, None)
        raise
    threading.Thread(target=_run_job, args=(jid, name, code, target, augment, video_path, photo_paths, tmpdir),
                     daemon=True).start()
    return {"job_id": jid}


@app.get("/api/train/{jid}", dependencies=[Depends(require_key)])
def train_status(jid: str):
    job = JOBS.get(jid)
    if not job:
        raise HTTPException(404, "Unknown job")
    return {k: v for k, v in job.items() if k != "created"}
