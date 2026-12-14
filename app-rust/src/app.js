// M2.50 DAQ — interfaz. Sin framework: Tauri sirve estos archivos tal cual.
// La pantalla del C3 la dibuja c3screen.js y los paneles los maneja layout.js.
"use strict";

const { invoke } = window.__TAURI__.core;
const { listen } = window.__TAURI__.event;
const $ = (id) => document.getElementById(id);

// ── Constantes ────────────────────────────────────────────────────────────
const { ST, ERR_TEXT, MODEL_NAMES: MODELS, TARGETS, TARGET_NAMES, EDGE } = C3;
const ACT = { CONFIRM: 4, BACK: 5, CANCEL: 6, MONITOR_ON: 7, MONITOR_OFF: 8 };
const STYLE_NAMES = ["Clásico", "Cinta", "Tambor"];
const SCREEN_NAMES = ["munición", "asistente", "resultado", "probar"];
const HIST_LEN = 600;          // 12 s a 50 Hz
const PROBE_REFRESH_MS = 2000; // el S3 apaga PROBAR a los 5 s sin refresco
const LAYOUT_KEY = "m250.layout.v2";

// Rejilla de 24 columnas · filas de 8 px
const DEFAULT_LAYOUT = {
  ammo:     { x: 0,  y: 0,   w: 8,  h: 22, minW: 5, minH: 17 },
  sensors:  { x: 8,  y: 0,   w: 8,  h: 22, minW: 5, minH: 19 },
  encoders: { x: 16, y: 0,   w: 8,  h: 22, minW: 5, minH: 17 },
  c3:       { x: 0,  y: 22,  w: 8,  h: 57, minW: 6, minH: 30 },
  chart:    { x: 8,  y: 22,  w: 16, h: 33, minW: 8, minH: 18 },
  wizard:   { x: 8,  y: 55,  w: 8,  h: 39, minW: 6, minH: 24 },
  map:      { x: 16, y: 55,  w: 8,  h: 39, minW: 5, minH: 22 },
  model:    { x: 0,  y: 79,  w: 8,  h: 28, minW: 6, minH: 18 },
  shot:     { x: 8,  y: 94,  w: 16, h: 19, minW: 6, minH: 15 },
  sim:      { x: 0,  y: 113, w: 24, h: 34, minW: 8, minH: 22 },
};

// ── Estado ────────────────────────────────────────────────────────────────
const freshData = () => ({
  frame: null,
  cal: null,
  hist: [],
  mirror: null,               // último espejo del C3 físico
  emu: new C3.Emulator(),     // C3 virtual (solo simulador)
  times: [],                  // llegada de frames, para los Hz
});

const S = {
  mode: "none",               // usb | sim | none
  linkStatus: "stopped",
  stale: false,
  style: 0,
  probing: null,              // temporizador de PROBAR
  cprDirty: false,
  sim: { s1: false, s2: false, s3: false, burst: false },
  ...freshData(),
};

const screen = new C3.Screen();
let dashboard = null;

// ── Utilidades ────────────────────────────────────────────────────────────
function toast(msg) {
  const t = $("toast");
  t.textContent = String(msg);
  t.classList.add("show");
  clearTimeout(toast._h);
  toast._h = setTimeout(() => t.classList.remove("show"), 2600);
}

/** Ejecuta un comando; muestra el error y devuelve {ok, value}. */
async function call(cmd, args) {
  try {
    return { ok: true, value: await invoke(cmd, args) };
  } catch (e) {
    toast(e);
    return { ok: false, value: undefined };
  }
}

const fmt = (n, d = 0) => (Number.isFinite(n) ? n.toFixed(d) : "—");
const sgn = (v) => (v >= 0 ? `+${v}` : `${v}`);
const clock = () => Math.round(performance.now());
const setText = (id, t) => { const el = $(id); if (el.textContent !== t) el.textContent = t; };
const online = () => S.mode !== "none" && !S.stale;

