"""REST API for the face attendance system (runs on Railway; the static frontend on Netlify calls it).

Environment variables:
  ADMIN_KEY          setup/recovery secret: only used to create (or reset) an admin account on the site.
                     Everyone then signs in with a username and password.
  FRONTEND_ORIGINS   comma-separated allowed browser origins (CORS), e.g. https://my-site.netlify.app
  DATA_DIR           where the database and face crops live (mount a persistent volume, e.g. /data)
"""
import csv
import hmac
import io
import itertools
import json
import logging
import os
import re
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
from pydantic import BaseModel, Field

import base64

from auth import AuthStore, check_password, check_username
from profiles import Profiles, clean_details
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
MAX_PHOTOS = 300
VIDEO_EXT = {".mp4", ".mov", ".avi", ".mkv", ".webm"}


@asynccontextmanager
async def lifespan(_: FastAPI):
    if not models_present():
        download_models()
    if not ADMIN_KEY:
        log.warning("ADMIN_KEY is not set: admin accounts cannot be created or recovered until it is.")
    yield


app = FastAPI(title="Face attendance API", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=ORIGINS, allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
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


def get_auth():
    auth = AuthStore()
    try:
        yield auth
    finally:
        auth.close()


def bearer(request: Request) -> str:
    header = request.headers.get("authorization", "")
    return header[7:] if header.lower().startswith("bearer ") else ""


def current_user(request: Request, auth: AuthStore = Depends(get_auth)) -> dict:
    token = bearer(request)
    user = auth.user_for(token) if token else None
    if not user:
        raise HTTPException(401, "Please sign in")
    return user


def require_admin(user: dict = Depends(current_user)) -> dict:
    if user["role"] != "admin":
        raise HTTPException(403, "Only an admin can do this")
    return user


# Slow down password guessing: after too many failures, refuse for a few minutes.
_fails: dict[str, list[float]] = {}
_fails_lock = threading.Lock()
FAIL_WINDOW, MAX_PER_USER, MAX_PER_IP = 300, 5, 30


def _client_ip(request: Request) -> str:
    return request.headers.get("fly-client-ip") or (request.client.host if request.client else "?")


def throttle(request: Request, username: str) -> list[str]:
    ip = _client_ip(request)
    keys = [f"{ip}|{username.strip().lower()[:32]}", ip]
    now = time.time()
    with _fails_lock:
        for key, limit in zip(keys, (MAX_PER_USER, MAX_PER_IP)):
            _fails[key] = [t for t in _fails.get(key, []) if now - t < FAIL_WINDOW]
            if len(_fails[key]) >= limit:
                raise HTTPException(429, "Too many failed attempts. Wait a few minutes and try again.")
    return keys


def failed(keys: list[str]) -> None:
    with _fails_lock:
        for key in keys:
            _fails.setdefault(key, []).append(time.time())
    time.sleep(0.5)


def get_profiles():
    Store().con.close()          # makes sure the core tables exist
    profiles = Profiles()
    try:
        yield profiles
    finally:
        profiles.close()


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


# ---------------------------------------------------------------- accounts
class Credentials(BaseModel):
    username: str = Field(max_length=64)
    password: str = Field(max_length=200)


class SetupIn(Credentials):
    key: str = Field(max_length=200)


class NewUser(Credentials):
    role: str = "lecturer"


class PasswordChange(BaseModel):
    current: str = Field(max_length=200)
    new: str = Field(max_length=200)


class PasswordReset(BaseModel):
    password: str = Field(max_length=200)


def _signed_in(auth: AuthStore, user: dict) -> dict:
    return {"token": auth.issue_token(user["id"]), "user": user}


@app.get("/api/auth/status")
def auth_status(auth: AuthStore = Depends(get_auth)):
    return {"needs_setup": auth.count() == 0}


@app.post("/api/auth/login")
def login(body: Credentials, request: Request, auth: AuthStore = Depends(get_auth)):
    keys = throttle(request, body.username)
    user = auth.login(body.username, body.password)
    if not user:
        failed(keys)
        raise HTTPException(401, "Wrong username or password")
    return _signed_in(auth, user)


@app.post("/api/auth/setup")
def setup(body: SetupIn, request: Request, auth: AuthStore = Depends(get_auth)):
    """Create the first admin account, or reset an admin password, by proving knowledge of ADMIN_KEY."""
    if not ADMIN_KEY:
        raise HTTPException(503, "Server is not configured: set ADMIN_KEY")
    keys = throttle(request, "setup")
    if not hmac.compare_digest(body.key.strip().encode(), ADMIN_KEY.encode()):
        failed(keys)
        raise HTTPException(401, "Wrong setup key")
    try:
        existing = auth.by_name(check_username(body.username))
        check_password(body.password)
        if existing:
            auth.set_password(existing["id"], body.password, role="admin")
            user = auth.get(existing["id"])
        else:
            user = auth.create(body.username, body.password, "admin")
    except ValueError as e:
        raise HTTPException(400, str(e))
    return _signed_in(auth, user)


@app.get("/api/auth/me")
def me(user: dict = Depends(current_user)):
    return user


@app.post("/api/auth/logout", dependencies=[Depends(current_user)])
def logout(request: Request, auth: AuthStore = Depends(get_auth)):
    auth.logout(bearer(request))
    return {"ok": True}


@app.post("/api/auth/password")
def change_password(body: PasswordChange, request: Request, user: dict = Depends(current_user),
                    auth: AuthStore = Depends(get_auth)):
    keys = throttle(request, user["username"])
    if not auth.password_ok(user["id"], body.current):
        failed(keys)
        raise HTTPException(400, "Current password is wrong")
    try:
        auth.set_password(user["id"], body.new)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return _signed_in(auth, user)          # old sign-ins ended; give this browser a fresh one


@app.get("/api/users", dependencies=[Depends(require_admin)])
def list_users(auth: AuthStore = Depends(get_auth)):
    return auth.users()


@app.post("/api/users", dependencies=[Depends(require_admin)])
def add_user(body: NewUser, auth: AuthStore = Depends(get_auth)):
    try:
        return auth.create(body.username, body.password, body.role)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.put("/api/users/{uid}/password", dependencies=[Depends(require_admin)])
def reset_password(uid: int, body: PasswordReset, auth: AuthStore = Depends(get_auth)):
    if not auth.get(uid):
        raise HTTPException(404, "User not found")
    try:
        auth.set_password(uid, body.password)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


@app.delete("/api/users/{uid}")
def remove_user(uid: int, admin: dict = Depends(require_admin), auth: AuthStore = Depends(get_auth)):
    target = auth.get(uid)
    if not target:
        raise HTTPException(404, "User not found")
    if uid == admin["id"]:
        raise HTTPException(400, "You cannot delete your own account")
    if target["role"] == "admin" and auth.admin_count() <= 1:
        raise HTTPException(400, "At least one admin is required")
    auth.delete(uid)
    return {"deleted": uid}


# ---------------------------------------------------------------- authenticated
@app.get("/api/summary", dependencies=[Depends(current_user)])
def summary(store: Store = Depends(get_store)):
    return status_of(store)


@app.get("/api/people", dependencies=[Depends(current_user)])
def people(store: Store = Depends(get_store), profiles: Profiles = Depends(get_profiles)):
    details = profiles.all_details()
    return [dict(id=p[0], name=p[1], code=p[2], created=p[3], samples=p[4], details=details.get(p[0], {}))
            for p in store.people()]


class PersonEdit(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    code: str = Field(default="", max_length=50)
    details: dict = Field(default_factory=dict)


class FieldList(BaseModel):
    labels: list[str] = Field(max_length=50)


@app.patch("/api/people/{pid}", dependencies=[Depends(require_admin)])
def edit_person(pid: int, body: PersonEdit, profiles: Profiles = Depends(get_profiles)):
    """Change name, ID and extra fields without retraining."""
    name = body.name.strip()
    if not name:
        raise HTTPException(400, "Name is required")
    try:
        profiles.update_person(pid, name, body.code.strip(), clean_details(body.details))
    except LookupError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"updated": pid}


@app.get("/api/fields", dependencies=[Depends(current_user)])
def get_fields(profiles: Profiles = Depends(get_profiles)):
    return {"saved": profiles.saved_fields(), "used": profiles.used_fields()}


@app.put("/api/fields", dependencies=[Depends(require_admin)])
def put_fields(body: FieldList, profiles: Profiles = Depends(get_profiles)):
    """The fields that are offered for every person."""
    try:
        return {"saved": profiles.set_saved_fields(body.labels)}
    except ValueError as e:
        raise HTTPException(400, str(e))


def _folder(row) -> Path:
    return FACES_DIR / slug(row[2] or row[1])


@app.get("/api/people/{pid}/photo", dependencies=[Depends(current_user)])
def person_photo(pid: int, store: Store = Depends(get_store)):
    row = next((p for p in store.people() if p[0] == pid), None)
    first = next(iter(sorted(_folder(row).glob("*.jpg"))), None) if row else None
    if not first:
        raise HTTPException(404, "No photo")
    return FileResponse(first, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=300"})


@app.get("/api/people/{pid}/photos", dependencies=[Depends(current_user)])
def person_photos(pid: int, offset: int = 0, limit: int = 60, store: Store = Depends(get_store)):
    """One page of the saved training faces, as small thumbnails."""
    row = next((p for p in store.people() if p[0] == pid), None)
    if not row:
        raise HTTPException(404, "Person not found")
    files = sorted(_folder(row).glob("*.jpg"), key=lambda f: (len(f.stem), f.stem))   # 999 before 1000
    offset, limit = max(0, offset), min(max(1, limit), 60)
    photos = []
    for f in files[offset:offset + limit]:
        img = cv2.imread(str(f))
        if img is None:
            continue
        k = 160 / max(img.shape[:2])
        if k < 1:
            img = cv2.resize(img, None, fx=k, fy=k, interpolation=cv2.INTER_AREA)
        ok, jpg = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 85])
        if ok:
            photos.append(dict(number=int(f.stem) if f.stem.isdigit() else 0,
                               image="data:image/jpeg;base64," + base64.b64encode(jpg.tobytes()).decode()))
    return dict(total=len(files), next=offset + limit if offset + limit < len(files) else None, photos=photos)


