// map3d.js — "Mapa de pantalla" en 3D, distinto para cada modelo de calibración.
//
// Mundo (igual que la calibración): x derecha, y abajo, z al frente; el arma en
// el origen y el Centro de la pantalla a distancia 1 sobre la línea de mira.
//   LIN  panel genérico, sin suponer geometría (cuentas → pantalla)
//   TAN  plano perpendicular a la línea de mira al Centro
//   CIL  pared cilíndrica con el arma en su eje
"use strict";

(function (root) {
  const RAD = Math.PI / 180;
  const LIN = 0, TAN = 1, CIL = 2;
  const DEFAULT_FOV = { h: 30 * RAD, v: 18 * RAD };   // ilustrativo
  const VIEWS = {
    [LIN]: { az: 22, el: 16, dist: 2.6 },
    [TAN]: { az: 34, el: 22, dist: 2.3 },
    [CIL]: { az: 32, el: 32, dist: 2.8 },
  };
  const GUN_VIEW = { az: 0, el: 0, dist: 1 };          // ojo en el arma
  const TITLES = ["LIN · panel genérico", "TAN · plano perpendicular a la mira", "CIL · pared cilíndrica"];

  const clamp = (x, lo, hi) => Math.max(lo, Math.min(hi, x));

  /** Punto 3D de la coordenada normalizada (u, w) sobre la superficie. */
  function surfacePoint(model, u, w, fov) {
    const th = Math.tan(clamp(fov.h, 0.02, 80 * RAD));
    const tv = Math.tan(clamp(fov.v, 0.02, 80 * RAD));
    if (model === CIL) {
      const a = u * clamp(fov.h, 0.02, 170 * RAD);      // arco lineal en el ángulo
      return [Math.sin(a), w * tv, Math.cos(a)];
    }
    return [u * th, w * tv, 1];
  }

  const sub = (a, b) => [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
  const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
  const cross = (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
  const unit = (a) => { const n = Math.hypot(...a) || 1; return [a[0] / n, a[1] / n, a[2] / n]; };

  /** Cámara en órbita alrededor del Centro de la pantalla. */
  function camera(view) {
    const az = view.az * RAD, el = clamp(view.el, -85, 85) * RAD;
    const target = [0, 0, 1];
    const pos = [
      -view.dist * Math.sin(az) * Math.cos(el),
      -view.dist * Math.sin(el),
      1 - view.dist * Math.cos(az) * Math.cos(el),
    ];
    const f = unit(sub(target, pos));
    const r = unit(cross([0, 1, 0], f));
    const d = cross(f, r);
    return { pos, f, r, d };
  }

  /** Proyección sin escala: [x, y, profundidad] o null si queda detrás. */
  function project(cam, p) {
    const q = sub(p, cam.pos);
    const z = dot(q, cam.f);
    return z < 0.08 ? null : [dot(q, cam.r) / z, dot(q, cam.d) / z, z];
  }

  /**
   * Semiángulos reales de la superficie a partir de los puntos del asistente.
   * En el plano (TAN) la elevación del encoder en una esquina va encogida por
   * cos(giro), y los objetivos están en ±edge de la tangente, no del ángulo.
   */
  function fovFromCapture(points, cprH, cprV, edge, model) {
    if (!points || points.length < 3 || !cprH || !cprV) return null;
    const [hc, vc] = points[0];
    let h = 0, v = 0;
    for (const p of points.slice(1)) {
      const ah = Math.min(1.39, Math.abs(p[0] - hc) * 2 * Math.PI / cprH);
      const av = Math.min(1.39, Math.abs(p[1] - vc) * 2 * Math.PI / cprV);
      h += model === CIL ? ah : Math.tan(ah);
      v += model === CIL ? Math.tan(av) : Math.tan(av) / Math.cos(ah);
    }
    const n = points.length - 1;
    h /= n * edge;
    v = Math.atan(v / (n * edge));
    if (model !== CIL) h = Math.atan(h);
    return h > 0.02 && v > 0.02 ? { h, v } : null;
  }

  class Map3D {
    constructor(canvas) {
      this.cv = canvas;
      this.model = TAN;
      this.view = { ...VIEWS[TAN] };
      this.zoom = 1;
      this.bind();
    }

    setModel(model) {
      if (model === this.model || !VIEWS[model]) return;
      this.model = model;
      this.reset();
    }

    reset() { this.view = { ...VIEWS[this.model] }; this.zoom = 1; }
    fromGun() { this.view = { ...GUN_VIEW }; this.zoom = 1; }

    orbit(dx, dy) {
      this.view.az = (this.view.az + dx * 0.4) % 360;
      this.view.el = clamp(this.view.el + dy * 0.4, -85, 85);
      // Al girar desde el arma se aleja el ojo para ver la escena
      if (this.view.dist < 2) this.view.dist = 2.3;
    }

    bind() {
      let last = null;
      this.cv.addEventListener("pointerdown", (e) => {
        if (e.button !== 0) return;
        this.cv.setPointerCapture(e.pointerId);
        last = [e.clientX, e.clientY];
      });
      this.cv.addEventListener("pointermove", (e) => {
        if (!last) return;
        this.orbit(e.clientX - last[0], e.clientY - last[1]);
        last = [e.clientX, e.clientY];
      });
      const end = () => { last = null; };
      this.cv.addEventListener("pointerup", end);
      this.cv.addEventListener("pointercancel", end);
      this.cv.addEventListener("lostpointercapture", end);
      this.cv.addEventListener("dblclick", () => this.reset());
      this.cv.addEventListener("wheel", (e) => {
        e.preventDefault();
        this.zoom = clamp(this.zoom * (e.deltaY < 0 ? 1.12 : 1 / 1.12), 0.4, 4);
      }, { passive: false });
    }

    /**
     * s = { fov, measured, targets: [{u, w, name, state}], cursor: [u, w] | null }
     */
    draw(g, w, h, s) {
      const model = this.model, fov = s.fov || DEFAULT_FOV;
      const cam = camera(this.view);
      const showGun = model !== LIN && this.view.dist >= 2;
      const P = (u, v) => project(cam, surfacePoint(model, u, v, fov));

      // Encaje: que la superficie (y el arma) quepan siempre
      let mx = 0.05, my = 0.05;
      const fit = (q) => { if (q) { mx = Math.max(mx, Math.abs(q[0])); my = Math.max(my, Math.abs(q[1])); } };
      for (let i = -8; i <= 8; i++) { fit(P(i / 8, -1)); fit(P(i / 8, 1)); }
      if (showGun) fit(project(cam, [0, 0, 0]));
      const k = Math.min((w / 2 - 34) / mx, (h / 2 - 30) / my) * this.zoom;
      const S = (q) => [w / 2 + q[0] * k, h / 2 + q[1] * k];

      const path = (pts) => {
        g.beginPath();
        let pen = false;
        for (const q of pts) {
          if (!q) { pen = false; continue; }
          const [x, y] = S(q);
          pen ? g.lineTo(x, y) : g.moveTo(x, y);
          pen = true;
        }
        g.stroke();
      };
      const along = (fixed, horizontal) => {
        const pts = [];
        for (let i = -24; i <= 24; i++) pts.push(horizontal ? P(i / 24, fixed) : P(fixed, i / 24));
        return pts;
      };

      g.fillStyle = "#060b14";
      g.fillRect(0, 0, w, h);

      // Superficie
      const rim = [...along(-1, true), ...along(1, false), ...along(1, true).reverse(), ...along(-1, false).reverse()];
      if (rim.every(Boolean)) {
        g.beginPath();
        rim.forEach((q, i) => (i ? g.lineTo(...S(q)) : g.moveTo(...S(q))));
        g.closePath();
        g.fillStyle = "rgba(56,189,248,.07)";
        g.fill();
      }
      for (let i = -4; i <= 4; i++) {
        const edge = Math.abs(i) === 4, axis = i === 0;
        g.strokeStyle = edge ? "#4a6499" : axis ? "#2f4672" : "#1b2a47";
        g.lineWidth = edge ? 2 : 1;
        path(along(i / 4, true));
        path(along(i / 4, false));
      }

      // Arma, ejes de mira a las esquinas y línea al Centro
      const gun = showGun ? project(cam, [0, 0, 0]) : null;
      const ray = (u, v, color, width, dash = []) => {
        if (!gun) return;
        g.strokeStyle = color;
        g.lineWidth = width;
        g.setLineDash(dash);
        path([gun, P(u, v)]);
        g.setLineDash([]);
      };
      for (const [u, v] of [[-1, -1], [1, -1], [1, 1], [-1, 1]]) ray(u, v, "rgba(138,155,184,.25)", 1);
      ray(0, 0, "rgba(138,155,184,.7)", 1, [4, 4]);

      // Objetivos
      g.font = "11px Segoe UI";
      g.textAlign = "center";
      for (const t of s.targets || []) {
        const q = P(t.u, t.w);
        if (!q) continue;
        const [x, y] = S(q);
        g.beginPath();
        g.arc(x, y, t.state === "active" ? 8 : 5, 0, Math.PI * 2);
        g.fillStyle = t.state === "active" ? "#f59e0b" : t.state === "done" ? "#2dd4bf" : "#35507f";
        g.fill();
        g.fillStyle = "#8a9bb8";
        if (t.name) g.fillText(t.name, x, t.w > 0 ? y - 10 : y + 18);
      }

      // Cursor y su rayo
      if (s.cursor) {
        const u = clamp(s.cursor[0], -1.05, 1.05), v = clamp(s.cursor[1], -1.05, 1.05);
        ray(u, v, "#38bdf8", 2);
        const q = P(u, v);
        if (q) {
          g.beginPath();
          g.arc(...S(q), 7, 0, Math.PI * 2);
          g.fillStyle = "#38bdf8";
          g.fill();
          g.strokeStyle = "#e6f6ff";
          g.lineWidth = 1.5;
          g.stroke();
        }
      }
      if (gun) {
        const [x, y] = S(gun);
        g.fillStyle = "#2dd4bf";
        g.beginPath();
        g.arc(x, y, 6, 0, Math.PI * 2);
        g.fill();
        g.fillStyle = "#8a9bb8";
        g.fillText("ARMA", x, y + 19);
      }

      g.textAlign = "left";
      g.fillStyle = "#8a9bb8";
      g.font = "12px Segoe UI";
      g.fillText(TITLES[model], 10, 18);
      if (model !== LIN) {
        const deg = (a) => Math.round(a / RAD);
        g.font = "11px Segoe UI";
        g.fillText(`±${deg(fov.h)}° × ±${deg(fov.v)}° · ${s.measured ? "medido" : "ilustrativo"}`, 10, 34);
      }
    }
  }

  const api = { Map3D, surfacePoint, camera, project, fovFromCapture, DEFAULT_FOV, VIEWS, GUN_VIEW, LIN, TAN, CIL };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.M3D = api;
})(typeof window !== "undefined" ? window : globalThis);
