"""Ejecuta el display.py/ui.py REALES del C3 en el PC (framebuf, reloj y panel
simulados) y guarda, para cada paso, el estado que el C3 reportaría por
ESP-NOW y la huella SHA-1 de lo que queda en el panel.

app-rust/tests/c3screen.test.js comprueba que la réplica de la app produce los
mismos píxeles. Regenerar tras tocar display.py, ui.py o linkproto.py:

    python tests/golden/gen_c3_golden.py
"""
import hashlib
import json
import math
import pathlib
import re
import sys
import types
from array import array

ROOT = pathlib.Path(__file__).resolve().parents[2]
OUT = ROOT / "tests" / "golden" / "c3_screen.json"
W = H = 240

# ── Fuente: la misma tabla que usa la app (extraída de MicroPython) ─────
_js = (ROOT / "app-rust" / "src" / "c3font.js").read_text(encoding="utf-8")
FONT = bytes.fromhex("".join(re.findall(r'"([0-9a-f]{16})"', _js)))
assert len(FONT) == 768


class FrameBuffer:
    """Subconjunto de framebuf.FrameBuffer (RGB565), según modframebuf.c."""

    def __init__(self, buf, width, height, fmt):
        self.width, self.height = width, height
        self.px = array("H", bytes(width * height * 2))
        self._buf = buf

    def _set(self, x, y, c):
        if 0 <= x < self.width and 0 <= y < self.height:
            self.px[y * self.width + x] = c

    def fill_rect(self, x, y, w, h, c):
        if h < 1 or w < 1 or x + w <= 0 or y + h <= 0 or y >= self.height or x >= self.width:
            return
        xe, ye = min(self.width, x + w), min(self.height, y + h)
        x, y = max(x, 0), max(y, 0)
        row = array("H", [c]) * (xe - x)
        for yy in range(y, ye):
            self.px[yy * self.width + x:yy * self.width + xe] = row

    def fill(self, c):
        self.fill_rect(0, 0, self.width, self.height, c)

    def pixel(self, x, y, c):
        self._set(x, y, c)

    def hline(self, x, y, w, c):
        self.fill_rect(x, y, w, 1, c)

    def vline(self, x, y, h, c):
        self.fill_rect(x, y, 1, h, c)

    def rect(self, x, y, w, h, c, fill=False):
        if fill:
            return self.fill_rect(x, y, w, h, c)
        self.fill_rect(x, y, w, 1, c)
        self.fill_rect(x, y + h - 1, w, 1, c)
        self.fill_rect(x, y, 1, h, c)
        self.fill_rect(x + w - 1, y, 1, h, c)

    def line(self, x1, y1, x2, y2, col):
        dx, sx = x2 - x1, 1
        if dx <= 0:
            dx, sx = -dx, -1
        dy, sy = y2 - y1, 1
        if dy <= 0:
            dy, sy = -dy, -1
        steep = dy > dx
        if steep:
            x1, y1, dx, dy, sx, sy = y1, x1, dy, dx, sy, sx
        e = 2 * dy - dx
        for _ in range(dx):
            if steep:
                self._set(y1, x1, col)
            else:
                self._set(x1, y1, col)
            while e >= 0:
                y1 += sy
                e -= 2 * dx
            x1 += sx
            e += 2 * dy
        self._set(x2, y2, col)

    def ellipse(self, cx, cy, xr, yr, col, f=False, m=0x0F):
        mask = (0x10 if f else 0) | (m & 0x0F)
        if xr == 0 and yr == 0:
            if mask & 0x0F:
                self._set(cx, cy, col)
            return

        def points(x, y):
            quads = ((1, cx, cy - y, x), (2, cx - x, cy - y, -x),
                     (4, cx - x, cy + y, -x), (8, cx, cy + y, x))
            for bit, left, yy, dxp in quads:
                if not mask & bit:
                    continue
                if mask & 0x10:
                    self.fill_rect(left, yy, x + 1, 1, col)
                else:
                    self._set(cx + dxp, yy, col)

        a2, b2 = 2 * xr * xr, 2 * yr * yr
        x, y = xr, 0
        xc, yc, err = yr * yr * (1 - 2 * xr), xr * xr, 0
        stopx, stopy = b2 * xr, 0
        while stopx >= stopy:
            points(x, y)
            y += 1
            stopy += a2
            err += yc
            yc += a2
            if 2 * err + xc > 0:
                x -= 1
                stopx -= b2
                err += xc
                xc += b2
        x, y = 0, yr
        xc, yc, err = yr * yr, xr * xr * (1 - 2 * yr), 0
        stopx, stopy = 0, a2 * yr
        while stopx <= stopy:
            points(x, y)
            x += 1
            stopx += b2
            err += xc
            xc += b2
            if 2 * err + yc > 0:
                y -= 1
                stopy -= a2
                err += yc
                yc += a2

    def poly(self, x, y, pts, col, fill=False):
        n = len(pts) // 2
        cdiv = lambda a, b: int(a / b)          # división entera de C
        ys = pts[1::2]
        for row in range(min(ys), max(ys) + 1):
            nodes = []
            px1, py1, i = pts[0], pts[1], n * 2 - 1
            while True:
                py2, px2 = pts[i], pts[i - 1]
                i -= 2
                if py1 != py2 and ((py1 > row >= py2) or (py1 <= row < py2)):
                    nodes.append(cdiv(32 * px1 + cdiv(32 * (px2 - px1) * (row - py1), py2 - py1) + 16, 32))
                elif row == max(py1, py2):
                    if py1 < py2:
                        self._set(x + px2, y + py2, col)
                    elif py2 < py1:
                        self._set(x + px1, y + py1, col)
                    else:
                        self.line(x + px1, y + py1, x + px2, y + py2, col)
                px1, py1 = px2, py2
                if i < 0:
                    break
            nodes.sort()
            for k in range(0, len(nodes) - 1, 2):
                self.fill_rect(x + nodes[k], y + row, nodes[k + 1] - nodes[k] + 1, 1, col)

    def text(self, s, x0, y0, col=1):
        for ch in s:
            c = ord(ch)
            if c < 32 or c > 127:
                c = 127
            for j in range(8):
                if 0 <= x0 < self.width:
                    bits, y = FONT[(c - 32) * 8 + j], y0
                    while bits:
                        if bits & 1:
                            self._set(x0, y, col)
                        bits >>= 1
                        y += 1
                x0 += 1

    # Para el texto escalado: display.py pinta en un FrameBuffer temporal
    # sobre un bytearray y luego lee ese bytearray.
    def sync_buffer(self):
        self._buf[:] = self.px.tobytes()


