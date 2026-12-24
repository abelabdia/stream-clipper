/* Stream Clipper UI. Talks to the local Python server at /api/*. */
"use strict";

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

async function api(path, body) {
  const r = await fetch("/api/" + path, body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body)
  });
  const d = await r.json();
  if (!r.ok || (d && d.error)) throw new Error(d.error || r.statusText);
  return d;
}
function toast(msg, kind = "") {
  const t = document.createElement("div");
  t.className = "toast " + kind; t.textContent = msg;
  $("#toasts").appendChild(t);
  setTimeout(() => t.remove(), kind === "err" ? 9000 : 4500);
}
async function pollJob(job, onTick) {
  while (true) {
    const j = await api("job/" + job.id);
    onTick && onTick(j);
    if (j.status === "done") return j.result;
    if (j.status === "error") throw new Error(j.message);
    await new Promise(r => setTimeout(r, 700));
  }
}
const fmt = s => {
  s = Math.max(0, Math.round(s || 0));
  const h = Math.floor(s / 3600), m = Math.floor(s / 60) % 60, x = s % 60;
  return (h ? h + ":" + String(m).padStart(2, "0") : m) + ":" + String(x).padStart(2, "0");
};
const parseT = str => {
  const p = String(str).trim().split(":").map(Number);
  if (p.some(isNaN)) return null;
  return p.reduce((a, v) => a * 60 + v, 0);
};

/* ================================================================ tabs */
$$(".tab").forEach(b => b.onclick = () => showTab(b.dataset.tab));
function showTab(name) {
  $$(".tab").forEach(b => b.classList.toggle("active", b.dataset.tab === name));
  $$(".page").forEach(p => p.classList.toggle("active", p.id === "tab-" + name));
  if (name === "layout") loadClips();
  if (name === "publish") loadPublish();
}

let INFO = { layouts: {}, publish: {} };
api("info").then(d => INFO = d);

/* ================================================================ 1. FIND & CLIP */
const S = { platform: "kick", channel: null, vods: [], vod: null, hls: null, livePoll: null };

$$("#platforms .pill").forEach(b => b.onclick = () => {
  $$("#platforms .pill").forEach(x => x.classList.toggle("active", x === b));
  S.platform = b.dataset.p;
});
$("#search").addEventListener("keydown", e => { if (e.key === "Enter") search(); });
$("#searchBtn").onclick = search;

async function search() {
  const name = $("#search").value.trim();
  if (!name) return;
  // A pasted link picks its own platform.
  const linkP = /youtu\.?be/i.test(name) ? "youtube" : /kick\.com/i.test(name) ? "kick" : /twitch\.tv/i.test(name) ? "twitch" : null;
  if (linkP && linkP !== S.platform) $(`#platforms .pill[data-p="${linkP}"]`).click();
  stopLive();
  S.vod = null; S.vods = [];
  const side = $("#channelSide");
  side.innerHTML = `<div class="empty">Looking for ${esc(name)} on ${S.platform}…</div>`;
  try {
    S.channel = await api(`channel?platform=${S.platform}&name=${encodeURIComponent(name)}`);
  } catch (e) { side.innerHTML = `<div class="empty">${esc(e.message)}</div>`; return; }
  renderChannel();
  const linked = S.channel.video;   // a YouTube video link was pasted: open it right away
  if (linked) { S.vods = [linked]; renderVods(); markVod(linked.id); openVod(linked); }
  try {
    const list = await api(`vods?platform=${S.platform}&name=${encodeURIComponent(S.channel.slug)}`);
    S.vods = linked ? [linked, ...list.filter(v => v.id !== linked.id)] : list;
  } catch (e) { toast("Could not list past videos: " + e.message, "err"); }
  renderVods();
  if (linked) markVod(linked.id);
  else if (S.channel.live) watchLive();
}
function markVod(id) {
  $$(".vod").forEach(el => el.classList.toggle("sel", S.vods[+el.dataset.i].id === id));
}

function renderChannel() {
  const c = S.channel, st = c.settings;
  $("#channelSide").innerHTML = `
    <div class="chan">
      ${c.avatar ? `<img src="${esc(c.avatar)}">` : `<img>`}
      <div><div class="name">${esc(c.name)} ${c.live ? '<span class="live">LIVE</span>' : ""}</div>
      <div class="dim small-t">${c.platform}${c.followers ? " · " + Number(c.followers).toLocaleString() + " followers" : ""}</div></div>
    </div>
    ${c.live ? `<div class="small-t">${esc(c.live.title || "")}</div>
      <div class="row" style="margin:8px 0"><button class="primary" id="watchLive">● Watch live &amp; clip</button>
      <span class="dim small-t">${c.live.viewers ? Number(c.live.viewers).toLocaleString() + " watching" : ""}</span></div>` : `<div class="dim small-t">Offline right now.</div>`}
    <label class="perm ${st.permission ? "ok" : ""}" id="permBox">
      <input type="checkbox" id="perm" ${st.permission ? "checked" : ""}>
      <span>I have this streamer's permission to post clips of their streams.<br>
      <span class="dim">Publishing stays locked until this is ticked.</span></span>
    </label>
    <h3>Past streams</h3><div id="vodList"><div class="empty">Loading…</div></div>`;
  $("#perm").onchange = async e => {
    await api("settings", { platform: c.platform, slug: c.slug, changes: { permission: e.target.checked } });
    c.settings.permission = e.target.checked;
    $("#permBox").classList.toggle("ok", e.target.checked);
  };
  const w = $("#watchLive"); if (w) w.onclick = watchLive;
}

