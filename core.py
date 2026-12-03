"""Face detection/recognition (OpenCV YuNet + SFace), sample building (training) and SQLite storage."""
import os
import re
import sqlite3
import urllib.request
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

BASE = Path(__file__).parent
MODEL_DIR = BASE / "models"
# Personal data (database + face crops) lives in DATA_DIR. On a server, point it at a persistent volume.
DATA_DIR = Path(os.environ.get("DATA_DIR", BASE))
DATA_DIR.mkdir(parents=True, exist_ok=True)
FACES_DIR = DATA_DIR / "faces"
DB_PATH = DATA_DIR / "attendance.db"

DETECTOR_FILE = MODEL_DIR / "face_detection_yunet_2023mar.onnx"
RECOGNIZER_FILE = MODEL_DIR / "face_recognition_sface_2021dec.onnx"
MODEL_URLS = {
    DETECTOR_FILE: "https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx",
    RECOGNIZER_FILE: "https://github.com/opencv/opencv_zoo/raw/main/models/face_recognition_sface/face_recognition_sface_2021dec.onnx",
}

COSINE_THRESHOLD = 0.5  # raised from the 0.363 default: enrolled people reached 0.42+ cross-similarity
TOP_K = 3               # a person's score = mean of their best K sample similarities (robust with many samples)


def models_present() -> bool:
    return all(p.exists() for p in MODEL_URLS)


def download_models() -> None:
    MODEL_DIR.mkdir(exist_ok=True)
    for path, url in MODEL_URLS.items():
        if not path.exists():
            print(f"Downloading {path.name} ...")
            urllib.request.urlretrieve(url, path)


def _unit(v: np.ndarray) -> np.ndarray:
    v = v.reshape(-1).astype(np.float32)
    return v / (np.linalg.norm(v) + 1e-9)


class FaceEngine:
    def __init__(self, score_threshold: float = 0.8):
        if not models_present():
            raise FileNotFoundError("Models missing. Run: python download_models.py")
        self.detector = cv2.FaceDetectorYN.create(str(DETECTOR_FILE), "", (320, 320), score_threshold)
        self.recognizer = cv2.FaceRecognizerSF.create(str(RECOGNIZER_FILE), "")

    def detect(self, bgr: np.ndarray) -> np.ndarray:
        """Return array of faces (N x 15): x,y,w,h, 5 landmarks, score."""
        h, w = bgr.shape[:2]
        self.detector.setInputSize((w, h))
        _, faces = self.detector.detect(bgr)
        return faces if faces is not None else np.empty((0, 15), np.float32)

    def align(self, bgr: np.ndarray, face: np.ndarray) -> np.ndarray:
        """The face rotated and scaled into the 112x112 image the recognizer reads."""
        return self.recognizer.alignCrop(bgr, face)

    def embed_aligned(self, aligned: np.ndarray) -> np.ndarray:
        return self.recognizer.feature(aligned).astype(np.float32)  # shape (1, 128)

    def embed(self, bgr: np.ndarray, face: np.ndarray) -> np.ndarray:
        return self.embed_aligned(self.align(bgr, face))

    def similarity(self, a: np.ndarray, b: np.ndarray) -> float:
        return float(self.recognizer.match(a, b, cv2.FaceRecognizerSF_FR_COSINE))


class Gallery:
    """All stored embeddings as one normalized matrix for fast matching."""

    def __init__(self, rows):
        self.names: dict[int, str] = {}
        vecs, pids = [], []
        for pid, name, v in rows:
            self.names[pid] = name
            vecs.append(_unit(v))
            pids.append(pid)
        self.mat = np.stack(vecs) if vecs else np.empty((0, 128), np.float32)
        arr = np.array(pids)
        self.groups = {int(p): np.where(arr == p)[0] for p in set(pids)}

    def __len__(self):
        return len(self.mat)

    def scores(self, vec: np.ndarray) -> dict[int, float]:
        sims = self.mat @ _unit(vec)
        return {pid: float(np.sort(sims[idx])[::-1][:TOP_K].mean()) for pid, idx in self.groups.items()}