@app.delete("/api/people/{pid}", dependencies=[Depends(require_admin)])
def delete_person(pid: int, store: Store = Depends(get_store)):
    row = next((p for p in store.people() if p[0] == pid), None)
    if not row:
        raise HTTPException(404, "Person not found")
    store.delete_person(pid)
    folder = _folder(row)
    if folder.parent == FACES_DIR and folder.exists():   # also remove their saved face crops
        shutil.rmtree(folder, ignore_errors=True)
    return {"deleted": pid}


def _recognize(file: UploadFile, store: Store, session_id: int | None) -> dict:
    data = read_capped(file, 30 * MB)
    bgr = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    if bgr is None:
        raise HTTPException(400, "That file is not a readable image")
    if not store.people():
        raise HTTPException(409, "Nobody is registered yet. Train at least one person first.")
    with _engine_lock:
        used, results, newly, already = process_group(engine_for("recognize"), store, bgr, session_id=session_id)
    shown = annotate(used, results)
    if shown.shape[1] > 1600:
        k = 1600 / shown.shape[1]
        shown = cv2.resize(shown, None, fx=k, fy=k, interpolation=cv2.INTER_AREA)
    ok, jpg = cv2.imencode(".jpg", shown, [cv2.IMWRITE_JPEG_QUALITY, 85])
    count = lambda st: sum(r["status"] == st for r in results)
    roster = store.roster(session_id) if session_id else []
    return dict(
        faces=len(results), newly=newly, already=already, unknown=count("unknown"), small=count("small"),
        duplicate=count("duplicate"),
        absent=[r["name"] for r in roster if r["status"] not in ("present", "late")] if session_id
        else status_of(store)["absent"],
        image="data:image/jpeg;base64," + base64.b64encode(jpg.tobytes()).decode() if ok else None,
    )


