/* Drone Locator tablet UI. Everything shown here comes from over-the-air
   broadcasts, which anyone can craft, so all text is HTML-escaped. */
"use strict";

const $ = (s) => document.querySelector(s);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmtAge = (t) => { const s = Math.max(0, Date.now() / 1000 - t); return s < 90 ? `${s.toFixed(0)} s` : s < 5400 ? `${(s / 60).toFixed(0)} min` : `${(s / 3600).toFixed(1)} h`; };
const fmtDist = (m) => m == null ? "–" : m < 1000 ? `${Math.round(m)} m` : `${(m / 1000).toFixed(2)} km`;
const fmtLL = (lat, lon) => `${lat.toFixed(6)}, ${lon.toFixed(6)}`;
const num = (v, d = 0, u = "") => v == null ? "–" : `${Number(v).toFixed(d)}${u}`;
const cardinal = (b) => b == null ? "" : ["N", "NE", "E", "SE", "S", "SW", "W", "NW"][Math.round(b / 45) % 8];
const store = { get(k, d) { try { return localStorage.getItem(k) ?? d; } catch { return d; } },
                set(k, v) { try { localStorage.setItem(k, v); } catch { /* private mode */ } } };

let state = null, selected = null, ws = null, view = "map", seenAlerts = 0, soundOn = false;
let audioCtx = null, heading = null, compassOn = false, gpsWatch = null;

/* ---------------------------------------------------------------- map */
const map = L.map("map", { zoomControl: true, attributionControl: true }).setView([39.75, -105.0], 15);
let tileLayer = null;
fetch("/api/config").then((r) => r.json()).then((cfg) => {
  const url = cfg.offline_tiles ? "/tiles/{z}/{x}/{y}.png" : "https://tile.openstreetmap.org/{z}/{x}/{y}.png";
  tileLayer = L.tileLayer(url, { maxZoom: 19, attribution: cfg.offline_tiles ? "offline tiles" : "© OpenStreetMap contributors" }).addTo(map);
}).catch(() => {});
const layers = L.layerGroup().addTo(map);
let didFit = false;

function icon(cls, text = "") {
  return L.divIcon({ className: "", html: `<div class="mk ${cls}">${text}</div>`, iconSize: [18, 18], iconAnchor: [9, 9] });
}
function label(latlng, text) {
  return L.marker(latlng, { icon: L.divIcon({ className: "", html: `<span class="mk-label">${esc(text)}</span>`, iconAnchor: [-12, 8] }), interactive: false });
}
function ellipse(fix) {
  // 2-sigma error ellipse as a polygon
  const pts = [], a = Math.max(fix.semi_major_m * 2, 5), b = Math.max(fix.semi_minor_m * 2, 5);
  const rot = (fix.orientation_deg * Math.PI) / 180, kLat = 1 / 111320, kLon = 1 / (111320 * Math.cos((fix.lat * Math.PI) / 180));
  for (let i = 0; i < 36; i++) {
    const t = (i / 36) * 2 * Math.PI, x = a * Math.cos(t), y = b * Math.sin(t);
    const e = x * Math.sin(rot) + y * Math.cos(rot), n = x * Math.cos(rot) - y * Math.sin(rot);
    pts.push([fix.lat + n * kLat, fix.lon + e * kLon]);
  }
  return pts;
}
function rayEnd(lat, lon, brg, dist) {
  const r = (brg * Math.PI) / 180;
  return [lat + (dist * Math.cos(r)) / 111320, lon + (dist * Math.sin(r)) / (111320 * Math.cos((lat * Math.PI) / 180))];
}
const css = (v) => getComputedStyle(document.body).getPropertyValue(v).trim();

