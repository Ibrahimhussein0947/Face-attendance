"use strict";
const API = ((window.APP_CONFIG || {}).API_URL || "").replace(/\/$/, "");
let TOKEN = sessionStorage.getItem("token") || "";
let me = null;                         // signed-in user: {id, username, role}
const isAdmin = () => !!me && me.role === "admin";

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
  const res = await fetch(API + path, { ...opts, headers: { ...(opts.headers || {}), Authorization: "Bearer " + TOKEN } });
  if (res.status === 401 && TOKEN) { clearSession(); throw new Error("Your sign-in has expired. Please sign in again."); }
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
  return { range: () => computeRange(current, [from.value, to.value]), name: () => current,
           set: (id) => { current = id; render(); } };
}

// ------------------------------------------------------------------ sign in / out
function showLogin() {
  $("#app").hidden = true;
  $("#login").hidden = false;
  showForm_("login");
}
function showForm_(which) {
  $("#login-form").hidden = which !== "login";
  $("#setup-form").hidden = which !== "setup";
  $(which === "login" ? "#li-user" : "#su-key").focus();
}
function clearSession() {
  TOKEN = ""; me = null;
  sessionStorage.removeItem("token");
  stopCamera();
  trainCam.close();
  showLogin();
}
async function signOut() {
  try { await api("/api/auth/logout", { method: "POST" }); } catch { /* already signed out */ }
  clearSession();
  location.reload();                    // drop everything that was on screen
}

// Requests made before signing in (no token, and a 401 means wrong credentials).
async function publicPost(path, body) {
  const res = await fetch(API + path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : `Request failed (${res.status})`);
  return data;
}

async function enter() {
  me = await getJson("/api/auth/me");
  $("#who").textContent = `${me.username} (${me.role})`;
  document.querySelectorAll(".admin-only").forEach(el => { el.hidden = !isAdmin(); });
  $("#login").hidden = true;
  $("#app").hidden = false;
  await Promise.all([refreshSummary(), loadFilters(), loadSessions()]).catch(onError);
}

async function startSession(data) {
  TOKEN = data.token;
  sessionStorage.setItem("token", TOKEN);
  await enter();
}

function formError(sel, ex) {
  const el = $(sel);
  el.textContent = ex.message === "Failed to fetch" ? "Cannot reach the server." : ex.message;
  el.hidden = false;
}

$("#login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  $("#login-error").hidden = true;
  try {
    const data = await publicPost("/api/auth/login", { username: $("#li-user").value, password: $("#li-pass").value });
    $("#login-form").reset();
    await startSession(data);
  } catch (ex) { formError("#login-error", ex); }
});

$("#setup-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  $("#setup-error").hidden = true;
  if ($("#su-pass").value !== $("#su-pass2").value) return formError("#setup-error", new Error("The two passwords do not match."));
  try {
    const data = await publicPost("/api/auth/setup", { key: $("#su-key").value, username: $("#su-user").value, password: $("#su-pass").value });
    $("#setup-form").reset();
    await startSession(data);
  } catch (ex) { formError("#setup-error", ex); }
});
$("#show-setup").addEventListener("click", () => showForm_("setup"));
$("#show-login").addEventListener("click", () => showForm_("login"));
$("#logout").addEventListener("click", signOut);

$("#pw-open").addEventListener("click", () => { $("#pw-form").hidden = false; $("#pw-current").focus(); });
$("#pw-cancel").addEventListener("click", () => { $("#pw-form").reset(); $("#pw-form").hidden = true; });
$("#pw-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    const data = await sendJson("POST", "/api/auth/password", { current: $("#pw-current").value, new: $("#pw-new").value });
    TOKEN = data.token;
    sessionStorage.setItem("token", TOKEN);
    $("#pw-form").reset(); $("#pw-form").hidden = true;
    toast("Password changed");
  } catch (ex) { onError(ex); }
});

