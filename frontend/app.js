"use strict";
const API = ((window.APP_CONFIG || {}).API_URL || "").replace(/\/$/, "");
let KEY = sessionStorage.getItem("adminKey") || "";

const $ = (sel, root = document) => root.querySelector(sel);

// Build DOM safely: text is always inserted as text, never as HTML (names and notes come from users).
function h(tag, attrs = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "value") el.value = v;
    else if (v !== false && v != null) el.setAttribute(k, v);
  }
  for (const kid of kids.flat()) {
    if (kid == null || kid === false) continue;
    el.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
  }
  return el;
}
const badge = (text, color = "") => h("span", { class: `badge ${color}` }, text);
const badges = (names, color) =>
  h("div", { class: "badges" }, names.length ? names.map(n => badge(n, color)) : h("span", { class: "muted" }, "nobody"));

function toast(msg, bad = false) {
  const t = h("div", { class: bad ? "bad" : "" }, msg);
  $("#toast").append(t);
  setTimeout(() => t.remove(), 4500);
}
const onError = (e) => toast(e.message === "Failed to fetch" ? "Cannot reach the server." : e.message, true);

// ------------------------------------------------------------------ api
async function api(path, opts = {}) {
  const res = await fetch(API + path, { ...opts, headers: { ...(opts.headers || {}), Authorization: "Bearer " + KEY } });
  if (res.status === 401) { signOut(); throw new Error("Invalid key"); }
  if (!res.ok) {
    let msg = res.statusText;
    try {
      const body = await res.json();
      if (typeof body.detail === "string") msg = body.detail;
      else if (Array.isArray(body.detail) && body.detail[0]) msg = body.detail[0].msg || msg;
    } catch { /* keep default */ }
    throw new Error(msg);
  }
  return res;
}
const getJson = async (path) => (await api(path)).json();
const sendJson = (method, path, body) =>
  api(path, { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }).then(r => r.json());