class Store:
    def __init__(self, path: Path = DB_PATH):
        self.con = sqlite3.connect(path, check_same_thread=False)
        self.con.execute("PRAGMA foreign_keys = ON")
        self.con.executescript(
            """
            CREATE TABLE IF NOT EXISTS people(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                code TEXT UNIQUE,
                created TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS embeddings(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                person_id INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
                vec BLOB NOT NULL);
            CREATE TABLE IF NOT EXISTS sessions(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                kind TEXT NOT NULL DEFAULT 'Lecture',
                course TEXT NOT NULL DEFAULT '',
                lecturer TEXT NOT NULL DEFAULT '',
                day TEXT NOT NULL,
                start_time TEXT NOT NULL DEFAULT '',
                notes TEXT NOT NULL DEFAULT '',
                created TEXT NOT NULL);
            """
        )
        self._init_attendance()
        self.con.commit()

    def _init_attendance(self) -> None:
        """Create the session-based attendance table, migrating the old one (one row per person per day)."""
        cols = [r[1] for r in self.con.execute("PRAGMA table_info(attendance)")]
        old_rows = []
        if cols and "session_id" not in cols:          # old schema: person_id, day, time
            old_rows = self.con.execute("SELECT person_id, day, time FROM attendance").fetchall()
            self.con.execute("DROP TABLE attendance")
        self.con.execute(
            """
            CREATE TABLE IF NOT EXISTS attendance(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
                person_id INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
                status TEXT NOT NULL DEFAULT 'present' CHECK(status IN ('present','late','absent','excused')),
                time TEXT NOT NULL,
                method TEXT NOT NULL DEFAULT 'face',
                note TEXT NOT NULL DEFAULT '',
                UNIQUE(session_id, person_id))
            """
        )
        sessions: dict[str, int] = {}
        for pid, day, time_ in old_rows:               # one "General attendance" session per old day
            if day not in sessions:
                sessions[day] = self.create_session("General attendance", "Other", day=day, commit=False)
            self.con.execute("INSERT OR IGNORE INTO attendance(session_id, person_id, time) VALUES(?,?,?)",
                             (sessions[day], pid, time_))

    # --- people ---
    def add_person(self, name: str, code: str | None, vecs: list[np.ndarray], replace: bool = False) -> int:
        """Add a person. With replace=True an existing person with the same ID (or same name when no ID)
        is replaced; their attendance history is moved to the new entry."""
        old_id = None
        if replace:
            row = (self.con.execute("SELECT id FROM people WHERE code=?", (code,)).fetchone() if code else
                   self.con.execute("SELECT id FROM people WHERE name=? AND code IS NULL", (name,)).fetchone())
            old_id = row[0] if row else None
        if old_id is not None:
            self.con.execute("UPDATE people SET code=NULL, name=name||' (old)' WHERE id=?", (old_id,))
        cur = self.con.execute("INSERT INTO people(name, code, created) VALUES(?,?,?)",
                               (name, code or None, datetime.now().isoformat(timespec="seconds")))
        pid = cur.lastrowid
        self.con.executemany("INSERT INTO embeddings(person_id, vec) VALUES(?,?)",
                             [(pid, v.astype(np.float32).tobytes()) for v in vecs])
        if old_id is not None:
            self.con.execute("UPDATE attendance SET person_id=? WHERE person_id=?", (pid, old_id))
            self.con.execute("DELETE FROM people WHERE id=?", (old_id,))
        self.con.commit()
        return pid

    def delete_person(self, pid: int) -> None:
        self.con.execute("DELETE FROM people WHERE id=?", (pid,))
        self.con.commit()

    def people(self):
        return self.con.execute(
            "SELECT p.id, p.name, p.code, p.created, COUNT(e.id) FROM people p "
            "LEFT JOIN embeddings e ON e.person_id=p.id GROUP BY p.id ORDER BY p.name"
        ).fetchall()

    def all_embeddings(self) -> list[tuple[int, str, np.ndarray]]:
        rows = self.con.execute(
            "SELECT p.id, p.name, e.vec FROM embeddings e JOIN people p ON p.id=e.person_id"
        ).fetchall()
        return [(pid, name, np.frombuffer(b, np.float32).reshape(1, -1)) for pid, name, b in rows]

    def gallery(self) -> Gallery:
        return Gallery(self.all_embeddings())

    # --- sessions (one lecture / lab / exam / meeting ... on a date) ---
    @staticmethod
    def _session_dict(r) -> dict:
        return dict(id=r[0], title=r[1], kind=r[2], course=r[3], lecturer=r[4], day=r[5], start_time=r[6],
                    notes=r[7], created=r[8])

    SESSION_COLS = "id, title, kind, course, lecturer, day, start_time, notes, created"

    def create_session(self, title: str, kind: str = "Lecture", course: str = "", lecturer: str = "",
                       day: str | None = None, start_time: str = "", notes: str = "", commit: bool = True) -> int:
        day = day or datetime.now().strftime("%Y-%m-%d")
        cur = self.con.execute(
            "INSERT INTO sessions(title, kind, course, lecturer, day, start_time, notes, created) VALUES(?,?,?,?,?,?,?,?)",
            (title, kind, course, lecturer, day, start_time, notes, datetime.now().isoformat(timespec="seconds")))
        if commit:
            self.con.commit()
        return cur.lastrowid

    def update_session(self, sid: int, **fields) -> bool:
        allowed = {"title", "kind", "course", "lecturer", "day", "start_time", "notes"}
        fields = {k: v for k, v in fields.items() if k in allowed and v is not None}
        if fields:
            self.con.execute(f"UPDATE sessions SET {', '.join(f'{k}=?' for k in fields)} WHERE id=?",
                             [*fields.values(), sid])
            self.con.commit()
        return self.get_session(sid) is not None

    def delete_session(self, sid: int) -> None:
        self.con.execute("DELETE FROM sessions WHERE id=?", (sid,))
        self.con.commit()

    def get_session(self, sid: int) -> dict | None:
        r = self.con.execute(f"SELECT {self.SESSION_COLS} FROM sessions WHERE id=?", (sid,)).fetchone()
        return self._session_dict(r) if r else None

    def default_session(self, day: str | None = None) -> int:
        """The catch-all 'General attendance' session for a day (used when no session is chosen)."""
        day = day or datetime.now().strftime("%Y-%m-%d")
        r = self.con.execute("SELECT id FROM sessions WHERE title='General attendance' AND kind='Other' AND day=?",
                             (day,)).fetchone()
        return r[0] if r else self.create_session("General attendance", "Other", day=day)

    def sessions(self, start: str | None = None, end: str | None = None, kind: str | None = None,
                 course: str | None = None) -> list[dict]:
        q = (f"SELECT s.id, s.title, s.kind, s.course, s.lecturer, s.day, s.start_time, s.notes, s.created, "
             "SUM(a.status='present'), SUM(a.status='late'), SUM(a.status='excused'), SUM(a.status='absent') "
             "FROM sessions s LEFT JOIN attendance a ON a.session_id=s.id WHERE 1=1")
        args: list = []
        for clause, val in (("s.day>=?", start), ("s.day<=?", end), ("s.kind=?", kind), ("s.course=?", course)):
            if val:
                q += f" AND {clause}"; args.append(val)
        rows = self.con.execute(q + " GROUP BY s.id ORDER BY s.day DESC, s.start_time DESC, s.id DESC", args).fetchall()
        return [dict(self._session_dict(r), present=r[9] or 0, late=r[10] or 0, excused=r[11] or 0,
                     absent_marked=r[12] or 0) for r in rows]

    def filters(self) -> dict:
        """Distinct kinds and courses already used, to offer as suggestions."""
        kinds = [r[0] for r in self.con.execute("SELECT DISTINCT kind FROM sessions WHERE kind!='' ORDER BY kind")]
        courses = [r[0] for r in self.con.execute("SELECT DISTINCT course FROM sessions WHERE course!='' ORDER BY course")]
        return dict(kinds=kinds, courses=courses)

    # --- attendance ---
    def mark(self, pid: int, session_id: int | None = None, status: str = "present", method: str = "face",
             note: str = "") -> bool:
        """Mark someone for a session (default: today's General attendance). Returns True if this changed
        anything. Face recognition never overrides an existing present/late mark."""
        sid = session_id or self.default_session()
        now = datetime.now().strftime("%H:%M:%S")
        cur = self.con.execute(
            "INSERT OR IGNORE INTO attendance(session_id, person_id, status, time, method, note) VALUES(?,?,?,?,?,?)",
            (sid, pid, status, now, method, note))
        changed = cur.rowcount == 1
        if not changed and method == "face":            # recognized after being marked absent/excused: now present
            cur = self.con.execute(
                "UPDATE attendance SET status=?, time=?, method='face' WHERE session_id=? AND person_id=? "
                "AND status IN ('absent','excused')", (status, now, sid, pid))
            changed = cur.rowcount == 1
        self.con.commit()
        return changed

    def set_status(self, session_id: int, pid: int, status: str, note: str = "") -> None:
        """Manual mark/override by a lecturer (present, late, absent, excused) with an optional reason."""
        now = datetime.now().strftime("%H:%M:%S")
        self.con.execute(
            "INSERT INTO attendance(session_id, person_id, status, time, method, note) VALUES(?,?,?,?, 'manual', ?) "
            "ON CONFLICT(session_id, person_id) DO UPDATE SET status=excluded.status, time=excluded.time, "
            "method='manual', note=excluded.note", (session_id, pid, status, now, note))
        self.con.commit()

    def clear_status(self, session_id: int, pid: int) -> None:
        self.con.execute("DELETE FROM attendance WHERE session_id=? AND person_id=?", (session_id, pid))
        self.con.commit()

    def roster(self, session_id: int) -> list[dict]:
        """Every registered person with their status in this session (status None = not marked yet)."""
        rows = self.con.execute(
            "SELECT p.id, p.name, p.code, a.status, a.time, a.method, a.note FROM people p "
            "LEFT JOIN attendance a ON a.person_id=p.id AND a.session_id=? ORDER BY p.name", (session_id,)).fetchall()
        return [dict(id=r[0], name=r[1], code=r[2], status=r[3], time=r[4], method=r[5], note=r[6] or "")
                for r in rows]

    def records(self, start: str | None = None, end: str | None = None):
        """(day, time, name, code) for everyone present or late, across all sessions."""
        q = ("SELECT s.day, a.time, p.name, p.code FROM attendance a JOIN sessions s ON s.id=a.session_id "
             "JOIN people p ON p.id=a.person_id WHERE a.status IN ('present','late')")
        args: list = []
        if start:
            q += " AND s.day>=?"; args.append(start)
        if end:
            q += " AND s.day<=?"; args.append(end)
        return self.con.execute(q + " ORDER BY s.day DESC, a.time DESC", args).fetchall()

    def log(self, start: str | None = None, end: str | None = None, session_id: int | None = None,
            kind: str | None = None, course: str | None = None) -> list[dict]:
        """Detailed attendance rows (any status) with the session fields, for reports and CSV."""
        q = ("SELECT s.day, s.start_time, s.title, s.kind, s.course, s.lecturer, s.notes, p.name, p.code, "
             "a.status, a.time, a.method, a.note, s.id FROM attendance a JOIN sessions s ON s.id=a.session_id "
             "JOIN people p ON p.id=a.person_id WHERE 1=1")
        args: list = []
        for clause, val in (("s.day>=?", start), ("s.day<=?", end), ("s.id=?", session_id),
                            ("s.kind=?", kind), ("s.course=?", course)):
            if val:
                q += f" AND {clause}"; args.append(val)
        keys = ["day", "start_time", "title", "kind", "course", "lecturer", "session_notes", "name", "code",
                "status", "time", "method", "note", "session_id"]
        return [dict(zip(keys, r)) for r in self.con.execute(q + " ORDER BY s.day DESC, s.start_time DESC, p.name", args)]

    def report(self, start: str | None = None, end: str | None = None, kind: str | None = None,
               course: str | None = None) -> dict:
        """Per-session totals plus per-person attendance rate over the chosen range and filters.

        A person only counts sessions on/after the day they were registered (or ones they have a mark in).
        Rate = (present + late) / (sessions - excused)."""
        sess = self.sessions(start, end, kind, course)
        ids = [x["id"] for x in sess]
        marks: dict[tuple[int, int], str] = {}
        if ids:
            marks = {(r[0], r[1]): r[2] for r in self.con.execute(
                f"SELECT session_id, person_id, status FROM attendance WHERE session_id IN ({','.join('?' * len(ids))})", ids)}
        people = []
        for pid, name, code, created, _n in self.people():
            counts = dict(present=0, late=0, excused=0, absent=0)
            total = 0
            for x in sess:
                st = marks.get((x["id"], pid))
                if st is None and x["day"] < created[:10]:
                    continue                                # not registered yet on that day
                total += 1
                counts[st or "absent"] += 1
            denom = total - counts["excused"]
            people.append(dict(id=pid, name=name, code=code, sessions=total, **counts,
                               rate=round(100 * (counts["present"] + counts["late"]) / denom, 1) if denom > 0 else None))
        return dict(sessions=sess, people=people)


