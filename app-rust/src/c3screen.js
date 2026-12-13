// c3screen.js — La pantalla del C3 dentro de la app, píxel a píxel.
//
// Port de:
//   · MicroPython extmod/modframebuf.c   → Frame (RGB565 240×240)
//   · firmware_c3/display.py             → Display
//   · firmware_c3/ui.py (dibujo)         → Screen
//   · firmware_c3/ui.py (estados)        → Emulator (solo para el simulador)
//
// Con hardware, la app dibuja el ESTADO QUE REPORTA EL C3; no lo deduce.
// Si cambia display.py o ui.py hay que replicarlo aquí: tests/c3_golden.test.js
// compara cada píxel con lo que produce el firmware.
"use strict";

(function (root) {
  const FONT = typeof module !== "undefined" && module.exports ? require("./c3font.js") : root.C3Font;

  const W = 240, H = 240, CX = 120, CY = 120;
  const idiv = (a, b) => Math.floor(a / b);
  const mod = (a, b) => ((a % b) + b) % b;
  const trunc = Math.trunc;
  const radians = (d) => d * (Math.PI / 180);
  /** round() de Python: el empate va al par. */
  function pyRound(x) {
    const f = Math.floor(x), d = x - f;
    if (d > 0.5) return f + 1;
    if (d < 0.5) return f;
    return f % 2 === 0 ? f : f + 1;
  }

  // ── framebuf ───────────────────────────────────────────────────────────
  function color565(r, g, b) {
    const c = ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3);
    return ((c & 0xFF) << 8) | (c >> 8);          // bytes invertidos, como el driver
  }

  class Frame {
    constructor() { this.px = new Uint16Array(W * H); }
    fill(c) { this.px.fill(c); }
    fill_rect(x, y, w, h, c) {
      if (h < 1 || w < 1 || x + w <= 0 || y + h <= 0 || y >= H || x >= W) return;
      const xe = Math.min(W, x + w), ye = Math.min(H, y + h);
      x = Math.max(x, 0); y = Math.max(y, 0);
      for (let row = y; row < ye; row++) this.px.fill(c, row * W + x, row * W + xe);
    }
    set(x, y, c) { if (x >= 0 && x < W && y >= 0 && y < H) this.px[y * W + x] = c; }
    pixel(x, y, c) { this.set(x, y, c); }
    hline(x, y, w, c) { this.fill_rect(x, y, w, 1, c); }
    vline(x, y, h, c) { this.fill_rect(x, y, 1, h, c); }
    rect(x, y, w, h, c) {
      this.fill_rect(x, y, w, 1, c);
      this.fill_rect(x, y + h - 1, w, 1, c);
      this.fill_rect(x, y, 1, h, c);
      this.fill_rect(x + w - 1, y, 1, h, c);
    }
    line(x1, y1, x2, y2, col) {
      let dx = x2 - x1, sx = 1;
      if (dx <= 0) { dx = -dx; sx = -1; }
      let dy = y2 - y1, sy = 1;
      if (dy <= 0) { dy = -dy; sy = -1; }
      let steep = false;
      if (dy > dx) {
        [x1, y1] = [y1, x1]; [dx, dy] = [dy, dx]; [sx, sy] = [sy, sx];
        steep = true;
      }
      let e = 2 * dy - dx;
      for (let i = 0; i < dx; i++) {
        if (steep) this.set(y1, x1, col); else this.set(x1, y1, col);
        while (e >= 0) { y1 += sy; e -= 2 * dx; }
        x1 += sx; e += 2 * dy;
      }
      this.set(x2, y2, col);
    }
    ellipse(cx, cy, xr, yr, col, fill = false, quad = 0x0f) {
      const mask = (fill ? 0x10 : 0) | (quad & 0x0f);
      if (xr === 0 && yr === 0) { if (mask & 0x0f) this.set(cx, cy, col); return; }
      const points = (x, y) => {
        if (mask & 0x10) {
          if (mask & 1) this.fill_rect(cx, cy - y, x + 1, 1, col);
          if (mask & 2) this.fill_rect(cx - x, cy - y, x + 1, 1, col);
          if (mask & 4) this.fill_rect(cx - x, cy + y, x + 1, 1, col);
          if (mask & 8) this.fill_rect(cx, cy + y, x + 1, 1, col);
        } else {
          if (mask & 1) this.set(cx + x, cy - y, col);
          if (mask & 2) this.set(cx - x, cy - y, col);
          if (mask & 4) this.set(cx - x, cy + y, col);
          if (mask & 8) this.set(cx + x, cy + y, col);
        }
      };
      const a2 = 2 * xr * xr, b2 = 2 * yr * yr;
      let x = xr, y = 0, xc = yr * yr * (1 - 2 * xr), yc = xr * xr, err = 0;
      let stopx = b2 * xr, stopy = 0;
      while (stopx >= stopy) {
        points(x, y);
        y += 1; stopy += a2; err += yc; yc += a2;
        if (2 * err + xc > 0) { x -= 1; stopx -= b2; err += xc; xc += b2; }
      }
      x = 0; y = yr; xc = yr * yr; yc = xr * xr * (1 - 2 * yr); err = 0;
      stopx = 0; stopy = a2 * yr;
      while (stopx <= stopy) {
        points(x, y);
        x += 1; stopx += b2; err += xc; xc += b2;
        if (2 * err + yc > 0) { y -= 1; stopy -= a2; err += yc; yc += a2; }
      }
    }
    /** Relleno de polígono (coords planas [x0,y0,x1,y1…]). */
    poly(x, y, pts, col) {
      const n = pts.length >> 1;
      if (!n) return;
      let ymin = Infinity, ymax = -Infinity;
      for (let i = 0; i < n; i++) {
        ymin = Math.min(ymin, pts[i * 2 + 1]);
        ymax = Math.max(ymax, pts[i * 2 + 1]);
      }
      for (let row = ymin; row <= ymax; row++) {
        const nodes = [];
        let px1 = pts[0], py1 = pts[1], i = n * 2 - 1;
        do {
          const py2 = pts[i--], px2 = pts[i--];
          if (py1 !== py2 && ((py1 > row && py2 <= row) || (py1 <= row && py2 > row))) {
            // División entera de C (trunca hacia cero)
            nodes.push(trunc((32 * px1 + trunc(32 * (px2 - px1) * (row - py1) / (py2 - py1)) + 16) / 32));
          } else if (row === Math.max(py1, py2)) {
            if (py1 < py2) this.set(x + px2, y + py2, col);
            else if (py2 < py1) this.set(x + px1, y + py1, col);
            else this.line(x + px1, y + py1, x + px2, y + py2, col);
          }
          px1 = px2; py1 = py2;
        } while (i >= 0);
        nodes.sort((a, b) => a - b);
        for (let k = 0; k + 1 < nodes.length; k += 2) {
          this.fill_rect(x + nodes[k], y + row, nodes[k + 1] - nodes[k] + 1, 1, col);
        }
      }
    }
    text(s, x0, y0, col) {
      for (let k = 0; k < s.length; k++) {
        let ch = s.charCodeAt(k);
        if (ch < 32 || ch > 127) ch = 127;
        const base = (ch - 32) * 8;
        for (let j = 0; j < 8; j++, x0++) {
          if (x0 < 0 || x0 >= W) continue;
          let bits = FONT[base + j];
          for (let y = y0; bits; bits >>= 1, y++) {
            if (bits & 1) this.set(x0, y, col);
          }
        }
      }
    }
    /** Convierte el framebuffer a RGBA para un canvas. */
    toRGBA(out) {
      for (let i = 0; i < this.px.length; i++) {
        const v = this.px[i];
        const c = ((v & 0xFF) << 8) | (v >> 8);
        const r = c >> 11, g = (c >> 5) & 0x3F, b = c & 0x1F;
        const o = i * 4;
        out[o] = (r << 3) | (r >> 2);
        out[o + 1] = (g << 2) | (g >> 4);
        out[o + 2] = (b << 3) | (b >> 2);
        out[o + 3] = 255;
      }
      return out;
    }
  }

  // ── display.py ─────────────────────────────────────────────────────────
  const ANIM_STEPS = 8, ANIM_MS = 400, FLASH_MS = 100, BELT_MS = 250, DRUM_MS = 450;
  const ROW_Y = 94, SLOT_DX = 52;
  const STYLE_CLASSIC = 0, STYLE_BELT = 1, STYLE_DRUM = 2;

  const rgb = color565;
  const dim = (r, g, b, f) => rgb(trunc(r * f), trunc(g * f), trunc(b * f));
  const C = {
    BLACK: rgb(0, 0, 0), WHITE: rgb(255, 255, 255), GREY: rgb(90, 90, 90),
    GREEN: rgb(0, 220, 60), YELLOW: rgb(255, 200, 0), RED: rgb(255, 30, 30),
    DRED: rgb(90, 0, 0), DGREY: rgb(38, 38, 38), MGREY: rgb(95, 94, 90),
    LGREY: rgb(180, 178, 169), CHAR: rgb(68, 68, 65), TEAL: rgb(93, 202, 165),
    TEALD: rgb(15, 110, 86), AMBER: rgb(239, 159, 39), LBLUE: rgb(133, 183, 235),
    FLASH: rgb(250, 199, 117), SILVER: rgb(201, 201, 201), TRACER: rgb(226, 75, 74),
    HOLE: rgb(5, 5, 5), BODY: rgb(28, 28, 28), FLASHBG: rgb(60, 25, 0),
  };
  const BRASS_LV = [0.25, 0.5, 0.75, 1.0].map((f) => dim(214, 168, 60, f));
  const COPPER_LV = [0.25, 0.5, 0.75, 1.0].map((f) => dim(196, 106, 50, f));
  const BRASS = BRASS_LV[3], COPPER = COPPER_LV[3];
  const BRASS_DIM = dim(214, 168, 60, 0.35), BRASS_RIM = dim(214, 168, 60, 0.65);
  const HILITE = dim(255, 255, 255, 0.45);
  const levelColor = (f) => (f > 0.5 ? C.GREEN : f >= 0.2 ? C.YELLOW : C.RED);

  const RING = (() => {
    const segs = [], n = 50, step = (2 * Math.PI) / n;
    for (let i = 0; i < n; i++) {
      const a0 = -Math.PI / 2 + i * step + 0.025, a1 = a0 + step - 0.05;
      const pts = [];
      for (const [r, a] of [[117, a0], [117, a1], [106, a1], [106, a0]]) {
        pts.push(trunc(CX + r * Math.cos(a)), trunc(CY + r * Math.sin(a)));
      }
      segs.push(pts);
    }
    return segs;
  })();

  class Display {
    constructor() {
      this.tft = new Frame();
      this.fireT = -60000;
      this.casings = [];          // {t0, vx, vy}
      this.shots = 0;
      this.rpm = 0;
      this.blink = false;
      this.now = 0;
    }
    fireMs(now) {
      const dt = now - this.fireT;
      return dt >= 0 && dt < 65535 ? dt : 65535;
    }
    static casingPos(c, now) {
      const t = (now - c.t0) / 1000;
      return [58.0 + c.vx * t, 156.0 + c.vy * t + 250.0 * t * t];
    }
    pruneCasings(now) {
      this.casings = this.casings.filter((c) => Display.casingPos(c, now)[1] < 245);
    }
    addCasing(t0, shot) {
      this.pruneCasings(t0);
      if (this.casings.length < 6) {
        this.casings.push({ t0, vx: 20.0 + ((shot * 7) % 40), vy: -55.0 - ((shot * 5) % 30) });
      }
    }
    fireAnimation(now) {
      const dt = now - this.fireT;
      this.rpm = dt > 0 && dt < 1000 ? idiv(60000, dt) : 0;
      this.fireT = now;
      this.shots += 1;
      this.addCasing(now, this.shots);
    }
    busy(style, now) {
      const since = this.fireMs(now);
      if (style === STYLE_BELT) {
        this.pruneCasings(now);
        return since < BELT_MS || this.casings.length > 0;
      }
      return since < (style === STYLE_DRUM ? DRUM_MS : ANIM_MS);
    }

    text(s, y, color, scale = 2, x = null) {
      const cx = x === null ? CX : x;
      const w = s.length * 8;
      if (scale === 1) { this.tft.text(s, cx - idiv(w, 2), y, color); return; }
      const x0 = cx - idiv(w * scale, 2);
      for (let k = 0; k < s.length; k++) {
        let ch = s.charCodeAt(k);
        if (ch < 32 || ch > 127) ch = 127;
        for (let j = 0; j < 8; j++) {
          const bits = FONT[(ch - 32) * 8 + j];
          for (let yy = 0; yy < 8; yy++) {
            if (bits & (1 << yy)) {
              this.tft.fill_rect(x0 + (k * 8 + j) * scale, y + yy * scale, scale, scale, color);
            }
          }
        }
      }
    }

    arc(frac, color, rMid = 111, thick = 7) {
      if (frac <= 0) return;
      const half = 180.0 * Math.min(1.0, frac);
      const step = thick > 4 ? 2 : 1.5;
      for (let a = -half; a <= half; a += step) {
        const rad = radians(a + 90.0);
        this.tft.ellipse(trunc(CX + rMid * Math.cos(rad)), trunc(CY + rMid * Math.sin(rad)),
          thick, thick, color, true);
      }
    }

    cartridge(x, y, tip, kase, horizontal = false) {
      const t = this.tft;
      if (!horizontal) {
        t.fill_rect(x - 12, y + 26, 24, 5, kase);
        t.fill_rect(x - 10, y - 2, 20, 28, kase);
        t.fill_rect(x - 9, y - 5, 18, 3, kase);
        t.fill_rect(x - 8, y - 8, 16, 3, kase);
        t.fill_rect(x - 6, y - 14, 12, 6, kase);
        t.fill_rect(x - 6, y - 20, 12, 6, tip);
        t.fill_rect(x - 5, y - 26, 10, 6, tip);
        t.fill_rect(x - 4, y - 30, 8, 4, tip);
        t.fill_rect(x - 3, y - 34, 6, 4, tip);
        t.fill_rect(x - 1, y - 38, 2, 4, tip);
        t.vline(x - 7, y, 22, HILITE);
      } else {
        t.fill_rect(x - 31, y - 12, 5, 24, kase);
        t.fill_rect(x - 26, y - 10, 28, 20, kase);
        t.fill_rect(x + 2, y - 8, 6, 16, kase);
        t.fill_rect(x + 8, y - 6, 12, 12, tip);
        t.fill_rect(x + 20, y - 4, 6, 8, tip);
        t.fill_rect(x + 26, y - 2, 5, 4, tip);
      }
    }

    cartridgeRow(alive) {
      const tip = alive ? COPPER : C.GREY, kase = alive ? BRASS : C.GREY;
      const x0 = CX - SLOT_DX;
      this.cartridge(CX, ROW_Y, tip, kase);
      this.cartridge(CX + SLOT_DX, ROW_Y, tip, kase);
      const since = this.fireMs(this.now);
      if (since >= ANIM_MS) { this.cartridge(x0, ROW_Y, tip, kase); return; }
      const k = idiv(since * ANIM_STEPS, ANIM_MS);
      const t = (k + 1) / ANIM_STEPS;
      const jx = trunc(x0 - 50 * t);
      const jy = trunc(ROW_Y - 80 * t * (2.0 - t));
      if (t < 0.85) this.cartridge(jx, jy, tip, kase, idiv(k, 2) % 2 === 1);
      const lv = Math.min(3, trunc(t * 4));
      if (alive) this.cartridge(x0, ROW_Y, COPPER_LV[lv], BRASS_LV[lv]);
      else this.cartridge(x0, ROW_Y, C.GREY, C.GREY);
    }

    arrowArc(cx, cy, r, start, span, color) {
      const t = this.tft;
      for (let a = 0; a <= span; a += 6) {
        const rad = radians(start + a);
        t.ellipse(trunc(cx + r * Math.cos(rad)), trunc(cy + r * Math.sin(rad)), 3, 3, color, true);
      }
      const end = radians(start + span);
      const tipX = cx + r * Math.cos(end), tipY = cy + r * Math.sin(end);
      const tang = radians(start + span + 90);
      for (const da of [-0.45, 0.45]) {
        const bx = tipX - 12 * Math.cos(tang + da), by = tipY - 12 * Math.sin(tang + da);
        t.line(trunc(tipX), trunc(tipY), trunc(bx), trunc(by), color);
      }
    }

    styleClassic(cur, mx, reloading, reloadMs) {
      const frac = cur / mx;
      const arcColor = cur <= 0 ? (this.blink ? C.RED : C.BLACK) : levelColor(frac);
      this.arc(cur > 0 ? frac : 1.0, arcColor);
      if (reloading) {
        const angle = idiv(reloadMs * 2, 3) % 360;
        for (let k = 0; k < 2; k++) this.arrowArc(CX, ROW_Y - 2, 30, angle + k * 180, 130, C.WHITE);
      } else {
        this.cartridgeRow(cur > 0);
      }
      this.text(`${cur} / ${mx}`, 136, cur > 0 ? C.WHITE : C.RED, 3);
    }

    scart(x, y, tracer) {
      const t = this.tft, tip = tracer ? C.TRACER : COPPER;
      t.fill_rect(x - 1, y, 2, 3, tip);
      t.fill_rect(x - 2, y + 3, 4, 3, tip);
      t.fill_rect(x - 3, y + 6, 6, 4, tip);
      t.fill_rect(x - 3, y + 10, 6, 3, BRASS);
      t.fill_rect(x - 5, y + 13, 10, 2, BRASS);
      t.fill_rect(x - 5, y + 15, 10, 20, BRASS);
      t.fill_rect(x - 6, y + 35, 12, 3, BRASS);
      t.vline(x - 4, y + 16, 17, HILITE);
    }

    casingsStep(now) {
      this.pruneCasings(now);
      for (const c of this.casings) {
        const [fx, fy] = Display.casingPos(c, now);
        const x = trunc(fx), y = trunc(fy);
        if (idiv(now - c.t0, 80) % 2) this.tft.fill_rect(x - 9, y - 3, 18, 6, BRASS);
        else this.tft.fill_rect(x - 3, y - 9, 6, 18, BRASS);
      }
    }

    styleBelt(cur, mx, reloading, reloadP, now) {
      const t = this.tft, n = 50;
      const shown = reloading ? trunc(n * reloadP) : mx !== n ? pyRound(cur * n / mx) : cur;
      const col = levelColor(cur / mx);
      const since = now - this.fireT;
      for (let i = 0; i < n; i++) {
        const spent = i < n - shown;
        let c;
        if (!reloading && cur <= 0) c = this.blink ? C.DRED : C.DGREY;
        else if (!spent) c = reloading ? C.TEAL : col;
        else if (i === n - shown - 1 && since < 250) c = C.WHITE;
        else c = C.DGREY;
        t.poly(0, 0, RING[i], c);
      }

      const val = reloading ? shown : cur;
      this.text(String(val), 46, cur > 0 || reloading ? C.WHITE : C.RED, 5);
      this.text(reloading ? "RECARGANDO" : `/ ${mx}  .50 BMG`, 92, reloading ? C.TEAL : C.GREY, 1);

      const P = 15, X0 = 88;
      const pa = Math.min(1.0, Math.max(0.0, since / 120));
      const extra = pa < 1 ? 1 : 0;
      const cnt = cur + extra;
      let sx = X0 - trunc(P * pa);
      if (reloading) sx = X0 + trunc(150 * (1 - reloadP));
      const first = mx - cur - extra;
      for (let i = 0; i < cnt; i++) {
        const x = sx + i * P;
        if (x > 240) break;
        t.rect(x - 7, 129, P, 4, C.MGREY);
        t.rect(x - 7, 139, P, 4, C.MGREY);
        this.scart(x, 112, mod(first + i, 5) === 4);
      }
      const rk = since < 60 ? 2 : 0;
      t.fill_rect(6 + rk, 129, 30, 8, C.CHAR);
      t.fill_rect(34 + rk, 112, 44, 44, C.MGREY);
      t.fill_rect(34 + rk, 112, 44, 6, C.CHAR);
      t.fill_rect(50 + rk, 152, 14, 4, C.CHAR);
      if (since < 70) {
        t.ellipse(8, 133, 12, 6, C.FLASH, true);
        t.ellipse(6, 133, 4, 4, C.WHITE, true);
      }
      this.casingsStep(now);
      if (cur <= 0 && !reloading && this.blink) this.text("RECARGA S1", 134, C.RED, 1, 150);
    }

    styleDrum(cur, mx, reloading, reloadP, now) {
      const t = this.tft;
      const frac = cur / mx;
      const col = levelColor(frac);
      this.arc(cur > 0 ? frac : 1.0, cur > 0 ? col : this.blink ? C.RED : C.BLACK, 113, 3);
      const cy = 96, R = 54, N = 12;
      const st = (2 * Math.PI) / N;
      const since = now - this.fireT;
      const p = Math.min(1.0, Math.max(0.0, since / 150));
      const e = 1 - Math.pow(1 - p, 3);
      const spin = reloading ? (1 - Math.pow(1 - reloadP, 3)) * 2 * Math.PI : 0;
      t.ellipse(CX, cy, R + 17, R + 17, C.BODY, true);
      t.ellipse(CX, cy, R + 17, R + 17, C.CHAR, false);
      const fired = mx - cur;
      for (let j = -6; j < 7; j++) {
        const k = fired + j;
        const a = -Math.PI / 2 + (j + (1 - e)) * st + spin;
        const x = trunc(CX + R * Math.cos(a)), y = trunc(cy + R * Math.sin(a));
        t.ellipse(x, y, 12, 12, C.HOLE, true);
        if (k < 0 || (k >= mx && !reloading)) continue;
        if (k < fired && !reloading) {
          t.ellipse(x, y, 10, 10, BRASS_DIM, false);
          t.ellipse(x, y, 3, 3, C.CHAR, true);
          continue;
        }
        t.ellipse(x, y, 11, 11, BRASS, true);
        t.ellipse(x, y, 8, 8, BRASS_RIM, false);
        t.ellipse(x, y, 4, 4, C.SILVER, true);
        t.ellipse(x, y, 1, 1, C.GREY, true);
        if (mod(k, 5) === 4) {
          t.ellipse(x, y, 11, 11, C.TRACER, false);
          t.ellipse(x, y, 10, 10, C.TRACER, false);
        }
      }
      const tc = cur > 0 ? col : C.MGREY;
      for (let i = 0; i < 8; i++) t.hline(CX - 6 + idiv(i * 6, 8), cy - R - 24 + i, 12 - idiv(i * 12, 8), tc);
      if (since < 90) {
        t.ellipse(CX, cy - R, 15, 15, C.FLASH, false);
        t.ellipse(CX, cy - R, 16, 16, C.FLASH, false);
      }
      t.ellipse(CX, cy, 34, 34, rgb(17, 17, 17), true);
      t.ellipse(CX, cy, 34, 34, C.MGREY, false);
      this.text(String(cur), cy - 18, cur > 0 ? C.WHITE : this.blink ? C.RED : C.DRED, 3);
      const burst = since < 450 && this.rpm > 60;
      const sub = reloading ? "CARGANDO" : burst ? `${this.rpm} rpm` : `/ ${mx}`;
      this.text(sub, cy + 12, reloading ? C.TEAL : burst ? C.FLASH : C.GREY, 1);
      if (cur <= 0 && !reloading && this.blink) this.text("RECARGA S1", 156, C.RED, 1);
    }

    ammo(style, cur, mx, reloading, reloadMs, status, statusCol, now, blink) {
      this.now = now;
      this.blink = blink;
      mx = Math.max(1, mx);
      const reloadP = reloading ? Math.min(1.0, reloadMs / 1000) : 1.0;
      this.tft.fill(style === STYLE_CLASSIC && this.fireMs(now) < FLASH_MS ? C.FLASHBG : C.BLACK);
      if (style === STYLE_BELT) this.styleBelt(cur, mx, reloading, reloadP, now);
      else if (style === STYLE_DRUM) this.styleDrum(cur, mx, reloading, reloadP, now);
      else this.styleClassic(cur, mx, reloading, reloadMs);
      this.text(status, 180, statusCol, 1);
    }

    splash() {
      this.tft.fill(C.BLACK);
      this.arc(1.0, C.GREY);
      this.text("M2-DAQ", 100, C.WHITE, 3);
      this.text("esperando datos", 140, C.GREY, 1);
    }
  }

  // ── ui.py ──────────────────────────────────────────────────────────────
  const SCR = { AMMO: 0, WIZ: 1, RES: 2, TEST: 3 };
  const BLINK_MS = 350, RESULT_HOLD_MS = 4000, CAL_STALE_MS = 1000;
  const ST = { IDLE: 0, CAPTURE: 1, OK: 2, ERR: 3 };
  const F = { STABLE: 0x01, TAN: 0x02, CALIBRATED: 0x04, ACTIVE: 0x08, MONITOR: 0x10, CIL: 0x20 };
  const ERR_UNSTABLE = 5;
  const ERR_TEXT = ["OK", "RECORRIDO CORTO", "ESQUINAS MAL", "SINGULAR", "SIN CALIBRAR", "ARMA EN MOVIMIENTO"];
  const MODEL_NAMES = ["LIN", "TAN", "CIL"];
  const EDGE = 0.96;
  const TARGETS = {
    5: [[0, 0], [-1, -1], [1, -1], [1, 1], [-1, 1]],
    3: [[0, 0], [-1, -1], [1, 1]],
    1: [[0, 0]],
  };
  const TARGET_NAMES = {
    5: ["CENTRO", "SUP-IZQ", "SUP-DER", "INF-DER", "INF-IZQ"],
    3: ["CENTRO", "SUP-IZQ", "INF-DER"],
    1: ["CENTRO"],
  };

  const plus = (s, v) => (v < 0 || Object.is(v, -0) ? s : `+${s}`);
  const signed = (v) => plus(String(v), v);
  const signed2 = (v) => plus(v.toFixed(2), v);

  const modelFromCalFlags = (f) => (f & 0x10 ? 2 : f & 0x08 ? 1 : 0);

  /**
   * Dibuja el estado visible del C3. `apply(state, now)` recibe lo que reporta
   * el C3 (o el emulador) y `render(now)` compone el fotograma.
   * state: {scr, style, have_data, link_ok, reloading, cal_flags, cur, mx,
   *         fire_ms, reload_ms, rpm, shots, cal}
   */
  class Screen {
    constructor() {
      this.d = new Display();
      this.s = null;
      this.reloadT = 0;
      this.seenShots = null;
    }
    get frame() { return this.d.tft; }
    reset() { this.d = new Display(); this.s = null; this.seenShots = null; }

    apply(state, now) {
      const d = this.d;
      const fireT = now - state.fire_ms;
      if (this.seenShots !== state.shots) {
        // Vainas de los disparos nuevos (al conectar, solo si el último es reciente)
        let fresh = this.seenShots === null
          ? (state.fire_ms < 1000 ? 1 : 0)
          : mod(state.shots - this.seenShots, 65536);
        fresh = Math.min(fresh, 6);
        for (let i = fresh - 1; i >= 0; i--) d.addCasing(fireT, state.shots - i);
        this.seenShots = state.shots;
      }
      d.fireT = fireT;
      d.shots = state.shots;
      d.rpm = state.rpm;
      this.reloadT = now - state.reload_ms;
      this.s = state;
    }

    render(now) {
      const d = this.d, s = this.s;
      if (!s) { d.tft.fill(C.BLACK); return d.tft; }
      if (!s.have_data && s.scr === SCR.AMMO) { d.splash(); return d.tft; }
      if (s.scr === SCR.AMMO) {
        let txt = "SIN ENLACE", col = C.RED;
        if (s.link_ok) {
          if (s.cal_flags & 0x04) { txt = `ENLACE  CAL ${MODEL_NAMES[modelFromCalFlags(s.cal_flags)]}`; col = C.TEAL; }
          else { txt = "ENLACE  SIN CAL"; col = C.AMBER; }
        }
        const reloadMs = s.reloading ? Math.min(1000, Math.max(0, now - this.reloadT)) : 0;
        d.ammo(s.style, s.cur, s.mx, s.reloading, reloadMs, txt, col, now, idiv(now, BLINK_MS) % 2 === 0);
        return d.tft;
      }
      d.tft.fill(C.BLACK);
      if (s.scr === SCR.WIZ) this.wizard(now);
      else if (s.scr === SCR.RES) this.result();
      else this.test();
      return d.tft;
    }

    mini(n, step, blink, point = null) {
      const t = this.d.tft;
      const x0 = 70, y0 = 44, w = 100, h = 56;
      t.rect(x0, y0, w, h, C.MGREY);
      (TARGETS[n] || []).forEach(([tu, tw], i) => {
        const px = trunc(x0 + (tu * EDGE + 1) / 2 * w);
        const py = trunc(y0 + (tw * EDGE + 1) / 2 * h);
        if (i < step) t.ellipse(px, py, 3, 3, C.TEALD, true);
        else if (i === step && point === null) { if (blink) t.ellipse(px, py, 5, 5, C.AMBER, true); }
        else t.ellipse(px, py, 3, 3, C.MGREY, false);
      });
      if (point !== null) {
        const u = Math.max(-1.1, Math.min(1.1, point[0]));
        const v = Math.max(-1.1, Math.min(1.1, point[1]));
        t.ellipse(trunc(x0 + (u + 1) / 2 * w), trunc(y0 + (v + 1) / 2 * h), 3, 3, C.LBLUE, true);
      }
    }

    wizard(now) {
      const d = this.d, c = this.s.cal;
      const blink = idiv(now, BLINK_MS) % 2 === 0;
      if (!c || c.state !== ST.CAPTURE) { d.text("ESPERANDO S3...", 110, C.LGREY, 1); return; }
      const names = TARGET_NAMES[c.n] || ["", "", "", "", ""];
      d.text(`PASO ${c.step + 1}/${c.n}  ${names[Math.min(c.step, c.n - 1)]}`, 26, C.LGREY, 1);
      this.mini(c.n, c.step, blink);
      d.text(`H ${signed(c.enc_h)}  V ${signed(c.enc_v)}`, 110, C.WHITE, 1);
      const stable = c.flags & F.STABLE;
      d.text(stable ? "ESTABLE" : "MOVIENDO...", 128, stable ? C.TEAL : C.AMBER, 1);
      if (c.error === ERR_UNSTABLE) d.text("ARMA EN MOVIMIENTO", 146, C.AMBER, 1);
      d.text("CONTROL EN LA APP", 190, C.LGREY, 1);
    }

    result() {
      const d = this.d;
      const c = this.s.cal || { state: ST.ERR, error: 0, residual: 0, flags: 0, n: 0 };
      const ok = c.state === ST.OK;
      d.arc(1.0, ok ? C.TEALD : C.TRACER, 113, 3);
      if (ok) {
        d.text("OK", 44, C.TEAL, 5);
        d.text(c.n === 1 ? "RE-CENTRADO" : `CALIBRADO ${c.n} PTS`, 98, C.WHITE, 1);
        const m = c.flags & F.CIL ? 2 : c.flags & F.TAN ? 1 : 0;
        d.text(`MODELO ${MODEL_NAMES[m]}`, 118, C.LGREY, 1);
        if (c.n === 5) d.text(`RESIDUO ${c.residual.toFixed(1)} %`, 134, C.LGREY, 1);
      } else {
        d.text("X", 44, C.TRACER, 5);
        d.text(c.error < ERR_TEXT.length ? ERR_TEXT[c.error] : "ERROR", 104, C.WHITE, 1);
        d.text("REPITE DESDE LA APP", 150, C.LGREY, 1);
      }
    }

    test() {
      const d = this.d;
      const c = this.s.cal || { flags: 0, u: 0, w: 0 };
      d.text(`PROBAR  ${MODEL_NAMES[modelFromCalFlags(this.s.cal_flags)]}`, 26, C.LGREY, 1);
      if (!(c.flags & F.CALIBRATED)) {
        this.mini(0, 0, false);
        d.text("SIN CALIBRACION", 112, C.AMBER, 1);
      } else {
        this.mini(0, 0, false, [c.u, c.w]);
        d.text(`U ${signed2(c.u)}  W ${signed2(c.w)}`, 112, C.WHITE, 1);
        d.text("COMPARA MIRA Y CURSOR", 130, C.LGREY, 1);
      }
    }
  }

  /**
   * C3 virtual para el SIMULADOR: la misma máquina de estados de ui.py,
   * alimentada con lo que el S3 le enviaría por ESP-NOW.
   */
  class Emulator {
    constructor() {
      this.scr = SCR.AMMO;
      this.style = 0;
      this.cur = 50; this.mx = 50;
      this.reloading = false; this.reloadT = 0;
      this.linkOk = false; this.haveData = false;
      this.calFlags = 0; this.cal = null; this.calT = 0; this.resT = 0;
      this.fireT = -60000; this.rpm = 0; this.shots = 0;
    }
    onAmmo(mx, cur, flags, now) {
      if (this.haveData && cur < this.cur) {
        const dt = now - this.fireT;
        this.rpm = dt > 0 && dt < 1000 ? idiv(60000, dt) : 0;
        this.fireT = now;
        this.shots = (this.shots + 1) & 0xFFFF;
      }
      const rl = !!(flags & 0x01);
      if (rl && !this.reloading) this.reloadT = now;
      this.reloading = rl;
      this.cur = cur; this.mx = mx;
      this.calFlags = flags & 0x1E;
      const st = (flags >> 5) & 0x03;
      this.style = st < 3 ? st : 0;
      this.haveData = true;
      if (flags & 0x02 && this.scr === SCR.AMMO) { this.scr = SCR.WIZ; this.calT = now; }
    }
    onCal(st, now) {
      const monitor = !!(st.flags & F.MONITOR);
      this.calT = now;
      // Como ui.py: los paquetes IDLE no pisan el resultado en pantalla
      if (this.scr === SCR.RES && !monitor
          && st.state !== ST.CAPTURE && st.state !== ST.OK && st.state !== ST.ERR) return;
      this.cal = st;
      if (st.state === ST.CAPTURE) this.scr = SCR.WIZ;
      else if (monitor) this.scr = SCR.TEST;
      else if (st.state === ST.OK || st.state === ST.ERR) {
        if (this.scr === SCR.WIZ) { this.scr = SCR.RES; this.resT = now; }
        else if (this.scr === SCR.TEST) this.scr = SCR.AMMO;
      } else if (this.scr === SCR.WIZ || this.scr === SCR.TEST) this.scr = SCR.AMMO;
    }
    setLink(ok) { this.linkOk = ok; }
    step(now) {
      if (this.scr === SCR.RES && now - this.resT > RESULT_HOLD_MS) this.scr = SCR.AMMO;
      if (this.scr === SCR.WIZ || this.scr === SCR.TEST) {
        const stale = now - this.calT > CAL_STALE_MS;
        const still = this.scr === SCR.WIZ && this.calFlags & 0x02;
        if (!this.linkOk || (stale && !still)) this.scr = SCR.AMMO;
      }
    }
    state(now) {
      const fire = now - this.fireT;
      return {
        scr: this.scr, style: this.style, have_data: this.haveData, link_ok: this.linkOk,
        reloading: this.reloading, cal_flags: this.calFlags, cur: this.cur, mx: this.mx,
        fire_ms: fire >= 0 && fire < 65535 ? fire : 65535,
        reload_ms: this.reloading ? Math.min(1000, Math.max(0, now - this.reloadT)) : 0,
        rpm: this.rpm, shots: this.shots, cal: this.cal,
      };
    }
  }

  const api = { Frame, Display, Screen, Emulator, SCR, ST, F, ERR_TEXT, MODEL_NAMES, TARGETS, TARGET_NAMES, EDGE };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.C3 = api;
})(typeof window !== "undefined" ? window : globalThis);