const qs = (obj) => {
  const p = new URLSearchParams();
  Object.entries(obj).forEach(([k, v]) => { if (v !== "" && v != null) p.set(k, v); });
  const s = p.toString();
  return s ? "?" + s : "";
};
async function downloadCsv(path, filename) {
  try {
    const blob = await (await api(path)).blob();
    const a = h("a", { href: URL.createObjectURL(blob), download: filename });
    document.body.append(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  } catch (e) { onError(e); }
}

// ------------------------------------------------------------------ dates
const pad = (n) => String(n).padStart(2, "0");
const iso = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
const addDays = (d, n) => { const x = new Date(d); x.setDate(x.getDate() + n); return x; };
const mondayOf = (d) => addDays(d, -((d.getDay() + 6) % 7));
const prettyDay = (s) => new Date(s + "T00:00:00").toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short", year: "numeric" });

const RANGES = [["today", "Today"], ["yesterday", "Yesterday"], ["week", "This week"], ["lastweek", "Last week"],
                ["month", "This month"], ["lastmonth", "Last month"], ["custom", "Custom"]];
function computeRange(name, custom) {
  const t = new Date(), today = iso(t);
  switch (name) {
    case "today": return [today, today];
    case "yesterday": { const y = iso(addDays(t, -1)); return [y, y]; }
    case "week": return [iso(mondayOf(t)), iso(addDays(mondayOf(t), 6))];
    case "lastweek": { const m = addDays(mondayOf(t), -7); return [iso(m), iso(addDays(m, 6))]; }
    case "month": return [iso(new Date(t.getFullYear(), t.getMonth(), 1)), iso(new Date(t.getFullYear(), t.getMonth() + 1, 0))];
    case "lastmonth": return [iso(new Date(t.getFullYear(), t.getMonth() - 1, 1)), iso(new Date(t.getFullYear(), t.getMonth(), 0))];
    default: return custom;
  }
}
// Quick date-range chips (Today, Yesterday, This week, ...) plus a custom from/to.
function rangePicker(root, onChange, initial) {
  let current = initial;
  const from = h("input", { type: "date", value: iso(addDays(new Date(), -7)) });
  const to = h("input", { type: "date", value: iso(new Date()) });
  const custom = h("div", { class: "row end", hidden: true },
    h("label", {}, "From", from), h("label", {}, "To", to));
  const chipBox = h("div", { class: "chips", role: "group", "aria-label": "Date range" });
  const render = () => {
    chipBox.replaceChildren(...RANGES.map(([id, label]) =>
      h("button", { class: "chip", type: "button", "aria-pressed": String(id === current), onclick: () => { current = id; render(); onChange(); } }, label)));
    custom.hidden = current !== "custom";
  };
  from.addEventListener("change", () => onChange());
  to.addEventListener("change", () => onChange());
  render();
  root.replaceChildren(chipBox, custom);
  return { range: () => computeRange(current, [from.value, to.value]), name: () => current };
}

// ------------------------------------------------------------------ sign in / out
function showLogin() { $("#app").hidden = true; $("#login").hidden = false; $("#key").focus(); }
function signOut() { KEY = ""; sessionStorage.removeItem("adminKey"); stopCamera(); showLogin(); }

async function enter() {
  await refreshSummary();            // throws on a wrong key
  $("#login").hidden = true;
  $("#app").hidden = false;
  await Promise.all([loadFilters(), loadSessions()]).catch(onError);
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

// ------------------------------------------------------------------ summary + filters
async function refreshSummary() {
  const s = await getJson("/api/summary");
  $("#s-reg").textContent = s.registered;
  $("#s-present").textContent = s.present.length;
  $("#s-absent").textContent = s.absent.length;
  $("#s-samples").textContent = s.samples;
  return s;
}

function fillSelect(sel, values) {
  const keep = sel.value;
  sel.replaceChildren(h("option", { value: "" }, sel.id.endsWith("kind") ? "All types" : "All courses"),
                      ...values.map(v => h("option", { value: v }, v)));
  sel.value = values.includes(keep) ? keep : "";
}
async function loadFilters() {
  const f = await getJson("/api/filters");
  ["#att-kind", "#rep-kind"].forEach(s => fillSelect($(s), f.kinds));
  ["#att-course", "#rep-course"].forEach(s => fillSelect($(s), f.courses));
  $("#dl-courses").replaceChildren(...f.courses.map(c => h("option", { value: c })));
}

// ------------------------------------------------------------------ tabs
const tabLoaders = { att: () => (openId ? openSession(openId) : loadSessions()), rep: loadReport, people: loadPeople };
document.querySelectorAll(".tabs button").forEach(btn => btn.addEventListener("click", () => {
  const name = btn.dataset.tab;
  document.querySelectorAll(".tabs button").forEach(b => b.setAttribute("aria-selected", String(b === btn)));
  document.querySelectorAll(".panel").forEach(p => { p.hidden = p.id !== "tab-" + name; });
  if (name !== "att") stopCamera();
  if (tabLoaders[name]) tabLoaders[name]().catch(onError);
}));

// ------------------------------------------------------------------ sessions: list
let openId = null;                     // session currently open in the detail view
const attPicker = rangePicker($("#att-range"), () => loadSessions().catch(onError), "today");
["#att-kind", "#att-course"].forEach(s => $(s).addEventListener("change", () => loadSessions().catch(onError)));

async function loadSessions() {
  const [start, end] = attPicker.range();
  const list = await getJson("/api/sessions" + qs({ start, end, kind: $("#att-kind").value, course: $("#att-course").value }));
  $("#session-empty").hidden = list.length > 0;
  $("#session-list").replaceChildren(...list.map(s => {
    const marked = s.present + s.late;
    return h("button", { class: "card session", type: "button", onclick: () => openSession(s.id).catch(onError) },
      h("div", { class: "when" }, prettyDay(s.day) + (s.start_time ? " - " + s.start_time : "")),
      h("h3", {}, s.title),
      h("div", { class: "badges" }, badge(s.kind, "blue"), s.course && badge(s.course), s.lecturer && badge(s.lecturer)),
      h("div", { class: "badges" }, badge(`${s.present} present`, "green"), s.late ? badge(`${s.late} late`, "orange") : null,
        s.excused ? badge(`${s.excused} excused`, "blue") : null, marked === 0 && !s.excused ? badge("not taken yet") : null),
      s.notes && h("p", { class: "notes" }, s.notes));
  }));
}

// ------------------------------------------------------------------ sessions: create / edit form
let editingId = null;
function showForm(session) {
  editingId = session ? session.id : null;
  $("#sf-title").textContent = session ? "Edit session" : "New session";
  $("#sf-name").value = session ? session.title : "";
  $("#sf-kind").value = session ? session.kind : "Lecture";
  $("#sf-course").value = session ? session.course : "";
  $("#sf-lecturer").value = session ? session.lecturer : "";
  $("#sf-day").value = session ? session.day : iso(new Date());
  $("#sf-time").value = session ? session.start_time : "";
  $("#sf-notes").value = session ? session.notes : "";
  $("#session-form").hidden = false;
  $("#sf-name").focus();
}
$("#new-session").addEventListener("click", () => { if (openId) closeSession(); showForm(null); });
$("#sf-cancel").addEventListener("click", () => { $("#session-form").hidden = true; });
$("#session-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const body = { title: $("#sf-name").value, kind: $("#sf-kind").value || "Lecture", course: $("#sf-course").value,
                 lecturer: $("#sf-lecturer").value, day: $("#sf-day").value, start_time: $("#sf-time").value,
                 notes: $("#sf-notes").value };
  try {
    const s = editingId ? await sendJson("PATCH", "/api/sessions/" + editingId, body) : await sendJson("POST", "/api/sessions", body);
    $("#session-form").hidden = true;
    toast(editingId ? "Session updated" : "Session created");
    await loadFilters();
    await openSession(s.id);
  } catch (ex) { onError(ex); }
});