/** Ajusta el búfer de un canvas a su tamaño en pantalla y lo limpia. */
function fitCanvas(cv) {
  const dpr = window.devicePixelRatio || 1;
  const w = cv.clientWidth, h = cv.clientHeight;
  if (!w || !h) return null;
  if (cv.width !== Math.round(w * dpr) || cv.height !== Math.round(h * dpr)) {
    cv.width = Math.round(w * dpr);
    cv.height = Math.round(h * dpr);
  }
  const g = cv.getContext("2d");
  g.setTransform(dpr, 0, 0, dpr, 0, 0);
  g.clearRect(0, 0, w, h);
  return { g, w, h };
}

// ── Enlace ────────────────────────────────────────────────────────────────
// El enlace con el S3 puede ser USB o Bluetooth: para la interfaz es el mismo
// modo "usb" (hardware real); el detalle dice el puerto o "Bluetooth".
const BLE_PORT = "@ble";
const LINK_TEXT = {
  connecting: ["Buscando…", "pill-warn"],
  connected: ["Conectado", "pill-usb"],
  stale: ["Sin datos", "pill-warn"],
  simulator: ["Simulador", "pill-sim"],
  failed: ["Sin enlace", "pill-err"],
  lost: ["Enlace perdido", "pill-err"],
  stopped: ["Desconectado", "pill-off"],
};

function setLink(link) {
  const was = S.linkStatus;
  S.linkStatus = link.status;
  S.stale = link.status === "stale";
  // "stale" y la vuelta desde "stale" son el mismo enlace: no se borra nada
  const resume = S.stale || (was === "stale" && link.status === "connected");
  S.mode = ["connected", "stale"].includes(link.status) ? "usb"
    : link.status === "simulator" ? "sim" : "none";
  if (!resume) resetData();

  const [txt, cls] = LINK_TEXT[link.status] || LINK_TEXT.stopped;
  const pill = $("linkPill");
  pill.textContent = link.detail && link.detail !== txt ? `${txt} · ${link.detail}` : txt;
  pill.title = pill.textContent;
  pill.className = `pill ${cls}`;
  $("btnUsb").textContent = (S.mode === "usb" || link.status === "connecting")
    ? "Desconectar" : "Conectar";
  $("btnSim").textContent = S.mode === "sim" ? "Detener simulador" : "Simulador";
  $("btnSim").classList.toggle("on", S.mode === "sim");
  $("simNotice").style.display = S.mode === "sim" ? "none" : "";
  if (link.status === "failed" || link.status === "lost") {
    toast(link.detail);
    refreshPorts();
  }
  const dlg = $("offerDlg");
  if (link.status === "failed") {
    setText("offerText", `No se pudo conectar con el ESP32-S3: ${link.detail}`);
    if (!dlg.open) dlg.showModal();
  } else if (dlg.open) {
    dlg.close();
  }
}

/** Nada de datos de una sesión anterior en pantalla. */
function resetData() {
  stopProbe(false);
  capture = null;
  simShot = null;
  held.s1 = held.s2 = held.s3 = false;
  clearInterval(forceTimer);
  document.querySelectorAll("[data-force]").forEach((b) => b.classList.remove("on"));
  Object.assign(S, freshData());
  screen.reset();
  S.cprDirty = false;
  S.sim = { s1: false, s2: false, s3: false, burst: false };
  paintSimButtons();
  $("simPosH").value = $("simPosV").value = 0;
  $("simRpm").value = 300;
  $("simMag").value = 50;
  $("simCur").value = 50;
}

// ── Datos ─────────────────────────────────────────────────────────────────
function onFrame(f) {
  const prev = S.frame;
  S.frame = f;
  const shot = !!prev && f.rounds_fired > prev.rounds_fired;
  S.hist.push({ h: f.enc_h, v: f.enc_v, s1: f.s1, s2: f.s2, s3: f.s3, shot });
  if (S.hist.length > HIST_LEN) S.hist.splice(0, S.hist.length - HIST_LEN);
  S.times.push(clock());
  if (S.times.length > 50) S.times.shift();
  if (S.mode === "sim" && f.valve_blocked && S.sim.burst) {
    S.sim.burst = false;           // el simulador detiene la ráfaga sin balas
    S.sim.s3 = false;
    paintSimButtons();
  }
}