@app.post("/api/attendance", dependencies=[Depends(current_user)])
def attendance(file: UploadFile = File(...), store: Store = Depends(get_store)):
    """Quick attendance without choosing a session: goes to today's 'General attendance'."""
    return _recognize(file, store, None)


# ---------------------------------------------------------------- sessions (lecture / lab / exam / meeting ...)
STATUSES = ("present", "late", "absent", "excused")
TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


class SessionIn(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    kind: str = Field(default="Lecture", min_length=1, max_length=40)
    course: str = Field(default="", max_length=60)
    lecturer: str = Field(default="", max_length=80)
    day: str | None = None                  # YYYY-MM-DD, any date (past dates allowed); default today
    start_time: str = ""                    # HH:MM
    notes: str = Field(default="", max_length=500)   # why attendance is taken / purpose / remarks


class SessionPatch(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=120)
    kind: str | None = Field(default=None, min_length=1, max_length=40)
    course: str | None = Field(default=None, max_length=60)
    lecturer: str | None = Field(default=None, max_length=80)
    day: str | None = None
    start_time: str | None = None
    notes: str | None = Field(default=None, max_length=500)


class MarkIn(BaseModel):
    status: str
    note: str = Field(default="", max_length=300)


def _clean(body: dict) -> dict:
    out = {k: (v.strip() if isinstance(v, str) else v) for k, v in body.items()}
    if out.get("day") is not None:
        out["day"] = parse_day(out["day"])
    if out.get("start_time") and not TIME_RE.match(out["start_time"]):
        raise HTTPException(400, "Start time must look like 09:30")
    if "title" in out and out["title"] is not None and not out["title"]:
        raise HTTPException(400, "Title is required")
    return out


def _session_or_404(store: Store, sid: int) -> dict:
    sess = store.get_session(sid)
    if not sess:
        raise HTTPException(404, "Session not found")
    return sess


@app.get("/api/filters", dependencies=[Depends(current_user)])
def filters(store: Store = Depends(get_store)):
    return store.filters()


@app.get("/api/sessions", dependencies=[Depends(current_user)])
def list_sessions(start: str | None = None, end: str | None = None, kind: str | None = None,
                  course: str | None = None, store: Store = Depends(get_store)):
    return store.sessions(parse_day(start), parse_day(end), kind or None, course or None)


@app.post("/api/sessions", dependencies=[Depends(current_user)])
def create_session(body: SessionIn, store: Store = Depends(get_store)):
    data = _clean(body.model_dump())
    sid = store.create_session(data["title"], data["kind"] or "Lecture", data["course"], data["lecturer"],
                               data["day"], data["start_time"], data["notes"])
    return store.get_session(sid)


@app.get("/api/sessions/{sid}", dependencies=[Depends(current_user)])
def get_session(sid: int, store: Store = Depends(get_store)):
    sess = _session_or_404(store, sid)
    return dict(sess, roster=store.roster(sid))


@app.patch("/api/sessions/{sid}", dependencies=[Depends(current_user)])
def patch_session(sid: int, body: SessionPatch, store: Store = Depends(get_store)):
    _session_or_404(store, sid)
    store.update_session(sid, **_clean(body.model_dump(exclude_unset=True)))
    return store.get_session(sid)


@app.delete("/api/sessions/{sid}", dependencies=[Depends(current_user)])
def delete_session(sid: int, store: Store = Depends(get_store)):
    _session_or_404(store, sid)
    store.delete_session(sid)
    return {"deleted": sid}


@app.post("/api/sessions/{sid}/attendance", dependencies=[Depends(current_user)])
def session_attendance(sid: int, file: UploadFile = File(...), store: Store = Depends(get_store)):
    """Recognize everyone in a photo and mark them present in this session."""
    _session_or_404(store, sid)
    return _recognize(file, store, sid)


@app.put("/api/sessions/{sid}/people/{pid}", dependencies=[Depends(current_user)])
def mark_person(sid: int, pid: int, body: MarkIn, store: Store = Depends(get_store)):
    """Lecturer marks someone manually: present, late, absent or excused, with a reason."""
    _session_or_404(store, sid)
    if body.status not in STATUSES:
        raise HTTPException(400, f"Status must be one of {', '.join(STATUSES)}")
    if not any(p[0] == pid for p in store.people()):
        raise HTTPException(404, "Person not found")
    store.set_status(sid, pid, body.status, body.note.strip())
    return next(r for r in store.roster(sid) if r["id"] == pid)


@app.delete("/api/sessions/{sid}/people/{pid}", dependencies=[Depends(current_user)])
def unmark_person(sid: int, pid: int, store: Store = Depends(get_store)):
    _session_or_404(store, sid)
    store.clear_status(sid, pid)
    return {"cleared": pid}


@app.get("/api/report", dependencies=[Depends(current_user)])
def report(start: str | None = None, end: str | None = None, kind: str | None = None,
           course: str | None = None, store: Store = Depends(get_store)):
    return store.report(parse_day(start), parse_day(end), kind or None, course or None)


@app.get("/api/log.csv", dependencies=[Depends(current_user)])
def log_csv(start: str | None = None, end: str | None = None, session_id: int | None = None,
            kind: str | None = None, course: str | None = None, store: Store = Depends(get_store),
            profiles: Profiles = Depends(get_profiles)):
    cols = ["day", "start_time", "title", "kind", "course", "lecturer", "session_notes", "name", "code",
            "status", "time", "method", "note"]
    out = io.StringIO()
    writer = csv.writer(out)
    details = profiles.all_details()
    by_person = {(p[1], p[2]): details.get(p[0], {}) for p in store.people()}
    extra = profiles.used_fields()
    writer.writerow(["Date", "Start", "Session", "Type", "Course", "Lecturer", "Session notes", "Name", "ID",
                     "Status", "Marked at", "Method", "Note"] + [_csv_safe(x) for x in extra])
    for r in store.log(parse_day(start), parse_day(end), session_id, kind or None, course or None):
        own = by_person.get((r["name"], r["code"]), {})
        writer.writerow([_csv_safe(r[c]) for c in cols] + [_csv_safe(own.get(x)) for x in extra])
    return Response(out.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="attendance-log.csv"'})


@app.get("/api/records", dependencies=[Depends(current_user)])
def records(start: str | None = None, end: str | None = None, store: Store = Depends(get_store)):
    rows = store.records(parse_day(start), parse_day(end))
    return [dict(date=r[0], time=r[1], name=r[2], code=r[3]) for r in rows]


def _csv_safe(value) -> str:
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text  # block spreadsheet formulas


@app.get("/api/records.csv", dependencies=[Depends(current_user)])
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
             video: Path | None, photos: list[Path], tmpdir: Path, details: dict) -> None:
    job = JOBS[jid]
    store = Store()
    try:
        sources = []
        if video:
            sources.append(video_frames(str(video)))
        sources.append(img for img in (cv2.imread(str(p)) for p in photos) if img is not None)
        profiles = Profiles()
        try:                                       # retraining replaces the person: remember their fields
            old_id = profiles.find(name, code or None)
            old_details = profiles.details(old_id) if old_id else {}
        finally:
            profiles.close()
        stats = train_person(engine_for("train"), store, name, code or None, itertools.chain(*sources),
                             target=target, augment=augment,
                             progress=lambda frac, msg: job.update(progress=round(min(1.0, frac), 3), message=msg))
        stats.pop("folder", None)
        profiles = Profiles()
        try:
            new_names = {k.lower() for k in details}
            merged = {k: v for k, v in old_details.items() if k.lower() not in new_names} | details
            pid = profiles.find(name, code or None)
            if pid and merged:
                profiles.set_details(pid, merged)
        finally:
            profiles.close()
        job.update(status="done", progress=1.0, message="Done", stats=stats)
    except ValueError as e:                       # user-facing problems (no face, bad video, ...)
        job.update(status="error", error=str(e))
    except Exception:
        log.exception("training failed")
        job.update(status="error", error="Training failed on the server. Try a different video or photos.")
    finally:
        store.con.close()
        shutil.rmtree(tmpdir, ignore_errors=True)


@app.post("/api/train", dependencies=[Depends(require_admin)])
def train(name: str = Form(...), code: str = Form(""), target: int = Form(500), augment: bool = Form(True),
          video: UploadFile | None = File(None), photos: list[UploadFile] = File(default=[]),
          details: str = Form("{}", max_length=8000)):
    name, code = name.strip(), code.strip()
    if not 1 <= len(name) <= 100 or len(code) > 50:
        raise HTTPException(400, "Name must be 1-100 characters and ID at most 50")
    if not 50 <= target <= 1000:
        raise HTTPException(400, "Samples must be between 50 and 1000")
    try:
        extra = clean_details(json.loads(details or "{}"))
    except json.JSONDecodeError:
        raise HTTPException(400, "Details are not valid")
    except ValueError as e:
        raise HTTPException(400, str(e))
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
    threading.Thread(target=_run_job, args=(jid, name, code, target, augment, video_path, photo_paths, tmpdir, extra),
                     daemon=True).start()
    return {"job_id": jid}


@app.get("/api/train/{jid}", dependencies=[Depends(require_admin)])
def train_status(jid: str):
    job = JOBS.get(jid)
    if not job:
        raise HTTPException(404, "Unknown job")
    return {k: v for k, v in job.items() if k != "created"}
