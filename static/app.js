"use strict";
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmt = (s) => { s = Math.max(0, Math.round(s || 0)); const h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60), x = s % 60; return h ? `${h}:${String(m).padStart(2, "0")}:${String(x).padStart(2, "0")}` : `${m}:${String(x).padStart(2, "0")}`; };
const mb = (b) => b >= 1e9 ? (b / 1e9).toFixed(2) + " GB" : (b / 1e6).toFixed(1) + " MB";
let STATUS = {};

async function api(url, opts = {}) {
  const o = { ...opts };
  if (o.body && typeof o.body !== "string" && !(o.body instanceof FormData)) {
    o.body = JSON.stringify(o.body);
    o.headers = { "Content-Type": "application/json", ...(o.headers || {}) };
  }
  let r;
  try { r = await fetch(url, o); } catch { throw new Error("No hay conexión con la app. ¿Está abierta la ventana negra del servidor?"); }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || data.detail || `Error ${r.status}`);
  return data;
}

/* ------------------------------------------------------------------ pestañas */
function showTab(name) {
  $$(".tab").forEach((t) => t.classList.toggle("active", t.dataset.tab === name));
  $$(".panel").forEach((p) => p.classList.toggle("active", p.id === "tab-" + name));
  location.hash = name;
  if (name === "biblioteca") loadLibrary();
  if (name === "ajustes") loadSettings();
  if (name === "almacenamiento") loadStorage();
}
$$(".tab").forEach((t) => t.addEventListener("click", () => showTab(t.dataset.tab)));
window.addEventListener("hashchange", () => { const t = location.hash.slice(1); if ($("#tab-" + t) && !$("#tab-" + t).classList.contains("active")) showTab(t); });
window.addEventListener("hashchange", () => { const t = location.hash.slice(1); if ($("#tab-" + t) && !$("#tab-" + t).classList.contains("active")) showTab(t); });

async function loadStatus() {
  STATUS = await api("/api/status");
  document.title = STATUS.app;
  $("#appName").textContent = STATUS.app;
  const b = $("#aiBadge");
  b.textContent = STATUS.ai_label;
  b.classList.toggle("off", STATUS.ai_label === "Sin IA");
  b.title = STATUS.model;
  if (!STATUS.tools.ffmpeg) {
    const w = $("#toolsWarn");
    w.innerHTML = "<b>Falta ffmpeg.</b> Sin él no se pueden crear clips. Windows: <code>winget install Gyan.FFmpeg</code> · Mac: <code>brew install ffmpeg</code>. Después cierra y vuelve a abrir la app.";
    w.classList.remove("hidden");
  }
  const vs = $("#voice");
  if (!vs.options.length) {
    STATUS.voices.forEach((v) => vs.add(new Option(v.label, v.id)));
    Object.entries(STATUS.intro_styles).forEach(([k, l]) => $("#intro_style").add(new Option(l, k)));
    restoreStyle();
  }
}

/* ------------------------------------------------------------------ estilo */
const STYLE_IDS = ["voice", "voice_rate", "voice_volume", "logo", "logo_corner", "logo_size", "intro", "intro_style", "subs", "sub_color", "sub_active", "sub_size",
  "fx_hook", "fx_cut_silence", "fx_loudnorm", "fx_zoom_cuts", "fx_slow_zoom", "fx_progress", "fx_vignette", "fx_split", "fx_cinema", "fx_flash", "autoframe"];
let logoPath = "";
function getStyle() {
  const s = { voice_mode: $("input[name=voice_mode]:checked").value, logo_path: logoPath };
  STYLE_IDS.forEach((id) => { const el = $("#" + id); s[id] = el.type === "checkbox" ? el.checked : el.type === "range" ? +el.value : el.value; });
  return s;
}
function saveStyle() {
  localStorage.setItem("style", JSON.stringify(getStyle()));
  localStorage.setItem("form", JSON.stringify({ dur: $("#dur").value, durCustom: $("#durCustom").value, count: $("#count").value, quality: $("#quality").value, prefix: $("#prefix").value }));
  syncStyleUI();
}
function restoreStyle() {
  try {
    const s = JSON.parse(localStorage.getItem("style") || "{}");
    STYLE_IDS.forEach((id) => { if (id in s) { const el = $("#" + id); if (el.type === "checkbox") el.checked = s[id]; else el.value = s[id]; } });
    if (s.voice_mode) { const r = $(`input[name=voice_mode][value=${s.voice_mode}]`); if (r) r.checked = true; }
    if (s.logo_path) { logoPath = s.logo_path; const p = $("#logoPreview"); p.src = "/media/asset/" + s.logo_path.split(/[\\/]/).pop(); p.classList.remove("hidden"); }
    const f = JSON.parse(localStorage.getItem("form") || "{}");
    ["dur", "durCustom", "count", "quality", "prefix"].forEach((k) => { if (f[k]) $("#" + k).value = f[k]; });
  } catch { /* nada */ }
  syncStyleUI();
}
function syncStyleUI() {
  const r = +$("#voice_rate").value;
  $("#rateOut").textContent = (r >= 0 ? "+" : "") + r + "%";
  $("#volOut").textContent = $("#voice_volume").value + "%";
  $("#logoSizeOut").textContent = $("#logo_size").value + "%";
  $(".voice-opts").style.opacity = $("input[name=voice_mode]:checked").value === "none" ? 0.45 : 1;
  const pv = $("#subPreview");
  pv.style.color = $("#sub_color").value;
  $(".act", pv).style.color = $("#sub_active").value;
  $("#durCustomWrap").classList.toggle("hidden", $("#dur").value !== "custom");
  $("#q4k").classList.toggle("hidden", $("#quality").value !== "2160");
}
$$("#tab-crear input, #tab-crear select").forEach((el) => el.addEventListener("input", saveStyle));
$("#logoFile").addEventListener("change", async (e) => {
  const f = e.target.files[0];
  if (!f) return;
  const fd = new FormData(); fd.append("file", f);
  try {
    const r = await api("/api/logo", { method: "POST", body: fd });
    logoPath = r.logo_path;
    $("#logoPreview").src = r.url; $("#logoPreview").classList.remove("hidden");
    $("#logo").checked = true; saveStyle();
  } catch (err) { alert(err.message); }
});