function renderVods() {
  const box = $("#vodList"); if (!box) return;
  if (!S.vods.length) { box.innerHTML = `<div class="empty">No past streams found.</div>`; return; }
  box.innerHTML = S.vods.map((v, i) => `
    <div class="vod" data-i="${i}">
      <img src="${esc(v.thumb || "")}" loading="lazy" onerror="this.style.visibility='hidden'">
      <div><div class="t">${esc(v.title || "(no title)")}</div>
      <div class="m">${esc(v.date)} · ${fmt(v.duration)}</div></div>
    </div>`).join("");
  $$(".vod", box).forEach(el => el.onclick = () => {
    $$(".vod", box).forEach(x => x.classList.remove("sel")); el.classList.add("sel");
    openVod(S.vods[+el.dataset.i]);
  });
}

function destroyHls() { if (S.hls) { S.hls.destroy(); S.hls = null; } }

async function openVod(v) {
  stopLive();
  S.vod = v;
  const main = $("#findMain");
  main.innerHTML = `<div class="empty">Opening ${esc(v.title)}…</div>`;
  let pb;
  try { pb = await api("playback?url=" + encodeURIComponent(v.url)); }
  catch (e) { main.innerHTML = `<div class="empty">${esc(e.message)}</div>`; return; }
  main.innerHTML = `<h2>${esc(v.title)} <span class="dim small-t">${esc(v.date)} · ${fmt(v.duration)}</span></h2><div id="ed"></div>`;
  const info = { streamer: S.channel.slug, platform: S.channel.platform, title: v.title, vod_url: v.url, vod_id: v.id };
  Editor($("#ed"), { src: pb.url, hls: pb.hls, duration: v.duration, clipSrc: v.url, info,
                     moments: S.channel.chat_moments || S.channel.replay_moments ? v : null });
}