// ------------------------------------------------------------------ users (admin)
async function loadUsers() {
  const users = await getJson("/api/users");
  $("#u-table tbody").replaceChildren(...users.map(u => {
    const actions = h("td", {});
    const reset = h("button", { class: "btn", type: "button", onclick: () => {
      const field = h("input", { type: "password", minlength: "8", maxlength: "128", placeholder: "New password", autocomplete: "new-password", "aria-label": `New password for ${u.username}` });
      const save = h("button", { class: "btn primary", type: "button", onclick: async () => {
        try { await sendJson("PUT", `/api/users/${u.id}/password`, { password: field.value }); toast(`Password reset for ${u.username}`); loadUsers(); }
        catch (ex) { onError(ex); }
      } }, "Save");
      actions.replaceChildren(field, save);
      field.focus();
    } }, "Reset password");
    const remove = h("button", { class: "btn danger", type: "button", onclick: async () => {
      if (!confirm(`Delete the account "${u.username}"?`)) return;
      try { await api("/api/users/" + u.id, { method: "DELETE" }); toast("Account deleted"); loadUsers(); }
      catch (ex) { onError(ex); }
    } }, "Delete");
    if (u.id === me.id) actions.append(h("span", { class: "muted" }, "This is you"));
    else actions.append(reset, remove);
    return h("tr", {}, h("td", {}, u.username), h("td", {}, u.role), h("td", {}, u.created.slice(0, 10)), actions);
  }));
}
$("#user-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    await sendJson("POST", "/api/users", { username: $("#u-name").value, password: $("#u-pass").value, role: $("#u-role").value });
    $("#user-form").reset();
    toast("User added");
    await loadUsers();
  } catch (ex) { onError(ex); }
});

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
const tabLoaders = { att: () => (openId ? openSession(openId) : loadSessions()), rep: loadReport, people: () => Promise.all([loadFields(), loadPeople()]), users: loadUsers, train: prepareTrainForm };
document.querySelectorAll(".tabs button").forEach(btn => btn.addEventListener("click", () => {
  const name = btn.dataset.tab;
  document.querySelectorAll(".tabs button").forEach(b => b.setAttribute("aria-selected", String(b === btn)));
  document.querySelectorAll(".panel").forEach(p => { p.hidden = p.id !== "tab-" + name; });
  if (name !== "att") setSource("upload");              // also switches the camera off
  if (name !== "train") trainCam.close();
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
  setSource("upload");                                   // also switches the camera off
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
  if (cameraWanted) { cameraWanted = false; openCamera(); }
}

// "Camera attendance" on the session list: today's session, or a new "General attendance" if there is none.
let cameraWanted = false;                              // open the camera in the next session that is opened
function openCamera() {
  setSource("camera");
  $("#camera-box").parentElement.scrollIntoView({ behavior: "smooth", block: "start" });
}
$("#quick-cam").addEventListener("click", async (e) => {
  const button = e.currentTarget, today = iso(new Date());
  button.disabled = true;
  try {
    const list = await getJson("/api/sessions" + qs({ start: today, end: today }));
    if (list.length > 1) {                             // let the user say which one
      attPicker.set("today");
      $("#att-kind").value = ""; $("#att-course").value = "";
      await loadSessions();
      cameraWanted = true;
      return toast("There are several sessions today. Tap one and the camera opens.");
    }
    const s = list[0] || await sendJson("POST", "/api/sessions", { title: "General attendance", kind: "Other", day: today });
    cameraWanted = true;
    await openSession(s.id);
    if (!list.length) loadFilters().catch(onError);
  } catch (ex) { cameraWanted = false; onError(ex); }
  finally { button.disabled = false; }
});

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

// ------------------------------------------------------------------ extra fields
let savedFields = [];
async function loadFields() {
  const f = await getJson("/api/fields");
  savedFields = f.saved;
  const suggestions = [...new Set([...f.saved, ...f.used, "Department", "Year", "Section", "Phone", "Email", "Gender"])];
  $("#dl-labels").replaceChildren(...suggestions.map(x => h("option", { value: x })));
}

// A list of "field name + value" rows that can be added to and removed.
function fieldEditor(box) {
  function add(label = "", value = "", everyone = false) {
    const name = h("input", { type: "text", maxlength: "40", placeholder: "Field name, e.g. Department", list: "dl-labels", value: label, "aria-label": "Field name" });
    const val = h("input", { type: "text", maxlength: "200", placeholder: "Value", value, "aria-label": "Field value" });
    const keep = h("input", { type: "checkbox" });
    keep.checked = everyone;
    const row = h("div", { class: "field-row" }, name, val, h("label", {}, keep, "for everyone"),
      h("button", { class: "btn danger", type: "button", "aria-label": "Remove field", onclick: () => row.remove() }, "Remove"));
    box.append(row);
    return name;
  }
  return {
    add,
    show(details = {}) {                       // saved fields first, then this person's other fields
      box.replaceChildren();
      const used = new Set();
      savedFields.forEach(label => {
        const key = Object.keys(details).find(k => k.toLowerCase() === label.toLowerCase());
        if (key) used.add(key);
        add(label, key ? details[key] : "", true);
      });
      Object.entries(details).filter(([k]) => !used.has(k)).forEach(([k, v]) => add(k, v, false));
    },
    read() {
      const details = {}, on = [], off = [], seen = new Set();
      for (const row of box.children) {
        const [name, val] = row.querySelectorAll("input[type=text]");
        const label = name.value.trim().replace(/\s+/g, " "), value = val.value.trim();
        if (!label) { if (value) throw new Error("Give a name to every field that has a value"); continue; }
        if (seen.has(label.toLowerCase())) throw new Error(`The field "${label}" is listed twice`);
        seen.add(label.toLowerCase());
        if (value) details[label] = value;
        (row.querySelector("input[type=checkbox]").checked ? on : off).push(label);
      }
      return { details, on, off };
    },
  };
}
// Ticked rows are added to the fields offered to everyone; unticked ones are taken off. Removing a row changes nothing.
async function saveEveryoneFields(on, off) {
  const has = (list, x) => list.some(y => y.toLowerCase() === x.toLowerCase());
  const labels = savedFields.filter(x => !has(off, x)).concat(on.filter(x => !has(savedFields, x)));
  if (JSON.stringify(labels) === JSON.stringify(savedFields)) return;
  savedFields = (await sendJson("PUT", "/api/fields", { labels })).saved;
}
const trainFields = fieldEditor($("#t-fields"));
const editFields = fieldEditor($("#pe-fields"));
$("#t-add-field").addEventListener("click", () => trainFields.add().focus());
$("#pe-add-field").addEventListener("click", () => editFields.add().focus());
async function prepareTrainForm() { await loadFields(); if (!$("#t-fields").children.length) trainFields.show(); }

let editingPerson = null;
function editPerson(p) {
  editingPerson = p.id;
  $("#pe-name").value = p.name;
  $("#pe-code").value = p.code || "";
  editFields.show(p.details);
  $("#p-edit").hidden = false;
  $("#pe-name").focus();
}
$("#pe-cancel").addEventListener("click", () => { $("#p-edit").hidden = true; });
$("#p-edit").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    const { details, on, off } = editFields.read();
    await sendJson("PATCH", "/api/people/" + editingPerson, { name: $("#pe-name").value, code: $("#pe-code").value, details });
    await saveEveryoneFields(on, off);
    $("#p-edit").hidden = true;
    toast("Saved");
    await loadPeople();
    refreshSummary().catch(() => {});
  } catch (ex) { onError(ex); }
});

