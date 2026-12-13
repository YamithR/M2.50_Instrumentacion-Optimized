// layout.js — Paneles libres: arrastrar por la cabecera y cambiar de tamaño
// desde el borde derecho, el inferior o la esquina.
//
// Rejilla de 24 columnas (escalan con la ventana) y filas de 8 px. Los paneles
// no se solapan: el que se mueve manda y los que estorban bajan.
// Se usan eventos de puntero (el arrastre HTML5 no funciona en WebView2).
"use strict";

(function (root) {
  const COLS = 24, ROW = 8, GAP = 10, FOLDED_H = 6;

  const overlaps = (a, b) =>
    a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;

  const height = (it) => (it.folded ? FOLDED_H : it.h);
  const box = (it) => ({ x: it.x, y: it.y, w: it.w, h: height(it) });

  function clamp(it, min) {
    const w = Math.max(min.w, Math.min(COLS, Math.round(it.w)));
    const h = Math.max(min.h, Math.min(400, Math.round(it.h)));
    return {
      ...it, w, h,
      x: Math.max(0, Math.min(COLS - w, Math.round(it.x))),
      y: Math.max(0, Math.round(it.y)),
    };
  }

  /**
   * Devuelve las posiciones sin solapes: `fixedId` no se mueve y el resto, en
   * orden de arriba abajo, baja lo justo para no pisar a los ya colocados.
   */
  function resolve(items, fixedId) {
    const out = {};
    const placed = [];
    const ids = Object.keys(items).sort((a, b) =>
      (a === fixedId ? -1 : b === fixedId ? 1 : items[a].y - items[b].y || items[a].x - items[b].x));
    for (const id of ids) {
      const it = { ...items[id] };
      for (let guard = 0; guard < 100; guard++) {
        const hit = placed.find((p) => overlaps(box(it), p));
        if (!hit) break;
        it.y = hit.y + hit.h;
      }
      placed.push(box(it));
      out[id] = it;
    }
    return out;
  }

  /** Geometría tras desplazar (dx, dy) celdas; mode: "move" | "e" | "s" | "se". */
  function apply(origin, mode, dx, dy) {
    const it = { ...origin };
    if (mode === "move") return { ...it, x: it.x + dx, y: it.y + dy };
    if (mode.includes("e")) it.w = Math.min(origin.w + dx, COLS - origin.x);
    if (mode.includes("s")) it.h = origin.h + dy;
    return it;
  }

  class Dashboard {
    /** defaults: {id: {x,y,w,h,minW,minH}} */
    constructor(el, defaults, storageKey) {
      this.el = el;
      this.defaults = defaults;
      this.key = storageKey;
      this.panels = {};
      for (const p of el.querySelectorAll(":scope > .panel")) this.panels[p.dataset.id] = p;
      this.items = this.load();
      this.drag = null;
      for (const [id, p] of Object.entries(this.panels)) this.bind(id, p);
      new ResizeObserver(() => this.paint()).observe(el);
      this.paint();
    }

    min(id) {
      return { w: this.defaults[id].minW || 5, h: this.defaults[id].minH || 10 };
    }

    load() {
      let saved = null;
      try { saved = JSON.parse(localStorage.getItem(this.key) || "null"); } catch (_) { /* sin almacenamiento */ }
      const items = {};
      for (const id of Object.keys(this.panels)) {
        const d = this.defaults[id];
        const s = saved && saved[id];
        const ok = s && ["x", "y", "w", "h"].every((k) => Number.isFinite(s[k]));
        const src = ok ? s : d;
        items[id] = clamp({ x: src.x, y: src.y, w: src.w, h: src.h, folded: !!(ok && s.folded) }, this.min(id));
      }
      return resolve(items);
    }

    save() {
      try { localStorage.setItem(this.key, JSON.stringify(this.items)); } catch (_) { /* ignore */ }
    }

    reset() {
      try { localStorage.removeItem(this.key); } catch (_) { /* ignore */ }
      this.items = this.load();
      this.paint();
    }

    colWidth() {
      return (this.el.clientWidth - GAP) / COLS;
    }

    paint() {
      const cw = this.colWidth();
      if (cw <= 0) return;
      let bottom = 0;
      for (const [id, p] of Object.entries(this.panels)) {
        const it = this.items[id];
        p.style.left = `${GAP + it.x * cw}px`;
        p.style.top = `${GAP + it.y * ROW}px`;
        p.style.width = `${it.w * cw - GAP}px`;
        p.style.height = `${height(it) * ROW - GAP}px`;
        p.classList.toggle("folded", !!it.folded);
        bottom = Math.max(bottom, it.y + height(it));
      }
      // Margen inferior para poder soltar paneles más abajo
      this.spacer.style.top = `${GAP + (bottom + 12) * ROW}px`;
    }

    get spacer() {
      if (!this._spacer) {
        this._spacer = document.createElement("div");
        this._spacer.className = "dash-spacer";
        this.el.appendChild(this._spacer);
      }
      return this._spacer;
    }

    toggleFold(id) {
      this.items[id] = { ...this.items[id], folded: !this.items[id].folded };
      this.items = resolve(this.items, id);
      this.paint();
      this.save();
    }

    bind(id, panel) {
      const head = panel.querySelector(".panel-head");
      head.addEventListener("pointerdown", (e) => {
        if (e.button !== 0 || e.target.closest("button")) return;
        this.start(e, id, "move", head);
      });
      for (const dir of ["e", "s", "se"]) {
        const h = document.createElement("div");
        h.className = `rz rz-${dir}`;
        h.title = "Arrastra para cambiar el tamaño";
        panel.appendChild(h);
        h.addEventListener("pointerdown", (e) => {
          if (e.button === 0) this.start(e, id, dir, h);
        });
      }
      const fold = panel.querySelector('[data-ui="fold"]');
      if (fold) fold.addEventListener("click", () => this.toggleFold(id));
    }

    start(e, id, mode, handle) {
      e.preventDefault();
      handle.setPointerCapture(e.pointerId);
      const origin = { ...this.items[id] };
      const snapshot = { ...this.items };
      const sx = e.clientX, sy = e.clientY, scroll0 = this.el.scrollTop;
      let last = e;
      this.panels[id].classList.add("moving");

      const update = () => {
        const dx = Math.round((last.clientX - sx) / this.colWidth());
        const dy = Math.round((last.clientY - sy + this.el.scrollTop - scroll0) / ROW);
        const it = apply(origin, mode, dx, dy);
        // Siempre desde la foto inicial: al alejarse, los demás vuelven a su sitio
        this.items = resolve({ ...snapshot, [id]: clamp(it, this.min(id)) }, id);
        this.paint();
      };
      const autoscroll = setInterval(() => {
        const r = this.el.getBoundingClientRect();
        const d = last.clientY > r.bottom - 30 ? 16 : last.clientY < r.top + 30 ? -16 : 0;
        if (d) { this.el.scrollTop += d; update(); }
      }, 40);
      const move = (ev) => { last = ev; update(); };
      const end = () => {
        clearInterval(autoscroll);
        handle.removeEventListener("pointermove", move);
        handle.removeEventListener("pointerup", end);
        handle.removeEventListener("pointercancel", end);
        handle.removeEventListener("lostpointercapture", end);
        this.panels[id].classList.remove("moving");
        this.save();
      };
      handle.addEventListener("pointermove", move);
      handle.addEventListener("pointerup", end);
      handle.addEventListener("pointercancel", end);
      handle.addEventListener("lostpointercapture", end);
    }
  }

  const api = { Dashboard, apply, resolve, clamp, overlaps, COLS, ROW, FOLDED_H };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.Layout = api;
})(typeof window !== "undefined" ? window : globalThis);