/* ---------------------------------------------------------------- editor (VOD or live buffer) */
function Editor(root, o) {
  root.innerHTML = `
    <video class="player" id="vid" controls playsinline></video>
    <canvas class="curve hidden" id="curve" title="Chat activity. Drag the dashed line up or down to choose how many clips."></canvas>
    <div class="timeline" id="tl"><div class="sel"></div><div class="head"></div>
      <div class="h hs"></div><div class="h he"></div></div>
    <div class="tl-label"><span>0:00</span><span class="dim">whole stream: click to jump, drag the green edges</span><span id="durLbl"></span></div>
    <div class="timeline zoom" id="tlz"><div class="sel"></div><div class="head"></div>
      <div class="h hs"></div><div class="h he"></div></div>
    <div class="tl-label"><span id="zA"></span><span class="dim">zoom: 4 minutes around your selection</span><span id="zB"></span></div>

    <div class="editor-grid">
      <b>Start</b><input class="time" id="tS"><div class="row">
        <button class="small" id="sNow">Set to now</button>
        <button class="small" data-n="s,-5">−5s</button><button class="small" data-n="s,-1">−1s</button>
        <button class="small" data-n="s,1">+1s</button><button class="small" data-n="s,5">+5s</button></div><span></span>
      <b>End</b><input class="time" id="tE"><div class="row">
        <button class="small" id="eNow">Set to now</button>
        <button class="small" data-n="e,-5">−5s</button><button class="small" data-n="e,-1">−1s</button>
        <button class="small" data-n="e,1">+1s</button><button class="small" data-n="e,5">+5s</button></div><span></span>
      <b>Length</b><span class="len" id="len"></span><div class="row">
        <span class="dim small-t">Quick:</span>
        <button class="small" data-q="30">Last 30s</button><button class="small" data-q="60">Last 60s</button>
        <button class="small" data-q="90">Last 90s</button><button class="small" data-q="180">Last 3 min</button></div><span></span>
    </div>
    <div class="row" style="margin-top:14px">
      <button id="prev">▶ Preview selection</button>
      <button class="primary" id="make">✂ Create clip</button>
      <span id="mkState" class="dim small-t"></span>
    </div>
    <div class="progress hidden" id="mkProg"><div></div></div>
    ${o.moments ? `<div class="card"><div class="row"><b>${o.info.platform === "youtube" ? "Most replayed parts" : "Best moments from chat"}</b>
      <span class="dim small-t">orange marks on the timeline</span><button class="small" id="findM">Find them</button></div>
      <div class="progress hidden" id="mProg"><div></div></div>
      <div class="mcount hidden" id="mCount"><span>How many clips</span>
        <input type="range" id="mRange" min="1" max="12" value="12"><span class="n" id="mN">12</span>
        <span class="dim small-t">or drag the dashed line on the curve</span></div>
      <div class="moments" id="mList" style="margin-top:8px"></div></div>` : ""}`;

  const vid = $("#vid", root);
  let D = o.duration || 0;
  const sel = { s: 0, e: 0 };
  let marks = [];
  if (o.hls && window.Hls && Hls.isSupported()) {
    destroyHls(); S.hls = new Hls({ maxBufferLength: 30 }); S.hls.loadSource(o.src); S.hls.attachMedia(vid);
  } else vid.src = o.src;
  vid.addEventListener("loadedmetadata", () => {
    if (!D || Math.abs(vid.duration - D) > 5 && isFinite(vid.duration)) D = vid.duration;
    if (o.initial) { sel.s = o.initial[0]; sel.e = o.initial[1]; vid.currentTime = sel.s; }
    else if (!sel.e) { sel.s = 0; sel.e = Math.min(60, D); }
    draw();
  });

  const clamp = () => {
    sel.s = Math.max(0, Math.min(sel.s, D)); sel.e = Math.max(0, Math.min(sel.e, D));
    if (sel.e < sel.s + 1) sel.e = Math.min(D, sel.s + 1);
  };
  const zoomRange = () => {
    const mid = (sel.s + sel.e) / 2, half = Math.max(120, (sel.e - sel.s) / 2 + 20);
    let a = Math.max(0, mid - half), b = Math.min(D, mid + half);
    return [a, b];
  };
  function place(tl, a, b) {
    const pct = t => ((t - a) / (b - a) * 100) + "%";
    const s = $(".sel", tl); s.style.left = pct(Math.max(a, sel.s));
    s.style.width = Math.max(0, (Math.min(b, sel.e) - Math.max(a, sel.s)) / (b - a) * 100) + "%";
    $(".hs", tl).style.left = pct(sel.s); $(".he", tl).style.left = pct(sel.e);
    $(".head", tl).style.left = pct(Math.min(b, Math.max(a, vid.currentTime || 0)));
    $$(".mk", tl).forEach(m => m.remove());
    marks.forEach(m => {
      if (m.peak < a || m.peak > b) return;
      const d = document.createElement("div"); d.className = "mk"; d.style.left = pct(m.peak);
      d.title = `Chat ${m.chat}× normal`; d.onclick = ev => { ev.stopPropagation(); useMoment(m); };
      tl.appendChild(d);
    });
  }
  function draw() {
    if (!D) return;
    drawCurve();
    place($("#tl", root), 0, D);
    const [a, b] = zoomRange(); place($("#tlz", root), a, b);
    $("#zA", root).textContent = fmt(a); $("#zB", root).textContent = fmt(b);
    $("#durLbl", root).textContent = fmt(D);
    if (document.activeElement !== $("#tS", root)) $("#tS", root).value = fmt(sel.s);
    if (document.activeElement !== $("#tE", root)) $("#tE", root).value = fmt(sel.e);
    $("#len", root).textContent = fmt(sel.e - sel.s);
  }
  vid.addEventListener("timeupdate", () => {
    draw();
    if (previewing && vid.currentTime >= sel.e) { vid.pause(); previewing = false; }
  });

  function bindTimeline(tl, rangeFn) {
    let drag = null;
    const tAt = ev => { const r = tl.getBoundingClientRect(); const [a, b] = rangeFn();
      return a + Math.max(0, Math.min(1, (ev.clientX - r.left) / r.width)) * (b - a); };
    tl.addEventListener("mousedown", ev => {
      if (ev.target.classList.contains("hs")) drag = "s";
      else if (ev.target.classList.contains("he")) drag = "e";
      else { vid.currentTime = tAt(ev); return; }
      ev.preventDefault();
    });
    window.addEventListener("mousemove", ev => { if (!drag) return; sel[drag] = tAt(ev); clamp(); draw(); });
    window.addEventListener("mouseup", () => { if (drag) { vid.currentTime = sel[drag]; drag = null; } });
  }
  bindTimeline($("#tl", root), () => [0, D]);
  let zfrozen = null;
  bindTimeline($("#tlz", root), () => zfrozen || zoomRange());
  $("#tlz", root).addEventListener("mousedown", () => zfrozen = zoomRange());
  window.addEventListener("mouseup", () => { zfrozen = null; });

  const setT = (k, v) => { if (v == null) return; sel[k] = v; clamp(); draw(); };
  $("#tS", root).onchange = e => setT("s", parseT(e.target.value));
  $("#tE", root).onchange = e => setT("e", parseT(e.target.value));
  $("#sNow", root).onclick = () => setT("s", vid.currentTime);
  $("#eNow", root).onclick = () => setT("e", vid.currentTime);
  $$("[data-n]", root).forEach(b => b.onclick = () => {
    const [k, d] = b.dataset.n.split(","); setT(k, sel[k] + Number(d)); vid.currentTime = sel[k];
  });
  $$("[data-q]", root).forEach(b => b.onclick = () => {
    const now = vid.currentTime || D; sel.e = now; sel.s = Math.max(0, now - Number(b.dataset.q)); clamp(); draw();
  });
  let previewing = false;
  $("#prev", root).onclick = () => { vid.currentTime = sel.s; previewing = true; vid.play(); };

  $("#make", root).onclick = async () => {
    const btn = $("#make", root), st = $("#mkState", root), pr = $("#mkProg", root);
    btn.disabled = true; pr.classList.remove("hidden"); st.textContent = "starting…";
    try {
      const job = await api("clip", { src: o.clipSrc, start: sel.s, end: sel.e, info: o.info });
      await pollJob(job, j => { $("div", pr).style.width = (j.progress * 100) + "%"; st.textContent = j.message; });
      st.textContent = "Clip saved: open tab 2 to choose its layout.";
      toast("Clip created (" + fmt(sel.e - sel.s) + ")", "good");
      refreshCounts();
    } catch (e) { st.textContent = ""; toast("Clip failed: " + e.message, "err"); }
    btn.disabled = false; setTimeout(() => pr.classList.add("hidden"), 1500);
  };

  function useMoment(m) { sel.s = m.start; sel.e = m.end; clamp(); vid.currentTime = m.start; draw(); }

  /* ---- chat activity curve + how many clips (threshold line and slider stay in sync) */
  const REPLAYS = o.info.platform === "youtube";
  let cands = [], curve = null, step = 5, thr = 0, thrDrag = false;
  const cv = $("#curve", root);
  const yMax = () => Math.max(2, ...curve) * 1.08;
  const relToY = (r, h) => h - 4 - (r / yMax()) * (h - 10);
  const yToRel = (y, h) => (h - 4 - y) / (h - 10) * yMax();
  function thrForCount(n) {   // a line that sits between moment n and moment n+1
    if (!cands.length) return 0;
    if (n <= 0) return cands[0].rel + 0.15;
    if (n >= cands.length) return Math.max(0.05, cands[cands.length - 1].rel - 0.08);
    return (cands[n - 1].rel + cands[n].rel) / 2;
  }
  function setCount(n, fromLine) {
    n = Math.max(Math.min(1, cands.length), Math.min(cands.length, n));
    marks = cands.slice(0, n);
    if (!fromLine) thr = thrForCount(n);
    $("#mRange", root).value = n; $("#mN", root).textContent = n;
    renderList(); draw();
  }
  function renderList() {
    const list = $("#mList", root); list.innerHTML = "";
    if (!cands.length) { list.innerHTML = `<span class="dim">${REPLAYS ? "No part stands out as replayed more than the rest." : "No clear spikes in chat."}</span>`; return; }
    marks.forEach((m, i) => {
      const b = document.createElement("button");
      b.innerHTML = `#${i + 1} ${fmt(m.start)} · ${REPLAYS ? "replayed" : "chat"} ${m.chat}×`;
      b.title = m.sample.join("\n"); b.onclick = () => useMoment(m); list.appendChild(b);
    });
  }
  function drawCurve() {
    if (!curve || cv.classList.contains("hidden")) return;
    const dpr = window.devicePixelRatio || 1, w = cv.clientWidth, h = cv.clientHeight;
    if (cv.width !== Math.round(w * dpr)) { cv.width = Math.round(w * dpr); cv.height = Math.round(h * dpr); }
    const g = cv.getContext("2d"); g.setTransform(dpr, 0, 0, dpr, 0, 0); g.clearRect(0, 0, w, h);
    const X = t => t / D * w;
    // selection
    g.fillStyle = "rgba(83,252,24,.13)"; g.fillRect(X(sel.s), 0, X(sel.e) - X(sel.s), h);
    // curve shape
    const path = new Path2D(); path.moveTo(0, h);
    curve.forEach((r, i) => path.lineTo(X(i * step + step / 2), relToY(r, h)));
    path.lineTo(w, h); path.closePath();
    g.fillStyle = "#2b3550"; g.fill(path);
    // the part above the line, in orange
    const ty = relToY(thr, h);
    g.save(); g.beginPath(); g.rect(0, 0, w, ty); g.clip(); g.fillStyle = "#f59e0b"; g.fill(path); g.restore();
    // "normal chat" level
    const ny = relToY(1, h); g.strokeStyle = "rgba(255,255,255,.12)"; g.setLineDash([]); g.lineWidth = 1;
    g.beginPath(); g.moveTo(0, ny); g.lineTo(w, ny); g.stroke();
    // chosen moments
    marks.forEach(m => { g.fillStyle = "#fff"; g.beginPath(); g.arc(X(m.peak), relToY(m.rel, h), 2.6, 0, 7); g.fill(); });
    // threshold line + label
    g.strokeStyle = "#f59e0b"; g.lineWidth = 1.5; g.setLineDash([6, 4]);
    g.beginPath(); g.moveTo(0, ty); g.lineTo(w, ty); g.stroke(); g.setLineDash([]);
    const label = `${marks.length} clip${marks.length === 1 ? "" : "s"} · ${REPLAYS ? "replayed above" : "chat above"} ${thr.toFixed(1)}× normal`;
    g.font = "11.5px Segoe UI, sans-serif"; const lw = g.measureText(label).width + 12;
    const ly = Math.max(2, Math.min(h - 18, ty - 20));
    g.fillStyle = "rgba(15,17,21,.85)"; g.fillRect(w - lw - 4, ly, lw, 17);
    g.fillStyle = "#f59e0b"; g.fillText(label, w - lw + 2, ly + 12.5);
    // playhead
    g.fillStyle = "#fff"; g.fillRect(X(vid.currentTime || 0) - 1, 0, 2, h);
  }
  const nearLine = ev => { const r = cv.getBoundingClientRect(); return Math.abs(ev.clientY - r.top - relToY(thr, r.height)) < 8; };
  cv.addEventListener("mousedown", ev => {
    if (!curve) return;
    if (nearLine(ev)) {
      thrDrag = true; ev.preventDefault();
      // keep the page from scrolling under the mouse while the list below changes length
      const l = $("#mList", root); l.style.minHeight = l.offsetHeight + "px";
      return;
    }
    const r = cv.getBoundingClientRect(); vid.currentTime = (ev.clientX - r.left) / r.width * D;
  });
  cv.addEventListener("mousemove", ev => { if (!thrDrag) cv.style.cursor = curve && nearLine(ev) ? "ns-resize" : "pointer"; });
  window.addEventListener("mousemove", ev => {
    if (!thrDrag) return;
    const r = cv.getBoundingClientRect();
    thr = Math.max(0.05, Math.min(yMax(), yToRel(ev.clientY - r.top, r.height)));
    const n = cands.filter(c => c.rel >= thr).length;
    if (n < 1) thr = cands[0].rel;   // never fewer than 1 clip
    setCount(Math.max(1, n), true);
  });
  window.addEventListener("mouseup", () => {
    if (!thrDrag) return;
    thrDrag = false; $("#mList", root).style.minHeight = ""; saveCount();
  });
  let saveT = null;
  function saveCount() {
    clearTimeout(saveT);
    saveT = setTimeout(() => api("settings", { platform: o.info.platform, slug: o.info.streamer,
      changes: { moment_count: marks.length || 1 } }).catch(() => {}), 400);
  }
  if ($("#mRange", root)) {
    $("#mRange", root).oninput = e => setCount(Number(e.target.value));
    $("#mRange", root).onchange = saveCount;
  }
  window.addEventListener("resize", () => drawCurve());

  const fb = $("#findM", root);
  if (fb) fb.onclick = async () => {
    fb.disabled = true; const list = $("#mList", root), mp = $("#mProg", root);
    list.innerHTML = `<span class="dim small-t">${REPLAYS ? "Getting the most replayed parts…" : "Reading the chat replay…"}</span>`;
    mp.classList.remove("hidden"); $("div", mp).style.width = "0%";
    try {
      const job = await api("moments", { platform: o.info.platform, slug: o.info.streamer, vod: o.moments });
      const r = await pollJob(job, j => {
        $("div", mp).style.width = ((j.progress || 0) * 100) + "%";
        if (j.message) list.firstElementChild.textContent = j.message;
      });
      cands = r.moments; curve = r.curve; step = r.step;
      cv.classList.remove("hidden");
      const rg = $("#mRange", root); rg.max = Math.max(1, cands.length);
      $("#mCount", root).classList.toggle("hidden", !cands.length);
      fb.textContent = "Find again";
      setCount(Math.min(r.count, cands.length));
    } catch (e) { list.innerHTML = `<span class="dim">${esc(e.message)}</span>`; }
    mp.classList.add("hidden"); fb.disabled = false;
  };
  return { video: vid };
}