// ------------------------------------------------------------------ camera capture for training
const MAX_PHOTOS = 300;                                // must match MAX_PHOTOS in api.py
const trainCam = (() => {
  const video = $("#tc-video"), hint = $("#tc-hint"), recordButton = $("#tc-record");
  const MAX_SECONDS = 60, MIN_SECONDS = 5;
  const PROMPTS = ["Look straight at the camera", "Slowly turn your head left", "Slowly turn your head right",
                   "Look up a little", "Look down a little", "Smile", "Talk or count to five",
                   "Come a bit closer", "Move a bit further away", "Tilt your head side to side"];
  let stream = null, facing = "user", recorder = null, timer = null, recorded = null;
  const photos = [];                                   // {file, url}

  function render() {
    const items = photos.map((p, i) => h("div", { class: "capture" }, h("img", { src: p.url, alt: `Captured photo ${i + 1}` }),
      h("button", { class: "btn danger", type: "button", onclick: () => { URL.revokeObjectURL(p.url); photos.splice(i, 1); render(); } }, "Remove")));
    if (recorded) items.unshift(h("div", { class: "capture video" },
      `Video recorded: ${recorded.seconds}s (${(recorded.file.size / 1048576).toFixed(1)} MB)`,
      h("button", { class: "btn danger", type: "button", onclick: () => { recorded = null; render(); } }, "Remove")));
    if (photos.length) items.unshift(h("div", { class: "capture-count" }, `${photos.length} of ${MAX_PHOTOS} photos`));
    $("#tc-items").replaceChildren(...items);
  }

  async function start() {
    stopStream();
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) return toast("This browser cannot use the camera", true);
    try {
      stream = await navigator.mediaDevices.getUserMedia({
        video: { facingMode: facing, width: { ideal: 1280 }, height: { ideal: 720 } }, audio: false });
    } catch (e) {
      return toast("Camera unavailable: " + e.message + ". Allow camera access in your browser.", true);
    }
    $("#tc-panel").hidden = false;
    $("#tc-open").hidden = true;
    video.classList.toggle("mirror", facing === "user");   // mirrored preview only; recordings are not mirrored
    video.srcObject = stream;
    await video.play().catch(() => {});
  }

  function stopStream() {
    if (stream) stream.getTracks().forEach(t => t.stop());
    stream = null;
    video.srcObject = null;
  }
  function close() {
    stopRecording();
    stopStream();
    $("#tc-panel").hidden = true;
    $("#tc-open").hidden = false;
  }

  function startRecording() {
    if (!stream) return;
    if (!window.MediaRecorder) return toast("This browser cannot record video. Take photos instead.", true);
    const type = ["video/webm;codecs=vp8", "video/webm;codecs=vp9", "video/webm", "video/mp4"].find(t => MediaRecorder.isTypeSupported(t));
    const chunks = [];
    let seconds = 0;
    recorder = new MediaRecorder(stream, { ...(type ? { mimeType: type } : {}), videoBitsPerSecond: 4000000 });
    recorder.ondataavailable = (e) => { if (e.data.size) chunks.push(e.data); };
    recorder.onstop = () => {
      clearInterval(timer);
      hint.hidden = true;
      recordButton.textContent = "Record video";
      const mime = recorder.mimeType || type || "video/webm";
      recorder = null;
      if (seconds < MIN_SECONDS) return toast(`Too short. Record at least ${MIN_SECONDS} seconds.`, true);
      const ext = mime.includes("mp4") ? "mp4" : "webm";
      recorded = { file: new File(chunks, "camera." + ext, { type: mime.split(";")[0] }), seconds };
      render();
      toast("Video ready. Enter the name and press Train.");
    };
    const show = () => {
      hint.textContent = `${PROMPTS[Math.floor(seconds / 5) % PROMPTS.length]}  (${seconds}s / ${MAX_SECONDS}s)`;
    };
    recorder.start(1000);
    recordButton.textContent = "Stop recording";
    hint.hidden = false;
    show();
    timer = setInterval(() => { seconds++; show(); if (seconds >= MAX_SECONDS) stopRecording(); }, 1000);
  }
  function stopRecording() { if (recorder && recorder.state !== "inactive") recorder.stop(); }

  function takePhoto() {
    if (!video.videoWidth) return toast("Camera is not ready yet", true);
    if (photos.length >= MAX_PHOTOS) return toast(`At most ${MAX_PHOTOS} photos`, true);
    const c = document.createElement("canvas");
    c.width = video.videoWidth; c.height = video.videoHeight;
    c.getContext("2d").drawImage(video, 0, 0);
    c.toBlob(b => {
      if (!b) return;
      photos.push({ file: new File([b], `camera-${photos.length + 1}.jpg`, { type: "image/jpeg" }), url: URL.createObjectURL(b) });
      render();
    }, "image/jpeg", 0.92);
  }

  $("#tc-open").addEventListener("click", start);
  $("#tc-close").addEventListener("click", close);
  $("#tc-flip").addEventListener("click", () => {
    if (recorder) return toast("Stop recording before switching camera", true);
    facing = facing === "user" ? "environment" : "user";
    start();
  });
  recordButton.addEventListener("click", () => (recorder ? stopRecording() : startRecording()));
  $("#tc-shot").addEventListener("click", takePhoto);

  return {
    close,
    recording: () => !!recorder,
    video: () => (recorded ? recorded.file : null),
    photos: () => photos.map(p => p.file),
    clear() { recorded = null; photos.splice(0).forEach(p => URL.revokeObjectURL(p.url)); render(); },
  };
})();

