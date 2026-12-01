"""Real-time webcam attendance. Press Q to quit."""
import cv2

from core import FaceEngine, Store, identify

engine, store = FaceEngine(), Store()
gallery = store.gallery()
if not gallery:
    raise SystemExit("No registered people yet. Register faces in the app first (streamlit run app.py).")

cap = cv2.VideoCapture(0)
banner, banner_until = "", 0.0
tick = cv2.getTickCount
freq = cv2.getTickFrequency()

while True:
    ok, frame = cap.read()
    if not ok:
        break
    for face in engine.detect(frame):
        x, y, w, h = face[:4].astype(int)
        pid, name, score = identify(engine, gallery, frame, face)
        color = (0, 200, 0) if pid else (0, 0, 220)
        if pid and store.mark(pid):
            banner, banner_until = f"{name} marked present", tick() / freq + 3
        cv2.rectangle(frame, (x, y), (x + w, y + h), color, 2)
        cv2.putText(frame, f"{name} {score:.2f}", (x, max(y - 8, 15)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.6, color, 2)
    if tick() / freq < banner_until:
        cv2.putText(frame, banner, (10, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 200, 0), 2)
    cv2.imshow("Attendance (Q to quit)", frame)
    if cv2.waitKey(1) & 0xFF in (ord("q"), ord("Q")):
        break

cap.release()
cv2.destroyAllWindows()