function drawMap() {
  layers.clearLayers();
  const bounds = [];
  for (const s of state.sensors) {
    L.marker([s.lat, s.lon], { icon: icon("sensor"), title: s.sensor_id }).addTo(layers);
    label([s.lat, s.lon], s.sensor_id).addTo(layers);
    bounds.push([s.lat, s.lon]);
  }
  for (const em of state.emitters) {
    const latest = {};   // newest bearing per sensor keeps the map readable
    for (const b of em.bearings) if (!latest[b.sensor] || latest[b.sensor].t < b.t) latest[b.sensor] = b;
    for (const b of Object.values(latest)) {
      const fresh = Date.now() / 1000 - b.t < 30;
      L.polyline([[b.lat, b.lon], rayEnd(b.lat, b.lon, b.bearing, 3000)],
        { color: css("--rf"), weight: fresh ? 2 : 1, opacity: fresh ? 0.8 : 0.3, dashArray: "6 6", interactive: false }).addTo(layers);
    }
    if (em.history.length > 1) L.polyline(em.history.map((h) => [h[0], h[1]]), { color: css("--rf"), weight: 2, opacity: 0.6 }).addTo(layers);
    if (em.fix) {
      L.polygon(ellipse(em.fix), { color: css("--rf"), weight: 1, fillOpacity: 0.15 }).addTo(layers);
      L.marker([em.fix.lat, em.fix.lon], { icon: icon("rf") }).addTo(layers);
      label([em.fix.lat, em.fix.lon], `RF ${em.id} ±${Math.round(em.fix.cep50_m)} m`).addTo(layers);
      bounds.push([em.fix.lat, em.fix.lon]);
    }
  }
  for (const t of state.tracks) {
    const lost = t.active ? "" : " lost", st = t.state, sel = t.id === selected;
    const name = t.identity.label + (t.uas_id ? ` · ${t.uas_id.slice(-6)}` : "");
    if (t.trail.length > 1) L.polyline(t.trail, { color: css("--drone"), weight: sel ? 3 : 2, opacity: t.active ? 0.8 : 0.35 }).addTo(layers);
    if (t.operator_trail.length > 1) L.polyline(t.operator_trail.map((p) => [p[0], p[1]]), { color: css("--pilot"), weight: 2, opacity: 0.6, dashArray: "2 6" }).addTo(layers);
    if (t.home) {
      L.marker([t.home.lat, t.home.lon], { icon: icon("home" + lost, "H"), title: t.home.kind }).addTo(layers);
      bounds.push([t.home.lat, t.home.lon]);
    }
    if (st.lat != null) {
      const m = L.marker([st.lat, st.lon], { icon: icon("drone" + lost), title: name }).addTo(layers);
      m.on("click", () => select(t.id));
      label([st.lat, st.lon], `${name}${st.height != null ? " · " + Math.round(st.height) + " m" : ""}`).addTo(layers);
      bounds.push([st.lat, st.lon]);
    }
    if (t.pilot) {
      const p = L.marker([t.pilot.lat, t.pilot.lon], { icon: icon("pilot" + lost), title: "pilot: " + t.pilot.detail }).addTo(layers);
      p.on("click", () => select(t.id));
      label([t.pilot.lat, t.pilot.lon], `pilot (${t.pilot.method})`).addTo(layers);
      if (t.pilot.accuracy_m) L.circle([t.pilot.lat, t.pilot.lon], { radius: t.pilot.accuracy_m, color: css("--pilot"), weight: 1, fillOpacity: 0.08, interactive: false }).addTo(layers);
      if (st.lat != null) L.polyline([[st.lat, st.lon], [t.pilot.lat, t.pilot.lon]], { color: css("--pilot"), weight: 1, dashArray: "4 4", opacity: 0.7, interactive: false }).addTo(layers);
      bounds.push([t.pilot.lat, t.pilot.lon]);
    }
  }
  if (state.kit) L.circle([state.kit.lat, state.kit.lon], { radius: state.geofence_m, color: css("--warn"), weight: 1, fill: false, dashArray: "8 8", interactive: false }).addTo(layers);
  if ($("#follow").checked) {
    const sel = state.tracks.find((t) => t.id === selected);
    if (sel && sel.state.lat != null) {
      const pts = [[sel.state.lat, sel.state.lon]];
      if (sel.pilot) pts.push([sel.pilot.lat, sel.pilot.lon]);
      if (sel.home) pts.push([sel.home.lat, sel.home.lon]);
      map.fitBounds(pts, { padding: [60, 60], maxZoom: 17, animate: false });
    } else if (!didFit && bounds.length) {
      map.fitBounds(bounds, { padding: [40, 40], maxZoom: 16 });
      didFit = true;
    }
  }
}

