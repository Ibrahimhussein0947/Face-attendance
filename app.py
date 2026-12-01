import hmac
import itertools
import os
import tempfile
from datetime import date
from pathlib import Path

import cv2
import numpy as np
import pandas as pd
import streamlit as st

from core import (FACES_DIR, FaceEngine, Store, annotate, download_models, models_present, process_group,
                  slug, train_person, video_frames)

st.set_page_config(page_title="Face attendance", page_icon=":material/face:", layout="wide",
                   initial_sidebar_state="auto")

def require_password():
    """Optional password gate. Set APP_PASSWORD to enable; on Railway it is required."""
    password = os.environ.get("APP_PASSWORD")
    if not password:
        if os.environ.get("RAILWAY_ENVIRONMENT"):
            st.title(":material/lock: Face attendance")
            st.error("Set the APP_PASSWORD variable in Railway, then redeploy. The app stays locked until then "
                     "because it handles face data.", title="Not configured", icon=":material/lock:")
            st.stop()
        return
    if st.session_state.get("authed"):
        return
    _, mid, _ = st.columns([1, 2, 1])
    with mid:
        st.title(":material/lock: Face attendance")
        with st.form("login", border=True):
            entered = st.text_input("Password", type="password")
            if st.form_submit_button("Sign in", type="primary", width="stretch"):
                if hmac.compare_digest(entered.encode(), password.encode()):
                    st.session_state["authed"] = True
                    st.rerun()
                st.error("Wrong password.", icon=":material/error:")
    st.stop()


require_password()

if not models_present():
    st.title(":material/face: Face attendance")
    st.warning("The face models (about 40 MB, from the OpenCV model zoo on GitHub) are not downloaded yet.",
               title="First-time setup", icon=":material/download:")
    if st.button("Download models", type="primary", icon=":material/download:"):
        with st.spinner("Downloading..."):
            download_models()
        st.rerun()
    st.stop()


@st.cache_resource
def get_engine():
    return FaceEngine()


@st.cache_resource
def get_store():
    return Store()


engine, store = get_engine(), get_store()


def to_bgr(file) -> np.ndarray:
    return cv2.imdecode(np.frombuffer(file.getvalue(), np.uint8), cv2.IMREAD_COLOR)


def badges(names, color="green") -> str:
    return " ".join(f":{color}-badge[{n}]" for n in names) if names else "_nobody_"


def today_status():
    today = date.today().isoformat()
    people = store.people()
    present = {r[2] for r in store.records(today, today)}
    absent = [p[1] for p in people if p[1] not in present]
    return people, sorted(present), absent


# Header and summary are filled in at the end of the script, so they reflect actions taken on this run.
header = st.container()
summary = st.container()

tab_att, tab_reg, tab_rec, tab_people = st.tabs([
    ":material/groups: Take attendance",
    ":material/model_training: Train a person",
    ":material/table_chart: Records",
    ":material/badge: People",
])