/* ---------------------------------------------------------------- live */
async function watchLive() {
  const c = S.channel; if (!c || !c.live) return;
  destroyHls();
  $$(".vod").forEach(x => x.classList.remove("sel"));
  const main = $("#findMain");
  main.innerHTML = `
    <h2>${esc(c.name)} <span class="live">LIVE</span> <span class="dim small-t">${esc(c.live.title || "")}</span></h2>
    ${c.embed ? `<iframe class="player" src="${esc(c.embed)}" allow="autoplay; fullscreen" allowfullscreen></iframe>`
              : `<div class="empty">This platform can't be embedded here: watch it in your browser, clipping still works.</div>`}
    <div class="livebar">
      <span class="rec" id="recState"><i></i> starting recorder…</span>
      <span class="dim small-t">The app keeps the last 30 minutes. When something happens, press:</span>
    </div>
    <div class="row" style="margin-top:8px">
      <button class="primary" data-g="1">✂ Clip last 1 min</button>
      <button data-g="2">Last 2 min</button><button data-g="5">Last 5 min</button>
      <button data-g="10">Last 10 min</button><button data-g="30">Last 30 min</button>
      <button class="danger small" id="stopRec">Stop recording</button>
    </div>
    <div id="liveEd" style="margin-top:16px"></div>`;
  const recBtn = $("#stopRec"), grabBtns = $$("[data-g]", main);
  async function startRec() {
    recBtn.disabled = true; $("#recState").innerHTML = "<i></i> starting recorder…";
    try {
      await api("live/start", { platform: c.platform, slug: c.slug, url: c.live_url });
      recBtn.textContent = "Stop recording"; recBtn.className = "danger small";
      grabBtns.forEach(b => b.disabled = false);
      clearInterval(S.livePoll);
      S.livePoll = setInterval(async () => {
        const st = await api("live/status").catch(() => null); const el = $("#recState");
        if (!st || !el || !S.livePoll) return;
        el.innerHTML = st.recording ? (st.error ? `⚠ ${esc(st.error)}` : `<i></i> recording · ${fmt(st.seconds)} kept`) : "stopped";
      }, 3000);
    } catch (e) { toast("Recorder failed: " + e.message, "err"); $("#recState").textContent = "not recording"; }
    recBtn.disabled = false;
  }
  recBtn.onclick = async () => {
    if (!S.livePoll) return startRec();
    recBtn.disabled = true; $("#recState").textContent = "stopping and deleting the recording…";
    try {
      await stopLive(true);
      $("#liveEd").innerHTML = "";
      grabBtns.forEach(b => b.disabled = true);
      $("#recState").textContent = "stopped · recording deleted (clips you made are kept in tab 2)";
      recBtn.textContent = "● Start recording again"; recBtn.className = "primary small";
    } catch (e) { toast(e.message, "err"); }
    recBtn.disabled = false;
  };
  await startRec();
  grabBtns.forEach(b => b.onclick = async () => {
    b.disabled = true;
    try {
      const g = await api("live/grab", { minutes: Number(b.dataset.g) });
      const info = { streamer: c.slug, platform: c.platform, title: (c.live.title || "live") + " (live)" };
      $("#liveEd").innerHTML = `<h2>Choose the exact part <span class="dim small-t">last ${fmt(g.seconds)} of the stream</span></h2><div id="led"></div>`;
      Editor($("#led"), { src: g.url, hls: false, duration: g.seconds, clipSrc: g.url, info,
                          initial: [Math.max(0, g.seconds - 60), g.seconds] });
      $("#liveEd").scrollIntoView({ behavior: "smooth" });
    } catch (e) { toast(e.message, "err"); }
    b.disabled = false;
  });
}
async function stopLive(throwErrors) {
  try {
    await api("live/stop", {});
    clearInterval(S.livePoll); S.livePoll = null;
  } catch (e) {
    if (throwErrors) throw e;   // still recording (e.g. a clip is being cut from it)
    clearInterval(S.livePoll); S.livePoll = null;
  }
}

/* ================================================================ 2. LAYOUT */
const L = { clips: [], cur: null, layout: "blur", boxes: null, img: null, drawWhich: "cam" };

async function refreshCounts() {
  try {
    const clips = await api("clips");
    $("#clipCount").textContent = clips.length || "";
    $("#finalCount").textContent = clips.reduce((a, c) => a + c.finals.length, 0) || "";
    return clips;
  } catch (e) { return []; }
}

async function loadClips() {
  L.clips = await refreshCounts();
  const box = $("#clipList");
  if (!L.clips.length) { box.innerHTML = `<div class="empty">No clips yet.</div>`; return; }
  box.innerHTML = `<h3 style="margin-top:0">Your clips</h3>` + L.clips.map(c => `
    <div class="cl ${L.cur && L.cur.id === c.id ? "sel" : ""}" data-id="${c.id}">
      <img src="/media/raw/${c.id}.jpg">
      <div><div class="t">${esc(c.streamer)} · ${fmt(c.duration)}</div>
      <div class="m">${esc((c.title || "").slice(0, 40))}</div>
      <div class="m">${c.finals.length ? "✓ " + c.finals.map(f => f.layout).join(", ") : "no layout yet"}</div></div>
    </div>`).join("");
  $$(".cl", box).forEach(el => el.onclick = () => openClip(L.clips.find(c => c.id === el.dataset.id)));
  if (!L.cur) openClip(L.clips[0]);
}

const ICONS = {
  blur: `<svg viewBox="0 0 46 82"><rect width="46" height="82" rx="5" fill="#334"/><rect y="28" width="46" height="24" fill="#7aa"/></svg>`,
  crop: `<svg viewBox="0 0 46 82"><rect width="46" height="82" rx="5" fill="#7aa"/></svg>`,
  stack: `<svg viewBox="0 0 46 82"><rect width="46" height="82" rx="5" fill="#f59e0b"/><rect width="46" height="32" rx="5" fill="#38bdf8"/></svg>`,
};

async function openClip(c) {
  if (!c) return;
  L.cur = c;
  $$(".cl").forEach(x => x.classList.toggle("sel", x.dataset.id === c.id));
  const st = await api(`settings?platform=${c.platform}&slug=${encodeURIComponent(c.streamer)}`).catch(() => null);
  L.layout = (st && st.layout) || "blur";
  L.boxes = JSON.parse(JSON.stringify((st && st.boxes) || { cam: { x: 0, y: 0, w: .3, h: .33 }, game: { x: .2, y: 0, w: .6, h: 1 } }));
  const fr = await api("frame?id=" + c.id);
  const main = $("#layoutMain");
  main.innerHTML = `
    <div class="lay-grid">
      <div>
        <h2>${esc(c.streamer)} · ${fmt(c.duration)} <span class="dim small-t">${esc(c.title || "")}</span></h2>
        <h3>1. Choose a layout</h3>
        <div class="layouts">${Object.entries(INFO.layouts).map(([k, v]) =>
          `<div class="lay ${k === L.layout ? "sel" : ""}" data-l="${k}">${ICONS[k] || ""}${esc(v)}</div>`).join("")}</div>
        <div id="boxTools">
          <h3>2. Show where things are</h3>
          <div class="row small-t" style="margin-bottom:8px">Drag on the picture to draw the
            <label><input type="radio" name="which" value="cam" checked> <b style="color:#38bdf8">streamer / facecam</b></label>
            <label><input type="radio" name="which" value="game"> <b style="color:#f59e0b">gameplay / main</b></label> box.</div>
          <div class="dim small-t" style="margin:-2px 0 22px">Boxes and layout are remembered for this streamer.</div>
          <div class="boxwrap" id="bw"><img id="frm" src="${fr.url}?v=${Date.now()}">
            <div class="bx cam"><span>STREAMER</span></div><div class="bx game"><span>GAMEPLAY</span></div></div>
        </div>
        <div class="row" style="margin-top:16px">
          <button class="primary" id="render">Render vertical video</button>
          <span id="rState" class="dim small-t"></span>
          <button class="danger small" id="delClip" style="margin-left:auto">Delete clip</button>
        </div>
        <div class="progress hidden" id="rProg"><div></div></div>
        <h3>Original clip</h3>
        <video src="/media/raw/${c.id}.mp4" controls preload="metadata" style="width:100%;max-width:640px;border-radius:8px;background:#000"></video>
      </div>
      <div>
        <h3 style="margin-top:0">Preview</h3>
        <div class="phone"><canvas id="pv" width="540" height="960"></canvas></div>
        <div id="finals"></div>
      </div>
    </div>`;
  L.img = $("#frm");
  L.img.onload = () => { drawBoxes(); drawPreview(); };
  $$(".lay", main).forEach(el => el.onclick = () => {
    L.layout = el.dataset.l; $$(".lay").forEach(x => x.classList.toggle("sel", x === el)); updateTools(); drawPreview();
  });
  $$("input[name=which]").forEach(r => r.onchange = () => L.drawWhich = r.value);
  bindBoxDraw();
  updateTools();
  renderFinals(c);
  $("#render").onclick = renderClip;
  $("#delClip").onclick = async () => {
    if (!confirm("Delete this clip and its vertical versions?")) return;
    await api("clip/delete", { id: c.id }); L.cur = null; loadClips();
    $("#layoutMain").innerHTML = `<div class="empty big">Clip deleted.</div>`;
  };
}

function updateTools() {
  $("#boxTools").style.display = L.layout === "blur" ? "none" : "";
  const camRadio = $("input[name=which][value=cam]");
  camRadio.parentElement.style.display = L.layout === "stack" ? "" : "none";
  if (L.layout === "crop") { $("input[name=which][value=game]").checked = true; L.drawWhich = "game"; }
  $(".bx.cam").style.display = L.layout === "stack" ? "" : "none";
  $(".bx.game span").textContent = L.layout === "crop" ? "SHOWN PART" : "GAMEPLAY";
}

function drawBoxes() {
  for (const k of ["cam", "game"]) {
    const b = L.boxes[k], el = $(".bx." + k);
    Object.assign(el.style, { left: b.x * 100 + "%", top: b.y * 100 + "%", width: b.w * 100 + "%", height: b.h * 100 + "%" });
  }
}

function bindBoxDraw() {
  const bw = $("#bw"); let start = null;
  const pt = ev => { const r = L.img.getBoundingClientRect();
    return { x: Math.max(0, Math.min(1, (ev.clientX - r.left) / r.width)), y: Math.max(0, Math.min(1, (ev.clientY - r.top) / r.height)) }; };
  bw.addEventListener("mousedown", ev => { start = pt(ev); ev.preventDefault(); });
  window.addEventListener("mousemove", ev => {
    if (!start) return; const p = pt(ev);
    const b = { x: Math.min(start.x, p.x), y: Math.min(start.y, p.y), w: Math.abs(p.x - start.x), h: Math.abs(p.y - start.y) };
    if (b.w > .02 && b.h > .02) { L.boxes[L.drawWhich] = b; drawBoxes(); drawPreview(); }
  });
  window.addEventListener("mouseup", () => start = null);
}

function drawPreview() {
  const cv = $("#pv"); if (!cv || !L.img || !L.img.naturalWidth) return;
  const g = cv.getContext("2d"), W = cv.width, H = cv.height, img = L.img;
  const iw = img.naturalWidth, ih = img.naturalHeight;
  g.filter = "none"; g.fillStyle = "#000"; g.fillRect(0, 0, W, H);
  const cover = (b, dx, dy, dw, dh) => {
    const sx = b.x * iw, sy = b.y * ih, sw = b.w * iw, sh = b.h * ih;
    const sc = Math.max(dw / sw, dh / sh), cw = dw / sc, ch = dh / sc;
    g.drawImage(img, sx + (sw - cw) / 2, sy + (sh - ch) / 2, cw, ch, dx, dy, dw, dh);
  };
  const full = { x: 0, y: 0, w: 1, h: 1 };
  if (L.layout === "crop") cover(L.boxes.game, 0, 0, W, H);
  else if (L.layout === "stack") {
    const cam = L.boxes.cam, ratio = (cam.h * 9) / Math.max(.01, cam.w * 16);
    const top = Math.round(Math.min(960, Math.max(480, 1080 * ratio)) / 1920 * H);
    cover(cam, 0, 0, W, top); cover(L.boxes.game, 0, top, W, H - top);
  } else {
    g.filter = "blur(12px) brightness(0.88)"; cover(full, -20, -20, W + 40, H + 40); g.filter = "none";
    const h = W * ih / iw; g.drawImage(img, 0, (H - h) / 2 - 120 * H / 1920, W, h);
  }
}

function renderFinals(c) {
  const box = $("#finals"); if (!box) return;
  box.innerHTML = c.finals.length ? `<h3>Rendered</h3>` + c.finals.map(f => `
    <div class="row" style="margin-bottom:6px"><span>✓ ${esc(INFO.layouts[f.layout] || f.layout)}</span>
    <button class="small" data-f="${esc(f.file)}">Play</button></div>`).join("") : "";
  $$("[data-f]", box).forEach(b => b.onclick = () => {
    $(".phone").innerHTML = `<video src="/media/final/${b.dataset.f}?v=${Date.now()}" controls autoplay></video>`;
  });
}

async function renderClip() {
  const c = L.cur, btn = $("#render"), st = $("#rState"), pr = $("#rProg");
  btn.disabled = true; pr.classList.remove("hidden");
  try {
    const job = await api("render", { id: c.id, layout: L.layout, boxes: L.boxes });
    const res = await pollJob(job, j => { $("div", pr).style.width = (j.progress * 100) + "%"; st.textContent = j.message; });
    st.textContent = "Done: it's ready in tab 3.";
    $(".phone").innerHTML = `<video src="${res.url}?v=${Date.now()}" controls autoplay></video>`;
    toast("Vertical video ready", "good");
    L.clips = await refreshCounts(); L.cur = L.clips.find(x => x.id === c.id) || c; renderFinals(L.cur);
    loadClips();
  } catch (e) { st.textContent = ""; toast("Render failed: " + e.message, "err"); }
  btn.disabled = false; setTimeout(() => pr.classList.add("hidden"), 1500);
}

/* ================================================================ 3. PUBLISH */
const P = { file: null, clip: null, accounts: [] };

async function loadPublish() {
  const clips = await refreshCounts();
  P.accounts = await api("accounts");
  const finals = clips.flatMap(c => c.finals.map(f => ({ ...f, clip: c })));
  const side = $("#finalList");
  side.innerHTML = finals.length ? `<h3 style="margin-top:0">Ready to post</h3>` + finals.map(f => `
    <div class="cl ${P.file === f.file ? "sel" : ""}" data-f="${esc(f.file)}">
      <img src="/media/raw/${f.clip.id}.jpg">
      <div><div class="t">${esc(f.clip.streamer)} · ${fmt(f.clip.duration)}</div>
      <div class="m">${esc(INFO.layouts[f.layout] || f.layout)}</div></div></div>`).join("")
    : `<div class="empty">Render a vertical video in tab 2 first.</div>`;
  $$(".cl", side).forEach(el => el.onclick = () => { P.file = el.dataset.f; loadPublish(); });
  if (!P.file && finals.length) P.file = finals[0].file;
  const cur = finals.find(f => f.file === P.file);
  P.clip = cur && cur.clip;
  renderPublishMain(cur);
}

async function renderPublishMain(cur) {
  const main = $("#publishMain");
  let perm = true, permNote = "";
  if (cur && cur.clip.platform) {
    const st = await api(`settings?platform=${cur.clip.platform}&slug=${encodeURIComponent(cur.clip.streamer)}`).catch(() => ({}));
    perm = !!st.permission;
    if (!perm) permNote = `<div class="warn">You haven't ticked "I have permission" for <b>${esc(cur.clip.streamer)}</b>. Publishing is locked until you do (tab 1, after searching the streamer).</div>`;
  }
  const byP = p => P.accounts.filter(a => a.platform === p);
  main.innerHTML = `
    <div class="pub-grid">
      <div>${cur ? `<div class="phone"><video src="/media/final/${esc(cur.file)}" controls preload="metadata"></video></div>` : `<div class="empty">No video selected.</div>`}</div>
      <div>
        ${permNote}
        <h3 style="margin-top:${permNote ? 14 : 0}px">Caption</h3>
        <textarea id="cap" rows="3" placeholder="Hook / title + hashtags. Copied to your clipboard when the upload pages open, so you just paste it."></textarea>
        <h3>Where to post</h3>
        ${Object.entries(INFO.publish).map(([k, name]) => `
          <div class="target">
            <label><input type="checkbox" data-t="${k}" ${byP(k).length ? "" : "disabled"}> ${esc(name)}</label>
            ${byP(k).length ? `<select data-acc="${k}">${byP(k).map(a => `<option value="${a.id}">@${esc(a.username)}</option>`).join("")}</select>`
                            : `<span class="dim small-t">add an account below first</span>`}
          </div>`).join("")}
        <div class="row" style="margin-top:10px">
          <button class="primary" id="openSel" ${cur && perm ? "" : "disabled"}>Open selected upload pages</button>
          <span class="dim small-t">Each account opens in its own window, already logged in. The video file is shown in Explorer: drag it onto the page.</span>
        </div>

        <div class="card">
          <h2>Accounts</h2>
          <div class="dim small-t" style="margin-bottom:8px">Each account gets its own browser profile: press <b>Log in</b> once and it stays logged in.
          Passwords are kept by the browser's own password manager, never by this app.</div>
          <div id="accList">${P.accounts.map(a => `
            <div class="acc"><span class="p">${esc(INFO.publish[a.platform] || a.platform)}</span><span class="u">@${esc(a.username)}</span>
            <button class="small" data-login="${a.id}">Log in</button><button class="small danger" data-rm="${a.id}">Remove</button></div>`).join("")
            || `<div class="dim small-t">No accounts yet.</div>`}</div>
          <div class="row" style="margin-top:10px">
            <select id="accP">${Object.entries(INFO.publish).map(([k, n]) => `<option value="${k}">${esc(n)}</option>`).join("")}</select>
            <input id="accU" placeholder="username">
            <button id="accAdd">Add account</button>
          </div>
        </div>
      </div>
    </div>`;
  $("#accAdd").onclick = async () => {
    try { await api("accounts/add", { platform: $("#accP").value, username: $("#accU").value }); loadPublish(); }
    catch (e) { toast(e.message, "err"); }
  };
  $$("[data-login]").forEach(b => b.onclick = () => api("accounts/login", { id: b.dataset.login }).catch(e => toast(e.message, "err")));
  $$("[data-rm]").forEach(b => b.onclick = async () => {
    if (!confirm("Remove this account and its saved browser login?")) return;
    await api("accounts/remove", { id: b.dataset.rm }); loadPublish();
  });
  const open = $("#openSel");
  if (open) open.onclick = async () => {
    const ids = $$("[data-t]:checked").map(cb => $(`[data-acc="${cb.dataset.t}"]`).value);
    if (!ids.length) { toast("Tick at least one platform", "err"); return; }
    try {
      const r = await api("publish", { file: P.file, accounts: ids, caption: $("#cap").value });
      toast("Opened: @" + r.opened.join(", @") + (($("#cap").value) ? " · caption copied" : ""), "good");
    } catch (e) { toast(e.message, "err"); }
  };
}