function onCal(c) {
  const prev = S.cal;
  S.cal = c;
  trackCapture(c);
  const sel = $("modelSel");
  if (document.activeElement !== sel) sel.value = String(c.model);
  if (!S.cprDirty) {
    for (const [id, v] of [["cprH", c.cpr_h], ["cprV", c.cpr_v]]) {
      if (document.activeElement !== $(id)) $(id).value = v;
    }
  }
  if (S.probing && c.state === ST.CAPTURE && prev && prev.state !== ST.CAPTURE) stopProbe(true);
}

/** Espejo del C3 físico: lo que de verdad hay en su pantalla. */
function onMirror(m) {
  if (S.mode !== "usb") return;
  S.mirror = m;
  if (!m.seen) return;
  // El estado puede tener ya `age_ms` de antigüedad
  const older = (v, max) => Math.min(max, v + m.age_ms);
  screen.apply({
    ...m,
    fire_ms: older(m.fire_ms, 65535),
    reload_ms: m.reloading ? older(m.reload_ms, 1000) : 0,
  }, clock());
}

/** Simulador: el C3 virtual recibe lo que el S3 le enviaría. */
function onSimC3(p) {
  if (S.mode !== "sim") return;
  const now = clock();
  S.emu.onAmmo(p.mx, p.cur, p.flags, now);
  S.emu.setLink(true);
  if (p.cal) S.emu.onCal(p.cal, now);
}

// ── Vista: operación ──────────────────────────────────────────────────────
function renderOp() {
  const f = S.frame;
  const badge = (id, on, warn = false) => {
    const cls = `badge${on ? (warn ? " warn" : " on") : ""}`;
    if ($(id).className !== cls) $(id).className = cls;
  };
  badge("bS1", f?.s1);
  badge("bS2", f?.s2);
  badge("bS3", f?.s3);
  badge("bValve", f?.valve);
  badge("bBlock", f?.valve_blocked, true);

  const bar = $("ammoBar");
  if (!f) {
    setText("ammoLeft", "—");
    setText("ammoMax", "—");
    bar.style.width = "0%";
    setText("ammoInfo", S.mode === "none" ? "Conecta el S3 o activa el simulador" : "Esperando datos…");
    setText("encH", "—");
    setText("encV", "—");
    setText("degH", "");
    setText("degV", "");
    setText("linkRate", "");
  } else {
    const max = Math.max(1, f.magazine_max);
    const left = Math.max(0, max - f.rounds_fired);
    const frac = left / max;
    setText("ammoLeft", String(left));
    setText("ammoMax", String(f.magazine_max));
    bar.style.width = `${frac * 100}%`;
    bar.style.background = frac > 0.5 ? "var(--green)" : frac >= 0.2 ? "var(--amber)" : "var(--red)";
    setText("ammoInfo", f.valve_blocked
      ? "Cargador agotado: mantén S1 para recargar"
      : `Disparadas: ${f.rounds_fired}`);
    setText("encH", String(f.enc_h));
    setText("encV", String(f.enc_v));
    setText("degH", S.cal?.cpr_h ? `${fmt(f.enc_h / S.cal.cpr_h * 360, 1)}°` : "");
    setText("degV", S.cal?.cpr_v ? `${fmt(f.enc_v / S.cal.cpr_v * 360, 1)}°` : "");
    const t = S.times;
    const span = t.length > 1 ? (t[t.length - 1] - t[0]) / 1000 : 0;
    setText("linkRate", S.stale ? "sin datos" : span ? `${fmt((t.length - 1) / span)} Hz` : "");
  }

  const c = S.cal;
  const calibrated = c ? c.calibrated : !!f?.calibrated;
  setText("calLine", calibrated
    ? `Calibrado · modelo ${MODELS[c ? c.model : (f?.cal_model_tan ? 1 : 0)]}`
    : "Sin calibrar");

  $("btnPulse").disabled = !online() || !!f?.valve_blocked || c?.state === ST.CAPTURE;
  const canForce = S.mode === "usb" && online();
  document.querySelectorAll("[data-force]").forEach((b) => { b.disabled = !canForce; });
  if (S.mode === "sim" && f) {
    for (const [id, v] of [["simPosH", f.enc_h], ["simPosV", f.enc_v]]) {
      if (document.activeElement !== $(id)) $(id).value = v;
    }
  }
  drawChart();
}