/* -------------------------------------------------------------- radar */
const radar = $("#radar");
function drawRadar() {
  const dpr = window.devicePixelRatio || 1, w = radar.clientWidth, h = radar.clientHeight;
  radar.width = w * dpr; radar.height = h * dpr;
  const c = radar.getContext("2d"); c.scale(dpr, dpr);
  c.fillStyle = css("--bg"); c.fillRect(0, 0, w, h);
  const kit = state.kit, cx = w / 2, cy = h / 2, R = Math.min(w, h) / 2 - 24;
  c.font = "12px system-ui"; c.fillStyle = css("--muted"); c.strokeStyle = css("--line");
  if (!kit) { c.fillText("No kit position – connect GPS, use Tablet GPS, or start with --position", 16, 24); return; }
  const items = [];
  for (const t of state.tracks) {
    if (t.range_m != null) items.push({ r: t.range_m, b: t.bearing_deg, col: "--drone", txt: t.identity.label, lost: !t.active });
    if (t.pilot_range_m != null) items.push({ r: t.pilot_range_m, b: t.pilot_bearing_deg, col: "--pilot", txt: `pilot (${t.identity.label})`, lost: !t.active });
  }
  for (const em of state.emitters) if (em.fix) {
    const d = distBrg(kit.lat, kit.lon, em.fix.lat, em.fix.lon); items.push({ r: d[0], b: d[1], col: "--rf", txt: "RF " + em.id });
  }
  const maxR = niceRange(Math.max(500, ...items.map((i) => i.r)) * 1.1);
  for (let k = 1; k <= 4; k++) {
    c.beginPath(); c.arc(cx, cy, (R * k) / 4, 0, 2 * Math.PI); c.stroke();
    c.fillText(fmtDist((maxR * k) / 4), cx + 4, cy - (R * k) / 4 + 14);
  }
  for (let a = 0; a < 360; a += 45) {
    const r = (a * Math.PI) / 180; c.beginPath(); c.moveTo(cx, cy); c.lineTo(cx + R * Math.sin(r), cy - R * Math.cos(r)); c.stroke();
    c.fillText(cardinal(a), cx + (R + 12) * Math.sin(r) - 6, cy - (R + 12) * Math.cos(r) + 4);
  }
  if (state.geofence_m < maxR) { c.setLineDash([6, 6]); c.strokeStyle = css("--warn"); c.beginPath(); c.arc(cx, cy, (R * state.geofence_m) / maxR, 0, 2 * Math.PI); c.stroke(); c.setLineDash([]); }
  for (const it of items) {
    const rr = (Math.min(it.r, maxR) / maxR) * R, br = (it.b * Math.PI) / 180, x = cx + rr * Math.sin(br), y = cy - rr * Math.cos(br);
    c.globalAlpha = it.lost ? 0.4 : 1; c.fillStyle = css(it.col); c.beginPath(); c.arc(x, y, 7, 0, 2 * Math.PI); c.fill();
    c.fillStyle = css("--fg"); c.fillText(`${it.txt} ${fmtDist(it.r)} ${Math.round(it.b)}°`, x + 10, y + 4); c.globalAlpha = 1;
  }
  c.fillStyle = css("--sensor"); c.beginPath(); c.arc(cx, cy, 5, 0, 2 * Math.PI); c.fill();
}
function niceRange(m) { const steps = [500, 1000, 2000, 3000, 5000, 8000, 12000, 20000, 50000]; return steps.find((s) => s >= m) || m; }
function distBrg(lat1, lon1, lat2, lon2) {
  const toR = Math.PI / 180, dLat = (lat2 - lat1) * toR, dLon = (lon2 - lon1) * toR;
  const a = Math.sin(dLat / 2) ** 2 + Math.cos(lat1 * toR) * Math.cos(lat2 * toR) * Math.sin(dLon / 2) ** 2;
  const d = 2 * 6371008.8 * Math.asin(Math.min(1, Math.sqrt(a)));
  const y = Math.sin(dLon) * Math.cos(lat2 * toR), x = Math.cos(lat1 * toR) * Math.sin(lat2 * toR) - Math.sin(lat1 * toR) * Math.cos(lat2 * toR) * Math.cos(dLon);
  return [d, ((Math.atan2(y, x) / toR) + 360) % 360];
}

/* -------------------------------------------------------------- panels */
function select(id) { selected = selected === id ? null : id; render(); }

