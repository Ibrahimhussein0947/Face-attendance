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

    def embed(self, bgr: np.ndarray, face: np.ndarray) -> np.ndarray:
        aligned = self.recognizer.alignCrop(bgr, face)
        return self.recognizer.feature(aligned).astype(np.float32)  # shape (1, 128)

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
            CREATE TABLE IF NOT EXISTS attendance(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                person_id INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
                day TEXT NOT NULL,
                time TEXT NOT NULL,
                UNIQUE(person_id, day));
            """
        )
        self.con.commit()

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

    # --- attendance ---
    def mark(self, pid: int) -> bool:
        """Mark present for today. Returns True if newly marked, False if already marked."""
        now = datetime.now()
        cur = self.con.execute(
            "INSERT OR IGNORE INTO attendance(person_id, day, time) VALUES(?,?,?)",
            (pid, now.strftime("%Y-%m-%d"), now.strftime("%H:%M:%S")),
        )
        self.con.commit()
        return cur.rowcount == 1

    def records(self, start: str | None = None, end: str | None = None):
        q = ("SELECT a.day, a.time, p.name, p.code FROM attendance a "
             "JOIN people p ON p.id=a.person_id WHERE 1=1")
        args: list = []
        if start:
            q += " AND a.day>=?"; args.append(start)
        if end:
            q += " AND a.day<=?"; args.append(end)
        return self.con.execute(q + " ORDER BY a.day DESC, a.time DESC", args).fetchall()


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
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) or 1
    step = max(1, total // max_candidates)
    i = 0
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        if i % step == 0:
            yield frame, min(1.0, i / total)
        i += 1
    cap.release()


def _augment(img: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    """Random lighting / blur / rotation / resolution change to simulate other cameras and conditions."""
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
            k = int(rng.choice([3, 5, 7]))
            out = cv2.GaussianBlur(out, (k, k), 0)
        elif op == "rot":
            h, w = out.shape[:2]
            M = cv2.getRotationMatrix2D((w / 2, h / 2), float(rng.uniform(-12, 12)), 1.0)
            out = cv2.warpAffine(out, M, (w, h), borderMode=cv2.BORDER_REFLECT)
        elif op == "lowres":
            h, w = out.shape[:2]
            sc = float(rng.uniform(0.35, 0.6))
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
            v = engine.embed(frame, f)
            u = _unit(v)
            if not units or float(np.max(np.stack(units) @ u)) < dedupe:
                vecs.append(v); units.append(u); crops.append(crop_face(frame, f))
        if progress and frac is not None:
            progress(0.7 * frac, f"Scanning video... {len(vecs)} distinct faces found")
        if len(vecs) >= target:
            break
    real = len(vecs)

    aug = 0
    if augment and real >= 1 and len(vecs) < target:
        rng = np.random.default_rng(0)
        sources = [cv2.copyMakeBorder(c, 20, 20, 20, 20, cv2.BORDER_REFLECT) for c in crops[:real]]
        src_units = units[:real]
        attempts, max_attempts = 0, 6 * target
        while len(vecs) < target and attempts < max_attempts:
            j = attempts % real
            attempts += 1
            img = _augment(sources[j], rng)
            f = dominant_face(engine.detect(img), 40)
            if f is None:
                continue
            v = engine.embed(img, f)
            u = _unit(v)
            if float(src_units[j] @ u) < 0.6:  # no longer looks like the source: discard
                continue
            vecs.append(v); units.append(u); crops.append(crop_face(img, f)); aug += 1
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


def process_group(engine: FaceEngine, store: Store, bgr: np.ndarray, mark: bool = True):
    """Recognize every face in one photo and mark all matched people present at once.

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
            (newly if store.mark(pid) else already).append(r["name"])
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