function drawChart() {
  const fit = fitCanvas($("chart"));
  if (!fit) return;
  const { g, w, h } = fit;
  g.fillStyle = "#070b12";
  g.fillRect(0, 0, w, h);

  const H = S.hist;
  if (H.length < 2) {
    g.fillStyle = "#8a9bb8";
    g.font = "13px Segoe UI";
    g.textAlign = "center";
    g.fillText("Sin datos todavía", w / 2, h / 2);
    return;
  }
  const LANE = 9, lanes = 3 * LANE + 4;      // pistas S1 S2 S3
  const plot = Math.max(20, h - lanes);
  let lo = Infinity, hi = -Infinity;
  for (const p of H) {
    lo = Math.min(lo, p.h, p.v);
    hi = Math.max(hi, p.h, p.v);
  }
  if (hi - lo < 200) { const m = (hi + lo) / 2; lo = m - 100; hi = m + 100; }
  const pad = (hi - lo) * 0.08;
  lo -= pad; hi += pad;
  const y = (v) => plot - ((v - lo) / (hi - lo)) * plot;
  const x = (i) => ((HIST_LEN - H.length + i) / (HIST_LEN - 1)) * w;

  g.strokeStyle = "#1a2740";
  g.lineWidth = 1;
  for (let k = 1; k <= 4; k++) {
    g.beginPath(); g.moveTo(0, (plot * k) / 4); g.lineTo(w, (plot * k) / 4); g.stroke();
  }
  if (lo < 0 && hi > 0) {
    g.strokeStyle = "#2c3f63";
    g.beginPath(); g.moveTo(0, y(0)); g.lineTo(w, y(0)); g.stroke();
  }

  g.fillStyle = "rgba(245,158,11,.85)";
  H.forEach((p, i) => { if (p.shot) g.fillRect(x(i), 0, 2, plot); });

  const step = w / (HIST_LEN - 1) + 0.6;
  [["s1", "#f59e0b"], ["s2", "#c4b5fd"], ["s3", "#ef4444"]].forEach(([key, color], n) => {
    const top = plot + 4 + n * LANE;
    g.fillStyle = "#101a2d";
    g.fillRect(0, top, w, LANE - 2);
    g.fillStyle = color;
    H.forEach((p, i) => { if (p[key]) g.fillRect(x(i), top, step, LANE - 2); });
    g.fillStyle = "#8a9bb8";
    g.font = "8px Consolas";
    g.textAlign = "left";
    g.fillText(key.toUpperCase(), 2, top + LANE - 2);
  });

  const line = (key, color) => {
    g.strokeStyle = color;
    g.lineWidth = 1.6;
    g.beginPath();
    H.forEach((p, i) => (i ? g.lineTo(x(i), y(p[key])) : g.moveTo(x(i), y(p[key]))));
    g.stroke();
  };
  line("h", "#38bdf8");
  line("v", "#2dd4bf");
  g.fillStyle = "#8a9bb8";
  g.font = "11px Consolas";
  g.textAlign = "left";
  g.fillText(hi.toFixed(0), 6, 12);
  g.fillText(lo.toFixed(0), 6, plot - 4);
}

