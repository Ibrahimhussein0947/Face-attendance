# Face-attendance

Face recognition attendance system. Photograph a whole class once and everyone recognized is marked present.
Built with OpenCV (YuNet face detector + SFace recognizer) and SQLite.

There are two ways to use it:

| | Web app (deployed) | Local app |
|---|---|---|
| Interface | Static site in `frontend/` | Streamlit, `app.py` |
| Backend | REST API, `api.py` | runs inside Streamlit |
| Attendance sessions, manual status, reports | yes | no (daily attendance only) |
| Hosting | Netlify (site) + Fly.io (API) | your computer |

## Features
- **Sessions:** a lecture, lab, exam, meeting or any other event on any date (past dates too), with course,
  lecturer, start time and a reason or notes.
- **Class attendance by photo or camera:** every registered face in the picture is marked present at once.
- **Manual roster:** present, late, absent or excused, with a note.
- **Reports:** today, yesterday, this week, last week, this month, last month or custom dates; filter by type and
  course; attendance rate per person; CSV export.
- **Training from video or photos:** builds up to 500+ face samples per person (distinct real frames, plus
  lighting/blur/rotation variations when needed).
- Responsive light/dark interface.

## Run the web app locally
```
pip install -r requirements-api.txt
python download_models.py                 # two ONNX models (~40 MB) into ./models
```
Start the API (PowerShell). Choose your own admin key:
```
$env:ADMIN_KEY = "choose-a-long-random-key"
python -m uvicorn api:app --port 8000
```
In a second terminal, serve the site and open http://localhost:8080:
```
python -m http.server 8080 --directory frontend
```
On first visit the site asks you to set up an admin account: enter the admin key once, then choose your own
username and password.

## Install as an app (PWA)
Open the deployed site and press **Install app**.
- Android, Windows, macOS (Chrome or Edge): confirm the browser's install window.
- iPhone or iPad: open the site in Safari, tap **Share**, then **Add to Home Screen**.

The app screen opens without a connection, but signing in, attendance and reports need the internet. Only the
site's own files are cached on the device, never attendance or face data. After changing the list of site files,
bump `CACHE` in `frontend/sw.js`.

## Training with the camera
In **Train a person**, press **Open camera** to record a guided video (5 to 60 seconds, on-screen instructions) or
take photos, then press **Train**. Camera access needs HTTPS (the deployed site) or localhost.

## Extra fields for people
Admins can add any field when training or editing a person (department, year, section, phone, ...). Ticking
**for everyone** offers the field for every person. Values appear on the People cards and as columns in the
detailed CSV export. Retraining someone keeps their fields. Only collect what you actually need.

## Accounts
| Role | Can do |
|---|---|
| Admin | Everything, including training faces, deleting people and managing user accounts |
| Lecturer | Create and edit sessions, take and correct attendance, see reports and people |

Admins add lecturers in the **Users** tab. Sign-ins last 12 hours, and repeated wrong passwords are blocked for a
few minutes. If the admin password is lost, use **First time, or forgot the admin password?** on the sign-in page
with the admin key and the same username.

## Run the Streamlit app or the live webcam
```
pip install -r requirements-live.txt
python download_models.py
streamlit run app.py
python live.py                            # real-time webcam attendance, press Q to quit
```
Set `APP_PASSWORD` to put a password on the Streamlit app.

## Train from the command line
```
python enroll_video.py video.mp4 "Full Name" --code "ID" --target 500
```

## API settings

| Variable | Meaning |
|---|---|
| `ADMIN_KEY` | Setup and recovery secret, only used to create or reset an admin account. Keep it private. |
| `FRONTEND_ORIGINS` | Comma-separated site addresses allowed to call the API from a browser. Defaults to localhost. |
| `DATA_DIR` | Folder for the database and face crops. On a server this must be a persistent volume. |

`GET /health` needs no key.

## Deploy the API on Fly.io
You need a Fly.io account and [flyctl](https://fly.io/docs/flyctl/install/). Fly is a paid service.

1. In `fly.toml`, change `app` to your own unique name.
2. Create the app, its data volume and the admin key:
```
fly auth login
fly apps create YOUR-APP
fly volumes create data --size 3 --region fra --app YOUR-APP
fly secrets set ADMIN_KEY="choose-a-long-random-key" --app YOUR-APP
```
3. Deploy. Keep it to one machine: the volume and the training progress belong to a single machine.
```
fly deploy --ha=false
```
4. Check `https://YOUR-APP.fly.dev/health`.

`Dockerfile.api` is the API image. `railway.json` builds the same image if you prefer Railway (set the same
variables and mount a volume at `/data`). The other `Dockerfile` builds the Streamlit app.

## Deploy the site on Netlify
1. Put your API address in `frontend/config.js`, and the same address in the `connect-src` list in
   `frontend/_headers`.
2. Upload the folder:
```
netlify login
netlify deploy --prod --dir=frontend --no-build
```
Or drag the `frontend` folder onto https://app.netlify.com/drop.

3. Allow your site to call the API:
```
fly secrets set FRONTEND_ORIGINS="https://YOUR-SITE.netlify.app" --app YOUR-APP
```

Pushing to GitHub does not redeploy either part by itself. Run the deploy commands again after changes.

Local data is not uploaded: people must be trained again on a deployed server.

## Upgrading an older database
Databases from the earlier one-record-per-day version are converted automatically the first time they are
opened: each old day becomes a "General attendance" session. Back up `attendance.db` first.

## Privacy
Face samples (`attendance.db`) and face crops (`faces/`) identify real people and are deliberately **not**
committed to git. Get consent from everyone you enroll, keep the admin key secret (it gives full access to the
data), and delete people who ask to be removed.

## Notes
- No liveness check: a printed photo of a person can fool it.
- Match threshold is `COSINE_THRESHOLD` in `core.py` (0.5). Raise it for fewer false matches.