/* ------------------------------------------------------------------ subir video */
let upload = null;
$("#file").addEventListener("change", (e) => {
  const f = e.target.files[0];
  if (!f) return;
  const info = $("#uploadInfo");
  info.classList.remove("hidden");
  info.innerHTML = `<span>Subiendo ${esc(f.name)}… <b id="upPct">0%</b></span>`;
  const fd = new FormData(); fd.append("file", f);
  const xhr = new XMLHttpRequest();
  xhr.open("POST", "/api/upload");
  xhr.upload.onprogress = (ev) => { if (ev.lengthComputable) $("#upPct").textContent = Math.round(ev.loaded / ev.total * 100) + "%"; };
  xhr.onload = () => {
    let d = {}; try { d = JSON.parse(xhr.responseText); } catch { }
    if (xhr.status !== 200) { info.innerHTML = `<span class="muted">⚠ ${esc(d.error || "No se pudo subir el archivo")}</span>`; upload = null; return; }
    upload = d;
    $("#url").value = "";
    info.innerHTML = `<span>📁 ${esc(d.name)} · ${fmt(d.duration)} · ${d.size_mb} MB</span><button class="btn ghost small" id="upX">Quitar</button>`;
    $("#upX").onclick = () => { upload = null; info.classList.add("hidden"); $("#file").value = ""; };
  };
  xhr.onerror = () => { info.innerHTML = "⚠ Error de conexión al subir."; };
  xhr.send(fd);
});
$("#url").addEventListener("input", () => { if ($("#url").value && upload) { upload = null; $("#uploadInfo").classList.add("hidden"); } });

/* ------------------------------------------------------------------ seguimiento de tareas (SSE) */
function follow(jobId, onSnap) {
  let count = 0;
  const es = new EventSource(`/api/jobs/${jobId}/events`);
  es.onmessage = (ev) => {
    const s = JSON.parse(ev.data);
    const first = s.log_count - s.logs.length;
    const fresh = s.logs.filter((_, i) => first + i >= count);
    count = Math.max(count, s.log_count);
    onSnap(s, fresh);
    if (["listo", "error", "cancelado"].includes(s.status)) es.close();
  };
  es.onerror = () => { /* el navegador reintenta solo */ };
  return es;
}
function appendLog(el, lines) {
  if (!lines.length) return;
  const atBottom = el.scrollTop + el.clientHeight >= el.scrollHeight - 30;
  el.textContent += lines.join("\n") + "\n";
  if (atBottom) el.scrollTop = el.scrollHeight;
}

/* ------------------------------------------------------------------ crear clips */
let createJob = null;
$("#analyze").addEventListener("click", async () => {
  const url = $("#url").value.trim();
  if (!url && !upload) { alert("Pega una URL o sube un video de tu PC."); return; }
  const dur = $("#dur").value === "custom" ? +$("#durCustom").value : +$("#dur").value;
  const body = {
    url: upload ? "" : url, upload_id: upload?.upload_id, upload_name: upload?.name,
    start: $("#desde").value.trim(), end: $("#hasta").value.trim(), clip_dur: dur,
    count: +$("#count").value, quality: $("#quality").value, prefix: $("#prefix").value.trim() || "clip", style: getStyle(),
  };
  try {
    $("#analyze").disabled = true;
    const r = await api("/api/jobs/create", { method: "POST", body });
    startCreateUI(r.job_id);
  } catch (e) { alert(e.message); $("#analyze").disabled = false; }
});
function startCreateUI(jobId) {
  createJob = jobId;
  localStorage.setItem("createJob", jobId);
  $("#analyze").disabled = true;
  $("#createProgress").classList.remove("hidden");
  $("#cError").classList.add("hidden");
  $("#cLog").textContent = "";
  $("#cClips").innerHTML = "";
  $("#createResults").classList.add("hidden");
  $("#moreBtn").classList.add("hidden");
  $("#cCancel").classList.remove("hidden");
  $("#zipBtn").href = `/api/jobs/${jobId}/zip`;
  $("#createProgress").scrollIntoView({ behavior: "smooth", block: "nearest" });
  follow(jobId, (s, fresh) => {
    appendLog($("#cLog"), fresh);
    $("#cBar").style.width = (s.progress * 100).toFixed(1) + "%";
    $("#cStage").textContent = s.status === "listo" ? s.stage : s.status === "error" ? "Hubo un problema" : s.status === "cancelado" ? "Cancelado" : s.stage;
    $("#cText").textContent = s.total ? `Listo: ${s.done} de ${s.total} · ${s.elapsed}s` : `${Math.round(s.progress * 100)}% · ${s.elapsed}s`;
    if (s.clips.length) {
      $("#createResults").classList.remove("hidden");
      renderClips($("#cClips"), s.clips, { mode: "crear" });
    }
    renderDisc($("#cDisc"), s.discarded);
    $("#cDiscWrap").classList.toggle("hidden", !s.discarded.length);
    if (s.status === "error") { const e = $("#cError"); e.innerHTML = `<b>${esc(s.error)}</b>${s.error_detail ? `<br><small class="muted">${esc(s.error_detail).slice(0, 400)}</small>` : ""}`; e.classList.remove("hidden"); }
    if (["listo", "error", "cancelado"].includes(s.status)) {
      $("#analyze").disabled = false; $("#cCancel").classList.add("hidden"); localStorage.removeItem("createJob");
      $("#moreBtn").classList.toggle("hidden", !(s.clips[0] && s.clips[0].can_more));
      if (s.status === "listo") $("#cBar").style.width = "100%";
    }
  });
}
$("#cCancel").addEventListener("click", () => { if (createJob) api(`/api/jobs/${createJob}/cancel`, { method: "POST" }); });