// ── Vista: calibración ────────────────────────────────────────────────────
function renderCal() {
  const c = S.cal;
  const live = online();
  const capturing = live && c?.state === ST.CAPTURE;
  document.querySelectorAll("[data-cal]").forEach((b) => {
    const act = Number(b.dataset.cal);
    b.disabled = act === ACT.CONFIRM ? !(capturing && c.stable)
      : act === ACT.BACK ? !(capturing && c.step > 0)
      : act === ACT.CANCEL ? !capturing
      : !live;
  });
  $("btnProbe").disabled = !live || capturing;
  $("modelSel").disabled = $("btnCpr").disabled = !live || capturing;
  const probing = !!S.probing || !!c?.monitor;
  setText("btnProbe", probing ? "Dejar de probar" : "Probar cursor");
  $("btnProbe").classList.toggle("on", probing);

  if (!c) {
    for (const id of ["wzState", "wzTarget", "wzCounts", "wzStable", "wzResidual", "wzError"]) setText(id, "—");
    drawMap(null);
    return;
  }
  const names = TARGET_NAMES[c.n] || [];
  setText("wzState",
    c.state === ST.CAPTURE ? `Capturando · paso ${c.step + 1}/${c.n}`
    : c.state === ST.OK ? "Calibrado"
    : c.state === ST.ERR ? "Error"
    : "Inactivo");
  setText("wzTarget", c.state === ST.CAPTURE ? (names[c.step] || "—") : "—");
  setText("wzCounts", `H ${sgn(c.enc_h)}   V ${sgn(c.enc_v)}`);
  setText("wzStable", c.stable ? (c.state === ST.CAPTURE ? "Quieta · puedes fijar" : "Quieta") : "Moviéndose");
  $("wzStable").style.color = c.stable ? "var(--teal)" : "var(--amber)";
  setText("wzResidual", c.calibrated && c.n === 5 ? `${fmt(c.residual, 2)} %` : "—");
  setText("wzError", c.state === ST.ERR || c.error ? ERR_TEXT[c.error] || "Error" : "—");
  drawMap(c);
}

// Semiángulos de la pantalla medidos en el último asistente (para el 3D)
const FOV_KEY = "m250.fov";
let map3d = null;
let capture = null;   // {n, points} mientras dura el asistente
// Puntos {points, cprH, cprV} de la última calibración: los de la pantalla real
// se guardan; los del simulador viven solo mientras dura.
let simShot = null;

function realShot() {
  try {
    const s = JSON.parse(localStorage.getItem(FOV_KEY) || "null");
    return s && Array.isArray(s.points) ? s : null;
  } catch (_) {
    return null;
  }
}

let storedShot = realShot();

/** Anota la posición de cada punto fijado: la última vista en su paso. */
function trackCapture(c) {
  if (c.state === ST.CAPTURE) {
    if (!capture || capture.n !== c.n) capture = { n: c.n, points: [] };
    capture.points[c.step] = [c.enc_h, c.enc_v];
    capture.points.length = c.step + 1;
    return;
  }
  // Si la app se enganchó a medias faltan puntos: se descarta
  if (capture && c.state === ST.OK && capture.n > 1
      && Array.from({ length: capture.n }, (_, i) => capture.points[i]).every(Boolean)) {
    const shot = { points: capture.points, cprH: c.cpr_h, cprV: c.cpr_v };
    if (S.mode === "sim") simShot = shot;
    else {
      try { localStorage.setItem(FOV_KEY, JSON.stringify(shot)); } catch (_) { /* ignore */ }
      storedShot = shot;
    }
  }
  capture = null;
}

function drawMap(c) {
  map3d.setModel(c ? c.model : Number($("modelSel").value));
  const fit = fitCanvas($("mapCanvas"));
  if (!fit) return;
  const capturing = c?.state === ST.CAPTURE;
  // Tras un re-centrado el S3 sigue enviando n = 1: se muestran los 5
  const n = c && (capturing || c.n > 1) ? c.n : 5;
  const names = TARGET_NAMES[n] || [];
  const targets = (TARGETS[n] || TARGETS[1]).map((p, i) => ({
    u: p[0] * EDGE,
    w: p[1] * EDGE,
    name: names[i],
    state: capturing && i === c.step ? "active" : capturing && i < c.step ? "done" : "idle",
  }));
  // Durante la captura el HID está fijo en el objetivo: no hay cursor propio
  const cursor = c?.calibrated && !capturing ? [c.u, c.w] : null;
  const shot = S.mode === "sim" ? simShot : storedShot;
  const fov = shot && M3D.fovFromCapture(shot.points, shot.cprH, shot.cprV, EDGE, map3d.model);
  map3d.draw(fit.g, fit.w, fit.h, { fov, measured: !!fov, targets, cursor });
}