function trackCard(t) {
  const st = t.state, id = t.identity, p = t.pilot, sel = t.id === selected;
  const conf = Math.round(id.confidence * 100);
  let html = `<div class="track${sel ? " sel" : ""}${t.active ? "" : " lost"}" data-id="${esc(t.id)}">
    <div class="t-head"><span>${esc(id.label)}</span><span class="conf">${conf}% · ${t.active ? "live" : "lost " + fmtAge(t.last_seen)}</span></div>
    <dl class="kv">
      <dt>ID</dt><dd>${esc(t.uas_id || t.dji_serial || t.macs[0] || t.id)}${t.id_type ? ` <span class="muted">(${esc(t.id_type)})</span>` : ""}</dd>
      <dt>Type</dt><dd>${esc(id.ua_type || "–")}${id.broadcast_module ? " · add-on RID module" : ""}</dd>
      <dt>Range</dt><dd>${fmtDist(t.range_m)} ${t.bearing_deg != null ? `@ ${t.bearing_deg}° ${cardinal(t.bearing_deg)}` : ""}</dd>
      <dt>Height</dt><dd>${num(st.height, 0, " m")} <span class="muted">${st.alt_geo != null ? `(${num(st.alt_geo, 0, " m MSL")})` : ""}</span></dd>
      <dt>Speed</dt><dd>${num(st.speed, 1, " m/s")} ${st.track != null ? `→ ${Math.round(st.track)}°` : ""} · ${esc(st.status || "–")}</dd>
      <dt>Take-off</dt><dd>${t.home ? `${fmtLL(t.home.lat, t.home.lon)} <span class="muted">(${esc(t.home.kind)})</span>` : "unknown"}</dd>
    </dl>`;
  html += p ? `<div class="pilot-box"><b>PILOT</b> ${fmtLL(p.lat, p.lon)}<br>
      ${fmtDist(t.pilot_range_m)} ${t.pilot_bearing_deg != null ? `@ ${t.pilot_bearing_deg}° ${cardinal(t.pilot_bearing_deg)}` : ""} from kit ·
      ${p.accuracy_m ? "±" + p.accuracy_m + " m · " : ""}${p.method === "takeoff" ? "estimate" : fmtAge(p.t) + " old"}<br>
      <span class="muted">${esc(p.detail)}${p.rf_crosscheck_m != null ? ` · RF cross-check ${p.rf_crosscheck_m} m` : ""}</span></div>`
    : `<div class="pilot-box muted">Pilot position not yet known – take bearings on the controller signal.</div>`;
  if (sel) {
    html += `<dl class="kv">
      ${t.operator_id ? `<dt>Operator ID</dt><dd>${esc(t.operator_id)}</dd>` : ""}
      ${t.self_id ? `<dt>Self-ID</dt><dd>${esc(t.self_id)}</dd>` : ""}
      <dt>Heard via</dt><dd>${esc(t.sources.join(", "))} · ${esc(t.sensors.join(", "))}</dd>
      <dt>Signal</dt><dd>${num(t.rssi, 0, " dBm")}</dd>
      ${t.ssids.length ? `<dt>SSID</dt><dd>${esc(t.ssids.join(", "))}</dd>` : ""}
      ${t.macs.length ? `<dt>MAC</dt><dd>${esc(t.macs.join(", "))}</dd>` : ""}
      <dt>First seen</dt><dd>${new Date(t.first_seen * 1000).toLocaleTimeString()}</dd>
      ${t.takeoff_time ? `<dt>Took off</dt><dd>${new Date(t.takeoff_time * 1000).toLocaleTimeString()}</dd>` : ""}
    </dl>
    <ul class="ev">${id.evidence.map((e) => `<li>${esc(e)}</li>`).join("")}</ul>
    <div class="row">
      <a href="/api/export/${encodeURIComponent(t.id)}.kml" download>KML</a>
      <a href="/api/export/${encodeURIComponent(t.id)}.geojson" download>GeoJSON</a>
      ${p ? `<button data-copy="${p.lat.toFixed(6)},${p.lon.toFixed(6)}">Copy pilot coords</button>` : ""}
    </div>`;
  }
  return html + "</div>";
}