def identify(engine: FaceEngine, gallery: Gallery, bgr: np.ndarray, face: np.ndarray):
    """Match one detected face. Returns (pid, name, score) or (None, 'Unknown', best_score)."""
    if not len(gallery):
        return None, "Unknown", 0.0
    scores = gallery.scores(engine.embed(bgr, face))
    pid = max(scores, key=scores.get)
    if scores[pid] >= COSINE_THRESHOLD:
        return pid, gallery.names[pid], scores[pid]
    return None, "Unknown", scores[pid]


# ---------- training: build many varied samples from a video or photos ----------
def slug(text: str) -> str:
    return re.sub(r"[^\w-]+", "_", text).strip("_") or "person"


def dominant_face(faces: np.ndarray, min_face: int):
    """The subject's face: the largest one, and clearly larger than any other face in the frame."""
    if not len(faces):
        return None
    order = faces[np.argsort(-faces[:, 2])]
    if order[0][2] < min_face or (len(order) > 1 and order[1][2] > 0.6 * order[0][2]):
        return None
    return order[0]


def crop_face(img: np.ndarray, face: np.ndarray, margin: float = 0.25) -> np.ndarray:
    x, y, w, h = face[:4].astype(int)
    m = int(margin * w)
    return img[max(0, y - m):y + h + m, max(0, x - m):x + w + m].copy()