// ── Vista: pantalla del C3 ────────────────────────────────────────────────
let c3Image = null;

/** Qué se puede afirmar de la pantalla física: [aviso, atenuar]. */
function c3Health() {
  if (S.mode === "none") return ["Sin enlace con el S3", true];
  if (S.mode === "sim") return ["", false];
  if (S.stale) return ["El S3 dejó de enviar: última imagen conocida", true];
  const m = S.mirror;
  if (!m) return [S.frame ? "El S3 no reporta el C3: actualiza su firmware" : "Esperando datos del S3…", true];
  if (!m.seen) return ["El C3 no responde: ¿encendido y con el firmware actual?", true];
  if (!m.alive) return ["C3 sin respuesta: última imagen conocida", true];
  return ["", false];
}

function renderC3() {
  const now = clock();
  if (S.mode === "sim") {
    S.emu.step(now);
    screen.apply(S.emu.state(now), now);
  }
  const cv = $("c3Canvas");
  const g = cv.getContext("2d");
  c3Image = c3Image || g.createImageData(240, 240);
  screen.render(now).toRGBA(c3Image.data);
  g.putImageData(c3Image, 0, 0);

  const [warn, dim] = c3Health();
  setText("c3Warn", warn);
  cv.classList.toggle("dim", dim);
  const s = screen.s;
  const style = s ? s.style : S.style;
  let note = "";
  if (!warn && s) {
    const what = !s.have_data && s.scr === 0 ? "arranque" : SCREEN_NAMES[s.scr];
    note = `${S.mode === "sim" ? "C3 simulado" : "Igual que el C3 físico"} · ${STYLE_NAMES[style]} · ${what}`;
  }
  setText("c3Note", note);
  document.querySelectorAll(".style-btn").forEach((b) =>
    b.classList.toggle("active", Number(b.dataset.style) === style));
}

// ── Render continuo (~30 fps) ─────────────────────────────────────────────
let lastDraw = 0;
function loop(ts) {
  if (ts - lastDraw >= 33) {
    lastDraw = ts;
    renderOp();
    renderCal();
    renderC3();
  }
  requestAnimationFrame(loop);
}

// ── Controles ─────────────────────────────────────────────────────────────
async function refreshPorts() {
  const ports = (await call("ports")).value || [];
  const sel = $("portSel");
  // Se recuerda la elección entre sesiones (p. ej. siempre Bluetooth)
  const prev = sel.options.length ? sel.value : localStorage.getItem("m250.port") || "";
  sel.innerHTML = "";
  sel.add(new Option("USB auto", ""));
  ports.forEach((p) => sel.add(new Option(p, p)));
  sel.add(new Option("Bluetooth (M250-S3)", BLE_PORT));
  if ([...sel.options].some((o) => o.value === prev)) sel.value = prev;
}

async function onUsbClick() {
  if (S.mode === "usb" || S.linkStatus === "connecting") {
    await call("disconnect");
    return;
  }
  const port = $("portSel").value;
  if (port === BLE_PORT) await call("connect_ble");
  else await call("connect_usb", { port: port || null });
}

async function onSimClick() {
  await call(S.mode === "sim" ? "stop_sim" : "start_sim");
}

function stopProbe(send) {
  if (!S.probing) return;
  clearInterval(S.probing);
  S.probing = null;
  if (send) call("cal_action", { act: ACT.MONITOR_OFF });
}

async function onProbeClick() {
  if (S.probing || S.cal?.monitor) {
    stopProbe(false);
    await call("cal_action", { act: ACT.MONITOR_OFF });
    return;
  }
  if (!(await call("cal_action", { act: ACT.MONITOR_ON })).ok) return;
  S.probing = setInterval(() => {
    if (online()) call("cal_action", { act: ACT.MONITOR_ON });
  }, PROBE_REFRESH_MS);
}