/* ------------------------------------------------------------------ tarjetas de clips */
function clipCard(c, opts = {}) {
  const el = document.createElement("article");
  el.className = "clip";
  el.dataset.id = c.id;
  let media;
  if (c.url) media = `<video src="${c.url}" ${c.thumb ? `poster="${c.thumb}"` : ""} controls preload="none" playsinline></video>`;
  else if (c.preview_url) media = `<div class="quick"><video src="${c.preview_url}" controls preload="metadata" playsinline muted></video></div>`;
  else if (c.status === "error") media = `<div class="ph">No se pudo crear este clip.<br>Mira el detalle técnico.</div>`;
  else media = `<div class="ph">Preparando vista rápida…</div>`;
  const tags = [];
  if (c.status === "editando") tags.push('<span class="tag edit">Editando…</span>');
  if (c.status === "error") tags.push('<span class="tag err">Error</span>');
  if (c.status === "listo" && opts.mode !== "crear") tags.push(c.framing_ok ? '<span class="tag ok">Encuadre OK</span>' : '<span class="tag warn">Revisar encuadre</span>');
  if (c.status === "listo" && opts.mode === "crear" && !c.framing_ok) tags.push('<span class="tag warn">Revisar encuadre</span>');
  const acts = [];
  if (opts.mode !== "crear") acts.push(`<button data-act="sheet">Ver hoja de control</button>`);
  if (c.download) acts.push(`<a href="${c.download}" download>Descargar</a>`);
  if (c.status === "listo" && c.url) acts.push(`<button data-act="edit">Editar</button><button data-act="reframe">Ajustar encuadre</button>`);
  if (opts.mode === "vivo" && c.status === "listo") acts.push(`<button data-act="narrate">Pasar a narrado</button>`);
  if (opts.mode === "lib") acts.push(`<button data-act="narrate">Pasar a narrado</button><button data-act="del" class="del">Borrar</button>`);
  const pick = opts.mode === "lib" ? `<label class="pick" title="Seleccionar"><input type="checkbox" aria-label="Seleccionar clip"></label>` : "";
  el.innerHTML = `${pick}${media}<div class="body">
    <h3>${esc(c.title)}</h3>
    <div class="meta"><span class="viral">${c.viral}% viral</span>${opts.mode === "crear" ? "" : `<span>${esc(c.range)}</span>`}<span>${Math.round(c.duration || 0)} s</span>${c.size_mb ? `<span>${c.size_mb} MB</span>` : ""}</div>
    ${opts.mode === "lib" ? `<div class="meta"><span>${esc(srcLabel(c.source_type))}</span><span>${new Date(c.created_at * 1000).toLocaleDateString("es")}</span></div>` : ""}
    ${tags.length ? `<div class="meta">${tags.join("")}</div>` : ""}
    <div class="actions">${acts.join("")}</div></div>`;
  if (opts.mode === "lib") {
    $(".pick input", el).addEventListener("change", (e) => toggleSel(c.id, e.target.checked));
  }
  el.addEventListener("click", (e) => {
    const b = e.target.closest("[data-act]");
    // en modo selección, tocar la tarjeta (fuera del video y los enlaces) la marca o desmarca
    if (!b && el.closest(".selecting") && !e.target.closest("video, a, button, label")) {
      toggleSel(c.id, !selected.has(c.id));
      return;
    }
    if (!b) return;
    if (b.dataset.act === "sheet") openSheet(c.id);
    if (b.dataset.act === "reframe") openReframe(c.id);
    if (b.dataset.act === "edit") openEditor(c.id);
    if (b.dataset.act === "narrate") narrate(c.id, b);
    if (b.dataset.act === "del") delClip(c.id, el);
  });
  return el;
}
function renderClips(container, clips, opts) {
  // Reutiliza las tarjetas que no cambiaron (para no cortar un video que se está viendo)
  const existing = new Map($$(".clip", container).map((e) => [e.dataset.id, e]));
  const frag = document.createDocumentFragment();
  clips.map((c) => clipOverrides[c.id] || c).forEach((c) => {
    const sig = `${c.status}|${c.url}|${c.preview_url}|${c.title}`;
    let el = existing.get(c.id);
    if (!el || el.dataset.sig !== sig) { el = clipCard(c, opts); el.dataset.sig = sig; }
    frag.appendChild(el);
  });
  container.innerHTML = "";
  container.appendChild(frag);
}
function renderDisc(ul, list) {
  if (!list || !list.length) return;
  ul.innerHTML = list.map((d) => `<li><span class="score">${d.score}</span><span class="t">${esc(d.range)} · ${esc(d.title || "(sin título)")}</span><span class="why"><b>${esc(d.reason)}</b>${d.why ? " — " + esc(d.why) : ""}</span></li>`).join("");
}
const srcLabel = (s) => ({ youtube: "YouTube", kick: "Kick", twitch: "Twitch", vivo: "En vivo", archivo: "Archivo de PC", url: "Enlace", otro: "Otro" }[s] || s || "");

async function openSheet(id) {
  try {
    const c = await api(`/api/clips/${id}`);
    $("#shTitle").textContent = c.title;
    $("#shBody").innerHTML = `
      <div class="meta mono muted">${c.viral}% viral · ${esc(c.range)} · ${Math.round(c.duration)} s ${c.size_mb ? "· " + c.size_mb + " MB" : ""}</div>
      <h3>Para publicar</h3>
      <div class="pub" id="shPub">${c.caption || c.hashtags?.length ? `${esc(c.caption)}<div class="tags">${esc(tagLine(c.hashtags))}</div>` : `<span class="muted">Todavía sin descripción.</span>`}</div>
      <div class="row center" style="margin-top:8px">
        <button class="btn ghost small" id="shCopy" ${c.caption || c.hashtags?.length ? "" : "disabled"}>Copiar texto</button>
        <button class="btn ghost small" id="shGen">${c.caption ? "Reescribir con IA" : "Escribir con IA"}</button>
        ${c.status === "listo" && c.src_ok ? `<button class="btn ghost small" id="shEdit">Editar clip</button>` : ""}
        ${c.can_more && c.src_ok ? `<button class="btn ghost small" id="shMore">Buscar más clips de este video</button>` : ""}
      </div>
      <h3>Por qué se eligió</h3><p>${esc(c.reason || "—")}</p>
      ${c.topic ? `<p class="muted">Tema: ${esc(c.topic)}</p>` : ""}
      ${c.chat ? `<h3>Chat</h3><p>${esc(c.chat)}</p>` : ""}
      <h3>Decisiones de la IA</h3><ul>${(c.decisions || []).map((d) => `<li>${esc(d)}</li>`).join("") || "<li>—</li>"}</ul>
      <h3>Transcripción</h3><div class="tx">${esc(c.transcript || "—")}</div>
      ${c.source_url ? `<h3>Origen</h3><p><a href="${esc(c.source_url)}" target="_blank" rel="noopener">${esc(c.source_title || c.source_url)}</a></p>` : ""}`;
    $("#sheet").showModal();
    let pub = { caption: c.caption, hashtags: c.hashtags || [] };
    $("#shCopy").addEventListener("click", () => copyText(pubText(pub), $("#shCopy")));
    $("#shGen").addEventListener("click", async () => {
      const b = $("#shGen"); b.disabled = true; b.textContent = "Escribiendo…";
      try {
        const r = await api(`/api/clips/${id}/caption`, { method: "POST" });
        pub = { caption: r.caption, hashtags: r.hashtags };
        $("#shPub").innerHTML = `${esc(r.caption)}<div class="tags">${esc(tagLine(r.hashtags))}</div>`
          + (r.title && r.title !== c.title ? `<div class="muted" style="margin-top:8px">Título propuesto: <b>${esc(r.title)}</b> (aplícalo con "Editar clip")</div>` : "");
        $("#shCopy").disabled = false; b.textContent = "Reescribir con IA";
      } catch (e) { alert(e.message); b.textContent = "Escribir con IA"; }
      b.disabled = false;
    });
    $("#shEdit")?.addEventListener("click", () => { $("#sheet").close(); openEditor(id); });
    $("#shMore")?.addEventListener("click", () => { $("#sheet").close(); openMore(id); });
  } catch (e) { alert(e.message); }
}
const tagLine = (tags) => (tags || []).map((t) => "#" + t).join(" ");
const pubText = (p) => [p.caption, tagLine(p.hashtags)].filter(Boolean).join("\n\n");
async function copyText(text, btn) {
  try { await navigator.clipboard.writeText(text); }
  catch { const t = document.createElement("textarea"); t.value = text; document.body.appendChild(t); t.select(); document.execCommand("copy"); t.remove(); }
  const old = btn.textContent; btn.textContent = "✓ Copiado"; setTimeout(() => (btn.textContent = old), 1500);
}
function replaceClipEverywhere(id, nc) {
  clipOverrides[id] = nc;
  $$(`.clip[data-id="${id}"]`).forEach((el) => {
    const mode = el.closest("#bClips") ? "lib" : el.closest("#lClips") ? "vivo" : "crear";
    const fresh = clipCard(nc, { mode }); fresh.dataset.sig = "override"; el.replaceWith(fresh);
  });
  if (typeof updateSel === "function" && $("#bClips .clip")) updateSel();
}