// ------------------------------------------------------------------ training
$("#t-target").addEventListener("input", e => { $("#t-target-v").textContent = e.target.value; });

$("#train-form").addEventListener("submit", (e) => {
  e.preventDefault();
  if (trainCam.recording()) return toast("Stop the recording first", true);
  const chosen = $("#t-video").files[0], recorded = trainCam.video();
  if (chosen && recorded) return toast("Use either the chosen video or the recorded one: remove one of them", true);
  const video = chosen || recorded, photos = [...$("#t-photos").files, ...trainCam.photos()];
  if (!video && !photos.length) return toast("Record or choose a video, or add at least one photo", true);
  if (photos.length > MAX_PHOTOS) return toast(`At most ${MAX_PHOTOS} photos`, true);
  if (photos.reduce((sum, p) => sum + p.size, 0) > 390 * 1048576) return toast("Photos are too large together (over 390 MB). Add fewer or smaller ones.", true);
  trainCam.close();

  const fd = new FormData();
  let extra;
  try { extra = trainFields.read(); } catch (ex) { return onError(ex); }
  fd.append("details", JSON.stringify(extra.details));
  saveEveryoneFields(extra.on, extra.off).catch(onError);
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
  xhr.setRequestHeader("Authorization", "Bearer " + TOKEN);
  xhr.upload.onprogress = (ev) => {
    if (ev.lengthComputable) { bar.value = (ev.loaded / ev.total) * 100; msg.textContent = `Uploading... ${Math.round(bar.value)}%`; }
  };
  const fail = (text) => { $("#t-go").disabled = false; $("#t-progress").hidden = true; toast(text, true); };
  xhr.onerror = () => fail("Cannot reach the server.");
  xhr.onload = () => {
    let body = {};
    try { body = JSON.parse(xhr.responseText); } catch { /* not JSON */ }
    if (xhr.status === 401) { fail("Your sign-in has expired."); return clearSession(); }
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
        trainCam.clear();
        loadFields().then(() => trainFields.show()).catch(() => {});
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
        h("div", { class: "details" }, Object.entries(p.details).map(([k, v]) => h("div", {}, h("span", {}, k + ": "), v))),
        h("button", { class: "btn", type: "button", onclick: () => viewPerson(p) }, "Details"), " ",
        isAdmin() && h("button", { class: "btn", type: "button", onclick: () => editPerson(p) }, "Edit"), " ",
        isAdmin() && h("button", { class: "btn danger", type: "button", onclick: async () => {
          if (!confirm(`Delete ${p.name}, their face samples and all their attendance records?`)) return;
          try { await api("/api/people/" + p.id, { method: "DELETE" }); closePersonView(); toast(`${p.name} deleted`); await loadPeople(); refreshSummary(); }
          catch (e) { onError(e); }
        } }, "Delete")));
  }));
}