function bindCal() {
  document.querySelectorAll("[data-cal]").forEach((b) => {
    b.addEventListener("click", () => {
      stopProbe(true);
      call("cal_action", { act: Number(b.dataset.cal) });
    });
  });
  $("modelSel").addEventListener("change", (e) => {
    call("cal_model", { model: Number(e.target.value) });
    e.target.blur();
  });
  for (const id of ["cprH", "cprV"]) $(id).addEventListener("input", () => { S.cprDirty = true; });
  $("btnCpr").addEventListener("click", async () => {
    const h = Number($("cprH").value), v = Number($("cprV").value);
    if (![h, v].every((n) => Number.isInteger(n) && n >= 1 && n <= 65535)) {
      toast("El CPR debe ser un entero entre 1 y 65535");
      return;
    }
    const a = await call("set_cpr", { axisH: true, cpr: h });
    if (!a.ok) return;
    if ((await call("set_cpr", { axisH: false, cpr: v })).ok) {
      S.cprDirty = false;
      toast("CPR aplicado");
    }
  });
  $("btnProbe").addEventListener("click", onProbeClick);
}

function bindOp() {
  const ms = $("pulseMs");
  ms.addEventListener("input", () => { $("pulseMsLbl").textContent = `${ms.value} ms`; });
  $("btnPulse").addEventListener("click", () => call("pulse", { ms: Number(ms.value) }));
}

function paintSimButtons() {
  for (const [key, id] of [["s1", "simS1"], ["s2", "simS2"], ["s3", "simS3"], ["burst", "simBurst"]]) {
    $(id).classList.toggle("on", S.sim[key]);
  }
  $("simBurst").textContent = S.sim.burst ? "Activa" : "Desactivada";
}

// Forzado de sensores en el S3: solo mientras se mantiene pulsado, porque
// S3 activo significa válvula abierta.
const held = { s1: false, s2: false, s3: false };
const FORCE_REFRESH_MS = 300;  // el S3 suelta el forzado al segundo sin refresco
let forceTimer = null;

function sendForce() {
  document.querySelectorAll("[data-force]").forEach((b) =>
    b.classList.toggle("on", held[b.dataset.force]));
  const enable = held.s1 || held.s2 || held.s3;
  clearInterval(forceTimer);
  forceTimer = enable ? setInterval(() => {
    if (online()) invoke("sensor_override", { ...held, enable: true }).catch(releaseForce);
    else releaseForce();
  }, FORCE_REFRESH_MS) : null;
  return call("sensor_override", { ...held, enable });
}

function releaseForce() {
  if (!held.s1 && !held.s2 && !held.s3) return;
  held.s1 = held.s2 = held.s3 = false;
  sendForce();
}

function bindForce() {
  document.querySelectorAll("[data-force]").forEach((b) => {
    const key = b.dataset.force;
    const up = () => {
      if (!held[key]) return;
      held[key] = false;
      sendForce();
    };
    b.addEventListener("pointerdown", (e) => {
      if (e.button !== 0 || b.disabled) return;
      b.setPointerCapture(e.pointerId);
      held[key] = true;
      sendForce();
    });
    b.addEventListener("pointerup", up);
    b.addEventListener("pointercancel", up);
    b.addEventListener("lostpointercapture", up);
  });
  window.addEventListener("blur", releaseForce);
}