/* ------------------------------------------------------------------ editar clip */
let ed = null;   // {id, clip}
async function openEditor(id) {
  ed = { id, clip: null };
  $("#edMsg").textContent = "Cargando…"; $("#edSave").disabled = true;
  $("#editor").showModal();
  try {
    const c = await api(`/api/clips/${id}`);
    ed.clip = c;
    $("#edVideo").src = c.url || ""; $("#edTitle").value = c.title;
    $("#edStart").value = 0; $("#edEnd").value = 0;
    $("#edHookWrap").classList.toggle("hidden", !c.has_hook); $("#edHook").checked = true;
    $("#edText").value = c.sub_text || ""; $("#edCaption").value = c.caption || "";
    $("#edTags").value = tagLine(c.hashtags);
    $("#edMsg").textContent = c.src_ok ? "" : "⚠ El video original ya se borró: solo puedes cambiar la descripción y los hashtags.";
    $("#edSave").disabled = false;
  } catch (e) { $("#edMsg").textContent = "⚠ " + e.message; }
}
$("#edCapAI").addEventListener("click", async () => {
  if (!ed) return;
  const b = $("#edCapAI"); b.disabled = true; b.textContent = "Escribiendo…";
  try {
    const r = await api(`/api/clips/${ed.id}/caption`, { method: "POST" });
    $("#edCaption").value = r.caption; $("#edTags").value = tagLine(r.hashtags);
    if (r.title && r.title !== $("#edTitle").value) { $("#edTitle").value = r.title; $("#edMsg").textContent = "La IA también propone un título nuevo: guárdalo si te gusta (se regenera el clip)."; }
  } catch (e) { alert(e.message); }
  b.disabled = false; b.textContent = "Escribir descripción con IA";
});
$("#edSave").addEventListener("click", async () => {
  if (!ed || !ed.clip) return;
  const c = ed.clip, btn = $("#edSave");
  const text = $("#edText").value.trim();
  const body = {
    title: $("#edTitle").value.trim() || c.title, d_start: +$("#edStart").value || 0, d_end: +$("#edEnd").value || 0,
    text: text && text !== (c.sub_text || "").trim() ? text : null, hook: c.has_hook ? $("#edHook").checked : false,
    caption: $("#edCaption").value.trim(), hashtags: $("#edTags").value.split(/[\s,]+/).filter(Boolean),
  };
  if (Math.abs(body.d_start) > 15 || Math.abs(body.d_end) > 15) { $("#edMsg").textContent = "⚠ Máximo 15 segundos."; return; }
  btn.disabled = true;
  try {
    const r = await api(`/api/clips/${ed.id}/edit`, { method: "POST", body });
    if (r.saved) { $("#edMsg").textContent = "✓ Guardado."; replaceClipEverywhere(ed.id, r.clip); setTimeout(() => $("#editor").close(), 600); btn.disabled = false; return; }
    const id = ed.id;
    follow(r.job_id, (s) => {
      if (s.status === "listo" && s.clips[0]) {
        replaceClipEverywhere(id, s.clips[0]);
        $("#edMsg").textContent = "✓ Clip actualizado."; btn.disabled = false;
        setTimeout(() => $("#editor").close(), 700);
      } else if (s.status === "error") { $("#edMsg").textContent = "⚠ " + s.error; btn.disabled = false; }
      else $("#edMsg").textContent = `Regenerando el clip… ${Math.round(s.progress * 100)}%`;
    });
  } catch (e) { $("#edMsg").textContent = "⚠ " + e.message; btn.disabled = false; }
});