// ------------------------------------------------------------------ person details + trained photos
let viewing = null;                    // {id, next} of the person whose details are open
function closePersonView() {
  viewing = null;
  $("#p-view").hidden = true;
  $("#pv-photos").replaceChildren();
}
async function loadPhotos() {
  const view = viewing;
  const more = $("#pv-more");
  more.disabled = true;
  try {
    const r = await getJson(`/api/people/${view.id}/photos` + qs({ offset: view.next }));
    if (view !== viewing) return;                      // closed, or another person was opened meanwhile
    $("#pv-photos").append(...r.photos.map(x => h("img", { src: x.image, alt: `Trained photo ${x.number}`, title: `Photo ${x.number}` })));
    view.next = r.next;
    more.hidden = r.next == null;
    $("#pv-count").textContent = r.total
      ? `Showing ${$("#pv-photos").children.length} of ${r.total} saved face photos (real shots first, then variations).`
      : "No photos are saved for this person. Train them again to create them.";
  } catch (ex) {
    if (view === viewing) { $("#pv-count").textContent = "Could not load the photos."; more.hidden = false; onError(ex); }
  } finally { more.disabled = false; }
}
function viewPerson(p) {
  viewing = { id: p.id, next: 0 };
  $("#pv-name").textContent = p.name;
  const rows = [["ID", p.code || "No ID"], ["Registered", p.created.slice(0, 10)], ["Face samples", p.samples], ...Object.entries(p.details)];
  $("#pv-info").replaceChildren(...rows.map(([k, v]) => h("div", {}, h("span", {}, k + ": "), v)));
  $("#pv-photos").replaceChildren();
  $("#pv-count").textContent = "Loading photos...";
  $("#pv-more").hidden = true;
  $("#p-view").hidden = false;
  $("#p-view").scrollIntoView({ behavior: "smooth", block: "start" });
  loadPhotos();
}
$("#pv-close").addEventListener("click", closePersonView);
$("#pv-more").addEventListener("click", loadPhotos);

// ------------------------------------------------------------------ start
if (TOKEN) enter().catch((e) => { showLogin(); formError("#login-error", e); });   // offline: keep the sign-in
else {
  showLogin();
  fetch(API + "/api/auth/status").then(r => r.json()).then(s => { if (s.needs_setup) showForm_("setup"); }).catch(() => {});
}