function bindSim() {
  const sim = async (ctl) => {
    if (S.mode !== "sim") { toast("Activa el simulador primero"); return false; }
    return (await call("sim_control", { ctl })).ok;
  };
  const toggle = async (key) => {
    if (await sim({ [key]: !S.sim[key] })) {
      S.sim[key] = !S.sim[key];
      paintSimButtons();
    }
  };
  for (const [key, id] of [["s1", "simS1"], ["s2", "simS2"], ["s3", "simS3"]]) {
    $(id).addEventListener("click", () => toggle(key));
  }
  $("simBurst").addEventListener("click", async () => {
    await toggle("burst");
    if (!S.sim.burst) {            // al parar la ráfaga el simulador suelta S3
      S.sim.s3 = false;
      paintSimButtons();
    }
  });
  $("simRpm").addEventListener("change", (e) => {
    const rpm = Math.max(10, Math.min(1200, Math.round(Number(e.target.value)) || 300));
    e.target.value = rpm;
    sim({ rpm });
  });
  $("simReload").addEventListener("click", () => sim({ reload: true }));
  $("simApply").addEventListener("click", () => {
    const magazine = Math.max(1, Math.min(255, Math.round(Number($("simMag").value)) || 50));
    const current = Math.max(0, Math.min(magazine, Math.round(Number($("simCur").value)) || 0));
    $("simMag").value = magazine;
    $("simCur").value = current;
    sim({ magazine, current_rounds: current });
  });
  document.querySelectorAll("[data-enc]").forEach((b) => {
    b.addEventListener("click", () => {
      if (S.mode !== "sim") { toast("Activa el simulador primero"); return; }
      call("encoder_delta", { axisH: b.dataset.enc === "h", delta: Number(b.dataset.d) });
    });
  });
  $("simCenter").addEventListener("click", () => sim({ enc_h: 0, enc_v: 0 }));
  $("simPosH").addEventListener("input", (e) => sim({ enc_h: Number(e.target.value) }));
  $("simPosV").addEventListener("input", (e) => sim({ enc_v: Number(e.target.value) }));
}

function bindStyles() {
  document.querySelectorAll(".style-btn").forEach((b) => {
    b.addEventListener("click", async () => {
      const style = Number(b.dataset.style);
      if (!(await call("set_c3_style", { style })).ok) return;
      S.style = style;
      if (!online()) toast("Se enviará al C3 al conectar");
    });
  });
}

function bindAbout() {
  const dlg = $("aboutDlg");
  $("btnAbout").addEventListener("click", async () => {
    const info = (await call("app_info")).value;
    if (info) $("aboutVersion").textContent = info.version;
    dlg.showModal();
  });
  $("btnAboutClose").addEventListener("click", () => dlg.close());
  $("btnGithub").addEventListener("click", () => call("open_link", { kind: "github" }));
  $("btnPortfolio").addEventListener("click", () => call("open_link", { kind: "portfolio" }));
  dlg.addEventListener("click", (e) => { if (e.target === dlg) dlg.close(); });
}

// ── Arranque ──────────────────────────────────────────────────────────────
async function init() {
  map3d = new M3D.Map3D($("mapCanvas"));
  $("btnMapGun").addEventListener("click", () => map3d.fromGun());
  $("btnMapReset").addEventListener("click", () => map3d.reset());
  dashboard = new Layout.Dashboard($("dash"), DEFAULT_LAYOUT, LAYOUT_KEY);
  $("btnLayout").addEventListener("click", () => {
    dashboard.reset();
    toast("Disposición restablecida");
  });
  $("btnRefresh").addEventListener("click", refreshPorts);
  $("btnUsb").addEventListener("click", onUsbClick);
  $("btnSim").addEventListener("click", onSimClick);
  $("btnOfferSim").addEventListener("click", () => { $("offerDlg").close(); onSimClick(); });
  $("btnOfferClose").addEventListener("click", () => $("offerDlg").close());
  bindForce(); bindOp(); bindCal(); bindSim(); bindStyles(); bindAbout();

  await listen("link", (e) => setLink(e.payload));
  await listen("frame", (e) => { if (S.mode !== "none") onFrame(e.payload); });
  await listen("cal", (e) => { if (S.mode !== "none") onCal(e.payload); });
  await listen("c3", (e) => onMirror(e.payload));
  await listen("sim_c3", (e) => onSimC3(e.payload));

  S.style = (await call("get_c3_style")).value ?? 0;
  await refreshPorts();
  $("portSel").addEventListener("change", (e) => localStorage.setItem("m250.port", e.target.value));
  requestAnimationFrame(loop);
}

init();
