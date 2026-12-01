"use strict";
const API = ((window.APP_CONFIG || {}).API_URL || "").replace(/\/$/, "");
let KEY = sessionStorage.getItem("adminKey") || "";

const $ = (sel, root = document) => root.querySelector(sel);

// Build DOM safely: text is always inserted as text, never as HTML (names come from users).
function h(tag, attrs = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (v !== false && v != null) el.setAttribute(k, v);
  }
  for (const kid of kids.flat()) {
    if (kid == null || kid === false) continue;
    el.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
  }
  return el;
}
const badges = (names, color) =>
  h("div", { class: "badges" }, names.length ? names.map(n => h("span", { class: `badge ${color}` }, n))
                                              : h("span", { class: "muted" }, "nobody"));

function toast(msg, bad = false) {
  const t = h("div", { class: bad ? "bad" : "" }, msg);
  $("#toast").append(t);
  setTimeout(() => t.remove(), 4500);
}

// ------------------------------------------------------------------ api
async function api(path, opts = {}) {
  const res = await fetch(API + path, { ...opts, headers: { ...(opts.headers || {}), Authorization: "Bearer " + KEY } });
  if (res.status === 401) { signOut(); throw new Error("Invalid key"); }
  if (!res.ok) {
    let msg = res.statusText;
    try { const body = await res.json(); msg = typeof body.detail === "string" ? body.detail : msg; } catch { /* keep default */ }
    throw new Error(msg);
  }
  return res;
}
const getJson = async (path) => (await api(path)).json();

// ------------------------------------------------------------------ sign in / out
function showLogin() { $("#app").hidden = true; $("#login").hidden = false; $("#key").focus(); }
function signOut() { KEY = ""; sessionStorage.removeItem("adminKey"); stopCamera(); showLogin(); }

async function enter() {
  await refreshSummary();            // throws on a wrong key
  $("#login").hidden = true;
  $("#app").hidden = false;
}

$("#login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const err = $("#login-error");
  err.hidden = true;
  KEY = $("#key").value;
  try {
    await enter();
    sessionStorage.setItem("adminKey", KEY);
    $("#key").value = "";
  } catch (ex) {
    KEY = "";
    err.textContent = ex.message === "Failed to fetch" ? "Cannot reach the server." : ex.message;
    err.hidden = false;
  }
});
$("#logout").addEventListener("click", signOut);

// ------------------------------------------------------------------ summary
let lastSummary = null;
async function refreshSummary() {
  const s = await getJson("/api/summary");
  lastSummary = s;
  $("#s-reg").textContent = s.registered;
  $("#s-present").textContent = s.present.length;
  $("#s-absent").textContent = s.absent.length;
  $("#s-samples").textContent = s.samples;
  return s;
}

// ------------------------------------------------------------------ tabs
const loaders = { rec: loadRecords, people: loadPeople };
document.querySelectorAll(".tabs button").forEach(btn => btn.addEventListener("click", () => {
  const name = btn.dataset.tab;
  document.querySelectorAll(".tabs button").forEach(b => b.setAttribute("aria-selected", String(b === btn)));
  document.querySelectorAll(".panel").forEach(p => { p.hidden = p.id !== "tab-" + name; });
  if (name !== "att") stopCamera();
  if (loaders[name]) loaders[name]().catch(e => toast(e.message, true));
}));

// ------------------------------------------------------------------ attendance
let stream = null, facing = "user";

function stopCamera() {
  if (stream) stream.getTracks().forEach(t => t.stop());
  stream = null;
  $("#cam").srcObject = null;
}
async function startCamera() {
  stopCamera();
  try {
    stream = await navigator.mediaDevices.getUserMedia({
      video: { facingMode: facing, width: { ideal: 1920 }, height: { ideal: 1080 } }, audio: false });
    $("#cam").srcObject = stream;
    await $("#cam").play();
  } catch (e) {
    toast("Camera unavailable: " + e.message, true);
    setSource("upload");
  }
}
function setSource(which) {
  $("#src-upload").classList.toggle("on", which === "upload");
  $("#src-camera").classList.toggle("on", which === "camera");
  $("#upload-box").hidden = which !== "upload";
  $("#camera-box").hidden = which !== "camera";
  if (which === "camera") startCamera(); else stopCamera();
}
$("#src-upload").addEventListener("click", () => setSource("upload"));
$("#src-camera").addEventListener("click", () => setSource("camera"));
$("#cam-flip").addEventListener("click", () => { facing = facing === "user" ? "environment" : "user"; startCamera(); });
$("#cam-capture").addEventListener("click", () => {
  const v = $("#cam");
  if (!v.videoWidth) return toast("Camera is not ready yet", true);
  const c = document.createElement("canvas");
  c.width = v.videoWidth; c.height = v.videoHeight;
  c.getContext("2d").drawImage(v, 0, 0);
  c.toBlob(b => submitAttendance(b, "capture.jpg"), "image/jpeg", 0.92);
});
$("#att-file").addEventListener("change", (e) => {
  const f = e.target.files[0];
  if (f) submitAttendance(f, f.name).finally(() => { e.target.value = ""; });
});