# ------------------------------------------------------------------ attendance
with tab_att:
    with st.container(border=True):
        st.subheader("Class attendance")
        st.caption("Photograph the whole class, or upload a group photo. Everyone recognized is marked present at "
                   "once. For a big class use a high-resolution photo taken from the front, with faces at least "
                   "40 px wide.")
        src = st.segmented_control("Source", ["Upload photo", "Camera"], default="Upload photo", key="att_src",
                                   label_visibility="collapsed")
        if src == "Camera":
            shot = st.camera_input("Class photo", key="att_cam", label_visibility="collapsed")
        else:
            shot = st.file_uploader("Class photo", type=["jpg", "jpeg", "png", "webp"], key="att_up",
                                    label_visibility="collapsed")

    if shot:
        if not store.people():
            st.error("Nobody is registered yet. Train at least one person first.", icon=":material/person_off:")
        else:
            with st.spinner("Recognizing faces..."):
                img, results, newly, already = process_group(engine, store, to_bgr(shot))
            if not results:
                st.error("No faces detected in this photo.", icon=":material/no_photography:")
            else:
                count = lambda s_: sum(r["status"] == s_ for r in results)
                with st.grid(4):
                    st.metric("Faces found", len(results), icon=":material/face:", border=True)
                    st.metric("Marked present now", len(newly), icon=":material/check_circle:", border=True)
                    st.metric("Already marked", len(already), icon=":material/history:", border=True)
                    st.metric("Unknown / too small", count("unknown") + count("small"),
                              icon=":material/help:", border=True)
                with st.container(border=True):
                    st.image(cv2.cvtColor(annotate(img, results), cv2.COLOR_BGR2RGB), width="stretch",
                             alt="Class photo with a box around every detected face. Green is recognized, "
                                 "red is unknown, grey is too small.")
                    st.caption(":green-badge[recognized] :red-badge[unknown] :gray-badge[too small] "
                               ":orange-badge[duplicate]")
                if newly:
                    st.success(badges(newly), title=f"Marked present ({len(newly)})",
                               icon=":material/check_circle:")
                if already:
                    st.info(badges(already, "blue"), title=f"Already marked today ({len(already)})",
                            icon=":material/history:")
                if count("unknown"):
                    st.warning(f"{count('unknown')} face(s) not recognized. They are not registered or the photo "
                               "quality is low.", icon=":material/help:")
                if count("small"):
                    st.warning(f"{count('small')} face(s) too small to recognize. Move closer or use a "
                               "higher-resolution photo.", icon=":material/zoom_in:")
                _, _, absent_now = today_status()
                if absent_now:
                    st.error(badges(absent_now, "red"), title=f"Still absent today ({len(absent_now)})",
                             icon=":material/person_off:")
                else:
                    st.success("Everyone registered is present.", icon=":material/celebration:")

# ------------------------------------------------------------------ training
with tab_reg:
    form_col, help_col = st.columns([3, 2], gap="large")
    with form_col:
        with st.container(border=True):
            st.subheader("Train a person")
            name = st.text_input("Full name", placeholder="e.g. Ibrahim Hussein")
            code = st.text_input("ID / roll number (optional)", placeholder="e.g. ugr/54226/16",
                                 help="Using an ID that already exists replaces that person's samples.")
            vid = st.file_uploader("Video of the person", type=["mp4", "mov", "avi", "mkv", "webm"], key="reg_vid")
            ups = st.file_uploader("...and/or photos", type=["jpg", "jpeg", "png", "webp"],
                                   accept_multiple_files=True, key="reg_up")
            with st.expander("Or take a photo with the camera", icon=":material/photo_camera:"):
                cam = st.camera_input("Capture", key="reg_cam", label_visibility="collapsed")
            target = st.slider("Samples to build", 50, 1000, 500, 50)
            augment = st.toggle("Add lighting, blur and rotation variations to reach the target", value=True)
            go = st.button("Train", type="primary", icon=":material/model_training:", width="stretch")
    with help_col:
        with st.container(border=True):
            st.subheader("How to get the best result")
            st.markdown(
                "- :material/videocam: **1-2 minute video**, face filling most of the frame\n"
                "- :material/360: Slowly **turn the head** left, right, up and down\n"
                "- :material/mood: Change **expression**: smile, neutral, talk\n"
                "- :material/light_mode: Move between **light and shade**\n"
                "- :material/person: **One person** only in the video\n"
                "- :material/hourglass_top: A video takes about 2-3 minutes to train"
            )
            st.caption("The app keeps only frames that look different from each other, then adds variations until "
                       "it reaches the target. Face crops are saved in the `faces` folder.")

    if go:
        photos = ([cam] if cam else []) + list(ups or [])
        if not name.strip():
            st.error("Enter a name.", icon=":material/badge:")
        elif not vid and not photos:
            st.error("Provide a video or at least one photo.", icon=":material/upload_file:")
        else:
            bar = st.progress(0.0, text="Starting...")
            tmp = None
            try:
                sources = []
                if vid:
                    with tempfile.NamedTemporaryFile(delete=False, suffix=Path(vid.name).suffix) as t:
                        t.write(vid.getvalue())
                        tmp = t.name
                    sources.append(video_frames(tmp))
                sources.append(to_bgr(f) for f in photos)
                stats = train_person(engine, store, name.strip(), code.strip() or None, itertools.chain(*sources),
                                     target=target, augment=augment,
                                     progress=lambda frac, msg: bar.progress(min(1.0, frac), text=msg))
                bar.empty()
                st.success(f"{stats['saved']} samples: {stats['real']} from real frames and {stats['augmented']} "
                           "variations.", title=f"Trained {name.strip()}", icon=":material/check_circle:")
                st.caption(f"Scanned {stats['frames_scanned']} frames/photos, skipped {stats['skipped_multi']} with "
                           f"several faces and {stats['skipped_no_face']} with no clear face. "
                           f"Crops saved in {stats['folder']}")
                if stats["saved"] < target:
                    st.info("Fewer than the target were possible. Use a longer video with more head movement and "
                            "lighting variety, or turn on variations.", icon=":material/info:")
            except Exception as e:
                bar.empty()
                st.error(str(e), icon=":material/error:")
            finally:
                if tmp:
                    Path(tmp).unlink(missing_ok=True)