/* ------------------------------------------------------------------ buscar más clips */
let moreFrom = null;
function openMore(id) {
  moreFrom = id;
  const dur = $("#dur").value === "custom" ? +$("#durCustom").value : +$("#dur").value;
  if (dur) $("#moDur").value = dur;
  $("#moMsg").textContent = ""; $("#moGo").disabled = false;
  $("#more").showModal();
}
$("#moGo").addEventListener("click", async () => {
  if (!moreFrom) return;
  if (createJob && !$("#cCancel").classList.contains("hidden")) { $("#moMsg").textContent = "⚠ Espera a que termine la tarea de 'Crear clips' en curso."; return; }
  $("#moGo").disabled = true;
  try {
    const r = await api(`/api/clips/${moreFrom}/more`, { method: "POST", body: { count: +$("#moCount").value, clip_dur: +$("#moDur").value, style: getStyle(), quality: $("#quality").value } });
    $("#more").close();
    showTab("crear");
    startCreateUI(r.job_id);
  } catch (e) { $("#moMsg").textContent = "⚠ " + e.message; $("#moGo").disabled = false; }
});
$("#moreBtn").addEventListener("click", () => { const first = $("#cClips .clip"); if (first) openMore(first.dataset.id); });
async function narrate(id, btn) {
  btn.disabled = true; btn.textContent = "Narrando…";
  try {
    const r = await api(`/api/clips/${id}/narrate`, { method: "POST", body: { style: { voice: $("#voice").value, voice_rate: +$("#voice_rate").value, voice_volume: +$("#voice_volume").value } } });
    follow(r.job_id, (s) => {
      if (s.status === "listo") {
        btn.textContent = "✓ Narrado (en Biblioteca)";
        if ($("#tab-biblioteca").classList.contains("active")) loadLibrary();
        else if (liveJob) { liveClipsExtra.unshift(...s.clips); renderClips($("#lClips"), [...liveClipsExtra, ...lastLiveClips], { mode: "vivo" }); }
      }
      else if (s.status === "error") { btn.textContent = "Error al narrar"; btn.disabled = false; alert(s.error); }
      else btn.textContent = `Narrando… ${Math.round(s.progress * 100)}%`;
    });
  } catch (e) { alert(e.message); btn.disabled = false; btn.textContent = "Pasar a narrado"; }
}
/* ------------------------------------------------------------------ ajustar encuadre */
const clipOverrides = {};   // clips regenerados: sustituyen a la versión vieja en todas las listas
let rf = null;              // {id, w, h, x, y}
async function openReframe(id) {
  rf = { id, x: null, y: null, w: 16, h: 9 };
  $("#rfMsg").textContent = "Cargando fotogramas…";
  $("#rfApply").disabled = true;
  $("#rfBox").classList.add("hidden"); $("#rfDot").classList.add("hidden");
  $("#rfThumbs").innerHTML = ""; $("#rfImg").removeAttribute("src");
  $("#reframe").showModal();
  try {
    const d = await api(`/api/clips/${id}/frames`);
    rf.w = d.width; rf.h = d.height;
    $("#rfZoom").value = d.focus.zoom || 1;
    $("#rfThumbs").innerHTML = d.frames.map((f, i) => `<img src="${f.url}" data-i="${i}" title="Segundo ${f.time}" class="${i === 1 ? "on" : ""}">`).join("");
    $("#rfImg").src = d.frames[1].url;
    $$("#rfThumbs img").forEach((im) => im.addEventListener("click", () => {
      $$("#rfThumbs img").forEach((x) => x.classList.toggle("on", x === im));
      $("#rfImg").src = im.src;
    }));
    if (d.focus.x != null) { rf.x = d.focus.x; rf.y = d.focus.y ?? 0.4; }
    $("#rfMsg").textContent = "Puedes cambiar de fotograma abajo para ver a la persona en otros momentos.";
    drawReframe();
  } catch (e) { $("#rfMsg").textContent = "⚠ " + e.message; }
}
function drawReframe() {
  const z = +$("#rfZoom").value;
  $("#rfZoomOut").textContent = "×" + z.toFixed(2);
  if (!rf || rf.x == null) return;
  // tamaño del recuadro vertical respecto a la imagen original (igual que en el render)
  const bw = Math.min(1, (rf.h * 9 / 16) / rf.w) / z, bh = 1 / z;
  const left = Math.min(Math.max(rf.x - bw / 2, 0), 1 - bw);
  const top = Math.min(Math.max(rf.y - bh * 0.38, 0), 1 - bh);
  Object.assign($("#rfBox").style, { left: left * 100 + "%", top: top * 100 + "%", width: bw * 100 + "%", height: bh * 100 + "%" });
  Object.assign($("#rfDot").style, { left: rf.x * 100 + "%", top: rf.y * 100 + "%" });
  $("#rfBox").classList.remove("hidden"); $("#rfDot").classList.remove("hidden");
  $("#rfApply").disabled = false;
}
$("#rfStage").addEventListener("click", (e) => {
  if (!rf || !$("#rfImg").src) return;
  const r = $("#rfImg").getBoundingClientRect();
  rf.x = Math.min(1, Math.max(0, (e.clientX - r.left) / r.width));
  rf.y = Math.min(1, Math.max(0, (e.clientY - r.top) / r.height));
  drawReframe();
});
$("#rfZoom").addEventListener("input", drawReframe);
$("#rfApply").addEventListener("click", async () => {
  if (!rf || rf.x == null) return;
  const id = rf.id, btn = $("#rfApply");
  btn.disabled = true;
  try {
    const r = await api(`/api/clips/${id}/reframe`, { method: "POST", body: { x: rf.x, y: rf.y, zoom: +$("#rfZoom").value } });
    follow(r.job_id, (s) => {
      if (s.status === "listo" && s.clips[0]) {
        const nc = s.clips[0];
        clipOverrides[id] = nc;
        $$(`.clip[data-id="${id}"]`).forEach((el) => {
          const mode = el.closest("#bClips") ? "lib" : el.closest("#lClips") ? "vivo" : "crear";
          const fresh = clipCard(nc, { mode }); fresh.dataset.sig = "override"; el.replaceWith(fresh);
        });
        if (typeof updateSel === "function" && $("#bClips .clip")) updateSel();
        $("#rfMsg").textContent = "✓ Encuadre aplicado.";
        setTimeout(() => $("#reframe").close(), 700);
      } else if (s.status === "error") { $("#rfMsg").textContent = "⚠ " + s.error; btn.disabled = false; }
      else $("#rfMsg").textContent = `Regenerando el clip… ${Math.round(s.progress * 100)}%`;
    });
  } catch (e) { $("#rfMsg").textContent = "⚠ " + e.message; btn.disabled = false; }
});

async function delClip(id, el) {
  if (!confirm("¿Borrar este clip? Se elimina el archivo de tu PC.")) return;
  try { await api(`/api/clips/${id}`, { method: "DELETE" }); el.remove(); } catch (e) { alert(e.message); }
}

