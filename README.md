# Face-attendance

Face recognition attendance system. Photograph a whole class once and everyone recognized is marked present.
Built with OpenCV (YuNet face detector + SFace recognizer), SQLite and Streamlit.

## Features
- **Class attendance:** upload a group photo or use the camera; all registered faces are marked present at once.
- **Train from video or photos:** builds up to 500+ varied face samples per person (real distinct frames, plus
  lighting/blur/rotation variations when needed).
- **Records:** attendance log, per-day chart, absent list, CSV export.
- **Live webcam mode:** `python live.py`.
- Responsive light/dark UI.

## Setup
```
pip install -r requirements-live.txt   # use requirements.txt on servers (headless OpenCV)
python download_models.py      # downloads the two ONNX models (~40 MB) into ./models
streamlit run app.py
```

## Deploy on Railway
1. New project -> **Deploy from GitHub repo** -> pick this repo (the `Dockerfile` is detected automatically).
2. **Variables:** `APP_PASSWORD` = a strong password (required; the app stays locked without it).
3. **Volume:** add a volume to the service and mount it at `/data`. The database and face crops are stored there
   (`DATA_DIR=/data`); without a volume they are lost on every redeploy.
4. **Settings -> Networking -> Generate domain.** The domain is HTTPS, so browser camera capture works.

Local data is not uploaded: people must be trained again on the deployed app.

## Command line
```
python enroll_video.py video.mp4 "Full Name" --code "ID" --target 500
python live.py                 # real-time webcam attendance, press Q to quit
```

## Privacy
Face samples (`attendance.db`) and face crops (`faces/`) identify real people and are deliberately **not**
committed to git. Keep them private and get consent from everyone you enroll.

## Notes
- No liveness check: a printed photo of a person can fool it.
- Match threshold is `COSINE_THRESHOLD` in `core.py` (0.5). Raise it for fewer false matches.