// ------------------------------------------------------------------ sessions: detail (take attendance + roster)
const STATUS_OPTIONS = [["", "Not marked"], ["present", "Present"], ["late", "Late"], ["absent", "Absent"], ["excused", "Excused"]];

function closeSession() {
  openId = null;
  stopCamera();
  $("#att-detail").hidden = true;
  $("#att-list").hidden = false;
  $("#att-result").replaceChildren();
  loadSessions().catch(onError);
}
$("#back").addEventListener("click", closeSession);

async function openSession(id) {
  const s = await getJson("/api/sessions/" + id);
  openId = id;
  $("#att-list").hidden = true;
  $("#att-detail").hidden = false;
  $("#session-form").hidden = true;
  $("#sd-head").replaceChildren(
    h("h2", {}, s.title),
    h("div", { class: "badges meta" }, badge(prettyDay(s.day) + (s.start_time ? " - " + s.start_time : ""), "blue"), badge(s.kind),
      s.course && badge(s.course), s.lecturer && badge(s.lecturer)),
    s.notes && h("p", { class: "reason" }, "Reason / notes: " + s.notes),
    h("div", { class: "row" },
      h("button", { class: "btn", type: "button", onclick: () => showForm(s) }, "Edit details"),
      h("button", { class: "btn", type: "button", onclick: () => downloadCsv("/api/log.csv" + qs({ session_id: s.id }), `session-${s.id}.csv`) }, "Download CSV"),
      h("button", { class: "btn danger", type: "button", onclick: async () => {
        if (!confirm(`Delete "${s.title}" and all its attendance marks? This cannot be undone.`)) return;
        try { await api("/api/sessions/" + s.id, { method: "DELETE" }); toast("Session deleted"); closeSession(); loadFilters(); refreshSummary(); }
        catch (e) { onError(e); }
      } }, "Delete session")));
  renderRoster(s.roster);
}

function renderRoster(roster) {
  const tbody = $("#roster tbody");
  $("#roster-empty").hidden = roster.length > 0;
  const counts = { present: 0, late: 0, absent: 0, excused: 0, none: 0 };
  roster.forEach(r => { counts[r.status || "none"]++; });
  $("#roster-counts").replaceChildren(badge(`${counts.present} present`, "green"), badge(`${counts.late} late`, "orange"),
    badge(`${counts.excused} excused`, "blue"), badge(`${counts.absent + counts.none} absent / not marked`, "red"));

  tbody.replaceChildren(...roster.map(r => {
    const select = h("select", { "aria-label": `Status of ${r.name}` },
      STATUS_OPTIONS.map(([v, label]) => h("option", { value: v }, label)));
    select.value = r.status || "";
    const note = h("input", { type: "text", maxlength: "300", placeholder: "Reason (optional)", value: r.note, "aria-label": `Note for ${r.name}` });
    const when = h("span", { class: "muted" }, r.status ? `${r.time} - ${r.method}` : "");
    const save = async () => {
      try {
        if (!select.value) {
          await api(`/api/sessions/${openId}/people/${r.id}`, { method: "DELETE" });
          note.value = ""; when.textContent = "";
        } else {
          const u = await sendJson("PUT", `/api/sessions/${openId}/people/${r.id}`, { status: select.value, note: note.value });
          when.textContent = `${u.time} - ${u.method}`;
        }
        select.className = select.value ? "s-" + select.value : "";
        const fresh = await getJson("/api/sessions/" + openId);
        renderCounts(fresh.roster);
        refreshSummary().catch(() => {});
      } catch (e) { onError(e); }
    };
    select.className = r.status ? "s-" + r.status : "";
    select.addEventListener("change", save);
    note.addEventListener("change", () => { if (select.value) save(); else toast("Choose a status first, then add the reason", true); });
    return h("tr", {}, h("td", { class: "nm" }, h("b", {}, r.name), h("span", {}, r.code || "")),
      h("td", {}, select), h("td", {}, note), h("td", {}, when));
  }));
}
function renderCounts(roster) {
  const c = { present: 0, late: 0, absent: 0, excused: 0, none: 0 };
  roster.forEach(r => { c[r.status || "none"]++; });
  $("#roster-counts").replaceChildren(badge(`${c.present} present`, "green"), badge(`${c.late} late`, "orange"),
    badge(`${c.excused} excused`, "blue"), badge(`${c.absent + c.none} absent / not marked`, "red"));
}