/* ================================================================ updates */
let UPD = null;
async function checkUpdates() {
  try {
    UPD = await api("updates");
    const b = $("#updBadge"); b.textContent = UPD.count; b.classList.toggle("hidden", !UPD.count);
  } catch (e) { /* offline: ignore */ }
}
$("#updatesBtn").onclick = async () => {
  $("#updDialog").classList.remove("hidden");
  $("#updList").textContent = "Checking…";
  await checkUpdates();
  if (!UPD) { $("#updList").textContent = "Could not check (offline?)"; return; }
  $("#updList").innerHTML = UPD.items.map(i => `
    <div class="upd"><input type="checkbox" data-u="${esc(i.id)}" ${i.update ? "checked" : "disabled"}>
      <span>${esc(i.name)}<br><span class="dim small-t">installed: ${esc(i.current)}${i.latest ? " · latest: " + esc(i.latest) : ""}</span></span>
      <span class="${i.update ? "" : "ok"}">${i.update ? "update available" : "✓"}</span></div>`).join("");
  $("#updInstall").disabled = !UPD.count;
};
$("#updClose").onclick = () => $("#updDialog").classList.add("hidden");
$("#updInstall").onclick = async () => {
  const ids = $$("[data-u]:checked").map(x => x.dataset.u);
  if (!ids.length) return;
  const btn = $("#updInstall"); btn.disabled = true;
  try {
    const job = await api("updates/install", { ids });
    const r = await pollJob(job, j => btn.textContent = j.message || "Updating…");
    const bad = r.done.filter(d => !d.ok);
    toast(bad.length ? "Some updates failed: " + bad.map(d => d.id).join(", ") : "Updates installed" +
          (r.restart ? ": restart the app to use them" : ""), bad.length ? "err" : "good");
  } catch (e) { toast(e.message, "err"); }
  btn.textContent = "Download updates";
  $("#updatesBtn").click();
};