async function submitAttendance(blob, name) {
  const busy = $("#att-busy");
  busy.hidden = false;
  try {
    const fd = new FormData();
    fd.append("file", blob, name);
    const r = await (await api("/api/attendance", { method: "POST", body: fd })).json();
    renderAttendance(r);
    refreshSummary().catch(() => {});
  } catch (e) {
    toast(e.message, true);
  } finally {
    busy.hidden = true;
  }
}

function metric(label, value) { return h("div", { class: "card" }, h("span", { class: "muted" }, label), h("strong", {}, value)); }
function alertBox(color, title, content) { return h("div", { class: `alert ${color}` }, h("strong", {}, title), content); }

function renderAttendance(r) {
  const out = $("#att-result");
  if (!r.faces) {
    out.replaceChildren(alertBox("red", "No faces detected in this photo.", ""));
    return;
  }
  const parts = [
    h("div", { class: "metrics" },
      metric("Faces found", r.faces), metric("Marked present now", r.newly.length),
      metric("Already marked", r.already.length), metric("Unknown / too small", r.unknown + r.small)),
  ];
  if (r.image) {
    parts.push(h("div", { class: "card" },
      h("img", { class: "shot", src: r.image, alt: "Class photo with a box around every detected face. Green is recognized, red is unknown, grey is too small." }),
      h("div", { class: "legend badges" },
        h("span", { class: "badge green" }, "recognized"), h("span", { class: "badge red" }, "unknown"),
        h("span", { class: "badge" }, "too small"), h("span", { class: "badge orange" }, "duplicate"))));
  }
  if (r.newly.length) parts.push(alertBox("green", `Marked present (${r.newly.length})`, badges(r.newly, "green")));
  if (r.already.length) parts.push(alertBox("blue", `Already marked today (${r.already.length})`, badges(r.already, "blue")));
  if (r.unknown) parts.push(alertBox("orange", `${r.unknown} face(s) not recognized`, "They are not registered, or the photo quality is low."));
  if (r.small) parts.push(alertBox("orange", `${r.small} face(s) too small`, "Move closer or use a higher-resolution photo."));
  parts.push(r.absent.length ? alertBox("red", `Still absent today (${r.absent.length})`, badges(r.absent, "red"))
                             : alertBox("green", "Everyone registered is present.", ""));
  out.replaceChildren(...parts);
}

// ------------------------------------------------------------------ training
$("#t-target").addEventListener("input", e => { $("#t-target-v").textContent = e.target.value; });

$("#train-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const video = $("#t-video").files[0], photos = [...$("#t-photos").files];
  if (!video && !photos.length) return toast("Provide a video or at least one photo", true);

  const fd = new FormData();
  fd.append("name", $("#t-name").value.trim());
  fd.append("code", $("#t-code").value.trim());
  fd.append("target", $("#t-target").value);
  fd.append("augment", $("#t-aug").checked ? "true" : "false");
  if (video) fd.append("video", video);
  photos.forEach(p => fd.append("photos", p));

  const bar = $("#t-bar"), msg = $("#t-msg");
  $("#t-progress").hidden = false;
  $("#t-result").replaceChildren();
  $("#t-go").disabled = true;
  bar.value = 0;
  msg.textContent = "Uploading...";

  const xhr = new XMLHttpRequest();    // XHR (not fetch) so the upload shows progress
  xhr.open("POST", API + "/api/train");
  xhr.setRequestHeader("Authorization", "Bearer " + KEY);
  xhr.upload.onprogress = (ev) => {
    if (ev.lengthComputable) { bar.value = (ev.loaded / ev.total) * 100; msg.textContent = `Uploading... ${Math.round(bar.value)}%`; }
  };
  const fail = (text) => { $("#t-go").disabled = false; $("#t-progress").hidden = true; toast(text, true); };
  xhr.onerror = () => fail("Cannot reach the server.");
  xhr.onload = () => {
    let body = {};
    try { body = JSON.parse(xhr.responseText); } catch { /* not JSON */ }
    if (xhr.status === 401) { fail("Invalid key"); return signOut(); }
    if (xhr.status !== 200) return fail(typeof body.detail === "string" ? body.detail : `Upload failed (${xhr.status})`);
    pollTraining(body.job_id);
  };
  xhr.send(fd);
});