// ---- photo / camera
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
  if (!openId) return;
  const busy = $("#att-busy");
  busy.hidden = false;
  try {
    const fd = new FormData();
    fd.append("file", blob, name);
    const r = await (await api(`/api/sessions/${openId}/attendance`, { method: "POST", body: fd })).json();
    renderAttendance(r);
    const fresh = await getJson("/api/sessions/" + openId);
    renderRoster(fresh.roster);
    refreshSummary().catch(() => {});
  } catch (e) {
    onError(e);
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
      h("img", { class: "shot", src: r.image, alt: "Photo with a box around every detected face. Green is recognized, red is unknown, grey is too small." }),
      h("div", { class: "legend badges" }, badge("recognized", "green"), badge("unknown", "red"), badge("too small"), badge("duplicate", "orange"))));
  }
  if (r.newly.length) parts.push(alertBox("green", `Marked present (${r.newly.length})`, badges(r.newly, "green")));
  if (r.already.length) parts.push(alertBox("blue", `Already marked (${r.already.length})`, badges(r.already, "blue")));
  if (r.unknown) parts.push(alertBox("orange", `${r.unknown} face(s) not recognized`, "They are not registered, or the photo quality is low."));
  if (r.small) parts.push(alertBox("orange", `${r.small} face(s) too small`, "Move closer or use a higher-resolution photo."));
  out.replaceChildren(...parts);
}

// ------------------------------------------------------------------ reports
const repPicker = rangePicker($("#rep-range"), () => loadReport().catch(onError), "week");
["#rep-kind", "#rep-course"].forEach(s => $(s).addEventListener("change", () => loadReport().catch(onError)));
const repQuery = () => {
  const [start, end] = repPicker.range();
  return { start, end, kind: $("#rep-kind").value, course: $("#rep-course").value };
};

async function loadReport() {
  await loadFilters();
  const r = await getJson("/api/report" + qs(repQuery()));
  const rated = r.people.filter(p => p.rate != null);
  $("#rp-sessions").textContent = r.sessions.length;
  $("#rp-avg").textContent = rated.length ? (rated.reduce((a, p) => a + p.rate, 0) / rated.length).toFixed(1) + "%" : "-";
  $("#rp-low").textContent = rated.length ? Math.min(...rated.map(p => p.rate)).toFixed(1) + "%" : "-";

  $("#rp-people-empty").hidden = r.sessions.length > 0;
  $("#rp-people tbody").replaceChildren(...r.people.sort((a, b) => (a.rate ?? 101) - (b.rate ?? 101)).map(p => {
    const fill = h("i");
    fill.style.width = (p.rate ?? 0) + "%";
    const level = p.rate == null ? "" : p.rate < 60 ? "low" : p.rate < 80 ? "mid" : "high";
    return h("tr", {}, h("td", {}, p.name + (p.code ? ` (${p.code})` : "")), h("td", {}, p.sessions), h("td", {}, p.present),
      h("td", {}, p.late), h("td", {}, p.excused), h("td", {}, p.absent),
      h("td", {}, h("div", { class: `rate ${level}` }, h("div", { class: "track" }, fill), h("span", {}, p.rate == null ? "-" : p.rate + "%"))));
  }));
  $("#rp-sessions-table tbody").replaceChildren(...r.sessions.map(s =>
    h("tr", {}, h("td", {}, s.day + (s.start_time ? " " + s.start_time : "")), h("td", {}, s.title), h("td", {}, s.kind),
      h("td", {}, s.course), h("td", {}, s.lecturer), h("td", {}, s.present), h("td", {}, s.late), h("td", {}, s.excused))));
}
$("#rep-csv").addEventListener("click", () => downloadCsv("/api/log.csv" + qs(repQuery()), "attendance-log.csv"));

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
    onError(e);
  } finally {
    $("#t-go").disabled = false;
    $("#t-progress").hidden = true;
  }
}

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
        h("div", { class: "badges" }, badge(`${p.samples} samples`, "blue"), badge(p.created.slice(0, 10))),
        h("button", { class: "btn danger", type: "button", onclick: async () => {
          if (!confirm(`Delete ${p.name}, their face samples and all their attendance records?`)) return;
          try { await api("/api/people/" + p.id, { method: "DELETE" }); toast(`${p.name} deleted`); await loadPeople(); refreshSummary(); }
          catch (e) { onError(e); }
        } }, "Delete")));
  }));
}

// ------------------------------------------------------------------ start
if (KEY) enter().catch(() => { KEY = ""; sessionStorage.removeItem("adminKey"); showLogin(); });
else showLogin();