# ------------------------------------------------------------------ records
with tab_rec:
    with st.container(horizontal=True, vertical_alignment="bottom"):
        start = st.date_input("From", value=date.today().replace(day=1))
        end = st.date_input("To", value=date.today())
        rows = store.records(start.isoformat(), end.isoformat())
        df = pd.DataFrame(rows, columns=["Date", "Time", "Name", "ID"])
        st.download_button("Download CSV", df.to_csv(index=False), "attendance.csv", "text/csv",
                           icon=":material/download:", disabled=df.empty)
    if df.empty:
        st.info("No attendance records in this date range.", icon=":material/event_busy:")
    else:
        daily = df.groupby("Date").size().rename("Present")
        with st.grid(2, gap="medium"):
            with st.container(border=True):
                st.markdown("**Attendance log**")
                st.dataframe(df, hide_index=True, height=320, alt="Attendance records table")
            with st.container(border=True):
                st.markdown("**People present per day**")
                st.bar_chart(daily, height=320, alt="Bar chart of the number of people present each day")
    _, _, absent_today = today_status()
    with st.container(border=True):
        st.markdown(f"**Absent today** ({len(absent_today)})")
        st.markdown(badges(absent_today, "red"))

# ------------------------------------------------------------------ people
with tab_people:
    people_now = store.people()
    if not people_now:
        st.info("Nobody is registered yet. Use the **Train a person** tab.", icon=":material/person_add:")
    with st.grid(3, gap="medium"):
        for pid, pname, pcode, created, n_samples in people_now:
            with st.container(border=True):
                thumb = next(iter(sorted((FACES_DIR / slug(pcode or pname)).glob("*.jpg"))), None)
                img_col, text_col = st.columns([1, 2], vertical_alignment="center", gap="small")
                if thumb:
                    img_col.image(str(thumb), width="stretch", alt=f"Face of {pname}")
                else:
                    img_col.markdown(":material/account_circle:")
                text_col.markdown(f"**{pname}**")
                text_col.caption(pcode or "No ID")
                text_col.markdown(f":blue-badge[{n_samples} samples] :gray-badge[{created[:10]}]")
                with st.popover("Delete", icon=":material/delete:", width="stretch"):
                    st.write(f"Delete **{pname}** and all their attendance records?")
                    if st.button("Yes, delete", key=f"del{pid}", type="primary"):
                        store.delete_person(pid)
                        st.rerun()

# ------------------------------------------------------------------ header + summary (top of page)
people_all, present_names, absent_names = today_status()
with header:
    st.title(":material/face: Face attendance")
    st.caption("Recognize a whole class from one photo and track attendance automatically.")
with summary:
    with st.grid(4):
        st.metric("Registered", len(people_all), icon=":material/groups:", border=True)
        st.metric("Present today", len(present_names), icon=":material/check_circle:", border=True)
        st.metric("Absent today", len(absent_names), icon=":material/person_off:", border=True)
        st.metric("Face samples", sum(p[4] for p in people_all), icon=":material/dataset:", border=True)

with st.sidebar:
    st.markdown("### :material/face: Face attendance")
    st.caption(date.today().strftime("%A, %d %B %Y"))
    st.markdown("**Present today**")
    st.markdown(badges(present_names, "green"))
    st.markdown("**Absent today**")
    st.markdown(badges(absent_names, "red"))
    st.divider()
    st.caption("Tip: switch light/dark in the top-right menu, Settings.")