/* ------------------------------------------------------------------ en vivo */
let liveJob = null, hls = null, liveClipsExtra = [], lastLiveClips = [];
$("#lStart").addEventListener("click", async () => {
  const url = $("#lUrl").value.trim();
  if (!url) { alert("Pega la URL del directo."); return; }
  const f = JSON.parse(localStorage.getItem("form") || "{}");
  try {
    $("#lStart").disabled = true;
    const full = $("#lFull").checked;
    if (full && !$("#lRecDir").value.trim()) { alert("Elige la unidad y la carpeta donde guardar el directo completo."); $("#lStart").disabled = false; return; }
    saveRecPrefs();
    const r = await api("/api/live/start", { method: "POST", body: { url, clip_dur: +$("#lDur").value, max_clips: +$("#lMax").value, quality: f.quality || "1080", style: getStyle(),
      full_rec: full, rec_dir: $("#lRecDir").value.trim(), rec_quality: $("#lRecQ").value, rec_cleanup: $("#lRecClean").checked } });
    startLiveUI(r.job_id, r.player);
  } catch (e) { alert(e.message); $("#lStart").disabled = false; }
});
/* ---- guardar el directo completo */
let DRIVES = null;
const recPrefs = () => { try { return JSON.parse(localStorage.getItem("liveRec") || "{}"); } catch { return {}; } };
function saveRecPrefs() {
  try { localStorage.setItem("liveRec", JSON.stringify({ on: $("#lFull").checked, dir: $("#lRecDir").value.trim(), q: $("#lRecQ").value, clean: $("#lRecClean").checked })); } catch { }
}
async function loadDrives() {
  if (DRIVES) return;
  try { DRIVES = await api("/api/drives"); } catch (e) {
    $("#lDrive").innerHTML = '<option value="">—</option>';
    $("#lRecHint").textContent = "⚠ " + (/not found/i.test(e.message)
      ? "La app que está abierta es una versión anterior. Cierra la ventana negra de ClipViral y ábrela otra vez con iniciar.bat para activar esta opción."
      : e.message);
    return;
  }
  const pr = recPrefs();
  $("#lDrive").innerHTML = DRIVES.drives.map((d) => `<option value="${esc(d.root)}">${esc(d.label)} · ${mb(d.free)} libres</option>`).join("");
  $("#lRecQ").innerHTML = DRIVES.qualities.map((q) => `<option value="${q.id}">${esc(q.label)}</option>`).join("");
  $("#lRecQ").value = pr.q || "1080";
  // por defecto, la unidad con más espacio libre que no sea C:
  const best = [...DRIVES.drives].sort((a, b) => (b.root.startsWith("C") ? -1 : 0) - (a.root.startsWith("C") ? -1 : 0) || b.free - a.free)[0];
  const dir = pr.dir || (best ? best.root + "ClipViral Directos" : "");
  $("#lRecDir").value = dir;
  const d = DRIVES.drives.find((x) => dir.toUpperCase().startsWith(x.root.toUpperCase()));
  if (d) $("#lDrive").value = d.root;
  recHint();
}
function recHint() {
  if (!DRIVES) return;
  const q = DRIVES.qualities.find((x) => x.id === $("#lRecQ").value) || DRIVES.qualities[0];
  const dir = $("#lRecDir").value.trim().toUpperCase();
  const d = DRIVES.drives.find((x) => dir.startsWith(x.root.toUpperCase()));
  const how = q.id === "original" ? "sin recomprimir" : `comprimido con ${DRIVES.encoder}`;
  $("#lRecHint").textContent = `≈ ${q.gb_h.toFixed(1)} GB por hora, ${how}.` +
    (d ? ` En ${d.label} caben unas ${Math.max(0, Math.floor((d.free - 1.5e9) / (q.gb_h * 1e9)))} horas.` : "") +
    " Los clips se siguen creando desde la señal original, con su calidad completa.";
}
$("#lFull").addEventListener("change", () => { $("#lFullOpts").classList.toggle("hidden", !$("#lFull").checked); if ($("#lFull").checked) loadDrives(); saveRecPrefs(); });
$("#lDrive").addEventListener("change", () => {
  const root = $("#lDrive").value, cur = $("#lRecDir").value.trim();
  const sub = cur.replace(/^[A-Za-z]:\\?/, "") || "ClipViral Directos";
  $("#lRecDir").value = root + sub; recHint(); saveRecPrefs();
});
$("#lRecDir").addEventListener("input", () => { recHint(); saveRecPrefs(); });
$("#lRecQ").addEventListener("change", () => { recHint(); saveRecPrefs(); });
$("#lRecClean").addEventListener("change", saveRecPrefs);
(() => { const pr = recPrefs(); if (pr.on) { $("#lFull").checked = true; $("#lFullOpts").classList.remove("hidden"); loadDrives(); } if (pr.clean === false) $("#lRecClean").checked = false; })();
$("#lOpenRec").addEventListener("click", async () => { try { await api(`/api/live/${liveJob}/open_recording`, { method: "POST" }); } catch (e) { alert(e.message); } });