function render() {
  if (!state) return;
  $("#ndrones").textContent = `${state.tracks.filter((t) => t.active).length} live / ${state.tracks.length}`;
  $("#tracks").innerHTML = state.tracks.length ? state.tracks.map(trackCard).join("") : `<div class="muted">No drones detected yet. Listening…</div>`;
  $("#emitters").innerHTML = state.emitters.length ? state.emitters.map((em) => `<div class="em">
      <b>${esc(em.id)}</b> ${em.labels.length ? `<span class="muted">(${esc(em.labels.join(", "))})</span>` : ""}<br>
      ${em.fix ? `fix ${fmtLL(em.fix.lat, em.fix.lon)} ±${Math.round(em.fix.cep50_m)} m · ${esc(em.fix.method)} · ${esc(em.fix.quality)} · ${em.fix.n_used} positions · ${fmtAge(em.fix.timestamp)} old`
                 : `<span class="muted">${esc(em.reason)}</span>`}
      ${em.fix && state.kit ? `<br>${(() => { const d = distBrg(state.kit.lat, state.kit.lon, em.fix.lat, em.fix.lon); return `${fmtDist(d[0])} @ ${Math.round(d[1])}° ${cardinal(d[1])} from kit`; })()}` : ""}
      <div class="row"><button class="small" data-clear="${esc(em.id)}">clear bearings</button></div></div>`).join("") : "none";

  const al = state.alerts.slice().reverse();
  $("#alert-list").innerHTML = al.map((a) => `<li class="${esc(a.level)}"><time>${new Date(a.t * 1000).toLocaleTimeString()}</time>${esc(a.msg)}</li>`).join("");
  const newest = al.length ? al[0].id : 0;
  if (newest > seenAlerts && seenAlerts && soundOn && al.some((a) => a.id > seenAlerts && a.level !== "info")) beep();
  seenAlerts = Math.max(seenAlerts, newest);

  const k = state.kit;
  $("#kitpos").textContent = k ? `kit: ${fmtLL(k.lat, k.lon)} (${k.source}${k.accuracy_m ? ` ±${Math.round(k.accuracy_m)} m` : ""})` : "kit: no position";
  $("#srcs").textContent = state.sources.map((s) => s.error ? `${s.name}: ERROR` : s.name).join(" · ");
  $("#srcs").title = state.sources.map((s) => JSON.stringify(s)).join("\n");

  const opts = [`<option value="">(unknown drone)</option>`].concat(state.tracks.map((t) =>
    `<option value="${esc((t.macs[0] || t.uas_id || t.id))}">${esc(t.identity.label)} ${esc((t.uas_id || t.id).slice(-6))}</option>`));
  const dfT = $("#df-track"), cur = dfT.value;
  if (dfT.options.length !== opts.length) { dfT.innerHTML = opts.join(""); dfT.value = cur; }

  if (view === "map") drawMap(); else drawRadar();
}

document.addEventListener("click", (e) => {
  const card = e.target.closest(".track");
  if (e.target.dataset.copy) { navigator.clipboard?.writeText(e.target.dataset.copy); e.target.textContent = "Copied"; return; }
  if (e.target.dataset.clear) { send({ type: "clear_emitter", emitter_id: e.target.dataset.clear }); return; }
  if (card && !e.target.closest("a,button")) select(card.dataset.id);
});
document.querySelectorAll(".tab").forEach((b) => b.addEventListener("click", () => {
  document.querySelectorAll(".tab").forEach((x) => x.classList.toggle("active", x === b));
  view = b.dataset.view; $("#map").hidden = view !== "map"; radar.hidden = view !== "radar";
  if (view === "map") map.invalidateSize(); render();
}));
$("#btn-clear-alerts").onclick = () => { if (state) state.alerts = []; $("#alert-list").innerHTML = ""; };

/* --------------------------------------------------------------- theme / sound */
const themes = ["dark", "day", "red"];
document.body.dataset.theme = store.get("theme", "dark");
$("#btn-theme").onclick = () => {
  const t = themes[(themes.indexOf(document.body.dataset.theme) + 1) % themes.length];
  document.body.dataset.theme = t; store.set("theme", t); render();
};
$("#btn-sound").onclick = () => {
  soundOn = !soundOn; $("#btn-sound").textContent = soundOn ? "Sound on" : "Sound off";
  if (soundOn && !audioCtx) audioCtx = new (window.AudioContext || window.webkitAudioContext)();
  if (soundOn) beep();
};
function beep() {
  if (!audioCtx) return;
  const o = audioCtx.createOscillator(), g = audioCtx.createGain();
  o.frequency.value = 880; g.gain.value = 0.15; o.connect(g); g.connect(audioCtx.destination);
  o.start(); o.stop(audioCtx.currentTime + 0.18);
}