class _TempBuffer(FrameBuffer):
    def text(self, s, x0, y0, col=1):
        super().text(s, x0, y0, col)
        self.sync_buffer()


# ── Reloj y módulos de MicroPython simulados ─────────────────────────────
class Clock:
    now = 100_000


fake_time = types.ModuleType("time")
fake_time.ticks_ms = lambda: Clock.now
fake_time.ticks_add = lambda a, b: a + b
fake_time.ticks_diff = lambda a, b: a - b
fake_time.sleep_ms = lambda ms: None


def _color565(r, g, b):
    c = ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)
    return ((c & 0xFF) << 8) | (c >> 8)


class Panel(FrameBuffer):
    def __init__(self, *a, **k):
        super().__init__(None, W, H, 1)
        self.shown = self.px.tobytes()

    def backlight(self, on):
        pass

    def show(self):
        self.shown = self.px.tobytes()


gc9a01 = types.ModuleType("gc9a01")
gc9a01.GC9A01 = Panel
gc9a01.color565 = _color565
framebuf = types.ModuleType("framebuf")
framebuf.FrameBuffer = _TempBuffer
framebuf.RGB565 = 1
micropython = types.ModuleType("micropython")
micropython.const = lambda v: v


def load_c3():
    saved = {n: sys.modules.get(n) for n in ("time", "gc9a01", "framebuf", "micropython")}
    sys.modules.update(time=fake_time, gc9a01=gc9a01, framebuf=framebuf, micropython=micropython)
    sys.path.insert(0, str(ROOT / "firmware_c3"))
    try:
        for n in ("config", "calproto", "display", "linkproto", "ui"):
            sys.modules.pop(n, None)
        import calproto
        import config
        import display
        import linkproto
        import ui
    finally:
        sys.path.pop(0)
    sys.modules["framebuf"] = framebuf          # display.text() la importa en uso
    config.STYLE_FILE = str(ROOT / "tests" / "golden" / "_no_existe" / "x")
    return saved, types.SimpleNamespace(ui=ui, display=display, config=config,
                                        cp=calproto, lp=linkproto)


def cal_packet(m, state=1, n=5, step=0, flags=0, enc_h=0, enc_v=0, u=0.0, w=0.0,
               error=0, residual=0.0):
    import struct
    body = struct.pack(">BBBBhhhhBB", 0xCA, state, (n << 4) | step, flags, enc_h, enc_v,
                       int(round(u * 10000)), int(round(w * 10000)), error,
                       int(round(residual * 10)))
    return body + bytes((m.cp.crc8(body),))


def flags(style=0, reload=0, active=0, calib=0, tan=0, cil=0):
    return reload | (active << 1) | (calib << 2) | (tan << 3) | (cil << 4) | (style << 5)