function setPlayer(p) {
  const box = $("#player");
  if (hls) { hls.destroy(); hls = null; }
  if (p && p.type === "iframe") box.innerHTML = `<iframe src="${esc(p.src)}" allow="autoplay; fullscreen" allowfullscreen></iframe>`;
  else box.innerHTML = '<span>Conectando…</span>';
}
function playRecorded() {
  if (!liveJob) return;
  const src = `/live/${liveJob}/index.m3u8`;
  const box = $("#player");
  box.innerHTML = '<video controls autoplay muted playsinline></video>';
  const v = $("video", box);
  if (window.Hls && Hls.isSupported()) {
    hls = new Hls(); hls.loadSource(src); hls.attachMedia(v);
    hls.on(Hls.Events.ERROR, (_e, d) => { if (d.fatal) setTimeout(() => { if (hls) hls.loadSource(src); }, 5000); });
  }
  else if (v.canPlayType("application/vnd.apple.mpegurl")) v.src = src;
  else box.innerHTML = "<span>Tu navegador no puede reproducir lo grabado.</span>";
}
$("#toRecorded").addEventListener("click", playRecorded);
let playerSet = false;
function startLiveUI(jobId, player) {
  liveJob = jobId; liveClipsExtra = []; playerSet = false;
  localStorage.setItem("liveJob", jobId);
  $("#liveArea").classList.remove("hidden");
  $("#lError").classList.add("hidden");
  $("#lLog").textContent = "";
  $("#lStart").disabled = true; $("#lStop").disabled = false;
  $("#lLiveTag").classList.remove("off"); $("#lLiveTag").textContent = "● EN VIVO";
  setPlayer(player);
  if (player && player.type === "iframe") playerSet = true;
  follow(jobId, (s, fresh) => {
    appendLog($("#lLog"), fresh);
    const x = s.extra || {};
    if (!playerSet && x.player && x.player.type === "iframe") { setPlayer(x.player); playerSet = true; }
    if (!playerSet && x.player && x.player.type === "none" && x.hls) { playerSet = true; setTimeout(playRecorded, 12000); }
    $("#lClock").textContent = fmt(x.rec_seconds || 0);
    $("#lStages").innerHTML = (x.stages || []).map((st) => `<li class="${st.state}"><span class="ind"></span><span class="lbl">${esc(st.label)}</span><span class="info">${esc(st.info)}</span></li>`).join("");
    $("#lOpenRec").classList.toggle("hidden", !x.rec_file);
    if (x.max_clips) $("#lCount").textContent = `${x.chosen || 0} de ${x.max_clips} clips`;
    $("#lMoreBtn").disabled = ["listo", "error", "cancelado"].includes(s.status);
    if (s.discarded.length) renderDisc($("#lDisc"), s.discarded);
    lastLiveClips = s.clips;
    if (s.clips.length || liveClipsExtra.length) renderClips($("#lClips"), [...liveClipsExtra, ...s.clips], { mode: "vivo" });
    if (x.summary) { $("#lSummaryBox").textContent = x.summary; $("#lSummaryBox").classList.remove("hidden"); }
    if (s.status === "error") { $("#lError").innerHTML = `<b>${esc(s.error)}</b>`; $("#lError").classList.remove("hidden"); }
    if (["listo", "error", "cancelado"].includes(s.status)) {
      $("#lStart").disabled = false; $("#lStop").disabled = true;
      $("#lLiveTag").classList.add("off"); $("#lLiveTag").textContent = "TERMINADO";
      localStorage.removeItem("liveJob");
    }
  });
}
$("#lStop").addEventListener("click", async () => {
  if (!liveJob || !confirm("¿Parar la grabación? Los clips que ya están en cola se terminarán de crear.")) return;
  $("#lStop").disabled = true;
  await api(`/api/live/${liveJob}/stop`, { method: "POST" }).catch((e) => alert(e.message));
});
$("#lMoreBtn").addEventListener("click", async () => {
  if (!liveJob) return;
  const n = +$("#lMoreN").value || 15, b = $("#lMoreBtn");
  b.disabled = true;
  try { const r = await api(`/api/live/${liveJob}/more`, { method: "POST", body: { count: n } }); b.textContent = `Pedidos (límite ${r.max_clips})`; setTimeout(() => { b.textContent = "Pedir más clips"; }, 4000); }
  catch (e) { alert(e.message); }
  b.disabled = false;
});
$("#lSummary").addEventListener("click", async () => {
  if (!liveJob) return;
  const b = $("#lSummary"); b.disabled = true; b.textContent = "Resumiendo…";
  try { const r = await api(`/api/live/${liveJob}/summary`, { method: "POST" }); $("#lSummaryBox").textContent = r.summary; $("#lSummaryBox").classList.remove("hidden"); }
  catch (e) { alert(e.message); }
  b.disabled = false; b.textContent = "Crear resumen";
});

/* ------------------------------------------------------------------ biblioteca */
let libTimer = null;
async function loadLibrary() {
  const q = new URLSearchParams({ search: $("#bSearch").value, source: $("#bSource").value, date_from: $("#bFrom").value, date_to: $("#bTo").value });
  try {
    const list = await api("/api/clips?" + q);
    $("#bCount").textContent = list.length ? `${list.length} clip${list.length > 1 ? "s" : ""}` : "No hay clips con esos filtros.";
    const shown = list.filter((c) => c.status !== "error");
    renderClips($("#bClips"), shown, { mode: "lib" });
    const ids = new Set(shown.map((c) => c.id));
    [...selected].forEach((id) => { if (!ids.has(id)) selected.delete(id); });
    updateSel();
  } catch (e) { $("#bCount").textContent = e.message; }
}

/* selección múltiple para borrar */
const selected = new Set();
function toggleSel(id, on) { on ? selected.add(id) : selected.delete(id); updateSel(); }
function updateSel() {
  const n = selected.size;
  $("#bSelDel").textContent = `Borrar seleccionados (${n})`;
  $("#bSelDel").disabled = !n;
  const all = $$("#bClips .clip");
  $("#bSelAll").textContent = all.length && n === all.length ? "Quitar selección" : "Seleccionar todos";
  all.forEach((el) => {
    const on = selected.has(el.dataset.id);
    el.classList.toggle("picked", on);
    const cb = $(".pick input", el);
    if (cb) cb.checked = on;
  });
}
function setSelMode(on) {
  $("#bClips").classList.toggle("selecting", on);
  $("#bSelTools").classList.toggle("hidden", !on);
  $("#bSelMode").classList.toggle("hidden", on);
  if (!on) selected.clear();
  updateSel();
}
$("#bSelMode").addEventListener("click", () => setSelMode(true));
$("#bSelCancel").addEventListener("click", () => setSelMode(false));
$("#bSelAll").addEventListener("click", () => {
  const all = $$("#bClips .clip").map((el) => el.dataset.id);
  if (selected.size === all.length) selected.clear(); else all.forEach((id) => selected.add(id));
  updateSel();
});
$("#bSelDel").addEventListener("click", async () => {
  const n = selected.size;
  if (!n || !confirm(`¿Borrar ${n} clip${n > 1 ? "s" : ""}? Se eliminan los archivos de tu PC y no se pueden recuperar.`)) return;
  const b = $("#bSelDel"); b.disabled = true; b.textContent = "Borrando…";
  try {
    const r = await api("/api/clips/delete", { method: "POST", body: { ids: [...selected] } });
    setSelMode(false);
    await loadLibrary();
    $("#bCount").textContent = `✓ ${r.deleted} clip${r.deleted === 1 ? "" : "s"} borrado${r.deleted === 1 ? "" : "s"} · ` + $("#bCount").textContent;
  } catch (e) { alert(e.message); updateSel(); }
});
["#bSearch", "#bSource", "#bFrom", "#bTo"].forEach((s) => $(s).addEventListener("input", () => { clearTimeout(libTimer); libTimer = setTimeout(loadLibrary, 250); }));

