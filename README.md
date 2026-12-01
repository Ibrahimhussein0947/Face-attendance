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
pip install -r requirements.txt
python download_models.py      # downloads the two ONNX models (~40 MB) into ./models
streamlit run app.py
```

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