def video_frames(path: str, max_candidates: int = 2500):
    """Yield (frame, progress 0..1), subsampled to about max_candidates frames."""
    cap = cv2.VideoCapture(path)
    if not cap.isOpened():
        raise ValueError(f"Cannot open video: {path}")
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    if not 0 < total < 10_000_000:       # browser recordings often have no usable frame count
        total = 0
    step = max(1, total // max_candidates) if total else 2
    i = 0
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        if i % step == 0:
            yield frame, min(1.0, i / total) if total else min(0.95, i / 1800)
        i += 1
    cap.release()


def _augment(img: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    """Random lighting / blur / rotation / resolution change to simulate other cameras and conditions.

    Works on aligned face images, so the result goes straight to the recognizer (no second detection)."""
    out = cv2.flip(img, 1) if rng.random() < 0.5 else img
    for op in rng.choice(["bright", "dark", "gamma_lo", "gamma_hi", "blur", "rot", "lowres", "noise", "contrast"],
                         size=int(rng.integers(1, 3)), replace=False):
        if op == "bright":
            out = cv2.convertScaleAbs(out, alpha=1.0, beta=float(rng.integers(20, 55)))
        elif op == "dark":
            out = cv2.convertScaleAbs(out, alpha=float(rng.uniform(0.55, 0.85)), beta=0)
        elif op in ("gamma_lo", "gamma_hi"):
            g = rng.uniform(0.55, 0.8) if op == "gamma_lo" else rng.uniform(1.3, 1.8)
            out = cv2.LUT(out, (255 * (np.arange(256) / 255.0) ** g).astype(np.uint8))
        elif op == "blur":
            k = int(rng.choice([3, 5]))
            out = cv2.GaussianBlur(out, (k, k), 0)
        elif op == "rot":
            h, w = out.shape[:2]
            M = cv2.getRotationMatrix2D((w / 2, h / 2), float(rng.uniform(-8, 8)), 1.0)
            out = cv2.warpAffine(out, M, (w, h), borderMode=cv2.BORDER_REFLECT)
        elif op == "lowres":
            h, w = out.shape[:2]
            sc = float(rng.uniform(0.4, 0.7))
            out = cv2.resize(cv2.resize(out, None, fx=sc, fy=sc), (w, h))
        elif op == "noise":
            noisy = out.astype(np.int16) + rng.normal(0, rng.uniform(4, 12), out.shape)
            out = np.clip(noisy, 0, 255).astype(np.uint8)
        elif op == "contrast":
            out = cv2.convertScaleAbs(out, alpha=float(rng.uniform(0.7, 1.35)), beta=0)
    return out


def build_samples(engine: FaceEngine, frames, target: int = 500, min_face: int = 80,
                  dedupe: float = 0.97, augment: bool = True, progress=None):
    """Turn frames (BGR images, or (frame, progress) pairs) into face samples.

    Phase 1 keeps real frames that add variety (pose/expression/lighting): a frame is skipped when its
    embedding is >= `dedupe` similar to one already kept. Phase 2 (if `augment`) fills up to `target` with
    augmented copies of the kept faces. Returns (vectors, crops, stats).
    """
    vecs, crops, units = [], [], []
    aligned = []                              # aligned face of each real sample, the input for augmentation
    seen = multi = noface = 0
    for item in frames:
        frame, frac = item if isinstance(item, tuple) else (item, None)
        seen += 1
        faces = engine.detect(frame)
        f = dominant_face(faces, min_face)
        if f is None:
            multi += len(faces) > 1
            noface += len(faces) <= 1
        else:
            chip = engine.align(frame, f)
            v = engine.embed_aligned(chip)
            u = _unit(v)
            if not units or float(np.max(np.stack(units) @ u)) < dedupe:
                vecs.append(v); units.append(u); crops.append(crop_face(frame, f)); aligned.append(chip)
        if progress and frac is not None:
            progress(0.7 * frac, f"Scanning video... {len(vecs)} distinct faces found")
        if len(vecs) >= target:
            break
    real = len(vecs)

    aug = 0
    if augment and real >= 1 and len(vecs) < target:
        rng = np.random.default_rng(0)
        attempts, max_attempts = 0, 6 * target
        while len(vecs) < target and attempts < max_attempts:
            j = attempts % real
            attempts += 1
            img = _augment(aligned[j], rng)
            v = engine.embed_aligned(img)
            u = _unit(v)
            if float(units[j] @ u) >= 0.6:    # keep only copies that still look like the source
                vecs.append(v); units.append(u); crops.append(img); aug += 1
            if progress and attempts % 10 == 0:
                progress(0.7 + 0.3 * min(1.0, len(vecs) / target), f"Augmenting... {len(vecs)}/{target} samples")
    if progress:
        progress(1.0, "Done")
    return vecs, crops, dict(frames_scanned=seen, real=real, augmented=aug, skipped_multi=multi, skipped_no_face=noface)


def save_crops(name_or_code: str, crops: list[np.ndarray]) -> Path:
    folder = FACES_DIR / slug(name_or_code)
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.glob("*.jpg"):
        old.unlink()
    for n, c in enumerate(crops, 1):
        cv2.imwrite(str(folder / f"{n:03d}.jpg"), c)
    return folder


def train_person(engine: FaceEngine, store: Store, name: str, code: str | None, frames,
                 target: int = 500, min_face: int = 80, augment: bool = True, progress=None):
    """Build samples from frames and register (or replace) the person. Returns a stats dict."""
    vecs, crops, stats = build_samples(engine, frames, target, min_face, augment=augment, progress=progress)
    if len(vecs) < 3:
        raise ValueError(f"Only {len(vecs)} usable face sample(s); need at least 3. "
                         "Use a brighter, closer video/photos with a single clear face.")
    store.add_person(name, code, vecs, replace=True)
    stats["saved"] = len(vecs)
    stats["folder"] = str(save_crops(code or name, crops))
    return stats


# ---------- whole-class (group photo) attendance ----------
MIN_FACE = 40       # faces narrower than this (px) are too small to recognize reliably
MAX_SIDE = 3000     # downscale huge photos for speed


def process_group(engine: FaceEngine, store: Store, bgr: np.ndarray, mark: bool = True,
                  session_id: int | None = None):
    """Recognize every face in one photo and mark all matched people present at once.

    session_id: the session to mark in (default: today's General attendance).
    Returns (bgr_used, results, newly_marked_names, already_marked_names).
    Each result: dict(box, status in match|unknown|small|duplicate, pid, name, score).
    """
    h0, w0 = bgr.shape[:2]
    if max(h0, w0) > MAX_SIDE:
        k = MAX_SIDE / max(h0, w0)
        bgr = cv2.resize(bgr, None, fx=k, fy=k, interpolation=cv2.INTER_AREA)
    gallery = store.gallery()
    results = []
    for f in engine.detect(bgr):
        x, y, w, h = f[:4].astype(int)
        if w < MIN_FACE:
            results.append(dict(box=(x, y, w, h), status="small", pid=None, name="too small", score=0.0))
            continue
        pid, name, score = identify(engine, gallery, bgr, f)
        results.append(dict(box=(x, y, w, h), status="match" if pid else "unknown",
                            pid=pid, name=name, score=score))
    best: dict[int, dict] = {}
    for r in results:  # one person can only be in the photo once: keep the best-scoring face
        if r["status"] == "match" and (r["pid"] not in best or r["score"] > best[r["pid"]]["score"]):
            best[r["pid"]] = r
    for r in results:
        if r["status"] == "match" and best[r["pid"]] is not r:
            r["status"] = "duplicate"
    newly, already = [], []
    if mark:
        for pid, r in best.items():
            (newly if store.mark(pid, session_id) else already).append(r["name"])
    else:
        newly = [r["name"] for r in best.values()]
    return bgr, results, sorted(newly), sorted(already)


def annotate(bgr: np.ndarray, results) -> np.ndarray:
    out = bgr.copy()
    t = max(2, out.shape[1] // 600)
    colors = {"match": (0, 200, 0), "unknown": (0, 0, 220), "small": (160, 160, 160), "duplicate": (0, 165, 255)}
    for r in results:
        x, y, w, h = r["box"]
        c = colors[r["status"]]
        cv2.rectangle(out, (x, y), (x + w, y + h), c, t)
        label = r["name"] if r["status"] in ("match", "duplicate") else r["status"].capitalize()
        cv2.putText(out, label, (x, max(y - 6, 14)), cv2.FONT_HERSHEY_SIMPLEX,
                    max(0.5, w / 160), c, t)
    return out