async function pollTraining(id) {
  const bar = $("#t-bar"), msg = $("#t-msg");
  try {
    for (;;) {
      const j = await getJson("/api/train/" + id);
      bar.value = j.progress * 100;
      msg.textContent = j.message || "Working...";
      if (j.status === "done") {
        const s = j.stats;
        $("#t-result").replaceChildren(alertBox("green", `Trained ${$("#t-name").value.trim()}`,
          `${s.saved} samples: ${s.real} from real frames and ${s.augmented} variations. ` +
          `Scanned ${s.frames_scanned} frames/photos.` + (s.saved < Number($("#t-target").value)
            ? " Fewer than the target were possible: use a longer video with more head movement." : "")));
        $("#train-form").reset();
        $("#t-target-v").textContent = "500";
        refreshSummary().catch(() => {});
        break;
      }
      if (j.status === "error") { $("#t-result").replaceChildren(alertBox("red", "Training failed", j.error || "")); break; }
      await new Promise(r => setTimeout(r, 1500));
    }
  } catch (e) {
    toast(e.message, true);
  } finally {
    $("#t-go").disabled = false;
    $("#t-progress").hidden = true;
  }
}

// ------------------------------------------------------------------ records
const iso = (d) => new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 10);
(() => {
  const now = new Date();
  $("#r-from").value = iso(new Date(now.getFullYear(), now.getMonth(), 1));
  $("#r-to").value = iso(now);
})();
$("#r-from").addEventListener("change", () => loadRecords().catch(e => toast(e.message, true)));
$("#r-to").addEventListener("change", () => loadRecords().catch(e => toast(e.message, true)));
const rangeQuery = () => `?start=${encodeURIComponent($("#r-from").value)}&end=${encodeURIComponent($("#r-to").value)}`;

async function loadRecords() {
  const [rows, s] = await Promise.all([getJson("/api/records" + rangeQuery()), refreshSummary()]);
  const tbody = $("#r-table tbody");
  tbody.replaceChildren(...rows.map(r => h("tr", {}, h("td", {}, r.date), h("td", {}, r.time), h("td", {}, r.name), h("td", {}, r.code || ""))));
  $("#r-empty").hidden = rows.length > 0;
  $("#r-table").hidden = rows.length === 0;

  const perDay = {};
  rows.forEach(r => { perDay[r.date] = (perDay[r.date] || 0) + 1; });
  const days = Object.keys(perDay).sort(), max = Math.max(1, ...Object.values(perDay));
  $("#r-chart").replaceChildren(...days.map(d => {
    const fill = h("i");
    fill.style.width = (perDay[d] / max) * 100 + "%";
    return h("div", { class: "bar" }, h("span", {}, d), h("div", {}, fill), h("span", {}, perDay[d]));
  }));
  $("#r-absent").replaceChildren(badges(s.absent, "red"));
}

$("#r-csv").addEventListener("click", async () => {
  try {
    const blob = await (await api("/api/records.csv" + rangeQuery())).blob();
    const a = h("a", { href: URL.createObjectURL(blob), download: "attendance.csv" });
    document.body.append(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  } catch (e) { toast(e.message, true); }
});

// ------------------------------------------------------------------ people
async function loadPeople() {
  const people = await getJson("/api/people");
  $("#p-empty").hidden = people.length > 0;
  $("#p-grid").replaceChildren(...people.map(p => {
    const face = h("div", { class: "face", "aria-hidden": "true" }, (p.name[0] || "?").toUpperCase());
    api(`/api/people/${p.id}/photo`).then(r => r.blob()).then(b => {
      face.replaceWith(h("img", { class: "face", src: URL.createObjectURL(b), alt: `Face of ${p.name}` }));
    }).catch(() => {});
    return h("div", { class: "card person" }, face,
      h("div", { class: "info" }, h("b", {}, p.name), h("span", { class: "muted" }, p.code || "No ID"),
        h("div", { class: "badges" }, h("span", { class: "badge blue" }, `${p.samples} samples`),
          h("span", { class: "badge" }, p.created.slice(0, 10))),
        h("button", { class: "btn danger", type: "button", onclick: async () => {
          if (!confirm(`Delete ${p.name}, their face samples and all their attendance records?`)) return;
          try { await api("/api/people/" + p.id, { method: "DELETE" }); toast(`${p.name} deleted`); await loadPeople(); refreshSummary(); }
          catch (e) { toast(e.message, true); }
        } }, "Delete")));
  }));
}

// ------------------------------------------------------------------ start
if (KEY) enter().catch(() => { KEY = ""; sessionStorage.removeItem("adminKey"); showLogin(); });
else showLogin();