def scenario(m, name, events, style=0):
    """events: lista de (dt_ms, kind, args). Tras cada evento se ejecuta un
    ciclo del loop del C3 (step → render)."""
    Clock.now = 100_000
    disp = m.display.Display()
    ui = m.ui.UI(disp)
    ui.style = style
    steps = []
    for dt, kind, args in events:
        Clock.now += dt
        now = Clock.now
        if kind == "ammo":
            mx, cur, fl = args
            ui.on_ammo(mx, cur, fl, now)
            ui.set_link(True)
        elif kind == "cal":
            raw = cal_packet(m, **args)
            ui.on_cal(m.cp.unpack_state(raw), raw, now)
            ui.set_link(True)
        elif kind == "lost":
            ui.set_link(False)
        ui.step(now)
        steps.append({
            "dt": dt, "now": now, "kind": kind,
            "args": list(args) if kind == "ammo" else args,
            "cal_raw": cal_packet(m, **args).hex() if kind == "cal" else None,
            "status": ui.status_packet(len(steps), now).hex(),
            "scr": ui.scr,
            "sha1": hashlib.sha1(disp.tft.shown).hexdigest(),
        })
    return {"name": name, "steps": steps}


def build(m):
    out = []
    out.append(scenario(m, "splash", [(0, "tick", None), (50, "tick", None)]))
    for style, label in ((0, "clasico"), (1, "cinta"), (2, "tambor")):
        fl = flags(style=style, calib=1, tan=1)
        ev = [(0, "ammo", (50, 50, fl)), (200, "tick", None)]
        cur = 50
        for dt_shot in (500, 200, 200):                 # ráfaga → rpm y vainas
            cur -= 1
            ev.append((dt_shot, "ammo", (50, cur, fl)))
            ev += [(t, "tick", None) for t in (30, 30, 40, 60)]
        ev += [(120, "tick", None), (400, "tick", None), (900, "tick", None)]
        ev += [(100, "ammo", (50, 12, fl)), (600, "tick", None)]      # amarillo
        ev += [(100, "ammo", (50, 5, fl)), (600, "tick", None)]       # rojo
        ev += [(100, "ammo", (50, 0, fl)), (600, "tick", None),
               (350, "tick", None), (350, "tick", None)]              # parpadeo
        ev += [(100, "ammo", (50, 50, fl | 1)), (120, "tick", None),
               (300, "tick", None), (400, "tick", None),
               (300, "ammo", (50, 50, fl))]                           # recarga
        ev += [(100, "ammo", (30, 22, flags(style=style))), (600, "tick", None),
               (100, "lost", None)]                                   # sin cal / sin enlace
        out.append(scenario(m, "municion_" + label, ev, style))

    active = flags(active=1)
    cal_fl = flags(calib=1, tan=1)
    out.append(scenario(m, "asistente_ok", [
        (0, "ammo", (50, 40, 0)),
        (100, "ammo", (50, 40, active)),
        (100, "cal", dict(state=1, n=5, step=0, enc_h=3, enc_v=-2)),
        (400, "cal", dict(state=1, n=5, step=1, flags=0x01, enc_h=-640, enc_v=310)),
        (400, "cal", dict(state=1, n=3, step=2, flags=0x00, error=5, enc_h=12, enc_v=0)),
        (100, "cal", dict(state=2, n=5, step=0, flags=0x06, residual=1.3)),
        (30, "ammo", (50, 40, cal_fl)),
        (1000, "cal", dict(state=0, flags=0x06)),      # S3 ya en IDLE: sigue el OK
        (1000, "tick", None),
        (2500, "tick", None),
    ]))
    out.append(scenario(m, "asistente_error", [
        (0, "ammo", (50, 40, 0)),
        (100, "cal", dict(state=1, n=1, step=0)),
        (100, "cal", dict(state=3, n=1, step=0, error=2)),
        (4100, "tick", None),
    ]))
    out.append(scenario(m, "asistente_perdido", [
        (0, "ammo", (50, 40, 0)),
        (100, "cal", dict(state=1, n=3, step=1)),
        (600, "ammo", (50, 40, 0)),
        (600, "ammo", (50, 40, 0)),
    ]))
    out.append(scenario(m, "probar", [
        (0, "ammo", (50, 40, cal_fl)),
        (100, "cal", dict(state=0, flags=0x16, u=0.25, w=-0.5)),
        (100, "cal", dict(state=0, flags=0x16, u=-1.0, w=1.0)),
        (100, "cal", dict(state=0, flags=0x10)),
        (100, "cal", dict(state=0, flags=0x06)),
    ]))
    return out


def main():
    saved, m = load_c3()
    try:
        data = {"scenarios": build(m)}
    finally:
        for n, mod in saved.items():
            if mod is None:
                sys.modules.pop(n, None)
            else:
                sys.modules[n] = mod
    OUT.write_text(json.dumps(data, indent=1), encoding="utf-8")
    print("escrito", OUT, sum(len(s["steps"]) for s in data["scenarios"]), "pasos")


if __name__ == "__main__":
    main()