/* --------------------------------------------------------------- tablet GPS + compass */
$("#btn-gps").onclick = () => {
  if (gpsWatch != null) { navigator.geolocation.clearWatch(gpsWatch); gpsWatch = null; $("#btn-gps").textContent = "Tablet GPS"; return; }
  if (!navigator.geolocation) return msg("This browser has no geolocation.");
  if (!window.isSecureContext) msg("Browsers only allow GPS/compass over HTTPS – start the server with --cert/--key (see README).");
  gpsWatch = navigator.geolocation.watchPosition((p) => {
    send({ type: "tablet_position", lat: p.coords.latitude, lon: p.coords.longitude, accuracy_m: p.coords.accuracy, heading_deg: heading });
    $("#btn-gps").textContent = `GPS ±${Math.round(p.coords.accuracy)} m`;
  }, (err) => msg("GPS: " + err.message), { enableHighAccuracy: true, maximumAge: 2000 });
};

$("#df-offset").value = store.get("df-offset", "0");
$("#df-offset").onchange = () => store.set("df-offset", $("#df-offset").value);
function onOrient(e) {
  let h = null;
  if (typeof e.webkitCompassHeading === "number") h = e.webkitCompassHeading;          // iOS, true-ish north
  else if (e.absolute && e.alpha != null) h = (360 - e.alpha) % 360;                    // Android absolute
  if (h == null) return;
  heading = (h + Number($("#df-offset").value || 0) + 360) % 360;
  $("#hdg").textContent = `${Math.round(heading)}°`;
  $("#needle").style.transform = `rotate(${heading}deg)`;
  if (compassOn) $("#df-bearing").value = Math.round(heading);
}
$("#btn-compass").onclick = async () => {
  try {
    if (typeof DeviceOrientationEvent !== "undefined" && DeviceOrientationEvent.requestPermission) {
      if ((await DeviceOrientationEvent.requestPermission()) !== "granted") return msg("Compass permission denied.");
    }
  } catch (e) { return msg("Compass: " + e.message); }
  compassOn = !compassOn;
  $("#btn-compass").textContent = compassOn ? "Compass on" : "Use compass";
  window.addEventListener("deviceorientationabsolute", onOrient);
  window.addEventListener("deviceorientation", onOrient);
  if (!window.isSecureContext) msg("Compass needs HTTPS in most browsers – or type the bearing from a hand compass.");
  else msg("Compass readings are magnetic on some devices – calibrate with the antenna offset if needed.");
};
$("#btn-record").onclick = () => {
  const b = Number($("#df-bearing").value);
  if ($("#df-bearing").value === "" || !(b >= 0 && b < 360)) return msg("Enter a bearing 0–359°.");
  if (!state || !state.kit) return msg("Need a position for this bearing: connect GPS or press Tablet GPS.");
  const tab = state.sensors.find((s) => s.sensor_id === "tablet" && Date.now() / 1000 - s.timestamp < 30);
  const from = tab || state.kit;
  send({ type: "manual_bearing", emitter_id: $("#df-emitter").value.trim() || "manual-1", bearing_deg: b,
         sigma_deg: Number($("#df-sigma").value), track_hint: $("#df-track").value || undefined });
  msg(`Recorded ${b}° from ${fmtLL(from.lat, from.lon)} (${tab ? "tablet GPS" : "kit"}). Move ≥50 m sideways and take another.`);
};
function msg(t) { $("#df-msg").textContent = t; }

/* --------------------------------------------------------------- live link */
function send(o) { if (ws && ws.readyState === 1) ws.send(JSON.stringify(o)); else msg("Not connected."); }
function connect() {
  ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`);
  ws.onopen = () => { $("#conn").textContent = "live"; $("#conn").className = "pill ok"; };
  ws.onmessage = (e) => { const d = JSON.parse(e.data); if (d.error) return msg(d.error); state = d; render(); };
  ws.onclose = () => { $("#conn").textContent = "offline"; $("#conn").className = "pill bad"; setTimeout(connect, 2000); };
}
window.addEventListener("resize", () => { if (view === "map") map.invalidateSize(); else if (state) drawRadar(); });
connect();