/* ---------------------------------------------------------------- settings */
const gb = n => (n / 2 ** 30).toFixed(n < 10 * 2 ** 30 ? 1 : 0) + " GB";
let SET = null;
function showLibInfo() {
  const L = SET.library;
  $("#libInfo").textContent = `Now: ${L.path} · videos there use ${gb(L.used)} · ${gb(L.free)} free on that drive`;
}
$("#settingsBtn").onclick = async () => {
  $("#setDialog").classList.remove("hidden");
  $("#libState").textContent = ""; $("#libInfo").textContent = "…";
  try { SET = await api("app-settings"); $("#libPath").value = SET.library.path; showLibInfo(); }
  catch (e) { $("#libInfo").textContent = e.message; }
};
$("#setClose").onclick = () => $("#setDialog").classList.add("hidden");
$("#libBrowse").onclick = async () => {
  try {
    const r = await api("app-settings/pick", {});
    if (r.path) $("#libPath").value = r.path;
    else if (r.path === null && !window.pywebview) toast("Type the folder path (Browse works in the app window)");
  } catch (e) { toast(e.message, "err"); }
};
$("#libDefault").onclick = () => { if (SET) $("#libPath").value = SET.default_library; };
$("#libOpen").onclick = () => api("app-settings/open", {}).catch(e => toast(e.message, "err"));
$("#libSave").onclick = async () => {
  const path = $("#libPath").value.trim();
  if (!path || !SET || path === SET.library.path) { $("#setDialog").classList.add("hidden"); return; }
  const btn = $("#libSave"), pr = $("#libProg"); btn.disabled = true; pr.classList.remove("hidden");
  try {
    const job = await api("app-settings/library", { path, move: $("#libMove").checked });
    SET = await pollJob(job, j => {
      $("div", pr).style.width = (j.progress * 100) + "%"; $("#libState").textContent = j.message;
    });
    showLibInfo(); $("#libState").textContent = "";
    toast("Videos are now stored in " + SET.library.path, "good");
    refreshCounts();
    if ($("#tab-layout").classList.contains("active")) loadClips();
    if ($("#tab-publish").classList.contains("active")) loadPublish();
  } catch (e) { $("#libState").textContent = ""; toast(e.message, "err"); }
  btn.disabled = false; pr.classList.add("hidden");
};

refreshCounts();
checkUpdates();