/* ------------------------------------------------------------------ ajustes */
let SETTINGS = null;
async function loadSettings() {
  SETTINGS = await api("/api/settings");
  const ps = $("#sProvider");
  ps.innerHTML = "";
  Object.entries(SETTINGS.providers).forEach(([k, p]) => ps.add(new Option(p.label, k)));
  ps.value = SETTINGS.provider;
  fillModels();
  if ([...$("#sModel").options].some((o) => o.value === SETTINGS.model)) $("#sModel").value = SETTINGS.model;
  $("#sKey").value = "";
  syncKeyUI();
  $("#sPrompt").value = SETTINGS.prompt;
  $("#sLang").value = SETTINGS.language;
  $("#sWhisper").value = SETTINGS.whisper_model;
  $("#sMin").value = SETTINGS.min_score;
  $("#sInterval").value = SETTINGS.live_interval_min;
}
function syncKeyUI() {
  const prov = $("#sProvider").value;
  const p = SETTINGS.providers[prov] || {};
  const k = (SETTINGS.keys || {})[prov] || {};
  const local = prov === "local";
  $("#sKey").closest("label").classList.toggle("hidden", local);
  $("#sTest").classList.toggle("hidden", local);
  $("#sKey").placeholder = prov === "gemini" ? "AIza…" : "sk-ant-…";
  const link = p.key_url ? ` Consíguela en <a href="${esc(p.key_url)}" target="_blank" rel="noopener">${esc(p.key_url.replace("https://", ""))}</a>.` : "";
  $("#sKeyState").innerHTML = local
    ? "Funciona sin internet ni cuentas: elige por palabras llamativas, exclamaciones y ritmo. Los títulos salen de la primera frase."
    : k.set ? `✓ Clave configurada (${esc(k.hint)}). Escribe otra para cambiarla.${link}`
    : `Sin clave: mientras tanto se usa "Sin IA".${link}`;
}
function fillModels() {
  const m = $("#sModel"); m.innerHTML = "";
  (SETTINGS.providers[$("#sProvider").value]?.models || []).forEach((x) => m.add(new Option(x.label, x.id)));
}
$("#sProvider").addEventListener("change", () => { fillModels(); syncKeyUI(); $("#sKey").value = ""; });
$("#sResetPrompt").addEventListener("click", () => { if (SETTINGS) $("#sPrompt").value = SETTINGS.default_prompt; });
async function saveForm() {
  const body = { provider: $("#sProvider").value, model: $("#sModel").value, prompt: $("#sPrompt").value, language: $("#sLang").value,
    whisper_model: $("#sWhisper").value, min_score: +$("#sMin").value, live_interval_min: +$("#sInterval").value };
  if ($("#sKey").value.trim()) body.api_key = $("#sKey").value.trim();
  await api("/api/settings", { method: "POST", body }); await loadSettings(); loadStatus();
}
$("#sSave").addEventListener("click", async () => {
  try { await saveForm(); $("#sMsg").textContent = "✓ Guardado"; }
  catch (e) { $("#sMsg").textContent = "⚠ " + e.message; }
});
$("#sTest").addEventListener("click", async () => {
  $("#sMsg").textContent = "Guardando y probando…";
  try { await saveForm(); const r = await api("/api/settings/test", { method: "POST" }); $("#sMsg").textContent = `✓ Conectado con ${r.model} en ${r.seconds}s (respuesta: ${r.reply})`; }
  catch (e) { $("#sMsg").textContent = "⚠ " + e.message; }
});

/* ------------------------------------------------------------------ almacenamiento */
async function loadStorage() {
  const s = await api("/api/storage");
  const max = Math.max(1, ...s.items.map((i) => i.bytes));
  $("#stItems").innerHTML = s.items.map((i) => `<div class="st-row"><div>${esc(i.label)}<small>${esc(i.path)}</small></div><div class="bar"><div style="width:${(i.bytes / max * 100).toFixed(1)}%"></div></div><span class="num">${mb(i.bytes)}</span></div>`).join("");
  $("#stFree").textContent = `Libre en disco: ${mb(s.free)} de ${mb(s.total)}`;
  $("#stOut").value = s.output_dir;
  const mb_ = $("#stModels");
  mb_.classList.toggle("hidden", !s.unused_models.length);
  mb_.textContent = `Borrar modelos que no usas (${s.unused_models.join(", ")} · ${mb(s.unused_models_bytes)})`;
}
function cleanMsg(r) {
  const parts = [];
  if (r.deleted) parts.push(`✓ Borrado: ${r.deleted} elemento(s), ${mb(r.freed)} liberados.`);
  else if (!r.nfailed) parts.push("No había nada que borrar: esa carpeta ya estaba vacía.");
  if (r.kept) parts.push(`Se dejaron ${r.kept} elemento(s) porque una tarea en curso los está usando; vuelve a intentarlo cuando termine.`);
  if (r.nfailed) parts.push(`⚠ Windows no dejó borrar ${r.nfailed} archivo(s) (${r.failed.join(", ")}): suelen estar abiertos en un reproductor u otro programa. Ciérralo y vuelve a intentarlo.`);
  return parts.join(" ");
}
$("#stOutSave").addEventListener("click", async () => {
  try { await api("/api/settings", { method: "POST", body: { output_dir: $("#stOut").value.trim() } }); $("#stMsg").textContent = "✓ Carpeta de salida cambiada."; loadStorage(); }
  catch (e) { $("#stMsg").textContent = "⚠ " + e.message; }
});
$$("[data-clean]").forEach((b) => b.addEventListener("click", async () => {
  const what = b.dataset.clean;
  const ask = { downloads: "¿Borrar las descargas y los videos subidos? Ya no podrás editar, reencuadrar ni buscar más clips de esos videos.",
    cache: "¿Borrar la caché de transcripciones? La próxima vez que uses esos videos habrá que transcribirlos de nuevo.",
    models: "¿Borrar los modelos de transcripción que no estás usando? Si vuelves a elegirlos en Ajustes de IA, se descargarán otra vez." }[what];
  if (ask && !confirm(ask)) return;
  b.disabled = true; $("#stMsg").textContent = "Borrando…";
  try { const r = await api("/api/storage/clean", { method: "POST", body: { what } }); $("#stMsg").textContent = cleanMsg(r); loadStorage(); }
  catch (e) { $("#stMsg").textContent = "⚠ " + e.message; }
  b.disabled = false;
}));

/* ------------------------------------------------------------------ inicio */
(async function init() {
  try { await loadStatus(); } catch (e) { $("#toolsWarn").textContent = e.message; $("#toolsWarn").classList.remove("hidden"); }
  const tab = location.hash.slice(1);
  if (tab && $("#tab-" + tab)) showTab(tab);
  const cj = localStorage.getItem("createJob");
  if (cj) api(`/api/jobs/${cj}`).then((s) => { if (!["listo", "error", "cancelado"].includes(s.status)) startCreateUI(cj); else localStorage.removeItem("createJob"); }).catch(() => localStorage.removeItem("createJob"));
  const lj = localStorage.getItem("liveJob");
  if (lj) api(`/api/jobs/${lj}`).then((s) => { if (!["listo", "error", "cancelado"].includes(s.status)) { $("#lUrl").value = ""; startLiveUI(lj, s.extra?.player); } else localStorage.removeItem("liveJob"); }).catch(() => localStorage.removeItem("liveJob"));
})();
